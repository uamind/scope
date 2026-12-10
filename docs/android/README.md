# Android 文档 · 从零构建

本目录是 `android/`（SCOPE 巡界 Android 扫码器）的文档集合。新同事按 **§1** 抄命令即可从零构建；
要理解代码先读 [architecture.md](architecture.md)；要知道「什么伪装不了」读 [known-limits.md](known-limits.md)。

| 文档 | 内容 | 什么时候读 |
|---|---|---|
| **本文** | 从零构建、隐私清单（APK 实况）、文档地图、排错 | 第一次进项目 |
| [architecture.md](architecture.md) | 分层与依赖方向、跨模块契约、四条主时序、线程模型、落地状态 | 改代码前 |
| [known-limits.md](known-limits.md) | 能力边界：UA-CH / 内核 / 真实视口 / JS-SDK / 其它（计划书 §2.1 §2.3 口径） | 对外解释「能不能过风控」 |
| [toolchain.md](toolchain.md) | JDK/SDK/Gradle/AGP/Kotlin/Compose 版本矩阵、依赖上限、安装与排错 | 升级依赖 / 换机器 |
| [spec-manifest.md](spec-manifest.md) · [spec-repository.md](spec-repository.md) | manifest 契约与校验、增量更新 / 验签 / 原子切换 | 碰数据层 |
| [release-data-path.md](release-data-path.md) | 发布链路：生成密钥、发布公钥、配置 SPEC_BASE_URL、轮换、故障排查 | 发版 / 接通在线更新 |
| [ua-composer.md](ua-composer.md) | UA 合成的 Kotlin 移植、错误码、200 条对拍 | 碰 UA |
| [scan-pipeline.md](scan-pipeline.md) · [gallery-pipeline.md](gallery-pipeline.md) | 相机链路 / 相册解码 | 碰扫码 |
| [storage.md](storage.md) | DataStore 键契约、Room 表与迁移 | 碰设置 / 记录 |
| [ci.md](ci.md) | CI 流水线、版本号、三种签名状态、体积门禁 | 发版 |
| [build-report.md](build-report.md) | t19 集成构建报告：命令与耗时、395 条单测、APK 实况（权限/ABI/明文 http）、失败与修复 | 复现构建 / 排查集成问题 |
| [`android/README.md`](../../android/README.md) | 包结构、跨模块契约表、六屏导航、测试夹具 | 看工程全貌 |
| [开发计划书](../plans/2026-11-30-scope-android-scanner-plan.md) | 需求、决策、DoD、真机矩阵 | 对口径 |
| [UI 预览](../design/ui-preview/scope-scanner/index.html) | 六屏静态稿 · 深/浅/跟随系统三态（[深色图](../design/ui-preview/scope-scanner/ui-dark.png) / [浅色图](../design/ui-preview/scope-scanner/ui-light.png)） | 对视觉 |

---

## 1. 从零构建（约 10 分钟，首次下载依赖）

### 1.0 前置

| 需要 | 版本 | 说明 |
|---|---|---|
| 操作系统 | macOS arm64 或 Linux x86_64 | 本机实测 macOS 27.3 / Apple M1 Pro；CI 是 ubuntu-latest |
| JDK | **17** | 不要用 21/25：AGP 8.13 要求 ≥17，矩阵只承诺 17（见 toolchain.md §1） |
| Android SDK | **platforms;android-35** + build-tools 35.0.0 + platform-tools | compileSdk/targetSdk 35、minSdk 26 |
| Gradle | **不用装** | 仓库自带 wrapper 8.14.3（带 SHA-256 校验），系统 Gradle 9.x 不许用 |
| Python（可选） | 3.12+（仓库 `.python-version` 钉 3.12；系统 `python3` 3.15 实测也可） | 只在重建种子包 / 主题 / UA 夹具时需要；`uv run python …` 与 `python3 …` 等价 |

### 1.1 装工具链（一次性）

macOS（本机路径即下表脚本默认值）：

```bash
brew install openjdk@17                                     # keg-only：不 link，避免抢系统 JDK
sdkmanager --list_installed                                 # 来自 Homebrew cask android-commandlinetools
yes | sdkmanager --licenses                                 # 全部接受（否则构建期报 license）
sdkmanager "platforms;android-35" "build-tools;35.0.0" "platform-tools"
```

Linux / CI 用 `android-actions/setup-android@v3` + `setup-java@v4`，见 [ci.md](ci.md) §1。
装完复核（`sdkmanager --list_installed` 里应出现上面三项）：

```bash
sdkmanager --list_installed | grep -E 'platforms;android-35|build-tools;35.0.0|platform-tools'
```

### 1.2 固定工具链环境

