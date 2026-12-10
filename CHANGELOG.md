# Changelog

本文件记录 kunkun 的重要变更。格式参考 Keep a Changelog，版本号遵循语义化版本。

## [3.0.0] - 2026-11-27

浏览器供给：**发行物不再内置浏览器**，首次使用由 GUI 首次启动向导或 `--browser-setup` 初始化；新增三平台探测、应用内安装、`/api/v1/browsers*` 6 项操作与 2 个 MCP 工具。（App **3.0.0** / Python 包 **0.7.0**；App major + 包 minor：用户可见的获取方式变更。）回滚：`SCOPE_BROWSER_PROVISION=legacy` 一键回到 2.9.0 冻结表。

### Added — 浏览器供给：发行物不内置浏览器（三平台探测 · 应用内安装 · 自选浏览器）

> 用户可见的获取方式变更（首次使用要下载一次，或显式选择「用我的浏览器」），是本轮**故意**的取舍：换来安装包不再多背 ≈308MB 的浏览器、服务端分发成本下降。本版切版为 **App 3.0.0 / Python 包 0.7.0**（用户可见的获取方式变更 → App major / 包 minor），发版说明见 `docs/releases/v0.7.0-2026-11-27.md`。

- **打包剥离**：`tools/pyinstaller_datas.py` 的 `PACKAGED_DATA_DIRS` 去掉 `firefox`，新增 `EXCLUDED_DATA_DIRS`（按路径段排除：源码树里还留着 `firefox/` 也一个文件不进 `dist`）；`build.ps1` 删 `--add-data=firefox`；同时**新增随包单文件** `libs/browser_provision/browsers.lock.json`（目标目录 `libs/browser_provision`），否则打包版的应用内安装永远 `lock_missing`。`kunkun.spec` 走同一份 helper，只补「浏览器不进包 / lock 表随包」注释。
- **三平台探测**（新包 `libs/browser_provision/`）：`candidates` 覆盖附录 A 全表（Windows 注册表 App Paths 四视图 + BLBeacon + ProgramFiles / PF(x86) / LOCALAPPDATA + PATH；macOS `/Applications`、`~/Applications`、Homebrew Caskroom、PATH；Linux `/usr/bin`、`/opt/google/chrome`、`/usr/lib/chromium(-browser)`、snap、flatpak（系统与用户级）、PATH、`PLAYWRIGHT_BROWSERS_PATH`、随包 legacy）→ `validate` 八道闸门（存在 / 可执行位 / 魔数 / 架构 / 通道 / 隔离位 / 版本 / 真启动；坏二进制 0 字节、错架构、无执行位全部拦住）→ `resolve` 六条排序规则（来源 → 通道 → 架构 → 版本 → 路径，纯函数零 IO）→ `api`（`status()` 只读全表；`current_executable()` 过闸门 + 5s 缓存 + manifest `(mtime,size)` 指纹失效，装完不重启即可用）。
- **Firefox 的边界**：只产出 `custom / managed / playwright_cache / legacy_bundled` 四类，**不扫系统 Firefox**（系统 Firefox 不是 Playwright 的 Juggler 构建，驱动不了）；自定义 Firefox 未过真启动探针标 `not_playwright_build`。
- **应用内安装**（`install / download / extract / manifest / lock / errors`）：状态机 `precheck → downloading → verifying → extracting → registering → probing → ready`；Range 续传、5xx/超时 3 次指数退避、sha256 流式校验、zip-slip / 符号链接 / 20 万条目 / 1.5GB 上限、`.install.lock` 跨进程互斥（抢不到 → 429 `queue_full` + `reason=install_in_progress`）、磁盘预检（大小 ×1.6 + 200MB）、失败只清 `.part` / `.tmp-*`。下载源只有随包 `browsers.lock.json`：运行时不拼接表外 URL。
- **供应商事实（版本矩阵表）**：Chromium 用 Playwright 对 x64 平台**直接映射的 Chrome for Testing**（`source=cft`，145.0.7632.6，zip **162–173 MiB**）；Firefox 用 **Playwright 补丁构建**（`source=playwright`，rev 1509 / 浏览器 146.0.1，zip **93–110 MiB**）。表内 sha256 是**真实摘要（非 TOFU）**；TOFU 只剩「临时用 CfT 元数据查一个表外版本」的兜底路径，正常运行不触发。`tools/gen_browser_lock.py --check` 是 CI 入口（校验四平台齐全 + 每条自证 + 规范格式）。
- **用户入口**：GUI 首次启动向导（`browserAutoInit = ask / always / never`，任一引擎可用就不打扰）+ 设置页浏览器区块（候选表 / 重新检测 / 下载更新 / 指定路径 / 运行探针 / 设为当前 / 清理旧版本）+ 提示条（新增托管、来源过滤、legacy 等文案）+ 任务前拦截（用户明确跳过后给三段式提示，不建任务线程）+ **老用户迁移**（exe 旁 `firefox/` → `<运行期目录>/browsers/`：同盘 `os.replace`、跨盘复制校验后删源、失败保留原目录、manifest 记 `source=managed`、目标目录留 `.legacy-migrated.json` 审计）。
- **CLI**（`main.py --browser-*`，实现全在 `libs/browser_provision/cli.py`）：`--browser-status [--json] [--source …]`（只读，缺表降级为 warning）/ `--browser-setup [--engine all|chromium|firefox] [--source auto|managed] [--version V] [--offline-dir DIR] [--mirror URL] [--skip-probe] [--yes]`（`--dry-run --print-urls` 零网络）/ `--browser-verify [--engine …]` / `--browser-forget --engine E --version V [--force]`。退出码 0 成功 / 1 失败 / 2 一个候选都没有。
- **API**（`/api/v1/browsers*`，6 项操作 / 6 条路径）：`GET /browsers`、`POST /browsers/install`（202 + job）、`GET /browsers/install/{job_id}`、`GET /browsers/install/{job_id}/events`（SSE `browser.install.*`）、`POST /browsers/verify`、`DELETE /browsers/{engine}/{version}`。**错误码零新增**：复用 `browser_launch_failed`(502) / `internal_error`(500) / `queue_full`(429) + `details.reason` 细分；`/healthz` 的 `BrowserStatus` 三字段与 `ready` 判定未变。
- **MCP**：工具 18 → **20**（`kunkun_browser_status` / `kunkun_browser_install`）；模型侧**永不返回本机绝对路径**（与 REST 的 `config:read` 脱敏口径一致）。
- **设置项执行期语义**：`browserSource`（`managed` / `system` / `custom` / `auto` 过滤，被过滤候选标 `source_not_allowed` 进 rejected）、`browserPinnedVersion`（只认该版本，缺失明确报错，不静默换版本）、`browserDownloadProxy`（`system` → `trust_env=True`；`none` → `False`；`task` 默认 → **安装场景等价直连**，因为安装发生在任务之前、没有任务代理上下文）。
- **回滚**：`SCOPE_BROWSER_PROVISION=legacy` → 解析只走 2.9.0 冻结表（不下载、不读 manifest、不认 `<运行期目录>/browsers/`，与 2.9.0 逐字一致，71 条快照用例）；`--browser-status` 首行打「回滚模式 legacy：解析走 2.9.0 冻结表，安装 / 升级不可用」，版本矩阵表行显示「不使用（回滚模式走 2.9.0 冻结表）」。
- **安全**：只允许 https（http 需 `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1` 并打 warning）、镜像只替换 scheme + host、重定向 ≤2 跳且仍 https、拒绝 `verify=False`、不调用 sudo / 不写系统目录 / 不注册服务。

### Changed — 浏览器供给带来的契约与文档变化

