# KunKun 对外 API 与 AI 直连能力实施计划书

> **计划编号**：PLAN-20261123-API-AI
> **关联需求**：「给 KunKun 增加能力可以直接使用 API 进行调用，把能力暴露成 API，让 AI 可以直接使用」
> **技术选型**：FastAPI + Uvicorn + Pydantic v2 + SQLite(WAL) + 子进程任务执行器 + MCP（stdio / Streamable HTTP）
> **新增目录**：`api_service/`（服务层）、`libs/kunkun_engine/`（无头执行内核）
> **一句话方案**：先把「任务」从 `Ui_Widget` 剥成可序列化的 `TaskSpec` + 无头 `kunkun_engine`，再在其上建 `api_service/`（FastAPI + 每任务子进程）提供任务式 REST API，最后用 MCP 薄封装让 AI 直接挂载；GUI 在 v1 完全不动。
> **基线版本**：App `2.4.60` / Python 包 `0.1.93`（分支 `feat/oauth-launch-mode`，工作区干净）
> **目标版本**：App `2.5.0` / Python 包 `0.2.0`
> **编写时间**：2026-11-23

---

## 一、背景与目标

### 1.1 现状盘点

KunKun 目前是**纯桌面单机工具**：能力全部长在 `Ui_Widget` 上，入口只有「人点按钮」。

| 维度 | 现状 | 证据 |
|---|---|---|
| 能力入口 | PySide6 窗口按钮 → `onAddTaskButtonClicked` | `libs/KunScan.py:3148` |
| 任务定义 | 不靠入参，靠 `setting.ini` 文本往返 | `libs/KunScan.py:1674` ↔ `:2488` |
| 任务句柄 | `Worker(QThread)`，生命周期即线程 | `libs/KunScan.py:754` |
| 执行主体 | `Ui_Widget` 自身（`self` 既是 UI 又是任务状态） | `libs/KunScan.py:3158`、`:2039` |
| 结果输出 | 运行目录下 `上粉记录.json` + 表格单元格 | `libs/task_report.py:30-90` |
| 对外接口 | 无（`probe_service/` 是独立的指纹探针，与任务链路无关） | `probe_service/main.py:36` |
| 无头先例 | 仅 `--oauth-launch` 一条 CLI 分支，不跑扫码任务 | `main.py:26-41`、`libs/oauth_login.py:617` |

### 1.2 为什么是现在

1. **业务侧已经在等结果字段**：`新需求和问题.txt` 只写了四个词——「码字链接 / 出口IP / 访问时间 / 设备信息和UA」，这正是 API 该返回的最小集，说明下游消费方要的是**结构化结果**而不是截图和 Excel。
2. **无头执行已被验证可行**：`perform_page_visit_sequence` 对 `app` 是鸭子类型（只用到 `_activeTraceDir`、`runPageAutomationAfterReady`、`_lastSimulateClickAttempted`、`_lastAutomationElapsedSeconds` 四个成员，`libs/KunScan.py:568-667`），`tests/test_visit_sequence.py` 已用 `FakePage/FakeContext` 证明可脱离 Qt 运行。
3. **UI 不再是唯一入口**：`--oauth-launch` 已建立「`--flag` 分派 + 延迟 import + 显式状态行 + 退出码」的范式，再挂一个 `--api-serve` 是对称成本，不是新架构。
4. **依赖已就位**：`fastapi>=0.136.1`、`uvicorn>=0.46.0`、`httpx[socks]` 已在 `pyproject.toml:7-23`，不需要新增运行时栈。

### 1.3 目标

| 编号 | 目标 | 可验证口径 |
|---|---|---|
| **G1** | 一次 HTTP 调用即可创建并跑完一个扫码任务 | `POST /api/v1/tasks` → 202 + `task_id`；轮询到 `succeeded` |
| **G2** | 结果最小集可直接取回，不需要人去翻 JSON 文件 | `GET /tasks/{id}/results` 返回 码字链接/出口IP/访问时间/设备信息/UA |
| **G3** | AI 挂上 MCP 即可自然语言驱动，不需要读源码 | MCP `tools/list` 10 个工具，一次对话内完成「跑 1 条 + 报出口 IP」 |
| **G4** | 工程化底座齐备：鉴权、并发上限、取消、超时、审计、可观测 | 12 条验收标准全绿（见 §9.2） |

### 1.4 非目标（v1 明确不做）

- **不改 GUI 交互与视觉**：不新增窗口、不改 `ui/GUI.ui`、不改现有按钮行为。
- **不改指纹与设备库**：`libs/Ruln.py` 注入逻辑、`DeviceDataDecode/Encode` 格式一律不动。
- **不做多租户、计费、云端调度**：单机单租户 + 多 token scopes。
- **不默认公网暴露**：默认 `127.0.0.1:8787`。
- **不替换 `probe_service/`**：探针服务保持独立，两套服务互不 import。
- **不做 cron 调度**：只做 `retry`，定时任务留给外部调度器。
- **不允许 API 写 `setting.ini`**：配置文件仍是 GUI 私有产物，API 只读脱敏视图。

---

## 二、现状基线与约束

### 2.1 一次任务的真实调用链

```
按钮 onAddTaskButtonClicked                libs/KunScan.py:3148
  └─ Worker(QThread).start()               :754 / :3156
      └─ changeAndStart(self, task)        :3158   读 6 个复选框 + saveIni
          └─ createGet(18 个位置参数)       :2467   阻塞 for 循环
              ├─ getIni(setPath)           :2488   重新读配置
              ├─ selectDevice()            :1326   设备池
              ├─ selectNumbersWithRatio()  :1055   扫码次数分配
              ├─ for device in devices:
              │    ├─ getProxyIP()         :1216   代理 + 出口 IP
              │    └─ threading.Thread(asyncio.run(openBrowserAsync(...)))  :2744 / :2039
              │         ├─ p.firefox/chromium.launch()        :2161 / :2187
              │         ├─ new_context + wechatRulnAsync()    :2235 / :2252
              │         ├─ perform_page_visit_sequence()      :568
              │         │    ├─ goto_page_until_stable()      :488
              │         │    ├─ runPageAutomationAfterReady() :1905（白屏/规则/验证码/模拟点击）
              │         │    └─ append_task_report_record()   :634
              │         └─ await browser.close()              :2290
              └─ thread.join + updateTableRowData()  :2806 / :2863
```

### 2.2 六个硬约束（决定架构形态）

| 编号 | 约束 | 后果 | 证据 |
|---|---|---|---|
| **C1** | 任务级状态挂在**共享的 `Ui_Widget` 实例属性**上（`_activeTaskReportPath`、`_activeScanMode`、`_activeTraceDir`、`_lastAutomationElapsedSeconds`） | 两个任务并发会互相覆盖，报告可能写进别人的目录 | `libs/KunScan.py:2589-2591`、`:2064-2065`、`:1916` |
| **C2** | 参数不走入参，走 `setting.ini` 文本往返（每次击键整文件重写） | 请求级隔离无法实现，且并发写会截断配置 | `libs/KunScan.py:1674-1742`、`:2488` |
| **C3** | 三层线程：QThread → `threading.Thread` → 每会话 `asyncio.run` | 直接塞进 FastAPI 会阻塞事件循环并线程膨胀 | `libs/KunScan.py:2600-2632`、`:2806` |
| **C4** | **import 期副作用**：模块加载即 `calculate_partitions()` → `get_monitors()[0]` | 无显示器的服务器 import 就抛 `IndexError`，`scrList` 也一起炸 | `libs/KunScan.py:748-751` |
| **C5** | 全局计数与目录：`CountNumber` 自增、启动前 `rmtree` 同名目录、`logs/` 按 `sys.argv[1]` 分桶 | 重启/multi-instance 必然互删，日志无法按请求分桶 | `libs/KunScan.py:709`、`:3160-3167`、`libs/logtools.py:34-41` |
| **C6** | 明文密钥：5 个 `sk-` 写死在 `configs.py:16`、Fernet key 在 `libs/jsonToEn.py:5`、`setting.ini` 内嵌代理 key | 任何“配置暴露”接口都会连带泄密 | 同上 |

