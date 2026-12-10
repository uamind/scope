package com.scope.scanner.ui

import android.content.Context
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.scope.scanner.app.AndroidSpecPort
import com.scope.scanner.data.SettingsState
import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.SpecRemoteSource
import com.scope.scanner.spec.SpecRepository
import com.scope.scanner.spec.SpecSignaturePolicy
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.screens.PROFILE_CARD_TAG
import com.scope.scanner.ui.screens.SAVE_DEVICE_TAG
import com.scope.scanner.ui.state.InMemoryRecordsPort
import com.scope.scanner.ui.state.InMemorySettingsPort
import com.scope.scanner.ui.state.ScopePorts
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.ScopeViewModel
import com.scope.scanner.ui.state.UaPreviewUi
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * 首页 / 机型与模式 的真实状态接线（t15 验收：**切机型后 UA 摘要变化**）。
 *
 * 全链路：Robolectric 的 AssetManager → assets/spec-seed → SpecRepository 安装种子 →
 * UaCatalog 解析 → 预设页列表 → 点机型合成 UA → 保存写设置 → 首页预设卡换成新机型的 UA。
 * 没有 mock 任何一层，UA 是 t11 的 UaComposer 真合成的。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class HomePresetWiringTest {

    @get:Rule
    val compose = createComposeRule()

    private fun realPorts(
        context: Context,
        settings: SettingsState = SettingsState.Default,
    ): ScopePorts {
        val repository = SpecRepository(
            specsRoot = File(context.filesDir, "specs-ui-" + System.nanoTime()),
            source = SpecRemoteSource(HttpUrlTransport(), baseUrl = "https://example.invalid", channel = "stable"),
            signaturePolicy = SpecSignaturePolicy.ALLOW_UNSIGNED,
            clientVersionCode = 10_000,
        )
        return ScopePorts(
            settings = InMemorySettingsPort(settings),
            records = InMemoryRecordsPort(),
            spec = AndroidSpecPort(context, repository),
        )
    }

    private fun readyState(vm: ScopeViewModel): ScopeUiState {
        compose.waitUntil(timeoutMillis = 20_000) { vm.uiState.value.spec.isReady }
        return vm.uiState.value
    }

    @Test
    fun homeShowsRealProfileAndUaFromSeedSnapshot() {
        val context = RuntimeEnvironment.getApplication()
        val vm = ScopeViewModel(realPorts(context))
        compose.setContent { ScopeRoot(viewModel = vm) }

        val state = readyState(vm)

        // 首页真实机型（种子里有 Xiaomi 14），UA 已合成
        compose.onNodeWithTag(PROFILE_CARD_TAG).assertIsDisplayed()
        val xiaomi = state.devices.firstOrNull { it.profileId == SettingsState.DEFAULT_PROFILE_ID }
            ?: state.devices.first()
        // 机型名在预设卡与主 CTA 的副标题里各出现一次，取第一个即可
        compose.onAllNodesWithText(xiaomi.displayName, substring = true).onFirst().assertIsDisplayed()
        val ua = state.profile.ua
        assertTrue("UA 必须已合成：" + ua, ua is UaPreviewUi.Ready)
        compose.onNodeWithText((ua as UaPreviewUi.Ready).ua, substring = true).assertIsDisplayed()
    }

    @Test
    fun autoScanSettingLandsOnScanScreenAfterColdStart() {
        val context = RuntimeEnvironment.getApplication()
        val vm = ScopeViewModel(realPorts(context, SettingsState.Default.copy(autoScan = true)))
        compose.setContent { ScopeRoot(viewModel = vm) }

        // 「打开即扫」：冷启动落首页后自动进扫一扫（计划书 §7.5）
        compose.waitUntil(timeoutMillis = 20_000) {
            vm.uiState.value.spec.isReady
        }
        compose.waitUntil(timeoutMillis = 5_000) {
            compose.onAllNodesWithTag(ScopeDestination.SCAN.screenTag).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag(ScopeDestination.SCAN.screenTag).assertIsDisplayed()
    }

    @Test
    fun savingAnotherDeviceChangesHomeUaSummary() {
        val context = RuntimeEnvironment.getApplication()
        val vm = ScopeViewModel(realPorts(context))
        compose.setContent { ScopeRoot(viewModel = vm) }

        val before = readyState(vm)
        val beforeUa = (before.profile.ua as UaPreviewUi.Ready).ua
        val currentId = before.settings.profileId

        // 打开机型与模式，选一台不同的机型（选名字唯一的那台，避免 onNodeWithText 命中多个）
        compose.onNodeWithTag(PROFILE_CARD_TAG).performClick()
        compose.onNodeWithTag(ScopeDestination.PRESET.screenTag).assertIsDisplayed()

        val target = before.devices
            .filter { it.profileId != currentId }
            .firstOrNull { candidate -> before.devices.count { it.displayName == candidate.displayName } == 1 }
            ?: before.devices.first { it.profileId != currentId }
        compose.onNodeWithText(target.displayName).performClick()

        // 预览：还没保存，UA 已经按新机型合成
        val previewUa = vm.uiState.value.pendingUa
        assertTrue("点一行就该出该机型的 UA：" + previewUa, previewUa is UaPreviewUi.Ready)
        assertNotEquals(beforeUa, (previewUa as UaPreviewUi.Ready).ua)
        assertEquals(currentId, vm.uiState.value.settings.profileId)

        compose.onNodeWithTag(SAVE_DEVICE_TAG).performClick()
        compose.onNodeWithTag(ScopeDestination.HOME.screenTag).assertIsDisplayed()

        // 保存后：设置落到新机型，首页 UA 跟着换
        val after = vm.uiState.value
        assertEquals(target.profileId, after.settings.profileId)
        assertEquals(target.displayName, after.profile.displayName)
        val afterUa = (after.profile.ua as UaPreviewUi.Ready).ua
        assertNotEquals("切机型后 UA 摘要必须变化", beforeUa, afterUa)
        compose.onNodeWithText(afterUa, substring = true).assertIsDisplayed()
    }
}