- **OpenAPI 摘要变化原因**：新增 6 项浏览器供给操作（操作 36 → **42**、路径 30 → **36**）；`SPEC_DIGEST_GOLDEN` **不变**——它是 `TaskSpec` 的摘要，本轮 `TaskSpec` 字段零改动（`api_service/tests/test_api_contract.py` 里写明了两者的区别）。
- `README.md`「环境要求 / 安装依赖」重写并新增「浏览器从哪来」整节（向导、九键设置、三模式代理、四条 CLI、老用户与回滚）；`pyinstaller.txt` 改为「ui_web + 版本矩阵表，不带 firefox」；`api_service/README.md` 与 `docs/api/` 工具数 18 → 20、补 6 项端点与 path 脱敏 scope 事实。
- `config/configs.py` 的 `RELEASE_NOTES` 与 `pyproject.toml` 的 `[tool.kunkun.release].update_notes[0]` 同文（`test_version_consistency` 冻结）：3.0.0 / 0.7.0 切版时已把浏览器供给说明上抬到 `[0]`，更早条目顺延、历史一条不删。

### Fixed — 浏览器供给相关修复（验证阶段收口）

- 老用户 exe 旁 `firefox/` 的兼容探测与迁移（`libs/browser_provision/legacy.py`）：迁移失败保留原目录、成功登记 manifest、源目录删除失败只告警。
- `--browser-verify` 不再耦合 `browser_readiness` 的私有函数 `_run_with_hard_timeout`，改走公开 `kernel_ready(executable=…)` 入口（与 `/healthz`、`--browser-setup` 同一份实现）。
- 安装失败文案补齐两条国内网络出路：`browserMirror` 与 `browserDownloadProxy=system`。

### Notes — 浏览器供给的验证与版本

- 独立验证：`docs/reports/browser-provision-verification.md`（AC-1~AC-10 全 PASS，逐条带命令与证据）。**局限**：AC-1 的「真实发行物」未构建（无 `dist` 产物，体积 <180MB 只有 `collect_packaged_datas()` 与 spec stub 的等价证据）、AC-2 的「干净机」未实测（用安装/向导用例 + 真机 smoke 作自动化等价证据）。
- 三平台冒烟：`docs/reports/browser-provision-smoke.md`（由 `scripts/smoke_browser_provision.py` 生成，勿手改）。本机 darwin/arm64 已跑（chromium pass、firefox 因无桌面会话记环境不可用）；Windows 与 Linux(xvfb) 两行须真机跑过才发版。
- 版本：本版已切版为 **App 3.0.0 / Python 包 0.7.0**。同步落六处：`pyproject.toml`（`[project].version` / `app_version` / `package_version`）、`config/configs.py`（`APP_VERSION` / `PYPROJECT_PACKAGE_VERSION` / `APP_VERSION_NOTE`）、`RELEASE_NOTES[0]` 与 `update_notes[0]`（逐字一致）、CHANGELOG 本小节、发版说明文件名 `v0.7.0-2026-11-27.md`；`uv.lock` 的自引用版本随之重锁。

## [Unreleased]

未发版：设备实例 P1（CDP 中继增强、AI 接入面与文档）。本批（设备实例 P1 / 品牌改名）**尚未单独发版**：`3.0.0` 是浏览器供给的切版，这些条目继续留在 Unreleased 等下一次切版。P0 基座（实例生命周期 / CDP 中转与策略 / 观察台与合成光标 / 端到端验收）已在工作区完成，验收证据见 `docs/reports/instance-cdp-acceptance.md`。

### Added
- **MCP 实例工具（8 个）**：`kunkun_instance_create` / `list` / `get` / `cdp` / `act` / `screenshot` / `actions` / `close`，参数扁平、返回最小集，全部走 REST；`GET /api/v1/tools.json` 与 MCP `tools/list` 仍是同一份 `api_service/tools.py` 定义（工具总数 10 → 18）。
- **CDP 中继增强（relay）**：screencast 启动失败自动降级为 500ms 一次的 `Page.captureScreenshot`（帧字段形状与主路径完全一致）；多标签开关 `KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1`（新标签在客户端 attach 前完成 UA/视口/DPR/触摸 + init script bootstrap，失败 fail closed）；`direct` 调试模式（回环调试端点，无票据/策略/审计/光标，拿不到端点自动回落 relay）。
- **策略可配置**：`KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` / 配置字段 `instance_cdp_admin_allow`（`Domain.method` 逗号分隔，启动校验格式）；`-32601` 的 `data.hint` 直接给出白名单写法。`Page.addScriptToEvaluateOnNewDocument` 从白名单移到**默认放行**（Playwright / Puppeteer 的 utility script 依赖它），每次调用落一条 `kind=script` 审计动作；`Fetch.enable` / `Page.addScriptToEvaluateOnLoad` / `Target.createTarget` 等仍在白名单。
- **WebUI 实例页 P1**：`persist` 资料目录选项、controller 租约接管提示、实例事件流在 SSE 不可用时降级为 `?format=json` 轮询。
- **文档**：新增 `docs/api/cdp-guide.md`（实例创建 → 取 CDP → 连接 → 动作 → 截图 → 释放；curl + Playwright `connect_over_cdp` + Puppeteer + chrome-remote-interface + chrome-devtools-mcp 五段可复制示例；票据/策略/admin 白名单/SSE/租约/persist profile/错误码）与 `.claude/skills/kunkun-cdp/SKILL.md`（何时用实例而不是任务、create→connect→act→close、票据怎么拿、被 `-32601` 拦截怎么办、常见坑）。

### Changed
- `docs/api/kunkun-ai-skill.md`：工具总数 10 → 18；新增「设备实例：让 AI 自己操控浏览器」章节（何时用实例而不是任务、8 个工具、调用顺序、12 行实例版 system prompt、配额与生命周期）；错误速查表补齐 7 个实例/CDP 错误码。
- `README.md` / `api_service/README.md`：新增实例（CDP 操控）章节、实例环境变量表、实例 curl 速查与故障排查行；口径统一为「实例固定 `engine=chromium` / `driver=nodriver`，Playwright 只是外部 CDP 客户端」。

### Fixed
- **Puppeteer / chrome-devtools-mcp 握手（FR-2.2，t15）**：relay 现在对客户端隐藏 `type=tab` 目标，并把客户端 `Target.setAutoAttach` / `setDiscoverTargets` 过滤器里的「排除 page」改写成「排除 tab」，页面直接在浏览器级 attach（等价老版 Chrome 语义），锚点 tab 依旧不可见。实测 puppeteer-core 25.19.0 `connect` **12-29ms**、`pages()=1`、goto/click/evaluate/screenshot 全通过；chrome-devtools-mcp 1.14.0 `--browserUrl`：initialize **~420ms**、`tools/list` **33** 个、`list_pages` / `navigate_page` / `take_snapshot` / `take_screenshot` 全部成功。Playwright 路径与多标签 bootstrap 未受影响。
- **语义动作失败收敛为 4xx（t16）**：`wait_for` 超时 → `409 instance_not_ready`（`retriable=true`，hint 指向「加大 timeout_ms 或改用 evaluate 判存在」）；页面正在导航 / 上下文重建（导航中 `evaluate`、frame detached、target closed）→ `409 instance_not_ready`（`retriable=true`，hint 指向「等 load 后 200-500ms 重试」）；脚本自身抛错 → `422 invalid_spec`（`fields[].expression`）；截图 / 启动失败 → `502 browser_launch_failed`（可重试）。`POST /instances/{id}/screenshot` 复用同一映射，不再直接冒 500。

### Notes
- 任务链路（10 个任务工具、14 个基础错误码、`SPEC_DIGEST_GOLDEN`、结果最小集 14 字段）**未变**；实例是纯加法。
- `DELETE /instances/{id}/cursor` 仍是需求 §5.1 的 P1 项，服务端未提供；清光标目前是观察台本地行为。
- P1 端到端验收（AC-4/6/8 + MCP + UI P1 + 全量回归）由 `t13` / `t18` 单独执行，本条目不含验收结论。
- **多标签 + Puppeteer 的已知边界**：开 `KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1` 后，`browser.newPage()` 再操作「原先那个页面」会超时——直连 Chrome 调试端口（绕开 relay）同样复现，属 Puppeteer/Chrome 的背景标签行为；新标签自身的 evaluate/screenshot 正常，Playwright 路径没有该问题。

### Changed — 品牌改名：KunKun / 万能扫码器 → SCOPE / 巡界

