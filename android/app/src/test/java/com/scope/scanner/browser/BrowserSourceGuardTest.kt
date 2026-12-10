package com.scope.scanner.browser

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * 源码守卫：把「绝对不许出现」的 WebView 调用钉成测试。
 *
 * 这些行为在运行时很难断言（要起 Robolectric/真机），但一旦有人加回来就是安全回退
 * （计划书 §6.1：`addJavascriptInterface` 禁用、文件访问禁用、混合内容不放行）。
 *
 * 工作目录是模块目录（`android/app`，Gradle 默认），直接读 `src/main/java` 源码。
 */
class BrowserSourceGuardTest {

    private val sourceDir = File("src/main/java/com/scope/scanner/browser")

    private fun sources(): Map<String, String> {
        assumeTrue("在非 Gradle 环境运行则跳过（找不到 $sourceDir）", sourceDir.isDirectory)
        return sourceDir.listFiles { file -> file.extension == "kt" }!!
            .associate { it.name to it.readText(Charsets.UTF_8) }
    }

    @Test
    fun `no source file registers a javascript bridge`() {
        for ((name, text) in sources()) {
            assertFalse(
                "禁止 addJavascriptInterface（计划书 §6.1）：$name",
                text.contains("addJavascriptInterface("),
            )
        }
    }

    @Test
    fun `no source file enables file or content access`() {
        for ((name, text) in sources()) {
            assertFalse("allowFileAccess 必须保持 false：$name", text.contains("allowFileAccess = true"))
            assertFalse("allowContentAccess 必须保持 false：$name", text.contains("allowContentAccess = true"))
            assertFalse(
                "不许开 file 域跨域：$name",
                text.contains("allowUniversalAccessFromFileURLs = true"),
            )
        }
    }

    @Test
    fun `mixed content is mapped to never allow`() {
        val port = sources()["AndroidWebViewPort.kt"]
        assumeTrue("AndroidWebViewPort.kt 不存在则跳过", port != null)
        assertTrue(
            "混合内容必须映射到 MIXED_CONTENT_NEVER_ALLOW",
            port!!.contains("WebSettings.MIXED_CONTENT_NEVER_ALLOW"),
        )
        assertFalse(
            "不许把混合内容开成 always allow",
            port.contains("webView.settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW"),
        )
    }

    @Test
    fun `cookies are driven by config not hard coded on`() {
        val port = sources()["AndroidWebViewPort.kt"]
        assumeTrue("AndroidWebViewPort.kt 不存在则跳过", port != null)
        assertTrue("Cookie 开关必须来自配置", port!!.contains("setAcceptCookie(config.acceptCookies)"))
        assertFalse("不许硬编码打开 Cookie", port.contains("setAcceptCookie(true)"))
        assertFalse("不许硬编码打开第三方 Cookie", port.contains("setAcceptThirdPartyCookies(webView, true)"))
    }

    @Test
    fun `ua ordering contract stays documented in the host`() {
        val host = sources()["WebViewHost.kt"]
        assumeTrue("WebViewHost.kt 不存在则跳过", host != null)
        assertTrue("时序注释必须写明 UA 先于 loadUrl（§6.3-1）", host!!.contains("§6.3-1"))
        assertTrue("时序注释必须写明注入先于 loadUrl（§6.3-2）", host.contains("§6.3-2"))
        val uaLine = host.lines().indexOfFirst { it.contains("port.setUserAgent(page.userAgent)") }
        val loadLine = host.lines().indexOfFirst { it.contains("port.loadUrl(page.url)") }
        assertTrue("setUserAgent 必须出现在 loadUrl 之前", uaLine in 0 until loadLine)
    }
}
