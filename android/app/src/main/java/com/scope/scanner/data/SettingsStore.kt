package com.scope.scanner.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.scope.scanner.profile.BrowserMode
import java.io.IOException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * 设置持久化：DataStore Preferences（计划书 §8.1 的 12 个键）。
 *
 * 代理配置：非敏感字段（mode/host/port/username/wifiOnly）在本文件；密码只走
 * [ProxyCredentialVault]（EncryptedSharedPreferences）。设置页若改用 proxy/ProxyStore（t26），
 * 两者写的是同一组语义键，读侧以各自 Store 为准。
 *
 * - 键名与 [SettingsState] 字段一一对应，**改名会丢失用户设置**；契约表在 android/README.md。
 * - [settings] 是热流：DataStore 原子替换整份文件，读侧不会看到半写状态。
 * - [update] 的读-改-写发生在 DataStore 的 edit 事务里，并发调用会串行化（不会丢更新）。
 * - 只存设置，不存任何扫码内容；图像、剪贴板都不进这个类（§8.2）。
 */
class SettingsStore(
    private val dataStore: DataStore<Preferences>,
    /** 代理密码仓：生产用 EncryptedSharedPreferences（Keystore），单测注入内存实现。 */
    private val proxyCredentials: ProxyCredentialVault = SessionProxyCredentialVault(),
) {

    /** 串行化「DataStore 写入 + 密码仓写入」，避免并发保存把旧密码写回 vault。 */
    private val updateMutex = Mutex()

    /** 所有设置的只读流；首次发射即完整快照（缺键用默认值补齐）。 */
    val settings: Flow<SettingsState> = dataStore.data
        .catch { error ->
            // 文件损坏/读失败时退回默认值，避免冷启动崩溃（数据本身可重建）。
            if (error is IOException) emit(emptyPreferences()) else throw error
        }
        .map { preferences -> preferences.toSettingsState(proxyCredentials.read()) }

    /** 读一次（阻塞到磁盘读完）；供非 Flow 场景（启动校验、UA 合成）使用。 */
    suspend fun current(): SettingsState = settings.first()

    /**
     * 原子读改写；[transform] 必须是纯函数。
     *
     * 代理密码不写 DataStore：edit 只落非敏感字段，随后把密码交给 [ProxyCredentialVault]。
     */
    suspend fun update(transform: (SettingsState) -> SettingsState) {
        updateMutex.withLock {
            var proxyPassword: String? = null
            dataStore.edit { preferences ->
                val next = transform(preferences.toSettingsState(proxyCredentials.read()))
                proxyPassword = next.proxy.password
                preferences.writeSettings(next)
            }
            proxyCredentials.store(proxyPassword)
        }
    }

    /** 保存代理设置（设置页「保存」）：密码走加密仓，其余进 DataStore。 */
    suspend fun setProxy(proxy: ProxySettings) = update { it.copy(proxy = proxy) }

    suspend fun setProfileId(profileId: String) = update { it.copy(profileId = profileId) }

    suspend fun setOsVariant(osVariant: String?) = update { it.copy(osVariant = osVariant) }

    suspend fun setMode(mode: BrowserMode) = update { it.copy(mode = mode) }

    suspend fun setNetType(netType: String) = update { it.copy(netType = netType) }

    suspend fun setTheme(theme: ThemeMode) = update { it.copy(theme = theme) }

    suspend fun setAutoScan(enabled: Boolean) = update { it.copy(autoScan = enabled) }

    suspend fun setSound(enabled: Boolean) = update { it.copy(sound = enabled) }

    suspend fun setVibrate(enabled: Boolean) = update { it.copy(vibrate = enabled) }

    suspend fun setIncognito(enabled: Boolean) = update { it.copy(incognito = enabled) }

    suspend fun setKeepRaw(enabled: Boolean) = update { it.copy(keepRaw = enabled) }

    suspend fun setSpecChannel(channel: String) = update { it.copy(specChannel = channel) }

    suspend fun markSpecChecked(at: Long) = update { it.copy(lastSpecCheckAt = at) }

    companion object {
        /** DataStore 文件名（应用私有 files/datastore/settings.preferences_pb）。 */
        const val FILE_NAME: String = "settings"

        /** Android 入口；单测直接用 [SettingsStore] 构造函数注入临时文件的 DataStore。 */
        fun create(context: Context): SettingsStore =
            SettingsStore(context.settingsDataStore, EncryptedProxyCredentialVault.create(context))
    }
}

private val Context.settingsDataStore: DataStore<Preferences> by preferencesDataStore(name = SettingsStore.FILE_NAME)

