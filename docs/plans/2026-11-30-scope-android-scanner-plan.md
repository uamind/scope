# SCOPE 巡界 · Android 扫码器（arm64-v8a APK）开发计划书

| 项 | 值 |
|---|---|
| 文档版本 | v1.0（2026-11-30） |
| 状态 | 待评审 → 可进入 M0 |
| 交付形态 | 独立 Android 客户端 APK，仅 arm64-v8a（armv8） |
| 上游依赖 | 独立规格仓库 `scope-device-specs`（manifest + 分片机型）、`specs/*`（种子来源）、`design/tokens.json` |
| 关联计划 | [机型规范库](2026-11-25-kunkun-device-spec-registry-plan.md)、[SCOPE 改名](2026-11-26-scope-rename.md)、[桌面 UI 令牌](2026-11-24-kunkun-ui-webui-redesign-plan.md) |
| UI 预览 | `docs/design/ui-preview/scope-scanner/index.html`（浅色 / 深色 / 跟随系统三态，可直接在浏览器打开） |

---

## 决策摘要（十个必答项的唯一结论）

| # | 问题 | 结论 | 代价 / 边界 |
|---|---|---|---|
| 1 | APK 是什么 | **原生 Kotlin + Jetpack Compose 单 Activity**，不是把 WebUI 套进 WebView | 需要一套 Android 工程；复用不了 PySide6 界面 |
| 2 | 出哪个 ABI | **只出 `arm64-v8a`**，AGP ABI split，产物名带 abi | 32 位老机装不上（Android 8 起主流均已 64 位） |
| 3 | 扫码引擎 | **CameraX 1.4 + ML Kit barcode-scanning（bundled，离线）**，相册图 ML Kit 主 + ZXing 兜底 | bundled 模型给 arm64 增加约 2.5 MB |
| 4 | 浏览器模式 | 复用五套壳：`wechat` / `qq` / `browser` / `webview` / `soul`，默认 `wechat` | **UA 与 JS 层伪装，不等于真微信客户端**（见 §2.1） |
| 5 | 机型从哪来 | **内置 24 条种子，全量走独立 git 仓库** `scope-device-specs`（Android 671 机型 / 851 变体，manifest 驱动增量更新） | 首次启动只有 24 条，联网后自动补齐；仓库地址需支持镜像 |
| 6 | 扫码后怎么打开 | **内置 WebView**（先设 UA 再 loadUrl），另给「系统浏览器 / 微信」Intent 出口 | WebView 内核版本、UA-CH 无法完全伪装 |
| 7 | 相册选图 | Photo Picker（Android 13+ 免权限）+ 降采样解码 + EXIF 旋转 | 低版本回退 `ACTION_OPEN_DOCUMENT` |
| 8 | 主题 | **固定品牌色 Material 3**，直接取 `design/tokens.json` 的 dark/light 两套值；跟随系统 / 浅色 / 深色 | 不用 dynamic color（会被 OEM 取色污染品牌） |
| 9 | 数据 | 全本地：DataStore（设置）+ Room（扫码记录）；图像不上传、不落盘 | 不做云端同步（本版非目标） |
| 10 | 发版 | Signed APK，`versionCode = major*10000+minor*100+patch`，CI 出包并跑体积门禁 | 不上架 Google Play（本版只做侧载分发） |

---

## 一、背景与目标

### 1.1 用户原话与拆解

> 需要出开发计划书，需要发行 apk 版本支持 armv8 有摄像头使用然后扫码模块，自己设定好机型和浏览器模式然后直接开始扫码，也可以让用户选择二维码图片进行扫码。然后需要出 ui 页面预览给我，需要支持 dark/light 模式。

拆成六条可执行需求：

1. **发行 APK**，ABI 支持 armv8（`arm64-v8a`），可安装、可升级、有签名。
2. **摄像头扫码**：调用 CameraX，实时预览 + 解码，不再依赖桌面端的「截图 + 视觉识别」链路。
3. **扫码模块**：解码出二维码内容，能识别 URL、纯文本、非 http 协议并分流处理。
4. **预设机型与浏览器模式**：用户选一次机型（如 Xiaomi 14 / Android 15）与模式（微信 / QQ / 浏览器），之后**直接开始扫码**，扫码结果按该配置打开。
5. **相册选图扫码**：从系统相册选二维码图片解码，作为相机不可用时的等价入口。
6. **UI 预览 + 深/浅色**：先给可点的视觉稿（HTML 预览），并明确两套主题的实现口径。

### 1.2 现状基线

桌面端（SCOPE 巡界）已经把这套能力的「数据与文案」准备好了，但全部跑在 PC 上、由外部浏览器承载：

| 已有 | 位置 | 本计划怎么用 |
|---|---|---|
| 机型规范库 671 机型 / 851 变体 | `specs/models/android.jsonl` | 全量进独立规格仓库；APK 只编 24 条种子，其余在线更新 |
| 五套 UA 壳文法 | `specs/shells/*.json` | Kotlin 侧壳文法模板 + 常量表 |
| 版本池（Android 池：微信 4 / QQ 34 / 浏览器 14 / WebView 30 / 灵魂 38） | `specs/versions/*.json` | 选版本条目参与 UA 合成 |
| UA 合成纯函数 | `libs/ua_builder.py` | 作为对拍基准（golden vectors） |
| 设计令牌 dark/light | `design/tokens.json` | 生成 Compose `ColorScheme` |
| 扫码模式白名单 | `libs/run_paths.py` `GUI_SCAN_MODES` | 客户端模式枚举与其对齐 |

缺的是**一台能拿在手上、带摄像头、自己就是那台手机**的客户端。桌面端永远只能「模拟」；APK 可以真的用本机相机扫、真的用本机 WebView 打开，把「机型伪装」从「任务参数」变成「产品形态」。

### 1.3 目标（可验证）

| 目标 | 验收口径 |
|---|---|
| G1 可安装 | 真机 `adb install` 成功，Android 8.0–15 启动无崩溃 |
| G2 能扫 | 相机预览 ≤400 ms 出首帧；标准二维码（30 cm 内）≤1.5 s 出结果；连续 10 次成功率 ≥9/10 |
| G3 能选图 | 相册选 1 张二维码图片，≤1.5 s 解出；多选时逐张给结果 |
| G4 能预设 | 机型/模式改动后写入 DataStore，杀进程重启仍生效；首页显示的 UA 摘要与实际请求头一致 |
| G5 能打开 | 扫码后内置 WebView 打开目标 URL，`navigator.userAgent` 与预设 UA **逐字节一致**（仪器测试断言） |
| G6 双主题 | 浅/深切换无闪烁、不重启 Activity，所有页面无写死颜色 |
| G7 可发版 | CI 产出签名 APK，体积 ≤12 MB，`aapt dump badging` 显示 `native-code: 'arm64-v8a'` |
| G8 机型更新 | 首次安装显示 24 条种子；检查更新后变 671 条，`data_version` 与 manifest 一致；断网仍可用 |
| G9 代理 | HTTP/SOCKS5 可配置；规格更新全版本走代理；WebView 在 Android 10+ 走代理；API 26–28 与认证代理的边界在 UI 明示 |

### 1.4 非目标（本版明确不做）

