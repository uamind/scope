package com.scope.scanner.scan.gallery

import android.graphics.Bitmap
import android.net.Uri
import com.scope.scanner.scan.DecodedBarcode
import com.scope.scanner.scan.ScanSource
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 相册控制器接线测试（验收：**单张失败不影响其余**）。
 *
 * 解码器是假的、Bitmap 是空图：这里验证的是"逐张串行 + 失败隔离 + 状态流"，
 * 真实像素解码由 [ZxingCoreDecoderTest]（纯 JVM，真二维码）与相机侧测试覆盖。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class GalleryScanControllerTest {

    private val good = Uri.parse("content://scope/good")
    private val noCode = Uri.parse("content://scope/nocode")
    private val unreadable = Uri.parse("content://scope/unreadable")

    private fun bitmap(size: Int): Bitmap = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)

    /** 只认 64px 的"好图"，其余都判没码——模拟 ML Kit 命中/未命中的差别。 */
    private fun decoder(): BitmapBarcodeDecoder = BitmapBarcodeDecoder { bm ->
        if (bm.width == 64) listOf(DecodedBarcode("https://gallery.example/ok", "QR_CODE")) else emptyList()
    }

    private fun controller(
        primary: BitmapBarcodeDecoder = BitmapBarcodeDecoder { emptyList() },
        fallback: BitmapBarcodeDecoder = decoder(),
    ) = GalleryScanController(
        load = { input ->
            when (input.id) {
                good.toString() -> bitmap(64)
                noCode.toString() -> bitmap(32)
                else -> null
            }
        },
        primary = primary,
        fallback = fallback,
    )

    @Test
    fun `scan yields one row per image and survives unreadable and missing codes`() = runBlocking {
        val sut = controller()

        sut.scan(listOf(good, unreadable, noCode))

        val report = (sut.state.value as GalleryUiState.Done).report
        assertEquals("张数与输入一致", 3, report.items.size)
        assertEquals(listOf(good.toString(), unreadable.toString(), noCode.toString()), report.items.map { it.id })

        val hit = report.items[0].outcome as GalleryOutcome.Decoded
        assertEquals("https://gallery.example/ok", hit.result.raw)
        assertEquals(ScanSource.GALLERY, hit.result.source)
        assertEquals(GalleryDecoderKind.FALLBACK, hit.decoder)

        assertEquals(GalleryOutcome.Unreadable(GalleryDecodeRunner.UNREADABLE), report.items[1].outcome)
        assertEquals(GalleryOutcome.NotFound, report.items[2].outcome)
        assertEquals(1, report.decodedCount)
        assertEquals(2, report.failedCount)
    }

    @Test
    fun `primary decoder hit marks the row as primary`() = runBlocking {
        val sut = controller(primary = decoder())

        sut.scan(listOf(good))

        val decoded = (sut.state.value as GalleryUiState.Done).report.items.single().outcome as GalleryOutcome.Decoded
        assertEquals(GalleryDecoderKind.PRIMARY, decoded.decoder)
    }

    @Test
    fun `repeated picks are deduped and capped`() = runBlocking {
        val sut = controller()
        val many = (1..12).map { Uri.parse("content://scope/$it") } + good + good

        // load 只认 good，其余都返回 null → 全量落 Unreadable，但张数必须被夹到 9
        sut.scan(many)

        val report = (sut.state.value as GalleryUiState.Done).report
        assertEquals(GalleryPicker.MAX_ITEMS, report.items.size)
        assertEquals("去重后不应有两行同一个 URI", report.items.size, report.items.map { it.id }.distinct().size)
    }

    @Test
    fun `empty selection returns to idle`() = runBlocking {
        val sut = controller()
        sut.scan(emptyList())
        assertEquals(GalleryUiState.Idle, sut.state.value)
    }

    @Test
    fun `reset clears the report and close releases the decoder`() = runBlocking {
        var closed = false
        val sut = GalleryScanController(
            load = { bitmap(64) },
            primary = decoder(),
            onClose = { closed = true },
        )
        sut.scan(listOf(good))
        assertTrue(sut.state.value is GalleryUiState.Done)

        sut.reset()
        assertEquals(GalleryUiState.Idle, sut.state.value)
        assertNull((sut.state.value as? GalleryUiState.Done)?.report)

        sut.close()
        assertTrue("离页要关掉 ML Kit client", closed)
    }
}
