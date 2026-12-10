package com.scope.scanner.ui.state

import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.data.ScanRecord
import com.scope.scanner.data.SettingsState
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import com.scope.scanner.scan.ScanUiState

/**
 * 六屏共用的 UI 状态快照（不可变）。
 *
 * 数据来源（全部经 [ScopePorts] 注入，UI 不直接摸 DataStore / Room / 网络）：
 * - [settings]：DataStore 的设置热流（t9），写入走 [ScopeSettingsPort.update]；
 * - [profile]：当前机型 + 模式 + 网络 + UA 摘要（机型来自快照，UA 由 t11 的 UaComposer 合成）；
 * - [spec]：规格快照状态（加载中 / 就绪 / 失败 + 检查更新进度），机型库在 [SpecUiState.devices]；
 * - [recent]：Room scan_record 的最近若干条（t9/t17）；
 * - [lastResult]：最近一次命中（t12 相机 / t13 相册 / 手动输入）；
 * - [scanState]：ScanCoordinator（t12）状态的镜像，仅用于文案提示；
 * - [pendingDeviceId] / [pendingUa]：机型与模式页的「未保存选择 + UA 预览」。
 *
 * 所有字段都有空/加载态默认值，所以冷启动第一帧不会出现假数据。
 */
data class ScopeUiState(
    val settings: SettingsState = SettingsState.Default,
    val profile: ProfileSummary = ProfileSummary.Loading,
    val spec: SpecUiState = SpecUiState.Loading,
    val recent: List<RecentRecord> = emptyList(),
    val lastResult: ScanResult? = null,
    val scanState: ScanUiState = ScanUiState.Idle,
    val deviceQuery: String = "",
    val pendingDeviceId: String? = null,
    val pendingUa: UaPreviewUi = UaPreviewUi.Idle,
    /**
     * 与 [profile] 的 UA 同源的一组指纹（t16 WebView 注入用）。
     *
     * 只在 UA 重新合成时一起算（同一次设置变化不重复派生）；机型数据不可用时为 null。
     */
    val webFingerprint: Fingerprint? = null,
    /** 「测试连接」的三态结果（设置页代理组）。 */
    val proxyTest: ProxyTestUi = ProxyTestUi.Idle,
    /** 最近一次「应用到 WebView」的结论（t27 WebViewProxy）；null = 还没应用过。 */
    val proxyStatus: ProxyStatus? = null,
) {
    /** 机型库（来自 [spec]）。 */
    val devices: List<DeviceOption> get() = spec.devices

    /** 预设页当前高亮项：未保存的临时选择优先，否则是已保存的 profileId。 */
    val selectedDeviceId: String? get() = pendingDeviceId ?: settings.profileId

    /** 按 [deviceQuery] 过滤后的机型列表（厂商 / 机型名 / 副标题都参与匹配，大小写不敏感）。 */
    val filteredDevices: List<DeviceOption>
        get() {
            val query = deviceQuery.trim()
            if (query.isEmpty()) return devices
            return devices.filter { option ->
                option.displayName.contains(query, ignoreCase = true) ||
                    option.subtitle.contains(query, ignoreCase = true) ||
                    option.manufacturer.contains(query, ignoreCase = true) ||
                    option.profileId.contains(query, ignoreCase = true)
            }
        }

    /** 首页只展示最近 3 条（计划书 §7.2 页面 01）。 */
    val recentOnHome: List<RecentRecord> get() = recent.take(HOME_RECENT_LIMIT)

    companion object {
        const val HOME_RECENT_LIMIT: Int = 3
    }
}

/**
 * 首页预设卡 / 结果页元信息要显示的机型摘要。
 *
 * [ua] 是「当前机型 × 模式 × 网络」合成出来的真实 UA（同一次设置变化只合成一次，存进状态，
 * 避免每次重组都换一串随机段）。[ProfileSummary.subtitle] 直接给「Android 15 · 460 dpi · SM8650」。
 */
data class ProfileSummary(
    val profileId: String?,
    val displayName: String,
    val osLabel: String,
    val hardwareLabel: String,
    val mode: BrowserMode,
    val netType: String,
    val ua: UaPreviewUi = UaPreviewUi.Idle,
) {
    /** 「Android 15 · 460 dpi · SM8650」；空段自动跳过。 */
    val subtitle: String
        get() = listOf(osLabel, hardwareLabel)
            .filter { it.isNotBlank() }
            .joinToString(" · ")

    companion object {
        /** 冷启动占位：数据未到前的加载态（不是假机型）。 */
        val Loading: ProfileSummary = ProfileSummary(
            profileId = null,
            displayName = "机型数据加载中",
            osLabel = "",
            hardwareLabel = "",
            mode = BrowserMode.Default,
            netType = SettingsState.DEFAULT_NET_TYPE,
            ua = UaPreviewUi.Loading,
        )
    }
}

/** UA 摘要的四态：未合成 / 合成中 / 成功 / 不可用（数据缺失时必须说清原因）。 */
sealed interface UaPreviewUi {
    data object Idle : UaPreviewUi

    data object Loading : UaPreviewUi

