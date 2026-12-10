package com.scope.scanner.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.scope.scanner.ui.components.EmptyHint
import com.scope.scanner.ui.components.ModeSegmented
import com.scope.scanner.ui.components.ScopeGlyph
import com.scope.scanner.ui.components.ScopeGlyphIcon
import com.scope.scanner.ui.components.ScopeHeader
import com.scope.scanner.ui.components.SectionLabel
import com.scope.scanner.ui.components.StatusPill
import com.scope.scanner.ui.components.StatusTone
import com.scope.scanner.ui.state.DeviceOption
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.SpecUiState
import com.scope.scanner.ui.state.UaPreviewUi

/**
 * 05 机型与模式（计划书 §7.2 页面 05）。
 *
 * 真实数据接线（t15）：
 * - 列表来自规格快照（t8 的 SpecRepository → UaCatalog，种子 24 / 远端 671 机型），带搜索与单选；
 * - 点一行只更新 [ScopeUiState.pendingUa]（该机型的 UA 预览），「保存」才写进设置；
 * - 加载 / 空 / 失败三态齐全：失败可重试，搜索无结果不当作「机型库为空」；
 * - UA 摘要预览是 t11 的 UaComposer 真合成的，切机型就能看出差异。
 *
 * 离开页面时丢弃未保存的选择（DisposableEffect），避免下次进来看到旧高亮。
 */
@Composable
fun PresetScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    val spec = uiState.spec

    DisposableEffect(Unit) {
        onDispose { actions.clearDevicePreview() }
    }

    // 模式切换后，预览也要跟着换（同一个机型 × 另一个壳 = 另一条 UA）。
    LaunchedEffect(uiState.pendingDeviceId, uiState.settings.mode) {
        uiState.pendingDeviceId?.let(actions.previewDevice)
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        ScopeHeader(
            title = "机型与模式",
            subtitle = spec.summaryLine(),
            onBack = actions.back,
        )

        OutlinedTextField(
            value = uiState.deviceQuery,
            onValueChange = actions.setDeviceQuery,
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            placeholder = { Text("搜索机型 / 厂商") },
            leadingIcon = {
                ScopeGlyphIcon(
                    glyph = ScopeGlyph.SEARCH,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            },
            trailingIcon = {
                if (spec.isReady) {
                    Text(
                        text = uiState.filteredDevices.size.toString(),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            },
        )

        ModeSegmented(
            selected = uiState.settings.mode,
            onSelect = actions.selectMode,
        )

        Surface(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            color = MaterialTheme.colorScheme.surface,
            shape = MaterialTheme.shapes.medium,
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        ) {
            when {
                spec.isLoading -> Box(
                    modifier = Modifier.fillMaxSize(),
                    contentAlignment = Alignment.Center,
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(24.dp))
                }

                spec.isFailed -> Column(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(16.dp),
                    verticalArrangement = Arrangement.Center,
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    EmptyHint(
                        text = spec.errorMessage ?: "机型库读取失败",
                        glyph = ScopeGlyph.DEVICE,
                    )
                    TextButton(onClick = actions.retrySpec) {
                        Text("重试")
                    }
                }

                uiState.filteredDevices.isEmpty() -> Box(
                    modifier = Modifier.fillMaxSize(),
                    contentAlignment = Alignment.Center,
                ) {
                    EmptyHint(
                        text = if (uiState.deviceQuery.isBlank()) {
                            "当前快照里没有机型"
                        } else {
                            "没有匹配「" + uiState.deviceQuery.trim() + "」的机型"
                        },
                        glyph = ScopeGlyph.DEVICE,
                    )
                }

                else -> Column(
                    modifier = Modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .padding(vertical = 4.dp),
                ) {
                    uiState.filteredDevices.forEach { option ->
                        DeviceRow(
                            option = option,
                            selected = option.profileId == uiState.selectedDeviceId,
                            saved = option.profileId == uiState.settings.profileId,
                            onSelect = actions.previewDevice,
                        )
                    }
                }
            }
        }

        UaPreviewPanel(ua = uiState.pendingUa)

        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = pickHint(uiState),
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Button(
                onClick = {
                    actions.saveDeviceSelection()
                    actions.back()
                },
                enabled = uiState.pendingDeviceId != null,
                modifier = Modifier.testTag(SAVE_DEVICE_TAG),
            ) {
                Text("保存")
            }
        }
    }
}

/** 保存按钮的语义标签（导航/接线测试用）。 */
internal const val SAVE_DEVICE_TAG: String = "preset_save"

@Composable
private fun DeviceRow(
    option: DeviceOption,
    selected: Boolean,
    saved: Boolean,
    onSelect: (String) -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .selectable(
                selected = selected,
                role = Role.RadioButton,
                onClick = { onSelect(option.profileId) },
            )
            .padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        RadioButton(
            selected = selected,
            onClick = { onSelect(option.profileId) },
        )
        Column(modifier = Modifier.weight(1f)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = option.displayName,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (saved) {
                    StatusPill(text = "当前", tone = StatusTone.INFO)
                }
            }
            Text(
                text = option.subtitle,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

/** 预设页底部的 UA 摘要预览（点一行就换一条 UA）。 */
@Composable
private fun UaPreviewPanel(ua: UaPreviewUi) {
    SectionLabel("UA 摘要预览")
    val mono = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace)
    when (ua) {
        is UaPreviewUi.Ready -> Text(
            text = ua.ua,
            style = mono,
            color = MaterialTheme.colorScheme.onSurface,
            maxLines = 3,
            overflow = TextOverflow.Ellipsis,
        )
        is UaPreviewUi.Failed -> Text(
            text = "不可用 · " + ua.code + "：" + ua.message,
            style = mono,
            color = MaterialTheme.colorScheme.error,
            maxLines = 3,
            overflow = TextOverflow.Ellipsis,
        )
        UaPreviewUi.Loading -> Text(
            text = "合成中…",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        UaPreviewUi.Idle -> Text(
            text = "点一行机型，查看该机型 × 当前模式的 UA",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

private fun pickHint(uiState: ScopeUiState): String {
    val pending = uiState.pendingDeviceId
    return when {
        pending == null -> "选一个机型后保存；下次打开生效"
        pending == uiState.settings.profileId -> "与当前机型相同"
        else -> "保存后生效（UA 摘要已按新机型合成）"
    }
}

/** 页头副标题：加载中 / 失败 / 就绪（条数 + 数据版本 + 来源）。 */
private fun SpecUiState.summaryLine(): String = when {
    isLoading -> "机型库加载中…"
    isFailed -> "机型库读取失败"
    else -> "机型库 " + modelCount + " 条 · " + (dataVersion ?: "—") + " · " + sourceLabel
}
