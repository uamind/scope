package com.scope.scanner.data

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 隐私边界的**源码**断言（计划书 §8.2）：数据层不碰图像、相册、剪贴板、位置、设备标识。
 *
 * 这条测试故意读源码：新增的 data 层文件一旦引入被禁 API 就会红，评审时不用靠人肉记忆。
 *
 * 注意口径（评审 R6）：本类只读 **源码** 清单 `app/src/main/AndroidManifest.xml` 与 data/ 源码，
 * 证明的是「我们自己没有声明多余权限」，**不是**「APK 里只有两条权限」——合并清单实际是 4 条
 * （CAMERA / INTERNET + AndroidX signature 自用 + ML Kit datatransport 的 ACCESS_NETWORK_STATE）。
 * APK 级闸门在 `android/scripts/verify_apk.sh` 的权限白名单断言里，两者不互相替代。
 */
class DataPrivacyTest {

    @Test
    fun dataLayerNeverReferencesImagesOrClipboard() {
        val directory = repoDirectory("android/app/src/main/java/com/scope/scanner/data")
        val sources = directory.listFiles { file -> file.isFile && file.extension == "kt" }
            ?.sortedBy { it.name }
            ?: emptyList()

        assertTrue("找不到 data 源码：" + directory.absolutePath, sources.isNotEmpty())
        val forbidden = listOf(
            "ClipboardManager",
            "ClipData",
            "android.graphics",
            "Bitmap",
            "ImageDecoder",
            "MediaStore",
            "ContentResolver",
            "READ_EXTERNAL_STORAGE",
            "WRITE_EXTERNAL_STORAGE",
            "READ_MEDIA_IMAGES",
            "LocationManager",
            "TelephonyManager",
            "AdvertisingIdClient",
        )
        sources.forEach { source ->
            val text = source.readText()
            forbidden.forEach { token ->
                assertFalse(
                    source.name + " 不应引用 " + token + "（§8.2 不采集图像/剪贴板/设备标识）",
                    text.contains(token),
                )
            }
        }
    }

    /**
     * 源码清单只声明 CAMERA + INTERNET，且不含被禁权限。
     *
     * 只覆盖 `src/main/AndroidManifest.xml`：合并清单（4 条）由 `verify_apk.sh` 断言，
     * 别把这条测试当成「APK 只有两条权限」的证据（评审 R6）。
     */
    @Test
    fun sourceManifestDeclaresNoForbiddenPermission() {
        val manifest = repoFile("android/app/src/main/AndroidManifest.xml")
        assertTrue("找不到 AndroidManifest：" + manifest.absolutePath, manifest.isFile)
        val text = manifest.readText()

        assertTrue(text.contains("android.permission.CAMERA"))
        assertTrue(text.contains("android.permission.INTERNET"))
        listOf(
            "READ_EXTERNAL_STORAGE",
            "WRITE_EXTERNAL_STORAGE",
            "READ_MEDIA_IMAGES",
            "READ_CLIPBOARD",
            "READ_CONTACTS",
            "ACCESS_FINE_LOCATION",
            "RECORD_AUDIO",
        ).forEach { permission ->
            assertFalse("AndroidManifest 不应声明 " + permission, text.contains(permission))
        }
    }

    private fun repoDirectory(relative: String): File {
        var current: File? = File(".").absoluteFile
        while (current != null) {
            val candidate = File(current, relative)
            if (candidate.isDirectory) return candidate
            current = current.parentFile
        }
        return File(relative).absoluteFile
    }

    private fun repoFile(relative: String): File {
        var current: File? = File(".").absoluteFile
        while (current != null) {
            val candidate = File(current, relative)
            if (candidate.isFile) return candidate
            current = current.parentFile
        }
        return File(relative).absoluteFile
    }
}
