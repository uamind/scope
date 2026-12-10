package com.scope.scanner.ui.screens

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.scope.scanner.scan.gallery.GalleryScanController
import com.scope.scanner.scan.ui.GalleryScanScreen
import com.scope.scanner.ui.nav.ScopeDestination
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState

/**
 * 03 相册导入（计划书 §7.2 页面 03）——真实相册链路（t13）。
 *
 * - 选图走 Photo Picker / ACTION_OPEN_DOCUMENT（免存储权限），多选上限 9；
 * - 逐张串行解码：ML Kit 主解码 → 未解出才回落 ZXing，单张失败不影响其余；
 * - 网格与逐行结果、进度、失败原因都在 [GalleryScanScreen] 里；
 * - 命中点「打开」直接走结果页（t17），「用相机扫」回扫一扫。
 *
 * 控制器绑定 ContentResolver 与 ML Kit client，页面离开必须 [GalleryScanController.close]（DisposableEffect）。
 */
@Composable
fun GalleryScreen(
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val controller = remember(context) { GalleryScanController.forContext(context) }
    DisposableEffect(controller) {
        onDispose { controller.close() }
    }

    GalleryScanScreen(
        controller = controller,
        onOpenResult = { result ->
            actions.onScanHit(result)
            actions.navigate(ScopeDestination.RESULT)
        },
        onUseCamera = { actions.navigate(ScopeDestination.SCAN) },
        modifier = modifier,
    )
}
