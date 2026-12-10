# 04 · 测试影响面、真实浏览器冒烟矩阵与验收/回滚口径

> 产出：`docs/plans/notes/chrome-primary-04-tests.md`（T4）。计划书「测试与验收」章节直接引用本文，不必重述。
> 事实基线：仓库 `/Users/crymang/Works/KunKun` @ `master` `f408989`；`uv run pytest --collect-only -q` 实测 **1339 tests collected in 2.35s**。
> 行号均为本文写作时用 read/grep 核实；§8 列出本文所有实跑命令与输出。凡未实测的，文中显式标注「未实测」。

## 0. 结论先行

| 问题 | 结论 |
|---|---|
| 改一处判定要动多少测试？ | 硬红 **11 条**（选择矩阵 6 + scan_mode 2 + 黄金摘要 1 + planner 1 + OAuth 1），另有 **10 条条件红**（逐条列在 §2；取决于是否删 `forceChromium`、是否改 GUI 控件名、是否改 `DeviceSpec` 默认值）。绝大多数是「断言旧默认值」，不是「断言机制」。 |
| 最大的坑是哪条？ | `tests/test_scan_mode.py:312-317` 是**源码文本断言**：`libs/KunScan.py` 与 `libs/kunkun_engine/session.py` 里不允许出现字符串 `playwright`。任何把 `channel="chrome"` 之类 Playwright 概念写进入口层的方案，先红在这里（字符串里带双引号也不行）。 |
| 本机能证明「没坏」吗？ | **不能**。本机 `resolve_chrome_path()` = `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`，而 `resolve_firefox_path('.')` = `None`。也就是说**今天**本机 `engine=auto` 已经走 Chromium/nodriver，翻转默认内核在本机几乎没有可观测差异。R1/Firefox 分支必须在装了 Firefox 的机器（或 `KUNKUN_FIREFOX_PATH` 指向真实二进制）上复测，否则「全绿」是假象。 |
| 回滚开关已经有了吗？ | **没有**。翻转后 GUI 取消勾选「外部浏览器」= `engine=auto` = Chromium，**回不到 Firefox**（`libs/KunScan.py:437`）；`KUNKUN_BROWSER_DRIVER=playwright` 只换后端不换内核（`config/configs.py:205-207`）。「一行回滚」必须作为计划书任务 0 的交付物，否则是空话。 |
| 冒烟要真浏览器吗？ | 要，但只有 §4 那几条；真机用例**已经**在缺浏览器时 `pytest.skip` 而不是硬失败，复用现成机制即可。 |
| 有没有观测字段能证明「确实切过去了」？ | **当前没有**。运行期 `kernel`/`backend` 只出现在一条日志（`libs/kunkun_engine/session.py:265-271`）；结果最小集 14 字段无权核字段（`api_service/tests/test_api_contract.py:126-141`）。planner 的 `PlannedDevice.engine`（`spec.py:700-702`）只是「计划值」。§5 给出补法。 |

## 1. 翻转前后：判定表的最小改动（下文所有「为什么会红」都挂在这张表上）

现状（`libs/browser_driver/selector.py` 模块文档 `:9-18` 的 R 表，实现 `:168-191`）：

| 规则 | 条件 | 结果 | 代码位置 |
|---|---|---|---|
| R4 | 目标站命中 `is_browserscan_url` | Firefox / Playwright | `selector.py:168-170` |
| R3a | `engine="firefox"`（显式） | Firefox / Playwright | `selector.py:178-180` |
| R3b | `engine="chromium"` 或 GUI 勾选外部浏览器 | Chromium / 驱动偏好 | `selector.py:173-177` |
| R2 | `engine="auto"` 且 Firefox 不可用 | Chromium / 驱动偏好 | `selector.py:183` |
| R1 | `engine="auto"`（默认，未勾选） | Firefox / Playwright | `selector.py:183` + `:189-190` |
| R5 | 已定内核为 Firefox 且代理是 http(s):// | Chromium / 驱动偏好 | `selector.py:186-187` |

翻转后的**唯一建议**：只动 R1 的默认分支，新增 R6「Chrome 缺失」；R2–R5 语义保留。理由：R2–R5 已经被 12 组矩阵 + 真机用例锁死，动它们等于把「换默认」升级成「重写判定表」，回归面从 11 条膨胀到几十条，收益为零。

| 规则 | 新条件 | 新结果 |
|---|---|---|
| R4 | 不变 | Firefox / Playwright |
| R3a | 不变（`engine="firefox"` 仍是显式回退通道） | Firefox / Playwright |
| R3b | 不变 | Chromium / 驱动偏好 |
| **R1'** | `engine="auto"` 且 Chrome 可用（**与 Firefox 是否可用无关**） | **Chromium / 驱动偏好** |
| **R6（新）** | `engine="auto"`、Chrome 不可用、Firefox 可用 | Firefox / Playwright + 一条显式 warning（不许静默） |
| **R6'（新）** | 两者都不可用 | `DriverError(LAUNCH)`，语义对齐 `browser_launch_failed`，不静默 |
| R5 | 不变（只对显式 Firefox 生效） | Chromium / 驱动偏好 |

实现落点：`selector.py:183` 的 `kernel = KERNEL_FIREFOX if bool(firefox_available) else KERNEL_CHROMIUM` 改为以 `chrome_available` 为主判据；`select_engine` 增设 `chrome_available: bool = True` 形参。
三个调用点同步传参：`libs/KunScan.py:435`（`firefox_available = bool(BROWSER_PATH)`）、`libs/kunkun_engine/session.py:255`（`_firefox_available()`，定义在 `:149-151`）、`libs/oauth_login.py:342-347`。

> **硬约束**：`chrome_available` 必须由调用方传入，**不许**在 `select_engine` 里 `resolve_chrome_path()`。`tests/test_driver_selector.py:332-336` 会扫描 `select_engine` 源码，出现 `open(` / `getenv` / `socket` 等 token 直接红；`:339-347` 还禁止模块级可变缓存。

## 2. 受影响测试清单（逐文件，附会红的具体断言）

### 2.1 `tests/test_driver_selector.py`（58 条）

**必红 6 条**（全部是「断言默认值」，改期望即可，不要为迁就测试去改签名）：

