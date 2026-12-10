package com.scope.scanner.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.screens.PROFILE_CARD_TAG
import com.scope.scanner.ui.state.ScopeViewModel
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 六屏可达的端到端导航测试（t14 验收项「六屏可达」）。
 *
 * 为什么能跑在 JVM 上：Robolectric 提供 Android 运行时与资源，Compose 测试规则负责
 * 组合 / 等待空闲 / 点击语义节点，所以 CI 不需要模拟器或真机。
 *
 * 断言方式按 semantics testTag 定位（不依赖中文文案），屏幕标签来自 [ScopeDestination]，
 * 加/删/改路由会同时影响这份测试。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScopeNavigationTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun bottomBarReachesEveryTopLevelScreen() {
        compose.setContent { ScopeRoot(viewModel = ScopeViewModel()) }

        // 冷启动落在首页
        compose.onNodeWithTag(ScopeDestination.HOME.screenTag).assertIsDisplayed()

        // 依次点底部导航的五个一级页，每次都断言目标屏已经上屏
        ScopeDestination.BottomBar.forEach { destination ->
            compose.onNodeWithTag(destination.tabTag).performClick()
            compose.onNodeWithTag(destination.screenTag).assertIsDisplayed()
        }
    }

    @Test
    fun presetScreenIsReachableFromHomeCardAndBack() {
        compose.setContent { ScopeRoot(viewModel = ScopeViewModel()) }

        // 第六个路由（机型与模式）不进底部导航，从首页预设卡进入
        compose.onNodeWithTag(PROFILE_CARD_TAG).performClick()
        compose.onNodeWithTag(ScopeDestination.PRESET.screenTag).assertIsDisplayed()

        // 返回键回到首页，而不是回扫码页（计划书 §7.5 返回栈）
        compose.onNodeWithText("返回").performClick()
        compose.onNodeWithTag(ScopeDestination.HOME.screenTag).assertIsDisplayed()
    }

    @Test
    fun resultScreenRendersALandedScanResult() {
        // 骨架期没有相机/相册，这里用 ViewModel 直接投递一条手动输入的结果，
        // 验证「命中 → 结果页渲染 → 空态消失」这条链路（协议分流留给 t16）。
        val viewModel = ScopeViewModel()
        viewModel.onManualInput("https://example.com/landing")

        compose.setContent { ScopeRoot(viewModel = viewModel) }
        compose.onNodeWithTag(ScopeDestination.RESULT.tabTag).performClick()

        compose.onNodeWithTag(ScopeDestination.RESULT.screenTag).assertIsDisplayed()
        compose.onNodeWithText("https://example.com/landing").assertIsDisplayed()
        compose.onNodeWithText("去扫码").assertDoesNotExist()
    }
}
