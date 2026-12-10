package com.scope.scanner.ui.state

import com.scope.scanner.data.ProxyMode
import com.scope.scanner.data.ProxySettings
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyConfigError
import com.scope.scanner.proxy.toProxySettings

/**
 * 设置页「代理」表单的草稿（未保存的输入）。
 *
 * 只做三件事：把输入拼成 t26 的 [ProxyConfig]、把 [ProxyConfig.validate] 的结论映射到字段、
 * 保存时转回持久化模型 [ProxySettings]。**不复制任何校验规则**：主机/端口/凭据的规则
 * 全在 ProxyConfig 里判一次。
 *
 * 端口保持文本：用户从 `80` 打到 `808` 的中间态不该被提前判错，评估时才解析。
 */
data class ProxyDraft(
    val mode: ProxyMode = ProxyMode.OFF,
    val host: String = "",
    val portText: String = "",
    val username: String = "",
    val password: String = "",
    val wifiOnly: Boolean = false,
) {

    /** 拼成运行时配置（可能不合法，用 [ProxyConfig.validate] 判）。 */
    fun toRawConfig(): ProxyConfig = ProxyConfig(
        mode = com.scope.scanner.proxy.ProxyMode.fromWire(mode.wire),
        host = host.trim(),
        port = portText.trim().toIntOrNull() ?: 0,
        username = username.trim().takeIf { it.isNotEmpty() },
        password = password.takeIf { it.isNotEmpty() },
        wifiOnly = wifiOnly,
    )

    /** 校验通过的运行时配置；不通过返回 null。 */
    fun toConfig(): ProxyConfig? = toRawConfig().let { config -> config.takeIf { it.isValid } }?.normalized()

    /** 保存用：校验通过才产出持久化模型。 */
    fun toSettings(): ProxySettings? = toConfig()?.toProxySettings()

    /** 字段级错误（就地显示在对应输入框下方）。 */
    fun fieldErrors(): ProxyFieldErrors {
        val error = toRawConfig().validate() ?: return ProxyFieldErrors()
        return when (error) {
            ProxyConfigError.HOST_REQUIRED,
            ProxyConfigError.HOST_INVALID,
            ProxyConfigError.SCHEME_NOT_ALLOWED,
            -> ProxyFieldErrors(hostError = error.message)

            ProxyConfigError.PORT_OUT_OF_RANGE -> ProxyFieldErrors(portError = error.message)
            ProxyConfigError.CREDENTIALS_INCOMPLETE -> ProxyFieldErrors(credentialError = error.message)
        }
    }

    val isValid: Boolean get() = toRawConfig().isValid

    companion object {
        fun from(settings: ProxySettings): ProxyDraft = ProxyDraft(
            mode = settings.mode,
            host = settings.host,
            portText = settings.port?.toString().orEmpty(),
            username = settings.username,
            password = settings.password,
            wifiOnly = settings.wifiOnly,
        )
    }
}

/** 字段级错误：每类最多一条（文案来自 ProxyConfigError.message，不含凭据）。 */
data class ProxyFieldErrors(
    val hostError: String? = null,
    val portError: String? = null,
    val credentialError: String? = null,
) {
    val isValid: Boolean get() = hostError == null && portError == null && credentialError == null
}
