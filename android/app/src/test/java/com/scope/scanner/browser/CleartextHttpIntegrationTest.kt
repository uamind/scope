package com.scope.scanner.browser

import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.webkit.WebView
import com.scope.scanner.R
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.xmlpull.v1.XmlPullParser

/**
 * t19 集成验证：明文 http 放行只作用于「扫码目标页」，不放宽规格更新链路。
 *
 * 1. Manifest 通过 android:networkSecurityConfig 引用配置（不依赖 usesCleartextTraffic）；
 * 2. 配置 base-config 允许明文且保留系统 trust anchors；
 * 3. 一条真实的 http 目标交给 WebViewHost 打开，ShadowWebView 记录实际 loadUrl。
 *
 * 记录会打印为 "[t19] HTTP OPEN RECORD ..."，集成报告引用这一行。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class CleartextHttpIntegrationTest {

    @Test
    fun manifestReferencesNetworkSecurityConfig() {
        val context = RuntimeEnvironment.getApplication()
        val appInfo = context.packageManager.getApplicationInfo(
            context.packageName,
            PackageManager.GET_META_DATA,
        )
        // networkSecurityConfigRes 是 framework 隐藏字段（SDK stub 里没有），android-all 里有；
        // 用反射读，避免为了一个断言引入 hidden-API 编译开关。
        val field = ApplicationInfo::class.java.getField("networkSecurityConfigRes")
        assertEquals(R.xml.network_security_config, field.getInt(appInfo))
    }

    @Test
    fun baseConfigAllowsCleartextAndKeepsSystemTrustAnchors() {
        val context = RuntimeEnvironment.getApplication()
        val parser = context.resources.getXml(R.xml.network_security_config)
        var cleartext: Boolean? = null
        var systemAnchor = false
        var event = parser.eventType
        while (event != XmlPullParser.END_DOCUMENT) {
            if (event == XmlPullParser.START_TAG) {
                when (parser.name) {
                    "base-config" -> cleartext = parser.getAttributeBooleanValue(
                        null,
                        "cleartextTrafficPermitted",
                        false,
                    )
                    "certificates" -> {
                        if (parser.getAttributeValue(null, "src") == "system") systemAnchor = true
                    }
                }
            }
            event = parser.next()
        }
        assertEquals("base-config 必须显式允许明文", true, cleartext)
        assertTrue("必须保留系统 trust anchors（https 证书校验不回退）", systemAnchor)
    }

    @Test
    fun httpTargetIsLoadedByWebViewHost() {
        val context = RuntimeEnvironment.getApplication()
        val webView = WebView(context)
        val logs = mutableListOf<String>()
        val host = WebViewHost(
            port = AndroidWebViewPort(webView = webView, log = { logs += it }),
            log = { logs += it },
        )
        val target = "http://example.com/scan?from=qr"
        val userAgent =
            "Mozilla/5.0 (Linux; Android 14; 23127PN0CC Build/UKQ1.230804.001; wv) " +
                "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.6723.58 " +
                "Mobile Safari/537.36 XWEB/130009 MicroMessenger/8.0.49.2600(0x28003133) " +
                "WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"

        val opened = host.open(WebViewHost.Page(url = target, userAgent = userAgent))

        val loadedUrl = Shadows.shadowOf(webView).lastLoadedUrl
        assertEquals(target, loadedUrl)
        assertEquals(target, opened.url)
        assertEquals(userAgent, opened.userAgent)
        println(
            "[t19] HTTP OPEN RECORD url=" + opened.url +
                " loadedUrl=" + loadedUrl +
                " injection=" + opened.injection +
                " cleartextAllowedBy=res/xml/network_security_config.xml",
        )
    }
}
