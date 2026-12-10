# KunKun 浏览器自动化内核迁移计划书（Playwright → nodriver）

> **计划编号**：PLAN-20261123-NODRIVER
> **关联需求**：「把 KunKun 的 Playwright 替换为 nodriver 框架」
> **技术选型**：nodriver（CDP 直连，Chrome / Edge）+ Playwright（保留为 Firefox 内核与回滚通道）
> **新增目录**：`libs/browser_driver/`（浏览器内核抽象层）
> **一句话方案**：先把「页面操作」从 Playwright 类型收敛成一个小而稳定的 `BrowserDriver` 契约（约 20 个方法），再用 nodriver 实现其中的 Chromium 后端，通过 `KUNKUN_BROWSER_DRIVER` 灰度开关逐模式切换；Firefox 路径在当前技术栈下无法用 nodriver 实现，明确保留 Playwright。
> **基线版本**：App `2.5.0` / Python 包 `0.2.0`（分支 `master`，提交 `d3eade1`，工作区干净）
> **目标版本**：App `2.6.0` / Python 包 `0.3.0`
> **编写时间**：2026-11-23

---

## 一、背景与目标

### 1.1 现状盘点

KunKun 当前的浏览器自动化完全建立在 Playwright 上，浏览器内核按「用户是否勾选外部浏览器」二选一：

| 维度 | 现状 | 证据 |
|---|---|---|
| 依赖声明 | `playwright>=1.58.0`（Python 包）；浏览器二进制由缓存或内置目录提供 | `pyproject.toml:7-23`、`README.md:36-56` |
| GUI 任务启动 | `async_playwright()` → `chromium.launch()` / `firefox.launch()` | `libs/KunScan.py:1463`、`:1641` |
| 引擎任务启动 | 同一套语义，收敛到 `async_playwright()` 一处 | `libs/kunkun_engine/session.py:311` |
| OAuth 登录入口 | `launch_persistent_context`（独立入口，不跑扫码任务） | `libs/oauth_login.py:573-584` |
| 指纹注入 | `context.add_init_script(...)` 四次注入 | `libs/Ruln.py:2146-2601` |
| 页面操作 | `goto / evaluate / screenshot / wait_for_* / locator / frames / mouse` | `libs/kunkun_engine/visit.py:140-155`、`libs/kunkun_engine/automation.py:52-69`、`libs/captcha_solver.py:984-1637`、`libs/simulateHuman.py:115-341` |
| 打包 | `--add-data=firefox:firefox`（约 308MB）随包分发 | `build.ps1`、`tools/pyinstaller_datas.py:20` |

**关键事实**：`auto` 与「未勾选 Chrome」都走 **Firefox**（`libs/KunScan.py:243`，`libs/kunkun_engine/session.py:153-155`），只有显式勾选外部浏览器 / `spec.device.engine=chromium` / `--oauth-launch --browser chrome` 才走 **Chromium**。也就是说 **Firefox 是主力内核，Chromium 是可选内核**。

### 1.2 为什么考虑 nodriver

1. **反检测面更小**：Playwright 会暴露 `navigator.webdriver`、`window.__playwright`、cdc 变量，以及 `Runtime.enable` 带来的 JS 执行环境差异；Ruln 目前需要用大量 JS 去「抹掉」这些痕迹（`libs/Ruln.py:88-140` 的 `anti_debug_bypass_js`，其中 `:277` 就在处理 `__playwright` / `__pw_manual`）。nodriver 通过纯 CDP 驱动，默认不注入上述特征。
2. **原生浏览器对象模型**：`Tab`（标签页）/ `Element`（DOM 节点）/ `Browser`，配合 `cdp.*` 直接下发协议命令，能拿到 Playwright 抽象背后的 `Page.navigate`、`Input.dispatch*`、`Page.addScriptToEvaluateOnNewDocument`。
3. **仍是 Python 异步栈**：`await nodriver.start(config)` 与现有 `asyncio.run(...)` 调用形态一致，不需要改线程模型（约束 C3）。
4. **依赖面小**：只有 `mss`、`websockets>=14`、`deprecated` 三个运行时依赖（已核对 PyPI 元数据，最新版 0.50.99）。

### 1.3 目标

| 编号 | 目标 | 可验证口径 |
|---|---|---|
| **G1** | Chromium 访问链路完全由 nodriver 驱动，Playwright 不再出现在该路径 | `KUNKUN_BROWSER_DRIVER=nodriver` + `engine=chromium` 时，`sys.modules` 中不出现 `playwright`，任务仍成功 |
| **G2** | 对外契约零破坏：`TaskSpec`、API / MCP 响应字段、`上粉记录.json` 结构不变 | OpenAPI 快照、`tests/test_task_report.py`、`tests/test_engine_spec.py` 全绿 |
| **G3** | 页面操作收敛到单一抽象，业务模块不再直接触碰内核 API | `libs/` 下除 `browser_driver/` 外无 `playwright` / `nodriver` 直接调用（白名单校验测试） |
| **G4** | 指纹仍稳定生效：同一 device + seed 在 nodriver 下产出的指纹与 Playwright 下语义一致 | 指纹对照报告（`docs/reports/`）逐项对比 UA、platform、maxTouchPoints、WebGL、Canvas、时区 |
| **G5** | 可灰度、可回滚：任一模式可单独切回 Playwright，不需要回退版本 | `KUNKUN_BROWSER_DRIVER` / spec 字段切换后行为不变 |

### 1.4 非目标（本计划明确不做）

- **不承诺「彻底移除 Playwright」**：nodriver 只能驱动 Chromium 系浏览器（`nodriver/core/config.py:find_chrome_executable`、`Config.browser_executable_path` 均为 Chrome/Chromium 语义），而 `auto` 语义等价于 Firefox（`libs/KunScan.py:243`）。要彻底移除 Playwright，必须先**放弃 Firefox 内核**并迁移 `firefox_fingerprint_prefs`（`libs/Ruln.py:1909`）与 Firefox 专用指纹层——这是一次独立的重大产品变更，单独立项。
- **不改 GUI 交互与视觉**：不新增窗口、不改 `ui/GUI.ui`。
- **不改设备库与设备选择**：`DeviceDataDecode/Encode` 的格式、字段、烘焙流程一律不动。
- **不替换验证码 / 自动点击的视觉模型调用**，只替换它们的浏览器操作底座。
- **不改 API 服务契约、鉴权、限流、审计**。
- **不改 `probe_service/` 与 `scripts/` 下的一次性探测脚本**（各自独立，不随主程序发版）。

---

## 二、现状基线与约束

### 2.1 归属矩阵：谁在真正「用」浏览器

