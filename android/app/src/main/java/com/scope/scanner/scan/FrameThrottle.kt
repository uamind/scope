package com.scope.scanner.scan

/**
 * 帧节流：两次解码之间至少间隔 [minIntervalMs]（计划书 §5.1「最短间隔 120 ms」）。
 *
 * 单调时钟由 [clock] 注入（生产用 `System.nanoTime() / 1_000_000`，单测用假时钟），
 * 这样「节流」这件事在 JVM 上可断言，不需要真相机。
 *
 * 线程模型：分析线程单线程调用；若多线程调用，请外层加锁。
 */
class FrameThrottle(
    private val minIntervalMs: Long,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L },
) {
    init {
        require(minIntervalMs >= 0) { "minIntervalMs 不能为负: $minIntervalMs" }
    }

    private var lastAcceptedMs: Long? = null

    /** 允许这一帧进入解码则返回 true，并把「最近一次放行时刻」推进到现在。 */
    fun tryAcquire(): Boolean {
        val now = clock()
        val last = lastAcceptedMs
        if (last != null && now - last < minIntervalMs) return false
        lastAcceptedMs = now
        return true
    }

    /** 页面暂停 / 重进扫码页时清掉窗口，避免带着旧时间戳算间隔。 */
    fun reset() {
        lastAcceptedMs = null
    }
}
