# android/ — SCOPE 巡界 Android 扫码器

单 Activity（Compose）原生客户端，只发 `arm64-v8a`，compileSdk/targetSdk 35、minSdk 26。
工具链矩阵与安装/排错命令见 [docs/android/toolchain.md](../docs/android/toolchain.md)。
文档总入口（从零构建 / 架构 / 能力边界）：[docs/android/README.md](../docs/android/README.md)。

## 构建

```bash
source android/toolchain.env.sh        # JAVA_HOME=JDK17 / ANDROID_HOME，见 toolchain.md
cd android
./gradlew --version                    # 必须是 Gradle 8.14.3（wrapper 固定）
./gradlew :app:assembleDebug           # 产物 app/build/outputs/apk/debug/app-debug.apk
```

- 不要用系统 Gradle 9.9.2；只用 `./gradlew`。
- SDK 路径在 `local.properties`（机器本地，不提交）。
- 依赖版本单一来源：`gradle/libs.versions.toml`；compileSdk 35 的依赖上限见 toolchain.md §2。

## 主题（design/tokens.json → Compose）

主题源码是生成物，**禁止手改**：

```bash
uv run python scripts/build_android_theme.py          # 生成 4 个 Kotlin 文件
uv run python scripts/build_android_theme.py --check  # CI 校验：不一致返回 1
```

- 生成物：`ui/theme/Color.kt`（两套令牌 + Material 3 ColorScheme + ScopePalette）、`Type.kt`、`Shape.kt`、`Theme.kt`。
- 深/浅两套；入口是 `ScopeTheme(themeMode)`，模式来自 `data/ThemeMode`（跟随系统 / 浅色 / 深色）；**不使用 dynamicColor**。
- 对拍单测：`app/src/test/.../ThemeTokensTest.kt` 通过 Gradle test resources 直读仓库 `design/tokens.json`，`./gradlew :app:testDebugUnitTest` 会拦住手改与令牌漂移。

## 六屏导航（t14）

单 Activity + Compose Navigation；路由字符串只在 `ui/nav/ScopeDestination.kt` 定义一次，
`ScopeNavHost` 逐个接屏幕，`ScopeRoot` 负责主题入口与底部导航。

| 路由 | 屏幕 | 入口 | 验收要点 |
|---|---|---|---|
| `home` | `HomeScreen` | 底部 tab（起点） | 预设卡 / 模式切换 / 单一主 CTA / 最近 3 条 |
| `scan` | `ScanScreen` | 底部 tab、首页主 CTA | 委托 `scan/ui/CameraScanScreen`：1:1 取景框=真实 ROI、权限三态、无相机时相册兜底 |
| `gallery` | `GalleryScreen` | 底部 tab、首页次 CTA | 委托 `GalleryScanScreen`：Photo Picker 免权限、逐张解码、ML Kit 主 + ZXing 兜底 |
| `result` | `ResultScreen` | 底部 tab、扫码命中 | 字段全来自 ScanResult + 命中帧缩略图；打开走 UrlPolicy + 内置 WebView（UA/指纹注入；http 明文先确认，见 known-limits L15） |
| `preset` | `PresetScreen` | 首页预设卡（二级页） | 搜索 + 模式 + 单选 + 保存 |
| `settings` | `SettingsScreen` | 底部 tab、首页右上角 | 外观三态 / 扫码开关 / 无痕 / 关于 |

- 状态：`ui/state/ScopeViewModel`（ViewModel + `StateFlow<ScopeUiState>`）是唯一状态源；
  屏幕只接 `ScopeUiState` + `ScopeActions`，不持有 NavController，可独立预览与测试。
- 主题入口：`ScopeRoot` 把 `uiState.settings.theme` 传给 `ScopeTheme`，切换只重组合、不重建 Activity；不使用 dynamicColor。
- 配色：颜色只取 `MaterialTheme.colorScheme` / `ScopeColors.palette`（tokens 生成）。
  `NoHardcodedColorTest` 会扫描 `ui/` 源码（`ui/theme/` 生成物除外）里的 `Color(0x…)`、`Color.White`、`android.graphics.Color` 并失败。
- 真实数据接线（t15）：首页 / 机型与模式 / 设置已接 DataStore、Room、规格快照与 UA 合成，见下节与 [docs/android/ui-state.md](../docs/android/ui-state.md)。

```bash
cd android
./gradlew :app:testDebugUnitTest                                  # 含 Robolectric 六屏导航测试
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.ui.*' # 只跑 UI 相关（导航 / 路由 / 状态 / 配色门禁）
```

`ScopeNavigationTest` 用 Robolectric 在 JVM 上点完五个底部 tab、再从首页预设卡进「机型与模式」并返回，
所以 CI 不需要模拟器或真机（首次运行会从 Maven 下载 Robolectric 的 android-all，离线环境需预热缓存）。

## 真实状态接线（t15）

