package com.scope.scanner.app

import android.content.Context
import com.scope.scanner.data.SettingsState
import com.scope.scanner.ui.state.SpecLoadResult
import com.scope.scanner.ui.state.SpecUpdateResult
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * 依赖容器的冒烟测试：一次 create 就把 t9 的 DataStore / Room 与 t8 的 SpecRepository 接上。
 *
 * 走真实实现（不做 mock）：Robolectric 提供 Context，DataStore 与 Room 落到临时文件，
 * 种子从 APK assets 解包后装成当前快照。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScopeGraphTest {

    @Test
    fun graphExposesSettingsRecordsAndSeedSnapshot() = runBlocking {
        val context: Context = RuntimeEnvironment.getApplication()
        val graph = ScopeGraph.create(context, specBaseUrl = "https://example.invalid")

        // 设置：DataStore 首次发射就是完整默认快照
        val settings = withTimeout(20_000) { graph.ports.settings.settings.first() }
        assertEquals(SettingsState.Default, settings)

        // 记录端口可用（没有记录时为 null）
        assertNotNull(graph.ports.records)

        // 规格：种子快照 + 24 机型
        val loaded = graph.ports.spec.load()
        assertTrue("种子加载必须成功：" + loaded, loaded is SpecLoadResult.Loaded)
        assertEquals(24, (loaded as SpecLoadResult.Loaded).info.devices.size)
    }

    @Test
    fun unconfiguredBaseUrlIsSurfacedAndUpdateFailsExplicitly() = runBlocking {
        val context: Context = RuntimeEnvironment.getApplication()
        val graph = ScopeGraph.create(context, specBaseUrl = "")

        val configuration = graph.ports.spec.configuration()
        assertFalse("空 SPEC_BASE_URL 必须标记为未配置", configuration.dataSourceConfigured)
        assertFalse(configuration.updateUsable)

        // 更新不可用 ≠ 数据不可用：种子快照仍要能加载
        val loaded = graph.ports.spec.load()
        assertTrue(loaded is SpecLoadResult.Loaded)

        val update = graph.ports.spec.checkForUpdate()
        assertTrue("未配置应显式失败：" + update, update is SpecUpdateResult.Failed)
        assertEquals("spec.not_configured", (update as SpecUpdateResult.Failed).code)
    }

    @Test
    fun debugBuildExposesTestTrustKeyAndConfiguredBaseUrl() {
        val context: Context = RuntimeEnvironment.getApplication()
        val graph = ScopeGraph.create(context, specBaseUrl = "https://example.invalid")

        val configuration = graph.ports.spec.configuration()
        assertTrue(configuration.dataSourceConfigured)
        assertTrue(
            "debug 构建应从 src/debug/assets/spec-keys 加载测试公钥：" + configuration.trustKeyIds,
            configuration.trustKeyIds.contains("t22-test-key"),
        )
        assertEquals(emptyList<String>(), configuration.trustFailures)
    }
}
