# 浏览器环境与全维度设备指纹探针服务（Probe Service）实现方案计划书

> **计划编号**：PLAN-20261020-FINGERPRINT-PROBE  
> **服务定位**：KunKun 前置研究基座服务（为新增各类 APP 内嵌浏览器与定制环境提供真实数据采集与指纹基线）  
> **技术选型**：FastAPI (Python 3.12) + Uvicorn + SQLite + 原生高性能 JS 探测探针  
> **子目录路径**：`probe_service/`  
> **编写时间**：2026-10-20  

---

## 一、项目愿景与定位

在为 KunKun 增加新的访问模式（如已支持的微信、QQ、浏览器、Soul，以及未来规划的抖音、小红书、快手、微博、钉钉、支付宝等）时，最关键的前置工作是**掌握真实宿主 APP 内嵌 Webview 与真机硬件的绝对基线（Ground Truth）**。

当前由于缺乏标准化的真实环境探测工具，逆向与适配往往依赖第三方抓包或零散日志，容易遗漏：
1. **宿主 APP 特有 JSBridge 与全局变量**（如 `window.SoulApp`、`window.WeixinJSBridge`、`window.mqq`、`__ENTRY_FAN_DEVICE__`）。
2. **底层内核差异**（如腾讯 TBS X5 内核特有参数、WebKit 与 Blink 的报错堆栈格式区别）。
3. **硬件级微指纹**（Canvas 2D 文本像素哈希、WebGL 参数上限、WebGL 扩展集、Audio 动态压缩器输出）。
4. **移动端特有属性**（Battery API、`window.orientation`、Touch 事件、Client Hints、网络类型标识）。

为此，本项目将在工程中构建一个独立的子目录项目 `probe_service/`，作为**全维度设备指纹与浏览器环境探测测试服务**。使用目标真机或特定 APP 访问该服务，即可秒级萃取包含数百项维度的真实环境快照，并提供一键导出为 KunKun 设备池格式以及仿真差异比对能力。

---

## 二、采集维度与指标规范

探针将从 9 大层级进行全景式探测与采集：

```mermaid
flowchart TD
    A["访客访问 Probe 探针"] --> B["Layer 1: HTTP 请求头与 Client Hints"]
    A --> C["Layer 2: Navigator 属性与硬件并发"]
    A --> D["Layer 3: 屏幕/视口与方向系统"]
    A --> E["Layer 4: WebGL 1.0/2.0 参数与扩展"]
    A --> F["Layer 5: Canvas 2D 渲染与文字测量"]
    A --> G["Layer 6: Web Audio 声卡音频指纹"]
    A --> H["Layer 7: 宿主 APP JSBridge 与全局差异"]
    A --> I["Layer 8: 移动端特性 Battery/Touch/Network"]
    A --> J["Layer 9: 自动化/反爬特征与引擎特征"]
    
    B & C & D & E & F & G & H & I & J --> K["上传至 /api/probe/collect"]
    K --> L["SQLite 数据库持久化"]
    L --> M["Web Dashboard 实时查看"]
    L --> N["与 KunKun Ruln.py 仿真指纹做差异比对 (Diff)"]
    L --> O["一键导出为 DeviceDataDecode.json 标准格式"]
```

### 详细指标矩阵

| 探测层级 | 核心指标与采集内容 | 作用与 KunKun 对接价值 |
|---------|-------------------|----------------------|
| **1. HTTP 协议层** | `User-Agent`、`Accept-*`、`Sec-CH-UA` 系列、`X-Requested-With`、远端 IP/端口、HTTP 协议版本 (h1/h2/h3) | 确定 App 包名来源（如 `cn.soulapp.android`）、客户端提示与真实网络协议特征 |
| **2. Navigator 核心** | `platform`、`appVersion`、`vendor`、`hardwareConcurrency`、`deviceMemory`、`languages`、`maxTouchPoints`、`webdriver` | 直接提供 KunKun 设备池所需的核心系统配置 |
| **3. 屏幕与视口** | `screen.width/height`、`availWidth/availHeight`、`colorDepth`、`devicePixelRatio`、`orientation`、`visualViewport` | 真实手机逻辑像素尺寸与缩放比 |
| **4. WebGL 图形管线** | `UNMASKED_VENDOR`、`UNMASKED_RENDERER`、`MAX_TEXTURE_SIZE`、`glslVersion`、`getSupportedExtensions` (全量枚举)、精度范围 | 还原真实 GPU 型号（如 Adreno 740、Mali-G720、Apple GPU），消除 Canvas 伪造破绽 |
| **5. Canvas 2D 指纹** | 复合文字（含复杂 Emoji、彩虹渐变、几何形变、阴影）渲染生成的 Base64 哈希与 CRC32、`measureText` 尺寸 | 建立真实设备的 Canvas 散列特征基准库 |
| **6. Web Audio 音频** | `OfflineAudioContext` 渲染峰值频段、动态压缩器（DynamicsCompressor）处理结果哈希、`sampleRate` | 声卡与系统混音器特征基准 |
| **7. 宿主 APP 桥接** | 探测 `WeixinJSBridge`、`mqq`、`qbrowser`、`SoulApp`、`ToutiaoJSBridge`、`RedBookJSBridge`、`AlipayJSBridge` 等，并遍历 `window` 键名比对默认全局对象差异 | **识别新增 App 浏览器的核心依据**，找出目标 App 独有注入属性 |
| **8. 移动端/外设特性** | `navigator.getBattery()`、`navigator.connection` (`effectiveType`、`rtt`、`downlink`)、`ontouchstart`、`orientationchange` | 补全 KunKun 移动端仿真完整度，防止风控脚本探测缺失值 |
| **9. 引擎特征与反爬** | 错误堆栈特征（V8/SpiderMonkey/JSC）、`Function.prototype.toString` 原生性、自动化注入变量探测 | 确保 KunKun 模拟环境在目标 App 中不被识别为 Headless/自动化工具 |

