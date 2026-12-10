package com.scope.scanner.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import com.scope.scanner.profile.BrowserMode
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.cancel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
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
 * [SettingsStore] 的 JVM 单测：真实 DataStore Preferences（临时文件），不用 mock。
 *
 * 覆盖：默认值、12 个键的读写、持久化（换一个 store 实例重读）、并发（不丢更新）、
 * 未知 wire 值回落默认、可空字段的清空，以及**键名契约**（改名会丢设置）。
 */
class SettingsStoreTest {

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private lateinit var file: File
    private lateinit var scope: CoroutineScope
    private lateinit var dataStore: DataStore<Preferences>
    private lateinit var store: SettingsStore

    @Before
    fun setUp() {
        file = File(temp.root, "settings.preferences_pb")
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        dataStore = createDataStore(scope, file)
        store = SettingsStore(dataStore)
    }

    @After
    fun tearDown() {
        scope.cancel()
    }

    private fun createDataStore(scope: CoroutineScope, file: File): DataStore<Preferences> =
        PreferenceDataStoreFactory.create(scope = scope, produceFile = { file })

    // ------------------------------------------------------------------ 默认值

    @Test
    fun emptyStoreYieldsSettingsDefault() = runBlocking {
        assertEquals(SettingsState.Default, store.current())
        assertEquals(SettingsState.DEFAULT_PROFILE_ID, store.current().profileId)
        assertEquals(SettingsState.DEFAULT_NET_TYPE, store.current().netType)
        assertEquals(ThemeMode.Default, store.current().theme)
        assertNull(store.current().osVariant)
        assertNull(store.current().lastSpecCheckAt)
    }

    // ------------------------------------------------------------------ 读写

    @Test
    fun writesAndReadsEveryField() = runBlocking {
        store.update { state ->
            state.copy(
                profileId = "android:xiaomi:23127pn0cc",
                osVariant = "os-15",
                mode = BrowserMode.SOUL,
                netType = "5G",
                theme = ThemeMode.DARK,
                autoScan = true,
                sound = false,
                vibrate = false,
                incognito = true,
                keepRaw = false,
                specChannel = "beta",
                lastSpecCheckAt = 1_764_000_000_000L,
            )
        }

        val state = store.current()
        assertEquals("android:xiaomi:23127pn0cc", state.profileId)
        assertEquals("os-15", state.osVariant)
        assertEquals(BrowserMode.SOUL, state.mode)
        assertEquals("5G", state.netType)
        assertEquals(ThemeMode.DARK, state.theme)
        assertTrue(state.autoScan)
        assertFalse(state.sound)
        assertFalse(state.vibrate)
        assertTrue(state.incognito)
        assertFalse(state.keepRaw)
        assertEquals("beta", state.specChannel)
        assertEquals(1_764_000_000_000L, state.lastSpecCheckAt)
    }

    @Test
    fun convenienceSettersWriteIndependently() = runBlocking {
        store.setProfileId("android:test:model")
        store.setOsVariant("os-14")
        store.setMode(BrowserMode.QQ)
        store.setNetType("WIFI")
        store.setTheme(ThemeMode.LIGHT)
        store.setAutoScan(true)
        store.setSound(false)
        store.setVibrate(false)
        store.setIncognito(true)
        store.setKeepRaw(false)
        store.setSpecChannel("beta")
        store.markSpecChecked(42L)

        val state = store.current()
        assertEquals("android:test:model", state.profileId)
        assertEquals("os-14", state.osVariant)
        assertEquals(BrowserMode.QQ, state.mode)
        assertEquals("WIFI", state.netType)
        assertEquals(ThemeMode.LIGHT, state.theme)
        assertTrue(state.autoScan)
        assertFalse(state.sound)
        assertFalse(state.vibrate)
        assertTrue(state.incognito)
        assertFalse(state.keepRaw)
        assertEquals("beta", state.specChannel)
        assertEquals(42L, state.lastSpecCheckAt)
    }

    @Test
    fun nullableFieldsCanBeCleared() = runBlocking {
        store.update { it.copy(osVariant = "os-1", lastSpecCheckAt = 7L) }
        assertEquals("os-1", store.current().osVariant)
        assertEquals(7L, store.current().lastSpecCheckAt)

        store.update { it.copy(osVariant = null, lastSpecCheckAt = null) }

        assertNull(store.current().osVariant)
        assertNull(store.current().lastSpecCheckAt)
    }

    // ------------------------------------------------------------------ 持久化

