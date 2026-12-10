package com.scope.scanner.spec

/**
 * manifest 解析失败的两个错误码，与计划书 §4.4 的失败语义逐一对应。
 *
 * 客户端拿到码只做两件事：留日志 / 决定是否退避重试；文案由 UI 层决定。
 */
enum class SpecManifestError(val wire: String) {
    /** JSON 不合法、必填字段缺失/类型错、files 条目校验失败、counts 与 files 对不上。 */
    Invalid("spec.manifest_invalid"),

    /** `schema_version` 高于客户端认识的上限：提示升级客户端，**不降级解析**（§4.3）。 */
    VersionUnsupported("spec.version_unsupported"),
    ;

    override fun toString(): String = wire
}

/**
 * manifest 解析/校验失败。
 *
 * 故意带全部 [issues]（而不是只报第一个）：一次修完比逐个试快，CI 日志也更好读。
 * 继承 [IllegalArgumentException]，调用方既可 `catch (SpecManifestException)` 也可当作参数错误处理。
 */
class SpecManifestException(
    val code: SpecManifestError,
    val issues: List<String>,
    cause: Throwable? = null,
) : IllegalArgumentException(code.wire + ": " + issues.joinToString("；"), cause) {

    /** 落库/上报用的稳定错误码（§4.4）。 */
    val wire: String get() = code.wire

    companion object {
        fun invalid(vararg issues: String): SpecManifestException =
            SpecManifestException(SpecManifestError.Invalid, issues.toList())

        fun invalid(issues: List<String>): SpecManifestException =
            SpecManifestException(SpecManifestError.Invalid, issues.toList())
    }
}
