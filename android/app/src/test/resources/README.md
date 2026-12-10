# 测试资源 · UA 对拍夹具（ua-golden.json）

Python `libs/ua_builder.build_ua()` 与 Kotlin `UaComposer`（t11）对拍的**唯一真值**。
夹具由脚本生成，**禁止手改**——手改过的夹具 `--check` 会直接打回。

| 角色 | 位置 | 说明 |
|---|---|---|
| 生成 | `tools/gen_ua_golden.py` | 固定 seed=20261130，从 `specs/` + 随包快照生成 200 条 |
| 消费 | `UaGoldenTest`（t11） | 读本目录的 `ua-golden.json`，逐条重建并与 `ua` 逐字节比对 |
| 校验 | `tools/gen_ua_golden.py --check` | 重算并与磁盘比对；exit 0 = 一致，1 = 过期 |

## 命令

```bash
python3 tools/gen_ua_golden.py            # 生成 / 覆盖（仓库根执行）
python3 tools/gen_ua_golden.py --check    # 只校验：exit 0 一致、1 过期或缺文件
python3 tools/gen_ua_golden.py --count 20 --out /tmp/ua-golden.json   # 小样本自检
```

- `--out` / `--manifest` / `--specs-root` 的相对路径按**仓库根**解析（不是 cwd）。
- 生成时自带「同一输入连算两遍必须逐字节相同」的自检，不通过直接 exit 1。
- 当前文件：200 条 · data_version `seed-2026.11.30.1` · sha256 `76515c13b5fd9c02b6357d6a60d28879d211f98291e5d83b789b56793242e8b2`。

## 文件结构

顶层是对象（不是裸数组），字段如下：

| 字段 | 类型 | 含义 |
|---|---|---|
| `schema_version` | int | 夹具结构版本，当前 1；结构变了必须 +1 |
| `generator` | string | 生成脚本路径 |
| `seed` | int | 固定随机种子，默认 20261130 |
| `count` | int | 向量条数，必须等于 `vectors` 长度 |
| `data_version` | string | 生成时随包快照的 `data_version`（与每条向量一致） |
| `snapshot.manifest` | string | 快照 manifest 的仓库相对路径 |
| `snapshot.sha256` | string | 该 manifest 的 sha256（数据换了一眼可见） |
| `net_types` | string[] | 参与轮转的网络输入别名 |
| `shell_quotas` | object | 每个壳的条数配额 |
| `coverage` | object | 每个壳的实测覆盖（条数 / 机型 / 变体 / 版本 / 网络） |
| `sources` | object | 输入文件 → sha256（11 个：models + 5 shells + 5 versions） |
| `vectors` | array | 200 条向量，见下表 |

每条向量：

| 字段 | 类型 | 含义 |
|---|---|---|
| `index` | int | 排序后的序号（0..199），仅用于报错定位 |
| `model_id` | string | 机型 id，如 `android:xiaomi:2106118c`；**必在随包快照里** |
| `variant_index` | int | `model.os.variants[variant_index]` 的下标 |
| `shell_id` | string | 壳 id，如 `wechat.android`（`specs/shells` 里唯一） |
| `version_key` | string | 版本池条目的 `ver`（池内唯一），如 `8.0.70.3060` |
| `net_type` | string | 网络类型**输入别名**：`wifi` / `4g` / `5g` / `3g` / `2g` |
| `session` | object | 会话层注入值，见下节；**必须原样喂给合成器** |
| `ua` | string | 期望 UA（单行，无换行，无前后空白） |
| `data_version` | string | 生成时快照的 `data_version` |

## session：随机段与壳变体的注入点

对拍的是「文法与字段来源」，不是加权抽样和随机数发生器。所以每条向量把这两类
不确定输入都钉死：

| session 键 | 出现条件 | 语义 |
|---|---|---|
| `variant_id` | 壳有 `variants`（5 个 Android 壳都有） | 已选中的壳 variant id；给了就不再走加权抽样 |
| `rev` | 壳模板用了 `derived.rev`（微信 Android） | 40 位小写 hex，替换 `REV/` 段 |
| `mmwebid` | 壳模板用了 `derived.mmwebid`（微信 Android） | 4~12 位数字，替换 `MMWEBID/` 段 |
| `soul_token` | 壳模板用了 `derived.soul_token`（灵魂 Android） | 形如 `<base64url>__<32 hex>` |
| `soul_time` | 壳模板用了 `derived.soul_time`（灵魂 Android） | 8 位 `MMDDhhmm` |

生成侧的做法：先用真实 `build_ua()`（带权重抽样）跑一遍确定 `variant_id` 并验证这组
输入确实可渲染；再用固定值填充 `session` 重渲染，并断言「换两个不同随机源渲染结果
逐字节相同」。因此 **Kotlin 端只要 `session` 齐全，`RandomSource` 就不应被调用**；
若被调用，说明移植多出了随机派生，属于 bug。

## net_type 映射

`net_type` 是**输入别名**，Kotlin 侧要自己做同样的归一（与 `NET_TYPE_ALIASES` 一致）：

| 输入 | UA 内 token |
|---|---|
| `wifi` / `wlan` | `WIFI` |
| `4g` / `lte` | `4G` |
| `5g` / `3g` / `2g` | `5G` / `3G` / `2G` |

