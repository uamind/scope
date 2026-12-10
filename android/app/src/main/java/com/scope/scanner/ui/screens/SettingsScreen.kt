package com.scope.scanner.ui.screens

import android.os.Build
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.pm.PackageInfoCompat
import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.data.ProxyMode
import com.scope.scanner.ui.components.KeyValueRow
import com.scope.scanner.ui.components.ScopeGlyph
import com.scope.scanner.ui.components.ScopeHeader
import com.scope.scanner.ui.components.ScopeSegmented
import com.scope.scanner.ui.components.SectionLabel
import com.scope.scanner.ui.components.StatusPill
import com.scope.scanner.ui.components.StatusTone
import com.scope.scanner.ui.components.ThemeSegmented
import com.scope.scanner.ui.components.formatTimestamp
import com.scope.scanner.ui.state.ProxyDraft
import com.scope.scanner.ui.state.ProxyTestUi
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.SpecUpdateUi

/**
 * 06 设置（计划书 §7.2 页面 06）。
 *
 * 真实状态接线（t15）：
 * - 外观三态直接写 DataStore（SettingsStore）并驱动 ScopeTheme；
 * - 扫码开关 / 无痕 / 保留原文同样落盘，冷启动由 ScopeRoot 回灌；
 * - 新增「数据」组：数据版本、机型库条数、来源（种子 / 远端是否验签）、上次检查时间、检查更新；
 * - 检查更新的三种结果（已最新 / 已更新 / 失败）都有明确文案，失败带错误码，可再次点。
 *
 * 颜色全部来自 MaterialTheme / tokens，没有字面色值。
 */
@Composable
fun SettingsScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        ScopeHeader(
            title = "设置",
            subtitle = "外观 · 扫码 · 浏览器 · 代理 · 数据 · 关于",
        )

        SectionLabel("外观")
        SettingsGroup {
            ThemeSegmented(
                selected = uiState.settings.theme,
                onSelect = actions.selectTheme,
                modifier = Modifier.padding(10.dp),
            )
        }

        SectionLabel("扫码")
        SettingsGroup {
            SwitchRow(
                title = "打开即扫",
                subtitle = "冷启动直接进扫一扫",
                checked = uiState.settings.autoScan,
                onCheckedChange = actions.setAutoScan,
            )
            SettingsDivider()
            SwitchRow(
                title = "命中震动",
                checked = uiState.settings.vibrate,
                onCheckedChange = actions.setVibrate,
            )
            SettingsDivider()
            SwitchRow(
                title = "命中提示音",
                checked = uiState.settings.sound,
                onCheckedChange = actions.setSound,
            )
        }

        SectionLabel("浏览器")
        SettingsGroup {
            SwitchRow(
                title = "无痕会话",
                subtitle = "不落本地记录",
                checked = uiState.settings.incognito,
                onCheckedChange = actions.setIncognito,
            )
            SettingsDivider()
            SwitchRow(
                title = "保留原文",
                subtitle = "关闭后只存 URL 与哈希",
                checked = uiState.settings.keepRaw,
                onCheckedChange = actions.setKeepRaw,
            )
            SettingsDivider()
            LinkRow(
                title = "清除 Cookie 与缓存",
                value = "立即清除",
                onClick = actions.clearCookies,
            )
        }

        SectionLabel("代理")
        SettingsGroup {
            ProxyGroup(uiState = uiState, actions = actions)
        }

        SectionLabel("数据")
        SettingsGroup {
            Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                KeyValueRow(label = "数据版本", value = uiState.spec.dataVersion ?: "—", mono = true)
                KeyValueRow(
                    label = "机型库",
                    value = if (uiState.spec.isReady) uiState.spec.modelCount.toString() + " 台" else "—",
                    mono = true,
                )
                KeyValueRow(label = "数据来源", value = uiState.spec.sourceLabel)
                KeyValueRow(
                    label = "数据源",
                    value = if (uiState.spec.configured) "已配置" else "未配置",
                )
                KeyValueRow(label = "信任公钥", value = uiState.spec.trustKeysLabel)
                KeyValueRow(
                    label = "上次检查",
                    value = uiState.settings.lastSpecCheckAt?.let { formatTimestamp(it) } ?: "从未",
                    mono = true,
                )
            }
            if (uiState.spec.configuration.trustFailures.isNotEmpty()) {
                Text(
                    text = "公钥加载失败：" + uiState.spec.configuration.trustFailures.joinToString("；"),
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
            SettingsDivider()
            UpdateRow(
                update = uiState.spec.update,
                specError = uiState.spec.errorMessage,
                enabled = uiState.spec.canCheckForUpdate,
                disabledReason = uiState.spec.checkDisabledReason,
                onCheck = actions.checkUpdate,
            )
        }

        SectionLabel("关于")
        SettingsGroup {
            Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                KeyValueRow(label = "版本", value = rememberVersionLabel(), mono = true)
                KeyValueRow(label = "ABI", value = Build.SUPPORTED_ABIS.firstOrNull() ?: "—", mono = true)
            }
        }

        Text(
            text = "SCOPE 巡界 · 单 Activity + Compose；图像只在本机解码，规格数据按 manifest 校验后落盘。",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/**
 * 「检查更新」行：按钮式整行可点，右侧是当前进度 / 结果；失败时下方给错误码与原因。
 *
 * 更新进行中不可重复点（[SpecUpdateUi.Checking]），避免并发拉 manifest。
 */
@Composable
private fun UpdateRow(
    update: SpecUpdateUi,
    specError: String?,
    enabled: Boolean,
    disabledReason: String?,
    onCheck: () -> Unit,
) {
    val checking = update is SpecUpdateUi.Checking
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = enabled && !checking, onClick = onCheck)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = "检查更新",
            modifier = Modifier.weight(1f),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurface,
        )
        when {
            !enabled -> Text(
                text = "不可用",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            update is SpecUpdateUi.Idle -> Text(
                text = if (specError != null) "重试" else "立即检查",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
            )
            update is SpecUpdateUi.Checking -> Text(
                text = "检查中…",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            update is SpecUpdateUi.UpToDate -> StatusPill(text = "已是最新", tone = StatusTone.SUCCESS)
            update is SpecUpdateUi.Updated -> StatusPill(
                text = "已更新 " + update.dataVersion,
                tone = StatusTone.SUCCESS,
            )
            update is SpecUpdateUi.Failed -> StatusPill(
                text = "失败 · " + update.code,
                tone = StatusTone.DANGER,
            )
        }
    }
    if (!enabled && disabledReason != null) {
        Text(
            text = disabledReason,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    if (update is SpecUpdateUi.Failed) {
        Text(
            text = update.message,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.error,
        )
    }
}

/** 设置分组卡：surface 底 + outlineVariant 描边，颜色全部来自 MaterialTheme。 */
@Composable
private fun SettingsGroup(content: @Composable ColumnScope.() -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface,
        shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(content = content)
    }
}

@Composable
private fun SettingsDivider() {
    HorizontalDivider(
        modifier = Modifier.padding(horizontal = 12.dp),
        color = MaterialTheme.colorScheme.outlineVariant,
    )
}

@Composable
private fun SwitchRow(
    title: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    subtitle: String? = null,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurface,
            )
            if (subtitle != null) {
                Text(
                    text = subtitle,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}

@Composable
private fun LinkRow(
    title: String,
    value: String,
    onClick: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = title,
            modifier = Modifier.weight(1f),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurface,
        )
        Text(
            text = value,
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.primary,
        )
    }
}

