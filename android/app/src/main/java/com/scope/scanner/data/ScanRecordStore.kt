package com.scope.scanner.data

import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanResult
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map

/**
 * 扫码记录的读写入口（t17 结果页 / 历史页用）。
 *
 * 隐私边界（计划书 §8.2）：
 * - 只接收 [ScanResult]（文本 + 元数据），没有任何位图 / 文件 / 剪贴板参数；
 * - `incognito=true` 时**完全不落库**（返回 null），调用方无需自己判断；
 * - `keepRaw=false` 时 raw 列只存 `sha256:<hex>`，仍可去重但不含原文。
 */
class ScanRecordStore(
    private val dao: ScanRecordDao,
    private val clock: () -> Long = System::currentTimeMillis,
    /** 最多保留多少条，超出按时间淘汰最旧的（默认 1000，见计划书 §8.1 的容量考量）。 */
    private val maxRecords: Int = DEFAULT_MAX_RECORDS,
) {

    init {
        require(maxRecords >= 1) { "maxRecords 必须 ≥ 1（实际 " + maxRecords + "）" }
    }

    /** 最近记录流（写库自动刷新）。 */
    fun observeRecent(limit: Int = DEFAULT_RECENT_LIMIT): Flow<List<ScanRecord>> =
        dao.observeRecent(limit.coerceAtLeast(1)).map { rows -> rows.map(ScanRecordEntity::toDomain) }

    /**
     * 落一条记录。
     *
     * @return 新记录 id；无痕模式下返回 null（没有写库）。
     */
    suspend fun record(
        result: ScanResult,
        profileId: String,
        mode: BrowserMode,
        incognito: Boolean = false,
        keepRaw: Boolean = true,
    ): Long? {
        if (incognito) return null
        val createdAt = result.scannedAt.takeIf { it > 0L } ?: clock()
        val id = dao.insert(
            ScanRecordEntity(
                createdAt = createdAt,
                raw = storedRaw(result.raw, keepRaw),
                url = result.url,
                format = result.format,
                source = result.source.wire,
                profileId = profileId,
                mode = mode.wire,
                opened = false,
                elapsedMs = result.elapsedMs.takeIf { it >= 0L },
            ),
        )
        dao.trim(maxRecords)
        return id
    }

    /** 标记已打开；返回是否命中。 */
    suspend fun markOpened(id: Long): Boolean = dao.markOpened(id) > 0

    suspend fun delete(id: Long): Boolean = dao.deleteById(id) > 0

    suspend fun clear(): Int = dao.clear()

    suspend fun count(): Int = dao.count()

    companion object {
        const val DEFAULT_RECENT_LIMIT: Int = 50
        const val DEFAULT_MAX_RECORDS: Int = 1000

        /** 「不保留原文」时 raw 列的前缀；后面是 sha256 hex。 */
        const val REDACTED_PREFIX: String = "sha256:"

        /** 计算 raw 列实际落盘值。 */
        fun storedRaw(raw: String, keepRaw: Boolean): String =
            if (keepRaw) raw else REDACTED_PREFIX + Hashing.sha256Hex(raw)
    }
}