```text
ScopeApp.graph ── ScopeGraph（SettingsStore + ScanRecordStore + SpecRepository）
        │ ports: ScopePorts（设置 / 记录 / 规格 + UA）
        ▼
ScopeViewModel ── StateFlow<ScopeUiState>（唯一状态源，纯 JVM 可测）
        │ settingsUpdates / recentUpdates（热流回灌）
        ▼
ScopeRoot ── collect + 首帧 refreshSpec()；屏幕只接 ScopeUiState + ScopeActions
```

- 端口在 `ui/state/ScopePorts.kt`，Android 实现在 `app/AndroidScopePorts.kt`；测试/@Preview 用内存实现。
- 写入是乐观的（先改状态再异步落盘）；UA 摘要按 `dataVersion × 机型 × 模式 × 网络` 只合成一次，无关设置变化不重算。
- 首页预设卡 / 机型与模式 / 设置都有加载、空、失败三态；失败可重试，机型库为空不伪造数据。
- 「打开即扫」：`autoScan=true` 时冷启动落首页后自动进扫一扫（每进程一次，返回键可回首页）。
- 扫一扫 / 相册 / 结果已接 t12/t13/t16 的真实能力（t17）：取景框即解码 ROI、相册逐张解码、
  结果页按 UrlPolicy 三分支（内置 WebView / 外跳确认 / 只读），缩略图经 `CameraController.takeSnapshot()` 透传。
- 设置页「检查更新」：`UpToDate` / `Updated` / `Failed(code)` 三态；只有**实际执行**（成功或失败）才写
  `lastSpecCheckAt`，未配置 / 无公钥的禁用态不写。
- 数据源与信任（R1）：`BuildConfig.SPEC_BASE_URL`（`-Pscope.specBaseUrl` 注入，默认空）——
  空值时设置页「数据源：未配置」且按钮置灰（`spec.not_configured`，不请求网络）；
  公钥由 `SpecTrustLoader` 扫 `assets/spec-keys/*.pem`，debug 内置测试密钥、release 需发布方注入生产公钥
  （缺失显示「未内置」并置灰）。发布流程见
  [docs/android/release-data-path.md](../docs/android/release-data-path.md)。
- 详细契约、状态表与 t17 接入提示见 [docs/android/ui-state.md](../docs/android/ui-state.md)。

```bash
cd android
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.ui.*' --tests 'com.scope.scanner.app.*'
```

## 模块与包结构

```text
com.scope.scanner
├── ScopeApp.kt            Application：持有 ScopeGraph，不做阻塞初始化
├── MainActivity.kt        单 Activity 宿主
├── app/                   ScopeGraph（依赖容器）+ Android 端口实现（SettingsStore/Room/SpecRepository）
├── ui/                    Compose 六屏（t6 主题、t14 导航、t15 首页/预设/设置真实状态）
├── spec/                  规格数据：SpecSnapshot(t5) + SpecManifest(t7) + SpecRepository(t8)
├── profile/               机型/壳/版本与 UA 合成：BrowserMode(t5) + UaComposer(t11)
├── scan/                  相机/相册/解码/状态机：ScanResult/ScanSource(t5) + CameraX(t12/t13)
├── browser/               WebView 与协议策略：UrlDecision(t5) + WebViewHost(t16)
└── data/                  DataStore/Room：SettingsState/ThemeMode(t5) + 存储实现(t9)
```

## 跨模块契约（t5 定义，下游实现/消费）

| 类型 | 位置 | 生产者 → 消费者 | 关键约定 |
|---|---|---|---|
| `SpecSnapshot` | `spec/SpecSnapshot.kt` | t8 → t7/t11/t15 | 不可变只读；`dataVersion` = manifest `data_version`；`kind` = SEED/REMOTE |
| `ScanResult` | `scan/ScanResult.kt` | t12/t13 → t17 | `format` 保留 ML Kit 原值；`url` 仅 http(s)；>2048 字符只展示不自动打开 |
| `ScanSource` | `scan/ScanSource.kt` | t12/t13 → t9/t17 | `wire` 直接落 Room `scan_record.source`，禁止改名 |
| `UrlDecision` | `browser/UrlDecision.kt` | t16 → t17 | 三分支：内置 WebView / 二次确认外跳 / 只展示复制 |
| `SettingsState` | `data/SettingsState.kt` | t9 → t15/t16 | 字段与 DataStore 键一一对应；`Default` 即首装预设 |
| `BrowserMode` | `profile/BrowserMode.kt` | t15/t16 → t11 | `wire` 与 `specs/shells/<app>.json` 的 `app` 一致 |
| `ThemeMode` | `data/ThemeMode.kt` | t9 → t6 | system/light/dark，tokens 生成两套 ColorScheme |

## 边界（写死，不随实现变）

- `AndroidManifest` 只声明 `CAMERA` + `INTERNET`；相册走 Photo Picker / `ACTION_OPEN_DOCUMENT`，不申请存储权限。
  合并后的 APK 会额外出现 `com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`——这是 AndroidX core 自动注入的 **signature 级**自用权限（API 33 广播接收器相关），不是设备能力，源码清单里没有。