仓库根目录执行（**每个新终端都要 source 一次**，它会把 `JAVA_HOME` 钉到 JDK 17、`ANDROID_HOME` 钉到 SDK 根）：

```bash
source android/toolchain.env.sh
```

```text
SCOPE Android toolchain: JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home
SCOPE Android toolchain: ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
```

脚本自带前置检查：JDK 17 或 `platforms/android-35` 缺失会直接报错并给出安装命令。
路径不同时用变量覆盖，不要改脚本：

```bash
JAVA_HOME_17=/path/to/jdk17 ANDROID_HOME=/path/to/sdk source android/toolchain.env.sh
```

### 1.3 确认 wrapper（别用系统 Gradle）

```bash
cd android
./gradlew --version
```

期望输出关键行（实测）：

```text
Gradle 8.14.3
Launcher JVM:  17.0.21.1 (Homebrew 17.0.21.1+0)
```

`SDK location not found` 时检查 `android/local.properties` 的 `sdk.dir`（该文件是本机文件，不入库）。

### 1.4 构建 debug 包

```bash
cd android
./gradlew :app:assembleDebug
```

```text
BUILD SUCCESSFUL
# 产物：android/app/build/outputs/apk/debug/app-debug.apk
```

自检产物（ABI、版本、权限一次看全）：

```bash
"$ANDROID_HOME/build-tools/35.0.0/aapt2" dump badging \
  app/build/outputs/apk/debug/app-debug.apk | grep -E "package:|native-code|uses-permission"
```

```text
package: name='com.scope.scanner' versionCode='10000' versionName='1.0.0' ... compileSdkVersion='35'
uses-permission: name='android.permission.CAMERA'
uses-permission: name='android.permission.INTERNET'
uses-permission: name='com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION'
uses-permission: name='android.permission.ACCESS_NETWORK_STATE'
native-code: 'arm64-v8a'
```

四条权限为什么是这四条，见 **§3**（不要以为源码清单里只有两条就等于 APK 只有两条）。

### 1.5 跑单测（CI 会拦，本地也别跳）

```bash
cd android
./gradlew :app:testDebugUnitTest
```

实测：**37 个测试类 / 367 条用例 / 0 失败 / 0 跳过**（2026-11-30 11:10 快照；t17/t19 合入后数字会涨，
以命令输出为准），全套跑在 JVM 上（含 Robolectric 的六屏导航），不需要模拟器或真机。首次运行 Robolectric 会从 Maven 下 `android-all`，离线环境需提前预热缓存。

只跑某个域：

```bash
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.profile.*'   # UA 对拍 + 契约
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.spec.*'      # manifest / 更新 / 验签
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.ui.*'        # 导航 / 路由 / 状态 / 配色门禁
```

### 1.6 装到真机（可选）

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

只发 `arm64-v8a`：`armeabi-v7a` 的 32 位设备装不上（计划书 §9.2 的取舍，见 known-limits L10）。

### 1.7 出 release 包 + 断言（可选，发版必做）

```bash
cp android/keystore.properties.example android/keystore.properties   # 按注释填 storeFile/密码/别名
source android/toolchain.env.sh
cd android && ./gradlew :app:assembleRelease -Pscope.requireReleaseSigning=true
cd .. && bash android/scripts/verify_apk.sh                          # 默认校验 release APK
```

没有 `keystore.properties` 时 release 会退回 debug 签名（可装可验，不可发布）；
`-Pscope.requireReleaseSigning=true` 会在配置阶段直接拒绝这种兜底。三种签名状态的取舍见 [ci.md](ci.md) §3.3。

### 1.8 一次跑完（等价 CI 的本地序列）

```bash
source android/toolchain.env.sh
python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed \
  && uv run python scripts/build_android_theme.py --check \
  && ( cd android && ./gradlew :app:testDebugUnitTest :app:assembleDebug )
```

三条都应通过，输出分别形如：

```text
OK  android/app/src/main/assets/spec-seed  与生成器输出逐字节一致（15 个文件，data_version=seed-2026.11.30.1）
校验通过：4 个生成物与 design/tokens.json 逐字节一致。
BUILD SUCCESSFUL
```

### 1.9 本机实测记录（2026-11-30）

| 命令 | 结果 |
|---|---|
| `source android/toolchain.env.sh` | `JAVA_HOME` = JDK 17.0.21.1，`ANDROID_HOME` = `/opt/homebrew/share/android-commandlinetools` |
| `./gradlew --version` | Gradle 8.14.3（wrapper），Launcher JVM 17.0.21.1 |
| `./gradlew :app:assembleDebug` | BUILD SUCCESSFUL in 19s（增量；clean 构建见 [ci.md](ci.md) §8） |
| `./gradlew :app:testDebugUnitTest` | BUILD SUCCESSFUL，37 类 / 367 条 / 0 失败（当时的树） |
| `python3 tools/build_spec_pack.py --check ...` | exit 0，15 个文件与生成器逐字节一致 |
| `uv run python scripts/build_android_theme.py --check` | exit 0，4 个生成物与 `design/tokens.json` 一致 |
| `aapt2 dump badging ...` | `native-code: 'arm64-v8a'`、4 条权限（见 §3） |