| 调用方 | 使用的是什么 | 迁移结论 |
|---|---|---|
| `libs/KunScan.py:1463 / :1641` | `async_playwright` + `chromium/firefox.launch` + `new_context` | **必须迁**：切到 `browser_driver`，Firefox 分支继续由 Playwright 后端提供 |
| `libs/kunkun_engine/session.py:311` | 同上（引擎侧唯一启动点） | **必须迁**：nodriver 后端的主接入点 |
| `libs/kunkun_engine/visit.py` | `page.goto / evaluate / screenshot / close / context.new_page` | **必须迁**：全部走 `BrowserDriver` |
| `libs/kunkun_engine/automation.py` | `wait_for_load_state / locator().wait_for / screenshot / pause` | **必须迁** |
| `libs/captcha_solver.py` | `evaluate / frames / mouse / wait_for_timeout / wait_for_load_state / screenshot` | **必须迁**（全链路最重的一块） |
| `libs/simulateHuman.py` | `screenshot / mouse / frames` | **必须迁** |
| `libs/automation_recorder.py` | `evaluate / frames / screenshot` | **必须迁** |
| `libs/automation_rule_matcher.py` | `evaluate` | **必须迁** |
| `libs/oauth_login.py:573` | `launch_persistent_context` | **必须迁**：入口独立，但同样直接依赖 Playwright 类型 |
| `libs/Ruln.py:2146` | `context.add_init_script` | **必须迁**：改为 `driver.add_init_script` |
| `libs/browser_paths.py` | 只解析**磁盘路径**（含 `ms-playwright` 缓存可执行文件） | **改注释不改用途**：明确是「可执行文件解析」而非「Playwright 依赖」 |
| `scripts/*.py`、`docs/exports/*.py` | 一次性探测 / 逆向脚本 | **不迁**，保持现状 |

### 2.2 六个硬约束（决定迁移形态）

| 编号 | 约束 | 后果 | 证据 |
|---|---|---|---|
| **C1** | nodriver **只支持 Chromium 系浏览器**（`--remote-debugging-*` + CDP over WebSocket） | Firefox 路径无法迁移；「替换 Playwright」只能覆盖 Chromium 分支 | `nodriver/core/config.py`（`find_chrome_executable`）、`nodriver/core/util.py`（`start`） |
| **C2** | `auto` 内核 = Firefox | 不显式切 `engine=chromium` 的任务完全走不到 nodriver | `libs/KunScan.py:243`、`libs/kunkun_engine/session.py:153` |
| **C3** | 现有调用链是「线程 → `asyncio.run`」，不是常驻事件循环 | nodriver 的 `Browser` 绑定单个 loop，不能跨 loop 复用 | `libs/KunScan.py:2744`、`libs/kunkun_engine/runner.py` |
| **C4** | Playwright 的 `add_init_script` 是逐 context 且先于一切页面脚本 | nodriver 走 `Page.addScriptToEvaluateOnNewDocument`，需要保证注入先于首个业务脚本 | `libs/Ruln.py:2146`（「必须最早注入」注释） |
| **C5** | 帧模型不同：Playwright `page.frames` 是可 `evaluate` 的 `Frame` 对象；nodriver 是 `Tab` + `cdp.page.FrameTree` / attached target | 验证码与 simulateHuman 的 iframe 定位需要重写 | `libs/captcha_solver.py:1000-1010`、`libs/simulateHuman.py:275` |
| **C6** | 许可证：**nodriver 是 AGPL-3.0，Playwright 是 Apache-2.0**（两者不同） | 本次是**首次**向发行物引入 AGPL-3.0 义务，分发约束**加重**，需业务侧决策 | 实测 `nodriver-0.50.99.dist-info/METADATA`（`License: GNU AFFERO GENERAL PUBLIC LICENSE`）与 `playwright-1.58.0.dist-info/METADATA`（`License-Expression: Apache-2.0`） |

### 2.3 许可证结论（必读）

| 项 | 结论 |
|---|---|
| nodriver 许可证 | **AGPL-3.0**（传递依赖：`mss` MIT、`websockets` BSD 类、`deprecated` MIT） |
| Playwright 许可证 | **Apache-2.0**（宽松许可，允许闭源分发） |
| 现状 | 发行物当前只含 Apache-2.0 系依赖，**没有任何 copyleft 义务** |
| 本次影响 | **首次引入 AGPL-3.0**：分发闭源发行包时需要向接收者提供对应源码，义务等级**显著加重**，不是「不变」 |
| 决策归属 | 业务/法务决策，**不能由工程侧默认通过**；见 §11 确认项 #9 |
| 决策结果 | ✅ **2026-11-23 已由项目所有者确认：接受 AGPL-3.0**。前提是 KunKun 定位为开源项目，AGPL-3.0 与开源分发形态相容，不构成额外障碍 |
| 可解耦的工程价值 | `BrowserDriver` 抽象层（T1/T3/T5/T6）与具体后端无关，无论最终选哪个后端都可复用 |
| 备选后端（若 AGPL 不可接受） | **Playwright 原生 CDP**：已装包内确有 `context.new_cdp_session()` + `CDPSession.send(method, params)`（`.venv/.../playwright/async_api/_generated.py:13670`、`:13698`），与本项目现有依赖同源、同为 Apache-2.0，无需新增依赖。改造成本 = 只替换 `nodriver_backend.py` 一个文件 |
| 不做的事 | 不走「修改 nodriver 源码后私有分发」的路线，避免 AGPL 修改物义务 |

> **订正记录（2026-11-23）**：本节初稿据 PyPI 页面元数据写成「nodriver 与 Playwright 都是 AGPL-3.0、义务等级不变」，与实测不符。执行 t2 的成员在 `THIRD_PARTY_NOTICES.md` 中按发行包 `METADATA`/`LICENSE` 实测核对后提出偏差，本表已按实测修正。

> **决策记录（2026-11-23，项目所有者）**：接受 AGPL-3.0。理由：KunKun 定位为开源项目，AGPL-3.0 的 copyleft 义务与开源分发相容。同时明确节奏——**先把本地版本完善到位，再进入开源测试阶段**；本版不做对外发布。

> **遗留项（不属本计划范围，开源阶段处理）**：仓库当前**没有 LICENSE 文件**，远端为私有 Gitee 仓库。既然发行物将含 AGPL-3.0 组件，项目自身许可证建议同样采用 AGPL-3.0（避免与依赖的 copyleft 条款冲突），但这是开源首发时的独立决策，本计划不代行。

---

## 三、总体架构

### 3.1 分层

```mermaid
flowchart TB
    subgraph Callers["调用方"]
        GUI["GUI 任务链路<br/>libs/KunScan.py"]
        ENG["引擎任务链路<br/>libs/kunkun_engine/*"]
        OAUTH["OAuth 入口<br/>libs/oauth_login.py"]
    end

    subgraph Driver["libs/browser_driver/（新增抽象层）"]
        IFACE["contract.py<br/>BrowserDriver / DriverPage / DriverContext 协议"]
        SEL["selector.py<br/>内核与后端选择规则"]
        ND["nodriver_backend.py<br/>Chromium：CDP 直连"]
        PW["playwright_backend.py<br/>Firefox / 回滚通道"]
    end

    LIB["业务层（只依赖契约）<br/>visit · automation · captcha_solver<br/>simulateHuman · automation_recorder · Ruln"]

    GUI --> IFACE
    ENG --> IFACE
    OAUTH --> IFACE
    IFACE --> SEL
    SEL --> ND
    SEL --> PW
    LIB --> IFACE
```

