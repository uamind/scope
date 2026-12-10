package com.scope.scanner.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.scope.scanner.ui.components.EmptyHint
import com.scope.scanner.ui.components.ModeSegmented
import com.scope.scanner.ui.components.ProfileCard
import com.scope.scanner.ui.components.ScopeGlyph
import com.scope.scanner.ui.components.ScopeGlyphIcon
import com.scope.scanner.ui.components.ScopeHeader
import com.scope.scanner.ui.components.SectionLabel
import com.scope.scanner.ui.components.StatusPill
import com.scope.scanner.ui.components.StatusTone
import com.scope.scanner.ui.components.displayLabel
import com.scope.scanner.ui.components.formatTimestamp
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.state.RecentRecord
import com.scope.scanner.ui.state.RecentStatus
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState

/**
 * 01 首页 · 就绪（计划书 §7.2 页面 01）。
 *
 * 内容顺序对齐设计稿：预设卡 → 模式切换 → 单一主 CTA → 相册次 CTA → 最近 3 条。
 * 所有颜色/字体/圆角都来自 MaterialTheme（ColorScheme / Typography / Shapes），
 * 这里没有任何 Color(...) 字面量（由 NoHardcodedColorTest 守着）。
 */
@Composable
fun HomeScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        ScopeHeader(
            title = "扫码访问",
            subtitle = "预设机型与浏览器模式，打开即扫",
            trailing = {
                TextButton(onClick = { actions.navigate(ScopeDestination.SETTINGS) }) {
                    Text("设置")
                }
            },
        )

        ProfileCard(
            profile = uiState.profile,
            spec = uiState.spec,
            onOpen = { actions.navigate(ScopeDestination.PRESET) },
            onRetry = actions.retrySpec,
            modifier = Modifier.testTag(PROFILE_CARD_TAG),
        )

        SectionLabel("浏览器模式")
        ModeSegmented(
            selected = uiState.settings.mode,
            onSelect = actions.selectMode,
        )

        Button(
            onClick = { actions.navigate(ScopeDestination.SCAN) },
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 56.dp),
        ) {
            ScopeGlyphIcon(ScopeGlyph.SCAN, Modifier.size(20.dp))
            Spacer(Modifier.size(8.dp))
            Column {
                Text(text = "开始扫码", style = MaterialTheme.typography.titleMedium)
                Text(
                    text = uiState.settings.mode.displayName +
                        " · " + uiState.profile.displayName +
                        " · " + uiState.settings.netType,
                    style = MaterialTheme.typography.labelSmall,
                )
            }
        }

        OutlinedButton(
            onClick = { actions.navigate(ScopeDestination.GALLERY) },
            modifier = Modifier.fillMaxWidth(),
        ) {
            ScopeGlyphIcon(ScopeGlyph.GALLERY, Modifier.size(18.dp))
            Spacer(Modifier.size(8.dp))
            Text("从相册选择二维码")
        }

        RecentSection(uiState = uiState, actions = actions)
    }
}

/** 首页预设卡的语义标签（导航测试点它进「机型与模式」）。 */
internal const val PROFILE_CARD_TAG: String = "profile_card"

@Composable
private fun RecentSection(uiState: ScopeUiState, actions: ScopeActions) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = "最近",
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.titleMedium,
            )
            if (uiState.recent.isNotEmpty()) {
                TextButton(onClick = { actions.navigate(ScopeDestination.RESULT) }) {
                    Text("查看全部")
                }
                TextButton(onClick = actions.clearRecent) {
                    Text("清空")
                }
            }
        }
        if (uiState.recent.isEmpty()) {
            EmptyHint(
                text = "还没有扫码记录。扫码或从相册选图后会出现在这里。",
                glyph = ScopeGlyph.GLOBE,
            )
        } else {
            uiState.recentOnHome.forEach { record -> RecentRow(record) }
        }
    }
}

@Composable
private fun RecentRow(record: RecentRecord) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface,
        shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            ScopeGlyphIcon(ScopeGlyph.GLOBE, Modifier.size(18.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = record.text,
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = record.source.displayLabel() + " · " + formatTimestamp(record.at),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            StatusPill(text = record.status.label, tone = record.status.tone())
        }
    }
}

private fun RecentStatus.tone(): StatusTone = when (this) {
    RecentStatus.OPENED -> StatusTone.SUCCESS
    RecentStatus.RECOGNIZED -> StatusTone.NEUTRAL
    RecentStatus.NOT_OPENED -> StatusTone.WARNING
}
