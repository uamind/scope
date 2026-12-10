# Android 集成构建报告（t19）

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 机器 | macOS 27.3 / Apple M1 Pro / arm64 |
| 工具链 | JDK 17.0.21.1 · Gradle 8.14.3（wrapper） · AGP 8.13.2 · Kotlin 2.3.21 · Compose BOM 2026.05.01 |
| 版本 | versionName 1.0.0 / versionCode 10000（`android/version.properties`） |
| 结论 | **单测 395/395 通过；debug 与 release 均构建成功；release APK 通过 15/15 发版断言** |

工具链细表见 [toolchain.md](toolchain.md)，CI 与签名见 [ci.md](ci.md)。

## 1. 结果摘要

- `./gradlew :app:testDebugUnitTest :app:assembleDebug` → **BUILD SUCCESSFUL**（全量 395 条单测，0 失败）。
- 额外跑通 `./gradlew :app:assembleRelease`（R8 开启）→ **BUILD SUCCESSFUL**，
  `scripts/verify_apk.sh` **15/15 通过**（v2/v3 签名、ABI、权限白名单、体积 8.24 MiB ≤ 12 MiB）。
- **ABI**：debug/release 的 `lib/` 都只有 `arm64-v8a`（5 个 so，见 §3.4）。
- **权限**：实际 4 条（CAMERA / INTERNET / ACCESS_NETWORK_STATE / AndroidX signature 自用），
  与 t12 §9.2 决策①一致，未使用 `tools:node="remove"`。
- **明文 http**：新增 `res/xml/network_security_config.xml` 并在 Manifest 引用；
  规格更新链路仍只允许 https（仅 loopback 允许 http）。

## 2. 命令与耗时

| 场景 | 命令 | 结果 | 耗时 |
|---|---|---|---|
| 增量（改动前基线） | `./gradlew :app:testDebugUnitTest :app:assembleDebug` | BUILD SUCCESSFUL（4 executed / 47 up-to-date） | **11.6 s** |
| clean + 缓存 | `:app:clean` → 同上 | BUILD SUCCESSFUL（25 executed / 26 from cache） | **14.5 s** |
| 全量无缓存 | `:app:clean` → 同上 `--no-build-cache` | BUILD SUCCESSFUL（51/51 executed） | **23.3 s** |
| release（R8） | `./gradlew :app:assembleRelease` | BUILD SUCCESSFUL（55 tasks，48 executed） | **85.4 s** |

> 测时命令统一用 `/usr/bin/time -p` 包裹；Gradle daemon 常驻，首跑（冷 daemon）会更久。
> Robolectric 的 `android-all` 首次运行需联网下载，本机已缓存（`~/.m2/repository/org/robolectric/android-all-instrumented`）。

## 3. 验收矩阵

### 3.1 单测

```bash
source android/toolchain.env.sh
cd android
./gradlew :app:testDebugUnitTest --no-build-cache
```

```text
test-results: 45 个测试类 · tests=395 · failures=0 · errors=0 · skipped=0
```

覆盖包：`spec`（manifest/签名/更新/URL 策略）、`profile`（UA 200 条对拍）、`scan`（状态机/去抖/ROI）、
`browser`（UrlPolicy/WebView 时序/明文集成）、`data`（DataStore/Room/迁移）、`ui`（六屏 Robolectric 导航与状态）、
`theme`（令牌对拍）。

### 3.2 构建产物

| 产物 | 路径 | 大小 | SHA-256 |
|---|---|---|---|
| debug | `android/app/build/outputs/apk/debug/app-debug.apk` | 22,440,986 B（21.40 MiB） | `b306c7b014ed69315858a103dbe687d976d0d8bc65c96466a67f52e89bcb772d` |
| release（debug 兜底签名） | `android/app/build/outputs/apk/release/app-release.apk` | 8,635,744 B（8.24 MiB） | `3fbc40ac83d7f456476a0d2b448d58e05a79c82054622fc8c2775ef443ef40a2` |

`aapt2 dump badging`（debug 与 release 一致）：

```text
package: name='com.scope.scanner' versionCode='10000' versionName='1.0.0' platformBuildVersionName='15' compileSdkVersion='35'
minSdkVersion:'26'
targetSdkVersion:'35'
native-code: 'arm64-v8a'
```

> debug 未开 R8，体积 22.4 MB 属正常；12 MiB 门禁只对 release 生效（`android/scripts/verify_apk.sh`）。
> CI 会把 release 产物重命名为 `SCOPE-Scanner-1.0.0-arm64-v8a.apk`（计划书 §9.2：只保留 `ndk.abiFilters`，不使用 `splits.abi`）。

### 3.3 权限（`aapt2 dump permissions` 实际输出）

