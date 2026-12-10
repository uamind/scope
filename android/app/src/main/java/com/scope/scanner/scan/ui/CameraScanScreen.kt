package com.scope.scanner.scan.ui

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.media.AudioManager
import android.media.ToneGenerator
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.collectAsState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.camera.view.PreviewView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import com.scope.scanner.scan.CameraController
import com.scope.scanner.scan.CameraPermission
import com.scope.scanner.scan.CameraPermissionState
import com.scope.scanner.scan.ScanConfig
import com.scope.scanner.scan.ScanCoordinator
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanUiState
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

/**
 * 扫码页（计划书 §7.2 第 2 屏的「相机」实体，t14 负责把它挂进六屏导航）。
 *
 * 页面职责只有三件事：把权限三态画出来、把 CameraX 预览铺到方形取景框里、
 * 把状态机的话翻译成提示。**不**直接调用 CameraX：预览与控制都走 [CameraController]，
 * 状态一律读 [ScanCoordinator]。
 *
 * 取景框是正方形且与解码 ROI 同比例（[ScanConfig.roiRatio]）：预览用 FILL_CENTER 铺满
 * 1:1 的框，框内 70% 的方框就是真正送进解码器的像素区域，用户把码放进外框即进 ROI。
 *
 * @param onPickFromGallery 相册入口（t13）；权限被拒时它是唯一的兜底路径。
 * @param onOpenResult 命中后点「打开」；由结果页/WebView（t16/t17）接管。
 * @param soundEnabled 命中提示音开关（默认值来自 [com.scope.scanner.data.SettingsState]）。
 */
