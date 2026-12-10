# KunKun 设备指纹与浏览器环境探测测试服务 (Probe Service)

> 本子项目为 KunKun 自动化框架的前置独立测试服务，用于获取全维度真机设备指纹、浏览器内核环境、User-Agent 以及各类宿主 APP（微信、QQ、Soul、抖音、小红书等）特有的原生 JSBridge 注入对象。本服务为后续新增与校准不同种类内嵌 Webview 仿真模式提供第一手的真实基准数据。

---

## 一、核心特性与 9 大探测层级

探针客户端脚本（`static/js/probe.js`）运行于真实手机或桌面浏览器环境中，全自动采集以下 9 大维度共计 50+ 项指纹特征：

1. **核心导航与环境 (Navigator & Client Hints)**:
   - `userAgent`, `appVersion`, `platform`, `vendor`, `hardwareConcurrency` (CPU 核心数), `deviceMemory`, `maxTouchPoints`, `cookieEnabled`, `languages`
   - Client Hints 高熵信息：`architecture`, `bitness`, `model`, `platformVersion`, `fullVersionList`
2. **屏幕与物理视口 (Screen & Viewport)**:
   - 物理宽高 `screen.width/height`、可用视口 `availWidth/availHeight`、设备像素比 `devicePixelRatio`、色彩深度 `colorDepth`、屏幕旋转角度 `orientation`
3. **WebGL 图形渲染管线 (WebGL 1.0 & 2.0)**:
   - 真实显卡硬件解掩码：`UNMASKED_VENDOR_WEBGL` 与 `UNMASKED_RENDERER_WEBGL`
   - 30+ 项图形参数限制 (`MAX_TEXTURE_SIZE`, `MAX_VIEWPORT_DIMS`, `MAX_VERTEX_UNIFORM_VECTORS` 等)
   - 支持的扩展列表 `getSupportedExtensions()` 与着色器精度
4. **Canvas 2D 复合图像指纹**:
   - 离屏渲染特定 Emoji 表情（`🚀 🐱‍👤`）、多重渐变色带与复合几何图形，生成 SHA-256 哈希
   - 文本排版度量 `measureText`
5. **Web Audio 声卡硬件指纹**:
   - 基于 `OfflineAudioContext` 经由音频动力学压缩器（DynamicsCompressor）处理特定频率三角波
   - 对 4500~5000 采样区间执行高精度特征求和与哈希生成
6. **宿主 APP 原生桥接对象探测 (JSBridge)**:
   - **Soul App 专属**: `window.SoulApp`, `window.soulBegin`, `window.SoulClient`, `window.__ENTRY_FAN_DEVICE__`, `window.__OUTER_UA__`, `window.soulJSBridge`, `window.soul_native`
   - **微信 (WeChat)**: `window.WeixinJSBridge`, `window.__wxjs_environment`, `window.wx`
   - **手机 QQ**: `window.mqq`, `window.qbrowser`, `window.TencentGdt`
   - **抖音 / 今日头条**: `window.ToutiaoJSBridge`, `window.bytedance`, `window.tt`
   - **小红书**: `window.RedBookJSBridge`, `window.xhs`
   - **支付宝**: `window.AlipayJSBridge`
   - **iOS WebKit MessageHandlers 枚举**
7. **移动端传感器与电池状态 (Mobile & Sensors)**:
   - 电池电量、充电状态、充电预估时长 (`getBattery`)
   - 网络连接类型与估测下行带宽 (`connection.effectiveType`, `downlink`, `rtt`)
   - 触摸事件支持与多点触控点数
   - 陀螺仪与加速度计支持 (`DeviceOrientationEvent`, `DeviceMotionEvent`)
8. **自动化与反爬痕迹检测 (Automation Detection)**:
   - `navigator.webdriver`, `window.callPhantom`, `window.__nightmare`, `window.domAutomation`, `window.__selenium_evaluate`, `HeadlessChrome` 痕迹
9. **系统字体与音视频外设 (Fonts & MediaDevices)**:
   - 基于 Canvas 字符回退宽度检测系统内置中英文字体（PingFang SC, Hiragino Sans GB, Microsoft YaHei, Helvetica Neue 等）
   - 麦克风与摄像头外设数量枚举
10. **时区与国际化环境 (Intl & Timezone)**:
   - `Intl.DateTimeFormat().resolvedOptions().timeZone`（时区名如 `Asia/Shanghai`）、`getTimezoneOffset()`、系统区域语言与数字格式化
11. **多仓本地存储与沙盒持久化 (Multi-Storage)**:
   - `localStorage`、`sessionStorage` 真实读写测试、`indexedDB`、`openDatabase` (WebSQL)、`cacheStorage`、`serviceWorker`、`sharedWorker`
12. **WebRTC 内网链路与候选地址嗅探 (WebRTC Leak)**:
   - `RTCPeerConnection` 异步探测 ICE 候选（内网 host/srflx IP 与协议），带 800ms 强制超时安全保护
13. **原生函数防篡改与 Hook 深度检测 (Anti-Tamper & Prototype Integrity)**:
   - `Function.prototype.toString.toString()` 完整度、核心 API（`toDataURL`, `getParameter`, `createOscillator`）原生代码 `[native code]` 校验、`Object.getOwnPropertyDescriptor` 原型链注入检测、ChromeDriver `cdc_` 变量扫描
14. **Blink / WebKit 内核特有全局对象与上下文 (Blink Quirks & Context)**:
   - `window.chrome` 详细子属性（`runtime`, `csi`, `loadTimes`）、`CSS.supports` 特性开关、`performance.memory`、iframe 嵌套检测
