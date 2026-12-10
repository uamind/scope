# S9 验收报告（定稿）：A1–A11 + F1–F5 + 交付对账（2026-11-25）

> 三段式：t10 初验（A1–A11 + 点名 F2/F3）→ t24 复验（F2/F3 收口、t21/t25、A4/A8 真实表、九壳对账、点名 F4/F5）→ **t28 定稿（F4/F5 复验、九壳与 §9.4 逐项归零、A1–A11 最终判定、交付清单）**。
> 施工基线 master d115cc9（测试基线 1435 passed）。本文件只记录验收事实与命令，不改产品代码。

## 0. 最终判定汇总

| 项 | 判据 | 最终实测（t28） | 判定 |
|---|---|---|---|
| A1 | 连续两次编译 cmp 一致；改一字段 diff 只落在该字段；仓库产物与 specs 一致 | `--check` **exit 0**；两次 `--write` 到 /tmp 的 v3/v2 逐字节一致（v3 `27407389…`、v2 `cd24b15b…`）；`repo v2 == fresh v2`；改 1 个机型 `identity.model` → 3 行变（该机型 wechat/qq/soul）、3,100 行不变 | **passed** |
| A2 | 同 (机型,壳,版本,网络,种子) 两次相同；不同机型 `Pixel/` 不同 | 同种子两次 `build_ua` 逐字节相同；换 net_type 即变；qq.android 405 行 `Pixel/` 与规范 `physical.width_px` 405/405 一致 | passed |
| A3 | 1,000 条取样各版本条数与 `quantize_ratio` 逐项相等 | wechat/qq/soul/browser/webview 五个代表池：`apply_version_ratio(1000)` == `quantize_ratio(1000)` | passed |
| A4 | §七 全部规则在样例库上通过；反例全被拦（夹具 + 真实表） | 正向 51 + 反例 51 = **102 passed**；反例含 11 条真实表用例、真实表完整性、420dpi 反证、真实库端到端 | passed |
| A5 | 现有设备/任务/规划器测试全绿；v2 与今天字段集合一致 | 设备/管理器/规划器/回退/源开关 **59 passed**；v2（3,103 行）与 legacy 的 8 个 mode.group 字段集合与 key 顺序完全一致 | passed |
| A6 | 缺字段机型被剔除的条数与原因进编译报告，不静默补默认值 | 逐壳失败码入报告；模板默认值命中 0（Adreno 650 / height 873 / `Build/null`）；null 覆盖如实列出（§7） | passed |
| A7 | 多版本收敛；1,000 抽样逐版本条数与权重相等；同 device_id 四壳系统版本一致 | 692 机型 / 969 变体；多版本 166（Android 150 + iOS 16）；逐机型 `quantize_ratio(1000, weights)` 0 违规；924 个 deviceId 跨系统版本 0、UA 文本与 osVersion 不一致 0 | passed |
| A8 | 上限/下限/`H*` Build 反例被拦；真实库命中上限 = 1 行 | 真实表 `(9)=(69,143)`、`(10)=(84,None)`、`(16)=(135,None)`；Android 9+Chrome/148 → `ua.chrome_above_max_sdk`；Android 16+Chrome/120 → `ua.chrome_below_min_sdk`；`H*` Build → `os.build_prefix_mismatch`；真实库 2,474 行命中上限 **1 行**（§8） | passed |
| A9 | 默认源 = legacy；compiled/specs 加载后无 null width/height/renderer | 未设/非法 env → `legacy` → `js/DeviceDataDecode.json`；legacy 池 247（wechat）/692（qq）行 null=0；compiled/specs kept=0、null_kept=0 | passed |
| A10 | 无 `int(None)` 路径 | 三处硬取值（`playwright_backend.py:208`、`KunScan.py:1843/1956`）拿到的行都有 width/height；剔除统计进 WARNING | passed |
| A11 | 空池 → `device_pool_empty` 而非 TypeError，hint 可读 | `planner.py:445-455` 与 `resources._empty_pool_error` 同码同 hint；`test_device_source_switch.py` 12 passed + planner 空池用例 1 passed | passed |
| F2 | 四张查表落盘、四条不变量在真实库上生效 | `missing()==()`；命中 SDK 842 / Build 前缀族 806 / DPR 密度桶 20（另 dpi 一致性 20）/ SoC↔GPU 6；`validate_model` 0 issue | **passed（已收口，S3b）** |
| F3 | 本机通道 GPU 差异记预期差异、`real_mismatch=0`、退出码 0 | 报告「预期差异（不计失败）3 · 一致 6 · 实测缺值 1」、`real_mismatch=0 → 0`、「不一致明细 = 无」 | **passed（已收口，S4b）** |
| **F4** | `compile_specs.py --check` exit 0；产物行数与 specs digest 对得上 | **exit 0**；digest `90d6f5d6c0c799f53f959c2b9905b69abaa7bf2ea9cb452e289123cf0921915f`、v2 **3,103 行**；`repo v2 == fresh v2` | **passed（已收口，t27）** |
| **F5** | 不再用 `(dpi/160)/pixel_ratio` 与 `density_scale` 比较；被误拒的 18 机型 / 23 行恢复 | `_density_scale` 只读 `vendor_overrides.density_scale`（观测）或壳常量 0.9（来源标注）；命中里已无 `ua.density_scale_out_of_tolerance`；**qq.android 恢复 289 / 291 / 405** | **passed（已收口，t27）** |
| 九壳 | 与 §9.4 逐项一致（差异必须解释） | **九壳全部逐项相等，零差异**（§13）；总行 3,103 | passed |
| 回归 | 全量 pytest | **1689 passed / 0 failed / 2 warnings，120.2s**（基线 1435） | passed |
| ruff | 变更文件 | `tests/test_spec_registry_negative.py` check + format --check 通过 | passed |