@Composable
fun CameraScanScreen(
    coordinator: ScanCoordinator,
    onPickFromGallery: () -> Unit,
    onOpenResult: (ScanResult) -> Unit,
    modifier: Modifier = Modifier,
    soundEnabled: Boolean = true,
) {
    val context = LocalContext.current
    val activity = context.findActivity()
    val lifecycleOwner = activity as? LifecycleOwner
    val scope = rememberCoroutineScope()
    val haptics = LocalHapticFeedback.current

    val state by coordinator.state.collectAsState()
    val permission by coordinator.permission.collectAsState()
    val hasCamera by coordinator.hasCamera.collectAsState()
    val torchEnabled by coordinator.torchEnabled.collectAsState()
    val torchAvailable by coordinator.torchAvailable.collectAsState()

    var requestedBefore by rememberSaveable { mutableStateOf(false) }

    val permissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission(),
    ) {
        requestedBefore = true
        coordinator.onPermissionResolved(
            CameraPermission.stateOf(context, activity, requestedBefore = true),
        )
    }

    // 进页面：先探测硬件，再判权限；首装（UNKNOWN）直接弹系统框。
    LaunchedEffect(Unit) {
        val hardware = CameraPermission.hasCameraHardware(context)
        coordinator.onCameraHardwareAvailable(hardware)
        val current = CameraPermission.stateOf(context, activity, requestedBefore)
        coordinator.onPermissionResolved(current)
        if (hardware && current == CameraPermissionState.UNKNOWN) {
            requestedBefore = true
            permissionLauncher.launch(android.Manifest.permission.CAMERA)
        }
    }

    // 20 s 无命中的提示：状态机只提供 onTick，不自己起 timer（单测才好推进时间）。
    LaunchedEffect(Unit) {
        while (isActive) {
            delay(1_000)
            coordinator.onTick()
        }
    }

    if (lifecycleOwner != null) {
        DisposableEffect(lifecycleOwner) {
            val observer = LifecycleEventObserver { _, event ->
                when (event) {
                    Lifecycle.Event.ON_PAUSE -> coordinator.onPause()
                    Lifecycle.Event.ON_RESUME -> coordinator.onResume()
                    else -> Unit
                }
            }
            lifecycleOwner.lifecycle.addObserver(observer)
            onDispose {
                lifecycleOwner.lifecycle.removeObserver(observer)
                coordinator.onPause()
            }
        }
    }

    // 命中反馈：不用 VIBRATE 权限（隐私清单只有 CAMERA + INTERNET），
    // 震动走 View 级 haptic，声音走 ToneGenerator。
    val tonePlayer = remember { TonePlayer() }
    DisposableEffect(tonePlayer) { onDispose { tonePlayer.release() } }
    LaunchedEffect(state) {
        if (state is ScanUiState.Found) {
            haptics.performHapticFeedback(HapticFeedbackType.LongPress)
            if (soundEnabled) tonePlayer.beep()
        }
    }

    Surface(modifier = modifier.fillMaxSize(), color = Color.Black) {
        Column(modifier = Modifier.fillMaxSize()) {
            when {
                !hasCamera -> CameraUnavailablePanel(onPickFromGallery = onPickFromGallery)

                permission != CameraPermissionState.GRANTED -> PermissionPanel(
                    permission = permission,
                    onRequest = {
                        requestedBefore = true
                        permissionLauncher.launch(android.Manifest.permission.CAMERA)
                    },
                    onOpenSettings = { CameraPermission.openAppSettings(context) },
                    onPickFromGallery = onPickFromGallery,
                )

                lifecycleOwner == null || activity == null -> {
                    Text(
                        text = "扫码页需要宿主 Activity",
                        color = Color.White,
                        modifier = Modifier.padding(24.dp),
                    )
                }

                else -> {
                    val previewView = remember {
                        PreviewView(context).apply {
                            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
                            scaleType = PreviewView.ScaleType.FILL_CENTER
                        }
                    }
                    val controller = remember { CameraController(context = context, coordinator = coordinator) }
                    DisposableEffect(lifecycleOwner, previewView, controller) {
                        controller.bind(lifecycleOwner, previewView, scope)
                        onDispose { controller.unbind() }
                    }
                    // 命中 / 打开时冻结分析（画面停在命中那一帧），回来继续扫再恢复。
                    LaunchedEffect(state is ScanUiState.Found, state is ScanUiState.Opening) {
                        if (state is ScanUiState.Found || state is ScanUiState.Opening) {
                            controller.pauseAnalysis()
                        } else {
                            controller.resumeAnalysis()
                        }
                    }

                    ScanViewport(
                        previewView = previewView,
                        state = state,
                        torchAvailable = torchAvailable,
                        torchEnabled = torchEnabled,
                        onToggleTorch = { coordinator.toggleTorch() },
                        onTapFocus = { x, y -> coordinator.requestFocus(x, y) },
                    )

                    Controls(
                        state = state,
                        onPickFromGallery = onPickFromGallery,
                        onOpen = {
                            val found = state as? ScanUiState.Found ?: return@Controls
                            coordinator.onOpenRequested()
                            // 命中帧缩略图随结果一起交给结果页（取走即释放，内存里最多 1 张）
                            onOpenResult(found.result.copy(thumbnailJpeg = controller.takeSnapshot()))
                        },
                        onScanAgain = { coordinator.reset() },
                        onRetry = { coordinator.onRetry() },
                    )
                }
            }
        }
    }
}

