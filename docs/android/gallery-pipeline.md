# 相册链路：选图 → 降采样 → 解码 → ZXing 兜底（t13）

> 实现：`android/app/src/main/java/com/scope/scanner/scan/gallery/`（引擎）+ `scan/ui/GalleryScanScreen.kt`（页面）
> 计划书依据：§5.3 相册链路 / §5.6 边界 / §10.1 单测
> 最后验证：2026-11-30（本机 Apple M1 Pro / JDK 17 / compileSdk 35 / Robolectric 4.16.1）

## 1. 链路总览

```text
GalleryScanScreen
  └── rememberLauncherForActivityResult(PickMultipleImagesContract(9))
        ├── API 33+  → PickMultipleVisualMedia（系统 Photo Picker，免存储权限）
        └── API 26–32 → ACTION_OPEN_DOCUMENT + EXTRA_ALLOW_MULTIPLE（同样免权限）
        └── 结果 List<Uri> → GalleryPicker.clamp(去重、保序、夹到 9)

GalleryScanController.scan(uris)            ← 串行，一次一张
  └── GalleryDecodeRunner（纯逻辑）
        ├── load(URI) → GalleryImageLoader.load
        │     ├── openInputStream → readBytes
        │     ├── BitmapFactory(inJustDecodeBounds) 量尺寸
        │     ├── BitmapSampling.inSampleSizeFor(长边 ≤1600)
        │     ├── BitmapFactory(inSampleSize) 真解码
        │     └── ExifTransform(1..8) → Matrix 旋转/镜像
        ├── primary  = ML Kit（复用相机链路的 BarcodeDecoder.decode(Bitmap)）
        ├── fallback = ZXing（ZxingCoreDecoder：ARGB int[] → MultiFormatReader）
        └── 每张图独立 try/catch → GalleryItemResult
GalleryReport（与所选等长、同序）→ UI 逐行渲染
```

## 2. 参数（与计划书 §5.3 表格逐项对应）

| 项 | 取值 | 代码位置 |
|---|---|---|
| 多选上限 | 9 张 | `GalleryPicker.MAX_ITEMS` |
| 选图路由 | API 33+ Photo Picker；26–32 `ACTION_OPEN_DOCUMENT` | `GalleryPicker.routeFor()` / `PickMultipleImagesContract` |
| 存储权限 | **不申请**（只读用户选中的 URI） | `AndroidManifest.xml` 仍然只有 CAMERA + INTERNET |
| 降采样 | 长边 ≤1600 px，`inSampleSize` 取 2 的幂 | `BitmapSampling.inSampleSizeFor()` |
| 旋转 | EXIF 1..8 → 旋转 0/90/180/270 + 镜像 | `ExifTransform.forOrientation()` |
| 主解码 | ML Kit bundled（复用 t12 的 `BarcodeDecoder.decode(Bitmap)`） | `GalleryScanController.forContext()` |
| 兜底 | ZXing `com.google.zxing:core:3.5.4`（纯 Java，无 native） | `ZxingCoreDecoder` / `ZxingBitmapDecoder` |
| 多选处理 | 串行解，每张独立结果行 | `GalleryDecodeRunner` |
| 失败文案 | 「未识别到二维码」/「图片无法读取」+ 换一张 / 用相机扫 | `GalleryScanScreen` |

## 3. 文件职责

| 文件 | 职责 | 能否 JVM 单测 |
|---|---|---|
| `GalleryPicker.kt` | SDK 路由、去重夹取、结果行标题 | ✅（Robolectric 提供 Uri） |
| `PickMultipleImagesContract.kt` | 两条选图路径的 Intent 拼装与解析 | 需 instrumentation |
| `BitmapSampling.kt` | 2 的幂降采样算术 | ✅ |
| `ExifTransform.kt` | EXIF 8 方向 → 旋转变换 | ✅ |
| `GalleryImageLoader.kt` | 两段式解码 + EXIF 摆正 | ✅ Robolectric |
| `ZxingCoreDecoder.kt` | ARGB int[] → 条码（纯 JVM） | ✅（真二维码往返） |
| `ZxingBitmapDecoder.kt` | Bitmap → int[] → 上面的核心 | 需 Robolectric |
| `GalleryReport.kt` | 结果模型 + `GalleryDecodeRunner` 编排 | ✅ |
| `GalleryScanController.kt` | URI → Bitmap → 解码 → 状态流 | ✅ Robolectric（注入假解码器） |
| `ui/GalleryScanScreen.kt` | 选图按钮 / 3×3 状态格 / 结果行 / 失败出口 | ❌ |

## 4. 选图：两条路径，都不申请权限

| 系统 | 路径 | 为什么 |
|---|---|---|
| Android 13+（API 33+） | `PickMultipleVisualMedia(9)` | 系统 Photo Picker，进程只拿到选中项的读权限 |
| Android 8–12（API 26–32） | `ACTION_OPEN_DOCUMENT` + `EXTRA_ALLOW_MULTIPLE` | Storage Access Framework，同样按项授权 |

`PickMultipleImagesContract` 把差异收在一个 `ActivityResultContract<Unit, List<Uri>>` 里，两种路径的返回值统一成
「去重 + 保序 + 夹到上限」的 `List<Uri>`，UI 不感知系统版本。

## 5. 降采样：两段式解码

```text
第 1 趟 inJustDecodeBounds = true  →  outWidth/outHeight（不分配像素内存）
第 2 趟 inSampleSize = 2^k        →  真正解码
```