### 3.2 内核选择规则（新增，替代现有二分）

| 条件 | 内核 | 后端 |
|---|---|---|
| `engine=auto`（默认）且未勾选外部浏览器 | Firefox | **Playwright**（不变） |
| `engine=auto` 且 `KUNKUN_BROWSER_DRIVER=nodriver` 且 Firefox 不可用 | Chromium | nodriver |
| `engine=chromium`（显式勾选外部浏览器 / API 指定） | Chromium | nodriver（`KUNKUN_BROWSER_DRIVER=nodriver`，默认）或 Playwright（`=playwright`） |
| 目标站命中 `is_browserscan_url` | Firefox | Playwright（保持现有强制规则，`libs/KunScan.py:1468`） |
| 代理为 `http(s)://` 且内核为 Firefox | Chromium | 按上一行规则（保持现有回退，`libs/kunkun_engine/session.py:313`） |

> **设计原则**：内核选择（Gecko / Blink）与驱动实现（Playwright / nodriver）**解耦**。选择规则收敛到 `libs/browser_driver/selector.py` 一个纯函数，`KunScan` 与 `engine/session` 都调用它，消除两份复制粘贴。

### 3.3 新增目录

```text
libs/browser_driver/
├── __init__.py              # 导出 open_session() / select_engine()
├── contract.py              # BrowserDriver / DriverContext / DriverPage / DriverFrame 协议
├── selector.py              # 内核与后端选择规则（纯函数，可单测）
├── errors.py                # DriverError（统一 launch/navigation/extract 失败语义）
├── options.py               # LaunchOptions 数据类（headless/proxy/args/viewport/UA/设备记录）
├── playwright_backend.py    # Playwright 后端（Firefox 主力 + Chromium 回滚）
└── nodriver_backend.py      # nodriver 后端（Chromium）
tests/
├── test_driver_contract.py  # 协议一致性：两个后端都满足同一契约
├── test_driver_selector.py  # 选择矩阵
├── test_driver_nodriver.py  # 单测：以 fake CDP 传输验证调用序列
└── test_driver_parity.py    # 真浏览器对照（缺 Chrome 则 skip）
```

### 3.4 依赖方向铁律

- 业务层（`visit / automation / captcha_solver / simulateHuman / automation_recorder`）**只 import `libs.browser_driver.contract`**，既不 import `playwright`，也不 import `nodriver`。
- 后端模块才能 import 各自 SDK；`playwright_backend.py` 与 `nodriver_backend.py` **互不 import**。
- `browser_driver` 不 import PySide6、不 import `libs.KunScan`（延续引擎包的既有铁律，见 `libs/kunkun_engine/__init__.py:1-15`）。

---

## 四、核心设计

### 4.1 `BrowserDriver` 契约（唯一新增抽象）

只收敛**当前真实使用到**的能力，不做 Playwright 全量再实现。方法集合以 §2.1 的调用点为依据。

| 方法 | 语义 | 对应 Playwright | 对应 nodriver |
|---|---|---|---|
| 启动 | `async launch(options) -> BrowserDriver` | `chromium/firefox.launch` | `nodriver.start(Config(...))` |
| 上下文 | `async new_context(options) -> DriverContext` | `browser.new_context` | `Browser.create_context()` |
| 新页面 | `async new_page() -> DriverPage` | `context.new_page` | `Browser.get(new_tab=True)` |
| 关闭浏览器 | `async close()` | `browser.close` | `Browser.stop()` |
| 注入 | `async add_init_script(js)` | `context.add_init_script` | `cdp.page.add_script_to_evaluate_on_new_document` |
| 导航超时 | `set_default_navigation_timeout(ms)` | 同名 | 驱动层变量，由 `navigate` 的 `asyncio.wait_for` 执行 |
| 导航 | `async navigate(url, wait_until="domcontentloaded", timeout_ms)` | `page.goto` | `cdp.page.navigate` + `Page.lifecycleEvent` |
| 执行 | `async evaluate(js, arg=None)` | `page.evaluate` | `Tab.evaluate(return_by_value=True)`，arg 走序列化（§4.3） |
| 截图 | `async screenshot(path=None, type="png", quality=None, full_page=False, scale="device") -> bytes` | `page.screenshot` | `Tab.save_screenshot(..., as_base64=True)` + base64 解码；`scale="css"` 时须把图像素缩到 CSS 视口尺寸 |
| 等待加载 | `async wait_for_load_state(state, timeout_ms)` | 同名 | `Page.lifecycleEvent` |
| 等待选择器 | `async wait_for_selector(selector, state, timeout_ms)` | 同名 | `Tab.wait_for(selector, timeout)` |
| 短暂等待 | `async wait(ms)` | `wait_for_timeout` | `asyncio.sleep` |
| body 可见 | `async wait_body_visible(timeout_ms)` | `locator("body").wait_for(state="visible")` | `Tab.wait_for("body")` + `getBoundingClientRect` 轮询 |
| 帧列表 | `frames() -> list[DriverFrame]` | `page.frames` | `Tab.get_frames()` / `cdp.page.FrameTree` |
| 主帧 | `main_frame` | `page.main_frame` | `Tab.get_frame_tree().frame` |
| 鼠标 | `async mouse_move / click(x, y, steps)` | `page.mouse` | `Tab.mouse_move / Tab.mouse_click`（内部即 `Input.dispatchMouseEvent`） |
| 触摸 | `async touch_tap(x, y)` | `page.touchscreen.tap` | `Input.dispatchTouchEvent` |
| 键盘 | `async press(key)` | `page.keyboard.press` | `Input.dispatchKeyEvent` |
| 当前 URL | `url` 属性 | `page.url` | `Tab.target.url` |
| 人工暂停 | `async pause()` | `page.pause` | **不支持**（见 §4.6） |
| 关闭页面 | `async close()` | `page.close` | `Tab.close()` |

> **刻意不做**：不实现 `locator` 完整链、不实现 `route` / `expect` / `query_selector_all`。业务层唯一用到的 `locator("body").wait_for` 已由 `wait_body_visible` 取代。

### 4.1.1 两条易被忽略但会静默出错的语义（t3 交付后补记）

**① `scale="css"` 不是无关紧要的装饰参数。** 业务侧有 4 处硬传它（`libs/captcha_solver.py:1935/1938`、`libs/simulateHuman.py:115/147`），语义是「截图像素尺寸 == CSS 视口尺寸」。`libs/captcha_solver.py:1927` 的注释写明它用于避免「高 DPR 设备上因像素空间不一致导致的『识别正确但点击偏移』」——这是本项目**已修复过一次**的线上 bug 类别。后端若「接受但忽略」该参数，在 3x DPR 设备上截图会是 3 倍尺寸，大模型返回的坐标映射回 CSS 空间即整体偏移。**验收要求：高 DPR 组合（393×852 / pixelRatio 3）下断言 `scale="css"` 的图片尺寸等于视口尺寸。**

