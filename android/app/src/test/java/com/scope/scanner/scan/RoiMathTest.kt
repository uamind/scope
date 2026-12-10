package com.scope.scanner.scan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 中心 70% 正方形 ROI（计划书 §5.1）——纯几何，不依赖相机。 */
class RoiMathTest {

    @Test
    fun `1280x720 gives a centred 504 px square`() {
        val roi = RoiMath.centerSquare(width = 1280, height = 720, ratio = 0.70)
        assertEquals(504, roi.size)
        assertEquals(388, roi.left)
        assertEquals(108, roi.top)
        assertEquals(892, roi.right)
        assertEquals(612, roi.bottom)
    }

    @Test
    fun `roi stays inside odd sized frames and keeps even offsets`() {
        val roi = RoiMath.centerSquare(width = 1281, height = 721, ratio = 0.70)
        assertEquals("边长为偶数（色度 4:2:0 对齐）", 0, roi.size % 2)
        assertEquals(0, roi.left % 2)
        assertEquals(0, roi.top % 2)
        assertTrue(roi.right <= 1281)
        assertTrue(roi.bottom <= 721)
    }

    @Test
    fun `portrait frame rotates to the same square relative position`() {
        val portrait = RoiMath.centerSquare(width = 720, height = 1280, ratio = 0.70)
        val landscape = RoiMath.centerSquare(width = 1280, height = 720, ratio = 0.70)
        assertEquals(landscape.size, portrait.size)
        assertEquals("两种朝向的中心一致", 360, portrait.left + portrait.size / 2)
        assertEquals(640, portrait.top + portrait.size / 2)
        assertEquals(640, landscape.left + landscape.size / 2)
        assertEquals(360, landscape.top + landscape.size / 2)
    }

    @Test
    fun `tiny frames are clamped to the shortest side`() {
        val roi = RoiMath.centerSquare(width = 3, height = 3, ratio = 0.70)
        assertEquals(2, roi.size)
        assertEquals(0, roi.left)
        assertEquals(0, roi.top)
    }

    @Test
    fun `center is inside and corners are outside`() {
        assertTrue(RoiMath.isCenterInRoi(640, 360, 1280, 720, 0.70))
        assertTrue("ROI 左上角内一点仍在框内", RoiMath.isCenterInRoi(389, 109, 1280, 720, 0.70))
        assertFalse("画面角落的码不算", RoiMath.isCenterInRoi(10, 10, 1280, 720, 0.70))
        assertFalse(RoiMath.isCenterInRoi(1270, 700, 1280, 720, 0.70))
    }

    @Test
    fun `roi covers about 49 percent of a square frame`() {
        val fraction = RoiMath.areaFraction(720, 720, 0.70)
        assertEquals(0.49, fraction, 0.005)
    }

    @Test(expected = IllegalArgumentException::class)
    fun `ratio above one is rejected`() {
        RoiMath.centerSquare(1280, 720, 1.5)
    }

    @Test(expected = IllegalArgumentException::class)
    fun `zero ratio is rejected`() {
        RoiMath.centerSquare(1280, 720, 0.0)
    }
}