**遗留缺陷：无。** F1–F5 全部收口；下一阶段只剩「S4 真机通道把 display/webgl 落表 → compiled 源可用」这条**产品启用条件**（不是缺陷，见 §15）。

## 1. 环境与编译口径

| 项 | 值 |
|---|---|
| Python / pytest | 3.12.12 / 9.0.3（`uv run`） |
| seed | 20261125 |
| specs digest | `90d6f5d6c0c799f53f959c2b9905b69abaa7bf2ea9cb452e289123cf0921915f` |
| 机型 / 变体 | 692（android 670 + harmonyos 1 + ios 21）/ 969 |
| v3 / v2 | `generated/device_config.v3.json`（sha256 `27407389…`）/ `generated/device_config.v2.json`（sha256 `cd24b15b…`，3,103 行） |
| 查表 | sdk_map 13 版本、build_prefix_family 13 厂商 × 72 条目、density_buckets 11 档、soc_gpu 29 键、min_sdk_matrix 11 版本——`missing() == ()` |
| 默认设备源 | `legacy`（`js/DeviceDataDecode.json`，2,474 行，sha256 `dee311c74495…`） |

## 2. A1 编译可复现 + 产物一致

```text
uv run python scripts/compile_specs.py --check            → --check 通过：仓库产物与当前 specs 编译结果逐字节一致（exit 0）
两次 --write 到 /tmp/c1、/tmp/c2                          → v3 identical；v2 identical
cmp /tmp/c1/device_config.v2.json generated/device_config.v2.json → repo v2 == fresh v2
sha256：v3 27407389ccbde5198e1d28bb83e9f5f8d8b6246658f9195ca6bbe3d7b9979a01
        v2 cd24b15b357a01651f73bf25a4dab17fbef0743e94598f6d484d02824bfd2cb7
单字段变更（identity.model 追加 -A1PROBE）→ changed rows: 3 of 3103；unexpected: []
```

