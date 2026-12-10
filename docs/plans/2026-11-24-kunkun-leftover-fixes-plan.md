# KunKun v0.5.0 遗留问题修复计划书

> **计划编号**：PLAN-20261124-LEFTOVER
> **关联需求**：「遗留问题有修复方案吗」→ 要求把 v0.5.0 发布后遗留的 5 项问题给出可执行的修复方案
> **基线版本**：App `2.8.0` / Python 包 `0.5.0`（`master`，HEAD `23952ec`，工作区干净）
> **目标版本**：App `2.8.1` / Python 包 `0.5.1`（patch 级；见 §七）
> **一句话方案**：修掉两个「会真的误导人」的缺陷（健康检查说谎、测试线程 stderr 噪声）、纠一句措辞、补一份换机验证脚本；另有 2 项明确**不做**并写清理由。
> **编写时间**：2026-11-24
> **本计划书不含实现**：代码改动以 F1–F4 四个 Task 拆解（§四）。

---

## 一、背景与范围

v0.5.0（浏览器内核可选）发布后留下 5 项已知问题。本计划书逐项给出：现状证据、修复方案、成本、风险、以及**是否应该做**。

| # | 问题 | 性质 | 本册结论 |
|---|---|---|---|
| F1 | `/healthz` 的 `firefox_available` 只判「文件存在」，判不出「能不能启动」 | **真缺陷**（健康检查说谎） | 做 |
| F2 | WebUI 测试线程偶发 `RuntimeError: Event loop is closed` | 噪声（退出码仍 0） | 做 |
| F3 | `preflight` 的 hint 第三段在「显式 firefox 缺失」出口下语义循环 | 措辞瑕疵 | 做（顺手） |
| F4 | Playwright Firefox 全链路未在真实图形环境验证过 | 验证缺口，非代码缺陷 | 做（换环境执行） |
| N1 | `saveIni` 整文件重写会抹掉 `setting.ini` 注释 | 既有语义 | **不做**（§三 N1） |
| N2 | GUI 链路里 `ini=firefox` 等价于 `auto`（无法表达「显式 firefox」） | 设计取舍 | **不做**（§三 N2） |

---

## 二、证据基线（`[实测]`，2026-11-24 于本机 macOS/arm64）

F1 与 F4 共用同一组实测数据——这组数据同时说明了「为什么 F1 不能靠 `--version` 探针」：

| 试验 | 命令/做法 | 结果 |
|---|---|---|
| 二进制可用 | `Nightly.app/Contents/MacOS/firefox --version` | ✅ `Mozilla Firefox 146.0.1`（**能跑**） |
| build 匹配 | `uv run playwright install --dry-run firefox` | 期望 `firefox-1509`，本机**正是** 1509（版本没配错） |
| playwright 版本 | `importlib.metadata.version("playwright")` | `1.58.0`（`pyproject.toml` 写的是 `>=1.58.0`） |
| headless 启动 | `p.firefox.launch(headless=True)` | 进程起来了（`pid=59963`），随后 `GFX1: RenderCompositorSWGL failed mapping default framebuffer`，**Juggler 永不握手**，35–75s 后被 SIGKILL |
| 三组 prefs | `gfx.webrender.software` / 关 WebGL / 关 webrender | 三组**全部 TIMEOUT**，与 prefs 无关 |
| headed 启动 | `p.firefox.launch(headless=False)` | 直接 `Failed to launch the browser process` → 该执行环境**无窗口/图形会话** |

**两条结论**：

1. Playwright Firefox 在本执行环境**跑不起来**，属环境限制（无图形会话），不是代码缺陷；
2. `firefox --version` 能过、`launch` 却挂 → **「二进制存在」与「能启动」是两件事**，这正是 F1 的存在理由。

---

## 三、逐项方案

### F1｜可用性探针：别再让 `/healthz` 说谎

**现状（缺陷链）**

```
api_service/routers/meta.py:63-79  resolve_browser_status()
    firefox_available = resolve_firefox_path(resource_dir) is not None    ← 只判路径
libs/kunkun_engine/session.py:163-165  _firefox_available()
    return browser_paths.resolve_firefox_path(BASE_PATH) is not None      ← 同样只判路径
```

