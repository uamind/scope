package com.scope.scanner.browser

import android.annotation.SuppressLint
import android.graphics.Bitmap
import android.os.Build
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.ScriptHandler
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature

/**
 * [WebViewPort] 的真实实现：把编排层的调用翻译成 WebView API（计划书 §6.1）。
 *
 * 约束（与单测 `BrowserSourceGuardTest` 对应）：
 * - **绝不**调用 `addJavascriptInterface`：本项目没有需要 JS 桥的功能；
 * - 文件/内容访问、混合内容、多窗口全部收紧；
 * - 无痕模式关 Cookie、清缓存，退出时 `loadUrl("about:blank")` 再 `destroy()`。
 *
 * 所有方法都在主线程调用（`WebView` 的硬约束，调用方用 Compose `AndroidView` 保证）。
 */
class AndroidWebViewPort(
    private val webView: WebView,
    /** `addDocumentStartJavaScript` 的生效来源；`*` = 全部来源（含 about:blank）。 */
    private val allowedOriginRules: Set<String> = setOf("*"),
    /** 非 http(s) 导航被拦下时回调，交给 UI 决定二次确认/只展示。 */
    private val onBlockedNavigation: (UrlDecision) -> Unit = {},
    /** 加载进度（0–100），t17 的进度条用。 */
    private val onProgress: (Int) -> Unit = {},
    private val log: (String) -> Unit = {},
) : WebViewPort {

    private var fallbackScript: String? = null
    private var scriptHandler: ScriptHandler? = null

    /** 最近一次应用过的配置，便于诊断/测试。 */
    var appliedConfig: WebViewConfig? = null
        private set

    init {
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest,
            ): Boolean {
                val url = request.url?.toString()
                // 第二层拦截（§6.5 末段）：非 http(s) 一律不让 WebView 自己处理
                if (UrlPolicy.isWebNavigable(url)) return false
                val decision = UrlPolicy.navigationDecision(url)
                if (decision != null) {
                    // 只打 scheme+host 与决策类型：URL 的 query/fragment 属于敏感内容（§8.3）
                    log(
                        "blocked navigation: " + UrlRedaction.forLog(url) +
                            " -> " + UrlRedaction.decisionKind(decision),
                    )
                    onBlockedNavigation(decision)
                }
                return true
            }

            override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
                // 降级通道：内核不支持 document-start 时，在首屏开始处尽量早地注入
                fallbackScript?.let { script ->
                    view.evaluateJavascript(script, null)
                }
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView, newProgress: Int) {
                onProgress(newProgress)
            }
        }
    }

    override val supportsDocumentStartScript: Boolean
        get() = WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)

    /** 把安全配置映射到 `WebSettings`（逐项对应计划书 §6.1 的表）。 */
    @SuppressLint("SetJavaScriptEnabled")
    override fun applyConfig(config: WebViewConfig) {
        val settings = webView.settings
        settings.javaScriptEnabled = config.javaScriptEnabled
        settings.domStorageEnabled = config.domStorageEnabled
        settings.allowFileAccess = config.allowFileAccess
        settings.allowContentAccess = config.allowContentAccess
        settings.allowFileAccessFromFileURLs = config.allowFileAccessFromFileUrls
        settings.allowUniversalAccessFromFileURLs = config.allowUniversalAccessFromFileUrls
        settings.mixedContentMode = when (config.mixedContentMode) {
            MixedContentMode.ALWAYS_ALLOW -> WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            MixedContentMode.COMPATIBILITY -> WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            MixedContentMode.NEVER_ALLOW -> WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }
        settings.setSupportMultipleWindows(config.supportMultipleWindows)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            settings.safeBrowsingEnabled = config.safeBrowsingEnabled
        }
        settings.mediaPlaybackRequiresUserGesture = config.mediaPlaybackRequiresUserGesture
        settings.cacheMode = when (config.cacheMode) {
            CacheMode.DEFAULT -> WebSettings.LOAD_DEFAULT
            CacheMode.NO_CACHE -> WebSettings.LOAD_NO_CACHE
        }

        // Cookie：无痕会话关掉全部 Cookie，并清掉可能残留的会话 Cookie
        val cookies = CookieManager.getInstance()
        cookies.setAcceptCookie(config.acceptCookies)
        cookies.setAcceptThirdPartyCookies(webView, config.acceptThirdPartyCookies)
        if (!config.acceptCookies) {
            cookies.removeAllCookies(null)
            cookies.flush()
        }

        if (config.clearCacheOnOpen) {
            webView.clearCache(true)
            webView.clearFormData()
            webView.clearHistory()
        }
        appliedConfig = config
    }

    /** §6.3-1：`settings.userAgentString` 必须早于 `loadUrl`。 */
    override fun setUserAgent(userAgent: String) {
        webView.settings.userAgentString = userAgent
    }

    /** document-start 注入（androidx.webkit 1.9+）。重复注册前先移除旧的，避免叠加两套指纹。 */
    override fun setDocumentStartScript(script: String) {
        scriptHandler?.remove()
        scriptHandler = WebViewCompat.addDocumentStartJavaScript(webView, script, allowedOriginRules)
        fallbackScript = null
    }

    /** 降级通道：只在 `onPageStarted` 里 `evaluateJavascript`。 */
    override fun evaluateOnPageStarted(script: String) {
        scriptHandler?.remove()
        scriptHandler = null
        fallbackScript = script
    }

    override fun loadUrl(url: String) {
        webView.loadUrl(url)
    }

    override fun reload() {
        webView.reload()
    }

    override fun stopLoading() {
        webView.stopLoading()
    }

    override fun destroy() {
        scriptHandler?.remove()
        scriptHandler = null
        fallbackScript = null
        webView.stopLoading()
        webView.loadUrl("about:blank")
        webView.clearHistory()
        webView.removeAllViews()
        webView.destroy()
    }
}
