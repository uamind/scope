package com.scope.scanner.scan

/**
 * 一次解码里识别到的单个码（不区分 ML Kit / ZXing，两个后端都往这里收敛）。
 *
 * 刻意不持有 `android.graphics.Rect` / `com.google.mlkit.vision.barcode.common.Barcode`：
 * 这样「多码取最大」「ROI 过滤」「出 ScanResult」都能在 JVM 单测里跑。
 */
data class DecodedBarcode(
    /** 原始文本，未截断。 */
    val raw: String,
    /** 码制名，保留解码器原值：`QR_CODE` / `EAN_13` / `CODE_128` … */
    val format: String,
    /** 包围盒（图像像素坐标）；部分码制/后端可能不给。 */
    val boundingBox: BarcodeBox? = null,
    /** 四个角点，前端画框用；同样可能为空。 */
    val corners: List<BarcodeCorner> = emptyList(),
) {
    /** 包围盒面积；没有包围盒记 0（多码选择时排在最后）。 */
    val area: Int get() = boundingBox?.area ?: 0

    /** 能规范化成 http(s) 地址时非空；其余一律 null，由 UrlPolicy（t16）再分流。 */
    val httpUrl: String? get() = httpUrlOrNull(raw)

    /**
     * 收敛成跨模块契约 [ScanResult]（计划书 §5.2 / §8.1）。
     *
     * 只做三件事：带上来源与耗时、算 http(s)、把码制原名透传。
     * 长度截断与协议白名单分别在 `ScanResult.displayText()` 和 UrlPolicy（t16）。
     */
    fun toScanResult(
        source: ScanSource,
        elapsedMs: Long,
        scannedAt: Long = System.currentTimeMillis(),
    ): ScanResult = ScanResult(
        raw = raw,
        format = format,
        source = source,
        url = httpUrl,
        scannedAt = scannedAt,
        elapsedMs = elapsedMs,
    )

    private fun httpUrlOrNull(value: String): String? {
        val trimmed = value.trim()
        val isHttp = trimmed.startsWith("http://", ignoreCase = true) ||
            trimmed.startsWith("https://", ignoreCase = true)
        return if (isHttp) trimmed else null
    }
}

/** 轴对齐包围盒（像素坐标，右下不含）。 */
data class BarcodeBox(val left: Int, val top: Int, val right: Int, val bottom: Int) {
    val width: Int get() = (right - left).coerceAtLeast(0)
    val height: Int get() = (bottom - top).coerceAtLeast(0)
    val area: Int get() = width * height
    val centerX: Int get() = (left + right) / 2
    val centerY: Int get() = (top + bottom) / 2
}

/** 码的四角（像素坐标）。ML Kit 与 ZXing 都按整数点给出，不在这里虚构浮点精度。 */
data class BarcodeCorner(val x: Int, val y: Int)

/**
 * 多码 / ROI 的挑选规则（计划书 §5.6「一屏多码：取 ROI 内面积最大者」）。
 */
object BarcodeSelector {

    /**
     * 只留下「中心落在中心 ROI 内」的码。
     *
     * - 没有包围盒的结果按可信处理（宁可选错，也别把能解出来的码丢掉）；
     * - 画面尺寸未知（<= 0）时不过滤；
     * - 空白内容直接丢弃（损坏码 / 空码）。
     */
    fun inRoi(
        barcodes: List<DecodedBarcode>,
        frameWidth: Int,
        frameHeight: Int,
        roiRatio: Double,
    ): List<DecodedBarcode> {
        val usable = barcodes.filter { it.raw.isNotBlank() }
        if (frameWidth < 2 || frameHeight < 2) return usable
        return usable.filter { barcode ->
            val box = barcode.boundingBox ?: return@filter true
            RoiMath.isCenterInRoi(box.centerX, box.centerY, frameWidth, frameHeight, roiRatio)
        }
    }

    /** 面积最大者；面积相同取解码器返回顺序里的第一个。 */
    fun largest(barcodes: List<DecodedBarcode>): DecodedBarcode? =
        barcodes.filter { it.raw.isNotBlank() }.maxByOrNull { it.area }

    /** 生产入口：先按 ROI 过滤，再取最大。 */
    fun pick(
        barcodes: List<DecodedBarcode>,
        frameWidth: Int,
        frameHeight: Int,
        roiRatio: Double,
    ): DecodedBarcode? = largest(inRoi(barcodes, frameWidth, frameHeight, roiRatio))
}
