package com.scope.scanner.browser

import com.scope.scanner.scan.ScanResult

/**
 * 扫码内容的协议分流（计划书 §6.5 全表）。
 *
 * 纯 Kotlin，不碰 Android API：UI（t17）只按 [UrlDecision] 分支渲染，WebView（[WebViewHost]）
 * 用 [isWebNavigable] / [navigationDecision] 做第二层拦截。所有判断集中在这里，别处不许再解析 URL。
 *
 * 分流顺序（先命中先返回，避免长 payload 被当成 URL）：
 * 1. 空白 → [UrlDecision.Reason.MALFORMED]
 * 2. 危险协议（javascript/file/content/intent/data/blob/about/chrome/vbscript）→ UNSAFE_SCHEME
 * 3. 超长（> [ScanResult.MAX_AUTO_OPEN_CHARS]）→ TOO_LONG
 * 4. http(s) → [UrlDecision.OpenInternal]
 * 5. tel/mailto/sms → 二次确认外跳；weixin → 二次确认外跳
 * 6. 无 scheme 但像域名 → 补 `https://` 后按 URL 处理
 * 7. 其余 → [UrlDecision.Reason.PLAIN_TEXT]
 */
object UrlPolicy {

    /** 只展示、绝不执行的协议（计划书 §6.5 五个 + 内核内部协议）。 */
    private val UNSAFE_SCHEMES: Set<String> = linkedSetOf(
        "javascript", "vbscript", "file", "content", "intent", "data", "blob", "about", "chrome",
        "resource", "jar",
    )

    /** `scheme://` 形式但只允许二次确认后交给系统的协议。 */
    private val EXTERNAL_SCHEMES: Map<String, UrlDecision.ExternalTarget> = linkedMapOf(
        "tel" to UrlDecision.ExternalTarget.DIALER,
        "sms" to UrlDecision.ExternalTarget.SMS,
        "smsto" to UrlDecision.ExternalTarget.SMS,
        "mailto" to UrlDecision.ExternalTarget.MAIL,
        "weixin" to UrlDecision.ExternalTarget.WECHAT,
    )

    /** 域名形态：主机（可带子域）+ 点 + 顶级段 2–24 位字母，允许端口与路径。 */
    private val DOMAIN_LIKE = Regex(
        """^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}(?::\d{1,5})?(?:[/?#]\S*)?$""",
    )

    /** 常见 scheme 形式（scheme 内不允许点，`example.com:8080` 不会被误判）。 */
    private val SCHEME = Regex("""^([A-Za-z][A-Za-z0-9+-]*):(.*)$""", RegexOption.DOT_MATCHES_ALL)

    /** 静默字符（零宽 / BOM）：扫码内容里偶尔夹带，先剥掉再判断。 */
    private const val INVISIBLE = "\u200B\u200C\u200D\uFEFF"

