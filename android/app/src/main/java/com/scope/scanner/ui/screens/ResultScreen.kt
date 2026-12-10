package com.scope.scanner.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.browser.ScopeWebView
import com.scope.scanner.browser.UrlDecision
import com.scope.scanner.browser.UrlPolicy
import com.scope.scanner.browser.WebViewConfig
import com.scope.scanner.browser.WebViewHost
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.ui.components.EmptyHint
import com.scope.scanner.ui.components.KeyValueRow
import com.scope.scanner.ui.components.ScopeGlyph
import com.scope.scanner.ui.components.ScopeGlyphIcon
import com.scope.scanner.ui.components.ScopeHeader
import com.scope.scanner.ui.components.StatusPill
import com.scope.scanner.ui.components.StatusTone
import com.scope.scanner.ui.components.displayLabel
import com.scope.scanner.ui.components.formatElapsed
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.UaPreviewUi

/**
 * 04 结果 / 打开（计划书 §7.2 页面 04）——真实打开链路（t16 WebView + t17 接线）。
 *
 * 页面完全由 [ScanResult] 驱动（URL / 来源 / 码制 / 耗时 / 命中帧缩略图），分流只信 t16 的
 * [UrlPolicy]，UI 不自己解析协议：
 * - [UrlDecision.OpenInternal] → 「打开链接」：先设 UA 再 loadUrl（[WebViewHost.Page]），
 *   WebView 区域内展示进度条，UA 与指纹都来自当前机型快照（[ScopeUiState.profile] / [ScopeUiState.webFingerprint]）；
 * - [UrlDecision.OpenExternal] → 二次确认后交给系统（tel / sms / mailto / weixin …）；
 * - [UrlDecision.ShowOnly] → 只展示与复制，不执行（javascript/file/content/intent/data、纯文本、超长）。
 *
 * 复制走系统剪贴板，不写任何文件；「再扫一次」清空结果并回扫一扫（计划书 §7.5 返回栈：
 * 结果页返回是首页，不是扫一扫）。
 */
@Composable
fun ResultScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    val result = uiState.lastResult
    val decision = remember(result?.raw) { result?.let { UrlPolicy.classify(it.raw) } }
    val ua = (uiState.profile.ua as? UaPreviewUi.Ready)?.ua
    val context = LocalContext.current

    var openedUrl by rememberSaveable(result?.raw) { mutableStateOf<String?>(null) }
    // http 明文目标：确认前不加载（known-limits L15）；取消时既不开页面也不写 opened
    var pendingCleartextUrl by rememberSaveable(result?.raw) { mutableStateOf<String?>(null) }
    var confirmExternal by rememberSaveable(result?.raw) { mutableStateOf(false) }
    var externalError by rememberSaveable(result?.raw) { mutableStateOf<String?>(null) }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        ScopeHeader(
            title = "扫码结果",
            subtitle = result?.let {
                it.source.displayLabel() + " · " + it.format + " · 耗时 " + formatElapsed(it.elapsedMs)
            },
            trailing = {
                if (result != null && openedUrl == null) {
                    TextButton(onClick = actions.resetResult) {
                        Text("清除")
                    }
                }
            },
        )

        when {
            result == null -> EmptyResultBlock(actions = actions)

            openedUrl != null -> {
                WebViewPane(
                    url = openedUrl.orEmpty(),
                    userAgent = ua,
                    fingerprint = uiState.webFingerprint,
                    incognito = uiState.settings.incognito,
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth(),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedButton(
                        onClick = { openedUrl = null },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("关闭页面")
                    }
                    OutlinedButton(
                        onClick = {
                            openedUrl = null
                            actions.resetResult()
                            actions.navigate(ScopeDestination.SCAN)
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("再扫一次")
                    }
                }
            }

            else -> {
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    ThumbnailStrip(jpeg = result.thumbnailJpeg)
                    UrlBar(result = result, decision = decision)
                    MetaCard(result = result, uiState = uiState)
                    DecisionNote(decision = decision, userAgentReady = ua != null)
                    if (externalError != null) {
                        Text(
                            text = externalError.orEmpty(),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.error,
                        )
                    }
                }

                ActionsRow(
                    result = result,
                    decision = decision,
                    userAgentReady = ua != null,
                    onOpenInternal = { internal ->
                        if (internal.requiresConfirm) {
                            pendingCleartextUrl = internal.url
                        } else {
                            actions.markResultOpened()
                            openedUrl = internal.url
                        }
                    },
                    onConfirmExternal = { confirmExternal = true },
                )

                OutlinedButton(
                    onClick = {
                        openedUrl = null
                        actions.resetResult()
                        actions.navigate(ScopeDestination.SCAN)
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("再扫一次")
                }
            }
        }
    }

    if (pendingCleartextUrl != null) {
        AlertDialog(
            onDismissRequest = { pendingCleartextUrl = null },
            title = { Text("明文连接，继续打开？") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "该目标是 http 明文连接：页面内容可能被中间人读取、篡改或劫持（known-limits L15）。" +
                            "只在确认目标可信时继续；https 页面仍走系统证书校验。",
                    )
                    Text(
                        text = pendingCleartextUrl.orEmpty(),
                        style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val url = pendingCleartextUrl
                        pendingCleartextUrl = null
                        if (url != null) {
                            actions.markResultOpened()
                            openedUrl = url
                        }
                    },
                ) {
                    Text("仍要打开")
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingCleartextUrl = null }) {
                    Text("取消")
                }
            },
        )
    }

    val external = decision as? UrlDecision.OpenExternal
    if (confirmExternal && external != null) {
        AlertDialog(
            onDismissRequest = { confirmExternal = false },
            title = { Text("离开应用打开？") },
            text = {
                Text(
                    "这是一个非 http(s) 链接（" + external.target.name.lowercase() +
                        "），确认后交给系统处理：\n" + external.uri,
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmExternal = false
                        val launched = runCatching {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW, Uri.parse(external.uri))
                                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                            )
                        }.isSuccess
                        if (launched) {
                            actions.markResultOpened()
                        } else {
                            externalError = "系统里没有能打开 " + external.uri + " 的应用"
                        }
                    },
                ) {
                    Text("交给系统")
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmExternal = false }) {
                    Text("取消")
                }
            },
        )
    }
}

