# spec manifest 契约（Android 侧实现）

> 计划书 [§4.3 manifest 契约（实测字段）](./2026-11-30-scope-android-scanner-plan.md) 的 Kotlin 落地。
> 代码：`android/app/src/main/java/com/scope/scanner/spec/`；用例：`android/app/src/test/java/com/scope/scanner/spec/`。
> 更新链路（下载/验签/原子切换）见 [spec-repository.md](./spec-repository.md)。
> 生成器与数据源：`tools/build_spec_pack.py`、`dist/spec-pack/manifest.json`、`assets/spec-seed/manifest.seed.json`。

## 1. 角色划分

| 层 | 负责 | 不负责 |
|---|---|---|
| `SpecManifest` / `SpecDataVersion` | 不可变模型、元组比较、`min_client` 门槛判定 | 任何 IO |
| `SpecManifestParser` | 解析 + 字段/组合/交叉校验，失败带错误码 | 验签、sha256 实算、下载、落盘 |
| `SpecRepository`（t8） | 读 assets/网络、验签、sha 校验、原子切换快照 | 重新解释字段语义 |

远端全量包与随包种子共用同一模型，区别只有 `kind`（`full` / `seed`）与 `data_version` 前缀。

## 2. 字段与校验规则

必需字段缺失、类型不符、组合不符都记一条 issue，最后一次性抛 `SpecManifestException`。

| 字段 | 必需 | 规则 |
|---|---|---|
| `schema_version` | 是 | 整数；`< 1` 非法；`> SUPPORTED_SCHEMA_VERSION(1)` → `spec.version_unsupported`，**不降级解析** |
| `dataset` | 是 | 必须等于 `scope-device-specs` |
| `kind` | 是 | `full` / `seed` |
| `channel` | 否 | `stable` / `beta`；缺省 `stable` |
| `data_version` | 是 | `YYYY.MM.DD.N`（年 2000–2999、月 1–12、日 1–31、N ≥ 0）；`kind=seed` 必须带 `seed-` 前缀，`kind=full` 必须不带 |
| `generated_at` | 否 | 原样字符串（不强制 RFC3339，`SpecSnapshot.generatedAt` 直接用） |
| `generator` / `hash` | 否 | 字符串；`hash` 是生成器占位值，**不要拿来校验** |
| `source` | 否 | 对象；`repo` 必填、`commit` 可选 |
| `format` | 否 | 对象；`models` / `shells` / `versions` / `compression` 均为字符串 |
| `counts` | 否 | 对象；已知键必须为非负整数，未知键忽略；与 `files` 交叉校验（见 §4） |
| `shards` | 否 | 对象，值为非负整数；`models_android` 必须等于 Android 分片条目数 |
| `min_client` | 否 | `android_version_code`（非负整数）/ `desktop_version`；用于门槛判定 |
| `files` | 是 | 非空数组，每条按 §3 校验 |

`files[].path` 必须是**包内相对 POSIX 路径**：不能以 `/` 开头，不能含反斜杠、冒号、空段、`.`、`..`；
同一 manifest 内 path 不得重复（重复即拒绝，避免客户端按 path 覆盖写产生歧义）。

## 3. `files[]` 条目

| 字段 | 必需 | 规则 |
|---|---|---|
| `path` | 是 | 见上；解析后原样保留（快照目录拼接靠它） |
| `kind` | 是 | `models` / `shells` / `versions` / `schema` |
| `bytes` | 是 | 非负 64 位整数；下载后长度必须一致（防截断） |
| `sha256` | 是 | 64 位 hex；解析时统一小写，比较用 `FileEntry.sha256Matches()`（大小写不敏感） |
| `records` | 视 kind | `models` / `shells` / `versions` 必填；`schema` 不允许出现 |
| `platform` | 视 kind | 仅 `models`：必填且为 `android` / `ios`；其他 kind 不允许出现 |
| `app` | 视 kind | 仅 `shells` / `versions`：必填，`^[a-z][a-z0-9_-]*$`（wechat / qq / browser / webview / soul） |

`files[].sha256` 是对**原始字节**的摘要（§4.3）：HTTP gzip 由客户端透明解压后再校验，不接受压缩流哈希。

## 4. 交叉校验（防「manifest 与文件清单不同步」）

- `counts.models` == 所有 `models` 条目 `records` 之和；
- `counts.models_android` / `counts.models_ios` == 对应平台分片 `records` 之和；
- `counts.shells` == 所有 `shells` 条目 `records` 之和；
- `counts.version_pools` == `versions` 条目数（不是 records 之和）；
- `shards.models_android` == `models` + `platform=android` 的条目数（种子包 `shards={}`，跳过）。

`counts.variants*` 无法从 `records` 反推，不做交叉校验。

## 5. `data_version` 比较

`SpecDataVersion` 按数字元组 `year.month.day.sequence` 逐段比较：

```text
2026.11.30.9  <  2026.11.30.10   （字符串比较会得出相反结论）
2026.9.30.10  <  2026.11.1.1     （按数字比，不按字符串补零）
seed-2026.11.30.1  ==  2026.11.30.1  （前缀不参与比较，仅标记来源）
```

更新判定（§4.4）：`remote.dataVersion.isNewerThan(current.dataVersion)` 为 true 才下载；相等不动，变旧不降级。

## 6. 失败语义（对齐 §4.4）

| 码 | 触发 | 客户端动作 |
|---|---|---|
| `spec.manifest_invalid` | JSON 坏、字段缺失/类型错、path 逃逸/重复、sha256 形状错、组合规则错、counts/shards 对不上 | 丢弃该包，保留旧快照，按 1h/6h/24h 退避 |
| `spec.version_unsupported` | `schema_version > 1` | 提示升级客户端，保留旧快照，不重试 |

`parseResult()` 返回 `SpecManifestResult.Failure(code, issues)`，`issues` 一次列全，不必逐条试。

## 7. API 速查

```kotlin
val manifest = SpecManifestParser.parse(bytes)     // 抛 SpecManifestException
val result = SpecManifestParser.parseResult(text)  // Success / Failure
manifest.dataVersion.isNewerThan(current)          // 是否严格更新
manifest.requiresNewerClient(BuildConfig.VERSION_CODE)
manifest.modelFiles()                              // models + android
manifest.sha256ByPath                              // 增量下载比较
manifest.filesNeedingDownload(knownSha256ByPath)    // §4.4 增量：只返回 sha256 变化的条目
manifest.file("shells/wechat.json")
```

## 8. 测试

```bash
source android/toolchain.env.sh && cd android && ./gradlew :app:testDebugUnitTest
```

用例（52 条，全部 JVM，无 Android 依赖）：

- `JsonParserTest`（12）：嵌套/转义/Unicode/BOM；拒绝尾逗号、重复键、单引号、前导零、控制字符、尾随内容、超深嵌套。
- `SpecDataVersionTest`（8）：元组顺序、月份/序号按数字比、相等不算更新、`seed-` 前缀、非法格式。
- `SpecManifestParserTest`（32）：真实种子包（字节数 / sha256 / records 与磁盘 jsonl 逐项对账）与真实全量包（每个条目重算 bytes + sha256）；未知 schema；缺字段；重复路径；路径逃逸；sha256 形状；platform/app/records 组合；counts/shards 交叉校验；增量下载选择；一次报多条 issue。

真实数据用例不钉死 `data_version` 与条目数，数据仓库重新生成后仍然成立。

`dist/spec-pack/` 未生成时，全量包用例用 `Assume.assumeTrue` 跳过（CI 里不会假失败）。