### 2.3 可直接复用的资产（复用率约 70%）

| 资产 | 位置 | 复用方式 |
|---|---|---|
| 设备池解析/选择 | `libs/device_config.py:277`、`:303`、`:383` | 直接调用（含 Encode 回退解密） |
| 指纹注入 | `libs/Ruln.py:2146` `wechatRulnAsync`、`:700`、`:989`、`:1909`、`:1886` | 直接调用 |
| 验证码/模拟点击 | `libs/captcha_solver.py:503`、`libs/simulateHuman.py:664` | 直接调用 |
| 访问编排 | `libs/KunScan.py:568` `perform_page_visit_sequence` | **平移**到 engine，KunScan 保留别名 |
| 任务计划分配 | `libs/KunScan.py:257`、`:1055` | **平移**到 engine |
| 代理/出口 IP | `libs/KunScan.py:142`、`:462`、`:1184`、`:1216` | **平移**到 engine（本身零 Qt 依赖） |
| 浏览器路径 | `libs/browser_paths.py:147-204` | 直接调用 |
| 报告落盘 | `libs/task_report.py:30`、`:43`、`:74` | 直接调用 |
| 产物目录 | `libs/trace_artifacts.py:12`、`:54` | 直接调用（需注入根目录） |

**结论**：真正的缺口不是“能力”，而是 **① 一个可序列化的任务对象 ② 一个不依赖 QWidget 的执行壳 ③ 一层对外契约**。本计划就按这三件事拆。

---

## 三、总体架构

### 3.1 分层

```mermaid
flowchart TB
    subgraph Clients["调用方"]
        AI["AI 客户端<br/>Claude / Cursor / DSH"]
        BOT["内部系统 / 脚本"]
        GUI["KunKun GUI（现状不变）"]
    end

    subgraph Service["api_service/（FastAPI, 单 worker）"]
        AUTH["鉴权与配额<br/>token / scopes / 限流"]
        QUEUE["任务状态机 + 队列<br/>SQLite WAL"]
        EVT["事件总线<br/>SSE / webhook"]
        ART["产物服务<br/>results / artifacts"]
    end

    SUP["TaskSupervisor<br/>信号量 + 子进程管理"]

    subgraph Runner["每任务一个 spawn 子进程"]
        ENG["libs/kunkun_engine/<br/>TaskSpec → TaskPlan → 执行"]
        PW["Playwright<br/>firefox / chromium"]
    end

    LIB["libs/ 复用层<br/>device_config · Ruln · captcha_solver<br/>task_report · trace_artifacts · browser_paths"]

    MCP["MCP Server<br/>stdio / HTTP"]

    AI --> MCP
    MCP --> Service
    BOT --> Service
    Service --> SUP
    SUP --> Runner
    Runner --> LIB
    ENG --> PW
    GUI -. "Phase 7（可选）复用同一内核" .-> ENG
```

### 3.2 进程与并发模型

| 决策 | 取值 | 理由 |
|---|---|---|
| Web 进程数 | **固定 1 个 uvicorn worker** | 队列与并发信号量在进程内；多 worker 会导致任务被重复领取。文档与启动器双重约束 |
| 任务执行 | **每任务一个 `multiprocessing.Process`（spawn）** | ① 现有链路每会话 `asyncio.run`，线程方案会堆积事件循环 ② 浏览器崩溃/内存泄漏不拖垮 API ③ 取消可 kill ④ 满足 C3 |
| 任务内并发 | 设备**串行**，访问轮次**串行** | 与现有语义一致（间隔由 `sleep_time` 错开），先保证结果可比 |
| 任务间并发 | 默认 **2**，`KUNKUN_API_MAX_CONCURRENCY` 可调 | 浏览器内存约 300-500MB/实例 |
| 队列上限 | 100，超出返回 `429 queue_full` | 防止 AI 循环刷单 |
| 状态存储 | SQLite（WAL + `busy_timeout=5000`） | 单机零依赖；`BEGIN IMMEDIATE` 做原子领取 |
| 取消模型 | 三级：写 `cancel_requested` → `SIGTERM` → 5s 后 `kill()` | 子进程内 `asyncio.Event` 轮询，与现有 `cancel_event` 语义对齐 |
| 进程通信 | 子进程写 SQLite（事件+结果），父进程 500ms 轮询 + `Process.sentinel` | 比 `Queue` 更抗崩溃、可恢复、可审计 |

### 3.3 目录结构

```text
api_service/
├── __init__.py
├── README.md                  # 启动、鉴权、示例（中文）
├── run.py                     # 开发期一键启动（--host/--port/--reload）
├── main.py                    # FastAPI app + envelope + 异常处理器
├── config.py                  # APISettings（env 优先，路径复用 logtools）
├── models.py                  # 请求/响应模型、envelope、错误码
├── errors.py                  # ApiError（code/err_code/http_status/hint）
├── auth.py                    # token 校验、scopes、引导 token
├── ratelimit.py               # 令牌桶（内存）
├── storage.py                 # SQLite schema + 迁移 + 仓储函数
├── supervisor.py              # 队列、信号量、子进程生命周期、超时
├── runner_worker.py           # 子进程入口：spec → engine → 事件/结果
├── events.py                  # 事件写入 + SSE 生成器 + webhook 投递
├── audit.py                   # 写操作审计（含 request_id）
├── artifacts.py               # 产物登记/查找/下载（防穿越）
├── routers/
│   ├── meta.py                # /healthz /version /capabilities /openapi
│   ├── tasks.py               # 创建/查询/取消/重试/事件/结果
│   ├── resources.py           # /devices /proxies /config
│   └── artifacts.py           # /artifacts/{id}
├── mcp_server.py              # MCP 入口（stdio + /mcp）
├── tools.py                   # MCP 工具描述与 JSON Schema
├── static/                    # 可选：只读任务看板（复用 probe 看板风格）
└── tests/
    ├── test_api_tasks.py
    ├── test_api_events.py
    ├── test_api_resources.py
    ├── test_api_auth.py
    ├── test_mcp_tools.py
    └── test_api_contract.py

libs/kunkun_engine/
├── __init__.py
├── spec.py                    # TaskSpec / TaskPlan / VisitResult / TaskSummary（Pydantic）
├── planner.py                 # spec → plan（设备/次数/停留/间隔/窗口）
├── session.py                 # SessionRunner：合并两条浏览器启动路径
├── visit.py                   # perform_page_visit_sequence 平移 + VisitHost 协议
├── automation.py              # runPageAutomationAfterReady 平移（验证码/规则/模拟点击）
├── context.py                 # TaskContext（替代共享 self 上的任务级字段）
├── hooks.py                   # ProgressSink / ReportSink / LogSink 协议
├── proxy.py                   # parse_proxy_server / getProxyIP / query_outbound_ip 平移
└── errors.py                  # TaskError + err_code 映射
```

### 3.4 与 GUI 的关系（依赖方向铁律）

- **单向依赖**：`libs/KunScan.py` → `libs/kunkun_engine/*`；engine **绝不 import `libs.KunScan`**，也**绝不 import PySide6**。
- **零破坏迁移**：被平移的函数在 `KunScan.py` 保留同名别名（`from libs.kunkun_engine.visit import perform_page_visit_sequence`），`tests/test_visit_sequence.py` 等既有用例不改也能过。
- **v1 GUI 完全不动**：GUI 继续走原链路；engine 与 GUI 共享同一批底层函数，行为不会漂移。
- **Phase 7（可选）**：GUI 改为调用 `engine.run_task` + `GuiProgressSink`（表格更新、弹窗、暂停/继续都变成 sink 实现），先 shadow 运行对比报告，再切换。不进 v1 验收。

---

## 四、核心能力设计

### 4.1 TaskSpec（对外唯一的任务契约）

字段设计对齐现有配置语义，但全部显式、可校验、不读 `setting.ini`。

