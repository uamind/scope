package com.scope.scanner.scan.gallery

import android.graphics.Bitmap
import com.scope.scanner.scan.BarcodeDecoder
import com.scope.scanner.scan.DecodedBarcode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 相册链路需要的最小解码接口：只吃 Bitmap。
 *
 * 这样 ML Kit（[BarcodeDecoder] 的 `decode(Bitmap)`）与 ZXing（[ZxingBitmapDecoder]）都能当实现，
 * 上层 [GalleryDecodeRunner] 不关心底下是哪一个；相机链路那套 `InputImage` 入口不会被拖进相册。
 */
fun interface BitmapBarcodeDecoder {
    suspend fun decode(bitmap: Bitmap): List<DecodedBarcode>
}

/** 把相机链路的 [BarcodeDecoder]（ML Kit）当 [BitmapBarcodeDecoder] 用，避免两份 decoder 实例。 */
fun BarcodeDecoder.asBitmapDecoder(): BitmapBarcodeDecoder = BitmapBarcodeDecoder { bitmap -> decode(bitmap) }

/**
 * ZXing 兜底解码器（Android 侧只负责 Bitmap → ARGB int[]）。
 *
 * 纯 Java 实现、不含 native 依赖，ML Kit 模型缺失或识别失败时它是最后一道保险；
 * 代价是慢一些（尤其在 1600 px 的图上），所以只在主解码器**没解出码**时调用。
 */
class ZxingBitmapDecoder : BitmapBarcodeDecoder {

    override suspend fun decode(bitmap: Bitmap): List<DecodedBarcode> = withContext(Dispatchers.Default) {
        val width = bitmap.width
        val height = bitmap.height
        if (width <= 0 || height <= 0) return@withContext emptyList()

        val pixels = IntArray(width * height)
        bitmap.getPixels(pixels, 0, width, 0, 0, width, height)
        ZxingCoreDecoder.decode(pixels, width, height)
    }
}
