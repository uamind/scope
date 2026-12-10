package com.scope.scanner.scan

import android.content.Context
import android.util.Log
import android.util.Size
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.CameraState
import androidx.camera.core.FocusMeteringAction
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch

/**
 * CameraX 绑定与设备控制（计划书 §5.1）：Preview + ImageAnalysis，外加手电筒与点按对焦。
 *
 * 与状态机的分工：
 * - 相机怎么开、什么时候开 → 本类；
 * - 现在处于什么状态、要不要继续扫 → [ScanCoordinator]；
 * - UI 只拿一个 `PreviewView` 和几个按钮，不 import CameraX 的核心类型。
 *
 * 生命周期：一个实例对应「一次进入扫码页」。页面离开调 [unbind]（解绑相机、关解码器、
 * 停分析线程）；再进来重新构造，避免带着已关闭的 ML Kit client 复活。
 */
class CameraController(
    private val context: Context,
    private val coordinator: ScanCoordinator,
    private val config: ScanConfig = coordinator.config,
    /** 解码器工厂：默认 bundled ML Kit；t13 相册链路可注入同一个实现。 */
    private val decoderFactory: () -> BarcodeDecoder = { MlKitBarcodeDecoder() },
) {
    private val mainExecutor = ContextCompat.getMainExecutor(context)
    private val analysisExecutor: ExecutorService =
        Executors.newSingleThreadExecutor { runnable -> Thread(runnable, "scope-scan-analysis") }

    private var provider: ProcessCameraProvider? = null
    private var camera: Camera? = null
    private var imageAnalysis: ImageAnalysis? = null
    private var analyzer: ImageAnalyzer? = null
    private var decoder: BarcodeDecoder? = null
    private var previewView: PreviewView? = null
    private var bound: Boolean = false

    /** 绑定相机到当前生命周期，并把预览铺到 [previewView]。重复调用无副作用。 */
    fun bind(lifecycleOwner: LifecycleOwner, previewView: PreviewView, scope: CoroutineScope) {
        if (bound) return
        bound = true
        this.previewView = previewView

        val future = ProcessCameraProvider.getInstance(context)
        future.addListener(
            {
                if (!bound) return@addListener
                try {
                    val cameraProvider = future.get()
                    provider = cameraProvider
                    bindUseCases(cameraProvider, lifecycleOwner, previewView, scope)
                } catch (t: Throwable) {
                    Log.w(TAG, "相机初始化失败", t)
                    coordinator.onCameraError(classify(t))
                }
            },
            mainExecutor,
        )
    }

    /**
     * 取走命中那一帧的 ROI 缩略图（JPEG 字节）；没有命中或已取过则返回 null。
     *
     * 只是把 [ImageAnalyzer.takeSnapshot] 透传给 UI：扫码页在用户点「打开」时调用一次，
     * 结果页用它画缩略图。取走即释放（内存里最多 1 张）。
     */
    fun takeSnapshot(): ByteArray? = analyzer?.takeSnapshot()

    /** 暂停分析（命中后冻结画面），保留预览与相机。 */
    fun pauseAnalysis() {
        imageAnalysis?.clearAnalyzer()
    }

    /** 恢复分析（继续扫 / 重试）。 */
    fun resumeAnalysis() {
        val analysis = imageAnalysis ?: return
        val current = analyzer ?: return
        analysis.setAnalyzer(analysisExecutor, current)
    }

    /** 解绑相机并释放解码器与分析线程；可重复调用。 */
    fun unbind() {
        if (!bound && provider == null && decoder == null) return
        bound = false
        runCatching {
            analyzer?.shutdown()
            imageAnalysis?.clearAnalyzer()
            provider?.unbindAll()
        }.onFailure { Log.w(TAG, "解绑相机失败", it) }
        analyzer = null
        imageAnalysis = null
        camera = null
        provider = null
        previewView = null
        runCatching { decoder?.close() }
        decoder = null
        analysisExecutor.shutdownNow()
    }

    private fun bindUseCases(
        cameraProvider: ProcessCameraProvider,
        lifecycleOwner: LifecycleOwner,
        previewView: PreviewView,
        scope: CoroutineScope,
    ) {
        val preview = Preview.Builder()
            .build()
            .also { it.setSurfaceProvider(previewView.surfaceProvider) }

        val analysis = ImageAnalysis.Builder()
            .setResolutionSelector(resolutionSelector())
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
            .build()

        val barcodeDecoder = decoderFactory()
        decoder = barcodeDecoder
        val frameAnalyzer = ImageAnalyzer(
            decoder = barcodeDecoder,
            coordinator = coordinator,
            config = config,
        )
        analyzer = frameAnalyzer
        analysis.setAnalyzer(analysisExecutor, frameAnalyzer)
        imageAnalysis = analysis

        try {
            cameraProvider.unbindAll()
            val boundCamera = cameraProvider.bindToLifecycle(
                lifecycleOwner,
                CameraSelector.DEFAULT_BACK_CAMERA,
                preview,
                analysis,
            )
            camera = boundCamera
            coordinator.onTorchAvailable(boundCamera.cameraInfo.hasFlashUnit())
            observePreviewState(previewView, lifecycleOwner)
            observeCameraState(boundCamera, lifecycleOwner)
            collectUserIntents(scope)
        } catch (t: Throwable) {
            Log.w(TAG, "bindToLifecycle 失败", t)
            analysis.clearAnalyzer()
            imageAnalysis = null
            coordinator.onCameraError(classify(t))
        }
    }

    /** 预览真正出图（首帧）时才认为「预览中」，避免绑定成功但黑屏的情况被当成正常。 */
    private fun observePreviewState(previewView: PreviewView, lifecycleOwner: LifecycleOwner) {
        previewView.previewStreamState.observe(lifecycleOwner) { streamState ->
            if (streamState == PreviewView.StreamState.STREAMING) coordinator.onPreviewStarted()
        }
    }

    /**
     * 相机被占用 / 被系统禁用等运行时错误（CameraX 把它们放在 `CameraInfo.cameraState` 这个 LiveData 里，
     * 不是 Flow；跟随 lifecycleOwner 观察，离页自动解绑）。
     */
    private fun observeCameraState(camera: Camera, lifecycleOwner: LifecycleOwner) {
        camera.cameraInfo.cameraState.observe(lifecycleOwner) { state ->
            val error = state?.error ?: return@observe
            Log.w(TAG, "cameraState 错误: code=${error.code}")
            coordinator.onCameraError(error.toScanError())
        }
    }

    /** 用户意图：手电筒开关与点按对焦，全部从状态机的事件流里取，UI 不碰相机。 */
    private fun collectUserIntents(scope: CoroutineScope) {
        scope.launch {
            coordinator.torchEnabled.collect { enabled ->
                val torchControl = camera?.cameraControl ?: return@collect
                runCatching { torchControl.enableTorch(enabled) }
                    .onFailure { Log.w(TAG, "手电筒切换失败", it) }
            }
        }
        scope.launch {
            coordinator.focusRequests.collect { point -> focusAt(point) }
        }
    }

    private fun focusAt(point: FocusPoint) {
        val view = previewView ?: return
        val camera = camera ?: return
        if (view.width <= 0 || view.height <= 0) return
        val meteringPoint = view.meteringPointFactory.createPoint(
            point.x * view.width,
            point.y * view.height,
        )
        val action = FocusMeteringAction.Builder(
            meteringPoint,
            FocusMeteringAction.FLAG_AF or FocusMeteringAction.FLAG_AE,
        ).setAutoCancelDuration(FOCUS_AUTO_CANCEL_SECONDS, TimeUnit.SECONDS).build()
        runCatching { camera.cameraControl.startFocusAndMetering(action) }
            .onFailure { Log.w(TAG, "点按对焦失败", it) }
    }

    /**
     * 分析流分辨率：首选 1280×720，允许往上取到 1920×1080 以内（计划书 §5.1）。
     * 16:9 优先，设备没有 16:9 时回落到自动。
     */
    private fun resolutionSelector(): ResolutionSelector {
        val strategy = ResolutionStrategy(
            Size(config.targetWidth, config.targetHeight),
            ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER,
        )
        val builder = ResolutionSelector.Builder()
            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY)
            .setResolutionStrategy(strategy)
        builder.setResolutionFilter { supportedSizes, _ ->
            val capped = supportedSizes.filter {
                it.width <= config.maxWidth && it.height <= config.maxHeight
            }
            capped.ifEmpty { supportedSizes }
        }
        return builder.build()
    }

    /** 把绑定异常归成 UI 能区分的三类。 */
    private fun classify(error: Throwable): ScanUiState.ScanErrorKind {
        val message = error.message.orEmpty().lowercase()
        return when {
            message.contains("in use") || message.contains("being used") -> ScanUiState.ScanErrorKind.CAMERA_BUSY
            message.contains("max") && message.contains("camera") -> ScanUiState.ScanErrorKind.CAMERA_BUSY
            message.contains("disabled") || message.contains("do not disturb") -> ScanUiState.ScanErrorKind.CAMERA_DISABLED
            else -> ScanUiState.ScanErrorKind.CAMERA_FAILURE
        }
    }

    private fun CameraState.StateError.toScanError(): ScanUiState.ScanErrorKind = when (code) {
        CameraState.ERROR_CAMERA_IN_USE,
        CameraState.ERROR_MAX_CAMERAS_IN_USE,
        -> ScanUiState.ScanErrorKind.CAMERA_BUSY

        CameraState.ERROR_CAMERA_DISABLED,
        CameraState.ERROR_DO_NOT_DISTURB_MODE_ENABLED,
        -> ScanUiState.ScanErrorKind.CAMERA_DISABLED

        else -> ScanUiState.ScanErrorKind.CAMERA_FAILURE
    }

    private companion object {
        const val TAG = "ScopeScan"
        const val FOCUS_AUTO_CANCEL_SECONDS = 3L
    }
}
