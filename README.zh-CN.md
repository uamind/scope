# SCOPE · 巡界

> [English](README.md) · **简体中文**

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue.svg"></a>
  <a href="https://github.com/uamind/scope/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/uamind/scope?style=social"></a>
  <a href="https://github.com/uamind/scope/commits/master"><img alt="Last commit" src="https://img.shields.io/github/last-commit/uamind/scope"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
</p>

> SCOPE 巡界 —— 面向移动端环境的指纹浏览器任务台。

SCOPE 巡界是一个基于 PySide6 的移动端指纹浏览器任务自动化平台（品牌改名记录见 `CHANGELOG.md` 的 `Unreleased` 段）。驱动层由 nodriver（Chromium，CDP 直连）与 Playwright（Firefox 内核 + Chromium 回滚通道）双后端构成，业务代码只依赖统一的 `BrowserDriver` 契约，内核与驱动完全解耦；项目重点在于移动设备配置、完整 userAgent 保留、指纹注入、验证码/自动回复视觉识别、代理切换和任务运行报告。

一次任务被拆成可审计的四层：设备（四模式设备库，严格保留原始 userAgent）、指纹（Canvas / WebGL / 触摸 / 时区逐项注入）、网络（普通代理 + 流量代理，支持 OpenWrt 切换）、执行（扫码次数、停留、间隔、比例分配、并发与队列）。验证码与自动回复走视觉识别，失败自动重试并留截图。任务产物按 `runs/gui-<时间>-<模式>-<序号>/` 归档，报告、网络日志与截图同目录。三种外壳、一套内核：桌面 GUI 负责编排与巡检，WebUI（`/ui`，原生 ES Module 零构建）负责远程盯盘与 SSE 实时事件流，FastAPI + MCP 以 20 个工具把这套能力开放给其它系统（含 2 个浏览器供给工具）。

## 核心功能

- PySide6 桌面 GUI。
- 浏览器自动化双驱动：nodriver（Chromium，CDP 直连，默认）+ Playwright（Firefox 内核与 Chromium 回滚通道）。
- 驱动抽象层 `libs/browser_driver/`：业务层只依赖 `BrowserDriver` 契约，内核（Gecko/Blink）与驱动实现解耦。
- QQ、微信、浏览器模式移动端设备伪装。
- 严格保留设备配置中的完整原始 userAgent。
- 指纹、Canvas、WebGL、触摸环境等 JS 注入。
- 验证码视觉识别与鼠标/键盘坐标动作。
- 自动回复视觉识别流程。
- SOCKS5/HTTP 代理配置与 OpenWrt 网络切换。
- 任务运行上粉记录 JSON 报告。
- 主题样式和 Qt Designer UI 同步生成。
- 对外 API 服务（FastAPI，`--api-serve`）：异步任务、SSE 事件流、结果查询、HMAC webhook、14 个稳定错误码与 OpenAPI 3.1 契约。
- 设备实例与 CDP 中继（P1）：`POST /api/v1/instances` 起一台独立资料目录 / 独立代理 / 独立指纹的 Chromium（固定 `engine=chromium` + `driver=nodriver`），签发实例级 CDP 地址（`ws` + Chrome 形状发现端点，含票据与策略层）；支持九种语义动作、截图、SSE 实时画面与合成光标。Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp 都只是**外部 CDP 客户端**，不是驱动。
- WebUI 控制台（`/ui`）：原生 ES Module 零构建，运行台 / 任务 / 设备 / 代理 / 设置五个视图，与服务同进程。
- MCP 服务（stdio）：把扫码、实例操控与浏览器供给能力直接接给 AI 客户端，20 个工具（10 个任务 + 8 个实例 + 2 个浏览器供给）、Bearer 鉴权。
- 健康检查与内核探针：`/healthz` 分层报告存活 / 就绪 / 队列深度，可选「真启动」探针判断内核能不能跑（见下）。

## 项目结构

```text
config/           项目名称、版本、路径、阈值、日志格式、主题、AI 提示词等集中配置
libs/             浏览器、指纹、验证码、自动回复、代理、日志、报告等实现
libs/browser_driver/   驱动抽象层：BrowserDriver 契约 + selector 判定 + 两个后端 + preflight
libs/browser_readiness.py  内核「能否真启动」探针（/healthz 与引擎 R2 共用）
libs/kunkun_engine/    无 GUI 的引擎：TaskSpec 契约、会话编排、访问序列、观察指标
api_service/     FastAPI 服务（routers / supervisor / 子进程 worker / SSE / 审计 / MCP）
ui_web/          WebUI 控制台（原生 ES Module，零构建，挂载在 /ui）
ui/              Qt Designer 源文件和生成后的 UI Python 文件
js/              指纹注入、设备数据和主题样式资源
design/          design tokens 单一源（tokens.json）与视觉验收截图
docs/            计划书、发版报告、API 文档、逆向与设计记录
img/             应用图标资源，包含 PyInstaller/Qt 使用的 logo.ico、logo2.ico
scripts/         UI 生成、主题构建、视觉门禁、探测与冒烟脚本
tests/           单元测试（api_service/tests/ 为服务侧测试）
main.py          统一入口：GUI（默认）/ --oauth-launch / --api-serve
pyproject.toml   uv/Python 项目配置
```