/** 方形取景框：预览 + 70% ROI 遮罩 + 点按对焦。 */
@Composable
private fun ScanViewport(
    previewView: PreviewView,
    state: ScanUiState,
    torchAvailable: Boolean,
    torchEnabled: Boolean,
    onToggleTorch: () -> Unit,
    onTapFocus: (Float, Float) -> Unit,
) {
    val accent = MaterialTheme.colorScheme.primary
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .aspectRatio(1f)
            .background(Color.Black)
            .pointerInput(Unit) {
                detectTapGestures { offset ->
                    if (size.width > 0 && size.height > 0) {
                        onTapFocus(offset.x / size.width, offset.y / size.height)
                    }
                }
            },
    ) {
        AndroidView(factory = { previewView }, modifier = Modifier.fillMaxSize())

        Canvas(modifier = Modifier.fillMaxSize()) {
            val side = size.minDimension * ScanConfig.Default.roiRatio.toFloat()
            val left = (size.width - side) / 2f
            val top = (size.height - side) / 2f
            val dim = Color.Black.copy(alpha = 0.42f)

            // 框外压暗，框内保持原样
            drawRect(dim, topLeft = Offset.Zero, size = Size(size.width, top))
            drawRect(dim, topLeft = Offset(0f, top + side), size = Size(size.width, size.height - top - side))
            drawRect(dim, topLeft = Offset(0f, top), size = Size(left, side))
            drawRect(dim, topLeft = Offset(left + side, top), size = Size(size.width - left - side, side))

            drawRect(
                color = accent,
                topLeft = Offset(left, top),
                size = Size(side, side),
                style = Stroke(width = 3.dp.toPx()),
            )
        }

        if (torchAvailable) {
            TextButton(
                onClick = onToggleTorch,
                modifier = Modifier.align(Alignment.TopEnd).padding(12.dp),
            ) {
                Text(
                    text = if (torchEnabled) "关灯" else "开灯",
                    color = Color.White,
                )
            }
        }

        val hint = when (state) {
            is ScanUiState.Hints -> when (state.reason) {
                ScanUiState.HintReason.NO_CODE_IN_VIEW -> "没扫到码：靠近些，或开灯"
                ScanUiState.HintReason.UNSTABLE_DETECTION -> "识别不稳定：稳一下，让整张码进框"
            }

            is ScanUiState.Found -> "已识别，画面已冻结"
            is ScanUiState.Analyzing, is ScanUiState.Previewing -> "把二维码放进框内"
            else -> null
        }
        if (hint != null) {
            Text(
                text = hint,
                color = Color.White,
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(16.dp),
            )
        }
    }
}

/** 底部操作区：结果卡 / 错误卡 / 相册入口。 */
@Composable
private fun Controls(
    state: ScanUiState,
    onPickFromGallery: () -> Unit,
    onOpen: () -> Unit,
    onScanAgain: () -> Unit,
    onRetry: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        when (state) {
            is ScanUiState.Found -> ResultCard(
                state = state,
                onOpen = onOpen,
                onScanAgain = onScanAgain,
            )

            is ScanUiState.Opening -> ResultCard(
                state = null,
                onOpen = {},
                onScanAgain = {},
                busy = true,
            )

            is ScanUiState.Error -> ErrorCard(kind = state.kind, onRetry = onRetry, onPickFromGallery = onPickFromGallery)

            else -> Text(
                text = "相册里的码也能读",
                color = Color.White.copy(alpha = 0.7f),
                style = MaterialTheme.typography.bodySmall,
            )
        }

        OutlinedButton(onClick = onPickFromGallery) { Text("相册") }
    }
}

@Composable
private fun ResultCard(
    state: ScanUiState.Found?,
    onOpen: () -> Unit,
    onScanAgain: () -> Unit,
    busy: Boolean = false,
) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(text = if (busy) "正在打开…" else "识别成功", style = MaterialTheme.typography.titleMedium)
            if (state != null) {
                Text(
                    text = state.result.displayText(),
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 4,
                )
                Text(
                    text = "${state.result.format} · ${state.result.elapsedMs} ms · ${state.result.source.wire}",
                    style = MaterialTheme.typography.labelSmall,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onOpen, enabled = !busy) { Text("打开") }
                TextButton(onClick = onScanAgain, enabled = !busy) { Text("继续扫") }
            }
        }
    }
}