**② 代理字符串可能不带协议头，且 seed 依赖原文。** 项目现状是 `setting.ini` 存的就是裸 `ip:port`，`config/configs.py:185` 的 `DEFAULT_PROXY_SCHEME = "socks5"` 与 README 均规定「裸 ip:port 按 SOCKS5 处理」。因此：

- `LaunchOptions` 必须接受裸 `ip:port`（初版 `_normalize_proxy` 会抛 ValueError，与项目现实冲突，已在 t6 修正）；scheme 解析交给后端内部的 `parse_proxy_server`，调用点不做归一化改写。
- `fingerprint_seed`（`libs/kunkun_engine/session.py:328-333`）用**调用方传入的原始 proxy 字符串**拼接（`{proxy or 'no-proxy'}`）。接线后必须继续用原文——一旦改用归一化值，seed 变化会导致 `build_fingerprint_profile` 产出与迁移前不同，T7 对照会把「换了 seed」误报成「换了内核导致的差异」。
- 调用顺序同样不能丢：迁移前是 `new_context()` **之后**单独调 `context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)`（`libs/kunkun_engine/session.py:375`、`libs/KunScan.py:1566/1737`），后端不会自动调用。

### 4.2 nodriver 后端关键实现要点

| 要点 | 落地方式 | 风险控制 |
|---|---|---|
| **启动** | `Config(browser_executable_path=resolve_chrome_path(), user_data_dir=<runs/<task>/profile>, headless=..., browser_args=[...], lang="zh-CN")` | 路径解析复用 `libs/browser_paths.py`；profile 目录落 `runs/<task_id>/`，复用 API 计划书的目录隔离 |
| **视口与移动仿真** | `Emulation.setDeviceMetricsOverride(width, height, deviceScaleFactor, mobile)` + `Emulation.setTouchEmulationEnabled(enabled=true, maxTouchPoints)` | 与 Playwright `new_context(viewport/is_mobile/has_touch)` 的底层语义等价 |
| **UA / 语言头** | `Emulation.setUserAgentOverride(ua, accept_language)` + `Network.setExtraHTTPHeaders` | 与 `libs/kunkun_engine/session.py:358-376` 的 context 参数一一对应 |
| **注入顺序（C4）** | 创建目标标签页后立即 `add_script_to_evaluate_on_new_document`，并 `cdp.page.reload()` 一次，确保首个业务脚本前已注入 | 测试断言：注入后首帧 `navigator.webdriver` 已为 undefined |
| **帧模型（C5）** | `DriverFrame` = `(tab, frame_id)`；`evaluate` 走 `Runtime.evaluate(context_id=...)`，context 由 `Runtime.executionContextCreated` 事件按 frame 绑定 | 无参 iframe 脚本原样复用；带参脚本见 §4.3 |
| **代理** | SOCKS5 / HTTP 统一走 `--proxy-server=`；带认证走上下文级 `proxy_server` 或凭据扩展 | 与现状（Playwright `proxy` + Firefox prefs）行为对齐；`proxy_can_connect_target_url` 预检保留 |
| **反检测** | 不额外打补丁；Ruln 的 `anti_debug_bypass_js` 保留（换内核后仍需覆盖常见探测） | 对照报告验证 |
| **事件循环** | 每个 `open_session()` 内 `asyncio.run` 一次，`finally: browser.stop()` | 与现有线程模型一致（C3） |

### 4.3 参数化脚本与帧参数（**最大工作量点**）

`page.evaluate(script, arg)` 在 nodriver 侧没有「参数对象」，必须把参数**安全地序列化进脚本**：

```python
# libs/browser_driver/nodriver_backend.py
async def evaluate(self, js: str, arg: dict | None = None):
    expression = js
    if arg is not None:
        literal = json.dumps(arg, ensure_ascii=False)
        if js.lstrip().startswith(("(", "()", "async")):
            expression = f"({js})({literal})"          # 函数 / 箭头形态
        else:
            expression = f"(() => {{ const __arg = {literal}; {js} }})()"
    return await self._tab.evaluate(expression, return_by_value=True)
```

**待改造的带参脚本清单**（必须逐个核对参数形态，不能一刀切）：

| 位置 | 脚本 | 形态 |
|---|---|---|
| `libs/captcha_solver.py:1011`、`:1058`、`:1109` | `EDITABLE_POINT_SCRIPT` | `{x, y}` |
| `libs/captcha_solver.py:1032`、`:1081`、`:1137`、`:1241`、`:1284`、`:1310` | iframe 内焦点 / 输入脚本 | `{x, y}` / `{text}` |
| `libs/simulateHuman.py:234`、`:299` | iframe 信息采集 | 有参 |
| `libs/automation_recorder.py:208`、`:231` | 选择器可见性 | 有参 |

> **验收要求**：凡改造过的脚本，必须在 `tests/test_driver_parity.py` 中有「同参数 → 同返回值」断言。

### 4.4 指纹注入适配

`libs/Ruln.py` 的 JS **本身与内核无关**，只需换注入通道：

| 现状 | 迁移后 |
|---|---|
| `await context.add_init_script(anti_debug_bypass_js())` | `await ctx.add_init_script(anti_debug_bypass_js())`（契约同名，业务零改动） |
| `firefox_fingerprint_prefs(...)`（`libs/Ruln.py:1909`） | **保留**，仅 `playwright_backend` 使用 |
| `chromium_webrtc_args()`（`libs/Ruln.py:1886`） | 保留，并入 nodriver 的 `browser_args`（去掉 Playwright 专有冗余项） |
| UA / platform / 触摸由设备记录 + 注入双保险 | 增加 `Emulation.*` 第三重保证 |

**Firefox 专用分支**（`libs/Ruln.py:1035-1051`、`:1455` 的 moz\* 删除逻辑）在 Chromium 下自动空转，无需改动。

### 4.5 与现有引擎的关系

- `libs/kunkun_engine/session.py` 是**唯一**需要改启动逻辑的引擎模块：`async_playwright()` → `browser_driver.open_session(options)`；访问编排、自动化、hooks、错误映射保持不变。
- `SessionResult` 字段（`landing_url / clicked / captcha_solved / dwell_seconds / outbound_ip / error`）零变更，下游 `runner.py`、`api_service/` 无需改动。
- `libs/KunScan.py` 两处 `async_playwright()` 同样替换；GUI 侧 `--window-position={x},{y}` 改为 `Config.browser_args` 追加，**headless 时忽略**。

### 4.6 明确的能力降级清单

