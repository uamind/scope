# M0 独立审查：DoD、安全与伪造边界

| 项 | 值 |
|---|---|
| 审查对象 | `android/`（SCOPE 巡界扫码器）当前工作树 + `docs/android/*` |
| 审查依据 | [计划书](../plans/2026-11-30-scope-android-scanner-plan.md) §1.3（G1–G8）、§10.5（DoD）、§6.1–§6.5（WebView 与协议）、§4.4（更新算法）、§8.2（不采集）、§9.2–§9.4（ABI/签名/体积） |
| 审查时间 | 2026-11-30 11:40–12:10（Asia/Shanghai） |
| 审查者 | qa-docs（AgentTeams 成员，独立于实现） |
| **结论（第二轮 · t25）** | **passed**：R1–R7 **全部关闭**（R1/R3 带残余说明，见 §8.2）；第一轮结论与逐条证据保留在 §0–§7，关闭核验见 **§8** |
| 计数（第二轮） | closed **7** / open **0** · 新发现 **0** · 残余说明 **3**（生产公钥+真实 URL 属发布材料、仪器测试待真机、工作树未提交） |
| 复审时间 | 2026-11-30 12:06–12:42（t25 第二轮）· 12:52–13:20（t29 第三轮 · 代理 R8） |
| **第三轮（t29 · 代理 R8）** | **passed**：R8 七项全部通过（0 blocker / 0 high / 1 low / 2 info），逐条证据见 **§9** |
| 冲突声明 | `docs/android/{README,architecture,known-limits}.md` 由本次审查者（t20）撰写，故对这三份文档只做「与代码/产物一致性」的事实核验，不作为对文档写作质量的独立背书；本结论针对 DoD 与安全边界。 |

> **阅读顺序**：第二轮（t25）已把第一轮的 7 条 findings 全部关闭，逐条证据在 **§8**；
> §0–§7 是第一轮原始记录（含当时的命令与输出），保留以便追溯「修之前是什么样」，不再代表当前结论。

---

## 0. 一句话结论

被审代码在**安全默认值**上做得干净：无 JS 桥、UA 先于 `loadUrl`、签名先于激活、原子切换、权限 4 条、无图像上行。
掉链子的是**发布数据链路**：生产信任表是空的、公钥加载代码不存在、规格仓库 URL 是占位、
远端 `manifest.sig` 的 `key_id=dev-test` 在仓库里找不到对应公钥——于是 G8「种子 → 全量」在任何构建下都跑不通，
只是失败得安全（fail-closed）。

---

## 1. 方法与命令（全部可复制）

```bash
source android/toolchain.env.sh

# 1) 单测：强制全量重跑（不吃 UP-TO-DATE），再统计 XML
cd android && ./gradlew :app:testDebugUnitTest --rerun-tasks --console=plain
cd app/build/test-results/testDebugUnitTest && python3 - <<'PY'
import glob, xml.etree.ElementTree as ET
n = f = e = s = files = 0
for p in glob.glob('*.xml'):
    r = ET.parse(p).getroot(); files += 1
    n += int(r.get('tests', 0)); f += int(r.get('failures', 0))
    e += int(r.get('errors', 0)); s += int(r.get('skipped', 0))
print(f'classes={files} tests={n} failures={f} errors={e} skipped={s}')
PY

# 2) APK 断言（本机与 CI 同一份脚本）
cd /path/to/repo && bash android/scripts/verify_apk.sh
"$ANDROID_HOME/build-tools/35.0.0/aapt2" dump badging android/app/build/outputs/apk/debug/app-debug.apk \
  | grep -E "package:|native-code|uses-permission|sdkVersion|targetSdkVersion"
"$ANDROID_HOME/build-tools/35.0.0/apksigner" verify --print-certs android/app/build/outputs/apk/release/app-release.apk

# 3) 静态检查（安全默认值）
cd android/app/src/main
rg -n 'addJavascriptInterface' .                                  # 只应出现在注释/守卫里
rg -n 'HttpURLConnection|OkHttp|Socket|upload|multipart' java/ | grep -v '/spec/'   # 应无输出
rg -n 'Color\(0x|Color\.White|Color\.Black|android\.graphics\.Color' java/com/scope/scanner/ui --glob '!theme/**'
rg -n 'spec-keys|fromPem' .                                       # 信任表加载器是否存在

# 4) 签名策略与 UA 时序（人工核对）
rg -n 'SpecSignaturePolicy|FLAG_DEBUGGABLE' java/com/scope/scanner/app/
rg -n 'setUserAgent|loadUrl' java/com/scope/scanner/browser/WebViewHost.kt

# 5) 遥测依赖
cd android && ./gradlew -q :app:dependencies --configuration debugRuntimeClasspath \
  | grep -Ei 'firebase-analytics|play-services-measurement|crashlytics|firebase-common'
```

### 1.1 实测结果

| 命令 | 结果 |
|---|---|
| `:app:testDebugUnitTest --rerun-tasks` | **BUILD SUCCESSFUL in 26s**（34 tasks executed，非缓存） |
| 测试统计 | **classes=45 tests=395 failures=0 errors=0 skipped=0** |
| `verify_apk.sh`（release） | **15/15 通过**，体积 **8.24 MiB**，`native-code: 'arm64-v8a'`，`lib/` 只有 arm64-v8a |
| debug APK | `app-debug.apk` **22,440,986 B**；`targetSdkVersion:'35'`；权限 4 条（见 §4） |
| release 签名者 | `C=US, O=Android, CN=Android Debug`（本机无 `keystore.properties`，debug 兜底；CI 走 Secrets） |
| `rg addJavascriptInterface` | 仅 `WebViewConfig.kt` 注释/校验、`AndroidWebViewPort.kt` 注释，**无调用** |
| 非 spec 包网络出口 | **无输出**（`HttpURLConnection` 只在 `spec/SpecHttpTransport.kt`） |
| 硬编码颜色（`ui/` 排除 `theme/`） | **无输出**（生成的 `ui/theme/Color.kt` 属白名单） |
| 遥测依赖 | **无输出**（无 firebase-analytics / play-services-measurement / crashlytics / firebase-common） |
| `spec-keys` 加载器 | **不存在**（见 R1） |