后果（就在本机成立）：`resolve_firefox_path()` 有值 → `firefox_available=True` → `auto` 按 R1 选 `firefox/playwright` → 启动必然挂起/失败；而 R2（Firefox 不可用则回退 Chromium）**不会触发**，因为它认为 Firefox 可用。同时 `/healthz` 报 `ready=true`。

**方案**：新增「能否启动」探针，把「路径存在」升级为「路径存在 **且**（探针启用时）能启动」。

| 设计点 | 决定 | 理由 |
|---|---|---|
| 放哪 | 新模块 `libs/browser_readiness.py` | 必须 import playwright 才能真启动；而 `libs/browser_driver/` 有「只有 playwright_backend 可 import playwright」的铁律（会被白名单测试断言） |
| 探什么 | 真 `playwright.firefox.launch()` + 立即 close | `--version` 已实测无鉴别力（见 §二） |
| 开关 | `KUNKUN_BROWSER_PROBE=1` 才启用，**默认关** | 一次真启动要数秒到数十秒；默认开会拖慢 GUI 启动与每个 API 进程 |
| 缓存 | 进程内 TTL 缓存（建议 600s），一次进程只探一次 | 探针昂贵，且浏览器可用性在进程生命周期内基本不变 |
| 超时 | 单次 8s（可配 `KUNKUN_BROWSER_PROBE_TIMEOUT`），超时视为不可用 | 本机实测挂起 >35s，必须有硬上限 |
| 失败表现 | `firefox_available=False` + 一条 warning 日志 | **不加字段**：`BrowserStatus` 三字段被 `api_service/tests/test_api_meta.py:136-141` 冻结，加字段会破契约 |
| 生效点 | `resolve_browser_status()`（healthz）与 `_firefox_available()`（引擎 R2） | 两处同源，否则「healthz 说不健康、任务却说可用」 |

**验收**

| 检查 | 期望 |
|---|---|
| 本机 `KUNKUN_BROWSER_PROBE=1` 起服务 | `/healthz.browser.firefox_available == false`、`chromium_available == true`、`ready == true`（任一内核可用即就绪） |
| 同上，跑一个 `auto` 任务 | `kernel == "chromium"`（R2 回退生效）、日志有一条「Firefox 探针失败，回退 Chromium」 |
| 不设 `KUNKUN_BROWSER_PROBE` | 行为与 2.8.0 完全一致（回归不得变化） |
| 探针缓存 | 连续 3 次 `/healthz` 只触发 1 次真实启动（用计数器/桩断言） |

### F2｜WebUI 测试线程的 loop 收尾

**现状（初版归因已被实测推翻，以本段为准）**：三个 `live_server` 夹具用 `threading.Thread(target=server.run)`，`uvicorn.Server.run()` 内部是 `asyncio.run(self.serve())`。

**实测修正（t2 交付时发现）**：本栈 CPython `3.12.12` + uvicorn `0.46.0` 下，`asyncio.run` 走 `asyncio.Runner`，退出时**本来就会** cancel 全部 pending task、`shutdown_asyncgens()`、`shutdown_default_executor()`、`close()`。因此初版那句「旧写法漏掉 pending task 导致噪声」的因果**不成立**：把三个夹具 `git checkout` 回 HEAD（即未修状态）后，1 次全量 + 4 次三套件，`Event loop is closed` 计数**全部为 0**。

真正的噪声来源是 `BaseSubprocessTransport.__del__`——asyncio 子进程传输对象在已关闭的 loop 上 `call_soon`；仓库内 grep 无 `create_subprocess` / `asyncio.subprocess`，说明它出自浏览器驱动侧（登记为 N3），夹具层改不到它。

**因此 F2 的定位下调为「显式收尾的健壮性改造」，不是缺陷修复**：显式持有 loop、顺序执行 cancel → gather → `shutdown_asyncgens` → `shutdown_default_executor` → `close`，不再依赖 `asyncio.run` 的内部实现；行为与旧写法等价（零行为变化）。

**方案**：把「跑 server 的线程」换成一个显式持有 loop 的函数：

```python
def _serve(server: uvicorn.Server) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
```

