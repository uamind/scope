package com.scope.scanner.app

import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.browser.WebViewProxy
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyTestCode
import com.scope.scanner.proxy.ProxyTestResult
import com.scope.scanner.proxy.ProxyTester
import com.scope.scanner.ui.state.ScopeProxyPort
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 代理端口（t28 设置页的真实实现）：把 t26 的 ProxyConfig 接到运行时。
 *
 * - [test]：经代理请求一次探针地址（[ProxyTester]），与规格更新走同一条出口路径；
 *   没配置数据源（探针地址为空）时直接给失败，不假装连通。
 * - [apply]：把配置落到内置 WebView（t27 的 [WebViewProxy]）：API<29 / 认证代理 / 失败
 *   都由 proxyStatus 如实给出，设置页直接把 message() 上屏。
 *
 * 两个方法都会阻塞在网络/内核回调上，统一切到 IO 线程。
 */
class AndroidProxyPort(
    private val webViewProxy: WebViewProxy,
    private val tester: ProxyTester,
    private val probeUrl: String,
) : ScopeProxyPort {

    override suspend fun test(config: ProxyConfig): ProxyTestResult = withContext(Dispatchers.IO) {
        if (probeUrl.isBlank()) {
            return@withContext ProxyTestResult(
                success = false,
                code = ProxyTestCode.NETWORK_ERROR,
                elapsedMs = 0,
                message = "没有可用的探针地址（规格数据源未配置）",
            )
        }
        tester.test(config, probeUrl)
    }

    override suspend fun apply(config: ProxyConfig): ProxyStatus = withContext(Dispatchers.IO) {
        webViewProxy.configure(config)
    }
}
