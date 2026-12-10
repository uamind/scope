package com.scope.scanner.scan.gallery

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** EXIF 8 个方向 → 旋转/镜像（计划书 §5.3「旋转」）。 */
class ExifTransformTest {

    @Test
    fun `normal is identity`() {
        val transform = ExifTransform.forOrientation(ExifTransform.NORMAL)
        assertTrue(transform.isIdentity)
        assertEquals(0, transform.rotationDegrees)
    }

    @Test
    fun `all eight orientations map to the documented transform`() {
        data class Expected(val degrees: Int, val flipH: Boolean, val flipV: Boolean)

        val expected = mapOf(
            ExifTransform.NORMAL to Expected(0, false, false),
            ExifTransform.FLIP_HORIZONTAL to Expected(0, true, false),
            ExifTransform.ROTATE_180 to Expected(180, false, false),
            ExifTransform.FLIP_VERTICAL to Expected(0, false, true),
            ExifTransform.TRANSPOSE to Expected(90, true, false),
            ExifTransform.ROTATE_90 to Expected(90, false, false),
            ExifTransform.TRANSVERSE to Expected(270, true, false),
            ExifTransform.ROTATE_270 to Expected(270, false, false),
        )

        expected.forEach { (orientation, want) ->
            val got = ExifTransform.forOrientation(orientation)
            assertEquals("orientation=$orientation 的角度", want.degrees, got.rotationDegrees)
            assertEquals("orientation=$orientation 的水平镜像", want.flipH, got.flipHorizontal)
            assertEquals("orientation=$orientation 的垂直镜像", want.flipV, got.flipVertical)
        }
    }

    @Test
    fun `rotations are portrait to landscape swaps`() {
        // 90° / 270° 必须交换宽高——相册里"竖着拍但存成横图"的常见情况靠它摆正。
        listOf(ExifTransform.ROTATE_90, ExifTransform.ROTATE_270).forEach { orientation ->
            val degrees = ExifTransform.forOrientation(orientation).rotationDegrees
            assertTrue("orientation=$orientation", degrees == 90 || degrees == 270)
        }
    }

    @Test
    fun `unknown orientation is treated as normal`() {
        val transform = ExifTransform.forOrientation(0)
        assertTrue("坏 EXIF 不能把图判死", transform.isIdentity)
        assertTrue(ExifTransform.forOrientation(99).isIdentity)
        assertFalse(ExifTransform.forOrientation(6).isIdentity)
    }
}
