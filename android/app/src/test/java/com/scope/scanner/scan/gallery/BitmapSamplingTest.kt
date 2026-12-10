package com.scope.scanner.scan.gallery

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 降采样规则（计划书 §5.3「长边目标 ≤1600 px，inSampleSize 取 2 的幂」）。 */
class BitmapSamplingTest {

    @Test
    fun `small images are decoded as is`() {
        assertEquals(1, BitmapSampling.inSampleSizeFor(800, 600))
        assertEquals(1, BitmapSampling.inSampleSizeFor(1600, 1200))
    }

    @Test
    fun `sample size is the first power of two that fits the cap`() {
        assertEquals("1601 长边就要降一档", 2, BitmapSampling.inSampleSizeFor(1601, 1200))
        assertEquals(2, BitmapSampling.inSampleSizeFor(3200, 2400))
        assertEquals("3201/2 = 1600（整除后正好压到上限）", 2, BitmapSampling.inSampleSizeFor(3201, 2400))
        assertEquals("3202/2 = 1601 超上限，必须再降一档", 4, BitmapSampling.inSampleSizeFor(3202, 2400))
        assertEquals(4, BitmapSampling.inSampleSizeFor(6400, 4800))
    }

    @Test
    fun `portrait uses the long edge too`() {
        assertEquals(2, BitmapSampling.inSampleSizeFor(1200, 3000))
        assertEquals(4, BitmapSampling.inSampleSizeFor(1200, 3300))
    }

    @Test
    fun `decoded long edge never exceeds the cap`() {
        val samples = listOf(
            Triple(4096, 3072, 1600),
            Triple(12000, 9000, 1600),
            Triple(1601, 1601, 1600),
            Triple(200, 100, 1600),
        )
        samples.forEach { (width, height, cap) ->
            val sample = BitmapSampling.inSampleSizeFor(width, height, cap)
            assertTrue(
                "sample=$sample 时 ${width}x${height} 的长边仍然超了 $cap",
                BitmapSampling.decodedLongEdge(width, height, sample) <= cap,
            )
            assertTrue("sample 必须是 2 的幂: $sample", sample > 0 && sample and (sample - 1) == 0)
        }
    }

    @Test
    fun `unknown dimensions fall back to one`() {
        assertEquals(1, BitmapSampling.inSampleSizeFor(0, 0))
        assertEquals(1, BitmapSampling.inSampleSizeFor(-5, 100))
        assertFalse(BitmapSampling.isDecodable(0, 100))
        assertTrue(BitmapSampling.isDecodable(1, 1))
    }

    @Test(expected = IllegalArgumentException::class)
    fun `zero cap is rejected`() {
        BitmapSampling.inSampleSizeFor(100, 100, 0)
    }
}
