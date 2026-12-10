package com.scope.scanner.scan

import java.nio.ByteBuffer

/**
 * 一帧 YUV_420_888 的三块 plane 与它们的 stride（直接对应 `ImageProxy.getPlanes()`）。
 *
 * Android 的色度平面在 [uvPixelStride] == 2 时是「半平面」交错布局（NV12/NV21 家族）：
 * U 与 V 共用一个 buffer，各占一个字节；== 1 时是纯平面（I420）。
 * 本类只做数据搬运，不认识 CameraX。
 */
class Yuv420Frame(
    val y: ByteBuffer,
    val u: ByteBuffer,
    val v: ByteBuffer,
    val width: Int,
    val height: Int,
    val yRowStride: Int,
    val yPixelStride: Int,
    val uvRowStride: Int,
    val uvPixelStride: Int,
) {
    /** 这份 plane 布局能不能按字节安全裁剪（Android 上 Y 的 pixelStride 恒为 1，异常布局走整帧回落）。 */
    val isCropable: Boolean
        get() = yPixelStride == 1 && (uvPixelStride == 1 || uvPixelStride == 2) && width >= 2 && height >= 2
}

/**
 * YUV_420_888 → NV21 的中心 ROI 裁剪（纯 JVM，单测直接喂合成 plane）。
 *
 * 为什么自己搬字节：ML Kit 的 `InputImage.fromMediaImage` 只能吃整帧，想真的少解码像素，
 * 就得把 ROI 那段按 NV21（Y 平面 + VU 交错）重新排一遍。这样送进解码器的图从
 * 1280×720（92 万像素）降到 504×504（25 万像素），解码耗时和功耗都跟着降。
 *
 * 只在 plane 布局符合预期时使用；否则调用方回落到整帧 + 结果级过滤（见 [ScanConfig.RoiMode]）。
 */
object Nv21Crop {

    /** ROI 裁剪后的 NV21 字节数：Y 全采样 + 色度 4:2:0 半采样。 */
    fun nv21Size(size: Int): Int {
        require(size >= 2 && size % 2 == 0) { "ROI 边长必须是正偶数: $size" }
        return size * size * 3 / 2
    }

    /**
     * 把 [roi] 区域裁出来重排成 NV21。
     *
     * @param out 可复用的输出缓冲（逐帧复用避免 8 fps 的 GC 抖动），容量不符时忽略并新建。
     * @throws IllegalArgumentException plane 布局/越界不满足要求（调用方回落整帧路径）。
     */
    fun crop(frame: Yuv420Frame, roi: RoiBox, out: ByteArray? = null): ByteArray {
        require(frame.isCropable) { "plane 布局不可裁剪: yPixelStride=${frame.yPixelStride} uvPixelStride=${frame.uvPixelStride}" }
        require(roi.size >= 2 && roi.size % 2 == 0) { "ROI 边长必须是正偶数: ${roi.size}" }
        require(roi.left % 2 == 0 && roi.top % 2 == 0) { "ROI 偏移必须偶数: (${roi.left},${roi.top})" }
        require(roi.right <= frame.width && roi.bottom <= frame.height) {
            "ROI 越界: $roi 超出 ${frame.width}x${frame.height}"
        }

        val size = roi.size
        val total = nv21Size(size)
        val buffer = if (out != null && out.size == total) out else ByteArray(total)

        // 一次性做边界检查，避免逐像素判断拖慢 8 fps 的热路径。
        val maxY = (roi.top + size - 1) * frame.yRowStride + (roi.left + size - 1) * frame.yPixelStride
        requireWithin(frame.y, maxY, "Y")
        val half = size / 2
        val uvLeft = roi.left / 2
        val uvTop = roi.top / 2
        val maxUv = (uvTop + half - 1) * frame.uvRowStride + (uvLeft + half - 1) * frame.uvPixelStride
        requireWithin(frame.u, maxUv, "U")
        requireWithin(frame.v, maxUv, "V")

        // 1) Y：逐行整段拷（源行带 stride，目标行是紧凑的 size 宽）。
        var index = 0
        for (row in 0 until size) {
            var src = (roi.top + row) * frame.yRowStride + roi.left * frame.yPixelStride
            for (col in 0 until size) {
                buffer[index++] = frame.y.get(src)
                src += frame.yPixelStride
            }
        }

        // 2) VU：NV21 是 V 在前 U 在后，每个 2x2 块两个字节。
        //
        // 交错布局（uvPixelStride == 2）时 U/V 共用一块底层内存，但 Android 给每个 plane 的
        // ByteBuffer 已经定位到自己那个字节，所以两边都用同一个索引公式
        //   offset = row * rowStride + col * pixelStride
        // （CameraX 自己的 YUV→RGB 转换也是这么读的）。不要再额外 +1，否则会读到隔壁平面。
        for (row in 0 until half) {
            val rowBase = (uvTop + row) * frame.uvRowStride
            for (col in 0 until half) {
                val offset = rowBase + (uvLeft + col) * frame.uvPixelStride
                buffer[index++] = frame.v.get(offset)
                buffer[index++] = frame.u.get(offset)
            }
        }
        return buffer
    }

    private fun requireWithin(plane: ByteBuffer, index: Int, name: String) {
        require(index >= 0 && index < plane.limit()) {
            "$name plane 越界: index=$index limit=${plane.limit()}（布局异常，应回落整帧解码）"
        }
    }
}