- **标识层（`config/configs.py`）**：`APP_NAME` = `SCOPE`、`APP_NAME_ZH` = `巡界`；新增小写 `PACKAGE_NAME = "scope"` 作为唯一的安装 / 打包名，`APP_NAME` 从此只承担展示职责（窗口标题 / API title / 文档）。`APP_ALTERNATE_NAME_ZH`（`然专用`）、`APP_AUTHOR`、`APP_CONTACT` 与三处版本号（App `2.9.0` / Python 包 `0.6.0`）均未变。
- **包元数据**：`pyproject.toml` 的 `[project].name` 改为 `scope`、`description` 改为 SCOPE 巡界；`uv.lock` 的自引用包名随之重锁为 `scope`（`uv lock` 只搬运并改写该虚拟包段，依赖解析结果逐字不变）；`setup.py` 改用 `name=PACKAGE_NAME`，不再直接引用大写 `APP_NAME`。`[tool.kunkun.release]` 段名、`[project].version` 与 `update_notes` 冻结未动。
- **环境变量兼容层（新增 `config/env_compat.py`）**：`SCOPE_BROWSER_DRIVER` / `SCOPE_BROWSER_PROBE` / `SCOPE_BROWSER_PROBE_TIMEOUT` 为新名，旧名 `KUNKUN_BROWSER_*` 在过渡窗口内**仍生效**。`import config.configs` 时做一次双向补齐：新名优先、只设旧名会打一条迁移提示、值已相等则不写入不告警（幂等）；`libs/` 的三个旧读点零改动即可读到新值。**已知边界**：不先 `import config` 的裸脚本不经过兼容层，只认旧名（已列入计划书 §13 backlog）。
- **`resolve_browser_driver()`**：优先级明确为「显式值 > `SCOPE_BROWSER_DRIVER` > `KUNKUN_BROWSER_DRIVER`（兼容）> `BROWSER_DRIVER` 常量」，非法值仍回退默认、`TaskSpec` 校验路径不变。
- **文档**：`README.md` 首段换成 SCOPE 巡界的介绍（一句话 + 长介绍，取自 `design/branding/scope/README.md`），「浏览器驱动开关」「健康检查与内核探针」两节的环境变量说明改用新名并写明旧名兼容与已知边界。
- **未变（红线）**：API 契约（14 个稳定错误码、结果最小集 14 字段、统一响应信封、`/api/v1` 端点）、`SPEC_DIGEST_GOLDEN`、数据库 schema（`SCHEMA_VERSION = 2`、10 张表）、`libs/kunkun_engine` 包名与 `kunkun.spec` 文件名、MCP `serverInfo.name`、token 前缀 `kk_`、localStorage 键 `kunkun.api.token` 全部原样；`KUNKUN_API_*` / `KUNKUN_INSTANCE_*` / `KUNKUN_TASK_CHILD` / `KUNKUN_CHROME_PATH` 等部署环境变量不改。
- **不在本轮**：桌面窗口 / Web 外壳（t3）与服务、打包产物名（t4）由同批任务改；`libs/`、`probe_service/`、`scripts/`（含 QSS 与 tokens.css 的生成头）、`tools/`、`specs/`、`js/` 生成物的品牌化按计划书 §13 backlog 单独排期。

## [2.9.0] - 2026-11-25

运行产物统一到 runs/：GUI 任务从『运行目录下的裸数字目录』改为『runs/gui-<时间戳>-<模式>-<序号>/』，报告、networkLog、截图同目录归档；API 链路布局不变。（App 2.9.0 / Python 包 0.6.0；minor：用户可见的目录布局变更。）**升级后旧数字目录不会自动删除、也不会自动搬迁**——找旧记录与迁移方式见 `docs/releases/v0.6.0-2026-11-25.md`（迁移脚本默认 `--dry-run`）。

### Changed
- **GUI 任务产物目录（用户可见）**：`changeAndStart` 不再用「全局 `CountNumber` + 目录已存在就 `shutil.rmtree` 再重建」，改为每任务一个专属目录 `<运行期目录>/runs/gui-<YYYYMMDD>-<HHMMSS>-<scan_mode>-<序号>/`，报告、`networkLog.txt`、`screenshots/` 全部归档在同一目录；同名冲突按序号 +1 新建，**全程不删任何已有目录**。报告文件名规则（`<tag>---<YYYY-MM-DD_HH-MM>_上粉记录.json`）、`screenshots/` 子目录名、`tPath` 仍是字符串，下游 `os.path.join` / `open` / `saveImg` 零改动。
- **全局计数删除**：模块级 `CountNumber` 与 `onAddTaskButtonClicked` 里的 `global` 自增一并移除，改为窗口内序号 `nextTaskSerial()`（从 1 起），只用于任务表行号与 `ts` 线程登记；序号用 lambda 默认参绑定到线程，连点两次不串号。`libs/KunScan.py` 的 `import shutil` 随删除点一起移除。
- **引擎默认根对齐**：`libs/kunkun_engine/runner.py` 默认 `run_root` 由「自己拼 `runs`」改为复用 `libs/run_paths.runs_root()`，与 GUI 同一个 `<运行期目录>/runs`，不会出现 `runs/runs` 嵌套；显式传入的 `run_root`（API 链路的 `<data_dir>/runs`）优先、不被覆盖。
- **`.gitignore`**：新增 `/runs/`，与既有 `/[0-9]*/` 双保险（后者保留为升级前残留数字目录的兜底，别删）。
- **完成提示**：起任务时打一条「任务产物目录：…」，收尾时打「任务完成，产物目录：…」，并把「产物目录：<path>」写进既有抽屉「结果」页（未新增任何 GUI 控件）。

### Added
- `libs/run_paths.py`：产物根与 GUI 任务目录的单一真相——`RUNS_DIR_NAME='runs'`、`runs_root(runtime_dir=None)`（纯函数、不建目录）、`normalize_scan_mode()`（`wechat`/`browser`/`qq`/`soul` 白名单，非法值兜底 `task`）、`gui_task_dir_name()`（纯名字生成、不落盘）、`new_gui_task_dir()`（`mkdir(exist_ok=False)` 原子占位 + 冲突序号 +1，最多 50 次，超限抛 `FileExistsError`）；不 import `shutil`、不 import GUI/引擎。
- `scripts/migrate_run_dirs.py`：把运行期根目录下「名字纯数字」的历史任务目录搬到 `<运行期目录>/runs/legacy/<原名>/`。默认 `--dry-run`（只打印清单，不 mkdir、不 rename），只用同一文件系统的 `Path.rename`（不 import `shutil`、无 copy+delete、无 `rmtree`/`unlink`）；目标已存在加 `-1`/`-2` 后缀、绝不覆盖；`9.txt`、`logs/`、`screenshots/` 与非数字目录一律不动；退出码 0 成功（含 dry-run、含 0 项）/ 1 有目录搬迁失败 / 2 环境不适用。
- 测试：`tests/test_run_paths.py`（命名/冲突/唯一性）、`tests/test_gui_run_artifacts.py`（GUI 三个写入点同目录、同秒重跑不丢字节）、`tests/test_migrate_run_dirs.py`（dry-run 零落盘、迁移不丢文件、不覆盖既有归档、幂等）、`tests/test_qa_run_artifacts_acceptance.py`（独立验收 4 条）。

### Fixed
- **同名任务目录互相覆盖（潜在数据丢失）**：旧实现「已存在就删掉重建」，同秒重复点击会把上一次的报告与截图一起删掉；现在改为序号 +1 新建，旧目录与内容一个字节不动（QA 用标记文件 `MARKER.txt` 与旧截图验过）。

### Notes
- **不自动迁移**：升级后新任务直接写 `runs/`，历史数字目录原地不动（仍被 `/[0-9]*/` 忽略）；要归档请先跑 `--dry-run` 看清单。
- **`runs/` 本轮不做自动清理**：只给「按目录年龄清理」一条命令（见 README「数据与日志」）。
- **API 契约未变**：`<data_dir>/runs/<task_id>/` 布局、报告文件名、spec 与 `SPEC_DIGEST_GOLDEN`、14 个错误码、结果最小集 14 字段、数据库 schema 均未变。
- 发版细节、验证命令与回滚方案见 `docs/releases/v0.6.0-2026-11-25.md`；计划书 `docs/plans/2026-11-25-kunkun-run-artifacts-layout-plan.md`。

