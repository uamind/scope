# 首页 / 机型与模式 / 设置的真实状态接线（t15）

> 面向 t15 之后的接入者（t16 / t17 / t18）。这里的每个类型都在 `android/app/src/main/java/com/scope/scanner/` 下。

## 1. 数据流

```text
ScopeApp.graph (ScopeGraph)          应用级单例：SettingsStore + ScanRecordStore + SpecRepository
        │  ports: ScopePorts
        ▼
ScopeViewModel(ports)                StateFlow<ScopeUiState>（唯一状态源）
        │  settingsUpdates / recentUpdates（热流）
        ▼
ScopeRoot                            collect → applySettings / applyRecent；首帧 refreshSpec()
        │  ScopeUiState + ScopeActions
        ▼
Home / Preset / Settings …           只渲染，不碰 DataStore / Room / 网络
```

- ViewModel **没有** CoroutineScope：设置与记录热流由 ScopeRoot 收集后回灌（`applySettings` / `applyRecent`），
  挂起动作（`refreshSpec` / `checkForUpdate`）在 ScopeRoot 的 `rememberCoroutineScope()` 上启动。
  好处：ViewModel 是纯 JVM 类，单测不需要 Main dispatcher / Robolectric。
- 写入是**乐观**的：先改 `ScopeUiState`，再调端口异步落盘（失败只打日志，界面不会卡在中间态）。
- UA 摘要同一组输入只合成一次（`UaKey = dataVersion × profileId × mode × netType`），
  否则随机段会在每次重组时变化。

## 2. 端口（`ui/state/ScopePorts.kt`）

| 端口 | Android 实现 | 职责 |
|---|---|---|
| `ScopeSettingsPort` | `app/AndroidSettingsPort` → `SettingsStore`（t9） | 读热流 / 写 DataStore |
| `ScopeRecordsPort` | `app/AndroidRecordsPort` → `ScanRecordStore`（t9） | 最近记录流、落库、标记已打开、清空 |
| `ScopeSpecPort` | `app/AndroidSpecPort` → `SpecRepository`（t8）+ `UaCatalog`/`UaComposer`（t11） | 快照加载、检查更新、机型摘要、UA 合成 |

测试与 @Preview 用同文件里的内存实现：`InMemorySettingsPort` / `InMemoryRecordsPort` / `EmptySpecPort`；
`ScopePorts()` 全默认，所以 `ScopeViewModel()` 仍然是无参可构造（默认工厂可用）。

## 3. 三屏的状态

| 页面 | 加载中 | 空 | 失败 | 就绪 |
|---|---|---|---|---|
| 首页预设卡 | 名称占位 + 细进度条 | — | 「不可用」胶囊 + 错误原因 + 重试 | 机型 / 系统 / 硬件 + 真实 UA（>2 行省略） |
| 机型与模式 | 居中转圈 | 「当前快照里没有机型」/「没有匹配『x』的机型」 | 错误原因 + 重试 | 列表（厂商排序、搜索、单选、当前标记）+ UA 预览 |
| 设置 · 数据 | 数据版本 `—` | — | 「数据来源」显示来源，检查更新失败带错误码 | 版本 / 机型数 / 来源（种子或远端是否验签）/ 上次检查 |

「机型与模式」的交互：点一行只更新 `pendingDeviceId` + `pendingUa`（UA 预览），
**保存**才写 `settings.profileId`；离开页面（`DisposableEffect`）丢弃未保存选择。

## 4. 「打开即扫」

`ScopeRoot` 里 `LaunchedEffect(settings.autoScan, current)`：settings 热流首次带着 `autoScan=true` 到达且当前在首页时，
自动 `navigateTopLevel(SCAN)`，每个进程只触发一次（`rememberSaveable(autoScanHandled)`）；
返回键仍可回首页（计划书 §7.5 的「1.5 s 内可返回」用系统返回键实现）。

## 5. 检查更新（设置页）

`ScopeSpecPort.checkForUpdate()` → `SpecUpdateResult`：

| 结果 | UI |
|---|---|
| `UpToDate` | 绿色胶囊「已是最新」 |
| `Activated(info, prev)` | 「已更新 <data_version>」并刷新机型库 / 首页 UA |
| `Failed(code, message)` | 红色胶囊「失败 · <code>」+ 原因文案，可再点重试 |

