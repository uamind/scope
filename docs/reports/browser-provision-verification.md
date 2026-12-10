# SCOPE 浏览器供给 · 独立验证报告（T14 / 计划书 §2.3 / §13）

- 验证时间：2026-11-27T10:08–10:25 +08:00
- 验证者：`verify`（独立验证，未修改业务代码）
- 计划书：`docs/plans/2026-11-26-kunkun-browser-provisioning-plan.md`
- 代码基线：`4659b69`（工作区 110 项未提交改动：74 项既有基线 + 本轮团队改动；本轮不据此判 diff）
- 宿主：Darwin arm64 / CPython 3.12.12 / 随包 lock 表 sha256 `65d63b7a…5470d`
- 结论：**AC-1 ~ AC-10 全部通过**（AC-1 的“真实发行物”、AC-2 的“干净机”两项受本机条件限制，见 §6）；
  另报 3 条 finding：F1（release-blocking 债）、F2（国内首装文案）、F3（legacy 状态行 cosmetic）。

---

## 1. 验收总表

| AC | 结论 | 判据 | 证据（命令 / 输出） |
|---|---|---|---|
| AC-1 | **PASS**（发行物本体未构建，见 §6） | dist 无 `firefox*`、体积 <180MB | `collect_packaged_datas()`：51 条 datas、firefox 0、lock 表命中；spec stub：同样 0；`build.ps1` 无 firefox；`test_packaging_datas.py` 12 passed |
| AC-2 | **PASS**（自动化等价证据；无干净机） | 启动→向导→下载→探针→跑任务，不重启 | `test_install_end_to_end_writes_manifest`、`test_install_runs_in_real_subprocess_and_reaches_ready`、`test_onboarding_always_writes_ini_and_autostarts_install`；smoke chromium real task exit 0 |
| AC-3 | **PASS** | 只装系统 Chrome：选“使用我的 Chrome”→`browserEngine=chromium`→任务 `kernel=chromium` | live `api.status(source="system")` 选中系统 Chrome；`select_engine("chromium")`→`('chromium','nodriver')`；smoke `--task`：`kernel=chromium backend=nodriver engine_mismatch=false` |
| AC-4 | **PASS** | 附录 A 每来源至少 1 条单测；坏二进制全拦 | `test_browser_provision_candidates.py` 77 passed（注册表 / Caskroom / flatpak / snap / PATH / 缓存 / 8 道闸门）；`_resolve.py` 37 passed |
| AC-5 | **PASS**（断网为离线模拟） | 断网三段式错误；`--offline-dir` 有 zip 可装 | `test_install_from_offline_dir` / `test_install_offline_missing_artifact` 2 passed；`test_install_failure_uses_three_segment_hint` |
| AC-6 | **PASS** | /healthz 三字段、14+7 错误码、结果 14 字段、R1–R5 | live /healthz：`browser` 键恰为 3 个；21 个 err_code 逐字不变；结果 14 字段契约测试；72 条 selector 用例；26 条契约用例 |
| AC-7 | **PASS** | `SCOPE_BROWSER_PROVISION=legacy` 与 2.9.0 逐字一致 | 71 条 legacy 用例；独立对比 git `4acfe7d:libs/browser_paths.py` 7/7 场景相等；legacy 不 import api、不采纳 manifest |
| AC-8 | **PASS** | /api/v1/browsers 可读来源/版本/状态；manifest 字段齐全 | live /browsers 200：每引擎 selected（source/path/version）+ installs + lock_versions；manifest 视图 4 字段；契约/API 用例全绿 |
| AC-9 | **PASS** | 装完同一进程内可用（不重启） | 独立脚本：先缓存 None → 写 manifest → **不调 invalidate** 立刻解析到新路径（`(mtime,size)` 指纹命中）；GUI 刷新用例 |
| AC-10 | **PASS** | 并发安装一个 202、一个 queue_full；manifest 不坏 | `test_install_rejects_second_job_with_install_in_progress`：429 `queue_full` + `reason=install_in_progress` + 只 spawn 1 次；schema v3 独立表用例 |

---