| 分组 | 字段 | 类型 / 默认 | 约束 | 对应旧配置 |
|---|---|---|---|---|
| **target** | `url` | str，必填 | 必须 http/https；自动走 `normalize_target_url`（`KunScan.py:121`） | `url` |
| | `urls` | list[str]，可选 | 与 `url` 二选一，≤10 条 | 无（新增批量） |
| **scan** | `scan_mode` | enum：`wechat\|browser\|qq\|soul`，默认 `wechat` | 与 `DEVICE_MODES` 对齐 | `scanMode` |
| **visits** | `task_count` | int，默认 1 | 1-20 | `taskCount` |
| | `scan_count.min/max` | int，默认 1/3 | 1-20，min≤max | `lowCount/highCount` |
| | `scan_once_ratio` | float，默认 0.5 | 0-1 | `linkOne` |
| **dwell** | `min_seconds/max_seconds` | int，默认 8/20 | 0-600；`0` 需显式 `allow_test_mode` | `lowRemain/highRemain` |
| **interval** | `min_seconds/max_seconds` | int，默认 5/15 | 0-600 | `lowTaskTime/highTaskTime` |
| **device** | `android_ratio` | float，默认 0.5 | 0-1 | `androidCount` |
| | `engine` | enum：`auto\|chromium\|firefox`，默认 `auto` | 规则同 `should_use_chromium_for_device`（`KunScan.py:703`） | `chrome` |
| | `random_device` | bool，默认 true | | `randomDevice` |
| | `no_edit_wechat_version` | bool，默认 true | | `noEditWechatVer` |
| | `android_wechat_version/iphone_wechat_version` | str，可选 | 空=不指定 | `androidWechatVer` |
| **proxy** | `normal` / `traffic` | str，可选 | `ip:port` 默认 SOCKS5；带 scheme 按 HTTP | `proxyUrl/proxyUrl2` |
| | `traffic_ratio` | float，默认 0 | 0-1 | `simpleTrafficProxyRatio` |
| | `no_proxy` | bool，默认 false | true 时忽略上面三项 | `noProxy` |
| | `test_connectivity` | bool，默认 true | 复用 `proxy_can_connect_target_url`（`KunScan.py:462`） | 内部固定行为 |
| **browser** | `headless` | bool，默认 **true** | 服务端强制默认无头 | `gameMode`（反义） |
| | `tag` | str，默认 `api` | 1-32 字符，写 `document.title` 与报告名 | `tag` |
| | `record_automation` | bool，默认 false | 录制规则 | `recordAutomation` |
| **automation** | `captcha.enabled/rate/timeout_seconds/max_rounds` | bool/float/int/int，默认 true/1.0/20/5 | `max_rounds` 上限 5（`configs.py:167` 语义） | `captchaRate` 等 |
| | `simulate_click.enabled/rate` | bool/float，默认 true/1.0 | | `simulateClick*` |
| | `auto_reply.enabled` | bool，默认 false | 现有 GUI 已停用，v1 不接通 | — |
| **output** | `report` / `screenshots` | bool，默认 true/true | | 固定行为 |
| | `callback_url` | str，可选 | https/http；HMAC 签名投递 | 无（新增） |
| | `include_user_agent` | bool，默认 true | 关掉则结果不含 UA | 无（新增） |
| **limits** | `timeout_seconds` | int，默认 900 | 60-3600 | 无（新增） |
| | `max_vision_calls` | int，默认 20 | 0-200，验证码/点击视觉调用预算 | 无（新增） |
| | `allow_test_mode` | bool，默认 false | 必须显式 true 才允许 `dwell.min=0` | 新增安全阀 |
| **dry_run** | | bool，默认 false | true 只生成计划，不启浏览器 | 无（新增） |

**关键约束**：`dwell.min_seconds=0` 在原实现里是“无限测试循环”（`KunScan.py:595-605`，每 180s 一轮、永不结束）。API 侧把它变成显式开关，避免 AI 误开一个永不结束的任务。

### 4.2 任务状态机

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> preparing: 领取到执行槽
    preparing --> running: 浏览器就绪
    running --> succeeded
    running --> failed
    running --> cancelled
    running --> timed_out
    queued --> cancelled
    preparing --> failed
    running --> interrupted: 服务重启
    queued --> interrupted: 服务重启
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
    timed_out --> [*]
```

| 规则 | 说明 |
|---|---|
| 幂等 | `Idempotency-Key` 头 + `spec_digest`；24h 内重复请求返回同一 `task_id` 与 `200`（首次为 `202`） |
| 终态不可变 | `succeeded/failed/cancelled/timed_out` 一旦写入不再变化，重跑生成新 `task_id` |
| 重启恢复 | 启动时把所有 `queued/preparing/running` 标为 `interrupted`，`retry` 才能复用 spec |
| 超时 | `limits.timeout_seconds` 到点由 supervisor 统一 `cancelled→timed_out`，并记录 `phase` |
| 取消 | `POST /cancel` 幂等；非终态立即 `cancelled`，子进程收尾后写 `cancelled_at` |

### 4.3 执行器

- **SessionRunner**（`libs/kunkun_engine/session.py`）：合并 `openBrowserAsync`（`KunScan.py:2039-2292`）与 `noProxyOpenBrowserAsync`（`:2295-2464`）两份 95% 重复的实现，收敛成一个 `async def run_session(spec, device, proxy, ctx) -> SessionResult`。
- **VisitHost 协议**（`libs/kunkun_engine/visit.py`）：`perform_page_visit_sequence` 只要求 `app` 有 4 个成员，engine 提供一个轻量 `class Host:` 实现 `runPageAutomationAfterReady(...)` + 三个属性，从而**不改函数签名**即可复用。
- **引擎选择**：沿用 `should_use_chromium_for_device` + `browser_paths.launch_kwargs`；`spec.browser.headless` 直接传给 launch（现状 `headless=gameMode`，`KunScan.py:2164`）。
- **代理**：`getProxyIP` 与 `proxy_can_connect_target_url` 平移到 `engine/proxy.py`；失败重试 5 次、间隔沿用现逻辑（`KunScan.py:2752-2777`）。
- **目录隔离**：运行目录改为 `<data_dir>/runs/<task_id>/run-<n>/`，彻底摆脱 `CountNumber` 与 `rmtree`（C5）。
- **日志**：loguru 增加 task 级 sink，写入 `<data_dir>/runs/<task_id>/logs/`，同时保留全局 `logs/api/`。

### 4.4 事件与进度

| 事件类型 | 触发点 | 关键载荷 |
|---|---|---|
| `task.queued` | 创建成功 | `task_id, queue_position, planned_visits` |
| `task.started` | 子进程拉起 | `pid, phase="preparing"` |
| `task.phase` | 阶段切换 | `phase: preparing\|running\|finalizing` |
| `visit.started` | 每轮访问开始 | `visit_index, device.id, proxy.endpoint` |
| `visit.completed` | 每轮访问结束 | 结果最小集（见 §4.5） |
| `visit.failed` | 单轮失败 | `err_code, message, retriable` |
| `task.succeeded` / `failed` / `cancelled` / `timed_out` | 终态 | `summary, error` |

SSE 帧格式（`GET /tasks/{id}/events`）：

```text
event: visit.completed
id: 12
data: {"seq":12,"task_id":"tsk_01J...","at":"2026-11-23T13:02:11+08:00","type":"visit.completed","data":{"visit_index":1,"outbound_ip":"203.0.113.7","dwell_seconds":12}}