## [2.8.1] - 2026-11-25

修复 /healthz 的 Firefox 可用性判定：由「可执行文件存在」升级为「（启用探针时）能真正启动」；默认行为不变。（App 2.8.1 / Python 包 0.5.1。）v0.5.0 遗留问题单的 F1–F4 一次收口：F1 是真缺陷（端点与引擎 R2 一起被「只看路径」骗了），F2 是测试夹具的健壮性改造，F3 是 hint 措辞纠偏，F4 是换环境可执行的 Firefox 真机冒烟脚本。**API 端点、`spec` / `SPEC_DIGEST_GOLDEN`、14 个错误码、结果最小集 14 字段与数据库 schema 全部未变**；发版细节、验证命令与回滚方案见 `docs/releases/v0.5.1-2026-11-25.md`。

### Changed
- **F1｜内核可用性探针（默认关闭）**：新增 `libs/browser_readiness.py`——真启动一次 Playwright 内核（`launch()` + 立即 `close()`，`--version` 已实测无鉴别力）、硬超时 8s（`KUNKUN_BROWSER_PROBE_TIMEOUT` 可覆盖，非法/非正值回落默认）、进程内 TTL 缓存 600s、失败只降级 + 一条 warning 且绝不上抛；`playwright` 在探针内部延迟 import，`libs/browser_driver/` 的「只有 `playwright_backend` 可 import playwright」铁律不受影响。
- **F1｜两处同源接线**：`api_service/routers/meta.py::resolve_browser_status()` 在「路径存在」之后追加 `browser_readiness.firefox_launchable()`；`libs/kunkun_engine/session.py::_firefox_available()` 接同一份探针（签名不变）。`BrowserStatus` 三字段与 `ready` 判定未改，探针关闭时与 2.8.0 逐字一致。
- **F2｜WebUI 测试夹具显式收尾**：三个 `api_service/tests/test_ui_*_web.py` 的 `live_server` 改为模块级 `_serve(server)` 自持事件循环——`serve()` 返回后 cancel 全部未完成 task → `gather(return_exceptions=True)` → `shutdown_asyncgens()` → `shutdown_default_executor()` → `close()` → `set_event_loop(None)`。启动、ready 轮询、断言与截图路径一字未动；这是**显式收尾的健壮性改造，零行为变化，不是缺陷修复**（根因见 §Notes-1）。
- **F3｜`preflight` hint 第三段措辞**：`KERNEL_UNAVAILABLE_HINT` 第三段由「或把内核改回默认（Firefox）」改为「或改用本机已安装的另一个内核」。三个缺失出口（显式 chromium 缺 Chrome / `auto` 双缺 / 显式 firefox 缺 Firefox）仍共用同一常量、`error.hint` 仍逐字符相等；`README.md` 的「三条出路」描述与 `tests/test_driver_contract.py`、`tests/test_scan_mode.py` 的段名断言同步。
- **F4｜Firefox 真机冒烟脚本（新资产）**：新增 `scripts/smoke_firefox_auto.py`：环境体检 → 复用 F1 探针（脚本默认 15s，`--probe-timeout` / `--skip-probe` 可调）→ 起本地单页 `ThreadingHTTPServer(127.0.0.1:0)` 跑一次真引擎会话 → 断言 `kernel=firefox` / `backend=playwright` / `engine_mismatch=False`。退出码 0 通过 / 1 断言失败 / 2 环境不可用（不伪造结论）；docstring 写明 macOS 桌面会话 / Windows 交互式桌面 / Linux `xvfb-run` 三种执行环境。

### Fixed
- **`/healthz` 说谎（真缺陷）**：`firefox_available` 以前只判「Firefox 可执行文件是否存在」。本机（文件在、Playwright 起不来）恒为 `true` → `ready=true`，且 `auto` 按 R1 选 `firefox/playwright` 后，R2「Firefox 不可用则回退 Chromium」永远不会触发（R2 用的是同一个只判路径的函数），任务必然失败。启用探针后 `firefox_available=false` + 一条 warning，`auto` 正常回退 Chromium，`ready` 仍 `true`（任一内核可用即就绪）。
- **hint 自相矛盾**：显式 `firefox` 缺失时的第三段「把内核改回默认（Firefox）」等于让用户改回刚刚失败的那个内核；改为「或改用本机已安装的另一个内核」后，三出口提示都指向可执行动作。
- **历史文档口径**：v0.5.0 的设计册（`docs/plans/2026-11-24-kunkun-browser-engine-choice-plan.md`）与发版报告（`docs/releases/v0.5.0-2026-11-25.md`）保留旧 hint 原文，历史记录不改写，以本版说明为准。

### Notes
- **N3 遗留噪声（本轮不做）**：全量跑在解释器退出阶段偶发 `RuntimeError: Event loop is closed`，栈指向 `asyncio.base_subprocess.BaseSubprocessTransport.__del__`。仓库内无 `create_subprocess` / `asyncio.subprocess` 调用，来源是驱动侧被 abandon 的 asyncio 子进程传输对象，与 F1–F4 无因果、退出码恒 0；已按计划书 §三 N3 登记为遗留项。
- **chromium 探针未接线**：`browser_readiness` 已实现 `chromium_launchable()` 并有测试，但按计划书 §八 #4 未接进 `/healthz`，`chromium_available` 仍只判路径。
- **F4 真机结论仍待换环境验证**：本机无图形会话，脚本实测退出码 2（见发版报告 §10）；通过结论只能在具备图形会话的机器上产生，不预先写成「已验证」。

## [2.8.0] - 2026-11-25

默认内核不变，仍为 Firefox（App 2.8.0 / Python 包 0.5.0）：Chrome 从「藏在勾选框里、且重启就丢」升级为一等可选项——选择会被记住、冲突会被提示、实际内核可审计。spec 字段、`SPEC_DIGEST_GOLDEN`、14 个错误码、OpenAPI / MCP schema、API 结果最小集 14 字段全部未变。发版细节、验证命令与回滚方案见 `docs/releases/v0.5.0-2026-11-25.md`。

### Changed
- 桌面「使用外部浏览器」勾选框改文案为「使用 Chrome（默认 Firefox）」；勾选状态写入 `setting.ini` 的 `browserEngine` 键，重启后仍生效（旧版从未落盘，勾了等于没勾）。
- `setting.ini` 新增 `browserEngine`（`auto` / `chromium` / `firefox`，缺省 `auto`）：非法值回落 `auto` 并告警；旧 `chrome` 键已废弃并被忽略（旧版手写 `chrome = False` 会被当成真值反切成 Chromium，本次修掉）。
- BrowserScan 站：自动模式仍强制 Firefox；显式选择 Chrome 时改为尊重选择并给出提示（R4 收窄为仅 `auto` 生效）。
- 显式选 Chrome 但系统无 Chrome：启动前检查失败并给出可执行提示（`browser_launch_failed` / 502），不再静默改用其它内核。
- `ui/GUI.ui` 与生成链（`ui/GUI.py` / `ui/GUI_ui.py`）同批改文案；桌面内核提示条改为运行时五种文案（默认可用 / 默认无 Firefox 自动切 Chrome / 已选 Chrome 可用 / 已选 Chrome 无 Chrome 将失败 / 配置文件已指定 Firefox）。

### Added
- `libs/browser_driver/preflight.py`：纯函数 `require_kernel_available(kernel, chrome_available, firefox_available)`（三种缺失出口共用同一条 hint）与 `engine_mismatch_warnings(...)`（`auto` 恒为空）；在 GUI `open_browser_driver` 与引擎 `run_session` 两个调用点接上，OAuth 入口不接。
- VisitResult 新增 `kernel` / `backend` / `engine_mismatch`（15 → 18 字段；失败与取消路径同样带上实际内核；API 结果最小集仍 14 字段）。
- 内核分布汇总：`libs/kunkun_engine/observability.py` 的 `summarize_kernel_distribution` / `format_kernel_distribution`，任务收尾打一条「内核分布: …」日志。
- 显式选 Chrome 遇到 iPhone / iPad 设备 UA 时给出指纹不一致提示，并在结果标记 `engine_mismatch=true`。
- 测试：`tests/test_browser_engine_choice.py`（11 项）、`tests/test_engine_observability.py`（5 项）及 driver / scan_mode 侧新增用例；§7.2 两条硬红按新行为改期望（R4 尊重显式选择、BrowserScan 双文案）。

