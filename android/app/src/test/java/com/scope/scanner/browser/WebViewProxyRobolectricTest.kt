package com.scope.scanner.browser

import android.os.Build
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 用真实 `Build.VERSION.SDK_INT` 走一遍 API 门槛（计划书 §6.7）。
 *
 * 纯 JVM 测试里 apiLevel 是注入的；这里由 Robolectric 提供真实系统版本，验证
 * [AndroidWebViewProxy.create] 拿到的确实是设备版本，**并且 API 26–28 真的不会调用
 * ProxyController**（假 gateway 一次都不能被碰）。
 */
@RunWith(RobolectricTestRunner::class)
class WebViewProxyRobolectricTest {

    private class FakeGateway : ProxyOverrideGateway {
        val applied = ArrayList<String>()
        var cleared = 0

        override fun apply(rule: String) {
            applied += rule
        }

        override fun clear() {
            cleared += 1
        }
    }

    private val http = ProxyConfig(mode = ProxyMode.HTTP, host = "1.2.3.4", port = 8080)

    @Test
    @Config(sdk = [26])
    fun `api 26 device reports unsupported and never calls the gateway`() {
        assertEquals(26, Build.VERSION.SDK_INT)
        val gateway = FakeGateway()
        val status = AndroidWebViewProxy.create(gateway = gateway).configure(http)
        assertTrue("API 26 必须 Unsupported，实际 $status", status is ProxyStatus.Unsupported)
        assertEquals(emptyList<String>(), gateway.applied)
        assertFalse("API 26 不具备 PROXY_OVERRIDE 能力", AndroidWebViewProxy.supportsProxyOverride())
        assertTrue(status.message().contains("系统代理"))
    }

    @Test
    @Config(sdk = [28])
    fun `api 28 device reports unsupported`() {
        assertEquals(28, Build.VERSION.SDK_INT)
        val gateway = FakeGateway()
        val status = AndroidWebViewProxy.create(gateway = gateway).configure(http)
        assertTrue(status is ProxyStatus.Unsupported)
        assertEquals(0, gateway.cleared)
        assertFalse(AndroidWebViewProxy.supportsProxyOverride())
    }

    @Test
    @Config(sdk = [33])
    fun `api 33 device applies and clears`() {
        assertEquals(33, Build.VERSION.SDK_INT)
        val gateway = FakeGateway()
        val proxy = WebViewProxy(
            gateway = gateway,
            apiLevel = Build.VERSION.SDK_INT,
            featureSupported = true,
        )
        assertEquals(ProxyStatus.Applied("http://1.2.3.4:8080"), proxy.configure(http))
        assertEquals(listOf("http://1.2.3.4:8080"), gateway.applied)
        assertEquals(ProxyStatus.Cleared, proxy.configure(null))
        assertEquals(1, gateway.cleared)
    }
}
