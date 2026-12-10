package com.scope.scanner.proxy

import java.net.Authenticator
import java.net.InetAddress
import java.net.Proxy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** [ProxySupport]：Proxy 构造、ProxySelector、Authenticator 安装与清除、凭据不外泄。 */
class ProxySupportTest {

    private val http = ProxyConfig(mode = ProxyMode.HTTP, host = "127.0.0.1", port = 8080)
    private val socks = ProxyConfig(mode = ProxyMode.SOCKS5, host = "proxy.example.com", port = 1080)

    @After
    fun tearDown() {
        ProxySupport.reset()
    }

    @Test
    fun buildsJavaProxyForBothTypes() {
        val httpProxy = ProxySupport.javaProxy(http)!!
        assertEquals(Proxy.Type.HTTP, httpProxy.type())
        assertEquals("127.0.0.1", (httpProxy.address() as java.net.InetSocketAddress).hostString)
        assertEquals(8080, (httpProxy.address() as java.net.InetSocketAddress).port)

        val socksProxy = ProxySupport.javaProxy(socks)!!
        assertEquals(Proxy.Type.SOCKS, socksProxy.type())
        assertEquals(1080, (socksProxy.address() as java.net.InetSocketAddress).port)
    }

    @Test
    fun offOrInvalidConfigMeansDirect() {
        assertNull(ProxySupport.javaProxy(null))
        assertNull(ProxySupport.javaProxy(ProxyConfig.Default))
        assertNull(ProxySupport.javaProxy(http.copy(port = 0)))
        assertNull(ProxySupport.javaProxy(http.copy(host = "")))
        assertNull(ProxySupport.proxySelector(null))
    }

    @Test
    fun selectorUsesHttpProxyAddress() {
        val selector = ProxySupport.proxySelector(http)
        assertNotNull(selector)
        val proxies = selector!!.select(java.net.URI("https://example.com"))
        assertEquals(1, proxies.size)
        assertEquals(Proxy.Type.HTTP, proxies.single().type())
    }

    @Test
    fun authenticatorOnlyAnswersProxyChallenges() {
        val authenticator = ProxyAuthenticator("alice", "s3cret")
        val proxyCredentials = authenticator.credentialsFor(Authenticator.RequestorType.PROXY)
        assertNotNull(proxyCredentials)
        assertEquals("alice", proxyCredentials!!.userName)
        assertEquals("s3cret", String(proxyCredentials.password))

        assertNull(authenticator.credentialsFor(Authenticator.RequestorType.SERVER, "http"))
        assertNull(authenticator.credentialsFor(null, "https"))
        // JDK 的 SOCKS5 质询：requestorType 是 SERVER，protocol 实际传的是 "SOCKS5"。
        val socksCredentials = authenticator.credentialsFor(Authenticator.RequestorType.SERVER, "SOCKS5")
        assertNotNull("SOCKS5 质询必须拿到代理凭据", socksCredentials)
        assertEquals("alice", socksCredentials!!.userName)
        assertEquals("s3cret", String(socksCredentials.password))
        assertFalse(authenticator.toString().contains("s3cret"))
        assertFalse(authenticator.toString().contains("alice"))
    }

    @Test
    fun installsAndClearsGlobalAuthenticator() {
        val config = http.copy(username = "alice", password = "s3cret")
        ProxySupport.apply(config)

        val answer = Authenticator.requestPasswordAuthentication(
            "proxy.example.com",
            InetAddress.getLoopbackAddress(),
            8080,
            "http",
            "proxy auth",
            "basic",
            null,
            Authenticator.RequestorType.PROXY,
        )
        assertNotNull("全局 Authenticator 应回答代理质询", answer)
        assertEquals("alice", answer!!.userName)

        ProxySupport.reset()
        assertNull(
            Authenticator.requestPasswordAuthentication(
                "proxy.example.com",
                InetAddress.getLoopbackAddress(),
                8080,
                "http",
                "proxy auth",
                "basic",
                null,
                Authenticator.RequestorType.PROXY,
            ),
        )
        assertNull(ProxySupport.current())
    }

    @Test
    fun applyIgnoresInvalidConfigs() {
        ProxySupport.apply(http.copy(port = 0))
        assertNull(ProxySupport.current())
        assertNull(ProxySupport.javaProxy(http.copy(port = 0)))
    }

    @Test
    fun requestsActuallyGoThroughTheConfiguredProxy() {
        com.scope.scanner.spec.LocalSpecServer().use { origin ->
            origin.start()
            origin.serveRawManifest("via-proxy".toByteArray(Charsets.UTF_8))
            LocalHttpProxy().use { proxy ->
                proxy.start()
                val config = http.copy(host = proxy.host, port = proxy.port)
                val transport = com.scope.scanner.spec.HttpUrlTransport(
                    connectTimeoutMs = 2_000,
                    readTimeoutMs = 2_000,
                    proxyConfig = { config },
                )

                val response = transport.get(origin.baseUrl + "/stable/manifest.json")

                assertEquals(200, response.status)
                assertEquals("via-proxy", response.body.toString(Charsets.UTF_8))
                assertTrue("请求必须经过代理，实际命中：" + proxy.recorded(), proxy.recorded().isNotEmpty())
                assertTrue(proxy.recorded().first().target.startsWith("http://"))
            }
        }
    }

    @Test
    fun credentialsAreTrimmedAndBlankBecomesNull() {
        val normalized = http.copy(username = "  alice  ", password = "s3cret").normalized()
        assertEquals("alice", normalized.username)
        val blankUser = http.copy(username = "  ", password = "").normalized()
        assertNull(blankUser.username)
        assertNull(blankUser.password)
    }
}