---

## 2. 计划书 §10.5（DoD）逐项

图例：✅ passed · ❌ failed · ⚠️ unverified（需真机 / 发布材料，**不计入 pass**）

| # | DoD 项 | 结论 | 证据 |
|---|---|---|---|
| 1 | 签名 APK 安装成功 | ⚠️ | 能出 release 包（8,635,744 B）且 `apksigner` v2/v3 通过，但本机是 **debug 证书兜底**，无真机安装记录。CI 有 Secrets→keystore 的正式签名分支（[ci.md](ci.md) §3.2） |
| 2 | `native-code: 'arm64-v8a'` | ✅ | `aapt2 dump badging` 输出该行；`verify_apk.sh` 断言 `lib/` 单 ABI；`app/build.gradle.kts` 只声明 `ndk.abiFilters`、无 `splits.abi` |
| 3 | 相机扫码 10/10（≤1.5 s） | ⚠️ | JVM 侧 `scan/` 共 15 个用例类（状态机/去抖/ROI/NV21/权限策略）全绿；**无真机**、无首帧/命中耗时实测 |
| 4 | 相册选图 10/10（≤1.5 s） | ⚠️ | `scan/gallery` 7 个用例类（降采样/EXIF/ZXing 兜底/多选）全绿；无真机逐张计时 |
| 5 | 预设持久化，冷启动保持 | ✅ | `SettingsStoreTest`（DataStore 落盘/重读）、`ScopeGraphTest`（设置+记录+种子一次接线）、`ScopeViewModelTest`（乐观写回灌）；「冷启动」本身需真机 |
| 6 | 数据链路：24 种子 → 671，`data_version` 一致，断网可用 | ❌ | 断网（种子）✅：`assets/spec-seed` 15 文件、`--check` 逐字节一致、`SpecSeedInstallTest` 通过。**远端更新 ❌**：`trust = SpecTrustStore.Empty`（`app/ScopeGraph.kt:78`）+ 无 `assets/spec-keys/` 加载器 + base URL 占位（`ScopeGraph.kt:37`）+ 规格仓库 `manifest.sig` 的 `key_id=dev-test` 无对应公钥 → 占位 URL 先 404（`spec.network`），URL 指对后仍失败在 `signature_invalid`（无公钥可验）。详见 **R1** |
| 7 | WebView UA 与预设逐字节一致（仪器断言） | ⚠️ | JVM 证据：`WebViewHostTimingTest` 断言 `setUserAgent:<ua>` 先于 `loadUrl`；`UaGoldenTest` 200 条与 Python 逐字节一致。**缺仪器断言**（`app/src/androidTest/` 为空，R3） |
| 8 | 深/浅/跟随系统三态，无写死颜色 | ✅ | `NoHardcodedColorTest`（2/2）+ `ThemeTokensTest`（对拍 `design/tokens.json`）+ 本次 `rg` 扫描无命中；切主题只重组合（`ScopeTheme`） |
| 9 | 权限拒绝路径可用（相册兜底） | ✅ | `ScanGalleryScreensTest.scanScreenWithoutCameraStillOffersGalleryFallback`、`CameraPermissionPolicyTest`（三态）、`ScanCoordinatorTest`（拒绝→Idle + reset） |
| 10 | 体积 ≤12 MB | ✅ | release `8.24 MiB`（`[ OK ] 体积 8.24 MiB <= 上限 12 MiB`）；debug 22.4 MB 不参与门禁 |
| 11 | 冷启动 ≤1.5 s | ⚠️ | 无真机 `am start -W` 记录；代码侧只有「首个快照在 IO 线程、主线程不阻塞」的结构保证 |
| 12 | 隐私清单 | ✅（口径已纠正） | 计划书原文写「仅 CAMERA + INTERNET」，实测合并后是 **4 条**（§4）；文档已按实况改写。断言脚本的**分区标题**仍写旧口径，见 **R4** |

---

## 3. 计划书 §1.3 目标（G1–G8）

| 目标 | 结论 | 证据 / 缺口 |
|---|---|---|
| G1 可安装（Android 8–15 启动无崩溃） | ⚠️ | 无真机；`minSdk 26 / targetSdk 35` 与 `verify_apk.sh` 断言通过 |
| G2 能扫（首帧 ≤400 ms、≤1.5 s、9/10） | ⚠️ | 无真机计时；参数落在 `ScanConfig`（120 ms 节流、ROI 70%、去抖 2 帧）并有单测 |
| G3 能选图（≤1.5 s、多选逐张） | ⚠️ | JVM 解码链路全绿；无真机 |
| G4 能预设（持久化 + UA 摘要与请求头一致） | ✅（持久化）/ ⚠️（请求头一致） | 持久化有 `ScopeGraphTest`/`SettingsStoreTest`；「实际请求头 = 预设 UA」需仪器或抓包 |
| G5 能打开（`navigator.userAgent` 逐字节一致） | ❌ | **没有任何仪器测试**；JVM 只能证明「同一个 UA 字符串被传给 port」，证明不了内核读到的值（R3） |
| G6 双主题（无闪烁、不重建） | ✅ | `ThemeTokensTest` + `NoHardcodedColorTest` + `ScopeTheme` 只重组合；「无闪烁」属真机观感 |
| G7 可发版（签名 APK ≤12 MB、arm64） | ✅ | `verify_apk.sh` 15/15、8.24 MiB、arm64-v8a；CI workflow 静态检查通过（`yq`/`bash -n`，t18 记录） |
| G8 机型更新（24 → 671，`data_version` 一致，断网可用） | ❌ | 同 DoD #6 / **R1** |

