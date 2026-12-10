# spec 仓库客户端：SpecRepository（更新 / 验签 / 原子切换）

> 计划书 [§4.4 客户端更新算法](./2026-11-30-scope-android-scanner-plan.md) 的 Android 落地，
> 契约来源：t7 的 [manifest 契约](./spec-manifest.md)、t2 的签名契约（`scope-device-specs/tools/sign_manifest.py` + `keys/README.md`，ECDSA P-256，`value=base64(r||s)`）。
> 代码：`android/app/src/main/java/com/scope/scanner/spec/`；用例：`android/app/src/test/java/com/scope/scanner/spec/`。

## 1. 角色

| 组件 | 职责 | 不负责 |
|---|---|---|
| `SpecRepository` | 拉 manifest（ETag）→ 版本/门槛判定 → 验签 → 增量下载 → staging 校验 → 原子切换 → 保留 2 版 | 调度（24h 节流）、UI、DataStore |
| `SpecRemoteSource` / `HttpUrlTransport` | `<base>/<channel>/…` 拼 URL、GET、If-None-Match | 重试策略 |
| `SpecSignatures` / `SpecTrustStore` | manifest.sig 解析、按 key_id 选公钥、raw r||s → DER 后 `SHA256withECDSA` 验签 | 私钥（永不进客户端） |
| `FileSpecSnapshot` | [SpecSnapshot] 的只读目录视图 + `signatureVerified` / `isUnsignedRemote` | 写盘 |

## 2. 目录布局与指针协议

```text
<app 私有目录>/specs/
  current                        # 指针：当前快照目录名（= data_version），内容 "2026.11.30.1\n"
  .etag-stable                   # manifest 的 ETag（按 channel 分文件）
  .staging-<ver>-<uuid>/         # 构建中的快照；成功 rename，失败整目录删除
  2026.11.30.1/                  # 已激活快照（远端只保留 2 份）
    manifest.json  manifest.sig  .spec-meta.json
    models/android/*.jsonl  shells/*.json  versions/*.json
  seed-2026.11.30.1/             # 种子快照（首装兜底，不参与 2 份淘汰）
    manifest.seed.json  .spec-meta.json  …
```

- **原子切换**：所有文件先写 `.staging-…`（每个文件 `FileDescriptor.sync()`）→ `Files.move(staging, <ver>, ATOMIC_MOVE)` →
  临时文件 + fsync + `ATOMIC_MOVE` 写 `current` → 清理旧版。任何一步失败，`current` 不动、staging 删除。
- **保留 2 版**：`maxRetainedSnapshots=2`，只淘汰**远端**快照；种子目录永久保留。
- `.spec-meta.json`：`{dataVersion, kind(remote|seed), signed, keyId, activatedAt}`，`currentSnapshot()` 用它还原验签状态。

## 3. 更新算法（`checkForUpdate()`）

```text
读 current（缺失 → 不带 ETag）
  → GET <base>/<channel>/manifest.json
      304 → UpToDate(NOT_MODIFIED)
      非 200 → Failed(spec.network)
  → SpecManifestParser.parse（schema_version 守卫）
      schema_version > 1 → spec.version_unsupported
      其余非法 → spec.manifest_invalid
  → kind 必须是 full；min_client.android_version_code > 当前 versionCode → spec.client_too_old
  → data_version 不严格更新 → UpToDate(SAME_OR_OLDER_VERSION)（不降级）
  → GET manifest.sig
      404：REQUIRE → spec.signature_invalid(unsigned)；ALLOW_UNSIGNED → 继续（标记未签名）
      200：parse + 按 key_id 选公钥验签，失败 → spec.signature_invalid
  → 逐文件比 sha256：变化的下载；不变且旧快照里存在的硬链接复用（失败退回复制）
      长度不符 / sha256 不符 → spec.sha_mismatch
      models 分片非空行数 ≠ records → spec.records_mismatch
  → 写 manifest.json / manifest.sig / .spec-meta.json → fsync → rename → 写 current → 清理旧版
  → Activated(snapshot, previousDataVersion, downloadedFiles, reusedFiles)
```

返回值是 [SpecUpdateOutcome]：`Activated` / `UpToDate` / `Failed(error)`，**不抛异常**；
失败码见 §5。调用方按码决定提示与退避（1h/6h/24h），不需要 `try/catch`。

## 4. 验签（t2 契约）

- 签名覆盖 **下载到的 manifest.json 原始字节**：不解析再序列化、不去空白。
  `manifest.sig` 里 `value = base64(r||s)`，各 32 字节；`alg = ecdsa-p256-sha256`。
- JCA 的 `SHA256withECDSA` 只吃 DER，所以客户端把 r||s 转 DER ECDSA-Sig-Value 再验
  （不用 `SHA256withECDSAinP1363Format`：minSdk 26 不保证有）。
- **按 key_id 选公钥**：`SpecTrustStore` 可同时放旧 + 新公钥，轮换期两版签名都能验；
  不认识的 key_id 一律拒绝（`unknown_key_id`），绝不「验不了就放行」。
- 策略：
  - `REQUIRE`（release）：`manifest.sig` 必须存在且验签通过；
  - `ALLOW_UNSIGNED`（debug）：**只**在签名文件不存在时放行，激活出的快照
    `signatureVerified=false`、`isUnsignedRemote=true`，UI 必须显式标记「未签名数据」；
    签名存在但不合法仍然拒绝。
