package com.scope.scanner.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.scope.scanner.ui.state.ProfileSummary
import com.scope.scanner.ui.state.SpecUiState
import com.scope.scanner.ui.state.UaPreviewUi

/**
 * 首页预设卡（计划书 §7.4 ProfileCard）：机型 + 系统 + 模式 + 网络 + UA 摘要。
 *
 * 三种状态都在卡里表达，不把「加载中」画成假机型：
 * - 加载中：名称占位 + 细进度条；
 * - 失败：状态胶囊变「不可用」+ 错误码 + 重试；
 * - 就绪：机型 / 系统 / 硬件 + 当前模式合成出的 UA（同一组设置只合成一次，不会每帧变）。
 *
 * 颜色全部走 MaterialTheme / tokens 状态色，没有字面色值。
 */
@Composable
fun ProfileCard(
    profile: ProfileSummary,
    spec: SpecUiState,
    onOpen: () -> Unit,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val shape = MaterialTheme.shapes.medium
    Surface(
        modifier = modifier
            .fillMaxWidth()
            .clip(shape)
            .clickable(onClick = onOpen),
        color = MaterialTheme.colorScheme.surface,
        shape = shape,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.primaryContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = profile.displayName.take(2),
                        style = MaterialTheme.typography.titleSmall,
                        color = MaterialTheme.colorScheme.onPrimaryContainer,
                    )
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = profile.displayName,
                        style = MaterialTheme.typography.titleMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    val subtitle = profile.subtitle
                    if (subtitle.isNotBlank()) {
                        Text(
                            text = subtitle,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                StatusPill(text = spec.statusLabel(), tone = spec.statusTone())
            }

            UaSummaryLine(ua = profile.ua)

            if (spec.isFailed) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = spec.errorMessage ?: "机型库读取失败",
                        modifier = Modifier.weight(1f),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                    TextButton(onClick = onRetry) {
                        Text("重试")
                    }
                }
            }

            if (spec.isLoading) {
                LinearProgressIndicator(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(2.dp),
                )
            }
        }
    }
}

/** UA 摘要行：就绪显示真实 UA，其余状态说清原因（不显示假 UA）。 */
@Composable
private fun UaSummaryLine(ua: UaPreviewUi, modifier: Modifier = Modifier) {
    val style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace)
    when (ua) {
        is UaPreviewUi.Ready -> Text(
            text = ua.ua,
            modifier = modifier,
            style = style,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        is UaPreviewUi.Failed -> Text(
            text = "UA 摘要不可用 · " + ua.code,
            modifier = modifier,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.error,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        UaPreviewUi.Loading, UaPreviewUi.Idle -> Text(
            text = "UA 摘要合成中…",
            modifier = modifier,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

private fun SpecUiState.statusLabel(): String = when {
    isLoading -> "加载中"
    isFailed -> "不可用"
    else -> "就绪"
}

private fun SpecUiState.statusTone(): StatusTone = when {
    isLoading -> StatusTone.INFO
    isFailed -> StatusTone.WARNING
    else -> StatusTone.SUCCESS
}
