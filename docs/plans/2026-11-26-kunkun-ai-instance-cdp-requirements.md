# KunKun 设备实例 · AI/CDP 操控与操作可视化需求梳理

> 待评审 · 2026-11-26 · 基线 `2bbfd8f`（App 2.9.0 / Python 包 0.6.0 / API v1）。本文只梳理需求、契约口径与验收标准，不含实现代码。

**原始需求（用户原话）**

> 1.可以直接暴露出API来使用 个AI 并暴露出cdp接口每个单独的设备的实例 AI可以通过cdp进行操控浏览器
> 2.可以显示出操作的鼠标 like dsh-builtin-browser 这个插件一样

**一句话方案**：在现有「任务批跑」之外，新增第二种资源形态——**设备实例（Instance）**：一个设备 = 一个独立 Chrome 进程 + 独立指纹绑定 + 独立代理 + 独立资料目录，对外同时提供 **REST 管理面**、**标准 CDP 操控面**、**MCP 工具面**，并配一个「观察台」把 AI 的每一次点击/输入/滚动用**合成光标**实时画出来。

---

## 0. 结论速览

| 编号 | 需求 | 交付物 | 优先级 | 验收锚点 |
|---|---|---|---|---|
| R1 | 暴露 API 给 AI 使用，并按设备实例暴露 CDP | 实例管理 REST + 标准 CDP 端点 + MCP 工具 | P0 | AC-1 / AC-2 / AC-7 |
| R2 | 显示出操作的鼠标（对齐 dsh-builtin-browser） | 观察台实时画面 + 合成光标 + 动作时间线 | P0 | AC-3 / AC-4 |
| R3 | 多实例隔离、配额、回收 | 实例配额 + 设备锁 + TTL + 崩溃状态 | P0 | AC-5 / AC-6 / AC-9 |
| R4 | AI 开箱即用 | OpenAPI / tools.json / CDP 指南 / 新 skill | P1 | AC-11 |

**核心判断**

1. **实例是新资源，不是任务的别名**。任务 API、TaskSpec、结果最小集、设备库全部保持不变；实例独立建表、独立并发池、独立回收。
2. **CDP 端点必须由 KunKun 自己签发**。AI 拿到的是「实例级、带票据、带策略」的 CDP 地址，不是把 Chrome 的随机调试端口裸露到局域网。
3. **观察台的光标必须由中转层观测**。AI 直接连 Chrome 发 `Input.dispatchMouseEvent` 时，KunKun 的驱动层看不到；只有让 CDP 经过 KunKun 的中转，才能一边转发一边画光标、记动作、做审计。
4. **页面内注入与观察台合成是两种模式**。前者同 dsh-builtin-browser（有头窗口里人直接可见，但页面可检测）；后者只在 WebUI 画面里合成（零页面影响，适合指纹敏感场景）。默认前者用于演示、后者用于生产。

---

## 1. 需求解读

### 1.1 逐句拆解

| 原话片段 | 真实诉求 | 本次交付 | 本次不做 |
|---|---|---|---|
| 「可以直接暴露出 API 来使用」 | 外部 AI / 脚本不装 GUI、不读源码就能申请和使用设备浏览器；接口要 AI 可读（OpenAPI、tools.json、稳定错误码、最小结果集） | 实例 REST + OpenAPI + tools.json + 示例 | 内置对话式 Agent、LLM 编排器 |
| 「暴露出 CDP 接口每个单独的设备的实例」 | 每台设备一个独立浏览器进程；每个实例一个独立 CDP 端点；端点生命周期与实例绑定 | 每实例 ws + http 发现端点 + 票据鉴权 | 跨机器 / 公网 CDP 集群 |
| 「AI 可以通过 CDP 进行操控浏览器」 | 兼容 Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp 等标准客户端，AI 能导航、点击、输入、截图、取 DOM | 标准 CDP 1.3 透明转发 + 策略层 | 自定义私有协议 |
| 「显示出操作的鼠标」 | 人能看到 AI 此刻在页面哪个位置、做了什么动作，而不是只看日志 | 观察台画面 + 合成光标 + 涟漪 + 动作标签 + 时间线 | OS 级真实鼠标指针模拟 |
| 「like dsh-builtin-browser」 | 视觉与交互对齐：页内固定定位的箭头光标、点击涟漪、动作气泡、可开关 | 对齐其实现要点（见附录 B） | 直接复用其代码/依赖 |

### 1.2 两种解读与取舍

「使用 AI」有两种读法：

- **A. AI 作为调用方**（本次采纳）：KunKun 把浏览器能力暴露给外部 AI 客户端，AI 自己规划、自己点击。
- **B. KunKun 内置 AI**（本次不做）：产品内自带一个会自己规划任务的 Agent。

选 A 的理由：现有 API/MCP 已经是「AI 调用方」模型；需求第 2 句明确说「AI 通过 CDP 操控浏览器」，说明 AI 在外部。B 可以作为后续独立需求。

### 1.3 用户故事

| 编号 | 角色 | 故事 |
|---|---|---|
| US-1 | AI Agent 开发者 | 我用一次 HTTP 调用创建一台「Android 14 / 393×873 / 微信 UA」的设备实例，拿到 CDP 地址后直接用 Playwright 连接，像操作本地 Chrome 一样操作它。 |
| US-2 | 运营/审核人员 | 我在 WebUI 观察台里看到 AI 正在哪个按钮上点击、输入了什么（脱敏）、滚动到哪，必要时接管。 |
| US-3 | 指纹业务方 | 实例的 UA、视口、GPU、时区、代理与任务跑出来的完全一致；AI 无论怎么点，都不会把指纹改掉。 |
| US-4 | 自动化工程师 | 我在配额内起多台不同设备的实例并行跑脚本，互不串 cookie、互不抢代理；跑完自动回收。 |

---

## 2. 现状基线

### 2.1 已经具备