---

## 三、系统架构与技术选型

### 3.1 为什么选择 FastAPI？
1. **工程同构与生态复用**：KunKun 项目核心基于 Python 3.12，`fastapi` 和 `uvicorn` 已内置在 `pyproject.toml` 依赖中，无需额外安装或配置 Rust 交叉编译环境。
2. **极速启动与开箱即用**：FastAPI 提供异步并发性能，轻量 SQLite 驱动即可承受并发采样，`python probe_service/run.py` 即可在局域网启动。
3. **原生数据契约**：Pydantic v2 提供强类型校验，方便直接对接并校验 KunKun 设备模型。

### 3.2 子目录模块组织结构

```
probe_service/
├── __init__.py
├── README.md               # 模块说明与快速启动指南
├── run.py                  # 一键启动脚本（支持 --host, --port, --reload）
├── config.py               # 服务端口、存储目录、数据模型配置
├── main.py                 # FastAPI 应用入口与静态资源托管
├── models.py               # 探测载荷 Pydantic 数据规范
├── storage.py              # SQLite 数据库持久化存储与历史查询
├── exporter.py             # 样本转换为 KunKun DeviceDataDecode 设备池格式
├── comparator.py           # 真实设备指纹 vs KunKun 仿真指纹差异诊断引擎
├── static/                 # 前端探针与管理看板
│   ├── index.html          # 移动端自适应探针页面（真机/App 打开即自动探测上传）
│   ├── dashboard.html      # 指纹分析与管理控制台（查看记录、比对 Diff、导出设备）
│   ├── js/
│   │   ├── probe.js        # 核心全景探测探针逻辑 (原生 JS，无第三方依赖)
│   │   └── dashboard.js    # 看板交互、Diff 渲染与导出逻辑
│   └── css/
│       └── style.css       # 现代精致暗黑模式 UI 样式
└── tests/
    ├── __init__.py
    └── test_probe_api.py   # 接口与数据导出单元测试
```

---

## 四、核心流程设计

### 4.1 探针采集流程
1. 目标移动端在微信、Soul、QQ、浏览器或待接入的新 App 内打开探针 URL（如 `http://192.168.x.x:8088/` 或内网穿透域名）。
2. `probe.js` 自动分阶段并行执行：
   - 同步执行：收集 Navigator、Screen、Window、Touch、CSS 媒体查询。
   - 异步微任务：执行 WebGL 1/2 参数提取与扩展遍历。
   - 异步渲染：离屏绘制 Canvas 2D 复合图像，提取 SHA256 / CRC32。
   - 离线音频计算：创建 `OfflineAudioContext`，绘制动态音频特征。
   - 宿主 Bridge 探测：扫描已知 App 桥接并触发各 Ready 事件探测。
   - 异步 API：读取 Battery 状态、Client Hints、网络连接信息。
3. 将采集到的完整 JSON 通过 `POST /api/probe/collect` 提交至后端。
4. 后端补充服务端视角信息（客户端 IP、真实 HTTP Headers、TLS 协议等），写入 SQLite 数据库。
5. 前端探针页展示采集完成态与设备简报。

### 4.2 KunKun 设备池导出流程
1. 在管理后台（`http://localhost:8088/dashboard`）选中一条或多条采集到的真实样本。
2. 点击 **“导出为 KunKun 设备格式”**。
3. `exporter.py` 自动映射：
   - `userAgent` → 真实 UA
   - `platform` → Linux aarch64 / iPhone
   - `system` → Android / iOS
   - `vendor` / `renderer` → 真实 WebGL 渲染器
   - `width` / `height` / `pixelRatio` → 屏幕物理分辨率与倍率
   - `version` → 提取大版本号
4. 支持直接下载为 JSON 或一键追加/合并到 KunKun 本地 `DeviceDataDecode.json` 中。

### 4.3 差异诊断流程 (Fingerprint Comparator)
1. 选取一条真机采集的样本。
2. 选择 KunKun 当前的某个仿真模式（如 `wechat` / `qq` / `soul`）。
3. 比对引擎逐项对比：
   - UA 标识是否存在差异
   - 关键对象是否遗漏（如目标 App 注入了特有全局变量但 KunKun 未模拟）
   - WebGL 限制参数是否异常
   - 屏幕像素比与屏幕可用尺寸是否合理
4. 输出诊断评分与补全建议（直接生成待加入 `libs/Ruln.py` 的注入脚本代码草稿）。

---

## 五、实施步骤与路线图

| 步骤 | 内容 | 预期交付物 |
|------|------|-----------|
| **Step 1** | 构建 `probe_service/` 基础框架、`config.py` 与 `models.py` | 统一数据契约 |
| **Step 2** | 编写 `storage.py` SQLite 存储引擎与数据库迁移 | 样本持久化层 |
| **Step 3** | 开发原生探测探针 `probe.js`，实现全部 9 大层级探测 | 客户端探针核心 |
| **Step 4** | 构建探针页面 `index.html` 与响应式样式 `style.css` | 访客端采集界面 |
| **Step 5** | 实现 `exporter.py`（转 KunKun 格式）与 `comparator.py`（环境比对诊断） | 赋能与导出工具 |
| **Step 6** | 构建管理仪表盘 `dashboard.html` 与 `dashboard.js` | 后台管理控制台 |
| **Step 7** | 编写服务端接口测试 `test_probe_api.py`，并在本地验证通过 | 测试与质量保障 |

---

## 六、下一步交付

本方案确认后，将直接在项目根目录下创建完整的 `probe_service/` 模块代码，交付可立即执行的独立子服务。
