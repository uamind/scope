package com.scope.scanner.ui.state

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.data.ProxySettings
import com.scope.scanner.data.SettingsState
import com.scope.scanner.data.ThemeMode
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.proxy.ProxyTestResult
import com.scope.scanner.proxy.toProxyConfig
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import com.scope.scanner.scan.ScanUiState
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update

/**
 * 六屏共用的 ViewModel（计划书 §7.1 单 Activity）。
 *
 * 设计约束：
 * - **唯一状态源**是 [uiState]（StateFlow），屏幕只读它、只通过 [ScopeActions] 触发变更；
 * - 依赖全部经 [ScopePorts] 注入，本类不 import 任何 android.* / DataStore / Room / 网络类型，
 *   整类可在 JVM 单测里跑完（默认端口全是内存实现）；
 * - 写入采用**乐观更新**：先改 [uiState] 再调端口落盘，磁盘/网络失败不会把界面卡在中间态；
 * - 外部状态（设置、最近记录）由 ScopeRoot 收集后用 [applySettings] / [applyRecent] 回灌，
 *   这样 ViewModel 不需要 CoroutineScope，也就不依赖 Main dispatcher（JVM 测试无需 Robolectric）。
 *
 * 主构造函数参数全部有默认值，Kotlin 会生成无参构造；生产由 [factory] 注入真实端口。
 */