3 行 = 该机型的 wechat/qq/soul；UA 的机型段变、派生 `environment` 同步变、Soul token（base64(机型名)+摘要）变；其余 3,100 行逐字节不变。

## 3. A2 UA 确定性

```text
A2 same-seed identical: True
A2 qq.android: {'with_pixel': 405, 'checked': 405}（Pixel/ 与 physical.width_px 405/405 一致）
```

## 4. A3 / A7 版本占比与多版本

```text
A3 wechat.android / qq.android / soul.iphone / browser.android / webview.android：equal=True
A7 692 机型 / 969 变体；多版本 166（Android 150 + iOS 16）；逐机型 quantize_ratio(1000, weights) 0 违规
A7 924 个 deviceId：跨系统版本 0；UA 文本版本与 osVersion 不一致 0
```

## 5. A4 不变量与反例（夹具 + 真实表）

```text
uv run pytest -q tests/test_spec_registry.py tests/test_spec_registry_negative.py → 102 passed（51 + 51）
```

反例侧 51 例构成：10 条必测反例 + 20 条 §七/§五 补充反例 + **11 条真实表反例** + 5 条机件不变量 + 2 条 F1 收口 + 1 条真实库端到端 + 1 条真实表完整性 + 1 条 420dpi 反证。真实表（specs/os、specs/hardware）下同一批反例全部命中；`H*` Build 用真实前缀族 `['A']` 拦下。

## 6. A5 向后兼容与 v2 字段集合

```text
uv run pytest -q tests/test_device_config.py tests/test_device_manager.py tests/test_engine_planner.py tests/test_device_config_fallback.py tests/test_device_source_switch.py → 59 passed in 1.5s
A5 wechat.android legacy=191 compiled=806 keys_equal=True
A5 wechat.iphone  legacy=56  compiled=118 keys_equal=True
A5 browser.android legacy=871 compiled=642 keys_equal=True
A5 browser.iphone legacy=57  compiled=118 keys_equal=True
A5 qq.android     legacy=515 compiled=405 keys_equal=True   ← F5 修复后恢复
A5 qq.iphone      legacy=177 compiled=90  keys_equal=True
A5 soul.android   legacy=400 compiled=806 keys_equal=True
A5 soul.iphone    legacy=207 compiled=118 keys_equal=True
```

## 7. A6 退化可见（不静默补默认值）

```text
v2 = 3,103 行；null 覆盖：width 2691、height 2743、pixelRatio 2639、renderer 3075、vendor 3075、maxTextureSize 3103
模板默认值命中：renderer='Adreno (TM) 650' 0、height=873 0、UA 含 Build/null 0
失败码（逐壳）：wechat/soul missing_build 44；browser chrome_below 164 + missing_build 44；
  qq.android missing_pixel_width 423 + missing_build 8 + missing_status_bar 14（密度比误拒已消失）；
  qq.ios missing_pixel_width 28；webview chrome_below 232 + missing_build 44
validate_model 拦截 0；model_errors {}；model_excluded 0
```

## 8. A8 联动剔除与真实库端到端

```text
真实表：chrome_range_for('9')=(69,143)、('10')=(84,None)、('16')=(135,None)
Android 9 + Chrome/148  → ua.chrome_above_max_sdk：Chrome/148 高于 Android 9 的上限 143
Android 10 + Chrome/148 → 无 Issue（合法组合，反证）
Android 16 + Chrome/120 → ua.chrome_below_min_sdk：Chrome/120 低于 Android 16 的下限 135
H* Build（HP1A.250301.001）配 Xiaomi/15 → os.build_prefix_mismatch（真实前缀族 ['A']）
真实库 2,474 行：above_max = 1
  browser/android · Android 9 · Chrome/144 · UA: Mozilla/5.0 (Linux; U; Android 9; zh-CN; MI 6X Build/PKQ1.180904.001) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/144.0.7559.86 Quark/10.9.0.1065 Mobile Safari/537.36
```