event: heartbeat
data: {"at":"2026-11-23T13:02:15+08:00"}
```

Webhook：仅终态投递一次，`X-Kunkun-Signature: sha256=<HMAC(secret, body)>`，3 次指数退避（1s/4s/16s），失败只记 `callback_failed` 事件，不影响任务状态。

### 4.5 结果最小集（按 `新需求和问题.txt` 归位）

| 需求原文 | API 字段 | 说明 |
|---|---|---|
| 码字链接 | `target_url` / `landing_url` | 落地页（iframe 包装页取最终 URL） |
| 出口IP | `outbound_ip` | 复用 `_query_outbound_ip`（`KunScan.py:1184`） |
| 访问时间 | `visited_at` + `dwell_seconds` | RFC3339 + 停留秒数 |
| 设备信息和UA | `device` + `user_agent` | platform/width/height/pixel_ratio/renderer + 完整 UA |
| （既有报告字段） | `scan_count`、`clicked`、`captcha_solved`、`visit_index`、`status` | 与 `task_report.make_task_report_record` 一一对应（`task_report.py:43`） |

```json
{
  "visit_index": 1,
  "status": "succeeded",
  "target_url": "https://example.com/landing",
  "landing_url": "https://example.com/landing",
  "visited_at": "2026-11-23T13:02:11+08:00",
  "dwell_seconds": 12,
  "scan_count": 3,
  "clicked": true,
  "captcha_solved": false,
  "outbound_ip": "203.0.113.7",
  "user_agent": "Mozilla/5.0 (Linux; Android 14; ...) MicroMessenger/8.0.73 NetType/WIFI",
  "device": {"platform": "Android", "width": 393, "height": 852, "pixel_ratio": 2.75, "renderer": "Adreno (TM) 740"},
  "proxy": {"kind": "socks5", "endpoint": "1.2.3.4:1080"},
  "artifacts": ["art_01J..."]
}
```

- 存储双写：SQLite 结构化行（供查询/分页）+ 保留原有 `上粉记录.json`（供人看/交接）。
- 保留策略：`KUNKUN_API_ARTIFACT_TTL_DAYS`（默认 7）清理截图与日志；JSON 报告默认长期保留。
- 单任务结果上限 500 条，超出分页。

### 4.6 资源接口

- `GET /devices/stats`：各模式设备池数量、Android/iPhone 比例、版本分布（默认只给聚合，`?include=ua` 需 `devices:read` scope）。
- `POST /devices/preview`：给 `scan_mode/task_count/android_ratio`，返回将被选中的 `device.id + user_agent`（不消耗随机种子，用于 AI 预检）。
- `POST /proxies/test`：`{endpoint, target_url?}` → `{ok, outbound_ip, latency_ms, error}`；复用 `getProxyIP`。
- `GET /config`：只读脱敏视图（白名单 12 个非敏感键 + 服务配置），**不返回** 代理、Key、路径。
- `PATCH /config`：v1 不开放（列 v2），避免“API 改全局配置影响 GUI”。

---

## 五、对外 API 契约

### 5.1 通用约定

| 项 | 约定 |
|---|---|
| 前缀 | `/api/v1`（`/healthz`、`/mcp` 除外） |
| 编码 | `application/json; charset=utf-8`，中文不转义 |
| 统一信封 | `{"code":0,"message":"ok","err_code":null,"data":{...},"request_id":"req_..."}`（对齐 Nexora 既有约定，`main_app_control.py:343-354`） |
| 成功判定 | HTTP 2xx 且 `code == 0`；AI 只判 `err_code` 字符串 |
| 时间 | RFC3339 带时区，如 `2026-11-23T13:02:11+08:00` |
| 时长 | 整数秒，字段名统一 `*_seconds` |
| 分页 | `limit`（默认 50，≤200）+ `cursor`，响应带 `next_cursor` |
| 幂等 | `Idempotency-Key`（写操作建议带） |
| 长任务 | `202 Accepted` + `Location` + `data.poll_url/stream_url` |
| 同步等待 | `?wait=0..30`（默认 0）；到点未完成返回 `202` + 当前状态 |
| 请求追踪 | 服务生成 `request_id`，回显到响应头 `X-Request-Id` 与审计日志 |

**错误码表**（`err_code` 稳定不变，`code` 为数字别名）：

| err_code | HTTP | 含义 / 建议动作 |
|---|---|---|
| `unauthorized` | 401 | 缺 token 或无效；调用方重新配置 |
| `forbidden_scope` | 403 | token 缺 scope；换 token |
| `rate_limited` | 429 | 带 `Retry-After` |
| `queue_full` | 429 | 队列满，稍后重试 |
| `invalid_spec` | 422 | 字段级 `data.fields[]` 指明位置与原因 |
| `invalid_target_url` | 422 | URL 非法/协议不支持/命中禁止网段 |
| `device_pool_empty` | 409 | 该模式设备池为空或版本过滤后为空 |
| `proxy_unreachable` | 409 | 代理连不上目标；`data.proxy` 已脱敏 |
| `browser_launch_failed` | 502 | Playwright 启动失败（含浏览器缺失） |
| `vision_budget_exceeded` | 409 | 视觉调用超预算，任务终止 |
| `task_timeout` | 504 | 超过 `limits.timeout_seconds` |
| `cancelled` | 409 | 任务已被取消（用于重试前的状态判断） |
| `not_found` | 404 | 资源不存在 |
| `internal_error` | 500 | 未分类异常，`request_id` 必带 |

### 5.2 端点清单

| 方法 | 路径 | 说明 | scope | 幂等 |
|---|---|---|---|---|
| GET | `/healthz` | 存活 + 浏览器可用性 + 队列深度 | 无 | — |
| GET | `/api/v1/version` | app/package/api 三版本 | 无 | 是 |
| GET | `/api/v1/capabilities` | 能力清单（模式、引擎、限制、feature flags） | `read` | 是 |
| POST | `/api/v1/tasks` | 创建任务（支持 `dry_run`、`wait`） | `tasks:write` | 是 |
| GET | `/api/v1/tasks` | 列表（status/tag/时间过滤） | `tasks:read` | 是 |
| GET | `/api/v1/tasks/{id}` | 任务详情 + 进度 | `tasks:read` | 是 |
| GET | `/api/v1/tasks/{id}/events` | SSE 事件流 / `?format=json` 增量拉取 | `tasks:read` | 是 |
| GET | `/api/v1/tasks/{id}/results` | 结果最小集（分页） | `tasks:read` | 是 |
| POST | `/api/v1/tasks/{id}/cancel` | 取消（幂等） | `tasks:write` | 是 |
| POST | `/api/v1/tasks/{id}/retry` | 复制 spec 重跑 | `tasks:write` | 否 |
| POST | `/api/v1/tasks/preview` | 只生成执行计划，不启浏览器 | `tasks:read` | 是 |
| GET | `/api/v1/devices/stats` | 设备池统计 | `devices:read` | 是 |
| POST | `/api/v1/devices/preview` | 预演设备分配 | `devices:read` | 是 |
| POST | `/api/v1/proxies/test` | 代理连通性 + 出口 IP | `proxies:test` | 是 |
| GET | `/api/v1/config` | 脱敏配置视图 | `config:read` | 是 |
| GET | `/api/v1/artifacts/{id}` | 产物元信息 / `?download=1` 下载 | `tasks:read` | 是 |
| GET | `/api/v1/tools.json` | MCP/function-calling 工具定义 | 无 | 是 |
| GET | `/api/v1/openapi.json` | OpenAPI 3.1 | 无 | 是 |

### 5.3 关键端点样例

**创建任务**

```http
POST /api/v1/tasks
Authorization: Bearer kk_...
Idempotency-Key: 7f3c9a2e
Content-Type: application/json
```

```json
{
  "target": {"url": "https://example.com/landing"},
  "scan_mode": "wechat",
  "visits": {"task_count": 3, "scan_count": {"min": 1, "max": 3}, "scan_once_ratio": 0.5},
  "dwell": {"min_seconds": 8, "max_seconds": 20},
  "interval": {"min_seconds": 5, "max_seconds": 15},
  "proxy": {"normal": "1.2.3.4:1080", "no_proxy": false, "test_connectivity": true},
  "browser": {"headless": true, "tag": "ai-run-001"},
  "output": {"report": true, "screenshots": true, "callback_url": "https://inner.example/hook"},
  "limits": {"timeout_seconds": 900, "max_vision_calls": 20}
}
```

```json
{
  "code": 0,
  "message": "queued",
  "err_code": null,
  "request_id": "req_9f1a",
  "data": {
    "task_id": "tsk_01JB8Q2M4X",
    "status": "queued",
    "created_at": "2026-11-23T13:00:02+08:00",
    "planned_visits": 3,
    "poll_url": "/api/v1/tasks/tsk_01JB8Q2M4X",
    "stream_url": "/api/v1/tasks/tsk_01JB8Q2M4X/events",
    "expires_at": "2026-11-30T13:00:02+08:00"
  }
}
```

**任务详情**

```json
{
  "code": 0, "message": "ok", "err_code": null, "request_id": "req_9f2b",
  "data": {
    "task_id": "tsk_01JB8Q2M4X",
    "status": "running",
    "phase": "visits",
    "tag": "ai-run-001",
    "created_at": "2026-11-23T13:00:02+08:00",
    "started_at": "2026-11-23T13:00:04+08:00",
    "finished_at": null,
    "progress": {"planned_visits": 3, "completed_visits": 1, "succeeded": 1, "failed": 0, "current_visit": 2},
    "summary": {"outbound_ips": ["203.0.113.7"], "clicked": 1, "captcha_solved": 0},
    "error": null
  }
}
```

**预览（AI 首选的“先看后跑”）**

```http
POST /api/v1/tasks/preview
```

```json
{
  "code": 0, "message": "ok", "err_code": null,
  "data": {
    "estimated_duration_seconds": 96,
    "estimated_visits": 3,
    "device_plan": [{"id": "wx-android-014", "platform": "Android", "user_agent": "..."}],
    "proxy_plan": [{"kind": "socks5", "endpoint": "1.2.3.4:1080", "reachable": true, "outbound_ip": "203.0.113.7"}],
    "warnings": ["captcha.simulate_click 开启，预计每轮消耗 0-2 次视觉调用"],
    "dry_run": true
  }
}
```

### 5.4 OpenAPI 与契约测试

- FastAPI 自动产出 `/api/v1/openapi.json`（OpenAPI 3.1），可直接被 LLM function calling / Coze / Dify / Agent 框架消费。
- `tests/test_api_contract.py`：`openapi-spec-validator` 校验 + 端点/字段快照，**破坏性变更必须改快照并写进发版报告**。
- 每个端点必须有中文 `summary`、`description`（何时用/前置条件/副作用/耗时量级）与示例，这是给 AI 读的。

### 5.5 版本与兼容

- 路径版本 `/api/v1`；响应头带 `X-Kunkun-Api-Version: 1`。
- `/capabilities` 返回 `api_version / app_version / feature_flags / limits`，AI 用它决定能调什么，而不是硬编码假设。
- 弃用策略：新增字段随 version 走；删除字段至少保留 1 个小版本并在 `/capabilities.deprecations` 声明。

---

## 六、AI 直连层

### 6.1 两条接入路径

| 路径 | 适用 | 优点 | 代价 |
|---|---|---|---|
| **MCP（首选）** | Claude Desktop / Cursor / DSH / 各类 MCP 客户端 | 工具发现、参数 schema、annotations 全部原生；AI 无需读文档 | 需要支持 MCP 的客户端 |
| **OpenAPI / 裸 HTTP** | 自研 Agent、n8n、Dify、命令行脚本 | 通用、可被任何语言调用 | 需要调用方会读 schema |

两条路径**共用同一套业务模型**：MCP 工具是对 `/api/v1` 的薄映射，不复制业务逻辑。

### 6.2 MCP Server 设计

- 传输：**stdio**（默认，本地单机最稳）+ **Streamable HTTP** `POST /mcp`（可选，远程/多客户端）。
- 启动：`uv run python -m api_service.mcp_server --transport stdio --base-url http://127.0.0.1:8787`。
- 依赖策略：首选官方 `mcp` Python SDK（`pydantic/httpx/starlette` 已具备，只需补 `pyproject` 与 PyInstaller `hiddenimports`）；若打包体积/兼容性超预期，退路是**内置 300 行最小 JSON-RPC 实现**（`initialize / tools/list / tools/call`），切换成本约 1 人日，接口层已隔离。