---

## 4. 安全与伪造边界专项

| # | 检查项 | 结论 | 证据（file:line / 命令） |
|---|---|---|---|
| S1 | 硬编码颜色 | ✅ | `rg` 排除 `ui/theme/` 后无命中；`NoHardcodedColorTest` 2/2 通过 |
| S2 | UA 是否在 `loadUrl` 之前 | ✅ | `WebViewHost.kt`：`applyConfig → setUserAgent → installScript → loadUrl`（注释标 `§6.3-1/2`）；`WebViewHostTimingTest` 断言索引大小；`BrowserSourceGuardTest` 断言行序；`ScopeWebView.kt:49` 在 factory 里 `host.open(page)`，不存在「先 `about:blank` 再设 UA」 |
| S3 | `addJavascriptInterface` 是否禁用 | ✅ | 全源码无调用；`WebViewConfig.violations()` 把 `javaScriptInterfaceEnabled` 列为违规并让 `WebViewHost.open` 的 `check` 失败；`BrowserSourceGuardTest` 断言字符串不出现 |
| S4 | `sha256` / 验签 / 原子切换 | ✅ | `SpecRepository.stageFile`：长度 → sha256 → records 三重校验（`SpecRepository.kt:260-278`）；验签在 **staging 之前**（`:145-185`）；`writeAtomically` = tmp + fsync + `ATOMIC_MOVE`（`:504-525`）；`pruneSnapshots` 保留 2 份（`:212`）；单测覆盖 sha 不符/records 不符/失败不动旧快照 |
| S5 | ABI | ✅ | `aapt2`：`native-code: 'arm64-v8a'`；`verify_apk.sh` 断言 `lib/` 单 ABI |
| S6 | 权限（4 条实况） | ✅ | `aapt2 dump badging`：CAMERA / INTERNET / `DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` / `ACCESS_NETWORK_STATE`；反查 `VIBRATE`、`READ_MEDIA_*`、`READ/WRITE_EXTERNAL_STORAGE`、`ACCESS_FINE/COARSE_LOCATION`、`RECORD_AUDIO`、`READ_CONTACTS`、`POST_NOTIFICATIONS`、`QUERY_ALL_PACKAGES` **全部无命中** |
| S7 | 图像不上传、不落盘 | ✅ | 非 `spec/` 包无任何网络 API（`rg` 无输出）；`ScanRecordEntity` 无缩略图/BLOB 列（只有 raw/url/format/source/profile/mode/opened/elapsed）；`DataPrivacyTest` 拦 `Bitmap/MediaStore/ClipboardManager/LocationManager/AdvertisingIdClient`；`thumbnailJpeg` 只在内存里传给结果页（t17 契约：取走即释放、不落库） |
| S8 | 种子 → 全量降级 | ⚠️ 半 | 种子安装/离线可用 ✅（`AndroidScopePorts.kt:302-315` 首启解包 + `installSeed`；`SpecSeedInstallTest`）；**远端升级 ❌**（R1） |
| S9 | 无 `manifest.sig` 时的降级是否显式 | ✅ | `SpecRepository.kt:154-163`：`REQUIRE` 直接 `spec.signature_invalid`；`ALLOW_UNSIGNED`（debug）才放行并写 `signed=false`、`isUnsignedRemote=true`、UI 显示「远端·未签名」；签名**存在但不合法**时两种策略都拒绝 |
| S10 | 是否存在「去掉签名即可绕过」 | ⚠️ | release 路径不绕过（缺 sig → 失败）；但 **REQUIRE 读侧不设防**：`currentSnapshot()` 仍返回历史未签名远端快照（`FileSpecSnapshot.kt:42`；`SpecRepositoryUpdateTest:276-289` 固化了该行为）→ **R2** |
| S11 | 激活前是否验签 | ✅ | 顺序：拉 manifest → 校验 schema/版本/kind/min_client → **验签** → 逐文件下载/复用并校验 → 写 staging 元数据 → `activateDirectory` → `writePointer` → `prune`（`SpecRepository.kt:94-233`）；任一失败只删 staging，不动 `current` |
| S12 | ML Kit 遥测未启用 | ✅ | 依赖图无 analytics/measurement/crashlytics/firebase-common；合并清单 `google_app_id` 计数 **0**；代码无 `MlKitLoggingOptions|FirebaseApp|Crashlytics` |
| S13 | 明文策略 | ✅（按决策） | `res/xml/network_security_config.xml`：只有 `base-config cleartextTrafficPermitted="true"` + 系统 trust anchors，**无 `domain-config` 例外表**；Manifest 通过 `android:networkSecurityConfig` 引用（`aapt2 dump xmltree` 可见）；`SpecUrlPolicy` 只允许 https、仅 loopback 允许 http，`HttpUrlTransport.get` 在建连接**前**调用 `requireAllowed`；[known-limits.md](known-limits.md) L15 已从「待定」改为「已允许 + 风险说明」 |

---

## 5. Findings

### R1 · high · 发布数据链路未接线：生产信任表为空 + 无公钥加载器 + 占位 URL

