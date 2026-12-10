package com.scope.scanner.scan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** CAMERA 权限三态判定（计划书 §5.4）。 */
class CameraPermissionPolicyTest {

    @Test
    fun `granted wins regardless of rationale`() {
        assertEquals(
            CameraPermissionState.GRANTED,
            CameraPermissionPolicy.resolve(granted = true, showRationale = false, requestedBefore = false),
        )
        assertEquals(
            CameraPermissionState.GRANTED,
            CameraPermissionPolicy.resolve(granted = true, showRationale = true, requestedBefore = true),
        )
    }

    @Test
    fun `not asked yet is unknown`() {
        assertEquals(
            CameraPermissionState.UNKNOWN,
            CameraPermissionPolicy.resolve(granted = false, showRationale = false, requestedBefore = false),
        )
    }

    @Test
    fun `refused but rationale still shown means ask again`() {
        val state = CameraPermissionPolicy.resolve(
            granted = false,
            showRationale = true,
            requestedBefore = true,
        )
        assertEquals(CameraPermissionState.DENIED_ONCE, state)
        assertTrue(state.canRequest)
        assertFalse(state.isGranted)
    }

    @Test
    fun `refused without rationale means open settings`() {
        val state = CameraPermissionPolicy.resolve(
            granted = false,
            showRationale = false,
            requestedBefore = true,
        )
        assertEquals(CameraPermissionState.DENIED_PERMANENTLY, state)
        assertFalse(state.canRequest)
    }

    @Test
    fun `only granted unlocks the camera`() {
        CameraPermissionState.entries.forEach { state ->
            assertEquals(
                "state=$state",
                state == CameraPermissionState.GRANTED,
                state.isGranted,
            )
        }
    }
}