- 不做批量任务、代理池、多开实例（那是桌面端与 API 的职责）。
- 不做自动化点击/验证码识别/自动回复（相机扫码只负责「拿到 URL 并打开」）。
- 不做 iOS 版本、不做平板专门布局（折叠屏只保证不崩）。
- 不做账号体系与云端同步；不做 APK 热更新。
- 不承诺通过任何第三方平台的风控判定——本产品的验收标准是「页面读到的 UA/指纹与配置一致」。

---

## 二、三个必须先拍死的产品判断

### 2.1 APK 是「一台独立的手机浏览器」，不是微信

这是最容易在需求评审时被误解的一点，必须在开工前写死：

- Android **没有公开 API** 让第三方应用调起微信「扫一扫」。`weixin://` 只能唤起微信首页，扫一扫入口由用户手动点。
- 微信内置浏览器的内核是 X5 / XWEB，**不是系统 WebView**；UA 里的 `XWEB/`、`MMWEBSDK/`、`MicroMessenger/` 可以写进字符串，但内核行为、JS-SDK 授权、`WeixinJSBridge` 对象无法伪造。
- 微信 JS-SDK 的 `scanQRCode` 只在微信内网页、且签名域名一致时可用，客户端无法替它签名。

因此 `wechat` 模式的定义是：**用微信壳文法合成 UA + 注入对应视口/WebGL 指纹，在系统 WebView 中打开目标页**。页面会读到「一台 Android 手机上的微信内置浏览器」的字符串与属性；这不是一台真微信。

产品上给两个出口，让用户自己选：

| 出口 | 行为 | 适用 |
|---|---|---|
| 内置 WebView（默认） | 按预设 UA/指纹打开，站内跳转不离开 App | 需要机型/模式一致性 |
| 交给微信 / 系统浏览器 | `Intent.ACTION_VIEW` + 选择器 | 目标页必须走真微信授权（JS-SDK、支付、登录） |

### 2.2 扫码结果只做三件事

展示、打开、留痕。**不自动登录、不自动提交表单、不自动关注**。扫到 `javascript:`、`file:`、`content:`、`intent:` 一律不自动执行，只展示并提供复制（见 §6.5）。

### 2.3 伪装分层与已知边界

| 层 | 能伪装 | 不能伪装 | 对落地页的影响 |
|---|---|---|---|
| UA 字符串 | ✅ 完全可控（含 XWEB/MMWEBSDK/REV） | — | 大多数 UA 判定可通过 |
| JS 指纹 | ✅ `navigator.*` / `screen.*` / WebGL / Canvas / 时区 / 触摸点 | 与真实视口的自洽性 | `innerWidth` 与注入的 `screen.width` 可能矛盾 |
| 视口 | ⚠️ 可用 `setInitialScale` 近似 | CSS 媒体查询仍按真实屏宽 | 少数按 `device-width` 判定的页面会露馅 |
| UA-CH | ⚠️ 部分 | `Sec-CH-UA-*` 请求头由内核生成，WebView 无法改写 | 高版本 Chrome 站点可能读到真实机型 |
| 内核 | ❌ | WebView 版本 / TLS 指纹 / 字体列表 | 深度检测可识别 |

**计划书口径**：MVP 只承诺 UA 层与 JS 层（表格前两行），视口做「尽量贴近」，UA-CH 与内核差异写进已知边界并同步给使用方。

---

## 三、总体架构

### 3.1 分层

```text
┌──────────────────────────────────────────────┐
│ UI 层        Compose · 单 Activity · 6 屏      │
│              Home / Scan / Gallery / Result   │
│              Preset / Settings                │
├──────────────────────────────────────────────┤
│ 领域层        ScanCoordinator（状态机）        │
│              ProfileRepository（机型+模式）     │
│              UaComposer（壳文法合成）          │
│              ScanRecordRepository              │
├──────────────────────────────────────────────┤
│ 能力层        CameraX（预览+分析）             │
│              BarcodeDecoder（ML Kit / ZXing）  │
│              PhotoPicker（相册）               │
│              WebViewHost（UA+注入+安全）       │
├──────────────────────────────────────────────┤
│ 数据层        种子 + 快照（manifest 驱动）      │
│              DataStore（设置）· Room（记录）    │
└──────────────────────────────────────────────┘
```

约束：**UI 不直接碰 CameraX 与 WebView**；`ScanCoordinator` 是唯一状态源（`StateFlow<ScanUiState>`），相机回调只投递「候选结果」。

### 3.2 模块与文件清单

| 模块 | 关键文件 | 职责 |
|---|---|---|
| app | `MainActivity.kt`、`ScopeApp.kt`、`Nav.kt` | 单 Activity、Compose 导航、权限入口 |
| ui | `HomeScreen.kt`、`ScanScreen.kt`、`GalleryScreen.kt`、`ResultScreen.kt`、`PresetScreen.kt`、`SettingsScreen.kt` | 六屏 UI |
| ui.theme | `Color.kt`、`Type.kt`、`Shape.kt`、`Theme.kt` | 由 tokens 生成，禁止手改色值 |
| scan | `CameraController.kt`、`ImageAnalyzer.kt`、`BarcodeDecoder.kt`、`ScanCoordinator.kt` | 相机、解码、状态机、去抖 |
| spec | `SpecRepository.kt`、`SpecManifest.kt`、`SpecUpdater.kt` | manifest 解析、分片下载、验签、原子切换 |
| profile | `Snapshot.kt`、`UaComposer.kt`、`ProfileRepository.kt`、`Models.kt` | 快照读取、机型/壳/版本与 UA 合成 |
| browser | `WebViewHost.kt`、`FingerprintScript.kt`、`UrlPolicy.kt` | WebView 配置、注入、协议白名单 |
| data | `SettingsStore.kt`、`ScanRecordDao.kt`、`AppDatabase.kt` | 设置与记录 |
| test | `UaGoldenTest.kt`、`UrlPolicyTest.kt`、`WebViewUaInstrumentedTest.kt` | 对拍与仪器断言 |

### 3.3 冷启动时序（顺序不能错）

1. `Application.onCreate`：读 `specs/current` 指针；无快照则解压 assets 种子（24 机型 / 3.4 KB gzip），后台线程完成，主线程只占位；随后异步检查 manifest。
2. 读 DataStore：得到 `profileId` / `mode` / `theme` / `netType`。
3. 首帧：主题先定（避免白闪），若「打开即扫」为真则直接进 ScanScreen。
4. 用户点「开始扫码」→ 请求 CAMERA 权限 → 绑定 Preview + ImageAnalysis。
5. 解码命中 → `ScanCoordinator` 进入 `Found` → 冻结预览帧 + 震动/提示音。
6. 点「打开」→ 创建 WebView → **先 `settings.userAgentString = ua`** → 注入 document-start 脚本 → `loadUrl`。
7. 页面回调 `onPageFinished` → 关闭骨架屏，展示结果抽屉。
8. 写入 Room 一条记录（raw、url、来源、profile、mode、耗时）。

### 3.4 线程模型

| 工作 | 线程 |
|---|---|
| Compose / WebView 创建与 loadUrl | main |
| 相机分析 | 单线程 `ExecutorService`（`analysisExecutor`） |
| ML Kit 解码 | 同上（串行，天然节流） |
| assets 解压 / Room / DataStore | `Dispatchers.IO` |
| 图片解码 | `Dispatchers.Default` |

WebView 全程只在主线程操作；注入脚本字符串在 IO 线程预生成。

---

## 四、机型数据：内置种子 + 独立规格仓库

