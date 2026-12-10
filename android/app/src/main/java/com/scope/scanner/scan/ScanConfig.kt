package com.scope.scanner.scan

/**
 * 扫码链路的全部可调参数（计划书 §5.1 实施细则 / §5.5 性能预算）。
 *
 * 单测里直接构造自己想要的值（例如把 [frameIntervalMs] 调小、[debounceFrames] 调成 3），
 * 生产代码统一用 [ScanConfig.Default]。所有值都有合法性校验，配错在构造时就炸，不留到相机线程。
 */
data class ScanConfig(
    /** 分析流首选宽（计划书 §5.1：1280×720 优先）。 */
    val targetWidth: Int = 1280,
    /** 分析流首选高。 */
    val targetHeight: Int = 720,
    /** 分析流分辨率上限宽（计划书 §5.1：最高 1920×1080，超出即降级）。 */
    val maxWidth: Int = 1920,
    /** 分析流分辨率上限高。 */
    val maxHeight: Int = 1080,
    /** 帧节流最短间隔，约 8 fps 解码（计划书 §5.1）。 */
    val frameIntervalMs: Long = 120L,
    /** ROI 边长占画面短边的比例，中心正方形（计划书 §5.1：中心 70%）。 */
    val roiRatio: Double = 0.70,
    /** 去抖：同内容连续命中多少帧才出结果（计划书 §5.1：2 帧）。 */
    val debounceFrames: Int = 2,
    /** 无命中多少毫秒后给提示（计划书 §5.2：20 s）。 */
    val hintTimeoutMs: Long = 20_000L,
    /** 连续多少帧解码异常才升级为错误态（单帧异常不打断扫码）。 */
    val decodeFailureThreshold: Int = 5,
    /** 命中时是否把 ROI 那一帧编成 JPEG 留作结果页缩略图（内存上限 1 张）。 */
    val keepSnapshotOnHit: Boolean = true,
    /** ROI 实现方式。 */
    val roiMode: RoiMode = RoiMode.PIXEL_CROP,
) {
    init {
        require(targetWidth > 0 && targetHeight > 0) { "target 分辨率必须为正: ${targetWidth}x${targetHeight}" }
        require(maxWidth >= targetWidth && maxHeight >= targetHeight) {
            "max 分辨率不能小于 target: ${maxWidth}x${maxHeight} < ${targetWidth}x${targetHeight}"
        }
        require(frameIntervalMs >= 0) { "frameIntervalMs 不能为负: $frameIntervalMs" }
        require(roiRatio > 0.0 && roiRatio <= 1.0) { "roiRatio 必须在 (0,1]: $roiRatio" }
        require(debounceFrames >= 1) { "debounceFrames 至少 1: $debounceFrames" }
        require(hintTimeoutMs > 0) { "hintTimeoutMs 必须为正: $hintTimeoutMs" }
        require(decodeFailureThreshold >= 1) { "decodeFailureThreshold 至少 1: $decodeFailureThreshold" }
    }

    /**
     * ROI 的两种实现：
     *
     * - [PIXEL_CROP]：把 YUV_420_888 的中心正方形裁成 NV21 再送 ML Kit（真正少解码 51% 像素，
     *   每帧多一次约 0.7 MB 的拷贝）。
     * - [FULL_FRAME_FILTER]：整帧送 ML Kit，再按「包围盒中心落在正方形内」过滤结果
     *   （零拷贝，但解码面积不变）。设备 plane 布局异常时自动回落到这里。
     */
    enum class RoiMode {
        /** 像素级裁剪（默认）。 */
        PIXEL_CROP,

        /** 整帧解码 + 结果级过滤。 */
        FULL_FRAME_FILTER,
    }

    companion object {
        /** 生产参数（计划书 §5.1 那张表）。 */
        val Default: ScanConfig = ScanConfig()
    }
}
