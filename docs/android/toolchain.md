# Android 工具链矩阵与安装记录

适用范围：`android/` 模块（SCOPE 扫码器）。本文件记录本机（macOS arm64）已落地的 JDK / Android SDK / Gradle 版本，以及 AGP / Kotlin / Compose 兼容矩阵。矩阵不是抄文档：版本确定后用最小 Compose 工程实跑过 `assembleDebug`（见 §5.3）。

- 最后验证：2026-11-30
- 验证机型：Apple M1 Pro / macOS 27.3 / arm64
- 结论：**JDK 17.0.21.1 + Gradle 8.14.3 (wrapper) + AGP 8.13.2 + Kotlin 2.3.21 + Compose BOM 2026.05.01 + compileSdk 35** 可编译通过。

## 1. 锁定版本矩阵

| 组件 | 锁定版本 | 落地位置 / 来源 | 说明 |
|---|---|---|---|
| JDK | **17.0.21.1**（Homebrew `openjdk@17`，keg-only） | `/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home` | `brew install openjdk@17`；**不做** `brew link`，避免抢系统默认 JDK 21 |
| Gradle | **8.14.3** | `android/gradle/wrapper/gradle-wrapper.properties`（wrapper 固定） | 不依赖系统 Gradle 9.9.2；`distributionSha256Sum` 校验 |
| Gradle wrapper 校验和 | `bd71102213493060956ec229d946beee57158dbd89d0e62b91bca0fa2c5f3531` | 同上 | 官方 `gradle-8.14.3-bin.zip` 的 SHA-256，已本机复核 |
| AGP | **8.13.2** | `android/build.gradle.kts` 插件版本 | dl.google.com 上 8.x 最新稳定；要求 Gradle ≥ 8.13、JDK ≥ 17 |
| Kotlin | **2.3.21** | `org.jetbrains.kotlin.android` + `org.jetbrains.kotlin.plugin.compose`（同版本） | Kotlin 2.0 起 Compose 编译器随 Kotlin 版本走，不再单独配 `kotlinCompilerExtensionVersion` |
| Compose BOM | **2026.05.01** | `platform("androidx.compose:compose-bom:2026.05.01")` | 对应 compose.ui 1.11.2、material3 1.4.0，`minCompileSdk=35` |
| compileSdk / targetSdk | **35** | `platforms;android-35`（rev 2） | 任务锁定 35 |
| minSdk | **26** | `android { defaultConfig }` | |
| Build-Tools | **35.0.0** | `/opt/homebrew/share/android-commandlinetools/build-tools/35.0.0` | |
| Platform-Tools | **37.0.3** | 同上 `platform-tools` | |
| Android SDK 根 | `/opt/homebrew/share/android-commandlinetools` | Homebrew cask `android-commandlinetools`（cmdline-tools 22.0） | 本机没有另建 `~/Library/Android/sdk` |
| 构建用 JVM | JDK 17 | `android/toolchain.env.sh` 导出 `JAVA_HOME` | wrapper 在 JDK 21 也能启动，但正式构建固定 17 |

版本选择依据：

- **Gradle 8.14.3 而不是系统 9.9.2**：AGP 8.13 的官方要求是 Gradle 8.13+，且 AGP 8.x 未声明支持 Gradle 9.x 大版本。系统 `gradle` 是 9.9.2，若直接用它构建属于跨大版本赌博；wrapper 固定 8.14.3 后本机 / CI 完全一致。
- **JDK 17 而不是 21**：AGP 8.13 的最低要求是 JDK 17，本机 `JAVA_HOME` 默认指向 21。为了保证本机、CI、后续同事一致，统一用 `toolchain.env.sh` 把 `JAVA_HOME` 钉到 17（JDK 21 实测也能跑，但不在矩阵承诺内）。
- **Kotlin 2.3.21**：与 AGP 8.13.2 同期稳定版本；Compose 编译器插件版本必须与 Kotlin 完全一致。
- **Compose BOM 2026.05.01**：compileSdk 35 能用的最后一批（2026.09.00 起 compose.ui 1.12.x 要求 `minCompileSdk=37`）。

## 2. compileSdk 35 下的依赖上限（实测 `minCompileSdk`）

判定方法：`unzip -p <artifact>.aar META-INF/com/android/build/gradle/aar-metadata.properties | grep minCompileSdk`。

