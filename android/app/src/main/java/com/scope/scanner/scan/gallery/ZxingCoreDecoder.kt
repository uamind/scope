package com.scope.scanner.scan.gallery

import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.Result
import com.google.zxing.ResultPoint
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.multi.GenericMultipleBarcodeReader
import com.scope.scanner.scan.BarcodeBox
import com.scope.scanner.scan.BarcodeCorner
import com.scope.scanner.scan.DecodedBarcode

/**
 * ZXing 兜底解码的**纯 JVM** 核心（吃 ARGB 像素数组，不认识 Bitmap）。
 *
 * 为什么单独拆出来：
 * - 相册链路里它是 ML Kit 的兜底（计划书 §5.3），必须能在 JVM 单测里用真实二维码图验证；
 * - Bitmap → int[] 的那一步在 [ZxingBitmapDecoder]（Android），这里只做"像素 → 码"。
 *
 * 与 ML Kit 的差异（都写在 [DecodedBarcode] 里收敛掉）：
 * - 格式名：ZXing 的 `PDF_417` 归一成 `PDF417`，其余与 ML Kit 一致（QR_CODE / CODE_128 / EAN_13 …）；
 * - 没有原始包围盒时用结果点算一个（结果点可能为空）。
 */
object ZxingCoreDecoder {

    /** 与 ML Kit 保持一致的码制集合（计划书 §5.6：条码也一并识别）。 */
    private val FORMATS: List<BarcodeFormat> = listOf(
        BarcodeFormat.QR_CODE,
        BarcodeFormat.AZTEC,
        BarcodeFormat.PDF_417,
        BarcodeFormat.DATA_MATRIX,
        BarcodeFormat.CODE_128,
        BarcodeFormat.CODE_39,
        BarcodeFormat.CODE_93,
        BarcodeFormat.CODABAR,
        BarcodeFormat.ITF,
        BarcodeFormat.EAN_13,
        BarcodeFormat.EAN_8,
        BarcodeFormat.UPC_A,
        BarcodeFormat.UPC_E,
    )

    private val HINTS: Map<DecodeHintType, Any> = mapOf(
        DecodeHintType.POSSIBLE_FORMATS to FORMATS,
        DecodeHintType.TRY_HARDER to true,
        DecodeHintType.CHARACTER_SET to "UTF-8",
    )

    /**
     * 解一张图；解不出返回空列表（**不抛异常**——兜底解码失败是常态，不该让调用方 try/catch）。
     *
     * @param argb 长度必须 ≥ [width] × [height]，元素是 ARGB_8888 的 int。
     */
    fun decode(argb: IntArray, width: Int, height: Int): List<DecodedBarcode> {
        if (width <= 0 || height <= 0 || argb.size < width * height) return emptyList()
        val binary = BinaryBitmap(HybridBinarizer(RGBLuminanceSource(width, height, argb)))

        // 先试多码（一图多码取最大由上层决定），失败再试单码（多码阅读器对 1D 不友好）。
        val multi = runCatching {
            GenericMultipleBarcodeReader(MultiFormatReader()).decodeMultiple(binary, HINTS)
        }.getOrNull()
        val results = if (!multi.isNullOrEmpty()) {
            multi.toList()
        } else {
            runCatching { MultiFormatReader().decode(binary, HINTS) }.getOrNull()?.let(::listOf).orEmpty()
        }
        return results.mapNotNull { it.toDecodedBarcode() }
    }

    /** 格式名归一（`PDF_417` → `PDF417`），其余保持 ZXing / ML Kit 的通用名。 */
    fun formatName(format: BarcodeFormat): String = when (format) {
        BarcodeFormat.PDF_417 -> "PDF417"
        else -> format.name
    }

    private fun Result.toDecodedBarcode(): DecodedBarcode? {
        val text = text ?: return null
        if (text.isBlank()) return null
        val points = resultPoints.orEmpty().filterNotNull()
        return DecodedBarcode(
            raw = text,
            format = formatName(barcodeFormat),
            boundingBox = points.toBoundingBox(),
            corners = points.map { BarcodeCorner(it.x.toInt(), it.y.toInt()) },
        )
    }

    private fun List<ResultPoint>.toBoundingBox(): BarcodeBox? {
        if (isEmpty()) return null
        val xs = map { it.x }
        val ys = map { it.y }
        return BarcodeBox(
            left = (xs.minOrNull() ?: return null).toInt(),
            top = (ys.minOrNull() ?: return null).toInt(),
            right = (xs.maxOrNull() ?: return null).toInt(),
            bottom = (ys.maxOrNull() ?: return null).toInt(),
        )
    }
}
