package com.scope.scanner.scan

/**
 * 扫码来源（计划书 §8.1 `scan_record.source`）。
 *
 * [wire] 是落库字符串，与 Room 表 `source TEXT` 对齐；改名会破坏历史数据，禁止修改。
 */
enum class ScanSource(val wire: String) {
    /** CameraX 实时相机。 */
    CAMERA("camera"),

    /** 相册选图（Photo Picker / ACTION_OPEN_DOCUMENT）。 */
    GALLERY("gallery"),

    /** 手动输入或粘贴。 */
    MANUAL("manual"),
    ;

    companion object {
        /** 未知值按 [MANUAL] 处理（旧库升级兜底）。 */
        fun fromWire(value: String?): ScanSource =
            entries.firstOrNull { it.wire == value } ?: MANUAL
    }
}
