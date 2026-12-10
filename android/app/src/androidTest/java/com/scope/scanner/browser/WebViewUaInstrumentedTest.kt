package com.scope.scanner.browser

import android.graphics.Bitmap
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.webkit.WebViewFeature
import java.io.ByteArrayInputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/**
 * 真机/模拟器上的 UA 与指纹断言（评审 R3，计划书 §10.2 的 `WebViewUaInstrumentedTest`）。
 *
 * JVM 单测只能证明「同一个 UA 字符串被传给了 WebViewPort」；G5「页面读到的 `navigator.userAgent`
 * 与预设逐字节一致」必须由真 WebView 内核回答——本类就是那条证据。
 *
 * ## 设备要求
 * - Android 8.0+（`minSdk 26`）；
 * - System WebView 内核 ≥ 74（`WebViewFeature.DOCUMENT_START_SCRIPT`）。不满足时用
 *   [assumeTrue] **跳过**而不是失败，因为老内核的降级路径另有 JVM 测试覆盖；
 * - 不需要网络：本地页面由 [LocalPageClient] 的 `shouldInterceptRequest` 直接返回；
 * - CI 没有设备，只跑 `./gradlew :app:assembleDebugAndroidTest` 保证可编译；
 *   本类当前状态写作「**源码完成、待真机执行**」。
 *
 * ## 本机执行
 * ```bash
 * cd android
 * ./gradlew :app:connectedDebugAndroidTest \
 *   -Pandroid.testInstrumentationRunnerArguments.class=com.scope.scanner.browser.WebViewUaInstrumentedTest
 * ```
 */
@RunWith(AndroidJUnit4::class)
class WebViewUaInstrumentedTest {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()

    private lateinit var webView: WebView

    private val composedUa =
        "Mozilla/5.0 (Linux; Android 14; 23127PN0CC Build/UKQ1.230804.001; wv) " +
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/128.0.6613.127 Mobile Safari/537.36"

    private val fingerprint = Fingerprint(
        userAgent = composedUa,
        screenWidth = 393,
        screenHeight = 873,
        availWidth = 393,
        availHeight = 851,
        devicePixelRatio = "2.75",
        webglVendor = "Qualcomm",
        webglRenderer = "Adreno (TM) 750",
        canvasNoiseSeed = 4242,
    )