    @Test
    fun survivesStoreRecreation() = runBlocking {
        store.update { it.copy(profileId = "android:persist:1", theme = ThemeMode.DARK, sound = false) }
        // DataStore 同一文件同时只允许一个实例：先取消 scope，让文件锁释放。
        scope.cancel()
        scope.coroutineContext[Job]?.join()

        val secondScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val reopened = SettingsStore(createDataStore(secondScope, file))
            val state = reopened.current()
            assertEquals("android:persist:1", state.profileId)
            assertEquals(ThemeMode.DARK, state.theme)
            assertFalse(state.sound)
        } finally {
            secondScope.cancel()
        }
    }

    // ------------------------------------------------------------------ 兼容性

    @Test
    fun unknownEnumWireValuesFallBackToDefaults() = runBlocking {
        dataStore.edit { preferences ->
            preferences[stringPreferencesKey("mode")] = "not-a-mode"
            preferences[stringPreferencesKey("theme")] = "neon"
        }

        val state = store.current()
        assertEquals(BrowserMode.Default, state.mode)
        assertEquals(ThemeMode.Default, state.theme)
    }

    @Test
    fun usesDocumentedPreferenceKeys() = runBlocking {
        store.update { state ->
            state.copy(
                profileId = "android:k:v",
                osVariant = "os-1",
                mode = BrowserMode.WEBVIEW,
                netType = "4G",
                theme = ThemeMode.LIGHT,
                autoScan = true,
                sound = false,
                vibrate = false,
                incognito = true,
                keepRaw = false,
                specChannel = "beta",
                lastSpecCheckAt = 9L,
            )
        }

        val raw = dataStore.data.first()
        assertEquals("android:k:v", raw[stringPreferencesKey("profileId")])
        assertEquals("os-1", raw[stringPreferencesKey("osVariant")])
        assertEquals("webview", raw[stringPreferencesKey("mode")])
        assertEquals("4G", raw[stringPreferencesKey("netType")])
        assertEquals("light", raw[stringPreferencesKey("theme")])
        assertEquals(true, raw[androidx.datastore.preferences.core.booleanPreferencesKey("autoScan")])
        assertEquals(false, raw[androidx.datastore.preferences.core.booleanPreferencesKey("sound")])
        assertEquals(false, raw[androidx.datastore.preferences.core.booleanPreferencesKey("vibrate")])
        assertEquals(true, raw[androidx.datastore.preferences.core.booleanPreferencesKey("incognito")])
        assertEquals(false, raw[androidx.datastore.preferences.core.booleanPreferencesKey("keepRaw")])
        assertEquals("beta", raw[stringPreferencesKey("specChannel")])
        assertEquals(9L, raw[androidx.datastore.preferences.core.longPreferencesKey("lastSpecCheckAt")])
    }

    // ------------------------------------------------------------------ 并发

    @Test
    fun concurrentUpdatesDoNotLoseWrites() = runBlocking {
        val writers = 100
        coroutineScope {
            (1..writers).map {
                async(Dispatchers.Default) {
                    store.update { state ->
                        state.copy(lastSpecCheckAt = (state.lastSpecCheckAt ?: 0L) + 1L)
                    }
                }
            }.awaitAll()
        }

        assertEquals(writers.toLong(), store.current().lastSpecCheckAt)
    }

    @Test
    fun concurrentWritesToDifferentFieldsAllSurvive() = runBlocking {
        coroutineScope {
            val jobs = listOf(
                launch { store.setProfileId("android:c:1") },
                launch { store.setOsVariant("os-c") },
                launch { store.setMode(BrowserMode.BROWSER) },
                launch { store.setNetType("5G") },
                launch { store.setTheme(ThemeMode.DARK) },
                launch { store.setAutoScan(true) },
                launch { store.setSound(false) },
                launch { store.setVibrate(false) },
                launch { store.setIncognito(true) },
                launch { store.setKeepRaw(false) },
                launch { store.setSpecChannel("beta") },
                launch { store.markSpecChecked(99L) },
            )
            jobs.forEach { it.join() }
        }

        val state = store.current()
        assertEquals("android:c:1", state.profileId)
        assertEquals("os-c", state.osVariant)
        assertEquals(BrowserMode.BROWSER, state.mode)
        assertEquals("5G", state.netType)
        assertEquals(ThemeMode.DARK, state.theme)
        assertTrue(state.autoScan)
        assertFalse(state.sound)
        assertFalse(state.vibrate)
        assertTrue(state.incognito)
        assertFalse(state.keepRaw)
        assertEquals("beta", state.specChannel)
        assertEquals(99L, state.lastSpecCheckAt)
    }
}