## 2. 基线核对（任务给定的 ①–⑤）

| # | 基线 | 本轮观察 | 是否计为失败 |
|---|---|---|---|
| ① | `test_run_paths` 与 `test_runtime_paths` 同批顺序污染 | 全量一次跑完 **2145 passed**，未出现该顺序失败 | 否 |
| ② | `#!` 包装器、隔离位默认只告警是设计内 | `test_gate_magic_accepts_posix_script_wrapper`、`test_gate_quarantine_warns_without_rejecting` 均通过；GUI 三态把警告与不可用分开 | 否 |
| ③ | 工作区原有 74 个未提交改动 | 当前 110 项（含本轮），报告只以运行证据判定，未把 diff 当验收 | 否 |
| ④ | `NO_PROXY` 含 `[::1]` 会让 httpx 抛 InvalidURL | 带/不带各跑一次 api_service：均 416 passed；专用 `test_api_outbound_http_env.py` 14 passed（显式 monkeypatch 恢复 hostile env） | 否 |
| ⑤ | 缺随包 lock 表时 install 报 `lock_missing` 属设计内 | 临时移走 lock 表：provision 特性用例 533 passed / 3 skipped（显式 skip 理由），install 路径仍按 `lock_missing` 报错 | 否 |

> ④ 的说明：`api_service/tests/conftest.py` 仍在会话级清理 `NO_PROXY` 的方括号条目，
> 因此“带 hostile env 跑全量”通过不等于“已去掉夹具”。产品侧修复由
> `api_service/tests/test_api_outbound_http_env.py` 的 14 条用例独立证明
> （它们在用例内用 `monkeypatch.setenv` 把 `[::1]` 放回去，断言产品代码不再炸）。

---

## 3. 重点验证 ⑥–⑭

### ⑥ 端到端“装完不重启即可用”

独立脚本（`/tmp/verify_t14_norestart.py`，不改仓库）：

1. 把进程内 `manifest.browsers_dir()` 指向临时 root（托管路径 provider 与缓存指纹读同一份清单，与生产同构）；
2. `api.current_executable("firefox", source="managed")` → `None`（缓存已写入）；
3. 写一条 manifest 安装记录（不调用 `api.invalidate()`）；
4. 同进程再次 `current_executable`。

输出：

```text
before install (cached None): None
after install (same process, no invalidate): /var/folders/.../browsers/firefox/999/firefox
picked up via (mtime,size) stamp: True
```

结论：**PASS**。缓存键之外的 manifest `(st_mtime_ns, st_size)` 指纹确实能让“忘记 invalidate”的路径也立刻看见新装版本（`libs/browser_provision/api.py:105-155`）。

### ⑦ 用例不依赖仓库态（有表 / 临时移走随包表）

```bash
# 有表
uv run pytest tests/test_browser_provision_*.py tests/test_browser_paths.py \
  tests/test_browser_paths_legacy_compat.py tests/test_browser_paths_legacy_mode.py \
  tests/test_browser_lock_table.py tests/test_browser_settings.py tests/test_packaging_datas.py -q
# → 586 passed in 9.28s

# 临时移走 libs/browser_provision/browsers.lock.json（trap 保证恢复）
uv run pytest tests/test_browser_provision_*.py tests/test_browser_paths.py \
  tests/test_browser_paths_legacy_compat.py tests/test_browser_paths_legacy_mode.py \
  tests/test_browser_settings.py tests/test_packaging_datas.py -q
# → 533 passed, 3 skipped in 8.84s
#   skip 理由：2× test_browser_provision_cli“随包 lock 尚未入库”、1× test_packaging_datas 同
# 恢复后 sha256 与移走前一致（65d63b7a…5470d）
```

补充：`tests/test_browser_lock_table.py` 是**随包表本身的契约测试**，缺表时在 collection
阶段按 `lock_missing` 报错（不是特性用例的仓库态依赖；该文件的对象就是这张已入库的表）。
按任务口径“provision 全量”应指 `test_browser_provision_*` 特性用例，二者结论均为 PASS。

### ⑧ release-blocking 债：`--browser-verify` 仍调私有 `_run_with_hard_timeout`