- **现象**：任何构建（release 与 debug）第一次「检查更新」都会失败，且是两层失败叠加：①占位 URL 直接 404 → `spec.network`；②即使把 URL 指对，仓库里 `manifest.sig` 存在但没有任何公钥能验（`key_id=dev-test` 无对应 PEM）→ `spec.signature_invalid` / `unknown_key_id`。两条都让 DoD #6 / G8「种子 → 671」不可达成。
- **证据**：
  - `app/ScopeGraph.kt:78`：`trust = SpecTrustStore.Empty`；`android/app/src/main/assets/` 只有 `spec-seed/`，**没有 `spec-keys/`**；
  - `rg 'fromPem|spec-keys' android/app/src/main`：只有 `SpecSignature.kt` 的**定义**（`:205/:208`），**无任何调用方**——公钥加载代码根本不存在；
  - `ScopeGraph.kt:37-38`：`DEFAULT_SPEC_BASE_URL = "https://raw.githubusercontent.com/scope/scope-device-specs"`（组织名占位，远端不存在；本地规格仓库也没有 git remote）；
  - 规格仓库 `~/Works/scope-device-specs/manifest.sig` 的 `key_id = "dev-test"`，而 `keys/` 下只有 `README.md`（`keys/spec-signing-public.pem` 标注「待加入」）→ 即使 URL 指对，也**没有任何公钥能验证它**；
  - debug 覆盖不了这个洞：`ALLOW_UNSIGNED` 只放行「签名文件**不存在**」，而仓库里 sig 是存在的（`SpecRepository.kt:153-163`）。
- **影响**：用户可见的「检查更新」永远失败；机型库停在 24 条种子；`data_version` 永远 = `seed-2026.11.30.1`。安全上 fail-closed（不会接受伪造数据），所以不是安全 blocker，但它是 M0 数据链路的交付缺口。
- **修复建议（按顺序）**：
  1. 新增 `spec/SpecTrustLoader`：读 `assets/spec-keys/*.pem` → `SpecTrustStore.fromPemMap`（key_id = 文件名去扩展）；`ScopeGraph.create()` 用它替换 `SpecTrustStore.Empty`；空目录时打显式日志（release 下等于「更新不可用」，UI 必须有文案）。
  2. 把签名公钥发布到规格仓库 `keys/spec-signing-public.pem`（私钥只在 Secrets），并随 APK 打包同名 PEM。
  3. 替换 `DEFAULT_SPEC_BASE_URL` 为真实渠道地址（或做成 `BuildConfig`/properties 注入，别硬编码占位）。
  4. 加一条 **release 策略**的端到端用例：本地 `HttpServer` + 测试密钥对 → 真实 PEM 构造 `SpecTrustStore.fromPem` → `checkForUpdate()` 必须 `Activated`；再补「公钥不匹配 → `unknown_key_id`」负例。
  5. UI：未配置公钥/URL 时把「检查更新」置灰或给出「当前构建未配置更新源」的明确文案，而不是每次都弹失败。

### R2 · medium · `REQUIRE` 策略下仍会把未签名远端快照当当前数据用

- **现象**：release 策略的仓库 `currentSnapshot()` 不区分签名状态；历史（debug 期）激活的未签名快照继续被 `UaCatalog`/`Fingerprint` 读取，直到用户手动「检查更新」才被替换。
- **证据**：`FileSpecSnapshot.kt:42`（`isUnsignedRemote` 只是标记）、`SpecRepository.readCurrentSnapshot()` 不检查策略；测试 `SpecRepositoryUpdateTest:276-289` 把该行为固化为预期。
- **影响**：仅在「同一签名证书下先跑过 ALLOW_UNSIGNED 构建」时可达（正式签名 release 与 debug 证书不同，正常升级会被系统拒绝）；本地以 debug key 兜底签名时会真实发生。影响面是机型/指纹数据被污染（无代码执行）。
- **修复建议**：在 `readCurrentSnapshot()` 里加判据——`signaturePolicy == REQUIRE && snapshot.isUnsignedRemote` → 返回 `null`（等价于「没有当前快照」，自动回退种子）；或启动时清理。同步把测试预期改为「release 读不到未签名快照」。

### R3 · medium · 缺仪器测试与真机矩阵，G1/G2/G3/G5 没有设备证据

- **现象**：`android/app/src/androidTest/` 为空；计划书 §10.2 要求的 `WebViewUaInstrumentedTest` 未落地，G5「页面 `navigator.userAgent` 与预设逐字节一致」只有 JVM 侧间接证据（同一 UA 字符串被传给 port + 200 条 golden）。
- **影响**：M0 不要求仪器测试（§11 的 M0 出口是 `assembleDebug` + 对拍全绿），但 **DoD 签收需要它**；CameraX 取流、OEM 权限弹窗、WebView 首屏注入在真机上都没有被验证过。
- **修复建议**：按 §10.2 补 `WebViewUaInstrumentedTest`（加载本地页 + 注入，断言 UA/screen/WebGL）；真机矩阵按 §10.3 跑 G2/G3；评审记录里把这几项标「待真机」而不是「通过」。

### R4 · low · `verify_apk.sh` 的权限分区标题仍是旧口径「仅 CAMERA + INTERNET」

- **证据**：`android/scripts/verify_apk.sh:150`：`section "权限（计划书 §10.5 隐私清单：仅 CAMERA + INTERNET）"`，而同脚本白名单是 4 项（`ALLOWED_PERMISSIONS`）。
- **影响**：断言本身正确，但标题会让人误读为「只允许两条」，正是本次要纠正的口径。
- **修复建议**：改成「CAMERA / INTERNET + 两个库注入项（AndroidX signature / ML Kit datatransport）」，注释指向 [README.md](README.md) §3。

### R5 · low · 被拦截的导航会打印完整 URL（含 query）

- **证据**：`browser/AndroidWebViewPort.kt:55`：`log("blocked navigation: $url -> $decision")`。
- **影响**：违反计划书 §8.3「日志不打原始 URL 的 query」；release 包里该日志仍可达 logcat。
- **修复建议**：只记 `scheme://host/path`（去掉 query/fragment），或记 scheme + 长度 + 决策类型。

### R6 · low · `DataPrivacyTest` 的清单断言只覆盖源码清单