    /**
     * 主入口：把扫码原文分成「内置打开 / 外跳确认 / 只展示」。
     *
     * @param raw 扫码或手输的原始内容（不预清洗，函数自己 trim + 剥零宽字符）。
     */
    fun classify(raw: String): UrlDecision {
        val text = raw.trim().trim { it in INVISIBLE }.trim()
        if (text.isEmpty()) {
            return UrlDecision.ShowOnly(raw, UrlDecision.Reason.MALFORMED)
        }
        val schemeMatch = SCHEME.matchEntire(text)
        val matchedScheme = schemeMatch?.groupValues?.get(1)?.lowercase()
        val matchedRest = schemeMatch?.groupValues?.get(2).orEmpty()
        val knownScheme = matchedScheme != null &&
            (matchedScheme in UNSAFE_SCHEMES || matchedScheme in EXTERNAL_SCHEMES ||
                matchedScheme == "http" || matchedScheme == "https")
        // `localhost:8080/x` 这种是「主机:端口」而不是 scheme：未知 scheme + 冒号后直接是数字
        // + 整体像域名/主机时，落到下面的无 scheme 分支（`example.com:8080` 在 schemeOf 已被排除）。
        val looksLikeHostPort = schemeMatch != null && !knownScheme &&
            matchedRest.firstOrNull()?.isDigit() == true && looksLikeUrlText(text)

        if (schemeMatch != null && !looksLikeHostPort) {
            val scheme = matchedScheme!!
            val rest = matchedRest
            if (scheme in UNSAFE_SCHEMES) {
                return UrlDecision.ShowOnly(raw, UrlDecision.Reason.UNSAFE_SCHEME)
            }
            if (text.length > ScanResult.MAX_AUTO_OPEN_CHARS) {
                return UrlDecision.ShowOnly(raw, UrlDecision.Reason.TOO_LONG)
            }
            if (scheme == "http" || scheme == "https") {
                val normalized = normalizeHttp(scheme, rest)
                if (!hasAuthority(normalized)) {
                    return UrlDecision.ShowOnly(raw, UrlDecision.Reason.MALFORMED)
                }
                // 明文 http 必须让结果页二次确认（known-limits L15）；https 不需要
                return UrlDecision.OpenInternal(
                    raw = raw,
                    url = normalized,
                    requiresConfirm = scheme == "http",
                )
            }
            val target = EXTERNAL_SCHEMES[scheme]
                ?: return UrlDecision.ShowOnly(raw, UrlDecision.Reason.UNSAFE_SCHEME)
            return UrlDecision.OpenExternal(
                raw = raw,
                uri = "$scheme:$rest".trimEnd(),
                target = target,
                requiresConfirm = true,
            )
        }
        // 无 scheme：先按「超长」拒（避免把 3 KB 文本当域名猜）
        if (text.length > ScanResult.MAX_AUTO_OPEN_CHARS) {
            return UrlDecision.ShowOnly(raw, UrlDecision.Reason.TOO_LONG)
        }
        if (!looksLikeUrlText(text)) {
            return UrlDecision.ShowOnly(raw, UrlDecision.Reason.PLAIN_TEXT)
        }
        val candidate = if (text.startsWith("//")) "https:$text" else "https://$text"
        return UrlDecision.OpenInternal(raw = raw, url = candidate, schemeCompleted = true)
    }

    /**
     * WebView 内部导航白名单（`shouldOverrideUrlLoading` 的唯一依据）：只有 http(s) 放行。
     *
     * 注意与 [classify] 的区别：站内跳转不受「超长不自动打开」限制，长 query 也允许跟；
     * 但 `javascript:` 之类的伪协议一律拦。
     */
    fun isWebNavigable(url: String?): Boolean {
        if (url.isNullOrBlank()) return false
        val scheme = schemeOf(url) ?: return false
        return (scheme == "http" || scheme == "https") && hasAuthority(url)
    }

    /**
     * 导航拦截结论：返回 null 表示放行进 WebView；非 null 表示拦下并把该结论交给 UI 决策
     * （二次确认外跳 / 只展示）。
     */
    fun navigationDecision(url: String?): UrlDecision? {
        if (isWebNavigable(url)) return null
        return classify(url.orEmpty())
    }

    /** URL 的 scheme（小写）；没有 scheme 返回 null。 */
    fun schemeOf(url: String): String? {
        val text = url.trim()
        val match = SCHEME.matchEntire(text) ?: return null
        val scheme = match.groupValues[1].lowercase()
        // `example.com:8080` 这种「主机:端口」不是 scheme：scheme 里不会出现点号
        return if (scheme.contains('.')) null else scheme
    }

    /** 把 `scheme` + `rest` 还原成规范 http(s) URL（scheme 小写、保留剩余字节）。 */
    private fun normalizeHttp(scheme: String, rest: String): String {
        val body = when {
            rest.startsWith("//") -> rest
            rest.startsWith("/") -> "//$rest"
            else -> "//$rest"
        }
        return "$scheme:$body"
    }

    /** `scheme://host...` 里 host 是否非空（`http://` / `http:///x` 判为畸形）。 */
    fun hasAuthority(url: String): Boolean {
        val afterScheme = url.substringAfter(':', "").removePrefix("//").trim()
        val host = afterScheme.substringBefore('/').substringBefore('?').substringBefore('#')
        return host.isNotEmpty() && host != "." && !host.startsWith(":")
    }

    /** 无 scheme 时判断是否值得补 https://（域名形态 + 不含空格/控制字符）。 */
    private fun looksLikeUrlText(text: String): Boolean {
        if (text.any { it.isWhitespace() || it.isISOControl() }) return false
        if (text.length < 4) return false
        val withoutProtocolRelative = text.removePrefix("//")
        if (withoutProtocolRelative.startsWith("localhost", ignoreCase = true)) return true
        return DOMAIN_LIKE.matches(withoutProtocolRelative) ||
            DOMAIN_LIKE.matches(withoutProtocolRelative.substringBefore('/'))
    }
}