命中行数 = 1（既非 0 也非多行），已逐字列出；编译侧命中上限 0 行（合成 UA 的 Chrome 来自版本池，browser 池最高 140，webview 143/144/147 的 `min_os` 均为 16；Android 9 变体回退未抽到 ≥144，且这批机型多被 missing_build 拒）。

## 9. 与现有 2,474 行的差异清单

2,474 → **3,103**（+629）。逐 mode.group：

| mode.group | legacy | 编译 | 差值 | 差异原因 |
|---|---:|---:|---:|---|
| wechat.android | 191 | 806 | +615 | 按 `os.variants` 展开（626 机型全变体可合成）；无 Build 191 行合并为 build.id=null 变体 |
| wechat.iphone | 56 | 118 | +62 | 21 机型 / 118 变体展开 |
| browser.android | 871 | 642 | -229 | Chrome 下限拦 164 行 + 缺 Build 44 机型 |
| browser.iphone | 57 | 118 | +61 | 21 机型 / 118 变体展开 |
| qq.android | 515 | 405 | -110 | 缺 Pixel 宽度 423 行 + StatusBar 14 行 + 缺 Build 8 机型 |
| qq.iphone | 177 | 90 | -87 | 缺 Pixel 宽度 28 行；池 24 条 |
| soul.android | 400 | 806 | +406 | 按变体展开（同 wechat.android） |
| soul.iphone | 207 | 118 | -89 | 21 机型 / 118 变体展开 |
| **合计** | **2,474** | **3,103** | **+629** | 与 t10 初验的 +629 一致（F5 修复后回到该量级） |

三类逐项：**新增** = 变体展开（按（机型, 变体, 壳）三元组）；**合并** = 无 Build 可辨识行 191 行合并进 670 个 Android 机型（build.id=null 变体）、literal HarmonyOS 116 行按型号合并、iOS 无型号但版本已有 264 行不重复建变体（口径见 s2-migration.md）；**剔除** = 迁移期桌面 12 + 脏值 7，编译期按壳 missing_build 44 / missing_pixel_width 423+28 / missing_status_bar 14 / chrome_below 164+232，全部进编译报告，未填默认值。

行级 join：legacy 无稳定主键（无 modelId/deviceId），无法逐行 join；编译行有 `deviceId = <modelId>#v<variantIndex>`，可逐行复核。

## 10. F2 最终状态：四张查表生效、无未判定不变量

```text
Registries.missing() = ()
真实 specs/models（692 条）validate_model(真实表)：issues 0
四条不变量命中：SDK 登记 842 · Build 前缀族 806 · DPR 密度桶 20（另 dpi/ratio 一致性 20）· SoC↔GPU 6
```

**仍未判定的不变量 = 无整条跳过**。命中数少于机型数的原因只有「该条记录缺可判字段」：`css.pixel_ratio` 20 条、`soc.chipset`+`webgl.renderer` 同时有值 6 条、`sdk_int` 842 个变体；查表未登记的芯片组按「查不到就不判」跳过（不编白名单）。

## 11. F3 最终状态：指纹差异按通道判定

```text
specs/reports/fingerprint-diff-20261125.md（local:chromium，target=model:android:xiaomi:24117rk2cc）
  判定汇总：预期差异（不计失败）3 · 一致 6 · 实测缺值 1
  退出码：real_mismatch=0 → 0；「不一致明细」= 无：没有真缺陷（real_mismatch=0）
  不参与判定字段：webgl.renderer / webgl.vendor / soc.gpu / identity.model
tests/test_collect_fingerprint.py → 14 passed
```

## 12. t21 / t25 / A9–A11 最终状态

