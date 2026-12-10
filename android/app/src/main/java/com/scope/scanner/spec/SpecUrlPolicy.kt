package com.scope.scanner.spec

import java.net.URI
import java.net.URISyntaxException
import java.util.Locale

/**
 * 规格更新地址策略（t19 集成决策，见 docs/android/known-limits.md L15）。
 *
 * - **https**：任何域名都允许；
 * - **http**：只允许 loopback（127.0.0.1 / localhost / ::1），用于本机 HttpServer 测试与
 *   离线镜像；公网 http 一律拒绝（防止规格包被中间人替换——虽然有签名兜底，
 *   但不该让下行走明文）；
 * - 其他 scheme（file / ftp / content / 相对路径）一律拒绝。
 *
 * 拒绝时抛 [SpecUpdateException] + [SpecErrorCode.Network]，UI 展示为 spec.network。
 */
internal object SpecUrlPolicy {

    private val LOOPBACK_HOSTS = setOf("127.0.0.1", "localhost", "::1", "[::1]")

    /** 校验 [url]，不允许则抛 spec.network。 */
    fun requireAllowed(url: String) {
        if (!isAllowed(url)) {
            throw SpecUpdateException(
                SpecErrorCode.Network,
                "拒绝非 https 的规格更新地址（仅 loopback 允许 http）：" + url,
            )
        }
    }

    fun isAllowed(url: String): Boolean {
        val uri = try {
            URI(url)
        } catch (_: URISyntaxException) {
            return false
        }
        val scheme = uri.scheme?.lowercase(Locale.ROOT) ?: return false
        if (scheme == "https") return true
        if (scheme != "http") return false
        val host = uri.host?.lowercase(Locale.ROOT) ?: return false
        return host in LOOPBACK_HOSTS
    }
}
