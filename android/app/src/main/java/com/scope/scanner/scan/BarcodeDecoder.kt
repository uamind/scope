package com.scope.scanner.scan

import android.graphics.Bitmap
import com.google.mlkit.vision.common.InputImage

/**
 * 解码接口——**相机与相册共用**（任务验收项：解码接口可被相册复用）。
 *
 * 两个入口对应两条链路，产出同一种 [DecodedBarcode]：
 *
 * - [decode] (InputImage)：相机链路。调用方已经做完 ROI 裁剪（NV21）或整帧
 *   `ImageProxy.image`，这里只负责解码，不关心帧从哪来；
 * - [decode] (Bitmap)：相册链路（t13）。降采样 + EXIF 旋转后直接喂 Bitmap，
 *   相册侧不需要构造 `InputImage`，也不需要知道 CameraX 存在。
 *
 * 实现必须是**线程安全**的单实例（内部用一个 ML Kit client 串行解码）。
 * [close] 之后实例不可再用。
 */
interface BarcodeDecoder {

    /** 解码一张 ML Kit 输入图（相机链路，已裁剪/已带 rotation）。 */
    suspend fun decode(image: InputImage): List<DecodedBarcode>

    /** 解码一张位图（相册链路）。 */
    suspend fun decode(bitmap: Bitmap): List<DecodedBarcode>

    /** 释放底层解码器（ML Kit client）。 */
    fun close()
}
