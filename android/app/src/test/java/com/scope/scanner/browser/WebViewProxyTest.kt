package com.scope.scanner.browser

import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * WebView 代理接线与 API 门槛（计划书 §6.7）。
 *
 * 三条硬结论：
 * 1. **API 26–28 绝不调用 ProxyController**，状态是 [ProxyStatus.Unsupported]，文案里必须出现
 *    「系统代理 / 升级系统」——不允许假装生效；
 * 2. 带认证的代理在 WebView 侧是 [ProxyStatus.AuthUnsupported]（407），同样不调用 gateway；
 * 3. 关闭 = clearProxyOverride；打开 = 一条 `scheme://host:port` 规则（来自
 *    [ProxyConfig.endpoint]，与规格更新通道同一份配置）。
 */
class WebViewProxyTest {

    private class FakeGateway(private val failWith: ProxyOverrideException? = null) : ProxyOverrideGateway {
        val applied = ArrayList<String>()
        var cleared = 0

        override fun apply(rule: String) {
            failWith?.let { throw it }
            applied += rule
        }

        override fun clear() {
            failWith?.let { throw it }
            cleared += 1
        }
    }

    private val http = ProxyConfig(mode = ProxyMode.HTTP, host = "1.2.3.4", port = 8080)
    private val socks = ProxyConfig(mode = ProxyMode.SOCKS5, host = "proxy.example.com", port = 1080)

    private fun proxy(
        gateway: ProxyOverrideGateway = FakeGateway(),
        apiLevel: Int = 29,
        featureSupported: Boolean = true,
    ) = WebViewProxy(gateway = gateway, apiLevel = apiLevel, featureSupported = featureSupported)

    // ---- API gating：26–28 不生效 ----

    @Test
    fun `api 26 27 28 never touch the gateway`() {
        for (api in listOf(26, 27, 28)) {
            val gateway = FakeGateway()
            val status = proxy(gateway, apiLevel = api).configure(http)
            assertTrue("API $api 必须 Unsupported，实际 $status", status is ProxyStatus.Unsupported)
            assertEquals("API $api 不许调用 ProxyController", emptyList<String>(), gateway.applied)
            assertEquals("API $api 不许清理", 0, gateway.cleared)
            val message = status.message()
            assertTrue("文案要提到系统代理：$message", message.contains("系统代理"))
            assertTrue("文案要提到升级系统：$message", message.contains("升级系统"))
            assertFalse("不许出现「已生效」：$message", message.contains("已生效"))
            assertNull("不支持就没有重载提示", WebViewProxy.reloadHint(status))
        }
    }

    @Test
    fun `api 28 disabling is unsupported and stays untouched`() {
        val gateway = FakeGateway()
        val status = proxy(gateway, apiLevel = 28).configure(null)
        assertTrue(status is ProxyStatus.Unsupported)
        assertEquals(0, gateway.cleared)
    }

    @Test
    fun `old webview without the feature is unsupported with its own message`() {
        val gateway = FakeGateway()
        val status = proxy(gateway, apiLevel = 29, featureSupported = false).configure(http)
        assertTrue(status is ProxyStatus.Unsupported)
        assertTrue((status as ProxyStatus.Unsupported).featureMissing)
        assertEquals(emptyList<String>(), gateway.applied)
        assertTrue("老内核要提示升级 WebView：${status.message()}", status.message().contains("WebView 78"))
    }

    // ---- 生效路径 ----

    @Test
    fun `api 29 and above apply the http rule`() {
        for (api in listOf(29, 30, 34)) {
            val gateway = FakeGateway()
            val status = proxy(gateway, apiLevel = api).configure(http)
            assertEquals(ProxyStatus.Applied("http://1.2.3.4:8080"), status)
            assertEquals("API $api 必须真的下发规则", listOf("http://1.2.3.4:8080"), gateway.applied)
            assertTrue("要提示重载：${status.message()}", status.message().contains("重新加载"))
        }
    }

    @Test
    fun `socks5 rule keeps its scheme`() {
        val gateway = FakeGateway()
        val status = proxy(gateway).configure(socks)
        assertEquals(ProxyStatus.Applied("socks5://proxy.example.com:1080"), status)
        assertEquals(listOf("socks5://proxy.example.com:1080"), gateway.applied)
    }

    @Test
    fun `mode off clears the override`() {
        val gateway = FakeGateway()
        val off = http.copy(mode = ProxyMode.OFF)
        val status = proxy(gateway).configure(off)
        assertEquals(ProxyStatus.Cleared, status)
        assertEquals(1, gateway.cleared)
        assertEquals(emptyList<String>(), gateway.applied)
        assertTrue(status.message().contains("直连"))
    }

