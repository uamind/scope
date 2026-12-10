package com.scope.scanner.scan

/**
 * CAMERA 权限的三态（计划书 §5.4「权限与降级」）。
 *
 * [UNKNOWN] 只出现在「还没问过」的首装状态；[DENIED_ONCE] 可以再弹系统框；
 * [DENIED_PERMANENTLY] 只能去系统设置里开。三态与 UI 分支一一对应：
 *
 * | 状态 | 扫码页行为 |
 * |---|---|
 * | [UNKNOWN] | 进页面自动请求 CAMERA（前置品牌说明） |
 * | [GRANTED] | 绑相机 |
 * | [DENIED_ONCE] | 提示「可先用相册选图」+「再试一次」 |
 * | [DENIED_PERMANENTLY] | 提示「去设置开启」，直跳应用详情页 |
 *
 * 相册与手动输入在任何状态下都可用，不受 [CameraPermissionState] 影响。
 */
enum class CameraPermissionState {
    /** 从未请求过。 */
    UNKNOWN,

    /** 已授权。 */
    GRANTED,

    /** 拒绝过一次，系统仍允许再次弹框。 */
    DENIED_ONCE,

    /** 拒绝且勾选「不再询问」，或系统策略禁止再问。 */
    DENIED_PERMANENTLY,
    ;

    /** 是否需要（再）弹系统权限框才能拿到相机。 */
    val canRequest: Boolean get() = this == UNKNOWN || this == DENIED_ONCE

    /** 相机链路是否可用。 */
    val isGranted: Boolean get() = this == GRANTED
}

/**
 * 权限三态判定（纯函数，单测覆盖）。
 *
 * 输入就是 Android 侧的两个事实：`checkSelfPermission` 的结果与
 * `shouldShowRequestPermissionRationale` 的结果，外加「本进程是否已经请求过」。
 *
 * 已知边界（写进注释而不是藏起来）：少数 ROM 首次拒绝后 `shouldShowRequestPermissionRationale`
 * 直接返回 false，会被判成 [CameraPermissionState.DENIED_PERMANENTLY]。因此 UI 在
 * [CameraPermissionState.DENIED_PERMANENTLY] 下仍保留「再试一次」入口（系统不允许时请求会被立即回调拒绝）。
 */
object CameraPermissionPolicy {

    /**
     * @param granted `ContextCompat.checkSelfPermission(...) == PERMISSION_GRANTED`
     * @param showRationale `ActivityCompat.shouldShowRequestPermissionRationale(...)`
     * @param requestedBefore 本 Activity 是否已经发起过一次请求
     */
    fun resolve(
        granted: Boolean,
        showRationale: Boolean,
        requestedBefore: Boolean,
    ): CameraPermissionState = when {
        granted -> CameraPermissionState.GRANTED
        !requestedBefore -> CameraPermissionState.UNKNOWN
        showRationale -> CameraPermissionState.DENIED_ONCE
        else -> CameraPermissionState.DENIED_PERMANENTLY
    }
}