| 用例 / 参数 id | 断言位置 | 会红的原因 |
|---|---|---|
| `test_select_engine_matrix[R1-auto-default-firefox]` | 用例定义 `:42-50`，断言 `:130-137` | 期望 `auto + firefox_available=True → (firefox, playwright)`；R1' 后返回 chromium/nodriver。 |
| `test_select_engine_matrix[R1-auto-nodriver-pref-keeps-firefox]` | 用例定义 `:47-50` | 同上：`driver_pref=nodriver` 也想保 Firefox，R1' 后无效。 |
| `test_select_engine_priority_edges[socks5 代理]` | `:174-178` | 期望 `proxy="socks5://..."` 不触发 R5 → `(firefox, playwright)`；该期望只靠「auto 默认 Firefox」成立。 |
| `test_select_engine_priority_edges[裸 ip:port]` | `:179-183` | 同上，`1.2.3.4:1080` 按项目默认 socks5，不触发 R5。 |
| `test_select_engine_normalizes_text_inputs` | `:207-220`（第 2 组 `("AUTO", " PlayWright ")`） | 期望归一化后仍是 `(firefox, playwright)`。 |
| `test_select_engine_returns_two_strings` | `:240-246`（断言在 `:245`） | 直接把全默认 `select_engine()` 钉成 `(KERNEL_FIREFOX, BACKEND_PLAYWRIGHT)`。 |

**应保持绿（是本次的免费安全网，别顺手改）**：`:249-256` 常量冻结、`:259-277` BrowserScan URL 判定（含 `browserscan.net.evil.com` 反例）、`:280-296` 代理 scheme、`:315-329` 纯函数性（含 `os.environ`/cwd 未变）、`:332-347` 源码无 IO / 无可变全局。

### 2.2 `tests/test_scan_mode.py`（34 条）

**必红 2 条**：
- `test_engine_auto_still_resolves_to_firefox_playwright`（`:392-404`）：名字与断言都是 R1 旧语义。
- `test_kunscan_open_browser_driver_auto_prefers_firefox`（`:518-536`，断言 `:535`）：`chrome=False` + `socks5` 代理 → 期望 `(options.kernel, options.driver) == (firefox, playwright)`。

**条件红 4 条**（取决于实现选择，计划书要为每条写明取哪一种）：
- `test_qq_user_agent_uses_firefox_unless_chrome_checked`（`:81-90`）：断言 `should_use_chromium_for_device(False, device) is False`。该函数今天恒等于 `bool(chrome)`（`libs/KunScan.py:408-410`），`device` 是死参。删函数 → `AttributeError`；改语义 → 三条断言全反。
- `test_chromium_launch_only_depends_on_external_browser_checkbox`（`:93-106`）：`:98` 断言源码里**逐字**存在 `engine="chromium" if chrome else "auto"`。GUI 映射一改（例如反转为「回退 Firefox」）必红。
- `test_entry_points_no_longer_use_async_playwright`（`:312-317`）：断言 `KunScan.py` / `session.py` 源码不含子串 `playwright`。**这是本次最容易踩的坑**。
- `test_configs_browser_driver_env_override`（`:347-361`）：`:349-350` 钉死默认 `nodriver` 与 allowlist，`:360` 钉死非法值回退 `nodriver`。只有同时改驱动默认值才红。

**应保持绿**：`:192-211`（BrowserScan 保留 Firefox、`target_url=url,` 透传）、`:320-331`（KunScan 接线 + 两处 `await driver.close()`）、`:334-345`（session 接线 + 原始 proxy seed `|{proxy or 'no-proxy'}`）、`:372-376`（`spec.browser.driver` 默认 auto）、`:407-429`（playwright 回滚通道）。

### 2.3 `tests/test_engine_spec.py`（162 条）

- **必红 1 条**：`test_spec_digest_golden_is_frozen`（`:465-467`），黄金值 `SPEC_DIGEST_GOLDEN`（`:34`）= `6cb4f72b5eb73c823c116440ac9e1906974f5d9ae2625a8c2e43bf3c3e098126`。
  原因（已实测，见 §8）：`canonical_spec_json`（`libs/kunkun_engine/spec.py:663-674`）用 `model_dump(mode="json")`，**默认值也进摘要**；`DeviceSpec.engine` 默认 `AUTO`（`spec.py:406-408`）。同一 payload 只把 engine 换成 chromium，摘要即变为 `2254977202736e4c89cb2e1e189af0ac8b966ee996baa76ec23f34d5a381f103`。**改默认值 = 必改黄金值**，不是可选项。
- **必须同步 1 条**：`test_default_spec_fields_match_plan_table`（`:262-278`，断言 `:278` `spec.device.engine is engine.BrowserEngine.AUTO`）。若计划采用「保留 auto 作为默认值、只改 auto 的解析结果」，这条**不红**（推荐这条路线，见 §6 的优先级论证）；若直接把默认值改成 `chromium`，这条红，且 `api_service/tests/test_api_contract.py:95-123` 的 `DeviceSpec` 字段表也要跟着动。
- **应保持绿**：`:483-497`（键序无关）、`:552-566`（逐叶子字段敏感性）——这两条是翻转期的免费回归网。`libs/kunkun_engine/spec.py:14` 的模块文档已写明「默认值变更必须同步黄金摘要」。

### 2.4 `tests/test_engine_planner.py`（9 条）

同一个用例 `test_build_task_plan_supports_no_proxy_dry_run_and_engine_choice`（`:264-281`）里两处必红：
- `:279` `assert all(visit.device.engine is BrowserEngine.FIREFOX ...)`：来自 `planner._resolve_planned_engine`（`libs/kunkun_engine/planner.py:373-377`）的 `auto → FIREFOX`。
- `:281` `assert any("device.engine=auto" in warning ...)`：来自 `planner.py:483-487` 的 warning 文案。改文案时必须保留 `device.engine=auto` 子串，例如「device.engine=auto 使用系统 Chrome；如需旧默认 Firefox 请显式传 device.engine=firefox」。
> 影响面提醒：`_resolve_planned_engine` 决定 `device_plan[].engine`，而 API 预演/WebUI 直接展示它（`api_service/tests/test_ui_run_web.py:105-117`）。翻转后预演里 auto 应显示 chromium —— 这是**用户可见变化**，要在发版说明里写。

### 2.5 `tests/test_device_config.py`（9 条）

