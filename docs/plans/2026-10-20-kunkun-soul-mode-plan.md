# KunKun 增加 Soul 访问模式开发计划书

> **计划编号**：PLAN-20261020-SOUL-MODE  
> **关联需求**：增加 Soul 浏览器访问模式（基于 `访问日志_20261019_225254.csv` 真实数据）  
> **基线分支**：`develop` (当前版本基线 `v2.4.58`)  
> **编写时间**：2026-10-20  

---

## 一、项目背景与目标

### 1.1 背景
KunKun 目前已支持三种访问模式：
1. **微信模式 (`wechat`)**：注入 `WeixinJSBridge`、`MicroMessenger` UA、`__wxjs_environment`、微信版本与 REV 设备池。
2. **浏览器模式 (`browser`)**：基于真实移动端浏览器 UA，清理内嵌 APP 标记。
3. **QQ 模式 (`qq`)**：注入 `mqq`、`QQJSBridge`、`qbrowser`、`QQ/` 和 `MQQBrowser/` UA。

随着业务推广渠道拓展至 **Soul App** 内嵌 Webview，业务落地页（如此前逆向分析的 `17m.my` / `u4n8zpe.hdcbip.com`、`59w.my` 等）开始大量承接来自 Soul 的访客流量。为了让 KunKun 能以极高逼真度模拟 Soul App 内置浏览器的访问行为、绕过风控检测并正确触发卡片/落地页逻辑，亟需在 KunKun 中正式增加 **Soul 模式 (`soul`)**。

### 1.2 目标
- **设备池扩充**：基于用户提供的 5000 条真实日志（`/Users/crymang/Downloads/访问日志_20261019_225254.csv`），清洗并烘焙高质量 Android / iOS Soul 设备池，录入 `DeviceDataDecode.json`。
- **模式枚举支持**：在 `libs/device_config.py`、`libs/device_manager.py`、`libs/KunScan.py` 及 UI 下拉项中新增 `soul` 模式。
- **网络类型动态注入**：针对 iOS Soul 特有的 `SoulBegin-iOS-6.38.0-{NET}-SoulEnd` 格式，支持根据任务配置动态切换 `WIFI` / `5G` / `4G`。
- **环境伪装与反检测**：在 `libs/Ruln.py` 中引入 `soulRuntime`，模拟 Soul 内嵌 Webview 特征，兼容注入 `window.__OUTER_UA__` 与 `window.__ENTRY_FAN_DEVICE__`，回应 `postMessage` 握手。
- **全链路测试与验证**：提供设备池解析、指纹伪装、任务分发与 UI 配置的完整单元与集成测试。

---

## 二、真实数据源特征与统计分析

基于对 `/Users/crymang/Downloads/访问日志_20261019_225254.csv`（5000 条日志）的深度分析：

### 2.1 流量分布概览
- **有效 Soul 访问记录**：4,359 条（占总访问日志的 **87.18%**）
- **操作系统分布**：
  - Android：3,230 条（去重后独立 Android Soul UA 共 **2,233 个**）
  - iOS：1,627 条（去重后独立 iOS Soul UA 共 **207 个**）
  - PC / 其他：143 条（忽略）

```
┌────────────────────────────────────────────────────────┐
│             访问日志 (共 5,000 条)                     │
├───────────────────────────────┬────────────────────────┤
│ Android 流量 (3,230 条 / 64.6%)│ iOS 流量 (1,627 条 / 32.5%)
├───────────────────────────────┼────────────────────────┤
│ 独立 Android Soul UA: 2,233 个 │ 独立 iOS Soul UA: 207 个
└───────────────────────────────┴────────────────────────┘
```

### 2.2 Android Soul UA 格式与特征
- **标准 UA 结构**：
  ```
  Mozilla/5.0 (Linux; Android {OS_VER}; {MODEL} Build/{BUILD_ID}; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{CHROME_VER} MQQBrowser/6.2 TBS/{TBS_VER} Mobile Safari/537.36 SoulApp/{SOUL_VER}/{DEVICE_TOKEN}/{BUILD_DATE}/{ABI}/{FLAG}
  ```