/** 版本号从 PackageManager 读（不依赖 BuildConfig，AGP 8 默认关闭 buildConfig 生成）。 */
@Composable
private fun rememberVersionLabel(): String {
    val context = LocalContext.current
    return remember(context) {
        runCatching {
            val info = context.packageManager.getPackageInfo(context.packageName, 0)
            val code = PackageInfoCompat.getLongVersionCode(info)
            info.versionName.toString() + " (" + code + ")"
        }.getOrDefault("—")
    }
}

/** 代理输入框 / 按钮的语义标签（Robolectric 用例按标签定位，不依赖文案）。 */
internal const val PROXY_HOST_TAG: String = "proxy_host"
internal const val PROXY_PORT_TAG: String = "proxy_port"
internal const val PROXY_USERNAME_TAG: String = "proxy_username"
internal const val PROXY_PASSWORD_TAG: String = "proxy_password"
internal const val PROXY_MODE_OFF_TAG: String = "proxy_mode_off"
internal const val PROXY_MODE_HTTP_TAG: String = "proxy_mode_http"
internal const val PROXY_MODE_SOCKS_TAG: String = "proxy_mode_socks5"
internal const val PROXY_TEST_TAG: String = "proxy_test"
internal const val PROXY_SAVE_TAG: String = "proxy_save"

/**
 * 代理组（t28）：模式三态 + 主机/端口 + 用户名/密码 + 仅 Wi-Fi + 测试连接 + 当前生效状态。
 *
 * 校验规则只来自 t26 的 ProxyConfig.validate()（本页只把结论映射到字段）；
 * 生效状态与平台限制只来自 t27 的 ProxyStatus.message()（API<29 / 认证代理 / 失败都不重写文案）。
 * 草稿与已保存配置分开：输入过程中不落盘，点「保存」且校验通过才写 SettingsStore。
 */