@Composable
private fun EmptyResultBlock(actions: ScopeActions) {
    EmptyHint(
        text = "还没有扫码结果。去扫一扫，或从相册选一张二维码图片。",
        glyph = ScopeGlyph.RESULT,
    )
    Button(
        onClick = { actions.navigate(ScopeDestination.SCAN) },
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text("去扫码")
    }
}

/** 命中帧缩略图（t12 的 ImageAnalyzer 产出，JPEG；没有就不占位）。 */
@Composable
private fun ThumbnailStrip(jpeg: ByteArray?) {
    if (jpeg == null) return
    val bitmap = remember(jpeg) {
        runCatching { BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) }.getOrNull()
    }
    if (bitmap == null) return
    Image(
        bitmap = bitmap.asImageBitmap(),
        contentDescription = "命中帧缩略图",
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(max = 180.dp)
            .clip(MaterialTheme.shapes.medium),
        contentScale = ContentScale.Fit,
    )
}

/** URL 栏：显示分流后的 URL（纯文本显示原文），右侧是分流结论胶囊。 */
@Composable
private fun UrlBar(result: ScanResult, decision: UrlDecision?) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = MaterialTheme.shapes.small,
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            ScopeGlyphIcon(
                glyph = if (decision is UrlDecision.OpenInternal) ScopeGlyph.LOCK else ScopeGlyph.RESULT,
                modifier = Modifier.size(16.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                text = when (decision) {
                    is UrlDecision.OpenInternal -> decision.url
                    else -> result.displayText()
                },
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
            StatusPill(text = decision.label(), tone = decision.tone())
        }
    }
}

/** 机型 / 模式 / 网络 / 来源 / 码制 / 耗时：字段全部来自 ScanResult 与当前预设。 */
@Composable
private fun MetaCard(result: ScanResult, uiState: ScopeUiState) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface,
        shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
            KeyValueRow("机型", uiState.profile.displayName + " · " + uiState.profile.osLabel)
            KeyValueRow("浏览器模式", uiState.settings.mode.displayName + " 内置浏览器")
            KeyValueRow("网络类型", uiState.settings.netType + "（UA 同步）", mono = true)
            KeyValueRow("来源", result.source.displayLabel())
            KeyValueRow("码制", result.format, mono = true)
            KeyValueRow("耗时", formatElapsed(result.elapsedMs), mono = true)
        }
    }
}

