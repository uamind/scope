package com.scope.scanner.scan

import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * 扫码状态机（计划书 §5.2）——**全链路唯一状态源**。
 *
 * 职责边界：
 * - UI 只读 [state] / [permission] / [hasCamera] / [torchEnabled]，只调本类的方法；
 * - CameraX 回调（[ImageAnalyzer] / [CameraController]）只投递「候选结果」与「相机事件」；
 * - 本类不 import 任何 `android.*` / `androidx.camera.*`，所以整台状态机能在 JVM 单测里跑完。
 *
 * 时间来源全部走注入的 [clock]（epoch millis），单测用假时钟推进 20 s 超时，不睡线程。
 *
 * 线程：分析线程与主线程都会进来，所有状态迁移在内部同一把锁上串行。
 */
class ScanCoordinator(
    val config: ScanConfig = ScanConfig.Default,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val gate = Any()

    private val _state = MutableStateFlow<ScanUiState>(ScanUiState.Idle)

    /** 当前状态。 */
    val state: StateFlow<ScanUiState> = _state.asStateFlow()

    private val _permission = MutableStateFlow(CameraPermissionState.UNKNOWN)

    /** CAMERA 权限三态（计划书 §5.4）。 */
    val permission: StateFlow<CameraPermissionState> = _permission.asStateFlow()

    private val _hasCamera = MutableStateFlow(true)

    /** 是否有相机硬件；false 时扫码 CTA 隐藏，只留相册与手输（计划书 §5.4）。 */
    val hasCamera: StateFlow<Boolean> = _hasCamera.asStateFlow()

    private val _torchEnabled = MutableStateFlow(false)

    /** 手电筒意图；[CameraController] 订阅后落到 `CameraControl.enableTorch`。 */
    val torchEnabled: StateFlow<Boolean> = _torchEnabled.asStateFlow()

    private val _torchAvailable = MutableStateFlow(false)

    /** 当前相机是否有闪光灯（`CameraInfo.hasTorch()`）。 */
    val torchAvailable: StateFlow<Boolean> = _torchAvailable.asStateFlow()

    private val _focusRequests = MutableSharedFlow<FocusPoint>(
        replay = 0,
        extraBufferCapacity = 1,
        onBufferOverflow = BufferOverflow.DROP_OLDEST,
    )

    /** 点按对焦事件流；CameraController 在同一 scope 里 collect。 */
    val focusRequests: SharedFlow<FocusPoint> = _focusRequests.asSharedFlow()

    private var debouncer = ScanDebouncer(config.debounceFrames)
    private var lastActivityAt: Long = 0L
    private var consecutiveDecodeFailures: Int = 0
    private var frozenResult: ScanResult? = null

    /** 最近一次拿去展示的结果（重试/返回时用）；没有则为 null。 */
    val lastResult: ScanResult? get() = synchronized(gate) { frozenResult }

    // ---------------------------------------------------------------- 前置条件

    /** 权限三态落定（系统弹窗回调 / 进页面时探测）。 */
    fun onPermissionResolved(permission: CameraPermissionState) = synchronized(gate) {
        _permission.value = permission
        val current = _state.value
        if (permission.isGranted) {
            if (_hasCamera.value && (current is ScanUiState.Idle || current is ScanUiState.Error)) {
                _state.value = ScanUiState.Previewing
                lastActivityAt = clock()
            }
        } else {
            if (current is ScanUiState.Previewing || current is ScanUiState.Analyzing || current is ScanUiState.Hints) {
                _state.value = ScanUiState.Idle
            }
            resetSession()
        }
    }

    /** 硬件探测结果（`PackageManager.FEATURE_CAMERA_ANY`）。 */
    fun onCameraHardwareAvailable(available: Boolean) = synchronized(gate) {
        _hasCamera.value = available
        if (!available) {
            _state.value = ScanUiState.Idle
            resetSession()
        } else if (_permission.value.isGranted && _state.value is ScanUiState.Idle) {
            // 硬件探测通常晚于权限回调（两条异步路径），回来后自己接上，不用 UI 再触发一次。
            _state.value = ScanUiState.Previewing
            lastActivityAt = clock()
        }
    }

    // ---------------------------------------------------------------- 相机事件

    /** 相机已绑定、预览流已出图。 */
    fun onPreviewStarted() = synchronized(gate) {
        if (!canStream()) return@synchronized
        val current = _state.value
        if (current is ScanUiState.Idle || current is ScanUiState.Error) {
            _state.value = ScanUiState.Previewing
            lastActivityAt = clock()
        }
    }

    /**
     * 第一帧进入分析（与 [onPreviewStarted] 分开：预览出图和真正开始解码是两件事）。
     *
     * 注意：这里**不**刷新 `lastActivityAt`——帧按 8 fps 一直来，若每帧都算"活动"，
     * 20 s 无命中的提示永远不会触发。超时基准只由进入页面 / 命中 / 提示抬手这三处推进。
     */
    fun onAnalysisStarted() = synchronized(gate) {
        if (!canStream()) return@synchronized
        val current = _state.value
        if (current is ScanUiState.Previewing || current is ScanUiState.Hints) {
            _state.value = ScanUiState.Analyzing
        }
    }

    /** 相机侧上报的打开失败（占用 / 被禁用 / 其它）。 */
    fun onCameraError(kind: ScanUiState.ScanErrorKind) = synchronized(gate) {
        _state.value = ScanUiState.Error(kind)
        _torchEnabled.value = false
        _torchAvailable.value = false
        resetSession()
    }

    /** `CameraInfo.hasFlashUnit()` 的探测结果。 */
    fun onTorchAvailable(available: Boolean) = synchronized(gate) {
        _torchAvailable.value = available
        if (!available) _torchEnabled.value = false
    }

    // ---------------------------------------------------------------- 解码候选

    /**
     * 投递一帧的解码候选（已按 ROI 过滤、已取面积最大）。
     *
     * 去抖：同内容连续 [ScanConfig.debounceFrames] 帧才进 [ScanUiState.Found]。
     *
     * @param elapsedMs 从进分析到出结果的耗时，直接进 [ScanResult.elapsedMs]。
     */
    fun onCandidate(barcode: DecodedBarcode, elapsedMs: Long) = synchronized(gate) {
        if (!canStream()) return@synchronized
        if (barcode.raw.isBlank()) return@synchronized
        when (_state.value) {
            // 只有「还在扫」的状态能消费候选帧；Found/Opening/Done 一律丢弃（画面已冻结）。
            // 注意这里必须提前返回：否则去抖计数器会继续在后台累加，冻结期间凑够两帧就会把结果换掉。
            is ScanUiState.Previewing, is ScanUiState.Analyzing, is ScanUiState.Hints -> Unit
            else -> return@synchronized
        }
        consecutiveDecodeFailures = 0
        if (_state.value !is ScanUiState.Analyzing) _state.value = ScanUiState.Analyzing

        if (debouncer.offer(ScanDebouncer.keyOf(barcode))) {
            val result = barcode.toScanResult(
                source = ScanSource.CAMERA,
                elapsedMs = elapsedMs.coerceAtLeast(0L),
            )
            frozenResult = result
            _state.value = ScanUiState.Found(result)
            lastActivityAt = clock()
            debouncer.reset()
        }
    }

    /**
     * 解码抛异常（ML Kit 的 `process` 极少抛，通常返回空列表）。
     *
     * 单帧异常不打断扫码：连续 [ScanConfig.decodeFailureThreshold] 帧异常才升级为
     * [ScanUiState.ScanErrorKind.DECODE_FAILURE]。
     */
    fun onDecodeFailure() = synchronized(gate) {
        if (!canStream()) return@synchronized
        consecutiveDecodeFailures += 1
        if (consecutiveDecodeFailures >= config.decodeFailureThreshold) {
            _state.value = ScanUiState.Error(ScanUiState.ScanErrorKind.DECODE_FAILURE)
            resetSession()
        }
    }

    // ---------------------------------------------------------------- 交互

    /**
     * 心跳：UI 每 ~1 s 调一次，用来判 20 s 无命中的 Hint（计划书 §5.2）。
     *
     * 不在这里起 timer：状态机保持纯函数式，时间由调用方推进，单测才好写。
     */
    fun onTick(nowMs: Long = clock()) = synchronized(gate) {
        val current = _state.value
        if (current !is ScanUiState.Previewing && current !is ScanUiState.Analyzing) return@synchronized
        if (lastActivityAt == 0L) {
            lastActivityAt = nowMs
            return@synchronized
        }
        if (nowMs - lastActivityAt < config.hintTimeoutMs) return@synchronized
        val reason = if (debouncer.consecutiveHits > 0) {
            ScanUiState.HintReason.UNSTABLE_DETECTION
        } else {
            ScanUiState.HintReason.NO_CODE_IN_VIEW
        }
        _state.value = ScanUiState.Hints(reason)
        lastActivityAt = nowMs
    }

    /** 闪光灯开关（用户点按）。没有闪光灯时返回 false 且不改状态。 */
    fun setTorch(enabled: Boolean): Boolean = synchronized(gate) {
        if (!_torchAvailable.value) return@synchronized false
        _torchEnabled.value = enabled
        true
    }

    /** 翻转闪光灯，返回当前是否开启。 */
    fun toggleTorch(): Boolean = synchronized(gate) {
        if (!_torchAvailable.value) return@synchronized false
        val next = !_torchEnabled.value
        _torchEnabled.value = next
        next
    }

    /** 点按对焦；坐标是预览控件的归一化值，内部夹到 0..1。 */
    fun requestFocus(x: Float, y: Float): Boolean = synchronized(gate) {
        if (!canStream()) return@synchronized false
        _focusRequests.tryEmit(
            FocusPoint(
                x = x.coerceIn(0f, 1f),
                y = y.coerceIn(0f, 1f),
            ),
        )
        true
    }

    /** 用户点「打开」：冻结的预览会一直停在这一帧，直到 [onOpenFinished] 或 [onOpenCancelled]。 */
    fun onOpenRequested() = synchronized(gate) {
        if (_state.value is ScanUiState.Found) _state.value = ScanUiState.Opening
    }

    /** 结果已交给 WebView / 外跳，扫码会话结束。 */
    fun onOpenFinished() = synchronized(gate) {
        if (_state.value is ScanUiState.Opening) _state.value = ScanUiState.Done
    }

    /** 打开被取消或失败，退回 [ScanUiState.Found] 让用户重新决定。 */
    fun onOpenCancelled() = synchronized(gate) {
        if (_state.value is ScanUiState.Opening) {
            val result = frozenResult
            _state.value = if (result != null) ScanUiState.Found(result) else ScanUiState.Previewing
        }
    }

    /** 错误态点「重试」。 */
    fun onRetry() = synchronized(gate) {
        if (_state.value !is ScanUiState.Error) return@synchronized
        _state.value = if (canStream()) ScanUiState.Previewing else ScanUiState.Idle
        resetSession()
        if (_state.value is ScanUiState.Previewing) lastActivityAt = clock()
    }

    /** 页面 onPause：相机流会被 CameraX 解绑，状态回 Idle；结果页相关状态保留。 */
    fun onPause() = synchronized(gate) {
        when (_state.value) {
            is ScanUiState.Previewing, is ScanUiState.Analyzing, is ScanUiState.Hints -> {
                _state.value = ScanUiState.Idle
                resetSession()
            }
            else -> Unit
        }
        _torchEnabled.value = false
        _torchAvailable.value = false
    }

    /** 页面 onResume：授权且硬件在位就直接回到预览中（计划书 §3.3「进扫码页即开相机」）。 */
    fun onResume() = synchronized(gate) {
        if (_state.value is ScanUiState.Idle && canStream()) {
            _state.value = ScanUiState.Previewing
            lastActivityAt = clock()
        }
    }

    /** 回到扫码页 / 再扫一个：清空去抖、耗时与冻结结果。 */
    fun reset() = synchronized(gate) {
        frozenResult = null
        _state.value = if (canStream()) ScanUiState.Previewing else ScanUiState.Idle
        _torchEnabled.value = false
        resetSession()
        if (_state.value is ScanUiState.Previewing) lastActivityAt = clock()
    }

    // ---------------------------------------------------------------- 内部

    private fun canStream(): Boolean = _permission.value.isGranted && _hasCamera.value

    private fun resetSession() {
        debouncer.reset()
        consecutiveDecodeFailures = 0
        lastActivityAt = 0L
    }
}
