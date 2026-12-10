package com.scope.scanner.ui.state

import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.data.ProxyMode
import com.scope.scanner.data.ProxySettings
import com.scope.scanner.data.ScanRecord
import com.scope.scanner.data.SettingsState
import com.scope.scanner.data.ThemeMode
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyTestCode
import com.scope.scanner.proxy.ProxyTestResult
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import com.scope.scanner.scan.ScanUiState
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ViewModel + StateFlow 的接线测试（t15 验收：首页 / 机型与模式 / 设置接真实状态）。
 *
 * 纯 JVM：ViewModel 只依赖 ScopePorts 接口，测试用内存替身，不需要 Robolectric。
 * 真实的 SpecRepository/UaComposer 接线由 AndroidSpecPortTest（Robolectric + 真实 assets）覆盖。
 */
class ScopeViewModelTest {

    // ------------------------------------------------------------------ 替身

    private class FakeSettingsPort(initial: SettingsState = SettingsState.Default) : ScopeSettingsPort {
        val state = MutableStateFlow(initial)
        var writes = 0
        override val settings: Flow<SettingsState> = state
        override fun update(transform: (SettingsState) -> SettingsState) {
            writes++
            state.value = transform(state.value)
        }
    }

    private class FakeRecordsPort : ScopeRecordsPort {
        val rows = MutableStateFlow<List<ScanRecord>>(emptyList())
        val recorded = mutableListOf<ScanResult>()
        val opened = mutableListOf<Long>()
        var cleared = 0
        private var nextId = 1L

        override fun observeRecent(limit: Int): Flow<List<ScanRecord>> = rows.map { it.take(limit) }

        override fun record(
            result: ScanResult,
            profileId: String,
            mode: BrowserMode,
            incognito: Boolean,
            keepRaw: Boolean,
        ) {
            recorded += result
            if (incognito) return
            val id = nextId++
            rows.value = listOf(
                ScanRecord(
                    id = id,
                    createdAt = result.scannedAt,
                    raw = result.raw,
                    url = result.url,
                    format = result.format,
                    source = result.source,
                    profileId = profileId,
                    mode = mode,
                    opened = false,
                    elapsedMs = null,
                ),
            ) + rows.value
        }

        override fun markOpened(recordId: Long) {
            opened += recordId
        }

        override fun clear() {
            cleared++
            rows.value = emptyList()
        }
    }

    private class FakeSpecPort(
        private var loadResult: SpecLoadResult = ScopeViewModelTest.Loaded24,
        private var updateResult: SpecUpdateResult = SpecUpdateResult.UpToDate,
    ) : ScopeSpecPort {
        var loads = 0
        var checks = 0
        var specConfiguration: SpecConfiguration = SpecConfiguration()
        val profiles = mutableMapOf<String, DeviceProfile>()

        override fun configuration(): SpecConfiguration = specConfiguration

        fun setLoad(result: SpecLoadResult) {
            loadResult = result
        }

        fun setUpdate(result: SpecUpdateResult) {
            updateResult = result
        }

        override suspend fun load(): SpecLoadResult {
            loads++
            return loadResult
        }

        override suspend fun checkForUpdate(): SpecUpdateResult {
            checks++
            return updateResult
        }

        override fun deviceProfile(profileId: String?): DeviceProfile? = profiles[profileId]

        override fun uaPreview(profileId: String?, mode: BrowserMode, netType: String): UaPreviewResult =
            UaPreviewResult.Ok("UA|" + profileId + "|" + mode.wire + "|" + netType, "1.0.0")

        override fun webFingerprint(profileId: String?, userAgent: String, netType: String): Fingerprint =
            Fingerprint(userAgent = userAgent, devicePixelRatio = "2.75")
    }

