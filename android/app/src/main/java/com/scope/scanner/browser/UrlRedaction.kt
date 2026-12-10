package com.scope.scanner.browser

/**
 * 日志脱敏（计划书 §8.3：日志不打原始 URL 的 query/fragment）。
 *
 * 被拦截的导航、打开失败等场景会把 URL 送进 logcat；release 包里这些日志仍然可达
 * （adb logcat / 崩溃上报自动附带的日志尾巴），所以**只允许写 scheme + host**，
 * 连 path 都不写——扫码结果里的短链、带 token 的落地页参数都可能出现在这两段里。
 */
object UrlRedaction {

    /** 不含 host 时（无 scheme、解析失败）统一的占位，避免回落到原文。 */
    private const val OPAQUE = "(opaque)"

    /**
     * 把 URL 压成 scheme://host[:port]（http(s)）或 scheme:（其他协议）。
     *
     * 处理顺序：
     * 1. 空值 → (empty)
     * 2. 有 scheme：http(s) 取 authority（去掉 userinfo、path、query、fragment）；其他协议只留 scheme:
     * 3. 无 scheme → (opaque)（原文可能是纯文本、条码内容，绝不外泄）
     */
    fun forLog(url: String?): String {
        if (url.isNullOrBlank()) return "(empty)"
        val text = url.trim()
        val scheme = UrlPolicy.schemeOf(text) ?: return OPAQUE
        if (scheme != "http" && scheme != "https") {
            // javascript: / data: / intent: 的冒号后面就是 payload，一个字都不打
            return "$scheme:"
        }
        if (!UrlPolicy.hasAuthority(text)) return "$scheme:$OPAQUE"
        val authority = text
            .substringAfter(':')
            .removePrefix("//")
            .substringBefore('/')
            .substringBefore('?')
            .substringBefore('#')
            .substringAfterLast('@') // 去掉 user:password@
        return if (authority.isBlank()) "$scheme:$OPAQUE" else "$scheme://$authority"
    }

    /**
     * 决策类型（不含任何 URL 内容）。
     *
     * UrlDecision 的 toString() 里带 raw（原始内容），**不能直接往日志里丢**。
     */
    fun decisionKind(decision: UrlDecision?): String = when (decision) {
        null -> "none"
        is UrlDecision.OpenInternal -> "open_internal"
        is UrlDecision.OpenExternal -> "open_external:" + decision.target.name
        is UrlDecision.ShowOnly -> "show_only:" + decision.reason.name
    }
}
