package com.scope.scanner.ui.state

import com.scope.scanner.data.ProxyMode
import com.scope.scanner.data.ProxySettings
import com.scope.scanner.proxy.ProxyConfigError
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 设置页代理表单（t28）：草稿 → t26 ProxyConfig 的校验映射 + 保存模型往返。
 *
 * 断言直接引用 [ProxyConfigError.message]，不复制文案：文案只有 proxy 包一处来源。
 */
class ProxyDraftTest {

    @Test
    fun offModeNeedsNoOtherInput() {
        val draft = ProxyDraft(mode = ProxyMode.OFF)
        assertTrue(draft.isValid)
        assertTrue(draft.fieldErrors().isValid)
        assertEquals(ProxyMode.OFF, draft.toSettings()!!.mode)
    }

    @Test
    fun hostRulesComeFromProxyConfig() {
        val missing = ProxyDraft(mode = ProxyMode.HTTP)
        assertEquals(ProxyConfigError.HOST_REQUIRED.message, missing.fieldErrors().hostError)

        val withScheme = ProxyDraft(mode = ProxyMode.HTTP, host = "http://proxy.local", portText = "8080")
        assertEquals(ProxyConfigError.HOST_INVALID.message, withScheme.fieldErrors().hostError)

        val withSpace = ProxyDraft(mode = ProxyMode.SOCKS5, host = "proxy local", portText = "1080")
        assertEquals(ProxyConfigError.HOST_INVALID.message, withSpace.fieldErrors().hostError)

        assertNull(ProxyDraft(mode = ProxyMode.HTTP, host = "10.0.0.2", portText = "8080").fieldErrors().hostError)
    }

    @Test
    fun portMustBeANumberInRange() {
        fun portError(text: String): String? =
            ProxyDraft(mode = ProxyMode.HTTP, host = "10.0.0.2", portText = text).fieldErrors().portError

        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE.message, portError(""))
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE.message, portError("80a"))
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE.message, portError("0"))
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE.message, portError("65536"))
        assertNull(portError("8080"))
        assertNull(portError("1"))
        assertNull(portError("65535"))
    }

    @Test
    fun credentialsNeedUsernameFirst() {
        val onlyPassword = ProxyDraft(
            mode = ProxyMode.HTTP,
            host = "10.0.0.2",
            portText = "8080",
            password = "p",
        )
        assertEquals(ProxyConfigError.CREDENTIALS_INCOMPLETE.message, onlyPassword.fieldErrors().credentialError)

        // 只填用户名是允许的（部分代理不需要密码）
        val onlyUser = ProxyDraft(mode = ProxyMode.HTTP, host = "10.0.0.2", portText = "8080", username = "u")
        assertTrue(onlyUser.fieldErrors().isValid)
    }

    @Test
    fun validDraftBecomesSettingsAndRoundTrips() {
        val draft = ProxyDraft(
            mode = ProxyMode.SOCKS5,
            host = "  10.1.2.3 ",
            portText = " 1080 ",
            username = " user ",
            password = "secret",
            wifiOnly = true,
        )
        val settings = draft.toSettings()
        assertTrue(settings != null)
        assertEquals(ProxySettings(ProxyMode.SOCKS5, "10.1.2.3", 1080, "user", "secret", true), settings)

        val roundTrip = ProxyDraft.from(settings!!)
        assertEquals(draft.copy(host = "10.1.2.3", portText = "1080", username = "user"), roundTrip)
    }

    @Test
    fun invalidDraftIsNotConvertible() {
        assertNull(ProxyDraft(mode = ProxyMode.HTTP).toSettings())
        assertNull(ProxyDraft(mode = ProxyMode.HTTP, host = "h", portText = "70000").toSettings())
        assertNull(ProxyDraft(mode = ProxyMode.HTTP, host = "h", portText = "80", password = "p").toSettings())
    }

    @Test
    fun savedSettingsWithoutPortShowEmptyPortField() {
        val draft = ProxyDraft.from(ProxySettings(mode = ProxyMode.HTTP, host = "10.0.0.2", port = null))
        assertEquals("", draft.portText)
        assertFalse(draft.isValid)
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE.message, draft.fieldErrors().portError)
    }
}