    private class FakeProxyPort(
        var testResult: ProxyTestResult = ProxyTestResult(
            success = true,
            code = ProxyTestCode.OK,
            elapsedMs = 23,
            message = "经 socks5://proxy.local:1080 连通（HTTP 200，23 ms）",
        ),
        var applyResult: ProxyStatus = ProxyStatus.Applied("http://10.0.0.2:8080"),
    ) : ScopeProxyPort {
        val tested = mutableListOf<ProxyConfig>()
        val applied = mutableListOf<ProxyConfig>()

        override suspend fun test(config: ProxyConfig): ProxyTestResult {
            tested += config
            return testResult
        }

        override suspend fun apply(config: ProxyConfig): ProxyStatus {
            applied += config
            return applyResult
        }
    }
    private val proxyPort = FakeProxyPort()

    private fun freshModel(): Pair<ScopePorts, Triple<FakeSettingsPort, FakeRecordsPort, FakeSpecPort>> {
        val settings = FakeSettingsPort()
        val records = FakeRecordsPort()
        val spec = FakeSpecPort()
        spec.profiles[XIAOMI] = DeviceProfile(XIAOMI, "Xiaomi 14", "Android 15", "460 dpi · SM8650")
        spec.profiles[PIXEL] = DeviceProfile(PIXEL, "Pixel 8", "Android 14", "420 dpi")
        return ScopePorts(settings = settings, records = records, spec = spec, proxy = proxyPort) to
            Triple(settings, records, spec)
    }

    // ------------------------------------------------------------------ 初始态

    @Test
    fun initialStateIsLoadingNotFakeData() {
        val (ports, _) = freshModel()
        val state = ScopeViewModel(ports).uiState.value
        assertEquals(SettingsState.Default, state.settings)
        assertEquals(ThemeMode.SYSTEM, state.settings.theme)
        assertTrue(state.spec.isLoading)
        assertTrue(state.spec.devices.isEmpty())
        assertEquals("机型数据加载中", state.profile.displayName)
        assertTrue(state.recent.isEmpty())
        assertNull(state.lastResult)
        assertEquals(ScanUiState.Idle, state.scanState)
    }

    // ------------------------------------------------------------------ 设置（落盘 + 状态）

