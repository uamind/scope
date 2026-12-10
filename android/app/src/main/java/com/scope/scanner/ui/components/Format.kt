package com.scope.scanner.ui.components

import com.scope.scanner.scan.ScanSource
import com.scope.scanner.scan.ScanUiState
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

private val RECORD_TIME_FORMATTER: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm", Locale.CHINA)

/** 记录时间：epoch millis → MM-dd HH:mm（minSdk 26 起可直接用 java.time）。 */
internal fun formatTimestamp(epochMillis: Long): String {
    if (epochMillis <= 0L) return "—"
    return runCatching {
        RECORD_TIME_FORMATTER.format(Instant.ofEpochMilli(epochMillis).atZone(ZoneId.systemDefault()))
    }.getOrDefault("—")
}

/** 解码耗时：0 / 负数（相册未计时）显示 —，否则 0.42s 这种格式。 */
internal fun formatElapsed(elapsedMs: Long): String =
    if (elapsedMs <= 0L) "—" else String.format(Locale.US, "%.2fs", elapsedMs / 1000.0)

/** 扫码来源的中文标签；wire 值本身不改（落库用 ScanSource.wire）。 */
internal fun ScanSource.displayLabel(): String = when (this) {
    ScanSource.CAMERA -> "相机"
    ScanSource.GALLERY -> "相册"
    ScanSource.MANUAL -> "手动"
}

/**
 * ScanCoordinator（t12）状态的提示文案。
 *
 * 扫一扫页只做展示：状态机是 t12 的唯一状态源，这里不复制任何迁移逻辑。
 */
internal fun ScanUiState.hintText(): String = when (this) {
    ScanUiState.Idle -> "相机未运行（t12 接入相机流）"
    ScanUiState.Previewing -> "对准二维码"
    ScanUiState.Analyzing -> "正在识别…"
    is ScanUiState.Found -> "已识别，等待确认"
    ScanUiState.Opening -> "正在打开…"
    ScanUiState.Done -> "已完成"
    is ScanUiState.Hints -> when (reason) {
        ScanUiState.HintReason.NO_CODE_IN_VIEW -> "没找到二维码，靠近一点或换个角度"
        ScanUiState.HintReason.UNSTABLE_DETECTION -> "画面不稳，请保持不动"
    }
    is ScanUiState.Error -> when (kind) {
        ScanUiState.ScanErrorKind.CAMERA_BUSY -> "相机被其他应用占用"
        ScanUiState.ScanErrorKind.CAMERA_DISABLED -> "相机被系统禁用"
        ScanUiState.ScanErrorKind.CAMERA_FAILURE -> "相机打开失败，可先用相册"
        ScanUiState.ScanErrorKind.DECODE_FAILURE -> "连续解码失败，请重试"
    }
}