`libs/browser_provision/cli.py:431-444`：

```python
def default_prober(engine: str, executable: str) -> object:
    ...
    ok, detail = browser_readiness._run_with_hard_timeout(...)  # 私有 API
```

API 路由有防御（`api_service/routers/browsers.py:254` 用 `getattr(..., None)` + 缺失降级），
**CLI 没有**：上游一改签名/改名，`--browser-verify` 直接 AttributeError。
→ 记为 **F1（high，release-blocking 债）**，不是本轮功能失败。

### ⑨ legacy 模式 `--browser-status` 仍打印“版本矩阵表”行（cosmetic）

`SCOPE_BROWSER_PROVISION=legacy uv run python main.py --browser-status` 输出：

```text
回滚模式 legacy：解析走 2.9.0 冻结表，安装/升级不可用
设置：engine=auto source=auto pinned=（未钉版） download_proxy=task
版本矩阵表：2026-11-27（resource）      ← legacy 不参与安装，这一行是误导
...
```

→ 记为 **F3（low，cosmetic）**。

### ⑩ legacy 抽样复核

| 项 | 证据 | 结果 |
|---|---|---|
| api 不参与 | 子进程中 `resolve_executable(..., legacy)` 前后 `"libs.browser_provision.api" in sys.modules` 均为 False | PASS |
| manifest 不采纳 | 临时 `browsers/firefox/999` + manifest 记录存在时，legacy 解析仍返回 `None` | PASS |
| 与 2.9.0 冻结表逐字一致 | 直接 `git show 4acfe7d:libs/browser_paths.py` 加载 2.9.0 参考实现，与 `legacy.legacy_*` 在 7 个场景（随包 / 缓存取高 revision / 旧环境变量 / which 兜底 / Chrome 环境变量 / which 顺序 / 系统绝对路径）逐条相等 | 7/7 PASS |

### ⑪ accepted-risk：`read` 蕴含 `config:read`

- `api_service/auth.py:126-128`：`"read": {"tasks:read","devices:read","config:read","instances:read"}`；
- live `GET /api/v1/browsers`（bootstrap token）返回 `paths_masked=false`，engine selected 的
  `path` 是绝对路径（`/Applications/Google Chrome.app/…`）。
- 结论：**已确认的 accepted-risk**，不新增 finding；脱敏只对“仅 `tasks:read` 类窄 scope”生效。

### ⑫ 供给层执行期（source / pinned / download_proxy）

**来源过滤**（live，darwin）：

```text
source=system :
  chromium selected: /Applications/Google Chrome.app/... (source=system)
  firefox  selected: None | playwright_cache 被拒：source_not_allowed（允许：system）
source=managed:
  chromium selected: None | system 被拒：source_not_allowed（允许：managed, playwright_cache）
  firefox  selected: …ms-playwright/firefox-1509/… (source=playwright_cache)
```

**钉版未安装**：

```text
pinned=0.0.0-not-installed
  chromium selected=None，explanation：已钉版 0.0.0-not-installed，但 chromium 没有该版本的
  可用候选（现有：无）；请安装该版本或清空 browserPinnedVersion
  firefox  同（现有：rev1509）
```

**下载代理三模式 → trust_env**：

```text
system -> True | none -> False | task -> False | bogus -> False（warning 后按 task）
```

真实下载失败对照（本地起一个记录请求的 HTTP 代理，目标指向未监听端口）：

```text
none:   trust_env=False  reason=download_failed  ConnectError: Connection refused  proxy_hits=[]
system: trust_env=True   reason=download_failed  HTTP 404（http://127.0.0.1:9/payload.zip）  proxy_hits=['http://127.0.0.1:9/payload.zip']
```

→ system 真的走了环境代理，none/task 真的直连；语义与 `download_trust_env()` 一致。

### ⑬ `download_proxy=task` 默认等价直连：失败文案两条出路检查

实际 GUI 文案（`libs/KunScan.py:730-760`，`browser_failure_hint("firefox","download_failed")`）：