15. **顶象 (DingXiang) 专有探测与 Token 捕获 (针对 17m.my 等站点)**:
   - 探测页面中是否加载 `ctu-group/constid-js` 脚本、自动捕获并回传 `window._constid_token` / `dxToken` 及 `_dx` 实例状态

---

## 二、目录结构

```text
probe_service/
├── __init__.py
├── config.py              # 配置：端口(默认 8088)、数据库路径、KunKun 设备配置路径
├── models.py              # Pydantic 数据模型定义 (ProbePayload, CompareRequest, ExportRequest 等)
├── storage.py             # SQLite 持久化引擎 (自动建表、列表分页、条件过滤、概览统计)
├── comparator.py          # 真实设备指纹与 KunKun build_fingerprint_profile 对比诊断引擎
├── exporter.py            # 转换为 KunKun DeviceDataDecode.json 规范格式并一键合并追加
├── main.py                # FastAPI 主应用 (API 路由、跨域支持、静态托管)
├── run.py                 # 独立启动器 (自动获取局域网 IP 与格式化打印控制台横幅)
├── static/
│   ├── index.html         # 移动端自适应真机指纹采集前端
│   ├── dashboard.html     # 指纹样本综合管理控制看板
│   ├── css/
│   │   └── style.css      # 科技感暗色主题样式
│   └── js/
│       ├── probe.js       # 全量 9 层指纹采集客户端脚本
│       └── dashboard.js   # 看板交互控制、差异比对展示、一键导出脚本
├── data/                  # SQLite 数据库持久化目录 (probe_samples.db)
└── tests/
    └── test_probe_api.py  # 全流程 API 自动化测试用例
```

---

## 三、快速开始

### 1. 启动探针测试服务

确保处于项目虚拟环境：
```bash
.venv/bin/python probe_service/run.py
```
启动后终端将打印访问链接：
```text
==================================================================
 🚀 KunKun 设备指纹与浏览器环境探针服务 (Probe Service)
==================================================================
 • 本地采集页面 : http://localhost:8088/
 • 手机真机页面 : http://192.168.x.x:8088/
 • 控制看板管理 : http://localhost:8088/dashboard
 • 接口在线文档 : http://localhost:8088/docs
------------------------------------------------------------------
 💡 提示：在手机微信、Soul、QQ、抖音等 App 内发送并打开手机真机链接，
    即可全自动采集真实内嵌 Webview 特征与 JSBridge 注入对象！
==================================================================
```

### 2. 真机环境采集

1. **局域网连通**：确保手机与运行探针服务的电脑处于同一局域网（或使用内网穿透 / 代理工具）。
2. **在目标 APP 内点开**：
   - **测试 Soul 模式**：将 `http://192.168.x.x:8088/` 发送至 Soul 私聊窗口或动态评论中，点击链接使用 Soul 内置浏览器打开。
   - **测试微信模式**：将链接发送到微信“文件传输助手”或任意聊天窗口，点击打开。
   - **测试手机 QQ 模式**：发送到 QQ “我的电脑”或好友聊天窗口打开。
   - **测试普通浏览器模式**：在 iPhone Safari 或 Android 原生 Chrome / 系统浏览器中直接打开。
3. **全自动秒级采集**：
   - 页面打开后自动执行采集流程（约 0.5~1 秒），完成后实时显示 GPU 显卡型号、真实分辨率、宿主 App 识别结果，并生成入库样本号（如 `#1`）。

### 3. 打开控制面板进行管理与对比

访问 `http://localhost:8088/dashboard`：
- **查看概览**：实时统计样本总数、Soul 样本占比、腾讯系占比、移动端机型比例。
- **筛选列表**：支持按宿主应用（Soul/WeChat/QQ/Douyin/Browser）与系统（iOS/Android）分类查看。
- **查看详情**：点击 **[🔍 详情]** 可查阅完整的 9 层 JSON 原始 Payload。
- **对比诊断**：点击 **[⚖️ 对比]**，系统将调用 KunKun 真实指纹引擎 `libs.Ruln.build_fingerprint_profile` 对比该样本，输出拟合度得分、关键差异字段以及优化建议。
- **一键合并至 KunKun**：点击 **[📥 批量导出到 KunKun]** 或单条 **[📤 导出]**，勾选直接合并追加，系统自动将采集到的真机参数去重写入 `DeviceDataDecode.json`，KunKun 任务运行时即可随机调度该真实设备配置！

---

## 四、API 接口清单

| 方法 | 接口路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/` | 移动端自适应采集首页 |
| `GET` | `/dashboard` | 样本控制看板页面 |
| `POST` | `/api/probe/collect` | 客户端指纹全量上报入库 |
| `GET` | `/api/probe/samples` | 分页与条件筛选样本列表 |
| `GET` | `/api/probe/samples/{id}` | 查询单条样本完整 9 层 Payload |
| `DELETE` | `/api/probe/samples/{id}` | 删除指定样本数据 |
| `GET` | `/api/probe/stats` | 统计指标（总量、渠道、平台分布） |
| `POST` | `/api/probe/compare` | 与 KunKun 仿真指纹进行拟合度对比诊断 |
| `POST` | `/api/probe/export` | 导出为 KunKun 标准格式或直接追加合并 |
| `GET` | `/api/probe/health` | 服务健康检查 |

---

## 五、单元测试

运行探针服务的专属测试套件：
```bash
.venv/bin/pytest probe_service/tests/test_probe_api.py -v
```
测试覆盖健康检查、静态文件交付、Soul/微信/Safari 上报、列表分页与过滤、仿真对比诊断、KunKun 导出及追加写入等所有核心场景。