夹具只用 `wifi/4g/5g/3g/2g` 五个小写别名；`wlan/lte` 由单测自行覆盖（不进夹具）。

## 覆盖（seed=20261130，200 条）

| 壳 | 条数 | 机型 | (机型, 变体) | 版本池命中 | 网络 |
|---|---:|---:|---:|---:|---:|
| `browser.android` | 41 | 24 | 40 | 12 / 14 | 5 |
| `webview.android` | 41 | 24 | 40 | 17 / 30 | 5 |
| `wechat.android` | 41 | 24 | 40 | 4 / 4 | 5 |
| `soul.android` | 41 | 24 | 40 | 24 / 38 | 5 |
| `qq.android` | 36 | 11 | 22 | 18 / 34 | 5 |

- **41 = 随包快照的 (机型, 系统变体) 组合总数**（24 机型 / 41 变体，其中 1 个变体缺
  `Build`，被 `build_ua()` 拒绝，故实际 40），四个壳第一轮就能把组合铺满。
- QQ 只有 22 个可用组合 / 11 个机型：`Pixel/` 依赖 `display.physical.width_px`，
  快照里 13 个机型该字段为 null，按「缺数据就拒绝」跳过，不兜底。
- 版本列的分母是该 app 的 Android 版本池规模；命中数少是因为只取 `[min_os, max_os]`
  落在此系统版本区间内的条目（不编造没观测过的版本×系统组合）。
- 生成脚本内置覆盖下限（`MIN_COVERAGE`），低于下限直接报错，防止静默退化。

## 为什么只有 Android 壳、只有 24 个机型

- **不做 iOS**：计划书 §1 明确 Android 端不做 iOS 版本，UA 也只有 Android 壳参与合成。
  `specs/shells` 里的 `safari.ios` / `wechat.ios` / `qq.ios` / `soul.ios` 属于桌面端，
  不在本夹具范围。
- **机型取随包快照的那 24 条**：Kotlin 单测从 `SpecSnapshot`（首装就是
  `assets/spec-seed`）解析 `model_id`；用全量 671 条会有大量向量在种子快照里找不到。
  快照升级（换机型集 / 换 `data_version`）后重跑生成脚本即可，夹具与版本号一起更新。

## 数据一致性规则（脚本会强制）

1. 快照 manifest 的 `data_version` 必须存在、非空 → 写进 `data_version`。
2. 快照里的机型文件：sha256 与 manifest 一致、条数与 `counts.models_android` 一致。
3. 快照机型记录必须与 `specs/models/android.jsonl` 的同 id 记录**逐字段一致**。
4. 快照里的 `shells/*.json`、`versions/*.json` 必须与 `specs/` 同路径文件**逐字节一致**。
5. Android 壳集合必须与 `SHELL_WEIGHTS` 一一对应（新增/删除壳都会报错，逼你重审夹具）。
6. 版本池 `ver` 唯一（`version_key` 靠它定位）。

任何一条不满足都会直接报错并给出下一步（多数情况是：先重建种子包
`python3 tools/build_spec_pack.py --skip-remote --seed-out android/app/src/main/assets/spec-seed`）。

## 可复现性证据

```bash
# 同输入两次运行 → 逐字节相同（含生成器内置自检）
python3 tools/gen_ua_golden.py --quiet
sha256sum android/app/src/test/resources/ua-golden.json
# 76515c13b5fd9c02b6357d6a60d28879d211f98291e5d83b789b56793242e8b2

# 换解释器（3.12）同样逐字节相同
.venv/bin/python tools/gen_ua_golden.py --quiet
sha256sum android/app/src/test/resources/ua-golden.json   # 同上

python3 tools/gen_ua_golden.py --check   # exit 0
```

保证来自：固定 seed、固定遍历顺序、最终按 (壳, 机型, 变体, 版本, 网络) 排序、固定键序、
无时间戳、无绝对路径、无浮点字段、`ensure_ascii=False` 的 UTF-8 输出。

## Kotlin 端消费契约（t11）

1. 用 `shell_id` 在快照 `shells/*.json` 取单壳；用 `model_id` 在快照 models 取机型。
2. 用 `version_key == pool[].ver`（`app` = 壳的 `app`）取版本池条目；`variant_index` 取
   `model.os.variants[variant_index]`。
3. `session` 五个键原样注入合成器；`net_type` 按上表归一。
4. 断言渲染结果与 `ua` **逐字节相等**；不等时打印 `index` / `shell_id` / `model_id` 定位。
5. 断言每条 `data_version` 等于加载的快照 manifest `data_version`；不等说明夹具与随包
   数据脱节，必须先重跑生成脚本。

## 常见坑

- **手改 `ua-golden.json`**：`--check` 打回；Kotlin 全绿只说明两端一起错了。
- **改了 `specs/shells` 或 `specs/versions` 没重建种子包**：生成脚本报「随包快照与 specs
  不一致」，因为 Kotlin 读的是快照，不是 `specs/`。
- **改了 `--seed`**：200 条会整体重排，diff 极大；除了刻意重排，别改。
- **快照换版本（`data_version` 变了）**：夹具必须一起更新，否则 t11 的版本断言会失败。
- **以为对拍覆盖了加权抽样**：没有。`variant_id` 已经钉死；抽样算法由 `ua_builder` 的
  单测（`tests/test_ua_builder.py`）负责，不是本夹具的职责。