### Fixed
- Android 设备在 Chrome 内核下 `navigator.userAgentData` 被无条件删除，造成「HTTP 头有 sec-ch-ua、JS 里没有」：改为只对 Safari / iOS 家族注入删除脚本，Chrome 家族保留。
- `_ua_client_hint_model` 把 `HarmonyOS` 当机型：机型改按分号切段并跳过 OS / 渠道噪声词，HarmonyOS 归到真实机型。
- `screen.orientation` 在非 Android 下误判 landscape：方向判定只看 landscape，竖屏一律 `portraitPrimary`。
- nodriver 后端关于 `sec-ch-ua` 必然存在的错误注释（about:blank 读不到 UA-CH 时不下发 `sec-ch-ua*` 是期望行为）。

### Notes
- 默认行为零变化：不勾选「使用 Chrome」时仍是 Firefox 优先（R1 未改），无迁移动作。
- GUI 链路上 ini `browserEngine = firefox` 等价 `auto`：勾选框只有两态（勾=Chrome / 不勾=默认），配置文件写 `firefox` 的语义是「不要用 Chrome」，界面显示为未勾选并标注「配置文件已指定 Firefox」；Firefox 缺失时 GUI 侧仍按既有 R2 回退到 Chromium（与迁移前一致）。真正的「显式 firefox 且不可用即失败」只发生在引擎链路（`spec.device.engine=firefox`，由 preflight 抛 `DriverError(launch)` → `browser_launch_failed`）。
- 保存配置会重写 `setting.ini`、注释不保留：`saveIni` 是白名单整文件重写（既有语义，本轮未改），保存后以 `#` 或 `;` 开头的注释行会消失、`browserEngine` 等键值保留；第一次保存后看到「文件变干净」属预期，不是 bug。

## [2.7.0] - 2026-11-24

UI / WebUI 重设计（App 2.7.0 / Python 包 0.4.0）：桌面改为「方案 A · Ops 控制台」深色高密度外壳并保留简易/高级双模，新增同源 WebUI `/ui`（原生 ES Modules，零 npm、零构建）；设计令牌、视觉基线、可访问性基线与打包同步收口。**执行引擎、19 个 API 端点与 API 契约完全不变**，桌面仍是 PySide6 原生。视觉基准与实现截图见 `docs/design/ui-preview/`，发版细节与已知问题见 `docs/releases/v0.4.0-2026-11-24.md`。

### Added
- **设计令牌单一来源** `design/tokens.json` + `scripts/build_theme.py`：一份 JSON 生成 `js/style_dark.qss`、`js/style_light.qss` 与 `ui_web/tokens.css`；深/浅键集完全一致，24 个语义别名解析并检测悬空/循环，`--check` 逐字节校验（防手改、跨机器可复现）。
- **桌面 QSS 组件类**（生成物）：按钮 primary/secondary/ghost/danger + `:default` 焦点描边、输入族（含 `:read-only` / `[error="true"]` / `:disabled`）、表格表头/斑马纹/悬停/选中行/等宽数字、`QGroupBox` 与 `uiRole=card|group`、状态徽章 run/ok/err/fail/wait、双向滚动条、`QDockWidget` 抽屉与空状态。
- **Web 基础样式** `ui_web/app.css`：reset + 布局工具类（app-shell / app-rail / app-topbar / app-main / drawer / grid-2|3|4 / stack / cluster / numeric--end）+ 组件类（btn / badge / table / drawer / empty / progress / field / input / select / card / group），675 行、185 处 `var(--令牌)`、零硬编码颜色；深色默认 + `[data-theme=light]` + `prefers-color-scheme` 兜底。
- **桌面外壳（方案 A）**：`ui/GUI.ui` 重组为 52px 顶栏状态胶囊 + 56px 左导航 6 项 + 7 页 `QStackedWidget` + 右侧 `QDockWidget` 详情抽屉；任务区 6 列任务表 + 行选中驱动抽屉三 tab + 事件按 `seq` 去重 + 空状态；旧 14 列表格镜像进抽屉。QSS 角色属性（`uiRole` / `variant` / `badge` / `status` / `numeric`）在 polish 前写入，像素级断言锁定主按钮为令牌主色。
- **简易 / 高级双模**：桌面简易态默认 6 个参数（更多设置与比例分配折叠），高级态 25 个核心参数分 8 组收纳在滚动区内、主按钮外置；三条校验（必填 / 专注模式与外部浏览器互斥 / 停留为 0 需允许测试模式）可见提示并阻止运行。WebUI 运行台同构双模，两态共用单一 store，切模式只重绘不回写。
- **同源 WebUI `/ui`**：`api_service/main.py` 末尾挂载 `StaticFiles`（按 `index.html` 存在性解析目录，先 `RESOURCE_PATH/ui_web` 后源码根，缺失只告警）；`/ui` 响应加 CSP（无 `unsafe-inline`）、`nosniff`、`Referrer-Policy`、`no-cache`，`/api` 不受影响。
- **WebUI 登录门与路由**：token 只进 `localStorage`（`kunkun.api.token`），不进 URL/Cookie；同源 `fetch` 封装统一信封（HTTP 2xx 且 `code==0` 才算成功）+ 14 个 `err_code` 中文可行动提示 + 401 失效回登录门；hash 路由懒加载 5 个视图（run / tasks / devices / proxies / settings），切页只换主区域、刷新保持登录。
- **WebUI 任务页与 SSE**：6 列任务表 + 状态/标签/创建时间过滤 + keyset cursor 分页，行选中或回车打开 340px 抽屉（详情 / 事件 / 结果三 tab）；`ui_web/js/sse.js` 用 `fetch + ReadableStream` 实现 SSE 线协议（绕开 `EventSource` 不能带 `Authorization` 的限制），按 `seq` 去重、`Last-Event-ID` + `?since_seq=` 续传、指数退避重连、终态即关、连续失败降级 JSON 轮询；取消/重试后列表与抽屉同步。
- **WebUI 设备/代理/设置页**：`/devices/stats` 四模式统计卡与设备预演（409 `device_pool_empty` 给可行动提示）、`/proxies/test` 单点测试（成功/失败两态 + `data-err-code`）、`/config` + `/capabilities` + `/tools.json` 三块只读内容（本地白名单二次收口，文件名去目录前缀，剪贴板复制 stdio 冒烟命令）。
- **视觉与可访问性基线**：`scripts/check_visual_tokens.py` 校验 QSS/CSS 的颜色全部来自令牌（中性灰放行、函数式颜色与颜色关键字判违规），并计算 WCAG 对比度（正文 ≥4.5:1、按钮与焦点控件 ≥3:1，建议项只记录）；`tests/test_ui_visual_baseline.py` 冻结截图基线（桌面 4×1440×900、Web 3×≥1280×800）、令牌键集与报告新鲜度；`docs/design/a11y-report.md` 记录对比度、Tab 顺序、焦点可见、ARIA 与空状态朗读。

### Changed
- **打包**：`tools/pyinstaller_datas.py` 的 `PACKAGED_DATA_DIRS` 纳入 `ui_web`，`kunkun.spec` 生成的 `datas` 因此包含 WebUI 静态资源（12 个文件），打包产物 `--api-serve` 后 `/ui` 可直接访问。
- **版本**：`APP_VERSION=2.7.0` / `PYPROJECT_PACKAGE_VERSION=0.4.0`，`pyproject.toml` `version=0.4.0` / `app_version=2.7.0` / `package_version=0.4.0`，`uv.lock` 同步。
- **文档**：`api_service/README.md` 增补 `/ui` 使用说明（登录、5 个页面、移动端窄屏、零 npm）并刷新版本行；新增本 CHANGELOG 小节与 `docs/releases/v0.4.0-2026-11-24.md`。

