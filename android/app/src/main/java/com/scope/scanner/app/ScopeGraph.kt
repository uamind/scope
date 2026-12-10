package com.scope.scanner.app

import android.content.Context
import android.util.Log
import com.scope.scanner.BuildConfig
import com.scope.scanner.data.AppDatabase
import com.scope.scanner.data.ScanRecordStore
import com.scope.scanner.browser.AndroidWebViewProxy
import com.scope.scanner.data.SettingsStore
import com.scope.scanner.proxy.ProxyTester
import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.toProxyConfig
import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.SpecRemoteSource
import com.scope.scanner.spec.SpecRepository
import com.scope.scanner.spec.SpecSignaturePolicy
import com.scope.scanner.spec.SpecTrustLoader
import com.scope.scanner.ui.state.ScopePorts
import com.scope.scanner.ui.state.SpecConfiguration
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * 应用级依赖容器（计划书 §7.1）：把 t9 的存储与 t8 的规格仓库接到 UI 端口上。
 *
 * 只有一处 new：ScopeApp 持有单例，ScopeRoot 通过 [of] 取用。
 * 构造很轻（不读盘、不解析 JSON）；重活（解包种子、解析 671 机型、网络检查更新）都在端口里、
 * 在 Dispatchers.IO 上执行，主线程只 await。
 *
 * @param specBaseUrl 规格仓库地址；默认取计划书 §4.4 的 raw.githubusercontent 布局
 *   （<org>/scope-device-specs/<channel>/manifest.json）。镜像可换 jsDelivr / Gitee raw / 自建对象存储，
 *   换成镜像时只改这一个常量（或调用 [create] 传入）。
 */
class ScopeGraph private constructor(
    /** UI 端口集合：设置 / 扫码记录 / 规格数据 + UA。 */
    val ports: ScopePorts,
    @Suppress("unused") private val ioScope: CoroutineScope,
) {

    companion object {

        /** specs/ 目录名（应用私有目录下）。 */
        private const val SPECS_DIR: String = "specs"

        /** 规格渠道（计划书 §4.4：stable / beta 双通道）。 */
        private const val SPEC_CHANNEL: String = "stable"

        @Volatile
        private var instance: ScopeGraph? = null

        /** 进程级单例；测试 / 多实例场景用 [create]。 */
        fun of(context: Context): ScopeGraph {
            val application = context.applicationContext
            return instance ?: synchronized(this) {
                instance ?: create(application).also { instance = it }
            }
        }

        /**
         * 显式构造（可注入 base URL；Robolectric 测试用临时 specs 目录时自建端口更直接）。
         *
         * [specBaseUrl] 默认取 `BuildConfig.SPEC_BASE_URL`（`-Pscope.specBaseUrl` 注入，默认空）：
         * 空值 = 未配置数据源，UI 显示「数据源未配置」并禁用检查更新（R1）。
         */
        fun create(
            context: Context,
            specBaseUrl: String = BuildConfig.SPEC_BASE_URL,
        ): ScopeGraph {
            val app = context.applicationContext
            val scope = scopeIoScope()

            val settingsStore = SettingsStore.create(app)
            // 规格更新与设置页共用同一份代理配置：设置变化时更新出口，下一次请求立即生效。
            val proxySnapshot = AtomicReference<ProxyConfig?>(null)
            scope.launch {
                settingsStore.settings.collect { state -> proxySnapshot.set(state.proxy.toProxyConfig()) }
            }
            val recordsStore = ScanRecordStore(AppDatabase.create(app).scanRecordDao())
            val trustLoad = SpecTrustLoader.load(app.assets) { message -> Log.d(LOG_TAG, message) }
            val baseUrl = specBaseUrl.trim()
            val signatureRequired = !app.isDebuggable()
            if (baseUrl.isEmpty()) {
                Log.w(LOG_TAG, "数据源未配置：BuildConfig.SPEC_BASE_URL 为空，检查更新已禁用")
            }
            if (signatureRequired && trustLoad.status.keyIds.isEmpty()) {
                Log.w(
                    LOG_TAG,
                    "未内置信任公钥（assets/spec-keys）：release 构建无法验证远端数据",
                )
            }

            val repository = SpecRepository(
                specsRoot = File(app.filesDir, SPECS_DIR),
                source = SpecRemoteSource(
                    transport = HttpUrlTransport(proxyConfig = { proxySnapshot.get() }),
                    baseUrl = baseUrl,
                    channel = SPEC_CHANNEL,
                ),
                // 生产公钥打进 assets/spec-keys/<key_id>.pem（R1 / spec-repository.md §4）；
                // 测试公钥只在 src/debug/assets，release 不内置任何测试密钥。
                trust = trustLoad.store,
                signaturePolicy = if (app.isDebuggable()) {
                    SpecSignaturePolicy.ALLOW_UNSIGNED
                } else {
                    SpecSignaturePolicy.REQUIRE
                },
                clientVersionCode = app.versionCodeOrNull(),
                logger = { message -> Log.d(LOG_TAG, message) },
            )

            return ScopeGraph(
                ports = ScopePorts(
                    settings = AndroidSettingsPort(settingsStore, scope),
                    records = AndroidRecordsPort(recordsStore, scope),
                    spec = AndroidSpecPort(
                        context = app,
                        repository = repository,
                        configuration = SpecConfiguration(
                            dataSourceConfigured = baseUrl.isNotEmpty(),
                            baseUrl = baseUrl.ifEmpty { null },
                            signatureRequired = signatureRequired,
                            trustKeyIds = trustLoad.status.keyIds,
                            trustFailures = trustLoad.status.failures.map { it.summary },
                        ),
                    ),
                    // 代理：设置页「代理」组保存后由 ScopeRoot 的应用效果调用（t28）
                    proxy = AndroidProxyPort(
                        webViewProxy = AndroidWebViewProxy.create(),
                        tester = ProxyTester(
                            transportFactory = { config -> HttpUrlTransport(proxyConfig = { config }) },
                        ),
                        probeUrl = if (baseUrl.isEmpty()) {
                            ""
                        } else {
                            baseUrl.trimEnd('/') + "/" + SPEC_CHANNEL + "/manifest.json"
                        },
                    ),
                ),
                ioScope = scope,
            )
        }

        private const val LOG_TAG: String = "ScopeGraph"

        /** 测试用：清掉单例（Robolectric 每个用例独立环境）。 */
        internal fun resetForTests() {
            instance = null
        }
    }
}
