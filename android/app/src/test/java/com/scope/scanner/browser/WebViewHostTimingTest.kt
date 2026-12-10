package com.scope.scanner.browser

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * UA 时序（计划书 §6.3）：`applyConfig → setUserAgent → 注入 → loadUrl`，顺序错了就是 bug。
 *
 * 本任务验收明确要求「UA 时序写入注释与测试」：注释在 [WebViewHost] 的 KDoc 与每个调用点，
 * 测试就是这里——用记录型 [WebViewPort] 断言调用顺序，不需要 Robolectric 或真机。
 */
class WebViewHostTimingTest {

    /** 记录每一次端口调用的假实现。 */
    private class RecordingPort(
        override val supportsDocumentStartScript: Boolean = true,
    ) : WebViewPort {
        val calls = ArrayList<String>()

        override fun applyConfig(config: WebViewConfig) {
            calls += "applyConfig"
        }

        override fun setUserAgent(userAgent: String) {
            calls += "setUserAgent:$userAgent"
        }

        override fun setDocumentStartScript(script: String) {
            calls += "setDocumentStartScript"
        }

        override fun evaluateOnPageStarted(script: String) {
            calls += "evaluateOnPageStarted"
        }

        override fun loadUrl(url: String) {
            calls += "loadUrl:$url"
        }

        override fun reload() {
            calls += "reload"
        }

        override fun stopLoading() {
            calls += "stopLoading"
        }

        override fun destroy() {
            calls += "destroy"
        }
    }

    private val ua = "Mozilla/5.0 (Linux; Android 14; 23127PN0CC) AppleWebKit/537.36 Chrome/128.0.0.0 Mobile Safari/537.36"

    private fun page(
        url: String = "https://example.com/landing",
        fingerprint: Fingerprint? = Fingerprint(userAgent = ua, screenWidth = 393, screenHeight = 873, devicePixelRatio = "2.75"),
        config: WebViewConfig = WebViewConfig.Incognito,
    ) = WebViewHost.Page(url = url, userAgent = ua, fingerprint = fingerprint, config = config)

    @Test
    fun `open applies config then ua then document start script then load url`() {
        val port = RecordingPort()
        val opened = WebViewHost(port).open(page())

        assertEquals(
            listOf(
                "applyConfig",
                "setUserAgent:$ua",
                "setDocumentStartScript",
                "loadUrl:https://example.com/landing",
            ),
            port.calls,
        )
        assertEquals(WebViewHost.Injection.DOCUMENT_START, opened.injection)
        assertTrue("脚本必须有内容", opened.scriptChars > 0)
        assertEquals(ua, opened.userAgent)
    }

    @Test
    fun `user agent is set before any navigation`() {
        val port = RecordingPort()
        WebViewHost(port).open(page())
        val uaIndex = port.calls.indexOfFirst { it.startsWith("setUserAgent") }
        val loadIndex = port.calls.indexOfFirst { it.startsWith("loadUrl") }
        assertTrue("必须设置过 UA", uaIndex >= 0)
        assertTrue("必须加载过页面", loadIndex >= 0)
        assertTrue("UA 必须在 loadUrl 之前（§6.3-1）", uaIndex < loadIndex)
        assertEquals("中间只允许注入脚本这一步", 1, loadIndex - uaIndex - 1)
    }

    @Test
    fun `script is registered before load url`() {
        val port = RecordingPort()
        WebViewHost(port).open(page())
        val scriptIndex = port.calls.indexOf("setDocumentStartScript")
        val loadIndex = port.calls.indexOfFirst { it.startsWith("loadUrl") }
        assertTrue("document-start 脚本必须在 loadUrl 之前注册（§6.3-2）", scriptIndex in 0 until loadIndex)
    }

    @Test
    fun `unsupported document start feature degrades to page started injection`() {
        val port = RecordingPort(supportsDocumentStartScript = false)
        val logs = ArrayList<String>()
        val opened = WebViewHost(port, log = { logs += it }).open(page())

        assertEquals(
            listOf(
                "applyConfig",
                "setUserAgent:$ua",
                "evaluateOnPageStarted",
                "loadUrl:https://example.com/landing",
            ),
            port.calls,
        )
        assertEquals(WebViewHost.Injection.PAGE_STARTED_FALLBACK, opened.injection)
        assertTrue(
            "降级必须留下日志（否则线上无法判断是否首屏竞态）",
            logs.any { it.contains("降级") },
        )
    }

    @Test
    fun `no fingerprint means user agent only`() {
        val port = RecordingPort()
        val opened = WebViewHost(port).open(page(fingerprint = null))
        assertEquals(
            listOf("applyConfig", "setUserAgent:$ua", "loadUrl:https://example.com/landing"),
            port.calls,
        )
        assertEquals(WebViewHost.Injection.NONE, opened.injection)
        assertEquals(0, opened.scriptChars)
    }

