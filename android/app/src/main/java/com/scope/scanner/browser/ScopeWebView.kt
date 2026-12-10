package com.scope.scanner.browser

import android.webkit.WebView
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView

/**
 * 结果页「打开」用的 WebView 容器（t17 直接放这个即可）。
 *
 * 时序由 [WebViewHost.open] 保证：`applyConfig → setUserAgent → 注入 → loadUrl`，
 * 这个 Composable 只负责把 WebView 建出来、把回调接上、销毁时收尾。
 *
 * 同一次页面（url+UA+指纹）不会重复加载；三者任一变化就重建 WebView（无痕语义：一个 URL 一个会话）。
 */
@Composable
fun ScopeWebView(
    page: WebViewHost.Page,
    modifier: Modifier = Modifier,
    onBlockedNavigation: (UrlDecision) -> Unit = {},
    onProgress: (Int) -> Unit = {},
    onOpened: (WebViewHost.Opened) -> Unit = {},
    log: (String) -> Unit = {},
) {
    val blocked = rememberUpdatedState(onBlockedNavigation)
    val progress = rememberUpdatedState(onProgress)
    val opened = rememberUpdatedState(onOpened)
    val logger = rememberUpdatedState(log)

    key(page.url, page.userAgent, page.fingerprint) {
        val holder = remember(page) { arrayOfNulls<Any>(2) }
        AndroidView(
            modifier = modifier,
            factory = { context ->
                val webView = WebView(context)
                val port = AndroidWebViewPort(
                    webView = webView,
                    onBlockedNavigation = { decision -> blocked.value(decision) },
                    onProgress = { percent -> progress.value(percent) },
                    log = { message -> logger.value(message) },
                )
                val host = WebViewHost(port, log = { message -> logger.value(message) })
                holder[0] = host
                holder[1] = port
                opened.value(host.open(page))
                webView
            },
            onRelease = { webView ->
                (holder[0] as? WebViewHost)?.destroy()
                webView.removeAllViews()
            },
        )
        DisposableEffect(page) {
            onDispose {
                (holder[0] as? WebViewHost)?.destroy()
            }
        }
    }
}
