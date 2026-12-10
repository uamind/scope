package com.scope.scanner.ui.screens

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import com.scope.scanner.scan.ScanCoordinator
import com.scope.scanner.scan.ui.CameraScanScreen
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState

/**
 * 02 扫一扫（计划书 §7.2 页面 02）——真实相机链路（t12）。
 *
 * 屏幕本身只剩三件事：建一个 [ScanCoordinator]（页面级生命周期）、把导航与结果接线、
 * 把「提示音」开关传下去。取景框 / 扫描线 / 权限三态 / 手电筒 / 点按对焦 / 无相机降级
 * 全部在 [CameraScanScreen] 里：**1:1 的取景框就是真实的解码 ROI**（[com.scope.scanner.scan.ScanConfig.roiRatio]）。
 *
 * - 权限被拒或设备没有相机时，页面里仍有「从相册选图」入口（t13），不会出现死路；
 * - 命中后点「打开」把结果交给结果页（t17），缩略图由 CameraController.takeSnapshot() 附带；
 * - 状态机是唯一状态源，本屏把它的状态镜像回 ViewModel（供结果页/调试展示）。
 */
@Composable
fun ScanScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    val coordinator = remember { ScanCoordinator() }

    // 状态机镜像：ViewModel 不参与扫码控制，只保留一份可展示的状态。
    LaunchedEffect(coordinator) {
        coordinator.state.collect { state -> actions.onScanStateChanged(state) }
    }

    CameraScanScreen(
        coordinator = coordinator,
        onPickFromGallery = { actions.navigate(ScopeDestination.GALLERY) },
        onOpenResult = { result ->
            actions.onScanHit(result)
            actions.navigate(ScopeDestination.RESULT)
        },
        modifier = modifier,
        soundEnabled = uiState.settings.sound,
    )
}
