# 规格数据发布链路（密钥 · 公钥 · SPEC_BASE_URL · 轮换）

> 修复 t21 R1：生产信任表为空、没有公钥加载器、base URL 是占位。
> 本文是**发布方**的操作手册；客户端行为与错误码见 [spec-repository.md](spec-repository.md) §4/§5。

## 0. 一句话

发布链路 = **BuildConfig.SPEC_BASE_URL**（数据源地址，构建时注入）
+ **APK assets/spec-keys/&lt;key_id&gt;.pem**（信任公钥，随包冻结）
+ **规格仓库的 manifest.sig**（私钥只在 CI Secrets，公钥入库并打进 APK）。

三者缺一，客户端行为都是**显式失败**，不会把「检查更新」显示成「已是最新」：

| 缺失 | 客户端行为 |
|---|---|
| `SPEC_BASE_URL` 为空 | 设置页「数据源：未配置」+「检查更新」置灰；强制调用返回 `spec.not_configured`，不请求网络、不写 `lastSpecCheckAt` |
| release 无任何公钥 | 「信任公钥：未内置」+按钮置灰；强制调用返回 `spec.trust_keys_missing` |
| 公钥解析失败 | 数据组红字列出 key_id / 原因；该 key 不参与验签，其他 key 照常 |
| 签名 key_id 不在信任表 | `spec.signature_invalid`（`signatureFailure=unknown_key_id`），不激活新快照 |
| 种子仍在 | 更新不可用不影响首装 24 条种子（离线可扫） |

## 1. 生成签名密钥（离线，一次性）

私钥**永不入库**；只把公钥提交到规格仓库与本仓库 assets。

```bash
# EC P-256（prime256v1）
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out /tmp/spec-signing.pem
openssl pkey -in /tmp/spec-signing.pem -pubout -out /tmp/spec-signing-public.pem

# 自检：本机能用这对密钥签/验
python3 tools/sign_manifest.py sign --key /tmp/spec-signing.pem --key-id specs-2026 --out /tmp/check.sig
python3 tools/verify_manifest.py --public-key /tmp/spec-signing-public.pem --sig /tmp/check.sig
```

- `key_id` 规则：`specs-<年份>`（如 `specs-2026`），写进 `manifest.sig`；客户端按它选公钥。
- 私钥进 GitHub Secrets：`SPEC_SIGNING_KEY_PEM`（内容）；`SPEC_SIGNING_KEY_ID` 作为变量。
- 生成后立即删除 `/tmp/spec-signing.pem`（或放进硬件密钥/1Password 等离线保管）。

## 2. 发布公钥（规格仓库）

`scope-device-specs/keys/spec-signing-public.pem`（文件名可带 key_id 后缀）：

```bash
cp /tmp/spec-signing-public.pem ~/Works/scope-device-specs/keys/spec-signing-public.pem
# keys/.gitignore 只放行 keys/*-public.pem，私钥/证书不会误提交
```

同时把同一份 PEM 打进 APK（见 §3）。规格仓库 `keys/README.md` 的轮换流程与本文件一致。

## 3. 公钥打进 APK

| 构建类型 | 公钥位置 | 说明 |
|---|---|---|
| release（生产） | `android/app/src/main/assets/spec-keys/<key_id>.pem` | publisher 构建时从密钥库/Secrets 注入，或由发布流程复制；**不要**把私钥或测试密钥放进来 |
| debug（本地） | `android/app/src/debug/assets/spec-keys/t22-test-key.pem` | 只含测试公钥；配对私钥在 `app/src/test/resources/spec-keys/t22-test-key-private.pem`，仅用于 JVM 端到端测试 |
| release（未配置） | 无 `spec-keys/` 目录 | 合法状态：UI 显示「未内置信任公钥」并禁用检查更新；**不会**回退成「不验签就放行」 |

加载器：`spec/SpecTrustLoader.kt`

- 扫 `assets/spec-keys/*.pem`，**文件名（去 .pem）= key_id**；
- 每个 PEM 独立解析；失败写日志 + `SpecTrustStatus.failures`（设置页红字），不影响其他 key；
- 目录为空：日志明确写「REQUIRE 策略下远端更新不可用」，UI 的「信任公钥」显示「未内置」。

> 校验 release 不含测试密钥：`unzip -l app-release.apk | grep spec-keys` 应为空（见 §6）。

## 4. 配置数据源 SPEC_BASE_URL

地址布局（与 GitHub raw / jsDelivr / 对象存储一致）：

```text
<base>/<channel>/manifest.json
<base>/<channel>/manifest.sig
<base>/<channel>/<files[].path>
```

构建时注入（**唯一入口**，代码里不再有占位常量）：

```bash
cd android
./gradlew :app:assembleRelease \
  -Pscope.specBaseUrl="https://raw.githubusercontent.com/<org>/scope-device-specs"
```

