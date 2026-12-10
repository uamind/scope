# 壳版本规范（specs/versions）

计划书 §五：版本是整组 token，切版本必须整组切；ratio 由
libs.device_manager.quantize_ratio（最大余数法）精确落地；没有 hex 样本/hex 冲突的
微信版本不进 pool。

## 源文件（机型库与版本池同源）

| 项 | 值 |
|---|---|
| 主源 | 仓库根 DeviceDataDecode.json |
| sha256 | dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038 |
| schemaVersion | 2 |
| 行数 | 2,474 |
| 回退源 | js/DeviceDataDecode.json，sha256 64501cd27e538a3be0edb7ed3950c6425122a82d6db1836f189a6f14b034ea8b；只有根库缺失时才回退，并在报告注明 |

机型库（specs/models）与版本池（specs/versions）现在都从根库统计；js/ 只是打包
副本，不再作为版本占比口径。

### 两份源文件的差异（实测）

| 位置 | 行数 | userAgent 不同行 | 说明 |
|---|---:|---:|---|
| wechat android | 191 | 183 | 根库版本分布 150/19/10/10(+8.0.75 2)；js 烘焙为 76/95/10/10 |
| wechat iphone | 56 | 56 | 根库 50/2/2/2；js 烘焙为 22/28/3/3；8.0.74 hex 根库 0x18004a2d / js 0x18004a2b |
| qq android | 515 | 1 | 版本分布一致；仅 REV/随机位差异 |
| qq iphone | 177 | 2 | 版本分布一致 |
| browser android/iphone | 871 / 57 | 0 / 0 | 完全一致 |
| soul android/iphone | 400 / 207 | 0 / 0 | 完全一致 |
| **合计** | **2,474** | **242** | 差异集中在 wechat（239 行）+ QQ（3 行） |

version 字段（系统版本）逐行相同；差异是 UA 内的壳版本分布/hex/REV，不是
Android/iOS 系统版本。

## 文件

| 文件 | 平台池 | 条目 |
|---|---|---|
| wechat.json | android / iphone | ver + hex + xweb + mmwebsdk 同组四元组 |
| qq.json | android / iphone | ver + build（QQ android 的 V1_AND_SQ 链接段） |
| soul.json | android / iphone | ver（SoulApp / SoulBegin-iOS token） |

ratio = 该版本入池行数 / 该平台入池行数；min_os / max_os 取该版本真实样本的观测
区间（只登记观测到的版本，不推断）。

## 微信四元组与 hex 冲突

- 每条 pool entry 的 ver / hex / xweb / mmwebsdk 来自同一条真实样本；同一版本有多个
  xweb/mmwebsdk 组合时取众数组合，其余组合不登记。
- **8.0.75.3120 不进 pool**：根库中它与 8.0.74.3120 的 hex 同为 0x28004A36，
  版本↔hex 多对一，无法唯一映射。不是「没有 hex」，而是「hex 冲突」。
- 全部冲突（根库微信 android/iphone）：
  - 同 hex 多版本：0x28004A36 → 8.0.74.3120（150 行）/ 8.0.75.3120（2 行）；
  - 同版本多 hex：0 组。
- 因此 wechat android 的 ratio 分母是 **189 = 191 - 2**（8.0.75.3120 的行不计），
  iphone 分母是 56。8.0.75.3120 的排除决定保留。
- 坏签名 8.0.70(0x18004639) 与已移除的 8.0.73(0x18004929/0x1800492a) 继续由
  tests/test_device_config.py 冻结拦截，不在 pool。

## QQ / Soul 的 hex（t15 新语义）

hex 是微信 MicroMessenger 的版本签名；QQ / Soul UA 没有这个字段，因此
pool[].hex = null 是**不适用，不是缺失样本**。

t15 已把 validate_version() 的 hex 检查收窄到 app == "wechat"：QQ / Soul 的
hex=null/缺省/重复**零告警**；实测 wechat/qq/soul 三份规范各 0 issue。
微信缺 hex 仍然是 version.hex_missing warning（该版本不参与合成）。

## 占比落地

- 不另写量化算法；测试直接调用 quantize_ratio / apply_version_ratio。
- tests/test_device_config.py::test_version_specs_1000_samples_match_quantize_ratio
  对三个 app × 两个平台各 1,000 条取样，逐版本条数与 quantize_ratio 结果逐项相等，
  且每个平台 ratio 合计 = 1（容差 1e-6）。
- 占比落地闸从 specs/versions 读 ratio，再与根库版本条数比对；微信 android
  先扣除 8.0.75.3120 的 2 行（hex 冲突排除）。

## QQ 行数口径

QQ android 515 行中 468 行带 V1_AND_SQ_{ver}_{build}_YYB_D；47 行没有该链接段，
不猜、不补默认值，ratio 以 468 行为分母。QQ iphone 177 行中 172 行带
V1_IPH_SQ，ratio 以 172 行为分母。pool[].notes 记录真实 QQ/{full} 版本串。

## QQ 版本 token（t18）

- 每条 QQ android pool entry 补：appid（AppId/{n}）、build（=V1_AND_SQ 的 sq_build）、
  tbs（TBS/{n}）、mqq（MQQBrowser/{ver}）；qq iphone 补 appid、build。
- 全部来自同版本根库 UA 观测；同版本多值取众数，完整观测写 pool[].notes；
  不用壳常量兜底（避免跨版本混搭 AppId）。
- android 34/34 条有 appid/build；其中 29 条有 tbs/mqq（其余版本 UA 无该字段，留 null）。
  iphone 24/24 有 appid/build。冲突清单见 specs/reports/s6c-version-pools.md。

## browser / webview 池（t18）

- browser.json：android 系统浏览器池，只登记根库 browser/android 中非 wv、品牌段为
  HuaweiBrowser / XiaoMi/MiuiBrowser / VivoBrowser 的 286 行；14 个 Chrome 主版本。
  pool entry：ver=Chrome 主版本、chrome_version=该主版本全版本众数、brands=品牌段
  原值列表（name/version/weight）。UCBrowser 99、HeyTapBrowser 42、无品牌 114、
  Samsung/EdgA 2 不登记；wv 316 行另见 webview。
- webview.json：android WebView 池，只登记带 ; wv) 的 316 行；30 个 Chrome 主版本。
- 两份池都有 ratio（和=1）、sources（根库 sha256 dee311c7…）、notes；1,000 条取样
  与 quantize_ratio 逐项相等。version.schema 的 app 枚举当前仍是 wechat/qq/soul；
  browser/webview 是 compiler-facing 池，不改变 schema/validator（t7/spec-core 消费）。

