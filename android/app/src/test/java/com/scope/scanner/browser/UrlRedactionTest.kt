package com.scope.scanner.browser

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 日志脱敏（评审 R5 / 计划书 §8.3）：拦截日志只能出现 scheme + host，不许带 query/fragment/path。
 *
 * 为什么较真：这些日志在 release 包里照样进 logcat，并被崩溃上报顺带带走；
 * 扫码结果里的短链参数、带 token 的落地页 URL 一旦进日志就等于外泄。
 */
class UrlRedactionTest {

    @Test
    fun `http url keeps only scheme and host`() {
        assertEquals("https://example.com", UrlRedaction.forLog("https://example.com/a/b?token=secret#frag"))
        assertEquals("https://example.com:8443", UrlRedaction.forLog("https://example.com:8443/x?y=1"))
        assertEquals("http://example.com", UrlRedaction.forLog("http://example.com"))
    }

    @Test
    fun `user info is dropped`() {
        val redacted = UrlRedaction.forLog("https://user:pass@example.com/private?q=1")
        assertEquals("https://user:pass@example.com".length > "https://example.com".length, true)
        assertEquals("https://example.com", redacted)
        assertFalse("不许带 password", redacted.contains("pass"))
    }

    @Test
    fun `query fragment and path never appear`() {
        for (url in listOf(
            "https://example.com/path?secret=1#frag",
            "https://evil.example.com/?a=1&b=2",
            "http://example.com:8080/x/y/z?session=abc#top",
        )) {
            val redacted = UrlRedaction.forLog(url)
            assertFalse("不能带 query：$redacted", redacted.contains("?"))
            assertFalse("不能带 fragment：$redacted", redacted.contains("#"))
            assertFalse("不能带 path：$redacted", redacted.contains("/path"))
            assertFalse("不能带参数值：$redacted", redacted.contains("secret") || redacted.contains("session"))
        }
    }

    @Test
    fun `dangerous schemes lose their payload entirely`() {
        assertEquals("javascript:", UrlRedaction.forLog("javascript:alert(document.cookie)"))
        assertEquals("data:", UrlRedaction.forLog("data:text/html;base64,PHNjcmlwdD4="))
        assertEquals("intent:", UrlRedaction.forLog("intent://scan/#Intent;scheme=zxing;end"))
        assertEquals("tel:", UrlRedaction.forLog("tel:10086"))
        assertEquals("weixin:", UrlRedaction.forLog("weixin://dl/business/?t=secret"))
    }

    @Test
    fun `opaque inputs never fall back to the original text`() {
        assertEquals("(opaque)", UrlRedaction.forLog("example.com/a?b=1"))
        assertEquals("(opaque)", UrlRedaction.forLog("这是一段中文内容"))
        assertEquals("(empty)", UrlRedaction.forLog(null))
        assertEquals("(empty)", UrlRedaction.forLog("   "))
        assertEquals("https:(opaque)", UrlRedaction.forLog("https://"))
    }

    @Test
    fun `decision kind carries no url content`() {
        assertEquals("none", UrlRedaction.decisionKind(null))
        assertEquals(
            "open_internal",
            UrlRedaction.decisionKind(UrlDecision.OpenInternal(raw = "https://a", url = "https://a")),
        )
        assertEquals(
            "open_external:DIALER",
            UrlRedaction.decisionKind(
                UrlDecision.OpenExternal("tel:1", "tel:1", UrlDecision.ExternalTarget.DIALER),
            ),
        )
        assertEquals(
            "show_only:UNSAFE_SCHEME",
            UrlRedaction.decisionKind(UrlDecision.ShowOnly("javascript:1", UrlDecision.Reason.UNSAFE_SCHEME)),
        )
        assertFalse(
            "决策类型里不能出现原始 URL",
            UrlRedaction.decisionKind(UrlDecision.ShowOnly("javascript:alert(1)", UrlDecision.Reason.PLAIN_TEXT))
                .contains("alert"),
        )
    }

    @Test
    fun `uppercase scheme is normalised in the log`() {
        val redacted = UrlRedaction.forLog("HTTPS://Example.com/Path?q=1")
        assertTrue("scheme 小写：$redacted", redacted.startsWith("https://"))
        assertFalse("path 不能出现", redacted.contains("Path"))
    }
}