## 环境要求

- Python 3.12+（`pyproject.toml` 的 `requires-python = ">=3.12"`；`.python-version` 固定 3.12）。
- uv。
- **一个可用的浏览器内核**。发行物**不再内置浏览器**（`firefox/` 已从打包剥离），运行时按下面四条来源探测，优先级从高到低：
  1. **显式路径**：`SCOPE_BROWSER_CHROME_PATH` / `SCOPE_BROWSER_FIREFOX_PATH`（旧名 `KUNKUN_*` 过渡期内仍生效），或 `setting.ini` 的 `browserChromePath` / `browserFirefoxPath`；
  2. **应用托管**：`<运行期目录>/browsers/<engine>/<version>/`，由首次启动向导或 `--browser-setup` 下载（manifest 登记，可在设置页查看 / 校验 / 卸载）；
  3. **Playwright 缓存**：`ms-playwright/{chromium,firefox}-<rev>` 直接复用（`PLAYWRIGHT_BROWSERS_PATH` 也认）；
  4. **本机安装**：Chrome / Chromium / Edge（Windows 含注册表 App Paths 四视图与 ProgramFiles 系列；macOS 含 `/Applications`、`~/Applications`、Homebrew Caskroom；Linux 含 `/usr/bin`、`/opt/google/chrome`、`/usr/lib/chromium(-browser)`、snap、flatpak）与 `PATH`。
- **Firefox 只认 Playwright 的补丁构建**（Juggler 协议）：系统装的 Firefox 驱动不了，必须由应用托管下载，或自备 Playwright 构建（`uv run playwright install firefox` 的缓存也算）。想用自己装的浏览器请选 Chrome / Chromium / Edge。
- Chrome / Chromium / Edge 可以直接用系统已装的（nodriver 驱动，自动解析安装路径），也可以让应用托管下载一份 Chrome for Testing。
- PySide6 支持的桌面环境。GUI 首次启动向导需要能显示窗口的桌面会话；没有桌面时用 CLI（`--browser-status` / `--browser-setup` / `--browser-verify`），Linux 无 X/Wayland 时套 `xvfb-run`。

## 安装依赖

```bash
uv sync
```

**首次初始化浏览器**（发行物不带浏览器二进制；也可以直接开 GUI 走首次启动向导）：

```bash
uv run python main.py --browser-setup --engine all --yes        # 托管 Chromium + Firefox
uv run python main.py --browser-setup --engine firefox --yes     # 只装 Firefox（默认内核口径）
uv run python main.py --browser-setup --engine all --dry-run --print-urls   # 只打印 URL 与 sha256，不联网
```

- 压缩包体积按随包版本矩阵表（`libs/browser_provision/browsers.lock.json`）实测：**Chromium ≈ 162–173 MiB、Firefox ≈ 93–110 MiB**（按平台 / 架构不同）。首次使用需要一次下载（或显式选择「用我的浏览器」）是**故意的取舍**：换来安装包不再多背 300MB、服务端分发成本下降。
- 下载地址与 sha256 只来自随包资源 `libs/browser_provision/browsers.lock.json`（发行物必须带它，否则应用内安装永远 `lock_missing`）；CI 用 `uv run python tools/gen_browser_lock.py --check` 校验表未被手改。
- 国内网络拉不动时按顺序试：`setting.ini` 的 `browserMirror`（https 镜像）→ `browserDownloadProxy=system`（走系统代理）→ `--offline-dir DIR`（预先下好的 zip 目录）。**默认 `browserDownloadProxy=task` 在安装场景等价直连**（安装发生在任务之前、没有任务代理上下文，详见下一节）。
- 开发 / 对照场景可以继续用 `uv run playwright install`，应用会把 Playwright 缓存里的内核当作 `playwright_cache` 来源探测到；它不是发行物的前置依赖。

## 浏览器从哪来（不内置 · 三平台探测 · 应用内安装）

### 首次启动向导（默认内核口径不变）

纯净机第一次打开 GUI 时按 `browserAutoInit` 三态处理（`setting.ini`，默认 `ask`）：

| `browserAutoInit` | 行为 |
|---|---|
| `ask`（默认） | 跳转到「设置 → 浏览器」并展开向导：两张卡片列出探测到的候选（来源 / 版本 / 路径 / 状态），可「下载托管 Firefox」（常见 zip 93–110 MiB）「使用我自己的 Chrome」「先跳过」 |
| `always` | 不询问，直接开始下载托管 Firefox（与手点「开始初始化」同一条路径） |
| `never` | 不导航、不写 ini，只在提示条上显示「未找到可用内核 · browserAutoInit=never…」 |