- **关键特征分析**：
  1. **Webview 内核**：绝大多数采用腾讯 TBS (X5) 内核，标识为 `MQQBrowser/6.2 TBS/048919` 或 `TBS/047611`，Chrome 版本以 `121.0.6167.71` (占比 73%) 和 `109.0.5414.86` (占比 9%) 为主。
  2. **SoulApp 版本分布**：
     - `6.38.0`：2,064 次（占比 84.8%）
     - `6.39.0`：78 次
     - `6.37.0`：70 次
     - `6.36.0`：62 次
     - `6.31.0`：46 次
  3. **主力机型分布**（均为近年主流国产品牌真机）：
     - 小米/红米：`23127PN0CC` (小米 14), `23113RKC6C` (Redmi K70 Pro), `24117RK2CC` (K70 至尊版), `2410DPN6CC` (小米 15 Pro), `24129PN74C` (小米 15), `2211133C` (小米 13)
     - 一加/OPPO：`PKB110` (一加 Ace 3V), `PHK110` (一加 11), `PHY110` (OPPO Find X7)
     - 华为/荣耀：`ALN-AL10` (Mate 60 Pro), `DNN-AN00` (荣耀 30 Pro+)
     - vivo/iQOO：`V2241A` (vivo X90 Pro+), `V2509A`
  4. **尾部元数据**：
     - `{DEVICE_TOKEN}`：64 位混合编码（设备安全哈希）
     - `{BUILD_DATE}`：版本编译日期（如 `09232006` 即 09-23 20:06）
     - `{ABI}`：`arm64-v8a` 或 `arm64-v8a,armeabi-v7a,armeabi`
     - `{FLAG}`：渠道包标识（如 `/a` 或 `/h`）

### 2.3 iOS Soul UA 格式与特征
- **标准 UA 结构**：
  ```
  Mozilla/5.0 (iPhone; CPU iPhone OS {IOS_VER} like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 SoulBegin-iOS-{SOUL_VER}-{NET_TYPE}-SoulEnd
  ```
- **关键特征分析**：
  1. **iOS 版本分布**：
     - `18.7`：1,197 次（绝对主力，占比 73.6%）
     - `18.6.2`：41 次
     - `17.6.1`：28 次
     - `18.6`：28 次
     - `18.5`：26 次
  2. **SoulApp iOS 版本**：
     - `6.38.0`：1,421 次（占比 93.9%）
     - `6.35.0`：29 次
     - `6.37.0`：25 次
  3. **网络类型标识 (`{NET_TYPE}`)**：
     - `WIFI`：991 次 (62.4%)
     - `5G`：422 次 (26.6%)
     - `4G`：115 次 (7.2%)
     - `UNKNOWN`：58 次 (3.7%)
     - `2G`：1 次

---

## 三、总体架构与模块改动设计

```mermaid
flowchart TD
    subgraph UI & Config
        A["UI: scanModeComboBox<br>(增加'Soul模式')"] --> B["libs/KunScan.py<br>setScanMode('soul')"]
        B --> C["setting.ini<br>scanMode = soul"]
    end

    subgraph Device Management
        D["/Users/crymang/Downloads/...csv"] --> E["scripts/import_soul_devices.py<br>(清洗提取与指纹烘焙)"]
        E --> F["DeviceDataDecode.json<br>modes.soul.android / iphone"]
        F --> G["libs/device_config.py<br>select_devices_for_mode('soul')"]
        G --> H["_replace_net_type()<br>(动态注入 WIFI / 5G / 4G)"]
    end

    subgraph Playwright Execution & Spoofing
        H --> I["libs/KunScan.py<br>openBrowserAsync(scan_mode='soul')"]
        I --> J["libs/Ruln.py<br>build_fingerprint_profile()"]
        J --> K["exposeSoulRuntime()<br>(注入 __OUTER_UA__ / __ENTRY_FAN_DEVICE__)"]
        K --> L["目标落地页 (17m.my / 59w.my)<br>通过 Soul 渠道校验，正常加载"]
    end
```

### 3.1 核心涉及文件清单

| 文件 | 变更类型 | 核心职责 |
|------|---------|---------|
| `libs/device_config.py` | 修改 | 增加 `soul` 常量、`is_soul_user_agent`、`normalize_device_record`、网络类型动态替换 |
| `libs/device_manager.py` | 修改 | `DeviceMode` 类型增加 `"soul"`，支持 Soul 版本统计与导出 |
| `libs/Ruln.py` | 修改 | `build_fingerprint_profile` 增加 `soulRuntime`，注入 `exposeSoulRuntime` JS 桥接 |
| `libs/KunScan.py` | 修改 | ComboBox 增加“Soul模式”，`setScanMode` / `selectDevice` 支持 `"soul"` |
| `ui/GUI.py` & `ui/GUI_ui.py` | 修改 | 界面控件 ToolTip 文案更新 |
| `scripts/import_soul_devices.py` | 新增 | 独立的设备清洗与导入脚本，将 CSV 转化为标准设备池 |
| `DeviceDataDecode.json` | 更新 | 注入清洗后的 `modes.soul.android` (200~300 台) 与 `modes.soul.iphone` (100~200 台) |
| `js/DeviceDataDecode.json` | 更新 | 同步更新打包依赖的内置配置 |
| `config/configs.py` | 修改 | 版本变更日志更新 |
| `tests/test_soul_mode.py` | 新增 | 针对 Soul 模式的设备选择、UA 替换与指纹配置单元测试 |