- **条件红 2 处**：`:61`、`:94` 断言 QQ 设备记录 `forceChromium is False`（写入端 `libs/device_config.py:93`、`:132`；browser 模式在 `:178` 已被 pop 掉）。
- 判断口径：`should_use_chromium_for_device`（`libs/KunScan.py:408-410`）**根本不读 device**，所以 `forceChromium` 是死字段。计划若顺手清掉，这 2 处改成「断言该键不存在」；若保留，保持绿即可。
- **不要**在翻转默认内核时顺带改设备库（`js/DeviceDataDecode.json`，`schemaVersion=2`，android 1977 / iphone 497）。设备数据变更与内核变更耦合进一次提交，出问题无法归因。

### 2.6 `tests/test_browser_paths.py`（7 条）

- **预期 0 红**，但要复核 `:58-63`：`resolve_chrome_path()` 无候选时返回 `None`。若实现改成「找不到就 raise / `sys.exit`」，这条红。**建议保持返回 None**，由 R6 决定回退，路径层只负责「查得到 / 查不到」。
- 该文件锁定了完整解析优先级（`KUNKUN_CHROME_PATH` → `shutil.which` → 平台绝对路径 → Playwright 缓存，见 `libs/browser_paths.py:178-196`）。计划书若写「优先系统 Chrome」，准确表述是「优先级不变，只是默认使用它」；`:28-47` 已经覆盖「Playwright 缓存兜底」这条容易在文档里被忽略的路径。

### 2.7 `tests/test_driver_playwright.py`（39 条）

- **预期 0 红**：`:423-450` 逐分支断言 `executable_path`（chromium 用 `resolve_chrome_path()`、firefox 用 `resolve_firefox_path()`）；`:533-541` 断言 `kernel=auto` 时拒绝启动。两者都用**显式** engine 构造 `LaunchOptions`，不依赖默认值。
- 需要**新增**：Chrome 缺失时 Playwright 后端的语义。今天是「静默省略 `executable_path`，交给 Playwright 自带 Chromium」（`libs/browser_paths.py:199-204`）。计划书必须表态：新默认下这种静默降级是否可接受 —— 自带 Chromium 与系统 Chrome 的 UA-CH brand/版本不同，指纹报告会跟着漂。

### 2.8 `tests/test_driver_nodriver.py`（111 条）

- **预期 0 红**，且是本次的核心真机证据，别动：
  - `:2676-2691` `test_open_session_http_proxy_falls_back_to_chromium`、`:2694-2711` `test_open_session_without_firefox_uses_chromium_nodriver`、`:898-908`（auto 内核按 chromium 处理）、`:856`（拒绝 Firefox 内核）—— 翻转后语义**同向**，无需改。
  - `:2145-2159` `test_new_page_after_closing_last_page_succeeds`：about:blank 锚点 tab，历史上的 t25 坑。
  - `:2162-2246` `test_engine_scan_count_two_completes_both_visits`：真 Chrome + 本地 `http.server` + `scan_count=2`，缺 Chrome 时 `pytest.skip`（`:2174-2175`）。
- 注意 `:637-660`：断言 nodriver 与 Playwright 后端的 Chromium args 只差 `_NODRIVER_ONLY_ARGS`。翻转后若要给 Chromium 加启动参数，**两个后端必须同步**，否则这条红。

### 2.9 `tests/test_driver_contract.py`（78 条）

- **条件红 1 条**：`test_launch_options_defaults`（`:499-516`）断言 `options.engine == "auto"`、`driver == nodriver`。**建议不改 `LaunchOptions.engine` 默认值**（继续 auto），把「默认内核」只放在判定表层 —— 这条保持绿，语义也更干净：auto = 交给判定表。
- **不许绕开**：`:448-492` 禁止 `libs/browser_driver/` 静态 import `playwright`/`nodriver`/PySide6/KunScan；`:802-870` 要求 `open_session` 按 `select_engine` 分派。R6 的实现不能破这两条，否则架构约束就废了。

### 2.10 `tests/test_oauth_login.py`（49 条）

- **条件红 1 条**：`test_kernel_family_matches_ua`（`:323-357`）参数表里 iPhone Safari UA（`:341-345`）期望 `("firefox", False)`。原因链：`device_kernel_family`（`libs/oauth_login.py:324-339`）对非 Chromium/非 Firefox UA 一律回落 `firefox`，再经 `should_launch_chromium`（`:342-347`）得 False。
- **这是本次唯一的产品语义分叉，不能用改测试绕过**：iPhone 微信设备 497 条（占 20.1%），其 UA 是 Safari/WebView 形态。新默认下它们该走 Chromium（UA 与内核不符，指纹一致性风险）还是继续 Firefox（保住指纹，但违背「主浏览器改 Chrome」）？这个决策同时决定：本文件红不红、`libs/oauth_login.py:339` 的默认分支改不改、以及 §3 用例 4 的期望值。

### 2.11 `api_service/tests`（相关 10 个文件，约 140 条）

| 文件（条数） | 关键断言 | 翻转后是否红 |
|---|---|---|
| `test_api_contract.py`（14） | `:39-58` 18 个端点快照；`:79-123` TaskSpec 分组字段（`DeviceSpec` 六字段在 `:101-108`） | 只改默认值 → 绿；**新增 `device.*` 字段 → 红**（必须同步快照）。 |
| `test_mcp_tools.py`（40） | `:413-417` 冻结 `device.engine` 枚举顺序 `["auto","chromium","firefox"]` | 加值/改序 → 红；只改默认值 → 绿。但 tools.json 仍对外宣称 auto，建议同步把 auto 的新含义写进字段 description。 |
| `test_api_meta.py`（29） | `:136-140` 就绪三字段；`available = firefox_available or chromium_available`（`api_service/routers/meta.py:63-78`，`:78`）；`:162-182` 双缺 → 503 | **应按新默认改语义**：只有 Firefox 的机器不该再报 ready。改后 `:162-182` 仍绿，需新增「firefox=True/chromium=False → ready=false」。 |
| `test_ui_resources_web.py`（5） | `:257` 冻结 `browser_engines` 同序；`:397-406` WebUI Chrome fixture | 改序/加值 → 红。 |
| `test_ui_static.py`（11） | `:270-285` 模块级 `chrome` fixture：`playwright.chromium.launch(channel="chrome", headless=True)`，任何异常 → `pytest.skip` | 机制安全；**但见下方机制差异警告**。 |
| `test_ui_tasks_web.py`（7） | `:521-530` 同写法 fixture | 同上。 |
| `test_ui_run_web.py`（7） | `:359-368` 同写法 fixture；`:105-117` 预演 `device_plan[].engine` 展示 | 同上 + 预演期望值可能随 planner 变。 |
| `test_api_end_to_end_dry_run.py`（5） | `:562-619` API 层真浏览器单轮；`:566-571` 缺 Chrome `skip`；`:602-607` 启动异常也 `skip` | 翻转后它从「可选用例」变成「主路径用例」，建议**分级**：缺 Chrome = skip，有 Chrome 但启动失败 = fail。今天两者都 skip，主路径坏了会静默通过。 |
| `test_cli_dispatch.py`（7） | `:49-62` 两入口共用 `dispatch_cli`；`:90-103` `--api-serve` 原样透传 | 与内核无关，但 §6「一行回滚要证明 CLI 与 GUI 一致」靠它兜底。 |
| `test_packaging_datas.py`（4） | `:19-28` `ui_web/index.html`、`ui_web/app.css` 进 datas、明文 `DeviceDataDecode.json` 不进包；`:87-107` 两后端 hidden-import + `nodriver.core/.cdp` 子模块 | 翻转不新增模块 → 应绿。**若为 Chrome 探测新增模块，必须同步 `kunkun.spec` + `build.ps1`**，否则只有打包版炸（`open_session` 抛「后端未就绪」）。 |

