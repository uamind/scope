# 顶象（DingXiang）对齐版设备指纹探针与反风控全维度探测系统开发计划书

> **项目名称**：KunKun 全维度设备指纹探针服务（顶象 DingXiang 对齐升级版）  
> **版本**：v2.0-dingxiang-aligned  
> **编写日期**：2026-10-20  
> **关联目标**：对标顶象 `constid-js` / `udid/c1` 商业级风控采集器，全量补齐缺失维度，为 17m.my 及后续新增 Soul/微信/QQ 仿真模式提供精准对齐与反风控测试支撑。

---

## 一、 现状复盘与痛点分析

在针对 `http://17m.my` 的深度抓包与逆向分析中，目标站点在进入核心交互前，通过外部 CDN 强行加载了顶象设备指纹 SDK：
```html
<script src="https://cdn.dingxiang-inc.com/ctu-group/constid-js/index.js" async defer></script>
```
并在访问上报接口（`POST /work/api/portal/v`）中携带 `dxToken`。

### 当前探针（v1.0）与顶象采集器的差距
虽然我们在 v1.0 中已经完整实现了底层硬件级渲染管线（WebGL 1/2 30+ 参数、Vendor/Renderer、Canvas 2D SHA-256、AudioContext 压缩特征）以及宿主 App（Soul/WeChat/QQ）的深度识别，但针对顶象这类**商业级对抗型风控**，依然存在 6 大关键盲区：
1. **时区与国际化（Intl Consistency）缺失**：顶象会严格校验 `Intl.timeZone`、`getTimezoneOffset()` 与出口 IP 属地的逻辑一致性。
2. **多仓存储与持久化状态缺失**：顶象依赖 `localStorage`、`sessionStorage`、`indexedDB`、`caches` 评估设备隐私防护等级与多仓硬 ID 标记。
3. **WebRTC 内网链路嗅探缺失**：顶象通过 `RTCPeerConnection` 探测真实内网候选 IP、网卡接口及 mDNS 行为。
4. **原生函数防篡改与 Hook 深度检测缺失**：顶象最致命的杀招是检测 `Function.prototype.toString`、`Object.getOwnPropertyDescriptor` 与原型链劫持，专门识别指纹伪造和补环境痕迹。
5. **内核级特有对象与上下文（Blink/WebKit Quirks）缺失**：`window.chrome` 内部结构、`performance.memory`、`CSS.supports` 特性开关。
6. **顶象专属 Token / 实例探测缺失**：未能直接捕获当前环境是否成功生成顶象 `_constid_token` / `dxToken`。

---

## 二、 升级总体目标

1. **维度 100% 对齐**：探针采集维度全面覆盖顶象 `constid-js` 所有公开与反编译出来的特征点。
2. **防篡改与仿真度体检**：探针不仅能采集真机，更能作为“拟合体检仪”，一键检测 KunKun 注入的指纹是否存在被顶象一眼识破的 Hook/Proxy 痕迹。
3. **顶象 Token 实时透传**：在真机或内嵌环境中打开探针时，自动探测并抓取顶象 SDK 下发的 `dxToken`，实时验证当前环境能否骗过顶象风控并产出合法 Token。
4. **无缝对接 KunKun 仿真与设备池**：将新维度整合进 `libs.Ruln.build_fingerprint_profile` 与 `DeviceDataDecode.json`。

---

## 三、 补全维度技术规格定义

### 维度 1：时区与国际化环境 (Intl & Locale)
- `timezone`: `Intl.DateTimeFormat().resolvedOptions().timeZone`（如 `Asia/Shanghai`）
- `timezoneOffset`: `new Date().getTimezoneOffset()`（如 `-480`）
- `locale`: `Intl.DateTimeFormat().resolvedOptions().locale`
- `calendar`: `Intl.DateTimeFormat().resolvedOptions().calendar`
- `numberFormat`: `new Intl.NumberFormat().format(1000.5)`（验证数字分隔符）