| 工具名 | 用途 | 关键入参 | annotations |
|---|---|---|---|
| `kunkun_server_status` | 服务/队列/浏览器可用性 | — | readOnly |
| `kunkun_preview_task` | 预演：设备、代理、耗时估算 | `url, scan_mode, task_count, proxy` | readOnly |
| `kunkun_run_task` | 创建任务（**非阻塞**） | `TaskSpec` 全量 | `destructiveHint=false`、`openWorldHint=true` |
| `kunkun_get_task` | 查状态/进度 | `task_id` | readOnly |
| `kunkun_wait_task` | 等待至终态（最长 300s） | `task_id, timeout_seconds` | readOnly |
| `kunkun_get_results` | 取结果最小集 | `task_id, limit, cursor` | readOnly |
| `kunkun_cancel_task` | 取消 | `task_id` | `idempotentHint=true` |
| `kunkun_list_devices` | 设备池统计/预览 | `scan_mode, include_ua` | readOnly |
| `kunkun_check_proxy` | 代理连通 + 出口 IP | `endpoint, target_url` | readOnly |
| `kunkun_get_report` | 报告摘要（人读） | `task_id, format=text\|json` | readOnly |

**工具描述写作规范**（决定 AI 用不用得对）：

```text
name: kunkun_run_task
description: |
  在 KunKun 中创建一次扫码访问任务。任务异步执行，立即返回 task_id；
  建议先调用 kunkun_preview_task 确认设备与代理可达，再用 kunkun_wait_task 等待结果。
  副作用：会真实启动指纹浏览器访问目标地址，并按次消耗代理流量与（如开启）视觉识别调用。
  预计耗时：visits.task_count × (dwell.max_seconds + interval.max_seconds) 量级。
  何时不要用：只想确认配置是否可用时，用 kunkun_preview_task。
inputSchema: 由 TaskSpec 的 Pydantic schema 自动生成（$defs 合并，禁止字段省略隐式默认）
```

客户端配置示例（本地单机）：

```json
{
  "mcpServers": {
    "kunkun": {
      "command": "uv",
      "args": ["run", "python", "-m", "api_service.mcp_server", "--transport", "stdio"],
      "env": {"KUNKUN_API_BASE_URL": "http://127.0.0.1:8787", "KUNKUN_API_TOKEN": "kk_..."}
    }
  }
}
```

### 6.3 AI 友好的 7 条契约

1. **可预览**：`preview` / `dry_run` 永远不产生副作用，AI 可以放心先调。
2. **可等待**：`wait_task` 与 `?wait=N` 让 AI 不必自己写轮询循环。
3. **可取消**：任何长任务都能被一句话取消，且取消是幂等的。
4. **稳定 ID**：`task_id / artifact_id / device.id` 永不复用，失败重试生成新 ID。
5. **错误可行动**：`err_code` + `data.fields[].hint` 直接告诉 AI 改哪个字段。
6. **结果扁平**：结果数组每项字段固定、英文键、单位后缀明确，不需要二次拼装。
7. **能力自描述**：`/capabilities` + `tools.json` 让 AI 在运行时发现能力，而不是读死文档。

### 6.4 提示词与 skill 文档

新增 `docs/api/kunkun-ai-skill.md`，包含：

- **意图 → 参数映射表**（“帮我跑 3 条微信扫码，看出口 IP” → `scan_mode=wechat, visits.task_count=3`）。
- **推荐调用顺序**：`server_status → preview → run → wait → results`。
- **禁止事项**：不要为了试错反复 `run_task`；`dwell.min=0` 不是“快速模式”；`task_count>5` 前先预告耗时。
- **一段可直接粘进 system prompt 的 30 行说明**。

### 6.5 AI 安全护栏

| 护栏 | 默认 | 说明 |
|---|---|---|
| `limits.max_vision_calls` | 20/任务 | 防止 AI 循环触发视觉识别烧钱 |
| `visits.task_count` | ≤20/请求 | 超限 422 |
| `limits.timeout_seconds` | 900 | 超时强制终止 |
| `dwell.min=0` | 需 `allow_test_mode` | 避免无限任务 |
| `output.callback_url` | 需在 `KUNKUN_API_ALLOWED_CALLBACK_HOSTS` 白名单 | 防 SSRF |
| `requires_confirmation`（可选模式） | 关闭 | 打开后任务进入 `pending_approval`，由人/管理员确认 |
| 目标 URL 策略 | 默认允许公网 http/https | 拒绝 `file://`、`localhost`、私网段、云元数据地址（可配置放行） |

---

## 七、安全与治理

### 7.1 认证与授权

