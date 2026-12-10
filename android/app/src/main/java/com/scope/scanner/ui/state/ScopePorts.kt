package com.scope.scanner.ui.state

import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.browser.ProxyStatus
import com.scope.scanner.data.ScanRecord
import com.scope.scanner.data.SettingsState
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyTestCode
import com.scope.scanner.proxy.ProxyTestResult
import com.scope.scanner.scan.ScanResult
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map

/**
 * UI 层依赖的端口（计划书 §7.1 单 Activity + 单向数据流）。
 *
 * 为什么加这一层：ViewModel 要「可跑 JVM 单测」且「不被 Android/DataStore/Room/网络绑死」。
 * 端口是 UI 自己的契约，Android 实现放在 app/ 包（SettingsStore / ScanRecordStore / SpecRepository），
 * 测试与 @Preview 用本文件里的内存实现。
 *
 * 线程约定：
 * - [ScopeSettingsPort.update] / [ScopeRecordsPort.*] 是**乐观写**：同步返回，实现内部异步落盘，
 *   不得抛异常（UI 已经先改了本地状态，否则会出现「界面成功、磁盘失败」的假象）；
 * - [ScopeSpecPort.load] / [checkForUpdate] 是挂起函数：实现内部切 IO，调用方（ScopeRoot 的
 *   LaunchedEffect）在主线程 await 即可。
 */
data class ScopePorts(
    val settings: ScopeSettingsPort = InMemorySettingsPort(),
    val records: ScopeRecordsPort = InMemoryRecordsPort(),
    val spec: ScopeSpecPort = EmptySpecPort(),
    val proxy: ScopeProxyPort = NoopProxyPort(),
)

// ---------------------------------------------------------------------------- 设置

/** 设置的读（热流）与写（乐观）。 */
interface ScopeSettingsPort {

    /** 首次发射即完整快照（DataStore 或内存）。 */
    val settings: Flow<SettingsState>

    /** 原子读改写；实现内部异步执行，失败只记日志，不抛给 UI。 */
    fun update(transform: (SettingsState) -> SettingsState)
}

/** 内存实现：@Preview 默认，也是 JVM 单测的替身。 */
class InMemorySettingsPort(initial: SettingsState = SettingsState.Default) : ScopeSettingsPort {

    private val state = MutableStateFlow(initial)

    override val settings: Flow<SettingsState> = state.asStateFlow()

    override fun update(transform: (SettingsState) -> SettingsState) {
        state.value = transform(state.value)
    }
}

// ---------------------------------------------------------------------------- 记录

/** 扫码记录的读（最近 N 条热流）与写（落库 / 标记已打开 / 清空）。 */
interface ScopeRecordsPort {

    fun observeRecent(limit: Int): Flow<List<ScanRecord>>

    /**
     * 落一条记录（无痕 / 保留原文策略由实现按参数处理）。
     *
     * 乐观写：不返回 id，UI 靠 [observeRecent] 回流拿到真实记录。
     */
    fun record(
        result: ScanResult,
        profileId: String,
        mode: BrowserMode,
        incognito: Boolean,
        keepRaw: Boolean,
    )

    fun markOpened(recordId: Long)

    fun clear()
}

/** 内存实现：单测与 @Preview 用；[record] 立即进流。 */
class InMemoryRecordsPort : ScopeRecordsPort {

    private val state = MutableStateFlow<List<ScanRecord>>(emptyList())
    private var nextId: Long = 1L

    override fun observeRecent(limit: Int): Flow<List<ScanRecord>> =
        state.asStateFlow().map { rows -> rows.take(limit.coerceAtLeast(1)) }

    override fun record(
        result: ScanResult,
        profileId: String,
        mode: BrowserMode,
        incognito: Boolean,
        keepRaw: Boolean,
    ) {
        if (incognito) return
        val id = nextId++
        val row = ScanRecord(
            id = id,
            createdAt = result.scannedAt,
            raw = result.raw,
            url = result.url,
            format = result.format,
            source = result.source,
            profileId = profileId,
            mode = mode,
            opened = false,
            elapsedMs = result.elapsedMs.takeIf { it >= 0L },
        )
        state.value = listOf(row) + state.value
    }

    override fun markOpened(recordId: Long) {
        state.value = state.value.map { row ->
            if (row.id == recordId) row.copy(opened = true) else row
        }
    }

    override fun clear() {
        state.value = emptyList()
    }
}

// ---------------------------------------------------------------------------- 规格数据 + UA

/** 规格快照来源（UI 只关心「随包种子 / 远端全量」）。 */
enum class SpecSource {
    NONE,
    SEED,
    REMOTE,
}

/**
 * 规格数据源配置状态（R1）：URL 是否注入、信任公钥加载结果。
 *
 * UI 必须能区分三种「检查更新不可用」的原因，而不是一律弹失败：
 * - [dataSourceConfigured]=false：当前构建没有注入 SPEC_BASE_URL；
 * - [signatureRequired]=true 且 [trustKeyIds] 为空：release 没有内置公钥，验签必然失败；
 * - [trustFailures] 非空：公钥资产解析失败（要显示具体 key_id / 原因）。
 */
data class SpecConfiguration(
    val dataSourceConfigured: Boolean = true,
    val baseUrl: String? = null,
    val signatureRequired: Boolean = false,
    val trustKeyIds: List<String> = emptyList(),
    val trustFailures: List<String> = emptyList(),
) {
    /** 检查更新是否可用：URL 已配置，且「需要验签时」至少有一把公钥。 */
    val updateUsable: Boolean
        get() = dataSourceConfigured && (!signatureRequired || trustKeyIds.isNotEmpty())
}