- 也可写进 `~/.gradle/gradle.properties` 或项目 `gradle.properties`：`scope.specBaseUrl=...`；
- 默认空字符串：`BuildConfig.SPEC_BASE_URL = ""`，App 显示「数据源未配置」并禁用检查更新；
- CI 通过仓库变量 `SCOPE_SPEC_BASE_URL` 注入（见 [ci.md](ci.md) §1 release job）；
- 只允许 https；http 仅 loopback 用于单测（`SpecUrlPolicy`，见 [known-limits.md](known-limits.md) L15）。

产物自检：

```bash
grep SPEC_BASE_URL app/build/generated/source/buildConfig/release/com/scope/scanner/BuildConfig.java
```

## 5. 客户端读侧（R2）

`SpecRepository` 在 **REQUIRE** 策略下：

- 激活前：`manifest.sig` 必须存在且验签通过；坏签名/未知 key_id 一律拒绝；
- 读取时（`currentSnapshot()` / `readCurrentSnapshot()`）：历史遗留的 `isUnsignedRemote`
  快照**不供给**（等价于没有当前快照 → 回退种子），避免 release 继续用 debug 期的未签名数据；
- 更新时：当前快照若被判为不可用，会走完整下载 + 验签后再原子切换。

对应单测：`SpecRepositoryUpdateTest.releasePolicyDoesNotServeUnsignedRemoteSnapshot`、
`releasePolicyReinstallsPreviouslyUnsignedSnapshot`。

## 6. 验证清单（发布前）

```bash
cd android

# 1) 信任表加载 + 真实 PEM 端到端（debug assets 测试密钥）
./gradlew :app:testDebugUnitTest \
  --tests 'com.scope.scanner.spec.SpecTrustLoaderTest' \
  --tests 'com.scope.scanner.spec.SpecTrustEndToEndTest'

# 2) 构建与产物断言
./gradlew -Pscope.specBaseUrl="https://<real-base>" :app:assembleRelease
bash scripts/verify_apk.sh app/build/outputs/apk/release/app-release.apk

# 3) 公钥与数据源真的进包
unzip -l app/build/outputs/apk/release/app-release.apk | grep 'assets/spec-seed/manifest.seed.json\|assets/spec-keys/'
grep SPEC_BASE_URL app/build/generated/source/buildConfig/release/com/scope/scanner/BuildConfig.java
```

- `spec-keys/` 至少一个生产公钥；文件名 = `manifest.sig` 的 `key_id`；
- **不得**出现 `t22-test-key.pem`（测试密钥只在 debug）；
- `SPEC_BASE_URL` 非空且为 https。

## 7. 轮换（换 key_id，不中断客户端）

1. 生成新密钥对，公钥入库为 `keys/spec-signing-public-<new-id>.pem`；
2. **先发客户端**：把新公钥放进 `src/main/assets/spec-keys/`，与旧公钥共存（同一 APK 内两份都验）；
3. CI 换 `SPEC_SIGNING_KEY_PEM` / `SPEC_SIGNING_KEY_ID`，重新发布 manifest；
4. 等旧版本更新率足够后，从 assets 删除旧公钥并上调 `min_client.android_version_code`。

轮换期客户端同时信任旧+新 key：旧签名旧版本可验，新签名新版本可验，没有验证空窗。

## 8. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 设置页「数据源：未配置」 | 构建没传 `-Pscope.specBaseUrl` | 重新构建并注入；或接受「本版不提供在线更新」 |
| 「信任公钥：未内置」 | release assets 没有 `spec-keys/*.pem` | 按 §3 注入生产公钥 |
| 「公钥加载失败：<key_id>：…」 | PEM 损坏/不是 EC 公钥 | 用 `openssl pkey -pubin -text` 复核，重导公钥 |
| `spec.signature_invalid` + `unknown_key_id` | APK 里的 key_id 与 manifest.sig 不一致 | 对齐 key_id 文件名与签名工具参数 |
| `spec.not_configured` | 运行时强制调用了检查更新 | UI 正常不会触发；检查是否正确注入 SPEC_BASE_URL |
| 更新后仍是 24 条种子 | 更新失败但 UI 没报错 | **不应发生**：失败会显示错误码；若出现属 bug，查 `logs` 的 `spec trust:` 前缀 |

## 9. 当前仓库状态（2026-11-30）

- `SpecTrustLoader` 已接入 `ScopeGraph`（替换 `SpecTrustStore.Empty`）；
- 占位 `DEFAULT_SPEC_BASE_URL` 已删除，改 `BuildConfig.SPEC_BASE_URL`（默认空）；
- debug assets 内置测试公钥 `t22-test-key`，端到端测试（本地 HTTP + 真实 PEM + REQUIRE 验签 + 激活）通过；
- release **未内置**生产公钥、CI 未配置 `SCOPE_SPEC_BASE_URL` → 当前 release 行为是「数据源未配置 / 无公钥」的显式降级；
  发布前按 §2/§3/§4 注入即可启用在线更新。
