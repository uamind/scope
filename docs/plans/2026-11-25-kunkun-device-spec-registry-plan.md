# KunKun 机型规范库（Device Spec Registry）计划书

> 待评审 · 2026-11-25 · 基线 `d115cc9`（App 2.9.0 / Python 包 0.6.0）。本册只出方案与规范定义，不含实现。

**关联需求（用户原话）**：「通过统一的规范 机型规范化表 然后是各个规则 并动态构建UA 还有微信版本规范和管理 … 要统一规范 而不是 直接锁定UA … 和真机一样 可以动态构建 但是存储这些规范信息的和数据一定要统一管理 … 还有某些特定浏览器的信息采集器 并且可以生产出需要的配置信息。」

**一句话方案**：把「一条设备记录 = 一整个 UA 字符串 + 一组抄来的硬件字段」拆成 **身份（机型规范表）× 壳（UA 文法）× 会话参数（版本/网络/REV）** 三层，每次取样按规则**现场合成** UA 与指纹字段；所有规范集中在 `specs/` 单一真相目录，带 schema 校验、来源摘要与证据等级；配两个采集器（机型规格采集器、浏览器指纹采集器）把「规格 → 指纹」这条链用实测补齐。

---

## 一、为什么现在必须改

### 1.1 三个已经量到的硬伤