---

## 2. 目录速查

```text
android/
├── settings.gradle.kts · build.gradle.kts · gradle.properties
├── gradle/libs.versions.toml          # 依赖版本单一来源（改版本只改这里）
├── gradlew · gradle/wrapper/          # Gradle 8.14.3，带 distributionSha256Sum
├── local.properties                   # 本机 sdk.dir（不入库）
├── toolchain.env.sh                   # 钉 JAVA_HOME / ANDROID_HOME
├── version.properties                 # versionName 唯一来源（versionCode 由它推导）
├── keystore.properties.example        # 签名模板（真实文件不入库）
├── scripts/verify_apk.sh              # 签名 / ABI / 版本 / 体积 / 权限断言
└── app/
    ├── build.gradle.kts               # compileSdk 35 / minSdk 26 / abiFilters=arm64-v8a / R8
    ├── schemas/                       # Room 导出的 schema（迁移测试用）
    └── src/
        ├── main/AndroidManifest.xml   # 源码只声明 CAMERA + INTERNET
        ├── main/assets/spec-seed/     # 随包种子（24 机型 / 41 变体 + 5 壳 + 5 版本池）
        ├── main/java/com/scope/scanner/{app,ui,scan,profile,spec,browser,data}/
        │   └── app/ = 装配根（ScopeGraph + AndroidScopePorts）；ui/state/ 定义端口
        ├── test/                      # JVM 单测 + UA 对拍夹具
        └── androidTest/               # 目前为空（仪器测试待补，见 architecture.md §9）
```

---

## 3. 隐私清单（合并后 APK 的实况）

**不要照着源码清单宣称「只有 CAMERA + INTERNET」**——`AndroidManifest.xml` 只写了两条，
但依赖库会注入另外两条。以下是从 `aapt2 dump badging` 与 manifest 合并报告里读出来的**真实四条**：

| # | 权限 | 保护级别 | 来源（可复查） | 运行时会弹窗？ | 用途 |
|---|---|---|---|---|---|
| 1 | `android.permission.CAMERA` | dangerous | 本项目 `app/src/main/AndroidManifest.xml` | **会**（首次进扫码页） | 相机预览 + 解码；拒绝后相册/手输仍可用（计划书 §5.4） |
| 2 | `android.permission.INTERNET` | normal | 本项目同文件 | 不会 | ①内置 WebView 打开用户扫到的 URL；②规格仓库 manifest/分片下载 |
| 3 | `android.permission.ACCESS_NETWORK_STATE` | normal | **ML Kit 传递依赖** `com.google.android.datatransport:transport-backend-cct:2.3.3` 注入 | 不会（安装即授予） | 库内部判断「当前能不能发」；本项目代码**没有**用 `ConnectivityManager`，也不读网络状态 |
| 4 | `com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` | **signature**（自用） | `androidx.core:core:1.16.0` 自动注入 | 不会 | 保护 AndroidX 内部 `registerReceiver` 的广播不被外部应用伪造；不是设备能力，也不授予任何第三方 |

没有存储权限（相册走 Photo Picker / `ACTION_OPEN_DOCUMENT`）、没有定位、没有通讯录、没有
`READ_MEDIA_IMAGES`、没有后台相机、**没有振动权限**（命中反馈用 Compose haptic + `ToneGenerator`，
零权限方案，见 [scan-pipeline.md](scan-pipeline.md) §8）。

自己核验（三条命令，逐条对得上才算）：

```bash
source android/toolchain.env.sh && cd android
./gradlew :app:assembleDebug
# 1) 产物里到底有哪些权限
"$ANDROID_HOME/build-tools/35.0.0/aapt2" dump badging \
  app/build/outputs/apk/debug/app-debug.apk | grep uses-permission
# 2) 每条权限是谁加的（合并决策日志，含库名与行号）
grep -n -A3 'uses-permission#' app/build/outputs/logs/manifest-merger-debug-report.txt
# 3) release 包的白名单断言（多出任何一项即失败）
cd .. && bash android/scripts/verify_apk.sh
```

### 3.1 遥测：默认关闭的依据（可验证，不是口头承诺）

四条证据都在仓库与构建产物里：

