package com.scope.scanner.data

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/**
 * Room 表 `scan_record`（计划书 §8.1 的字段逐个对齐）。
 *
 * 只存扫码结果的文本侧信息：**不存相机帧、相册原图、剪贴板**（§8.2）。
 * `raw` 在「保留原文」关闭时存 `sha256:<hex>` 指纹而不是内容（见 [ScanRecordStore.storedRaw]）。
 *
 * v2 相对 v1（计划书表结构）只多了 `created_at` 索引：历史页按时间倒序取最近 N 条。
 */
@Entity(
    tableName = "scan_record",
    indices = [Index(value = ["created_at"], name = "index_scan_record_created_at")],
)
data class ScanRecordEntity(
    @PrimaryKey(autoGenerate = true)
    @ColumnInfo(name = "id")
    val id: Long = 0L,
    /** 扫码完成时间（epoch millis）。 */
    @ColumnInfo(name = "created_at")
    val createdAt: Long,
    /** 原始内容；关闭「保留原文」时为 `sha256:<hex>`。 */
    @ColumnInfo(name = "raw")
    val raw: String,
    /** 规范化后的 http(s) 地址；非 URL 为 null。 */
    @ColumnInfo(name = "url")
    val url: String? = null,
    /** 码制原值：QR_CODE / EAN_13 / TEXT ... */
    @ColumnInfo(name = "format")
    val format: String,
    /** 来源 wire 值：camera / gallery / manual（[com.scope.scanner.scan.ScanSource]）。 */
    @ColumnInfo(name = "source")
    val source: String,
    /** 落库时的机型主键 `<platform>:<manufacturer>:<model>`。 */
    @ColumnInfo(name = "profile_id")
    val profileId: String,
    /** 落库时的壳模式 wire 值。 */
    @ColumnInfo(name = "mode")
    val mode: String,
    /** 是否点开过结果（结果页/历史页的状态 pill）。 */
    @ColumnInfo(name = "opened", defaultValue = "0")
    val opened: Boolean = false,
    /** 解码耗时（毫秒）；未知为 null。 */
    @ColumnInfo(name = "elapsed_ms")
    val elapsedMs: Long? = null,
)