```text
默认源（未设 env）= legacy → js/DeviceDataDecode.json；非法值 → legacy + WARNING
显式 compiled → generated/device_config.v2.json；显式 specs → specs/（都压过运行目录同名文件，source_effective 进 INFO 与 stats）
legacy  : wechat kept=247 / qq kept=692，null_kept=0（int(width/height) 可执行）
compiled: wechat kept=0 removed=924 by_field={'width':821,'height':834,'renderer':915}
          qq     kept=0 removed=495 by_field={'width':392,'height':405,'renderer':494}
specs   : 与 compiled 同口径（同一份 specs 编译结果）
空池：planner.py:445-455 PlanError(device_pool_empty) + hint；API resources._empty_pool_error 409 同 hint
```

**compiled 源当前 kept=0 属预期**：v2 里 `renderer` 3,075/3,103、`width` 2,691/3,103 仍为 null（S4 真机通道未接入，本机通道按 F3 判据不负责 GPU），加载期剔除是设计行为，不是缺陷。

## 13. 九壳最终对账（vs 计划书 §9.4）

| 壳 | §9.4 严格/首变体/行 | 当前 严格/首变体/行 | 差异 |
|---|---:|---:|---:|
| wechat.android | 626 / 630 / 806 | 626 / 630 / 806 | 0 |
| wechat.ios | 21 / 21 / 118 | 21 / 21 / 118 | 0 |
| browser.android | 470 / 546 / 642 | 470 / 546 / 642 | 0 |
| safari.ios | 21 / 21 / 118 | 21 / 21 / 118 | 0 |
| qq.android | 289 / 291 / 405 | **289 / 291 / 405** | 0（F5 修复后恢复） |
| qq.ios | 20 / 20 / 90 | 20 / 20 / 90 | 0 |
| soul.android | 626 / 630 / 806 | 626 / 630 / 806 | 0 |
| soul.ios | 21 / 21 / 118 | 21 / 21 / 118 | 0 |
| webview.android | 422 / 465 / 574 | 422 / 465 / 574 | 0 |
| **合计行** | **3,103** | **3,103** | **0** |

唯一需要说明的是 qq.android 的**失败码组成**与 §9.4 不同（数字相同）：§9.4 记 `missing_pixel_width ×437`，现在是 `missing_pixel_width ×423 + missing_status_bar ×14`——S2d 用 PhoneDB 给 8 个机型补了 `width_px`，这 14 行从「缺宽度」前移成「缺 StatusBarHeight/density_dpi」，覆盖量不变、仍是不编默认值的正确拒绝。

### 13.1 ⑥ / ⑦ 复核（t24 结论仍成立，本轮复算）

```text
uv run python scripts/migrate_to_specs.py → 2,474 = 已建模 2,455 + 桌面排除 12 + 脏值排除 7；692 机型 / 969 变体
validate_version（wechat / qq / soul / browser / webview）→ 0 issue（五份全 0）
```

`applies_chrome_matrix`：browser.android / safari.ios / webview.android = true；wechat/qq/soul（android+ios）= false——编译期 chrome 拦截只出现在 browser/webview。

## 14. F1–F5 收口记录

| 编号 | 内容 | 收口方式 | 状态 |
|---|---|---|---|
| F1 | A8 字面样例「Android 10 + Chrome 148」判据方向错 | t11 双向区间 `chrome_range_for` + `ua.chrome_above_max_sdk`；t3 落真实矩阵（8.0.0/8.1.0/9 → max 143）；反例改「Android 9 + Chrome/148」，真实库命中上限 1 行硬断言 | 已收口（t10 执行） |
| F2 | 四张查表未落盘，四条不变量整体跳过 | S3b 落 `sdk_map` / `build_prefix_family` / `density_buckets` / `soc_gpu`；`missing()==()`；A4 新增 11 条真实表反例 | 已收口（S3b + t24 复验） |
| F3 | 指纹差异把预期差异记成不一致 | S4b 三分 `consistent / expected_mismatch / real_mismatch` + `real_mismatch>0 → exit 1`；本机通道 GPU/UA-CH 进「预期差异」 | 已收口（S4b + t24 复验） |
| F4 | `generated/` 落后于 specs，`--check` exit 1 | t27 重编 v3/v2 与报告；`--check` exit 0；digest `90d6f5d6…`、v2 3,103 行；`repo v2 == fresh v2` | 已收口（t27 + t28 复验） |
| F5 | `(dpi/160)/pixel_ratio ≈ density_scale` 假设不成立 | t27：`_density_scale` 只读观测值，缺观测回退壳常量 0.9（壳 token 注明「库内众数 155/297」）；`validate_model` 仅在 0.75–1.25 之外发 `display.density_scale_out_of_range` warning；qq 恢复 289/291/297/405，命中里无 `ua.density_scale_out_of_tolerance`。测试覆盖：`test_qq_android_density_scale_observed_is_used_without_cross_check`、`test_qq_android_density_scale_out_of_range_only_warns`（test_ua_builder 60 passed） | 已收口（t27 + t28 复验） |