| 能力 | Playwright | nodriver | 处置 |
|---|---|---|---|
| `page.pause()`（录制时人工介入） | 支持 | 不支持 | nodriver 后端记录告警并降级为「等待 dwell」；**录制功能在 nodriver 下标记实验性** |
| `locator(...)` 链式 API | 支持 | 无 | 唯一用法 `locator("body")` 已被 `wait_body_visible` 覆盖 |
| Firefox 内核 | 支持 | 不支持 | 保留 Playwright 后端（C1） |
| `launch_persistent_context`（OAuth 入口） | 支持 | 用 `user_data_dir` 直连 | **灰度分派**（t6 实施后确认）：Chromium + 默认 nodriver 走 `open_session`，`user_data_dir` 作为持久 profile；Firefox 内核与 `KUNKUN_BROWSER_DRIVER=playwright` 回滚路径**保留** `launch_persistent_context`。原因：契约没有 persistent context 与页面事件 API，强行统一会丢掉 `--user-data-dir` 的持久登录。给 `playwright_backend` 增加 persistent 支持列为可选后续 |
| 跨域 iframe 访问 | 支持 | 需 attached target | 验证码路径只访问同源 iframe（`libs/captcha_solver.py:1157` 注释），跨域帧返回空并降级 |
| `page.content()` / `frame.content()` | 支持 | **契约未收录** | 统一改用 `evaluate("new XMLSerializer().serializeToString(document)")`。用 XMLSerializer 而非 `outerHTML`，因为后者丢 doctype 而 Playwright 的 `content()` 保留 doctype，录制产物需保持可比。调用点仅 `libs/automation_recorder.py:149/181/206`（t1 完成后实测） |
| `page.context` | 支持 | **契约未收录** | `libs/automation_recorder.py:206` 的 `getattr(page, "context", None)` 是原有防御式写法，契约无此成员时静默跳过「跨域 iframe 另开标签页抓 DOM」分支。**不为它造 context 传递路径**——录制在 nodriver 下本就是实验性降级；需要录制时切 `KUNKUN_BROWSER_DRIVER=playwright` 即可，能力不丢 |

---

## 五、配置与开关

### 5.1 新增常量（`config/configs.py`）

```python
# 浏览器内核驱动：nodriver=Chromium 走 CDP 直连；playwright=全部走 Playwright（回滚通道）
BROWSER_DRIVER = "nodriver"           # 环境变量 KUNKUN_BROWSER_DRIVER 优先
BROWSER_DRIVER_ALLOWED = ("nodriver", "playwright")
NODRIVER_HEADLESS_DEFAULT = True
NODRIVER_PROFILE_DIR_NAME = "chrome-profile"
NODRIVER_START_TIMEOUT_SECONDS = 30
NODRIVER_NAVIGATE_TIMEOUT_MS = PAGE_GOTO_TIMEOUT_MS   # 复用既有常量
```

### 5.2 Spec 字段（`libs/kunkun_engine/spec.py`）

| 字段 | 类型 / 默认 | 说明 |
|---|---|---|
| `browser.driver` | `auto \| nodriver \| playwright`，默认 `auto` | `auto` 跟随 `configs.BROWSER_DRIVER`；显式值只对 Chromium 生效，Firefox 强制 `playwright` |

> 对外契约只**新增**一个可选字段，默认值保持既有行为；OpenAPI 快照向后兼容（新增可选字段不破坏既有响应）。

### 5.3 灰度顺序

| 阶段 | 覆盖模式 | 开关 |
|---|---|---|
| 灰度 1 | `browser` 模式 + `engine=chromium` | `KUNKUN_BROWSER_DRIVER=nodriver` |
| 灰度 2 | 全模式 + `engine=chromium`（微信 / QQ / Soul 勾选外部浏览器） | 默认开启 |
| 灰度 3 | OAuth 入口 | `--browser chrome` 且 driver=nodriver |
| 稳定 | 全量 | 移除实验标记，Playwright 仅服务 Firefox |

---

## 六、实施任务拆解

> 每个 Task 都以「既有全部测试通过」为前提；改动的业务模块必须保持对外函数签名不变。

### Task 1：契约与选择规则（0.5d）

- **目标**：冻结 `BrowserDriver / DriverContext / DriverPage / DriverFrame` 协议与内核选择纯函数。
- **文件**：新建 `libs/browser_driver/{__init__,contract,selector,options,errors}.py`、`tests/test_driver_contract.py`、`tests/test_driver_selector.py`。
- **步骤**：① 按 §4.1 定义 `Protocol` 与 `LaunchOptions`；② `select_engine(engine, chrome_flag, driver_pref, target_url, proxy)` 实现 §3.2 矩阵；③ `DriverError` 映射到 `ErrCode.BROWSER_LAUNCH_FAILED`。
- **验证**：`uv run pytest tests/test_driver_selector.py tests/test_driver_contract.py -q`；矩阵覆盖 12 种组合。

### Task 2：Playwright 后端（0.5d）

- **目标**：把现有 `async_playwright` 逻辑原样沉入 `playwright_backend.py`，行为零变化。
- **文件**：新建 `libs/browser_driver/playwright_backend.py`。
- **步骤**：① 平移 `libs/kunkun_engine/session.py:311-415` 的启动块；② `DriverFrame` 包装 Playwright `Frame`；③ `screenshot` 保持 `type/quality/scale` 三参语义（含既有「仅 .jpg/.jpeg 传 jpeg」规则）。
- **验证**：`uv run pytest tests/test_browser_paths.py tests/test_scan_mode.py -q`。

### Task 3：业务层改走契约（1.5d，最大工作量）

- **目标**：`visit / automation / captcha_solver / simulateHuman / automation_recorder / automation_rule_matcher` 全部只依赖契约。
- **文件**：修改上述 6 个模块 + `libs/kunkun_engine/session.py` + `libs/KunScan.py`。
- **步骤**：① `page.xxx` → `DriverPage.xxx` 逐处替换；② `page.frames` → `driver.frames()`；③ `page.mouse.move/click` → `mouse_move/click`；④ `page.locator("body").wait_for` → `wait_body_visible`；⑤ `page.wait_for_timeout(ms)` → `wait(ms)`；⑥ `context.new_page()` 契约同名直接保留。
- **验证**：`uv run pytest tests/test_visit_sequence.py tests/test_automation_end_to_end.py tests/test_captcha_solver.py tests/test_simulate_human.py tests/test_automation_recorder.py tests/test_engine_visit.py tests/test_engine_runner_unit.py -q` 全绿；新增白名单测试断言 `libs/` 除 `browser_driver/` 外不 import `playwright` / `nodriver`。

### Task 4：nodriver 后端（2d）

