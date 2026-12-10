package com.scope.scanner.spec

/**
 * 更新链路的错误码（计划书 §4.4「失败语义」+ t8 补充契约）。
 *
 * wire 值与桌面端 `tools/verify_manifest.py` 的退出码语义对齐：
 * 0 通过 / 1 不通过 / 2 环境问题。这里区分「1 不通过」（manifest / 签名 / 摘要 / 版本高）
 * 与「2 环境」（网络 / 磁盘 / 存储状态），因为两者的重试策略不同：
 * 前者不重试（等数据修好），后者按 1h/6h/24h 退避（§4.4）。
 *
 * 比 §4.4 多出的两个码是为了把「版本门槛」与「records 抽查」从笼统的 manifest_invalid 里拆出来，
 * 便于 UI 明确提示「请升级客户端」而不是「数据坏了」。
 */
enum class SpecErrorCode(val wire: String) {
    /** JSON 坏、字段缺失、counts/files 对不上。 */
    ManifestInvalid("spec.manifest_invalid"),

    /** 无签名（release）、签名不匹配、key_id 不认识、alg 不支持。 */
    SignatureInvalid("spec.signature_invalid"),

    /** 下载到的文件长度或 sha256 与 manifest 不符。 */
    ShaMismatch("spec.sha_mismatch"),

    /** `schema_version` 高于客户端上限（不降级解析）。 */
    VersionUnsupported("spec.version_unsupported"),

    /** `min_client.android_version_code` 高于当前 APK：不加载新数据，提示升级。 */
    ClientTooOld("spec.client_too_old"),

    /** 落盘条数与 manifest `files[].records` 不符（防截断）。 */
    RecordsMismatch("spec.records_mismatch"),

    /** 写盘失败且原因是空间不足（ENOSPC）。 */
    DiskFull("spec.disk_full"),

    /** 网络、HTTP 非 200/304/404、连接中断。 */
    Network("spec.network"),

    /** 本地 `specs/` 目录状态异常（权限、current 指针损坏、原子移动失败）。 */
    StorageInvalid("spec.storage_invalid"),

    /**
     * 当前构建未配置数据源（`BuildConfig.SPEC_BASE_URL` 为空）：不发起请求，UI 明确提示
     * 「数据源未配置」，不伪装成「已是最新」。
     */
    NotConfigured("spec.not_configured"),
    ;

    override fun toString(): String = wire
}

/** 更新失败的详细结果；[signatureFailure] 只在签名相关失败时非空。 */
data class SpecUpdateError(
    val code: SpecErrorCode,
    val message: String,
    val signatureFailure: SpecSignatureFailure? = null,
) {
    val wire: String get() = code.wire
}

/** 内部抛出的失败（带码），由 [SpecRepository] 统一收敛成 [SpecUpdateOutcome.Failed]。 */
class SpecUpdateException(
    val code: SpecErrorCode,
    message: String,
    cause: Throwable? = null,
) : Exception(code.wire + ": " + message, cause)