/** 分流说明 + UA 就绪情况：不打开时也要说清「为什么不能打开」。 */
@Composable
private fun DecisionNote(decision: UrlDecision?, userAgentReady: Boolean) {
    val text = when (decision) {
        is UrlDecision.OpenInternal -> when {
            !userAgentReady -> "UA 还没合成完成：等首页机型数据就绪后再打开，避免裸 UA 暴露。"
            decision.requiresConfirm ->
                "这是 http 明文连接：加载前会再确认一次（known-limits L15），https 页面走系统证书校验。"
            decision.schemeCompleted -> "内容没有 scheme，已按 https 补全；打开前会先设置预设 UA 与指纹。"
            else -> "将在内置 WebView 里打开：先应用预设 UA 与指纹，再 loadUrl。"
        }
        is UrlDecision.OpenExternal -> "非 http(s) 协议（" + decision.target.name.lowercase() +
            "）：确认后交给系统，应用内不执行。"
        is UrlDecision.ShowOnly -> when (decision.reason) {
            UrlDecision.Reason.PLAIN_TEXT -> "纯文本 / 条码内容：只展示与复制，不会打开。"
            UrlDecision.Reason.UNSAFE_SCHEME -> "危险协议（javascript / file / intent / data 等）：只展示与复制。"
            UrlDecision.Reason.TOO_LONG -> "内容超过 " + ScanResult.MAX_AUTO_OPEN_CHARS + " 字符：只展示与复制。"
            UrlDecision.Reason.MALFORMED -> "内容无法解析成链接：只展示与复制。"
        }
        null -> "还没有结果。"
    }
    Text(
        text = text,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

/** 主操作行：打开 / 复制。 */
@Composable
private fun ActionsRow(
    result: ScanResult,
    decision: UrlDecision?,
    userAgentReady: Boolean,
    onOpenInternal: (UrlDecision.OpenInternal) -> Unit,
    onConfirmExternal: () -> Unit,
) {
    val context = LocalContext.current
    val clipboard = remember(context) {
        context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
    }
    val internal = decision as? UrlDecision.OpenInternal
    val external = decision as? UrlDecision.OpenExternal
    val label = when {
        internal != null -> "打开链接"
        external != null -> "交给系统打开"
        else -> "不可打开"
    }
    val enabled = (internal != null && userAgentReady) || external != null

    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Button(
            onClick = {
                when {
                    internal != null -> onOpenInternal(internal)
                    external != null -> onConfirmExternal()
                }
            },
            enabled = enabled,
            modifier = Modifier.weight(1f),
        ) {
            Text(label)
        }
        OutlinedButton(
            onClick = { clipboard?.setPrimaryClip(ClipData.newPlainText("SCOPE", result.raw)) },
        ) {
            Text("复制")
        }
    }
}

/** 内置 WebView 区域：进度条 + 页面 + 一行状态（UA 覆写 / 指纹是否注入）。 */
@Composable
private fun WebViewPane(
    url: String,
    userAgent: String?,
    fingerprint: Fingerprint?,
    incognito: Boolean,
    modifier: Modifier = Modifier,
) {
    if (userAgent == null) {
        Box(modifier = modifier, contentAlignment = Alignment.Center) {
            EmptyHint(text = "UA 未就绪，暂不能打开页面。")
        }
        return
    }
    var progress by remember(url) { mutableIntStateOf(0) }
    val page = remember(url, userAgent, fingerprint, incognito) {
        WebViewHost.Page(
            url = url,
            userAgent = userAgent,
            fingerprint = fingerprint,
            config = WebViewConfig.forIncognito(incognito),
        )
    }
    Surface(
        modifier = modifier,
        color = MaterialTheme.colorScheme.surface,
        shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(modifier = Modifier.fillMaxSize()) {
            LinearProgressIndicator(
                progress = { (progress.coerceIn(0, 100)) / 100f },
                modifier = Modifier.fillMaxWidth(),
            )
            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                ScopeWebView(
                    page = page,
                    modifier = Modifier.fillMaxSize(),
                    onProgress = { value -> progress = value },
                )
            }
            Text(
                text = "UA 已覆写 · " + if (fingerprint != null) "指纹已注入" else "仅 UA（机型缺屏幕/WebGL 数据）",
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

private fun UrlDecision?.label(): String = when (this) {
    is UrlDecision.OpenInternal -> when {
        requiresConfirm -> "明文 · 需确认"
        schemeCompleted -> "已补全"
        else -> "https"
    }
    is UrlDecision.OpenExternal -> "外跳"
    is UrlDecision.ShowOnly -> "只读"
    null -> "—"
}

private fun UrlDecision?.tone(): StatusTone = when (this) {
    is UrlDecision.OpenInternal -> if (requiresConfirm) StatusTone.WARNING else StatusTone.SUCCESS
    is UrlDecision.OpenExternal -> StatusTone.WARNING
    is UrlDecision.ShowOnly -> StatusTone.NEUTRAL
    null -> StatusTone.NEUTRAL
}