/** 键名常量：与 SettingsState 字段同名，线上数据依赖它们，禁止改名。 */
internal object SettingsKeys {
    val ProfileId = stringPreferencesKey("profileId")
    val OsVariant = stringPreferencesKey("osVariant")
    val Mode = stringPreferencesKey("mode")
    val NetType = stringPreferencesKey("netType")
    val Theme = stringPreferencesKey("theme")
    val AutoScan = booleanPreferencesKey("autoScan")
    val Sound = booleanPreferencesKey("sound")
    val Vibrate = booleanPreferencesKey("vibrate")
    val Incognito = booleanPreferencesKey("incognito")
    val KeepRaw = booleanPreferencesKey("keepRaw")
    val SpecChannel = stringPreferencesKey("specChannel")
    val LastSpecCheckAt = longPreferencesKey("lastSpecCheckAt")
    val ProxyMode = stringPreferencesKey("proxyMode")
    val ProxyHost = stringPreferencesKey("proxyHost")
    val ProxyPort = intPreferencesKey("proxyPort")
    val ProxyUsername = stringPreferencesKey("proxyUsername")
    val ProxyWifiOnly = booleanPreferencesKey("proxyWifiOnly")

    /** 旧版本曾把密码明文写在这里；现在只用于清理（读到就删，绝不再写）。 */
    val ProxyPasswordLegacy = stringPreferencesKey("proxyPassword")
}

/** Preferences → 不可变快照；缺键一律回落 [SettingsState.Default] 的对应值。 */
internal fun Preferences.toSettingsState(proxyPassword: String?): SettingsState {
    val defaults = SettingsState.Default
    return SettingsState(
        profileId = this[SettingsKeys.ProfileId] ?: defaults.profileId,
        osVariant = this[SettingsKeys.OsVariant],
        mode = BrowserMode.fromWire(this[SettingsKeys.Mode]),
        netType = this[SettingsKeys.NetType] ?: defaults.netType,
        theme = ThemeMode.fromWire(this[SettingsKeys.Theme]),
        autoScan = this[SettingsKeys.AutoScan] ?: defaults.autoScan,
        sound = this[SettingsKeys.Sound] ?: defaults.sound,
        vibrate = this[SettingsKeys.Vibrate] ?: defaults.vibrate,
        incognito = this[SettingsKeys.Incognito] ?: defaults.incognito,
        keepRaw = this[SettingsKeys.KeepRaw] ?: defaults.keepRaw,
        specChannel = this[SettingsKeys.SpecChannel] ?: defaults.specChannel,
        lastSpecCheckAt = this[SettingsKeys.LastSpecCheckAt],
        proxy = ProxySettings(
            mode = ProxyMode.fromWire(this[SettingsKeys.ProxyMode]),
            host = this[SettingsKeys.ProxyHost] ?: defaults.proxy.host,
            port = this[SettingsKeys.ProxyPort],
            username = this[SettingsKeys.ProxyUsername] ?: defaults.proxy.username,
            password = proxyPassword.orEmpty(),
            wifiOnly = this[SettingsKeys.ProxyWifiOnly] ?: defaults.proxy.wifiOnly,
        ),
    )
}

/** 快照 → Preferences；可空字段为 null 时删键（读侧回落默认值）。 */
internal fun MutablePreferences.writeSettings(state: SettingsState) {
    state.profileId?.let { this[SettingsKeys.ProfileId] = it } ?: remove(SettingsKeys.ProfileId)
    state.osVariant?.let { this[SettingsKeys.OsVariant] = it } ?: remove(SettingsKeys.OsVariant)
    this[SettingsKeys.Mode] = state.mode.wire
    this[SettingsKeys.NetType] = state.netType
    this[SettingsKeys.Theme] = state.theme.wire
    this[SettingsKeys.AutoScan] = state.autoScan
    this[SettingsKeys.Sound] = state.sound
    this[SettingsKeys.Vibrate] = state.vibrate
    this[SettingsKeys.Incognito] = state.incognito
    this[SettingsKeys.KeepRaw] = state.keepRaw
    this[SettingsKeys.SpecChannel] = state.specChannel
    state.lastSpecCheckAt?.let { this[SettingsKeys.LastSpecCheckAt] = it } ?: remove(SettingsKeys.LastSpecCheckAt)
    this[SettingsKeys.ProxyMode] = state.proxy.mode.wire
    this[SettingsKeys.ProxyHost] = state.proxy.host
    state.proxy.port?.let { this[SettingsKeys.ProxyPort] = it } ?: remove(SettingsKeys.ProxyPort)
    this[SettingsKeys.ProxyUsername] = state.proxy.username
    // 密码绝不落 Preferences：写加密仓（SettingsStore.update），这里顺手清掉历史明文。
    remove(SettingsKeys.ProxyPasswordLegacy)
    this[SettingsKeys.ProxyWifiOnly] = state.proxy.wifiOnly
}