- 只要**任一引擎**已经可用（哪怕只有系统 Chrome），向导就不打扰：不会出现「有 Chrome 还天天弹着装 Firefox」。
- 「先跳过」会记 `browserSetupSeen=1`；之后点「运行」时任务入口会拦下并给三段式提示（装托管 Firefox / 用我的 Chrome / 设置 → 浏览器）。
- 装完立刻生效，不需要重启（进程内缓存按 manifest 的 `(mtime, size)` 指纹自动失效）。

### 托管安装（`<运行期目录>/browsers/`）

```text
<运行期目录>/browsers/
  manifest.json              # 权威清单：每个版本的状态 / 来源 / sha256 / 校验时间 / 租约
  browsers.lock.json         # 允许下载的版本矩阵（默认读随包资源，可被运行期覆盖）
  .install.lock              # 单引擎单安装的跨进程互斥
  downloads/                 # *.part 断点续传文件
  <engine>/<version>/...     # 解压后的完整构建
```

- 状态机：`precheck → downloading → verifying → extracting → registering → probing → ready`（失败进 `failed(reason)`；下载中断保留 `.part`，下次 Range 续传；GUI 走 Qt signal、WebUI/API 走 SSE `browser.install.*`、CLI 打行式进度）。
- 完整性：大小 + sha256 强制校验（表内是**真实摘要**，不是 TOFU）；解压先落 `<target>.tmp-<pid>` 再原子 rename，拒绝绝对路径 / `..` / 符号链接 / 超过 1.5GB 或 20 万条目。
- 并发与磁盘：抢不到 `.install.lock` → `queue_full`（429，`reason=install_in_progress`）；预检要求「下载大小 × 1.6 + 200MB」余量，不足报 `disk_full`。
- 删除：`--browser-forget` 只删「无租约且非当前」的版本；`cleanup_stale` 只清 24h 前的 `.part`/`.tmp-*`，**绝不**删已登记的安装目录。

### 设置项（`setting.ini`，九键）

| 键 | 默认 | 执行期效果 |
|---|---|---|
| `browserEngine` | `auto` | 内核意图：`auto`（Firefox 优先）/ `chromium` / `firefox`；API 任务用 `TaskSpec.device.engine`，不读 ini |
| `browserSource` | `auto` | **来源过滤**：`managed` 只用托管安装（含 Playwright 缓存）、忽略系统安装；`system` 只用本机安装、忽略托管；`custom` 只用两个自定义路径；`auto` 不过滤。被过滤掉的候选在 `--browser-status` 里标 `source_not_allowed` |
| `browserPinnedVersion` | 空 | **钉版**：只认该版本；本机没装该版本时明确报错（`--browser-status` 的 explanation 写「已钉版 X，但 …没有该版本的可用候选」），不会静默换版本 |
| `browserAutoInit` | `ask` | 首次启动向导三态（见上） |
| `browserSetupSeen` | `0` | 是否已展示 / 处理过向导；任务前拦截据此判断「用户明确拒绝过」 |
| `browserChromePath` / `browserFirefoxPath` | 空 | 自定义可执行文件路径（`browserSource=custom` 时必须填，否则「下载或更新」按钮置灰并提示先「指定路径…」）；Firefox 自定义路径必须过真启动探针，否则标 `not_playwright_build` |
| `browserMirror` | 空 | https 镜像前缀（只替换 scheme + host；http 需 `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1` 并打 warning） |
| `browserDownloadProxy` | `task` | 下载代理三态，见下表 |

`browserDownloadProxy` 三模式（唯一落点 `libs/browser_provision/install.py:download_trust_env`）：

| 值 | httpx `trust_env` | 含义 |
|---|---|---|
| `task`（默认） | `False` | 用任务自己的代理；但**安装发生在任务创建之前、没有任务上下文，因此等价直连**。国内网络请显式改成 `system` 或配 `browserMirror` |
| `system` | `True` | 走系统 / 环境代理（`HTTPS_PROXY` 等）；**Windows 上还会读取 IE/WinINET 代理设置（`ProxyEnable`/`ProxyServer`），没有环境变量时也能生效** |
| `none` | `False` | 强制直连，忽略环境里的代理变量 |

非法值按 `task` 处理并打一条 warning，不会让安装直接崩。

相关环境变量（新名优先，旧名过渡期内仍生效）：`SCOPE_BROWSER_CHROME_PATH`、`SCOPE_BROWSER_FIREFOX_PATH`、`SCOPE_BROWSER_MIRROR`、`SCOPE_BROWSER_OFFLINE_DIR`、`SCOPE_ALLOW_INSECURE_BROWSER_MIRROR`、`PLAYWRIGHT_DOWNLOAD_HOST`、`PLAYWRIGHT_BROWSERS_PATH`。

