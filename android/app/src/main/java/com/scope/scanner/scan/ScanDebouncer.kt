package com.scope.scanner.scan

/**
 * 去抖：同一内容连续命中 [requiredHits] 帧才算真命中（计划书 §5.1「防误扫、防半张码」）。
 *
 * 「同一内容」的判定键由调用方给（生产用 `format + '\u0000' + raw`）：同一段文本但码制不同，
 * 视为不同内容——半张码被识别成另一种码制时不应该凑够两帧。
 *
 * 命中一次后停在阈值上，不会连续重复触发；内容变化会重新从 1 数起。
 */
class ScanDebouncer(
    private val requiredHits: Int = 2,
) {
    init {
        require(requiredHits >= 1) { "requiredHits 至少 1: $requiredHits" }
    }

    private var lastKey: String? = null
    private var hits: Int = 0
    private var emitted: Boolean = false

    /** 当前连续命中次数（只读，给日志/埋点用）。 */
    val consecutiveHits: Int get() = hits

    /**
     * 喂一帧的命中内容。
     *
     * @param key 内容指纹；空白内容按「未命中」处理。
     * @return 本次是否达到阈值——达到阈值的那一帧返回一次 true。
     */
    fun offer(key: String?): Boolean {
        if (key.isNullOrBlank()) {
            reset()
            return false
        }
        if (key != lastKey) {
            lastKey = key
            hits = 1
            emitted = false
        } else if (hits < requiredHits) {
            hits += 1
        }
        if (!emitted && hits >= requiredHits) {
            // 只在这一帧返回 true：同内容继续出现的帧不再重复触发（调用方可能已冻结画面）。
            emitted = true
            return true
        }
        return false
    }

    /** 未命中 / 内容变化以外的重置入口（暂停、重试、开新会话）。 */
    fun reset() {
        lastKey = null
        hits = 0
        emitted = false
    }

    companion object {
        /** 生产用的内容指纹：码制 + 原始文本。 */
        fun keyOf(barcode: DecodedBarcode): String = barcode.format + '\u0000' + barcode.raw
    }
}