> **修正记录（2026-11-30）**：不再把 671 机型全量打进 APK。APK 只内置 24 条种子，全量机型、壳文法与版本池统一放在独立 git 仓库 `scope-device-specs`，桌面端与 APK 共用同一份 manifest 拉取更新。

### 4.1 三层数据模型

| 层 | 内容 | 存放位置 | 更新方式 |
|---|---|---|---|
| 种子 seed | 24 机型 / 41 变体 + 5 套壳 + 5 个版本池 | APK `assets/spec-seed/`（桌面随包 `specs/`） | 随客户端版本冻结 |
| 快照 snapshot | 完整包解包结果（671 机型） | 应用私有目录 `specs/<data_version>/` | 后台原子替换，保留 2 版 |
| 仓库 remote | 全量 692 机型（Android 671 + iOS 21）/ 969 变体 | git 仓库 `scope-device-specs` | PR + tag + CI 发布 |

规则：**运行时只读当前快照**；快照不可变并携带 `data_version`；换数据不重启进程，下一次合成 UA 用新快照。

为什么不全内置：机型库在持续增补与纠错，全内置等于每次数据修正都要发一次 APK；桌面端已经有 671 条，两边各存一份必然漂移。

### 4.2 规格仓库布局

```text
scope-device-specs/
  manifest.json                  # 客户端唯一入口（实测 7.4 KB）
  manifest.sig                   # ECDSA P-256 分离签名（CI 生成）
  models/android/00.jsonl … 0f.jsonl   # 16 分片，单片 34–54 条 / 56–90 KB
  models/ios/all.jsonl
  shells/{wechat,qq,browser,webview,soul}.json
  versions/{wechat,qq,browser,webview,soul}.json
  schema/{model,shell,version}.schema.json
  CHANGELOG.md                   # 按 data_version 记录增删改
  README.md                      # 契约、消费示例、镜像说明
  SHA256SUMS                     # 全部数据文件摘要，sha256sum -c 可校验
```

`tools/build_spec_pack.py` 同时生成 README / CHANGELOG / SHA256SUMS，仓库克隆下来即可自检，不依赖额外脚本。

- 分支：`main` 开发、`beta` 预发、`stable` 发布；标签 `spec-2026.11.30.1`。
- 发布流程：PR（每条记录必须带 `sources` / `evidence`）→ CI 跑 `libs/spec_registry` 校验 → `tools/build_spec_pack.py` 生成分片与 manifest → 签名 → 打 tag → Release 附整包 `spec-pack.tar.zst`（首装 / 灾备）。
- 客户端拉取：`raw.githubusercontent.com/<org>/scope-device-specs/<channel>/manifest.json`（带 ETag），文件按 `files[].path` 相对拼接；镜像可换 jsDelivr / Gitee raw / 自建对象存储。**不用 GitHub API**：有限流、要鉴权、非原子。
- 选 git 的理由：diff 可评审、回滚就是切回旧 tag、PR 天然是数据评审流程、桌面与 APK 同一份来源。

### 4.3 manifest 契约（实测字段）

```json
{
  "schema_version": 1,
  "dataset": "scope-device-specs",
  "kind": "full",
  "channel": "stable",
  "data_version": "2026.11.30.1",
  "generated_at": "2026-11-30T09:32:19+08:00",
  "source": {"repo": "SCOPE/kunkun", "commit": "33a8b44…"},
  "hash": "sha256-of-raw-bytes",
  "counts": {"models": 692, "variants": 969, "models_android": 671, "models_ios": 21,
             "variants_android": 851, "variants_ios": 118, "shells": 9, "version_pools": 5},
  "shards": {"models_android": 16},
  "min_client": {"android_version_code": 10000, "desktop_version": "3.0.0"},
  "files": [
    {"path": "models/android/00.jsonl", "kind": "models", "platform": "android",
     "records": 34, "bytes": 56855, "sha256": "36bb35d4…"},
    {"path": "shells/wechat.json", "kind": "shells", "app": "wechat", "records": 2,
     "bytes": 10775, "sha256": "…"}
  ]
}
```

语义约定：

| 字段 | 约定 |
|---|---|
| `schema_version` | 客户端只接受 ≤ 自己认识的版本；更高版本提示升级客户端，不降级解析 |
| `data_version` | `YYYY.MM.DD.N`，按元组单调比较；只有严格更新才触发下载 |
| `kind` | `full` 远端全量；`seed` 随包种子（同一契约，客户端可把种子当兜底快照） |
| `files[].sha256` | 对**原始字节**取哈希；HTTP gzip 由客户端透明解压后再校验，不接受压缩流哈希 |
| `files[].records` | 期望条数，落盘后抽查，防截断 |
| `min_client` | 低于门槛不加载新数据，保留旧快照并提示升级 |
| `channel` | `stable` / `beta`，默认 stable |
| 签名 | 覆盖 `manifest.json` 的**原始字节**，签名单放 `manifest.sig`，避免 JSON 规范化分歧 |

签名算法用 **ECDSA P-256 + SHA-256**（`SHA256withECDSA`）：Android 8 起原生支持，不需要 BouncyCastle/Tink；Ed25519 要 API 33 或额外依赖，minSdk 26 不划算。公钥内置客户端，轮换用 `key_id` 过渡。

### 4.4 客户端更新算法（APK）

```text
首次启动   seed 快照（24 机型）→ 立即可用
冷启动     24h 节流检查（默认仅 Wi-Fi，可在设置改）
手动       设置 → 机型库 → 检查更新
```

状态机：

```text
Idle → Checking → Planning → Downloading → Verifying → Activating → Ready
          │            │           │            │            │
          └────────────┴───────────┴────────────┴──▶ Failed（保留旧快照 + 退避 1h/6h/24h）
```

- **增量**：逐文件比 `sha256`，只下变化的文件；当前 16 分片，一次数据修正通常只动 1–3 片（单片 gzip 约 3–6 KB）。
- **原子**：全部落到 `specs/.staging-<ver>/` → 校验 → `rename` 成 `specs/<ver>/` → 原子写指针 `specs/current`（临时文件 + fsync + rename）→ 清理旧版（保留 2 份）。
- **失败语义**：`spec.manifest_invalid` / `spec.signature_invalid` / `spec.sha_mismatch` / `spec.version_unsupported` / `spec.disk_full` / `spec.network`；任何失败都不动当前快照。
- **热切换**：`SpecRepository` 持有不可变 `Snapshot`，通过 `StateFlow` 广播；正在打开的 WebView 不受影响，下一次合成 UA 才用新数据。
- **离线**：种子 + 上一份快照永远可用；设置页显示「数据 2026.11.30 · 671 机型」或「种子数据 · 24 机型」。

### 4.5 桌面端共用同一套

- `libs/spec_registry.py` 增加 `SpecStore`：解析同一份 manifest、校验 sha256/签名、原子切换；CLI `--specs-status` / `--specs-update [--channel stable|beta]`。
- 解析优先级：用户缓存 `~/.scope/specs/<ver>/` → 随包 `specs/`（桌面随包仍是全量，作离线兜底）→ 远端。
- 设置页「机型库」卡片显示 `data_version`、条目数、上次检查时间，按钮「检查更新」。
- 两个客户端显示同一个 `data_version`；任务报告写入该版本，便于复现某次扫码用的机型数据。

### 4.6 种子怎么选、怎么构建（已落地）

`tools/build_spec_pack.py`（本仓库新增）一次产出两个包：

