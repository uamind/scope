# 扫码链路：CameraX + ML Kit bundled（t12）

> 实现：`android/app/src/main/java/com/scope/scanner/scan/`
> 计划书依据：§5.1 相机链路 / §5.2 状态机 / §5.4 权限降级 / §5.6 边界 / §10.1 单测
> 最后验证：2026-11-30（本机 Apple M1 Pro / JDK 17 / compileSdk 35）

## 1. 链路总览

```text
CameraController.bind(lifecycleOwner, PreviewView, scope)
  ├── Preview       → PreviewView（Compose AndroidView 包装，1:1 方形取景框）
  └── ImageAnalysis → ResolutionSelector(1280×720, 上限 1920×1080)
                      STRATEGY_KEEP_ONLY_LATEST
         │
         ▼
ImageAnalyzer.analyze(ImageProxy)
  ├── FrameThrottle 120 ms（不足则 close 后直接丢帧）
  ├── RoiMath.centerSquare(短边 × 70%，偶数对齐)
  ├── Nv21Crop.crop(YUV_420_888 → NV21，只搬 ROI 那 25 万像素)
  │      └── 布局异常 → 回落整帧 InputImage.fromMediaImage + 结果级 ROI 过滤
  ├── InputImage.fromByteBuffer(...NV21...)
  ├── BarcodeDecoder.decode(input)        ← 与相册共用同一个接口
  ├── BarcodeSelector.largest(ROI 内面积最大者)
  └── ScanCoordinator.onCandidate(barcode, elapsedMs)
         └── ScanDebouncer 连续 2 帧同内容 → Found
```

命中后：`ScanCoordinator` 进 `Found`，页面冻结分析（`CameraController.pauseAnalysis()`）、
haptic + 提示音，并把结果交结果页；`Opening → Done` 由 t17 驱动。

## 2. 参数（与计划书 §5.1 表格逐项对应）

| 项 | 取值 | 代码位置 |
|---|---|---|
| 分析分辨率 | 首选 1280×720，上限 1920×1080 | `ScanConfig.target*/max*` + `CameraController.resolutionSelector()` |
| 背压 | `STRATEGY_KEEP_ONLY_LATEST` | `CameraController.bindUseCases()` |
| 帧节流 | 最短 120 ms（≈8 fps） | `ScanConfig.frameIntervalMs` / `FrameThrottle` |
| ROI | 中心正方形，边长 = 短边 × 0.70 | `ScanConfig.roiRatio` / `RoiMath.centerSquare()` |
| 去抖 | 同内容连续 2 帧 | `ScanConfig.debounceFrames` / `ScanDebouncer` |
| 超时提示 | 20 s 无命中 | `ScanConfig.hintTimeoutMs` / `ScanCoordinator.onTick()` |
| 手电筒 | `CameraControl.enableTorch`，随生命周期关灯 | `CameraController.collectUserIntents()` |
| 对焦 | 点按 → `startFocusAndMetering`（AF+AE，3 s 自动取消） | `CameraController.focusAt()` |

720p 时 ROI 是 **504×504 = 25.4 万像素**（整帧 92.2 万，少解码 73%），边长与偏移都取偶数，
保证 YUV 4:2:0 的色度块不错位。

## 3. 文件职责

| 文件 | 职责 | 能否 JVM 单测 |
|---|---|---|
| `ScanConfig.kt` | 全部可调参数 + 构造期校验 | ✅ |
| `ScanUiState.kt` | 状态 / 提示原因 / 错误分类 / `FocusPoint` | ✅ |
| `ScanCoordinator.kt` | 唯一状态源（`StateFlow`），时间由调用方注入 | ✅ |
| `FrameThrottle.kt` | 120 ms 节流窗口 | ✅ |
| `ScanDebouncer.kt` | 连续 N 帧同内容去抖 | ✅ |
| `RoiMath.kt` | 中心正方形几何 | ✅ |
| `Nv21Crop.kt` | YUV_420_888 → NV21 裁剪 | ✅（合成 plane） |
| `DecodedBarcode.kt` | 解码结果模型 + http(s) 判定 + 多码取最大 | ✅ |
| `CameraPermissionState.kt` | 权限三态 + 判定纯函数 | ✅ |
| `BarcodeDecoder.kt` | 解码接口（相机/相册共用） | 接口 |
| `MlKitBarcodeDecoder.kt` | ML Kit bundled 实现 + Task→挂起桥接 | ❌ 需真机/仪器 |
| `ImageAnalyzer.kt` | 帧 → ROI → 解码 → 投递 | ❌ 需相机 |
| `CameraController.kt` | CameraX 绑定、手电筒、对焦、错误分类 | ❌ 需相机 |
| `CameraPermission.kt` | 权限/硬件读数的 Android 侧 | ❌ |
| `ui/CameraScanScreen.kt` | 预览 + 取景框 + 权限三分支 + 结果卡 | ❌ |