- **证据**：`data/DataPrivacyTest.kt:50` `manifestRequestsOnlyCameraAndInternet` 读的是 `app/src/main/AndroidManifest.xml`，而真实权限来自合并清单（4 条，其中 2 条库注入）。测试名容易被读成「APK 只有两条权限」。
- **修复建议**：改名为 `sourceManifestDeclaresNoForbiddenPermission`，注释指向 `verify_apk.sh` 的合并清单断言（那才是真闸门）。

### R7 · info · 全局明文放行的残余风险（已记录，产品决策）

- `network_security_config` 的 `base-config` 对所有域名放行明文（无 `domain-config`），任何 `http://` 目标页都可被中间人读取/篡改；[known-limits.md](known-limits.md) L15 已写明风险，`SpecUrlPolicy` 也已把更新链路钉成 https-only。
- **建议**：对 `http://` 结果加一次「该站点未加密，继续打开？」确认（`UrlPolicy` 已有 `requiresConfirm` 机制可复用），成本很低；不做也不算阻塞。

---

## 6. 修复顺序与对 M0 出口的判断

| 优先级 | 项 | 说明 |
|---|---|---|
| 1 | R1 | 数据链路是 G8/DoD #6 的唯一硬缺口，需要外部材料（公钥）+ 一次代码改动（assets 加载器） |
| 2 | R2 | 一行判据 + 测试预期调整，防止「未签名数据被当正常数据用」 |
| 3 | R3 | 不在 M0 出口内，但 DoD 签收前必须补（或明确降级为 M1 交付） |
| 4 | R4/R5/R6 | 文案与日志的小改，可一起进 |
| 5 | R7 | 产品决策 |

**对 M0 出口（计划书 §11：`assembleDebug` 通过 + UA 对拍全绿）的判断：✅ 达成**——
`:app:testDebugUnitTest` 395/395、`:app:assembleDebug` 成功、200 条 UA golden 逐字节一致、release 包 15/15 断言通过。

---

## 7. 未覆盖与限制（诚实声明）

- **没有真机/模拟器**：所有结论来自源码、JVM/Robolectric 测试与 APK 静态分析；G1/G2/G3、相机硬件、OEM 权限弹窗、WebView 首屏时序、冷启动耗时都**没有被实测**。
- **没有跑真实发布签名**：release APK 是 debug 证书兜底（`CN=Android Debug`）；CI 的 Secrets 分支只做了静态检查（`yq`/`bash -n`，t18 记录）。
- **没有跑真实远端更新**：规格仓库没有可用公钥（R1），因此「签名通过的远端安装」只有单测里的本地 `HttpServer` 证据。
- **未做依赖许可审计**：不在本任务范围。
- **未提交状态**：`git status` 显示 `android/`、`docs/android/`、`tools/build_spec_pack.py` 仍未跟踪——在 captain 提交前，CI 无法复现本轮任何结论（流程前置，不是代码缺陷）。

---

## 附录 A · 关键证据原文

```text
# 单测（--rerun-tasks）
BUILD SUCCESSFUL in 26s
34 actionable tasks: 34 executed
classes=45 tests=395 failures=0 errors=0 skipped=0

# verify_apk.sh（release）
[ OK ] APK Signature Scheme v3 已启用
[ OK ] minSdkVersion: 26
[ OK ] targetSdkVersion: 35
[ OK ] native-code 含 arm64-v8a（aapt2: arm64-v8a ）
[ OK ] lib/ 只有 arm64-v8a
[ OK ] 种子包已打进 APK（assets/spec-seed/manifest.seed.json）
[ OK ] 权限清单符合白名单: CAMERA INTERNET DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION ACCESS_NETWORK_STATE
[ OK ] 体积 8.24 MiB <= 上限 12 MiB
APK 校验: 15/15 通过，0 失败

# release 签名者
Signer #1 certificate DN: C=US, O=Android, CN=Android Debug

# 权限反查（应为空）
OK: 无振动/存储/定位/媒体/通讯录等权限

# 信任表加载器（应有调用，实际为空）
no callers
```

## 附录 B · 复现入口

```bash
# 全部结论可在 5 分钟内复现
source android/toolchain.env.sh
cd android && ./gradlew :app:testDebugUnitTest --rerun-tasks :app:assembleDebug
cd .. && bash android/scripts/verify_apk.sh
rg -n 'SpecTrustStore.Empty|DEFAULT_SPEC_BASE_URL' android/app/src/main/java/com/scope/scanner/app/ScopeGraph.kt
rg -n 'fromPem|spec-keys' android/app/src/main
```

---

## 8. 第二轮复审（t25，2026-11-30）：R1–R7 关闭核验

### 8.0 验证基线（本轮实跑）

| 命令 | 结果 |
|---|---|
| `./gradlew :app:testDebugUnitTest --rerun-tasks` | **BUILD SUCCESSFUL in 23s**（35 tasks executed）→ **49 类 / 421 条 / 0 失败 / 0 错误 / 0 跳过** |
| `./gradlew :app:assembleDebug :app:assembleDebugAndroidTest` | **BUILD SUCCESSFUL**；androidTest APK `1,040,229 B` |
| `./gradlew :app:assembleRelease --rerun-tasks` | **BUILD SUCCESSFUL in 45s**（56 tasks executed） |
| `bash android/scripts/verify_apk.sh` | **15/15**；体积 **8.25 MiB**；`native-code 'arm64-v8a'`；权限 4 条；release 内 `spec-keys` 计数 **0** |
| `python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed` | **exit 0**（15 文件逐字节一致，`seed-2026.11.30.1`） |
| `uv run python scripts/build_android_theme.py --check` | **exit 0**（4 个生成物与 `design/tokens.json` 一致） |