- `inSampleSize` 只接受 2 的幂（其他值会被向下取整），所以这里直接给出 2 的幂；
- 计算方式是「除到 ≤ 上限」而不是「取最接近」：4000×3000 按 4 降到 1000×750，
  内存从约 48 MB 降到约 3 MB；
- 1600 的依据：二维码在 1600 长边下仍然远超 ML Kit / ZXing 的识别下限；
- 尺寸未知（0×0）直接判失败，不进 `BitmapFactory`。

## 6. EXIF：8 个方向 → 旋转 + 镜像

| EXIF | 含义 | 变换 |
|---|---|---|
| 1 | 正常 | 0° |
| 2 | 水平镜像 | 0° + flipH |
| 3 | 旋转 180° | 180° |
| 4 | 垂直镜像 | 0° + flipV |
| 5 | 转置 | 90° + flipH |
| 6 | 旋转 90° | 90° |
| 7 | 反转置 | 270° + flipH |
| 8 | 旋转 270° | 270° |

顺序固定为**先旋转、后镜像**，与 `Matrix.postRotate()` + `postScale(-1, 1)` 一致。
0 / 越界 / 没有 EXIF / 读取异常一律归一成 1（部分设备与 PNG 会返回 0，
直接透传会让非法方向值流到变换层）。

## 7. 回落与失败隔离（验收「单张失败不影响其余」）

`GalleryDecodeRunner` 对每一张图独立处理，三种结果：

| 结果 | 触发条件 | UI 文案 |
|---|---|---|
| `Decoded(result, PRIMARY)` | ML Kit 解出码 | 展示内容 + 格式 + 「ML Kit · N ms」+ 打开 |
| `Decoded(result, FALLBACK)` | ML Kit 没解出 → ZXing 解出 | 同上，标注「ZXing 兜底」 |
| `NotFound` | 两个解码器都没解出 | 「未识别到二维码」+ 换一张 / 用相机扫 |
| `Unreadable(reason)` | 读文件失败 / 解码失败（含部分 HEIC） | 「图片无法读取」+ 换一张 / 用相机扫 |

另外两条硬规则：

- **主解码器解出就不跑兜底**（省一次 ZXing 的耗时，单测里有 `fallbackCalls == 0` 断言）；
- **不吞取消**：`CancellationException` 一律重新抛出，离开页面能立刻停。

## 8. 测试（38 用例 / 7 类）

```bash
source android/toolchain.env.sh
cd android
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.scan.gallery.*'
```

| 测试类 | 覆盖 |
|---|---|
| `BitmapSamplingTest` | 2 的幂、≤1600 保证、竖构图、未知尺寸、非法上限 |
| `ExifTransformTest` | 8 个方向全表、90/270 交换宽高、未知方向回落 |
| `GalleryPickerTest` | SDK 路由（32/33 边界）、去重夹取、结果行标题、非法上限 |
| `ZxingCoreDecoderTest` | **真二维码 / Code128 往返**（ZXing 画 → 我们解）、空白图、非法输入、格式名归一 |
| `GalleryDecodeRunnerTest` | 坏图 + 缺码 + 主解码器抛异常三者混排、顺序与张数不变、兜底生效、主命中不跑兜底、取消透传 |
| `GalleryImageLoaderTest` | 真 PNG 解码、空/坏字节不崩、无 EXIF 归一、identity 直返、90° 交换宽高 |
| `GalleryScanControllerTest` | 状态流 Idle→Working→Done、逐行结果、去重夹取、reset/close |

本机实测：`292 tests / 0 failed`（全模块），其中相册 7 类 `38 tests / 0 failed`。

## 9. 依赖与体积

- `com.google.zxing:core:3.5.4`：纯 Java（无 native、无资源），解码能力覆盖 QR / Aztec / PDF417 /
  DataMatrix / Code128 / Code39 / Code93 / Codabar / ITF / EAN / UPC；
- 相机链路已有的 ML Kit bundled 复用，不新增模型；APK 实测 22,383,109 B（含其它任务新增依赖），
  仍只有 `arm64-v8a`，3 个 mlkit tflite + `libbarhopper_v3.so` 在位；
- 相册不申请任何存储权限：`AndroidManifest.xml` 依旧只有 CAMERA + INTERNET（+ AndroidX signature 级自用权限）。

## 10. 下游接线（t14 / t17）

t14 的 `ui/screens/GalleryScreen.kt` 目前是占位（三列网格 + 禁用按钮）。接真实实现只需要三行：

```kotlin
val context = LocalContext.current
val controller = remember { GalleryScanController.forContext(context) }
DisposableEffect(controller) { onDispose { controller.close() } }

GalleryScanScreen(
    controller = controller,
    onOpenResult = actions.onScanHit,                              // 结果进结果页
    onUseCamera = { actions.navigate(ScopeDestination.SCAN) },      // 失败出口
)
```

`ScanResult` 契约未改：相册结果同样是 `source = GALLERY`、`format` 保留原值、`url` 仅 http(s)。

## 11. 已知边界

- **HEIC** 取决于系统解码器（API 28+ 一般可用）；解不出来时按「图片无法读取」处理，不崩；
- **缩略图**：本页用 3×3 状态格（命中/失败/未选）表达结果，不加载整图缩略图；
  真正要缩略图时用 `GalleryImageLoader.load` 拿到的 Bitmap（已降采样）缓存即可；
- **真机行为**（Photo Picker 的系统 UI、HEIC 支持）属计划书 §10.2 仪器测试，
  本机只能覆盖到「Intent 拼装 + 解码 + 失败隔离」这一层；
- **一屏多码**：与相机链路一致，取面积最大者；「检测到 N 个」文案仍受限于 `ScanResult` 无计数字段。
