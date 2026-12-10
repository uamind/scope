# Android 架构：分层 · 契约 · 时序

> **定位**：`android/` 的实现层总览——代码怎么分层、谁依赖谁、状态与数据在哪、时序能不能改。
> 产品判断、验收口径与里程碑不在本文：见[开发计划书](../plans/2026-11-30-scope-android-scanner-plan.md)
> §2.1（不是微信客户端）、§2.3（伪装分层）、§3（总体架构）、§4（机型数据）。
> 视觉基线：[UI 预览](../design/ui-preview/scope-scanner/index.html)（[深色全览](../design/ui-preview/scope-scanner/ui-dark.png) /
> [浅色全览](../design/ui-preview/scope-scanner/ui-light.png)）。
> **能力边界**（UA-CH / 内核 / 视口 / JS-SDK）单独成文：[known-limits.md](known-limits.md)。
> 从零构建与排错：[README.md](README.md)。工具链矩阵：[toolchain.md](toolchain.md)。

状态戳：**2026-11-30**。t15 / t16 / t17 / t19 仍在收尾，本文按「已进树的代码」描述，
尚未接线的部分在 §9 的落地表里标明，不靠想象补齐。

---

## 1. 分层与依赖方向

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 装配根（唯一 new Android 对象的地方）                                   │
│   app/ScopeGraph（进程级单例）· app/AndroidScopePorts（端口实现）        │
│   ScopeApp 持有 → ScopeRoot 取用：SettingsStore / SpecRepository / 记录  │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ 注入 ScopePorts（单测 / @Preview 换内存实现）
┌───────────────────────────────┴──────────────────────────────────────┐
│ UI 层（main 线程）                                                    │
│   ui/screens（六屏）  ui/components  ui/nav  ui/theme（生成物）        │
│   ui/state：ScopeViewModel（唯一状态源）+ ScopePorts（设置/记录/规格端口）│
└───────────────────────────────▲──────────────────────────────────────┘
                                │ 只读状态 + 调 ScopeActions