1. **依赖图里没有任何分析/上报 SDK**：
   ```bash
   cd android && ./gradlew -q :app:dependencies --configuration debugRuntimeClasspath \
     | grep -Ei 'firebase-analytics|play-services-measurement|crashlytics' || echo 'none'
   ```
   结果只有 ML Kit 自身的 `com.google.mlkit:*`、`firebase-annotations/components/encoders`
   （后三者是 DI 与序列化的**纯代码库**，不是 Firebase 平台服务）。
2. **没有 Firebase 项目配置**：未接 `com.google.gms.google-services` 插件，合并清单与资源里没有
   `google_app_id`，类路径里没有 `firebase-common`（连 `FirebaseApp` 类都不存在）。
3. **代码不主动上报**：全仓库搜不到 `MlKitLoggingOptions` / `FirebaseApp` / `Crashlytics` /
   `ConnectivityManager` 的引用：
   ```bash
   rg -n 'MlKitLoggingOptions|FirebaseApp|Crashlytics|ConnectivityManager' android/app/src || echo 'none'
   ```
4. **网络出口只有两处**：WebView 加载用户目标页，以及 `spec/SpecHttpTransport`（`HttpURLConnection`
   只发 GET，用于 manifest 与数据分片）。没有「上报扫码内容」的代码路径，Room 记录只落本机。

边界说明（同样写进 [known-limits.md](known-limits.md) L15）：上面证明的是**没有配置上报通道**；
`datatransport` 的调度组件（`JobInfoSchedulerService` 等）确实在合并清单里，属库自带的死代码路径。
若将来接入 Firebase / 崩溃上报，必须在本节重新列清单并更新 `verify_apk.sh` 的白名单。

### 3.2 明确不采集（计划书 §8.2）

相机帧、相册原图、剪贴板、通讯录、位置、设备标识（IMEI/OAID/AAID）、已安装应用列表——一个都不碰。
日志只打「事件 + 耗时 + profileId + 结果码」，不打 URL query 与二维码原文（计划书 §8.3）。

---

## 4. 不要手改的文件

| 文件 | 为什么 | 正确做法 |
|---|---|---|
| `app/src/main/java/com/scope/scanner/ui/theme/{Color,Type,Shape,Theme}.kt` | 生成物 | `uv run python scripts/build_android_theme.py` |
| `app/src/main/assets/spec-seed/**` | 由 `specs/` 生成的种子包 | `python3 tools/build_spec_pack.py --seed-out android/app/src/main/assets/spec-seed` |
| `app/src/test/resources/ua-golden.json` | Python 侧的对拍真值 | `python3 tools/gen_ua_golden.py` |
| `local.properties` · `keystore.properties` | 本机/机密 | 不入库；模板见 `keystore.properties.example` |
| `libs.versions.toml` 里的版本号 | 与 compileSdk 35 有上限关系 | 先读 [toolchain.md](toolchain.md) §2 |

---

## 5. 常见问题

| 症状 | 原因 | 处理 |
|---|---|---|
| `SDK location not found` | 没 `local.properties` 或 `ANDROID_HOME` 指错 | 补 `sdk.dir` 或 `source android/toolchain.env.sh` |
| 构建用了 JDK 21 / 版本漂移 | 终端没 source 环境脚本 | `source android/toolchain.env.sh` 后重跑（脚本会校验 JDK 17） |
| `Failed to install the following SDK components ... licenses` | license 未接受 | `yes \| sdkmanager --licenses` |
| 误用系统 `gradle`（9.9.2） | PATH 里系统 Gradle 优先 | 只用 `./gradlew`；wrapper 固定 8.14.3 且校验 SHA-256 |
| `requires compileSdk 36/37` | 升级了 AndroidX 依赖 | 按 [toolchain.md](toolchain.md) §2 退回 35 可用版本 |
| `warning: The following options were not recognized by any processor: '[room.schemaLocation, ...]'` | kapt 会把参数投给所有处理器，非 Room 处理器不认 | 忽略；Room 的 schema 实际已写到 `app/schemas/` |
| Robolectric 首次跑很慢 / 离线失败 | 需要下载 `android-all` | 预热一次缓存，或在 CI 用缓存（[ci.md](ci.md) §1） |
| 两个构建同时跑，报文件锁 / 随机失败 | 同一 worktree 并行 Gradle | 串行；或用不同 `--project-cache-dir` |
| 想看完整构建命令报错 | Gradle 默认吞栈 | 加 `--stacktrace --console=plain` |

---

## 6. 一句话口径（对非技术同事）

这个 APK 是**一台独立的 Android 手机浏览器**：它按选好的机型与壳文法合成 UA、用系统 WebView 打开
扫到的链接（计划书 §2.1）。它不是微信客户端，也**不承诺通过任何第三方平台的风控**——验收标准是
「页面读到的 UA / 指纹与配置一致」，边界逐条写在 [known-limits.md](known-limits.md)。