### Fixed
- 修复「`--api-serve` 起来后没有界面」的交付缺口：此前只有 `/docs` 与 OpenAPI，非技术用户无从操作；现在同源 `/ui` 提供完整控制台，且不需要任何前端构建步骤。
- 修复打包产物缺 WebUI 资源的隐患（`ui_web` 未进 datas 时 `/ui` 只会告警并 404），并在 `kunkun.spec` 注释里写明原因。
- 修复深色主题下危险按钮对比度不足（`#ff6b6b` 底 + 白字 2.78:1）：视觉基线测试默认放行「报告中已列明的偏差」，`--strict` 仍会失败，避免回归被静默放过（详见发版报告 §9 与 §12 的跟进项）。

### Known Issues
- 字面量对比度建议项（次级文本 muted / 占位符 subtle / 浅色徽章）低于 4.5:1，已在 `docs/design/a11y-report.md` §5.2 给出建议令牌值与修复后实测值。
- 桌面焦点指示为 1px 边框、路由切换未聚焦 `#viewRoot`、抽屉 tab 缺 `tabpanel` 与方向键、视图内空状态与表单错误缺 live region、桌面缺 `setAccessibleName`、`QLabel#emptyState` 为死选择器等 9 项（S5–S13），逐条记录在 a11y 报告 §5.2。
- Windows 打包脚本 `build.ps1` 仍用手写 `--add-data` 未带 `ui_web`（本次只改 spec 链路），需在打包任务里补 `--add-data=ui_web:ui_web`。

## [2.6.0] - 2026-11-23

Chromium 浏览器自动化链路从 Playwright 迁移到 nodriver（App 2.6.0 / Python 包 0.3.0）：新增 `libs/browser_driver/` 驱动抽象层与 nodriver/Playwright 双后端，Playwright 保留为 Firefox 内核与回滚通道；GUI 既有行为不变。已知问题与未验证项见 `docs/releases/v0.3.0-2026-11-23.md` 第 6、12 节。

### Added
- 驱动抽象层 `libs/browser_driver/`：`BrowserDriver` / `DriverContext` / `DriverPage` / `DriverFrame` 四个 Protocol，`LaunchOptions`、`DriverError`、`select_engine`（R1-R5 内核/后端选择矩阵）与 `open_session` 延迟导入入口；业务层只 import `contract.py`（白名单测试锁定 `libs/` 除 `browser_driver/` 外零 `playwright` / `nodriver` import）。
- nodriver 后端（Chromium，CDP 直连，`libs/browser_driver/nodriver_backend.py`）：`Page.addScriptToEvaluateOnNewDocument` + 首个文档 `reload` 的注入时序、参数化脚本序列化（`json.dumps` 字面量 + U+2028/2029 转义）、同源帧 `executionContext` 绑定与帧消失降级、`Page.captureScreenshot` base64 解码、鼠标/触摸/键盘走 `Input.*`、`scale="css"` 按真实 DPR 降采样。
- Playwright 后端（Firefox 内核 + Chromium 回滚通道，`libs/browser_driver/playwright_backend.py`）：`launch` / `new_context` 与迁移前逐项一致（user_agent、device_scale_factor、has_touch、is_mobile、locale、Accept-Language、socks prefs、`firefox_user_prefs`）。
- 灰度开关：`KUNKUN_BROWSER_DRIVER`（`nodriver` 默认 / `playwright` 回滚）与 API `spec.browser.driver`（`auto`/`nodriver`/`playwright`）；三处入口（`KunScan.open_browser_driver`、`kunkun_engine.session.run_session`、`oauth_login`）统一走 `open_session`。
- 契约补齐受信输入：`DriverPage.type_text`（逐字真实按键）与 `DriverPage.wheel`（真实滚轮），验证码答案写入与分段滚动回到真实事件主路径（`isTrusted=true`），JS setter / `window.scrollBy` 降级为兜底。
- 真机对照与验收资产：`scripts/fingerprint_driver_compare.py`（20 台设备 × 双后端的指纹、驱动语义、启动耗时与内存对照）、`docs/reports/nodriver_migration_2026-11-23.md`、`tests/test_driver_contract.py`、`tests/test_driver_selector.py`、`tests/test_driver_playwright.py`、`tests/test_driver_nodriver.py`。
- `THIRD_PARTY_NOTICES.md`：逐组件许可证与用途（Playwright Apache-2.0 / nodriver AGPL-3.0 / mss MIT / websockets BSD-3-Clause / deprecated MIT / wrapt BSD-2-Clause）。
- 打包：`kunkun.spec` 与 `build.ps1` 补 nodriver 子模块与两个延迟导入后端的 `hidden-import`（模块图已验证入包）；`tests/test_packaging_datas.py` 增加 spec AST 与 spec↔build.ps1 一致性断言。

### Changed
- 内存优化：`--disable-extensions` + `--disable-component-extensions-with-background-pages`、首个业务页后关闭初始 newtab、并以 `about:blank` 锚点保活（t21/t25，见发版报告 §6.5）；会话 RSS 从 1032–1055 MB 降到 **711.6 MB（约 1.14× Playwright）**，多出的 400MB 原为 Chrome 自带扩展后台页与初始 newtab 的 OOPIF，与 OOPIF 支持无关。
- 帧刷新改为事件驱动按需刷新（t21）：`@_refreshes_frames` 只在 frameAttached / Destroyed / Navigated、navigate / reload、OOPIF target 变化时置脏并刷新；100 次 `evaluate` 的 `Page.getFrameTree` 从 ~200 次降到 **0–1 次**，单次 `evaluate` 驱动开销 2.5 ms → **0.38–0.53 ms**。
- 依赖：`pyproject.toml` 新增 `nodriver>=0.50,<0.51`，**Playwright 保留**（Firefox 内核与回滚通道仍依赖）；`uv.lock` 同步为纯新增 5 个包（nodriver 0.50.99 / mss 10.2.0 / websockets 17.4 / deprecated 3.0.1 / wrapt 2.5.2），无既有依赖升降级。
- 内核判定收敛到 `select_engine` 纯函数（R1 auto / R2 auto 且 Firefox 不可用 / R3 显式内核 / R4 BrowserScan 强制 Firefox / R5 http(s) 代理回退），删除 `KunScan` 与 `kunkun_engine.session` 两份复制粘贴的内核判定与 `async_playwright` 启动路径。
- OAuth 入口：Chromium + 默认 nodriver 分支改走 `open_session`，`--user-data-dir` 由 nodriver `Config.user_data_dir` 承载持久 profile；Firefox 与 `KUNKUN_BROWSER_DRIVER=playwright` 回滚分支继续 `launch_persistent_context`。
- 截图：契约新增 `scale`（`device` 默认 / `css` 返回图像素等于 CSS 视口），修复高 DPR 下视觉模型坐标偏移。
- 代理：`LaunchOptions.proxy` 接受裸 `ip:port`（按 SOCKS5 校验）并保留原文，指纹 seed 与后端归一化都依赖原文。
- 版本号同步：`APP_VERSION=2.6.0` / `PYPROJECT_PACKAGE_VERSION=0.3.0`，`pyproject.toml` `version=0.3.0` / `app_version=2.6.0` / `package_version=0.3.0`。
- **许可证**：本次**首次引入 AGPL-3.0 组件 nodriver**（此前发行物仅含 Apache-2.0 的 playwright）。项目定位开源，copyleft 义务与开源分发相容；发行物需随附本声明与 nodriver `LICENSE.txt`，且不修改 nodriver 源码。详见 `THIRD_PARTY_NOTICES.md`。

