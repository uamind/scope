package com.scope.scanner.scan

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat

/**
 * CAMERA 权限与相机硬件的 Android 侧读数（判定逻辑本身在纯函数 [CameraPermissionPolicy] 里）。
 *
 * 只读不申请：请求动作由 UI 的 `rememberLauncherForActivityResult` 发起，
 * 这样权限弹窗的时机（进页面 / 点按钮）由页面决定，不在工具类里偷偷弹。
 */
object CameraPermission {

    /** 当前权限三态。 */
    fun stateOf(context: Context, activity: Activity?, requestedBefore: Boolean): CameraPermissionState {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
            PackageManager.PERMISSION_GRANTED
        val showRationale = activity != null &&
            ActivityCompat.shouldShowRequestPermissionRationale(activity, Manifest.permission.CAMERA)
        return CameraPermissionPolicy.resolve(
            granted = granted,
            showRationale = showRationale,
            requestedBefore = requestedBefore,
        )
    }

    /** 是否有任何相机硬件（模拟器 / 少数无相机机型为 false）。 */
    fun hasCameraHardware(context: Context): Boolean =
        context.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)

    /** 跳应用详情页（拒绝且不再询问时的唯一出口）。 */
    fun openAppSettings(context: Context) {
        val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
            data = Uri.fromParts("package", context.packageName, null)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        runCatching { context.startActivity(intent) }
    }
}