| 项 | 设计 |
|---|---|
| Token | `kk_` 前缀 + 32 字节随机；库里只存 `sha256(salt+token)` |
| 传递 | `Authorization: Bearer` 或 `X-API-Key` |
| 引导 | 首次启动若库中无 token：生成 `admin` token 打到日志 + 写 `<data_dir>/api_token.txt`（`chmod 600`） |
| Scopes | `read`、`tasks:read`、`tasks:write`、`devices:read`、`proxies:test`、`config:read`、`admin` |
| 轮换 | `POST /api/v1/admin/tokens`（`admin` scope）签发/吊销；`revoked_at` 即时生效 |
| 记录 | `last_used_at`、`last_used_ip`，便于排查泄露 |

### 7.2 网络暴露面

- 默认 `127.0.0.1:8787`；`0.0.0.0` 必须显式 `--host 0.0.0.0 --allow-remote` 双开关，且启动日志打印醒目警告。
- CORS 默认**关闭**（同源不存在跨域需求）；需要时按白名单开启。
- 公网部署要求：反向代理 + TLS + IP 白名单，服务本身不实现 TLS。
- 请求体上限 1MB；单请求 URL 数 ≤10。

### 7.3 密钥治理（上线前置项）

| 风险 | 处置 |
|---|---|
| 5 个 `sk-` 明文在 `config/configs.py:16` 且已进 git | 迁到环境变量 `VISION_API_KEYS`，代码只读 env；**轮换全部 5 个 Key** |
| Fernet key 硬编码 `libs/jsonToEn.py:5` | 改为 `KUNKUN_DEVICE_KEY` 注入 + 内置默认值兜底（兼容发行包），文档声明“仅分发包装” |
| `setting.ini` 内嵌代理 key | API 不回显、日志脱敏（复用 `_redact_key`，`libs/vision_key_pool.py:188`） |
| 响应/审计泄漏 | 统一 `redact()`：`sk-*`、`password=`、代理 userinfo、Fernet key |
| 打包泄漏 | 继续排除 `DeviceDataDecode.json`（`tools/pyinstaller_datas.py:7`） |

### 7.4 SSRF 与路径安全

- 目标 URL：只允许 `http/https`；解析后拒绝 `127.0.0.0/8`、`169.254.0.0/16`（含 `169.254.169.254`）、`::1`、`fc00::/7`，除非 `KUNKUN_API_ALLOW_PRIVATE_TARGETS=1`。
- 回调 URL：同样校验 + 主机白名单。
- 产物下载：`artifact_id` → 查表得路径，`Path.resolve()` 必须位于 `<data_dir>/runs/` 之下，拒绝符号链接逃逸。

### 7.5 审计与可观测

- `audit_log`：每次写操作一行（`at, token_id, ip, method, path, status, request_id, spec_digest`），JSONL 与 SQLite 双写。
- 日志：全局 `logs/api/YYYY-MM-DD.log`（loguru，保留 30 天）+ 任务级 `runs/<task_id>/logs/`。
- `/metrics`（JSON，不引 prometheus 依赖）：`queue_depth, running, succeeded_24h, failed_24h, p95_duration_seconds, vision_calls_24h`。
- `/healthz` 分层：`alive`（进程活）、`ready`（浏览器可解析、设备库可读、DB 可写）。

### 7.6 限流与配额

| 维度 | 默认 | env |
|---|---|---|
| 控制面请求 | 60 次/分钟/token | `KUNKUN_API_RATE_LIMIT` |
| 并发任务 | 2 | `KUNKUN_API_MAX_CONCURRENCY` |
| 单 token 并发 | 1 | `KUNKUN_API_TOKEN_CONCURRENCY` |
| 队列长度 | 100 | `KUNKUN_API_QUEUE_SIZE` |
| 单请求任务数 | 20 | 写死（spec 校验） |
| 视觉调用 | 20/任务 | `TaskSpec.limits` |

---

## 八、实施任务拆解

> 每个 Task 都以「能不破坏既有 428 个测试」为前提；涉及平移的代码在 `KunScan.py` 保留同名别名。

### Task 1：任务契约与错误码（0.5d）

- **目标**：冻结 `TaskSpec / TaskPlan / VisitResult / TaskSummary / TaskEvent` 与 `err_code` 表。
- **文件**：新建 `libs/kunkun_engine/spec.py`、`libs/kunkun_engine/errors.py`、`tests/test_engine_spec.py`。
- **步骤**：① 按 §4.1 建 Pydantic 模型与校验器（区间/比例/枚举/URL）；② `spec_digest = sha256(canonical_json)`；③ 错误码枚举与 `TaskError` 映射。
- **验证**：`uv run pytest tests/test_engine_spec.py -q`；覆盖 12 条非法输入样例。

### Task 2：消除 import 期副作用 + 引擎骨架（0.5d）

- **目标**：让服务进程能在**无显示器、无 Qt 实例**的机器上 import 并规划任务。
- **文件**：修改 `libs/KunScan.py`（`:748-751`）、新建 `libs/kunkun_engine/__init__.py`。
- **步骤**：① `a, b = calculate_partitions()` / `scrList` 改为 `get_screen_slots()` 惰性函数，GUI 首次构建窗口槽位时调用；② engine 包顶层不 import PySide6（单测断言 `"PySide6" not in sys.modules`）。
- **验证**：`QT_QPA_PLATFORM=offscreen uv run python -c "import libs.kunkun_engine"`；`uv run pytest -q` 全绿。

### Task 3：TaskContext / VisitHost 抽取（1d）

- **目标**：把“任务级状态”从共享 `Ui_Widget` 上剥离，解决 C1。
- **文件**：新建 `libs/kunkun_engine/context.py`、`libs/kunkun_engine/visit.py`、`libs/kunkun_engine/automation.py`；修改 `libs/KunScan.py`（`:568`、`:1905` 改为 import 别名 + 薄委托）。
- **步骤**：① 平移 `perform_page_visit_sequence`；② 把 `runPageAutomationAfterReady` 抽成 `AutomationRunner(captcha_config, simulate_click, record)`；③ 定义 `VisitHost` 协议并让 GUI 实现委托。
- **验证**：`uv run pytest tests/test_visit_sequence.py tests/test_automation_end_to_end.py -q` 通过；GUI offscreen 冒烟（`tests/test_simple_mode_ui.py`）。

### Task 4：SessionRunner + 计划器（1.5d）

- **目标**：一个 `async run_task(plan, ctx, hooks) -> TaskSummary` 跑完整任务。
- **文件**：新建 `libs/kunkun_engine/planner.py`、`session.py`、`proxy.py`、`hooks.py`、`tests/test_engine_runner.py`。
- **步骤**：① 合并 `openBrowserAsync`/`noProxyOpenBrowserAsync`；② 复用 `build_simple_task_plan`、`selectNumbersWithRatio`、`select_devices_for_mode`；③ 代理与出口 IP 平移；④ hooks 提供 `on_event/on_result/report`。
- **验证**：`uv run pytest tests/test_engine_runner.py -q`；本地起 Python `http.server` 跑一次真实访问（Chromium headless）。

### Task 5：api_service 骨架（1d）

- **目标**：`uvicorn` 起得来，`/healthz`、`/version`、`/capabilities`、信封、异常处理、鉴权、SQLite 建表就位。
- **文件**：新建 `api_service/{main,config,models,errors,auth,storage,ratelimit}.py`、`api_service/tests/test_api_auth.py`。
- **步骤**：① `main.py --api-serve` 分派（照抄 `--oauth-launch` 骨架，`main.py:26-41`）；② `schema_meta` 版本表 + `init_db`；③ token 引导与 scopes。
- **验证**：`uv run python main.py --api-serve --port 8787` + `curl /healthz`；`uv run pytest api_service/tests -q`。

### Task 6：Supervisor 与子进程执行器（1.5d）

- **目标**：任务能排队、被执行、超时、取消、重启恢复。
- **文件**：新建 `api_service/supervisor.py`、`runner_worker.py`、`api_service/tests/test_api_tasks.py`。
- **步骤**：① spawn 子进程 + `KUNKUN_RUN_ID` 环境；② 原子领取（`BEGIN IMMEDIATE`）；③ 三级取消；④ 启动时 `interrupted` 标记；⑤ 并发信号量。
- **验证**：创建 3 个任务（并发 2）观察排队；取消正在跑的任务后 `ps` 无残留 `playwright`/浏览器进程。