    data class Ready(val ua: String, val versionKey: String?) : UaPreviewUi

    data class Failed(val code: String, val message: String) : UaPreviewUi
}

/** 机型库单选行（计划书 §7.2 页面 05）。 */
data class DeviceOption(
    val profileId: String,
    val manufacturer: String,
    val displayName: String,
    val subtitle: String,
)

/** 首页「最近」与结果页历史用的记录摘要（Room 行的展示投影）。 */
data class RecentRecord(
    val id: Long,
    val text: String,
    val source: ScanSource,
    val status: RecentStatus,
    val at: Long,
)

/** 记录状态三段（计划书 §7.2 页面 01 的三种 pill）。 */
enum class RecentStatus(val label: String) {
    OPENED("已打开"),
    RECOGNIZED("已识别"),
    NOT_OPENED("未打开"),
}

/** Room 记录 → 首页摘要。 */
internal fun ScanRecord.toRecentRecord(): RecentRecord = RecentRecord(
    id = id,
    text = displayText,
    source = source,
    status = if (opened) RecentStatus.OPENED else RecentStatus.RECOGNIZED,
    at = createdAt,
)

/** 规格快照的加载状态。 */
enum class SpecLoadState {
    LOADING,
    READY,
    FAILED,
}

/**
 * 规格快照 UI 状态。
 *
 * [sourceLabel] 会把「未签名远端数据」显式标出来（spec-repository.md §7：不得静默当可信）。
 */
data class SpecUiState(
    val state: SpecLoadState = SpecLoadState.LOADING,
    val dataVersion: String? = null,
    val modelCount: Int = 0,
    val source: SpecSource = SpecSource.NONE,
    val signed: Boolean = false,
    val errorCode: String? = null,
    val errorMessage: String? = null,
    val devices: List<DeviceOption> = emptyList(),
    val update: SpecUpdateUi = SpecUpdateUi.Idle,
    /** 数据源配置状态（R1）：URL 是否注入、信任公钥是否可用。 */
    val configuration: SpecConfiguration = SpecConfiguration(),
) {
    val isLoading: Boolean get() = state == SpecLoadState.LOADING

    val isReady: Boolean get() = state == SpecLoadState.READY

    val isFailed: Boolean get() = state == SpecLoadState.FAILED

    /** 当前构建是否配置了规格仓库地址（BuildConfig.SPEC_BASE_URL）。 */
    val configured: Boolean get() = configuration.dataSourceConfigured

    /** 「检查更新」是否可点：URL 已配置，且 release 至少内置一把公钥。 */
    val canCheckForUpdate: Boolean get() = configuration.updateUsable

    /** 不可用原因（UI 直接展示，不弹「未知失败」）。 */
    val checkDisabledReason: String?
        get() = when {
            !configuration.dataSourceConfigured ->
                "数据源未配置：当前构建未注入规格仓库地址（SPEC_BASE_URL）"
            configuration.signatureRequired && configuration.trustKeyIds.isEmpty() ->
                "未内置信任公钥：release 构建无法验证远端数据"
            else -> null
        }

    /** 信任公钥摘要：key_id 列表 + 失败条数。 */
    val trustKeysLabel: String
        get() = when {
            configuration.trustKeyIds.isNotEmpty() && configuration.trustFailures.isEmpty() ->
                configuration.trustKeyIds.joinToString(", ") + "（" + configuration.trustKeyIds.size + " 个）"
            configuration.trustKeyIds.isNotEmpty() ->
                configuration.trustKeyIds.joinToString(", ") + "；失败 " + configuration.trustFailures.size + " 个"
            configuration.trustFailures.isNotEmpty() -> "解析失败：" + configuration.trustFailures.joinToString("；")
            else -> "未内置"
        }

    /** 数据来源文案：种子 / 远端（已验签）/ 远端（未签名）。 */
    val sourceLabel: String
        get() = when (source) {
            SpecSource.NONE -> "—"
            SpecSource.SEED -> "随包种子"
            SpecSource.REMOTE -> if (signed) "远端 · 已验签" else "远端 · 未签名"
        }

    companion object {
        val Loading: SpecUiState = SpecUiState()
    }
}

/**
 * 设置页「测试连接」的三态（检测中 / 成功 / 失败+原因）。
 *
 * 数据直接来自 t26 的 ProxyTestResult：成功带耗时与脱敏说明，失败带稳定码（proxy.*）。
 */
sealed interface ProxyTestUi {
    data object Idle : ProxyTestUi

    data object Testing : ProxyTestUi

    data class Success(val elapsedMs: Long, val message: String) : ProxyTestUi

    data class Failure(val code: String, val message: String) : ProxyTestUi
}

/** 设置页「检查更新」的进度与结果。 */
sealed interface SpecUpdateUi {
    data object Idle : SpecUpdateUi

    data object Checking : SpecUpdateUi

    data class UpToDate(val dataVersion: String?) : SpecUpdateUi

    data class Updated(val dataVersion: String, val modelCount: Int) : SpecUpdateUi

    data class Failed(val code: String, val message: String) : SpecUpdateUi
}
