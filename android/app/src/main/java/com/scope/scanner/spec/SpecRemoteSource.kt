package com.scope.scanner.spec

/**
 * 规格仓库的远端地址（计划书 §4.2）：
 *
 * ```text
 * <base>/<channel>/manifest.json
 * <base>/<channel>/manifest.sig
 * <base>/<channel>/<files[].path>
 * ```
 *
 * 与 GitHub raw 的 `raw.githubusercontent.com/<org>/scope-device-specs/<channel>/...` 一致，
 * 换镜像（jsDelivr / Gitee / 对象存储）只需要换 base。
 */
class SpecRemoteSource(
    private val transport: SpecHttpTransport,
    baseUrl: String,
    val channel: String = DEFAULT_CHANNEL,
) {
    /** 规范化后的 base（去尾斜杠）；空字符串 = 当前构建未配置数据源（spec.not_configured）。 */
    val baseUrl: String = baseUrl.trimEnd('/')

    val isConfigured: Boolean get() = baseUrl.isNotEmpty()

    val manifestUrl: String = this.baseUrl + "/" + channel + "/manifest.json"

    val signatureUrl: String = this.baseUrl + "/" + channel + "/manifest.sig"

    fun fileUrl(path: String): String = this.baseUrl + "/" + channel + "/" + path

    /** 带 ETag 协商地拉 manifest；304 原样返回，由仓库判定「没变」。 */
    fun fetchManifest(ifNoneMatch: String?): SpecHttpResponse = transport.get(manifestUrl, ifNoneMatch)

    /** 拉签名；404 视为「没有签名」（是否接受由策略决定），其他状态一律网络错误。 */
    fun fetchSignature(): ByteArray? {
        val response = transport.get(signatureUrl)
        return when {
            response.isOk -> response.body
            response.isNotFound -> null
            else -> throw SpecUpdateException(
                SpecErrorCode.Network,
                "GET " + signatureUrl + " 返回 HTTP " + response.status,
            )
        }
    }

    /** 拉一个数据文件；必须 200，否则网络错误（缺失即远端数据不完整）。 */
    fun fetchFile(path: String): ByteArray {
        val url = fileUrl(path)
        val response = transport.get(url)
        if (!response.isOk) {
            throw SpecUpdateException(SpecErrorCode.Network, "GET " + url + " 返回 HTTP " + response.status)
        }
        return response.body
    }

    companion object {
        const val DEFAULT_CHANNEL: String = "stable"
    }
}
