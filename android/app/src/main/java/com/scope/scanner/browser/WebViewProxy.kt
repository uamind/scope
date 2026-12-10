package com.scope.scanner.browser

import com.scope.scanner.proxy.ProxyConfig
import com.scope.scanner.proxy.ProxyMode

/**
 * 内置 WebView 的进程级代理接线（计划书 §6.7）。
 *
 * 与 [com.scope.scanner.proxy.ProxyConfig] 的分工：那个是**领域模型**（设置页、DataStore、
 * 规格更新通道共用）；本对象只负责把它落到 androidx.webkit 的 ProxyController 上，并把结果
 * 翻译成 UI 能直接展示的 [ProxyStatus]。
 *
 * ## 作用域与门槛（写死，不允许在 UI 层重新解释）
 * - **Android 10（API 29）+ System WebView 78** 起才能给 WebView 设进程级代理。
 *   API 26–28 **没有任何办法**让内置 WebView 走进程代理，只能依赖系统代理；
 *   状态一律 [ProxyStatus.Unsupported]，绝不假装生效。
 * - ProxyController **不支持代理认证**（407）：带用户名/密码的配置返回
 *   [ProxyStatus.AuthUnsupported]，这类代理只对规格更新通道（java.net.Proxy + Authenticator）可用。
 * - 代理是**进程级**的：切换后新开的 WebView 立即走新出口，已打开的页面需要重新加载
 *   （见 [WebViewProxy.reloadHint]）。
 * - 凭据只进配置对象：状态文案与日志只用 [ProxyConfig.endpoint]（其 toString 也已打码）。
 */
sealed interface ProxyStatus {

    /** 已设置成功；[rule] 形如 http://host:port 或 socks5://host:port。 */
    data class Applied(val rule: String) : ProxyStatus

    /** 已关闭（直连）。 */
    data object Cleared : ProxyStatus

    /** 平台不支持：API < 29 或 System WebView 缺 PROXY_OVERRIDE。 */
    data class Unsupported(val apiLevel: Int, val featureMissing: Boolean) : ProxyStatus

    /** 带认证的代理：WebView 侧不支持（会 407）。 */
    data object AuthUnsupported : ProxyStatus

    /** 配置本身不合法（[ProxyConfig.validate] 的结论）。 */
    data class Invalid(val reason: String) : ProxyStatus

    /** ProxyController 调用失败（超时、内核拒绝等）。 */
    data class Failed(val message: String) : ProxyStatus

    /** UI 展示文案（中文，按计划书口径）。 */
    fun message(): String = when (this) {
        is Applied -> "WebView 代理已生效：" + rule + "（已打开的页面需重新加载）"
        Cleared -> "WebView 代理已关闭：直连"
        is Unsupported -> if (featureMissing) {
            "当前 System WebView 版本不支持代理（需要 WebView 78+）；请升级 WebView 或使用系统代理"
        } else {
            "Android " + apiLevel + " 不支持给 WebView 设置代理（需要 Android 10+）；" +
                "请改用系统代理或升级系统"
        }
        AuthUnsupported -> "WebView 不支持代理认证（会返回 407）：带账号密码的代理只对规格更新生效"
        is Invalid -> "代理配置无效：" + reason
        is Failed -> "设置代理失败：" + message
    }

    /** 是否要提示「重新加载页面」。 */
    fun requiresReload(): Boolean = this is Applied || this is Cleared
}

/**
 * ProxyController 的最小适配面（真实实现见 [ProxyControllerProxyGateway]）。
 *
 * 抽出来是为了让所有判断在 JVM 单测里可断言：假实现记录调用，真实现才碰 androidx.webkit。
 */
interface ProxyOverrideGateway {

    /** 设置为单一代理规则（全部流量走它）。阻塞到 ProxyController 回调返回。 */
    @Throws(ProxyOverrideException::class)
    fun apply(rule: String)