> t24 在并发窗口报的 `SpecRepositoryUpdateTest.releasePolicyReinstallsPreviouslyUnsignedSnapshot` 失败**已不复现**：t22 把该用例改成「先断言 `currentSnapshot()` 为 null，再重新下载签名包」，本轮 421/421 全绿（见 §8.2-4）。

### 8.1 逐条关闭

| # | 第一轮问题 | 第二轮结论 | 证据 | 残余 |
|---|---|---|---|---|
| R1 | 信任表空 + 无公钥加载器 + 占位 URL | **closed** | 新增 `spec/SpecTrustLoader.kt`（扫 `assets/spec-keys/*.pem`，key_id=文件名，逐条失败进 `SpecTrustStatus.failures` 并打日志，空目录显式日志）；`app/ScopeGraph.kt:70` 用它替换 `SpecTrustStore.Empty`，`:113-114` 把 keyIds/failures 传给 UI。占位常量已删：`BuildConfig.SPEC_BASE_URL`（`app/build.gradle.kts:99-104`，`buildConfig = true`），生成物 `BuildConfig.java:13` = `""`（debug 与 release 均为空）。UI：`SettingsScreen.kt:133-155` 显示「数据源 未配置 / 信任公钥 …」并 `enabled = canCheckForUpdate`；`ScopeViewModel.kt:155-171` 在禁用态直接返回 `spec.not_configured` / `spec.trust_keys_missing`，不请求网络、不写 `lastSpecCheckAt`（写入在 `:173`，守卫之后）。E2E：`SpecTrustEndToEndTest` 2 条全绿（Activated + `signatureKeyId=t22-test-key`；`UNKNOWN_KEY_ID` 拒绝且不激活、不留指针）。密钥隔离：debug APK 含 `t22-test-key.pem` 1 个，release **0** 个（`unzip -l | grep -c`），`src/main/assets` 只有 `spec-seed`。CI：`.github/workflows/android.yml:195,200` 注入 `vars.SCOPE_SPEC_BASE_URL` → `-Pscope.specBaseUrl`。文档：`docs/android/release-data-path.md`（生成/发布/打包/配置/轮换/排查/当前状态） | 生产公钥与真实 URL 仍未配置 → release「检查更新」按设计置灰 |
| R2 | REQUIRE 读侧仍供给未签名远端快照 | **closed** | `SpecRepository.readCurrentSnapshot()` 增加判据：`signaturePolicy == REQUIRE && snapshot.isUnsignedRemote` → 记日志并返回 null（等价无快照、回退种子）；新增用例 `releasePolicyDoesNotServeUnsignedRemoteSnapshot`（REQUIRE 读 null、ALLOW_UNSIGNED 仍可读），原用例改为「先断言 null 再重新下载签名包」；两用例在 XML 中 0 失败 | 无 |
| R3 | 仪器测试缺位、G5 无设备证据 | **closed（按本轮口径）** | `androidTest/.../WebViewUaInstrumentedTest.kt`（306 行，3 条用例：UA 逐字节 + appVersion + screen + dpr；时区与 WebGL（无扩展 assume 跳过）；只给 UA 时不注入 screen）；`assembleDebugAndroidTest` 成功（产物 `app-debug-androidTest.apk` 1,040,229 B）；KDoc 明写「源码完成、待真机执行」+ 设备要求（Android 8.0+、WebView ≥ 74、无网络、`connectedDebugAndroidTest` 命令） | 尚未在真机执行，G5 最终证据待该命令 |
| R4 | `verify_apk.sh` 权限标题写「仅 CAMERA + INTERNET」 | **closed** | 标题由 `ALLOWED_PERMISSIONS` 的 `wc -w` 动态生成；实跑输出「权限（合并清单实际 4 条；源码清单只有 CAMERA + INTERNET）」+ 白名单 4 条；脚本 15/15 通过 | 无 |
| R5 | 拦截导航日志打完整 URL（含 query） | **closed** | 新增 `browser/UrlRedaction.kt`：`forLog` 只输出 `scheme://host[:port]`（连 path 都去掉、剥 userinfo、非 http(s) 只留 `scheme:`、无 scheme → `(opaque)`），`decisionKind` 只给类型串；`AndroidWebViewPort.kt:57-58` 与 `WebViewHost.kt:120` 两处都改用它；`UrlRedactionTest` 7 条全绿（query/fragment/path/userinfo/javascript payload 全不外泄） | 无 |
| R6 | `DataPrivacyTest` 只覆盖源码清单、命名易误读 | **closed** | 方法改名 `sourceManifestDeclaresNoForbiddenPermission`，类与方法注释写明「只读源码清单；合并后 APK 实际 4 条，APK 级闸门在 `verify_apk.sh`，两者不互相替代」；用例通过 | 无 |
| R7 | 明文 http 全局放行（产品决策） | **closed** | `UrlDecision.OpenInternal` 新增 `requiresConfirm`（默认 false）+ `UrlPolicy.kt:87` 对 `http` 置 true（https/补全域名/协议相对 false）；`ResultScreen` 在加载前弹「明文连接，继续打开？」确认，确认才 `markResultOpened` + 进 WebView，取消不 loadUrl、不写 opened；6 条用例全绿（`cleartextHttpNeedsConfirmationBeforeLoading` / `cancelingCleartextConfirmationKeepsPageClosed` / `httpsOpensWithoutConfirmation` / `javascriptResultIsNeverOpenable` / `plainTextResultIsNotOpenable` / `UrlPolicyTest` 的 `"http requires confirmation while https does not"`）；`known-limits` L15 增补「结果页确认（t24 / R7）」、`ui-state.md:98` 同步 | 明文风险本身仍在，已由确认对话框 + 文档承担 |

### 8.2 残余与非阻塞项