```text
缺少 Firefox（当前平台）：download_failed · 命令：python main.py --browser-setup --engine firefox
（离线：--offline-dir <zip 目录>） · 界面：设置 → 浏览器 → 「下载或更新」或走向导
has browserMirror: False
has browserDownloadProxy: False
```

CLI 失败分支（`libs/browser_provision/cli.py:786-787`）只打印
`失败：<engine> <reason>（<detail>）`，同样没有两条设置出路。
→ 记为 **F2（medium）**：文案给了命令、离线目录与界面入口，但**没有**同时给出
`browserMirror` 与 `browserDownloadProxy=system`；国内用户首次初始化会踩。

### ⑭ GUI 把 source / pinned / proxy 真正传进供给层

代码（`libs/KunScan.py`）：

- `collect_browser_status()` → `api.status(source=settings.source, pinned=settings.pinned_version or None)`（:870-885）；
- `_current_executable()` → `api.current_executable(..., source=..., pinned=...)`（:503-511）；
- 安装 spec 带 `download_proxy`（:4439），`default_browser_install` 落成
  `InstallOptions(download_proxy=...)`（:964-965）；
- `source_filtered` 提示条（:627-631）：`未找到{source_label}浏览器 · 当前 browserSource={source}
  （改回 auto 或先装一份对应来源的浏览器）`；
- `browserCustomSourceBlocked()`（:3733-3740）与 `browserPinnedVersionMissing()`（:3742+）禁用动作并给 tooltip。

用例：

```bash
uv run pytest tests/test_browser_provision_gui.py -q \
  -k 'source_request or lazy_executable or source_system or pinned_missing or custom_source_without or download_proxy or install_spec'
# → 8 passed
```

其中 `test_source_system_hides_managed_candidate_and_hint_says_system` 断言
`source=system` 且只有托管安装时，提示条为 `source_filtered`、点名“系统浏览器”与
`browserSource=system`，且托管行显示 `source_not_allowed`（可行动文案：改回 auto 或装对应来源）。

---

## 4. AC 逐条证据

### AC-1 发行包零内置（PASS，发行物本体未构建）

```bash
uv run python - <<'PY'
from tools.pyinstaller_datas import collect_packaged_datas
datas = collect_packaged_datas(".")
print(len(datas), [d for d in datas if "firefox" in d[0].split("/")])
print([d for d in datas if d[0].endswith("browsers.lock.json")])
PY
# → 51 []
# → [('libs/browser_provision/browsers.lock.json', 'libs/browser_provision')]

grep -n 'firefox' build.ps1        # → 无输出（0 行）
uv run pytest tests/test_packaging_datas.py -q   # → 12 passed
```

用 stub 执行 `kunkun.spec`（PyInstaller 未真正打包）：

```text
spec datas: 51
spec firefox: 0
spec lock: [('libs/browser_provision/browsers.lock.json', 'libs/browser_provision')]
spec ui_web: 13
spec scripts: ['mainbo.py'] exe: scope
backend hiddenimports: ['libs.browser_driver.nodriver_backend', 'libs.browser_driver.playwright_backend']
```

- `PACKAGED_DATA_DIRS=("ui","ui_web","img","js")`，`EXCLUDED_DATA_DIRS=("firefox",)`；
- `dist/` 在本机不存在（未构建），因此“解包后 find=0 / 体积<180MB”无法实测；
  源码树 `firefox/` 仍为 308MB，但不在 datas 中。**见 §6 局限**。

### AC-2 纯净机一键可用（PASS，自动化等价）

```bash
uv run pytest api_service/tests/test_api_browsers.py::test_install_runs_in_real_subprocess_and_reaches_ready -q  # 1 passed
uv run pytest tests/test_browser_provision_download.py::test_install_end_to_end_writes_manifest -q               # 1 passed
uv run python scripts/smoke_browser_provision.py --engine chromium --task --no-report --json
# → result=pass, exit_code=0, step task pass: kernel=chromium backend=nodriver engine_mismatch=false
```

- 安装状态机（下载→校验→解压→登记→探针）由 fake artifact 用例覆盖；GUI 向导自动起装
  `test_onboarding_always_writes_ini_and_autostarts_install` 通过；