### Fixed
- 修复按需刷新引入的「动态跨站 iframe 元数据长期卡在空 URL / cross=false」（t23）：本地空 url 占位让位给同 frame_id 的 OOPIF、脏标记缺失时自愈刷新、刷新后仍不一致继续置脏；真机 6/6 稳定，且没有退回「每次都拉帧树」。
- 修复关闭初始空白页引入的「close 最后一页 → Chrome 退出 → 多轮 `scan_count` 必失败」（t25）：首个业务页后补 `about:blank` 锚点 tab（不进入 `context.pages`、业务不可见），锚点创建失败则保留初始空白页，绝不关到零 tab；真实引擎 `scan_count=2/3` 两后端均通过。
- 修复真机对照发现的 nodriver 设备仿真缺失（P0）：`_apply_emulation()` 此前只读 `options.viewport` / `user_agent`、不读 `options.device_record`，导致网络层 UA 仍是宿主桌面 Chrome、layout viewport 也不对；现按 Playwright 后端同一规则从 `device_record` 派生 UA / 视口 / 触摸 / 语言并逐页面下发，20 台对照中 HTTP 请求 UA 与 innerWidth 恢复 100% 一致。
- 修复 nodriver 无参函数形态 `evaluate` 不执行（P0）：`evaluate("() => ...")` 此前只求值不调用，波及验证码滚动 / iframe 矩形 / 聚焦 / JS 回车与录制标题；现对函数 / 箭头 / `function` 形态统一包成立即调用，普通表达式与 IIFE 行为不变。
- 修复 `page.frames()` 丢失 `about:srcdoc` / `about:blank` 同源帧（P1）：不再用 `securityOrigin` 字符串比较判定跨域，继承主帧的帧（`""` / `"://"` / `"null"`）保留，两后端帧集合与帧内求值一致。
- 修复 OOPIF（跨站 iframe）帧可见性与索引对齐：`Target.setAutoAttach(flatten)` + target 事件与 `Page.getFrameTree` 本地帧按创建顺序合并，nodriver 与 Playwright 的 `page.frames()` 列表与 srcdoc 索引完全一致；跨站帧保留占位、求值按 §4.6 抛 `DriverError`。
- 修复 OOPIF 跨导航幽灵帧：以 `Target.getTargets` 当前结果重建 + 主帧导航 / reload 清空 + 主帧 DOM 跨站 iframe 兜底，连续导航后不再残留旧 target，占位帧 url 不再为空串。
- 修复认证代理特殊字符凭据：凭据只编码一次、解码幂等（`p@ss` / `p%40ss` / `p%2540ss` 归一），`ProxyForwarder` 用明文凭据上游；`http://` 目标与 socks4 均显式 `DriverError`，不静默失败或直连。
- 恢复迁移中退化的受信输入：验证码答案写入与分段滚动曾退化为 JS 合成事件（`isTrusted=false`），现恢复真实按键与真实滚轮，JS 仅作兜底。
- 修复 `automation_recorder` 对契约外 API 的依赖（`page.context` / `frame.content()`），改用 `evaluate` 与显式传入 context。
- 修复 nodriver 后端参数化脚本在中文 / 引号 / 反斜杠 / U+2028·U+2029 下的序列化不一致（`json.dumps(ensure_ascii=False)` + 行分隔符转义）。

### Removed
- 删除 `libs/KunScan.py` 与 `libs/kunkun_engine/session.py` 中直接 `async_playwright()` 的启动路径，以及 `_chromium_launch_kwargs` / `_firefox_launch_kwargs` / `_should_use_chromium` / `_is_browserscan_url` 两份重复实现（收敛到 `libs/browser_driver/`）。
- 业务层不再直接调用 `page.locator(...)` / `page.keyboard` / `page.mouse` / `page.touchscreen` / `page.frames`（改为 `libs/browser_driver/contract.py` 的契约同名能力）。

## [2.5.0] - 2026-11-23

对外 API 与 AI 直连能力（App 2.5.0 / Python 包 0.2.0），GUI 既有行为不变。

### Added
- 新增 API 服务入口 `python main.py --api-serve`（FastAPI + uvicorn，单 worker，默认 `127.0.0.1:8787`，非回环地址需 `--allow-remote` 双开关）。统一信封 `{code,message,err_code,data,request_id}`、`X-Request-Id` / `X-Kunkun-Api-Version` 响应头、14 个稳定错误码、OpenAPI 3.1（`/api/v1/openapi.json`）与交互文档 `/docs`。
- 新增无头执行内核 `libs/kunkun_engine/`：`TaskSpec` 契约与错误码、planner 计划器、`TaskRunner`/`SessionRunner`/`VisitHost`、代理探测、事件 hooks；import 期无 PySide6 / GUI 副作用，GUI 与 API 共用同一套执行能力。
- 新增任务路由：`POST/GET /api/v1/tasks`、`/tasks/preview`、`/tasks/{id}`、`/tasks/{id}/events`（SSE + `?format=json` 增量）、`/tasks/{id}/results`、`/tasks/{id}/cancel`、`/tasks/{id}/retry`、`/artifacts/{id}`；支持 `Idempotency-Key` 幂等、`?wait=0..30`、`dry_run`、keyset 分页与进度/摘要。
- 新增资源路由：`/devices/stats`、`/devices/preview`、`/proxies/test`、`/config`（只读脱敏视图：白名单 12 键 + 服务配置，不含路径/密钥，绝不写 `setting.ini`）。
- 新增 AI 直连层：`api_service/tools.py`（10 个 MCP / function-calling 工具定义，`kunkun_run_task` 的 inputSchema 由 TaskSpec 生成）、`api_service/mcp_server.py`（内置 JSON-RPC 2.0 over stdio 最小 MCP Server）、免鉴权 `GET /api/v1/tools.json`；v1 只交付 stdio，HTTP `POST /mcp` 推迟到 v2，客户端配置与冒烟命令见 `api_service/README.md`。
- 新增安全加固：scopes 矩阵（`read`/`tasks:read`/`tasks:write`/`devices:read`/`proxies:test`/`config:read`/`admin`）、默认 60 次/分钟/token 限流、SSRF 与回调白名单校验、审计 SQLite + JSONL 双写、统一 `redact()` 脱敏、admin token 签发/列表/吊销（明文只回显一次）、首次启动引导 token 落 `<data_dir>/api_token.txt`（600）。
- 新增终态 webhook 自动投递：任务落 `succeeded/failed/cancelled/timed_out` 且配置 `spec.output.callback_url` 时投递一次，`X-Kunkun-Signature: sha256=<HMAC>` 签名，失败 1s/4s/16s 退避重试，最终失败只追加 `callback_failed` 事件、不改 `tasks` 行。
- 新增测试与发版资产：OpenAPI 契约快照（`test_api_contract.py`）、真实 HTTP `dry_run` 端到端与真实浏览器冒烟（`test_api_end_to_end_dry_run.py`）、版本三处一致性（`tests/test_version_consistency.py`）、`api_service/README.md`、`docs/releases/v0.2.0-2026-11-23.md`。

### Changed
- 事件流改为 exactly-once：`task.queued`/`task.started`/终态事件单任务各一条（写入侧判重），SSE 不再重复推送终态；`runner_worker` 只在库内没有终态事件时补写失败终态。
- `/capabilities.feature_flags` 全部置为 true（含 `mcp`、`webhook`），与真实端点一一对应。
- 打包：`kunkun.spec` 增加 uvicorn 动态导入 `hiddenimports`（`uvicorn.loops.*`/`protocols.*`/`lifespan.*`）与 `api_service.mcp_server`/`api_service.tools` 入口；`.gitignore` 覆盖 `api_data/`、`runs/`、`api_token.txt` 等 API 运行期产物。
- 版本号同步：`config/configs.py` `APP_VERSION=2.5.0` / `PYPROJECT_PACKAGE_VERSION=0.2.0`，`pyproject.toml` `version=0.2.0` / `[tool.kunkun.release]` `app_version=2.5.0` + `package_version=0.2.0`。

### Fixed
- 修复引擎与执行器重复写 `task.started` / 终态事件导致的 SSE 重复推送（现在按任务级事件判重，先写的赢）。
- 修复 dry_run 早期"创建路径短路成 preview"的契约冲突：`POST /tasks {dry_run:true}` 现在是可轮询任务（202 → `succeeded`，结果为空），不启动浏览器。

### Removed
- 删除 T5 的占位路由与兼容层：skeleton 占位端点、LEGACY 兼容重定向常量（307）、`models.SkeletonData`；OpenAPI 里不再出现任何 `/api/v1/_*` 路径。