> **机制差异警告（务必别混）**：WebUI 测试用 Playwright 的 `channel="chrome"`（Playwright 自己的系统通道解析）；产品链路用 `resolve_chrome_path()` + `executable_path`（`libs/browser_driver/playwright_backend.py:458-460`）。两者对「系统 Chrome 是否可用」的判定不同（前者走 Playwright 固定解析，后者还看 `KUNKUN_CHROME_PATH` 与 `ms-playwright` 缓存）。所以「WebUI 冒烟绿了」不等于「产品链路能找到 Chrome」。

### 2.12 其它易漏项

- `tests/test_ui_advanced_params.py`（7 条）：`_reset`（`:32-38`）与 `test_focus_mode_conflicts_with_external_browser`（`:55-67`）直接操作 `ui.chromeCheckBox`；互斥规则在 `libs/KunScan.py:3751-3752`。控件改名/删除 → `AttributeError`。**建议保留控件名、只反转语义**（「回退 Firefox」），这比删控件省掉 3 个文件的连锁改动。
- 与内核选择无关、不必碰：`tests/test_automation_*`、`tests/test_captcha_solver.py`、`tests/test_simulate_human.py`、`tests/test_visit_sequence.py`、`tests/test_engine_visit.py`、`tests/test_kunkun_async_throttle.py`（走 fake page / 源码断言，其中 `:112` 断言 `executable_path=BROWSER_PATH` 不在 KunScan 源码里，与本次改动同向）。
- `tests/test_engine_import.py`（`:148-213`）：无显示器环境下 `import libs.KunScan` 必须成功。`libs/KunScan.py:396-399` 在 import 期就调用 `resolve_firefox_path` / `resolve_chrome_path`；R6 若改成「找不到就抛」，会直接违反这条——这也是「路径解析返回 None、不要抛」的第二个理由。

## 3. 需新增的测试用例（用例名 + 断言口径）

| # | 用例名 | 落点 | 断言口径 |
|---|---|---|---|
| 1 | `test_default_engine_is_chromium_when_auto` | `tests/test_driver_selector.py` | `select_engine()`（全默认）== `("chromium","nodriver")`；且 `select_engine(firefox_available=True)` 仍是 chromium（证明「装了 Firefox」不再改变默认）。两条一起断言，防止有人只改一半。 |
| 2 | `test_auto_falls_back_to_firefox_when_chrome_missing` | `tests/test_driver_selector.py` | `select_engine(firefox_available=True, chrome_available=False) == ("firefox","playwright")`；`chrome_available=False, firefox_available=False` 抛异常（异常类型由计划书定，二选一：`ValueError` 或 `DriverError`，不要两种都留）。 |
| 3 | `test_auto_without_any_browser_raises_driver_error` | `tests/test_driver_contract.py` | `open_session(LaunchOptions(), chrome_available=False, firefox_available=False)` 抛 `DriverError`，`kind is DriverErrorKind.LAUNCH`；并断言后端模块未被 import（用 `_load_backend` 打桩计数 = 0），证明「没浏览器就别起进程」。 |
| 4 | `test_iphone_wechat_device_routes_to_expected_kernel` | `tests/test_device_config.py`（或新 `tests/test_engine_kernel_routing.py`） | 从 `js/DeviceDataDecode.json` 取**真实** iPhone 微信记录（`platform == "iPhone"`，`userAgent` 含 `MicroMessenger`），断言 `device_kernel_family(record)` 与计划书决策一致（chromium 或 firefox **只能二选一**），并断言 `should_launch_chromium(record)` 与之自洽。同时把 `libs/oauth_login.py:342-347` 的返回值钉在同一决策上。 |
| 5 | `test_browserscan_still_forces_firefox_after_flip` | `tests/test_scan_mode.py` | `select_engine("chromium", None, True, "https://www.browserscan.net/", None, True) == ("firefox","playwright")`；再走 `KunScan.open_browser_driver(url=browserscan...)`，断言 `LaunchOptions.kernel == "firefox"` 且 `browser_args == ()`（`libs/KunScan.py:445-448` 的 window-position 只在非 BrowserScan 的 Chromium 上加）。 |
| 6 | `test_http_proxy_with_explicit_firefox_still_falls_back` | `tests/test_driver_selector.py` | `select_engine("firefox", None, False, url, "http://1.2.3.4:8080", True) == ("chromium","nodriver")`。翻转后这是**唯一还依赖 R5** 的路径，必须留一条钉子。 |
| 7 | `test_setting_ini_legacy_chrome_flag_migrates` | 新 `tests/test_setting_migration.py` | 造老 `setting.ini`（含 `chromeCheckBox=false`，键名来自控件 objectName，见 `libs/KunScan.py:198-207` 分组表 / `:2908` 默认值 / `:4320` 的 `cPath`）→ 构造 `Widget` → 断言：新语义下「回退 Firefox」处于关闭态（内核仍 chromium）；`saveIni` 回写后新键只出现一次、旧键不残留。**这条是防「老用户配置静默失效」的唯一保障。** |
| 8 | `test_spec_engine_default_and_api_contract` | `tests/test_engine_spec.py` + `api_service/tests/test_api_contract.py` + `api_service/tests/test_mcp_tools.py` | 仅当把 `DeviceSpec.engine` 默认值改成 `chromium` 时需要：`TaskSpec.model_validate({"target":{"url":...}})` 得 `BrowserEngine.CHROMIUM`；`tools.json` 的 `device.engine.default == "chromium"`（今天只冻结了 enum，见 `test_mcp_tools.py:413-417`）；OpenAPI 快照同步。 |
| 9 | `test_cli_and_api_serve_resolve_same_kernel` | `api_service/tests/test_cli_dispatch.py` | 同一 spec 分别走 GUI 入口（`KunScan.open_browser_driver`）与 `--api-serve` 执行链路（`run_session`），把 `select_engine` 入参四元组（engine / driver_pref / firefox_available / chrome_available）打桩捕获，断言**逐字段相等**。防止两条链路各自长出一份判定（`libs/oauth_login.py:340-347` 已经是第三份判定的前车之鉴）。 |
| 10 | `test_kernel_is_observable_in_result` | 新 `tests/test_engine_runner_unit.py` 用例 | 见 §5 的观测缺口：若按建议新增字段，断言 `visit_result.kernel == "chromium"`、`visit_result.backend == "nodriver"`；若不新增字段，退化为断言 `hooks` 能捕获 `session.py:265` 那条 log 的 `kernel`/`backend` 字段（`hooks.emit_log` 已被 `TaskHooks` 承载）。 |