- 本机不是干净机，未做“新系统无浏览器 → 真实下载”的全链路；T13 三平台冒烟仍为发版门禁。

### AC-3 用我的浏览器（PASS）

```text
api.status(source="system"): chromium selected=/Applications/Google Chrome.app/Contents/MacOS/Google Chrome
select_engine("chromium") -> ('chromium','nodriver')
smoke --task: kernel=chromium backend=nodriver engine_mismatch=false
```

### AC-4 探测覆盖 / 坏二进制（PASS）

```bash
uv run pytest tests/test_browser_provision_candidates.py -q   # 77 passed
uv run pytest tests/test_browser_provision_resolve.py -q      # 37 passed
```

覆盖：win32 Program Files / LocalAppData / 注册表（含 WOW6432）/ BLBeacon；darwin
/Applications、用户目录、Canary、Caskroom；linux /usr/bin、/opt、flatpak、snap、
`PLAYWRIGHT_BROWSERS_PATH`；八道闸门含 0 字节、错架构、无执行位、PE/ELF/Mach-O、
世界可写目录、隔离位、`#!` 包装器。

### AC-5 断网 / 离线（PASS，离线为模拟）

```bash
uv run pytest tests/test_browser_provision_download.py -q -k "offline"   # 2 passed
uv run pytest tests/test_browser_provision_gui.py -q -k "install_failure_uses_three_segment_hint"  # included in 586
```

失败文案三段式：缺什么 / 一条可执行命令 / 一个界面入口（`browser_failure_hint`）。
本次未真正切断网络；“断网失败”由 MockTransport 的 4xx/5xx/连接错误用例覆盖。

### AC-6 不破契约（PASS）

```bash
# live /healthz（TestClient，临时 data_dir；hostile NO_PROXY）
healthz_status: 200
healthz_browser_keys: ['available','chromium_available','firefox_available']
healthz_browser: {"firefox_available": true, "chromium_available": true, "available": true}
ready: True

# 错误码
total: 21
first14: unauthorized, forbidden_scope, rate_limited, queue_full, invalid_spec,
         invalid_target_url, device_pool_empty, proxy_unreachable, browser_launch_failed,
         vision_budget_exceeded, task_timeout, cancelled, not_found, internal_error
ext7:    instance_limit_reached, instance_conflict, instance_not_ready, instance_gone,
         instance_lease_held, cdp_policy_denied, cdp_unauthorized

# 契约 / selector
uv run pytest tests/test_api_browsers_contract.py api_service/tests/test_api_contract.py \
  api_service/tests/test_api_results.py::test_results_fields_match_contract -q   # 26 passed
uv run pytest api_service/tests/test_api_meta.py -k healthz -q                    # 5 passed
uv run pytest tests/test_driver_selector.py tests/test_browser_engine_choice.py -q # 72 passed
```

结果最小集 14 字段（契约测试 `test_result_min_set_is_frozen`）：`visit_index, status,
target_url, landing_url, visited_at, dwell_seconds, scan_count, clicked, captcha_solved,
outbound_ip, user_agent, device, proxy, artifacts`。

R1–R5 实测：

```text
R1 auto+ff available  -> ('firefox','playwright')
R2 auto+ff missing    -> ('chromium','nodriver')
R3a explicit firefox  -> ('firefox','playwright')
R3b explicit chromium -> ('chromium','nodriver'); chrome_flag 同
R4 browserscan        -> ('firefox','playwright'); 显式 chromium 时不被强制
R5 http proxy + ff    -> ('chromium','nodriver'); socks proxy 保持 firefox
```

### AC-7 回滚（PASS）

```bash
uv run pytest tests/test_browser_provision_legacy.py tests/test_browser_paths_legacy_mode.py -q  # 71 passed
SCOPE_BROWSER_PROVISION=legacy uv run python main.py --browser-status       # banner + 2.9.0 探测
SCOPE_BROWSER_PROVISION=legacy uv run python main.py --browser-status --json # provision_mode=legacy
```

独立比对结果见 §3 ⑩（7/7 与 git blob 相等）。

