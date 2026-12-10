# Android CI、签名与体积门禁（t18）

本文件说明 `.github/workflows/android.yml` 的每一步、签名材料怎么给、版本号怎么算、产物怎么命名，
以及**同一条流水线在本机怎么跑**。设计依据是计划书 §9.2–§9.6（ABI / 签名 / 体积 / 版本 / CI）。

| 文件 | 作用 |
|---|---|
| `.github/workflows/android.yml` | CI 主流水线（单测 → 签名 APK → 断言 → artifact） |
| `android/scripts/verify_apk.sh` | APK 断言脚本：签名 / ABI / 版本 / 体积 / 权限，**CI 与本机共用同一份** |
| `android/version.properties` | versionName 唯一来源，versionCode 由它推导 |
| `android/keystore.properties.example` | 签名材料模板（真实文件不入库） |
| `android/app/proguard-rules.pro` | R8 keep 规则（release 已开 minify + shrinkResources） |

## 1. 流水线

```text
push(main) / tag(v*) / PR / 手动
├─ job test（ubuntu-latest，JDK 17）
│  1. python tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
│  2. python3 scripts/build_android_theme.py --check   # design/tokens.json ↔ Compose 生成物漂移
│  3. ./gradlew --version 断言 8.14.3（只用仓库内 gradlew，系统 gradle 9.x 不认）
│  4. ./gradlew :app:testDebugUnitTest          # 含 UA golden、manifest 解析、主题令牌对拍
│  5. 上传测试报告 artifact（always）
└─ job release（needs: test，JDK 17 + Android SDK 35）
   4. 计算版本号（tag vX.Y.Z 覆盖 version.properties）
   5. 还原签名材料（Secrets → android/keystore.properties；无 Secrets 时 debug 兜底）
   6. ./gradlew :app:assembleRelease -Pscope.specBaseUrl="$SCOPE_SPEC_BASE_URL"（R8 + 签名）
   7. bash android/scripts/verify_apk.sh      # 签名 / ABI / 版本 / 体积 / 权限
   8. 归档 SCOPE-Scanner-<versionName>-arm64-v8a.apk + .sha256，上传 artifact
   9. 上传 R8 mapping.txt（还原线上崩溃栈）
  10. 写 Job Summary（版本、体积、sha256）
```

要点：

- **种子对拍放在 CI 里**而不是只靠 `.github/workflows/spec-seed-check.yml`：两条流水线的口径必须一致，
  否则会出现「seed check 绿、android 红」这种互相打脸的情况。两处跑的是同一条命令。
- **主题漂移检查**（`scripts/build_android_theme.py --check`，t6 提供，纯标准库）：`design/tokens.json`
  是唯一来源，生成的 Compose 主题文件必须与它逐字节一致；手改生成物或改令牌忘重生成都会红。
- **数据源注入（R1）**：release 通过仓库变量 `SCOPE_SPEC_BASE_URL` 传 `-Pscope.specBaseUrl`；
  没有配置时构建仍然合法（`BuildConfig.SPEC_BASE_URL=""`），但客户端会显示「数据源未配置」并禁用检查更新，
  不会请求占位地址，也不会把更新显示成「已是最新」。密钥与公钥流程见 [release-data-path.md](release-data-path.md)。
- **只用 `android/gradlew`**：流水线显式断言 wrapper 版本是 8.14.3，避免某台机器用系统 gradle 9.x 构建出
  不可复现的产物（矩阵见 [toolchain.md](toolchain.md)）。
- 单测在 `test` job，出包在 `release` job：构建失败不会产出一个看起来正常的 artifact。
- 缓存用 `gradle/actions/setup-gradle@v4`（含 wrapper 校验），不再手写 `actions/cache` 路径。
- `concurrency.cancel-in-progress` 只对 PR 生效：分支/mian 的构建不互相打断。

## 2. 触发

| 事件 | 条件 |
|---|---|
| push | `main` 分支、任意 `v*` tag，且改动落在 `android/**` / `specs/**` / `tools/build_spec_pack.py` / 本 workflow |
| pull_request | 同上路径过滤 |
| workflow_dispatch | 手动 |

## 3. 签名（计划书 §9.3）

### 3.1 本机 / 新同事

```bash
cp android/keystore.properties.example android/keystore.properties   # 填真实值
keytool -genkeypair -v -keystore android/keystore/scope-release.jks \
  -alias scope -keyalg RSA -keysize 4096 -validity 10950 -storetype PKCS12 \
  -dname "CN=SCOPE Scanner, O=SCOPE, C=CN"
```

- `android/keystore.properties` 与 `android/keystore/**`、`*.jks`、`*.keystore`、`*.p12` 都在
  `android/.gitignore` 里；仓库里只有 `.example`。
