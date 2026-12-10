package com.scope.scanner.scan.gallery

import android.graphics.Bitmap
import android.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 图片加载的 Android 侧：两段式解码（量尺寸 → 按 inSampleSize 解）+ EXIF 摆正。
 *
 * 用内嵌的真实 PNG（8×4，81 字节）走 [GalleryImageLoader.decodeBytes]，
 * 验证「字节 → Bitmap」这条路能真解出一张图，且坏输入不会把整页带崩。
 *
 * 注：Robolectric 的 legacy BitmapFactory 对"完全不是图片"的字节会给一张占位 Bitmap
 * （真机返回 null），所以坏输入那条只断言"不抛异常，且要么 null 要么有正尺寸"。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class GalleryImageLoaderTest {

    private val loader = GalleryImageLoader()

    private fun pngBytes(): ByteArray = Base64.decode(PNG_8X4_BASE64, Base64.DEFAULT)

    @Test
    fun `decodes a real png and keeps its size when below the cap`() {
        val bitmap = loader.decodeBytes(pngBytes())
        assertNotNull("真 PNG 必须能解出来", bitmap)
        assertEquals(8, bitmap!!.width)
        assertEquals(4, bitmap.height)
    }

    @Test
    fun `empty bytes are rejected before touching bitmapfactory`() {
        assertNull(loader.decodeBytes(ByteArray(0)))
    }

    @Test
    fun `garbage bytes never throw`() {
        listOf(
            "这不是图片".toByteArray(),
            byteArrayOf(1, 2, 3, 4, 5),
            ByteArray(64) { 0x7F },
        ).forEach { bytes ->
            val decoded = loader.decodeBytes(bytes)
            if (decoded != null) {
                assertTrue("占位图也必须有正尺寸", decoded.width > 0 && decoded.height > 0)
            }
        }
    }

    @Test
    fun `exif without orientation is treated as normal`() {
        assertEquals(ExifTransform.NORMAL, loader.readOrientation(pngBytes()))
        assertEquals(ExifTransform.NORMAL, loader.readOrientation(ByteArray(0)))
    }

    @Test
    fun `identity transform returns the same bitmap`() {
        val source = Bitmap.createBitmap(10, 6, Bitmap.Config.ARGB_8888)
        assertSame(source, loader.applyTransform(source, ImageTransform.Identity))
    }

    @Test
    fun `rotation transform swaps width and height`() {
        val source = Bitmap.createBitmap(40, 20, Bitmap.Config.ARGB_8888)
        val rotated = loader.applyTransform(source, ExifTransform.forOrientation(ExifTransform.ROTATE_90))
        assertEquals("旋转 90° 后宽高互换", 20, rotated.width)
        assertEquals(40, rotated.height)
    }

    @Test
    fun `loader rejects a zero cap`() {
        assertTrue(runCatching { GalleryImageLoader(maxLongEdge = 0) }.isFailure)
    }

    private companion object {
        /** 8×4 的 RGB PNG（81 字节，测试专用，不引入图片资源）。 */
        const val PNG_8X4_BASE64: String =
            "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAECAIAAAA8r+mnAAAAGElEQVR42mP4//8/AwMDJsmAVRREkqwDAFeLL9EFLZqFAAAAAElFTkSuQmCC"
    }
}
