package com.scope.scanner.scan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/** 候选收敛、http(s) 判定与「一屏多码取最大」（计划书 §5.6）。 */
class DecodedBarcodeTest {

    private fun box(left: Int, top: Int, right: Int, bottom: Int) = BarcodeBox(left, top, right, bottom)

    @Test
    fun `toScanResult keeps raw text format and source`() {
        val barcode = DecodedBarcode(raw = "https://a.example/x", format = "QR_CODE")
        val result = barcode.toScanResult(source = ScanSource.CAMERA, elapsedMs = 42L, scannedAt = 7L)

        assertEquals("https://a.example/x", result.raw)
        assertEquals("QR_CODE", result.format)
        assertEquals(ScanSource.CAMERA, result.source)
        assertEquals("https://a.example/x", result.url)
        assertEquals(42L, result.elapsedMs)
        assertEquals(7L, result.scannedAt)
        assertTrue(result.isUrl)
    }

    @Test
    fun `gallery path reuses the same mapping`() {
        val result = DecodedBarcode(raw = "https://a.example/g", format = "QR_CODE")
            .toScanResult(source = ScanSource.GALLERY, elapsedMs = 12L)
        assertEquals(ScanSource.GALLERY, result.source)
        assertEquals("相册链路与相机共用解码接口和结果映射", "https://a.example/g", result.url)
    }

    @Test
    fun `only http and https are promoted to url`() {
        assertNull("纯文本", DecodedBarcode(raw = "just text", format = "QR_CODE").httpUrl)
        assertNull("裸域名不补 scheme（交给 UrlPolicy/t16）", DecodedBarcode(raw = "example.com", format = "QR_CODE").httpUrl)
        assertNull("javascript: 绝不进 url", DecodedBarcode(raw = "javascript:alert(1)", format = "QR_CODE").httpUrl)
        assertNull("mailto 不是 http(s)", DecodedBarcode(raw = "mailto:a@b.example", format = "QR_CODE").httpUrl)
        assertEquals(
            "https://a.example",
            DecodedBarcode(raw = "  https://a.example  ", format = "QR_CODE").httpUrl,
        )
        assertEquals(
            "HTTP://A.EXAMPLE",
            DecodedBarcode(raw = "HTTP://A.EXAMPLE", format = "QR_CODE").httpUrl,
        )
    }

    @Test
    fun `largest picks the biggest bounding box`() {
        val small = DecodedBarcode("https://small", "QR_CODE", box(0, 0, 10, 10))
        val big = DecodedBarcode("https://big", "QR_CODE", box(100, 100, 400, 400))
        assertSame(big, BarcodeSelector.largest(listOf(small, big)))
    }

    @Test
    fun `largest keeps decoder order on ties`() {
        val first = DecodedBarcode("https://first", "QR_CODE", box(0, 0, 10, 10))
        val second = DecodedBarcode("https://second", "QR_CODE", box(0, 0, 10, 10))
        assertSame(first, BarcodeSelector.largest(listOf(first, second)))
    }

    @Test
    fun `pick prefers the code inside the centre roi`() {
        // 1280x720 的中心 ROI 是 (388,108)-(892,612)。左边那个又大又在框外。
        val outside = DecodedBarcode("https://outside", "QR_CODE", box(0, 0, 300, 300))
        val inside = DecodedBarcode("https://inside", "QR_CODE", box(500, 200, 700, 400))
        assertSame(inside, BarcodeSelector.pick(listOf(outside, inside), 1280, 720, 0.70))
    }

    @Test
    fun `codes without bounding box are kept`() {
        val noBox = DecodedBarcode("https://nobox", "CODE_128")
        assertSame(noBox, BarcodeSelector.pick(listOf(noBox), 1280, 720, 0.70))
    }

    @Test
    fun `blank content is dropped`() {
        val blank = DecodedBarcode("   ", "QR_CODE", box(500, 200, 700, 400))
        assertNull(BarcodeSelector.pick(listOf(blank), 1280, 720, 0.70))
        assertNull(BarcodeSelector.largest(emptyList()))
    }

    @Test
    fun `unknown frame size skips roi filtering`() {
        val barcode = DecodedBarcode("https://edge", "QR_CODE", box(0, 0, 10, 10))
        assertEquals(listOf(barcode), BarcodeSelector.inRoi(listOf(barcode), 0, 0, 0.70))
    }
}