### 维度 2：多仓本地存储与沙盒 (Multi-Storage)
- `localStorage`: 支持状态、实际读写测试（写入-读取-移除测试）
- `sessionStorage`: 支持状态与读写测试
- `indexedDB`: 是否支持且可用（`'indexedDB' in window`）
- `cacheStorage`: 是否支持 Cache API（`'caches' in window`）
- `openDatabase`: WebSQL 支持情况（`'openDatabase' in window`）
- `serviceWorker`: `'serviceWorker' in navigator`
- `sharedWorker`: `'SharedWorker' in window`

### 维度 3：WebRTC 候选网络链路嗅探 (WebRTC Leak)
- `supported`: `'RTCPeerConnection' in window || 'webkitRTCPeerConnection' in window`
- `iceCandidates`: 创建临时 PeerConnection，在 800ms 内异步捕获 ICE 候选信息（过滤或提取内网 IP/mDNS 域名、协议、候选类型如 host/srflx）
- 超时保护：绝不因 WebRTC 监听超时阻塞整体探针上报

### 维度 4：原生函数防篡改与 Hook 深度检测 (Anti-Tamper)
- `functionToStringIntegrity`: 校验 `Function.prototype.toString.toString()` 是否等于 `'function toString() { [native code] }'`
- `nativeChecks`:
  - `HTMLCanvasElement.prototype.toDataURL.toString()`
  - `AudioContext.prototype.createOscillator.toString()`
  - 校验是否包含 `[native code]` 且没有自定义闭包包装
- `propertyDescriptorCheck`:
  - 检查 `Object.getOwnPropertyDescriptor(navigator, 'webdriver')`
  - 真实原生环境下，`webdriver` 属性定义在 `Navigator.prototype` 上，如果直接在 `navigator` 实例上被 `Object.defineProperty` 定义，判定为高危注入伪造！
- `cdcVariables`: 扫描 `window` 与 `document` 是否包含 `$cdc_`、`cdc_` 开头变量（Selenium / ChromeDriver 特征）

### 维度 5：内核特有全局对象与运行上下文 (Blink Quirks & Context)
- `chromeObject`:
  - `hasChrome`: `typeof window.chrome !== 'undefined'`
  - `hasRuntime`: `!!(window.chrome && window.chrome.runtime)`
  - `hasLoadTimes`: `typeof (window.chrome && window.chrome.loadTimes) === 'function'`
  - `hasCsi`: `typeof (window.chrome && window.chrome.csi) === 'function'`
- `iframeContext`: `window.self !== window.top`（页面是否在 iframe 中）
- `historyLength`: `window.history.length`
- `documentCompatMode`: `document.compatMode`
- `cssSupports`:
  - `backdropFilter`: `CSS.supports('backdrop-filter', 'blur(10px)')`
  - `webkitOverflowScrolling`: `CSS.supports('-webkit-overflow-scrolling', 'touch')`
- `performanceMemory`: Blink 内核特有 `performance.memory`（`jsHeapSizeLimit`, `totalJSHeapSize`）

### 维度 6：顶象（DingXiang）专属探测与 Token 捕获 (DingXiang Artifacts)
- `hasDingXiangScript`: 遍历当前页面 `<script>` 标签，检查是否引入包含 `dingxiang-inc.com` 或 `constid-js` 的脚本
- `dxToken`: 读取当前环境已生成的 `window._constid_token || window.dxToken || (window._dx && window._dx.token) || null`
- `hasDxGlobal`: `typeof window._dx !== 'undefined'`
- `hasConstId`: `typeof window.ConstID !== 'undefined' || typeof window._constid !== 'undefined'`

---

## 四、 实施路线图

1. **模型升级 (`models.py`)**：扩展 Pydantic 规范，增加 `intl`、`storage`、`webrtc`、`antiTamper`、`blinkQuirks`、`dingxiang`。
2. **探针采集升级 (`probe.js`)**：编写 6 大安全采集函数，包含异步超时处理与防崩降级。
3. **对比诊断引擎扩展 (`comparator.py`)**：将时区与防篡改纳入逼真度权重评估。
4. **前端交互界面升级 (`index.html`, `dashboard.html`, `dashboard.js`, `style.css`)**：增加顶象捕获卡片与防篡改指示器。
5. **单元测试与回归**：测试全部新增维度与错误处理。
