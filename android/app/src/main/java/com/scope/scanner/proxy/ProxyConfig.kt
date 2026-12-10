package com.scope.scanner.proxy

import java.util.Locale

/** 代理模式（计划书 §6.7）：关闭 / HTTP / SOCKS5。 */
enum class ProxyMode(val wire: String) {
    OFF("off"),
    HTTP("http"),
    SOCKS5("socks5"),
    ;

    companion object {
        fun fromWire(value: String?): ProxyMode {
            val normalized = value?.trim()?.lowercase(Locale.ROOT) ?: return OFF
            return entries.firstOrNull { it.wire == normalized } ?: OFF
        }
    }
}

/** 配置校验错误（wire 值给 UI/日志用；message 不含任何凭据）。 */
enum class ProxyConfigError(val wire: String, val message: String) {
    HOST_REQUIRED("proxy.host_required", "代理地址不能为空"),
    HOST_INVALID("proxy.host_invalid", "代理地址不合法（不要带路径、空格或账号）"),
    PORT_OUT_OF_RANGE("proxy.port_invalid", "端口必须在 1–65535"),
    SCHEME_NOT_ALLOWED(
        "proxy.scheme_not_allowed",
        "代理地址的 scheme 与模式不匹配（HTTP 用 host:port，SOCKS5 用 socks5://host:port）",
    ),
    CREDENTIALS_INCOMPLETE("proxy.credentials_incomplete", "填写密码前必须先填用户名"),
}

/**
 * 代理配置（领域模型，计划书 §6.7）。
 *
 * - [password] 只在内存里流转：持久化时密码走 [ProxyCredentialVault]（Keystore 包装），
 *   非敏感字段走 DataStore；[toString] 对所有凭据打码，禁止整对象直接进日志。
 * - 关闭代理时 [validate] 恒为 null：host/port 可以保持上一次填写的值，不影响行为。
 */
data class ProxyConfig(
    val mode: ProxyMode = ProxyMode.OFF,
    val host: String = "",
    val port: Int = 0,
    val username: String? = null,
    val password: String? = null,
    /** 仅 Wi-Fi 下启用（UI 层判断网络类型后决定是否生效）。 */
    val wifiOnly: Boolean = false,
) {

    val isEnabled: Boolean get() = mode != ProxyMode.OFF

    /** host:port（不含凭据）。 */
    val hostPort: String get() = host + ":" + port

    /** 可用于日志/测试连接结果的端点：只有 scheme + host + port，**绝不含用户名密码**。 */
    fun endpoint(): String = mode.wire + "://" + hostPort

    /** 校验；返回 null 表示可用。关闭模式永远可用（字段忽略）。 */
    fun validate(): ProxyConfigError? {
        if (!isEnabled) return null
        val normalizedHost = host.trim()
        if (normalizedHost.isEmpty()) return ProxyConfigError.HOST_REQUIRED
        if (!isValidHost(normalizedHost)) return ProxyConfigError.HOST_INVALID
        if (port !in 1..65535) return ProxyConfigError.PORT_OUT_OF_RANGE
        val user = username?.trim().orEmpty()
        val passwordValue = password.orEmpty()
        if (user.isEmpty() && passwordValue.isNotEmpty()) return ProxyConfigError.CREDENTIALS_INCOMPLETE
        return null
    }

    val isValid: Boolean get() = validate() == null

    /** 去空格、空串凭据归一成 null；不改变 host/port 数值。 */
    fun normalized(): ProxyConfig = copy(
        host = host.trim(),
        username = username?.trim()?.takeIf { it.isNotEmpty() },
        password = password?.takeIf { it.isNotEmpty() },
    )

    /** 凭据打码：整对象进日志也不会泄漏密码。 */
    override fun toString(): String =
        "ProxyConfig(mode=" + mode.wire + ", host=" + host + ", port=" + port +
            ", username=" + (if (username.isNullOrBlank()) "null" else "<redacted>") +
            ", password=" + (if (password.isNullOrEmpty()) "null" else "<redacted>") +
            ", wifiOnly=" + wifiOnly + ")"

    companion object {
        val Default: ProxyConfig = ProxyConfig()

        /**
         * host 允许域名 / IPv4 / 带方括号的 IPv6；不允许空白、路径、反斜杠、内嵌账号，
         * 也不允许裸 host 里再带端口（端口是独立字段）。
         */
        fun isValidHost(host: String): Boolean {
            if (host.isEmpty()) return false
            if (host.any { it.isWhitespace() || it == '/' || it == '\\' || it == '@' }) return false
            if (host.contains(':')) {
                return host.startsWith("[") && host.endsWith("]") && host.length > 2
            }
            return true
        }

        /**
         * 把用户在设置页粘贴的端点规范成 [ProxyConfig]。
         *
         * 规则（计划书 §6.7）：
         * - HTTP 模式接受 host:port 或 http://host:port；收到 socks5:// 前缀报 SCHEME_NOT_ALLOWED；
         * - SOCKS5 模式接受 host:port 或 socks5://host:port；**收到 http:// 前缀报错**（不要 http scheme）；
         * - 端点里带端口时，端口以端点为准（UI 的端口输入框会被覆盖）。
         */
        fun fromInput(
            mode: ProxyMode,
            endpointInput: String,
            username: String? = null,
            password: String? = null,
            wifiOnly: Boolean = false,
        ): ProxyInputResult {
            if (mode == ProxyMode.OFF) {
                return ProxyInputResult.Success(
                    ProxyConfig(mode = mode, host = endpointInput.trim(), port = 0, wifiOnly = wifiOnly),
                )
            }
            var raw = endpointInput.trim()
            val lower = raw.lowercase(Locale.ROOT)
            val httpPrefixes = listOf("http://", "https://")
            val socksPrefixes = listOf("socks5://", "socks://")
            when (mode) {
                ProxyMode.HTTP -> {
                    if (socksPrefixes.any { lower.startsWith(it) }) {
                        return ProxyInputResult.Failure(ProxyConfigError.SCHEME_NOT_ALLOWED)
                    }
                    httpPrefixes.firstOrNull { lower.startsWith(it) }?.let { raw = raw.substring(it.length) }
                }
                ProxyMode.SOCKS5 -> {
                    if (httpPrefixes.any { lower.startsWith(it) }) {
                        return ProxyInputResult.Failure(ProxyConfigError.SCHEME_NOT_ALLOWED)
                    }
                    socksPrefixes.firstOrNull { lower.startsWith(it) }?.let { raw = raw.substring(it.length) }
                }
                ProxyMode.OFF -> Unit
            }
            var host = raw
            var port = 0
            val singleColon = raw.count { it == ':' } == 1
            if (singleColon) {
                val index = raw.indexOf(':')
                val parsed = raw.substring(index + 1).toIntOrNull()
                if (parsed != null) {
                    host = raw.substring(0, index)
                    port = parsed
                }
            }
            val config = ProxyConfig(
                mode = mode,
                host = host.trim(),
                port = port,
                username = username?.trim()?.takeIf { it.isNotEmpty() },
                password = password?.takeIf { it.isNotEmpty() },
                wifiOnly = wifiOnly,
            )
            val error = config.validate()
            return if (error == null) ProxyInputResult.Success(config) else ProxyInputResult.Failure(error)
        }
    }
}

/** [ProxyConfig.fromInput] 的结果。 */
sealed interface ProxyInputResult {
    data class Success(val config: ProxyConfig) : ProxyInputResult

    data class Failure(val error: ProxyConfigError) : ProxyInputResult
}
