package com.scope.scanner.scan

/**
 * 一次成功解码的结果（计划书 §5.2 / §8.1）。
 *
 * [format] 保留 ML Kit / ZXing 的原始格式名（`QR_CODE`、`EAN_13`…），
 * 不在这里转换成 Android 特有枚举，方便单测与对拍。
 *
 * [url] 只在内容能规范化为 http(s) 地址时非空；纯文本、非 http 协议保持 null，
 * 由 `UrlPolicy`（t16）决定展示/外跳。
 */
data class ScanResult(
    /** 原始内容，未截断（落库时按 `keepRaw` 处理）。 */
    val raw: String,
    /** 码制，例如 `QR_CODE` / `EAN_13` / `CODE_128`。 */
    val format: String,
    /** 来源：相机 / 相册 / 手动。 */
    val source: ScanSource,
    /** 规范化后的 URL；非 http(s) 时为 null。 */
    val url: String? = null,
    /** 解码完成时间（epoch millis）。 */
    val scannedAt: Long = System.currentTimeMillis(),
    /** 从进入分析到命中的耗时（毫秒）；相册为解码耗时。 */
    val elapsedMs: Long = 0L,
    /**
     * 命中那一帧的 ROI 缩略图（JPEG 字节），结果页展示用。
     *
     * 由 [ImageAnalyzer.takeSnapshot] 产出、经 CameraController 透传到打开动作；
     * 只在内存里存在一次（取走即释放），**不落库、不参与等值语义**：
     * data class 对 ByteArray 用引用比较，两个内容相同但不同实例的缩略图不等于彼此。
     * 相册与手动输入没有这一帧，保持默认 null。
     */
    val thumbnailJpeg: ByteArray? = null,
) {
    val isUrl: Boolean get() = url != null

    /** 展示用文本：超过 [MAX_DISPLAY_CHARS] 截断，避免长文本撑爆结果页（计划书 §5.6）。 */
    fun displayText(): String =
        if (raw.length <= MAX_DISPLAY_CHARS) raw else raw.take(MAX_DISPLAY_CHARS) + "…"

    companion object {
        const val MAX_DISPLAY_CHARS: Int = 2048

        /** 超过该长度不自动打开，只展示 + 复制（计划书 §5.6）；与展示截断阈值一致。 */
        const val MAX_AUTO_OPEN_CHARS: Int = MAX_DISPLAY_CHARS
    }
}
