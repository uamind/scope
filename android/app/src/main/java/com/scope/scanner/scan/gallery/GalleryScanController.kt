package com.scope.scanner.scan.gallery

import android.content.Context
import android.graphics.Bitmap
import android.net.Uri
import com.scope.scanner.scan.BarcodeDecoder
import com.scope.scanner.scan.MlKitBarcodeDecoder
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** 相册页的状态（与相机页的 [com.scope.scanner.scan.ScanUiState] 分开：流程完全不同）。 */
sealed interface GalleryUiState {

    /** 还没选图。 */
    data object Idle : GalleryUiState

    /** 正在逐张解码。 */
    data class Working(val total: Int) : GalleryUiState

    /** 解完了；[report] 与所选张数等长、同序。 */
    data class Done(val report: GalleryReport) : GalleryUiState
}

/**
 * 相册扫码控制器：选中的 URI → 逐张 加载/解码/回落 → [GalleryReport]。
 *
 * 与 [GalleryDecodeRunner] 的分工：runner 是纯编排（可单测），本类只做 Android 侧接线
 * （URI → Bitmap、ML Kit 主解码、ZXing 兜底）并把结果摊成 [GalleryUiState]。
 *
 * 依赖注入的三个点是刻意留的：`load` / `primary` / `fallback` 都能在测试里替换，
 * 所以"某张图读不出来不影响其余"这条验收可以在 JVM 上验证，不需要真机相册。
 */
class GalleryScanController(
    private val load: suspend (GalleryInput) -> Bitmap?,
    private val primary: BitmapBarcodeDecoder,
    private val fallback: BitmapBarcodeDecoder = ZxingBitmapDecoder(),
    private val maxItems: Int = GalleryPicker.MAX_ITEMS,
    private val onClose: (() -> Unit)? = null,
) {
    private val _state = MutableStateFlow<GalleryUiState>(GalleryUiState.Idle)

    /** 当前状态，UI 只读。 */
    val state: StateFlow<GalleryUiState> = _state.asStateFlow()

    private val gate = Mutex()

    private val runner = GalleryDecodeRunner<Bitmap>(
        load = load,
        primary = { bitmap -> primary.decode(bitmap) },
        fallback = { bitmap -> fallback.decode(bitmap) },
    )

    /**
     * 逐张解码一次选择结果。
     *
     * - 去重 + 夹到 [maxItems]（后到的多余图直接丢弃，UI 的「已选 N 张」以这里为准）；
     * - 正在跑的时候再次调用会被忽略（连点两次「识别」不会叠两次解码）；
     * - 空选择直接回 [GalleryUiState.Idle]。
     */
    suspend fun scan(uris: List<Uri>) {
        val picked = GalleryPicker.clamp(uris, maxItems)
        if (picked.isEmpty()) {
            _state.value = GalleryUiState.Idle
            return
        }
        if (!gate.tryLock()) return
        try {
            _state.value = GalleryUiState.Working(total = picked.size)
            val inputs = picked.mapIndexed { index, uri ->
                GalleryInput(
                    id = GalleryPicker.keyOf(uri),
                    label = GalleryPicker.labelOf(uri, index),
                )
            }
            _state.value = GalleryUiState.Done(runner.run(inputs))
        } finally {
            gate.unlock()
        }
    }

    /** 回到未选图状态（重选 / 离页）。 */
    fun reset() {
        _state.value = GalleryUiState.Idle
    }

    /** 释放主解码器（ML Kit client）。 */
    fun close() {
        onClose?.invoke()
    }

    companion object {
        /** 生产接线：内容解析 + bundled ML Kit 主解码 + ZXing 兜底。 */
        fun forContext(
            context: Context,
            decoder: BarcodeDecoder = MlKitBarcodeDecoder(),
            loader: GalleryImageLoader = GalleryImageLoader(),
            fallback: BitmapBarcodeDecoder = ZxingBitmapDecoder(),
        ): GalleryScanController = GalleryScanController(
            load = { input -> loader.load(context, Uri.parse(input.id)) },
            primary = decoder.asBitmapDecoder(),
            fallback = fallback,
            onClose = { decoder.close() },
        )
    }
}