- **目标**：Chromium 全链路可由 nodriver 驱动。
- **文件**：新建 `libs/browser_driver/nodriver_backend.py`、`tests/test_driver_nodriver.py`。
- **步骤**：① 启动（`Config` + `nodriver.start`）；② 视口 / UA / 触摸（`Emulation.*`）；③ `add_init_script` 与注入顺序（C4）；④ `navigate` 的 `domcontentloaded` 语义；⑤ `evaluate(arg)` 序列化（§4.3）；⑥ 帧（C5）；⑦ 截图（base64 → bytes）；⑧ 错误映射。
- **验证**：`uv run pytest tests/test_driver_nodriver.py -q`（fake CDP 传输断言命令序列）；真实 Chrome 冒烟见 Task 7。

### Task 5：入口接线与灰度开关（0.5d）

- **目标**：`KunScan` / `engine/session` / `oauth_login` 三处统一走 `browser_driver.open_session`。
- **文件**：修改 `libs/KunScan.py:1463-1580`、`:1641-1740`、`libs/kunkun_engine/session.py`、`libs/oauth_login.py:573-584`、`config/configs.py`。
- **步骤**：① 新增常量；② spec 新增 `browser.driver`；③ 三处启动点替换；④ 保留 GUI「外部浏览器」勾选框语义。
- **验证**：`uv run pytest -q` 全绿；`uv run python main.py --oauth-launch --help` 正常。

### Task 6：依赖与打包（0.5d）

- **目标**：可安装、可打包。
- **文件**：修改 `pyproject.toml`（新增 `nodriver>=0.50,<0.51`）、`uv.lock`、`kunkun.spec`（新增 `nodriver` 相关 hiddenimports）、`THIRD_PARTY_NOTICES.md`。
- **步骤**：① `uv lock`；② Playwright **保留**（Firefox 仍需要）；③ `--add-data=firefox:firefox` 与 Playwright 浏览器缓存策略不变；④ 补 notices。
- **验证**：`uv run pytest tests/test_packaging_datas.py -q`；`uv run python -m py_compile` 全量编译通过。

### Task 7：真理集对照与验收（1.5d）

- **目标**：证明「换驱动不换效果」。
- **文件**：新建 `scripts/fingerprint_driver_compare.py`、`docs/reports/nodriver_migration_<日期>.md`。
- **步骤**：① 固定 20 台设备（Android / iPhone × 微信 / QQ / browser / Soul）；② 同一 URL 分别用 Playwright-Chromium 与 nodriver 各跑一次；③ 采集 `docs/fingerprint_runtime_comparison_report.md` 已定义的维度；④ 输出逐项对照表。
- **验证**：UA / platform / 触摸 / WebGL / Canvas / 时区 / `navigator.webdriver` 全部一致；差异项逐条给出原因或修复。

### Task 9（实施中发现，追加）：恢复受信按键事件（0.5d）

**为什么追加**：§4.1 契约只冻结了 `press(key)`，没有逐字输入与滚轮成员。t5 执行时因此把验证码答案输入从 `page.keyboard.type(text, delay=40)`（CDP 真实按键，`isTrusted=true`）退化为 JS 原生 setter + 合成 `input`/`change` 事件（`isTrusted=false`），分段滚动也从 `mouse.wheel` 退化为 `window.scrollBy`。

**为什么必须补**：本项目的核心价值是降低自动化检测面，用合成事件替代真实按键是反方向。虽然多数验证码在服务端校验提交值、不查事件可信性，但这是**已发生的静默能力退化**，不应作为「迁移完成」的状态交付。

**范围**：`contract.py` 补 `type_text(text, delay_ms=0)` 与 `wheel(dx, dy)`；两个后端各自实现（Playwright → `keyboard.type` / `mouse.wheel`；nodriver → 逐字符 `Input.dispatchKeyEvent` / `Input.dispatchMouseEvent(mouseWheel)`）；`captcha_solver` 与 `simulateHuman` 主路径改回真实输入，JS 实现降级为兜底保留。

**不在范围**：`libs/auto_reply.py`——当前管线里 `auto_reply_config` 恒为 `None`，属休眠代码，改动只会引入无关风险。

### Task 8：测试矩阵、发版与回归（1d）

- **目标**：可交付。
- **文件**：`config/configs.py`（版本三处）、`pyproject.toml`、`CHANGELOG.md`、`docs/releases/v0.3.0-<日期>.md`。
- **步骤**：① 全量 `uv run pytest -q`；② `uvx ruff check .`；③ 版本同步（§10.1 清单）；④ 发版报告按 `docs/releases/TEMPLATE.md`。
- **验证**：测试全绿；版本一致性测试绿；打包产物 `--api-serve` 与 GUI 启动均可用。

---

## 七、测试与验收

### 7.1 测试分层

| 层 | 工具 | 覆盖 | 需要真浏览器 |
|---|---|---|---|
| 契约 | `pytest` | `BrowserDriver` 协议、`LaunchOptions` 校验 | 否 |
| 选择 | `pytest` | §3.2 内核 / 后端矩阵 | 否 |
| 后端单测 | `pytest` + fake CDP 传输 | 命令序列、注入顺序、参数序列化、帧绑定 | 否 |
| 业务回归 | 既有 `tests/` | visit / automation / captcha / simulateHuman / recorder / engine | 否（fake page） |
| 服务层 | 既有 `api_service/tests/` | 契约快照、dry_run、resources | 否 |
| 对照 | 真 Chrome + 真 Firefox | 指纹、任务报告 | 是（缺浏览器则 `pytest.skip`，沿用 `tests/test_visual_html_workflows.py` 惯例） |

### 7.2 验收标准

| # | 验收项 | 通过口径 |
|---|---|---|
| 1 | Chromium 链路无 Playwright | `KUNKUN_BROWSER_DRIVER=nodriver` + `engine=chromium` 跑通一次任务，`sys.modules` 无 `playwright` |
| 2 | 业务层无内核直调 | 白名单测试：`libs/`（除 `browser_driver/`）零 `playwright` / `nodriver` import |
| 3 | 指纹等价 | 20 台设备对照报告，关键维度 100% 一致 |
| 4 | 报告字段等价 | 同 spec 在两种后端下 `上粉记录.json` 字段逐一相同（时间字段除外） |
| 5 | Firefox 不受影响 | `engine=auto` 路径全量测试通过，行为与迁移前一致 |
| 6 | 可回滚 | `KUNKUN_BROWSER_DRIVER=playwright` 后 Chromium 链路恢复到迁移前行为 |
| 7 | 验证码可用 | 真实验证码页面在 nodriver 下单轮识别 + 坐标点击成功 |
| 8 | 打包可用 | PyInstaller 产物 GUI 与 `--api-serve` 均可启动 |
| 9 | 一致性 | `uv run pytest -q` 全绿；`uvx ruff check libs/browser_driver` 无告警；版本三处一致 |
| 10 | 受信输入 | 验证码答案输入走 `type_text`（真实按键事件），JS setter 仅作兜底；分段滚动走 `wheel` |