- 公钥来源：APK assets 的 `spec-keys/<key_id>.pem`（`-----BEGIN PUBLIC KEY-----`），
  由 `SpecTrustLoader` 在 `ScopeGraph.create()` 时扫描加载（t22 / R1）：
  - 文件名（去 `.pem`）= key_id；逐文件解析，失败进 `SpecTrustStatus.failures` 并打日志，不静默空表；
  - 生产公钥放 `src/main/assets/spec-keys/`；测试公钥只放 `src/debug/assets/spec-keys/`（release 不含测试密钥）；
  - 目录为空：release UI 显示「信任公钥：未内置」并禁用检查更新（`spec.trust_keys_missing`）。
  生成/发布/轮换流程见 [release-data-path.md](release-data-path.md)。
- **R2 读侧不设防已修复**：`REQUIRE` 策略下 `currentSnapshot()/readCurrentSnapshot()`
  遇到 `isUnsignedRemote` 一律不供给（等价于没有当前快照，回退种子），
  不再让 debug 期激活的未签名快照继续被机型库/指纹读取。

## 5. 错误码（`SpecUpdateError.code`，wire 值）

| 码 | 触发 | 重试策略 |
|---|---|---|
| `spec.manifest_invalid` | JSON 坏、字段/计数与 files 对不上、kind 不是 full | 不重试（等数据修好） |
| `spec.version_unsupported` | `schema_version` 高于客户端上限 | 不重试，提示升级客户端 |
| `spec.signature_invalid` | 无签名（release）、坏签名、未知 key_id、alg 不支持 | 不重试（签名/发布问题） |
| `spec.sha_mismatch` | 文件长度或 sha256 与 manifest 不符 | 不重试（数据损坏/被篡改） |
| `spec.records_mismatch` | models 分片行数 ≠ `records`（截断） | 不重试 |
| `spec.client_too_old` | `min_client.android_version_code` > 当前 versionCode | 提示升级，保留旧快照 |
| `spec.network` | 连接失败、超时、HTTP 非 200/304/404 | 按 1h/6h/24h 退避 |
| `spec.disk_full` | 写盘 ENOSPC | 释放空间后重试 |
| `spec.storage_invalid` | 目录/指针异常、原子移动失败 | 可重试，必要时清 `specs/.staging-*` |
| `spec.not_configured` | `BuildConfig.SPEC_BASE_URL` 为空（未注入数据源） | 不请求网络、不写 lastSpecCheckAt；UI 置灰并显示「数据源未配置」 |

`spec.client_too_old` / `spec.records_mismatch` 是对 §4.4 的细分（原表只有 6 个码），
目的：UI 能区分「请升级客户端」与「数据坏了」。

## 6. 种子快照（`installSeed`）

- 首装把 `assets/spec-seed/` 解出的目录整体复制成 `specs/<seed-data_version>/`，
  写 `.spec-meta.json(kind=seed, signed=false)` 与 `current`。
- 已有任何当前快照时**不覆盖**（返回 `UpToDate(CURRENT_EXISTS)`），种子只做兜底。
- 种子 kind=SEED：不算「未签名远端数据」（`isUnsignedRemote=false`），`isTrusted=true`。
- 目录名固定 `seed-<YYYY.MM.DD.N>`；不参与远端「保留 2 版」淘汰。

## 7. 接入（t9 / t15 / ScopeApp）

```kotlin
val trustLoad = SpecTrustLoader.load(context.assets, logger = { Log.d("ScopeGraph", it) })
val repository = SpecRepository(
    specsRoot = File(context.filesDir, "specs"),
    source = SpecRemoteSource(HttpUrlTransport(), baseUrl = BuildConfig.SPEC_BASE_URL, channel = "stable"),
    trust = trustLoad.store,
    signaturePolicy = if (BuildConfig.DEBUG) SpecSignaturePolicy.ALLOW_UNSIGNED else SpecSignaturePolicy.REQUIRE,
    clientVersionCode = BuildConfig.VERSION_CODE,
)
// 未配置时：configuration.dataSourceConfigured=false → UI 置灰「检查更新」
repository.installSeed(seedDir)          // 首装：只读一次 assets
repository.currentSnapshot()             // UI 读机型/壳/版本
repository.checkForUpdate()              // 设置页「检查更新」/ 冷启动 24h 节流
```

- 所有方法同步、内部加锁：调用方放在 `Dispatchers.IO`（§3.4），不要在主线程调。
- UI 文案：`snapshot.isUnsignedRemote` 为真时显示「未签名数据」，不得静默当可信。
- 数据读取只通过 `snapshot.resolve(relativePath)` / `modelShards` / `shells` / `versionPools`。

## 8. 测试

```bash
source android/toolchain.env.sh && cd android && ./gradlew :app:testDebugUnitTest
```

全部 JVM 用例（真实本地 HTTP 服务：`ServerSocket` 手写的 HTTP/1.1 假仓库 + 真实 EC P-256 密钥对，不用 mock 网络、不依赖 `jdk.httpserver` 模块）：

| 用例类 | 覆盖 |
|---|---|
| `SpecSignatureTest`（8） | raw(r\|\|s)↔DER 转换（24 组随机向量）、篡改、未知 key_id、alg 不支持、坏文档、轮换双公钥、PEM 往返 |
| `SpecRepositoryUpdateTest`（20） | 正常安装、ETag 304、增量只下变化文件、保留 2 版、篡改文件、篡改 manifest、坏签名、未知 key_id、无签名（release 拒绝 / debug 标记）、断网、404、坏 JSON、schema 过高、min_client 门槛、records 截断、旧版本不降级、失败后重试、种子不覆盖远端 |
| `SpecSeedInstallTest`（2） | 首装种子（24 机型/1 分片/指针/meta）、重复安装 no-op、非 seed manifest 拒绝 |

核心断言（验收）：**篡改后拒绝激活且旧快照不变** ——
`current` 内容、旧快照文件字节、快照目录列表在失败前后逐项比对，且 `.staging-*` 必须清理干净。