```text
package: com.scope.scanner
uses-permission: name='android.permission.CAMERA'
uses-permission: name='android.permission.INTERNET'
permission: com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION
uses-permission: name='com.scope.scanner.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION'
uses-permission: name='android.permission.ACCESS_NETWORK_STATE'
```

- 源码清单只有 CAMERA + INTERNET；ACCESS_NETWORK_STATE 由 ML Kit `datatransport` 合并注入，
  **不能剥**（剥掉会在 ML Kit 上报/传输初始化时抛运行时异常，见 verify_apk.sh 白名单注释）。
- `DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` 是 AndroidX core 的 signature 级自用权限，不是设备能力。
- `verify_apk.sh` 的白名单与这里逐条一致，出现第 5 条权限即失败。

### 3.4 ABI / lib

```text
lib/arm64-v8a/libandroidx.graphics.path.so
lib/arm64-v8a/libbarhopper_v3.so            # ML Kit bundled 条码模型
lib/arm64-v8a/libdatastore_shared_counter.so
lib/arm64-v8a/libimage_processing_util_jni.so
lib/arm64-v8a/libsurface_util_jni.so
```

`unzip -l app-debug.apk | grep lib/` 与 release 均只有 `arm64-v8a`；`splits.abi` 未启用（AGP 禁止与 `abiFilters` 并存）。

### 3.5 生成物漂移检查

```bash
uv run python tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
# OK  ...（15 个文件，data_version=seed-2026.11.30.1）

uv run python scripts/build_android_theme.py --check
# 校验通过：4 个生成物与 design/tokens.json 逐字节一致。
```

种子包 `assets/spec-seed/manifest.seed.json` 已打进 APK（`unzip -l` 可见）。

### 3.6 release 发版断言

```bash
bash android/scripts/verify_apk.sh android/app/build/outputs/apk/release/app-release.apk
```

```text
[ OK ] apksigner verify 通过：v1=false / v2=true / v3=true / v4=false
[ OK ] applicationId / versionName 1.0.0 / versionCode 10000 / minSdk 26 / targetSdk 35
[ OK ] native-code 'arm64-v8a'；lib/ 只有 arm64-v8a
[ OK ] 权限白名单 4 条一致
[ OK ] 种子包 assets/spec-seed/manifest.seed.json 在包内
[ OK ] 体积 8.24 MiB <= 上限 12 MiB
APK 校验: 15/15 通过，0 失败
```

> 本机无 `keystore.properties`，release 走 debug 兜底签名（v2/v3 已显式开启）；
> 正式发版需按 [ci.md](ci.md) 配置 keystore。

## 4. 集成修复（t19 改动）

### 4.1 明文 http：新增 network security config

**问题**：`targetSdk 35` 默认禁明文，扫码目标常为 `http://`，内置 WebView 会报
`net::ERR_CLEARTEXT_NOT_PERMITTED`；此前 L15 标记为「待定」。

**改动**：

`android/app/src/main/res/xml/network_security_config.xml`（新增）

```xml
<network-security-config>
    <base-config cleartextTrafficPermitted="true">
        <trust-anchors>
            <certificates src="system" />
        </trust-anchors>
    </base-config>
</network-security-config>
```

`AndroidManifest.xml`（`<application>` 新增一行，未加 `usesCleartextTraffic`）：

```diff
 <application
     android:name=".ScopeApp"
     android:allowBackup="false"
     android:label="@string/app_name"
+    android:networkSecurityConfig="@xml/network_security_config"
     android:supportsRtl="true"
     android:theme="@style/Theme.ScopeScanner">
```

APK 内验证（aapt2）：

```text
AndroidManifest: android:networkSecurityConfig(0x01010527)=@0x7f0f0000
res/xml/network_security_config.xml:
  E: base-config
    A: cleartextTrafficPermitted=true
      E: trust-anchors
        E: certificates
          A: src="system"
```

**风险**（已写进 [known-limits.md](known-limits.md) L15）：明文页面内容可被中间人读取/篡改，
只应打用户主动扫码打开的目标；https 页面仍走系统 trust anchors。

### 4.2 规格更新链路：只允许 https（loopback 例外）

**问题**：允许 WebView 明文后，若规格更新也走 http，会让机型数据在下行链路上可被替换
（虽有 manifest 签名兜底，仍不应暴露明文下载）。

**改动**：

- 新增 `android/app/src/main/java/com/scope/scanner/spec/SpecUrlPolicy.kt`：
  `https` 任意域名放行；`http` 仅 `127.0.0.1` / `localhost` / `::1`；其他 scheme 一律拒绝，
  抛 `SpecUpdateException(SpecErrorCode.Network)`（wire：`spec.network`）。
