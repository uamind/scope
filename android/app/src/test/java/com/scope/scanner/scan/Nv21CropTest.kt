package com.scope.scanner.scan

import java.nio.ByteBuffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** YUV_420_888 → NV21 中心裁剪：合成 plane，逐字节断言。 */
class Nv21CropTest {

    private val width = 8
    private val height = 6

    /** Y 平面：yRowStride 带 2 字节 padding，像素值 = row * 16 + col。 */
    private fun yPlane(rowStride: Int = 10): ByteBuffer {
        val buffer = ByteBuffer.allocate(rowStride * height)
        for (row in 0 until height) {
            for (col in 0 until width) {
                buffer.put(row * rowStride + col, (row * 16 + col).toByte())
            }
        }
        return buffer
    }

    /** 半平面（uvPixelStride = 2）：U、V 各一个字节交错，值 = row * 16 + col（V 额外 +100）。 */
    private fun interleavedUv(): Pair<ByteBuffer, ByteBuffer> {
        val uvRowStride = (width / 2) * 2
        val u = ByteBuffer.allocate(uvRowStride * (height / 2))
        val v = ByteBuffer.allocate(u.capacity())
        for (row in 0 until height / 2) {
            for (col in 0 until width / 2) {
                val index = row * uvRowStride + col * 2
                u.put(index, (row * 16 + col).toByte())
                v.put(index, (row * 16 + col + 100).toByte())
            }
        }
        return u to v
    }

    private fun interleavedFrame(): Yuv420Frame {
        val (u, v) = interleavedUv()
        return Yuv420Frame(
            y = yPlane(),
            u = u,
            v = v,
            width = width,
            height = height,
            yRowStride = 10,
            yPixelStride = 1,
            uvRowStride = (width / 2) * 2,
            uvPixelStride = 2,
        )
    }

    @Test
    fun `crop keeps y rows of the roi and interleaves Vu for chroma`() {
        val roi = RoiBox(left = 2, top = 2, size = 4)
        val nv21 = Nv21Crop.crop(interleavedFrame(), roi)

        assertEquals(Nv21Crop.nv21Size(4), nv21.size)
        assertEquals("Y 平面 16 字节 + 色度 8 字节", 24, nv21.size)

        // Y：ROI 内 (col, row) = 原图 (left+col, top+row)
        var index = 0
        for (row in 0 until 4) {
            for (col in 0 until 4) {
                assertEquals(
                    "Y($col,$row)",
                    ((roi.top + row) * 16 + (roi.left + col)).toByte(),
                    nv21[index++],
                )
            }
        }

        // 色度：NV21 = V 在前 U 在后；uvLeft = 2/2 = 1，uvTop = 2/2 = 1
        for (row in 0 until 2) {
            for (col in 0 until 2) {
                val cx = 1 + col
                val cy = 1 + row
                val expected = cy * 16 + cx
                assertEquals("V($col,$row)", (expected + 100).toByte(), nv21[index++])
                assertEquals("U($col,$row)", expected.toByte(), nv21[index++])
            }
        }
    }

    @Test
    fun `planar chroma planes are read with pixel stride one`() {
        val uvRowStride = width / 2
        val u = ByteBuffer.allocate(uvRowStride * (height / 2))
        val v = ByteBuffer.allocate(u.capacity())
        for (row in 0 until height / 2) {
            for (col in 0 until width / 2) {
                val index = row * uvRowStride + col
                u.put(index, (row * 16 + col).toByte())
                v.put(index, (row * 16 + col + 50).toByte())
            }
        }
        val frame = Yuv420Frame(
            y = yPlane(),
            u = u,
            v = v,
            width = width,
            height = height,
            yRowStride = 10,
            yPixelStride = 1,
            uvRowStride = uvRowStride,
            uvPixelStride = 1,
        )
        assertTrue(frame.isCropable)

        val roi = RoiBox(left = 0, top = 0, size = 4)
        val nv21 = Nv21Crop.crop(frame, roi)
        assertEquals(24, nv21.size)
        // 色度起点 uvLeft=0, uvTop=0 → V(0,0)+50, U(0,0), V(1,0)+50, U(1,0) ...
        assertEquals((0 + 50).toByte(), nv21[16])
        assertEquals(0.toByte(), nv21[17])
        assertEquals((1 + 50).toByte(), nv21[18])
        assertEquals(1.toByte(), nv21[19])
    }

    @Test
    fun `reused output buffer is honoured`() {
        val roi = RoiBox(left = 2, top = 2, size = 4)
        val reused = ByteArray(Nv21Crop.nv21Size(4))
        val first = Nv21Crop.crop(interleavedFrame(), roi, reused)
        val second = Nv21Crop.crop(interleavedFrame(), roi, reused)
        assertTrue("同一块缓冲复用，避免 8 fps 的分配抖动", first === second)
    }

    @Test
    fun `interleaved and planar layouts disagree on cropability`() {
        assertTrue(interleavedFrame().isCropable)

        val planar = Yuv420Frame(
            y = yPlane(),
            u = ByteBuffer.allocate(4 * 3),
            v = ByteBuffer.allocate(4 * 3),
            width = width,
            height = height,
            yRowStride = 10,
            yPixelStride = 1,
            uvRowStride = 4,
            uvPixelStride = 1,
        )
        assertTrue(planar.isCropable)

        val yStrided = Yuv420Frame(
            y = yPlane(),
            u = ByteBuffer.allocate(4 * 3),
            v = ByteBuffer.allocate(4 * 3),
            width = width,
            height = height,
            yRowStride = 10,
            yPixelStride = 2,
            uvRowStride = 4,
            uvPixelStride = 2,
        )
        assertFalse("Y 有像素间隔的异常布局不裁，交给整帧回落", yStrided.isCropable)
    }

    @Test(expected = IllegalArgumentException::class)
    fun `odd roi offsets are rejected`() {
        Nv21Crop.crop(interleavedFrame(), RoiBox(left = 1, top = 2, size = 4))
    }

    @Test(expected = IllegalArgumentException::class)
    fun `too small plane buffers are rejected`() {
        val frame = Yuv420Frame(
            y = ByteBuffer.allocate(10 * height),
            u = ByteBuffer.allocate(2),
            v = ByteBuffer.allocate(2),
            width = width,
            height = height,
            yRowStride = 10,
            yPixelStride = 1,
            uvRowStride = 4,
            uvPixelStride = 2,
        )
        Nv21Crop.crop(frame, RoiBox(left = 2, top = 2, size = 4))
    }
}
