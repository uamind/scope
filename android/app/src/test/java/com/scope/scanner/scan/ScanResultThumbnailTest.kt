package com.scope.scanner.scan

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * 命中帧缩略图字段的向后兼容（t17）。
 *
 * 加字段之前构造的 [ScanResult] 全部保持原样（默认 null），相册 / 手动输入不产生缩略图；
 * 相机命中时由 CameraController.takeSnapshot() 附带一帧 JPEG。
 */
class ScanResultThumbnailTest {

    private val base = ScanResult(
        raw = "https://example.com/landing",
        format = "QR_CODE",
        source = ScanSource.CAMERA,
        url = "https://example.com/landing",
        scannedAt = 1_700_000_000_000L,
        elapsedMs = 420L,
    )

    @Test
    fun thumbnailDefaultsToNull() {
        assertNull(base.thumbnailJpeg)
    }

    @Test
    fun copyKeepsEveryOriginalFieldAndAddsThumbnail() {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0x00)
        val withThumbnail = base.copy(thumbnailJpeg = jpeg)

        assertEquals(base.raw, withThumbnail.raw)
        assertEquals(base.format, withThumbnail.format)
        assertEquals(base.source, withThumbnail.source)
        assertEquals(base.url, withThumbnail.url)
        assertEquals(base.scannedAt, withThumbnail.scannedAt)
        assertEquals(base.elapsedMs, withThumbnail.elapsedMs)
        assertArrayEquals(jpeg, withThumbnail.thumbnailJpeg)
        // 展示文本不受缩略图影响
        assertEquals(base.displayText(), withThumbnail.displayText())
        assertEquals(base.isUrl, withThumbnail.isUrl)
    }

    @Test
    fun galleryResultsDoNotCarryAThumbnail() {
        val gallery = base.copy(source = ScanSource.GALLERY)
        assertNull(gallery.thumbnailJpeg)
    }
}