> **关于 `uvx ruff check .`**：实测 ruff 0.17.6 对全仓报 **971 条**违规（UP025 438 / BLE001 166 / S110 50 / I001 44 / B008 38 / F401 36 …），HEAD 基线同样不干净，且 `pyproject.toml` 里**没有** `[tool.ruff]` 配置节——仓库从未有过绿的全仓 ruff。因此验收口径改为「新代码（`libs/browser_driver`）必须干净 + 本次改动不得在既有文件上新增违规」。全仓 ruff 治理（固定版本、补配置、清理存量）属于开源首发阶段议题，不在本计划范围。

### 7.3 性能关注点

| 指标 | 采集方式 | 预期 |
|---|---|---|
| 启动耗时 | 会话 `phase="launch"` 计时（`libs/kunkun_engine/session.py:308` 已有 phase 变量） | nodriver ≤ Playwright +20% |
| 单轮访问耗时 | `visit.completed` 的 `dwell_seconds` vs 实际 | 偏差 < 5% |
| 内存 | 每会话 RSS | nodriver ≤ Playwright |

---

## 八、风险与规避

| # | 风险 | 影响 | 规避 |
|---|---|---|---|
| **R1** | **Firefox 无法迁移**（C1/C2），「替换 Playwright」名不副实 | 需求预期落空 | §1.4 明确边界；如需彻底移除 Playwright，单独立项「放弃 Firefox 内核」（预估 3-5 人日，需重做 `firefox_fingerprint_prefs` 等价物与指纹回归） |
| **R2** | 注入时序错误导致反检测失效（C4） | 目标站识别自动化 | Task 4 显式 `reload` 一次 + 测试断言；对照报告覆盖 |
| **R3** | 参数化脚本序列化不兼容 | 验证码点选偏差 | §4.3 清单逐项核对 + parity 断言，禁止「先跑通再说」 |
| **R4** | 跨域 iframe 能力缺失（C5） | 部分验证码场景失败 | 现状仅访问同源帧（`libs/captcha_solver.py:1157`）；跨域返回空并降级，记录 `err_code` |
| **R5** | nodriver 是 **AGPL-3.0**（Playwright 是 Apache-2.0），引入即对发行物产生 copyleft 义务 | 闭源分发受限，法务风险 | ① 业务侧先决策（§11 #9）；② 后端隔离在 `nodriver_backend.py` 单文件，可整体替换为 Playwright 原生 CDP（`context.new_cdp_session`）；③ 锁定 `>=0.50,<0.51` 防 API 漂移 |
| **R6** | 业务层大面积改写引入回归 | 核心链路不可用 | Task 3 先「过契约不改行为」（Playwright 后端），再切 nodriver |
| **R7** | `page.pause()` 录制能力降级 | 录制规则功能受限 | 明确标注实验性，浏览器模式下提示切回 Playwright |
| **R8** | Playwright 无法移除导致依赖仍在 | 包体积不变 | 说明收益在「反检测面」与「控制精度」，不在体积 |
| **R9** | 现有测试有环境相关失败（本机 `OSError: [Errno 28] No space left on device` 导致 3 条 subprocess 用例失败，与本迁移无关） | 干扰验收判断 | Task 8 记录基线失败清单，逐条区分「环境问题 / 迁移问题」 |

---

## 九、里程碑与推荐顺序

```mermaid
gantt
    title KunKun nodriver 迁移节奏（单人日）
    dateFormat  YYYY-MM-DD
    axisFormat  %m-%d
    section 契约
    Task1 契约与选择规则      :t1, 2026-11-24, 1d
    Task2 Playwright 后端     :t2, after t1, 1d
    section 业务收敛
    Task3 业务层改走契约      :t3, after t2, 2d
    section nodriver
    Task4 nodriver 后端       :t4, after t3, 2d
    Task5 入口接线与开关      :t5, after t4, 1d
    section 交付
    Task6 依赖与打包          :t6, after t5, 1d
    Task7 对照与验收          :t7, after t6, 2d
    Task8 发版与回归          :t8, after t7, 1d
```

| 里程碑 | 内容 | 出口标准 | 累计人日 |
|---|---|---|---|
| **M1 契约就位** | Task 1-2 | 业务层可编译，Playwright 后端行为零变化 | 2 |
| **M2 内核无关** | Task 3 | 全量测试绿，业务层无内核直调 | 5 |
| **M3 可驱动** | Task 4-5 | Chromium 链路可由 nodriver 跑通一次真实任务 | 8 |
| **M4 可交付** | Task 6-8、Task 9 | 对照报告通过、打包可用、受信输入已恢复、发版完成 | 11.5 |

**推荐顺序**：Task 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8。**不要**先写 nodriver 后端——在业务层还绑着 Playwright 类型时写后端，会被反复返工。

---

## 十、发版衔接（沿用项目规范）

### 10.1 版本同步（与 `docs/plans/2026-11-23-kunkun-api-service-plan.md` §10.1 同一份清单）

1. `config/configs.py:30` `APP_VERSION` → `2.6.0`
2. `config/configs.py:31` `APP_VERSION_NOTE`
3. `config/configs.py:33` `PYPROJECT_PACKAGE_VERSION` → `0.3.0`
4. `config/configs.py:36` `RELEASE_NOTES` 头部插入
5. `pyproject.toml` 的 `version` / `[tool.kunkun.release].app_version` / `package_version`
6. `pyproject.toml` 的 `update_notes` 头部插入
7. `CHANGELOG.md` 新增 `## [2.6.0]`
8. `docs/releases/v0.3.0-<日期>.md`（按 `docs/releases/TEMPLATE.md` 12 节）
9. 提交信息：`feat(driver): Chromium 链路迁移至 nodriver，新增浏览器驱动抽象层（版本 2.6.0 / 包 0.3.0）`

### 10.1.1 发布形态约束（2026-11-23 确认）

本版是**本地完善版**，不是对外发布版：

- 不 push 到 `origin`（`https://gitee.com/cutebabylab/kunkun.git`），提交由队长统一决定与执行。
- 不大范围改动仓库可见性或开源元数据；开源首发（LICENSE、README 开源化、CI、贡献指南）作为**后续独立阶段**。
- 发版报告与 CHANGELOG 仍照常写，但定位为内部里程碑记录。

### 10.2 文档更新

| 文件 | 更新内容 |
|---|---|
| `README.md` | 「核心功能」中 Playwright 描述改为「Playwright（Firefox）+ nodriver（Chromium）」；新增 `KUNKUN_BROWSER_DRIVER` 说明 |
| `docs/plans/` | 本计划书：`docs/plans/2026-11-23-kunkun-nodriver-migration-plan.md` |
| `THIRD_PARTY_NOTICES.md` | 新增（Playwright **Apache-2.0** / nodriver **AGPL-3.0** / mss MIT / websockets BSD / deprecated MIT），发版说明必须写明「本次新增 AGPL-3.0 组件」 |

---

## 十一、执行前确认项（含默认方案）

