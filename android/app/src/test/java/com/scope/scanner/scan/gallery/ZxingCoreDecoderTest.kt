package com.scope.scanner.scan.gallery

import com.google.zxing.BarcodeFormat
import com.google.zxing.common.BitMatrix
import com.google.zxing.oned.Code128Writer
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ZXing 兜底解码器的真实往返测试：**用 ZXing 自己画码，再用我们的解码器解回来**。
 *
 * 这是"测试图能解出"的可执行证据（不需要真机 / 不需要 ML Kit）：
 * 像素 → [ZxingCoreDecoder] → [DecodedBarcode] → ScanResult 全链路都在 JVM 上跑。
 */
class ZxingCoreDecoderTest {

    private fun BitMatrix.toArgb(): IntArray {
        val pixels = IntArray(width * height)
        for (y in 0 until height) {
            for (x in 0 until width) {
                pixels[y * width + x] = if (this[x, y]) BLACK else WHITE
            }
        }
        return pixels
    }

    @Test
    fun `decodes a qr code rendered by zxing itself`() {
        val matrix = QRCodeWriter().encode(QR_TEXT, BarcodeFormat.QR_CODE, 240, 240)
        val decoded = ZxingCoreDecoder.decode(matrix.toArgb(), matrix.width, matrix.height)

        assertEquals("一张图一个码", 1, decoded.size)
        assertEquals(QR_TEXT, decoded.single().raw)
        assertEquals("QR_CODE", decoded.single().format)
        assertNotNull("ZXing 会给出结果点，用它们算包围盒", decoded.single().boundingBox)
        assertEquals("https://example.com/t13", decoded.single().httpUrl)
    }

    @Test
    fun `decodes a 1d barcode and keeps the format name`() {
        val matrix = Code128Writer().encode("SCOPE-1313", BarcodeFormat.CODE_128, 400, 120)
        val decoded = ZxingCoreDecoder.decode(matrix.toArgb(), matrix.width, matrix.height)

        assertTrue("条码也要能解", decoded.isNotEmpty())
        assertEquals("SCOPE-1313", decoded.first().raw)
        assertEquals("CODE_128", decoded.first().format)
    }

    @Test
    fun `blank image yields nothing instead of throwing`() {
        val blank = IntArray(64 * 64) { WHITE }
        assertTrue(ZxingCoreDecoder.decode(blank, 64, 64).isEmpty())
    }

    @Test
    fun `invalid input is rejected without exceptions`() {
        assertTrue(ZxingCoreDecoder.decode(IntArray(0), 0, 0).isEmpty())
        // 声明 10x10 但只给了 4 个像素：直接判空，不去读越界内存
        assertTrue(ZxingCoreDecoder.decode(IntArray(4), 10, 10).isEmpty())
    }

    @Test
    fun `format names match the camera pipeline`() {
        assertEquals("PDF417", ZxingCoreDecoder.formatName(BarcodeFormat.PDF_417))
        assertEquals("QR_CODE", ZxingCoreDecoder.formatName(BarcodeFormat.QR_CODE))
        assertEquals("EAN_13", ZxingCoreDecoder.formatName(BarcodeFormat.EAN_13))
    }

    private companion object {
        const val QR_TEXT = "https://example.com/t13"
        const val BLACK = 0xFF000000.toInt()
        const val WHITE = 0xFFFFFFFF.toInt()
    }
}