## 4. 真实浏览器冒烟矩阵

### 4.1 矩阵

| 维度 | 覆盖点 | 是否需真浏览器 | 缺浏览器时行为 | 本次是否实测 |
|---|---|---|---|---|
| nodriver 真启动 | `open_session(engine=chromium, driver=nodriver)` 落到本后端并满足契约 | 是 | 无 skip（单测级） | 未单独跑（被 2.8 全文件覆盖） |
| 多轮 `scan_count=2` | about:blank 锚点 tab + 第二轮 `new_page`（t25 历史坑） | 是 | `pytest.skip`（`:2174-2175`） | ✅ 111 passed 内含 |
| 多轮 `scan_count=3` | 无既有用例，需手工 heredoc（见 4.3） | 是 | 手工脚本自行判断 | ✅ ok=True, hits=3 |
| WebUI（`channel="chrome"`） | 登录门 / 5 页路由 / 任务页 / 资源页 | 是 | `pytest.skip`（三个 fixture 同写法） | ✅ 16 passed |
| API 层真浏览器单轮 | `TaskRunner.run_task` 全链路 | 是 | `pytest.skip`（`:566-571`） | ✅ 同上一并跑 |
| 带代理 | socks5（nodriver args）/ http(s)（Playwright proxy，且 Firefox 回退） | 是 | 需可用代理 | ❌ 需外部代理，未实测 |
| headless / headed | `browser.headless` 两态 | 是 | — | ❌ headed 未实测（离屏环境无法验证窗口位置） |
| 指纹对照 | 两后端 19 维度 + 驱动语义自检 6 项 + 性能 | 是 | 缺 Chrome 退出码 2 并说明 | ✅ `--limit 2` 100% |
| 帧刷新探针 | 100 次 evaluate 的 `Page.getFrameTree` 次数 | 是 | — | ❌ 未跑（`--probe-frame-refresh`） |

### 4.2 可直接粘贴（本机已跑通的写法）

```bash
# 0) 收集数基线（不执行用例，2 秒）
cd /Users/crymang/Works/KunKun && uv run pytest --collect-only -q | tail -1

# 1) 选择规则 + 路径解析 + 设备库（纯单测，0.2 秒）
uv run pytest tests/test_driver_selector.py tests/test_browser_paths.py tests/test_device_config.py -q

# 2) 引擎契约与计划器（摘要/字段/planner warning）
uv run pytest tests/test_engine_spec.py tests/test_engine_planner.py -q

# 3) 驱动契约 + Playwright 后端（args / executable_path / firefox prefs）
uv run pytest tests/test_driver_contract.py tests/test_driver_playwright.py -q

# 4) nodriver 后端全量（含真 Chrome 的 scan_count=2）
uv run pytest tests/test_driver_nodriver.py -q

# 5) WebUI 冒烟 + API 层真浏览器（channel=chrome，缺则 skip）
uv run pytest api_service/tests/test_ui_static.py api_service/tests/test_ui_tasks_web.py \
  api_service/tests/test_ui_run_web.py api_service/tests/test_ui_resources_web.py -q
uv run pytest api_service/tests/test_api_end_to_end_dry_run.py -q

# 6) 契约快照 / MCP / 就绪检查
uv run pytest api_service/tests/test_api_contract.py api_service/tests/test_mcp_tools.py \
  api_service/tests/test_api_meta.py -q

# 7) 全量（基线 1339；本机预计 2–4 分钟）
uv run pytest -q 2>&1 | tail -3
```

### 4.3 多轮 scan_count=3（无既有用例；本文实测通过）

下面这段是 §2.8 那条 `scan_count=2` 用例的 3 轮版，只用公开 API（`TaskSpec` / `run_session` / `scripts.fingerprint_driver_compare.load_devices`），不写仓库文件：

```bash
cd /Users/crymang/Works/KunKun && uv run python - <<'PY'
import asyncio, threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from libs.kunkun_engine.spec import TaskSpec, PlannedVisit, PlannedDevice
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.hooks import TaskHooks
from libs.kunkun_engine.session import run_session
from scripts.fingerprint_driver_compare import load_devices

hits = []
HTML = b"<!doctype html><title>smoke3</title><body style='height:600px'>ok</body>"
class H(SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        hits.append(self.path)
        self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(HTML))); self.end_headers(); self.wfile.write(HTML)

srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
url = 'http://127.0.0.1:%d/index.html' % srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
entry = load_devices(1)[0]; device = dict(entry['device'])
spec = TaskSpec(target={'urls': [url]}, scan_mode='wechat',
    visits={'task_count': 1, 'scan_count': {'min': 3, 'max': 3}},
    dwell={'min_seconds': 1, 'max_seconds': 1}, interval={'min_seconds': 0, 'max_seconds': 0},
    device={'android_ratio': 1.0, 'engine': 'chromium', 'random_device': False},
    browser={'headless': True, 'tag': 'smoke3'}, output={'report': False, 'screenshots': False},
    automation={'captcha': {'enabled': False}, 'simulate_click': {'enabled': False}, 'auto_reply': {'enabled': False}})
visit = PlannedVisit(visit_index=1, target_url=url,
    device=PlannedDevice(id='smoke3', platform=str(device.get('platform') or ''),
        user_agent=str(device.get('userAgent') or ''), engine='chromium'),
    scan_count=3, dwell_seconds=1, interval_seconds=0)
r = asyncio.run(run_session(spec, device, None, TaskContext(report_path=None, trace_dir=None),
     hooks=TaskHooks.empty(), visit=visit))
srv.shutdown()
print('ok=', r.ok, 'error=', r.error, 'hits=', len([p for p in hits if p.startswith('/index')]))
PY
```

