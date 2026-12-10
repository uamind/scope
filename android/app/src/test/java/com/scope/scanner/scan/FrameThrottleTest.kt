package com.scope.scanner.scan

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 帧节流（计划书 §5.1「最短间隔 120 ms」）——用假时钟断言，不睡线程。 */
class FrameThrottleTest {

    private var now: Long = 1_000L
    private val clock: () -> Long = { now }

    @Test
    fun `first frame always passes`() {
        val throttle = FrameThrottle(minIntervalMs = 120L, clock = clock)
        assertTrue(throttle.tryAcquire())
    }

    @Test
    fun `frame inside the window is dropped and the window is not extended`() {
        val throttle = FrameThrottle(minIntervalMs = 120L, clock = clock)
        assertTrue("t=1000 首帧放行", throttle.tryAcquire())

        now = 1_119L
        assertFalse("t=1119 距上帧 119 ms，仍在窗口内", throttle.tryAcquire())

        now = 1_120L
        assertTrue("t=1120 距上帧正好 120 ms，边界放行", throttle.tryAcquire())
    }

    @Test
    fun `dropped frame does not push the window forward`() {
        val throttle = FrameThrottle(minIntervalMs = 120L, clock = clock)
        assertTrue(throttle.tryAcquire())

        now = 1_050L
        assertFalse(throttle.tryAcquire())
        now = 1_100L
        assertFalse(throttle.tryAcquire())
        now = 1_120L
        assertTrue("窗口按上一次**放行**算，不是按上一次调用", throttle.tryAcquire())
    }

    @Test
    fun `reset lets the next frame through immediately`() {
        val throttle = FrameThrottle(minIntervalMs = 120L, clock = clock)
        assertTrue(throttle.tryAcquire())
        now = 1_001L
        assertFalse(throttle.tryAcquire())

        throttle.reset()
        assertTrue("暂停/重进页面后清窗口", throttle.tryAcquire())
    }

    @Test
    fun `zero interval disables throttling`() {
        val throttle = FrameThrottle(minIntervalMs = 0L, clock = clock)
        repeat(5) { assertTrue(throttle.tryAcquire()) }
    }

    @Test(expected = IllegalArgumentException::class)
    fun `negative interval is rejected`() {
        FrameThrottle(minIntervalMs = -1L, clock = clock)
    }
}
