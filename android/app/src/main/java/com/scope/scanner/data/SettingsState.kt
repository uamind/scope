package com.scope.scanner.data

import com.scope.scanner.profile.BrowserMode

/**
 * 全部本地设置（计划书 §8.1 的 DataStore 键一一对应）。
 *
 * 持久化由 SettingsStore（t9）负责；UI 只读这个不可变快照，改动走 `SettingsStore.update*`。
 * 字段默认值即首次安装的默认预设（计划书 §4.8：微信模式、WIFI、跟随系统）。
 */
data class SettingsState(
    /**
     * 机型主键 `<platform>:<manufacturer>:<model>`。
     * 默认 Xiaomi 14（计划书 §4.8，种子里必有）；SettingsStore(t9) 启动时校验存在性，
     * 缺失则取当前快照第一条。null 仅表示数据损坏后的兜底态。
     */
    val profileId: String? = DEFAULT_PROFILE_ID,
    /** 机型的系统变体（同一机型多个 Android 版本时用），null = 默认变体。 */
    val osVariant: String? = null,
    /** 浏览器壳模式。 */
    val mode: BrowserMode = BrowserMode.Default,
    /** UA 里的网络类型：`WIFI` / `5G` / `4G`。 */
    val netType: String = DEFAULT_NET_TYPE,
    /** 浅色 / 深色 / 跟随系统。 */
    val theme: ThemeMode = ThemeMode.Default,
    /** 进扫码页即开相机（计划书 §3.3 第 3 步）。 */
    val autoScan: Boolean = false,
    /** 命中提示音。 */
    val sound: Boolean = true,
    /** 命中震动。 */
    val vibrate: Boolean = true,
    /** 无痕：不落 Room 记录（计划书 §8.1）。 */
    val incognito: Boolean = false,
    /** 保留原文（关闭后只存 URL 与哈希）。 */
    val keepRaw: Boolean = true,
    /** 规格更新渠道：`stable` / `beta`。 */
    val specChannel: String = DEFAULT_SPEC_CHANNEL,
    /** 上次检查规格更新的时间（epoch millis），null = 从未检查。 */
    val lastSpecCheckAt: Long? = null,
    /** 内置浏览器代理（t26/t28）；密码不在这里（见 ProxyCredentialVault）。 */
    val proxy: ProxySettings = ProxySettings.Default,
) {
    companion object {
        const val DEFAULT_NET_TYPE: String = "WIFI"
        const val DEFAULT_SPEC_CHANNEL: String = "stable"

        /** 默认机型：Xiaomi 14（android:xiaomi:23127pn0cc，计划书 §4.8）。 */
        const val DEFAULT_PROFILE_ID: String = "android:xiaomi:23127pn0cc"

        /** 首次安装默认设置。 */
        val Default: SettingsState = SettingsState()
    }
}