三个套件同款夹具一起改（它们各自有一份，重复 3 次）。

**验收（已按实测修正）**：

| 检查 | 期望 |
|---|---|
| 三套件 ×3 轮 | 均 `19 passed`，`Event loop is closed` 计数 `0/0/0` |
| 截图 | 仍落 `.runtime/`，跑完 `git status docs/design/ui-preview/` 为空 |
| `_serve` 的 cancel/gather 分支确实在跑 | 在 lifespan 里注入一个 pending task，收尾后 `cancelled=1 finished=1`、stderr 0 行（证明不是死代码） |
| 等价性 | 启动轮询、20s 就绪判定、断言、截图路径零改动 |

**不再要求「revert 必须重现噪声」**：旧写法在本栈不复现（见上），该条验收作废。

### F3｜`preflight` hint 第三段措辞

**现状**：`libs/browser_driver/preflight.py:44-48`

```python
KERNEL_UNAVAILABLE_HINT = (
    "安装 Chrome/Chromium 或 Firefox；"
    "设置 KUNKUN_CHROME_PATH（Firefox 用 KUNKUN_FIREFOX_PATH）指向可执行文件；"
    "或把内核改回默认（Firefox）"      # ← 在「显式 firefox 缺失」出口下循环
)
```

**方案**：第三段改为「或改用本机已安装的另一个内核」，并同步 `tests/test_driver_contract.py:918` 的段名断言（`"改回默认"` → 新段名）。三个出口仍共用同一常量、仍逐字符相同（`len(set(hints))==1` 的断言保留）。

**验收**：`uv run pytest tests/test_driver_contract.py -q` 绿；三个出口的 `error.hint` 逐字符相等；hint 里含「安装」「KUNKUN_CHROME_PATH」「另一个内核」三个可执行项。

### F4｜Firefox 真机验证（换环境执行）

**方案**：
1. 新增 `scripts/smoke_firefox_auto.py`：构造一个最简 `TaskSpec`（`device.engine=auto`、单次访问本地 `http://127.0.0.1:PORT/`），跑一次，断言 `kernel=firefox`、`backend=playwright`、任务 `succeeded`，退出码 0/2（0=通过，2=环境不可用并打印原因，与 `scripts/fingerprint_driver_compare.py` 同风格）。
2. 脚本自带环境体检：`resolve_firefox_path()` 为空 → 退出码 2 并提示；`launch` 超时 → 退出码 2 并打印「本机无图形会话」。
3. 交付清单写明执行环境：macOS 桌面会话 / Windows 桌面 / Linux + `xvfb-run`。

**验收（在具备图形会话的机器上）**：脚本退出码 0；日志出现 `kernel=firefox backend=playwright`；与 `device.engine=firefox`（显式）各跑一次，结果一致；`engine_mismatch=false`。

### N1｜`saveIni` 抹掉注释 —— 不做

`saveIni`（`libs/KunScan.py:1399-1467`）是白名单整文件重写，这是**既有语义**，v0.5.0 未改。改它要动落盘行为并同步 ini 往返断言，收益只是几行注释留在用户配置里。

**替代**：已在 `CHANGELOG [2.8.0]` 的 Notes 与 `docs/releases/v0.5.0-2026-11-25.md` §13 写明「保存后注释消失属预期」。若将来要改，用「写前读原文件、保留 `#`/`;` 行与空行、只重写白名单键」的方案，届时单独立项。

### N2｜GUI 里 `ini=firefox ≡ auto` —— 不做

GUI 勾选框是两态（`engine="chromium" if chrome else "auto"`，`libs/KunScan.py:461`，被 `tests/test_scan_mode.py:98` 的字面量断言钉住），因此配置文件写 `firefox` 在 GUI 链路等价于「不要用 Chrome」。

要做只有两条路，代价都大于收益：

| 方案 | 代价 |
|---|---|
| 三态控件（auto/Chrome/Firefox） | 改 13 处控件断言，且推翻 v0.5.0 的 E1 决策（两态最小改动） |
| ini=firefox 时 GUI 传显式 `firefox` | **行为变更**：Firefox 缺失时 GUI 从「回退 Chromium」变「直接报错」；需改字面量断言并在发版说明标 breaking |

