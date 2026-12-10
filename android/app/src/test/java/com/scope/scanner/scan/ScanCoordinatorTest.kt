package com.scope.scanner.scan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 状态机单测（计划书 §10.1「状态机：权限拒绝 / 相机占用 / 超时 / 命中 去抖」）。
 *
 * 全部用假时钟推进，不睡线程、不需要相机；状态之间每一条边至少覆盖一次。
 */
class ScanCoordinatorTest {

    private var now: Long = 1_000L

    private val config = ScanConfig(
        hintTimeoutMs = 1_000L,
        decodeFailureThreshold = 3,
    )

    private fun newCoordinator(): ScanCoordinator =
        ScanCoordinator(config = config, clock = { now })

    /** 走到 Previewing → Analyzing，返回同一个 coordinator。 */
    private fun streaming(): ScanCoordinator = newCoordinator().apply {
        onPermissionResolved(CameraPermissionState.GRANTED)
        onPreviewStarted()
        onAnalysisStarted()
    }

    private fun barcode(raw: String = "https://a.example", format: String = "QR_CODE") =
        DecodedBarcode(raw = raw, format = format)

    private fun foundFrom(coordinator: ScanCoordinator, barcode: DecodedBarcode = barcode()): ScanCoordinator {
        coordinator.onCandidate(barcode, elapsedMs = 30L)
        coordinator.onCandidate(barcode, elapsedMs = 32L)
        return coordinator
    }

    // ------------------------------------------------------------ 初始与权限

    @Test
    fun `initial state waits for permission`() {
        val coordinator = newCoordinator()
        assertEquals(ScanUiState.Idle, coordinator.state.value)
        assertEquals(CameraPermissionState.UNKNOWN, coordinator.permission.value)
        assertTrue(coordinator.hasCamera.value)
        assertFalse(coordinator.torchEnabled.value)
    }

    @Test
    fun `granting permission moves idle to previewing`() {
        val coordinator = newCoordinator()
        coordinator.onPermissionResolved(CameraPermissionState.GRANTED)
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
    }