    @Test
    fun themeSelectionPersistsAndUpdatesState() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.selectTheme(ThemeMode.DARK)
        assertEquals(ThemeMode.DARK, vm.uiState.value.settings.theme)
        assertEquals(ThemeMode.DARK, deps.first.state.value.theme)
        assertTrue(deps.first.writes >= 1)
    }

    @Test
    fun externalSettingsFlowIsApplied() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.applySettings(SettingsState.Default.copy(mode = BrowserMode.SOUL, netType = "5G"))
        assertEquals(BrowserMode.SOUL, vm.uiState.value.settings.mode)
        assertEquals(BrowserMode.SOUL, vm.uiState.value.profile.mode)
        assertEquals("5G", vm.uiState.value.profile.netType)
        // 外部流不应反向写回 DataStore
        assertEquals(0, deps.first.writes)
    }

    @Test
    fun booleanSettingsReachTheStore() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.setAutoScan(true)
        vm.setSound(false)
        vm.setVibrate(false)
        vm.setIncognito(true)
        vm.setKeepRaw(false)
        val persisted = deps.first.state.value
        assertTrue(persisted.autoScan)
        assertTrue(!persisted.sound)
        assertTrue(!persisted.vibrate)
        assertTrue(persisted.incognito)
        assertTrue(!persisted.keepRaw)
        assertEquals(5, deps.first.writes)
    }

    // ------------------------------------------------------------------ 规格快照 + UA

    @Test
    fun refreshSpecPublishesDevicesAndUa() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()

        val state = vm.uiState.value
        assertTrue(state.spec.isReady)
        assertEquals("seed-2026.11.30.1", state.spec.dataVersion)
        assertEquals(2, state.spec.modelCount)
        assertEquals(2, state.devices.size)
        assertEquals(SpecSource.SEED, state.spec.source)
        assertEquals("Xiaomi 14", state.profile.displayName)
        assertEquals("Android 15", state.profile.osLabel)
        val ua = state.profile.ua
        assertTrue(ua is UaPreviewUi.Ready)
        assertTrue((ua as UaPreviewUi.Ready).ua.startsWith("UA|" + XIAOMI + "|wechat|"))
    }

    @Test
    fun specFailureSurfacesErrorAndRetryWorks() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        deps.third.setLoad(SpecLoadResult.Failed("spec.network", "连不上"))
        vm.refreshSpec()
        assertTrue(vm.uiState.value.spec.isFailed)
        assertEquals("spec.network", vm.uiState.value.spec.errorCode)
        assertEquals("spec.network", (vm.uiState.value.profile.ua as UaPreviewUi.Failed).code)

        deps.third.setLoad(ScopeViewModelTest.Loaded24)
        vm.refreshSpec()
        assertTrue(vm.uiState.value.spec.isReady)
        assertEquals(2, deps.third.loads)
    }

    @Test
    fun switchingModelChangesUaSummary() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()
        val before = vm.uiState.value.profile.ua as UaPreviewUi.Ready

        vm.selectDevice(PIXEL)

        val after = vm.uiState.value.profile.ua as UaPreviewUi.Ready
        assertEquals("Pixel 8", vm.uiState.value.profile.displayName)
        assertTrue(before.ua != after.ua)
        assertTrue(after.ua.contains(PIXEL))
        assertEquals(PIXEL, deps.first.state.value.profileId)
    }

    @Test
    fun switchingModeChangesUaSummaryToo() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()
        val wechat = (vm.uiState.value.profile.ua as UaPreviewUi.Ready).ua

        vm.selectMode(BrowserMode.QQ)

        val qq = (vm.uiState.value.profile.ua as UaPreviewUi.Ready).ua
        assertTrue(qq.contains("|qq|"))
        assertTrue(wechat != qq)
    }

    @Test
    fun fingerprintIsDerivedWithUaAndDroppedWhenUnavailable() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)

        // 未加载：没有 UA 也没有指纹
        assertEquals(null, vm.uiState.value.webFingerprint)

        vm.refreshSpec()
        val fingerprint = vm.uiState.value.webFingerprint
        assertTrue("指纹必须与 UA 同源生成：" + fingerprint, fingerprint != null)
        assertEquals((vm.uiState.value.profile.ua as UaPreviewUi.Ready).ua, fingerprint!!.userAgent)

        // UA 不可用（快照失败）时指纹必须清空，不能留下上一次的
        deps.third.setLoad(SpecLoadResult.Failed("spec.network", "断了"))
        vm.refreshSpec()
        assertEquals(null, vm.uiState.value.webFingerprint)
    }

    @Test
    fun uaSummaryIsStableAcrossUnrelatedSettingsChanges() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()
        val first = (vm.uiState.value.profile.ua as UaPreviewUi.Ready).ua

        vm.setSound(false)
        vm.setVibrate(false)

        val second = (vm.uiState.value.profile.ua as UaPreviewUi.Ready).ua
        assertEquals("无关设置变化不应重算 UA（否则随机段每帧都在变）", first, second)
    }

    @Test
    fun previewAndSaveDeviceSelection() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()

        vm.previewDevice(PIXEL)
        assertEquals(PIXEL, vm.uiState.value.pendingDeviceId)
        assertTrue((vm.uiState.value.pendingUa as UaPreviewUi.Ready).ua.contains(PIXEL))
        // 预览不落盘
        assertEquals(SettingsState.Default.profileId, deps.first.state.value.profileId)

        vm.saveDeviceSelection()
        assertEquals(PIXEL, deps.first.state.value.profileId)
        assertEquals(PIXEL, vm.uiState.value.settings.profileId)
        assertNull(vm.uiState.value.pendingDeviceId)

        vm.previewDevice(XIAOMI)
        vm.clearDevicePreview()
        assertNull(vm.uiState.value.pendingDeviceId)
        assertEquals(UaPreviewUi.Idle, vm.uiState.value.pendingUa)
    }

    // ------------------------------------------------------------------ 检查更新

    @Test
    fun checkUpdateMapsAllOutcomes() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports) { 1_700_000_000_000L }
        vm.refreshSpec()

        deps.third.setUpdate(SpecUpdateResult.UpToDate)
        vm.checkForUpdate()
        assertTrue(vm.uiState.value.spec.update is SpecUpdateUi.UpToDate)
        assertEquals(1_700_000_000_000L, deps.first.state.value.lastSpecCheckAt)

        deps.third.setUpdate(SpecUpdateResult.Failed("spec.network", "连不上更新源"))
        vm.checkForUpdate()
        val failed = vm.uiState.value.spec.update as SpecUpdateUi.Failed
        assertEquals("spec.network", failed.code)

        val activated = SpecSnapshotInfo(
            dataVersion = "2026.12.01.1",
            modelCount = 671,
            source = SpecSource.REMOTE,
            signed = true,
            devices = listOf(DeviceOption(PIXEL, "Google", "Pixel 8", "Pixel 8 · Android 14")),
        )
        deps.third.setUpdate(SpecUpdateResult.Activated(activated, "seed-2026.11.30.1"))
        deps.third.profiles[PIXEL] = DeviceProfile(PIXEL, "Pixel 8", "Android 14", "420 dpi")
        vm.checkForUpdate()
        assertEquals("2026.12.01.1", vm.uiState.value.spec.dataVersion)
        assertEquals(671, vm.uiState.value.spec.modelCount)
        assertTrue(vm.uiState.value.spec.update is SpecUpdateUi.Updated)
        assertEquals(3, deps.third.checks)
    }

    @Test
    fun checkUpdateIsNotReentrantWhileChecking() = runBlocking {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        deps.third.setUpdate(SpecUpdateResult.UpToDate)
        vm.checkForUpdate()
        assertEquals(1, deps.third.checks)
    }

    @Test
    fun checkUpdateIsDisabledWhenDataSourceIsUnconfigured() = runBlocking {
        val (ports, deps) = freshModel()
        deps.third.specConfiguration = SpecConfiguration(dataSourceConfigured = false)
        val vm = ScopeViewModel(ports) { 1_700_000_000_000L }

        vm.checkForUpdate()

        val failed = vm.uiState.value.spec.update as SpecUpdateUi.Failed
        assertEquals(SpecCodes.NOT_CONFIGURED, failed.code)
        assertEquals("禁用时不应调用端口", 0, deps.third.checks)
        assertNull("禁用时不能写 lastSpecCheckAt", deps.first.state.value.lastSpecCheckAt)
        assertFalse(vm.uiState.value.spec.canCheckForUpdate)
        assertTrue(vm.uiState.value.spec.checkDisabledReason!!.contains("数据源未配置"))
    }

    @Test
    fun checkUpdateIsDisabledWhenReleaseHasNoTrustKeys() = runBlocking {
        val (ports, deps) = freshModel()
        deps.third.specConfiguration = SpecConfiguration(
            dataSourceConfigured = true,
            signatureRequired = true,
            trustKeyIds = emptyList(),
        )
        val vm = ScopeViewModel(ports)

        vm.checkForUpdate()

        val failed = vm.uiState.value.spec.update as SpecUpdateUi.Failed
        assertEquals(SpecCodes.TRUST_KEYS_MISSING, failed.code)
        assertEquals("没有公钥时不应调用端口", 0, deps.third.checks)
        assertTrue(vm.uiState.value.spec.checkDisabledReason!!.contains("信任公钥"))
    }

    // ------------------------------------------------------------------ 记录

    @Test
    fun scanHitPersistsRecordAndOptimisticallyShowsIt() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        val result = ScanResult(
            raw = "https://example.com/landing",
            format = "QR_CODE",
            source = ScanSource.CAMERA,
            url = "https://example.com/landing",
            scannedAt = 1_700_000_000_000L,
            elapsedMs = 420L,
        )

        vm.onScanHit(result)

        assertEquals(result, vm.uiState.value.lastResult)
        assertEquals(1, deps.second.recorded.size)
        assertEquals(1, vm.uiState.value.recent.size)
        assertEquals(ScopeViewModel.LOCAL_RECORD_ID, vm.uiState.value.recent.first().id)
        assertEquals("https://example.com/landing", vm.uiState.value.recent.first().text)
    }

    @Test
    fun incognitoSkipsRecordButStillShowsResult() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.setIncognito(true)
        vm.onScanHit(ScanResult("payload", "TEXT", ScanSource.MANUAL, null, scannedAt = 1L))
        assertEquals(1, deps.second.recorded.size)
        assertTrue(vm.uiState.value.recent.isEmpty())
        assertTrue(vm.uiState.value.lastResult != null)
    }

    @Test
    fun externalRecentFlowReplacesOptimisticRows() {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.applyRecent(
            listOf(
                RecentRecord(7L, "https://a.example", ScanSource.CAMERA, RecentStatus.OPENED, 1_000L),
            ),
        )
        assertEquals(1, vm.uiState.value.recent.size)
        assertEquals(RecentStatus.OPENED, vm.uiState.value.recent.first().status)
    }

    @Test
    fun markResultOpenedOnlyTouchesPersistedRows() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.applyRecent(listOf(RecentRecord(9L, "x", ScanSource.CAMERA, RecentStatus.RECOGNIZED, 1L)))
        vm.markResultOpened()

        assertEquals(listOf(9L), deps.second.opened)
        assertEquals(RecentStatus.OPENED, vm.uiState.value.recent.first().status)
    }

    @Test
    fun clearRecentClearsRoom() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.applyRecent(listOf(RecentRecord(1L, "x", ScanSource.CAMERA, RecentStatus.RECOGNIZED, 1L)))
        vm.clearRecent()
        assertEquals(1, deps.second.cleared)
        assertTrue(vm.uiState.value.recent.isEmpty())
    }

    @Test
    fun manualInputTrimsAndLeavesUrlDecisionToPolicy() {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.onManualInput("   ")
        assertNull(vm.uiState.value.lastResult)

        vm.onManualInput("  weixin://dl/business  ")
        val result = vm.uiState.value.lastResult
        assertTrue(result != null)
        assertEquals("weixin://dl/business", result!!.raw)
        assertEquals(ScanSource.MANUAL, result.source)
        assertEquals(ScopeViewModel.MANUAL_FORMAT, result.format)
        assertNull(result.url)
    }

    @Test
    fun resetResultAndScanStateMirror() {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.onScanHit(ScanResult("payload", "TEXT", ScanSource.MANUAL, null, scannedAt = 1L))
        vm.resetResult()
        assertNull(vm.uiState.value.lastResult)

        vm.onScanStateChanged(ScanUiState.Hints(ScanUiState.HintReason.NO_CODE_IN_VIEW))
        assertEquals(
            ScanUiState.Hints(ScanUiState.HintReason.NO_CODE_IN_VIEW),
            vm.uiState.value.scanState,
        )
    }

    @Test
    fun deviceQueryFiltersLoadedDevices() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        vm.refreshSpec()

        vm.setDeviceQuery("pixel")
        assertEquals(listOf("Pixel 8"), vm.uiState.value.filteredDevices.map { it.displayName })

        vm.setDeviceQuery("android 15")
        assertEquals(listOf("Xiaomi 14"), vm.uiState.value.filteredDevices.map { it.displayName })

        vm.setDeviceQuery("")
        assertEquals(2, vm.uiState.value.filteredDevices.size)
    }

    // ------------------------------------------------------------------ 代理

    @Test
    fun saveProxyPersistsValidConfigurationOnly() {
        val (ports, deps) = freshModel()
        val vm = ScopeViewModel(ports)

        vm.saveProxy(
            ProxyDraft(
                mode = ProxyMode.HTTP,
                host = "10.0.0.2",
                portText = "8080",
                username = "u",
                password = "p",
                wifiOnly = true,
            ),
        )
        val saved = deps.first.state.value.proxy
        assertEquals(ProxyMode.HTTP, saved.mode)
        assertEquals("10.0.0.2", saved.host)
        assertEquals(8080, saved.port)
        assertEquals("u", saved.username)
        assertEquals("p", saved.password)
        assertTrue(saved.wifiOnly)

        // 端口越界：校验不过，不落盘（保留上一次的有效配置）
        vm.saveProxy(ProxyDraft(mode = ProxyMode.HTTP, host = "10.0.0.2", portText = "99999"))
        assertEquals(8080, deps.first.state.value.proxy.port)

        // 关闭代理：回到直连（端口与凭据都清空）
        vm.saveProxy(ProxyDraft(mode = ProxyMode.OFF))
        assertEquals(ProxyMode.OFF, deps.first.state.value.proxy.mode)
        assertNull(deps.first.state.value.proxy.port)
    }

    @Test
    fun testProxyConnectionMapsSuccessAndFailure() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)
        val draft = ProxyDraft(mode = ProxyMode.SOCKS5, host = "proxy.local", portText = "1080")

        vm.testProxyConnection(draft)
        assertEquals(ProxyTestUi.Success(23, proxyPort.testResult.message), vm.uiState.value.proxyTest)
        assertEquals(1, proxyPort.tested.size)
        assertEquals(1080, proxyPort.tested.first().port)
        assertEquals(com.scope.scanner.proxy.ProxyMode.SOCKS5, proxyPort.tested.first().mode)

        proxyPort.testResult = ProxyTestResult(
            success = false,
            code = ProxyTestCode.TIMEOUT,
            elapsedMs = 4000,
            message = "经 socks5://proxy.local:1080 测试失败：连接超时",
        )
        vm.testProxyConnection(draft)
        val failure = vm.uiState.value.proxyTest as ProxyTestUi.Failure
        assertEquals("proxy.timeout", failure.code)
        assertTrue(failure.message.contains("连接超时"))
    }

    @Test
    fun testProxyConnectionRejectsIncompleteDraftWithoutNetwork() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)

        vm.testProxyConnection(ProxyDraft(mode = ProxyMode.HTTP, host = "", portText = ""))

        val failure = vm.uiState.value.proxyTest as ProxyTestUi.Failure
        assertEquals("proxy.invalid_config", failure.code)
        assertTrue("校验不过时不该发起探测", proxyPort.tested.isEmpty())
    }

    @Test
    fun applyProxyRecordsWebViewStatusAndOffMeansDirect() = runBlocking {
        val (ports, _) = freshModel()
        val vm = ScopeViewModel(ports)

        vm.applyProxy(ProxySettings(mode = ProxyMode.HTTP, host = "10.0.0.2", port = 8080))
        assertEquals(ProxyStatus.Applied("http://10.0.0.2:8080"), vm.uiState.value.proxyStatus)
        assertEquals(1, proxyPort.applied.size)

        // 关闭代理 = 清空覆盖、回到直连
        proxyPort.applyResult = ProxyStatus.Cleared
        vm.applyProxy(ProxySettings.Default)
        assertEquals(ProxyStatus.Cleared, vm.uiState.value.proxyStatus)

        proxyPort.applyResult = ProxyStatus.AuthUnsupported
        vm.applyProxy(
            ProxySettings(mode = ProxyMode.HTTP, host = "h", port = 1, username = "u", password = "p"),
        )
        assertEquals(ProxyStatus.AuthUnsupported, vm.uiState.value.proxyStatus)
    }
    companion object {
        const val XIAOMI: String = "android:xiaomi:23127pn0cc"
        const val PIXEL: String = "android:google:pixel8"

        val Loaded24: SpecLoadResult.Loaded = SpecLoadResult.Loaded(
            SpecSnapshotInfo(
                dataVersion = "seed-2026.11.30.1",
                modelCount = 2,
                source = SpecSource.SEED,
                signed = false,
                devices = listOf(
                    DeviceOption(XIAOMI, "Xiaomi", "Xiaomi 14", "23127PN0CC · Android 15"),
                    DeviceOption(PIXEL, "Google", "Pixel 8", "Pixel 8 · Android 14"),
                ),
            ),
        )
    }
}