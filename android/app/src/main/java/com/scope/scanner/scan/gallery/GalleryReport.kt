package com.scope.scanner.scan.gallery

import com.scope.scanner.scan.BarcodeSelector
import com.scope.scanner.scan.DecodedBarcode
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import kotlin.coroutines.cancellation.CancellationException

/**
 * 相册里被选中的一张图。
 *
 * [id] 用 URI 字符串（去重、回查用），[label] 是给人看的（「第 1 张 · IMG_0042.jpg」），
 * 两个字段都不含像素数据，所以相册链路的结果模型可以纯 JVM 单测。
 */
data class GalleryInput(val id: String, val label: String)

/** 这张图是谁解出来的。 */
enum class GalleryDecoderKind {
    /** 主解码器（ML Kit bundled）。 */
    PRIMARY,

    /** 兜底解码器（ZXing）。 */
    FALLBACK,
}

/** 单张图的结果（计划书 §5.3「每张给独立结果行」）。 */
sealed interface GalleryOutcome {

    /** 解出了码。 */
    data class Decoded(val result: ScanResult, val decoder: GalleryDecoderKind) : GalleryOutcome

    /** 图能读，但没识别到二维码 / 条码。 */
    data object NotFound : GalleryOutcome

    /** 图都读不出来（损坏文件 / 系统解码器不支持该格式，例如部分 HEIC）。 */
    data class Unreadable(val reason: String) : GalleryOutcome
}

/** 一张图的完整结果行。 */
data class GalleryItemResult(
    val id: String,
    val label: String,
    val outcome: GalleryOutcome,
    val elapsedMs: Long,
) {
    val isDecoded: Boolean get() = outcome is GalleryOutcome.Decoded
}

/**
 * 一次多选的整体结果。
 *
 * 契约：**顺序与输入一致、张数与输入一致**——失败的那张不消失、也不影响别人，
 * UI 才能按行显示「第 2 张 · 未识别到二维码」。
 */
data class GalleryReport(val items: List<GalleryItemResult>) {

    val decodedCount: Int get() = items.count { it.isDecoded }

    /** 失败张数（读不出 + 没识别到）。 */
    val failedCount: Int get() = items.size - decodedCount

    val isEmpty: Boolean get() = items.isEmpty()

    /** 第一张命中——「命中 1 张即可继续」（计划书 §5.3）。 */
    val firstDecoded: GalleryItemResult?
        get() = items.firstOrNull { it.isDecoded }

    fun itemOf(id: String): GalleryItemResult? = items.firstOrNull { it.id == id }

    companion object {
        val Empty: GalleryReport = GalleryReport(emptyList())
    }
}

/**
 * 逐张解码的编排（纯逻辑，[P] 是"加载出来的图"，生产里是 `Bitmap`，单测里可以是任意占位类型）。
 *
 * 三条硬约束（对应验收「单张失败不影响其余」）：
 * 1. **逐张串行**：一张一张来，解码器不并发，内存只压一张图（计划书 §5.3）；
 * 2. **失败隔离**：加载失败 → [GalleryOutcome.Unreadable]；主解码器抛异常 → 当空结果继续回落；
 *    兜底也失败 → [GalleryOutcome.NotFound]；任何一种都不会中断后面的图；
 * 3. **回落策略**：主解码器（ML Kit）**没解出码**才走 ZXing，解出了就不再多花一次耗时。
 */
class GalleryDecodeRunner<P>(
    private val load: suspend (GalleryInput) -> P?,
    private val primary: suspend (P) -> List<DecodedBarcode>,
    private val fallback: suspend (P) -> List<DecodedBarcode>,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    /** 逐张解码，返回与输入等长、同序的结果。 */
    suspend fun run(inputs: List<GalleryInput>): GalleryReport =
        GalleryReport(inputs.map { decodeOne(it) })

    private suspend fun decodeOne(input: GalleryInput): GalleryItemResult {
        val startedAt = clock()
        val payload = try {
            load(input)
        } catch (cancellation: CancellationException) {
            throw cancellation
        } catch (t: Throwable) {
            null
        }

        if (payload == null) {
            return GalleryItemResult(
                id = input.id,
                label = input.label,
                outcome = GalleryOutcome.Unreadable(UNREADABLE),
                elapsedMs = elapsedSince(startedAt),
            )
        }

        val primaryBarcodes = safeDecode { primary(payload) }
        val primaryPick = BarcodeSelector.largest(primaryBarcodes)
        val picked = primaryPick ?: BarcodeSelector.largest(safeDecode { fallback(payload) })
        val decoder = if (primaryPick != null) GalleryDecoderKind.PRIMARY else GalleryDecoderKind.FALLBACK
        val elapsedMs = elapsedSince(startedAt)

        val outcome = if (picked == null) {
            GalleryOutcome.NotFound
        } else {
            GalleryOutcome.Decoded(
                result = picked.toScanResult(source = ScanSource.GALLERY, elapsedMs = elapsedMs),
                decoder = decoder,
            )
        }
        return GalleryItemResult(input.id, input.label, outcome, elapsedMs)
    }

    private suspend fun safeDecode(block: suspend () -> List<DecodedBarcode>): List<DecodedBarcode> =
        try {
            block()
        } catch (cancellation: CancellationException) {
            throw cancellation
        } catch (t: Throwable) {
            emptyList()
        }

    private fun elapsedSince(startedAt: Long): Long = (clock() - startedAt).coerceAtLeast(0L)

    companion object {
        /** 图片读取失败的统一文案（计划书 §5.3「失败按『图片无法读取』处理，不崩」）。 */
        const val UNREADABLE: String = "图片无法读取"
    }
}
