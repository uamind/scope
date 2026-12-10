package com.scope.scanner.scan.gallery

import kotlin.math.max

/**
 * 相册图片的降采样规则（计划书 §5.3「降采样：长边目标 ≤1600 px，inSampleSize 取 2 的幂」）。
 *
 * 为什么这么算：
 * - `BitmapFactory.inSampleSize` 只接受整数，实际生效值是 2 的幂（其他值会被向下取整到 2 的幂），
 *   所以这里直接给出 2 的幂，避免"我写了 3、系统按 2 解"的误解；
 * - 用「除到 ≤ 上限」而不是「除到最接近」：宁可多降一档，也不要 4000×3000 的图按 1:1 解出来把内存打爆。
 *
 * 1600 的依据：二维码在 1600 长边下仍然远超 ML Kit / ZXing 的识别下限，
 * 而 4000×3000（12 MP）按 4 降采样后只剩 1000×750，内存从 48 MB 降到 3 MB。
 */
object BitmapSampling {

    /** 默认长边上限（像素）。 */
    const val MAX_LONG_EDGE: Int = 1600

    /**
     * 计算 `inJustDecodeBounds = true` 那一趟量出来的尺寸该配多大的 `inSampleSize`。
     *
     * @return 2 的幂，最小 1；保证 `长边 / 结果 ≤ maxLongEdge`（尺寸未知时返回 1）。
     */
    fun inSampleSizeFor(width: Int, height: Int, maxLongEdge: Int = MAX_LONG_EDGE): Int {
        require(maxLongEdge >= 1) { "maxLongEdge 至少 1: $maxLongEdge" }
        if (width <= 0 || height <= 0) return 1
        val longEdge = max(width, height)
        var sample = 1
        while (longEdge / sample > maxLongEdge) {
            sample *= 2
        }
        return sample
    }

    /** 按 [sample] 降采样后的长边（用于日志与断言）。 */
    fun decodedLongEdge(width: Int, height: Int, sample: Int): Int {
        require(sample >= 1) { "sample 至少 1: $sample" }
        if (width <= 0 || height <= 0) return 0
        return max(width, height) / sample
    }

    /** 尺寸是否值得解（0×0 的损坏图直接判失败，不进 BitmapFactory）。 */
    fun isDecodable(width: Int, height: Int): Boolean = width > 0 && height > 0
}
