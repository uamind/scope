package com.scope.scanner.proxy

import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.LocalSpecServer
import java.net.ServerSocket
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * [ProxyTester]（设置页「测试连接」）：经代理真实请求 manifest，返回成功/失败/耗时/错误码。
 * 结果文案只允许出现 scheme://host:port，绝不带凭据。
 */
class ProxyTesterTest {

    private lateinit var origin: LocalSpecServer

    @Before
    fun setUp() {
        origin = LocalSpecServer()
        origin.start()
        origin.serveRawManifest("probe-ok".toByteArray(Charsets.UTF_8))
    }

    @After
    fun tearDown() {
        ProxySupport.reset()
        origin.close()
    }

    private fun tester(): ProxyTester = ProxyTester(
        transportFactory = { config ->
            HttpUrlTransport(
                connectTimeoutMs = 2_000,
                readTimeoutMs = 2_000,
                proxyConfig = { config },
            )
        },
    )

    private fun probeUrl(): String = origin.baseUrl + "/stable/manifest.json"

    @Test
    fun offModeIsDisabledWithoutNetwork() {
        val result = tester().test(ProxyConfig.Default, probeUrl())

        assertFalse(result.success)
        assertEquals(ProxyTestCode.DISABLED, result.code)
        assertEquals(0L, result.elapsedMs)
    }

    @Test
    fun invalidConfigIsRejectedBeforeNetwork() {
        val result = tester().test(
            ProxyConfig(mode = ProxyMode.HTTP, host = "", port = 8080),
            probeUrl(),
        )

        assertFalse(result.success)
        assertEquals(ProxyTestCode.INVALID_CONFIG, result.code)
        assertEquals(0L, result.elapsedMs)
    }

    @Test
    fun successfulProbeReportsLatencyAndRedactedEndpoint() {
        LocalHttpProxy().use { proxy ->
            proxy.start()
            val config = ProxyConfig(
                mode = ProxyMode.HTTP,
                host = proxy.host,
                port = proxy.port,
                username = "alice",
                password = "s3cret-token",
            )

            val result = tester().test(config, probeUrl())

            assertTrue("应连通，实际：" + result.message, result.success)
            assertEquals(ProxyTestCode.OK, result.code)
            assertEquals(200, result.httpStatus)
            assertTrue(result.elapsedMs >= 0L)
            assertTrue(result.message.contains("http://" + proxy.host + ":" + proxy.port))
            assertFalse("文案不得带密码", result.message.contains("s3cret-token"))
            assertFalse("文案不得带用户名", result.message.contains("alice"))
            assertTrue(proxy.recorded().isNotEmpty())
        }
    }

    @Test
    fun proxyRequiringAuthReportsAuthRequired() {
        LocalHttpProxy(requiredAuthorization = "Basic Zm9vOmJhcg==").use { proxy ->
            proxy.start()
            val config = ProxyConfig(mode = ProxyMode.HTTP, host = proxy.host, port = proxy.port)

            val result = tester().test(config, probeUrl())

            assertFalse(result.success)
            assertEquals(ProxyTestCode.AUTH_REQUIRED, result.code)
            assertEquals(407, result.httpStatus)
        }
    }

    @Test
    fun closedProxyPortReportsConnectFailed() {
        val closedPort = ServerSocket(0).use { socket -> socket.localPort }
        val config = ProxyConfig(mode = ProxyMode.HTTP, host = "127.0.0.1", port = closedPort)

        val result = tester().test(config, probeUrl())

        assertFalse(result.success)
        assertEquals(ProxyTestCode.CONNECT_FAILED, result.code)
        assertTrue(result.message.contains("http://127.0.0.1:" + closedPort))
    }
}