### 四条 CLI（无 GUI 也能诊断与初始化）

```bash
uv run python main.py --browser-status                 # 只读：两引擎候选全表 + 选中项 + 设置 + 版本矩阵表
uv run python main.py --browser-status --json          # 机器可读（含 settings / provision_mode / lock_table_origin）
uv run python main.py --browser-setup --engine all --yes
uv run python main.py --browser-setup --engine firefox --offline-dir /mnt/usb/zips
uv run python main.py --browser-setup --engine all --dry-run --print-urls   # 只读表，零网络
uv run python main.py --browser-verify --engine all    # 对已装托管版本逐个真启动
uv run python main.py --browser-forget --engine chromium --version 145.0.7632.6
```

- `--source auto|managed|system|custom` 可临时覆盖 ini 的 `browserSource`（`--browser-setup` 只接受 `auto|managed`：系统 / 自定义来源没有可下载的东西）。
- 退出码：`0` 成功 / 有候选；`1` 失败（缺版本矩阵表、非交互环境缺 `--yes`、安装或校验失败）；`2` 一个候选都没有。

### 老用户与回滚

- **老用户**：exe 旁的 `firefox/` 仍会被探测为 `legacy_bundled`（只读兼容，两个版本周期内不移除）。设置页可一键迁移到托管目录：同盘 `os.replace`；跨盘复制 → 按文件清单 / 大小 / sha256 校验 → 通过才删源；**任何失败都保留原目录**。迁移成功后在 manifest 记 `source=managed`，目标目录留一份 `.legacy-migrated.json` 审计。
- **一键回滚**：`SCOPE_BROWSER_PROVISION=legacy` 让解析只走 2.9.0 的冻结表（不下载、不读 manifest、不认 `<运行期目录>/browsers/`）；`--browser-status` 首行打印「回滚模式 legacy：解析走 2.9.0 冻结表，安装 / 升级不可用」，版本矩阵表行显示「不使用（回滚模式走 2.9.0 冻结表）」。限制：托管安装看不见、`browserSource` / `browserPinnedVersion` 不生效、不会自动迁移。
- 单引擎回退用 `browserSource=system`（只用本机已装）；发行物回退保留上一版完整包（含 `firefox/`）一个周期。

## 内核选择（默认 Firefox，可选 Chrome）

**默认内核仍是 Firefox**：`auto` 在 Firefox 可用时走 Firefox（Playwright）；只有 Firefox 不可用、Firefox 撞上 http(s) 代理，或你显式要 Chrome 时才走 Chromium。要改用 Chrome，勾选主界面的「使用 Chrome（默认 Firefox）」，或在 `TaskSpec` 里传 `device.engine="chromium"`。

| 入口 | 怎么选 | 结果 |
|---|---|---|
| 桌面 GUI | 「使用 Chrome（默认 Firefox）」勾选态 | 勾选 = `chromium`；取消 = `auto`（Firefox 优先） |
| 桌面提示条 | 运行时文案 | 默认 Firefox（当前可用）/ 默认 Firefox · 未检测到 Firefox（自动切 Chrome）/ 已选 Chrome（当前可用）/ 已选 Chrome · 未检测到 Chrome（将失败）/ 配置文件已指定 Firefox |
| `setting.ini` | `browserEngine` = `auto` / `chromium` / `firefox` | 缺键等价 `auto`；非法值回落 `auto` 并记 warning；旧键 `chrome` 已废弃、直接忽略 |
| API / MCP | `TaskSpec.device.engine`（`auto` / `chromium` / `firefox`） | 唯一来源，**不读桌面 ini**：桌面勾了 Chrome 也不影响 API 任务 |

- **选择会被记住**：GUI 勾选态写入 `setting.ini` 的 `browserEngine`，重启后保持；取消勾选立刻回到默认（Firefox 优先）并写回 `auto`。ini 里显式写 `firefox` 时界面显示未勾选，点击勾选框即显式改成 `chromium`（提示条会标注「已覆盖配置文件的 Firefox 选择」）。
- **显式选择优先**：`engine=chromium` 时 BrowserScan 检测页不再被强制回 Firefox；`auto` 的既有规则完全不变。显式选 Chrome 撞上 BrowserScan 检测页或 iPhone/iPad 设备 UA 时会给出提示（「已按你的选择执行」/「内核与 UA 家族不一致，可能被站点识别」），但**不改内核**。
- **选 Chrome 需要系统 Chrome 或一份托管 Chromium**：内核在启动前先做可用性检查，选定内核本机不可用就直接失败（`browser_launch_failed`，API 侧 502），**不会静默回退 Firefox**；三条出路——运行 `uv run python main.py --browser-setup --engine chromium --yes`、设 `SCOPE_BROWSER_CHROME_PATH`（旧名 `KUNKUN_CHROME_PATH` 仍生效）指向可执行文件、或改用本机已安装的另一个内核；`browserSource=system` 可强制只用本机安装。