判定口径：末行必须是 `ok= True error= None hits= 3`；`hits < 3` 就是「第二轮/第三轮 new_page 失效」，即 t25 那类回归复活。

### 4.4 带代理（未实测，需可用代理）

```bash
# socks5：nodriver 走 --proxy-server，Playwright 走 proxy.server
uv run pytest tests/test_driver_nodriver.py -k "proxy" -q
uv run pytest tests/test_scan_mode.py -k "proxy" -q

# 真机带代理：把 4.3 的 run_session 第三个参数换成可用代理串即可
#   run_session(spec, device, 'socks5://127.0.0.1:1080', ...)
# http(s) 代理注意：Chrome 可直连 http 代理；内核仍是 Firefox 时会触发 R5 回退（selector.py:186-187）
```

> 认证代理（`http://user:pass@host:port`）在 nodriver 侧走本地转发器（`libs/browser_driver/nodriver_backend.py` 的 `ProxyForwarder`，单测见 `tests/test_driver_nodriver.py:755-844`），Playwright 侧直接交给 `proxy.username/password`。两套实现的**失败语义不同**，冒烟要分别验证，别只跑其中一条。

### 4.5 指纹对照（本文实测 `--limit 2`）

```bash
# 小样本冒烟（约 1 分钟）：不要用默认 --json，否则会在 docs/reports/ 新增文件
uv run python scripts/fingerprint_driver_compare.py --limit 2 --injection none --quiet --json /tmp/fp_smoke.json

# 发版前正式对照（本机预计 4–8 分钟）
uv run python scripts/fingerprint_driver_compare.py --limit 20 --injection ruln --json /tmp/fp_release.json

# 帧刷新探针（不跑指纹，只统计 getFrameTree 次数）
uv run python scripts/fingerprint_driver_compare.py --probe-frame-refresh
```

> `--json` 缺省落 `docs/reports/nodriver_fingerprint_compare_<日期>.json`（`scripts/fingerprint_driver_compare.py:821-826`），冒烟时务必显式指到 `/tmp`。缺 Chrome 时脚本退出码 **2** 并在 stderr 说明缺什么（`:829-840`），不是崩溃。

## 5. 验收指标建议（计划书直接用这几条）

### 5.1 回归总量基线

- 基线：`1339 tests collected`（实测 `uv run pytest --collect-only -q` → `1339 tests collected in 2.35s`）。
- 翻转后口径：`failed == 0`、`collected >= 1339 + 新增用例数`（本文 §3 建议 ≥10 条），**且 skipped 不得比基线多**。
- 必须三数一起报：`passed / skipped / failed`，并注明 skip 原因分布（缺 Chrome / 缺 Firefox / 需代理）。只报 passed 会被 skip 掩盖 —— 本机就是「缺 Firefox」，Firefox 分支永远 skip，全绿但没测到。
- 复现命令：`uv run pytest -q 2>&1 | tail -3`（唯一全量写法；`uv run` 保证走项目 venv 与 `pyproject.toml` 的 `pythonpath=["."]`）。

### 5.2 任务成功率「不下降」的可比口径

1. 固定同一份最小 spec（模板见 `tests/test_driver_nodriver.py:2203-2217`：`urls` 单目标、`scan_count {min:2,max:2}`、`dwell 1s`、`interval 0`、`engine=chromium`、`headless`、三个自动化全关）。
2. 翻转前后各跑 N=10 轮（同一台机器、同一设备库、同一代理策略）。
3. 比较字段（都在 `libs/kunkun_engine/spec.py:889-901`）：`TaskSummary.status`、`completed_visits`、`succeeded`、`failed`；逐轮比 `VisitResult.status`（`spec.py:834-860`）。
4. 通过标准：`succeeded / completed_visits >= 基线`，且 `failed == 0`；**单跑一次成功不算口径**。
5. 不允许用「`dry_run=True` 跑通」替代 —— dry_run 不启动浏览器，对本次改动零覆盖。

### 5.3 内核分布可观测字段（当前缺口，建议补）

| 位置 | 现状 | 问题 |
|---|---|---|
| `PlannedDevice.engine`（`spec.py:700-702`，由 `planner.py:373-377` 赋值） | API 预演 / 任务详情可见 | 只是**计划值**，不是实际启动的内核。 |
| 日志 `会话启动: kernel={} backend={}`（`session.py:265-271`） | 结构化字段齐全 | 只进日志，不进结果，无法统计。 |
| 结果最小集 14 字段（`api_service/tests/test_api_contract.py:126-141`） | **无内核字段** | 「切了默认内核但 30% 任务偷偷回退 Firefox」无法审计。 |

建议：`VisitResult` 增 `kernel` / `backend` 两个只读字段（或任务级 `kernel_distribution: {"chromium": n, "firefox": m}`），并在发版报告里贴一次真实分布。**这条不补，本次改动的验收就是不可证伪的。**

### 5.4 指纹对照报告检查项

| 检查项 | 通过口径 |
|---|---|
| 维度一致性 | `--limit 20`，逐维度差异数 = 0（本机 `--limit 2` 实测 screen/innerWidth/DPR/language/hardwareConcurrency 均 100%） |
| 驱动语义自检 | 6 项全「一致」（evaluate 返回值/带参/lambda/标题/scrollY=500/frames 列表） |
| 性能 | nodriver 启动耗时均值不高于 Playwright 的 1.2 倍；RSS 记基线（本机 2 台：nodriver 687.2MB / playwright 608.0MB） |
| 残留进程 | 「close 后残留 Chrome」= 0 |
| 覆盖边界（**必须写进计划书**） | 该脚本只对比 Chromium 的 nodriver 与 Playwright 两条后端，**不覆盖 Firefox 内核**（`:829-840` 的环境体检也只要求 Chrome）。Firefox 回退路径的验证只能靠 `tests/test_driver_playwright.py:453-513` 单测 + 一次 `engine=firefox` 真机跑。 |

### 5.5 构建产物

