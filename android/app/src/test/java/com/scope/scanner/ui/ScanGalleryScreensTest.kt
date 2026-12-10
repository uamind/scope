package com.scope.scanner.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.screens.GalleryScreen
import com.scope.scanner.ui.screens.ScanScreen
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.theme.ScopeTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 扫一扫 / 相册两屏接真实链路（t17 验收：**无相机时降级入口可见**）。
 *
 * Robolectric 的 PackageManager 默认没有相机硬件，所以扫码页走「这台设备没有可用相机」分支，
 * 必须仍然给「从相册选图」入口 —— 这是 t12 的无相机降级，t17 只负责把它接进六屏。
 * 相册页用真实 GalleryScanScreen（选图仍在测试里点不了，但入口与文案要上屏）。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScanGalleryScreensTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun scanScreenWithoutCameraStillOffersGalleryFallback() {
        val navigated = mutableListOf<ScopeDestination>()
        compose.setContent {
            ScopeTheme {
                ScanScreen(
                    uiState = ScopeUiState(),
                    actions = ScopeActions(navigate = { destination -> navigated += destination }),
                )
            }
        }

        compose.onNodeWithText("这台设备没有可用相机").assertIsDisplayed()
        compose.onNodeWithText("从相册选图").assertIsDisplayed()
        compose.onNodeWithText("从相册选图").performClick()

        assertEquals(listOf(ScopeDestination.GALLERY), navigated)
    }

    @Test
    fun galleryScreenRendersPickerEntryAndPrivacyNote() {
        compose.setContent {
            ScopeTheme {
                GalleryScreen(uiState = ScopeUiState(), actions = ScopeActions())
            }
        }

        compose.onNodeWithText("选择二维码图片").assertIsDisplayed()
        compose.onNodeWithText("从相册选图").assertIsDisplayed()
        compose.onNodeWithText("图片只在本机解码，不上传。相册不申请存储权限：只读你选中的那几张。")
            .performScrollTo()
            .assertIsDisplayed()
    }
}
