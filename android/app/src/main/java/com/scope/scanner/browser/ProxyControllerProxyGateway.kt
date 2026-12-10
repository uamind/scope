package com.scope.scanner.browser

import android.os.Build
import androidx.webkit.ProxyController
import androidx.webkit.WebViewFeature
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * [ProxyOverrideGateway] 的真实实现：调用 androidx.webkit 的 [ProxyController]（计划书 §6.7）。
 *
 * 只在 API 29+ 且 WebView 支持 `PROXY_OVERRIDE` 时可用；不满足时**主动抛
 * [ProxyOverrideException]**，而不是静默空转——上层据此给出「升级系统 / 升级 WebView」的提示。
 *
 * 线程：ProxyController 的回调由 [callbackExecutor] 执行，本类在调用线程上阻塞等待
 * （默认 5s 超时）。**不要在 Android 主线程调用**，用 IO 调度器包一层。
 */
class ProxyControllerProxyGateway(
    private val timeoutMs: Long = DEFAULT_TIMEOUT_MS,
    private val callbackExecutor: Executor = Executors.newSingleThreadExecutor(),
) : ProxyOverrideGateway {

    override fun apply(rule: String) {
        ensureSupported()
        val config = androidx.webkit.ProxyConfig.Builder()
            .addProxyRule(rule)
            .build()
        await("设置代理") { callback ->
            ProxyController.getInstance().setProxyOverride(config, callbackExecutor, callback)
        }
    }

    override fun clear() {
        ensureSupported()
        await("清除代理") { callback ->
            ProxyController.getInstance().clearProxyOverride(callbackExecutor, callback)
        }
    }

    private fun await(action: String, call: (Runnable) -> Unit) {
        val latch = CountDownLatch(1)
        call(Runnable { latch.countDown() })
        if (!latch.await(timeoutMs, TimeUnit.MILLISECONDS)) {
            throw ProxyOverrideException(action + "超时（" + timeoutMs + "ms）：WebView 没有回调")
        }
    }

    private fun ensureSupported() {
        if (Build.VERSION.SDK_INT < WebViewProxy.MIN_API) {
            throw ProxyOverrideException("API " + Build.VERSION.SDK_INT + " 不支持 ProxyController")
        }
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)) {
            throw ProxyOverrideException("System WebView 不支持 PROXY_OVERRIDE")
        }
    }

    companion object {
        const val DEFAULT_TIMEOUT_MS: Long = 5_000
    }
}

/**
 * 生产入口：按真实平台能力构造 [WebViewProxy]。
 *
 * `supportsProxyOverride()` 用短路求值——API < 29 时**不会**去问 WebViewFeature，
 * 避免在低版本上探测内核能力（也避免 Robolectric/单测里触发真实 WebView 初始化）。
 */
object AndroidWebViewProxy {

    fun create(
        gateway: ProxyOverrideGateway = ProxyControllerProxyGateway(),
        apiLevel: Int = Build.VERSION.SDK_INT,
    ): WebViewProxy = WebViewProxy(
        gateway = gateway,
        apiLevel = apiLevel,
        featureSupported = supportsProxyOverride(apiLevel),
    )

    /** 平台是否具备 WebView 进程级代理能力（计划书 §6.7 的版本门槛）。 */
    fun supportsProxyOverride(apiLevel: Int = Build.VERSION.SDK_INT): Boolean {
        if (apiLevel < WebViewProxy.MIN_API) return false
        return WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)
    }
}