- 只发 `arm64-v8a`：`ndk.abiFilters` 限制（AGP 不允许它与 `splits.abi` 同时声明；单 ABI 用 abiFilters 即可，产物重命名由 CI 负责）。
- 不是微信客户端：wechat 模式只是壳文法合成的 UA + WebView 注入（计划书 §2.1）。
- 扫码结果只做「展示 / 打开 / 留痕」，不自动登录、不自动提交表单。

## 发版与 CI（t18）

| 关注点 | 位置 |
|---|---|
| versionName / versionCode | `android/version.properties`（唯一来源，`versionCode = major*10000+minor*100+patch`） |
| 签名材料 | `android/keystore.properties`（模板 `keystore.properties.example`，真实文件不入库） |
| CI 流水线 | `.github/workflows/android.yml`（单测 → 签名 APK → apksigner/aapt2/体积断言 → artifact） |
| APK 断言脚本 | `android/scripts/verify_apk.sh`（CI 与本机共用；签名/ABI/版本/体积/权限） |
| 完整说明 | [docs/android/ci.md](../docs/android/ci.md) |

```bash
source android/toolchain.env.sh
cd android && ./gradlew :app:assembleRelease     # 有 keystore.properties 即正式签名，否则 debug 兜底
cd .. && bash android/scripts/verify_apk.sh      # 15 项断言，失败逐条打印并 exit 1
```

release 默认开 R8（`isMinifyEnabled` + `isShrinkResources`），排查混淆问题时临时 `-Pscope.minify=false`。

## 测试夹具（t10 / t11）

`app/src/test/resources/ua-golden.json` 是 Python `build_ua()` ←→ Kotlin `UaComposer` 的
200 条对拍真值，由 `tools/gen_ua_golden.py` 固定 seed 生成，**禁止手改**：

```bash
python3 tools/gen_ua_golden.py           # 重新生成（数据/壳/版本池变了才需要）
python3 tools/gen_ua_golden.py --check   # 校验夹具是否与重算结果逐字节一致（CI 用）
```

字段、session 注入、覆盖矩阵与数据一致性规则见
[`app/src/test/resources/README.md`](app/src/test/resources/README.md)。

## UA 合成（t11）

`libs/ua_builder.py` 的 Kotlin 移植落在 `profile/`，不碰 Android API，JVM 单测可直跑：

| 类型 | 作用 |
|---|---|
| `UaComposer` | 纯函数合成：模板替换、壳 variant 选择、微信三元组/QQ 联动校验、派生值 |
| `UaCatalog` | `SpecSnapshot` → 机型/壳/版本池索引；`shellIdFor(BrowserMode)` 给出 `wechat.android` 这类壳 id |
| `UaSession` | 会话层注入（variant id 与 REV/MMWEBID/Soul token/Soul time），生产走 `SecureRandom` |
| `UaBuildException` / `UaCodes` | 缺字段一律抛错，错误码与 Python 逐字一致 |

```kotlin
val catalog = UaCatalog.fromSnapshot(snapshot)     // t8 提供快照
val ua = catalog.build(UaComposer(), "wechat.android", modelId, 0, "8.0.70.3060", "wifi")
```

契约、逐条对照与错误码清单见 [`docs/android/ua-composer.md`](../docs/android/ua-composer.md)；
`./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.profile.*'` 跑 50 条（3 golden + 47 契约）。

## 内置 WebView（t16）

`browser/` 把「怎么打开一个页面」拆成可 JVM 单测的三层，UI 不许自己解析 URL 或 loadUrl：

| 类型 | 作用 | 依赖 Android |
|---|---|---|
| `UrlPolicy` | 协议分流（§6.5 全表）：内置打开 / 二次确认外跳 / 只展示 | 否 |
| `Fingerprint` + `FingerprintScript` | 从机型规范推导指纹，生成 document-start 注入脚本（只覆写 getter、逐块 try/catch、确定性、幂等） | 否 |
| `WebViewConfig` | §6.1 安全开关 + 违规自检（放宽任一项就报错） | 否 |
| `WebViewHost` | 固定时序编排：`applyConfig → setUserAgent → 注入 → loadUrl`；导航拦截第二层 | 否 |
| `AndroidWebViewPort` | `WebSettings` / `CookieManager` / `WebViewClient` 的真实实现（无 `addJavascriptInterface`） | 是 |
| `ScopeWebView` | Compose `AndroidView` 容器，t17 直接摆进打开页 | 是 |

时序与白名单的完整说明（含降级路径、注入清单、无痕语义、与 UI 的分工）见
[`docs/android/webview.md`](../docs/android/webview.md)；
`./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.browser.*'` 跑 67 条
（UrlPolicy 28 + 指纹 16 + 时序 13 + 配置 5 + 源码守卫 5）。