1. **生产公钥 + 真实数据源 URL 未配置**：release 的「检查更新」按设计禁用（UI 显式原因 + 按钮置灰 + 不写 `lastSpecCheckAt`）。这是发布材料而非缺陷；配置步骤见 [release-data-path.md](release-data-path.md) §2–§4。G8 的「671 机型在线更新」仍需该材料才能端到端证明。
2. **仪器测试未在真机执行**：G5 的最终证据仍待 `./gradlew :app:connectedDebugAndroidTest`；源码、编译、设备要求与跳过条件都已就位。
3. **工作树仍未提交**：`android/`、`docs/android/`、`tools/build_spec_pack.py` 仍未跟踪 → CI 无法复现本轮结论（流程前置）。
4. **并发窗口的假红已消失**：t24 观测到的 `releasePolicyReinstallsPreviouslyUnsignedSnapshot` NPE 属 t22 改代码/改测试的时间差，本轮全量重跑 421/421 绿，可判定为已收敛，不是回归。

### 8.3 结论

**passed**：R1–R7 全部关闭；上一轮通过的安全默认值（无 JS 桥、UA 先于 `loadUrl`、签名先于激活、原子切换、权限 4 条、无图像上行、无遥测）本轮复查无回归；
DoD 中可离线验证的项保持通过，剩余两项（G8 在线更新、G5 真机断言）属**发布材料与设备执行**，不阻塞当前工作树的技术验收。

### 8.4 本轮复现命令

```bash
source android/toolchain.env.sh
cd android
./gradlew :app:testDebugUnitTest --rerun-tasks
./gradlew :app:assembleDebug :app:assembleDebugAndroidTest
./gradlew :app:assembleRelease --rerun-tasks
cd .. && bash android/scripts/verify_apk.sh
python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
uv run python scripts/build_android_theme.py --check
# R1 关键点：debug 有测试公钥、release 没有
unzip -l android/app/build/outputs/apk/debug/app-debug.apk   | grep -c 'spec-keys/'
unzip -l android/app/build/outputs/apk/release/app-release.apk | grep -c 'spec-keys/'
```

---

## 9. 第三轮复审（t29，2026-11-30）：代理实现（R8）

> 审查对象：t26（代理核心 + 规格更新走代理）/ t27（WebView ProxyController 接线）/ t28（设置页代理组）。
> 只审代理相关的七个面，不重复 §2–§4 的 DoD 结论；不修改被审代码。

### 9.0 判定

**passed**：R8 七项全部通过；**0 blocker / 0 high / 1 low / 2 info**。低危项与 info 都不构成凭据泄漏、
策略绕过或「假装生效」，列在 §9.3 供后续加固。

### 9.1 七项核验

| # | 检查项 | 结论 | 证据 |
|---|---|---|---|
| 1 | 凭据不落日志 / 报告 / manifest | ✅ | `ProxyConfig.toString` 对 username/password 打码、`endpoint()` 只给 `scheme://host:port`（`proxy/ProxyConfig.kt:54-84`）；`ProxyAuthenticator.toString` 打码（`proxy/ProxySupport.kt:104`）；`ProxyTestResult.message` 只含 endpoint + 结果码（`proxy/ProxyTester.kt:69/76/83/94`）；全源码 `Log 调用中的 password 字样扫描` 无命中；release APK dex 里测试用密码 `s3cret-token` 出现 **0** 次（`unzip -p … classes*.dex | strings | grep -c`）；`AndroidManifest` 无 proxy/password；docs 只写规则不写值；用例 `ProxyConfigTest.endpointAndToStringNeverLeakCredentials` 与 `SettingsProxyScreenTest.passwordIsMaskedAndNeverShownAsPlainText` |
| 2 | 密码存储确为加密，非明文 DataStore | ✅ | `data/ProxyCredentialVault.kt`：`EncryptedSharedPreferences` + `MasterKey(AES256_GCM)`（security-crypto 1.1.0）；Keystore 初始化失败退回 `SessionProxyCredentialVault`（只在内存，不落盘）；DataStore 键只有 mode/host/port/username/wifiOnly（`proxy/ProxyStore.kt:76-82`、`data/SettingsStore.kt:125-129`），历史明文键 `proxyPassword` 写入时删除（`SettingsStore.kt:181`）；用例 `ProxySettingsPersistenceTest.proxyPasswordGoesToVaultNotDataStore` / `legacyPlaintextPasswordIsRemovedOnWrite`、`ProxyStoreTest.savesNonSensitiveFieldsToDataStoreAndPasswordToVault` |
| 3 | SpecUrlPolicy 未被代理绕过（仍 https-only，loopback 例外） | ✅ | `spec/SpecHttpTransport.kt`：`SpecUrlPolicy.requireAllowed(url)` 在**取代理配置与 openConnection 之前**执行；策略本身仍是 https 任意域名 + http 仅 loopback（`spec/SpecUrlPolicy.kt`）；用例 `ProxyRoutingTest.publicHttpIsRejectedBeforeProxyIsContacted`（代理侧 0 连接）+ `SpecUrlPolicyTest` 5/5；代理只改出口不改 TLS（CONNECT 后仍是端到端 TLS） |
| 4 | WebView ProxyController 的 API gating / clear / 407 提示 | ✅ | `browser/WebViewProxy.kt:114-142` 判定顺序写死：平台门槛 → 配置校验 → 认证 → clear/apply → 失败映射；`ProxyControllerProxyGateway.kt:50-57` 的 `ensureSupported` 主动抛 `ProxyOverrideException`（不静默空转），回调 5s 超时；用例 `WebViewProxyTest` 13 条（api29 apply、socks5 rule、mode off/null clear、认证拒绝且不碰 gateway、invalid 不碰、失败映射、reload hint、不扰动 open 顺序）+ `WebViewProxyRobolectricTest` 3 条（真实 `Build.VERSION.SDK_INT`：sdk 26/28/33） |
| 5 | API 26–28 明示不生效 | ✅ | 同上；文案「Android X 不支持给 WebView 设置代理（需要 Android 10+）；请改用系统代理或升级系统」（`WebViewProxy.kt:47-52`）；`WebViewProxyTest` 的 `api 26 27 28 never touch the gateway`（gateway 调用 0 次）与 Robolectric sdk 26/28 用例；`SettingsProxyScreenTest.apiBelow29ShowsUnsupportedCopyFromProxyStatus` |
| 6 | 关闭代理后行为回到直连 | ✅ | 三层都验：①java.net —— `ProxySupport.javaProxy` 对 OFF 返回 null、`apply` 清 `Authenticator`（`ProxySupport.kt:57-72`）→ `ProxyRoutingTest.proxyOffKeepsDirectBehavior`；②WebView —— mode OFF/null → `gateway.clear()` → `ProxyStatus.Cleared` → `WebViewProxyTest` 的 `mode off clears the override` / `null config clears the override`；③UI —— 关闭时固定显示「直连：未使用代理」，不依赖平台能力（`SettingsScreen.kt:491-496`）→ `SettingsProxyScreenTest.offModeShowsDirectConnectionAndNoProxyFields` / `switchingToOffSavesDirectConnection` |
| 7 | 全量单测 + assembleRelease + verify_apk + seed/theme | ✅ | 见 §9.2 |