---

## 四、关键功能详细设计

### 4.1 数据清洗与设备池导入 (`scripts/import_soul_devices.py`)

#### 目标
从原始 5000 行 CSV 中提取出合规、高真实度的设备字典，按照 KunKun 统一设备标准进行规范化，补齐 WebGL / 屏幕尺寸 / 内存 / CPU 核心数等字段。

#### 字段映射规范
1. **Android 设备**：
   - `userAgent`：原始 SoulApp UA
   - `platform`：`"Linux aarch64"`
   - `system`：`"Android"`
   - `version`：提取 Android 大版本（如 `"16"`, `"15"`, `"14"`）
   - `browser`：`"SoulApp"`
   - `width` / `height`：按主流旗舰分辨率（如 `393x873` 或 `412x915`）
   - `pixelRatio`：`2.75` 或 `3.0`
   - `vendor` / `renderer`：根据机型品牌动态映射：
     - 小米/红米/一加：`"Qualcomm"` / `"Adreno (TM) 740"` 或 `"Adreno (TM) 750"`
     - 天玑机型：`"ARM"` / `"Mali-G720 MC12"`
     - 华为：`"HUAWEI"` / `"Maleoon 910"` 或 `"Mali-G78"`
   - `cpu`：`8`
   - `colorDepth`：`24`

2. **iPhone 设备**：
   - `userAgent`：原始 SoulBegin UA（默认网络置为 `WIFI`）
   - `platform`：`"iPhone"`
   - `system`：`"iOS"`
   - `version`：提取 iOS 版本（如 `"18.7"`, `"18.6"`）
   - `browser`：`"SoulApp"`
   - `width` / `height`：`390x844` (iPhone 14/15/16 标准) 或 `430x932` (Pro Max)
   - `pixelRatio`：`3.0`
   - `vendor`：`"Apple Inc."`
   - `renderer`：`"Apple GPU"`
   - `cpu`：`6`

#### 抽样与去重策略
- Android 选取 300 台最优设备（覆盖前 15 大机型，版本以 6.38.0 占 85%、6.39.0 占 10%、其他占 5%）。
- iOS 选取全部去重合规的 150~200 台设备。

---

### 4.2 设备配置模块扩展 (`libs/device_config.py`)

1. **常量更新**：
   ```python
   DEVICE_MODES = ("wechat", "browser", "qq", "soul")
   ```

2. **Soul UA 识别函数**：
   ```python
   def is_soul_user_agent(user_agent: str | None) -> bool:
       ua = str(user_agent or "")
       return "SoulApp/" in ua or "SoulBegin" in ua or "SoulEnd" in ua
   ```

3. **`normalize_device_record` 适配**：
   ```python
   if mode == "soul" or is_soul_user_agent(ua):
       normalized.update({"userAgent": ua, "forceChromium": False})
       if _is_ios_ua(ua):
           normalized.setdefault("platform", "iPhone")
           normalized.setdefault("vendor", "Apple Inc.")
           normalized.setdefault("renderer", "Apple GPU")
           normalized.setdefault("width", 390)
           normalized.setdefault("height", 844)
           normalized.setdefault("pixelRatio", 3.0)
       else:
           normalized.setdefault("platform", "Linux aarch64")
           normalized.setdefault("vendor", "Qualcomm")
           normalized.setdefault("renderer", "Adreno (TM) 740")
           normalized.setdefault("width", 393)
           normalized.setdefault("height", 873)
           normalized.setdefault("pixelRatio", 3.0)
       return normalized
   ```