检查实际执行后（成功或失败）写 `lastSpecCheckAt`；**未配置 / 无公钥的禁用态不写**，
避免把「没检查」伪装成「检查过」。

### 数据源与信任（R1 已修，2026-11-30）

- **数据源地址**：`BuildConfig.SPEC_BASE_URL`（`-Pscope.specBaseUrl` 注入，默认空）。
  空值时设置页「数据源：未配置」+「检查更新」置灰；强制调用返回 `spec.not_configured`，不请求网络。
  代码里不再有占位 `DEFAULT_SPEC_BASE_URL`。
- **信任公钥**：`SpecTrustLoader` 扫 `assets/spec-keys/*.pem`（文件名 = key_id）。
  debug 内置测试公钥 `t22-test-key`（仅 `src/debug/assets`）；release 需发布方注入生产公钥。
  缺失显示「信任公钥：未内置」，解析失败列出 key_id/原因，两种情况检查更新都置灰
  （`spec.trust_keys_missing`）；「已是最新」只在真正执行过且 304/同版本时出现。
- **R2**：release 策略读侧拒绝未签名远端快照（回退种子），不再用 debug 期数据。
- 发布流程（生成密钥 / 发布公钥 / 配置 URL / 轮换）见 [release-data-path.md](release-data-path.md)。

## 6. 测试

| 用例 | 覆盖 |
|---|---|
| `ui/state/ScopeViewModelTest`（20） | 初始加载态、设置落盘、外部流回灌、快照成功/失败/重试、UA 随机型与模式变化且无关设置不重算、预设预览与保存、检查更新三态、落库/无痕/清空/标记已打开、手输、搜索过滤 |
| `app/AndroidSpecPortTest`（4，Robolectric） | 真实 assets/spec-seed → 装种子 → 24 机型；微信 UA 含 MicroMessenger 且单行；换机型/换壳/换网络都变；未知机型报 Unavailable 不伪造；重复 load 幂等 |
| `ui/HomePresetWiringTest`（2，Robolectric） | 首页显示真实机型与 UA；预设页选另一台 → UA 预览变 → 保存 → 设置落新机型且首页 UA 变（**t15 验收**） |

```bash
cd android && ./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.ui.*' --tests 'com.scope.scanner.app.*'
```

## 7. 扫一扫 / 相册 / 结果（t17 已接线）

| 屏 | 现在的实现 | 关键约定 |
|---|---|---|
| 扫一扫 `ScanScreen` | 直接委托 `scan/ui/CameraScanScreen`（t12） | 1:1 取景框 = 真实解码 ROI；权限三态、手电筒、点按对焦、20 s 提示都在里面；无相机 / 权限被拒时「从相册选图」始终可见 |
| 相册 `GalleryScreen` | `GalleryScanController.forContext(context)` + `DisposableEffect(close)` → `scan/ui/GalleryScanScreen`（t13） | Photo Picker 免存储权限；逐张串行解码（ML Kit 主 → ZXing 兜底）；单张失败不影响其余 |
| 结果 `ResultScreen` | 自己渲染 + `ScopeWebView`（t16） | 分流只信 `UrlPolicy.classify()`：OpenInternal → 内置 WebView（先 UA 后 loadUrl；**http 明文先弹一次确认**，见 known-limits L15）、OpenExternal → 二次确认交系统、ShowOnly → 只展示复制 |

命中链路（相机）：`ImageAnalyzer` 命中时把 ROI 编码成 JPEG → `CameraController.takeSnapshot()`
→ `ScanResult.thumbnailJpeg`（默认 null，向后兼容）→ 结果页顶部缩略图。取走即释放，内存里最多 1 张，**不落库**。

`ScanResult.thumbnailJpeg` 是 data class 的 `ByteArray?` 字段：等值是引用比较（内容相同但不同实例不相等），
已有构造（相册 / 手动输入 / 状态机单测）不受影响。

结果页打开页面时用的是当前预设的 UA 与指纹：`ScopeUiState.profile.ua`（t11 UaComposer）+
`ScopeUiState.webFingerprint`（`ScopeSpecPort.webFingerprint` → `Fingerprint.fromModel`）。
UA 没就绪时「打开链接」不可点，并在说明里写清原因 —— 不允许裸 UA 打开。

状态镜像：`ScanScreen` 把 `ScanCoordinator.state` 经 `ScopeActions.onScanStateChanged` 回灌 ViewModel（`ScopeUiState.scanState`），
ViewModel 不参与扫码控制。
