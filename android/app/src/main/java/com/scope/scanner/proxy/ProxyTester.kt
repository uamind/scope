package com.scope.scanner.proxy

import com.scope.scanner.spec.SpecHttpTransport
import com.scope.scanner.spec.SpecUpdateException
import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLException

/** 「测试连接」的结果码（wire 值给 UI/日志用；凭据永不出现）。 */
enum class ProxyTestCode(val wire: String, val description: String) {
    OK("proxy.ok", "连通"),
    DISABLED("proxy.disabled", "代理未启用"),
    INVALID_CONFIG("proxy.invalid_config", "代理配置不合法"),
    AUTH_REQUIRED("proxy.auth_required", "代理要求认证（HTTP 407）"),
    CONNECT_FAILED("proxy.connect_failed", "连接代理失败"),
    TLS_FAILED("proxy.tls_failed", "TLS 握手失败"),
    TIMEOUT("proxy.timeout", "连接超时"),
    HTTP_ERROR("proxy.http_error", "代理可达但响应异常"),
    NETWORK_ERROR("proxy.network_error", "网络错误"),
}

/**
 * 「测试连接」结果：耗时 + 结果码 + 已脱敏的说明。
 *
 * [message] 只允许出现 scheme://host:port（[ProxyConfig.endpoint]）与错误码描述，
 * 不出现完整 URL、用户名或密码。
 */
data class ProxyTestResult(
    val success: Boolean,
    val code: ProxyTestCode,
    val elapsedMs: Long,
    val httpStatus: Int? = null,
    val message: String,
) {
    override fun toString(): String = "ProxyTestResult(success=" + success + ", code=" + code.wire + ", elapsedMs=" + elapsedMs + ", httpStatus=" + httpStatus + ", message=" + message + ")"
}

/**
 * 经代理请求一个探针地址（通常是规格 manifest），返回可达性与耗时（计划书 §6.7）。
 *
 * [transportFactory] 必须把 [ProxyConfig] 应用到传输层（生产传
 * HttpUrlTransport(proxyConfig = { config })）；这样测试连接与正式更新走同一条出口路径。
 */
class ProxyTester(
    private val transportFactory: (ProxyConfig) -> SpecHttpTransport,
    private val clock: () -> Long = { System.nanoTime() },
) {

    fun test(config: ProxyConfig, probeUrl: String): ProxyTestResult {
        if (config.mode == ProxyMode.OFF) {
            return ProxyTestResult(false, ProxyTestCode.DISABLED, 0, null, "代理未启用")
        }
        val validation = config.validate()
        if (validation != null) {
            return ProxyTestResult(false, ProxyTestCode.INVALID_CONFIG, 0, null, validation.message)
        }
        val started = clock()
        return try {
            val response = transportFactory(config).get(probeUrl)
            val elapsed = elapsedMillis(started)
            when {
                response.status == 407 -> ProxyTestResult(
                    success = false,
                    code = ProxyTestCode.AUTH_REQUIRED,
                    elapsedMs = elapsed,
                    httpStatus = response.status,
                    message = "经 " + config.endpoint() + " 测试失败：" + ProxyTestCode.AUTH_REQUIRED.description,
                )
                response.status in 200..399 || response.status == 404 -> ProxyTestResult(
                    success = true,
                    code = ProxyTestCode.OK,
                    elapsedMs = elapsed,
                    httpStatus = response.status,
                    message = "经 " + config.endpoint() + " 连通（HTTP " + response.status + "，" + elapsed + " ms）",
                )
                else -> ProxyTestResult(
                    success = false,
                    code = ProxyTestCode.HTTP_ERROR,
                    elapsedMs = elapsed,
                    httpStatus = response.status,
                    message = "经 " + config.endpoint() + " 响应异常（HTTP " + response.status + "）",
                )
            }
        } catch (error: SpecUpdateException) {
            val elapsed = elapsedMillis(started)
            val code = classify(error)
            ProxyTestResult(
                success = false,
                code = code,
                elapsedMs = elapsed,
                httpStatus = null,
                message = "经 " + config.endpoint() + " 测试失败：" + code.description,
            )
        } catch (error: RuntimeException) {
            val elapsed = elapsedMillis(started)
            ProxyTestResult(
                success = false,
                code = ProxyTestCode.NETWORK_ERROR,
                elapsedMs = elapsed,
                httpStatus = null,
                message = "经 " + config.endpoint() + " 测试失败：" + ProxyTestCode.NETWORK_ERROR.description,
            )
        }
    }

    private fun elapsedMillis(started: Long): Long {
        val delta = (clock() - started) / 1_000_000L
        return if (delta < 0L) 0L else delta
    }

    /** 按原因链分类：超时 / TLS / 连不上 / 其他网络错误。 */
    private fun classify(error: SpecUpdateException): ProxyTestCode {
        var cause: Throwable? = error
        while (cause != null) {
            when (cause) {
                is SocketTimeoutException -> return ProxyTestCode.TIMEOUT
                is SSLException -> return ProxyTestCode.TLS_FAILED
                is ConnectException -> return ProxyTestCode.CONNECT_FAILED
                is UnknownHostException -> return ProxyTestCode.CONNECT_FAILED
                is NoRouteToHostException -> return ProxyTestCode.CONNECT_FAILED
            }
            cause = cause.cause
        }
        return ProxyTestCode.NETWORK_ERROR
    }
}
