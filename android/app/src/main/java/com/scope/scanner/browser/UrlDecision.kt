package com.scope.scanner.browser

/**
 * 扫码内容的分流结论（计划书 §6.5 协议白名单）。
 *
 * 由 `UrlPolicy`（t16）产出，UI 只按分支渲染，不允许自己再解析 URL：
 * - [OpenInternal] → 内置 WebView 打开（先设 UA 再 loadUrl）；
 * - [OpenExternal] → 二次确认后交给系统（浏览器/微信/拨号/邮件/短信）；
 * - [ShowOnly] → 只展示 + 复制，绝不执行（javascript/file/content/intent/data、纯文本、超长）。
 */
sealed interface UrlDecision {

    /** 原始输入，UI 展示与复制都用它。 */
    val raw: String

    /** 可直接在内置 WebView 打开。 */
    data class OpenInternal(
        override val raw: String,
        /** 规范化后的 http(s) URL。 */
        val url: String,
        /** 原始内容无 scheme、已自动补 `https://`（结果页要提示，计划书 §6.5）。 */
        val schemeCompleted: Boolean = false,
        /**
         * 是否是**明文 http** 目标：为 true 时结果页必须二次确认后才 loadUrl。
         *
         * 依据 [docs/android/known-limits.md L15]：http 页面内容可被中间人读取/篡改，
         * 只应在用户主动扫码且确认目标可信后打开；https 走系统证书校验，不需要确认。
         */
        val requiresConfirm: Boolean = false,
    ) : UrlDecision

    /** 需要二次确认后交给系统处理。 */
    data class OpenExternal(
        override val raw: String,
        /** 交给 `Intent` 的 uri，例如 `tel:10086` / `weixin://`。 */
        val uri: String,
        val target: ExternalTarget,
        /** 默认 true；危险或不常见协议必须确认。 */
        val requiresConfirm: Boolean = true,
    ) : UrlDecision

    /** 只展示与复制，不执行。 */
    data class ShowOnly(
        override val raw: String,
        val reason: Reason,
    ) : UrlDecision

    enum class ExternalTarget {
        SYSTEM_BROWSER,
        WECHAT,
        DIALER,
        MAIL,
        SMS,
    }

    enum class Reason {
        /** 纯文本 / 条码内容，不是 URL。 */
        PLAIN_TEXT,

        /** `javascript:` / `file:` / `content:` / `intent:` / `data:`。 */
        UNSAFE_SCHEME,

        /** 超过 `ScanResult.MAX_AUTO_OPEN_CHARS`。 */
        TOO_LONG,

        /** 解析失败或空内容。 */
        MALFORMED,
    }
}
