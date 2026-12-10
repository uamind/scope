# S6b 版本池数据源报告（t14）

## 源文件

| 角色 | 路径 | sha256 | 行数 |
|---|---|---|---|
| 主源（机型库 + 版本池） | DeviceDataDecode.json | dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038 | 2,474 |
| 回退源（仅根库缺失时） | js/DeviceDataDecode.json | 64501cd27e538a3be0edb7ed3950c6425122a82d6db1836f189a6f14b034ea8b | 2,474 |

## 差异行数（同一 mode/platform 上按行比较 userAgent）

| 位置 | 行数 | 不同行 |
|---|---:|---:|
| wechat android | 191 | 183 |
| wechat iphone | 56 | 56 |
| qq android | 515 | 1 |
| qq iphone | 177 | 2 |
| browser android / iphone | 871 / 57 | 0 / 0 |
| soul android / iphone | 400 / 207 | 0 / 0 |
| **合计** | **2,474** | **242** |

version 字段（Android/iOS 系统版本）逐行相同；差异是 UA 内的壳版本分布、hex 与
REV，不是系统版本。

## 8.0.75.3120 排除

- 保留排除决定。
- 理由：根库中 8.0.75.3120 与 8.0.74.3120 的 hex 同为 0x28004A36，版本↔hex
  多对一，无法唯一映射；不是「没有 hex 样本」。
- 同 hex 多版本：0x28004A36 → 8.0.74.3120（150 行）/ 8.0.75.3120（2 行）。
- 同版本多 hex：0 组。
- wechat android ratio 分母 = 189（191 - 2）；iphone = 56。

## 新 hex 语义（t15）

hex 仅微信专属；QQ/Soul 的 hex=null 是不适用、零告警；wechat 缺 hex 仍是
version.hex_missing warning。三份规范 validate_version 各 0 issue。

## 占比

从根库统计 ratio；1,000 条取样逐版本条数与 quantize_ratio 逐项相等，ratio 合计
= 1（容差 1e-6）。

## t16 后处理（done）

- 2026-11-25 t16 已把 observed 加入 evidence.level 枚举/校验器；t17 完成重标。
- observed 条数 = **297**；display.physical.width_px 非空条数 = **297**；其中仍非 observed = **0**。
- 只改证据标注：重标前后除 evidence/sources 外所有字段 0 差异；width_px 与
  vendor_overrides.status_bar_px/density_scale/font_scale 原值未动。
- height_px / density_dpi / css.* / soc.gpu 继续为 null。
- sources 增加 ua_observation：ref=dee311c74495（源库 sha256 前 12 位），
  sha256=dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038。
- iOS 21 条（20 公开规格 + 1 generic）仍为 imported。