## 4. 状态机

```text
Idle ──onPermissionResolved(GRANTED)──▶ Previewing ──onAnalysisStarted──▶ Analyzing
 ▲                                          │                              │
 │                                          │                              ├─ 2 帧命中 ──▶ Found
 │                                          │                              └─ onTick 超时 ──▶ Hints
 │                                          └─ onPause ──▶ Idle
 └──────────── Error（相机占用 / 禁用 / 打开失败 / 连续解码异常）
Found ──onOpenRequested──▶ Opening ──onOpenFinished──▶ Done
                         └──onOpenCancelled──▶ Found
```

几条写死的规则：

- **权限与硬件不是 Error**：它们是 `permission` / `hasCamera` 两条独立 flow（前置条件），
  避免"权限被拒"出现两份状态互相打架。
- **Found 之后不再响应候选帧**：画面冻结，用户做决定；`reset()` 才回到 `Previewing`。
- **单帧解码异常不打断扫码**：连续 `decodeFailureThreshold`（默认 5）帧异常才进 `Error`。
- **时间不自己走**：`onTick(nowMs)` 由 UI 每秒推一次，单测用假时钟推进 20 s，不睡线程。
- **onPause 关灯**：离页必须关手电筒，否则后台亮着。

## 5. ROI 的两种实现

| 模式 | 做法 | 代价 | 何时使用 |
|---|---|---|---|
| `PIXEL_CROP`（默认） | YUV_420_888 三块 plane 按 stride 裁出中心正方形，重排 NV21 送 `InputImage.fromByteBuffer` | 每帧约 381 KB 拷贝（缓冲复用） | 常规设备 |
| `FULL_FRAME_FILTER` | 整帧 `fromMediaImage`，再按"包围盒中心落在中心正方形内"过滤结果 | 解码面积不变 | plane 布局异常（`yPixelStride != 1`）时自动回落 |

两个实现细节值得记住：

1. **交错色度不能用 offset+1 读 V**。`Image.Plane.getBuffer()` 已经定位到该 plane 的首字节，
   U/V 共用底层内存时两边都用 `row*rowStride + col*pixelStride`（CameraX 自己的 YUV→RGB 也这么读）。
2. **正方形 ROI 绕中心旋转不变**，所以整帧路径的结果过滤既可用原始尺寸也可用旋转后交换的尺寸；
   像素裁剪路径**不能**再做一次结果过滤（解码器看到的已经是 ROI，再按 70% 过滤会把边缘的码丢掉）。

## 6. 解码接口复用（相册）

`BarcodeDecoder` 两个入口，产出同一种 `DecodedBarcode`：

```kotlin
suspend fun decode(image: InputImage): List<DecodedBarcode>   // 相机（已裁 ROI）
suspend fun decode(bitmap: Bitmap): List<DecodedBarcode>      // 相册（t13）
```

相册侧只需要"降采样 + EXIF 旋转后的 Bitmap"，不用知道 CameraX 存在；
`DecodedBarcode.toScanResult(source = ScanSource.GALLERY, elapsedMs)` 与相机走同一套映射，
`ScanResult` 契约（t5）不需要任何改动。

## 7. 权限三态（计划书 §5.4）