**替代**：已在 CHANGELOG Notes 与报告 §13 写明语义；真正的「显式 firefox 且不可用即失败」由引擎链路（`spec.device.engine=firefox` + `preflight`）承担，两条链路口径不同但各自有文档。

---

### N3｜`BaseSubprocessTransport.__del__` 的「loop 已关闭」噪声 —— 新登记，本轮不做

**现象**：全量跑在解释器退出阶段偶发 `RuntimeError: Event loop is closed`，栈指向 `asyncio.base_subprocess.BaseSubprocessTransport.__del__`（对已关闭 loop 调 `call_soon`）。

**定位（t2 交付时实测）**：仓库内 grep 无 `create_subprocess` / `asyncio.subprocess` 调用 → 噪声不来自 `live_server` 夹具，而来自浏览器驱动侧被 abandon 的 asyncio 子进程传输对象（nodriver 的浏览器进程/连接），在解释器退出时被 GC，而它绑定的 loop 已关闭。

**为什么本轮不做**：

- 与 F1–F4 无因果，退出码恒 0；
- 根治要改驱动层生命周期（显式 `transport.close()` + 在 loop 关闭前 `await asyncio.sleep(0)` drain），触及 `libs/browser_driver/nodriver_backend.py` 的会话收尾，风险远大于收益；
- 本机 flaky、无法稳定复现，改完也无法证明修好。

**建议处理路径**：等下次必须动驱动收尾时（例如接线 chromium 探针）一并做；验收口径为「全量 ×5 轮 stderr 无该 RuntimeError」。

---

## 四、实施任务拆解

| Task | 内容 | 改动点 | 依赖 | 成本 | 验收 |
|---|---|---|---|---|---|
| **F1** | 可用性探针 | 新增 `libs/browser_readiness.py`；改 `api_service/routers/meta.py:63-79` 与 `libs/kunkun_engine/session.py:163-165`；新增测试（探针失败 → `firefox_available=False`、缓存只探一次、未开开关零行为变化） | — | 1.0d | §三 F1 的四条检查 |
| **F2** | WebUI 线程 loop 收尾 | 三个 `api_service/tests/test_ui_*_web.py` 的 `live_server` 夹具 | — | 0.3d | 三套件 `Event loop is closed` 计数 0、19 passed |
| **F3** | hint 措辞 | `libs/browser_driver/preflight.py:44-48`、`tests/test_driver_contract.py:918` | — | 0.2d | 三出口 hint 逐字符相等 |
| **F4** | Firefox 真机验证脚本 | 新增 `scripts/smoke_firefox_auto.py`；`docs/releases/v0.5.1` 记录执行环境 | F1（探针可选启用） | 0.5d | 有图形会话机器上退出码 0、日志 `kernel=firefox` |

合计 **2.0 人日**（F1 1.0 + F2 0.3 + F3 0.2 + F4 0.5）。

**执行顺序**：F3（最小、先落地）→ F2 → F1 → F4。F1 与 F2/F3 无文件重叠，可并行；F4 只依赖 F1 的开关约定，可与 F1 同批。

---

## 五、测试与验收

**回归基线**：v0.5.0 收尾时 `uv run pytest -q` = **1381 passed / 0 failed**；本次修复后必须 `failed==0` 且 `collected ≥ 1381 + 新增条数`。

**必跑命令**

```bash
uv run pytest -q                                            # 全量
uv run pytest tests/test_driver_contract.py -q              # F3
uv run pytest api_service/tests/test_ui_run_web.py \
              api_service/tests/test_ui_tasks_web.py \
              api_service/tests/test_ui_resources_web.py -q 2>&1 | grep -c "Event loop is closed"   # F2，期望 0
KUNKUN_BROWSER_PROBE=1 uv run python main.py --api-serve --port 8799 &
curl -s localhost:8799/healthz | python -m json.tool            # F1，期望 firefox_available=false
# 注意：healthz 未挂 API_PREFIX，真实端点就是 /healthz（/api/v1/healthz 实测 404）
cmp ui/GUI_ui.py ui/GUI.py                                    # 本轮不动 GUI，仍须相同
uvx ruff check libs api_service tests                          # 相对 HEAD 基线只减不增
```