```bash
uv run python tools/build_spec_pack.py \
  --data-version 2026.11.30.1 --seed-count 24 --shards 16 \
  --out dist/spec-pack --seed-out dist/spec-seed
```

实测产出（2026-11-30）：

| 产物 | 内容 | 体积 |
|---|---|---|
| 远端全量 | 30 个文件：692 机型 / 969 变体 + 9 壳 + 5 版本池 + 3 schema | 1.29 MB 原始；机型 gzip 71.8 KB；manifest 7.4 KB |
| 种子包 | 24 机型 / 41 变体 + 同套壳与版本池 | 177 KB 原始（机型 gzip 3.4 KB）；manifest 3.7 KB |

分片：`sha256(model.id)` 前缀取 16 桶，同一机型永远落同一片；实测每片 34–54 条。

种子策略：必须包含 UI 默认机型 `Xiaomi 14` 与文档示例 `Xiaomi MIX 4`，其余按厂商轮转取新系统机型。**数据现实**：当前库里只有 332/671 条有 `marketname`，集中在 6 个厂商，所以种子列表以这 6 家为主；远端全量到位后列表恢复 671 条。补 `marketname` 属于仓库侧的数据任务，不是客户端逻辑。

### 4.7 UA 合成对齐（关键风险点）

Kotlin 侧 `UaComposer` 是 `libs/ua_builder.py` 的移植，规则必须逐条对齐：

| 规则 | Python 侧 | Kotlin 侧 |
|---|---|---|
| 模板占位替换 | `{slot}` 全量替换，缺值即抛错 | 同：缺字段抛 `UaBuildException(code)` |
| 微信三元组 | Chrome/XWEB/MMWEBSDK 必须同一条 variants 记录 | 同，跨记录即拒绝 |
| 密度校验 | `density_scale` 0.75–1.25，超出只 warning | 同 |
| 网络类型 | `wifi→WIFI / 4g→4G / 5g→5G` | 同，未知即拒绝 |
| 会话随机段 | `random.Random`（MT19937） | `SecureRandom`，**只保证长度与字符集** |

**对拍策略**：CI 用 Python `build_ua()` 生成 200 条 golden 向量（固定机型 × 壳 × 版本 × 网络），Kotlin 测试逐条比对——随机段用固定种子的**测试专用注入**（`RandomSource` 接口，生产走 SecureRandom），保证可比。只对拍「文法与字段来源」，不对拍随机算法本身。合成时快照的 `data_version` 一并写入测试夹具，数据换了就对不上，必须显式更新夹具。

### 4.8 默认预设

首次启动写入一条默认预设，保证「装完就能扫」：

| 字段 | 默认值 | 说明 |
|---|---|---|
| 机型 | `android:xiaomi:23127pn0cc`（Xiaomi 14，种子里必有） | 启动时校验 id 存在，缺则取快照第一条 |
| 系统变体 | 该机型 `os.variants` 权重最高项 | — |
| 模式 | `wechat` | 与桌面端默认一致 |
| 壳版本 | 微信池最新一条 | — |
| 网络类型 | 读系统（Wi-Fi → WIFI，蜂窝 → 4G/5G） | 可在设置里手动锁定 |
| 主题 | 跟随系统 | — |
| 打开即扫 | 关 | 用户可开 |

### 4.9 切换与持久化

- 机型列表：搜索（型号 / 市场名 / 厂商）+ 分组（厂商），单选，选中即写 DataStore。
- 模式：`SegmentedButton` 四段（微信 / QQ / 浏览器 / 灵魂），切换时实时预览「UA 摘要」前 60 字符。
- 换机型后**不重建 Activity**，只重算 UA 与指纹脚本；下一次打开生效。
- 预设卡片长按 → 「复制完整 UA」，方便与桌面端比对。

### 4.10 数据治理与回滚

- 每条记录必须带 `sources` 与 `evidence`，无来源的 PR 直接拒绝。
- CI 用 `libs/spec_registry.validate_model()` 跑 schema + 跨字段不变量；`pinned.json` 记录每次发布的摘要。
- `CHANGELOG.md` 按 `data_version` 记录新增 / 删除 / 修正的机型 id。
- 回滚：把 `stable` 指回旧 tag 并重新发布 manifest；客户端可 `--pin-data-version` 固定版本做复现。
- 安全：只读公开规格数据，不含用户数据；TLS + manifest 签名双重校验，镜像被篡改也过不了验签。

---

## 五、扫码模块

### 5.1 相机链路

```text
CameraX.bindToLifecycle
  ├── Preview  → PreviewView（Compose AndroidView 包装）
  └── ImageAnalysis
        ├── setTargetResolution(1280×720) / ResolutionSelector
        ├── STRATEGY_KEEP_ONLY_LATEST
        ├── 每帧 ROI 裁剪（中心 70% 方框）
        ├── InputImage.fromMediaImage(image, rotationDegrees)
        └── BarcodeScanner.process → 去抖 → 回调
```

实施细则：

| 项 | 取值 | 理由 |
|---|---|---|
| 分析分辨率 | 1280×720 优先，最高 1920×1080 | 解码够用，功耗可控 |
| 背压策略 | `KEEP_ONLY_LATEST` | 解码慢时丢旧帧，不排队 |
| 帧节流 | 最短间隔 120 ms | 约 8 fps 解码，足够灵敏 |
| ROI | 中心 70% 正方形（预览框同区域） | 减少背景干扰与解码耗时 |
| 去抖 | 同内容连续 2 帧命中才出结果 | 防误扫、防半张码 |
| 命中动作 | 冻结预览 + 震动 50 ms + 短提示音 + 跳结果 | 明确反馈 |
| 手电筒 | `CameraControl.enableTorch`，状态随生命周期 | 暗光可用 |
| 对焦 | 点按对焦（`startFocusAndMetering`） | 近距扫码常失焦 |

### 5.2 状态机

```text
Idle ──permission──▶ Previewing ──frame──▶ Analyzing
  ▲                     │                    │
  │                     │                    ├─ hit ×2 ──▶ Found ──open──▶ Opening ──▶ Done
  │                     │                    └─ timeout 20s ──▶ Hints（提示移动/开灯）
  │                     └─ onPause ──▶ Idle
  └──────────────── Error（相机占用/权限拒绝/解码异常）
```

`Found` 之后保留最近一帧 Bitmap 作为结果页缩略图（内存上限 1 张，页面退出即回收）。

### 5.3 相册链路

| 步骤 | 实现 |
|---|---|
| 选图 | `ActivityResultContracts.PickMultipleVisualMedia(9)`；Android 13+ 走 Photo Picker 免权限；API 26–32 回退 `ACTION_OPEN_DOCUMENT`（`image/*`） |
| 读取 | `contentResolver.openInputStream` → `BitmapFactory` + `inJustDecodeBounds` 先量尺寸 |
| 降采样 | 长边目标 ≤1600 px，`inSampleSize` 取 2 的幂；超过 16 MP 的图先降再解 |
| 旋转 | `ExifInterface` 读 `ORIENTATION`，矩阵旋转后再送解码 |
| 解码 | 主：ML Kit `InputImage.fromBitmap`；失败回落：ZXing `MultiFormatReader`（纯 Java，无 native 依赖） |
| 多选 | 串行解，每张给独立结果行；命中 1 张即可继续 |
| 失败 | 明确文案「未识别到二维码」+ 「换一张 / 用相机扫」两个出口 |