| # | 确认项 | 默认方案（不额外确认即按此执行） |
|---|---|---|
| 1 | 是否接受「Firefox 保留 Playwright」 | **是**——nodriver 只支持 Chromium（C1），且 `auto` 语义就是 Firefox |
| 2 | 是否把默认内核从 Firefox 改为 Chromium | **否**——单独立项，不在本计划范围 |
| 3 | 灰度开关默认值 | `BROWSER_DRIVER=nodriver`，但仅对 `engine=chromium` 生效 |
| 4 | nodriver 版本约束 | `>=0.50,<0.51` |
| 5 | 是否更新 `uv.lock` | 是，随 Task 6 一起提交 |
| 6 | 录制功能在 nodriver 下的定位 | 降级为实验性，`pause()` 记录告警 |
| 7 | 是否同步迁移 `scripts/` 下的探测脚本 | **否** |
| 8 | 跨域 iframe 支持 | 不做，同源优先（与现状一致） |
| 9 | 许可证 | ✅ **已确认（2026-11-23）**：接受 nodriver 的 AGPL-3.0。因为项目定位为开源，copyleft 义务与分发形态相容。备选的 Playwright 原生 CDP 方案不启用，但保留在 §2.3 以备回退 |
| 11 | 本版发布形态 | **仅本地完善，不做公开发布**：不 push 到 origin、不做开源首发、不改仓库可见性；开源测试作为后续独立阶段 |
| 10 | 是否给 API 增加 `browser.driver` 字段 | 是，`auto` / `nodriver` / `playwright` 三值，默认 `auto` |

---

## 附：与既有约定的衔接

- **抽象层落位**：放 `libs/` 而非新顶层包，与 `libs/kunkun_engine/` 同级，符合 README「GUI 与后端逻辑分离，主要实现放在 `libs/` 下」的约定。
- **入口范式**：不改 `main.py` 的分派结构，`--oauth-launch` 只在内部换驱动。
- **测试范式**：`autouse` fixture + `tmp_path` + `monkeypatch`，真浏览器用例缺浏览器时 `pytest.skip`。
- **计划书范式**：沿用 `docs/plans/` 的「计划编号 / 关联需求 / 一句话方案 / 基线版本 / 章节编号」格式与 `mermaid` 图习惯。

---

本方案确认后，按 Task 1 起逐项落地；每个 Task 合入前跑 `uv run pytest -q` 与 `uvx ruff check .`，并在发版报告中记录验证命令与结果。

---

## 十二、实施结果与计划偏差（2026-11-24 复盘）

### 12.1 最终结果

| 项 | 计划 | 实际 |
|---|---|---|
| 任务数 | 8 个 Task | **19 个**（8 个原计划 + 11 个修复/复核轮次） |
| 全量测试 | 920 passed（基线） | **1232 passed**（新增 312 条，主要为驱动层） |
| 指纹对照 | 「关键维度 100% 一致」 | 19 维度 × 20 台设备 100%，语义自检 6/6 |
| 版本 | App 2.6.0 / 包 0.3.0 | 一致（本地版，未发布） |

### 12.2 计划没预料到的四件大事

**① fake-CDP 单测无法替代真机 —— 连续三次「单测假绿」**

| 轮次 | 单测状态 | 真机发现 |
|---|---|---|
| t4 完成 | 219 条 fake-CDP 全绿 | HTTP 请求头是宿主 HeadlessChrome 桌面 UA、innerWidth 756 |
| t13 完成 | 1226 条全量绿 | 跨站 OOPIF 根本没进 `frames()`（单测是手工塞 frame_tree 才绿的） |
| t17 完成 | 1232 条全量绿 | OOPIF 跨导航残留幽灵帧（单测没覆盖导航后清理） |

**教训**：只要被测对象是与浏览器内部行为耦合的适配层，fake 传输层的用例只能证明「我方按预期下发命令」，不能证明「浏览器按预期反应」。每一轮都必须有一次真机对照。

**② 自选指标集的 100% ≠ 等价**

t7 给出「19/19 维度、20/20 设备 100% 一致」，被当作强证据。t12 指出：那 19 个维度里**不包含** UA-CH、Accept-Language、帧缓存时序、认证代理——恰好是出问题的地方。指标集是自己选的，达到 100% 只证明「我关心的都对了」，不证明「该关心的都关心了」。

**③ 契约设计缺口是执行中才暴露的，且集中在「缝合处」**

计划书 §4.1 冻结的 21 成员契约，执行中先后补了 5 处：

| 缺口 | 何时暴露 | 谁的责任 |
|---|---|---|
| `screenshot(scale="css")` 语义 | t3 交付时提示 | 计划遗漏（§4.1 只写了 type/quality/full_page） |
| `page.content()` / `page.context` | t3 交付时提示 | 计划遗漏（§2.1 未逐方法核对） |
| `type_text` / `wheel` | t5 完成后审计发现 | **契约只给了 `press(key)`，导致验证码输入退化成合成事件** |
| `device_record` 该由谁派生仿真 | t7 真机对照 | t1/t4/t6 三个任务各自都对，接缝处无人负责 |
| 跨站 OOPIF 的可见性 | t13 交付后 | 计划假定 `frames()` 只需处理 getFrameTree，未考虑 OOPIF 是独立 target |

**教训**：抽象层设计最容易漏的不是单个方法，而是「谁负责把 A 的数据翻译成 B 的输入」。写契约时必须显式指定每个字段的**生产者**，而不只是消费者。

**④ 复核循环会无限膨胀，必须主动设底线**

t12（10 条）→ t14（9 条）→ t16（1 条新 blocker + 8 条已知风险）→ t18（pass）。若不设底线，第三轮仍会产出「10 条」，因为风险清单天然可以无限延伸。第三次修复时明确冻结「已知风险不阻断」清单后，循环才收敛。

### 12.3 最终交付状态

- **代码**：`libs/browser_driver/`（契约 + 双后端）、业务层六模块改走契约、三处入口统一接线、灰度开关与回滚通道。
- **能力**：Chromium 走 nodriver（CDP 直连）、Firefox 走 Playwright；`KUNKUN_BROWSER_DRIVER` 可整体回滚。
- **检测面**：UA / UA-CH 三头 / Accept-Language / viewport / DPR / 触摸 / 语言与 Playwright 对齐；跨站 OOPIF 帧可见且索引对齐。
- **已知代价**：内存 1.62–1.7×（1032–1055MB vs 626–628MB）、启动更快（0.44–0.48s vs 0.53–0.54s）。

### 12.4 仍然存在的已知风险（不阻断本版）

UA-CH 的 GREASE 元组与品牌顺序无法在 Chrome 120 上验证 · screenshot 默认 device 模式高 DPR 差 1px · `wait_until=commit` 仅 Playwright 支持 · Playwright 回滚路径认证代理不发凭据 · 多 tab 并行的 OOPIF 归属 · 同源 wrapper 内嵌跨站 iframe 被误删 · zh-TW 被规范化为 zh-CN · `frames()` 同步缓存在无 async 原语时不刷新 url。

