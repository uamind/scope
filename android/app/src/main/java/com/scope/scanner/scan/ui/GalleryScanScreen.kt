package com.scope.scanner.scan.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.gallery.GalleryDecoderKind
import com.scope.scanner.scan.gallery.GalleryItemResult
import com.scope.scanner.scan.gallery.GalleryOutcome
import com.scope.scanner.scan.gallery.GalleryPicker
import com.scope.scanner.scan.gallery.GalleryScanController
import com.scope.scanner.scan.gallery.GalleryUiState
import com.scope.scanner.scan.gallery.PickMultipleImagesContract
import kotlinx.coroutines.launch

/**
 * 相册导入页（计划书 §7.2 页面 03 的实体，t14 的 GalleryScreen 可以直接托管本 Composable）。
 *
 * 职责：拉起系统选图（API 33+ Photo Picker / 26–32 ACTION_OPEN_DOCUMENT，**不申请存储权限**）、
 * 把选中结果逐张交给 [GalleryScanController]，并按行显示「解出的内容 / 未识别 / 图片无法读取」。
 *
 * 与相机页一致的那条边界：UI 不 import ML Kit / ZXing，解码全在控制器里。
 *
 * @param onOpenResult 结果行点「打开」；交给结果页（t17）。
 * @param onUseCamera 失败行点「用相机扫」；由导航层切到扫码页。
 */
@Composable
fun GalleryScanScreen(
    controller: GalleryScanController,
    onOpenResult: (ScanResult) -> Unit,
    onUseCamera: () -> Unit,
    modifier: Modifier = Modifier,
    maxItems: Int = GalleryPicker.MAX_ITEMS,
) {
    val state by controller.state.collectAsState()
    val scope = rememberCoroutineScope()

    val picker = rememberLauncherForActivityResult(PickMultipleImagesContract(maxItems)) { uris ->
        scope.launch { controller.scan(uris) }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = "选择二维码图片",
            style = MaterialTheme.typography.titleLarge,
        )
        Text(
            text = when (val current = state) {
                is GalleryUiState.Idle -> "一次最多 $maxItems 张 · 支持 JPG / PNG / HEIC（HEIC 取决于系统解码器）"
                is GalleryUiState.Working -> "正在识别 ${current.total} 张…"
                is GalleryUiState.Done -> "已选 ${current.report.items.size} 张 · 命中 ${current.report.decodedCount} 张"
            },
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )

        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Button(onClick = { picker.launch(Unit) }, enabled = state !is GalleryUiState.Working) {
                Text(if (state is GalleryUiState.Idle) "从相册选图" else "重新选图")
            }
            if (state is GalleryUiState.Done) {
                OutlinedButton(onClick = { controller.reset() }) { Text("清空结果") }
            }
        }

        SelectionGrid(state = state, maxItems = maxItems)

        when (val current = state) {
            is GalleryUiState.Idle -> Text(
                text = "图片只在本机解码，不上传。相册不申请存储权限：只读你选中的那几张。",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            is GalleryUiState.Working -> Text(
                text = "逐张解码中（串行，一张一张来，单张失败不影响其余）…",
                style = MaterialTheme.typography.bodySmall,
            )

            is GalleryUiState.Done -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                current.report.items.forEach { item ->
                    GalleryResultRow(
                        item = item,
                        onOpen = onOpenResult,
                        onPickAnother = { picker.launch(Unit) },
                        onUseCamera = onUseCamera,
                    )
                }
            }
        }
    }
}

/** 3×3 状态格子：无缩略图依赖，只用颜色/序号表达"这一张有没有命中"。 */
@Composable
private fun SelectionGrid(state: GalleryUiState, maxItems: Int) {
    val items = (state as? GalleryUiState.Done)?.report?.items.orEmpty()
    val selected = when (state) {
        is GalleryUiState.Working -> state.total
        is GalleryUiState.Done -> items.size
        else -> 0
    }
    val columns = 3
    val rows = (maxItems + columns - 1) / columns
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        repeat(rows) { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                repeat(columns) { column ->
                    val index = row * columns + column
                    if (index >= maxItems) {
                        Box(modifier = Modifier.weight(1f))
                    } else {
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .aspectRatio(1f)
                                .clip(RoundedCornerShape(8.dp))
                                .background(tileColor(state, items.getOrNull(index), index < selected)),
                            contentAlignment = Alignment.Center,
                        ) {
                            if (index < selected) {
                                Text(
                                    text = (index + 1).toString(),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurface,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun tileColor(state: GalleryUiState, item: GalleryItemResult?, selected: Boolean) = when {
    !selected -> MaterialTheme.colorScheme.surfaceVariant
    item == null -> MaterialTheme.colorScheme.secondaryContainer
    item.outcome is GalleryOutcome.Decoded -> MaterialTheme.colorScheme.primaryContainer
    else -> MaterialTheme.colorScheme.errorContainer
}

@Composable
private fun GalleryResultRow(
    item: GalleryItemResult,
    onOpen: (ScanResult) -> Unit,
    onPickAnother: () -> Unit,
    onUseCamera: () -> Unit,
) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(text = item.label, style = MaterialTheme.typography.labelMedium)

            when (val outcome = item.outcome) {
                is GalleryOutcome.Decoded -> {
                    Text(
                        text = outcome.result.displayText(),
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = buildString {
                            append(outcome.result.format)
                            append(" · ")
                            append(
                                when (outcome.decoder) {
                                    GalleryDecoderKind.PRIMARY -> "ML Kit"
                                    GalleryDecoderKind.FALLBACK -> "ZXing 兜底"
                                },
                            )
                            append(" · ")
                            append(item.elapsedMs)
                            append(" ms")
                            if (outcome.result.url == null) append(" · 非链接")
                        },
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = { onOpen(outcome.result) }) { Text("打开") }
                        TextButton(onClick = onPickAnother) { Text("换一张") }
                    }
                }

                is GalleryOutcome.NotFound -> {
                    Text(text = "未识别到二维码", style = MaterialTheme.typography.bodyMedium)
                    Text(
                        text = "换一张更清晰、码完整的图，或者直接用相机扫。",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = onPickAnother) { Text("换一张") }
                        TextButton(onClick = onUseCamera) { Text("用相机扫") }
                    }
                }

                is GalleryOutcome.Unreadable -> {
                    Text(text = outcome.reason, style = MaterialTheme.typography.bodyMedium)
                    Text(
                        text = "可能是文件损坏，或系统解码器不支持这个格式（部分 HEIC）。",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = onPickAnother) { Text("换一张") }
                        TextButton(onClick = onUseCamera) { Text("用相机扫") }
                    }
                }
            }
        }
    }
}