### Task 7：事件流与 webhook（1d）

- **目标**：SSE 实时进度 + 终态回调。
- **文件**：新建 `api_service/events.py`、`api_service/tests/test_api_events.py`。
- **步骤**：① 事件表 + 自增 `seq`；② SSE 生成器（心跳 15s、`Last-Event-ID` 续传）；③ `?format=json&since_seq=` 增量；④ webhook 签名与重试。
- **验证**：`curl -N /tasks/{id}/events` 能看到 `visit.completed`；断线带 `Last-Event-ID` 不丢事件。

### Task 8：结果与产物 API（1d）

- **目标**：`results`、`artifacts`、`retry` 可用，字段对齐 §4.5。
- **文件**：新建 `api_service/artifacts.py`、`api_service/routers/tasks.py`、`tests/test_api_results.py`。
- **步骤**：① 结果入库（SQLite 行 + JSON 报告）；② 产物登记（`sha256`/尺寸/类型）；③ 下载防穿越；④ TTL 清理任务。
- **验证**：结果字段快照测试；下载 `../` 路径返回 400。

### Task 9：资源 API（0.5d）

- **目标**：devices/proxies/config/capabilities 四类只读能力。
- **文件**：新建 `api_service/routers/resources.py`、`tests/test_api_resources.py`。
- **步骤**：① 设备池统计与预演；② 代理连通性测试；③ 配置脱敏视图（白名单 + `redact()`）。
- **验证**：断言响应中**不出现** `sk-`、代理密码、`/Users/` 路径。

### Task 10：MCP Server 与 tools.json（1d）

- **目标**：AI 客户端挂上就能用。
- **文件**：新建 `api_service/mcp_server.py`、`tools.py`、`tests/test_mcp_tools.py`、`docs/api/kunkun-ai-skill.md`。
- **步骤**：① 10 个工具映射到 HTTP；② schema 由 TaskSpec 生成；③ annotations；④ stdio + `/mcp`；⑤ skill 文档与 30 行 system prompt。
- **验证**：`tools/list` 返回 10 项且 schema 合法；用任意 MCP 客户端跑通「预览 → 运行 → 等待 → 取结果」。

### Task 11：安全加固与限流（1d）

- **目标**：§7 全部落地。
- **文件**：修改 `api_service/{auth,ratelimit,audit}.py`、新增 `api_service/tests/test_api_security.py`。
- **步骤**：① scopes 矩阵测试；② 令牌桶；③ SSRF 校验；④ 审计；⑤ 密钥迁移到 env（`configs.py` 保留兼容读取）。
- **验证**：401/403/429 用例；响应全文 grep 无敏感串；审计日志含 `request_id`。

### Task 12：测试矩阵、打包与发版（1.5d）

- **目标**：可交付、可部署、可回滚。
- **文件**：修改 `pyproject.toml`（`mcp` 依赖、版本）、`tools/pyinstaller_datas.py`（如需新增静态目录）、`kunkun.spec`（`hiddenimports` uvicorn/mcp）、`config/configs.py`（版本三处）、`CHANGELOG.md`、`docs/releases/v0.2.0-2026-11-23.md`。
- **步骤**：① 全量测试；② 打包冒烟 `--api-serve`；③ `uv run ruff check .`；④ 版本同步 9 处；⑤ 发版报告。
- **验证**：`uv run pytest -q` 全绿；打包产物启动后 `/healthz` 通；`uvx ruff check .` 无告警。

### Task 13（可选，不进 v1）：GUI 统一内核（4d）

- **目标**：GUI 改走 `engine.run_task` + `GuiProgressSink`，消除两套执行逻辑。
- **前置**：Task 1-8 完成且 API 侧稳定 1 个版本。
- **验证**：同一 spec 在 GUI 与 API 下产出报告逐字段一致（shadow 对比脚本）。

---

## 九、测试与验收

### 9.1 测试分层

| 层 | 工具 | 覆盖 | 需要浏览器 |
|---|---|---|---|
| 契约 | `pytest` + `openapi-spec-validator` | `TaskSpec` 校验、envelope、错误码、tools schema | 否 |
| 单元 | `pytest` | planner、proxy、artifact 路径、redact、状态机 | 否 |
| 服务 | `fastapi.testclient` | 路由、鉴权、限流、幂等、SSE 解析 | 否（mock supervisor） |
| 集成 | `pytest` + 子进程 fake runner | 队列/取消/超时/重启恢复 | 否 |
| e2e | 真实 Playwright + 本地 `http.server` | 一次完整访问 + 结果最小集 | 是（缺浏览器则 `pytest.skip`，沿用 `tests/test_visual_html_workflows.py:18` 惯例） |

- 新增测试目标 ≥ 45 个用例；`api_service` 覆盖率 ≥ 70%（`pytest --cov` 可选，不强制引依赖）。
- 现有 428 个测试**全部保持通过**，是每个 Task 的硬门槛。

### 9.2 验收标准

| # | 验收项 | 通过口径 |
|---|---|---|
| 1 | 一次调用跑完任务 | `POST /tasks` → `wait_task` → `succeeded`，结果含四项最小集 |
| 2 | AI 零文档可用 | 仅凭 `tools/list` 描述完成「跑 1 条并告诉我出口 IP」 |
| 3 | 取消干净 | 5s 内回 `cancelled`，无残留浏览器进程 |
| 4 | 预览无副作用 | `preview` 不启动浏览器、不消耗代理，<300ms 返回 |
| 5 | 并发受控 | 并发 2 时第 3 个排队；超队列返回 `429 queue_full` |
| 6 | 鉴权正确 | 无 token 401、缺 scope 403、正确 token 200 |
| 7 | 无泄密 | 响应/日志全文无 `sk-`、代理密码、本机绝对路径 |
| 8 | 可恢复 | 重启后未完成任务标 `interrupted`，`retry` 成功 |
| 9 | 契约稳定 | OpenAPI 校验通过，快照测试绿 |
| 10 | 版本一致 | `/version` 的 app/package 与 `configs.py`、`pyproject.toml` 三处一致 |
| 11 | 打包可用 | PyInstaller 产物 `--api-serve` 起服务并 `/healthz` 通过 |
| 12 | 回归无伤 | `uv run pytest -q` 全绿，GUI offscreen 冒烟通过 |

### 9.3 性能与容量目标

| 指标 | 目标 |
|---|---|
| 创建任务响应 | p95 < 100ms（不含 `wait`） |
| 预览响应 | p95 < 300ms |
| 状态查询 | p95 < 30ms |
| 单任务 3 次访问（headless，直连） | 90-180s（视停留与间隔） |
| 内存占用 | 空载 < 300MB；每并发任务 +400MB 量级 |
| 事件延迟 | 事件产生 → SSE 到达 < 1s |

---

## 十、发布与运维

### 10.1 版本同步（9 处常量 + 发版文档）

按 `README.md:100` 与既有惯例：

1. `config/configs.py:30` `APP_VERSION` → `2.5.0`
2. `config/configs.py:31` `APP_VERSION_NOTE`
3. `config/configs.py:33` `PYPROJECT_PACKAGE_VERSION` → `0.2.0`
4. `config/configs.py:36` `RELEASE_NOTES` 头部插入
5. `pyproject.toml:3` `version` → `0.2.0`
6. `pyproject.toml` `[tool.kunkun.release].app_version` → `2.5.0`
7. `[tool.kunkun.release].package_version` → `0.2.0`
8. `[tool.kunkun.release].update_notes` 头部插入
9. `CHANGELOG.md` 新增 `## [2.5.0] - 2026-11-23`（`Added/Changed/Fixed/Removed`）
10. `docs/releases/v0.2.0-2026-11-23.md`（按 `docs/releases/TEMPLATE.md` 12 节精简版）
11. 提交信息：`feat(api): 新增对外 API 与 AI 直连能力（版本 2.5.0 / 包 0.2.0）`

> 建议顺手加一个 `tests/test_version_consistency.py` 断言三处版本一致——本仓库目前**没有**这类测试，漂移已实际发生（`RELEASE_NOTES` 92 条 vs `update_notes` 78 条）。

### 10.2 打包

