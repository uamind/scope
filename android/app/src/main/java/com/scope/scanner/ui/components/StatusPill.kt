package com.scope.scanner.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.Box
import com.scope.scanner.ui.theme.ScopeColors

/** 状态色语义（成功 / 警告 / 失败 / 信息 / 中性）。 */
enum class StatusTone {
    SUCCESS,
    WARNING,
    DANGER,
    INFO,
    NEUTRAL,
}

/**
 * 全局状态胶囊（计划书 §7.4 组件清单 StatusPill）。
 *
 * 颜色来自 tokens 生成的 [ScopeColors] 调色板（soft 底 + 强色文字），
 * 不出现任何写死的色值；圆角用 MaterialTheme.shapes.extraSmall。
 */
@Composable
fun StatusPill(
    text: String,
    modifier: Modifier = Modifier,
    tone: StatusTone = StatusTone.NEUTRAL,
) {
    val palette = ScopeColors.palette
    val background = when (tone) {
        StatusTone.SUCCESS -> palette.successSoft
        StatusTone.WARNING -> palette.warningSoft
        StatusTone.DANGER -> palette.dangerSoft
        StatusTone.INFO -> palette.infoSoft
        StatusTone.NEUTRAL -> palette.neutralSoft
    }
    val content = when (tone) {
        StatusTone.SUCCESS -> palette.success
        StatusTone.WARNING -> palette.warning
        StatusTone.DANGER -> palette.danger
        StatusTone.INFO -> palette.info
        StatusTone.NEUTRAL -> palette.neutral
    }
    Box(
        modifier = modifier
            .clip(MaterialTheme.shapes.extraSmall)
            .background(background)
            .padding(horizontal = 8.dp, vertical = 2.dp),
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.labelSmall,
            color = content,
        )
    }
}
