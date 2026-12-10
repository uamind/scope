package com.scope.scanner.app

import android.content.Context
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.util.Log
import androidx.core.content.pm.PackageInfoCompat
import com.scope.scanner.browser.Fingerprint
import com.scope.scanner.data.ScanRecord
import com.scope.scanner.data.ScanRecordStore
import com.scope.scanner.data.SettingsState
import com.scope.scanner.data.SettingsStore
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.profile.UaBuildException
import com.scope.scanner.profile.UaCatalog
import com.scope.scanner.profile.UaCodes
import com.scope.scanner.profile.UaComposer
import com.scope.scanner.profile.compareVersions
import com.scope.scanner.profile.versionKey
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.spec.FileSpecSnapshot
import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.SpecErrorCode
import com.scope.scanner.spec.SpecRepository
import com.scope.scanner.spec.SpecSnapshot
import com.scope.scanner.spec.SpecUpdateOutcome
import com.scope.scanner.ui.state.DeviceOption
import com.scope.scanner.ui.state.DeviceProfile
import com.scope.scanner.ui.state.ScopeRecordsPort
import com.scope.scanner.ui.state.ScopeSettingsPort
import com.scope.scanner.ui.state.ScopeSpecPort
import com.scope.scanner.ui.state.SpecCodes
import com.scope.scanner.ui.state.SpecConfiguration
import com.scope.scanner.ui.state.SpecLoadResult
import com.scope.scanner.ui.state.SpecSnapshotInfo
import com.scope.scanner.ui.state.SpecSource
import com.scope.scanner.ui.state.SpecUpdateResult
import com.scope.scanner.ui.state.UaPreviewResult
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException

private const val TAG = "ScopePorts"

// ---------------------------------------------------------------------------- 设置

/** SettingsStore 到 ScopeSettingsPort：读走热流，写走协程异步落盘。 */
internal class AndroidSettingsPort(
    private val store: SettingsStore,
    private val scope: CoroutineScope,
) : ScopeSettingsPort {

    override val settings: Flow<SettingsState> = store.settings

    override fun update(transform: (SettingsState) -> SettingsState) {
        scope.launch {
            runCatching { store.update(transform) }
                .onFailure { Log.w(TAG, "写设置失败（界面已乐观更新）", it) }
        }
    }
}

// ---------------------------------------------------------------------------- 扫码记录

/** ScanRecordStore 到 ScopeRecordsPort：Room 的挂起调用放进应用级协程。 */
internal class AndroidRecordsPort(
    private val store: ScanRecordStore,
    private val scope: CoroutineScope,
) : ScopeRecordsPort {

    override fun observeRecent(limit: Int): Flow<List<ScanRecord>> = store.observeRecent(limit)

    override fun record(
        result: ScanResult,
        profileId: String,
        mode: BrowserMode,
        incognito: Boolean,
        keepRaw: Boolean,
    ) {
        scope.launch {
            runCatching { store.record(result, profileId, mode, incognito, keepRaw) }
                .onFailure { Log.w(TAG, "落扫码记录失败", it) }
        }
    }

    override fun markOpened(recordId: Long) {
        scope.launch {
            runCatching { store.markOpened(recordId) }
                .onFailure { Log.w(TAG, "标记已打开失败", it) }
        }
    }

    override fun clear() {
        scope.launch {
            runCatching { store.clear() }
                .onFailure { Log.w(TAG, "清空记录失败", it) }
        }
    }
}

// ---------------------------------------------------------------------------- 规格数据 + UA

/**
 * SpecRepository + UaCatalog 到 ScopeSpecPort。
 *
 * 关键行为：
 * - load() 先把 assets/spec-seed 解到 filesDir/spec-seed，再调 installSeed（已有快照时是 no-op）；
 * - UaCatalog 解析 671 机型是重活，按 data_version 缓存，只在换快照时重建；
 * - uaPreview() 在主线程就能跑：JSON 已解析，合成一次 UA 是纯字符串拼接；
 * - 版本池选择只做「按机型 OS 版本过滤 + 逐个试」的输入挑选，合成语义全部留给 UaComposer。
 */
