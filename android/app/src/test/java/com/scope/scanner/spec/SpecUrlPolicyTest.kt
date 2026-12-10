package com.scope.scanner.spec

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 规格更新地址策略（t19）：https 任意域名；http 只允许 loopback；其他 scheme 拒绝。
 *
 * 与集成决策对应：App 的 WebView 允许明文 http（扫码目标），但**规格更新链路不允许公网明文**。
 */
class SpecUrlPolicyTest {

    @Test
    fun httpsIsAllowedForAnyHost() {
        assertTrue(SpecUrlPolicy.isAllowed("https://raw.githubusercontent.com/scope/scope-device-specs"))
        assertTrue(SpecUrlPolicy.isAllowed("HTTPS://example.com/manifest.json"))
        assertTrue(SpecUrlPolicy.isAllowed("https://127.0.0.1:8443/manifest.json"))
    }

    @Test
    fun httpIsAllowedOnlyForLoopback() {
        assertTrue(SpecUrlPolicy.isAllowed("http://127.0.0.1:8080/manifest.json"))
        assertTrue(SpecUrlPolicy.isAllowed("http://localhost:8080/manifest.json"))
        assertTrue(SpecUrlPolicy.isAllowed("http://LOCALHOST:8080/manifest.json"))
        assertTrue(SpecUrlPolicy.isAllowed("http://[::1]:8080/manifest.json"))

        assertFalse(SpecUrlPolicy.isAllowed("http://example.com/manifest.json"))
        assertFalse(SpecUrlPolicy.isAllowed("http://192.168.1.10:8080/manifest.json"))
        assertFalse(SpecUrlPolicy.isAllowed("http://10.0.0.2/manifest.json"))
    }

    @Test
    fun otherSchemesAndRelativePathsAreRejected() {
        listOf(
            "file:///etc/passwd",
            "ftp://example.com/spec.json",
            "content://scope/spec",
            "//example.com/manifest.json",
            "/relative/manifest.json",
            "",
        ).forEach { url ->
            assertFalse("应拒绝 $url", SpecUrlPolicy.isAllowed(url))
        }
    }

    @Test
    fun transportRejectsPublicCleartextBeforeConnecting() {
        val error = assertThrows(SpecUpdateException::class.java) {
            HttpUrlTransport(connectTimeoutMs = 200, readTimeoutMs = 200)
                .get("http://example.com/spec/manifest.json")
        }
        assertEquals(SpecErrorCode.Network, error.code)
        assertTrue(error.message.orEmpty().contains("拒绝非 https"))
    }

    @Test
    fun transportAllowsLoopbackHttpAndFailsAtConnectLayer() {
        // 端口 1 必然连不上：证明策略放行 loopback，失败原因来自连接而不是地址策略。
        val error = assertThrows(SpecUpdateException::class.java) {
            HttpUrlTransport(connectTimeoutMs = 200, readTimeoutMs = 200)
                .get("http://127.0.0.1:1/manifest.json")
        }
        assertEquals(SpecErrorCode.Network, error.code)
        assertFalse(error.message.orEmpty().contains("拒绝非 https"))
    }
}
