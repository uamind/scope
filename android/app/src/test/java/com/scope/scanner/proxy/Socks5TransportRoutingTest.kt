package com.scope.scanner.proxy

import com.scope.scanner.data.SessionProxyCredentialVault
import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.LocalSpecServer
import com.scope.scanner.spec.SpecErrorCode
import com.scope.scanner.spec.SpecUpdateException
import java.net.URI
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * SOCKS5 端到端集成（计划书 §6.7 验收）：真实 RFC1928 握手 + CONNECT + 双向转发，
 * 不依赖外网；目标与代理由本机 ServerSocket / LocalSpecServer 提供。
 *
 * 覆盖 no-auth、RFC1929 用户名密码（凭据来自 ProxyCredentialVault）、错误密码被拒。
 */
class Socks5TransportRoutingTest {

    private lateinit var origin: LocalSpecServer

    @Before
    fun setUp() {
        origin = LocalSpecServer()
        origin.start()
        origin.serveRawManifest("socks-ok".toByteArray(Charsets.UTF_8))
    }

    @After
    fun tearDown() {
        ProxySupport.reset()
        origin.close()
    }

    private fun originUrl(): String = origin.baseUrl + "/stable/manifest.json"

    private fun originPort(): Int = URI(origin.baseUrl).port

    private fun transportFor(config: ProxyConfig): HttpUrlTransport = HttpUrlTransport(
        connectTimeoutMs = 3_000,
        readTimeoutMs = 3_000,
        proxyConfig = { config },
    )

    @Test
    fun socks5NoAuthHandshakeAndConnectReachTheOrigin() {
        LocalSocks5Proxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.SOCKS5, host = proxy.host, port = proxy.port)

            val response = transportFor(config).get(originUrl())

            assertEquals(200, response.status)
            assertEquals("socks-ok", response.body.toString(Charsets.UTF_8))
            val session = proxy.recorded().single()
            assertEquals(0, session.selectedMethod)
            assertTrue("客户端应提供 no-auth 方法，实际：" + session.offeredMethods, session.offeredMethods.contains(0))
            assertNull("no-auth 模式不应出现凭据", session.username)
            assertNull(session.authenticated)
            assertEquals("127.0.0.1:" + originPort(), session.connectTarget)
            assertTrue("CONNECT 之后必须有真实响应", origin.requests().isNotEmpty())
        }
    }

    @Test
    fun socks5WithVaultCredentialsAuthenticatesAndConnects() {
        LocalSocks5Proxy(requiredCredentials = "alice" to "s3cret").use { proxy ->
            proxy.start()
            // 密码从 vault 取出再放进运行时配置（生产中由 ProxyStore 读回）。
            val vault = SessionProxyCredentialVault()
            vault.store("s3cret")
            val config = ProxyConfig(
                mode = ProxyMode.SOCKS5,
                host = proxy.host,
                port = proxy.port,
                username = "alice",
                password = vault.read(),
            )

            val response = transportFor(config).get(originUrl())

            assertEquals(200, response.status)
            val session = proxy.recorded().single()
            assertEquals(2, session.selectedMethod)
            assertTrue("必须走 RFC1929 认证", session.authenticated == true)
            assertEquals("alice", session.username)
            assertEquals("s3cret", session.password)
            assertEquals("127.0.0.1:" + originPort(), session.connectTarget)
        }
    }

    @Test
    fun socks5WrongPasswordIsRejectedBeforeConnect() {
        LocalSocks5Proxy(requiredCredentials = "alice" to "s3cret").use { proxy ->
            proxy.start()
            val config = ProxyConfig(
                mode = ProxyMode.SOCKS5,
                host = proxy.host,
                port = proxy.port,
                username = "alice",
                password = "wrong-password",
            )

            val error = assertThrows(SpecUpdateException::class.java) {
                transportFor(config).get(originUrl())
            }

            assertEquals(SpecErrorCode.Network, error.code)
            val session = proxy.recorded().single()
            assertEquals(2, session.selectedMethod)
            assertEquals(false, session.authenticated)
            assertEquals("alice", session.username)
            assertEquals("wrong-password", session.password)
            assertNull("认证失败不得发出 CONNECT", session.connectTarget)
            assertTrue("认证失败时不应到达 origin", origin.requests().isEmpty())
        }
    }

    @Test
    fun socks5ThroughProxyTesterReportsSuccess() {
        LocalSocks5Proxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.SOCKS5, host = proxy.host, port = proxy.port)
            val tester = ProxyTester(
                transportFactory = { candidate ->
                    HttpUrlTransport(connectTimeoutMs = 3_000, readTimeoutMs = 3_000, proxyConfig = { candidate })
                },
            )

            val result = tester.test(config, originUrl())

            assertTrue("测试连接应成功，实际：" + result.message, result.success)
            assertEquals(ProxyTestCode.OK, result.code)
            assertEquals(200, result.httpStatus)
            assertTrue(result.message.contains("socks5://" + proxy.host + ":" + proxy.port))
            assertNotNull(proxy.recorded().single().connectTarget)
        }
    }
}