`setting.ini` 示例（缺键等价 `auto`）：

```ini
# 浏览器内核：auto = 默认 Firefox；chromium = 使用 Chrome；firefox = 显式 Firefox
browserEngine = auto
```

## 浏览器驱动开关（SCOPE_BROWSER_DRIVER）

Chromium 链路默认由 nodriver 驱动（CDP 直连，反检测面更小）；需要回到迁移前行为时一键回滚：

```bash
# 默认：Chromium 走 nodriver，Firefox 恒走 Playwright
uv run python main.py

# 整链路回滚：所有内核都走 Playwright（Firefox 内核 + Chromium 回滚通道）
SCOPE_BROWSER_DRIVER=playwright uv run python main.py
```

- 环境变量 `SCOPE_BROWSER_DRIVER`：`nodriver`（默认）/ `playwright`（回滚），非法值回退默认。
- API 任务可在 `TaskSpec` 里用 `browser.driver` 显式指定（`auto` / `nodriver` / `playwright`），`auto` 跟随上面的环境变量。
- 内核规则（`libs/browser_driver/selector.py`）：`engine=auto` 且 Firefox 可用时走 Firefox（Playwright）；勾选「使用 Chrome」或 `engine=chromium` 时走 Chromium；**BrowserScan 检测页只在 `auto` 下强制 Firefox，显式选 Chrome 时按你的选择执行**；Firefox 内核遇 http(s) 代理回退 Chromium。**Firefox 内核只能由 Playwright 驱动**（nodriver 仅支持 Chromium 系）。
- 第三方组件与许可证：见 `THIRD_PARTY_NOTICES.md`（Playwright Apache-2.0、nodriver AGPL-3.0、mss MIT、websockets BSD-3-Clause、deprecated MIT、wrapt BSD-2-Clause）。
- **环境变量改名（本轮）**：三个浏览器环境变量统一用新名 —— `SCOPE_BROWSER_DRIVER`、`SCOPE_BROWSER_PROBE`、`SCOPE_BROWSER_PROBE_TIMEOUT`。旧名 `KUNKUN_BROWSER_DRIVER` / `KUNKUN_BROWSER_PROBE` / `KUNKUN_BROWSER_PROBE_TIMEOUT` 在过渡窗口内**仍生效**：`import config.configs` 时由 `config/env_compat.py` 双向补齐（只设旧名会打一条迁移提示，两边都设以新名为准，幂等不重复告警）。
- **已知边界**：直接 `import libs.xxx` 而不先 `import config` 的裸脚本不经过兼容层，只认旧名；请走 `main.py` / `api_service/run.py` 等正规入口，或先 `import config`。
- 其余 `KUNKUN_*`（`KUNKUN_API_*`、`KUNKUN_INSTANCE_*`、`KUNKUN_TASK_CHILD`、`KUNKUN_CHROME_PATH`）属部署契约，本轮不改。

## 健康检查与内核探针（SCOPE_BROWSER_PROBE）

`GET /healthz` 免鉴权，分层返回：

```json
{"status":"ok","alive":true,"ready":true,"queue_depth":0,"running_tasks":0,
 "browser":{"firefox_available":true,"chromium_available":true,"available":true},
 "device_library":{...},"database":{...}}
```

`ready` = 任一内核可用 `and` 设备库可读 `and` 数据库正常。**注意端点就是 `/healthz`，不在 `/api/v1` 下。**

默认情况下 `firefox_available` 只判「可执行文件能不能解析到」——这判不出「能不能真的启动」。需要真实判定时打开探针：

```bash
SCOPE_BROWSER_PROBE=1 uv run python main.py --api-serve
# 可选：SCOPE_BROWSER_PROBE_TIMEOUT=8（秒，默认 8）
```

- 探针会真启动一次浏览器并立即关闭；首次 `/healthz` 因此变慢（本机实测约 8.6s），结果缓存 600s，后续约 0.01s。
- 探针失败 → `firefox_available=false` 并记一条 warning，`auto` 任务按既有规则回退 Chromium；`ready` 判定不变（Chromium 可用即就绪）。
- **默认关闭**：不设该变量时，行为与旧版逐字一致（只判路径、零真实启动）。
- 想确认本机 Firefox 到底能不能被 Playwright 起来，用冒烟脚本（见「常用命令」）。

## 配置说明

集中配置位于：

```python
config / configs.py
```

重要约定：

