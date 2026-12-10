# S2b 机型库迁移修订对账（t12）

> 本报告修订 t2 的 specs/reports/s2-migration.md：t2 的 559 行「不迁移」桶中，
> 除桌面与脏值外全部重新建模，不再丢行。t2 基线账目见文末附录。

- 生成器：scripts/migrate_to_specs.py（默认 --dry-run 零写盘）
- 基线：master d115cc9，源文件 DeviceDataDecode.json（sha256 dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038，schemaVersion 2）
- 固定时间戳：2026-11-25T15:04:39+08:00（保证两次生成逐字节一致）

## 一、对账恒等式

**2,474 = 已建模 2,455 + 桌面排除 12 + 脏值排除 7**

| 账目项 | 行数 | 机型数 | 变体数 | 处理 |
|---|---:|---:|---:|---|
| Android · AOSP Build 行 | 1,742 | 670 | 850 | 写入 android.jsonl；含无 Build 行合并后的变体 |
| Android · 无 Build 可辨识行 | 191 | - | - | 合并进 670 个 Android 机型；对应 build.id=null |
| 纯 OpenHarmony 行 | 27 | 1 | 1 | platform=harmonyos；只登记不合成 |
| iOS · Device/Apple 型号行 | 173 | 20 | 90 | 20 个已知机型 + 1 个 iphone-generic |
| iOS · 无型号缺失版本行 | 58 | 1 | 28 | 只承载已知机型未覆盖的 15 个版本族 |
| iOS · 无型号但版本已有行 | 264 | - | - | 版本已被 20 个已知机型覆盖，不重复建版本 |
| **已建模小计** | **2,455** | **692** | **969** | Android + harmonyos + iOS |
| 桌面排除 | 12 | - | - | Windows / Macintosh / X11，不进移动池 |
| 脏值/不可辨识排除 | 7 | - | - | K / OpenHarmony+Android 混排 / iOS 4.3（? 未观测） |
| **合计** | **2,474** | **692** | **969** | = 已建模 + 桌面排除 + 脏值排除 |

口径（与 t2 的 75/116 桶对齐）：

- **90 = 75 (t2 no_build) + 3 (K) + 12 (桌面)**：t2 的 no_build 只统计「有 Android token、无 Build、且没有 literal HarmonyOS」的行 75；加上 3 个 Android 10; K 与 12 个桌面行，才是 Android 池里全部无 AOSP Build 的行 90。
- **151 = 116 (literal HarmonyOS) + 6 (HMSCore/GMSCore-only) + 2 (OpenHarmony+Android 混排) + 27 (纯 OpenHarmony)**：t2 的 harmonyos 只按字面 HarmonyOS 计 116；另外 6 行只有 HMSCore/GMSCore 标记、2 行同时带 OpenHarmony 与 Android、27 行纯 OpenHarmony 被分散在 no_build / non_android / unparsed，合计 151。
- 两类有 8 行重叠（6 HMS-only + 2 混排），因此 90 + 151 != 2,474；本报告不把两个测量桶相加，只按「已建模 + 桌面 + 脏值」三分类对账。
- **android 形态 124 = 116 literal + 6 HMS-only + 2 混排**；其中 122 行有可辨识型号并已合并进 Android 机型，2 行混排无型号（Phone; OpenHarmony 6.1; Android 10）列入脏值排除。
- 桌面 12 = 9 Windows/Mac + 3 X11 Windows；脏值 7 = 3 K + 2 OpenHarmony+Android 混排 + 2 iOS 4.3（? 未观测）。
- **纯 OpenHarmony 27 行**：Phone; OpenHarmony 6.1 + ArkWeb，platform=harmonyos、model=null、family=openharmony-generic；只登记不合成（9 个壳均无 ArkWeb 适配）。

## 二、每类计数与样例