    @Test
    fun `non http url is rejected before touching the webview`() {
        val port = RecordingPort()
        val host = WebViewHost(port)
        for (url in listOf("javascript:alert(1)", "file:///etc/passwd", "intent://x", "tel:10086")) {
            try {
                host.open(page(url = url))
                throw AssertionError("应当拒绝 $url")
            } catch (expected: IllegalArgumentException) {
                assertTrue("异常信息要指明原因：${expected.message}", expected.message!!.contains("http(s)"))
            }
        }
        assertTrue("任何一次都不该碰 WebView：$port.calls", port.calls.isEmpty())
        assertNull(host.lastOpened)
    }

    @Test
    fun `unsafe config is rejected before touching the webview`() {
        val port = RecordingPort()
        val lax = WebViewConfig(allowFileAccess = true, javaScriptInterfaceEnabled = true)
        try {
            WebViewHost(port).open(page(config = lax))
            throw AssertionError("应当拒绝不安全配置")
        } catch (expected: IllegalStateException) {
            assertTrue(expected.message!!.contains("安全基线"))
        }
        assertTrue(port.calls.isEmpty())
    }

    @Test
    fun `blank user agent is rejected`() {
        val port = RecordingPort()
        try {
            WebViewHost(port).open(WebViewHost.Page("https://example.com", userAgent = "   "))
            throw AssertionError("空 UA 必须拒绝")
        } catch (expected: IllegalArgumentException) {
            assertTrue(expected.message!!.contains("userAgent"))
        }
        assertTrue(port.calls.isEmpty())
    }

    @Test
    fun `reload with new profile sets ua before reload`() {
        val port = RecordingPort()
        WebViewHost(port).reloadWith(page())
        assertEquals(
            listOf(
                "applyConfig",
                "setUserAgent:$ua",
                "setDocumentStartScript",
                "reload",
            ),
            port.calls,
        )
        assertFalse("换机型不该重新 loadUrl（保留页面状态）", port.calls.any { it.startsWith("loadUrl") })
    }

    @Test
    fun `every open has its own ua before its own load`() {
        val port = RecordingPort()
        val host = WebViewHost(port)
        host.open(page(url = "https://example.com/a"))
        host.open(page(url = "https://example.com/b").copy(userAgent = ua + " v2"))
        assertEquals(2, port.calls.count { it.startsWith("loadUrl") })
        val indices = port.calls.indices.filter { port.calls[it].startsWith("loadUrl") }
        for (index in indices) {
            assertTrue(
                "每次加载前都必须先设 UA：$port.calls",
                port.calls.subList(0, index).any { it.startsWith("setUserAgent") },
            )
        }
        assertEquals("第二次用的是新 UA", "setUserAgent:$ua v2", port.calls.filter { it.startsWith("setUserAgent") }.last())
    }

    @Test
    fun `last opened is exposed for diagnostics`() {
        val port = RecordingPort()
        val host = WebViewHost(port)
        assertNull(host.lastOpened)
        val opened = host.open(page())
        assertEquals(opened, host.lastOpened)
    }

    @Test
    fun `navigation interception blocks every non http scheme`() {
        val port = RecordingPort()
        val logs = ArrayList<String>()
        val host = WebViewHost(port, log = { logs += it })

        assertFalse("http 放行", host.shouldBlockNavigation("https://example.com/x"))
        assertTrue("javascript 拦截", host.shouldBlockNavigation("javascript:alert(1)"))
        assertTrue("file 拦截", host.shouldBlockNavigation("file:///sdcard/a"))
        assertTrue("自定义 scheme 拦截", host.shouldBlockNavigation("intent://x#Intent;end"))
        assertTrue("空 url 拦截", host.shouldBlockNavigation(null))
        assertTrue("拦截要留日志", logs.any { it.contains("blocked navigation") })

        val decision = host.navigationDecision("tel:10086")
        assertTrue("tel 的结论是二次确认外跳", decision is UrlDecision.OpenExternal)
    }

    @Test
    fun `blocked navigation log is redacted`() {
        val port = RecordingPort()
        val logs = ArrayList<String>()
        val host = WebViewHost(port, log = { logs += it })
        // 注意：http(s) 是放行的，不会进拦截日志；这里用真正会被拦下的输入
        host.shouldBlockNavigation("intent://scan/?token=secret#Intent;end")
        host.shouldBlockNavigation("javascript:alert(document.cookie)")
        host.shouldBlockNavigation("tel:10086")
        host.shouldBlockNavigation("https://") // 没有 host 的畸形 http 也会被拦

        val joined = logs.joinToString("\n")
        assertTrue("仍然要记录被拦截", joined.contains("blocked navigation"))
        assertTrue("http 只留 scheme+host（畸形时打占位）", joined.contains("https:(opaque)"))
        assertFalse("不能带 query（§8.3）", joined.contains("token=secret") || joined.contains("?"))
        assertFalse("不能出现 #", joined.contains("#"))
        assertFalse("不能带 javascript payload", joined.contains("document.cookie"))
        assertFalse("不能带电话号码", joined.contains("10086"))
        assertTrue("要能看出决策类型", joined.contains("show_only:UNSAFE_SCHEME"))
        assertTrue(joined.contains("open_external:DIALER"))
    }

    @Test
    fun `stop loading and destroy are delegated`() {
        val port = RecordingPort()
        val host = WebViewHost(port)
        host.stopLoading()
        host.destroy()
        assertEquals(listOf("stopLoading", "destroy"), port.calls)
    }
}