class AndroidSpecPort(
    private val context: Context,
    private val repository: SpecRepository,
    private val composer: UaComposer = UaComposer(),
    /** 数据源配置（R1）：URL 是否注入、信任公钥加载结果，用于 UI 禁用/提示。 */
    private val configuration: SpecConfiguration = SpecConfiguration(),
) : ScopeSpecPort {

    private val lock = Any()

    private var cache: CatalogCache? = null

    override fun configuration(): SpecConfiguration = configuration

    override suspend fun load(): SpecLoadResult = withContext(Dispatchers.IO) {
        try {
            ensureSeedInstalled()
        } catch (error: IOException) {
            return@withContext SpecLoadResult.Failed(
                SpecErrorCode.StorageInvalid.wire,
                "解包随包种子失败：" + (error.message ?: error.javaClass.simpleName),
            )
        } catch (error: SeedInstallFailure) {
            return@withContext SpecLoadResult.Failed(error.code, error.message ?: "安装随包种子失败")
        }
        val snapshot = repository.currentSnapshot()
            ?: return@withContext SpecLoadResult.Failed(SpecCodes.NO_DATA, "当前没有可用的规格快照")
        try {
            SpecLoadResult.Loaded(infoFor(snapshot))
        } catch (error: RuntimeException) {
            SpecLoadResult.Failed(
                SpecErrorCode.StorageInvalid.wire,
                "读取规格快照失败：" + (error.message ?: error.javaClass.simpleName),
            )
        }
    }

    override suspend fun checkForUpdate(): SpecUpdateResult = withContext(Dispatchers.IO) {
        when (val outcome = repository.checkForUpdate()) {
            is SpecUpdateOutcome.UpToDate -> SpecUpdateResult.UpToDate
            is SpecUpdateOutcome.Activated -> try {
                SpecUpdateResult.Activated(infoFor(outcome.snapshot), outcome.previousDataVersion)
            } catch (error: RuntimeException) {
                SpecUpdateResult.Failed(
                    SpecErrorCode.StorageInvalid.wire,
                    "新快照不可读：" + (error.message ?: error.javaClass.simpleName),
                )
            }
            is SpecUpdateOutcome.Failed -> SpecUpdateResult.Failed(outcome.error.wire, outcome.error.message)
        }
    }

    override fun deviceProfile(profileId: String?): DeviceProfile? {
        val model = findModel(profileId) ?: return null
        val described = model.describe()
        return DeviceProfile(
            profileId = profileId ?: return null,
            displayName = described.displayName,
            osLabel = described.osLabel,
            hardwareLabel = described.hardware,
        )
    }

    override fun uaPreview(profileId: String?, mode: BrowserMode, netType: String): UaPreviewResult {
        val current = synchronized(lock) { cache }
            ?: return UaPreviewResult.Unavailable(SpecCodes.NO_DATA, "规格快照尚未加载")
        val model = current.modelsById[profileId]
            ?: return UaPreviewResult.Unavailable(
                SpecCodes.NO_DATA,
                "机型 " + profileId + " 不在当前快照里",
            )
        val shellId = UaCatalog.shellIdFor(mode)
        val shell = try {
            current.catalog.shell(shellId)
        } catch (error: UaBuildException) {
            return UaPreviewResult.Unavailable(UaCodes.UNKNOWN_SHELL, "快照里没有壳 " + shellId)
        }

        var lastError: UaBuildException? = null
        for (key in versionCandidates(current.catalog, mode.wire, model)) {
            try {
                val ua = composer.buildUa(
                    model = model,
                    variantIndex = 0,
                    shell = shell,
                    versionEntry = current.catalog.versionEntry(mode.wire, key),
                    netType = netType,
                )
                return UaPreviewResult.Ok(ua, key)
            } catch (error: UaBuildException) {
                lastError = error
            }
        }
        // 版本池为空（browser / webview 常见）：再试一次不带版本条目。
        try {
            val ua = composer.buildUa(
                model = model,
                variantIndex = 0,
                shell = shell,
                versionEntry = null,
                netType = netType,
            )
            return UaPreviewResult.Ok(ua, null)
        } catch (error: UaBuildException) {
            lastError = error
        }
        // 显式声明为可空：两条 catch 都可能赋值，但保持兜底分支，不让编译器把分支判成死代码
        val failure: UaBuildException? = lastError
        return if (failure == null) {
            UaPreviewResult.Unavailable(SpecCodes.UA_UNAVAILABLE, "无法合成 UA")
        } else {
            UaPreviewResult.Unavailable(failure.code, failure.detail)
        }
    }

    override fun webFingerprint(profileId: String?, userAgent: String, netType: String): Fingerprint? {
        val model = findModel(profileId) ?: return null
        return try {
            Fingerprint.fromModel(
                model = model,
                userAgent = userAgent,
                netType = netType,
                profileId = profileId.orEmpty(),
            )
        } catch (error: RuntimeException) {
            Log.w(TAG, "指纹派生失败（WebView 将只伪装 UA）", error)
            null
        }
    }

    // ------------------------------------------------------------------ 内部

    private fun findModel(profileId: String?): JsonObject? {
        if (profileId == null) return null
        val current = synchronized(lock) { cache } ?: return null
        return current.modelsById[profileId]
    }

    private fun infoFor(snapshot: FileSpecSnapshot): SpecSnapshotInfo {
        catalogFor(snapshot)
        val cached = synchronized(lock) { cache }
        return SpecSnapshotInfo(
            dataVersion = snapshot.dataVersion,
            modelCount = snapshot.androidModelCount ?: cached?.catalog?.models?.size ?: 0,
            source = if (snapshot.kind == SpecSnapshot.Kind.SEED) SpecSource.SEED else SpecSource.REMOTE,
            signed = snapshot.signatureVerified,
            devices = cached?.devices.orEmpty(),
        )
    }

    private fun catalogFor(snapshot: FileSpecSnapshot): UaCatalog = synchronized(lock) {
        val existing = cache
        if (existing != null && existing.dataVersion == snapshot.dataVersion) {
            return@synchronized existing.catalog
        }
        val catalog = UaCatalog.fromSnapshot(snapshot)
        cache = CatalogCache(
            dataVersion = snapshot.dataVersion,
            catalog = catalog,
            modelsById = catalog.models.associateBy { model -> model.text("id").orEmpty() },
            devices = buildDevices(catalog),
        )
        catalog
    }

    private fun buildDevices(catalog: UaCatalog): List<DeviceOption> = catalog.models
        .mapNotNull { model -> model.toDeviceOption() }
        .sortedWith(compareBy({ it.manufacturer.lowercase() }, { it.displayName.lowercase() }))

    /**
     * 版本池候选：先给「机型 OS 落在 [min_os, max_os] 区间」的版本，再补其余（合成失败会继续试下一个）。
     * 只是挑选输入，不复制 UA 合成语义。
     */
    private fun versionCandidates(catalog: UaCatalog, app: String, model: JsonObject): List<String> {
        val keys = catalog.versionKeys(app)
        if (keys.isEmpty()) return emptyList()
        val os = versionKey(model.osVariant(0).text("version"))
        val matching = if (os == null) {
            emptyList()
        } else {
            keys.filter { key -> catalog.versionEntry(app, key).matchesOs(os) }
        }
        return matching + keys.filterNot { it in matching }
    }

    private fun ensureSeedInstalled() {
        if (repository.currentSnapshot() != null) return
        val seedDir = File(context.filesDir, SEED_DIR)
        if (!File(seedDir, SpecRepository.SEED_MANIFEST_FILE).isFile) {
            seedDir.deleteRecursively()
            copyAssets(SEED_ASSET_DIR, seedDir)
        }
        when (val outcome = repository.installSeed(seedDir)) {
            is SpecUpdateOutcome.Failed -> throw SeedInstallFailure(
                outcome.error.wire,
                "安装随包种子失败：" + outcome.error.message,
            )
            else -> Log.i(TAG, "随包种子就绪：" + outcome)
        }
    }

    /** 递归把 assets 下的目录解到磁盘（种子只有 24 机型 + 5 壳，量很小）。 */
    private fun copyAssets(assetPath: String, target: File) {
        val children = context.assets.list(assetPath).orEmpty()
        if (children.isEmpty()) {
            target.parentFile?.mkdirs()
            context.assets.open(assetPath).use { input ->
                target.outputStream().use { output -> input.copyTo(output) }
            }
            return
        }
        if (!target.isDirectory && !target.mkdirs()) {
            throw IOException("建目录失败：" + target)
        }
        children.forEach { name -> copyAssets(assetPath + "/" + name, File(target, name)) }
    }

    private data class CatalogCache(
        val dataVersion: String,
        val catalog: UaCatalog,
        val modelsById: Map<String, JsonObject>,
        val devices: List<DeviceOption>,
    )

    private class SeedInstallFailure(val code: String, message: String) : Exception(message)

    companion object {
        const val SEED_ASSET_DIR: String = "spec-seed"
        const val SEED_DIR: String = "spec-seed"
    }
}