| 依赖 | compileSdk 35 可用最高版本 | 更高版本的问题 |
|---|---|---|
| `androidx.core:core-ktx` | **1.16.0** | 1.17.0 → `minCompileSdk=36` |
| `androidx.activity:activity-compose` | **1.10.1** | 1.11.0 / 1.12.0 → `minCompileSdk=36` |
| Compose BOM | **2026.05.01**（ui 1.11.2、material3 1.4.0） | 2026.09.00 / 2026.11.01（ui 1.12.1 / 1.13.0）→ `minCompileSdk=37` |
| `androidx.navigation:navigation-compose` | **2.9.6** | 2.10.0 → `minCompileSdk=37` |
| `androidx.camera:camera-camera2` | **1.5.0** | 未测更高版本 |
| `androidx.lifecycle` | **2.9.4**（`minCompileSdk=34`） | 2.10.x 未验证 |
| `androidx.datastore:datastore-preferences` | **1.1.7**（`minCompileSdk=34`） | 未测更高版本 |
| `androidx.room:room-runtime` | **2.8.2**（`minCompileSdk=34`） | 未测更高版本 |

> 升级任何 AndroidX 依赖前先跑上面那条 `unzip ... aar-metadata.properties`；报 *dependency requires compileSdk 36/37* 时按 §8 整体升级，不要单独压版本。

## 3. 安装命令（一次性，本机已执行）

```bash
# 1) JDK 17（keg-only，不 link，避免抢占系统 JDK 21）
brew install openjdk@17
/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home/bin/java -version   # 17.0.21.1

# 2) SDK 组件。sdkmanager 来自 Homebrew cask，SDK 根 = cask 目录，
#    无需预先 export ANDROID_HOME 也能正确安装。
sdkmanager --list_installed
yes | sdkmanager --licenses
sdkmanager "platforms;android-35" "build-tools;35.0.0" "platform-tools"

# 3) 复核
sdkmanager --list_installed | grep -E 'platforms;android-35|build-tools;35.0.0|platform-tools'
```

说明：

- SDK 根是 `/opt/homebrew/share/android-commandlinetools`（`brew install --cask android-commandlinetools` 的目录，已经是 `cmdline-tools/latest` + `platforms` + `build-tools` + `platform-tools` 的标准 SDK 布局）。本机**没有**单独的 `~/Library/Android/sdk`。
- `sdkmanager` 会打印 deprecated 提示，建议用新的 `android sdk` 子命令；本仓库仍以 `sdkmanager --list_installed` 作为验收命令，提示不影响退出码。
- license 文件位于 `$ANDROID_HOME/licenses/android-sdk-license`，重装 cask 后如缺失重新执行 `yes | sdkmanager --licenses`。

## 4. 仓库内固定文件

| 文件 | 作用 |
|---|---|
| `android/gradlew`、`android/gradlew.bat` | wrapper 启动脚本（可执行位已设置） |
| `android/gradle/wrapper/gradle-wrapper.jar` | wrapper jar（Gradle 8.14.8 生成，兼容 8.14.3 发行版） |
| `android/gradle/wrapper/gradle-wrapper.properties` | 固定 `gradle-8.14.3-bin.zip` + SHA-256 校验 |
| `android/local.properties` | `sdk.dir=/opt/homebrew/share/android-commandlinetools`；机器本地文件，不提交 |
| `android/.gitignore` | 忽略 `local.properties`、`build/`、`.gradle/`、`.kotlin/` 等 |
| `android/toolchain.env.sh` | `source` 后固定 `JAVA_HOME`(JDK 17) / `ANDROID_HOME` / `PATH`，并做存在性检查 |

`local.properties` 只承担 `sdk.dir`。Gradle **不会**从 `local.properties` 读取 JVM 设置，JDK 版本靠 `JAVA_HOME` 固定（见 `toolchain.env.sh`），避免把本机绝对路径写进提交文件。

fish 用户（本机默认 shell）：`toolchain.env.sh` 是 bash 语法，等价写法是

```fish
set -gx JAVA_HOME /opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home
set -gx ANDROID_HOME /opt/homebrew/share/android-commandlinetools
set -gx ANDROID_SDK_ROOT $ANDROID_HOME
fish_add_path $JAVA_HOME/bin $ANDROID_HOME/platform-tools
```

## 5. 验收记录（2026-11-30 本机实测）

### 5.1 wrapper

```bash
source android/toolchain.env.sh
cd android && ./gradlew --version
```

```
------------------------------------------------------------
Gradle 8.14.3
------------------------------------------------------------

Build time:    2025-07-04 13:15:44 UTC
Revision:      e5ee1df3d88b8ca3a8074787a94f373e3090e1db

Kotlin:        2.0.21
Groovy:        3.0.24
Ant:           Apache Ant(TM) version 1.10.15 compiled on August 25 2024

Launcher JVM:  17.0.21.1 (Homebrew 17.0.21.1+0)
Daemon JVM:    /opt/homebrew/Cellar/openjdk@17/17.0.21.1/libexec/openjdk.jdk/Contents/Home (no JDK specified, using current Java home)
OS:            Mac OS X 27.3 aarch64
```