| 关注点 | 处置 |
|---|---|
| 入口 | `main.py --api-serve`（位于 `kunkun.spec` 已有的 `main` 分析范围） |
| 数据目录 | **不要**用 `Path(__file__)`（`probe_service/config.py:11` 的坑）；复用 `libs/logtools.py:56-72` 的 `get_runtime_output_path()` |
| hiddenimports | `uvicorn.loops.*`、`uvicorn.protocols.*`、`uvicorn.lifespan.*`、`mcp.*`（若用官方 SDK） |
| 静态目录 | 若加看板，需进 `tools/pyinstaller_datas.py:19` 白名单 `("ui","img","js","firefox")` |
| 明文设备库 | 继续排除 `DeviceDataDecode.json`（`tools/pyinstaller_datas.py:7`） |
| build 脚本契约 | `tests/test_packaging_datas.py:28-56` 锁死 `build.ps1` 命令形态，改动需同步测试 |

### 10.3 部署

- **本机/开发**：`uv run python main.py --api-serve --port 8787`
- **Linux 常驻**：systemd `kunkun-api.service`（`Restart=on-failure`、`EnvironmentFile=/etc/kunkun/api.env`、`WorkingDirectory=<运行目录>`）
- **Windows**：NSSM / 计划任务（与 `build.ps1` 产物配合）
- **Docker（可选）**：`python:3.12-slim` + `playwright install --with-deps firefox`，`/data` 卷挂 `runs/` 与 `logs/`
- **健康检查**：`GET /healthz`（`ready=false` 时返回 503，便于探针摘流）

### 10.4 观测与常见故障

| 现象 | 首查 | 处置 |
|---|---|---|
| 任务卡 `queued` | `/healthz.queue_depth`、并发上限 | 调 `KUNKUN_API_MAX_CONCURRENCY` |
| `browser_launch_failed` | `browser_paths.resolve_firefox_path` 返回 `None`、Playwright 缓存 | `uv run playwright install` |
| `device_pool_empty` | `js/DeviceDataEncode.json` 是否存在、模式名 | 检查设备库与 `scan_mode` |
| `proxy_unreachable` | 代理是否加白名单 | 用 `/proxies/test` 单点验证 |
| `vision_budget_exceeded` | 验证码是否高频出现 | 提高预算或关 `captcha.enabled` |
| 服务重启后任务丢 | 是否被标 `interrupted` | `retry`，不要重建 spec |

---

## 十一、风险与规避

| # | 风险 | 影响 | 规避 |
|---|---|---|---|
| R1 | `self` 即任务上下文（C1） | 并发串数据、报告写错目录 | Task 3 先抽 `TaskContext`；在完成前并发上限强制 1 |
| R2 | Playwright 在 FastAPI 事件循环里跑 | 事件循环阻塞、请求超时 | 子进程隔离 + 每任务独立 `asyncio.run` |
| R3 | import 期 `get_monitors()`（C4） | 服务器上服务起不来 | Task 2 惰性化 + 单测断言无侧效果 |
| R4 | `setting.ini` 全局单配置（C2） | 请求级隔离失败 | API 完全不写 `setting.ini`，只读 |
| R5 | 设备库/密钥明文（C6） | 暴露即泄密 | §7.3 密钥迁移 + 响应脱敏 + 打包排除 |
| R6 | `CountNumber`/rmtree（C5） | 多实例互删 | `runs/<task_id>` 请求级目录 |
| R7 | 视觉识别成本失控 | 账单异常 | `max_vision_calls` 预算 + 每日统计告警 |
| R8 | AI 误触发大批量任务 | 流量/风控成本 | `task_count≤20`、`preview` 前置、`requires_confirmation` 可选 |
| R9 | 版本三处漂移 | 发版错乱 | Task 12 加一致性测试 |
| R10 | GUI 回归 | 用户侧不可用 | 引擎平移保留别名 + 全量测试 + offscreen 冒烟；GUI 改造延后到 Phase 7 |
| R11 | 单 worker 成为瓶颈 | 吞吐受限 | 明确单机定位；`TaskBackend` 接口预留 Redis 后端 |

---

## 十二、执行前确认项（含默认方案）

| # | 确认项 | 默认方案（不额外确认即按此执行） |
|---|---|---|
| 1 | 服务端口与绑定 | `127.0.0.1:8787`，显式 `--host 0.0.0.0` 才对外 |
| 2 | API 前缀 | `/api/v1` |
| 3 | 响应信封 | `{code,message,err_code,data,request_id}`（对齐 Nexora） |
| 4 | 任务并发 | 默认 2，可 env 调整 |
| 5 | 结果存储 | SQLite（索引）+ 保留 `上粉记录.json`（人读） |
| 6 | MCP 传输 | stdio 优先，HTTP `/mcp` 可选 |
| 7 | MCP SDK | 官方 `mcp` 优先；打包失败则退最小实现 |
| 8 | 是否允许 API 写 `setting.ini` | 不允许（只读脱敏视图） |
| 9 | 是否接 Nexora 许可证 | v1 不接，仅本地 token |
| 10 | 是否默认开启无头 | 是（`browser.headless=true`），需要可见浏览器时显式 `false` |
| 11 | `dwell=0` 测试模式 | 默认禁止，需 `allow_test_mode=true` |
| 12 | GUI 是否同版本改造 | 否，Phase 7 独立立项 |

---

## 十三、里程碑与推荐顺序

```mermaid
gantt
    title KunKun API 能力落地节奏（单人日）
    dateFormat  YYYY-MM-DD
    axisFormat  %m-%d
    section 契约与骨架
    Task1 契约/错误码        :t1, 2026-11-24, 1d
    Task2 副作用消除         :t2, after t1, 1d
    Task5 服务骨架           :t5, after t2, 1d
    section 执行内核
    Task3 Context/VisitHost  :t3, after t2, 2d
    Task4 SessionRunner      :t4, after t3, 2d
    Task6 Supervisor         :t6, after t5, 2d
    section 对外能力
    Task7 事件/回调          :t7, after t6, 1d
    Task8 结果/产物          :t8, after t7, 1d
    Task9 资源接口           :t9, after t8, 1d
    Task10 MCP/AI 文档       :t10, after t9, 1d
    Task11 安全/限流         :t11, after t10, 1d
    section 交付
    Task12 测试/打包/发版    :t12, after t11, 2d
```

| 里程碑 | 内容 | 出口标准 | 累计人日 |
|---|---|---|---|
| **M1 可预览** | Task 1-2 | `preview` 能返回设备/代理/耗时计划 | 2 |
| **M2 可执行** | Task 3-4 | 命令行跑通一次真实任务并落结果 | 6 |
| **M3 可调用** | Task 5-6 | HTTP 创建 → 执行 → 查询闭环 | 9 |
| **M4 可交付** | Task 7-9 | 事件/结果/资源齐全，AI 可读 | 12 |
| **M5 可上线** | Task 10-12 | MCP 可用、安全加固、打包发版 | 17 |

**推荐实施顺序**：Task 1 → 2 → 5（先让壳能起来，成本最低、反馈最快）→ 3 → 4 → 6 → 7 → 8 → 9 → 10 → 11 → 12；Task 13 单独立项。

---

## 附：与既有约定的衔接

- **入口范式**：`main.py --api-serve` 与 `--oauth-launch`（`main.py:26-41`）完全对称：flag 常量放 `config/configs.py`，函数内延迟 import，异常统一转错误码并 `sys.exit(1)`。
- **服务范式**：路由平铺 + 中文 `summary` + `HTTPException` 中文 detail + `db_path` 注水测试（照 `probe_service/`）。
- **测试范式**：`autouse` fixture + `tmp_path` + `monkeypatch` 路径常量，`# 1.` 编号走完整生命周期用例。
- **文档范式**：本计划书沿用 `docs/plans/` 命名与章节风格；交付时补 `api_service/README.md`、`docs/api/kunkun-ai-skill.md`、`docs/api/curl-examples.md`。

---

本方案确认后，将按 Task 1 起逐项落地；每个 Task 合入前跑 `uv run pytest -q` 与 `uvx ruff check .`，并在发版报告中记录验证命令与结果。
