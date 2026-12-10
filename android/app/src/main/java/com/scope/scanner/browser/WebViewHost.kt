package com.scope.scanner.browser

/**
 * 内置 WebView 的编排层（计划书 §6.1–§6.3），**不依赖 Android API**。
 *
 * 与 Android 的边界是 [WebViewPort]：真实实现 [AndroidWebViewPort] 把调用转给 `WebView`，
 * 单测用记录型假实现断言调用顺序。这样「UA 必须在 loadUrl 之前」「注入必须在首屏之前」
 * 这两条时序约束才有可回归的测试，而不是只靠注释。
 *
 * ## 时序（改顺序就是 bug，见 WebViewHostTimingTest）
 * ```text
 * 1. applyConfig(config)          // 先定安全开关，任何时候都不该在加载后改
 * 2. setUserAgent(ua)             // §6.3-1：UA 必须在任何 load 之前；禁止先 load about:blank 再设
 * 3. setDocumentStartScript(js)   // §6.3-2：首屏脚本必须在 loadUrl 前注册；不支持则降级
 *    └─ 不支持 DOCUMENT_START_SCRIPT → evaluateOnPageStarted(js) + 日志标注「降级」
 * 4. loadUrl(url)                 // 只有 1–3 全部完成才开始加载
 * ```
 */
