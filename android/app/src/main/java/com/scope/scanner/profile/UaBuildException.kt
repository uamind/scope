package com.scope.scanner.profile

/**
 * UA 合成拒绝：缺规格、缺联动样本或数据自相矛盾（对应 `libs/ua_builder.py` 的 `UABuildError`）。
 *
 * [code] 是稳定标识，与 Python 侧逐字一致（`ua.missing_hex`、`ua.linkage_mismatch` …），
 * 直接写日志/编译报告；调用方按异常处理即可（继承 [IllegalArgumentException]）。
 * 声明见 [UaCodes]。
 */
class UaBuildException(
    /** 稳定错误码，例如 `ua.missing_hex`。 */
    val code: String,
    /** 缺的是哪条数据（人读，不含码前缀）。 */
    val detail: String,
) : IllegalArgumentException("$code: $detail") {
    companion object {
        private const val serialVersionUID: Long = 1L
    }
}

/**
 * UA 合成的稳定错误码（`ua.<snake_case>`）。
 *
 * 与 `libs/ua_builder.py` 的 `UABuildError(code, …)` 一一对应：同一个缺字段场景，两端必须给同一个码。
 * 末尾三个 `unknown_*` 是 Kotlin 侧新增的**数据查找**错误（Python 直接拿对象，不存在这一步），
 * 不属于合成语义，单测不把它们当作「缺字段」对拍项。
 */
object UaCodes {

    // ---- 输入形状 ----
    const val SHELL_IS_COLLECTION: String = "ua.shell_is_collection"
    const val MODEL_PLATFORM_INVALID: String = "ua.model_platform_invalid"
    const val PLATFORM_MISMATCH: String = "ua.platform_mismatch"
    const val SHELL_APP_MISSING: String = "ua.shell_app_missing"
    const val MODEL_VARIANTS_MISSING: String = "ua.model_variants_missing"
    const val INVALID_VARIANT_INDEX: String = "ua.invalid_variant_index"
    const val VARIANT_NOT_OBJECT: String = "ua.variant_not_object"
    const val INVALID_NET_TYPE: String = "ua.invalid_net_type"

    // ---- 模板与 token ----
    const val TEMPLATE_MISSING: String = "ua.template_missing"
    const val TOKENS_MISSING: String = "ua.tokens_missing"
    const val TOKEN_UNDECLARED: String = "ua.token_undeclared"
    const val UNRENDERED_PLACEHOLDER: String = "ua.unrendered_placeholder"
    const val TOKEN_SOURCE_MISSING: String = "ua.token_source_missing"
    const val UNSUPPORTED_TOKEN_SOURCE: String = "ua.unsupported_token_source"
    const val TOKEN_VALUE_INVALID: String = "ua.token_value_invalid"
    const val CONSTANT_MISSING: String = "ua.constant_missing"
    const val SESSION_MISSING: String = "ua.session_missing"
    const val UNKNOWN_DERIVED: String = "ua.unknown_derived"

    // ---- 壳 variant 选择 ----
    const val SHELL_VARIANTS_INVALID: String = "ua.shell_variants_invalid"
    const val UNKNOWN_VARIANT: String = "ua.unknown_variant"
    const val NO_MATCHING_VARIANT: String = "ua.no_matching_variant"
    const val INVALID_VARIANT_WEIGHT: String = "ua.invalid_variant_weight"
    const val UNKNOWN_WHEN_KEY: String = "ua.unknown_when_key"

    // ---- 联动校验（微信三元组 / QQ 联动 / 版本）----
    const val LINKAGE_FIELD_INVALID: String = "ua.linkage_field_invalid"
    const val LINKAGE_MISMATCH: String = "ua.linkage_mismatch"
    const val MISSING_HEX: String = "ua.missing_hex"
    const val HEX_FAMILY_MISMATCH: String = "ua.hex_family_mismatch"
    const val MISSING_VERSION: String = "ua.missing_version"
    const val MISSING_APPID: String = "ua.missing_appid"
    const val MISSING_QQ_BUILD: String = "ua.missing_qq_build"
    const val MISSING_SQ_VERSION: String = "ua.missing_sq_version"

    // ---- 机型字段 ----
    const val MODEL_FIELD_MISSING: String = "ua.model_field_missing"
    const val VARIANT_FIELD_MISSING: String = "ua.variant_field_missing"
    const val VERSION_FIELD_MISSING: String = "ua.version_field_missing"
    const val MISSING_OS_VERSION: String = "ua.missing_os_version"
    const val MISSING_BUILD: String = "ua.missing_build"
    const val MISSING_MARKETNAME: String = "ua.missing_marketname"
    const val MISSING_MODEL: String = "ua.missing_model"

    // ---- 显示 / 密度 ----
    const val MISSING_PIXEL_WIDTH: String = "ua.missing_pixel_width"
    const val MISSING_STATUS_BAR: String = "ua.missing_status_bar"
    const val INVALID_STATUS_BAR_OVERRIDE: String = "ua.invalid_status_bar_override"
    const val MISSING_STATUS_BAR_DP_TABLE: String = "ua.missing_status_bar_dp_table"
    const val STATUS_BAR_DP_UNREGISTERED: String = "ua.status_bar_dp_unregistered"
    const val MISSING_DENSITY_SCALE: String = "ua.missing_density_scale"
    const val INVALID_DENSITY_SCALE_OVERRIDE: String = "ua.invalid_density_scale_override"
    const val MISSING_FONT_SCALE: String = "ua.missing_font_scale"
    const val INVALID_FONT_SCALE_OVERRIDE: String = "ua.invalid_font_scale_override"

    // ---- 会话层随机段（可被 UaSession 覆盖）----
    const val INVALID_REV: String = "ua.invalid_rev"
    const val INVALID_MMWEBID: String = "ua.invalid_mmwebid"
    const val INVALID_SOUL_TOKEN: String = "ua.invalid_soul_token"
    const val INVALID_SOUL_TIME: String = "ua.invalid_soul_time"
    const val INVALID_SOUL_ABI: String = "ua.invalid_soul_abi"
    const val INVALID_SOUL_ABI_SUFFIX: String = "ua.invalid_soul_abi_suffix"
    const val MISSING_SOUL_ABI: String = "ua.missing_soul_abi"
    const val MISSING_SOUL_ABI_SUFFIX: String = "ua.missing_soul_abi_suffix"

    // ---- 快照查找（Kotlin 侧新增，不属于合成语义）----
    const val UNKNOWN_SHELL: String = "ua.unknown_shell"
    const val UNKNOWN_MODEL: String = "ua.unknown_model"
    const val UNKNOWN_VERSION: String = "ua.unknown_version"
}
