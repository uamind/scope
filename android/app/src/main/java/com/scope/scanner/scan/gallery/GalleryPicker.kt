package com.scope.scanner.scan.gallery

import android.content.Intent
import android.net.Uri
import androidx.activity.result.contract.ActivityResultContract
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts.PickVisualMedia
import android.content.Context

/**
 * 相册多选的路由规则（计划书 §5.3「选图」）。
 *
 * - Android 13（API 33）及以上：Photo Picker（`PickMultipleVisualMedia`），**不需要任何存储权限**；
 * - API 26–32：回退 `ACTION_OPEN_DOCUMENT` + `EXTRA_ALLOW_MULTIPLE`（同样不需要读存储权限，
 *   只拿到用户挑中的那几个 URI 的临时读权限）。
 *
 * 这里只放**纯逻辑**（选哪个分支、上限夹取），Android 的 Intent 拼装在 [PickMultipleImagesContract]，
 * 这样"到底走哪条路、最多几张"能在 JVM 单测里断言，不用起 Activity。
 */
object GalleryPicker {

    /** 一次最多 9 张（计划书 §5.3）。 */
    const val MAX_ITEMS: Int = 9

    /** Photo Picker 支持的最低 API。 */
    const val PHOTO_PICKER_MIN_SDK: Int = 33

    /** 选图走哪条路。 */
    enum class Route {
        /** `PickMultipleVisualMedia`（API 33+，系统相册缩略图，免权限）。 */
        PHOTO_PICKER,

        /** `ACTION_OPEN_DOCUMENT` + 多选（API 26–32）。 */
        OPEN_DOCUMENT,
    }

    /** 按系统版本选路由。 */
    fun routeFor(sdkInt: Int): Route =
        if (sdkInt >= PHOTO_PICKER_MIN_SDK) Route.PHOTO_PICKER else Route.OPEN_DOCUMENT

    /** 把一次选择结果夹到上限（个别文件管理器会无视 `EXTRA_ALLOW_MULTIPLE` 或返回更多）。 */
    fun clamp(uris: List<Uri>, maxItems: Int = MAX_ITEMS): List<Uri> {
        require(maxItems >= 1) { "maxItems 至少 1: $maxItems" }
        return uris.filterNotNull().distinct().take(maxItems)
    }

    /** 主键：同一张图被重复选中时只解一次。 */
    fun keyOf(uri: Uri): String = uri.toString()

    /** 结果行标题：优先文件名，取不到就按序号（UI 不显示完整 URI，太长）。 */
    fun labelOf(uri: Uri, index: Int): String {
        val segment = uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
        return segment?.let { "第 ${index + 1} 张 · $it" } ?: "第 ${index + 1} 张"
    }
}

/**
 * 相册多选 Contract：显式分成两条路径，而不是只依赖 AndroidX 的内部回落。
 *
 * - API 33+：委托给 [ActivityResultContracts.PickMultipleVisualMedia]（系统 Photo Picker）；
 * - API 26–32：自己拼 `ACTION_OPEN_DOCUMENT`，读 `ClipData` 多选结果。
 *
 * 两种路径的返回值统一成 `List<Uri>`（已夹到 [maxItems]、去重、保序），调用方不感知系统差异。
 */
class PickMultipleImagesContract(
    private val maxItems: Int = GalleryPicker.MAX_ITEMS,
) : ActivityResultContract<Unit, List<Uri>>() {

    private val photoPicker = ActivityResultContracts.PickMultipleVisualMedia(maxItems)

    override fun createIntent(context: Context, input: Unit): Intent =
        when (GalleryPicker.routeFor(android.os.Build.VERSION.SDK_INT)) {
            GalleryPicker.Route.PHOTO_PICKER ->
                photoPicker.createIntent(context, PickVisualMediaRequest(PickVisualMedia.ImageOnly))

            GalleryPicker.Route.OPEN_DOCUMENT ->
                Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "image/*"
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    // 只读：不申请任何写权限
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
        }

    override fun parseResult(resultCode: Int, intent: Intent?): List<Uri> {
        if (intent == null) return emptyList()
        return when (GalleryPicker.routeFor(android.os.Build.VERSION.SDK_INT)) {
            GalleryPicker.Route.PHOTO_PICKER -> GalleryPicker.clamp(photoPicker.parseResult(resultCode, intent), maxItems)

            GalleryPicker.Route.OPEN_DOCUMENT -> GalleryPicker.clamp(readOpenDocumentResult(intent), maxItems)
        }
    }

    private fun readOpenDocumentResult(intent: Intent): List<Uri> {
        val clip = intent.clipData
        if (clip != null && clip.itemCount > 0) {
            return (0 until clip.itemCount).mapNotNull { index -> clip.getItemAt(index)?.uri }
        }
        return listOfNotNull(intent.data)
    }
}
