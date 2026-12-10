package com.scope.scanner.data

import java.util.Locale

/**
 * 代理模式（计划书 §6.7）：关闭 / HTTP / SOCKS5。
 *
 * 这是**持久化层的枚举**；运行时的 `proxy.ProxyMode` 由 proxy/ProxySettingsBridge 转换，
 * 两边的 [wire] 必须一致（`off` / `http` / `socks5`）。
 */
enum class ProxyMode(val wire: String) {
    OFF("off"),
    HTTP("http"),
    SOCKS5("socks5"),
    ;

    companion object {
        val Default: ProxyMode = OFF

        fun fromWire(value: String?): ProxyMode {
            val normalized = value?.trim()?.lowercase(Locale.ROOT) ?: return Default
            return entries.firstOrNull { it.wire == normalized } ?: Default
        }
    }
}

/**
 * 设置页/DataStore 的代理配置（t26 契约）。
 *
 * - [port] 可空：用户可能只填了 host，校验交给 `proxy.ProxyConfig.validate()`；
 * - 凭据用**空串**表示未填（vault 只存密码，DataStore 里没有 password 键）；
 * - 端口/凭据的规则只在 `ProxyConfig` 里判一次，这里不做第二套校验。
 */
data class ProxySettings(
    val mode: ProxyMode = ProxyMode.OFF,
    val host: String = "",
    val port: Int? = null,
    val username: String = "",
    val password: String = "",
    val wifiOnly: Boolean = false,
) {
    val isEnabled: Boolean get() = mode != ProxyMode.OFF

    companion object {
        val Default: ProxySettings = ProxySettings()
    }
}
