package com.scope.scanner.spec

import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxySupport
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/**
 * 更新链路用到的 HTTP 抽象。抽出来是为了：
 * 1) 单测能起本地 [com.sun.net.httpserver.HttpServer] 走真实 HTTP，而不是 mock 掉网络层；
 * 2) 断网、超时、非 200 都能在测试里精确构造。
 *
 * 只发 GET：manifest 与数据文件都是静态资源，契约见计划书 §4.2。
 */
interface SpecHttpTransport {

    /** 发 GET；[ifNoneMatch] 非空时带 `If-None-Match`（manifest 的 ETag 协商）。 */
    fun get(url: String, ifNoneMatch: String? = null): SpecHttpResponse
}

/** 一次 HTTP 响应：[body] 是原始字节（304/404 时为空）。 */
class SpecHttpResponse(
    val status: Int,
    val body: ByteArray,
    val etag: String?,
) {
    val isOk: Boolean get() = status == HttpURLConnection.HTTP_OK

    val isNotModified: Boolean get() = status == HttpURLConnection.HTTP_NOT_MODIFIED

    val isNotFound: Boolean get() = status == HttpURLConnection.HTTP_NOT_FOUND

    override fun toString(): String = "SpecHttpResponse(status=" + status + ", bytes=" + body.size + ", etag=" + etag + ")"
}

/**
 * 基于 [HttpURLConnection] 的实现（Android/JVM 都有，不引 OkHttp）。
 *
 * 注意**不主动要 gzip**：契约要求 sha256 对原始字节取摘要（§4.3），
 * 让传输保持 identity 就不用担心「压缩流哈希」还是「解压后哈希」。
 */
class HttpUrlTransport(
    private val connectTimeoutMs: Int = DEFAULT_CONNECT_TIMEOUT_MS,
    private val readTimeoutMs: Int = DEFAULT_READ_TIMEOUT_MS,
    private val userAgent: String = DEFAULT_USER_AGENT,
    /**
     * 每次请求都读一次代理配置（t26）：返回 null / 关闭 / 非法 = 直连，
     * 与引入代理前行为完全一致；返回有效配置则走 java.net.Proxy（HTTP / SOCKS）。
     * 传闭包而不是值，让开关与改密的下一次请求立即生效。
     */
    private val proxyConfig: () -> ProxyConfig? = { null },
) : SpecHttpTransport {

    override fun get(url: String, ifNoneMatch: String?): SpecHttpResponse {
        // 先过地址策略：https 任意域名；http 仅 loopback（本机测试/离线镜像）。
        // 公网明文直接拒绝在连接之前，避免把「下载规格」暴露给中间人。
        SpecUrlPolicy.requireAllowed(url)
        // 代理只改出口、不改 TLS：URL 仍是 https，证书校验照旧。
        val proxySettings = proxyConfig()
        val proxy = ProxySupport.javaProxy(proxySettings)
        ProxySupport.apply(proxySettings)
        val connection = try {
            if (proxy == null) {
                URL(url).openConnection() as HttpURLConnection
            } else {
                URL(url).openConnection(proxy) as HttpURLConnection
            }
        } catch (error: IOException) {
            throw SpecUpdateException(SpecErrorCode.Network, "打不开 " + url + "：" + error.message, error)
        }
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = connectTimeoutMs
            connection.readTimeout = readTimeoutMs
            connection.instanceFollowRedirects = true
            connection.useCaches = false
            connection.setRequestProperty("User-Agent", userAgent)
            connection.setRequestProperty("Accept", "application/json, application/octet-stream;q=0.9, */*;q=0.5")
            if (!ifNoneMatch.isNullOrBlank()) {
                connection.setRequestProperty("If-None-Match", ifNoneMatch)
            }
            val status = connection.responseCode
            val etag = connection.getHeaderField("ETag")
            val body = if (status == HttpURLConnection.HTTP_OK) {
                connection.inputStream.use { it.readBytes() }
            } else {
                ByteArray(0)
            }
            return SpecHttpResponse(status = status, body = body, etag = etag)
        } catch (error: IOException) {
            throw SpecUpdateException(SpecErrorCode.Network, "GET " + url + " 失败：" + error.message, error)
        } finally {
            connection.disconnect()
        }
    }

    companion object {
        const val DEFAULT_CONNECT_TIMEOUT_MS: Int = 10_000
        const val DEFAULT_READ_TIMEOUT_MS: Int = 30_000
        const val DEFAULT_USER_AGENT: String = "SCOPE-SpecUpdater/1.0 (Android)"
    }
}