4. **网络类型动态替换 (`_replace_net_type`)**：
   ```python
   def _replace_net_type(device: dict, net_type_wifi: bool) -> dict:
       result = copy.deepcopy(device)
       ua = result.get("userAgent") or ""
       
       # 1) 微信与通用 NetType
       # ... 保留现有 NetType/WIFI 替换逻辑 ...

       # 2) iOS Soul 特殊网络标记替换
       # 格式: SoulBegin-iOS-6.38.0-WIFI-SoulEnd / 5G / 4G
       if "SoulBegin-iOS-" in ua and "-SoulEnd" in ua:
           target_net = "WIFI" if net_type_wifi else "5G"
           result["userAgent"] = re.sub(
               r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)",
               rf"\g<1>{target_net}\g<2>",
               ua
           )
       return result
   ```

---

### 4.3 浏览器指纹与反检测运行时 (`libs/Ruln.py`)

#### 4.3.1 指纹配置扩展
在 `build_fingerprint_profile(device)` 中：
```python
is_soul_mode = "SoulApp/" in ua or "SoulBegin" in ua or "SoulEnd" in ua
is_qq_mode = not is_soul_mode and ("QQ/" in ua or "MQQBrowser" in ua or "V1_AND_SQ" in ua)
is_wechat_mode = not is_soul_mode and ("MicroMessenger/" in ua or "WeChat/" in ua)

browser_mode = "soul" if is_soul_mode else ("wechat" if is_wechat_mode else ("qq" if is_qq_mode else "browser"))
```
注入 `soulRuntime` 元数据：
```python
"soulRuntime": {
    "enabled": is_soul_mode,
    "soulVersion": _extract_soul_version(ua),
    "isIos": "SoulBegin-iOS" in ua,
    "netType": _extract_soul_net_type(ua),
}
```

#### 4.3.2 注入 JS 脚本 (`exposeSoulRuntime`)
在页面初始化脚本（`add_init_script`）中补充：
```javascript
const exposeSoulRuntime = () => {
    if (!fp.soulRuntime || !fp.soulRuntime.enabled) return;

    // 1. 移动端与 Webview 基础环境
    if (typeof window.orientation === 'undefined') {
        safeDefine(window, 'orientation', { value: 0, configurable: true, writable: true });
    }
    if (!('ontouchstart' in window)) {
        safeDefine(window, 'ontouchstart', { value: null, configurable: true, writable: true });
    }

    // 2. 注入落地页此前逆向发现的 outerUA 与 FAN_DEVICE 全局变量
    safeDefine(window, '__OUTER_UA__', {
        value: visibleUserAgent,
        configurable: true,
        writable: true
    });
    safeDefine(window, '__ENTRY_FAN_DEVICE__', {
        value: {
            platform: 'soul',
            version: fp.soulRuntime.soulVersion || '6.38.0',
            isIos: fp.soulRuntime.isIos ? 1 : 0
        },
        configurable: true,
        writable: true
    });

    // 3. 支持 iframe postMessage 握手（模拟宿主外层框架）
    window.addEventListener('message', (event) => {
        try {
            const data = event.data;
            if (!data || typeof data !== 'object') return;
            if (data.type === 'requestOuterUA') {
                event.source && event.source.postMessage({
                    type: 'outerUserAgent',
                    ua: visibleUserAgent
                }, '*');
            } else if (data.type === 'requestTraceContext') {
                event.source && event.source.postMessage({
                    type: 'traceContext',
                    fanDevice: { platform: 'soul', version: fp.soulRuntime.soulVersion }
                }, '*');
            }
        } catch (e) {}
    });
};
```

---

### 4.4 任务主调度与 UI 界面联动 (`libs/KunScan.py`)

1. **合法模式集合更新**：
   - 将 `if scanMode not in {"wechat", "browser", "qq"}:` 统一扩充为：
     `if scanMode not in {"wechat", "browser", "qq", "soul"}:`
2. **下拉选单初始化 (`initUi`)**：
   ```python
   self.scanModeComboBox.addItem("微信模式", "wechat")
   self.scanModeComboBox.addItem("浏览器模式", "browser")
   self.scanModeComboBox.addItem("QQ模式", "qq")
   self.scanModeComboBox.addItem("Soul模式", "soul")  # 新增
   ```
3. **简易模式下拉选单联动**：
   在 `simpleScanModeComboBox` 中同步追加 `Soul模式`。
4. **ToolTip 补充**：
   文案更新为：`"选择访问模式：微信、浏览器、QQ 或 Soul。"`

---

## 五、实施步骤与甘特图