    @Test
    fun `first analysed frame moves previewing to analyzing`() {
        val coordinator = newCoordinator()
        coordinator.onPermissionResolved(CameraPermissionState.GRANTED)
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
        coordinator.onAnalysisStarted()
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)
    }

    @Test
    fun `revoking permission drops the stream and clears the debounce`() {
        val coordinator = streaming()
        coordinator.onCandidate(barcode(), elapsedMs = 10L)

        coordinator.onPermissionResolved(CameraPermissionState.DENIED_PERMANENTLY)
        assertEquals(ScanUiState.Idle, coordinator.state.value)

        coordinator.onPermissionResolved(CameraPermissionState.GRANTED)
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
        coordinator.onAnalysisStarted()
        coordinator.onCandidate(barcode(), elapsedMs = 10L)
        assertTrue("去抖被清过，单帧不能直接出结果", coordinator.state.value !is ScanUiState.Found)
    }

    // ------------------------------------------------------------ 去抖与命中

    @Test
    fun `one frame is not enough two identical frames hit`() {
        val coordinator = streaming()
        coordinator.onCandidate(barcode(), elapsedMs = 30L)
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)

        coordinator.onCandidate(barcode(), elapsedMs = 32L)
        val found = coordinator.state.value as ScanUiState.Found
        assertEquals("https://a.example", found.result.raw)
        assertEquals("QR_CODE", found.result.format)
        assertEquals(ScanSource.CAMERA, found.result.source)
        assertEquals("https://a.example", found.result.url)
        assertEquals(32L, found.result.elapsedMs)
    }

    @Test
    fun `different content restarts the debounce`() {
        val coordinator = streaming()
        coordinator.onCandidate(barcode("https://one"), elapsedMs = 1L)
        coordinator.onCandidate(barcode("https://two"), elapsedMs = 2L)
        assertTrue(coordinator.state.value !is ScanUiState.Found)

        coordinator.onCandidate(barcode("https://two"), elapsedMs = 3L)
        val found = coordinator.state.value as ScanUiState.Found
        assertEquals("https://two", found.result.raw)
    }

    @Test
    fun `found freezes further candidates`() {
        val coordinator = foundFrom(streaming())
        coordinator.onCandidate(barcode("https://later"), elapsedMs = 1L)
        coordinator.onCandidate(barcode("https://later"), elapsedMs = 2L)
        val found = coordinator.state.value as ScanUiState.Found
        assertEquals("https://a.example", found.result.raw)
        assertNotNull(coordinator.lastResult)
    }

    // ------------------------------------------------------------ 超时与提示

    @Test
    fun `twenty seconds without a hit raises the hint`() {
        val coordinator = streaming()
        now = 1_500L
        coordinator.onTick()
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)

        now = 2_000L
        coordinator.onTick()
        val hints = coordinator.state.value as ScanUiState.Hints
        assertEquals(ScanUiState.HintReason.NO_CODE_IN_VIEW, hints.reason)
    }

    @Test
    fun `unstable half codes raise the unstable hint`() {
        val coordinator = streaming()
        coordinator.onCandidate(barcode(), elapsedMs = 5L)
        now = 2_000L
        coordinator.onTick()
        val hints = coordinator.state.value as ScanUiState.Hints
        assertEquals(ScanUiState.HintReason.UNSTABLE_DETECTION, hints.reason)
    }

    @Test
    fun `a late hit after the hint resumes analyzing and can still find the code`() {
        val coordinator = streaming()
        now = 2_000L
        coordinator.onTick()
        assertTrue(coordinator.state.value is ScanUiState.Hints)

        coordinator.onCandidate(barcode(), elapsedMs = 9L)
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)
        coordinator.onCandidate(barcode(), elapsedMs = 11L)
        assertTrue(coordinator.state.value is ScanUiState.Found)
    }

    @Test
    fun `the first tick only seeds the clock when it never ticked before`() {
        // clock 返回 0 时 lastActivityAt 仍停在哨兵值，第一次 tick 只负责对齐时间基准，
        // 不能立刻把刚进页面的用户推进 Hints。
        now = 0L
        val coordinator = streaming()
        now = 50_000L
        coordinator.onTick()
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)

        now = 50_500L
        coordinator.onTick()
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)

        now = 51_000L
        coordinator.onTick()
        assertTrue(coordinator.state.value is ScanUiState.Hints)
    }

    // ------------------------------------------------------------ 错误

    @Test
    fun `camera busy becomes an error and retry returns to previewing`() {
        val coordinator = streaming()
        coordinator.onCameraError(ScanUiState.ScanErrorKind.CAMERA_BUSY)
        val error = coordinator.state.value as ScanUiState.Error
        assertEquals(ScanUiState.ScanErrorKind.CAMERA_BUSY, error.kind)

        coordinator.onRetry()
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
    }

    @Test
    fun `transient decode failures are tolerated until the threshold`() {
        val coordinator = streaming()
        coordinator.onDecodeFailure()
        coordinator.onDecodeFailure()
        assertEquals(ScanUiState.Analyzing, coordinator.state.value)

        coordinator.onDecodeFailure()
        val error = coordinator.state.value as ScanUiState.Error
        assertEquals(ScanUiState.ScanErrorKind.DECODE_FAILURE, error.kind)
    }

    @Test
    fun `a good frame clears the decode failure counter`() {
        val coordinator = streaming()
        coordinator.onDecodeFailure()
        coordinator.onDecodeFailure()
        coordinator.onCandidate(barcode(), elapsedMs = 4L)
        coordinator.onDecodeFailure()
        coordinator.onDecodeFailure()
        assertEquals("成功解出一帧后计数清零", ScanUiState.Analyzing, coordinator.state.value)
    }

    @Test
    fun `no camera hardware keeps the page idle and focus unavailable`() {
        val coordinator = newCoordinator()
        coordinator.onCameraHardwareAvailable(false)
        coordinator.onPermissionResolved(CameraPermissionState.GRANTED)
        assertEquals(ScanUiState.Idle, coordinator.state.value)
        assertFalse(coordinator.hasCamera.value)
        assertFalse(coordinator.requestFocus(0.5f, 0.5f))

        coordinator.onCameraHardwareAvailable(true)
        assertEquals("硬件回来后自动回到预览中", ScanUiState.Previewing, coordinator.state.value)
        assertTrue(coordinator.requestFocus(0.5f, 0.5f))
    }

    // ------------------------------------------------------------ 打开与返回

    @Test
    fun `found to opening to done`() {
        val coordinator = foundFrom(streaming())
        coordinator.onOpenRequested()
        assertEquals(ScanUiState.Opening, coordinator.state.value)

        coordinator.onOpenFinished()
        assertEquals(ScanUiState.Done, coordinator.state.value)
    }

    @Test
    fun `cancelling the open returns to the same result`() {
        val coordinator = foundFrom(streaming())
        coordinator.onOpenRequested()
        coordinator.onOpenCancelled()

        val found = coordinator.state.value as ScanUiState.Found
        assertEquals("https://a.example", found.result.raw)
    }

    @Test
    fun `reset clears the frozen result and returns to previewing`() {
        val coordinator = foundFrom(streaming())
        coordinator.reset()
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
        assertEquals(null, coordinator.lastResult)
    }

    // ------------------------------------------------------------ 生命周期与手电筒

    @Test
    fun `pause stops the stream turns the torch off and resume restarts previewing`() {
        val coordinator = streaming()
        coordinator.onTorchAvailable(true)
        coordinator.setTorch(true)
        assertTrue(coordinator.torchEnabled.value)

        coordinator.onPause()
        assertEquals(ScanUiState.Idle, coordinator.state.value)
        assertFalse("离页必须关灯，别让手电筒在后台亮着", coordinator.torchEnabled.value)

        coordinator.onResume()
        assertEquals(ScanUiState.Previewing, coordinator.state.value)
    }

    @Test
    fun `pause keeps a found result on screen`() {
        val coordinator = foundFrom(streaming())
        coordinator.onPause()
        assertTrue(coordinator.state.value is ScanUiState.Found)
    }

    @Test
    fun `torch is only switchable when the camera has a flash unit`() {
        val coordinator = streaming()
        assertFalse("默认没有闪光灯", coordinator.toggleTorch())

        coordinator.onTorchAvailable(true)
        assertTrue(coordinator.toggleTorch())
        assertTrue(coordinator.torchEnabled.value)
        assertFalse(coordinator.toggleTorch())
        assertFalse(coordinator.torchEnabled.value)

        coordinator.onTorchAvailable(false)
        assertFalse("闪光灯消失后自动关灯", coordinator.toggleTorch())
    }

    @Test
    fun `focus requests are clamped and rejected while idle`() {
        val idle = newCoordinator()
        assertFalse(idle.requestFocus(0.5f, 0.5f))

        val coordinator = streaming()
        assertTrue(coordinator.requestFocus(1.7f, -0.3f))
    }
}
