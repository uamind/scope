package com.scope.scanner.scan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 去抖（计划书 §5.1「同内容连续 2 帧命中才出结果」）。 */
class ScanDebouncerTest {

    @Test
    fun `two consecutive identical frames produce exactly one hit`() {
        val debouncer = ScanDebouncer(requiredHits = 2)
        assertFalse("第 1 帧不够", debouncer.offer("QR|https://a.example"))
        assertTrue("第 2 帧凑够", debouncer.offer("QR|https://a.example"))
        assertFalse("同内容第 3 帧不再重复触发", debouncer.offer("QR|https://a.example"))
        assertEquals(2, debouncer.consecutiveHits)
    }

    @Test
    fun `different content restarts the count`() {
        val debouncer = ScanDebouncer(requiredHits = 2)
        assertFalse(debouncer.offer("A"))
        assertFalse("内容变化，重新数 1", debouncer.offer("B"))
        assertTrue("B 的第 2 帧", debouncer.offer("B"))
    }

    @Test
    fun `half codes alternating between formats never hit`() {
        val debouncer = ScanDebouncer(requiredHits = 2)
        assertFalse(debouncer.offer("QR_CODE|https://x"))
        assertFalse("同一段文本换了码制不算同一内容", debouncer.offer("CODE_128|https://x"))
        assertFalse(debouncer.offer("QR_CODE|https://x"))
        assertFalse(debouncer.offer("CODE_128|https://x"))
    }

    @Test
    fun `blank frame resets the count`() {
        val debouncer = ScanDebouncer(requiredHits = 2)
        assertFalse(debouncer.offer("A"))
        assertFalse("空帧（没识别到码）清零", debouncer.offer("   "))
        assertEquals(0, debouncer.consecutiveHits)
        assertFalse(debouncer.offer("A"))
        assertTrue(debouncer.offer("A"))
    }

    @Test
    fun `three frame debounce needs three hits`() {
        val debouncer = ScanDebouncer(requiredHits = 3)
        assertFalse(debouncer.offer("A"))
        assertFalse(debouncer.offer("A"))
        assertTrue(debouncer.offer("A"))
    }

    @Test
    fun `reset clears state`() {
        val debouncer = ScanDebouncer(requiredHits = 2)
        assertFalse(debouncer.offer("A"))
        debouncer.reset()
        assertFalse("reset 后重新数", debouncer.offer("A"))
        assertTrue(debouncer.offer("A"))
    }

    @Test
    fun `key of uses format and raw text`() {
        val first = DecodedBarcode(raw = "https://a", format = "QR_CODE")
        val second = DecodedBarcode(raw = "https://a", format = "EAN_13")
        assertEquals("QR_CODE\u0000https://a", ScanDebouncer.keyOf(first))
        assertFalse(ScanDebouncer.keyOf(first) == ScanDebouncer.keyOf(second))
    }

    @Test(expected = IllegalArgumentException::class)
    fun `zero required hits is rejected`() {
        ScanDebouncer(requiredHits = 0)
    }
}
