package com.scope.scanner.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.data.ProxyMode
import com.scope.scanner.data.ProxySettings
import com.scope.scanner.data.SettingsState
import com.scope.scanner.proxy.ProxyConfigError
import com.scope.scanner.ui.screens.PROXY_HOST_TAG
import com.scope.scanner.ui.screens.PROXY_MODE_OFF_TAG
import com.scope.scanner.ui.screens.PROXY_PASSWORD_TAG
import com.scope.scanner.ui.screens.PROXY_PORT_TAG
import com.scope.scanner.ui.screens.PROXY_SAVE_TAG
import com.scope.scanner.ui.screens.PROXY_TEST_TAG
import com.scope.scanner.ui.screens.SettingsScreen
import com.scope.scanner.ui.state.ProxyDraft
import com.scope.scanner.ui.state.ProxyTestUi
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.theme.ScopeTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * 设置页「代理」组（t28）：校验、保存、测试连接三态、限制文案、密码遮罩。
 *
 * 文案与校验都不在本页重写：字段错误来自 proxy.ProxyConfigError.message，
 * 生效状态来自 t27 的 ProxyStatus.message()——用例直接断言这些来源的原文。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SettingsProxyScreenTest {

    @get:Rule
    val compose = createComposeRule()

    private val saved = mutableListOf<ProxyDraft>()
    private val tested = mutableListOf<ProxyDraft>()

    private fun actions() = ScopeActions(
        saveProxy = { draft -> saved += draft },
        testProxy = { draft -> tested += draft },
    )

    private fun state(
        proxy: ProxySettings,
        test: ProxyTestUi = ProxyTestUi.Idle,
        status: ProxyStatus? = null,
    ) = ScopeUiState(
        settings = SettingsState.Default.copy(proxy = proxy),
        proxyTest = test,
        proxyStatus = status,
    )

    private fun render(state: ScopeUiState) {
        compose.setContent { ScopeTheme { SettingsScreen(uiState = state, actions = actions()) } }
    }

    private fun httpProxy(
        host: String = "10.0.0.2",
        port: Int? = 8080,
        username: String = "",
        password: String = "",
    ) = ProxySettings(
        mode = ProxyMode.HTTP,
        host = host,
        port = port,
        username = username,
        password = password,
    )

    // ------------------------------------------------------------------ 状态与限制

    @Test
    fun offModeShowsDirectConnectionAndNoProxyFields() {
        render(state(ProxySettings.Default))

        compose.onNodeWithText("直连：未使用代理").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithTag(PROXY_HOST_TAG).assertCountEquals(0)
        compose.onAllNodesWithText("仅 Wi-Fi").assertCountEquals(0)
    }

    @Test
    fun appliedProxyShowsWebViewStatusAndReloadHint() {
        render(
            state(
                httpProxy(),
                status = ProxyStatus.Applied("http://10.0.0.2:8080"),
            ),
        )

        compose.onNodeWithText(ProxyStatus.Applied("http://10.0.0.2:8080").message())
            .performScrollTo()
            .assertIsDisplayed()
        compose.onNodeWithText("· 代理是进程级设置：已打开的页面需要重新加载才会走新的网络路径。")
            .performScrollTo()
            .assertIsDisplayed()
    }

    @Test
    fun authenticatedProxyShowsWebViewLimitFromProxyStatus() {
        render(
            state(
                httpProxy(username = "u", password = "p"),
                status = ProxyStatus.AuthUnsupported,
            ),
        )

        compose.onNodeWithText(ProxyStatus.AuthUnsupported.message()).performScrollTo().assertIsDisplayed()
        assertTrue(ProxyStatus.AuthUnsupported.message().contains("407"))
    }

    @Test
    fun apiBelow29ShowsUnsupportedCopyFromProxyStatus() {
        val unsupported = ProxyStatus.Unsupported(apiLevel = 28, featureMissing = false)
        render(state(httpProxy(), status = unsupported))

        compose.onNodeWithText(unsupported.message()).performScrollTo().assertIsDisplayed()
        assertTrue(unsupported.message().contains("Android 10+"))
    }

    // ------------------------------------------------------------------ 密码

    @Test
    fun passwordIsMaskedAndNeverShownAsPlainText() {
        val secret = "s3cret-value"
        render(state(httpProxy(username = "u", password = secret)))

        val field = compose.onNodeWithTag(PROXY_PASSWORD_TAG).fetchSemanticsNode()
        assertTrue(
            "密码输入框必须带 Password 语义（遮罩）",
            field.config.contains(SemanticsProperties.Password),
        )

        val leaks = compose.onAllNodesWithText(secret, substring = true)
            .fetchSemanticsNodes()
            .filter { node -> node.config.getOrNull(SemanticsActions.SetText) == null }
        assertTrue("密码不得以明文文本出现：" + leaks, leaks.isEmpty())
    }

    // ------------------------------------------------------------------ 校验与保存

    @Test
    fun missingPortShowsInlineErrorAndBlocksSave() {
        render(state(httpProxy(port = null)))

        compose.onNodeWithText(ProxyConfigError.PORT_OUT_OF_RANGE.message).performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag(PROXY_SAVE_TAG).assertIsNotEnabled()

        compose.onNodeWithTag(PROXY_PORT_TAG).performScrollTo().performTextInput("8080")

        compose.onNodeWithTag(PROXY_SAVE_TAG).assertIsEnabled()
        compose.onNodeWithTag(PROXY_SAVE_TAG).performScrollTo().performClick()

        assertEquals(1, saved.size)
        assertEquals("8080", saved.single().portText)
        assertEquals(ProxyMode.HTTP, saved.single().mode)
    }

    @Test
    fun switchingToOffSavesDirectConnection() {
        render(state(httpProxy()))

        // 分段控件按语义标签定位；直接触发 OnClick 语义动作（不受滚动/坐标影响）
        compose.onNodeWithTag(PROXY_MODE_OFF_TAG).performScrollTo()
        compose.onNodeWithTag(PROXY_MODE_OFF_TAG).performSemanticsAction(SemanticsActions.OnClick)
        compose.onAllNodesWithTag(PROXY_HOST_TAG).assertCountEquals(0)
        compose.onNodeWithTag(PROXY_SAVE_TAG).performScrollTo().performClick()

        assertEquals(1, saved.size)
        assertEquals(ProxyMode.OFF, saved.single().mode)
    }

    @Test
    fun testButtonPassesCurrentDraft() {
        render(state(ProxySettings(mode = ProxyMode.SOCKS5, host = "proxy.local", port = 1080)))

        compose.onNodeWithTag(PROXY_TEST_TAG).performScrollTo().performClick()

        assertEquals(1, tested.size)
        assertEquals(ProxyMode.SOCKS5, tested.single().mode)
        assertEquals("proxy.local", tested.single().host)
        assertEquals("1080", tested.single().portText)
    }

    // ------------------------------------------------------------------ 测试连接三态

    @Test
    fun testingStateShowsProgress() {
        render(state(httpProxy(), test = ProxyTestUi.Testing))

        compose.onAllNodesWithText("检测中…").assertCountEquals(2) // 按钮文案 + 右侧状态
    }

    @Test
    fun successShowsLatencyAndMessage() {
        render(
            state(
                httpProxy(),
                test = ProxyTestUi.Success(23, "经 http://10.0.0.2:8080 连通（HTTP 200，23 ms）"),
            ),
        )

        compose.onNodeWithText("连接成功 · 23 ms").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("经 http://10.0.0.2:8080 连通（HTTP 200，23 ms）").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun failureShowsCodeAndMessage() {
        render(
            state(
                httpProxy(),
                test = ProxyTestUi.Failure("proxy.timeout", "经 http://10.0.0.2:8080 测试失败：连接超时"),
            ),
        )

        compose.onNodeWithText("失败 · proxy.timeout").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("经 http://10.0.0.2:8080 测试失败：连接超时").performScrollTo().assertIsDisplayed()
    }
}
