package com.scope.scanner.browser

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * WebView 安全开关（计划书 §6.1 逐项定死）。
 *
 * 这份表是「写死在代码里、不许 UI 改」的部分：任何一项被放松都要在 CI 里红。
 */
class WebViewConfigTest {

    @Test
    fun `default incognito config matches the plan table`() {
        val config = WebViewConfig.Incognito
        assertTrue("落地页基本都是 SPA", config.javaScriptEnabled)
        assertTrue("domStorage 必须开", config.domStorageEnabled)
        assertFalse("allowFileAccess 必须 false", config.allowFileAccess)
        assertFalse("allowContentAccess 必须 false", config.allowContentAccess)
        assertFalse(config.allowFileAccessFromFileUrls)
        assertFalse(config.allowUniversalAccessFromFileUrls)
        assertEquals("混合内容一律不放行", MixedContentMode.NEVER_ALLOW, config.mixedContentMode)
        assertFalse("新窗口一律同 WebView 打开", config.supportMultipleWindows)
        assertTrue("safe browsing 打开", config.safeBrowsingEnabled)
        assertFalse("视频落地页自动播", config.mediaPlaybackRequiresUserGesture)
        assertFalse("唯一 JS 通道用不到", config.javaScriptInterfaceEnabled)
        assertTrue("扫码是一次性会话", config.incognito)
        assertFalse("无痕关 Cookie", config.acceptCookies)
        assertFalse("无痕关第三方 Cookie", config.acceptThirdPartyCookies)
        assertEquals(CacheMode.NO_CACHE, config.cacheMode)
        assertTrue(config.clearCacheOnOpen)
        assertEquals("默认配置不能有任何安全违规", emptyList<String>(), config.violations())
    }

    @Test
    fun `persistent config keeps cookies but the same safety switches`() {
        val config = WebViewConfig.Persistent
        assertFalse(config.incognito)
        assertTrue(config.acceptCookies)
        assertEquals(CacheMode.DEFAULT, config.cacheMode)
        assertFalse(config.clearCacheOnOpen)
        assertEquals("非无痕也不能放松安全项", emptyList<String>(), config.violations())
    }

    @Test
    fun `for incognito picks the right preset`() {
        assertSame(WebViewConfig.Incognito, WebViewConfig.forIncognito(true))
        assertSame(WebViewConfig.Persistent, WebViewConfig.forIncognito(false))
    }

    @Test
    fun `every relaxed switch is reported as a violation`() {
        val tampered = listOf(
            WebViewConfig(javaScriptInterfaceEnabled = true) to "javaScriptInterface",
            WebViewConfig(allowFileAccess = true) to "allowFileAccess",
            WebViewConfig(allowContentAccess = true) to "allowContentAccess",
            WebViewConfig(allowFileAccessFromFileUrls = true) to "allowFileAccessFromFileUrls",
            WebViewConfig(allowUniversalAccessFromFileUrls = true) to "allowUniversalAccessFromFileUrls",
            WebViewConfig(mixedContentMode = MixedContentMode.ALWAYS_ALLOW) to "mixedContentMode",
            WebViewConfig(mixedContentMode = MixedContentMode.COMPATIBILITY) to "mixedContentMode",
            WebViewConfig(supportMultipleWindows = true) to "supportMultipleWindows",
            WebViewConfig(incognito = true, acceptThirdPartyCookies = true) to "第三方 Cookie",
            WebViewConfig(incognito = true, acceptCookies = true) to "Cookie",
            WebViewConfig(incognito = true, cacheMode = CacheMode.DEFAULT) to "缓存",
        )
        for ((config, expected) in tampered) {
            val violations = config.violations()
            assertTrue("放松 $expected 必须被拦下，实际 $violations", violations.any { it.contains(expected) })
        }
    }

    @Test
    fun `non incognito session may keep cookies without violating`() {
        assertEquals(
            emptyList<String>(),
            WebViewConfig(incognito = false, acceptCookies = true, cacheMode = CacheMode.DEFAULT).violations(),
        )
    }
}
