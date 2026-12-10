package com.scope.scanner.proxy

import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.LocalSpecServer
import com.scope.scanner.spec.SpecErrorCode
import com.scope.scanner.spec.SpecUpdateException
import java.net.URI
import java.util.Base64
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * 规格更新传输层的代理行为（计划书 §6.7）：
 * 关闭代理 = 与引入代理前完全一致；开启代理 = 请求真的经代理（代理侧有命中记录）；
 * https 必须先发 CONNECT；策略仍然先于代理生效（公网 http 在连代理之前就被拒）。
 */
class ProxyRoutingTest {

    private lateinit var origin: LocalSpecServer

    @Before
    fun setUp() {
        origin = LocalSpecServer()
        origin.start()
        origin.serveRawManifest("proxied".toByteArray(Charsets.UTF_8))
    }

    @After
    fun tearDown() {
        ProxySupport.reset()
        origin.close()
    }

    private fun originUrl(): String = origin.baseUrl + "/stable/manifest.json"

    private fun originPort(): Int = URI(origin.baseUrl).port

    @Test
    fun proxyOffKeepsDirectBehavior() {
        val transport = HttpUrlTransport()

        val response = transport.get(originUrl())

        assertEquals(200, response.status)
        assertEquals("proxied", response.body.toString(Charsets.UTF_8))
        assertTrue("没有代理时不应出现任何代理命中", origin.requests().isNotEmpty())
    }

    @Test
    fun httpProxyReceivesTheRequest() {
        LocalHttpProxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.HTTP, host = proxy.host, port = proxy.port)
            val transport = HttpUrlTransport(proxyConfig = { config })

            val response = transport.get(originUrl())

            assertEquals(200, response.status)
            assertEquals("proxied", response.body.toString(Charsets.UTF_8))
            val hit = proxy.recorded().single()
            assertEquals("GET", hit.method)
            assertTrue("代理应收到 absolute-form URI，实际：" + hit.target, hit.target.startsWith("http://"))
            assertTrue(hit.target.contains("/stable/manifest.json"))
        }
    }

    @Test
    fun httpsRequestIssuesConnectThroughProxy() {
        LocalHttpProxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.HTTP, host = proxy.host, port = proxy.port)
            val transport = HttpUrlTransport(
                connectTimeoutMs = 2_000,
                readTimeoutMs = 2_000,
                proxyConfig = { config },
            )

            val error = assertThrows(SpecUpdateException::class.java) {
                transport.get("https://127.0.0.1:" + originPort() + "/stable/manifest.json")
            }

            assertEquals(SpecErrorCode.Network, error.code)
            val connect = proxy.recorded().firstOrNull { it.method == "CONNECT" }
            assertNotNull("https 必须经代理发 CONNECT，实际：" + proxy.recorded(), connect)
            assertEquals("127.0.0.1:" + originPort(), connect!!.target)
        }
    }

    @Test
    fun proxyAuthenticatorAnswers407AndRetries() {
        val user = "alice"
        val password = "s3cret"
        val expected = "Basic " + Base64.getEncoder().encodeToString((user + ":" + password).toByteArray(Charsets.UTF_8))
        LocalHttpProxy(requiredAuthorization = expected).use { proxy ->
            proxy.start()
            val config = ProxyConfig(
                mode = ProxyMode.HTTP,
                host = proxy.host,
                port = proxy.port,
                username = user,
                password = password,
            )
            val transport = HttpUrlTransport(proxyConfig = { config })

            val response = transport.get(originUrl())

            assertEquals(200, response.status)
            val hits = proxy.recorded()
            assertTrue("至少一次 407 后的带认证重试，实际：" + hits, hits.size >= 2)
            assertEquals(expected, hits.last().authorization)
        }
    }

    @Test
    fun publicHttpIsRejectedBeforeProxyIsContacted() {
        LocalHttpProxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.HTTP, host = proxy.host, port = proxy.port)
            val transport = HttpUrlTransport(proxyConfig = { config })

            val error = assertThrows(SpecUpdateException::class.java) {
                transport.get("http://example.com/stable/manifest.json")
            }

            assertEquals(SpecErrorCode.Network, error.code)
            assertTrue("策略拒绝时不应连代理", proxy.recorded().isEmpty())
        }
    }
}
