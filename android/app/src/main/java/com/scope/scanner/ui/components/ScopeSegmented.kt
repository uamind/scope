package com.scope.scanner.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.scope.scanner.data.ThemeMode
import com.scope.scanner.profile.BrowserMode

/**
 * 通用分段选择器（计划书 §7.4 ModeSegmented / ThemeSegmented 的骨架实现）。
 *
 * 不用 Material3 的 SegmentedButton：它在当前版本仍是实验 API，
 * 而这里只需要「一排可点标签 + 选中态」。选中底 = colorScheme.primary，未选 = surfaceVariant，
 * 全部来自 MaterialTheme。
 */
@Composable
fun ScopeSegmented(
    options: List<String>,
    selectedIndex: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
    /** 可选的逐项语义标签（测试用；不传则不加标签）。 */
    itemTestTags: List<String>? = null,
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = MaterialTheme.shapes.small,
    ) {
        Row(
            modifier = Modifier
                .padding(3.dp)
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(3.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            options.forEachIndexed { index, label ->
                val selected = index == selectedIndex
                val background = if (selected) {
                    MaterialTheme.colorScheme.primary
                } else {
                    MaterialTheme.colorScheme.surfaceVariant
                }
                val content = if (selected) {
                    MaterialTheme.colorScheme.onPrimary
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                }
                val itemTag = itemTestTags?.getOrNull(index)
                Box(
                    modifier = Modifier
                        .clip(MaterialTheme.shapes.extraSmall)
                        .background(background)
                        .then(if (itemTag != null) Modifier.testTag(itemTag) else Modifier)
                        .selectable(
                            selected = selected,
                            role = Role.Tab,
                            onClick = { onSelect(index) },
                        )
                        .padding(horizontal = 14.dp, vertical = 8.dp),
                ) {
                    Text(
                        text = label,
                        style = MaterialTheme.typography.labelLarge,
                        color = content,
                    )
                }
            }
        }
    }
}

/** 四/五段浏览器壳模式切换（首页与预设页共用，计划书 §7.4）。 */
@Composable
fun ModeSegmented(
    selected: BrowserMode,
    onSelect: (BrowserMode) -> Unit,
    modifier: Modifier = Modifier,
) {
    val modes = BrowserMode.entries
    ScopeSegmented(
        options = modes.map { it.displayName },
        selectedIndex = modes.indexOf(selected).coerceAtLeast(0),
        onSelect = { index -> modes.getOrNull(index)?.let(onSelect) },
        modifier = modifier,
    )
}

/** 外观三态（跟随系统 / 浅色 / 深色），设置页使用（计划书 §7.2 页面 06）。 */
@Composable
fun ThemeSegmented(
    selected: ThemeMode,
    onSelect: (ThemeMode) -> Unit,
    modifier: Modifier = Modifier,
) {
    val modes = ThemeMode.entries
    ScopeSegmented(
        options = modes.map { mode ->
            when (mode) {
                ThemeMode.SYSTEM -> "跟随系统"
                ThemeMode.LIGHT -> "浅色"
                ThemeMode.DARK -> "深色"
            }
        },
        selectedIndex = modes.indexOf(selected).coerceAtLeast(0),
        onSelect = { index -> modes.getOrNull(index)?.let(onSelect) },
        modifier = modifier,
    )
}
