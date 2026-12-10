package com.scope.scanner.scan.gallery

/**
 * EXIF 方向 → 「旋转多少度 + 要不要镜像」的纯数据表示。
 *
 * 不直接依赖 `android.media.ExifInterface`：方向到变换的映射是纯数学，单测里必须能 8 个值全跑一遍。
 * 常量值与 `ExifInterface.ORIENTATION_*` 一一对应（见 [ExifTransform] 的常量注释）。
 */
data class ImageTransform(
    /** 顺时针旋转角度：0 / 90 / 180 / 270。 */
    val rotationDegrees: Int,
    /** 旋转后再水平镜像（绕竖直轴）。 */
    val flipHorizontal: Boolean = false,
    /** 旋转后再垂直镜像（绕水平轴）。 */
    val flipVertical: Boolean = false,
) {
    /** 是否需要真的动 Bitmap（1 = NORMAL 时不需要）。 */
    val isIdentity: Boolean
        get() = rotationDegrees == 0 && !flipHorizontal && !flipVertical

    companion object {
        /** 什么都不做。 */
        val Identity: ImageTransform = ImageTransform(rotationDegrees = 0)
    }
}

/**
 * EXIF Orientation 的 8 个取值 → [ImageTransform]（计划书 §5.3「旋转：ExifInterface 读 ORIENTATION，
 * 矩阵旋转后再送解码」）。
 *
 * 变换顺序固定为「先旋转、后镜像」，与 `Matrix.postRotate()` + `postScale(-1, 1)` 一致；
 * 相册链路（[GalleryImageLoader]）按同一顺序作用，别在别处反过来。
 */
object ExifTransform {

    /** 正常。 */
    const val NORMAL: Int = 1

    /** 水平镜像。 */
    const val FLIP_HORIZONTAL: Int = 2

    /** 旋转 180°。 */
    const val ROTATE_180: Int = 3

    /** 垂直镜像。 */
    const val FLIP_VERTICAL: Int = 4

    /** 转置（旋转 90° + 水平镜像）。 */
    const val TRANSPOSE: Int = 5

    /** 旋转 90°。 */
    const val ROTATE_90: Int = 6

    /** 反转置（旋转 270° + 水平镜像）。 */
    const val TRANSVERSE: Int = 7

    /** 旋转 270°。 */
    const val ROTATE_270: Int = 8

    /** 未知方向（0 或越界）按正常处理，不能让一张图因为 EXIF 坏了就解不出。 */
    fun forOrientation(orientation: Int): ImageTransform = when (orientation) {
        NORMAL -> ImageTransform.Identity
        FLIP_HORIZONTAL -> ImageTransform(rotationDegrees = 0, flipHorizontal = true)
        ROTATE_180 -> ImageTransform(rotationDegrees = 180)
        FLIP_VERTICAL -> ImageTransform(rotationDegrees = 0, flipVertical = true)
        TRANSPOSE -> ImageTransform(rotationDegrees = 90, flipHorizontal = true)
        ROTATE_90 -> ImageTransform(rotationDegrees = 90)
        TRANSVERSE -> ImageTransform(rotationDegrees = 270, flipHorizontal = true)
        ROTATE_270 -> ImageTransform(rotationDegrees = 270)
        else -> ImageTransform.Identity
    }
}
