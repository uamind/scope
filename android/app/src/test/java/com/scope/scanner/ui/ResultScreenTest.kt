package com.scope.scanner.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.data.SettingsState
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.screens.ResultScreen
import com.scope.scanner.ui.state.ProfileSummary
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.UaPreviewUi
import com.scope.scanner.ui.theme.ScopeTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * 结果页（t17 验收：字段来自 ScanResult + 打开/复制/再扫 + WebView 骨架）。
 *
 * 用真实 ScopeTheme 渲染，断言 URL / 来源 / 码制 / 耗时都来自 ScanResult，
 * 「打开链接」进入内置 WebView 区域（Robolectric 里是 shadow WebView），「复制」走系统剪贴板。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ResultScreenTest {

    @get:Rule
    val compose = createComposeRule()

    private val opened = mutableListOf<String>()
    private val navigated = mutableListOf<ScopeDestination>()
    private var resetCount = 0

    private fun actions() = ScopeActions(
        navigate = { destination -> navigated += destination },
        markResultOpened = { opened += "opened" },
        resetResult = { resetCount++ },
    )

    private fun state(result: ScanResult?) = ScopeUiState(
        settings = SettingsState.Default.copy(mode = BrowserMode.WECHAT, netType = "WIFI"),
        profile = ProfileSummary(
            profileId = "android:xiaomi:23127pn0cc",
            displayName = "Xiaomi 14",
            osLabel = "Android 14",
            hardwareLabel = "460 dpi · SM8650",
            mode = BrowserMode.WECHAT,
            netType = "WIFI",
            ua = UaPreviewUi.Ready(
                ua = "Mozilla/5.0 (Linux; Android 14; 23127PN0CC Build/UKQ1) MicroMessenger/8.0.70",
                versionKey = "8.0.70.3060",
            ),
        ),
        lastResult = result,
        webFingerprint = Fingerprint(
            userAgent = "Mozilla/5.0 (Linux; Android 14; 23127PN0CC Build/UKQ1) MicroMessenger/8.0.70",
            screenWidth = 1080,
            screenHeight = 2400,
            devicePixelRatio = "3.0",
        ),
    )

    private val httpResult = ScanResult(
        raw = "https://example.com/landing?from=qr",
        format = "QR_CODE",
        source = ScanSource.CAMERA,
        url = "https://example.com/landing?from=qr",
        scannedAt = 1_700_000_000_000L,
        elapsedMs = 420L,
    )

    @Test
    fun fieldsComeFromScanResult() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(httpResult), actions = actions()) }
        }

        // URL 栏来自 ScanResult.url
        compose.onNodeWithText("https://example.com/landing?from=qr").assertIsDisplayed()
        // 副标题：来源 · 码制 · 耗时
        compose.onAllNodesWithText("相机 · QR_CODE · 耗时 0.42s").onFirst().assertIsDisplayed()
        // 元信息行
        // 元信息在可滚动区域内，滚动到位再断言
        compose.onNodeWithText("Xiaomi 14 · Android 14").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("相机").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("QR_CODE").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun httpsOpensWithoutConfirmation() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(httpResult), actions = actions()) }
        }

        compose.onNodeWithText("打开链接").performClick()

        // WebView 区域接管：出现关闭按钮与「UA 已覆写」状态行
        compose.onNodeWithText("关闭页面").assertIsDisplayed()
        compose.onAllNodesWithText("UA 已覆写 · 指纹已注入").onFirst().assertIsDisplayed()
        assertEquals(listOf("opened"), opened)
    }

    @Test
    fun copyPutsRawIntoSystemClipboard() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(httpResult), actions = actions()) }
        }

        compose.onNodeWithText("复制").performClick()

        val context: Context = RuntimeEnvironment.getApplication()
        val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val copied = clipboard.primaryClip?.getItemAt(0)?.text?.toString()
        assertEquals(httpResult.raw, copied)
    }

    @Test
    fun scanAgainResetsResultAndNavigatesToScan() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(httpResult), actions = actions()) }
        }

        compose.onNodeWithText("再扫一次").performClick()

        assertEquals(1, resetCount)
        assertEquals(listOf(ScopeDestination.SCAN), navigated)
    }

    @Test
    fun plainTextResultIsNotOpenable() {
        val text = ScanResult(
            raw = "hello scope",
            format = "TEXT",
            source = ScanSource.MANUAL,
            url = null,
            scannedAt = 1L,
        )
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(text), actions = actions()) }
        }

        compose.onNodeWithText("不可打开").assertIsDisplayed()
        compose.onNodeWithText("只读").assertIsDisplayed()
        compose.onAllNodesWithText("纯文本 / 条码内容：只展示与复制，不会打开。")
            .onFirst()
            .performScrollTo()
            .assertIsDisplayed()
        assertTrue(opened.isEmpty())
    }

    private val cleartextResult = ScanResult(
        raw = "http://example.com/landing",
        format = "QR_CODE",
        source = ScanSource.CAMERA,
        url = "http://example.com/landing",
        scannedAt = 1_700_000_000_000L,
        elapsedMs = 120L,
    )

    @Test
    fun cleartextHttpNeedsConfirmationBeforeLoading() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(cleartextResult), actions = actions()) }
        }

        // 分流标注为明文档
        compose.onNodeWithText("明文 · 需确认").assertIsDisplayed()

        compose.onNodeWithText("打开链接").performClick()

        // 先出确认框：没有加载、没有写 opened
        compose.onNodeWithText("明文连接，继续打开？").assertIsDisplayed()
        compose.onNodeWithText("页面内容可能被中间人读取、篡改或劫持", substring = true).assertIsDisplayed()
        compose.onAllNodesWithText("关闭页面").assertCountEquals(0)
        assertTrue("确认前不得写 opened", opened.isEmpty())

        // 确认后才进 WebView
        compose.onNodeWithText("仍要打开").performClick()
        compose.onNodeWithText("关闭页面").assertIsDisplayed()
        compose.onAllNodesWithText("UA 已覆写 · 指纹已注入").onFirst().assertIsDisplayed()
        assertEquals(listOf("opened"), opened)
    }

    @Test
    fun cancelingCleartextConfirmationKeepsPageClosed() {
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(cleartextResult), actions = actions()) }
        }

        compose.onNodeWithText("打开链接").performClick()
        compose.onNodeWithText("取消").performClick()

        // 取消：确认框消失、没有页面、没有写 opened，仍停在结果页
        compose.onAllNodesWithText("明文连接，继续打开？").assertCountEquals(0)
        compose.onAllNodesWithText("关闭页面").assertCountEquals(0)
        compose.onNodeWithText("打开链接").assertIsDisplayed()
        assertTrue("取消后不得写 opened", opened.isEmpty())
    }

    @Test
    fun javascriptResultIsNeverOpenable() {
        val script = ScanResult(
            raw = "javascript:alert(document.cookie)",
            format = "TEXT",
            source = ScanSource.MANUAL,
            url = null,
            scannedAt = 1L,
        )
        compose.setContent {
            ScopeTheme { ResultScreen(uiState = state(script), actions = actions()) }
        }

        compose.onNodeWithText("不可打开").assertIsDisplayed()
        compose.onNodeWithText("只读").assertIsDisplayed()
        compose.onNodeWithText("不可打开").performClick()
        compose.onAllNodesWithText("关闭页面").assertCountEquals(0)
        assertTrue(opened.isEmpty())
    }

    @Test
    fun emptyStateOffersScanEntry() {
        val navigatedLocal = mutableListOf<ScopeDestination>()
        compose.setContent {
            ScopeTheme {
                ResultScreen(
                    uiState = state(null),
                    actions = ScopeActions(navigate = { navigatedLocal += it }),
                )
            }
        }

        compose.onNodeWithText("去扫码").performClick()
        assertEquals(listOf(ScopeDestination.SCAN), navigatedLocal)
    }
}