    /** 清除覆盖，回到直连。阻塞到 ProxyController 回调返回。 */
    @Throws(ProxyOverrideException::class)
    fun clear()
}

/** ProxyController 调用失败（超时 / 回调异常 / 平台拒绝）。 */
class ProxyOverrideException(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * 把 [ProxyConfig] 落到 WebView 上，并给出可以展示的 [ProxyStatus]。
 *
 * 判定顺序（不可换）：
 * 1. **平台门槛**：`apiLevel < 29` 或 WebView 不支持 PROXY_OVERRIDE → [ProxyStatus.Unsupported]，
 *    **不碰 gateway**（API 26–28 上不存在「生效」这回事）；
 * 2. **配置校验**：[ProxyConfig.validate] 有错 → [ProxyStatus.Invalid]（同样不碰 gateway）；
 * 3. **认证**：带用户名/密码 → [ProxyStatus.AuthUnsupported]；
 * 4. 关（config 为 null 或 mode = OFF）→ gateway.clear() → [ProxyStatus.Cleared]；
 * 5. 开 → gateway.apply(config.endpoint()) → [ProxyStatus.Applied]；
 * 6. gateway 抛错 → [ProxyStatus.Failed]。
 *
 * 线程：gateway 会阻塞在内核回调上，**必须在 IO/后台线程调用**（UI 用协程 IO 调度器包一层）。
 * 代理是进程级状态，与 [WebViewHost.open] 的
 * `applyConfig → setUserAgent → 注入 → loadUrl` 时序互不干扰：代理应在打开页面前配好。
 */
class WebViewProxy(
    private val gateway: ProxyOverrideGateway,
    private val apiLevel: Int,
    private val featureSupported: Boolean,
) {

    /** 最近一次结论（UI 状态栏直接读）。 */
    var lastStatus: ProxyStatus? = null
        private set

    /** 设置或关闭代理；返回最终结论。 */
    fun configure(config: ProxyConfig?): ProxyStatus {
        val status = decide(config)
        lastStatus = status
        return status
    }

    private fun decide(config: ProxyConfig?): ProxyStatus {
        // 1) 平台门槛：API 26–28 与老内核一律 Unsupported，绝不落库成「已生效」
        if (apiLevel < MIN_API || !featureSupported) {
            return ProxyStatus.Unsupported(apiLevel = apiLevel, featureMissing = !featureSupported)
        }
        val effective = config?.normalized()
        // 2) 配置自检（关闭模式下 validate 恒过，字段可以保留上次填的值）
        val error = effective?.validate()
        if (error != null) return ProxyStatus.Invalid(error.message)
        // 3) WebView 做不到代理认证
        if (effective != null && hasCredentials(effective)) return ProxyStatus.AuthUnsupported
        // 4) 关闭
        if (effective == null || effective.mode == ProxyMode.OFF) {
            return try {
                gateway.clear()
                ProxyStatus.Cleared
            } catch (error: ProxyOverrideException) {
                ProxyStatus.Failed(error.message ?: "清除代理失败")
            }
        }
        // 5) 开启
        val rule = effective.endpoint()
        return try {
            gateway.apply(rule)
            ProxyStatus.Applied(rule)
        } catch (error: ProxyOverrideException) {
            ProxyStatus.Failed(error.message ?: "设置代理失败")
        }
    }

    private fun hasCredentials(config: ProxyConfig): Boolean =
        !config.username.isNullOrBlank() || !config.password.isNullOrBlank()

    companion object {
        /** ProxyController 的最低 API（Android 10）。 */
        const val MIN_API: Int = 29

        /** 切换代理后给 UI 的重载提示；不需要重载时返回 null。 */
        fun reloadHint(status: ProxyStatus?): String? =
            if (status?.requiresReload() == true) {
                "代理已切换，已打开的页面需要重新加载才会使用新出口"
            } else {
                null
            }
    }
}
