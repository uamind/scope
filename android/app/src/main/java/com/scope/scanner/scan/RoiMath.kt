package com.scope.scanner.scan

import kotlin.math.min
import kotlin.math.roundToInt

/**
 * 一个轴对齐的正方形区域（图像像素坐标，左上角原点）。
 *
 * 不直接用 `android.graphics.Rect`：ROI 的算术要在 JVM 单测里跑，不能拖 Android 类进来。
 */
data class RoiBox(val left: Int, val top: Int, val size: Int) {
    /** 右边界（不含）。 */
    val right: Int get() = left + size

    /** 下边界（不含）。 */
    val bottom: Int get() = top + size

    /** 点是否落在框内（右/下边界不含）。 */
    fun contains(x: Int, y: Int): Boolean = x >= left && x < right && y >= top && y < bottom
}

/**
 * ROI 几何（计划书 §5.1「中心 70% 正方形，预览框同区域」）。
 *
 * 两个刻意选择：
 * 1. **正方形**而不是按比例缩放的长方形——预览框是正方形，解码区和它在屏幕上完全重合，
 *    用户把码放进框里就是解码区。
 * 2. **边长、偏移都对齐到偶数**——YUV_420_888 的色度平面是 2×2 下采样，
 *    奇数偏移会让裁剪后的色度错位，宁可往内缩 1 px。
 *
 * 旋转安全性：ROI 以画面中心为中心且是正方形，绕中心旋转 90°/180°/270° 后仍与原框重合，
 * 因此「结果级过滤」（[isCenterInRoi]）既可以用未旋转的尺寸，也可以用旋转后交换过的尺寸。
 */
object RoiMath {

    /** 中心正方形 ROI，边长 = [ratio] × 画面短边。 */
    fun centerSquare(width: Int, height: Int, ratio: Double): RoiBox {
        require(width >= 2 && height >= 2) { "画面至少 2x2: ${width}x${height}" }
        require(ratio > 0.0 && ratio <= 1.0) { "ratio 必须在 (0,1]: $ratio" }

        val shortSide = min(width, height)
        val evenMax = shortSide and 0x7FFFFFFE // 向下取偶数
        val wanted = (shortSide * ratio).roundToInt().let { if (it and 1 == 1) it - 1 else it }
        val size = wanted.coerceIn(2, evenMax)

        val maxLeft = width - size
        val maxTop = height - size
        val left = (((width - size) / 2) and 0x7FFFFFFE).coerceIn(0, maxLeft)
        val top = (((height - size) / 2) and 0x7FFFFFFE).coerceIn(0, maxTop)
        return RoiBox(left = left, top = top, size = size)
    }

    /**
     * 包围盒中心是否落在 ROI 内——整帧解码时的结果级过滤（[ScanConfig.RoiMode.FULL_FRAME_FILTER]）。
     *
     * 画面没有包围盒时不要调用本方法（调用方按「可信」处理）。
     */
    fun isCenterInRoi(
        centerX: Int,
        centerY: Int,
        width: Int,
        height: Int,
        ratio: Double,
    ): Boolean = centerSquare(width, height, ratio).contains(centerX, centerY)

    /**
     * ROI 占整帧的面积比，用于日志/性能核算（理想值 = ratio²，默认 0.49）。
     */
    fun areaFraction(width: Int, height: Int, ratio: Double): Double {
        val box = centerSquare(width, height, ratio)
        val area = box.size.toLong() * box.size.toLong()
        return area.toDouble() / (width.toLong() * height.toLong()).toDouble()
    }
}