/** 一次快照加载/激活后的展示数据。 */
data class SpecSnapshotInfo(
    val dataVersion: String,
    val modelCount: Int,
    val source: SpecSource,
    /** 远端快照是否验签通过；种子包恒为 false（种子不算「未签名远端数据」）。 */
    val signed: Boolean,
    val devices: List<DeviceOption>,
)

sealed interface SpecLoadResult {
    data class Loaded(val info: SpecSnapshotInfo) : SpecLoadResult

    data class Failed(val code: String, val message: String) : SpecLoadResult
}

sealed interface SpecUpdateResult {
    data object UpToDate : SpecUpdateResult

    data class Activated(
        val info: SpecSnapshotInfo,
        val previousDataVersion: String?,
    ) : SpecUpdateResult

    data class Failed(val code: String, val message: String) : SpecUpdateResult
}

/** 机型摘要（显示用）；模式 / 网络 / UA 由 ViewModel 拼进 [ProfileSummary]。 */
data class DeviceProfile(
    val profileId: String,
    val displayName: String,
    val osLabel: String,
    val hardwareLabel: String,
)

sealed interface UaPreviewResult {
    data class Ok(val ua: String, val versionKey: String?) : UaPreviewResult

    data class Unavailable(val code: String, val message: String) : UaPreviewResult
}

/** 规格数据端口：加载快照、检查更新、按机型合成 UA 摘要。 */
interface ScopeSpecPort {

    /**
     * 当前构建的数据源配置（URL / 信任公钥）。UI 在首帧与每次检查更新前读取，用来决定是否禁用按钮。
     * 默认实现返回「已配置」，内存替身与 @Preview 不需要为此改造。
     */
    fun configuration(): SpecConfiguration = SpecConfiguration()

    /** 读当前快照（必要时先装随包种子）。失败不抛异常。 */
    suspend fun load(): SpecLoadResult

    /** 检查远端更新；成功激活后返回新快照信息。 */
    suspend fun checkForUpdate(): SpecUpdateResult

    /** 机型摘要；未加载 / 未知机型返回 null。 */
    fun deviceProfile(profileId: String?): DeviceProfile?

    /** 用当前快照合成一条 UA（含版本池选择）；数据缺失返回 Unavailable 而不是抛。 */
    fun uaPreview(profileId: String?, mode: BrowserMode, netType: String): UaPreviewResult

    /**
     * 与 [userAgent] 同源的一组指纹（screen / WebGL / dpr / connection…），供 t16 的 WebView 注入。
     *
     * 与 UA 一样按机型 + 网络从规格派生；数据缺失 / 快照未加载返回 null（WebView 退化成只伪装 UA）。
     */
    fun webFingerprint(profileId: String?, userAgent: String, netType: String): Fingerprint?
}

/** 空实现：@Preview / 未接线时用，明确返回「没有数据」，不伪造机型。 */
class EmptySpecPort : ScopeSpecPort {

    override fun configuration(): SpecConfiguration = SpecConfiguration(
        dataSourceConfigured = false,
        trustFailures = listOf("规格数据未接入"),
    )

    override suspend fun load(): SpecLoadResult = SpecLoadResult.Loaded(
        SpecSnapshotInfo(
            dataVersion = "—",
            modelCount = 0,
            source = SpecSource.NONE,
            signed = false,
            devices = emptyList(),
        ),
    )

    override suspend fun checkForUpdate(): SpecUpdateResult =
        SpecUpdateResult.Failed(SpecCodes.NO_DATA, "规格数据未接入")

    override fun deviceProfile(profileId: String?): DeviceProfile? = null

    override fun uaPreview(profileId: String?, mode: BrowserMode, netType: String): UaPreviewResult =
        UaPreviewResult.Unavailable(SpecCodes.NO_DATA, "规格数据未接入")

    override fun webFingerprint(profileId: String?, userAgent: String, netType: String): Fingerprint? = null
}

// ---------------------------------------------------------------------------- 代理

/**
 * 代理端口：把 t26 的 ProxyConfig 落到运行时（t28 设置页只通过这个端口产生副作用）。
 *
 * 持久化不在这里：代理配置随 [com.scope.scanner.data.SettingsState.proxy] 走 SettingsStore
 * （密码由 ProxyCredentialVault 保管）；本端口只做两件事：
 * - [test]：经代理请求一次探针地址（t26 ProxyTester，结果 message 已脱敏）；
 * - [apply]：把配置应用到内置 WebView（t27 WebViewProxy，返回可直接展示的 ProxyStatus）。
 */
interface ScopeProxyPort {

    suspend fun test(config: ProxyConfig): ProxyTestResult

    suspend fun apply(config: ProxyConfig): ProxyStatus
}

/** 空实现：@Preview / 未接线时用，明确告诉用户「没接」。 */
class NoopProxyPort : ScopeProxyPort {

    override suspend fun test(config: ProxyConfig): ProxyTestResult =
        ProxyTestResult(success = false, code = ProxyTestCode.DISABLED, elapsedMs = 0, message = "代理测试未接入")

    override suspend fun apply(config: ProxyConfig): ProxyStatus = ProxyStatus.Cleared
}
/** UI 侧稳定错误码（与 spec 包的码并存：NO_DATA 表示「根本没接数据」而不是更新失败）。 */
object SpecCodes {
    const val NO_DATA: String = "ui.spec_no_data"
    const val UA_UNAVAILABLE: String = "ui.ua_unavailable"

    /** 与 `spec.SpecErrorCode.NotConfigured.wire` 一致：BuildConfig.SPEC_BASE_URL 为空（R1）。 */
    const val NOT_CONFIGURED: String = "spec.not_configured"

    /** release 需要验签、但 APK 没有内置任何公钥（R1）。 */
    const val TRUST_KEYS_MISSING: String = "spec.trust_keys_missing"
}