| 状态 | 判定 | 页面行为 |
|---|---|---|
| `UNKNOWN` | 未请求过 | 进页面即弹系统框（前置一行品牌说明） |
| `GRANTED` | `checkSelfPermission == GRANTED` | 绑相机 |
| `DENIED_ONCE` | 已请求过 + `shouldShowRequestPermissionRationale` 为 true | 提示 +「再试一次」+ 相册 |
| `DENIED_PERMANENTLY` | 已请求过 + rationale 为 false | 「去设置」`ACTION_APPLICATION_DETAILS_SETTINGS` + 相册 |

判定逻辑是纯函数 `CameraPermissionPolicy.resolve(granted, showRationale, requestedBefore)`，四组输入都有单测。
已知边界：少数 ROM 首次拒绝后 rationale 直接返回 false，会被判成"永久拒绝"，
所以 UI 在 `DENIED_PERMANENTLY` 下仍保留「再试一次」（系统不允许时请求会被立即回调拒绝）。

无相机硬件（`FEATURE_CAMERA_ANY` 为 false）时扫码 CTA 隐藏，只留相册与手输。

## 8. 命中反馈不需要 VIBRATE

计划书要求「命中：冻结预览 + 震动 50 ms + 短提示音」，但隐私 DoD 写死"权限只有 CAMERA + INTERNET"。
因此：

- 震动用 Compose 的 `LocalHapticFeedback.performHapticFeedback(LongPress)`（View 级 haptic，零权限）；
- 音效用 `ToneGenerator(STREAM_MUSIC, 70)` 播 90 ms（同样零权限），离开页面 `release()`。

## 9. 依赖与「不引入 GMS」

用 `com.google.mlkit:barcode-scanning:17.3.0`（**standalone / bundled** 变体），证据在看 AAR 内部：

```text
barcode-scanning-17.3.0.aar
├── assets/mlkit_barcode_models/barcode_ssd_mobilenet_v1_dmp25_quant.tflite
├── assets/mlkit_barcode_models/oned_auto_regressor_mobile.tflite
├── assets/mlkit_barcode_models/oned_feature_extractor_mobile.tflite
└── jni/arm64-v8a/libbarhopper_v3.so
```

模型与 native 解码器**随 APK 分发**，不需要 Play 商店下载模型 —— 这是"无 GMS 设备可用"
（华为/鸿蒙，计划书 §10.3）的判据。

它的 POM 会传递 `com.google.android.gms:play-services-mlkit-barcode-scanning`、
`play-services-basement/base/tasks`、`firebase-annotations/components`：这些是**纯代码库**
（扫描器实现与工具类），不是需要安装 Play 服务的运行时，也没有让 APK 依赖 `play-services-base`
提供的任何"在线能力"。真正会被这条验收拦下的是 unbundled 变体
`com.google.android.gms:play-services-mlkit-barcode-scanning`（模型走 GMS 下载）——本项目**没有**用它。

核验命令：

```bash
cd android
./gradlew :app:dependencies --configuration debugRuntimeClasspath | grep -E 'mlkit|play-services'
# 产物侧：模型与 so 必须在 APK 里
unzip -l app/build/outputs/apk/debug/app-debug.apk | grep -E 'mlkit_barcode_models|libbarhopper'
```

### 9.1 本机实测（2026-11-30，app-debug.apk 20,861,959 B）

```text
lib/arm64-v8a/libbarhopper_v3.so                                          4,946,720
assets/mlkit_barcode_models/barcode_ssd_mobilenet_v1_dmp25_quant.tflite    390,456
assets/mlkit_barcode_models/oned_auto_regressor_mobile.tflite             213,880
assets/mlkit_barcode_models/oned_feature_extractor_mobile.tflite          276,552
```

模型与 native 解码器都在 APK 内，安装后即可离线扫码（不下载、不联网）。

### 9.2 透明记录：ML Kit 带进来的清单增量

`aapt2 dump badging` 的权限列表（debug 包）：

| 权限 | 来源 |
|---|---|
| `android.permission.CAMERA` | 本项目声明（`AndroidManifest.xml`） |
| `android.permission.INTERNET` | 本项目声明 |
| `com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` | AndroidX core 注入，signature 级自用 |
| `android.permission.ACCESS_NETWORK_STATE` | **ML Kit 传递依赖** `com.google.android.datatransport:transport-backend-cct:2.3.3` 注入（普通权限，安装即授予；本项目代码没有用 `ConnectivityManager`） |

