package com.scope.scanner.data

import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanSource

/**
 * `scan_record` 一行的领域视图（结果页 / 历史页消费）。
 *
 * 与 [ScanRecordEntity] 分开：实体是存储细节（wire 字符串），领域对象用枚举，
 * UI 不需要知道 Room 的列名。
 */
data class ScanRecord(
    val id: Long,
    val createdAt: Long,
    /** 原始内容；「保留原文」关闭时是 `sha256:<hex>` 指纹。 */
    val raw: String,
    val url: String?,
    val format: String,
    val source: ScanSource,
    val profileId: String,
    val mode: BrowserMode,
    val opened: Boolean,
    val elapsedMs: Long?,
) {
    /** 列表展示文本：优先 URL，其次原文（原文可能只是哈希）。 */
    val displayText: String get() = url ?: raw

    /**
     * 「保留原文」是否开启：raw 不是 `sha256:<64 位小写 hex>` 指纹。
     *
     * 只按前缀判断会误伤「原文本身就以 sha256: 开头」的码；所以额外校验长度与 hex 形状。
     */
    val hasRawContent: Boolean
        get() {
            if (!raw.startsWith(ScanRecordStore.REDACTED_PREFIX)) return true
            val hex = raw.substring(ScanRecordStore.REDACTED_PREFIX.length)
            val looksLikeFingerprint = hex.length == 64 && hex.all { it in '0'..'9' || it in 'a'..'f' }
            return !looksLikeFingerprint
        }
}

/** 实体 → 领域；未知 wire 值按枚举自身兜底（[ScanSource.MANUAL] / [BrowserMode.Default]）。 */
internal fun ScanRecordEntity.toDomain(): ScanRecord = ScanRecord(
    id = id,
    createdAt = createdAt,
    raw = raw,
    url = url,
    format = format,
    source = ScanSource.fromWire(source),
    profileId = profileId,
    mode = BrowserMode.fromWire(mode),
    opened = opened,
    elapsedMs = elapsedMs,
)
