# UA 合成契约（Kotlin 移植）

> 计划书 [§3.4 壳文法与关键联动](./2026-11-30-scope-android-scanner-plan.md)、§4.2（同一台机同一轮的四条 UA）、
> §五（版本池四元组）、§「对拍策略」的 Kotlin 落地。
> 代码：`android/app/src/main/java/com/scope/scanner/profile/`；用例：`android/app/src/test/java/com/scope/scanner/profile/`。
> 基准实现：`libs/ua_builder.py`（只读，语义不改）；对拍夹具：`app/src/test/resources/ua-golden.json`（t10）。
> 夹具字段与 session 语义：[`app/src/test/resources/README.md`](../../android/app/src/test/resources/README.md)。

## 1. 角色划分

| 层 | 负责 | 不负责 |
|---|---|---|
| `UaCatalog` | 把 `SpecSnapshot` 的机型分片 / 壳 / 版本池解析成 `JsonObject` 并建索引；按 `model_id` / `shell_id` / `ver` 取对象 | 任何模板与合成语义 |
| `UaComposer` | 纯函数合成：选 variant、联动校验、槽位解析、渲染 | 读文件、看时钟、联网 |
| `UaJson` | Python 语义的取值判定与数字格式化（`:g`、`%.8g`、banker rounding、版本比较） | 决定错误码 |
| `UaSession` | 会话层注入：壳 variant id 与 REV / MMWEBID / Soul token / Soul time | 设备规格 |
| `RandomSource` | 随机段来源（生产 `SecureRandom`，调试 `SeededRandomSource`） | 决定字段来源 |
| `UaBuildException` / `UaCodes` | 稳定错误码（与 Python 逐字一致） | UI 文案 |

**边界**：`UaComposer` 与 `UaCatalog` 只依赖 `spec.Json*` 与 `SpecSnapshot`，不碰 Android API，可在 JVM 单测里直跑。

## 2. 数据流

```text
SpecSnapshot（assets/spec-seed 或远端快照）
   ├─ models/*.jsonl      → UaCatalog.models   （按 id）
   ├─ shells/*.json       → UaCatalog.shells   （按 shell_id）
   └─ versions/*.json     → UaCatalog.versionEntries(app, platform)（按 ver 取条目）
                                   ↓
             UaComposer.buildUa(model, variantIndex, shell, versionEntry, netType, session)
                                   ↓
                                 UA 字符串
```

```kotlin
val catalog = UaCatalog.fromSnapshot(snapshot)          // t8 的 SpecRepository 给出快照
val composer = UaComposer()                              // 生产：SecureRandom
val ua = catalog.build(
    composer = composer,
    shellId = UaCatalog.shellIdFor(BrowserMode.WECHAT),   // "wechat.android"
    modelId = "android:xiaomi:2106118c",
    variantIndex = 0,
    versionKey = "8.0.70.3060",                          // null/空串 = 不带版本池条目
    netType = "wifi",                                    // wifi/4g/5g/3g/2g/lte/wlan/unknown
    session = UaSession(rev = "…40 位 hex…", mmwebid = "123456789012"),
)
```

## 3. 与 `libs/ua_builder.py` 的逐条对照

| 语义 | Python | Kotlin | 备注 |
|---|---|---|---|
| 模板槽位 | `\{([a-z0-9_]+)\}`，`dict.fromkeys` 去重后按出现顺序解析 | 同一正则，`.distinct()` | 解析顺序固定，错误可复现 |
| 渲染后残留 | 含 `{` 或 `}` → `ua.unrendered_placeholder` | 同 | |
| 模板来源 | `variant.template or shell.template` | 同 | 微信/QQ/灵魂的 variant 无模板，浏览器 Miui 有 |
| variant 选择 | `session.variant_id` → 否则 linkage 过滤 → `when` 过滤 → 加权抽样 | 同 | 钉死 variant 时不校验 `when`（与 Python 一致） |
| 微信三元组 | hex 非空 + `0x28`/`0x18` 分族；Android 的 `xweb`/`mmwebsdk` 必须与选中 variant 同一条 | 同 | 不许自由组合 |
| QQ 联动 | `ver`/`appid` 必填；Android 还要版本池 `build`、`Pixel/`、`StatusBarHeight/`、`GlobalDensityScale/`；iOS 要 `marketname` | 同 | 缺一样就拒绝 |
| 灵魂 | `ver` 必填；`soul_token`/`soul_time` 可注入；`soul_abi`/`suffix` 来自壳常量 | 同 | |
| 派生值 | `os_version/os_us/os_dotted/build_id/marketname/pixel_width/status_bar_px/density_scale/font_scale/sq_ver/rev/mmwebid/soul_*` | 同 | 逐个有单测 |
| 数字文本 | 整数原样、浮点 `f"{v:g}"`（6 位有效数字、去尾零） | `gFormat(6)` | 大整数优先按字面量，避免 double 截断 |
| GlobalDensityScale | `float32` 压缩后 `%.8g` | `float32Text` | 这是最容易出现假差异的一段 |
| 状态栏取整 | Python `round()`（banker's rounding） | `BigDecimal(…, HALF_EVEN)` | 不是四舍五入 |
| 网络归一 | 8 个别名，非法值 `ua.invalid_net_type` | 同（`UaComposer.normalizeNetType`） | `wifi/wlan→WIFI`、`4g/lte→4G`… |
| 会话随机段 | `rng.randbytes/randrange/randint` | `RandomSource`（`nextBytes/nextLong/nextInt`） | 只比对「注入了什么」，不比发生器本身 |