┌───────────────────────────────┴──────────────────────────────────────┐
│ 领域层（纯 Kotlin，可在 JVM 直跑）                                      │
│   scan/ScanCoordinator（扫码状态机）   profile/UaComposer（UA 合成）    │
│   spec/SpecRepository（快照/更新）     browser/UrlPolicy（协议分流）     │
│   browser/WebViewHost（打开时序）      data/SettingsState（设置快照）    │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ 端口与回调注入（WebViewPort / clock / RandomSource / SpecHttpTransport）
┌───────────────────────────────┴──────────────────────────────────────┐
│ 能力层（贴 Android SDK 的适配器）                                       │
│   scan/CameraController + ImageAnalyzer + MlKitBarcodeDecoder          │
│   scan/gallery/*（Photo Picker / EXIF / 降采样 / ZXing 兜底）           │
│   browser/AndroidWebViewPort + ScopeWebView（真 WebView）              │
│   data/SettingsStore（DataStore）· data/AppDatabase（Room）             │
└───────────────────────────────▲──────────────────────────────────────┘
                                │
┌───────────────────────────────┴──────────────────────────────────────┐
│ 数据：assets/spec-seed（种子快照）· specs/<data_version>/（在线快照）    │
│       DataStore（设置）· Room `scan_record`（记录）                    │
└──────────────────────────────────────────────────────────────────────┘
```

五条硬规则，改代码前先自检：

| # | 规则 | 自查命令（在 `android/app/src/main/java/com/scope/scanner` 下跑） |
|---|---|---|
| R1 | **UI 不碰硬件**：`ui/` 不 import `androidx.camera`、不 import `browser`、不直接开文件 | `rg -n 'import androidx\.camera\|import com\.scope\.scanner\.browser' ui/` → 无输出 |
| R2 | **领域核心保持纯 JVM**：状态机、UA 合成、manifest 解析、协议分流、WebView 时序都不 import `android.*`/`androidx.*` | 见下方命令；输出为空才算对 |
| R3 | **依赖单向**：`ui → 领域 → 数据`；反向能力通过端口/回调注入，不在领域里 new Android 对象 | `rg -n '^import (android\|androidx)\.' scan/ScanCoordinator.kt profile/UaComposer.kt browser/WebViewHost.kt` → 无输出 |
| R4 | **每个状态只有一个写入口**：UI 状态只由 `ScopeViewModel` 改，扫码状态只由 `ScanCoordinator` 改，设置只由 `SettingsStore` 落盘 | 见 §6 |
| R5 | **UI 只经端口访问 Android**：`ui/` 不 import `SettingsStore` / `SpecRepository` / `AppDatabase` / `UaCatalog`，实现只在 `app/` | `rg -n 'import com\.scope\.scanner\.(data\.(SettingsStore\|AppDatabase\|ScanRecordStore)\|spec\.SpecRepository\|profile\.UaCatalog)' ui/` → 无输出 |

R2 的守卫命令（**出现文件名即为违规**，当前应无输出）：

```bash
cd android/app/src/main/java/com/scope/scanner
rg -l '^import (android|androidx)' \
  scan/ScanCoordinator.kt scan/ScanDebouncer.kt scan/ScanConfig.kt scan/ScanUiState.kt \
  scan/ScanResult.kt scan/ScanSource.kt scan/RoiMath.kt scan/FrameThrottle.kt scan/Nv21Crop.kt \
  profile/UaComposer.kt profile/UaCatalog.kt profile/UaJson.kt \
  spec/SpecRepository.kt spec/SpecManifestParser.kt spec/SpecDataVersion.kt \
  browser/WebViewHost.kt browser/UrlPolicy.kt browser/WebViewConfig.kt \
  data/SettingsState.kt data/ThemeMode.kt
# 期望：无输出（rg 以 exit 1 结束，是「干净」而不是报错）
```

> 这些文件能在 JVM 单测里跑完，是全部用例不需要模拟器的前提（2026-11-30 实测 367 条 / 37 类；见 §8 的测试约束）。新增文件时不要把
> `Context`、`Bitmap`、`Uri` 之类带进这些包的核心类——真需要就做成端口接口，实现放到能力层。

---

## 2. 包地图

`com.scope.scanner` 当前 92 个 main 源文件（2026-11-30 快照；t15/t16/t17/t19 合入后数量会变，分层不变），按包划分：

| 包 | 文件 | 关键类型 | 职责 | 专题文档 |
|---|---|---|---|---|
| `ui/` | 24 | `ScopeRoot`、`ScopeNavHost`、`ScopeDestination`、六屏、`ScopeViewModel`、`ScopePorts`（端口定义 + 内存实现）、`ScopeTheme` | 单 Activity 的 Compose 六屏、导航、主题、UI 状态、UI 端口 | 本文 §6/§7 |
| `scan/` | 26 | `ScanCoordinator`、`ScanConfig`、`ScanUiState`、`ImageAnalyzer`、`CameraController`、`MlKitBarcodeDecoder`、`ScanDebouncer`、`RoiMath`、`scan/gallery/*` | 相机链路、解码、去抖、ROI、相册导入 | [scan-pipeline.md](scan-pipeline.md) · [gallery-pipeline.md](gallery-pipeline.md) |
| `profile/` | 7 | `UaComposer`、`UaCatalog`、`UaSession`、`UaJson`、`RandomSource`、`BrowserMode` | 机型/壳/版本池 → UA 字符串，纯函数 | [ua-composer.md](ua-composer.md) |
| `spec/` | 14 | `SpecManifest`、`SpecManifestParser`、`SpecRepository`、`SpecSnapshot`、`SpecSignature`、`SpecHttpTransport` | manifest 契约、验签、增量下载、原子切换 | [spec-manifest.md](spec-manifest.md) · [spec-repository.md](spec-repository.md) |
| `browser/` | 8 | `WebViewHost`、`WebViewPort`/`AndroidWebViewPort`、`WebViewConfig`、`Fingerprint`、`FingerprintScript`、`UrlPolicy`、`UrlDecision` | WebView 安全开关、UA 先设、document-start 注入、协议分流 | 本文 §4.4 + [known-limits.md](known-limits.md) |
| `data/` | 9 | `SettingsState`、`SettingsStore`、`ThemeMode`、`ScanRecord`、`ScanRecordStore`、`AppDatabase` | DataStore 设置 + Room 记录 | [storage.md](storage.md) |
| `app/` | 2 | `ScopeGraph`、`AndroidScopePorts` | **装配根**：唯一 new Android 对象的地方，把 `SettingsStore`/`SpecRepository`/`ScanRecordStore`/`UaCatalog` 接到 `ScopePorts` | 本文 §6.1 |
| 根 | 2 | `ScopeApp`、`MainActivity` | Application / 单 Activity 宿主（无业务） | — |

外加 `app/src/test/` 37 个测试类 + 2 个测试支撑类（39 个文件）、`app/src/test/resources/ua-golden.json`（UA 对拍夹具，见
[`app/src/test/resources/README.md`](../../android/app/src/test/resources/README.md)）。

---

## 3. 契约与不变量

跨模块只认表里的类型；UI 不许自己解析 URL、不许自己算 UA、不许自己读 manifest。

| 契约 | 生产方 | 消费方 | 不变量（破坏了就是 bug） |
|---|---|---|---|
| `SpecSnapshot` | `spec/SpecRepository` | `profile/UaCatalog`、`browser/Fingerprint`、UI | 不可变只读；`dataVersion` = manifest `data_version`；`kind` = SEED/REMOTE；换数据只换指针，不改旧快照 |
| `ScanResult` | `scan/`（相机）、`scan/gallery`（相册） | `ScanCoordinator`、UI、Room | `url` 只可能是 http(s)；`format` 保留 ML Kit 原值；超过 `MAX_AUTO_OPEN_CHARS` 只展示不自动打开 |
| `ScanSource` | 同上 | Room `scan_record.source` | `wire` 直接落库，**禁止改名**（历史数据兼容） |
| `ScanUiState` | `ScanCoordinator` | UI | 唯一写者是状态机；UI 只渲染，不推断 |
| `UrlDecision` | `browser/UrlPolicy` | UI、`WebViewHost` | 三分支（内置打开 / 二次确认外跳 / 只展示）；非 http(s) 绝不能进内置 WebView |
| `WebViewConfig` | `browser/WebViewConfig` | `WebViewHost` | `violations()` 非空即拒绝打开（不静默降级） |
| `Fingerprint` | `browser/Fingerprint.fromModel` | `FingerprintScript` | 规范里没有的字段留 `null`（不编造）；同一 profile 两次生成逐字节一致 |
| `ScopePorts` | `ui/state/ScopePorts` | `app/AndroidScopePorts` 实现 → `ScopeViewModel` | 设置/记录的 `update` 是**乐观写**（同步返回、内部异步落盘、不抛异常）；`ScopeSpecPort.load`/`checkForUpdate` 是挂起函数、内部切 IO；实现可替换为内存版 |
| `SettingsState` | `data/SettingsStore` | UI、UA 合成、WebView | 字段与 DataStore 键一一对应；`Default` 就是首装预设（计划书 §4.8） |
| `BrowserMode` | `profile/BrowserMode` | `UaCatalog`、UI | `wire` 与 `specs/shells/<app>.json` 的 `app` 一致；壳 id = `<wire>.android` |
| `ThemeMode` | `data/ThemeMode` | `ui/theme/ScopeTheme` | system/light/dark 三态；切主题只重组合，不重建 Activity |

更细的字段表在各专题文档；新增契约时同步更新本表与 `android/README.md`。

---

## 4. 四条主时序

### 4.1 冷启动（计划书 §3.3，顺序不能错）

```text
Application.onCreate
  └─（只占位；重活交给端口，不阻塞主线程）
MainActivity → ScopeRoot(theme = settings.theme)      ← 主题先定，避免白闪
  ├─ ScopeGraph.of(context) → ScopePorts              ← 装配根（首次时创建仓库/存储）
  ├─ ports.spec.load()：currentSnapshot 为空 → installSeed(assets/spec-seed)  [IO]
  ├─ ports.settings.settings                          ← profileId / mode / theme / netType
  ├─ autoScan ? 直接进 ScanScreen : 停在 HomeScreen
  └─（可选）ports.spec.checkForUpdate()                ← 24h 节流，失败保留旧快照
```

约束：主线程只做「读状态 + 首帧」；种子解压、快照扫描、manifest 解析全在 `Dispatchers.IO`（端口实现内部切）。
**当前接线状态**：`app/ScopeGraph` + `app/AndroidScopePorts` 已进树（t15/t19 收尾中），
`ScopeApp.onCreate` 本身仍只占位——装配在 `ScopeRoot` 首次取 `ScopeGraph.of()` 时发生。

### 4.2 相机扫码（详见 [scan-pipeline.md](scan-pipeline.md)）

```text
permission(CAMERA) ─▶ bind Preview + ImageAnalysis
   Preview → PreviewView（Compose AndroidView）
   ImageAnalysis → 帧节流 120 ms → ROI 中心 70% → ML Kit → 去抖 ×2
                 → ScanCoordinator.Found（冻结最近一帧）→ UI 结果
超时 20 s → Hints（移动/开灯）；相机占用/解码异常 → Error（相册兜底始终可用）
```

状态机在 `scan/ScanCoordinator`，加锁串行；时间来源是注入的 `clock`，20 s 超时在单测里
用假时钟推进，不 sleep（`ScanCoordinatorTest`）。

### 4.3 相册解码（详见 [gallery-pipeline.md](gallery-pipeline.md)）

```text
Photo Picker（API 33+）/ ACTION_OPEN_DOCUMENT（26–32）
  → inJustDecodeBounds 量尺寸 → inSampleSize 降采样（长边 ≤1600）
  → ExifInterface 读 ORIENTATION → 矩阵旋转
  → ML Kit 主 / ZXing 兜底 → GalleryReport（逐张结果）
```

### 4.4 打开页面：WebViewHost 的四步时序（计划书 §6.1–§6.3）

```text
open(page):
  1. applyConfig(config)          // 安全开关一次定死：file/content=false、mixed=NEVER、无 JS 桥
  2. setUserAgent(ua)             // §6.3-1：必须在任何 load 之前
  3. setDocumentStartScript(js)   // §6.3-2：首屏脚本必须在 loadUrl 之前；不支持就降级
     └─ 不支持 DOCUMENT_START_SCRIPT → onPageStarted + evaluateJavascript（日志标注「降级」）
  4. loadUrl(url)                 // 只有 1–3 全做完才加载
```

三条保护写进代码，不是注释：`open()` 对非 http(s) 直接 `require` 失败（外部协议走 `UrlPolicy`）、
对 `WebViewConfig.violations()` 非空直接 `check` 失败、空 UA 直接拒绝。
注意：`WebViewHost` 只负责编排，真正的 `WebView` 调用在 `AndroidWebViewPort`；
单测用记录型假端口断言调用顺序（UA 早于 loadUrl、脚本早于 loadUrl）。

---

## 5. 线程模型（计划书 §3.4）

| 工作 | 线程 / 调度器 | 落地位置 |
|---|---|---|
| Compose 重组、导航、WebView 创建与 `loadUrl` | main | `ui/`、`AndroidWebViewPort` |
| 相机分析 + 解码 | 单线程 `ExecutorService`（串行天然节流） | `ImageAnalyzer` |
| assets 解压 / 快照扫描 / manifest 下载 / Room / DataStore | `Dispatchers.IO` | `SpecRepository`、`SettingsStore`、`ScanRecordStore` |
| 图片降采样与旋转 | `Dispatchers.Default` | `scan/gallery` |
| 状态迁移 | 分析线程与主线程都进，内部同一把锁串行 | `ScanCoordinator` |

硬约束：**WebView 只在主线程操作**；注入脚本字符串在 IO 线程预生成（`FingerprintScript.build` 是纯函数）。

---

## 6. 状态与数据

### 6.1 状态持有者与装配根

| 持有者 | 类型 | 谁改 | 谁读 |
|---|---|---|---|
| `ui/state/ScopeViewModel` | `StateFlow<ScopeUiState>` | 只有 `ScopeActions` 对应的方法 | 六屏 |
| `ui/state/ScopePorts` | 三个端口：`ScopeSettingsPort`（`Flow<SettingsState>` + 乐观写）、`ScopeRecordsPort`（最近 N 条 + 落库）、`ScopeSpecPort`（挂起加载/更新） | 由 `ScopeViewModel` 调；`app/AndroidScopePorts` 实现 | `ScopeViewModel`、`ScopeRoot` |
| `scan/ScanCoordinator` | `StateFlow<ScanUiState>` + `permission`/`hasCamera`/`torchEnabled` 流 | 只有相机/权限/分析回调 | UI、`ScopeViewModel` 镜像 |
| `spec/SpecRepository` | 不可变 `SpecSnapshot`（`currentSnapshot()`） | 只有它自己的更新流程（原子切指针） | `UaCatalog`、`Fingerprint`、`ScopeSpecPort` 实现 |

**装配根是 `app/ScopeGraph`**：`ScopeApp` 持有进程级单例，`ScopeRoot` 通过 `ScopeGraph.of(context)` 取用；
`new` 只发生在 `scopeGraph.create()` 里（`SettingsStore`、`ScanRecordStore`+`AppDatabase`、`SpecRepository`），
UI 只拿到端口接口。单测与 `@Preview` 用 `ScopePorts` 的内存实现，不需要 Context。

计划书 §4.4 提到用 `StateFlow` 广播快照切换——`SpecRepository` 本身只提供返回值，**广播层在端口实现里**
（`ScopeSpecPort`），不下沉到仓库内部。

### 6.2 本地数据（细节见 [storage.md](storage.md)）

- DataStore：`profileId`、`osVariant`、`mode`、`netType`、`theme`、`autoScan`、`sound`、`vibrate`、
  `incognito`、`keepRaw`、`specChannel`、`lastSpecCheckAt`。
- Room：`scan_record`（`raw`、`url`、`format`、`source`、`profile_id`、`mode`、`opened`、`elapsed_ms`），
  schema 导出到 `app/schemas/`，迁移有单测。

### 6.3 规格数据磁盘布局（细节见 [spec-repository.md](spec-repository.md)）

```text
filesDir/specs/
├── current                     # 指针，内容是快照目录名（= data_version），临时文件 + fsync + rename
├── .etag-<channel>             # manifest 的 ETag，304 协商用
├── .staging-<ver>-<uuid>/      # 构建中的快照，失败整目录删
├── seed-2026.11.30.1/          # 随包种子（首装兜底，不参与 2 份淘汰）
└── 2026.11.30.1/               # 已激活远端快照（保留 2 份）
    ├── manifest.json  manifest.sig  .spec-meta.json
    ├── models/android/00.jsonl … 0f.jsonl
    └── shells/*.json  versions/*.json
```

---

## 7. 主题与设计令牌

`ui/theme/{Color,Type,Shape,Theme}.kt` 是**生成物**，唯一来源 `design/tokens.json`：

```bash
uv run python scripts/build_android_theme.py          # 生成
uv run python scripts/build_android_theme.py --check  # 漂移即失败（CI 也跑）
```

- 两套 ColorScheme（light/dark）+ `ScopeColors.palette`（Material 之外的品牌状态色），**禁用 dynamicColor**；
- 切换只重组合、不重建 Activity（`ScopeTheme(themeMode)`）；
- 两道门禁：`ThemeTokensTest`（直读仓库 `design/tokens.json` 对拍）与 `NoHardcodedColorTest`
  （扫 `ui/` 里的 `Color(0x…)`、`Color.White`、`android.graphics.Color`，生成物目录除外）。

---

## 8. 构建与产物的架构约束

| 约束 | 原因 | 位置 |
|---|---|---|
| 单 Activity + Compose，不套 WebUI | 计划书决策 1：复用不了 PySide6 界面，且要真用本机相机 | `MainActivity` |
| `ndk.abiFilters = ["arm64-v8a"]`，不用 `splits.abi` | AGP 8.13 不允许两者同时声明；单 ABI 不需要 split | `app/build.gradle.kts` |
| `minSdk 26` | 计划书锁定；也让 `SHA256withECDSA`、`java.nio.file` 等可直接用 | 同上 |
| Room 用 kapt（不用 KSP） | 少一个版本矩阵变量；`room.schemaLocation` 导出 schema 供迁移测试 | 同上 |
| release 默认 R8 + 资源收缩 | 12 MB 体积门禁靠它 | 同上 |
| 测试资源挂仓库 `design/` | 主题单测直读唯一来源，不复制副本 | `sourceSets.test.resources` |
| JVM 单测含 Robolectric | 六屏导航与主题能在 JVM 上测，CI 不需要模拟器 | `testOptions.unitTests` |

构建命令、版本号推导、签名三态与体积门禁见 [ci.md](ci.md)；工具链矩阵与依赖上限见 [toolchain.md](toolchain.md)：
**升级任何 AndroidX 依赖前先查 `minCompileSdk`**，compileSdk 35 下有一批版本上限。

---

## 9. 落地状态（按任务，2026-11-30）

| 层 | 任务 | 现状 | 关键文件 |
|---|---|---|---|
| 工具链 / 骨架 | t4 / t5 | ✅ 完成 | `android/`、`toolchain.env.sh`、`local.properties` |
| 主题 | t6 | ✅ 完成（生成物 + 门禁） | `ui/theme/*`、`scripts/build_android_theme.py` |
| 规格契约 | t7 | ✅ 完成 | `spec/SpecManifest*`、`spec/Json.kt` |
| 快照 / 更新 / 验签 | t8 | ✅ 完成 | `spec/SpecRepository.kt`、`spec/SpecSignature.kt` |
| 本地存储 | t9 | ✅ 完成 | `data/SettingsStore.kt`、`data/AppDatabase.kt` |
| UA 夹具 / 合成 | t10 / t11 | ✅ 完成（200 条对拍） | `profile/*`、`app/src/test/resources/ua-golden.json` |
| 相机扫码 | t12 | ✅ 完成 | `scan/CameraController.kt`、`scan/ImageAnalyzer.kt` |
| 相册解码 | t13 | ✅ 完成 | `scan/gallery/*` |
| 六屏导航 | t14 | ✅ 完成 | `ui/screens/*`、`ui/nav/*` |
| 六屏真实状态 | t15 | 🚧 收尾（端口层已进树） | `ui/state/*`、`ui/screens/*` |
| WebView 宿主 | t16 | 🚧 收尾（代码与单测已进树，接入在补） | `browser/*` |
| 扫码页接线 | t17 | ⏳ 待开始 | `ui/screens/ScanScreen.kt` 等 |
| CI / 签名 | t18 | ✅ 完成 | `.github/workflows/android.yml`、`android/scripts/verify_apk.sh` |
| 集成构建 | t19 | 🚧 收尾（装配根已进树，编译在修） | `app/ScopeGraph.kt`、`app/AndroidScopePorts.kt` |
| 文档 | t20 | ✅ 本文 + README + known-limits | `docs/android/*` |

仪器测试（`app/src/androidTest/`）目前是空的：计划书 §10.2 的 `WebViewUaInstrumentedTest`
需要真机/模拟器，属后续补测项，不在「JVM 全绿」的承诺范围内。

---

## 10. 关键取舍

| 取舍 | 为什么 |
|---|---|
| 单 Activity + Compose，不把 WebUI 套进 WebView | 计划书决策 1；套壳拿不到真相机、真 WebView 的时序控制 |
| HTML/JSON 解析手写（`spec/Json.kt`） | `org.json` 在 JVM 单测里是空壳（RuntimeException），契约测试会假绿；手写 200 行换真实可测 |
| UA 合成独立成 `profile/` 纯函数 | 200 条 golden 对拍要能在 JVM 跑；碰到 Android API 就没法对拍 |
| WebView 编排抽 `WebViewPort` 端口 | 「UA 先于 loadUrl」「脚本先于 loadUrl」这类时序只能靠假端口断言，靠注释守不住 |
| Fingerprint 缺字段留 `null` | 编一份假的 `screen` 会与真实 `innerWidth` 打架（见 known-limits L3），宁可少注入 |
| 主题生成而非手写 | 计划书 §7.3：令牌单一来源，CI 拦手改 |
| 规格数据外置 git 仓库 + 种子兜底 | 数据修正不该发 APK；离线也要能用（计划书 §4） |

---

## 11. 扩展指引

- **加一屏**：路由写进 `ui/nav/ScopeDestination`（唯一来源）→ 屏幕只吃 `ScopeUiState` + `ScopeActions` →
  颜色只用 `MaterialTheme.colorScheme`/`ScopeColors`（否则 `NoHardcodedColorTest` 失败）→ 补 `ScopeNavigationTest`。
- **加一个注入字段**：`Fingerprint` 加可空字段 → `FingerprintScript` 只在非空时注入 → 加「确定性」与
  「缺失不注入」两条用例 → 更新 [known-limits.md](known-limits.md) 的字段表。
- **加一个机型数据字段**：先改 `specs/` 与 `tools/build_spec_pack.py` → 重建种子包 → 跑
  `python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed` →
  `python3 tools/gen_ua_golden.py --check`（夹具随之更新）。
- **加一个协议分支**：只在 `browser/UrlPolicy` 加，UI 与 WebView 都不许自己判断；补 `UrlPolicyTest` 全表。