### 9.2 验证基线（本轮实跑）

| 命令 | 结果 |
|---|---|
| `./gradlew :app:testDebugUnitTest --rerun-tasks` | **BUILD SUCCESSFUL in 37s**（35 tasks executed）→ **60 类 / 496 条 / 0 失败 / 0 错误 / 0 跳过** |
| 其中代理与地址策略相关 | **72 条全绿**：ProxyConfig 8、ProxyStore 5、ProxySupport 8、ProxyTester 5、ProxyRouting 5、ProxySettingsPersistence 2、SettingsProxyScreen 11、ProxyDraft 7、WebViewProxy 13、WebViewProxyRobolectric 3、SpecUrlPolicy 5 |
| `./gradlew :app:assembleRelease` | **BUILD SUCCESSFUL in 1m37s**；APK `8,771,096 B`（8.36 MiB） |
| `bash android/scripts/verify_apk.sh` | **15/15**；体积 8.36 MiB；`native-code 'arm64-v8a'`；权限仍 4 条 |
| `python3 tools/build_spec_pack.py --check --seed-out …` | **exit 0**（15 文件逐字节一致） |
| `uv run python scripts/build_android_theme.py --check` | **exit 0**（4 个生成物一致） |

**旁证（t30 已进树、owner 尚未标记完成）**：`Socks5TransportRoutingTest` 4/4 通过 ——
`socks5NoAuthHandshakeAndConnectReachTheOrigin`、`socks5WithVaultCredentialsAuthenticatesAndConnects`（RFC1929 认证）、
`socks5WrongPasswordIsRejectedBeforeConnect`、`socks5ThroughProxyTesterReportsSuccess`。
这补上了 t26 里「SOCKS5 只验了 `Proxy.Type.SOCKS` 构造」的边界；本轮只作旁证引用，正式结论以 t30 交付为准。

### 9.3 低危与建议（不阻塞）

| id | 级别 | 问题 | 建议 |
|---|---|---|---|
| N1 | low | `data.ProxySettings` 是含 `password: String` 的 data class 且**未覆写 toString**；默认 toString 会带明文，`SettingsState` 又包含它。当前**没有**日志点打印它们（`rg` 已验证），但未来任何 `Log.d(state)` / 崩溃附加信息都可能泄漏 | 在 `ProxySettings` 覆写打码 `toString`（或把密码移出 data class 主构造），与 `proxy.ProxyConfig` 对齐 |
| N2 | low | `EncryptedProxyCredentialVault.create` 在 Keystore/加密初始化失败时**静默**退回会话内存 vault（`ProxyCredentialVault.kt:61-75`）：用户看到「已保存」，重启后密码丢失，没有日志或提示 | 加一条显式日志 + UI 提示「密码仅本次会话有效」；不要静默降级 |
| N3 | info | API < 29 且 `mode=OFF` 时，`WebViewProxy.configure` 先命中平台门槛，返回 `Unsupported` 而不是 `Cleared`（`WebViewProxy.kt:116`）。UI 用 `enabled=false` 显示「直连」，用户可见无误 | 记录语义：直接消费 `proxyStatus` 的调用方不要把它当「关闭失败」 |
| N4 | info | transport 用 `instanceFollowRedirects = true`，重定向目标不再过 `SpecUrlPolicy`；跨协议重定向 JDK 默认不跟随（本轮未在 Android 实现上单独验证），https→http 降级不成立，但 https→https 跨域跳转会被跟随 | 若要钉死「每一跳都 https」，关掉自动跟随并对每跳复检 |
| N5 | info | `ProxyTester` 把 HTTP 404 判为「连通」（`ProxyTester.kt:71`），语义是「代理可达」，文案带状态码，不会误读成「数据可用」 | 保留；文档已写明语义 |

### 9.4 本轮复现命令

```bash
source android/toolchain.env.sh
cd android
./gradlew :app:testDebugUnitTest --rerun-tasks      # 60 类 / 496 条
./gradlew :app:assembleRelease                      # 8.36 MiB
cd .. && bash android/scripts/verify_apk.sh         # 15/15
python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
uv run python scripts/build_android_theme.py --check

# 凭据不外泄：发布包 dex 里不应出现测试密码
unzip -p android/app/build/outputs/apk/release/app-release.apk 'classes*.dex' | strings | grep -c 's3cret-token'

# 代理相关用例
cd android && ./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.proxy.*' \
  --tests 'com.scope.scanner.browser.WebViewProxy*' --tests 'com.scope.scanner.ui.SettingsProxyScreenTest'
```