- `storeFile` 支持绝对路径或**相对 `android/`** 的路径。
- 签名方案：v1 关（minSdk 26 用不上 JAR 签名）、v2/v3 开、v4 关（只服务 adb 增量安装）。
  与计划书 §9.3 的「启用 v2/v3」一致；`zipalign` 由 AGP 处理。

### 3.2 CI

| Secret | 内容 |
|---|---|
| `ANDROID_KEYSTORE_BASE64` | `base64 -w0 scope-release.jks` |
| `ANDROID_KEYSTORE_PASSWORD` | storePassword |
| `ANDROID_KEY_ALIAS` | keyAlias |
| `ANDROID_KEY_PASSWORD` | keyPassword |

流水线把它们还原成 `android/keystore/release.jks` + `android/keystore.properties`，
runner 用完即弃，**不进 artifact、不打印**。

### 3.3 三种签名状态

| 场景 | keystore.properties | 结果 |
|---|---|---|
| 正式发版（tag） | 有（Secrets 还原） | `signingConfigs.release`，APK 可发布；缺 Secrets 时 `tag` 构建**直接失败** |
| PR / 分支预检 | 无 | 退回 debug 签名（可 `apksigner verify`、可装机，**不可发布**），CI 打 `::warning::` |
| 本机随手构建 | 无 | 同上；要真实签名就按 3.1 建 `keystore.properties` |

debug 兜底也显式打开 v2/v3（`signingConfigs.getByName("debug")`）：AGP 对 minSdk 26 的 debug 签名默认只开到 v2，
不显式设置会让 PR 预检包在「v2/v3 必须为 true」的断言上**假失败**。

强制开关：`-Pscope.requireReleaseSigning=true`（CI 在还原到 keystore 后自动带上）。没有可用 keystore 时
Gradle 在**配置阶段**就抛错，不会等到打包才发现。

## 4. versionCode / versionName（计划书 §9.5）

- 唯一来源：`android/version.properties` 的 `version.name`（`major.minor.patch`）。
- 推导：`versionCode = major*10000 + minor*100 + patch`，例：`1.0.0 -> 10000`、`1.2.3 -> 10203`。
  `minor`/`patch` 必须 < 100，否则 versionCode 会串位（Gradle 直接报错，不静默）。
- 覆盖入口：`-Pscope.versionName=1.2.3 -Pscope.versionCode=10203`（CI 用它让 tag 成为事实来源）。
- 发版流程：改 `version.properties` 并合入 `main` → 打 tag `vX.Y.Z` → CI 以 tag 覆盖版本号并出包。
  tag 与文件不一致时以 tag 为准，但两者应当同步（规则写在 version.properties 注释里）。

本地自检（配置阶段就能看出来）：

```bash
cd android
./gradlew :app:assembleRelease --dry-run | grep 'SCOPE app:'
# SCOPE app: versionName=1.0.0 versionCode=10000 signing=debug-fallback minify=true
```

## 5. 产物命名（计划书 §9.2）

`SCOPE-Scanner-<versionName>-arm64-v8a.apk` + 同名 `.sha256`，由 CI 的归档步骤重命名/生成
（AGP 只产出 `app-release.apk`；单 ABI 用 `ndk.abiFilters`，不用 `splits.abi`——两者不能同时声明）。
artifact 名：`SCOPE-Scanner-<versionName>-arm64-v8a`，保留 14 天。

## 6. `verify_apk.sh` 断言清单

| # | 断言 | 依据 |
|---|---|---|
| 1 | `apksigner verify` 通过，v2/v3 均 true | §9.3 |
| 2 | applicationId = `com.scope.scanner` | §9.1 |
| 3 | versionName / versionCode 与 `version.properties` 推导一致 | §9.5 |
| 4 | minSdk 26、targetSdk 35 | §9.1 |
| 5 | `aapt2 dump badging` 出现 `native-code: 'arm64-v8a'` | §9.2 |
| 6 | `unzip` 里 `lib/` 只有 `arm64-v8a` | §9.2 |
| 7 | `assets/spec-seed/manifest.seed.json` 在包里（种子包没漏打） | §7 |
| 8 | 权限 ⊆ {CAMERA, INTERNET, DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION, ACCESS_NETWORK_STATE} | §10.5 |
| 9 | 体积 ≤ 12 MiB | §9.4 |
| 10 | 体积 < 8 MiB 只告警（疑似漏打 ML Kit 模型） | §9.4 |

权限分区的标题与数量由脚本里的 `ALLOWED_PERMISSIONS` **动态生成**（当前 4 条），
不再出现「仅 CAMERA + INTERNET」这种旧口径；改白名单时标题自动跟上（评审 R4）。

权限白名单里两个非源码权限都是库注入、都不是设备能力：`DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`
来自 androidx.core（signature 级自用），`ACCESS_NETWORK_STATE` 来自 `com.google.android.datatransport`
（ML Kit 上报链路，见 `app/build/outputs/logs/manifest-merger-release-report.txt`）。
出现存储 / 定位 / 通讯录 / 后台相机等任何其他权限仍然失败。

