package com.scope.scanner.proxy

import com.scope.scanner.data.ProxySettings
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [ProxyConfig] 的校验与端点解析（计划书 §6.7）：
 * host 非空、端口 1–65535、SOCKS5 不接受 http scheme、凭据成对出现、日志打码。
 */
class ProxyConfigTest {

    private fun http(host: String = "127.0.0.1", port: Int = 8080) =
        ProxyConfig(mode = ProxyMode.HTTP, host = host, port = port)

    @Test
    fun defaultsAreOff() {
        val config = ProxyConfig.Default
        assertEquals(ProxyMode.OFF, config.mode)
        assertFalse(config.isEnabled)
        assertNull("关闭模式不校验字段", config.validate())
        assertTrue(config.isValid)
    }

    @Test
    fun validatesHostAndPort() {
        assertEquals(ProxyConfigError.HOST_REQUIRED, http(host = "  ").validate())
        assertEquals(ProxyConfigError.HOST_INVALID, http(host = "host/path").validate())
        assertEquals(ProxyConfigError.HOST_INVALID, http(host = "host name").validate())
        assertEquals(ProxyConfigError.HOST_INVALID, http(host = "user@host").validate())
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE, http(port = 0).validate())
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE, http(port = 65536).validate())
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE, http(port = -1).validate())
        assertNull(http(port = 1).validate())
        assertNull(http(port = 65535).validate())
        assertNull(http(host = "[::1]").validate())
        assertEquals(ProxyConfigError.HOST_INVALID, http(host = "::1").validate())
    }

    @Test
    fun credentialsMustBePaired() {
        assertEquals(
            ProxyConfigError.CREDENTIALS_INCOMPLETE,
            http().copy(password = "secret").validate(),
        )
        assertNull(http().copy(username = "alice", password = "secret").validate())
        assertNull(http().copy(username = "alice").validate())
    }

    @Test
    fun endpointAndToStringNeverLeakCredentials() {
        val config = http(host = "proxy.example.com", port = 3128)
            .copy(username = "alice", password = "s3cret-token")
        assertEquals("http://proxy.example.com:3128", config.endpoint())
        assertEquals("http://proxy.example.com:3128", config.hostPort.let { "http://" + it })
        val text = config.toString()
        assertFalse("toString 不得含密码：" + text, text.contains("s3cret-token"))
        assertFalse("toString 不得含用户名：" + text, text.contains("alice"))
        assertTrue(text.contains("<redacted>"))
        assertFalse(config.endpoint().contains("alice"))
    }

    @Test
    fun parsesEndpointInputForBothModes() {
        val httpParsed = ProxyConfig.fromInput(ProxyMode.HTTP, "http://1.2.3.4:8080")
        assertTrue(httpParsed is ProxyInputResult.Success)
        assertEquals("1.2.3.4", (httpParsed as ProxyInputResult.Success).config.host)
        assertEquals(8080, httpParsed.config.port)

        val socksParsed = ProxyConfig.fromInput(ProxyMode.SOCKS5, "socks5://proxy.example.com:1080")
        assertTrue(socksParsed is ProxyInputResult.Success)
        assertEquals(1080, (socksParsed as ProxyInputResult.Success).config.port)

        val bare = ProxyConfig.fromInput(ProxyMode.HTTP, "127.0.0.1:3128")
        assertTrue(bare is ProxyInputResult.Success)
        assertEquals(3128, (bare as ProxyInputResult.Success).config.port)
    }

    @Test
    fun socks5RejectsHttpScheme() {
        val result = ProxyConfig.fromInput(ProxyMode.SOCKS5, "http://proxy.example.com:8080")
        assertTrue(result is ProxyInputResult.Failure)
        assertEquals(ProxyConfigError.SCHEME_NOT_ALLOWED, (result as ProxyInputResult.Failure).error)

        val httpWithSocks = ProxyConfig.fromInput(ProxyMode.HTTP, "socks5://proxy.example.com:1080")
        assertTrue(httpWithSocks is ProxyInputResult.Failure)
        assertEquals(ProxyConfigError.SCHEME_NOT_ALLOWED, (httpWithSocks as ProxyInputResult.Failure).error)
    }

    @Test
    fun inputFailureKeepsValidationSemantics() {
        val blank = ProxyConfig.fromInput(ProxyMode.HTTP, "   ")
        assertTrue(blank is ProxyInputResult.Failure)
        assertEquals(ProxyConfigError.HOST_REQUIRED, (blank as ProxyInputResult.Failure).error)

        val badPort = ProxyConfig.fromInput(ProxyMode.HTTP, "host:70000")
        assertTrue(badPort is ProxyInputResult.Failure)
        assertEquals(ProxyConfigError.PORT_OUT_OF_RANGE, (badPort as ProxyInputResult.Failure).error)
    }

    @Test
    fun bridgesToAndFromSettingsModel() {
        val runtime = http(host = "proxy.example.com", port = 3128)
            .copy(username = "alice", password = "s3cret", wifiOnly = true)
        val settings: ProxySettings = runtime.toProxySettings()
        assertEquals("http", settings.mode.wire)
        assertEquals("proxy.example.com", settings.host)
        assertEquals(3128, settings.port)
        assertEquals("alice", settings.username)
        assertEquals("s3cret", settings.password)
        assertTrue(settings.wifiOnly)

        val back = settings.toProxyConfig()
        assertEquals(runtime.mode, back.mode)
        assertEquals(runtime.host, back.host)
        assertEquals(runtime.port, back.port)
        assertEquals(runtime.username, back.username)
        assertEquals(runtime.password, back.password)
    }
}
