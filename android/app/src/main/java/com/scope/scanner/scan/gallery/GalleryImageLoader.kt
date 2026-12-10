package com.scope.scanner.scan.gallery

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import android.net.Uri
import java.io.ByteArrayInputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 相册图片加载：`URI/Bytes → Bitmap`，两步解码 + EXIF 摆正（计划书 §5.3「读取 / 降采样 / 旋转」）。
 *
 * 顺序固定：**先量尺寸（inJustDecodeBounds）→ 算 inSampleSize → 真解码 → 按 EXIF 旋转**。
 * 先降采样再旋转，是为了让旋转（`Bitmap.createBitmap` 会再分配一块内存）只作用在小图上。
 *
 * 不申请任何存储权限：只读用户通过 Photo Picker / `ACTION_OPEN_DOCUMENT` 选中的那几个 URI。
 */
class GalleryImageLoader(
    private val maxLongEdge: Int = BitmapSampling.MAX_LONG_EDGE,
) {

    init {
        require(maxLongEdge >= 1) { "maxLongEdge 至少 1: $maxLongEdge" }
    }

    /** 读 URI（content:// 或 file://）并解码；任何失败都返回 null，由调用方记成「图片无法读取」。 */
    suspend fun load(context: Context, uri: Uri): Bitmap? = withContext(Dispatchers.IO) {
        val bytes = runCatching {
            context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
        }.getOrNull()
        if (bytes == null || bytes.isEmpty()) {
            null
        } else {
            withContext(Dispatchers.Default) { decodeBytes(bytes) }
        }
    }

    /**
     * 解码一段图片字节（相册链路与单测共用）。
     *
     * @return 已按 EXIF 摆正的 Bitmap；尺寸无效 / 解码失败 / OOM 都返回 null。
     */
    fun decodeBytes(bytes: ByteArray): Bitmap? {
        if (bytes.isEmpty()) return null

        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        runCatching { BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds) }
        if (!BitmapSampling.isDecodable(bounds.outWidth, bounds.outHeight)) return null

        val sample = BitmapSampling.inSampleSizeFor(bounds.outWidth, bounds.outHeight, maxLongEdge)
        val options = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        val decoded = runCatching { BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options) }.getOrNull()
            ?: return null
        return applyTransform(decoded, ExifTransform.forOrientation(readOrientation(bytes)))
    }

    /**
     * 读 EXIF 方向；**只有 1..8 才算数**，其余（0 / 越界 / 没有 EXIF / 读取异常）一律归一成
     * [ExifTransform.NORMAL]，绝不让坏 EXIF 把整张图判死。
     *
     * 为什么要把 0 过滤掉：部分设备与 PNG 这类没有 EXIF 的图会返回 0，
     * 直接透传会让"方向 = 0"这种非法值一路流到变换层。
     */
    fun readOrientation(bytes: ByteArray): Int = runCatching {
        val raw = ExifInterface(ByteArrayInputStream(bytes))
            .getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifTransform.NORMAL)
        if (raw in ExifTransform.NORMAL..ExifTransform.ROTATE_270) raw else ExifTransform.NORMAL
    }.getOrDefault(ExifTransform.NORMAL)

    /**
     * 按 [ImageTransform] 摆正：先旋转、后镜像（与 [ExifTransform] 的约定一致）。
     *
     * 不回收 [source]：调用方可能还要拿它做缩略图；相册是逐张处理，单张内存可控。
     */
    fun applyTransform(source: Bitmap, transform: ImageTransform): Bitmap {
        if (transform.isIdentity) return source
        val matrix = Matrix()
        if (transform.rotationDegrees != 0) matrix.postRotate(transform.rotationDegrees.toFloat())
        if (transform.flipHorizontal) matrix.postScale(-1f, 1f)
        if (transform.flipVertical) matrix.postScale(1f, -1f)
        return runCatching {
            Bitmap.createBitmap(source, 0, 0, source.width, source.height, matrix, true)
        }.getOrDefault(source)
    }
}