HEIC 支持取决于系统解码器；API 28+ 一般可用，失败按「图片无法读取」处理，不崩。

### 5.4 权限与降级

| 场景 | 行为 |
|---|---|
| 首次进扫码页 | 请求 `CAMERA`，系统弹窗前置一行品牌说明（为什么需要） |
| 拒绝一次 | 页面提示「可先用相册选图」，相册与手动输入仍可用 |
| 拒绝且不再询问 | 显示「去设置开启」，`ACTION_APPLICATION_DETAILS_SETTINGS` 直达 |
| 相机被占用 | `CameraUnavailableException` → 提示「相机被其他应用占用」+ 重试 |
| 无相机硬件 | 隐藏扫码 CTA，只留相册与手动输入（模拟器/少数设备） |

不申请 `READ_MEDIA_IMAGES`（Photo Picker 不需要），不申请存储写入。

### 5.5 性能预算

| 指标 | 门槛 | 测量方式 |
|---|---|---|
| 冷启动到首页可点 | ≤1.5 s（Pixel 8） | `adb shell am start -W` |
| 进扫码页到首帧 | ≤400 ms | 打点 `onPreviewStreamStateChanged` |
| 单帧解码 P50 / P95 | ≤60 / 150 ms | 分析器内埋点 |
| 扫码命中（30 cm 标准码） | ≤1.5 s | 手工 10 次取中位 |
| 峰值内存 | ≤280 MB | Android Studio Profiler |
| 扫码页 30 s 温升 | 机身不烫手（≤42 ℃） | 红外/电池温度 API |

### 5.6 边界处理

| 输入 | 处理 |
|---|---|
| 一屏多码 | 取 ROI 内面积最大者；结果页提示「检测到 N 个，已选最大」 |
| 条码（EAN/Code128） | 一并识别，结果页标注格式，非 URL 只展示不打开 |
| 超长内容（>2 KB） | 截断展示 + 复制全文，不自动打开 |
| 非 http(s) | 见 §6.5 协议白名单 |
| 空/损坏码 | 停留预览，不打断 |

---

## 六、打开与指纹注入

### 6.1 WebView 配置（逐项定死）

| 设置 | 值 | 原因 |
|---|---|---|
| `javaScriptEnabled` | true | 落地页基本都是 SPA |
| `domStorageEnabled` | true | 同上 |
| `userAgentString` | 合成 UA | 必须先于 `loadUrl` |
| `mediaPlaybackRequiresUserGesture` | false | 视频落地页自动播 |
| `allowFileAccess` / `allowContentAccess` | **false** | 防本地文件读取 |
| `allowUniversalAccessFromFileURLs` | false | 防 file 域跨域 |
| `mixedContentMode` | `MIXED_CONTENT_NEVER_ALLOW` | — |
| `setSupportMultipleWindows` | false | 新窗口一律同 WebView 打开 |
| `safeBrowsingEnabled` | true | 恶意站拦截 |
| `addJavascriptInterface` | **禁用** | 唯一 JS 通道用不到 |
| 第三方 Cookie | `CookieManager.setAcceptThirdPartyCookies` 按「无痕」开关 | 默认关 |
| 缓存 | 无痕模式 `LOAD_NO_CACHE` + 退出清 Cookie | 扫码是「一次性会话」 |

### 6.2 注入清单

用 `WebViewCompat.addDocumentStartJavaScript`（`androidx.webkit` 1.12+，需 `WebViewFeature.DOCUMENT_START_SCRIPT` 可用；不可用则回退 `onPageStarted + evaluateJavascript`，并在日志标注降级）。

| 项 | 注入值来源 | 备注 |
|---|---|---|
| `navigator.userAgent` | 合成 UA | 与 `settings.userAgentString` 同源，避免双值 |
| `navigator.platform` | `Linux armv8l` | Android 固定 |
| `navigator.hardwareConcurrency` | 机型 `soc` 推 8/12 | 缺省 8 |
| `navigator.deviceMemory` | 4/6/8（按机型档位） | 缺省 6 |
| `navigator.maxTouchPoints` | 5 / 10 | 与 `ontouchstart` 一致 |
| `screen.width/height/availWidth/availHeight` | `display.css` 或 `physical/dpr` | 与 `devicePixelRatio` 联动 |
| `window.devicePixelRatio` | 机型密度比 | 与 screen 自洽 |
| `Intl.DateTimeFormat().resolvedOptions().timeZone` | `Asia/Shanghai` | 可配置 |
| WebGL `UNMASKED_VENDOR/RENDERER` | `webgl.vendor/renderer` | 覆写 `getParameter` |
| Canvas 噪声 | 固定 seed（profileId 派生） | 稳定不随机，避免同机两次不一致 |
| `navigator.connection.effectiveType` | netType 映射 | 仅当对象存在 |

注入原则：**只覆写 getter，不伪造不存在的对象**；全部值来自 profile，同一 profile 两次打开必须逐字节一致（可回归）。

### 6.3 时序陷阱

1. `setUserAgentString` 必须在 `loadUrl` 之前；首次导航若走 `loadDataWithBaseURL` 也要先设。
2. document-start 脚本必须在 `loadUrl` 前注册，否则首屏已执行完。
3. Service Worker 注册的请求**不继承**页面 UA 注入（内核层），属已知边界。
4. `about:blank` 上先 `loadUrl` 再设 UA 会污染首个请求——禁止这种写法。

### 6.4 已知识别面（写进设置页「关于 → 伪装边界」）

UA-CH 请求头、WebView 内核版本、TLS 指纹、字体枚举、真实视口与注入 `screen` 的差值、电池/传感器 API。**这些不做，也不假装做了。**

### 6.5 外跳与安全

| 扫码内容 | 行为 |
|---|---|
| `http(s)://` | 内置 WebView 打开（默认）；长按可选「系统浏览器 / 微信」 |
| 纯文本 | 结果页展示 + 复制，不打开 |
| `tel:` / `mailto:` / `sms:` | 二次确认后交给系统 |
| `weixin://` | 二次确认后 `Intent`，失败提示「未安装微信」 |
| `javascript:` / `file:` / `content:` / `intent:` / `data:` | **只展示、只复制，不执行** |
| 无 scheme 的域名 | 补 `https://` 后按 URL 处理，并提示「已补全协议」 |
| 超长 / 二进制 | 展示摘要，提供复制 |

WebView 侧再加一层：`shouldOverrideUrlLoading` 对非 http(s) 一律 `return true`（拦截），由 `UrlPolicy` 决定是否二次确认。

---

### 6.7 代理（APK 必补）

> 补记（2026-11-30）：桌面端的「普通代理 / 流量代理」能力在 APK 里缺失，扫码打开的页面与规格更新都直连出口 IP。以下为 APK 的代理口径。

**作用域**

| 通道 | 是否走代理 | 说明 |
|---|---|---|
| 内置 WebView（扫码目标页） | ✅ Android 10+ | androidx.webkit `ProxyController`，进程内所有 WebView 生效 |
| 规格更新（manifest / 分片） | ✅ 全版本 | `java.net.Proxy`，HTTP/SOCKS5 + Basic 认证 |
| 系统浏览器 / 微信 Intent | ❌ | 交给外部应用，本 App 无法控制 |
| 相机 / 解码 / 本地存储 | — | 无网络 |

**设置项**