### AC-8 可审计（PASS）

```text
GET /api/v1/browsers -> 200
paths_masked: False
manifest keys: ['corrupt','installs','schema_version','updated_at']
engine chromium: selected source=system, lock_versions=['145.0.7632.6'], candidates=1
engine firefox : selected source=playwright_cache version=rev1509, lock_versions=['1509']
```

每个引擎的 selected（来源/状态/路径）+ installs + lock_versions 均可读；
Firefox 给出 `version=rev1509`，系统 Chrome 的 `version` 为 `null`——这是闸门⑦（`--version`）
不在 `status` 里 fork 的既有设计（GUI 显示「版本未知」，`browser_panel.VERSION_UNKNOWN`），
不是本轮回归；需要版本号的调用方走 `probe_browser_version` / `--browser-verify`。
`/healthz` 仍只有三个布尔字段，细分信息只在新端点（形状未被污染）。

### AC-9 装完即用（PASS）

见 §3 ⑥：同一进程、未调用 `invalidate()`，写入 manifest 后立刻解析到新路径；
GUI `test_install_button_runs_job_and_refreshes` / `applyBrowserInstallEvent` 的
`invalidateBrowserCache + refreshBrowserHint` 路径同时覆盖“显式失效”分支。

### AC-10 并发安全（PASS）

```bash
uv run pytest api_service/tests/test_api_browsers.py::test_install_rejects_second_job_with_install_in_progress -q
# → 1 passed：first 202 + job_id；second 429 err_code=queue_full reason=install_in_progress；
#   spawn 只发生 1 次
```

`browser_installs` 是独立 schema v3 表（`test_schema_v3_adds_browser_installs_table` 通过），
不与 tasks 表混写；manifest 文件锁/原子写用例在 provision 套件内通过。

---

## 5. Findings（不修业务代码，交 captain）

### F1 — `--browser-verify` 仍硬耦合 `browser_readiness` 私有函数（HIGH / release-blocking 债）

- 位置：`libs/browser_provision/cli.py:431-444`（调用点 :441）
- 问题：`default_prober` 直接调用 `browser_readiness._run_with_hard_timeout`（下划线私有）。
  API 路由同功能处用了 `getattr(..., None)` + 缺失降级（`api_service/routers/browsers.py:254-256`），
  CLI 没有；上游改签名/改名时 `--browser-verify` 会 AttributeError，而不是给出可读失败。
- 要求修复：在 `libs/browser_readiness.py` 暴露公开探针（例如
  `probe_executable(kernel, executable)`），CLI 与 API 都改走公开入口；加一条签名/降级用例。

### F2 — 下载失败文案缺 `browserMirror` 与 `browserDownloadProxy=system` 两条出路（MEDIUM）

- 位置：`libs/KunScan.py:730-760`（GUI 三段式）、`libs/browser_provision/cli.py:786-787`（CLI）
- 证据：`browser_failure_hint("firefox","download_failed")` 输出不含 “browserMirror/镜像”，
  也不含 “browserDownloadProxy/代理”；两条均缺（任务口径：缺一记 finding）。
- 影响：国内用户首次初始化遇到网络失败时，文案只给 `--offline-dir` 与界面入口，
  不知道可以换镜像或把下载代理改成 `system`。
- 要求修复：网络类失败（`download_failed` / `checksum_mismatch` 等）的 hint 增加两条可执行
  出路：“设置 → 浏览器 → 镜像地址（browserMirror）”与“下载代理改 system
  （browserDownloadProxy=system）”；CLI 失败分支同样补一行。

### F3 — legacy `--browser-status` 仍打印“版本矩阵表”行（LOW / cosmetic）

- 位置：`libs/browser_provision/cli.py:461-466`（人读格式）、`run_status`
- 证据：`SCOPE_BROWSER_PROVISION=legacy … --browser-status` 仍有
  `版本矩阵表：2026-11-27（resource）`，但 legacy 不参与安装/升级。
- 要求修复：legacy 模式把该行替换为“回滚模式：不读取版本矩阵表（安装/升级不可用）”，
  或在 legacy 下不打印；不影响 JSON 的 `provision_mode`。

