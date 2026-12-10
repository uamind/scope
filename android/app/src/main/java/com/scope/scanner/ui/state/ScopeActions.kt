package com.scope.scanner.ui.state

import com.scope.scanner.data.ThemeMode
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanUiState
import com.scope.scanner.ui.nav.ScopeDestination

/**
 * 六屏共用的回调集合。
 *
 * 屏幕只依赖这个类（以及 [ScopeUiState]），不直接持有 ViewModel / NavController / 端口：
 * - 屏幕可以脱离导航做独立预览与测试；
 * - 导航、端口调用与协程都集中在 ScopeRoot（buildActions），换实现不影响屏幕；
 * - 每个回调都有空实现，测试里只覆盖关心的那几个。
 */
class ScopeActions(
    /** 切到某个路由；底部 tab 与二级页的入栈策略不同，由 ScopeRoot 决定。 */
    val navigate: (ScopeDestination) -> Unit = {},
    /** 返回上一页；栈底时回首页。 */
    val back: () -> Unit = {},
    val selectMode: (BrowserMode) -> Unit = {},
    val selectTheme: (ThemeMode) -> Unit = {},
    val setAutoScan: (Boolean) -> Unit = {},
    val setSound: (Boolean) -> Unit = {},
    val setVibrate: (Boolean) -> Unit = {},
    val setIncognito: (Boolean) -> Unit = {},
    val setKeepRaw: (Boolean) -> Unit = {},
    val setDeviceQuery: (String) -> Unit = {},
    /** 预设页临时选中机型（只更新 UA 预览，不保存）。 */
    val previewDevice: (String) -> Unit = {},
    /** 预设页「保存」：把临时选择写进设置。 */
    val saveDeviceSelection: () -> Unit = {},
    /** 预设页离开时放弃临时选择。 */
    val clearDevicePreview: () -> Unit = {},
    /** 保存代理配置（校验不通过时不落盘）。 */
    val saveProxy: (ProxyDraft) -> Unit = {},
    /** 「测试连接」：探测 host:port，结果进 ScopeUiState.proxyTest。 */
    val testProxy: (ProxyDraft) -> Unit = {},
    /** 规格快照加载失败后的重试。 */
    val retrySpec: () -> Unit = {},
    /** 设置页「检查更新」。 */
    val checkUpdate: () -> Unit = {},
    /** 扫码状态机镜像（t12 的 ScanCoordinator → ViewModel，只做展示）。 */
    val onScanStateChanged: (ScanUiState) -> Unit = {},
    /** 解码命中（t12 相机 / t13 相册调用）；骨架期也用于手动输入。 */
    val onScanHit: (ScanResult) -> Unit = {},
    /** 结果页点「打开」后的状态标记（t16/t17 真正打开 WebView）。 */
    val markResultOpened: () -> Unit = {},
    /** 清掉当前结果，回到「没有结果」的空态。 */
    val resetResult: () -> Unit = {},
    val clearRecent: () -> Unit = {},
    /** 手动输入：骨架期只把原文交给结果页，不改写协议（URL 分流是 t16 的 UrlPolicy）。 */
    val manualInput: (String) -> Unit = {},
    /** 清除 Cookie 与缓存（t16 WebView 的 CookieManager）。 */
    val clearCookies: () -> Unit = {},
)