退出码 0。默认 `JAVA_HOME`（JDK 21）下 `./gradlew --version` 同样退出 0，只是 Launcher JVM 显示 21.0.13.1——验收命令本身不依赖 `JAVA_HOME`，构建才依赖。

### 5.2 SDK 组件

```bash
sdkmanager --list_installed
```

```
Installed packages:
  Path                 | Version | Description                | Location
  -------              | ------- | -------                    | -------
  build-tools;34.0.0   | 34.0.0  | Android SDK Build-Tools 34 | build-tools/34.0.0
  build-tools;35.0.0   | 35.0.0  | Android SDK Build-Tools 35 | build-tools/35.0.0
  platform-tools       | 37.0.3  | Android SDK Platform-Tools | platform-tools
  platforms;android-34 | 3       | Android SDK Platform 34    | platforms/android-34
  platforms;android-35 | 2       | Android SDK Platform 35    | platforms/android-35
```

（34 的 platform / build-tools 是机器上原有版本，保留不动；本项目只用 35。）

### 5.3 矩阵实编译（最小 Compose 工程）

工程内容：AGP 8.13.2 + Kotlin 2.3.21 + `kotlin.plugin.compose` + Compose BOM 2026.05.01 + `core-ktx 1.16.0` + `activity-compose 1.10.1`，`compileSdk=35 / minSdk=26 / targetSdk=35`，`jvmTarget=17`，单 Activity `setContent { MaterialTheme { Surface { Text(...) } } }`。

```bash
source android/toolchain.env.sh
./gradlew :app:assembleDebug
```

```
BUILD SUCCESSFUL in 3m 4s
37 actionable tasks: 37 executed
```

产物 `app-debug.apk` 11,467,439 字节，`aapt2 dump badging`：

```
package: name='com.scope.toolchain.probe' versionCode='1' versionName='1.0' platformBuildVersionName='15' compileSdkVersion='35'
minSdkVersion:'26'
targetSdkVersion:'35'
```

## 6. 已知告警（均可忽略，不影响退出码）

| 告警 | 含义 |
|---|---|
| `The SDK Manager CLI tool (sdkmanager) is deprecated. Use Android CLI instead.` | cmdline-tools 22.0 的提示，`sdkmanager` 仍可用；CI 继续用它做验收 |
| `Warning: SDK processing. This version only understands SDK XML versions up to 3 but an SDK XML file of version 4 was encountered.` | cmdline-tools 写出的 SDK XML v4 比 AGP 8.13 认识的新，只是提示，构建通过 |
| `Unable to strip the following libraries ... libandroidx.graphics.path.so` | Debug 包不对预编译 so 做 strip，属正常行为 |

## 7. 排错速查

| 现象 | 处理 |
|---|---|
| `SDK location not found` | 检查 `android/local.properties` 的 `sdk.dir`；确认 `$ANDROID_HOME/platforms/android-35` 存在 |
| 构建用了 JDK 21 / 版本漂移 | `source android/toolchain.env.sh`（会检查 JDK 17 与 `platforms/android-35` 是否存在） |
| license 未接受 | `yes \| sdkmanager --licenses` |
| 误用系统 Gradle 9.9.2 | 只用 `./gradlew`；wrapper 固定 8.14.3 且校验 SHA-256 |
| 依赖报 `requires compileSdk 36/37` | 回 §2 选 35 可用的版本，或按 §8 整体升级 compileSdk |
| wrapper 下载校验失败 | 删除 `~/.gradle/wrapper/dists/gradle-8.14.3-bin` 后重试 |

## 8. 升级路径

- **升 compileSdk 36**：`sdkmanager "platforms;android-36" "build-tools;36.0.0"`。AGP 8.13 系列按官方兼容表支持到 compileSdk 36，但切换后必须重跑 §5.3 的实编译确认；随后可升 `activity-compose 1.11+`、`core-ktx 1.17+`、`navigation-compose 2.10`，同步改 `compileSdk` / `targetSdk` 与 §2 表。
- **升 Gradle 9.x**：等 AGP 9.x 稳定后整体切换（wrapper + AGP 同步），系统 Gradle 9.9.2 不要拿来构建本项目。
- **升 Kotlin**：`org.jetbrains.kotlin.android` 与 `org.jetbrains.kotlin.plugin.compose` 必须同版本；升级后重跑 §5.3 的最小工程验证。
