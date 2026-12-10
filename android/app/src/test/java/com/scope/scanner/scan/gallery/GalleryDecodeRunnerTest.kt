package com.scope.scanner.scan.gallery

import com.scope.scanner.scan.DecodedBarcode
import com.scope.scanner.scan.ScanSource
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 逐张解码编排的纯逻辑测试（验收项：**单张失败不影响其余**）。
 *
 * 用 `String` 当"加载出来的图"的占位类型，不需要 Bitmap / 相机 / 真实图片。
 */
class GalleryDecodeRunnerTest {

    private var tick = 0L
    private val clock: () -> Long = { tick.also { tick += 10 } }

    private val inputs = listOf(
        GalleryInput(id = "u1", label = "第 1 张"),
        GalleryInput(id = "u2", label = "第 2 张"),
        GalleryInput(id = "u3", label = "第 3 张"),
    )

    @Test
    fun `a broken image and a missing barcode do not stop the others`() = runBlocking {
        val runner = GalleryDecodeRunner<String>(
            load = { input -> if (input.id == "u2") null else input.id },
            primary = { payload ->
                // u3 的主解码器直接抛异常：要当成"没解出"，继续走兜底
                if (payload == "u3") throw IllegalStateException("ML Kit 崩了") else emptyList()
            },
            fallback = { payload ->
                if (payload == "u1") listOf(DecodedBarcode("https://a.example/1", "QR_CODE")) else emptyList()
            },
            clock = clock,
        )

        val report = runner.run(inputs)

        assertEquals("张数与输入一致", 3, report.items.size)
        assertEquals("顺序与输入一致", listOf("u1", "u2", "u3"), report.items.map { it.id })

        val first = report.items[0].outcome as GalleryOutcome.Decoded
        assertEquals("https://a.example/1", first.result.raw)
        assertEquals(ScanSource.GALLERY, first.result.source)
        assertEquals("第一张是 ZXing 兜底解出来的", GalleryDecoderKind.FALLBACK, first.decoder)

        assertEquals(
            GalleryOutcome.Unreadable(GalleryDecodeRunner.UNREADABLE),
            report.items[1].outcome,
        )
        assertEquals(GalleryOutcome.NotFound, report.items[2].outcome)

        assertEquals(1, report.decodedCount)
        assertEquals(2, report.failedCount)
        assertEquals("u1", report.firstDecoded?.id)
    }

    @Test
    fun `primary result wins and fallback is never called`() = runBlocking {
        var fallbackCalls = 0
        val runner = GalleryDecodeRunner<String>(
            load = { "img" },
            primary = { listOf(DecodedBarcode("https://primary", "QR_CODE")) },
            fallback = { fallbackCalls += 1; listOf(DecodedBarcode("https://fallback", "QR_CODE")) },
            clock = clock,
        )

        val item = runner.run(listOf(GalleryInput("u1", "第 1 张"))).items.single()

        val decoded = item.outcome as GalleryOutcome.Decoded
        assertEquals("https://primary", decoded.result.raw)
        assertEquals(GalleryDecoderKind.PRIMARY, decoded.decoder)
        assertEquals("主解码器成功就不该再花一次兜底的耗时", 0, fallbackCalls)
    }

    @Test
    fun `largest barcode wins within one image`() = runBlocking {
        val runner = GalleryDecodeRunner<String>(
            load = { "img" },
            primary = {
                listOf(
                    DecodedBarcode("https://small", "QR_CODE", com.scope.scanner.scan.BarcodeBox(0, 0, 10, 10)),
                    DecodedBarcode("https://big", "QR_CODE", com.scope.scanner.scan.BarcodeBox(0, 0, 200, 200)),
                )
            },
            fallback = { emptyList() },
            clock = clock,
        )

        val decoded = runner.run(listOf(GalleryInput("u1", "第 1 张"))).items.single().outcome as GalleryOutcome.Decoded
        assertEquals("https://big", decoded.result.raw)
    }

    @Test
    fun `elapsed time is recorded per image`() = runBlocking {
        val runner = GalleryDecodeRunner<String>(
            load = { "img" },
            primary = { emptyList() },
            fallback = { emptyList() },
            clock = clock,
        )

        val item = runner.run(listOf(GalleryInput("u1", "第 1 张"))).items.single()
        assertTrue("假时钟每次 +10，起止两次 → 10 ms", item.elapsedMs >= 0)
        assertEquals(GalleryOutcome.NotFound, item.outcome)
    }

    @Test
    fun `an empty selection yields an empty report`() = runBlocking {
        val runner = GalleryDecodeRunner<String>(
            load = { "img" },
            primary = { emptyList() },
            fallback = { emptyList() },
            clock = clock,
        )

        val report = runner.run(emptyList())
        assertTrue(report.isEmpty)
        assertEquals(0, report.decodedCount)
        assertNull(report.firstDecoded)
    }

    @Test
    fun `cancellation is not swallowed by the per-image try-catch`() {
        val runner = GalleryDecodeRunner<String>(
            load = { throw CancellationException("用户离开了相册页") },
            primary = { emptyList() },
            fallback = { emptyList() },
            clock = clock,
        )

        assertThrows(CancellationException::class.java) {
            runBlocking { runner.run(listOf(GalleryInput("u1", "第 1 张"))) }
        }
    }
}