**破坏性验证（至少 2 条）**：① F1 把探针结果强行置 True → `/healthz` 必须回到 `firefox_available=true`（证明断言真的在判探针而不是判路径）；② F2 用「在 lifespan 里注入 pending task」验证 cancel/gather 分支真的在跑（见 §三 F2 验收）——**不要**再用「把夹具退回 `server.run` 必须重现噪声」，本栈不复现（§三 F2 实测修正）。

---

## 六、风险与回滚

| 风险 | 影响 | 规避 |
|---|---|---|
| F1 探针拖慢启动 | GUI 启动 +8s、API 进程每个 +8s | 默认**关闭**，只由 `KUNKUN_BROWSER_PROBE=1` 启用；有 TTL 缓存 |
| F1 改变 `/healthz` 语义 | 监控侧可能因 `firefox_available=false` 报警 | 该字段本就表示「可用性」而非「文件存在」；在 `/healthz` 响应说明与 CHANGELOG 写明；`ready` 判定不变（任一内核可用即就绪） |
| F1 误判（探针偶发超时） | 可用 Firefox 的机器被降级到 Chromium | 超时阈值 8s 可配；探针失败只降级不阻断（Chromium 可用即继续）；日志留证据 |
| F2 改夹具影响测试稳定性 | WebUI 冒烟变慢或 flaky | 改动只在停机收尾，不动启动与断言；三套件原样 19 passed |
| F3 改常量影响下游文案 | 无（同一常量，测试同步） | 只改一个字符串与一处断言；同批要同步 README 的「三条出路」描述（t1 已实测发现该处也会误导） |
| 真实 Chrome 冒烟偶发（**实施期实测**） | `test_api_end_to_end_dry_run::test_real_browser_smoke_runs_single_visit_with_system_chrome` 在负载下首轮失败、单跑与二轮通过 | 判定为环境时序 flake，与本轮改动无因果；验收时若出现，必须给出「单跑通过 + 二轮通过」的证据再判 flake，不得直接忽略 |

**回滚**：四项互相独立，任一可单独 `git revert` 对应提交。F1 的运行时**一行回滚** = 不设 `KUNKUN_BROWSER_PROBE`（行为立即回到 2.8.0）。

---

## 七、发版衔接

- **版本**：App `2.8.0 → 2.8.1`、Python 包 `0.5.0 → 0.5.1`（patch：F1 是缺陷修复，F2/F3/F4 无行为破坏）。
- **需同步**：`config/configs.py`（`APP_VERSION` / `PYPROJECT_PACKAGE_VERSION` / `APP_VERSION_NOTE` / `RELEASE_NOTES[0]`）、`pyproject.toml`（四项）、`uv.lock`、`CHANGELOG.md` 新增 `[2.8.1]`、`docs/releases/v0.5.1-<日期>.md`。
- **CHANGELOG 首句口径**：`修复 /healthz 的 Firefox 可用性判定：由「可执行文件存在」升级为「（启用探针时）能真正启动」；默认行为不变。`
- `tests/test_version_consistency.py` 必须绿（它冻结「CHANGELOG 顶部小节版本 == APP_VERSION」与「发版报告存在且含验证命令」）。

---

## 八、执行前确认项（含默认方案）

| # | 待确认 | 默认方案 |
|---|---|---|
| 1 | F1 探针默认开还是关 | **默认关**（`KUNKUN_BROWSER_PROBE=1` 才启用），避免拖慢启动 |
| 2 | 探针超时阈值 | 8s，可用 `KUNKUN_BROWSER_PROBE_TIMEOUT` 覆盖 |
| 3 | 探针缓存 TTL | 600s（进程内） |
| 4 | 是否也给 Chrome 加探针 | **不加**：Chrome 用 nodriver 走 CDP，实测启动稳定；先解决已知问题 |
| 5 | F4 的执行环境 | 本机 macOS 桌面会话优先；否则 Linux `xvfb-run` |
| 6 | 版本节奏 | 2.8.1 / 0.5.1（patch），四项一起发 |
| 7 | N1/N2 是否随本轮顺便做 | **不做**，理由见 §三 |