- 项目名称、版本、作者、联系人、路径文件名、运行阈值、日志格式、主题文件名、AI 提示词等集中维护在 `config/configs.py`。
- GUI 与后端逻辑分离，主要实现放在 `libs/` 下，`main.py` 只做入口。
- Qt Designer 源文件为 `ui/GUI.ui`，通过 `uv run python scripts/generate_qt_ui.py` 同步生成 `ui/GUI_ui.py` 和 `ui/GUI.py`。
- QQ、微信、浏览器模式都必须严格保留设备配置中的完整原始 userAgent，不按域名或链接改写 UA。
- 代理接口返回的 `ip:port` 默认按 SOCKS5 代理处理，只有显式带 `http://` 或 `https://` 时才按 HTTP 代理处理。
- 浏览器供给的九个键（`browserEngine` / `browserSource` / `browserPinnedVersion` / `browserAutoInit` / `browserSetupSeen` / `browserChromePath` / `browserFirefoxPath` / `browserMirror` / `browserDownloadProxy`）与执行期语义见「浏览器从哪来」；GUI 设置页、CLI 与 API 读同一份 `setting.ini`（GUI 改动即时生效，CLI 每次运行重新读取）。

## 启动方式

```bash
uv run python main.py                 # 默认：PySide6 桌面 GUI
uv run python main.py --api-serve     # API 服务 + WebUI（默认 127.0.0.1:8787，仅回环）
uv run python main.py --oauth-launch  # OAuth 登录流程（独立入口，不跑扫码任务）
```

- 绑定非回环地址必须显式加 `--allow-remote`。
- 首次启动会在 `api_data/` 下生成 SQLite 与 `api_token.txt`（Bearer token，**明文**，注意权限）。
- 浏览器打开 `http://127.0.0.1:8787/ui` 即为 WebUI 控制台；API 契约见 `/api/v1/openapi.json`。

## 对外接口（API / WebUI / MCP）

| 形态 | 启动 | 说明 |
|---|---|---|
| HTTP API | `uv run python main.py --api-serve` | `/api/v1` 下 42 项操作 / 36 条路径（操作 = 20 任务与资源 + 16 实例 + 6 浏览器供给）：任务创建/查询/取消、SSE 事件流、结果分页、设备与代理资源、**设备实例生命周期 + CDP 元数据/发现/中转 + 截图 + 语义动作 + 观察台事件流**、**浏览器供给（状态 / 安装 / 进度 SSE / 校验 / 卸载）**、`/healthz`；统一响应信封 + 21 个稳定错误码（14 基础 + 7 实例/CDP，浏览器供给**零新增码**）+ OpenAPI 3.1 契约 |
| WebUI | 同上，访问 `/ui` | 零构建（原生 ES Module），CSP `default-src 'self'`；与 API 同进程、同 token；实例观察台在 `#/instances`，浏览器卡片在 `#/settings`（无 token 置灰） |
| MCP | `uv run python -m api_service.mcp_server` | stdio 传输，20 个工具（任务 10 + 实例 8 + 浏览器供给 2：`kunkun_browser_status` / `kunkun_browser_install`），把扫码与浏览器操控能力接给 AI 客户端；用法见 `.claude/skills/kunkun-api/SKILL.md` 与 `.claude/skills/kunkun-cdp/SKILL.md` |

鉴权：`Authorization: Bearer <api_data/api_token.txt 里的 token>`。AI 接入的推荐姿势是**先 `/tasks/preview` 看计划，再 `/tasks` 真跑，最后轮询 `/tasks/{id}/results` 取最小集**。

## 设备实例（CDP 操控）

任务 = 「跑 N 轮扫码访问，用完即弃」；实例 = 「一台可反复操作的指纹浏览器」。需要 AI 自己点页面、用自己的 Playwright/Puppeteer 脚本控浏览器、或要给人看实时画面时用实例。

```bash
export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)
H="Authorization: Bearer $TOKEN"

# 1) 创建并同步等就绪（?wait=0-30；dry_run=true 只出计划）
IID=$(curl -s -X POST "$BASE/api/v1/instances?wait=10" -H "$H" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance_id"])')

# 2) 取 CDP 地址与票据（唯一取票据入口；默认 10 分钟、关实例即失效）
curl -s -H "$H" "$BASE/api/v1/instances/$IID/cdp" | python3 -m json.tool

# 3) 不接 CDP 也能操作：navigate / click / type / evaluate / screenshot …
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" -H "$H" -H 'Content-Type: application/json' \
  -d '{"action":"navigate","url":"https://example.com/"}'

# 4) 释放（CDP 立即断开、票据吊销、临时资料目录删除）
curl -s -X DELETE -H "$H" "$BASE/api/v1/instances/$IID"
```

要点：