## 4. 随机段与注入

- 生产：`UaComposer()` 用 `DefaultRandomSource`（`SecureRandom`）。调试复现：`SeededRandomSource(seed)`。
- 对拍/回放：`UaSession` 覆盖优先，**给了就不调用 `RandomSource`**；`UaGoldenTest` 注入的
  `SessionOnlyRandomSource` 一被调用就失败，用来证明移植没有多出随机派生。
- 与 Python 相同：同一份输入 + 同一 session，两次合成逐字节相同；不要求两端随机数发生器一致
  （计划书：只对拍文法与字段来源）。

## 5. 错误码（稳定契约）

```text
ua.shell_is_collection            ua.model_platform_invalid         ua.platform_mismatch
ua.shell_app_missing              ua.model_variants_missing         ua.invalid_variant_index
ua.variant_not_object             ua.invalid_net_type
ua.template_missing               ua.tokens_missing                 ua.token_undeclared
ua.unrendered_placeholder         ua.token_source_missing           ua.unsupported_token_source
ua.token_value_invalid            ua.constant_missing               ua.session_missing
ua.unknown_derived
ua.shell_variants_invalid         ua.unknown_variant                ua.no_matching_variant
ua.invalid_variant_weight         ua.unknown_when_key
ua.linkage_field_invalid          ua.linkage_mismatch               ua.missing_hex
ua.hex_family_mismatch            ua.missing_version                ua.missing_appid
ua.missing_qq_build               ua.missing_sq_version
ua.model_field_missing            ua.variant_field_missing          ua.version_field_missing
ua.missing_os_version             ua.missing_build                  ua.missing_marketname
ua.missing_model
ua.missing_pixel_width            ua.missing_status_bar             ua.invalid_status_bar_override
ua.missing_status_bar_dp_table    ua.status_bar_dp_unregistered     ua.missing_density_scale
ua.invalid_density_scale_override ua.missing_font_scale             ua.invalid_font_scale_override
ua.invalid_rev                    ua.invalid_mmwebid                ua.invalid_soul_token
ua.invalid_soul_time              ua.invalid_soul_abi               ua.invalid_soul_abi_suffix
ua.missing_soul_abi               ua.missing_soul_abi_suffix
```

- 全部与 `libs/ua_builder.py` 的 `UABuildError.code` **同名同义**；调用方按码落日志/上报，文案由 UI 决定。
- 另有 3 个 **Kotlin 侧新增的查找错误**（Python 直接拿对象，没有这一步）：
  `ua.unknown_shell`、`ua.unknown_model`、`ua.unknown_version`——属于快照数据问题，不算合成语义。

## 6. 对拍夹具怎么消费（t10 产物）

1. 读 classpath 根的 `ua-golden.json`（`app/src/test/resources/`）。
2. 用随包快照建 `UaCatalog`；`model_id` / `shell_id` / `version_key` 必须都能查到。
3. `session` 五个键原样注入；`net_type` 按 §3 归一。
4. 断言渲染结果与 `ua` **逐字节相等**，并把 `data_version` 与快照 manifest 对齐。

夹具覆盖：200 条 = browser 41 + webview 41 + wechat 41 + soul 41 + qq 36；5 个 Android 壳、
24 个种子机型、40 个可用 (机型, 变体) 组合、4–24 个版本、5 种网络。

## 7. 测试与验证

```bash
cd android
./gradlew :app:testDebugUnitTest            # 全仓单测（含 UA 对拍）
./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.profile.*'
```

| 用例 | 数量 | 覆盖 |
|---|---:|---|
| `UaGoldenTest` | 3 | 夹具形状 / 200 条逐条回放 / `data_version` 与快照对齐 |
| `UaComposerContractTest` | 47 | 微信三元组、QQ 联动、模板与 token 解析、when 条件（platform/manufacturer/os_major/min_os/max_os/net_type）、会话段格式、随机源注入、网络归一、快照目录查找、iOS 分支 |

错误码对齐的验证方式：同一份输入分别喂 `libs/ua_builder.build_ua()` 与 Kotlin `UaComposer`，
逐场景比对 `code`——已核对 38 个拒绝场景（微信 3、QQ 9、机型/模板 14、会话 12）+ 3 个正向渲染
（when 命中 / Safari.ios / 微信 iOS），全部一致；数据换版本后重跑生成器即可复检。
数据换版本后：先重建种子包，再用 `python3 tools/gen_ua_golden.py` 重新生成夹具，单测会立刻暴露差异。

## 8. 边界与已知限制

- **只做 Android 壳**：计划书 §1 明确 Android 端不做 iOS 版本；`UaComposer` 保留了 iOS 分支
  （`hex` 分族、`marketname`、`os_us`），但 App 只走 5 个 `.android` 壳。
- **不比对随机算法**：Python 的 MT19937 与 `java.util.Random` 输出不同；对拍只覆盖「注入值 → 文法」。
- **variant 钉死时不校验 `when`**（与 Python 一致）：调用方给的 `variantId` 必须来自同一壳的 variants。
- **加权抽样未做逐位复现**：分布由各自实现决定；测试通过两两不同的随机种子断言「钉死后结果不变」。
- **夹具与快照同版本**：`data_version` 变了必须重新生成夹具，否则 `UaGoldenTest` 的版本断言会失败。