| 类别 | 行数 | 样例（3 条） |
|---|---:|---|
| Android AOSP Build | 1,742 | wechat: Linux; Android 16; PLS120 Build/BP2A.250605.015; wv；wechat: Linux; Android 15; PKD130 Build/AP3A.240617.008; wv；wechat: Linux; Android 16; V2505A Build/BP2A.250605.031.A3_V000L1; wv |
| Android 无 Build 普通 | 69 | browser: Linux; Android 10; KOZ-AL00；browser: Linux; Android 16; V2507A；browser: Linux; Android 14; V2271A |
| Android 形态 HarmonyOS | 124 | browser: Linux; Android 13; HarmonyOS; V2148A; HMSCore 6.15.4.341; GMSCore 0.3.9.250932；browser: Linux; Android 12; HarmonyOS; 22011211C; HMSCore 6.13.0.339; GMSCore 20.15.16；browser: Linux; Android 13; HarmonyOS; 23049RAD8C; HMSCore 6.15.4.341; GMSCore 20.15.16 |
| 其中 HMSCore/GMSCore-only | 6 | browser: Linux; Android 10; TDT-MA01; HMSCore 6.15.6.312；browser: Linux; Android 15; ALI-AN00; GMSCore 25.19.33 (260400-762115751；browser: Linux; Android 16; PGT-AN00; GMSCore 25.38.30 (260400-807569344 |
| 纯 OpenHarmony | 27 | wechat: Phone; OpenHarmony 6.1；wechat: Phone; OpenHarmony 6.1；wechat: Phone; OpenHarmony 6.1 |
| iOS 型号行 | 173 | QQ: Device/Apple(iPhone 11 Pro Max)；QQ: Device/Apple(iPhone X)；QQ: Device/Apple(iPhone 13) |
| iOS 无型号缺失版本 | 58 | version=13.6.1；version=14.0.1；version=14.4 |
| iOS 无型号版本已有 | 264 | wechat: version=18.7；wechat: version=26.2；wechat: version=18.4 |
| 桌面排除 | 12 | wechat: Windows NT 10.0; Win64; x64；browser: Windows NT 10.0; Win64; x64；browser: Macintosh; Intel Mac OS X 10_15_7 |
| 脏值/不可辨识 | 7 | browser: Linux; Android 10; K；browser: Linux; Android 10; K；browser: Linux; Android 10; K；browser: Phone; OpenHarmony 6.1; Android 10；browser: Phone; OpenHarmony 6.0; Android 10；browser: version='4.3'；browser: version='4.3' |

## 三、多版本与权重

- Android：670 个机型 / 850 个变体，其中多版本 150 个；191 行无 Build 合并为 build.id=null 的变体。
- harmonyos：1 个机型 / 1 个变体（6.1 原值；6.0 混排行无型号，列入脏值），只登记不合成。
- iOS：21 条记录（20 已知 + 1 generic）/ 118 个变体；generic 承载 28 个精确版本（58 行，对应 15 个版本族）。
- 权重检查：692 条记录的变体权重和全部 = 1（容差 1e-9，违规 0 条）。

| 机型 | 变体（版本: 权重 / Build） |
|---|---|
| 24117RK2CC | 15: 0.2400 / AQ3A.240829.003; 16: 0.7200 / BP2A.250605.031.A3; 17: 0.0400 / CP2A.260605.016 |
| PLS120 | 15: 0.5000 / AP3A.240617.008; 16: 0.5000 / BP2A.250605.015 |
| iPhone 11 Pro Max (A2220) | 16.3: 0.2500 / None; 17.4: 0.2500 / None; 18.7: 0.2500 / None; 26.3: 0.2500 / None |
| iPhone X (A1865) | 15.5: 0.0139 / None; 17.2: 0.0139 / None; 17.5: 0.0278 / None; 17.6: 0.0139 / None; 18.1: 0.0139 / None; 18.2: 0.0417 / None; 18.3: 0.0139 / None; 18.4: 0.0556 / None; 18.5: 0.0417 / None; 18.6: 0.0556 / None; 18.7: 0.0556 / None; 26.0: 0.0417 / None; 26.1: 0.0417 / None; 26.2: 0.0833 / None; 26.3: 0.1389 / None; 26.4: 0.2778 / None; 26.5: 0.0694 / None |
| openharmony-generic (model=null) | 6.1: 1.0000 / None |
| iphone-generic (generic) | 13.6.1: 0.0172 / None; 14.0.1: 0.0172 / None; 14.4: 0.0345 / None; 14.4.2: 0.0172 / None; 14.6: 0.0345 / None; 14.8: 0.0172 / None; 15.0: 0.0172 / None; 15.0.2: 0.0172 / None; 15.3: 0.0172 / None; 15.3.1: 0.0172 / None; 15.4: 0.0172 / None; 15.4.1: 0.1034 / None; 15.7: 0.0517 / None; 16.0: 0.0690 / None; 16.0.1: 0.0172 / None; 16.0.2: 0.0345 / None; 16.0.3: 0.0172 / None; 16.2: 0.0690 / None; 17.0.2: 0.0172 / None; 17.0.3: 0.0517 / None; 17.1: 0.0517 / None; 17.1.1: 0.0345 / None; 17.1.2: 0.0345 / None; 17.7: 0.0862 / None; 17.7.1: 0.0172 / None; 17.7.2: 0.0345 / None; 18.0: 0.0690 / None; 18.0.1: 0.0172 / None |

## 四、UA 观测回填（屏幕宽 / vendor）

- QQ UA 含 Pixel/ 的 Android 机型：297 个；其中多值冲突 28 个（取众数，全部观测写 notes）。
- 回填字段：display.physical.width_px = Pixel/n；display.vendor_overrides.status_bar_px = StatusBarHeight；display.vendor_overrides.density_scale = GlobalDensityScale；display.vendor_overrides.font_scale = CurrentFontScale（三个键名固定，原值数字，不做归一或四舍五入）。
- 只存观测值，不反推 dpi：density_dpi 仍 null，css 仍 null；Pixel 冲突不静默改数据。
- iOS 的 20 个已知机型保留公开固定 display（iPhone X / 7Plus 的 Pixel 乱值不作为证据）；iPhone 7Plus/8Plus 面板 1080 与渲染 1242 的差异已在机型 notes。
- 证据等级：t16 已把 observed 落地；297 个 UA 观测 Android 机型 evidence.level=observed，sources 增加 ua_observation（ref=源库 sha256 前 12 位、sha256=源库），fields 列 display.physical.width_px 与 vendor_overrides 三键；其余 imported/derived。iOS 21 条仍为 imported。

## 四之二、S3 证据回填（S2d）

- 证据文件：specs/evidence/spec_db/20261125.jsonl；只取 source=phonedb、status=ok 的字段；device_faker_config 只用于身份，不填规格。
- 有新增字段的 Android 机型：10 个；逐字段独立回填，证据缺值/多值冲突留 null。冲突 0 条。
- 新增字段计数：display.css.pixel_ratio=20, display.css.width=10, display.physical.density_dpi=20, display.physical.height_px=10, display.physical.width_px=8, os.variants[].sdk_int=665, soc.chipset=9, soc.gpu=6, webgl.renderer=6。
- 回填后非 null：width_px 305/670（297 observed + 8 条 PhoneDB）、height_px 10、density_dpi 20、css.pixel_ratio 20、soc.chipset 9、soc.gpu 6、webgl.renderer 6、sdk_int 842/850 variants。其余仍为 null：PhoneDB 无该字段/PPI-only/未采样；css 只在 dpi 与 physical 同时可用时写，height 不足时不写。
- density_dpi/css：20 个机型由 UA 观测的 StatusBarHeight 与 24dp 壳表推导（derived，非 PPI），且必须恰好命中 density_buckets；其余 670-20=650 个仍为 null（无 dpi 证据，PPI 不反推）。
- css 只由 physical + dpi/160 推导：width/height 用 floor；width/height 与 pixel_ratio 的乘积超出 1px 容差时不写该维度。
- sdk_int：按 specs/os/sdk_map.json 补 842 个 variant；sdk_map 未登记版本（6.0.1/6.1 等）仍为 null。
- 证据等级：PhoneDB 物理/SoC 字段 imported；physical+dpi 推导 css derived；UA 观测的 observed 等级不变。当前 Android levels=derived=196, imported=178, observed=297。

### 四条不变量在生产数据上的命中数

| 不变量 | 命中数 | 说明 |
|---|---:|---|
| DPR 密度桶 | 20 | pixel_ratio ∈ density_buckets 且 dpi/160 在 ±0.03 |
| SoC↔GPU | 6 | soc.chipset 在 soc_gpu 表且 webgl.renderer ∈ 白名单 |
| SDK 登记 | 842 | os.variants[].sdk_int 非 null 的 variant 数 |
| Build 前缀族 | 806 | build.id 命中 build_prefix_family 的 variant 数（维持量级） |


## 五、校验

- 记录数：692（android.jsonl 671，ios.jsonl 21）。
- validate_against_schema(model.schema.json)：0 个 error。
- validate_model()：0 个 error；warning 0 个。
- 权重和：0 条违规（容差 1e-9）。

## 六、复现

    uv run python scripts/migrate_to_specs.py            # dry-run：零写盘 + 对账表
    uv run python scripts/migrate_to_specs.py --write    # 写 specs/models/*.jsonl
    uv run python scripts/migrate_to_specs.py --check    # 与仓库产物逐字节比对
    uv run pytest -q tests/test_migrate_to_specs.py

## 附：t2 基线账目（2026-11-25，已被 S2b 修订）

| t2 桶 | 行数 | S2b 处理 |
|---|---:|---|
| Android AOSP Build | 1,742 | 保留并合并无 Build 变体 |
| Android literal HarmonyOS | 116 | 并入 Android 机型 + tags=harmonyos |
| Android no_build | 75 | 可辨识型号合并；build.id=null |
| Android non_android | 39 | 27 纯 OpenHarmony 建模；12 桌面排除 |
| Android unparsed | 5 | 3 K + 2 混排，列入脏值排除 |
| **Android 小计** | **1,977** | |
| iOS 型号行 | 173 | 保留 20 机型 |
| iOS 无型号行 | 324 | 58 建 generic；264 版本已有；2 脏值排除 |
| **iOS 小计** | **497** | |

- t2 原始口径：Android 1977 = 1742 + 116 + 75 + 39 + 5；iOS 497 = 173 + 324。
- S2b 不删除 t2 产物；t2 的 664 条机型记录全部保留，新增 26 个 Android 无 Build 机型 + 1 个 harmonyos generic + 1 个 iOS generic。