- **驱动口径固定**：实例只有 `engine=chromium` + `driver=nodriver`；Playwright 等只是外部 CDP 客户端（`connect_over_cdp` / `connect`）。
- **策略层**：改 UA / 视口 / 时区 / 语言 / 地理位置的 CDP 方法默认拦截，回 CDP error `-32601`（连接不断）；`Page.addScriptToEvaluateOnNewDocument`（Playwright / Puppeteer 连上都会用）已默认放行，每次调用在动作时间线留一条 `kind=script` 审计；需要白名单的是 `Fetch.enable`、`Target.createTarget` 这类（`KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` 或 admin token）。
- **观察台**：`/ui#/instances` 看 JPEG 画面 + 合成光标 + 动作时间线；等价数据走 SSE `GET /instances/{id}/events`。
- **生命周期**：默认 TTL 900s、空闲 300s、全局 2 个实例 / 单 token 1 个 / 同设备 1 个；崩溃秒级转 `failed`。
- 完整契约与五段可复制示例（curl / Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp）见 [docs/api/cdp-guide.md](docs/api/cdp-guide.md)；AI 口诀见 [.claude/skills/kunkun-cdp/SKILL.md](.claude/skills/kunkun-cdp/SKILL.md)。

常用实例环境变量：

| 变量 | 默认 | 用途 |
|---|---|---|
| `KUNKUN_API_MAX_INSTANCES` | 2 | 全局实例上限 |
| `KUNKUN_API_INSTANCE_TOKEN_LIMIT` | 1 | 单 token 实例上限 |
| `KUNKUN_API_INSTANCE_TTL` | 900 | 默认硬存活上限（秒） |
| `KUNKUN_API_INSTANCE_IDLE_TIMEOUT` | 300 | 空闲回收（0=关闭） |
| `KUNKUN_API_INSTANCE_TICKET_TTL` | 600 | 实例票据默认有效期 |
| `KUNKUN_API_INSTANCE_LEASE_TTL` | 60 | controller 租约 TTL |
| `KUNKUN_API_INSTANCE_MAX_CONNECTIONS` | 4 | 单实例 CDP 连接上限 |
| `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` | 空 | admin 白名单（`Domain.method` 逗号分隔） |
| `KUNKUN_INSTANCE_ALLOW_MULTI_TAB` | 0 | 允许 CDP 新建标签（默认只主标签） |

## 常用命令

```bash
uv sync                                   # 同步依赖
uv run pytest                             # 全量测试（本次文档收口后实测 2588 passed；独立验证见 docs/reports/browser-provision-verification.md）
uvx ruff check .                          # 静态检查（ruff 非项目依赖，用 uvx）

# 生成物（改 UI 或主题后必须重跑）
uv run python scripts/generate_qt_ui.py   # ui/GUI.ui → ui/GUI_ui.py + ui/GUI.py（两份逐字节相同）
uv run python scripts/build_theme.py      # design/tokens.json → QSS + ui_web/tokens.css
uv run python scripts/build_theme.py --check    # 校验生成物与令牌一致
uv run python scripts/check_visual_tokens.py --strict   # 颜色来源 + WCAG 对比度门禁

# 服务与接口
uv run python main.py --api-serve         # API + WebUI（127.0.0.1:8787）
uv run python -m api_service.mcp_server   # MCP stdio

# 浏览器内核验证
uv run python scripts/smoke_firefox_auto.py                 # Firefox 真机冒烟（exit 0/1/2）
uv run python scripts/smoke_firefox_auto.py --engine firefox
uv run python scripts/fingerprint_driver_compare.py         # 两驱动指纹对照

# 浏览器供给（发行物不内置浏览器）
uv run python main.py --browser-status --json                 # 候选全表 + 设置 + 版本矩阵表
uv run python main.py --browser-setup --engine all --yes      # 应用内安装（无网用 --offline-dir）
uv run python main.py --browser-setup --engine all --dry-run --print-urls
uv run python main.py --browser-verify --engine all           # 对已装托管版本真启动
uv run python scripts/smoke_browser_provision.py --engine chromium --json   # 三平台冒烟（0/1/2）
uv run python tools/gen_browser_lock.py --check               # CI：版本矩阵表自证（不改表）
```

## 数据与日志

