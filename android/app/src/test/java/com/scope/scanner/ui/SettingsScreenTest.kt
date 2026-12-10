package com.scope.scanner.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.scope.scanner.ui.screens.SettingsScreen
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.SpecConfiguration
import com.scope.scanner.ui.state.SpecUiState
import com.scope.scanner.ui.theme.ScopeTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * R1 的 UI 侧验收：未配置数据源 / release 无公钥时，
 * 设置页必须给出明确原因、把「检查更新」置为不可用，而不是每次点都弹一个「未知失败」。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SettingsScreenTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun unconfiguredDataSourceShowsReasonAndDisablesCheckUpdate() {
        var checks = 0
        compose.setContent {
            ScopeTheme {
                SettingsScreen(
                    uiState = ScopeUiState(
                        spec = SpecUiState(
                            configuration = SpecConfiguration(dataSourceConfigured = false),
                        ),
                    ),
                    actions = ScopeActions(checkUpdate = { checks++ }),
                )
            }
        }

        compose.onNodeWithText("未配置").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("数据源未配置：当前构建未注入规格仓库地址（SPEC_BASE_URL）")
            .performScrollTo()
            .assertIsDisplayed()
        compose.onNodeWithText("不可用").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("检查更新").performScrollTo().assertIsNotEnabled()
        // 置灰的行点击不会触发回调（不是靠文案「已是最新」伪装成功）
        compose.onNodeWithText("检查更新").performClick()
        assertEquals(0, checks)
    }

    @Test
    fun releaseWithoutTrustKeysExplainsWhyUpdateIsUnavailable() {
        compose.setContent {
            ScopeTheme {
                SettingsScreen(
                    uiState = ScopeUiState(
                        spec = SpecUiState(
                            configuration = SpecConfiguration(
                                dataSourceConfigured = true,
                                signatureRequired = true,
                                trustKeyIds = emptyList(),
                            ),
                        ),
                    ),
                    actions = ScopeActions(),
                )
            }
        }

        compose.onNodeWithText("未内置信任公钥：release 构建无法验证远端数据")
            .performScrollTo()
            .assertIsDisplayed()
        compose.onNodeWithText("未内置").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("检查更新").performScrollTo().assertIsNotEnabled()
    }
}