// ---------------------------------------------------------------------------- JSON 取值

private fun JsonObject?.text(key: String): String? =
    (this?.get(key) as? JsonString)?.value?.takeIf(String::isNotBlank)

private fun JsonObject?.obj(key: String): JsonObject? = this?.get(key) as? JsonObject

private fun JsonObject?.arr(key: String): JsonArray? = this?.get(key) as? JsonArray

private fun JsonObject?.int(key: String): Int? = (this?.get(key) as? JsonNumber)?.intOrNull

/** os.variants[i]；越界返回空对象（合成阶段会给出 ua.invalid_variant_index）。 */
private fun JsonObject.osVariant(index: Int): JsonObject =
    (obj("os")?.arr("variants")?.items?.getOrNull(index) as? JsonObject) ?: JsonObject(emptyMap())

private data class ModelDescription(
    val displayName: String,
    val osLabel: String,
    val hardware: String,
)

/** 机型展示三元组：市场名 / Android 版本 / 硬件摘要。 */
private fun JsonObject.describe(): ModelDescription {
    val identity = obj("identity")
    val marketName = identity.text("marketname")
    val modelName = identity.text("model")
    val displayName = marketName ?: modelName ?: text("id").orEmpty().substringAfterLast(':')
    val osLabel = "Android " + (osVariant(0).text("version") ?: "?")
    val dpi = obj("display")?.obj("physical")?.int("density_dpi")
    val soc = obj("soc").text("model")
    val hardware = listOfNotNull(dpi?.let { it.toString() + " dpi" }, soc).joinToString(" · ")
    return ModelDescription(displayName, osLabel, hardware)
}

