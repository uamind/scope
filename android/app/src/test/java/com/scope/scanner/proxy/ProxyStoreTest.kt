package com.scope.scanner.proxy

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import com.scope.scanner.data.ProxyCredentialVault
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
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

/** [ProxyStore]：非敏感字段进 DataStore、密码只进 vault、开关切换可持久化。 */
class ProxyStoreTest {

    private class RecordingVault : ProxyCredentialVault {
        var stored: String? = null
        override fun read(): String? = stored
        override fun store(password: String?) { stored = password?.takeIf { it.isNotEmpty() } }
        override fun clear() { stored = null }
    }

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private lateinit var file: File
    private lateinit var scope: CoroutineScope
    private lateinit var dataStore: DataStore<Preferences>
    private lateinit var vault: RecordingVault
    private lateinit var store: ProxyStore

    @Before
    fun setUp() {
        file = File(temp.root, "proxy.preferences_pb")
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        dataStore = PreferenceDataStoreFactory.create(scope = scope, produceFile = { file })
        vault = RecordingVault()
        store = ProxyStore(dataStore, vault)
    }

    @After
    fun tearDown() {
        scope.cancel()
    }

    @Test
    fun defaultsToOff() = runBlocking {
        assertEquals(ProxyConfig.Default, store.current())
        assertFalse(store.current().isEnabled)
        assertNull(vault.stored)
    }

    @Test
    fun savesNonSensitiveFieldsToDataStoreAndPasswordToVault() = runBlocking {
        val config = ProxyConfig(
            mode = ProxyMode.HTTP,
            host = "proxy.example.com",
            port = 3128,
            username = "alice",
            password = "s3cret-token",
            wifiOnly = true,
        )

        store.save(config)

        val loaded = store.current()
        assertEquals(ProxyMode.HTTP, loaded.mode)
        assertEquals("proxy.example.com", loaded.host)
        assertEquals(3128, loaded.port)
        assertEquals("alice", loaded.username)
        assertEquals("s3cret-token", loaded.password)
        assertTrue(loaded.wifiOnly)
        assertEquals("s3cret-token", vault.stored)

        val raw = dataStore.data.first()
        val values = raw.asMap().values.map { it.toString() }
        assertFalse("DataStore 不得出现密码明文", values.any { it.contains("s3cret-token") })
        assertTrue("DataStore 里不应存在 password 键", raw.asMap().keys.none { it.name.contains("password", ignoreCase = true) })
        assertEquals("http", raw[stringPreferencesKey("mode")])
        assertEquals("proxy.example.com", raw[stringPreferencesKey("host")])
    }

    @Test
    fun switchingModeAndClearingPassword() = runBlocking {
        store.save(ProxyConfig(mode = ProxyMode.HTTP, host = "h", port = 8080, username = "u", password = "p"))
        store.save(ProxyConfig(mode = ProxyMode.SOCKS5, host = "h2", port = 1080))
        assertEquals(ProxyMode.SOCKS5, store.current().mode)
        assertNull("新配置没密码，vault 应清空", vault.stored)
        assertNull(store.current().password)

        store.save(ProxyConfig.Default)
        assertEquals(ProxyMode.OFF, store.current().mode)
        assertEquals(0, store.current().port)
    }

    @Test
    fun survivesStoreRecreation() = runBlocking {
        store.save(ProxyConfig(mode = ProxyMode.SOCKS5, host = "proxy.example.com", port = 1080))
        scope.cancel()
        scope.coroutineContext[Job]?.join()

        val secondScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val reopened = ProxyStore(
                PreferenceDataStoreFactory.create(scope = secondScope, produceFile = { file }),
                RecordingVault(),
            )
            assertEquals(ProxyMode.SOCKS5, reopened.current().mode)
            assertEquals("proxy.example.com", reopened.current().host)
            assertEquals(1080, reopened.current().port)
        } finally {
            secondScope.cancel()
        }
    }

    @Test
    fun unknownModeWireFallsBackToOff() = runBlocking {
        dataStore.edit { preferences -> preferences[stringPreferencesKey("mode")] = "quic" }

        assertEquals(ProxyMode.OFF, store.current().mode)
    }
}