| 现象 | 数据 | 根因位置 |
|---|---|---|
| 2,474 条记录的屏幕/GPU 只有 **9 种组合**，最大一组占 **1,567（63.3%）** | 全库统计 | [`_size_profile`](../../tools/import_realdata_device_config.py#L123-L128) 按平台返回固定 393×873 / 390×844 / 1366×768 / 820×1180；[`_gpu_profile`](../../tools/import_realdata_device_config.py#L131-L136) 返回 3 个 GPU 模板 |
| 同款兜底在**运行时**又写了一遍 | 灵魂/QQ 模式缺字段时填入 393×873 + Adreno 740 | [`normalize_device_record`](../../libs/device_config.py#L78-L172) 的 `setdefault` |
| UA 与硬件字段**互不校验** | 同一份记录里 `24117RK2CC`（1220×2712 机型）配 1080 宽屏幕 | 没有生成器，也没有不变量检查 |

### 1.2 UA 里本来就带着硬件事实，现在的数据是矛盾的

抽查 QQ 安卓 UA，尾部带着这两个参数：

```
... QQ/9.2.27.31300 NetType/WIFI WebP/0.3.0 AppId/537323309 Pixel/1080 StatusBarHeight/107
... CurrentFontScale/1.0625 GlobalDensityScale/0.90000004 ...
```

- `Pixel/1080` = **物理像素宽**（对照 iPhone 样例 `Pixel/1242`，正是 iPhone 11 Pro Max 的物理宽）；
- `StatusBarHeight/107`、`GlobalDensityScale`、`CurrentFontScale` 都由**密度**推导。

也就是说：**没有屏幕规格，QQ 的 UA 根本没法正确生成**——现在的做法是整串抄下来，抄来的 `Pixel/` 又和记录里的 `width×pixelRatio` 对不上。这不是"不够逼真"，是**同一条记录内部自相矛盾**。

### 1.3 版本管理已经做了一半，但被绑在字符串替换上

[`libs/device_manager.py`](../../libs/device_manager.py) 已有可复用的核心：`extract_mode_version`、`apply_version_ratio`（最大余数法，[`quantize_ratio`](../../libs/device_manager.py#L150-L174)）、`_generate_unique_rev`、`_ensure_unique_user_agents`。

但运行时改版本是**字符串替换**：

```python
current = ua.split("MicroMessenger/", 1)[1].split()[0]   # device_config.py:352
result["userAgent"] = ua.replace(current, target, 1)      # :358
```

只能替换"整段版本令牌存在且大版本字面匹配"的情况（[:357](../../libs/device_config.py#L340-L359)），**改不动** `Chrome/`、`XWEB/`、`MMWEBSDK/`、`Pixel/`、`0x28004A36` 这类与实际版本绑定的联动字段。

---

## 二、目标与非目标

| 编号 | 目标 | 可验证口径 |
|---|---|---|
| G1 | 规范集中、单一真相 | 全仓只有 `specs/` 存设备规范；`js/DeviceDataDecode.json` 降级为**编译产物**，可一键重建且与库内容逐字节可复现 |
| G2 | UA 动态合成 | 给定 `(机型, 壳, 版本, 网络, 种子)` 能**确定性**生成 UA；同一输入两次结果相同；不再存整串 UA |
| G3 | 版本规范化管理 | 微信/QQ/灵魂三套版本池、占比、REV 规则集中声明；`quantize_ratio` 保证占比精确落地；大版本 ↔ 联动字段（`XWEB`/`MMWEBSDK`/hex 码）成组切换 |
| G4 | 规格驱动指纹 | 屏幕/DPR/GPU 由机型规格**推导**，不再抄模板；跨字段不变量全绿 |
| G5 | 可采集、可追溯 | 每条规范字段带来源（`source/ref/sha256/fetched_at`）与证据等级；能重跑采集器复现 |
| G6 | 向后兼容 | 现有 schemaVersion 2 设备库仍能被任务/API/GUI 读取；新增 schemaVersion 3 与 v2 导出器 |
| G7 | 一机型多系统版本 | 一个机型可挂 N 个 `os.variants`，各自带 Build 与占比；v2 导出时按变体展开为 N 行，行数与顺序可复现 |

**非目标**：不改任务/结果/API 契约与 14 字段最小集；不改内核选择（默认仍 Firefox）；不引入数据库（继续 JSON/JSONL + git 版本化）；不追求"伪造真机超出浏览器可观测范围的部分"（传感器、电池等不在本册）。

---

## 三、规范设计：三层分离

```
身份层 (specs/models)     机型是什么：厂商/品牌/型号/代号/Build/OS/屏幕/SoC/GPU
        ×
壳层   (specs/shells)     UA 怎么拼：微信/QQ/灵魂/系统浏览器/WebView 的文法与常量
        ×
会话层 (specs/versions)   这次用哪个版本、哪个网络、哪个 REV、哪个种子
        ↓
   compiler  →  generated/device_config.v3.json  →  v2 兼容视图（现有 4 模式池）
```

### 3.1 目录与单一真相

```
specs/
├── schema/
│   ├── model.schema.json          # 机型规范记录（draft 2020-12）
│   ├── shell.schema.json          # 壳文法
│   └── version.schema.json        # 版本池 + 占比 + 联动
├── models/
│   ├── android.jsonl              # 一行一机型
│   └── ios.jsonl
├── shells/
│   ├── wechat.json  qq.json  soul.json  browser.json  webview.json
├── versions/
│   ├── wechat.json  qq.json  soul.json
├── hardware/
│   ├── soc_gpu.json               # SoC → GPU 渲染器白名单 + WebGL 参数模板
│   └── density_buckets.json       # 120/160/213/240/320/480/560/640 → DPR
├── evidence/
│   └── <source>/<YYYYMMDD>.jsonl  # 采集原始证据（URL/时间/sha256），只增不改
└── pinned.json                    # 外部来源 pin（如 device_faker_config 的 commit + blob sha）
```

> **版本库放行**：仓库 `.gitignore` 原有的 `*.jsonl` 规则会把机型库一起忽略（实测 `specs/models/*.jsonl` 已被 ignore），已加 `!specs/models/*.jsonl` 放行；采集证据 `specs/evidence/**` 与运行期 jsonl 继续忽略。

### 3.2 机型规范记录（示例，字段全列）

```json
{
  "id": "android:xiaomi:24117rk2cc",
  "platform": "android",
  "identity": {
    "manufacturer": "Xiaomi",
    "brand": "Redmi",
    "model": "24117RK2CC",
    "marketname": "REDMI K80",
    "device": "mouthwatering",
    "product": "24117RK2CC"
  },
  "os": {
    "support": { "min_version": "15", "max_version": "17" },
    "variants": [
      { "version": "15", "sdk_int": 35, "weight": 0.34,
        "build": { "id": "AP3A.240617.008", "incremental": null, "security_patch": null, "fingerprint": null } },
      { "version": "16", "sdk_int": 36, "weight": 0.58,
        "build": { "id": "BP2A.250605.015", "incremental": null, "security_patch": null, "fingerprint": null } },
      { "version": "17", "sdk_int": null, "weight": 0.08,
        "build": { "id": null, "incremental": null, "security_patch": null, "fingerprint": null } }
    ]
  },
  "display": {
    "physical": { "width_px": null, "height_px": null, "density_dpi": null },
    "css":      { "width": null, "height": null, "pixel_ratio": null },
    "form_factor": "phone",
    "vendor_overrides": { "status_bar_px": null, "density_scale": null }
  },
  "soc": { "chipset": null, "model": null, "gpu": null, "gpu_vendor": null },
  "webgl": { "renderer": null, "vendor": null, "angle_renderer": "WebKit WebGL", "max_texture_size": null },
  "evidence": { "level": "imported", "fields": ["identity.brand", "identity.model", "identity.marketname"] },
  "sources": [
    { "source": "device_faker_config", "ref": "c42b6b6", "sha256": "e14c6be0…", "fetched_at": "2026-11-25T14:30:00+08:00" }
  ],
  "tags": ["nosdcard"],
  "notes": null
}
```

`display.physical` / `soc` / `webgl` 为空 = **尚未采集**，不是默认值。这与现状的关键差别：**取不到就不编，缺字段的记录不进入需要该字段的任务**（如 QQ 安卓需要 `Pixel/`，就要求 `display.physical.width_px` 非空）。

### 3.3 一个机型 = 多个系统版本

真机不是"一台机一个 OS"：同一型号在用户群里同时跑多个系统版本（大版本升级后旧机没升）。规范必须把这件事**写在机型里**，而不是靠复制行。

**现状证据**：库里 644 个 Android 机型中已有 **139 个出现多个系统版本**（如 `24117RK2CC` 同时出现 15/16/17，`PLS120` 出现 15/16）。也就是说"多版本"是真实存在的，现在只是用**重复的设备行**隐式表达——一旦要按机型查规格，这些行就会互相矛盾（同一台机两种屏幕）。

| 字段 | 含义 | 例 |
|---|---|---|
| `os.support.min_version` / `max_version` | 该机型出厂版本区间（厂商 OTA 能力） | `"15"` / `"17"` |
| `os.variants[].version` | 一个具体系统版本（UA 里 `Android {n}` 的取值） | `"16"` |
| `os.variants[].sdk_int` | 版本 → SDK 映射；表里没登记就 `null`，**不猜** | `36` |
| `os.variants[].weight` | 该版本占比（同级用 `quantize_ratio` 精确落地） | `0.58` |
| `os.variants[].build.id` | **属于版本**的 Build ID（不同版本必然不同） | `BP2A.250605.015` |
| `os.variants[].build.incremental / security_patch / fingerprint` | 与版本绑定的构建串 | `null` |
| `os.variants[].evidence` | 该版本的证据来源 | `measured` |

规则：

1. **Build ID 不再属于机型**——它属于具体版本，所以从 `identity.build` 下移到 `os.variants[].build`。
2. **三级联合采样**：机型 → 系统版本 → 壳版本，每一级都用同一个 `quantize_ratio`；单级抽样会让"Android 17 出现率"这种分布失真。
3. **同轮同变体**：同一轮任务里四个壳（微信/QQ/灵魂/浏览器）必须共用同一个 `os.variants[i]`，否则同一台"手机"在微信里是 15、在 QQ 里是 16。
4. **sdk_int 靠映射表**，不靠版本号猜（`16 → 36` 这种关系写进 `specs/os/sdk_map.json`，未登记即 `null`）。
5. **Build 前缀按厂商分族，且以实测登记为准**：库内主导前缀是 `T=13 / U=14 / A=15 / B=16`（15→`A` 247 行、16→`B` 408 行）；华为/荣耀另有 `H*` 体系（Android 9–16 共 **582 行**）。所以"前缀 ↔ 版本"**只能按厂商查表**，没观测到的组合不推断（留空 → 该变体不进需要该字段的壳）。⚠️ 原稿把 Android 15 写成 `V` 前缀，与实测不符，已按数据更正。
6. **Chrome/WebView 与 Android 版本是区间关系（下限 + 上限），但上限只在已停止支持的版本上成立**：按 chromiumdash，Android **8.0 / 8.1 / 9 已停止支持**（`chrome_max = 143`），**10–16 仍受支持**（`chrome_max = null`），17 未发布（两端 null）。所以：
   - 「新系统配过旧 Chrome」由**下限**拦；
   - 「已停支持的老系统配新 Chrome」由**上限**拦；
   - ⚠️ 更正：本册曾把「Android ≤10 + Chrome ≥130」共 42 行当作缺陷，实测这批绝大多数**合法**（Chrome 130–143 仍支持 Android 8/9，Android 10 至今受支持）。真实库里唯一不可能的组合是「**Android 9 + Chrome ≥144**」，实测只有 **1 行**。矩阵取自官方记录，不由样本投票；表缺 max 时只校验下限。

### 3.4 壳文法（真实样例逆推，非臆造）

从库里抽出的真实结构（敏感位用占位符）：

| 壳 | 语言/端 | 结构要点 |
|---|---|---|
| 微信 | Android | `Mozilla/5.0 (Linux; Android {os}; {model} Build/{build}; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{chrome} Mobile Safari/537.36 XWEB/{xweb} MMWEBSDK/{sdkdate} MMWEBID/{id} REV/{rev} MicroMessenger/{ver}(0x28{hex}) WeChat/arm64 Weixin NetType/{net} Language/zh_CN ABI/arm64` |
| 微信 | iOS | `Mozilla/5.0 (iPhone; CPU iPhone OS {os_us} like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/{ver}(0x18{hex}) NetType/{net} Language/zh_CN` |
| QQ | Android | 微信安卓前缀（含 `MQQBrowser/{mqq} TBS/{tbs}`）+ `V1_AND_SQ_{ver}_{build}_YYB_D QQ/{ver} NetType/{net} WebP/0.3.0 AppId/{id} Pixel/{phys_w} StatusBarHeight/{sb} SimpleUISwitch/0 QQTheme/1000 StudyMode/0 CurrentMode/0 CurrentFontScale/{fs} GlobalDensityScale/{ds} AllowLandscape/false InMagicWin/0` |
| QQ | iOS | `… Mobile/15E148 QQ/{ver} V1_IPH_SQ_{ver}_{n}_APP_A Pixel/{phys_w} MiniAppEnable … Device/Apple({marketname}) NetType/{net} QQExt/0 QBWebViewType/1 WKType/1` |
| 灵魂 | Android | 微信安卓前缀 + `SoulApp/{ver}/{session_token}/{time}/arm64-v8a,armeabi-v7a,armeabi/a` |
| 灵魂 | iOS | `Mozilla/5.0 (iPhone; CPU iPhone OS {os_us} …) … Mobile/15E148 SoulBegin-iOS-{ver}-{net}-SoulEnd` |
| 系统浏览器 | Android | `Mozilla/5.0 (Linux; Android {os}; {model}…) … Chrome/{chrome} {browser_name}/{browser_ver} Mobile Safari/537.36`（鸿蒙另带 `HarmonyOS; HMSCore x; GMSCore y`） |
| Safari | iOS | `… Version/{os} Mobile/15E148 Safari/604.1` |

每条壳规范声明：`tokens`（可替换槽位）、`constants`（固定串）、`invariants`（必须成立的跨字段约束）、`variants`（AVD/鸿蒙/平板差异）。

**关键联动**（这是"统一规范"的实质）：

| 联动 | 规则 |
|---|---|
| 微信安卓 `Chrome/{major}` ↔ `XWEB/{build}` ↔ `MMWEBSDK/{date}` | 三者必须来自**同一条真实样本**，作为一张查表（`shells/wechat.json.variants[]`），不允许自由组合 |
| QQ 安卓 `Pixel/{n}` | `n == display.physical.width_px` |
| QQ 安卓 `StatusBarHeight/{h}` | `h ≈ round(status_bar_dp × density_dpi/160)`，`status_bar_dp` 按 Android 版本取（如 24dp） |
| QQ 安卓 `GlobalDensityScale` | `= density_dpi/160/当前密度桶`，容差 ±0.03 |
| QQ iOS `Device/Apple({name})` | `== identity.marketname` |
| 微信 `MicroMessenger/{ver}(0x28…/0x18…)` | hex 码与版本号的映射按真实样本建表，缺失则该版本不参与合成 |
| `REV/` | Android 微信每条唯一（沿用 [`_generate_unique_rev`](../../libs/device_manager.py#L212)） |

**鸿蒙两种形态（实测拆分，2026-11-25）**——不能一律当 android，也不能一律当 harmonyos：

| 形态 | 行数 | 处理 |
|---|---:|---|
| `(Linux; Android 13; HarmonyOS; V2148A; HMSCore …; GMSCore …)` | 124 | `platform = android` + `tags: ["harmonyos"]`，`os.version` 用 UA 里的 Android 版本，`HMSCore/GMSCore` 存为观测值；**直接复用 Android 壳** |
| `(Phone; OpenHarmony 6.1) … ArkWeb/6.0.0.46SP3 …` | 27 | `platform = harmonyos` + `identity.model = null`（无型号段）、`family = openharmony-generic`；**只登记不合成**，剔除原因写进编译报告 |

遗留（不在本册范围）：ArkWeb 壳文法——27 行纯 OpenHarmony 里含 `MicroMessenger/8.x`，说明微信在 ArkWeb 上有真实形态；等有采集样本后再补第 10 个壳。

---

## 四、规范化后的结果长什么样

### 4.1 同一条记录的前后对比

**现在**（一条记录 = 一整个字符串 + 抄来的硬件）：

```json
{ "userAgent": "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.031.A3; wv) … MicroMessenger/8.0.74.3120(0x28004A36) … REV/6d2de5cb…",
  "version": "16", "platform": "Linux aarch64", "width": 393, "height": 873,
  "renderer": "Adreno (TM) 650", "pixelRatio": 2.75, "maxTextureSize": 4096 }
```

信息量：**型号串 1 个**。屏幕/GPU 与型号无关（是模板），`Pixel/` 与 `width×pixelRatio` 也不一致。

**规范后**（身份 + 规格 + 证据分离，UA 现场合成）：

```json
{ "id": "android:xiaomi:24117rk2cc", "platform": "android",
  "identity": { "brand": "Redmi", "model": "24117RK2CC", "marketname": "REDMI K80" },
  "os": { "support": { "min_version": "15", "max_version": "17" },
          "variants": [ { "version": "15", "sdk_int": 35, "weight": 0.34, "build": { "id": "AP3A.240617.008" } },
                        { "version": "16", "sdk_int": 36, "weight": 0.58, "build": { "id": "BP2A.250605.015" } },
                        { "version": "17", "sdk_int": null, "weight": 0.08, "build": { "id": null } } ] },
  "display": { "physical": { "width_px": 1220, "height_px": 2712, "density_dpi": 480 },
               "css": { "width": 407, "height": 904, "pixel_ratio": 3 },
               "form_factor": "phone" },
  "soc": { "chipset": "Snapdragon 8 Gen 3", "gpu": "Adreno (TM) 750" },
  "webgl": { "renderer": "Adreno (TM) 750", "vendor": "Qualcomm", "max_texture_size": 16384 },
  "evidence": { "level": "derived", "fields": ["display.*", "soc.*"] },
  "sources": [ { "source": "device_faker_config", "ref": "c42b6b6" },
               { "source": "spec_db", "ref": "<采集记录 sha256>" } ] }
```

> 表中 `1220×2712 / 480dpi` 为**示例值**，须由 §七 采集器落成 `evidence` 后才能进库；`css = floor(physical / (dpi/160))`。

### 4.2 由规范现场合成的四条 UA（同一台机、同一轮）

```
微信/Android : (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) … Chrome/146.0.7680.178
               XWEB/1460093 MMWEBSDK/20260502 MMWEBID/{随机} REV/{唯一} MicroMessenger/8.0.74.3120(0x28004A36) … NetType/WIFI
QQ/Android   : 同上前缀 + MQQBrowser/6.2 TBS/047501 … QQ/9.2.27.31300 NetType/WIFI Pixel/1220 StatusBarHeight/72
               CurrentFontScale/1.0 GlobalDensityScale/1.0 …
灵魂/Android : 同上前缀 + SoulApp/6.38.0/{token}/{time}/arm64-v8a,armeabi-v7a,armeabi/a
浏览器/Android: (Linux; Android 16; 24117RK2CC…) … Chrome/146.0.7680.178 Mobile Safari/537.36
```

本轮取到的是 `os.variants[1]`（Android 16 / `BP2A.250605.015`，weight 0.58）。**同一轮内四个壳共用同一个变体**——这是多版本支持的核心约束，否则同一台"手机"会在微信里显示 Android 15、在 QQ 里显示 16。

四个壳共享**同一份身份、系统版本与规格**，只在壳层分叉。这与真机行为一致：真机上换个 App 打开，`navigator.userAgent` 里的机型段不变，变的只是 App 追加段。

---

## 五、微信版本规范与管理

`specs/versions/wechat.json`：

```json
{ "android": {
    "pool": [ { "ver": "8.0.74.3120", "hex": "0x28004A36", "xweb": "1460093", "mmwebsdk": "20260502" },
              { "ver": "8.0.73.3060", "hex": "0x28004836", "xweb": "1430089", "mmwebsdk": "20260101" } ],
    "ratio": { "8.0.74.3120": 0.62, "8.0.73.3060": 0.38 },
    "rev_policy": "unique-per-device",
    "abi": ["arm64"] },
  "iphone": { "pool": [ { "ver": "8.0.74", "hex": "0x18004a2d" }, { "ver": "8.0.73", "hex": "0x18004836" } ],
    "ratio": { "8.0.74": 0.7, "8.0.73": 0.3 } } }
```

规则：

1. **占比按条数精确落地**——直接复用 [`quantize_ratio`](../../libs/device_manager.py#L150-L174)（最大余数法），不引入第二套算法；
2. **版本是四元组**（`ver + hex + xweb + mmwebsdk`），切换时整组切，禁止只换 `ver`；
3. `pool` 里没登记 `hex` 的版本**不参与合成**，而不是拼一个看起来对的码；
4. 保留现有两道闸：[冻结坏签名](../../tests/test_device_config.py#L130-L135)（`8.0.70(0x18004639)` 之类）与[占比落地测试](../../tests/test_device_config.py#L226)继续有效，只是数据源从常量搬到 `specs/versions/`。
5. **与系统版本交叉校验**：微信版本的可用性依赖系统版本，`pool` 条目补 `min_os` / `max_os`；抽样时先按本轮 `os.variants[i]` 过滤，再按占比落地。

---

## 六、采集器（这是把"抄"换成"测"的关键）

### 6.1 机型规格采集器 `scripts/collect_device_specs.py`

输入：机型清单（来自 `specs/models/*.jsonl` 的 `identity.model`）。输出：`display` / `soc` / `webgl` 字段 + `evidence` 行。

```bash
uv run python scripts/collect_device_specs.py --models specs/models/android.jsonl \
    --sources public_spec_db,device_faker_config --out specs/evidence/spec_db/$(date +%Y%m%d).jsonl --dry-run
```

- **同时采集系统版本能力**：每个机型的 `os.support` 与 `os.variants[]`（厂商 OTA 记录 + 样本统计），与 `display`/`soc` 一样逐字段落证据；版本覆盖率不足的机型只登记已观测版本，不推断；
- 每个字段独立落证据，**不做整条覆盖**；冲突时不猜，标 `conflict` 进人工队列；
- 频控与缓存：按域名限速 `RATE`，命中缓存不再请求；
- `--dry-run` 只打印将写入的行，零网络零写盘。

### 6.2 浏览器指纹采集器 `scripts/collect_fingerprint.py`

这是"特定浏览器的信息采集器"，解决**只有真机能给出的字段**（`devicePixelRatio`、`screen.*`、WebGL/`userAgentData`、`Pixel/`、`StatusBarHeight`）。

```bash
# 本机内核（Chromium / Firefox），用于验证渲染层字段与文法的自洽
uv run python scripts/collect_fingerprint.py --engine chromium --profile android_1080p_2_75 \
    --emit js/probe/fragments.json
# 真机（经 ADB + device_faker 暴露的 props）
uv run python scripts/collect_fingerprint.py --engine android-device --serial SERIAL \
    --props ro.sf.lcd_density,ro.soc.model,ro.board.platform --emit specs/evidence/probe/<date>.jsonl
```

采集内容（探针页 `js/probe/probe.html`，离线自包含）：`navigator.userAgent`、`userAgentData`（品牌/型号/平台版本/fullVersionList）、`screen.width/height/availWidth/availHeight/colorDepth`、`devicePixelRatio`、`WebGL` `VENDOR/RENDERER/MAX_TEXTURE_SIZE`、`timezone`、`hardwareConcurrency`、`deviceMemory`。

三个用途：① 校验合成结果（同一 spec 跑本机探针，逐字段比对）；② 给 `webgl` 白名单提供真实取值；③ 输出「差异报告」，把"规范说 A、真机返回 B"的字段列出来当回归用例。

### 6.3 证据等级（每条字段都带）

| 等级 | 含义 | 可否进生产池 |
|---|---|---|
| `measured` | 本仓探针/真机实测，带 sha256 | 可 |
| `imported` | 上游库（如 device_faker_config @ 固定 commit） | 可，但需标注 |
| `derived` | 由规范推导（CSS 视口 = 物理/DPR） | 可，需通过不变量 |
| `template` | 当前 393×873 / Adreno 650 这类通用值 | **不可**，仅作兜底并打警告 |
| `conflict` | 多源不一致 | 不可，进人工队列 |

---

## 七、不变量校验（"统一规范"的强制执行点）

`libs/spec_registry.py`（新）提供 `validate_model(model) -> list[Issue]`，编译与取样前都跑：

| 不变量 | 判据 |
|---|---|
| 屏幕自洽 | `abs(css.width × css.pixel_ratio − physical.width_px) ≤ 1` |
| DPR 合法 | `pixel_ratio ∈ density_buckets`，且 `dpi/160 ≈ pixel_ratio`（±0.03） |
| GPU 与 SoC 一致 | `webgl.renderer ∈ soc_gpu[soc.chipset]` |
| 平板一致 | `form_factor == "tablet"` ⇔ `tags` 含 `tablet` ⇔ 对角线 ≥ 7 英寸 |
| UA 与身份一致 | `Pixel/` == `physical.width_px`；`Device/Apple(...)` == `marketname` |
| 版本联动 | `ver/hex/xweb/mmwebsdk` 同属一条 `variants` 记录 |
| 桌面不混入 | 桌面 UA 不得出现在移动池（沿用上一册的分类结论） |
| 系统版本合法 | `os.variants[].version ∈ support` 且 `sdk_map` 已登记，否则该变体不参与合成 |
| Build 与版本匹配 | `build.id` 前缀 ∈ `build_prefix_family[manufacturer][version]`（AOSP 与 `H*` 分族，**按实测登记**；未观测组合不推断） |
| Chrome 区间 | `Chrome/{major} ∈ [chrome_min, chrome_max](android_version)`；缺 `chrome_max` 时只校验下限 |
| 轮内一致 | 同一 `device_id` 的全部壳共用同一个 `os.variants[i]` |

任何一条不成立：**该机型不进入对应壳的候选池**，并写一条 `specs/reports/compile-<date>.md` 说明被剔除的原因与条数。

---

## 八、兼容与迁移

1. **双格式期**：`specs/` 是真相；`compiler` 生成 `generated/device_config.v3.json`（含 `schemaVersion: 3`），再导出 `js/DeviceDataDecode.json`（`schemaVersion: 2`，字段与今天完全一致）。现有读取方**零改动**即可跑。
2. **读取优先级不变**：`resolve_device_config_file` 仍先运行目录、后内置 `js/`；新增 `KUNKUN_DEVICE_SOURCE=specs|compiled|legacy` 显式开关，默认 `compiled`。
3. **可复现**：`compiler` 用固定种子 + 稳定排序，同一份 `specs/` 两次编译**逐字节一致**（类似现有生成链的 `--check` 模式），进测试。
4. **回滚**：`js/DeviceDataDecode.json` 保持受版本控制；`specs/` 出问题直接切 `KUNKUN_DEVICE_SOURCE=legacy`，不动数据。
5. **v2 导出按变体展开**：一条机型 × N 个 `os.variants` 导出为 N 行（同一 `device_id` 前缀 + 版本后缀），保持"一行一次取样"的旧语义；导出行数与展开顺序可复现，且与今天 2,474 行的差异**逐项列出**（新增/合并/剔除）。
6. **不破坏的契约**：任务/结果/API/GUI/`SPEC_DIGEST_GOLDEN`/14 错误码均不变。

---

## 九、验收

| 编号 | 验收 | 命令 / 判据 |
|---|---|---|
| A1 | 编译可复现 | 连续两次编译输出 `cmp` 一致；改一个字段后 diff 只落在该字段 |
| A2 | UA 确定性 | 同 `(机型,壳,版本,网络,种子)` 两次生成字符串相同；不同机型 `Pixel/` 不同 |
| A3 | 版本占比 | 1,000 条取样各版本条数与 `quantize_ratio` 结果**逐项相等** |
| A4 | 不变量 | §七 全部规则在样例库上通过；故意构造的 8 个反例全部被拦（含 `Pixel/` 不匹配、DPR 不在桶内、SoC↔GPU 不符） |
| A5 | 向后兼容 | 现有设备/任务/规划器测试全绿；v2 导出与今天字段集合完全一致 |
| A6 | 退化可见 | 缺字段机型被剔除的条数与原因出现在编译报告里，**不静默补默认值** |
| A7 | 多版本 | 139 个多版本机型在规范里收敛为「1 条机型 + N 个 `os.variants`」；抽样 1,000 次后各版本条数与权重**逐项相等**；同一 `device_id` 的四条 UA 系统版本一致 |
| A8 | 联动剔除 | 反例取「**Android 9 + Chrome/148**」（真实表 `chrome_max=143`，须被 `ua.chrome_above_max_sdk` 拦下）、「Android 16 + Chrome/120」（下限）、「`H*` Build 配 AOSP 厂商」；⚠️「Android 10 + Chrome 148」是**合法**组合（10 仍受支持），不得再作为反例。真实库端到端要求：命中上限规则的行数 = 实测 **1 行**（Android 9 + Chrome ≥144），须在报告里列出该行；命中 0 行或多行都要解释 |

### 9.1 可用量基线（2026-11-25 逐机型实测）

| 壳 | 可合成 / 候选 | 阻塞原因 | 收口任务 |
|---|---:|---|---|
| wechat.android | 630 / 670 | 40 台缺 `build.id`（无 Build 行，等 S3 采集） | — |
| wechat.ios | 21 / 21 | — | — |
| soul.android | 630 / 670 | 同上 40 台 | — |
| soul.ios | 21 / 21 | — | — |
| qq.android | **0 / 670** | 版本池缺 `appid`（`ua.missing_appid`） | t18 |
| qq.ios | **0 / 21** | 同上 | t18 |
| browser.android | **0 / 670** | 无 `specs/versions/browser.json` | t18 |
| safari.ios | **0 / 21** | 无池，`Version/` 可由系统版本派生 | t19 |
| webview.android | **0 / 670** | 无 `specs/versions/webview.json` | t18 |

判据：t18/t19 落地后 qq.*、browser.android、webview.android、safari.ios 必须 **> 0**，编译报告给出前后对比；wechat.android 的 40 台缺口只允许由 S3 的真实 Build 采集补齐，**不许用默认 `build.id` 填空**。

### 9.2 已知环境性 flake（验收时按此判）

| 用例 | 现象 | 判据 |
|---|---|---|
| `tests/test_driver_nodriver.py::test_engine_scan_count_two_completes_both_visits` | 全量并发跑偶发失败（`int(None)`，nodriver 连不上 Chrome）；**单跑 13.2s 通过** | 单跑绿 + 全量再跑一次绿 = 通过；只有两次全量都红才算回归 |
| `test_real_browser_smoke_runs_single_visit_with_system_chrome` | 负载敏感，历史已知 | 同上 |

判据来源：本轮实测（t18 交付时全量出现 1 failed，单跑即过）。**不得**据此把 specs 改造判为回归。

### 9.5 默认源的门禁（t8 交付后追加）

`generated/device_config.v2.json` 当前 **3,103 行中 2,743 行 `width=null`、3,103 行 `renderer=null`**（S3/S4 未落表）。而消费侧是硬取值（`playwright_backend.py:208` 的 `int(record["width"])`、`KunScan.py:1843/:1956` 的 `int(device['width'])`），只有 nodriver 有 `_positive_int` 兜底。

因此：**默认源保持 `legacy`（今天的行为），`compiled`/`specs` 必须显式开启**，并且这两个源在加载时剔除缺 `width/height/renderer` 的行，剔除后为空则走 `device_pool_empty`，不允许把 null 送到 `int()`。

切回 `compiled` 的启用条件：① S3 的 display 与 S4 的 webgl 落表；② compiled 池每模式 `width/renderer` 空值率 = 0；③ 真实引擎用例单跑 + 全量各绿一次。


### 9.4 九壳可用量（t20 收口后，当前态）

| 壳 | 严格全变体 | §9.1 基线 | v2 导出行 | 剩余阻塞（均为正确拒绝） |
|---|---:|---:|---:|---|
| wechat.android | 626 | 630 | 806 | `ua.missing_build` ×44 |
| wechat.ios | 21 | 21 | 118 | — |
| browser.android | **470** | 0 | 642 | `chrome_below_min_sdk` ×164、`missing_build` ×44 |
| safari.ios | **21** | 0 | 118 | — |
| qq.android | **289** | 0 | 405 | `missing_pixel_width` ×437、`missing_build` ×8 |
| qq.ios | **20** | 0 | 90 | `missing_pixel_width` ×28 |
| soul.android | 626 | 630 | 806 | `missing_build` ×44 |
| soul.ios | 21 | 21 | 118 | — |
| webview.android | **422** | 0 | 574 | `chrome_below_min_sdk` ×232、`missing_build` ×44 |

合计 v2 **3,103 行**（legacy 2,474 行，+629）。`linkage_mismatch` 已归零。

口径说明：**严格** = 全部变体都能合成；**首变体** = 只判 `variant_index=0`（与 §9.1 同口径，wechat/soul 的 630 即此口径）；编译器按变体展开，故以严格值为准。626 与 630 的差集是 4 台 vivo（`v2232a`/`v2245a`/`v2285a`/`v2366ga`），首变体有 `build.id`、后续变体缺。

剩余拒绝均为**正确拒绝**，不得为凑数放行：`missing_build` 等 S3 采真实 Build；`missing_pixel_width` 只影响有 QQ UA 才有 `Pixel/` 的机型；`chrome_below_min_sdk` 是老 Android 配新 Chrome 的物理不可能组合。


### 9.3 编译产物的启用门禁与拦截口径（t7 交付后定）

1. **`js/DeviceDataDecode.json` 本轮不被覆盖**。理由（实测）：编译行里 `width`/`vendor`/`renderer` 等指纹字段仍为 null（S3/S4 未合入 specs），一旦覆盖，`load_devices` 读到 null 会让真实引擎 `int(None)`，等于把生产库退化。
   **启用条件（全部满足才可 `--write --js`）**：① S3 的 display/soc 与 S4 的 webgl 落表；② `browser/webview` 的 `linkage_mismatch` 归零（t20）；③ 真实引擎用例（nodriver/Chrome）单跑 + 全量各绿一次。
2. **626 与 630 的差异已解释，不是 bug**：630 = 我在 `variant_index=0` 上逐机型合成；626 = 编译器跨**全部变体**判定，44 台至少一个变体缺 `build.id`（其中 26 台全变体缺）。两者分母不同，报告以编译器口径为准。
3. **`ua.chrome_below_min_sdk` 的 159（browser）/ 49（webview）是正确拦截**：老 Android（如 6.0.1）配上池里 Chrome 146 属物理不可能，不该为凑数放行。
4. **`ua.linkage_mismatch`（browser 252 / webview 680）是缺陷，不是数据问题**：成因是「池里的 `chrome_version`」与「壳 variants 里硬编码的 Chrome 常量」两处都在定义 Chrome 主版本。t20 定死「以池为准、壳只做品牌包装」，修完后 browser/webview 可用量应显著上升。



```bash
uv run pytest -q tests/test_spec_registry.py tests/test_ua_builder.py tests/test_version_registry.py
uv run pytest -q tests/test_device_config.py tests/test_device_manager.py tests/test_engine_planner.py
uv run python scripts/compile_specs.py --check   # 与仓库内产物逐字节比对
uv run pytest -q
```

---

## 十、任务拆分与工期

| 任务 | 内容 | 前置 | 估算 |
|---|---|---|---:|
| S1 schema | `specs/schema/*` + 校验器 + 样例夹具（含 8 个反例） | — | 0.5 人日 |
| S2 机型库 | 迁移现有 644 个 Android 型号 + 497 iOS UA 身份段；接 `device_faker_config`（MIT，pin `c42b6b6`）补 `device/product/marketname/characteristics`；**把 139 个多版本机型收敛成 `os.variants[]`（Build ID 随版本下沉）** | S1 | 1.25 人日 |
| S3 规格采集 | `collect_device_specs.py`（分辨率/密度/SoC/GPU + 系统版本能力 + `sdk_map`/`min_sdk_matrix`/`build_prefix_family`）+ 频控缓存 + 冲突队列 | S2 | 1.25 人日 |
| S4 指纹采集 | `probe.html` + `collect_fingerprint.py`（本机内核 + 真机 ADB 两条通道） | — | 1 人日 |
| S5 文法与合成 | `shells/*` + `ua_builder` + 联动查表 + `REV` | S1 | 1.5 人日 |
| S6 版本规范 | `versions/*` + 复用 `quantize_ratio`/`apply_version_ratio` + 冻结签名闸 | S1 | 0.5 人日 |
| S7 编译器 | `compile_specs.py` + v2 导出 + `--check` | S2,S5,S6 | 1 人日 |
| S8 接入 | `load_device_pool` 走 registry；GUI/规划器/预演共用候选集 | S7 | 0.5 人日 |
| S9 验收 | A1–A8 + 回归 + 证据报告 | 全部 | 0.5 人日 |

**合计约 8.0 人日**（含多系统版本收敛与联动矩阵 0.5 人日），S4 可与 S2/S3 并行。**风险最高的是 S3**：公开规格源的覆盖与许可需先做一次 50 机型的抽样侦察（0.25 人日）再决定是否全量。

---

## 十一、风险与开放问题

| 编号 | 风险 | 处理 |
|---|---|---|
| R1 | 公开规格库覆盖不全（可能 30–60%） | 抽样侦察后再定；覆盖不到就是 `null`，不进对应壳的池，不编 |
| R2 | 许可：`device_faker_config` 是 MIT 可放心取；主仓 `device_faker` 是 **GPL-3.0-or-later** | 只取数据不拷代码，`pinned.json` 记 commit + blob sha |
| R3 | hex 码（`0x28004A36`）规则未验证 | 只按真实样本建表，无样本的版本不参与合成（不是猜） |
| R4 | 数据量：`specs/models/*.jsonl` 可能上千行 | JSONL 一行一机型，便于 diff 与逐条评审；单文件仍可控 |
| R5 | 现有 `tests/test_device_config.py` 冻结了部分常量 | 常量迁到 `specs/versions/`，测试改为读规范后再断言，语义不变 |
| R6 | 与上一册的关系 | [device-library-quality-plan](2026-11-25-kunkun-device-library-quality-plan.md) 的 T2（硬件证据）由本册 S3 接替；其余（移动候选筛选、抽屉竞态）不受影响 |

**已定决策（2026-11-25）**：

1. **iOS 规格直接写死**——机型 → 屏幕/DPR 用公开固定规格登记进 `specs/models/ios.jsonl` 的 `display`，证据等级 `imported`；不建 iOS 采集器，指纹采集器只覆盖 Android 与本机内核。
2. **不导出 device_faker TOML**——`specs/` 只服务 KunKun；与 `device_faker` 的关系限于**一次性只读**其 MIT 数据（pin commit + blob sha），不产出任何回写格式。
3. 仍待定：规格采集源偏好（公开规格库 / 厂商官网），由 S3 的 50 机型抽样侦察后定，不阻塞 S1/S2。