    @Test
    fun `null config clears the override`() {
        val gateway = FakeGateway()
        assertEquals(ProxyStatus.Cleared, proxy(gateway).configure(null))
        assertEquals(1, gateway.cleared)
    }

    // ---- 认证与校验 ----

    @Test
    fun `authenticated proxy is rejected before touching webview`() {
        val gateway = FakeGateway()
        val status = proxy(gateway).configure(http.copy(username = "alice", password = "s3cret"))
        assertEquals(ProxyStatus.AuthUnsupported, status)
        assertEquals(emptyList<String>(), gateway.applied)
        val message = status.message()
        assertTrue("要说明 ProxyController 不支持认证：$message", message.contains("407"))
        assertFalse("文案不许泄露账号：$message", message.contains("alice"))
        assertFalse("文案不许泄露密码：$message", message.contains("s3cret"))
    }

    @Test
    fun `invalid config is reported without touching webview`() {
        val gateway = FakeGateway()
        val broken = http.copy(host = "", port = 0)
        val status = proxy(gateway).configure(broken)
        assertTrue("期望 Invalid，实际 $status", status is ProxyStatus.Invalid)
        assertTrue((status as ProxyStatus.Invalid).reason.isNotBlank())
        assertEquals(emptyList<String>(), gateway.applied)
        assertEquals(0, gateway.cleared)
    }

    // ---- 失败映射 ----

    @Test
    fun `gateway failure is mapped to Failed and keeps the reason`() {
        val status = proxy(FakeGateway(ProxyOverrideException("内核拒绝"))).configure(http)
        assertTrue("期望 Failed，实际 $status", status is ProxyStatus.Failed)
        assertTrue((status as ProxyStatus.Failed).message.contains("内核拒绝"))

        val clearStatus = proxy(FakeGateway(ProxyOverrideException("超时"))).configure(null)
        assertTrue(clearStatus is ProxyStatus.Failed)
        assertTrue((clearStatus as ProxyStatus.Failed).message.contains("超时"))
    }

    // ---- 状态与提示 ----

    @Test
    fun `last status is recorded`() {
        val proxy = proxy()
        assertNull(proxy.lastStatus)
        proxy.configure(http)
        assertEquals(ProxyStatus.Applied("http://1.2.3.4:8080"), proxy.lastStatus)
        proxy.configure(null)
        assertEquals(ProxyStatus.Cleared, proxy.lastStatus)
    }

    @Test
    fun `reload hint only for statuses that change the outlet`() {
        assertTrue(WebViewProxy.reloadHint(ProxyStatus.Applied("http://1.2.3.4:8080"))!!.contains("重新加载"))
        assertTrue(WebViewProxy.reloadHint(ProxyStatus.Cleared)!!.contains("重新加载"))
        assertNull(WebViewProxy.reloadHint(ProxyStatus.Unsupported(28, false)))
        assertNull(WebViewProxy.reloadHint(ProxyStatus.AuthUnsupported))
        assertNull(WebViewProxy.reloadHint(null))
    }

    // ---- 不破坏 WebViewHost 时序 ----

    @Test
    fun `proxy configuration does not disturb the webview open order`() {
        val calls = ArrayList<String>()
        val port = object : WebViewPort {
            override val supportsDocumentStartScript: Boolean = true
            override fun applyConfig(config: WebViewConfig) { calls += "applyConfig" }
            override fun setUserAgent(userAgent: String) { calls += "setUserAgent" }
            override fun setDocumentStartScript(script: String) { calls += "setDocumentStartScript" }
            override fun evaluateOnPageStarted(script: String) { calls += "evaluateOnPageStarted" }
            override fun loadUrl(url: String) { calls += "loadUrl" }
            override fun reload() { calls += "reload" }
            override fun stopLoading() { calls += "stopLoading" }
            override fun destroy() { calls += "destroy" }
        }
        val gateway = FakeGateway()
        assertEquals(ProxyStatus.Applied("http://1.2.3.4:8080"), proxy(gateway).configure(http))

        // 代理是进程级状态：配好之后照常打开页面，顺序必须与 t16 完全一致
        WebViewHost(port).open(
            WebViewHost.Page(
                url = "https://example.com/landing",
                userAgent = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/128.0.0.0 Mobile Safari/537.36",
                fingerprint = null,
            ),
        )
        assertEquals(listOf("applyConfig", "setUserAgent", "loadUrl"), calls)
        assertTrue("代理调用发生在打开之前", gateway.applied.isNotEmpty())
    }
}