- 模式：关闭 / HTTP / SOCKS5；
- 地址 `host:port`，用户名 / 密码可选；
- 「测试连接」：经代理请求规格 manifest（或 HEAD 探针），显示可达与耗时，不记录完整 URL；
- 「仅 Wi-Fi 生效」：默认关。

**实现**

- `ProxyConfig`（domain 模型）+ DataStore 键；密码用 Android Keystore 加密（EncryptedSharedPreferences），日志与报告一律脱敏（复用 `UrlRedaction`）。
- 规格更新：`SpecHttpTransport` 构造 `Proxy(Type.HTTP / Type.SOCKS)`，认证用 `Authenticator`；`SpecUrlPolicy` 仍强制 https（loopback 例外）。代理只改出口，不改 TLS 校验。
- WebView：`ProxyController.getInstance().setProxyOverride(ProxyConfig.Builder().addProxyRule("http://host:port" / "socks5://host:port").build(), executor, callback)`；关闭时 `clearProxyOverride`。
- 版本门槛：`ProxyController` 要求 Android 10（API 29）+ WebView 78。**API 26–28 无法为 WebView 设置进程级代理**，只能依赖系统代理，UI 必须明示，不允许假装生效。
- 认证限制：`ProxyController` 不支持代理认证。带认证的代理只对规格更新可用，WebView 会 407；UI 对「WebView + 认证代理」给出明确提示。
- 切换代理后：新开的 WebView 立即生效；已打开的页面需重新加载（UI 提示）。

**安全与隐私**

- 代理凭据不写日志、不进报告、不进 manifest；DataStore 只存加密后的密文。
- 不实现 VpnService 全局转发 / tun2socks，也不做「每任务多代理」——那是桌面端与后续版本的范围。

**验收**

- 单测：`ProxyConfig` 校验、`Proxy`/`ProxySelector` 构造、代理规则字符串、API gating（29+ 与 26–28）。
- 集成：本机起支持 CONNECT 的 HTTP 代理，断言规格更新请求确实经代理（代理侧记录命中）；SOCKS5 同套。
- 设置页：三种模式、错误提示、测试连接三态、密码遮罩。
- 文档：known-limits 增加「代理的 API 与认证边界」。

---

## 七、UI 设计

### 7.1 信息架构

```text
首页（就绪）
 ├─ 开始扫码 ──▶ 扫一扫（相机）
 │                 ├─ 相册 ──▶ 相册选择 ──▶ 结果
 │                 ├─ 手动输入 ──▶ 结果
 │                 └─ 命中 ──▶ 结果（URL 预览 + 打开）
 ├─ 机型与模式 ──▶ 预设页
 ├─ 最近记录 ──▶ 记录详情（可选）
 └─ 设置 ──▶ 外观 / 扫码 / 浏览器 / 关于
```

### 7.2 六个页面

| # | 页面 | 关键元素 | 出口 |
|---|---|---|---|
| 01 | 首页 · 就绪 | 预设卡（机型 / 系统 / 模式 / 网络）、四段模式切换、主 CTA「开始扫码」、次 CTA「从相册选择」、最近 3 条 | 扫码 / 相册 / 预设 / 设置 |
| 02 | 扫一扫 | 取景框（四角 + 扫描线）、手电筒、相册、手动输入、当前预设胶囊、提示文案 | 结果 / 返回 |
| 03 | 相册导入 | 3 列缩略图网格、多选角标、底部「识别 N 张」、失败提示 | 结果 / 返回 |
| 04 | 结果 / 打开 | 顶部 URL 栏 + 进度、页面骨架、底部结果抽屉（URL、来源、机型、模式、耗时）、按钮「打开 / 复制 / 再扫」 | WebView / 复制 / 重扫 |
| 05 | 机型与模式 | 搜索框、厂商分组列表、单选、UA 摘要预览、底部「保存」 | 返回首页 |
| 06 | 设置 | 外观（跟随系统/浅/深）、打开即扫、声音、震动、无痕、清除 Cookie、版本与 ABI | — |

### 7.3 设计令牌与双主题

唯一来源 `design/tokens.json`（已有 dark/light 两套）。CI 用 `scripts/build_theme.py` 的 Android 目标（新增）生成 `Color.kt`：

| 令牌 | dark | light |
|---|---|---|
| `bg.base` | `#0b0e14` | `#f7f8fb` |
| `bg.surface` | `#0f131b` | `#ffffff` |
| `border.subtle` | `#1c2230` | `#e9ecf3` |
| `text.primary` | `#d7dce6` | `#1e2433` |
| `text.muted` | `#7f8a9d` | `#666d7a` |
| `accent.base` | `#2f6fe0` | `#4f46e5` |
| `status.success` | `#38d39f` | `#1f8f5f` |
| `status.danger` | `#ff6b6b` | `#cf3b3b` |

Material 3 映射：`primary=accent`、`background=bg.base`、`surface=bg.surface`、`surfaceVariant=bg.elevated`、`onSurface=text.primary`、`outline=border.strong`、`error=status.danger`。**禁用 dynamicColorScheme**。

主题切换：`AppCompatDelegate.setDefaultNightMode` 或纯 Compose 的 `LocalThemeMode`；MVP 用后者（不重建 Activity，无闪屏）。启动窗口背景按主题预设，防白闪。

### 7.4 组件清单

| 组件 | 说明 | 复用 |
|---|---|---|
| `ProfileCard` | 机型 + 系统 + 模式 + 网络，点击进预设页 | 首页 |
| `ModeSegmented` | 四段模式切换 | 首页 / 预设页 |
| `ScanViewport` | 相机预览 + 取景框 + 扫描线动画 | 扫一扫 |
| `ResultSheet` | 可拖拽底部抽屉，结果摘要 | 结果页 |
| `DeviceRow` | 机型行（单选、副标题、选中态） | 预设页 |
| `ThemeSegmented` | 跟随系统 / 浅 / 深 | 设置 |
| `StatusPill` | 成功 / 警告 / 失败 | 全局 |

### 7.5 交互细节

- **一次设定，直接扫**：首页保持单主按钮；「打开即扫」打开后，冷启动直接进扫一扫（仍保留 1.5 s 内可返回首页的入口）。
- 扫码命中：冻结帧 + 50 ms 震动 + 短音；静音/震动可在设置关。
- 结果页抽屉可上拉看完整 UA 与耗时，长按复制。
- 返回栈：结果页返回回首页（不是回扫一扫），避免误触重扫；「再扫一次」显式按钮。
- 权限被拒：CTA 变「去设置开启相机」，旁边保留「从相册选择」。

### 7.6 无障碍

对比度 ≥4.5:1（令牌已验证）；所有图标有 `contentDescription`；点击区 ≥48 dp；扫描线动画遵守「减少动态效果」；字号随系统缩放不截断（`sp`）。

---

## 八、数据与隐私

### 8.1 本地数据模型

```sql
-- Room: 扫码记录
CREATE TABLE scan_record (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at  INTEGER NOT NULL,
  raw         TEXT    NOT NULL,          -- 原始内容（可关闭「保留原文」）
  url         TEXT,                      -- 规范化后的 URL（可空）
  format      TEXT    NOT NULL,          -- QR_CODE / EAN_13 / ...
  source      TEXT    NOT NULL,          -- camera / gallery / manual
  profile_id  TEXT    NOT NULL,
  mode        TEXT    NOT NULL,
  opened      INTEGER NOT NULL DEFAULT 0,
  elapsed_ms  INTEGER
);
```

