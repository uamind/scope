package com.scope.scanner.scan

import android.graphics.Bitmap
import com.google.android.gms.tasks.Task
import com.google.mlkit.vision.barcode.BarcodeScanner
import com.google.mlkit.vision.barcode.BarcodeScannerOptions
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.common.InputImage
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine

/**
 * ML Kit **bundled** 条码解码器（`com.google.mlkit:barcode-scanning`）。
 *
 * 为什么是 bundled：模型随 APK 走（arm64-v8a 约 +2.5 MB），不需要 Google Play 服务下载，
 * 华为/鸿蒙等无 GMS 设备也能用（计划书 §10.3 真机矩阵）。**不要**换成
 * `com.google.android.gms:play-services-mlkit-barcode-scanning`——那是需要 GMS 下载模型的变体。
 *
 * 默认开全部码制（QR / AZTEC / PDF417 / DATA_MATRIX / EAN / UPC / CODE / ITF / CODABAR）：
 * 扫码器要认「任何码」，不该替用户过滤。性能敏感时可以按 [formats] 收窄。
 *
 * 串行语义：ML Kit 的 client 自己排队，这里不加锁；调用方（相机分析器）本来就是单线程。
 */
class MlKitBarcodeDecoder(
    private val formats: Int = Barcode.FORMAT_ALL_FORMATS,
) : BarcodeDecoder {

    private val scannerDelegate = lazy(LazyThreadSafetyMode.SYNCHRONIZED) {
        val options = BarcodeScannerOptions.Builder()
            .setBarcodeFormats(formats)
            .build()
        BarcodeScanning.getClient(options)
    }

    private val scanner: BarcodeScanner by scannerDelegate

    override suspend fun decode(image: InputImage): List<DecodedBarcode> =
        scanner.process(image).await().mapNotNull { it.toDecodedBarcode() }

    override suspend fun decode(bitmap: Bitmap): List<DecodedBarcode> =
        decode(InputImage.fromBitmap(bitmap, 0))

    override fun close() {
        // 只有真正用过才需要 close：避免没扫过码的页面白初始化一次模型。
        if (scannerDelegate.isInitialized()) scanner.close()
    }
}

private fun Barcode.toDecodedBarcode(): DecodedBarcode? {
    val value = rawValue ?: return null
    if (value.isBlank()) return null
    return DecodedBarcode(
        raw = value,
        format = formatName(this),
        boundingBox = boundingBox?.let { BarcodeBox(it.left, it.top, it.right, it.bottom) },
        corners = cornerPoints?.map { BarcodeCorner(it.x, it.y) }.orEmpty(),
    )
}

/**
 * ML Kit 的位标志常量 → 契约里的字符串（`ScanResult.format` 保留原值）。
 *
 * 用常量名而不是猜数字：写错编译器就会拦住。
 */
private fun formatName(barcode: Barcode): String = when (barcode.format) {
    Barcode.FORMAT_QR_CODE -> "QR_CODE"
    Barcode.FORMAT_AZTEC -> "AZTEC"
    Barcode.FORMAT_PDF417 -> "PDF417"
    Barcode.FORMAT_DATA_MATRIX -> "DATA_MATRIX"
    Barcode.FORMAT_CODE_128 -> "CODE_128"
    Barcode.FORMAT_CODE_39 -> "CODE_39"
    Barcode.FORMAT_CODE_93 -> "CODE_93"
    Barcode.FORMAT_CODABAR -> "CODABAR"
    Barcode.FORMAT_ITF -> "ITF"
    Barcode.FORMAT_EAN_13 -> "EAN_13"
    Barcode.FORMAT_EAN_8 -> "EAN_8"
    Barcode.FORMAT_UPC_A -> "UPC_A"
    Barcode.FORMAT_UPC_E -> "UPC_E"
    else -> "UNKNOWN"
}

/** `com.google.android.gms.tasks.Task` → 挂起函数（仅用 Task API，不依赖 GMS 运行时）。 */
private suspend fun <T> Task<T>.await(): T = suspendCancellableCoroutine { continuation ->
    addOnSuccessListener { value -> continuation.resume(value) }
    addOnFailureListener { error -> continuation.resumeWithException(error) }
    addOnCanceledListener { continuation.cancel() }
}