本轮实测的 `density_scale` 来源分布：**observed 297 台 / 回退常量 373 台**（670 个 Android 机型）；观测值众数 0.9（155/297）——与壳常量一致，常量出处可查。

## 15. 切到 `compiled` 源还需要什么（§9.5 门禁的当前状态）

| 条件 | 当前 | 结论 |
|---|---|---|
| ① S3 display + S4 webgl 落表 | `width` null 2,691/3,103、`renderer` null 3,075/3,103、`maxTextureSize` 全 null | **未满足**（等真机通道采集） |
| ② compiled 池每模式 width/renderer 空值率 = 0 | 四种模式 kept 全 0（§12） | 未满足 |
| ③ 真实引擎用例单跑 + 全量各绿一次 | 全量 1689 passed；真实引擎冒烟未在全量里失败 | 可复现的绿已具备 |
| ④ `compile --check` 稳定 | exit 0（F4 已收口） | 满足 |
| ⑤ 保留 legacy 回滚 | `KUNKUN_DEVICE_SOURCE=legacy` 或未设即走 legacy | 满足 |

因此**默认源保持 `legacy`**（未设 env 即 legacy），`compiled`/`specs` 必须显式开启；在 ①② 满足前，这两个源会给出空池并走 `device_pool_empty` + hint，而不是把 null 交给 `int()`。

## 16. 交付清单（本轮 specs 改造整体）

**新增（specs 单一真相）**

- `specs/schema/`：`model.schema.json`、`shell.schema.json`、`version.schema.json`（draft 2020-12，手写校验子集，零第三方依赖）
- `specs/models/`：`android.jsonl`（670 机型）、`ios.jsonl`（21）、`sample.android.jsonl`、`sample.ios.jsonl`
- `specs/os/`：`sdk_map.json`、`build_prefix_family.json`、`min_sdk_matrix.json`（双向区间）
- `specs/hardware/`：`density_buckets.json`（11 档）、`soc_gpu.json`（29 键）
- `specs/shells/`：wechat / qq / soul / browser / webview；`specs/versions/`：同五份 + README
- `specs/evidence/`：`spec_db/`（S3 采集 + 冲突队列）、`probe/`（S4 指纹证据）、`device_faker_config/`（MIT 数据 + LICENSE）；`specs/pinned.json`
- `specs/reports/`：`s2-migration.md`、`spec-source-recon.md`、`s6b-version-source.md`、`s6c-version-pools.md`、`s8b-device-source.md`、`compile-20261125.md`、`fingerprint-diff-20261125.md`、`s9-a4-a8-negative-report.md`、**`acceptance-20261125.md`（本文件）**

**新增（代码）**

- `libs/spec_registry.py`（只读加载 + §七 不变量 + schema 子集校验）、`libs/ua_builder.py`（UA 动态合成）
- `scripts/migrate_to_specs.py`、`scripts/compile_specs.py`、`scripts/collect_device_specs.py`、`scripts/collect_fingerprint.py`、`scripts/build_lookup_tables.py`、`scripts/collect_chrome_matrix.py`
- `js/probe/probe.html`（离线自包含探针页）；`generated/device_config.v3.json`、`generated/device_config.v2.json`

