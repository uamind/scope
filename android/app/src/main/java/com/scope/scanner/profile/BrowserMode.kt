package com.scope.scanner.profile

/**
 * 五套浏览器壳（计划书 §1.2 / §2.1）。
 *
 * [wire] 与 `specs/shells/<app>.json` 的 `app` 字段、DataStore 里存的 `mode` 一致，
 * 是跨进程/跨模块唯一标识；[displayName] 只用于 UI。
 */
enum class BrowserMode(val wire: String, val displayName: String) {
    WECHAT("wechat", "微信"),
    QQ("qq", "QQ"),
    BROWSER("browser", "浏览器"),
    WEBVIEW("webview", "WebView"),
    SOUL("soul", "Soul"),
    ;

    companion object {
        /** 默认模式（计划书决策摘要 #4）。 */
        val Default: BrowserMode = WECHAT

        /** 未知/空值回落默认，保证读旧设置不崩。 */
        fun fromWire(value: String?): BrowserMode =
            entries.firstOrNull { it.wire == value } ?: Default
    }
}