合并清单里由库贡献的组件（不是本项目的类）：`mlkitinitprovider`、Firebase `ComponentRegistrar` 元数据、
datatransport 的 `TransportBackendDiscovery` / `JobInfoSchedulerService` / `AlarmManagerSchedulerBroadcastReceiver`、
play-services-base 的 `GoogleApiActivity` 与 `com.google.android.gms.version` 元数据。

**待决策（不擅自改 t5 的边界文件）**：`ACCESS_NETWORK_STATE` 不在计划书 DoD「隐私清单仅 CAMERA + INTERNET」里。三条路：

1. **接受 + 在隐私清单注明来源**（推荐）：ML Kit 的遥测默认不开启（我们没有设置 `MLKitLoggingOptions`），
   本 App 不解码上传、不采集；
2. 在 `AndroidManifest.xml` 用 `<uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" tools:node="remove"/>` 剥掉：
   正常使用不触发上报，一旦 transport 尝试上报会在内部 `SecurityException`（有 try/catch，但属未验证路径）；
3. Gradle `exclude group: "com.google.android.datatransport"`：ML Kit 初始化会 `NoClassDefFoundError`，**不建议**。

无 GMS 设备（华为 / 鸿蒙）上的真机验证仍属计划书 §10.3 真机矩阵，本机（无设备）无法覆盖；
本机能证明的是「模型与 native 随包、不依赖下载」这一必要条件。

## 10. 测试

```bash
source android/toolchain.env.sh
cd android
./gradlew :app:testDebugUnitTest          # 本任务新增 7 个测试类
```

| 测试类 | 覆盖 |
|---|---|
| `FrameThrottleTest` | 120 ms 窗口、边界、丢帧不推窗口、reset、0/-1 |
| `ScanDebouncerTest` | 连续 2 帧、内容变化重数、半张码换码制、空帧清零、reset |
| `RoiMathTest` | 1280×720→504、奇数尺寸偶数对齐、竖屏旋转不变、微缩帧夹取、中心判定、面积比 |
| `Nv21CropTest` | 交错色度逐字节、平面色度、缓冲复用、异常布局、越界/奇数偏移抛错 |
| `DecodedBarcodeTest` | 契约映射、相册来源、只认 http(s)、多码取最大、无包围盒、空内容 |
| `CameraPermissionPolicyTest` | 三态四组输入 + `canRequest/isGranted` |
| `ScanCoordinatorTest` | 权限、去抖、Found 冻结、超时两种提示、迟到命中恢复、错误与重试、无硬件、打开/取消/reset、暂停恢复、手电筒、对焦 |

仪器测试（相机真机行为、`ScanCoordinatorTest` 的相册链路版本）按计划书 §10.2 留给 CI/真机矩阵。

## 11. 已知边界

- **取景框是 1:1 方形**：预览用 `FILL_CENTER` 铺满方形视口，屏幕上画的 70% 方框与真实解码 ROI 一一对应；
  如果下游把预览改成全屏/其它比例，框与 ROI 的对应关系就会失真（ROI 仍是图像中心正方形，只是视觉引导不准）。
- **缩略图**：命中时把 ROI 那一帧编成 JPEG 存在 `ImageAnalyzer.takeSnapshot()`（内存上限 1 张）；
  但 `ScanResult`（t5 契约）没有缩略图字段，结果页要用缩略图需要 t17 先扩契约，本任务不擅自改。
- **一屏多码**只取面积最大者；"检测到 N 个"的文案同样受限于 `ScanResult` 无计数字段。
- **解码器是单实例串行语义**：一个 `MlKitBarcodeDecoder` 内部只有一个 ML Kit client，
  相机线程与相册线程不要并发喂同一个实例（相册按计划书 §5.3 是串行解码，天然满足）。
- **2D 码识别是 bundled 模型的固定能力**，不联网、不上传任何帧。