private fun JsonObject.toDeviceOption(): DeviceOption? {
    val id = text("id") ?: return null
    val identity = obj("identity")
    val modelName = identity.text("model")
    val described = describe()
    val dpi = obj("display")?.obj("physical")?.int("density_dpi")
    val subtitle = listOfNotNull(modelName, described.osLabel, dpi?.let { it.toString() + " dpi" })
        .filter(String::isNotBlank)
        .joinToString(" · ")
    return DeviceOption(
        profileId = id,
        manufacturer = identity.text("manufacturer") ?: "—",
        displayName = described.displayName,
        subtitle = if (subtitle.isBlank()) id else subtitle,
    )
}

/** 版本池条目的 [min_os, max_os] 是否覆盖机型 OS 版本（缺边界视为不限）。 */
private fun JsonObject?.matchesOs(os: List<Int>): Boolean {
    if (this == null) return false
    val min = versionKey(text("min_os"))
    val max = versionKey(text("max_os"))
    if (min == null && max == null) return false
    if (min != null && compareVersions(os, min) < 0) return false
    if (max != null && compareVersions(os, max) > 0) return false
    return true
}

/** 进程级协程作用域：端口内部的乐观写都跑在 IO 上。 */
internal fun scopeIoScope(): CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

/** 应用是否 debuggable：决定规格数据的验签策略（release 必须验签）。 */
internal fun Context.isDebuggable(): Boolean =
    (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0

/** 当前 APK 的 versionCode（manifest 的 min_client 门槛用）。 */
internal fun Context.versionCodeOrNull(): Int? = try {
    val info = packageManager.getPackageInfo(packageName, 0)
    PackageInfoCompat.getLongVersionCode(info).toInt()
} catch (error: PackageManager.NameNotFoundException) {
    null
}
