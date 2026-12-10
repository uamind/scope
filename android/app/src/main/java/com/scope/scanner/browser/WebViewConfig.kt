package com.scope.scanner.browser

/** `WebSettings.mixedContentMode` 的纯 Kotlin 映射（Android 侧再转成 `WebSettings.MIXED_CONTENT_*`）。 */
enum class MixedContentMode { ALWAYS_ALLOW, COMPATIBILITY, NEVER_ALLOW }

/** `WebSettings.cacheMode` 的纯 Kotlin 映射（无痕默认不读缓存）。 */
enum class CacheMode { DEFAULT, NO_CACHE }

/**
 * 内置 WebView 的全部安全/行为开关（计划书 §6.1 逐项定死）。
 *
 * 纯数据 + [violations] 自检：Android 侧的 `WebSettings` 映射在 [AndroidWebViewPort]，
 * 单测只需要断言这份配置，不用起 Robolectric。
 */
data class WebViewConfig(
    /** 落地页基本都是 SPA：JS 必须开。 */
    val javaScriptEnabled: Boolean = true,
    val domStorageEnabled: Boolean = true,
    /** 防本地文件读取（计划书 §6.1）。 */
    val allowFileAccess: Boolean = false,
    val allowContentAccess: Boolean = false,
    /** 防 file 域跨域。 */
    val allowFileAccessFromFileUrls: Boolean = false,
    val allowUniversalAccessFromFileUrls: Boolean = false,
    /** 混合内容一律不放行。 */
    val mixedContentMode: MixedContentMode = MixedContentMode.NEVER_ALLOW,
    /** 新窗口一律同 WebView 打开。 */
    val supportMultipleWindows: Boolean = false,
    val safeBrowsingEnabled: Boolean = true,
    /** 视频落地页自动播（计划书 §6.1）。 */
    val mediaPlaybackRequiresUserGesture: Boolean = false,
    /** 唯一 JS 通道用不到：永远不要 `addJavascriptInterface`。 */
    val javaScriptInterfaceEnabled: Boolean = false,
    /** 无痕：扫码是「一次性会话」（计划书 §6.1 缓存行）。 */
    val incognito: Boolean = true,
    val acceptCookies: Boolean = false,
    val acceptThirdPartyCookies: Boolean = false,
    val cacheMode: CacheMode = CacheMode.NO_CACHE,
    /** 每次打开前清一次缓存/存储，避免上一次会话残留。 */
    val clearCacheOnOpen: Boolean = true,
) {

    /**
     * 安全基线自检：返回空列表表示这份配置可以上生产。
     *
     * [WebViewHost.open] 会直接拒绝带违规项的配置——配置是代码写死的，出现违规说明有人改错了，
     * 不该静默降级。
     */
    fun violations(): List<String> = buildList {
        if (javaScriptInterfaceEnabled) add("javaScriptInterface: 必须禁用 addJavascriptInterface（§6.1）")
        if (allowFileAccess) add("allowFileAccess: 必须 false（§6.1）")
        if (allowContentAccess) add("allowContentAccess: 必须 false（§6.1）")
        if (allowFileAccessFromFileUrls) add("allowFileAccessFromFileUrls: 必须 false（§6.1）")
        if (allowUniversalAccessFromFileUrls) add("allowUniversalAccessFromFileUrls: 必须 false（§6.1）")
        if (mixedContentMode != MixedContentMode.NEVER_ALLOW) {
            add("mixedContentMode: 必须 NEVER_ALLOW（§6.1）")
        }
        if (supportMultipleWindows) add("supportMultipleWindows: 必须 false（§6.1）")
        if (incognito && acceptThirdPartyCookies) add("incognito 模式下第三方 Cookie 必须关闭（§6.1）")
        if (incognito && acceptCookies) add("incognito 模式下 Cookie 必须关闭（§6.1）")
        if (incognito && cacheMode != CacheMode.NO_CACHE) add("incognito 模式下缓存必须是 NO_CACHE（§6.1）")
    }

    companion object {
        /** 默认发布配置：无痕 + 全部安全项收紧。 */
        val Incognito: WebViewConfig = WebViewConfig()

        /** 非无痕（保留 Cookie 的站内会话）；安全项与 [Incognito] 完全一致。 */
        val Persistent: WebViewConfig = WebViewConfig(
            incognito = false,
            acceptCookies = true,
            cacheMode = CacheMode.DEFAULT,
            clearCacheOnOpen = false,
        )

        /** 按设置里的 `incognito` 开关取配置。 */
        fun forIncognito(incognito: Boolean): WebViewConfig = if (incognito) Incognito else Persistent
    }
}
