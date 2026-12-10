package com.scope.scanner.scan

import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.util.Log
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import com.google.mlkit.vision.common.InputImage
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * CameraX 的 `ImageAnalysis.Analyzer`：节流 → ROI → 解码 → 去抖 → 投递给 [ScanCoordinator]。
 *
 * 一帧的生命周期（**必须**走完，否则 CameraX 会卡住不再出帧）：
 *
 * ```text
 * analyze(ImageProxy)
 *   ├─ 节流窗口内（<120 ms）→ image.close() 直接返回
 *   ├─ ROI 裁剪成 NV21 / 回落整帧 → InputImage
 *   ├─ 解码（挂起，image 保持打开）
 *   └─ finally image.close()
 * ```
 *
 * 因为解码期间不关帧，配合 `STRATEGY_KEEP_ONLY_LATEST` 天然形成「丢旧帧、不排队」的背压，
 * 也保证了 NV21 复用缓冲不会被下一帧覆盖。
 */
class ImageAnalyzer(
    private val decoder: BarcodeDecoder,
    private val coordinator: ScanCoordinator,
    private val config: ScanConfig = coordinator.config,
    private val throttle: FrameThrottle = FrameThrottle(config.frameIntervalMs),
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L },
    dispatcher: CoroutineDispatcher = Dispatchers.Default,
) : ImageAnalysis.Analyzer {

    /** 解码协程挂在自持的 job 上：`shutdown()` 一取消就干净，不会把在途解码挂在那儿。 */
    private val decodeJob = SupervisorJob()
    private val scope: CoroutineScope = CoroutineScope(decodeJob + dispatcher)

    /** 逐帧复用的 NV21 缓冲（默认 504×504×1.5 ≈ 381 KB），避免 8 fps 的 GC 抖动。 */
    private var nv21Buffer: ByteArray? = null

    /** 命中那一帧的 ROI JPEG（结果页缩略图，内存上限 1 张）；[takeSnapshot] 取走即释放。 */
    @Volatile
    private var snapshot: ByteArray? = null

    @Volatile
    private var active: Boolean = true

    @Volatile
    private var roiFallbackLogged: Boolean = false

    /** 取走最近一次命中的 ROI 缩略图（JPEG 字节）；没有则 null。 */
    fun takeSnapshot(): ByteArray? {
        val value = snapshot
        snapshot = null
        return value
    }

    /** 页面离开时调用：不再把结果投给状态机，并取消在途解码。 */
    fun shutdown() {
        active = false
        snapshot = null
        decodeJob.cancel()
    }

    override fun analyze(image: ImageProxy) {
        if (!active) {
            image.close()
            return
        }
        if (!throttle.tryAcquire()) {
            image.close()
            return
        }
        coordinator.onAnalysisStarted()
        val startedAt = clock()

        val prepared = try {
            prepare(image)
        } catch (t: Throwable) {
            Log.w(TAG, "ROI 预处理失败，本帧跳过", t)
            null
        }
        if (prepared == null) {
            image.close()
            return
        }

        scope.launch {
            try {
                val decoded = decoder.decode(prepared.input)
                val elapsedMs = clock() - startedAt
                val picked = pick(decoded, prepared)
                if (picked != null && active) {
                    if (config.keepSnapshotOnHit && prepared.nv21 != null) {
                        snapshot = SnapshotEncoder.nv21ToJpeg(prepared.nv21, prepared.roiSize)
                    }
                    coordinator.onCandidate(picked, elapsedMs)
                }
            } catch (cancellation: CancellationException) {
                throw cancellation
            } catch (t: Throwable) {
                Log.w(TAG, "解码失败", t)
                if (active) coordinator.onDecodeFailure()
            } finally {
                // 无论成功失败都要放帧，否则分析流会永久停在这一帧。
                image.close()
            }
        }
    }

    /**
     * ROI 策略决定「怎么挑」：
     * - 像素裁剪：解码器看到的图就是 ROI，**不能再**按整帧比例二次过滤，否则会把 ROI 边缘的码丢掉；
     * - 整帧解码：结果坐标在旋转后的画面里，按中心正方形过滤（正方形绕中心旋转不变，见 [RoiMath]）。
     */
    private fun pick(decoded: List<DecodedBarcode>, prepared: Prepared): DecodedBarcode? =
        if (prepared.cropped) {
            BarcodeSelector.largest(decoded)
        } else {
            BarcodeSelector.pick(
                barcodes = decoded,
                frameWidth = prepared.frameWidth,
                frameHeight = prepared.frameHeight,
                roiRatio = config.roiRatio,
            )
        }

    private fun prepare(image: ImageProxy): Prepared? {
        if (config.roiMode == ScanConfig.RoiMode.PIXEL_CROP) {
            cropRoi(image)?.let { return it }
        }
        return fullFrame(image)
    }

    private fun cropRoi(image: ImageProxy): Prepared? {
        val planes = image.planes
        if (planes.size < 3) return null
        val yPlane = planes[0]
        val uPlane = planes[1]
        val vPlane = planes[2]
        val frame = Yuv420Frame(
            y = yPlane.buffer,
            u = uPlane.buffer,
            v = vPlane.buffer,
            width = image.width,
            height = image.height,
            yRowStride = yPlane.rowStride,
            yPixelStride = yPlane.pixelStride,
            uvRowStride = uPlane.rowStride,
            uvPixelStride = uPlane.pixelStride,
        )
        if (!frame.isCropable) return null

        val roi = RoiMath.centerSquare(image.width, image.height, config.roiRatio)
        val nv21 = try {
            Nv21Crop.crop(frame, roi, nv21Buffer)
        } catch (t: IllegalArgumentException) {
            if (!roiFallbackLogged) {
                roiFallbackLogged = true
                Log.w(TAG, "plane 布局异常，ROI 裁剪回落到整帧解码: ${t.message}")
            }
            return null
        }
        nv21Buffer = nv21

        val input = InputImage.fromByteBuffer(
            /* byteBuffer = */ ByteBuffer.wrap(nv21, 0, Nv21Crop.nv21Size(roi.size)),
            /* width = */ roi.size,
            /* height = */ roi.size,
            /* rotationDegrees = */ image.imageInfo.rotationDegrees,
            /* format = */ InputImage.IMAGE_FORMAT_NV21,
        )
        return Prepared(input = input, cropped = true, nv21 = nv21, roiSize = roi.size, frameWidth = 0, frameHeight = 0)
    }

    private fun fullFrame(image: ImageProxy): Prepared? {
        val mediaImage = image.image ?: return null
        val rotation = image.imageInfo.rotationDegrees
        val input = InputImage.fromMediaImage(mediaImage, rotation)
        // ML Kit 返回的包围盒在「旋转后」的画面坐标里，过滤时用交换过宽高的尺寸。
        val rotated = rotation % 180 != 0
        return Prepared(
            input = input,
            cropped = false,
            nv21 = null,
            roiSize = 0,
            frameWidth = if (rotated) image.height else image.width,
            frameHeight = if (rotated) image.width else image.height,
        )
    }

    private class Prepared(
        val input: InputImage,
        /** 是否已经像素级裁到 ROI。 */
        val cropped: Boolean,
        /** ROI 的 NV21 数据（仅裁剪路径有），命中时拿它编码缩略图。 */
        val nv21: ByteArray?,
        val roiSize: Int,
        /** 整帧路径下用于 ROI 过滤的画面尺寸（已按旋转交换）。 */
        val frameWidth: Int,
        val frameHeight: Int,
    )

    private companion object {
        const val TAG = "ScopeScan"
    }
}

/** NV21 → JPEG（只用于命中时留一张缩略图，不进热路径）。 */
internal object SnapshotEncoder {

    fun nv21ToJpeg(nv21: ByteArray, size: Int, quality: Int = 70): ByteArray? {
        if (size <= 0) return null
        return try {
            val image = YuvImage(nv21, ImageFormat.NV21, size, size, null)
            val out = ByteArrayOutputStream(size * size / 4)
            image.compressToJpeg(Rect(0, 0, size, size), quality, out)
            out.toByteArray()
        } catch (t: Throwable) {
            Log.w("ScopeScan", "缩略图编码失败", t)
            null
        }
    }
}