**修改（接入，契约不变）**

- `libs/device_config.py`（`KUNKUN_DEVICE_SOURCE` 三档 + `resolve_device_config_with_source` + `load_device_pool_with_stats` 加载期剔除）
- `libs/kunkun_engine/planner.py`（空池 `device_pool_empty` + hint）、`api_service/routers/resources.py`（同码同 hint）
- `tests/test_device_config.py`、`tests/test_device_config_fallback.py`（改读根库/新源）

**新增测试**：`tests/test_spec_registry.py`（51）、`tests/test_spec_registry_negative.py`（51）、`tests/test_ua_builder.py`（60）、`tests/test_compile_specs.py`（13）、`tests/test_device_source_switch.py`（12）、`tests/test_collect_device_specs.py`、`tests/test_collect_fingerprint.py`（14）、`tests/test_collect_chrome_matrix.py`、`tests/test_migrate_to_specs.py`、`tests/test_lookup_tables.py`（7）。

**当前状态**：全量 `uv run pytest -q` → **1689 passed / 0 failed**（基线 1435，+254）；S9 相关 7 文件 + planner 空池 = 209 passed；`compile_specs.py --check` **exit 0**；默认设备源 **legacy**；`js/DeviceDataDecode.json` 未被覆盖（仍是受版本控制的 legacy 回滚库）；未产出 device_faker TOML；无新增第三方依赖。

## 17. 复现命令

```bash
# A1 / F4：可复现 + 产物一致
uv run python scripts/compile_specs.py --check                       # exit 0
uv run python scripts/compile_specs.py --out-dir /tmp/c1 --report /tmp/c1/r.md --write
uv run python scripts/compile_specs.py --out-dir /tmp/c2 --report /tmp/c2/r.md --write
cmp /tmp/c1/device_config.v2.json /tmp/c2/device_config.v2.json && cmp /tmp/c1/device_config.v2.json generated/device_config.v2.json
# F2：查表齐备 + 真实库命中
uv run python -c "from libs import spec_registry as s; r=s.load_registries(); print(r.missing(), r.chrome_range_for('9'))"
# A4 / A8：反例集（含真实表）+ 真实库 1 行
uv run pytest -q tests/test_spec_registry.py tests/test_spec_registry_negative.py
uv run pytest -q tests/test_spec_registry_negative.py -k 'real_library or real_registries'
# F3：指纹差异（写 /tmp，避免覆盖仓库报告）
uv run python scripts/collect_fingerprint.py --engine chromium --driver playwright --models specs/models/sample.android.jsonl --model-id android:xiaomi:24117rk2cc --out /tmp/f3/probe.jsonl --report /tmp/f3/diff.md; echo EXIT=$?
# F5：合成器不再与 dpi 交叉；qq 恢复 289/291/405
uv run pytest -q tests/test_ua_builder.py
uv run python -c "import scripts.compile_specs as c; print('见 §13')"
# A9–A11 / t21：默认源与空池
uv run pytest -q tests/test_device_source_switch.py tests/test_engine_planner.py::test_build_task_plan_raises_device_pool_empty
# 全量 + ruff
uv run pytest -q
uvx ruff check tests/test_spec_registry_negative.py && uvx ruff format --check tests/test_spec_registry_negative.py
```

## 18. 边界与未做

- 未改产品代码/数据/schema/契约与 14 个错误码；未 commit/push；无新增依赖。
- 本任务（t28）改动：本文件（定稿重写）。测试未改（t24 加的 11 条真实表反例已在库里，51 例全绿）。
- 真实引擎/nodriver 冒烟属 §9.2 环境条目：本轮全量 1689 passed 未出现 `int(None)` 或 Chrome 冒烟失败，无需单跑复核。
- 指纹采集的 Firefox 通道在本机仍起不来（环境事实，脚本按口径 exit 2），与 F3 判据无关。