- `logs/`、`reports/`、`exports/`、浏览器调试 trace、截图、录屏和运行 raw JSON 默认不进入 Git。
- `img/logo.ico`、`img/logo2.ico` 以及对应 PNG/SVG 是打包和运行必需资源，必须进入 Git；如需重建可运行 `uv run python scripts/generate_icons.py`。
- 浏览器二进制不进入 Git：`firefox/`（2.9.0 的随包目录）已从打包剥离、也不随源码分发；托管内核落在 `<运行期目录>/browsers/`（`manifest.json` + `browsers.lock.json` + `downloads/`），整个目录不进 Git。
- **老用户的 `firefox/`**：exe 旁如果还有这个目录，探测会把它当 `legacy_bundled` 只读兼容并提示迁移到 `<运行期目录>/browsers/`（同盘 rename / 跨盘复制校验后删源，失败保留原目录）。
- 运行时必须存在 `js/DeviceDataEncode.json`；该文件是加密后的三模式设备配置，程序会优先读取程序运行目录下的 `DeviceDataEncode.json`，缺失时回退到源码目录 `js/DeviceDataEncode.json`。
- `js/DeviceDataDecode.json` 是对应的明文/调试设备配置，只用于重建、核对或更新设备库。
- 需要长期保留的报告请整理为 Markdown 后放入 docs 或 docs/releases。
- `runs/` 是**唯一的运行产物根**（`<运行期目录>/runs`）：GUI 任务写在 `runs/gui-<YYYYMMDD>-<HHMMSS>-<模式>-<序号>/`，同一目录里放报告 `*.json`、`networkLog.txt` 与 `screenshots/`；API 链路仍是 `runs/<task_id>/`（布局未变）。任务起止各打一条「产物目录：…」日志，任务表右侧抽屉「结果」页也显示本次路径。
- `runs/` 会随任务累积，本轮**不做自动清理**；按目录年龄清理（先 `-print` 看一眼，确认后再删）：

```bash
find runs -maxdepth 1 -type d -name 'gui-*' -mtime +30 -print          # 只看 30 天前的任务目录
find runs -maxdepth 1 -type d -name 'gui-*' -mtime +30 -exec rm -rf {} +   # 确认无误后再执行
```

- 升级前的历史数字目录（`1/`、`2/`…）**不会自动删除、也不会自动搬迁**：先跑 `uv run python scripts/migrate_run_dirs.py --dry-run` 看清单，确认后再去掉 `--dry-run` 把它们归档进 `runs/legacy/<原名>/`（只 rename，不删任何文件）。
- `api_data/instances/` 是实例资料目录：ephemeral 实例落在 `instances/<instance_id>/profile/`（关闭即删），`profile="persist"` 落在 `instances/profiles/<mode>-<device_id>-<digest8>/`（保留登录态，同一设备永久互斥）。
- `api_data/`（SQLite、`api_token.txt` 明文 token、`runs/`、`instances/`）与 `docs/design/ui-preview/.runtime/`（WebUI 测试截图）都在 `.gitignore` 里：前者是运行期数据，后者是测试产物；已提交的 `impl-*.png` 是视觉基线，跑测试不会改写它们。

## 发版与变更记录

- 历史版本：`CHANGELOG.md`（当前 App `3.0.0` / Python 包 `0.7.0`）
- 发版报告：`docs/releases/`
- 发版模板：`docs/releases/TEMPLATE.md`
- 计划书与调研笔记：`docs/plans/`（含 `docs/plans/notes/` 下的分册）
- API 对外文档：`docs/api/`；技能说明：`.claude/skills/kunkun-api/SKILL.md`
- 发版自检：`uv run pytest tests/test_version_consistency.py -q`（版本号、CHANGELOG 顶部小节与发版报告三者互相校验）
- 浏览器供给独立验证：`docs/reports/browser-provision-verification.md`（AC-1~AC-10，含命令与证据）
- 三平台冒烟记录：`docs/reports/browser-provision-smoke.md`（由 `scripts/smoke_browser_provision.py` 生成，勿手改）
- 本次浏览器供给的发版说明：`docs/releases/v0.7.0-2026-11-27.md`

SCOPE 每次代码修改都必须同步版本号，并在配置文件中说明更新内容；提交记录也需要说明版本更新。

## 许可证

本项目以 **GNU Affero General Public License v3.0** 发布，全文见 [LICENSE](LICENSE)。

- 你可以自由使用、修改、分发；**修改后的版本若通过网络对外提供服务，必须同样以 AGPL-3.0 向使用者提供对应源码**。
- 需要闭源商用请另行联系作者获取商业授权。
- 本项目按“现状”提供，不附带任何明示或暗示的担保。

## Star 趋势

[![Star History Chart](https://api.star-history.com/svg?repos=uamind/scope&type=Date)](https://star-history.com/#uamind/scope&Date)

如果 SCOPE 帮你省了点时间，点个 Star 能让更多人找到它。

## 凭证与运行期数据

本仓库**不含任何 Key、token、Cookie 或运行期数据**：

| 环境变量 | 用途 |
| --- | --- |
| `VISION_API_KEYS` | 视觉识图接口 Key，多个用逗号/分号分隔（也认 `YXAI_API_KEYS`） |
| `IP138_TOKEN` / `IP138_TOKEN_ALT` | IP 归属地查询 token（两套外壳各一） |

运行期产物（`runs/`、`api_data/`、`logs/`、`screenshots/`、`automation_rules/traces/`）都在 `.gitignore` 内，不进版本库。