@Composable
private fun ProxyGroup(uiState: ScopeUiState, actions: ScopeActions) {
    val saved = uiState.settings.proxy
    // 已保存配置变化时重置草稿（保存成功后自然回到「已保存」状态）
    var draft by remember(saved) { mutableStateOf(ProxyDraft.from(saved)) }
    val errors = draft.fieldErrors()

    Column(
        modifier = Modifier.padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        ScopeSegmented(
            options = listOf("关闭", "HTTP", "SOCKS5"),
            selectedIndex = ProxyMode.entries.indexOf(draft.mode).coerceAtLeast(0),
            onSelect = { index ->
                val mode = ProxyMode.entries.getOrNull(index)
                if (mode != null) draft = draft.copy(mode = mode)
            },
            itemTestTags = listOf(PROXY_MODE_OFF_TAG, PROXY_MODE_HTTP_TAG, PROXY_MODE_SOCKS_TAG),
        )

        if (draft.mode != ProxyMode.OFF) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = draft.host,
                    onValueChange = { draft = draft.copy(host = it) },
                    modifier = Modifier
                        .weight(2f)
                        .testTag(PROXY_HOST_TAG),
                    label = { Text("主机") },
                    singleLine = true,
                    isError = errors.hostError != null,
                )
                OutlinedTextField(
                    value = draft.portText,
                    onValueChange = { draft = draft.copy(portText = it) },
                    modifier = Modifier
                        .weight(1f)
                        .testTag(PROXY_PORT_TAG),
                    label = { Text("端口") },
                    singleLine = true,
                    isError = errors.portError != null,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                )
            }
            FieldError(errors.hostError)
            FieldError(errors.portError)

            OutlinedTextField(
                value = draft.username,
                onValueChange = { draft = draft.copy(username = it) },
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag(PROXY_USERNAME_TAG),
                label = { Text("用户名（可选）") },
                singleLine = true,
                isError = errors.credentialError != null,
            )
            OutlinedTextField(
                value = draft.password,
                onValueChange = { draft = draft.copy(password = it) },
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag(PROXY_PASSWORD_TAG),
                label = { Text("密码（可选）") },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                isError = errors.credentialError != null,
            )
            FieldError(errors.credentialError)

            SwitchRow(
                title = "仅 Wi-Fi",
                subtitle = "切到移动网络时暂停使用代理",
                checked = draft.wifiOnly,
                onCheckedChange = { draft = draft.copy(wifiOnly = it) },
            )
        }

        ProxyStatusBlock(enabled = saved.isEnabled, status = uiState.proxyStatus)

        ProxyTestRow(test = uiState.proxyTest, enabled = draft.mode != ProxyMode.OFF) {
            actions.testProxy(draft)
        }

        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "保存后已打开的页面需要重载才会使用新代理",
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Button(
                onClick = { actions.saveProxy(draft) },
                enabled = draft.isValid,
                modifier = Modifier.testTag(PROXY_SAVE_TAG),
            ) {
                Text("保存")
            }
        }
    }
}

/**
 * 当前生效状态：文案直接取 t27 的 ProxyStatus.message()（API<29 / 认证代理 / 失败都由它解释）；
 * 关闭代理时这里写「直连」，不依赖平台能力。
 */
@Composable
private fun ProxyStatusBlock(enabled: Boolean, status: ProxyStatus?) {
    val headline = when {
        !enabled -> "直连：未使用代理"
        status != null -> status.message()
        else -> "已保存，尚未应用"
    }
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = MaterialTheme.shapes.small,
    ) {
        Column(
            modifier = Modifier.padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(
                text = "当前生效状态",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = headline,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurface,
            )
            if (enabled && status != null && status.requiresReload()) {
                Text(
                    text = "· 代理是进程级设置：已打开的页面需要重新加载才会走新的网络路径。",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/** 测试连接：按钮 + 三态结果（检测中 / 成功+耗时 / 失败+稳定码），说明来自 ProxyTester（已脱敏）。 */
@Composable
private fun ProxyTestRow(test: ProxyTestUi, enabled: Boolean, onTest: () -> Unit) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Button(
            onClick = onTest,
            enabled = enabled,
            modifier = Modifier.testTag(PROXY_TEST_TAG),
        ) {
            Text(if (test == ProxyTestUi.Testing) "检测中…" else "测试连接")
        }
        when (test) {
            ProxyTestUi.Idle -> Text(
                text = "经代理请求一次探针地址",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            ProxyTestUi.Testing -> Text(
                text = "检测中…",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            is ProxyTestUi.Success -> StatusPill(
                text = "连接成功 · " + test.elapsedMs + " ms",
                tone = StatusTone.SUCCESS,
            )
            is ProxyTestUi.Failure -> StatusPill(
                text = "失败 · " + test.code,
                tone = StatusTone.DANGER,
            )
        }
    }
    when (test) {
        is ProxyTestUi.Success -> Text(
            text = test.message,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        is ProxyTestUi.Failure -> Text(
            text = test.message,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.error,
        )
        ProxyTestUi.Idle, ProxyTestUi.Testing -> Unit
    }
}

/** 字段级错误（就地显示在输入框下方）。 */
@Composable
private fun FieldError(message: String?) {
    if (message == null) return
    Text(
        text = message,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.error,
    )
}