class WebViewHost(
    private val port: WebViewPort,
    /** 降级/异常的上报出口；默认丢给调用方（t17 接 Logcat）。 */
    private val log: (String) -> Unit = {},
) {

    /** 注入通道：document-start 优先，能力不足时退到 onPageStarted。 */
    enum class Injection {
        /** `WebViewCompat.addDocumentStartJavaScript`（androidx.webkit，推荐路径）。 */
        DOCUMENT_START,

        /** 降级：`onPageStarted + evaluateJavascript`，首屏可能有极短竞态（计划书 §6.2）。 */
        PAGE_STARTED_FALLBACK,

        /** 没有指纹可注入（只设 UA）。 */
        NONE,
    }

    /** 一次打开的参数。 */
    data class Page(
        /** 必须是 http(s)：非白名单协议连构造都不该走到这里。 */
        val url: String,
        /** 与 `settings.userAgentString` 同源的合成 UA。 */
        val userAgent: String,
        /** 指纹；null 表示只伪装 UA（例如指纹增强开关关闭）。 */
        val fingerprint: Fingerprint? = null,
        val config: WebViewConfig = WebViewConfig.Incognito,
    ) {
        /** 实际注入脚本（每次从指纹重建，保证与 UA 同源）。 */
        val script: String? get() = fingerprint?.let(FingerprintScript::build)
    }

    /** 打开结果，便于 UI 展示「当前是否降级」。 */
    data class Opened(
        val url: String,
        val userAgent: String,
        val injection: Injection,
        val scriptChars: Int,
    )

    /** 上一次打开的结果（t17 的诊断页用）。 */
    var lastOpened: Opened? = null
        private set

    /**
     * 按固定时序打开 [page]。
     *
     * @throws IllegalArgumentException URL 不是 http(s)（外部协议应走 `UrlPolicy` 外跳/只展示）。
     * @throws IllegalStateException 配置违反安全基线（[WebViewConfig.violations]）。
     */
    fun open(page: Page): Opened {
        require(UrlPolicy.isWebNavigable(page.url)) {
            "内置 WebView 只能打开 http(s)：\"${page.url}\"，非白名单协议请走 UrlPolicy 的分流"
        }
        val violations = page.config.violations()
        check(violations.isEmpty()) {
            "WebView 配置违反安全基线：$violations"
        }
        require(page.userAgent.isNotBlank()) { "userAgent 不能为空：先合成 UA 再打开页面" }

        // 1) 安全开关
        port.applyConfig(page.config)
        // 2) UA —— 必须在任何 load 之前（§6.3-1）
        port.setUserAgent(page.userAgent)
        // 3) 首屏注入 —— 必须在 loadUrl 之前（§6.3-2）
        val injection = installScript(page.script)
        // 4) 此时才允许开始加载
        port.loadUrl(page.url)

        val opened = Opened(page.url, page.userAgent, injection, page.script?.length ?: 0)
        lastOpened = opened
        return opened
    }

    /**
     * 换机型/换壳后重新加载同一页：只重设 UA 与脚本，然后 reload（不新建 WebView）。
     *
     * 顺序同样是「先 UA、再注入、最后 reload」——直接在旧 UA 上 reload 会带着旧 UA 发请求。
     */
    fun reloadWith(page: Page): Opened {
        require(UrlPolicy.isWebNavigable(page.url)) { "内置 WebView 只能加载 http(s)：\"${page.url}\"" }
        require(page.userAgent.isNotBlank()) { "userAgent 不能为空" }
        port.applyConfig(page.config)
        port.setUserAgent(page.userAgent)
        val injection = installScript(page.script)
        port.reload()
        val opened = Opened(page.url, page.userAgent, injection, page.script?.length ?: 0)
        lastOpened = opened
        return opened
    }

    /**
     * WebView 侧第二层拦截（§6.5 末段）：`shouldOverrideUrlLoading` 直接转发到这里。
     *
     * @return true 表示**拦下**（非 http(s)），调用方应把 [navigationDecision] 的结论交给 UI；
     *         false 表示放行。
     */
    fun shouldBlockNavigation(url: String?): Boolean {
        val decision = UrlPolicy.navigationDecision(url)
        if (decision != null) {
            // 脱敏：只写 scheme + host + 决策类型，不写 query/fragment（计划书 §8.3）
            log("blocked navigation: " + UrlRedaction.forLog(url) + " -> " + UrlRedaction.decisionKind(decision))
        }
        return decision != null
    }

    /** 导航拦截结论（null = 放行）。 */
    fun navigationDecision(url: String?): UrlDecision? = UrlPolicy.navigationDecision(url)

    fun stopLoading() = port.stopLoading()

    fun destroy() = port.destroy()

    private fun installScript(script: String?): Injection {
        if (script.isNullOrBlank()) return Injection.NONE
        return if (port.supportsDocumentStartScript) {
            port.setDocumentStartScript(script)
            Injection.DOCUMENT_START
        } else {
            // androidx.webkit 的 DOCUMENT_START_SCRIPT 在 Android 8–11 的老内核上可能不可用，
            // 降级到 onPageStarted 注入——代价是首屏极短竞态，页面本身不受影响（§6.2）。
            log("WebViewFeature.DOCUMENT_START_SCRIPT 不可用，降级为 onPageStarted 注入")
            port.evaluateOnPageStarted(script)
            Injection.PAGE_STARTED_FALLBACK
        }
    }
}

/**
 * WebView 的最小适配面（[AndroidWebViewPort] 是唯一真实实现）。
 *
 * 拆出来是为了让时序在 JVM 单测里可断言：假实现记录调用顺序，不需要 Robolectric/真机。
 */
interface WebViewPort {

    /** `WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)`。 */
    val supportsDocumentStartScript: Boolean

    /** 把 [config] 映射到 `WebSettings`（含 CacheMode / CookieManager 处理）。 */
    fun applyConfig(config: WebViewConfig)

    /** `settings.userAgentString = ua`；必须早于任何导航。 */
    fun setUserAgent(userAgent: String)

    /** `WebViewCompat.addDocumentStartJavaScript`。 */
    fun setDocumentStartScript(script: String)

    /** 降级通道：记录脚本，在 `onPageStarted` 里 `evaluateJavascript`。 */
    fun evaluateOnPageStarted(script: String)

    fun loadUrl(url: String)

    fun reload()

    fun stopLoading()

    fun destroy()
}