### 非 finding（已确认的设计内行为）

- 缺随包 lock 表 → `lock_missing`（任务基线⑤）；
- `#!` 包装器、隔离位默认只告警（基线②）；
- `tests/test_browser_lock_table.py` 缺表时 collection error：该文件的对象就是“已入库的随包表”，
  缺表应显式失败；provision 特性用例在缺表时 3 条按明确理由 skip，符合降级设计；
- GUI 安装失败 stderr 的 `Event loop is closed` 是解释器退出噪声（smoke `--task` exit 0），
  不影响结论。

---

## 6. 局限与未覆盖

1. **无 dist 产物**：本机未构建发行包，AC-1 的“解包后 find / 体积<180MB”只能以
   datas 清单 + spec stub + build.ps1 静态等价证据替代；发版前需在构建机跑一次
   `unzip -l dist/scope-*.zip | grep -c 'firefox/'`（期望 0）与体积检查。
2. **无干净机**：AC-2 的“新系统 → 向导 → 真实下载 → 任务”未在本机执行；
   下载路径用 MockTransport/离线 zip 覆盖，真实网络安装仍是 T13 三平台门禁。
3. **Firefox 真启动**：本机仅验证 Chromium 真任务；Firefox 走 Playwright 缓存解析通过，
   真实 launch 仍受 macOS 桌面会话限制（T13 记录 firefox 为 unavailable，非产品断言失败）。
4. **NO_PROXY 全量运行**：conftest 仍会清理方括号条目；产品侧修复由专用 14 条用例证明，
   全量“带 hostile env”通过不单独作为修复证据。
5. **未跑真实断网**：AC-5 的断网场景为 MockTransport 模拟；离线 zip 路径为本地假 artifact。

---

## 7. 复现命令清单

```bash
# 全量
uv run pytest tests -q                                  # 2145 passed, 21 warnings, 120.99s
env -u NO_PROXY -u no_proxy uv run pytest api_service/tests -q   # 416 passed, 64.93s
uv run pytest api_service/tests -q                      # 416 passed, 65.06s（hostile [::1] 在环境里）

# 契约 / 关键面
uv run pytest tests/test_api_browsers_contract.py api_service/tests/test_api_contract.py \
  api_service/tests/test_api_results.py::test_results_fields_match_contract -q   # 26 passed
uv run pytest api_service/tests/test_api_meta.py -k healthz -q                    # 5 passed
uv run pytest tests/test_driver_selector.py tests/test_browser_engine_choice.py -q # 72 passed
uv run pytest api_service/tests/test_api_outbound_http_env.py -q                  # 14 passed

# 供给 / 打包 / legacy / GUI
uv run pytest tests/test_browser_provision_*.py tests/test_browser_paths.py \
  tests/test_browser_paths_legacy_compat.py tests/test_browser_paths_legacy_mode.py \
  tests/test_browser_lock_table.py tests/test_browser_settings.py tests/test_packaging_datas.py -q  # 586
uv run pytest tests/test_browser_provision_gui.py -q \
  -k 'source_request or lazy_executable or source_system or pinned_missing or custom_source_without or download_proxy or install_spec'  # 8
uv run pytest tests/test_browser_provision_legacy.py tests/test_browser_paths_legacy_mode.py -q  # 71
uv run pytest tests/test_packaging_datas.py -q          # 12

# CLI / 冒烟
uv run python main.py --browser-status --json
uv run python main.py --browser-setup --engine all --dry-run --print-urls
SCOPE_BROWSER_PROVISION=legacy uv run python main.py --browser-status
uv run python scripts/smoke_browser_provision.py --engine chromium --task --no-report --json  # exit 0
```

> 附注：按 §13.3 跑 `scripts/smoke_browser_provision.py --engine chromium --json` 时，
> 脚本按其设计重写了生成物 `docs/reports/browser-provision-smoke.md`（该文件不是业务代码，
> 且已被 .gitignore 覆盖）；本报告正文的最终结论以 `--no-report` 的 real-task 运行为准。