可覆盖的环境变量：`MAX_APK_BYTES`、`MIN_APK_BYTES`、`EXPECT_VERSION_NAME`、`EXPECT_VERSION_CODE`、
`EXPECT_PACKAGE`、`EXPECT_ABI`、`EXPECT_MIN_SDK`、`EXPECT_TARGET_SDK`、`ALLOWED_PERMISSIONS`、
`AAPT2`、`APKSIGNER`（默认从 `ANDROID_HOME`/`ANDROID_SDK_ROOT` 下最新的 build-tools 取）。

## 7. 本机复现（逐条对应 CI 步骤）

```bash
source android/toolchain.env.sh

# 1. 种子对拍
python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed

# 2. 单测
cd android && ./gradlew :app:testDebugUnitTest

# 3-4. 出包（有 keystore.properties 就是正式签名）
./gradlew :app:assembleRelease -Pscope.requireReleaseSigning=true   # 无 keystore 时去掉该参数

# 5. 断言
cd .. && bash android/scripts/verify_apk.sh    # 默认校验 android/app/build/outputs/apk/release/app-release.apk
```

一次跑完等价的 CI 序列：

```bash
source android/toolchain.env.sh
python3 tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed &&
  ( cd android && ./gradlew :app:testDebugUnitTest :app:assembleRelease ) &&
  bash android/scripts/verify_apk.sh
```

## 8. 已实测（2026-11-30，macOS arm64 + JDK 17 + Gradle 8.14.3）

- `yq` 解析 `.github/workflows/android.yml` 通过；8 个 `run` 块逐个 `bash -n` 通过。
- 版本推导：`1.0.0 -> 10000`、`-Pscope.versionName=1.2.3 -> 10203`、tag `v1.4.2 -> 10402`；
  非法版本 `1.4` 在配置阶段失败。
- `-Pscope.requireReleaseSigning=true` 且无 keystore：配置阶段报错退出（不会打出 debug 包冒充）。
- `assembleRelease`（**两个签名分支都实测过**）：
  - 正式 keystore（临时自签 PKCS12）：脚手架期产物 778 987 字节，`apksigner` v2/v3 = true、v4 = false。
  - debug 兜底（无 keystore）：接入 CameraX + ML Kit 依赖后的产物 **7 372 453 字节（7.03 MiB）**，
    v2/v3 = true（显式开），`aapt2 badging` 显示 `native-code: 'arm64-v8a'`、minSdk 26、targetSdk 35。
- `verify_apk.sh` 在带 CameraX/ML Kit 的产物上 **15/15 通过**（签名、ABI、版本、种子包、权限、体积）；
  负例全部按预期失败并 exit 1：版本号不符、ABI 期望不符、体积超限、APK 改 1 字节（签名校验失败）、
  白名单外权限（把 INTERNET 从白名单里去掉就红）。
- `scripts/build_android_theme.py --check`：4 个生成物与 `design/tokens.json` 一致，exit 0。
- 归档步骤实测产出 `dist/SCOPE-Scanner-1.0.0-arm64-v8a.apk` + `.sha256`，`sha256sum -c` OK。
- 流水线在仓库布局副本（`repo/android` + `repo/design`）上整条跑通；**当前共享工作区的 main 分支源码**
  还编译不过（t12 的 `CameraController.kt` / `MlKitBarcodeDecoder.kt` 与 camera-core 1.5.0 / ML Kit 17.3.0
  的 API 不匹配），所以最近一次全量 `testDebugUnitTest` 是 121 个用例、3 个失败（都在 scan 模块）。
  这两条都是下游任务的 WIP，不是流水线问题——CI 的作用正是把它们顶出来。

## 9. 已知限制

- **体积门禁的 12 MiB 是计划书 §9.4 的预算值**（Compose 5.5 + CameraX 1.6 + ML Kit 2.5 + ZXing 0.5 + 资产/图标 1.2）。
  已实测：接入 CameraX + ML Kit（bundled）依赖后 release 是 7.03 MiB，距 12 MiB 还有约 5 MiB 余量；
  t12/t13 把解码器与相机控制器补齐后需要再跑一次（体积只会小幅上涨，模型已经在包里）。
  超限时门禁会红，不静默放过。
- < 8 MiB 只告警不失败：比预算低太多通常意味着漏打 ML Kit 模型（当前 7.03 MiB 正好在告警线下，
  属预期——解码器实现还没回来）。
- 仪器测试（`connectedAndroidTest`）不在 CI 里：GitHub 托管 runner 没有相机，真机矩阵按计划书 §10.3 手工过。
- `lint` 未纳入流水线（AGP lint 在 CI 上耗时约数分钟）；需要时加 `./gradlew :app:lintRelease` 与 baseline。