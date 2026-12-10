package com.scope.scanner.profile

/**
 * 一次 UA 合成的会话层输入（对应 `build_ua(..., session=...)`）。
 *
 * 这些字段是**随机/采样**结果，不是设备规格：给值就原样用（对拍、回放、去重池），
 * 不给才走 [RandomSource]。字段名与 `ua-golden.json` 的 `session` 键一一对应（snake_case → camelCase）。
 *
 * - [variantId]：壳 `variants[]` 的 id。给了就不再走加权抽样（对拍只比文法与字段来源）。
 * - [rev] / [mmwebid]：微信 Android 的 `REV/` 与 `MMWEBID/`。
 * - [soulToken] / [soulTime]：灵魂 Android 的 `SoulApp/…/{token}/{time}/…`。
 * - [soulAbi] / [soulAbiSuffix]：通常来自壳常量，留空即用常量。
 */
data class UaSession(
    val variantId: String? = null,
    val rev: String? = null,
    val mmwebid: String? = null,
    val soulToken: String? = null,
    val soulTime: String? = null,
    val soulAbi: String? = null,
    val soulAbiSuffix: String? = null,
) {
    companion object {
        /** 全空：一切随机段走 [RandomSource]。 */
        val Empty: UaSession = UaSession()
    }
}
