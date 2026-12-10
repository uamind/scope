package com.scope.scanner.proxy

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.scope.scanner.data.EncryptedProxyCredentialVault
import com.scope.scanner.data.ProxyCredentialVault
import java.io.IOException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * 代理设置的持久化（计划书 §6.7）。
 *
 * - 非敏感字段（mode / host / port / username / wifiOnly）进 DataStore（文件 proxy）；
 * - **密码只进 [ProxyCredentialVault]**：DataStore 里没有 password 键，明文不落盘、不进日志；
 * - [config] 是热流：读 DataStore 后从 vault 补上密码，拼成内存模型（toString 已打码）。
 *
 * 设置页（t28）只依赖 config: Flow<ProxyConfig> 与 save(config)。
 */
class ProxyStore(
    private val dataStore: DataStore<Preferences>,
    private val credentials: ProxyCredentialVault,
) {

    /** 串行化「DataStore 写入 + vault 写入」，避免并发保存把旧密码写回。 */
    private val saveMutex = Mutex()

    val config: Flow<ProxyConfig> = dataStore.data
        .catch { error -> if (error is IOException) emit(emptyPreferences()) else throw error }
        .map { preferences -> preferences.toProxyConfig(credentials.read()) }

    suspend fun current(): ProxyConfig = config.first()

    /** 保存：先落非敏感字段，再写密码到 vault。 */
    suspend fun save(config: ProxyConfig) = saveMutex.withLock {
        val normalized = config.normalized()
        dataStore.edit { preferences ->
            preferences[ProxyKeys.Mode] = normalized.mode.wire
            preferences[ProxyKeys.Host] = normalized.host
            preferences[ProxyKeys.Port] = normalized.port
            val username = normalized.username
            if (username == null) preferences.remove(ProxyKeys.Username) else preferences[ProxyKeys.Username] = username
            preferences[ProxyKeys.WifiOnly] = normalized.wifiOnly
            // 防御性说明：DataStore 没有 password 键；历史明文键由 SettingsStore 负责清理。
        }
        credentials.store(normalized.password)
    }

    /** 只清密码（关闭代理时调用，避免凭据长期留在加密仓）。 */
    suspend fun clearCredentials() {
        saveMutex.withLock { credentials.clear() }
    }

    companion object {
        const val FILE_NAME: String = "proxy"

        fun create(context: Context): ProxyStore =
            ProxyStore(context.proxyDataStore, EncryptedProxyCredentialVault.create(context))
    }
}

private val Context.proxyDataStore: DataStore<Preferences> by preferencesDataStore(name = ProxyStore.FILE_NAME)

/** 键名契约：只有非敏感字段；**没有 password**。 */
internal object ProxyKeys {
    val Mode = stringPreferencesKey("mode")
    val Host = stringPreferencesKey("host")
    val Port = intPreferencesKey("port")
    val Username = stringPreferencesKey("username")
    val WifiOnly = booleanPreferencesKey("wifiOnly")
}

internal fun Preferences.toProxyConfig(password: String?): ProxyConfig = ProxyConfig(
    mode = ProxyMode.fromWire(this[ProxyKeys.Mode]),
    host = this[ProxyKeys.Host] ?: "",
    port = this[ProxyKeys.Port] ?: 0,
    username = this[ProxyKeys.Username],
    password = password,
    wifiOnly = this[ProxyKeys.WifiOnly] ?: false,
)
