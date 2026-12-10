package com.scope.scanner.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * 代理密码的落盘边界（计划书 §6.7）：DataStore 只有非敏感字段，
 * 密码只进 [ProxyCredentialVault]；历史明文键必须被清掉。
 */
class ProxySettingsPersistenceTest {

    private class RecordingVault : ProxyCredentialVault {
        var stored: String? = null
        override fun read(): String? = stored
        override fun store(password: String?) { stored = password?.takeIf { it.isNotEmpty() } }
        override fun clear() { stored = null }
    }

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private lateinit var scope: CoroutineScope
    private lateinit var dataStore: DataStore<Preferences>
    private lateinit var vault: RecordingVault
    private lateinit var store: SettingsStore

    @Before
    fun setUp() {
        val file = File(temp.root, "settings.preferences_pb")
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        dataStore = PreferenceDataStoreFactory.create(scope = scope, produceFile = { file })
        vault = RecordingVault()
        store = SettingsStore(dataStore, vault)
    }

    @After
    fun tearDown() {
        scope.cancel()
    }

    @Test
    fun proxyPasswordGoesToVaultNotDataStore() = runBlocking {
        store.setProxy(
            ProxySettings(
                mode = ProxyMode.HTTP,
                host = "proxy.example.com",
                port = 3128,
                username = "alice",
                password = "s3cret-token",
            ),
        )

        val settings = store.current()
        assertEquals(ProxyMode.HTTP, settings.proxy.mode)
        assertEquals("proxy.example.com", settings.proxy.host)
        assertEquals(3128, settings.proxy.port)
        assertEquals("alice", settings.proxy.username)
        assertEquals("s3cret-token", settings.proxy.password)
        assertEquals("s3cret-token", vault.stored)

        val raw = dataStore.data.first()
        val values = raw.asMap().values.map { it.toString() }
        assertFalse("DataStore 不得出现密码明文", values.any { it.contains("s3cret-token") })
        assertTrue(
            "DataStore 不应有 password 键",
            raw.asMap().keys.none { it.name.contains("password", ignoreCase = true) },
        )
    }

    @Test
    fun legacyPlaintextPasswordIsRemovedOnWrite() = runBlocking {
        dataStore.edit { preferences ->
            preferences[stringPreferencesKey("proxyPassword")] = "legacy-secret"
        }

        store.setProxy(ProxySettings(mode = ProxyMode.HTTP, host = "h", port = 8080))

        val raw = dataStore.data.first()
        assertTrue(
            "历史明文键必须被清理",
            raw.asMap().keys.none { it.name == "proxyPassword" },
        )
        assertNull("没有新密码时 vault 应为空", vault.stored)
    }
}