    @Before
    fun setUp() {
        assumeTrue(
            "需要 WebViewFeature.DOCUMENT_START_SCRIPT（System WebView 内核 ≥ 74）",
            WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT),
        )
        instrumentation.runOnMainSync {
            webView = WebView(instrumentation.targetContext)
        }
    }

    @After
    fun tearDown() {
        if (::webView.isInitialized) {
            instrumentation.runOnMainSync {
                webView.stopLoading()
                webView.loadUrl("about:blank")
                webView.destroy()
            }
        }
    }

    @Test
    fun userAgentIsSetBeforeLoadAndPageReportsComposedValue() {
        val port = newPort()
        val host = WebViewHost(port)
        val finished = CountDownLatch(1)
        installLocalPage(finished)

        // ---- loadUrl 之前：UA 已经写进内核设置（时序在 JVM 侧由 WebViewHostTimingTest 断言，
        //      这里证明内核真的接受了这个值，且此刻还没有发生任何导航）----
        instrumentation.runOnMainSync {
            port.applyConfig(WebViewConfig.Incognito)
            port.setUserAgent(composedUa)
            assertEquals(
                "loadUrl 之前 settings.userAgentString 必须已是合成 UA",
                composedUa,
                webView.settings.userAgentString,
            )
            host.open(
                WebViewHost.Page(
                    url = LOCAL_URL,
                    userAgent = composedUa,
                    fingerprint = fingerprint,
                ),
            )
        }

        assertTrue("本地页面必须在 10s 内加载完成", finished.await(10, TimeUnit.SECONDS))
        val report = readPageReport()

        // ---- loadUrl 之后：页面读到的值 ----
        assertEquals(
            "G5：navigator.userAgent 必须与预设逐字节一致",
            composedUa,
            report.getString("ua"),
        )
        assertEquals(
            "appVersion 必须是 UA 去掉 Mozilla/ 前缀（与 UA 同源，防止站点交叉校验）",
            FingerprintScript.appVersionOf(composedUa),
            report.getString("appVersion"),
        )
        assertEquals("screen.width 必须是注入值", fingerprint.screenWidth, report.getInt("screenW"))
        assertEquals("screen.height 必须是注入值", fingerprint.screenHeight, report.getInt("screenH"))
        assertEquals("devicePixelRatio 必须是注入值", 2.75, report.getDouble("dpr"), 0.0001)
    }

    @Test
    fun fingerprintedGlAndTimeZoneReachThePage() {
        val port = newPort()
        val host = WebViewHost(port)
        val finished = CountDownLatch(1)
        installLocalPage(finished)

        instrumentation.runOnMainSync {
            host.open(
                WebViewHost.Page(url = LOCAL_URL, userAgent = composedUa, fingerprint = fingerprint),
            )
        }
        assertTrue("本地页面必须在 10s 内加载完成", finished.await(10, TimeUnit.SECONDS))

        val report = readPageReport()
        assertEquals(
            "Intl 时区必须是注入值",
            fingerprint.timeZone,
            report.getString("timeZone"),
        )
        assertEquals(
            "getTimezoneOffset 必须与时区配套（东八区 = -480）",
            fingerprint.timeZoneOffsetMinutes,
            report.getInt("timeZoneOffset"),
        )
        if (report.isNull("glRenderer")) {
            // 设备/内核没有 WEBGL_debug_renderer_info 扩展时跳过该断言，不要伪造结果
            assumeTrue("设备没有 WEBGL_debug_renderer_info 扩展，跳过 WebGL 断言", false)
        }
        assertEquals(
            "WebGL UNMASKED_RENDERER_WEBGL 必须是注入值",
            fingerprint.webglRenderer,
            report.getString("glRenderer"),
        )
        assertEquals(
            "WebGL UNMASKED_VENDOR_WEBGL 必须是注入值",
            fingerprint.webglVendor,
            report.getString("glVendor"),
        )
    }

    @Test
    fun pageWithoutFingerprintStillGetsComposedUserAgentOnly() {
        val finished = CountDownLatch(1)
        installLocalPage(finished)
        val host = WebViewHost(newPort())

        instrumentation.runOnMainSync {
            host.open(WebViewHost.Page(url = LOCAL_URL, userAgent = composedUa, fingerprint = null))
        }
        assertTrue(finished.await(10, TimeUnit.SECONDS))

        val report = readPageReport()
        assertEquals("只设 UA 时页面 UA 仍然必须是合成值", composedUa, report.getString("ua"))
        assertFalse(
            "没有指纹时不该注入 screen（应保持设备真实值，不编造）",
            report.getInt("screenW") == fingerprint.screenWidth!! &&
                report.getInt("screenH") == fingerprint.screenHeight!!,
        )
    }

    // ------------------------------------------------------------------
    // 工具
    // ------------------------------------------------------------------

    private fun newPort(): AndroidWebViewPort = AndroidWebViewPort(
        webView = webView,
        allowedOriginRules = setOf("*"),
        onBlockedNavigation = {},
        onProgress = {},
        log = {},
    )

    /** 用本地响应替换主文档，避免仪器测试依赖网络。 */
    private fun installLocalPage(finished: CountDownLatch) {
        instrumentation.runOnMainSync {
            val inner = webView.webViewClient
            webView.webViewClient = LocalPageClient(inner) { finished.countDown() }
        }
    }

    private fun readPageReport(): JSONObject {
        val raw = evaluateJson(REPORT_JS)
        assertNotNull("evaluateJavascript 没有返回结果", raw)
        assertTrue("页面脚本必须返回 JSON 对象，实际：$raw", raw!!.startsWith("{"))
        return JSONObject(raw)
    }

    /** 在主线程执行脚本并等待回调（`evaluateJavascript` 必须在主线程）。 */
    private fun evaluateJson(script: String): String? {
        val latch = CountDownLatch(1)
        var result: String? = null
        instrumentation.runOnMainSync {
            webView.evaluateJavascript(script) { value ->
                result = value
                latch.countDown()
            }
        }
        assertTrue("evaluateJavascript 超时", latch.await(10, TimeUnit.SECONDS))
        return result
    }

    /** 本地页面客户端：主文档直接由内存返回，其余请求一律拒绝（测试不联网）。 */
    private class LocalPageClient(
        private val inner: WebViewClient,
        private val onFinished: () -> Unit,
    ) : WebViewClient() {

        override fun shouldInterceptRequest(
            view: WebView,
            request: WebResourceRequest,
        ): WebResourceResponse? {
            if (!request.url.toString().startsWith(LOCAL_URL)) return null
            return WebResourceResponse(
                "text/html",
                "utf-8",
                ByteArrayInputStream("<html><body>scope</body></html>".toByteArray()),
            )
        }

        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
            inner.shouldOverrideUrlLoading(view, request)

        override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
            inner.onPageStarted(view, url, favicon)
        }

        override fun onPageFinished(view: WebView, url: String?) {
            inner.onPageFinished(view, url)
            onFinished()
        }
    }

    private companion object {
        /** 本地假页面的地址：必须以 http(s) 开头，否则 [WebViewHost.open] 会拒绝。 */
        const val LOCAL_URL: String = "https://scope.test/landing"

        /** 一次性把所有要断言的值取回来，减少跨进程 evaluateJavascript 的往返。 */
        val REPORT_JS: String = """
            (function(){
              var gl=null, glVendor=null;
              try {
                var c=document.createElement('canvas').getContext('webgl');
                if (c) {
                  var e=c.getExtension('WEBGL_debug_renderer_info');
                  if (e) {
                    gl=c.getParameter(e.UNMASKED_RENDERER_WEBGL);
                    glVendor=c.getParameter(e.UNMASKED_VENDOR_WEBGL);
                  }
                }
              } catch (err) {}
              var tz=null, offset=null;
              try {
                tz=new Intl.DateTimeFormat().resolvedOptions().timeZone;
                offset=new Date().getTimezoneOffset();
              } catch (err) {}
              return {
                ua: navigator.userAgent,
                appVersion: navigator.appVersion,
                screenW: window.screen.width,
                screenH: window.screen.height,
                dpr: window.devicePixelRatio,
                glRenderer: gl,
                glVendor: glVendor,
                timeZone: tz,
                timeZoneOffset: offset
              };
            })()
        """.trimIndent()
    }
}