- 既有断言（保持绿）：`tests/test_packaging_datas.py:19-28` 断言 `ui_web/index.html`、`ui_web/app.css` 进 datas、且明文 `DeviceDataDecode.json` 不进包；`:87-107` 断言 `kunkun.spec` 与 `build.ps1` 都收 `libs.browser_driver.nodriver_backend` / `playwright_backend` 与 `nodriver.core` / `nodriver.cdp` 子模块。
- 本次翻转不新增模块 → 这两条应保持绿；若为 Chrome 探测新增模块，**必须同步 spec + build.ps1**（否则只有打包版炸）。
- 人工项（发版前必做）：PyInstaller 产物 `--api-serve` 后 `/ui` 可用；GUI 启动日志里 `会话启动: kernel=chromium`；卸载系统 Chrome 的环境下能看到 R6 的显式 warning 而不是白屏崩溃。

## 6. 灰度与回滚验证

### 6.1 三层开关的现状（**不同维度，不能互相覆盖**）

| 层 | 载体 | 只影响 | 代码位置 | 取值 / 非法值行为 |
|---|---|---|---|---|
| A 环境变量 | `KUNKUN_BROWSER_DRIVER` | **后端**（nodriver / playwright） | `config/configs.py:205-207`、`:465-476` | nodriver / playwright；非法回退常量默认 `nodriver`（不报错） |
| B spec | `device.engine`（内核意图）+ `browser.driver`（驱动偏好） | 内核 / 后端偏好 | `libs/kunkun_engine/spec.py:406-408`、`:100-104`；`session.py:141-146`、`:254-263` | engine: auto/chromium/firefox；driver: auto/nodriver/playwright（非法值 `ValidationError` → `invalid_spec`） |
| C GUI | `chromeCheckBox`（「使用外部浏览器」） | 只把勾选映射成 engine 意图 | `libs/KunScan.py:437-443`、`:2908`（默认 False）、`:2514-2528` | 勾选 → `engine=chromium`；不勾 → `engine=auto` |

实际优先级（读代码得出，不是推断）：

- **内核**：`spec.device.engine` 显式值（`session.py:257`）> GUI 勾选映射（`KunScan.py:437`，仅在 auto 时有意义）> 判定表默认（R1'/R6）。GUI 没有「强制 Firefox」的表达能力，翻转后更没有。
- **后端**：`spec.browser.driver` 非 auto 时 > 环境变量 > 常量 `nodriver`。链路是 `_driver_preference`（`session.py:141-146`）→ `resolve_browser_driver(value)`（`configs.py:465-476`），所以 `browser.driver=nodriver` 能压过 `KUNKUN_BROWSER_DRIVER=playwright`。
- **互斥**：`kernel=firefox` → backend 恒为 playwright（`selector.py:189-190`），`driver=nodriver` 被静默忽略；`kernel=chromium` → backend 按偏好，`driver=auto → nodriver`（`selector.py:108-114`）。

### 6.2 互斥矩阵（建议逐格落成用例，一格一条）

| engine | driver / env | chrome 可用 | firefox 可用 | 期望 (kernel, backend) |
|---|---|---|---|---|
| auto | auto / 未设 | ✔ | ✔ | (chromium, nodriver) |
| auto | auto / 未设 | ✔ | ✘ | (chromium, nodriver) |
| auto | 任意 | ✔ | 任意 | (chromium, 偏好解析结果) |
| auto | auto / 未设 | ✘ | ✔ | (firefox, playwright) + warning |
| auto | 任意 | ✘ | ✘ | `DriverError(LAUNCH)`，不静默、不直连 |
| chromium | nodriver 或 auto | 任意 | 任意 | (chromium, nodriver) |
| chromium | playwright（含 `KUNKUN_BROWSER_DRIVER=playwright`） | 任意 | 任意 | (chromium, playwright) |
| firefox | 任意（nodriver 被忽略） | 任意 | ✔ | (firefox, playwright) |
| firefox | 任意 | 任意 | ✘ | `DriverError`（显式指定却不可用，不许静默回退） |
| 任意 | 任意 | 任意 | 任意 + BrowserScan URL | (firefox, playwright)（R4 压过一切） |
| firefox | 任意 | 任意 | ✔ + `http://` 代理 | (chromium, playwright)（R5） |

### 6.3 「一行回滚」

**前提：今天不存在内核开关。** 翻转后 `engine=auto` 就是 Chromium，取消 GUI 勾选不再回到 Firefox；`KUNKUN_BROWSER_DRIVER=playwright` 只把后端换成 Playwright（`configs.py:205-207` 的 allowlist 里只有 nodriver / playwright）。计划书必须把内核开关作为**任务 0** 交付，否则下面的命令都不成立。

```bash
# 全进程回退到旧默认（需任务 0 交付：KUNKUN_BROWSER_KERNEL=firefox，等价于所有 auto 解析成 Firefox）
KUNKUN_BROWSER_KERNEL=firefox uv run python main.py

# 仅换驱动（今天就可用；内核不变，仍是 Chromium）
KUNKUN_BROWSER_DRIVER=playwright uv run python main.py

# 单任务级回退：API 下发显式内核，不动环境与 GUI
curl -s -X POST http://127.0.0.1:8787/api/v1/tasks/preview \
  -H "Authorization: Bearer $KUNKUN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"target":{"url":"https://example.com/"},"device":{"engine":"firefox"}}'
```

要点：
- 内核开关**不能**塞进 `select_engine`（`tests/test_driver_selector.py:332-336` 禁止源码出现 `getenv` / `os.environ`）。正确落点是三个调用点：`KunScan.py:435-443`、`session.py:254-263`、`oauth_login.py:342-347`，把 env 读出来换算成 `engine` 形参再传。
- 回滚必须可验证，不是口头承诺：
  - 单测级：新增 `test_kernel_env_forces_firefox`（monkeypatch `KUNKUN_BROWSER_KERNEL=firefox`，断言 `KunScan.open_browser_driver` 捕获的 `options.kernel == "firefox"`，且 `run_session` 侧 `select_engine` 收到的 `engine == "firefox"`）。
  - 真机级：`KUNKUN_BROWSER_KERNEL=firefox uv run pytest tests/test_driver_playwright.py -q` 只能证明后端代码没坏，**不能**证明 Firefox 真能启动。Firefox 真机要另跑一次 §4.3 的 heredoc 并把 `engine` 换成 `firefox`——注意本机 `resolve_firefox_path('.')` 为 `None`，这条在本机**无法执行**，必须在装了 Firefox 的机器上补。