设置（DataStore Preferences）：`profileId`、`osVariant`、`mode`、`netType`、`theme`、`autoScan`、`sound`、`vibrate`、`incognito`、`keepRaw`、`specChannel`、`lastSpecCheckAt`。

规格快照：`specs/current` 指针 + `specs/<data_version>/`（models / shells / versions / manifest），只读挂载给 `SpecRepository`；启动时清理除当前与上一版之外的目录。

### 8.2 不采集

相机帧、相册原图、剪贴板、通讯录、位置、设备标识（IMEI/OAID/AAID）、已安装应用列表。APK 的 `AndroidManifest` 只声明 `CAMERA` 与 `INTERNET`。

### 8.3 日志

只打「事件 + 耗时 + profileId + 结果码」，不打原始 URL 的 query 与二维码原文；release 构建关闭 verbose。

### 8.4 与桌面端的关系（可选，后续）

扫码记录可导出 JSON（`GET /api/v1/...` 对接留到 M4）。本版不做任何自动回传。

---

## 九、构建与发版

### 9.1 工具链

| 项 | 版本 |
|---|---|
| JDK | 17 |
| AGP | 8.7.x |
| Kotlin | 2.0.x（Compose Compiler 插件） |
| Gradle | 8.9（wrapper 锁版本） |
| compileSdk / targetSdk | 35 / 35 |
| minSdk | 26（Android 8.0） |
| CameraX | 1.4.x |
| ML Kit barcode | 17.3.x（bundled） |
| androidx.webkit | 1.12.x |
| Compose BOM | 2024.09.x |

### 9.2 ABI 与产物

```kotlin
android {
  defaultConfig {
    ndk { abiFilters += "arm64-v8a" }   // 只打 arm64-v8a
  }
  // 注意：AGP 8.13 实测不允许 ndk.abiFilters 与 splits.abi 同时声明（构建直接失败）。
  // 因此只保留 abiFilters，不启用 splits；单 ABI 的 APK 不需要 split。
  packaging { jniLibs { useLegacyPackaging = false } }
}
```

产物命名：`SCOPE-Scanner-<versionName>-arm64-v8a.apk`。校验：`aapt2 dump badging` 必须出现 `native-code: 'arm64-v8a'`；`unzip -l` 里 `lib/` 只允许 `arm64-v8a`。

> 说明：armv8 即 ARMv8-A，Android 的 ABI 名是 `arm64-v8a`。不额外出 `armeabi-v7a`：CameraX 与 ML Kit 都支持，但多一套 ABI 只增加体积与测试面。

### 9.3 签名

- `keystore.properties`（不入库，`.gitignore`）：`storeFile / storePassword / keyAlias / keyPassword`。
- `signingConfigs.release` 读该文件；CI 用 Secrets 还原。
- 启用 v2/v3 签名；`zipalign` 由 AGP 处理。
- 发版前 `apksigner verify --print-certs` 校验指纹。

### 9.4 体积预算

| 组成 | 估算 |
|---|---|
| Compose + Material3 + 基础库 | 5.5 MB |
| CameraX（core/camera2/lifecycle/view） | 1.6 MB |
| ML Kit barcode bundled（arm64） | 2.5 MB |
| ZXing core（图片兜底） | 0.5 MB |
| assets（种子 24 机型 + 壳/版本池，177 KB 原始） | 0.2 MB |
| 资源与图标 | 0.5 MB |
| **合计（R8 后，未压缩）** | **≈ 10.8 MB** |

门禁：`> 12 MB` 时 CI 失败并要求说明；`< 8 MB` 视为异常（可能漏打模型）。

### 9.5 版本与渠道

`versionCode = major*10000 + minor*100 + patch`（如 1.0.0 → 10000）。`versionName` 展示在设置页，附 ABI 与机型库条目数。渠道：官网/内网直链侧载；APK 内不做自更新（提示用户下载新版）。

### 9.6 CI 流水线（GitHub Actions）

```text
1. checkout → setup-java 17 → gradle cache
2. python tools/build_spec_pack.py --seed-out app/src/main/assets/spec-seed  # 种子包与 specs 同源
3. ./gradlew :app:testDebugUnitTest                 # 含 UA golden 对拍
4. ./gradlew :app:assembleRelease
5. apksigner verify + aapt2 badging 断言（arm64-v8a）
6. 体积门禁 + 上传 artifact
```

---

## 十、测试计划

### 10.1 单元测试

| 用例 | 断言 |
|---|---|
| UA 对拍 ×200 | 与 Python `build_ua()` 逐字节一致（随机段注入固定源） |
| 缺字段 | 抛 `UaBuildException` 且 code 与 Python 一致 |
| URL 规范化 | `example.com` → `https://example.com`；`javascript:` 不执行 |
| 协议分流表 | §6.5 全表覆盖 |
| 状态机 | 权限拒绝 / 相机占用 / 超时 / 命中 去抖 |
| 多码选择 | 取面积最大 |
| manifest 解析 | 未知 `schema_version` 拒绝；`data_version` 按元组比较（2026.11.30.10 > 2026.11.30.9） |
| 完整性 | sha256 不匹配即失败；文件条数少于 `records` 声明即失败 |
| 签名 | 正确签名通过；改一个字节即 `spec.signature_invalid` |
| 切换与回滚 | staging 失败不动当前快照；成功后指针指向新版；旧版保留 2 份 |

### 10.2 仪器测试

- `WebViewUaInstrumentedTest`：起 WebView，加载本地 `about:blank` + 注入，断言 `navigator.userAgent`、`screen.width`、WebGL renderer 与 profile 一致。
- `ScanCoordinatorTest`：喂假 Bitmap（预生成二维码）走相册链路，断言出结果与耗时。
- Photo Picker contract 回归（API 33/34 各一）。

### 10.3 真机矩阵

| 机型 | 系统 | 关注点 |
|---|---|---|
| Pixel 8 | Android 15 | 基线、CameraX 新 HAL |
| Xiaomi 14 | HyperOS / Android 15 | 权限弹窗文案、后台限制 |
| HUAWEI Mate 60 | HarmonyOS 4 | 无 GMS，ML Kit bundled 必须能跑 |
| vivo X100 | Android 14 | 相机占用与温控 |
| Redmi Note 11 | Android 12 | 低端机帧率与内存 |
| Samsung S23 | Android 14 | 折叠/多窗口无关，验证 WebView 版本 |
| 模拟器 | API 26 | 无相机路径降级 |

### 10.4 性能与稳定性

崩溃率 0（内部 200 次扫码 + 50 次打开）；ANR 0；相机页 5 分钟不崩；WebView 打开 50 个页面无 OOM。

### 10.5 验收清单（DoD）

- [ ] 签名 APK 安装成功，`native-code: 'arm64-v8a'`
- [ ] 相机扫码 10/10 成功（标准码）
- [ ] 相册选图 10/10 解出
- [ ] 预设持久化，冷启动保持
- [ ] 数据链路：首装 24 条种子 → 检查更新后 671 条，`data_version` 与 manifest 一致，断网可用
- [ ] 代理：HTTP/SOCKS5 配置可用、测试连接成功；规格更新走代理；WebView 在 API 29+ 生效，26–28 与认证代理的限制在 UI 明示
- [ ] WebView UA 与预设逐字节一致
- [ ] 深/浅/跟随系统三态全页面无写死颜色
- [ ] 权限拒绝路径可用（相册兜底）
- [ ] 体积 ≤12 MB，冷启动 ≤1.5 s
- [ ] 隐私清单：仅 CAMERA + INTERNET