```mermaid
flowchart TD
    T1["任务 1: 数据清洗与设备池生成<br>(编写 import_soul_devices.py + 更新 DeviceDataDecode.json)"] --> T2["任务 2: 核心设备配置库改造<br>(libs/device_config.py + libs/device_manager.py)"]
    T2 --> T3["任务 3: 指纹伪装与反检测注入<br>(libs/Ruln.py 增加 exposeSoulRuntime)"]
    T3 --> T4["任务 4: KunScan 任务主流程与 UI 适配<br>(libs/KunScan.py + ui/GUI.py)"]
    T4 --> T5["任务 5: 单元测试与回归覆盖<br>(tests/test_soul_mode.py)"]
    T5 --> T6["任务 6: 联调验证与版本发布"]
```

### 任务细分与执行计划

| 阶段 | 序号 | 任务内容 | 交付物 |
|------|------|---------|--------|
| **Phase 1: 数据与设备池** | 1.1 | 编写 `scripts/import_soul_devices.py`，解析 `/Users/crymang/Downloads/访问日志_20261019_225254.csv` | 导入清洗脚本 |
| | 1.2 | 生成去重的 Android (300台) 和 iPhone (150台) Soul 设备池 | `docs/realData/soul_devices.json` |
| | 1.3 | 合并入根目录与 `js/` 目录下的 `DeviceDataDecode.json` | 更新后的 `DeviceDataDecode.json` |
| **Phase 2: 核心库支持** | 2.1 | 修改 `libs/device_config.py`：追加 `soul` 模式、`is_soul_user_agent`、`_replace_net_type` | 代码补丁 |
| | 2.2 | 修改 `libs/device_manager.py`：扩展 `DeviceMode` 枚举与 `_MODE_LABELS` | 代码补丁 |
| **Phase 3: 指纹伪装** | 3.1 | 修改 `libs/Ruln.py`：`build_fingerprint_profile` 增加 `soulRuntime` | 指纹构建逻辑 |
| | 3.2 | 修改 `libs/Ruln.py`：增加 `exposeSoulRuntime()` JS 桥接与 postMessage 事件响应 | 反检测脚本 |
| **Phase 4: 任务与UI联动** | 4.1 | 修改 `libs/KunScan.py`：允许 `"soul"` 模式通过参数校验并分发设备 | 主执行流补丁 |
| | 4.2 | 修改 `libs/KunScan.py` & `ui/GUI.py`：下拉列表增设“Soul模式”并与配置联动 | UI 交互 |
| | 4.3 | 更新 `setting.ini` 默认字段说明，更新 `config/configs.py` 版本说明 | 配置更新 |
| **Phase 5: 测试与验证** | 5.1 | 编写 `tests/test_soul_mode.py`：测试模式切换、设备抽取、网络类型替换 | 自动化测试用例 |
| | 5.2 | 使用长效代理对目标页面（`http://17m.my` / `59w.my`）进行测试访问，验证落地页是否正常放行且无 wrongApp 报错 | 联调报告 |

---

## 六、风险评估与防范措施

1. **落地页卡片渠道限制 (`cardType`)**：
   - *风险*：此前逆向分析表明部分落地页只允许特定渠道打开。如果卡片设置了仅微信（cardType=3/4）或仅QQ（cardType=5），使用 Soul 访问会触发 `wrongApp` 弹窗。
   - *对策*：Soul 渠道链接在后台配置通常对应 cardType=1（通用）或专属 Soul 配置；KunScan 在命中该类错误时可给出明确日志提示。
2. **鼎象 (DingXiang) 设备指纹关联**：
   - *风险*：`constid-js` 会扫描真实硬件画布。如果 Android 伪装 UA 与底层 Chromium 特征冲突可能被标记异常。
   - *对策*：Android Soul 设备池全部绑定合规移动端 WebGL 渲染器，配合 `Ruln.py` 的 Canvas/WebGL/Audio 噪声加扰，确保独立设备 ID。
3. **网络类型切换一致性**：
   - *风险*：若 UA 标明为 `WIFI` 但连接类型上报为 `4G`，可能引起特征冲突。
   - *对策*：在 `_replace_net_type` 中严格联动 Playwright `NetworkInformation` 接口，确保 UA、`navigator.connection` 与代理类型三者同步。

---

## 七、下一步行动

本开发计划书编写完毕后，将按如下顺序执行：
1. 请确认该计划书无误；
2. 启动 **Phase 1**，运行设备清洗脚本将 5000 条 CSV 转化为标准设备池并注入 `DeviceDataDecode.json`；
3. 依次实施 **Phase 2 ~ Phase 5**。