class ScopeViewModel(
    private val ports: ScopePorts = ScopePorts(),
    /** 时间来源，单测可注入假时钟。 */
    private val clock: () -> Long = System::currentTimeMillis,
) : ViewModel() {

    private val _uiState = MutableStateFlow(ScopeUiState())

    /** 六屏唯一的 UI 状态流。 */
    val uiState: StateFlow<ScopeUiState> = _uiState.asStateFlow()

    /** 设置热流（DataStore）：ScopeRoot 收集后调 [applySettings]。 */
    val settingsUpdates: Flow<SettingsState> = ports.settings.settings

    /** 最近记录热流（Room）：ScopeRoot 收集后调 [applyRecent]。 */
    val recentUpdates: Flow<List<RecentRecord>> =
        ports.records.observeRecent(RECENT_LIMIT).map { rows -> rows.map { it.toRecentRecord() } }

    /** 上一次合成 UA 的输入指纹：同一次设置变化不重复合成（否则随机段每帧都在变）。 */
    private var lastUaKey: UaKey? = null

    // ------------------------------------------------------------------ 设置（乐观写）

    /** 外观三态：跟随系统 / 浅色 / 深色（主题入口在 ScopeRoot，ColorScheme 由 tokens 生成）。 */
    fun selectTheme(theme: ThemeMode) = updateSettings { it.copy(theme = theme) }

    /** 切浏览器壳模式；首页预设卡与 UA 摘要同步刷新。 */
    fun selectMode(mode: BrowserMode) = updateSettings { it.copy(mode = mode) }

    fun setAutoScan(enabled: Boolean) = updateSettings { it.copy(autoScan = enabled) }

    fun setSound(enabled: Boolean) = updateSettings { it.copy(sound = enabled) }

    fun setVibrate(enabled: Boolean) = updateSettings { it.copy(vibrate = enabled) }

    fun setIncognito(enabled: Boolean) = updateSettings { it.copy(incognito = enabled) }

    fun setKeepRaw(enabled: Boolean) = updateSettings { it.copy(keepRaw = enabled) }

    /** 预设页搜索框输入（纯本地 UI 状态，不落盘）。 */
    fun setDeviceQuery(query: String) = _uiState.update { it.copy(deviceQuery = query) }

    /** 选中机型并立即生效（预设页「保存」用它）。 */
    fun selectDevice(profileId: String) = updateSettings { it.copy(profileId = profileId) }

    /** 外部设置流回灌（ScopeRoot 收集 DataStore）。 */
    fun applySettings(settings: SettingsState) {
        if (_uiState.value.settings == settings && _uiState.value.profile.profileId != null) return
        _uiState.update { it.copy(settings = settings) }
        refreshProfile()
    }

    private fun updateSettings(block: (SettingsState) -> SettingsState) {
        val next = block(_uiState.value.settings)
        _uiState.update { it.copy(settings = next) }
        ports.settings.update(block)
        refreshProfile()
    }

    // ------------------------------------------------------------------ 机型与模式页

    /**
     * 预览某个机型的 UA（不保存）。
     *
     * 设计稿页面 05 的「UA 摘要预览」：点一行就换一串 UA，用户能直接看出机型差异。
     */
    fun previewDevice(profileId: String) {
        _uiState.update { it.copy(pendingDeviceId = profileId, pendingUa = UaPreviewUi.Loading) }
        val settings = _uiState.value.settings
        _uiState.update { it.copy(pendingUa = uaPreview(profileId, settings.mode, settings.netType)) }
    }

    /** 保存预设页的临时选择（并回到已保存态）。 */
    fun saveDeviceSelection() {
        val pending = _uiState.value.pendingDeviceId ?: return
        updateSettings { it.copy(profileId = pending) }
        clearDevicePreview()
    }

    /** 放弃预设页的临时选择（返回键 / 取消）。 */
    fun clearDevicePreview() = _uiState.update {
        it.copy(pendingDeviceId = null, pendingUa = UaPreviewUi.Idle)
    }

    // ------------------------------------------------------------------ 代理

    /**
     * 保存代理配置（设置页「保存」）。
     *
     * 校验不过**不落盘**（页面就地显示字段错误）；通过后写 SettingsStore，
     * 密码由 SettingsStore 交给 ProxyCredentialVault（DataStore 里没有 password 键）。
     */
    fun saveProxy(draft: ProxyDraft) {
        val proxy = draft.toSettings() ?: return
        _uiState.update { it.copy(proxyTest = ProxyTestUi.Idle) }
        updateSettings { it.copy(proxy = proxy) }
    }

    /**
     * 「测试连接」：经代理请求一次探针地址（t26 ProxyTester），结果进 [ScopeUiState.proxyTest]。
     *
     * 配置不合法时直接给失败态，不发起网络请求。
     */
    suspend fun testProxyConnection(draft: ProxyDraft) {
        val config = draft.toConfig()
        if (config == null) {
            _uiState.update {
                it.copy(proxyTest = ProxyTestUi.Failure("proxy.invalid_config", "先修正主机 / 端口 / 凭据再测试"))
            }
            return
        }
        _uiState.update { it.copy(proxyTest = ProxyTestUi.Testing) }
        val result = ports.proxy.test(config)
        _uiState.update { state -> state.copy(proxyTest = result.toUi()) }
    }

    /**
     * 把已保存的代理应用到内置 WebView（ScopeRoot 在设置变化时调用）。
     *
     * 结论直接来自 t27 的 WebViewProxy：API<29 / 认证代理 / 失败都由它给文案；
     * 关闭代理时这会把覆盖清空、回到直连。
     */
    suspend fun applyProxy(settings: ProxySettings) {
        val status = ports.proxy.apply(settings.toProxyConfig())
        _uiState.update { state -> state.copy(proxyStatus = status) }
    }

    private fun ProxyTestResult.toUi(): ProxyTestUi = if (success) {
        ProxyTestUi.Success(elapsedMs = elapsedMs, message = message)
    } else {
        ProxyTestUi.Failure(code = code.wire, message = message)
    }
    // ------------------------------------------------------------------ 规格快照

    /** 读当前快照（首装会把 assets/spec-seed 装成种子快照）。失败落到 [SpecLoadState.FAILED]。 */
    suspend fun refreshSpec() {
        syncSpecConfiguration()
        _uiState.update { state ->
            state.copy(
                spec = state.spec.copy(
                    state = SpecLoadState.LOADING,
                    errorCode = null,
                    errorMessage = null,
                ),
            )
        }
        when (val result = ports.spec.load()) {
            is SpecLoadResult.Loaded -> applySpecInfo(result.info)
            is SpecLoadResult.Failed -> {
                lastUaKey = null
                _uiState.update { state ->
                    state.copy(
                        spec = state.spec.copy(
                            state = SpecLoadState.FAILED,
                            errorCode = result.code,
                            errorMessage = result.message,
                        ),
                        profile = state.profile.copy(ua = UaPreviewUi.Failed(result.code, result.message)),
                        // 快照坏了就不能再拿上一次的指纹去打开页面
                        webFingerprint = null,
                    )
                }
            }
        }
    }

    /** 设置页「检查更新」：成功激活后机型库与 UA 摘要一起换新。 */
    suspend fun checkForUpdate() {
        if (_uiState.value.spec.update == SpecUpdateUi.Checking) return
        syncSpecConfiguration()
        val spec = _uiState.value.spec
        // R1：数据源未配置 / release 无公钥时明确失败，不请求网络、不写 lastSpecCheckAt，
        // 也不把状态留在「已是最新」。
        if (!spec.canCheckForUpdate) {
            val code = if (!spec.configured) SpecCodes.NOT_CONFIGURED else SpecCodes.TRUST_KEYS_MISSING
            _uiState.update { state ->
                state.copy(
                    spec = state.spec.copy(
                        update = SpecUpdateUi.Failed(
                            code = code,
                            message = spec.checkDisabledReason ?: "检查更新不可用",
                        ),
                    ),
                )
            }
            return
        }
        _uiState.update { state -> state.copy(spec = state.spec.copy(update = SpecUpdateUi.Checking)) }
        val result = ports.spec.checkForUpdate()
        ports.settings.update { it.copy(lastSpecCheckAt = clock()) }
        when (result) {
            SpecUpdateResult.UpToDate -> _uiState.update { state ->
                state.copy(spec = state.spec.copy(update = SpecUpdateUi.UpToDate(state.spec.dataVersion)))
            }
            is SpecUpdateResult.Activated -> {
                applySpecInfo(result.info)
                _uiState.update { state ->
                    state.copy(
                        spec = state.spec.copy(
                            update = SpecUpdateUi.Updated(result.info.dataVersion, result.info.modelCount),
                        ),
                    )
                }
            }
            is SpecUpdateResult.Failed -> _uiState.update { state ->
                state.copy(spec = state.spec.copy(update = SpecUpdateUi.Failed(result.code, result.message)))
            }
        }
    }

    /** 把端口的数据源配置同步进 UI 状态（首帧与每次检查更新前）。 */
    private fun syncSpecConfiguration() {
        val configuration = ports.spec.configuration()
        _uiState.update { state -> state.copy(spec = state.spec.copy(configuration = configuration)) }
    }

    /** 记录流回灌（ScopeRoot 收集 Room）。 */
    fun applyRecent(rows: List<RecentRecord>) = _uiState.update { it.copy(recent = rows) }

    // ------------------------------------------------------------------ 扫码

    /**
     * 解码命中：把结果交给结果页，并按当前设置落一条记录（无痕 / 保留原文由 [ScopeRecordsPort] 处理）。
     *
     * 先在本地插一条临时记录（id = -1）保证结果页立刻有反馈；Room 回流后整表替换、临时记录消失。
     */
    fun onScanHit(result: ScanResult) {
        val settings = _uiState.value.settings
        ports.records.record(
            result = result,
            profileId = settings.profileId ?: SettingsState.DEFAULT_PROFILE_ID,
            mode = settings.mode,
            incognito = settings.incognito,
            keepRaw = settings.keepRaw,
        )
        _uiState.update { state ->
            val optimistic = if (settings.incognito) {
                state.recent
            } else {
                listOf(
                    RecentRecord(
                        id = LOCAL_RECORD_ID,
                        text = result.url ?: result.displayText(),
                        source = result.source,
                        status = RecentStatus.RECOGNIZED,
                        at = result.scannedAt,
                    ),
                ) + state.recent
            }
            state.copy(lastResult = result, recent = optimistic)
        }
    }

    /**
     * 手动输入（骨架）：只把原文交给结果页。
     *
     * 这里不判断 scheme，也不自动补全 https 前缀 —— 那是 UrlPolicy（t16）的职责。
     */
    fun onManualInput(raw: String) {
        val text = raw.trim()
        if (text.isEmpty()) return
        onScanHit(
            ScanResult(
                raw = text,
                format = MANUAL_FORMAT,
                source = ScanSource.MANUAL,
                url = null,
                scannedAt = clock(),
                elapsedMs = 0L,
            ),
        )
    }

    /** 结果页点了「打开」：把最近一条标记为已打开（t16/t17 真正打开 WebView 后调这里）。 */
    fun markResultOpened() {
        val newest = _uiState.value.recent.firstOrNull()
        if (newest != null && newest.id > 0) ports.records.markOpened(newest.id)
        _uiState.update { state ->
            state.copy(
                recent = state.recent.mapIndexed { index, record ->
                    if (index == 0) record.copy(status = RecentStatus.OPENED) else record
                },
            )
        }
    }

    /** 清掉当前结果（结果页「清除」/「再扫一次」）。 */
    fun resetResult() = _uiState.update { it.copy(lastResult = null) }

    /** 清空最近记录（同时清 Room）。 */
    fun clearRecent() {
        ports.records.clear()
        _uiState.update { it.copy(recent = emptyList()) }
    }

    /** ScanCoordinator（t12）状态镜像，供扫一扫页显示提示文案。 */
    fun onScanStateChanged(scanState: ScanUiState) = _uiState.update { it.copy(scanState = scanState) }

    // ------------------------------------------------------------------ 内部

    private fun applySpecInfo(info: SpecSnapshotInfo) {
        lastUaKey = null
        _uiState.update { state ->
            state.copy(
                spec = state.spec.copy(
                    state = SpecLoadState.READY,
                    dataVersion = info.dataVersion,
                    modelCount = info.modelCount,
                    source = info.source,
                    signed = info.signed,
                    devices = info.devices,
                    errorCode = null,
                    errorMessage = null,
                ),
            )
        }
        refreshProfile()
    }

    /** 重算首页预设卡：机型摘要 + 当前模式/网络下的 UA。 */
    private fun refreshProfile() {
        val state = _uiState.value
        val settings = state.settings
        // 快照读取失败时不能再拿机型说话：UA / 指纹一律清空，页面显示错误态
        val device = if (state.spec.isFailed) null else resolveDevice(settings, state.spec)
        // 指纹与 UA 同源：只在 UA 重新合成时一起派生（否则每次重组都会换一组 screen/WebGL 值）
        var fingerprint: Fingerprint? = state.webFingerprint
        val ua: UaPreviewUi = when {
            device == null -> {
                fingerprint = null
                when {
                    state.spec.isFailed -> UaPreviewUi.Failed(
                        code = state.spec.errorCode ?: SpecCodes.NO_DATA,
                        message = state.spec.errorMessage ?: "机型库读取失败",
                    )
                    state.spec.isLoading -> UaPreviewUi.Loading
                    else -> UaPreviewUi.Failed(SpecCodes.NO_DATA, "机型库为空或当前机型不在快照里")
                }
            }
            else -> {
                val key = UaKey(state.spec.dataVersion, device.profileId, settings.mode, settings.netType)
                if (key == lastUaKey) {
                    state.profile.ua
                } else {
                    lastUaKey = key
                    val computed = uaPreview(device.profileId, settings.mode, settings.netType)
                    fingerprint = (computed as? UaPreviewUi.Ready)?.let { ready ->
                        ports.spec.webFingerprint(device.profileId, ready.ua, settings.netType)
                    }
                    computed
                }
            }
        }
        _uiState.update { current ->
            current.copy(
                profile = ProfileSummary(
                    profileId = device?.profileId,
                    displayName = device?.displayName ?: if (current.spec.isLoading) "机型数据加载中" else "机型数据不可用",
                    osLabel = device?.osLabel.orEmpty(),
                    hardwareLabel = device?.hardwareLabel.orEmpty(),
                    mode = settings.mode,
                    netType = settings.netType,
                    ua = ua,
                ),
                webFingerprint = fingerprint,
            )
        }
    }

    /**
     * 解析当前机型：设置里的 profileId → 快照第一台（快照换版后旧机型可能已不存在）。
     * 两者都取不到时返回 null，由 UI 显示空态。
     */
    private fun resolveDevice(settings: SettingsState, spec: SpecUiState): DeviceProfile? {
        ports.spec.deviceProfile(settings.profileId)?.let { return it }
        val fallbackId = spec.devices.firstOrNull()?.profileId ?: return null
        return ports.spec.deviceProfile(fallbackId)
    }

    private fun uaPreview(profileId: String, mode: BrowserMode, netType: String): UaPreviewUi =
        when (val result = ports.spec.uaPreview(profileId, mode, netType)) {
            is UaPreviewResult.Ok -> UaPreviewUi.Ready(result.ua, result.versionKey)
            is UaPreviewResult.Unavailable -> UaPreviewUi.Failed(result.code, result.message)
        }

    private data class UaKey(
        val dataVersion: String?,
        val profileId: String,
        val mode: BrowserMode,
        val netType: String,
    )

    companion object {
        /** 手动输入的码制占位：不是 ML Kit 的真实码制，落库前由 t9 统一处理。 */
        const val MANUAL_FORMAT: String = "TEXT"

        /** 首页/结果页拉多少条历史。 */
        const val RECENT_LIMIT: Int = 50

        /** 乐观插入的临时记录 id（负数，与 Room 自增 id 不冲突）。 */
        const val LOCAL_RECORD_ID: Long = -1L

        /** 生产入口：把 Android 端口注入 ViewModel（ScopeRoot 用）。 */
        fun factory(ports: ScopePorts): ViewModelProvider.Factory = object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T {
                require(modelClass.isAssignableFrom(ScopeViewModel::class.java)) {
                    "ScopeViewModel.Factory 不支持的 ViewModel：${modelClass.name}"
                }
                return ScopeViewModel(ports) as T
            }
        }
    }
}