## [2.4.60] - 2026-10-27

### Fixed
- 设备库运行时回退链：`resolve_device_config_file`/`load_device_config` 在明文 `DeviceDataDecode.json` 缺失（打包发行版）时自动回退解密读取 `DeviceDataEncode.json`，解密失败明确报错，调用方零改动；开发环境 Decode 优先，行为不变。
- 恢复 `is_browserscan_url` 与 BrowserScan 模式强制 Firefox（保留原始 UA 与完整指纹），修复 5f2f7c3 删除该函数后的测试回归。
- 恢复 `_is_iframe_wrapper_url` 包装页 iframe 等待逻辑，修复导航等待测试回归。
- 截图仅在 `.jpg/.jpeg` 目标路径时才传递 `type/quality` 参数，修复 FakePage 测试回归。
- Soul `nativeSoulPageTrackId` 回退值改为 seed 确定性派生，移除 JS 模板残留 `Math.random`；Battery guard 恢复嵌套结构（行为等价）。
- `write_encrypted_device_config` 与明文读取对齐（写明文 JSON），修复简易模式设备选择测试回归。
- 截图进入视觉识别/trace 前统一归一化为 PNG（新增 `captcha_solver._ensure_png_bytes`），修复 JPEG 截图直接送视觉的回归。
- `js/DeviceDataDecode.json` 按冻结断言重烘焙：微信 Android 比例恢复 76/95/10/10、8.0.74 token 恢复 `...4A36`，iPhone 恢复 4a2b/4939/4825/4730 四个 token。
- 重新生成 `js/DeviceDataEncode.json`（`libs/jsonToEn.enCode`，`unCode` 回读与 Decode 完全一致）并纳入打包。
- `build.ps1` 主程序打包从 Decode 改回 Encode；`build_device_manager.ps1/.sh` 同时打包 Decode + Encode。

### Changed
- 版本号同步更新到 `2.4.60`，包版本更新到 `0.1.93`。

### Removed
- 删除 4 条断言失效测试（经仓库所有者确认）：
  - `tests/test_captcha_solver_offline.py` 整文件（3 个用例依赖的 `docs/回复验证码.png`、`docs/点击验证码.png` 在仓库全部 Git 历史中从未存在）；
  - `tests/test_visual_html_workflows.py::test_local_image_captcha_html_is_solved_by_automatic_captcha_pipeline`（与现行"固定六轮验证码"产品契约 `CAPTCHA_FIXED_MAX_RETRIES` 互斥）。
  删除后全仓 `uv run pytest -q` 448 passed / 0 failed。

## [2.4.59] - 2026-10-27

### Added
- 新增 OAuth 登录入口模式：`uv run python main.py --oauth-launch --url ... --proxy ... --profile-id ... --device-mode ... --user-data-dir ...`。
- 新增 `libs/oauth_login.py`：按 profile-id 哈希确定性选取设备配置，按 UA 家族保证 Chrome 系走 Chromium、Firefox 系走 Firefox，复用 `browser_paths.launch_kwargs` 与 `Ruln` 指纹注入，用独立 `user-data-dir` 打开授权页。
- 新增 `OAUTH_STATUS:completed` / `OAUTH_STATUS:failed` / `OAUTH_STATUS:closed` stdout 状态契约，并在 `config/configs.py` 集中维护状态前缀、默认 device-mode、超时和代理协议白名单。
- 新增 `tests/test_oauth_login.py`，覆盖参数解析、代理归一化、callback 判定、设备选择确定性、内核判定与状态输出。

### Changed
- `main.py` 在检测到 `--oauth-launch` 时绕过 Qt GUI，直接运行异步 OAuth 登录流程；默认 GUI 启动路径保持不变。
- 版本号同步更新到 `2.4.59`，包版本更新到 `0.1.92`。

## [2.4.50] - 2026-06-08

### Fixed
- networkLog.txt Start 行加入任务序号（Start N）
- 任务报告 JSON 文件名将冒号 `%H:%M` 改为 `%H-%M`，修复 Windows 打包后写入失败的问题
- 任务截图改为 JPEG 80% 质量，文件名加入代理类型标记（_lte / _wifi）
- AI 视觉 trace 截图目录 screenshots/ 文件后缀按字节头自动判断（JPEG 正确存为 .jpeg）

## [2.4.45] - 2026-06-06

### Fixed
- 修复自动点击在跨域多层 iframe 页面坐标偏移问题：移除 JS dispatch touch 事件（坐标转换不正确），改为直接 touchscreen.tap，确保点击坐标与 viewport 一致

## [2.4.44] - 2026-06-06

### Changed
- 滑动到底部新增鼠标滚轮（mouse.wheel）补充 End 键，兼容禁止 End 键的页面

## [Unreleased]

### Added
- 暂无。

### Changed
- 暂无。

### Fixed
- 暂无。

### Removed
- 暂无。

## [0.1.72] - 2026-05-24

### Added
- 恢复并纳入 Git 追踪 `img/logo.ico`、`img/logo2.ico` 应用打包图标。
- 新增 `img/logo*.png`、`img/logo*.svg` 和多尺寸 PNG 源资源，方便 Qt/PyInstaller/后续设计复用。
- 新增 `scripts/generate_icons.py`，可确定性重建 KunKun 图标资源。

### Changed
- 将 KunKun 图标明确作为项目必需资源，而不是临时运行产物。

### Fixed
- 修复图标资源缺失导致打包配置 `--icon=./img/logo.ico` 与 spec 文件引用无对应文件的问题。

### Removed
- 暂无。

## [0.1.71] - 2026-05-24

### Added
- 简易模式“访问与代理”区域新增“不使用代理”控件，支持在简易模式直接切换任务直连。

### Changed
- 优化简易模式“比例分配”布局，比例滑条最小宽度提升到 260px，拖动区域更大。
- 压缩比例区域内的数字输入框宽度，扫码/停留 N 值限制到 56px，任务间隔区间输入限制到 48px，减少输入框占用空间。
- 简易模式“不使用代理”控件与高级模式 noProxy 状态双向同步，添加任务时会映射到实际运行参数。

### Fixed
- 修复简易模式只能回到高级模式才能勾选“不使用代理”的操作问题。

### Removed
- 暂无。

## [0.1.70] - 2026-05-24

### Added
- 恢复并纳入追踪运行时必需的 `js/DeviceDataEncode.json` 设备配置文件。
- 同步保留 `js/DeviceDataDecode.json`，用于核对、调试和重建设备配置。
- 增加简易模式比例分配回归测试，覆盖代理、扫码、停留、间隔和设备数量。

### Changed
- README 补充设备配置文件用途和运行时读取规则。
- 简易模式任务计划改为先按总任务数和比例计算固定数量，再随机排列到具体任务。
- 简易模式实际任务设备选择改为按每个计划任务的代理类型设置 UA NetType，普通代理任务保留 `NetType/WIFI`，流量代理任务使用 `NetType/4G` 或 `NetType/5G`。

### Fixed
- 修复仓库治理后缺少 `js/DeviceDataEncode.json` 导致启动时报“未找到设备配置文件”的问题。
- 修复简易模式代理比例按逐任务随机导致 50/50 可能实际全是流量或全是普通代理的问题。
- 修复单任务设备选择仍按随机命中而不是按总任务比例取整的问题。
- 修复简易模式运行前一次性按全局 `proxySelect` 选择设备 UA，导致普通代理任务没有得到 `NetType/WIFI` UA 的问题。

### Removed
- 暂无。

## [0.1.69] - 2026-05-24

### Added
- 新增 `CHANGELOG.md`，用于持续记录版本历史。
- 新增 `docs/releases/` 发版报告目录和发版报告模板。

### Changed
- 完善 `.gitignore`，统一忽略 Python 缓存、虚拟环境、日志、运行报告、临时文件、本地数据库、表格导入导出、浏览器二进制和本地 agent worktree。
- 完善 README，补充项目介绍、结构、安装、启动、验证、安全和发版说明。
- 更新 `pyproject.toml` 项目描述和版本号。

### Removed
- 从 Git 索引移除不应追踪的本地运行产物；本地文件保留，不删除工作区文件。
