package com.scope.scanner.browser

import com.scope.scanner.scan.ScanResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 协议白名单（计划书 §6.5 全表）与 WebView 导航拦截。
 *
 * 表里的每一行都要有一条用例：`http(s)` 内置打开、纯文本只展示、`tel/mailto/sms/weixin`
 * 二次确认外跳、`javascript/file/content/intent/data` 绝不执行。
 */
class UrlPolicyTest {

    private fun showOnly(raw: String, reason: UrlDecision.Reason): UrlDecision.ShowOnly {
        val decision = UrlPolicy.classify(raw)
        assertTrue("期望 ShowOnly，实际 $decision", decision is UrlDecision.ShowOnly)
        val show = decision as UrlDecision.ShowOnly
        assertEquals("原因不符：$decision", reason, show.reason)
        assertEquals("ShowOnly 必须保留原文", raw, show.raw)
        return show
    }

    private fun internal(raw: String): UrlDecision.OpenInternal {
        val decision = UrlPolicy.classify(raw)
        assertTrue("期望 OpenInternal，实际 $decision", decision is UrlDecision.OpenInternal)
        return decision as UrlDecision.OpenInternal
    }

    private fun external(raw: String, target: UrlDecision.ExternalTarget): UrlDecision.OpenExternal {
        val decision = UrlPolicy.classify(raw)
        assertTrue("期望 OpenExternal，实际 $decision", decision is UrlDecision.OpenExternal)
        val ext = decision as UrlDecision.OpenExternal
        assertEquals("外跳目标不符", target, ext.target)
        assertTrue("外跳必须二次确认", ext.requiresConfirm)
        return ext
    }

    // ---- http(s)：内置打开 ----

    @Test
    fun `https url opens internally unchanged`() {
        val d = internal("https://example.com/a?b=1#c")
        assertEquals("https://example.com/a?b=1#c", d.url)
        assertFalse("本来就带 scheme，不该标记补全", d.schemeCompleted)
    }

    @Test
    fun `http url opens internally`() {
        assertEquals("http://example.com/", internal("http://example.com/").url)
    }

    @Test
    fun `http requires confirmation while https does not`() {
        // known-limits L15：明文目标只应在用户确认后打开；https 仍走系统证书校验
        assertTrue("http 必须二次确认", internal("http://example.com/a").requiresConfirm)
        assertFalse("https 不该再确认", internal("https://example.com/a").requiresConfirm)
        assertFalse("补全后的目标默认 https", internal("example.com/a").requiresConfirm)
        assertFalse("协议相对地址补全后也是 https", internal("//example.com/a").requiresConfirm)
    }

    @Test
    fun `uppercase scheme is normalised to lowercase`() {
        assertEquals("https://Example.com/X", internal("HTTPS://Example.com/X").url)
    }

    @Test
    fun `surrounding whitespace and zero width chars are trimmed`() {
        val d = internal("\u200B https://example.com/p \uFEFF")
        assertEquals("https://example.com/p", d.url)
    }

    @Test
    fun `long https url is not auto opened`() {
        val raw = "https://example.com/" + "a".repeat(ScanResult.MAX_AUTO_OPEN_CHARS)
        showOnly(raw, UrlDecision.Reason.TOO_LONG)
    }

    @Test
    fun `long javascript payload still classified as unsafe not long`() {
        val raw = "javascript:" + "alert(1);".repeat(400)
        assertTrue("危险协议优先于超长判定", raw.length > ScanResult.MAX_AUTO_OPEN_CHARS)
        showOnly(raw, UrlDecision.Reason.UNSAFE_SCHEME)
    }

    // ---- 危险协议：只展示，绝不执行 ----

    @Test
    fun `javascript scheme is never executed`() {
        assertEquals(
            UrlDecision.Reason.UNSAFE_SCHEME,
            showOnly("javascript:alert(1)", UrlDecision.Reason.UNSAFE_SCHEME).reason,
        )
    }

    @Test
    fun `javascript scheme is case insensitive`() {
        showOnly("JavaScript:alert(1)", UrlDecision.Reason.UNSAFE_SCHEME)
        showOnly("JAVASCRIPT:alert(1)", UrlDecision.Reason.UNSAFE_SCHEME)
    }

    @Test
    fun `file content intent data blob about are all unsafe`() {
        for (raw in listOf(
            "file:///sdcard/secret.txt",
            "content://media/external/images/1",
            "intent://scan/#Intent;scheme=zxing;end",
            "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
            "blob:https://example.com/2f4a",
            "about:blank",
            "chrome://settings",
        )) {
            showOnly(raw, UrlDecision.Reason.UNSAFE_SCHEME)
        }
    }

    // ---- 外跳：二次确认 ----

    @Test
    fun `tel goes to dialer with confirmation`() {
        assertEquals("tel:10086", external("tel:10086", UrlDecision.ExternalTarget.DIALER).uri)
    }