- `HttpUrlTransport.get()` 第一条语句执行 `SpecUrlPolicy.requireAllowed(url)`，在**建立连接之前**拒绝。
- 新增 `SpecUrlPolicyTest`（5 条）：https 放行、loopback http 放行、公网 http / 其他 scheme 拒绝、
  transport 拒绝公网明文且 loopback 失败发生在连接层。
- 单测里的本地 `com.sun.net.httpserver.HttpServer`（`http://127.0.0.1:<port>`）不受影响。

### 4.3 构建配置核对（逐项）

| 项 | 结果 |
|---|---|
| camera / mlkit / zxing 依赖 | 在：`implementation(libs.androidx.camera.*)`、`libs.mlkit.barcode.scanning`、`libs.zxing.core` |
| Robolectric | 在：`testImplementation(libs.robolectric)`（4.16.1） |
| `testOptions.unitTests.isIncludeAndroidResources = true` | 在 |
| signing debug v2/v3 | 在：`enableV1=false / v2=true / v3=true / v4=false` |
| `abiFilters` | 只有 `arm64-v8a`；无 `splits.abi`（AGP 禁止并存） |
| Room / DataStore / kapt | 在；`room.schemaLocation` 指向 `app/schemas` |
| 测试资源 | `design/` 挂到 unit test resources（主题对拍直读 tokens.json） |

### 4.4 写集成测试时踩的 API 坑（已修）

| 现象 | 原因 | 处理 |
|---|---|---|
| `Unresolved reference: networkSecurityConfigRes` | 该字段是 framework 隐藏 API，SDK stub 不可见 | 反射 `ApplicationInfo::class.java.getField(...)`（Robolectric 的 android-all 里有） |
| `ShadowWebView.getLastLoadedUrl()` 编译失败 | Robolectric 4.16 是实例方法 | `Shadows.shadowOf(webView).lastLoadedUrl` |

### 4.5 过程说明（非 t19 产物）

集成开始时主树已全绿（t18/t17 收尾后）。此前 t6/t12 并行期间出现过短暂的
`scan/CameraController.kt`、`MlKitBarcodeDecoder.kt` 编译失败，属于并发任务在写状态，
本次集成未复现，也无残留。

## 5. 明文 http 打开记录

单测 `CleartextHttpIntegrationTest.httpTargetIsLoadedByWebViewHost` 用真实
`WebViewHost + AndroidWebViewPort + Robolectric ShadowWebView` 打开 http 目标，记录：

```text
[t19] HTTP OPEN RECORD url=http://example.com/scan?from=qr loadedUrl=http://example.com/scan?from=qr injection=NONE cleartextAllowedBy=res/xml/network_security_config.xml
```

同测试类另两条断言：Manifest 指向 `R.xml.network_security_config`；配置里
`cleartextTrafficPermitted=true` 且保留 `<certificates src="system" />`。3/3 通过。
真机渲染需在真机矩阵里复验（[known-limits.md](known-limits.md) L17）。

## 6. 复现命令

```bash
cd /Users/crymang/Works/KunKun
source android/toolchain.env.sh

# 1) 生成物漂移
uv run python tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
uv run python scripts/build_android_theme.py --check

# 2) 单测 + debug 构建
cd android
./gradlew :app:testDebugUnitTest :app:assembleDebug

# 3) ABI / 权限 / 网络配置
AAPT2=$ANDROID_HOME/build-tools/35.0.0/aapt2
$AAPT2 dump badging app/build/outputs/apk/debug/app-debug.apk | grep -E 'package:|sdkVersion|uses-permission|native-code'
$AAPT2 dump permissions app/build/outputs/apk/debug/app-debug.apk
unzip -l app/build/outputs/apk/debug/app-debug.apk | grep lib/

# 4) release 与发版断言（需 R8，约 1.5 min）
./gradlew :app:assembleRelease
bash scripts/verify_apk.sh app/build/outputs/apk/release/app-release.apk
```

## 7. 遗留与边界

- **无真机 / 仪器测试**：JVM + Robolectric 覆盖逻辑与 Compose 导航；CameraX 取流、真机 WebView 首屏、
  OEM 权限弹窗仍需真机矩阵（L17）。
- **release 签名**：本机无 keystore，release 用 debug 兜底签名；对外发版必须配置
  `android/keystore.properties`（[ci.md](ci.md) §3）。
- **Robolectric 首次运行要联网**下载 `android-all`，离线 CI 需预热缓存。
- **规格 base URL 仍是占位**（`https://raw.githubusercontent.com/scope/scope-device-specs`），
  发布前替换；明文策略不影响它（非 https 会被 `SpecUrlPolicy` 拒绝）。
- **明文 http 风险**见 §4.1 与 L15：只影响用户主动扫码打开的目标页。
