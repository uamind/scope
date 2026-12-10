package com.scope.scanner.proxy

import java.io.IOException
import java.net.Authenticator
import java.net.InetSocketAddress
import java.net.PasswordAuthentication
import java.net.Proxy
import java.net.ProxySelector
import java.net.SocketAddress
import java.net.URI

/**
 * 把 [ProxyConfig] 翻译成 java.net 的对象，并管理进程级认证器（计划书 §6.7）。
 *
 * 为什么用全局 [Authenticator]：HttpURLConnection 没有「每连接认证器」，
 * 代理认证只能通过 Authenticator.setDefault；这里做成幂等安装，
 * 每次请求前调用 [apply] 即可跟随开关/改密实时生效。
 *
 * 代理只改出口，不改 TLS：https 的证书校验仍由 JVM/Android 默认 TrustManager 完成。
 */
object ProxySupport {

    @Volatile
    private var applied: ProxyConfig? = null

    /** 构造 java.net.Proxy；关闭、未通过校验时返回 null（等价于直连）。 */
    fun javaProxy(config: ProxyConfig?): Proxy? {
        val effective = effectiveConfig(config) ?: return null
        val type = if (effective.mode == ProxyMode.SOCKS5) Proxy.Type.SOCKS else Proxy.Type.HTTP
        return Proxy(type, InetSocketAddress(effective.host, effective.port))
    }

    /**
     * 构造 ProxySelector（计划书 §6.7 验收项）。
     *
     * 注意这是 **HTTP 代理**选择器（java.net.ProxySelector 的语义），SOCKS5 仍应走 [javaProxy]；
     * 不使用 ProxySelector.of（Android 的 java.net 里没有这个静态工厂）。
     */
    fun proxySelector(config: ProxyConfig?): ProxySelector? {
        val effective = effectiveConfig(config) ?: return null
        return FixedProxySelector(InetSocketAddress(effective.host, effective.port))
    }

    /** 固定指向一个 HTTP 代理的选择器；Android 26+ 与 JVM 通用。 */
    private class FixedProxySelector(
        private val address: InetSocketAddress,
    ) : ProxySelector() {
        private val proxies = listOf(Proxy(Proxy.Type.HTTP, address))

        override fun select(uri: URI?): List<Proxy> = proxies

        override fun connectFailed(uri: URI?, sa: SocketAddress?, ioe: IOException?) = Unit
    }

    /** 安装/清除进程级 Proxy Authenticator；配置未变时不重复设置。 */
    @Synchronized
    fun apply(config: ProxyConfig?) {
        val effective = effectiveConfig(config)
        if (effective == applied) return
        applied = effective
        val user = effective?.username?.takeIf { it.isNotBlank() }
        val secret = effective?.password
        val authenticator = if (user != null && secret != null) ProxyAuthenticator(user, secret) else null
        Authenticator.setDefault(authenticator)
    }

    /** 恢复默认（关闭代理 / 测试清理）；不会把凭据留在进程里。 */
    @Synchronized
    fun reset() {
        applied = null
        Authenticator.setDefault(null)
    }

    /** 当前生效配置（仅用于诊断；toString 已打码）。 */
    fun current(): ProxyConfig? = applied

    private fun effectiveConfig(config: ProxyConfig?): ProxyConfig? {
        val candidate = config ?: return null
        if (!candidate.isEnabled) return null
        if (!candidate.isValid) return null
        return candidate.normalized()
    }
}

/**
 * 代理认证器（HTTP Basic / RFC1929 SOCKS5）。
 *
 * 只对**代理质询**作答，服务器认证不会拿到代理密码。判定两条：
 * - HTTP 代理：区分为 `RequestorType.PROXY` 的质询；
 * - SOCKS5：JDK 用 requestPasswordAuthentication(..., protocol="SOCKS5", ...) 发起质询，
 *   requestorType 是 SERVER；协议名以 socks 开头（socks / SOCKS5）一并放行（RFC1929）。
 *   这两条之外的质询一律返回 null，服务器认证拿不到代理密码。
 */
class ProxyAuthenticator(
    private val username: String,
    private val password: String,
) : Authenticator() {

    override fun getPasswordAuthentication(): PasswordAuthentication? =
        credentialsFor(requestorType, requestingProtocol)

    /** 可单测的部分：只有代理质询才返回凭据。 */
    fun credentialsFor(type: RequestorType?, protocol: String? = null): PasswordAuthentication? {
        val isSocksChallenge = protocol?.startsWith("socks", ignoreCase = true) == true
        val isProxyChallenge = type == RequestorType.PROXY || isSocksChallenge
        return if (isProxyChallenge) {
            PasswordAuthentication(username, password.toCharArray())
        } else {
            null
        }
    }

    /** 即使被日志打印也不泄漏凭据。 */
    override fun toString(): String = "ProxyAuthenticator(user=<redacted>, password=<redacted>)"
}
