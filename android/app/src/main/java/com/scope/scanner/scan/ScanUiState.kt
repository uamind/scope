package com.scope.scanner.scan

/**
 * 扫码页的唯一状态源（计划书 §5.2 状态机）。
 *
 * ```text
 * Idle ──permission──▶ Previewing ──frame──▶ Analyzing
 *   ▲                     │                     │
 *   │                     │                     ├─ hit×2 ──▶ Found ──open──▶ Opening ──▶ Done
 *   │                     │                     └─ timeout 20s ──▶ Hints
 *   │                     └─ onPause ──▶ Idle
 *   └──────────────── Error（相机占用 / 权限拒绝 / 解码异常）
 * ```
 *
 * 状态由 [ScanCoordinator] 独占维护；UI 只渲染，CameraX 回调只投递候选结果。
 */
sealed interface ScanUiState {

    /** 没有相机流：未授权 / 无硬件 / 已暂停 / 初始化前。 */
    data object Idle : ScanUiState

    /** 相机已绑定、预览已出图，等第一帧分析。 */
    data object Previewing : ScanUiState

    /** 正在逐帧分析，还没凑够去抖帧数。 */
    data object Analyzing : ScanUiState

    /** 去抖命中，预览冻结，等用户点「打开」。 */
    data class Found(val result: ScanResult) : ScanUiState

    /** 正在把结果交给 WebView / 外跳。 */
    data object Opening : ScanUiState

    /** 结果页已接管，扫码会话结束。 */
    data object Done : ScanUiState

    /** 20 s 没扫到东西，给「移动更近 / 开灯」提示（仍继续扫）。 */
    data class Hints(val reason: HintReason) : ScanUiState

    /** 相机或解码出错，需要用户重试（相册兜底始终可用）。 */
    data class Error(val kind: ScanErrorKind) : ScanUiState

    /** 提示原因。 */
    enum class HintReason {
        /** 超时未命中。 */
        NO_CODE_IN_VIEW,

        /** 有候选但一直没凑够去抖帧（半张码 / 反光）。 */
        UNSTABLE_DETECTION,
    }

    /**
     * 错误分类，直接决定 UI 文案与是否有「重试」。
     *
     * 权限被拒与无相机硬件**不在这里**：它们是「扫码页能不能开相机」的前置条件，
     * 由 [ScanCoordinator.permission] / [ScanCoordinator.hasCamera] 两条 flow 表达，
     * 避免同一件事有两份状态互相打架。
     */
    enum class ScanErrorKind {
        /** 相机被其他应用占用（`ERROR_CAMERA_IN_USE` / `ERROR_MAX_CAMERAS_IN_USE`）。 */
        CAMERA_BUSY,

        /** 相机被系统策略关闭（`ERROR_CAMERA_DISABLED` / 勿扰模式）。 */
        CAMERA_DISABLED,

        /** 其它相机打开失败（无可用相机 / 流配置失败 / 未知）。 */
        CAMERA_FAILURE,

        /** 连续多帧解码异常。 */
        DECODE_FAILURE,
    }
}

/**
 * 点按对焦的目标点，坐标为预览控件的归一化值（0..1），与分辨率/旋转无关。
 *
 * UI 只产这个纯数据，真正的 `FocusMeteringAction` 由 CameraController 在主线程构造。
 */
data class FocusPoint(val x: Float, val y: Float) {
    init {
        require(x in 0f..1f) { "focus x 必须在 0..1: $x" }
        require(y in 0f..1f) { "focus y 必须在 0..1: $y" }
    }
}