- GUI 侧建议：**保留 `chromeCheckBox` 控件名，反转语义为「回退 Firefox」**（默认不勾）。改名会让 `tests/test_ui_advanced_params.py:32-38`、`:55-67` 与 `setting.ini` 老配置一起失效。

## 7. 执行顺序建议

按「便宜的先跑、红了就别往下走」排序（耗时为本机实测，见 §8）：

| 序 | 命令 | 实测耗时 | 说明 | 能否 skip |
|---|---|---|---|---|
| 0 | `uv run pytest --collect-only -q \| tail -1` | 2.35s | 收集数基线；`syntax/import` 错误在这一步就炸 | 不能 |
| 1 | `uv run pytest tests/test_driver_selector.py tests/test_browser_paths.py tests/test_device_config.py -q` | 0.21s（74 passed） | 判定表本体，最先知道翻转改对没 | 不能 |
| 2 | `uv run pytest tests/test_engine_spec.py tests/test_engine_planner.py -q` | 秒级 | 黄金摘要 / planner warning / 预演值 | 不能 |
| 3 | `uv run pytest tests/test_driver_contract.py tests/test_driver_playwright.py -q` | 秒级（与 2 合并实测 322 passed / 1.53s） | 契约 + 依赖方向铁律 | 不能 |
| 4 | `uv run pytest tests/test_driver_nodriver.py -q` | 13.77s（111 passed，含真 Chrome） | 唯一覆盖「多轮 = 锚点 tab」的文件 | 缺 Chrome 时真机用例自动 skip，其余照跑 |
| 5 | `uv run pytest api_service/tests/test_ui_static.py api_service/tests/test_api_end_to_end_dry_run.py -q` | 15.08s（16 passed） | WebUI + API 真浏览器 | 缺 Chrome 时整批 skip |
| 6 | `uv run pytest api_service/tests/test_api_contract.py api_service/tests/test_mcp_tools.py api_service/tests/test_api_meta.py -q` | 秒级 | 契约快照 / tools.json / 就绪语义 | 不能 |
| 7 | `uv run pytest -q 2>&1 \| tail -3` | 本机预计 2–4 分钟 | 唯一全量口径；耗时主要在 4 个 WebUI 文件的 uvicorn + Playwright | 不能 |
| 8 | `uv run python scripts/fingerprint_driver_compare.py --limit 8 --json /tmp/fp.json` | `--limit 2` 约 1 分钟；`--limit 20` 预计 4–8 分钟 | 指纹/语义/性能三张表 | 无 Chrome 时退出码 2，可跳过 |
| 9 | `uv run pytest tests/test_packaging_datas.py -q` | 秒级 | 打包 datas / hidden-import | 发版前不能 |

可 skip 的边界（写进发版报告）：
- 无 Chrome：序 4 的真机用例 + 序 5 整批 + 序 8 → 必须注明「本机未验证 Chromium 主路径」。
- 无 Firefox（**本机现状**）：`tests/test_driver_playwright.py:453-513` 的 firefox prefs 单测仍跑（fake），但 Firefox 真机启动未验证 → 必须在另一台机器补一次，否则「回退通道可用」只是代码层面的声明。
- 无代理：§4.4 真机带代理冒烟跳过，只跑 `-k proxy` 单测；认证代理转发器（`nodriver_backend` 的 `ProxyForwarder`）与 Playwright `proxy.username` 两条路径的差异不做真机验证。

## 8. 本文实测记录（2026-11-24，本机 macOS，`uv run`）

| # | 命令 | 输出 |
|---|---|---|
| 1 | `uv run pytest --collect-only -q` | `1339 tests collected in 2.35s` |
| 2 | `uv run pytest tests/test_driver_selector.py tests/test_browser_paths.py tests/test_device_config.py -q` | `74 passed in 0.21s` |
| 3 | `uv run pytest tests/test_scan_mode.py tests/test_engine_spec.py tests/test_engine_planner.py tests/test_driver_contract.py tests/test_driver_playwright.py -q` | `322 passed in 1.53s` |
| 4 | `uv run pytest tests/test_driver_nodriver.py -q` | `111 passed in 13.77s`（含真 Chrome `scan_count=2`） |
| 5 | `uv run pytest api_service/tests/test_ui_static.py api_service/tests/test_api_end_to_end_dry_run.py -q` | `16 passed, 2 warnings in 15.08s` |
| 6 | `uv run python -c "from libs import browser_paths; print(browser_paths.resolve_chrome_path(), browser_paths.resolve_firefox_path('.'))"` | chrome=`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`；firefox=`None` |
| 7 | `uv run python -c "... spec_digest(auto) vs spec_digest(engine=chromium)"` | `6cb4f72b...` vs `22549772...`（证明默认值进摘要） |
| 8 | §4.3 的 `scan_count=3` heredoc | `ok= True error= None hits= 3` |
| 9 | `uv run python scripts/fingerprint_driver_compare.py --limit 2 --injection none --quiet --json /tmp/fp_smoke.json` | 维度差异 0、语义自检 6/6 一致、启动 0.89s(nodriver)/0.93s(playwright)、RSS 687.2/608.0MB、残留 0 |

**两条既有噪声，冒烟时别当本次回归**：
1. Python 退出时打印 `RuntimeError: Event loop is closed`（`asyncio/base_subprocess.py` 的 `__del__`），进程退出码仍为 **0**。序 4 与 §4.3 都会出现，属既有现象。
2. `scan_count=3` 真机跑时日志出现 `tree_process ... 失败，回退 AI 流程 error='NodriverPage' object has no attribute 'locator'`：`通用三步` 自动化规则走 `.locator`，nodriver 后端没有该成员，因此必然回退 AI 流程。`result.ok` 仍为 True（三个自动化全关时不阻断），但这是**既有缺陷**，建议在计划书风险章记一条，别在验收时被误判为本次引入。

## 9. 给计划书的一句话接口

> 测试章节请直接引用本文：验收 =（a）`uv run pytest -q` 的 `passed/skipped/failed` 三数与 1339 基线对齐且 `failed=0`；（b）§4.3 多轮真机 `hits==3`；（c）§4.5 指纹对照维度差异 0；（d）`KUNKUN_BROWSER_KERNEL=firefox` 一行回滚可复现；（e）任务级结果能读到实际内核（§5.3）。前四条不满足即不得发版，第五条不满足则翻转结论不可证伪。