@Composable
private fun ErrorCard(
    kind: ScanUiState.ScanErrorKind,
    onRetry: () -> Unit,
    onPickFromGallery: () -> Unit,
) {
    val text = when (kind) {
        ScanUiState.ScanErrorKind.CAMERA_BUSY -> "相机被其他应用占用"
        ScanUiState.ScanErrorKind.CAMERA_DISABLED -> "相机被系统关闭（检查勿扰/隐私开关）"
        ScanUiState.ScanErrorKind.CAMERA_FAILURE -> "相机打开失败"
        ScanUiState.ScanErrorKind.DECODE_FAILURE -> "解码连续失败"
    }
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(text = text, style = MaterialTheme.typography.titleMedium)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onRetry) { Text("重试") }
                TextButton(onClick = onPickFromGallery) { Text("改用相册") }
            }
        }
    }
}

/** 权限三态与它的三条出口（计划书 §5.4）。 */
@Composable
private fun PermissionPanel(
    permission: CameraPermissionState,
    onRequest: () -> Unit,
    onOpenSettings: () -> Unit,
    onPickFromGallery: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = when (permission) {
                CameraPermissionState.UNKNOWN -> "需要相机权限"
                CameraPermissionState.DENIED_ONCE -> "相机权限被拒绝"
                CameraPermissionState.DENIED_PERMANENTLY -> "相机权限已关闭"
                CameraPermissionState.GRANTED -> "相机权限已开启"
            },
            style = MaterialTheme.typography.titleLarge,
            color = Color.White,
        )
        Text(
            text = when (permission) {
                CameraPermissionState.DENIED_ONCE ->
                    "只看相册也能扫码。想继续用相机，点「再试一次」。"
                CameraPermissionState.DENIED_PERMANENTLY ->
                    "系统不再弹权限框，需要到「设置 → 权限 → 相机」里打开。"
                else ->
                    "扫码需要打开相机画面：只用来识别二维码/条码，不录像、不上传。"
            },
            style = MaterialTheme.typography.bodyMedium,
            color = Color.White.copy(alpha = 0.8f),
        )
        Spacer(modifier = Modifier.height(4.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            if (permission.canRequest || permission == CameraPermissionState.DENIED_PERMANENTLY) {
                Button(onClick = onRequest) {
                    Text(if (permission == CameraPermissionState.UNKNOWN) "允许使用相机" else "再试一次")
                }
            }
            if (permission == CameraPermissionState.DENIED_PERMANENTLY) {
                OutlinedButton(onClick = onOpenSettings) { Text("去设置") }
            }
            OutlinedButton(onClick = onPickFromGallery) { Text("用相册") }
        }
    }
}

/** 无相机硬件（模拟器 / 少数机型）：扫码 CTA 隐藏，只留相册（计划书 §5.4）。 */
@Composable
private fun CameraUnavailablePanel(onPickFromGallery: () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(text = "这台设备没有可用相机", style = MaterialTheme.typography.titleLarge, color = Color.White)
        Text(
            text = "可以改用相册里的二维码图片，或回首页手动粘贴链接。",
            style = MaterialTheme.typography.bodyMedium,
            color = Color.White.copy(alpha = 0.8f),
        )
        Button(onClick = onPickFromGallery) { Text("从相册选图") }
    }
}

/** 命中提示音（约 90 ms），不需要任何权限。 */
private class TonePlayer {
    private var generator: ToneGenerator? = null

    fun beep() {
        val tone = runCatching {
            generator ?: ToneGenerator(AudioManager.STREAM_MUSIC, VOLUME_PERCENT).also { generator = it }
        }.getOrNull() ?: return
        runCatching { tone.startTone(ToneGenerator.TONE_PROP_BEEP, TONE_MS) }
    }

    fun release() {
        runCatching { generator?.release() }
        generator = null
    }

    private companion object {
        const val VOLUME_PERCENT = 70
        const val TONE_MS = 90
    }
}

/** 从 Compose 的 Context 里剥出 Activity（包了 ContextWrapper 的情况也要能剥）。 */
private fun Context.findActivity(): Activity? {
    var current: Context? = this
    while (current is ContextWrapper) {
        if (current is Activity) return current
        current = current.baseContext
    }
    return current as? Activity
}