---

## 十一、里程碑

| 阶段 | 周期 | 交付 | 出口标准 |
|---|---|---|---|
| S0 规格仓库（并行） | 1 周（与 M0 并行） | `scope-device-specs` 建仓、CI 校验/签名/发布、首个 `spec-2026.11.30.1`、两端联调 | 桌面与 APK 拉到同一 `data_version`，种子 → 全量切换成功 |
| M0 骨架与数据 | 1 周 | 工程骨架、CI、种子包构建、manifest 客户端、UA 对拍 200 条 | `assembleDebug` 通过；对拍全绿 |
| M1 扫码 MVP | 2 周 | 相机预览 + ML Kit、相册选图、结果页、WebView 打开 | G2/G3/G5 达成 |
| M2 预设与伪装 | 2 周 | 机型/模式选择、四壳、注入脚本、设置页、记录 | G4 达成；注入仪器测试通过 |
| M3 打磨与发版 | 1.5 周 | 双主题、无障碍、性能调优、签名发版、兼容矩阵 | G1/G6/G7 达成，DoD 全勾 |
| M4 可选 | 1 周 | 记录导出 JSON、与桌面 API 对接、批量入口 | 另行评审 |

关键路径：**M0 的 UA 对拍**是唯一可能返工的点（Kotlin 移植偏差会连带影响 M2），必须前置。设计稿在 M0 并行冻结（本计划的 UI 预览即为基线）。

---

## 十二、风险与对策

| # | 风险 | 影响 | 对策 |
|---|---|---|---|
| R1 | Kotlin UA 合成与 Python 不一致 | 页面看到错误机型 | 200 条 golden 对拍 + 缺字段即抛错，不兜底 |
| R2 | WebView UA-CH 泄漏真实机型 | 高版本 Chrome 站点识别 | 明确边界；必要时用 `X-Requested-With` 无关方案不解决 —— 列入已知限制 |
| R3 | 部分机型 CameraX 取流黑屏 | 无法扫码 | 回退 `Camera2` 路径（CameraX 已封装）；真机矩阵覆盖 |
| R4 | ML Kit bundled 体积超预算 | 分发包过大 | R8 + ABI split + 体积门禁；超限再评估 ZXing 替代 |
| R5 | 相册 HEIC 解码失败 | 部分 iPhone 传图不可用 | 提示「换一张」；后续接 `ImageDecoder` |
| R6 | 注入脚本破坏页面 | 落地页白屏 | 注入包 try/catch，异常上报但不阻断；提供「关闭指纹增强」开关 |
| R7 | 权限引导被 OEM 改写 | 用户找不到设置入口 | 三级降级 + 直达应用详情页 |
| R8 | 扫码被用于非预期用途 | 品牌风险 | 结果只展示/打开/留痕，不自动提交（§2.2） |
| R9 | 规格仓库不可达 / 镜像被墙 | 首次只有 24 条种子 | 种子兜底 + 多镜像 + Release 整包；UI 明示当前 `data_version`，不静默失败 |

---

## 十三、附录

### A 目录结构

```text
android/
  settings.gradle.kts
  build.gradle.kts
  gradle/libs.versions.toml
  app/
    build.gradle.kts
    src/main/
      AndroidManifest.xml
      assets/spec-seed/  # manifest.seed.json + models/android/seed.jsonl + shells/ + versions/
      java/com/scope/scanner/
        MainActivity.kt
        ui/…             # 六屏 + theme
        scan/…           # CameraController / BarcodeDecoder / ScanCoordinator
        spec/…           # SpecRepository / SpecManifest / SpecUpdater
        profile/…        # Snapshot / UaComposer / ProfileRepository
        browser/…        # WebViewHost / FingerprintScript / UrlPolicy
        data/…           # DataStore / Room
    src/test/            # 单测 + golden vectors
    src/androidTest/     # WebView UA 断言
tools/build_spec_pack.py      # 一套脚本产出远端包与种子包
docs/design/ui-preview/scope-scanner/index.html
```

### B 二维码内容分流表

| 前缀 | 处理 | 二次确认 |
|---|---|---|
| `http://` `https://` | WebView 打开 | 否 |
| 无 scheme | 补 `https://` | 否（提示已补全） |
| `tel:` `mailto:` `sms:` | 系统 Intent | 是 |
| `weixin://` | 微信 Intent | 是 |
| `javascript:` `file:` `content:` `intent:` `data:` | 仅展示 + 复制 | — |
| 其他文本 | 展示 + 复制 | — |

### C UA 合成样例（Xiaomi MIX 4 · Android 14 · 微信壳）

```text
Mozilla/5.0 (Linux; Android 14; 2106118C Build/UKQ1.231207.002; wv)
AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/<pool.chrome>
Mobile Safari/537.36 XWEB/<pool.xweb> MMWEBSDK/<pool.mmwebsdk>
MMWEBID/<rand:4-12digits> REV/<rand:40hex>
MicroMessenger/<pool.wechat_ver>(<pool.wechat_hex>) WeChat/arm64 Weixin
NetType/WIFI Language/zh_CN ABI/arm64
```

`<pool.*>` 来自版本池条目，`<rand:*>` 为会话随机段（仅长度与字符集受约束）。

### D 注入脚本骨架

```javascript
(function (p) {
  try {
    var def = function (obj, key, value) {
      Object.defineProperty(obj, key, { get: function () { return value; }, configurable: true });
    };
    def(Navigator.prototype, 'userAgent', p.ua);
    def(Navigator.prototype, 'platform', 'Linux armv8l');
    def(Navigator.prototype, 'hardwareConcurrency', p.cores);
    def(Navigator.prototype, 'deviceMemory', p.memory);
    def(Navigator.prototype, 'maxTouchPoints', p.touch);
    def(Screen.prototype, 'width', p.screen.w);
    def(Screen.prototype, 'height', p.screen.h);
    def(Screen.prototype, 'availWidth', p.screen.w);
    def(Screen.prototype, 'availHeight', p.screen.h);
    def(window, 'devicePixelRatio', p.dpr);
    var gp = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function (n) {
      if (n === 37445) return p.webgl.vendor;
      if (n === 37446) return p.webgl.renderer;
      return gp.call(this, n);
    };
  } catch (e) { /* 注入失败不阻断页面 */ }
})(__SCOPE_PROFILE__);
```

### E UI 预览

`docs/design/ui-preview/scope-scanner/index.html`：六屏静态稿（首页 / 扫一扫 / 相册 / 结果 / 机型与模式 / 设置），支持「跟随系统 / 浅色 / 深色」三态实时切换，零外链、零构建，可直接用浏览器打开或给设计评审截图。

同目录成品截图（2770×4188，DPR 2）：

| 文件 | 说明 |
|---|---|
| `ui-dark.png` | 深色主题 · 六屏全览 |
| `ui-light.png` | 浅色主题 · 六屏全览（设置页「外观」联动为浅色） |

### F 术语

| 术语 | 含义 |
|---|---|
| 壳（shell） | 一套 UA 文法模板 + 常量，见 `specs/shells` |
| 版本池 | 各 App 的可选版本条目集合，见 `specs/versions` |
| 预设（preset） | 机型 × 系统变体 × 模式 × 网络 的一次固定选择 |
| armv8 | ARMv8-A 架构，Android ABI 记作 `arm64-v8a` |