    @Test
    fun `sms and smsto go to sms`() {
        external("sms:10086?body=hi", UrlDecision.ExternalTarget.SMS)
        external("smsto:10086:hi", UrlDecision.ExternalTarget.SMS)
    }

    @Test
    fun `mailto goes to mail`() {
        assertEquals("mailto:a@b.com", external("mailto:a@b.com", UrlDecision.ExternalTarget.MAIL).uri)
    }

    @Test
    fun `weixin deep link goes to wechat`() {
        external("weixin://dl/business/?t=abc", UrlDecision.ExternalTarget.WECHAT)
    }

    @Test
    fun `weixin scheme is case insensitive`() {
        external("WEIXIN://dl/business/", UrlDecision.ExternalTarget.WECHAT)
    }

    // ---- 无 scheme：补 https:// ----

    @Test
    fun `bare domain is completed with https and flagged`() {
        val d = internal("example.com")
        assertEquals("https://example.com", d.url)
        assertTrue("必须标记已补全协议（结果页要提示）", d.schemeCompleted)
    }

    @Test
    fun `bare domain with path query and port`() {
        val d = internal("www.example.com:8443/a/b?c=d")
        assertEquals("https://www.example.com:8443/a/b?c=d", d.url)
        assertTrue(d.schemeCompleted)
    }

    @Test
    fun `protocol relative url is completed`() {
        assertEquals("https://example.com/a", internal("//example.com/a").url)
    }

    @Test
    fun `localhost with port is completed`() {
        assertEquals("https://localhost:8080/x", internal("localhost:8080/x").url)
    }

    @Test
    fun `host with port is not mistaken for a scheme`() {
        assertNull("example.com:8080 的 example.com 不是 scheme", UrlPolicy.schemeOf("example.com:8080"))
        assertEquals("https", UrlPolicy.schemeOf("https://example.com"))
    }

    // ---- 纯文本 / 畸形 ----

    @Test
    fun `plain text with spaces is shown only`() {
        showOnly("hello world", UrlDecision.Reason.PLAIN_TEXT)
    }

    @Test
    fun `chinese text is shown only`() {
        showOnly("这是一段中文内容，不是链接", UrlDecision.Reason.PLAIN_TEXT)
    }

    @Test
    fun `numeric barcode payload is shown only`() {
        showOnly("6901234567892", UrlDecision.Reason.PLAIN_TEXT)
    }

    @Test
    fun `hostname without dot is shown only`() {
        showOnly("example", UrlDecision.Reason.PLAIN_TEXT)
    }

    @Test
    fun `empty and blank are malformed`() {
        showOnly("", UrlDecision.Reason.MALFORMED)
        showOnly("   ", UrlDecision.Reason.MALFORMED)
        showOnly("\u200B\uFEFF", UrlDecision.Reason.MALFORMED)
    }

    @Test
    fun `http without host is malformed`() {
        showOnly("https://", UrlDecision.Reason.MALFORMED)
        showOnly("http:///path", UrlDecision.Reason.MALFORMED)
    }

    // ---- WebView 侧第二层拦截 ----

    @Test
    fun `only http and https are navigable inside webview`() {
        assertTrue(UrlPolicy.isWebNavigable("https://example.com"))
        assertTrue(UrlPolicy.isWebNavigable("HTTP://example.com"))
        assertFalse("javascript 不能进 WebView", UrlPolicy.isWebNavigable("javascript:alert(1)"))
        assertFalse("file 不能进 WebView", UrlPolicy.isWebNavigable("file:///etc/passwd"))
        assertFalse("intent 不能进 WebView", UrlPolicy.isWebNavigable("intent://x"))
        assertFalse("tel 不能进 WebView", UrlPolicy.isWebNavigable("tel:10086"))
        assertFalse("空串不能进 WebView", UrlPolicy.isWebNavigable(""))
        assertFalse("null 不能进 WebView", UrlPolicy.isWebNavigable(null))
        assertFalse("没有 host 不算可导航", UrlPolicy.isWebNavigable("https://"))
    }

    @Test
    fun `navigation decision is null for http and a block decision otherwise`() {
        assertNull("http(s) 放行", UrlPolicy.navigationDecision("https://example.com/x"))
        val blocked = UrlPolicy.navigationDecision("javascript:alert(1)")
        assertTrue(blocked is UrlDecision.ShowOnly)
        assertEquals(UrlDecision.Reason.UNSAFE_SCHEME, (blocked as UrlDecision.ShowOnly).reason)
        val external = UrlPolicy.navigationDecision("tel:10086")
        assertTrue("tel 在页面里被点也要走二次确认", external is UrlDecision.OpenExternal)
    }

    @Test
    fun `long in page url is still navigable inside webview`() {
        val long = "https://example.com/?q=" + "x".repeat(ScanResult.MAX_AUTO_OPEN_CHARS)
        assertTrue("站内跳转不受「超长不自动打开」限制", UrlPolicy.isWebNavigable(long))
    }
}
