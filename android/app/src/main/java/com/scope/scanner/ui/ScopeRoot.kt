package com.scope.scanner.ui

import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.scope.scanner.app.ScopeGraph
import com.scope.scanner.ui.components.ScopeGlyphIcon
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.nav.ScopeNavHost
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState
import com.scope.scanner.ui.state.ScopeViewModel
import com.scope.scanner.ui.theme.ScopeTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * 应用根 Composable：主题入口 + 单 Activity 六屏导航 + 真实状态接线。
 *
 * 数据流（计划书 §7.1）：
 * - [com.scope.scanner.app.ScopeGraph] 提供 ScopePorts（DataStore / Room / SpecRepository + UaComposer）；
 * - [ScopeViewModel] 持有 ScopeUiState（StateFlow），写入走乐观更新 + 端口异步落盘；
 * - 本文件负责把设置热流、记录热流回灌给 ViewModel，并在首帧触发快照加载；
 * - 「打开即扫」开启时，冷启动落到首页后自动进扫一扫（仍可用返回键回首页，计划书 §7.5）。
 *
 * @param viewModel 可注入（测试 / 预览传自己的实例）；默认从 ScopeApp 的依赖容器构造。
 */
@Composable
fun ScopeRoot(viewModel: ScopeViewModel = rememberScopeViewModel()) {
    val uiState by viewModel.uiState.collectAsState()

    ScopeTheme(themeMode = uiState.settings.theme) {
        ScopeRootContent(uiState = uiState, viewModel = viewModel)
    }
}

/** 生产默认 ViewModel：端口来自应用级依赖容器。 */
@Composable
private fun rememberScopeViewModel(): ScopeViewModel {
    val context = LocalContext.current.applicationContext
    val graph = remember(context) { ScopeGraph.of(context) }
    return viewModel(factory = ScopeViewModel.factory(graph.ports))
}

/** 主题内层：导航宿主 + 底部导航 + 状态回灌（拆出来便于单测与预览跳过 graph）。 */
@Composable
internal fun ScopeRootContent(
    uiState: ScopeUiState,
    viewModel: ScopeViewModel,
) {
    val navController = rememberNavController()
    val scope = rememberCoroutineScope()
    val actions = remember(navController, viewModel, scope) { buildActions(viewModel, navController, scope) }
    val backStackEntry by navController.currentBackStackEntryAsState()
    val current = ScopeDestination.fromRoute(backStackEntry?.destination?.route)

    // 设置热流（DataStore）与记录热流（Room）回灌：ViewModel 因此不需要 CoroutineScope。
    LaunchedEffect(viewModel) {
        viewModel.settingsUpdates.collect(viewModel::applySettings)
    }
    LaunchedEffect(viewModel) {
        viewModel.recentUpdates.collect(viewModel::applyRecent)
    }
    // 首帧加载规格快照（首装顺带把 assets/spec-seed 装成种子快照）。
    LaunchedEffect(viewModel) {
        viewModel.refreshSpec()
    }
    // 代理设置变化（含冷启动）时应用到 WebView；关闭代理即清空覆盖、回到直连。
    LaunchedEffect(uiState.settings.proxy) {
        viewModel.applyProxy(uiState.settings.proxy)
    }

    // 「打开即扫」：冷启动后自动进扫一扫，每个进程只触发一次（返回键仍可回首页）。
    var autoScanHandled by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(uiState.settings.autoScan, current) {
        if (!autoScanHandled && uiState.settings.autoScan && current == ScopeDestination.HOME) {
            autoScanHandled = true
            navController.navigateTopLevel(ScopeDestination.SCAN)
        }
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            if (current != null && current.inBottomBar) {
                ScopeBottomBar(
                    current = current,
                    onSelect = actions.navigate,
                )
            }
        },
    ) { innerPadding ->
        ScopeNavHost(
            navController = navController,
            uiState = uiState,
            actions = actions,
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
        )
    }
}

/** 底部导航（计划书 §7.1 / 设计稿 tabbar）：五个一级页，图标是 Canvas 字形。 */
@Composable
private fun ScopeBottomBar(
    current: ScopeDestination,
    onSelect: (ScopeDestination) -> Unit,
) {
    NavigationBar(containerColor = MaterialTheme.colorScheme.surface) {
        ScopeDestination.BottomBar.forEach { destination ->
            NavigationBarItem(
                modifier = Modifier.testTag(destination.tabTag),
                selected = destination == current,
                onClick = { onSelect(destination) },
                icon = {
                    ScopeGlyphIcon(
                        glyph = destination.glyph,
                        modifier = Modifier.size(24.dp),
                    )
                },
                label = { Text(destination.label) },
            )
        }
    }
}

/**
 * 把 ViewModel + NavController 组装成屏幕能用的回调集合。
 *
 * 入栈策略只有两种：
 * - 一级页：popUpTo(起始页) + saveState/restoreState + launchSingleTop，避免底部 tab 把栈撑爆；
 * - 二级页（机型与模式）：普通 navigate，返回键 popBackStack。
 *
 * 挂起动作（加载快照 / 检查更新）在 [scope] 上启动，屏幕不需要知道协程。
 */
private fun buildActions(
    viewModel: ScopeViewModel,
    navController: NavHostController,
    scope: CoroutineScope,
): ScopeActions = ScopeActions(
    navigate = { destination ->
        if (destination.inBottomBar) {
            navController.navigateTopLevel(destination)
        } else {
            navController.navigate(destination.route)
        }
    },
    back = {
        if (!navController.popBackStack()) {
            navController.navigate(ScopeDestination.Start.route) {
                launchSingleTop = true
            }
        }
    },
    selectMode = viewModel::selectMode,
    selectTheme = viewModel::selectTheme,
    setAutoScan = viewModel::setAutoScan,
    setSound = viewModel::setSound,
    setVibrate = viewModel::setVibrate,
    setIncognito = viewModel::setIncognito,
    setKeepRaw = viewModel::setKeepRaw,
    setDeviceQuery = viewModel::setDeviceQuery,
    previewDevice = viewModel::previewDevice,
    saveDeviceSelection = viewModel::saveDeviceSelection,
    clearDevicePreview = viewModel::clearDevicePreview,
    retrySpec = { scope.launch { viewModel.refreshSpec() } },
    checkUpdate = { scope.launch { viewModel.checkForUpdate() } },
    saveProxy = viewModel::saveProxy,
    testProxy = { draft -> scope.launch { viewModel.testProxyConnection(draft) } },
    onScanStateChanged = viewModel::onScanStateChanged,
    onScanHit = viewModel::onScanHit,
    markResultOpened = viewModel::markResultOpened,
    resetResult = viewModel::resetResult,
    clearRecent = viewModel::clearRecent,
    manualInput = { raw ->
        viewModel.onManualInput(raw)
        navController.navigate(ScopeDestination.RESULT.route) {
            launchSingleTop = true
        }
    },
    clearCookies = {
        // TODO(t16): WebView CookieManager.removeAllCookies(null) + WebStorage.getInstance().deleteAllData()
    },
)

/** 一级页入栈：回到起始页之上，同时保存/恢复各自的页面状态。 */
private fun NavHostController.navigateTopLevel(destination: ScopeDestination) {
    navigate(destination.route) {
        popUpTo(graph.findStartDestination().id) { saveState = true }
        launchSingleTop = true
        restoreState = true
    }
}