| 能力 | 现状 | 代码锚点 |
|---|---|---|
| 对外 API | FastAPI，`/api/v1`，Bearer/X-API-Key，scopes，统一信封，SSE，审计 | [api_service/README.md](../../api_service/README.md) |
| 任务模型 | preview / create / get / events / results / cancel，异步队列，单 worker | [api_service/routers/tasks.py](../../api_service/routers/tasks.py) |
| MCP | stdio，10 个 `kunkun_*` 工具，JSON-RPC 最小实现 | [api_service/mcp_server.py](../../api_service/mcp_server.py)、[api_service/tools.py](../../api_service/tools.py) |
| 浏览器驱动 | `open_session()` 抽象；nodriver（Chromium/CDP）+ Playwright（Firefox/回滚） | [libs/browser_driver/__init__.py](../../libs/browser_driver/__init__.py#L170-L260) |
| 启动参数 | `LaunchOptions`：headless / proxy / viewport / UA / device_record / user_data_dir / timeout | [libs/browser_driver/options.py](../../libs/browser_driver/options.py#L341-L381) |
| CDP 地址可得 | nodriver `Browser.websocket_url` 暴露浏览器级 ws；被 `NodriverDriver._browser` 持有（私有字段） | [libs/browser_driver/nodriver_backend.py](../../libs/browser_driver/nodriver_backend.py#L2972-L2995) |
| 设备库 | 692 机型 / 969 变体，按模式×平台分组，含 UA/屏幕/GPU/像素比 | [libs/spec_registry.py](../../libs/spec_registry.py)、[js/DeviceDataDecode.json](../../js/DeviceDataDecode.json) |
| WebUI | 5 个视图：run / tasks / devices / proxies / settings；SSE 客户端支持断线续传 | [ui_web/js/router.js](../../ui_web/js/router.js)、[ui_web/js/sse.js](../../ui_web/js/sse.js) |
| 设计令牌 | 颜色/圆角/字号单一来源，QSS 与 CSS 均由脚本生成 | [design/tokens.json](../../design/tokens.json) |

### 2.2 缺口

| 缺口 | 影响 |
|---|---|
| 没有「实例」概念 | 每次任务起一个临时浏览器，跑完即关；AI 拿不到可持续操作的同一页面状态 |
| 没有对外 CDP 端点 | 浏览器调试端口是随机内部端口，既没暴露也没鉴权 |
| 没有实时画面 | WebUI 只有任务状态与产物截图，看不到过程 |
| 没有光标可视化 | AI 的点击在人看来是「页面自己动了」 |
| 没有实例级配额/租约 | 多 AI 客户端会互抢同一设备、同一页面 |
| 没有 CDP 策略 | 外部客户端可改 UA/视口/时区，直接破坏指纹一致性 |
| 没有实例级审计 | 答不上「哪个 token 在哪台设备上点了什么」 |

### 2.3 关键约束

1. **uvicorn 单 worker**：队列、信号量、实例管理器都在 API 进程内，不引入多 worker。
2. **现有任务契约不变**：TaskSpec、结果 14 字段、错误码、数据库 schema 的既有部分保持原样。
3. **指纹一致性优先**：实例的启动参数必须复用任务链路的 `LaunchOptions` 与设备记录，禁止另建一套。
4. **CDP 只在 Chromium 可用**：Firefox（Playwright）没有 CDP。实例固定 `engine=chromium` + `driver=nodriver`；`firefox` 请求返回 `invalid_spec`。

---

## 3. 名词与角色

| 名词 | 定义 |
|---|---|
| 设备（Device） | 设备库里的一条指纹记录：机型、系统、UA、屏幕、GPU、像素比等 |
| 实例（Instance） | 一台设备绑定的一个独立浏览器进程 + 独立资料目录 + 独立代理 + 一个 CDP 端点 |
| 任务（Task） | 现有批跑单位：按 TaskSpec 访问目标、扫码、产出结果；生命周期内有临时浏览器，但不是实例 |
| 控制者（Controller） | 持有实例写权限的 CDP 客户端，同一时刻最多一个 |
| 观察者（Observer） | 只读 CDP 客户端 / WebUI 观察台，可截图、取 DOM，不发送输入 |
| 观察台（Viewer） | WebUI 里的实时画面 + 合成光标 + 动作时间线 |
| 票据（Ticket） | 实例级的短时 CDP 凭证，替代把 API token 放进 URL |
| 合成光标（Virtual Cursor） | 页内或观察台内绘制的指针图形，代表 AI 的操作位置，不是系统鼠标 |
| 帧（Frame） | CDP `Page.screencastFrame` 产出的 JPEG 画面 |

---

## 4. 功能需求

### 4.1 FR-1 实例生命周期

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-1.1 | 创建实例：`POST /api/v1/instances`，支持 `?wait=0-30` 同步等待、`dry_run` 只回设备与启动计划；默认 202 | 返回 `instance_id`；`wait=30` 时直接返回 `ready` 或失败原因；`dry_run` 不启动 Chrome | P0 |
| FR-1.2 | 状态机：`preparing → ready → closing → closed`，异常 `failed`，超时 `expired` | 任意状态变更写入事件流与 `instances` 表；`ready` 前 CDP 连接被驳回 | P0 |
| FR-1.3 | `ready` 的定义：Chrome 已启动、指纹与 UA 已下发、初始页 `about:blank` 可访问、relay 已连上、票据已签发 | 连接后 `navigator.userAgent` 与设备记录逐字一致；`navigator.webdriver === false` | P0 |
| FR-1.4 | 查询/列表：`GET /instances/{id}`、`GET /instances`（status/device/tag 过滤 + 游标分页） | 列表不返回票据明文；详情默认脱敏 | P0 |
| FR-1.5 | 释放：`DELETE /instances/{id}`（优雅）与 `?force=true`（强杀） | 释放后 CDP 立即断开，端口关闭，临时资料目录删除 | P0 |
| FR-1.6 | 存活期：`ttl_seconds`（默认 900，30-7200）+ 空闲回收（默认 300s，可关） | 超时自动 `closing → closed`；事件流有 `expired` 原因 | P0 |
| FR-1.7 | 续命：`POST /instances/{id}/keepalive` | 重置空闲计时；不延长 `ttl_seconds` 硬上限 | P1 |
| FR-1.8 | 设备绑定：`device.mode` 必填，`device.id` 可选；缺省从该模式池随机取样 | 响应回带设备摘要（机型/系统/UA/视口/DPR）；同一种子可复现 | P0 |
| FR-1.9 | 资料目录：`ephemeral`（默认，临时目录，关闭即删）与 `persist`（`<data_dir>/instances/profiles/<device_key>/`） | 同一 `persist` 设备二次创建返回 409 `instance_conflict` | P1 |
| FR-1.10 | 代理：实例级 `proxy.endpoint`，不继承系统代理；可选 `test_connectivity` | 代理不可达时创建失败（`proxy_unreachable`），不静默直连 | P0 |
| FR-1.11 | 有头/无头：`browser.headless`，有头时窗口按设备视口尺寸打开并置顶 | macOS/Windows 桌面会话下可见；启动失败返回 `browser_launch_failed` + hint | P1 |
| FR-1.12 | 崩溃处理：Chrome 退出、relay 断开、渲染进程崩溃 | 2s 内状态转 `failed`，CDP 关闭，事件流带原因；不自动复活 | P0 |
| FR-1.13 | 服务重启：实例不持久化，重启后旧实例统一标记 `closed`（原因 `service_restart`，`persist` 资料目录保留） | `/healthz` 活跃实例数为 0；旧 id 可查到 `closed`，CDP 连接返回 404 | P0 |
| FR-1.14 | 配额：全局 `KUNKUN_API_MAX_INSTANCES`（默认 2）、单 token 上限（默认 1）、同设备并发 1 | 超限返回 429 `instance_limit_reached`，带 `Retry-After` | P0 |

### 4.2 FR-2 CDP 暴露

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-2.1 | 每个实例签发一个浏览器级 CDP ws 地址，路径 `/api/v1/instances/{id}/cdp/ws` | Playwright `connect_over_cdp` 可直接连上并操作默认上下文 | P0 |
| FR-2.2 | 兼容 HTTP 发现：`/cdp/json/version`、`/cdp/json/list`，返回 Chrome 形状的 JSON；另提供路径票据基址 `/cdp/t/{ticket}`，供按 base URL 拼接 `/json/version` 的客户端使用 | Puppeteer `connect({browserURL})` 与 chrome-devtools-mcp `--browserUrl` 均可握手 | P0 |
| FR-2.3 | 传输模式：`relay`（默认，KunKun 中转 + 鉴权 + 策略 + 观测）与 `direct`（调试用，仅回环，随机端口） | `relay` 下所有输入都产生 `instance.action` 事件；`direct` 下不保证光标 | P0 |
| FR-2.4 | 鉴权：实例票据（默认 10 分钟，关闭实例即失效）+ API token 二选一；ws 走查询参数 `?ticket=`，HTTP 发现支持 Header 或路径段 `/cdp/t/{ticket}`；API token 只走 Header | 无票据/错票据握手 401；票据不入日志、不回显在列表 | P0 |
| FR-2.5 | 策略层：方法级 allow/deny；被拦截的方法返回 CDP error（`-32601` + 说明），连接不断 | 发送 `Emulation.setUserAgentOverride` 后 UA 保持不变，客户端收到明确错误 | P0 |
| FR-2.6 | 角色：`controller`（可输入）/ `observer`（只读）；同一实例同时最多 1 个 controller；租约 TTL 60s，输入或心跳续租，超时自动释放 | 第二个 controller 连接返回 409 `instance_lease_held`；observer 的 Input 方法被拦截；租约过期后可被新 controller 获取 | P1 |
| FR-2.7 | 多标签：P1 允许 `Target.createTarget` / 切换 / 关闭副标签；主标签关闭需显式确认参数 | 关闭主标签默认拦截；副标签关闭放行 | P1 |
| FR-2.8 | 连接管理：心跳、空闲断开（默认 120s）、断线重连、连接数上限（默认 4） | 客户端断开后实例保持 `ready`；重连拿到新的 target 列表 | P0 |
| FR-2.9 | 协议兼容：CDP 1.3，浏览器 ws 与 page ws 都可连；sessionId 原样透传；relay 维护 session 归属，只回传客户端自己 session 的事件，自身 screencast session 不发给客户端 | 附录 A 的兼容矩阵全部通过；客户端收不到多余事件 | P0 |
| FR-2.10 | 直连模式的 Origin 白名单：仅当显式开启时追加 `--remote-allow-origins`；默认不放开 | 默认启动参数与现有 `_CHROMIUM_BASE_ARGS` 逐项一致（测试可断言） | P0 |
| FR-2.11 | 新标签指纹一致性：P0 仅主标签，拦截 `Target.createTarget` 与 `Target.createBrowserContext`；P1 的每个新标签在客户端 attach 前完成 init script + Emulation + UA 下发，再放行 | P0 下新建标签返回 CDP error；P1 下新标签的 `navigator.userAgent` 与主标签一致 | P0/P1 |

### 4.3 FR-3 AI 接入面（REST + MCP + 文档）

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-3.1 | REST 覆盖：创建 / 列表 / 详情 / 释放 / CDP 元数据 / 截图 / 动作 / 事件 / 动作历史 | 全部出现在 `/openapi.json`，带 summary/description/示例 | P0 |
| FR-3.2 | MCP 新增 8 个 `kunkun_instance_*` 工具，参数扁平、返回最小集 | `tools/list` 能看到；`tools/call` 能闭环 create→act→close | P1 |
| FR-3.3 | `/api/v1/tools.json` 同步新增工具定义，供非 MCP 的 function-calling 客户端使用 | 与 MCP `tools/list` 字段一致（同一份定义） | P1 |
| FR-3.4 | `/api/v1/capabilities` 增加 `features.instances`、`limits.max_instances`、`cdp.protocol` | AI 不需要读文档就能判断能力边界 | P0 |
| FR-3.5 | 新增 `docs/api/cdp-guide.md`：curl、Playwright、Puppeteer、chrome-remote-interface、chrome-devtools-mcp 五段可复制示例 | 文档中的命令逐条可跑通 | P1 |
| FR-3.6 | 新增 `.claude/skills/kunkun-cdp/SKILL.md`：先 create 再 connect、票据怎么拿、被策略拦截怎么办 | 新会话加载 skill 后能独立完成一次点击 | P1 |
| FR-3.7 | 幂等：创建接口支持 `Idempotency-Key`；同 key 重复请求返回同一实例 | 10 秒内重放不会起第二个 Chrome | P1 |
| FR-3.8 | 错误可行动：每个错误码带 `hint`、`retriable`、`fields` | AI 能根据 `err_code` 自动重试或换设备 | P0 |

### 4.4 FR-4 观察台（实时画面）

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-4.1 | 帧源：CDP `Page.startScreencast`，JPEG；默认 5fps、质量 60、最大宽 720 | 详情页首帧 ≤1s；画面比例与设备视口一致 | P0 |
| FR-4.2 | 帧传输：`GET /instances/{id}/events` SSE，事件 `instance.frame`，base64 + 元数据 | 两个浏览器标签同时观看互不影响 | P0 |
| FR-4.3 | 背压：只保留最新帧，队列上限 2；页面不可见时降为 1fps；空闲 5s 后暂停 | 长时间不操作时 CPU 回落；恢复操作 300ms 内出帧 | P0 |
| FR-4.4 | 降级：screencast 启动失败时，退化为 500ms 定时 `Page.captureScreenshot` | 降级可在 UI 上看到原因 | P1 |
| FR-4.5 | 元数据：帧宽高、设备视口、DPR、滚动偏移、目标 id、时间戳 | 观察台坐标换算只用这些字段 | P0 |
| FR-4.6 | 多观察者：同一实例允许 N 个 SSE 订阅；关闭页面自动退订 | 订阅数出现在实例详情 | P1 |

### 4.5 FR-5 操作可视化（「鼠标」）

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-5.1 | 光标图形：22×22 SVG 箭头，白色填充 + 深色描边 + 投影；颜色/圆角/字号引用设计令牌 | 深浅主题下都清晰可见；不出现字面色值 | P0 |
| FR-5.2 | 移动动效：190ms `cubic-bezier(.22,.85,.24,1)`；同位置重复动作不重绘 | 连续两次同点点击不出现抖动 | P0 |
| FR-5.3 | 点击涟漪：550ms，scale .25→1.6，opacity .95→0；按下前先画 | 人眼先看到涟漪，再看到页面响应 | P0 |
| FR-5.4 | 拖拽：按下后移动画轨迹线，松开淡出 | 拖拽排序/滑块场景可辨认 | P1 |
| FR-5.5 | 滚动：方向箭头 + 距离标签（上/下/左/右） | 滚动不移动光标位置，只出指示 | P1 |
| FR-5.6 | 输入：气泡显示「输入 N 个字符」，默认不回显明文 | 密码框输入不泄漏内容 | P0 |
| FR-5.7 | 导航：气泡显示目标域名，光标回到左上待命 | 导航后不残留上一页坐标 | P0 |
| FR-5.8 | 动作标签：默认 2.2s 淡出，最大宽 280px，超出省略；带来源前缀 `[AI]` / `[手动]` / `[脚本]` | 多客户端同时操作时可区分来源 | P1 |
| FR-5.9 | 两种呈现：`viewer`（观察台 DOM 合成，默认）/ `page`（页内注入，同 dsh-builtin-browser）/ `off` | `viewer` 下页面 DOM 不含光标节点；`page` 下截图含光标 | P0/P1 |
| FR-5.10 | 页内注入规范：`position:fixed`、`pointer-events:none`、`z-index:2147483647`、`aria-hidden`、内联样式 + WAAPI（绕 CSP）、单节点幂等、导航后重置、失败不影响操作 | 严格 CSP 页面（`style-src 'none'`）下光标仍可见 | P1 |
| FR-5.11 | 清理：实例关闭/页面卸载自动移除；提供「清除光标」按钮 | 关闭后 DOM 无残留节点 | P0 |
| FR-5.12 | 无障碍：`prefers-reduced-motion` 下关闭位移与涟漪；观察台提供 `role="log"` 的文字动作时间线 | 键盘/读屏可获知最近动作 | P1 |
| FR-5.13 | 总开关：设置页 `virtual_cursor` + 实例级 `overlay.mode`；任务链路默认关闭 | 关闭后不再产生光标绘制调用 | P0 |

### 4.6 FR-6 安全与隔离

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-6.1 | 监听：API 与 CDP 均只绑回环；对外需 `--allow-remote` + `KUNKUN_API_ALLOW_REMOTE=1` 双开关 | 默认 `lsof` 看不到非回环监听 | P0 |
| FR-6.2 | scopes：新增 `instances:read` / `instances:write` / `instances:cdp`；`read` 蕴含只读 | 缺 scope 返回 403 `forbidden_scope` + 缺失列表 | P0 |
| FR-6.3 | 隔离：实例独立 profile、cookie、缓存、下载目录；两实例互不可见 | 实例 A 登录态在实例 B 不存在 | P0 |
| FR-6.4 | 代理隔离：每实例独占代理配置；失败不降级直连 | 出口 IP 与代理一致 | P0 |
| FR-6.5 | 审计：create / connect / 关键 CDP 方法 / close / denied 全量落 `audit_log` | 能按 token + instance_id 检索；参数脱敏 | P0 |
| FR-6.6 | 防滥用：实例数上限、连接数上限、每连接 200 msg/s、单帧 8MB、单消息 8MB | 超限断开并记录 | P0 |
| FR-6.7 | 导航限制：默认只允许 http/https 公网；内网/回环需 `KUNKUN_API_ALLOW_PRIVATE_TARGETS` | 与任务链路同一套 SSRF 规则 | P0 |
| FR-6.8 | 指纹保护：拦截改 UA / 视口 / 触摸 / 时区 / 地理位置 / 语言 / 设备指标的 CDP 方法 | 拦截后 `navigator.userAgent`、`screen`、`devicePixelRatio` 均不变 | P0 |
| FR-6.9 | 票据：32 字节随机、只存 hash、constant-time 比较、实例关闭即吊销；访问日志对 `/cdp/t/{ticket}` 路径段脱敏 | 数据库泄漏也拿不到可用票据；日志检索不到票据明文 | P0 |

### 4.7 FR-7 兼容与回归

| 编号 | 需求 | 验收口径 | 优先级 |
|---|---|---|---|
| FR-7.1 | 现有 API 契约不变：任务、设备、代理、配置、admin 端点与错误码不动 | 现有 API 测试全绿 | P0 |
| FR-7.2 | 设备库 / 规范库不动：实例只读设备记录 | `specs/` 无新增写入 | P0 |
| FR-7.3 | 驱动契约只做加法：新增可选的 `cdp_endpoint` 能力，既有成员保持原样 | 现有驱动测试通过 | P0 |
| FR-7.4 | 打包：PyInstaller 产物包含新模块与前端资源 | macOS / Windows 产物都能 `--api-serve` 起实例 | P1 |
| FR-7.5 | 性能隔离：实例与任务共用进程但独立信号量，任务队列不被实例拖死 | 2 实例 + 2 任务并行时任务队列仍可调度 | P0 |

---


## 5. 接口契约草案

### 5.1 REST 端点

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| POST | `/api/v1/instances` | `instances:write` | 创建实例；`?wait=0-30`；支持 `Idempotency-Key`，`dry_run` |
| GET | `/api/v1/instances` | `instances:read` | 列表：status / mode / device_id / tag / created_after + cursor |
| GET | `/api/v1/instances/{id}` | `instances:read` | 状态、设备摘要、CDP 元数据、客户端、统计 |
| DELETE | `/api/v1/instances/{id}` | `instances:write` | 优雅关闭；`?force=true` 强杀 |
| POST | `/api/v1/instances/{id}/keepalive` | `instances:write` | 重置空闲计时 |
| POST | `/api/v1/instances/{id}/lease` | `instances:cdp` | 申请 controller 租约（P1） |
| DELETE | `/api/v1/instances/{id}/lease` | `instances:cdp` | 释放 controller 租约（P1） |
| DELETE | `/api/v1/instances/{id}/cursor` | `instances:write` | 清除页内/观察台光标（P1） |
| GET | `/api/v1/instances/{id}/cdp` | `instances:cdp` | 返回 ws/http 地址与票据（票据可 `?rotate=true` 轮换） |
| GET | `/api/v1/instances/{id}/cdp/json/version` | `instances:cdp` | Chrome 形状发现端点（Bearer） |
| GET | `/api/v1/instances/{id}/cdp/json/list` | `instances:cdp` | 目标列表（Bearer） |
| GET | `/api/v1/instances/{id}/cdp/t/{ticket}/json/version` | 票据 | 同一发现端点的路径票据形式，供 base URL 客户端 |
| GET | `/api/v1/instances/{id}/cdp/t/{ticket}/json/list` | 票据 | 同上，目标列表 |
| WS | `/api/v1/instances/{id}/cdp/ws` | `instances:cdp` | CDP 主通道；`?ticket=` + `role=controller` 或 `role=observer` |
| POST | `/api/v1/instances/{id}/screenshot` | `instances:read` | 截图；`format`、`quality`、`full_page` |
| POST | `/api/v1/instances/{id}/actions` | `instances:write` | 语义动作（不接 CDP 的客户端用） |
| GET | `/api/v1/instances/{id}/actions` | `instances:read` | 动作历史（最近 200 条） |
| GET | `/api/v1/instances/{id}/events` | `instances:read` | SSE：status / frame / action / closed |
| GET | `/api/v1/instances/{id}/events?format=json&since_seq=` | `instances:read` | 轮询兜底 |

### 5.2 创建请求

```json
{
  "device": {"mode": "wechat", "id": null, "android_ratio": 0.5},
  "proxy": {"endpoint": "socks5://1.2.3.4:1080", "test_connectivity": false},
  "browser": {
    "engine": "chromium",
    "headless": true,
    "profile": "ephemeral",
    "locale": "zh-CN",
    "navigation_timeout_ms": 120000
  },
  "cdp": {"mode": "relay", "role": "controller", "ticket_ttl_seconds": 600},
  "overlay": {"mode": "viewer", "label": "AI", "show_input": false},
  "ttl_seconds": 900,
  "idle_timeout_seconds": 300,
  "tags": {"agent": "reviewer-1", "batch": "2026-11-26"}
}
```

响应（`202`，`wait=0`）：

```json
{
  "code": 0,
  "message": "ok",
  "err_code": null,
  "request_id": "req_9f1a2b3c4d5e",
  "data": {
    "instance_id": "ins_01jg8xk2",
    "status": "preparing",
    "created_at": "2026-11-26T10:12:03+08:00",
    "expires_at": "2026-11-26T10:27:03+08:00",
    "device": {
      "device_id": "dev_wechat_android_0042",
      "mode": "wechat",
      "model": "PLS120",
      "platform": "Android",
      "os_version": "16",
      "viewport": {"width": 393, "height": 873, "dpr": 2.75},
      "user_agent": "Mozilla/5.0 (Linux; Android 16; PLS120 ... MicroMessenger/8.0.73 ..."
    },
    "cdp": {
      "mode": "relay",
      "http_url": "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp",
      "discovery_url": "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/t/tk_xxx",
      "ws_url": "ws://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/ws?ticket=tk_xxx&role=controller",
      "protocol": "1.3",
      "ticket_expires_at": "2026-11-26T10:22:03+08:00"
    },
    "overlay": {"mode": "viewer"},
    "links": {
      "self": "/api/v1/instances/ins_01jg8xk2",
      "events": "/api/v1/instances/ins_01jg8xk2/events",
      "screenshot": "/api/v1/instances/ins_01jg8xk2/screenshot"
    }
  }
}
```

### 5.3 实例对象字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `instance_id` | string | `ins_` 前缀 |
| `status` | enum | preparing / ready / closing / closed / failed / expired |
| `device` | object | 设备摘要 + `device_id`；不含完整指纹注入脚本 |
| `engine` / `driver` | string | 固定 `chromium` / `nodriver` |
| `headless` | bool | 有头/无头 |
| `profile` | object | `mode`（ephemeral/persist）、`key`（persist 时的设备键） |
| `proxy` | object | 脱敏后的 endpoint + `kind` |
| `cdp` | object | `mode` / `ws_url` / `http_url` / `discovery_url` / `protocol` / `ticket_expires_at` |
| `overlay` | object | `mode` / `label` / `show_input` |
| `clients` | array | `{client_id, role, connected_at, user_agent}` |
| `stats` | object | `frames` / `actions` / `messages_in` / `messages_out` |
| `created_at` / `ready_at` / `last_active_at` / `expires_at` | RFC3339 | 带时区 |
| `failure` | object? | `{err_code, message, hint}`，仅 failed |

### 5.4 CDP 连接示例

**bash：确认端点**

```bash
TOKEN=$(cat api_data/api_token.txt)
BASE=http://127.0.0.1:8787
IID=ins_01jg8xk2

curl -s -H "Authorization: Bearer $TOKEN" \
  "$BASE/api/v1/instances/$IID/cdp/json/version" | python3 -m json.tool
# {
#   "Browser": "Chrome/152.0.7977.169",
#   "Protocol-Version": "1.3",
#   "webSocketDebuggerUrl": "ws://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/ws?ticket=tk_xxx"
# }
```

**Python（Playwright）**

```python
from playwright.sync_api import sync_playwright

CDP_WS = "ws://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/ws?ticket=tk_xxx&role=controller"

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp(CDP_WS)
    ctx = browser.contexts[0]
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://example.com/landing")
    page.mouse.move(120, 240)
    page.mouse.click(120, 240)          # 观察台出现光标 + 涟漪
    page.fill("#q", "kunkun")
    print(page.title())
    browser.close()                      # 只断开连接，不关闭实例
```

**Node（Puppeteer）**

```js
const puppeteer = require('puppeteer');
const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/ws?ticket=tk_xxx&role=controller',
});
const [page] = await browser.pages();
await page.goto('https://example.com');
await page.mouse.click(120, 240);
await browser.disconnect();
```

**chrome-devtools-mcp**

```bash
npx chrome-devtools-mcp@latest --browserUrl \
  "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2/cdp/t/tk_xxx"
```

> 说明：不同客户端的鉴权头支持不一致。票据走查询参数是实例级、短时、可吊销的折中；API token 仍然只走 Header，不进入 URL。

### 5.5 语义动作（给不接 CDP 的 AI）

`POST /api/v1/instances/{id}/actions`

```json
{"action": "click", "selector": "button.login", "label": "点击登录"}
```

| action | 参数 | 返回 |
|---|---|---|
| `navigate` | `url`, `wait_until` | `{url, title}` |
| `click` | `selector` 或 `x/y`, `label?` | `{clicked: true}` |
| `hover` | `selector` 或 `x/y` | `{hovered: true}` |
| `type` | `selector`, `text`, `clear?` | `{length}`（不回显明文） |
| `press` | `key` | `{pressed: true}` |
| `scroll` | `delta_x`, `delta_y` 或 `selector` | `{scrolled: true}` |
| `wait_for` | `selector`, `timeout_ms` | `{found: true}` |
| `evaluate` | `expression`, `await_promise?` | `{value}`（最大 64KB，超出截断） |
| `screenshot` | `format`, `quality`, `full_page` | `{image_base64, width, height}` |

所有语义动作都产生与 CDP 输入相同的 `instance.action` 事件与光标。

### 5.6 SSE 事件

```text
event: instance.status
id: 1
data: {"seq":1,"instance_id":"ins_01jg8xk2","status":"ready","at":"2026-11-26T10:12:06+08:00"}

event: instance.frame
data: {"target_id":"A1B2","format":"jpeg","width":393,"height":873,"device_width":393,"device_height":873,"page_scale_factor":2.75,"scroll_offset_x":0,"scroll_offset_y":0,"data":"/9j/4AAQSkZJRg..."}

event: instance.action
id: 2
data: {"seq":2,"source":"ai","kind":"click","x":120,"y":240,"label":"点击登录","target_id":"A1B2","at":"2026-11-26T10:12:09+08:00"}

event: instance.closed
id: 3
data: {"seq":3,"reason":"ttl_expired","at":"2026-11-26T10:27:03+08:00"}
```

约定：`instance.frame` 不带 `id`（丢帧不补发）；其余事件带 `id` 支持 `Last-Event-ID` 续传。

### 5.7 MCP 工具

| 工具 | 参数 | 返回 |
|---|---|---|
| `kunkun_instance_create` | mode, device_id?, proxy?, headless?, profile?, overlay?, ttl_seconds? | instance_id + cdp ws/http + 设备摘要 |
| `kunkun_instance_list` | status?, limit? | 实例最小集数组 |
| `kunkun_instance_get` | instance_id | 状态 + 设备 + cdp 元数据 |
| `kunkun_instance_cdp` | instance_id, rotate? | ws_url + http_url + 使用提示 |
| `kunkun_instance_act` | instance_id, action, 其余按动作 | 动作结果 + 截图（可选） |
| `kunkun_instance_screenshot` | instance_id, format?, quality?, full_page? | image_base64 + 尺寸 |
| `kunkun_instance_actions` | instance_id, limit? | 最近动作时间线 |
| `kunkun_instance_close` | instance_id, force? | closed |

### 5.8 错误码

| err_code | HTTP | retriable | 场景 |
|---|---|---|---|
| `instance_limit_reached` | 429 | true | 全局/单 token/单设备超限 |
| `instance_conflict` | 409 | false | persist 设备已被占用 |
| `instance_not_ready` | 409 | true | CDP/截图/动作在 preparing 阶段调用 |
| `instance_gone` | 410 | false | 已关闭/已过期/已崩溃 |
| `instance_lease_held` | 409 | true | 第二个 controller 连接 |
| `cdp_policy_denied` | 200（CDP error） | false | 方法被策略拦截 |
| `cdp_unauthorized` | 401 | false | 票据/角色不合法 |
| `browser_launch_failed` | 502 | true | Chrome 起不来 |
| `proxy_unreachable` | 409 | true | 代理不可达 |
| `invalid_spec` | 422 | false | 参数非法（如 engine=firefox） |

### 5.9 给 AI 的最小 token

```bash
# 需要 admin token 才能签发；AI 自己用子 token，不拿 admin
curl -s -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"agent-browser","scopes":["instances:read","instances:write","instances:cdp","devices:read"]}' \
  http://127.0.0.1:8787/api/v1/admin/tokens
```

- 建议 AI 只拿上述 4 个 scope；`admin`、`config:read`、`tasks:write` 按需另发。
- token 明文只在签发时返回一次；AI 侧放环境变量 `KUNKUN_API_TOKEN`。
- CDP 票据与 API token 分离：换 token 不影响已建实例，关实例会吊销票据。

---

## 6. 数据模型

```sql
CREATE TABLE IF NOT EXISTS instances (
  instance_id     TEXT PRIMARY KEY,
  status          TEXT NOT NULL,
  mode            TEXT NOT NULL,
  device_id       TEXT,
  device_digest   TEXT,
  engine          TEXT NOT NULL,
  driver          TEXT NOT NULL,
  headless        INTEGER NOT NULL,
  profile_mode    TEXT NOT NULL,
  profile_key     TEXT,
  proxy_digest    TEXT,
  overlay_mode    TEXT NOT NULL,
  ticket_hash     TEXT NOT NULL,
  ticket_expires_at TEXT NOT NULL,
  owner_token_id  TEXT,
  pid             INTEGER,
  cdp_mode        TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  ready_at        TEXT,
  last_active_at  TEXT NOT NULL,
  expires_at      TEXT NOT NULL,
  closed_at       TEXT,
  failure_json    TEXT,
  tags_json       TEXT
);

CREATE TABLE IF NOT EXISTS instance_clients (
  instance_id     TEXT NOT NULL,
  client_id       TEXT NOT NULL,
  role            TEXT NOT NULL,
  connected_at    TEXT NOT NULL,
  disconnected_at TEXT,
  remote_addr     TEXT,
  user_agent      TEXT,
  PRIMARY KEY (instance_id, client_id)
);

CREATE TABLE IF NOT EXISTS instance_actions (
  instance_id     TEXT NOT NULL,
  seq             INTEGER NOT NULL,
  at              TEXT NOT NULL,
  source          TEXT NOT NULL,
  kind            TEXT NOT NULL,
  x               REAL,
  y               REAL,
  label           TEXT,
  target_id       TEXT,
  method          TEXT,
  digest          TEXT,
  PRIMARY KEY (instance_id, seq)
);
```

- 保留：`instance_actions` 保留 7 天；帧不落库；截图按需写 artifact。
- 资料目录：`<data_dir>/instances/<instance_id>/profile`（ephemeral）/ `<data_dir>/instances/profiles/<device_key>/`（persist）。
- 代理口令沿用现有脱敏逻辑，不落明文。

---


## 7. 可视化规范

### 7.1 目标与原则

1. **可解释**：人看一眼就知道 AI 在哪、做了什么，而不是只看到页面突变。
2. **不干扰**：光标层不接收指针、不抢焦点、不触发页面布局、不带动滚动。
3. **可关闭**：全局开关 + 实例级开关；任务链路默认关闭。
4. **零页面影响优先**：默认在观察台合成；页内注入只在需要「有头窗口直接看」时开启。

### 7.2 光标样式

| 属性 | 规范 |
|---|---|
| 尺寸 | 22×22 CSS px；热点在左上尖角 |
| 图形 | 白底深描边箭头 SVG，1.4px 描边，圆角连接，投影 `0 1px 2px rgba(0,0,0,.45)` |
| 定位 | 固定定位，`transform: translate(x, y)`，以视口 CSS 像素为单位 |
| 层级 | `z-index: 2147483647` |
| 交互 | `pointer-events: none`；不进入 Tab 序列 |
| 颜色 | 箭头填充 `accent.on`、描边 `bg.base`；涟漪 `status.info`；气泡底 `bg.elevated`、文字 `text.primary`；全部引用令牌 |

### 7.3 动效参数

| 元素 | 时长 | 曲线 | 说明 |
|---|---|---|---|
| 光标移动 | 190ms | `cubic-bezier(.22,.85,.24,1)` | 同位置不重绘；跨页重置 |
| 点击涟漪 | 550ms | `ease-out` | scale .25→1.6，opacity .95→0；按下前先画 |
| 标签气泡 | 2200ms | `ease-out` | 0→1（0-15%），保持到 60%，之后淡出 |
| 拖拽轨迹 | 300ms 淡出 | `ease-out` | 松开后清除 |
| 滚动指示 | 600ms | `ease-out` | 方向箭头 + 距离 |

### 7.4 动作 → 视觉映射

| CDP / 动作 | 视觉 | 标签示例 |
|---|---|---|
| `Input.dispatchMouseEvent(mouseMoved)` | 光标平滑移动 | — |
| `Input.dispatchMouseEvent(mousePressed/mouseReleased)` | 涟漪（按下前先画） | `点击 (120, 240)` |
| 按住移动 | 拖拽轨迹 | `拖拽到 (300, 420)` |
| `Input.dispatchMouseEvent(mouseWheel)` | 方向箭头 | `向下滚动 480` |
| `Input.dispatchKeyEvent` | 光标旁按键徽标 | `按键 Enter` |
| `Input.insertText` / `type` | 气泡字数 | `输入 12 个字符` |
| `Page.navigate` / `navigate` | 光标回左上 + 标签 | `打开 example.com` |
| `Runtime.evaluate` / `evaluate` | 中心脉冲 + 标签 | `执行脚本`（无坐标） |
| `Target.activateTarget` | 顶部标签切换提示 | `切换标签` |
| `instance.status` | 观察台状态徽章 | `准备中 / AI 控制中 / 观察` |

### 7.5 两种呈现模式

| 模式 | 实现位置 | 谁能看到 | 页面可检测 | 截图是否含光标 | 适用 |
|---|---|---|---|---|---|
| `viewer`（默认） | WebUI DOM，叠在帧上 | 观察台观众 | 否 | 否 | 生产、指纹敏感、审计 |
| `page` | 页内注入（同 dsh-builtin-browser） | 有头窗口观众 + 观察台 | 是 | 是 | 演示、录屏、人工陪同 |
| `off` | 不绘制 | — | 否 | 否 | 批跑、排查干扰 |

> 需求确认点：默认值建议 `viewer`。若希望「AI 操作的窗口直接给人看」，用 `page` + `headless=false`。

### 7.6 页内注入规范（对齐 dsh-builtin-browser）

参考实现：`dsh-builtin-browser/lib/browser-electron/virtual-cursor.js`（本机 `~/.dsh/profiles/desktop/node_modules/`）。其关键取舍全部沿用：

1. 光标是**页内 DOM**，不是系统指针；元素 `position: fixed`，按视口坐标定位。
2. 所有样式**内联**，涟漪用 Web Animations API：避免页面 `style-src` CSP 把 `<style>` 拦掉。
3. 单节点幂等：固定 id，重复调用只移动/脉冲，不重复插入。
4. 位置去重：同坐标同动作不重绘，避免连续工具调用造成抖动。
5. 点击**先画后按**：涟漪先出现，点击才落下。
6. 导航后重置：旧文档连同光标一起销毁，缓存要清空，否则后续不再绘制。
7. **best-effort**：绘制失败不得让操作失败（跨域、导航中、页面阻断执行都吞掉）。
8. 标签气泡是「动作叙述」：淡入—保持—淡出，不做常驻字幕；最大宽度受限，避免遮住页面。

KunKun 的差异：

- 注入 id 每个实例随机（降低固定特征），并在实例关闭时移除。
- 标签带来源前缀（`[AI]` / `[手动]` / `[脚本]`）。
- 输入默认不回显明文，只显示字数；密码框强制脱敏。
- 提供「清除光标」动作与全局开关。

### 7.7 观察台布局

```text
┌─────────────────────────────────────────────────────────────┐
│ 实例 ins_01jg8xk2   [ready]  [AI 控制中]      [接管] [关闭] │
├───────────────────────────────┬─────────────────────────────┤
│                               │ 设备  PLS120 / Android 16   │
│      （实时画面 + 光标）       │ 视口  393×873 @2.75         │
│                               │ 代理  1.2.3.4:1080          │
│                               │ CDP   ws://...  [复制]      │
│                               │ 帧率  5fps  延迟 120ms      │
├───────────────────────────────┴─────────────────────────────┤
│ 动作时间线（role=log）                                      │
│ 10:12:09  [AI] 点击 (120,240)  点击登录                     │
│ 10:12:11  [AI] 输入 12 个字符                               │
│ 10:12:13  [AI] 打开 example.com/landing                     │
└─────────────────────────────────────────────────────────────┘
```

### 7.8 坐标与缩放

- 输入事件坐标是**视口 CSS 像素**。
- 观察台显示尺寸与帧自然尺寸通常不同，换算不变量：

```text
frameX = cssX / viewportCssWidth  * frameNaturalWidth
frameY = cssY / viewportCssHeight * frameNaturalHeight
```

- DPR、页面缩放、滚动偏移由帧元数据提供；滚动期间视口坐标保持不变，因此光标不需要跟随滚动位移。
- 动作事件带 `target_id`；观察台只对当前显示的目标绘制光标，切换目标时清空上一目标的光标。
- 必须覆盖的测试：DPR 2.75、竖屏 393×873、滚动 50% 后点击、页面缩放 80%、双标签切换。

### 7.9 性能与去重

| 项 | 预算 |
|---|---|
| 每次动作的页内绘制调用 | ≤1 次 `Runtime.evaluate` |
| 绘制节流 | ≤20 次/秒 |
| 帧率 | 默认 5fps，上限 10fps，不可见时 1fps |
| 动作 → 观察台光标可见 | ≤300ms（本机） |
| 观察台单帧渲染 | ≤2ms（393×873 JPEG） |
| 帧队列 | 最多 2 帧，超出丢旧 |

### 7.10 无障碍与隐私

- `aria-hidden="true"` 修饰光标；观察台时间线用 `role="log"` + `aria-live="polite"`。
- `prefers-reduced-motion: reduce`：关闭位移过渡与涟漪，改为瞬时定位 + 静态圆点。
- 深浅主题都验证对比度；不使用字面色值，全部引用令牌。
- 输入内容默认不显示；`overlay.show_input=true` 时才显示摘要，且密码框永远脱敏。

### 7.11 可检测性说明

- `page` 模式会新增 DOM 节点，页面脚本可通过 MutationObserver 发现；这是「演示可见性」换来的代价。
- `viewer` 模式零页面 DOM 写入，指纹面为零；推荐生产默认。
- 两种模式都不驱动真实系统鼠标；有头窗口里系统指针保持原位。

---

## 8. 非功能需求

| 编号 | 项 | 口径 |
|---|---|---|
| NFR-1 | 启动时延 | create → ready：p50 ≤ 8s，p95 ≤ 15s（冷启动 Chrome） |
| NFR-2 | 并发 | 默认 2 实例；上限 8；单 token 默认 1；与任务并发池分开计数 |
| NFR-3 | 内存 | 单实例常驻 ≤ 600MB（393×873、无视频）；关闭后 3s 内回收 |
| NFR-4 | 帧延迟 | 动作 → 帧可见 ≤ 500ms；动作 → 光标可见 ≤ 300ms |
| NFR-5 | 稳定性 | Chrome 崩溃检测 ≤ 2s；relay 断开自动重连 ≤ 3 次，失败转 failed |
| NFR-6 | 日志 | 每次创建/连接/关键动作/关闭都有结构化日志；不记录票据与输入明文 |
| NFR-7 | 审计 | 保留 30 天；可按 token / instance / 时间检索 |
| NFR-8 | 兼容 | macOS 13+ / Windows 10+；Chrome 与项目内置版本一致；nodriver 版本锁定 |
| NFR-9 | 打包 | PyInstaller 单文件/目录产物均包含新模块与前端资源 |
| NFR-10 | 可维护 | CDP 策略集中在一张表；光标实现单一来源；接口版本化 |

---

## 9. 关键决策（待拍板）

| 编号 | 决策 | 建议 | 影响 |
|---|---|---|---|
| D1 | 直连 Chrome 端口 vs KunKun 中转 | **中转默认，直连仅调试** | 没有中转就没有光标、策略、审计；直连只用于排障 |
| D2 | 光标默认呈现 | **viewer 默认；page 用于演示** | 生产指纹零影响；演示可见性另开 |
| D3 | 控制者模型 | **单 controller + 多 observer** | 避免两个 AI 同时点同一按钮；需要并发时开多实例 |
| D4 | 资料目录 | **ephemeral 默认；persist 可选** | persist 支持登录态复用，但同设备互斥 |
| D5 | 实例与任务是否合并 | **P0 不合并**；P2 任务可指定实例 | 控制爆炸半径，先验证实例模型 |
| D6 | 是否允许 AI 改指纹类 CDP | **默认拦截**；admin scope 可配白名单 | 保护 UA/视口/时区一致性 |
| D7 | CDP 鉴权 | **短时票据查询参数 + API token Header** | 兼容不支持自定义头的客户端；票据可吊销 |
| D8 | 帧传输 | **SSE + base64**；WS 作为备选 | 复用现有 SSE 客户端与鉴权；实现简单 |
| D9 | DSH 如何接入 | DSH 内置 browser 插件不接外部 CDP；走 **KunKun MCP 工具**或自研 CDP 工具 | 避免误以为插件能直接连 |

---

## 10. 分期与里程碑

| 阶段 | 范围 | 交付物 | 退出条件 |
|---|---|---|---|
| P0（MVP） | 实例管理器、relay CDP、REST 创建/查询/关闭、单 controller、观察台帧 + viewer 光标、审计、错误码 | 可被 Playwright 连接并点击；观察台能看到光标 | AC-1/2/3/5/7/9 全过；现有测试全绿 |
| P1 | MCP 8 工具、Actions API、page 模式、persist profile、租约 API、配额/TTL、CDP 指南 + skill | AI 零 CDP 代码也能完成一次操作；有头窗口可见光标 | AC-4/6/8/11 全过 |
| P2 | 任务跑在实例上、动作录制/回放、多实例编排、缩略图墙、独立 worker 隔离 | 任务复用实例的登录态 | 评审后排期 |

---

## 11. 验收用例

| 编号 | 场景 | 步骤 | 预期 |
|---|---|---|---|
| AC-1 | 创建与就绪 | `POST /instances` → 轮询 | 15s 内 `ready`；`/cdp/json/version` 返回 Chrome/1.3 |
| AC-2 | Playwright 操控 | `connect_over_cdp` → goto → click → screenshot | 页面成功跳转；截图非空；无异常 |
| AC-3 | 观察台光标 | 在 (120,240) 点击 | 300ms 内光标到位 + 涟漪；页面 DOM 无光标节点 |
| AC-4 | 页内光标 | `overlay.mode=page` 后点击 | DOM 存在随机 id 光标节点；截图含光标；关闭后消失 |
| AC-5 | 实例隔离 | 两实例不同设备/代理，各自登录 | cookie 不串；出口 IP 不同；关 A 不影响 B |
| AC-6 | 设备锁与配额 | persist 同设备二次创建；创建第 3 个 | 409 `instance_conflict`；429 `instance_limit_reached` |
| AC-7 | 指纹保护 | 发送 `Emulation.setUserAgentOverride` | CDP 返回 error；`navigator.userAgent` 不变 |
| AC-8 | 租约 | 第二个 controller 连接；observer 发点击 | 409 / CDP error；observer 只读 |
| AC-9 | 崩溃 | kill Chrome 进程 | 2s 内 `failed`；CDP 断开；事件带原因 |
| AC-10 | 回归 | `uv run pytest` + 现有 API 契约测试 | 全绿；任务接口行为不变 |
| AC-11 | AI 闭环 | 新会话只读 `kunkun-cdp` skill | 独立完成 create → connect → click → screenshot → close |
| AC-12 | 打包 | macOS/Windows 产物 `--api-serve` | 实例能创建、能连 CDP |

---

## 12. 落点与影响面

| 模块 / 文件 | 变更 | 风险 |
|---|---|---|
| `api_service/routers/instances.py` | 新增实例路由（REST + WS + SSE） | 与现有路由的鉴权/信封保持一致 |
| `api_service/instances/manager.py` | 实例状态机、启动/回收、配额 | Chrome 启动失败路径要收敛 |
| `api_service/instances/cdp_relay.py` | ws 转发、session/target 映射、票据 | 多客户端协议细节最多 |
| `api_service/instances/cdp_policy.py` | 方法级 allow/deny 表 | 策略误伤会让 AI 卡住，需要清晰错误 |
| `api_service/instances/overlay.py` | 页内光标脚本、动作→视觉映射 | CSP、导航、去重、清理 |
| `api_service/instances/screencast.py` | 帧采集、背压、广播 | CPU 与内存 |
| `api_service/main.py` | 注册路由、lifespan 启停管理器 | 单 worker 生命周期 |
| `api_service/storage.py` | 新表迁移 | 只增不删 |
| `api_service/tools.py` / `mcp_server.py` | 8 个工具定义 | 参数模型与 REST 对齐 |
| `libs/browser_driver/contract.py` | 新增可选 `cdp_endpoint` 能力 | 协议成员测试需同步 |
| `libs/browser_driver/nodriver_backend.py` | 暴露 websocket_url、可选调试端口参数 | 默认启动参数保持原样 |
| `ui_web/js/views/instances.js` | 新视图：列表、详情、观察台 | 帧渲染性能与重连 |
| `ui_web/js/router.js` / `index.html` | 注册路由与导航 | 保持 5 视图测试基线更新 |
| `ui_web/app.css` / `tokens.css` | 光标、时间线、状态徽章样式 | 只用令牌 |
| `docs/api/cdp-guide.md` | 新文档 | 示例必须可跑 |
| `.claude/skills/kunkun-cdp/SKILL.md` | 新 skill | 与 kunkun-api 口径一致 |
| `README.md` / `CHANGELOG.md` | 功能与版本记录 | 版本号策略 |

---

## 13. 风险与开放问题

### 13.1 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| CDP 多客户端会话冲突 | AI 的工具与 relay 的观测互相打断 | relay 独占浏览器级连接；外部客户端只走 relay；关键域串行化 |
| 新标签绕过指纹初始化 | 新标签没有 Emulation/init script，UA 与视口露馅 | P0 只允许主标签；P1 由 relay 引导新标签并验证 |
| 页面内光标被检测 | 反爬/风控识别 | 默认 viewer；page 模式显式开启；随机 id；可一键关闭 |
| screencast 性能 | 多实例时 CPU 飙高 | 5fps、按需暂停、帧队列 1-2、缩略图低帧率 |
| 指纹被外部改坏 | 设备一致性失效 | 策略层拦截 Emulation/Network UA/时区等域 |
| Chrome 崩溃/端口泄漏 | 僵尸进程 | 进程组管理、启动看门狗、关闭兜底 kill |
| 票据进 URL 被日志采集 | 凭证泄漏 | 短 TTL、单实例、只存 hash、访问日志脱敏 |
| 单 worker 进程崩溃 | 所有实例一起掉 | 状态标记 failed；P2 评估独立 worker |

### 13.2 开放问题

| 编号 | 问题 | 建议 |
|---|---|---|
| Q1 | 是否需要「内置 AI Agent」而不只是暴露接口？ | 另立需求，本次不做 |
| Q2 | 是否允许同一设备多实例（不同 profile）并行？ | 默认单设备 1 实例；ephemeral 可配为允许，persist 永久互斥 |
| Q3 | AI 直接用 `Runtime.evaluate` 点击时如何显示光标？ | 无坐标，显示中心脉冲 + 「执行脚本」；建议 AI 用 Input/Actions |
| Q4 | 是否需要动作录制与回放？ | P2；可复用 DSH 的 history/replay 思路 |
| Q5 | 是否需要跨机器 CDP（VPS 农场）？ | P3；涉及 TLS、隧道、租户隔离，另行设计 |
| Q6 | 观察台是否要支持人工接管鼠标？ | P2；先做只读观察 + 租约转移 |
| Q7 | 输入内容是否允许显示？ | 默认否；仅显式开启且密码框永久脱敏 |
| Q8 | 实例是否复用任务的设备选择器与版本策略？ | 是，必须同一套，避免两套指纹口径 |

---

## 附录 A：CDP 策略草案

### A.1 默认放行

`Page`、`DOM`、`Runtime`、`Input`、`Network`（只读）、`Log`、`Performance`、`Accessibility`、`Target`（attach/create/activate）、`Browser.getVersion`、`SystemInfo.getInfo`。

### A.2 默认拦截

| 方法 | 原因 |
|---|---|
| `Emulation.setUserAgentOverride` | 改 UA，破坏设备一致性 |
| `Emulation.setDeviceMetricsOverride` | 改视口/DPR/触摸 |
| `Emulation.setTimezoneOverride` | 改时区 |
| `Emulation.setGeolocationOverride` | 改地理位置 |
| `Emulation.setLocaleOverride` | 改语言 |
| `Network.setUserAgentOverride` | 改 UA 的另一条路 |
| `Browser.close` / `Browser.crash` | 关闭实例 |
| `Target.closeTarget`（主标签） | 关闭主页面 |
| `Page.setBypassCSP` | 绕过页面 CSP，风险外溢 |
| `Security.setIgnoreCertificateErrors` | 放宽证书校验 |

### A.3 可配置放行（admin）

`Page.addScriptToEvaluateOnNewDocument`、`Fetch.enable`、主标签关闭、调试端口直连。

### A.4 兼容矩阵

| 客户端 | 接入方式 | 预期 |
|---|---|---|
| Playwright（Python/Node/Java） | `connect_over_cdp(ws)` | 通过 |
| Puppeteer | `connect({browserWSEndpoint})` | 通过 |
| chrome-remote-interface | `CDP({target: ws})` | 通过 |
| chrome-devtools-mcp | `--browserUrl http://.../cdp` | 通过（票据） |
| Playwright MCP | `--cdp-endpoint ws://...` | 通过 |
| DSH 内置 browser 插件 | 不接外部 CDP | 走 KunKun MCP 或自研工具 |

---

## 附录 B：dsh-builtin-browser 虚拟光标实现要点

来源：`dsh-builtin-browser/lib/browser-electron/virtual-cursor.js`（本机参考实现，不引入依赖）。

| 要点 | 值 / 做法 |
|---|---|
| 光标节点 | 固定 id `__dsh_agent_cursor__`，单例 |
| 根样式 | `position:fixed; left:0; top:0; width:0; height:0; z-index:2147483647; pointer-events:none; transition: transform 190ms cubic-bezier(.22,.85,.24,1); will-change:transform` |
| 箭头 | 22×22 SVG，白色填充 + `#111` 描边 1.4 + 投影 |
| 涟漪 | 34×34 圆，2px 蓝边，WAAPI `scale(.25)→scale(1.6)`，opacity .95→0，550ms |
| 气泡 | `left:18px; top:16px; max-width:280px; padding:3px 8px; radius:5px; background:rgba(17,17,17,.92)`，12px 字体，2.2s 淡入保持淡出 |
| 去重 | `WeakMap` 记录每个 view 的 `{x,y,action}`，同位置跳过；点击强制重绘 |
| 导航 | 文档替换后清空缓存，否则后续不再绘制 |
| CSP | 全部内联样式 + WAAPI，不插 `<style>` |
| 失败策略 | `evaluate` 失败静默，绝不影响操作 |
| 时机 | 点击按下前先画，涟漪与点击同时到达人眼 |
| 开关 | `ui.virtualCursor` 设置项 |

---

## 附录 C：一句话验收口径

> 任意 AI 客户端拿一个 `ws://` 地址，就能以设备库里的任意一台手机身份上网；人在观察台里能看见它的每一次点击、输入与滚动；无论 AI 怎么点，设备的 UA、视口、时区、代理都保持任务链路同一口径。

---

**待确认**：D1（中转默认）、D2（viewer 默认）、D3（单 controller）、D5（实例与任务不合并）、D9（DSH 走 MCP）。确认后即可拆分 P0 任务并进入实现。
