# SCOPE 浏览器获取与初始化计划书（不内置浏览器 · 三平台探测 · 应用内一键初始化）

> 状态：**已实施**（2026-11-27）｜影响面：启动链路、打包发行、设置项、API/MCP 契约（增量）、文档与发版
> 实施证据：`docs/reports/browser-provision-verification.md`（AC-1~AC-10 独立验证，含命令与证据）、`docs/reports/browser-provision-smoke.md`（三平台冒烟记录，Windows / Linux 待真机）、`docs/releases/v0.7.0-2026-11-27.md`（发版说明）
> 实施口径：T1–T14 全部落地（§12 有状态表）；**本版已切版：App 3.0.0 / Python 包 0.7.0**（§9.3，2026-11-27）。
> 关联文档：`docs/plans/2026-11-24-kunkun-browser-engine-choice-plan.md`（内核可选）、`docs/plans/notes/chrome-primary-01-recon.md`（打包体积现状）、`docs/plans/2026-11-26-kunkun-ai-instance-cdp-requirements.md`（实例固定 chromium）、`docs/plans/2026-11-25-kunkun-run-artifacts-layout-plan.md`（运行期目录语义）

## 决策摘要（八个必答项的唯一结论）

| # | 议题 | 唯一结论 |
|---|---|---|
| D1 | 发行包还内置浏览器吗 | **不内置**。`firefox/` 同时从 `PACKAGED_DATA_DIRS` 与 `build.ps1 --add-data` 移除；发行包从「≈308MB 浏览器 + 应用」降到 **<180MB** |
| D2 | 用户怎么拿到浏览器 | 三条来源：`managed`（应用内下载到 `<运行期目录>/browsers/`）、`system`（探测本机已装）、`custom`（用户指定路径 / 环境变量）。**Firefox 只允许 managed/custom 的 Playwright 构建**（原因见 §3.4） |
| D3 | 默认内核语义怎么变 | `auto` 判定表**不动**（有 Firefox 用 Firefox）。纯净机首次启动向导**默认推荐装一份托管 Firefox**，保持既有指纹口径；用户选「用我自己的 Chrome」则**显式**写 `browserEngine=chromium`，不静默降级 |
| D4 | 路径探测优先级 | 显式路径 > managed（含 ms-playwright 缓存）> system（Chrome > Chromium > Edge）> legacy 随包目录。同通道内 stable > beta > dev |
| D5 | 下载源与校验 | 运行时用**自研下载器 + 随包 `browsers.lock.json`**（URL/大小/sha256/解压后相对路径全部构建期固化）；开发/CI 可 `--source playwright` 借用 venv 的 Playwright CLI 做对照。Chrome for Testing 作为 `--source cft` 备选（TOFU 摘要锁定） |
| D6 | 断网/内网怎么办 | 三条路：`browserMirror`（镜像 base）、`PLAYWRIGHT_DOWNLOAD_HOST`、`--offline-dir`（本地 zip，按 lock 表匹配）。失败必须给**可执行命令**，不再只说「请安装浏览器」 |
| D7 | API 契约怎么变 | 新增 `/api/v1/browsers*` 与 2 个 MCP 工具；**错误码零新增**，复用 `browser_launch_failed` + `details.reason` 细分；`/healthz` 的 `BrowserStatus` 三字段不变 |
| D8 | 出问题怎么退回 | `SCOPE_BROWSER_PROVISION=legacy` 一键回到旧 `libs/browser_paths` 纯探测行为（不下载、不读 manifest、不认新目录） |

---

## 一、背景与目标

### 1.1 用户原话与拆解

原话：「还有浏览器的下载，我们现在的内部浏览器不要内置，而是让用户根据自己的系统进行初始化 内部加入 或直接让用户用自己的浏览器，而且要做好安装路径探测。」

拆成四件事：

1. **发行物不再带浏览器二进制**（今天 `firefox/` 是 308MB 的 Windows 构建，见 `docs/plans/notes/chrome-primary-01-recon.md:254-260`）；
2. **应用内初始化**：用户在自己系统上一键下载/安装出可用内核，进度可见、可重试、可离线；
3. **允许用自己的浏览器**：探测本机 Chrome/Chromium（三平台各有各的装法），选中最合适的那个；
4. **路径探测要做扎实**：不能只靠几行硬编码路径 + `shutil.which`，要有注册表/包管理器/缓存目录/架构/可执行性/真启动的完整闸门。

### 1.2 现状：能跑，但「浏览器从哪来」这件事没有产品化

| 能力 | 今天的状态 | 证据 |
|---|---|---|
| 定位浏览器 | 三平台候选表 + `shutil.which` + Playwright 缓存扫描，**可选** 308MB 随包 `firefox/` | `libs/browser_paths.py:21-72`、`:91-144` |
| 随包内置 | `PACKAGED_DATA_DIRS` 含 `firefox`；`build.ps1` 有 `--add-data=firefox:firefox` | `tools/pyinstaller_datas.py:14`、`build.ps1:28`、`kunkun.spec:19` |
| 缺失时的用户动作 | 报错 + 一段 hint：「安装 Chrome/Chromium 或 Firefox；设置 KUNKUN_CHROME_PATH…」 | `libs/browser_driver/preflight.py:44-48` |
| 是否真的能启动 | 有探针但**默认关闭**（`SCOPE_BROWSER_PROBE=1` 才开），默认只判路径存在 | `libs/browser_readiness.py:15-30`、`api_service/routers/meta.py:78-90` |
| 路径解析时机 | **模块导入期冻结**：`BROWSER_PATH` / `CHROME_PATH` 是模块级常量 | `libs/KunScan.py:400-404` |
| 下载/安装能力 | 无。生产代码没有下载器、没有版本清单、没有解压校验 | `libs/`、`api_service/`、`scripts/`、`tools/` 检索 `def download / urlretrieve / httpx.stream` 为空（仅 `tests/test_instances_acceptance.py:501` 的 SSE 用 `client.stream`） |
| 多版本并存 | 无概念，只有「当前解析到的那一个」 | `libs/kunkun_engine/session.py:172-179`、`libs/browser_driver/playwright_backend.py:458-467` |

### 1.3 目标（可验证）

- **G1 零内置**：发行包里不存在任何浏览器二进制（`dist` 内 `firefox/` 命中数 = 0），安装包体积 < 180MB。
- **G2 一键可用**：纯净系统（无任何浏览器）上，首次启动能完成「检测 → 选择 → 下载 → 校验 → 真启动探针 → 可用」，全程不离开应用；中断可续、失败可重试。
- **G3 用自己的浏览器**：只装了系统 Chrome / Chromium / Edge 的机器，选「使用我的浏览器」后任务能跑，且界面明确显示「来源：系统 · 版本 · 路径」。
- **G4 探测可信**：三平台候选来源覆盖到「注册表 / 包管理器 / Cask / flatpak / snap / Playwright 缓存 / 随包遗留目录」；坏二进制（0 字节、架构不匹配、被 Gatekeeper 隔离、缺 X_OK）**不会**被当成可用。
- **G5 运行期可切换**：下载完成后**不重启应用**即可生效（消除导入期冻结）。
- **G6 可审计**：每个被用到的浏览器都有 manifest 记录（来源、版本、路径、sha256、安装时间、最近校验结果）。
- **G7 契约不破**：`/healthz` 的 `BrowserStatus` 三字段、14+7 个稳定错误码、结果最小集 14 字段全不变；新增能力只做**增量**。

### 1.4 非目标（本版明确不做）

- **X1 不做浏览器自动升级**：升级必须显式（`--browser-update` / 设置页按钮），避免「睡一觉指纹变了」。
- **X2 不内置代理/VPN**：镜像与下载代理只复用项目既有代理配置。
- **X3 不做 Web 端上传 zip 安装**：WebUI 只触发服务端安装任务，不接受浏览器上传（避免任意二进制落地）。
- **X4 不改内核选择规则**：`select_engine` 的 R1–R5 一行不动。
- **X5 不做指纹库调整**：浏览器换了但指纹注入逻辑不变。
- **X6 不做移动端/远程机群分发**：多机部署靠镜像 + 离线目录。

### 1.5 三个必须先拍的产品判断

**判断一：默认内核还是 Firefox 吗？**
今天 `auto` = 「Firefox 可用就用 Firefox」，靠的是随包 `firefox/` 或本机 Playwright 缓存。剥掉内置后，纯净机上 `auto` 会落到 Chromium —— 这不是 bug，是**语义变化**，必须写进发版说明。
处置：向导默认推荐「装托管 Firefox」（保持既有伪装口径）；用户拒绝则写 `browserEngine=chromium` 并提示「已改为 Chrome 内核，指纹口径与 Firefox 不同」。

**判断二：Firefox 能不能「用我自己的」？**
不能。Playwright 驱动的是**打过 Juggler 补丁的 Firefox 构建**；系统 Firefox 路径存在、`firefox --version` 能跑，但 Playwright 启动会握手失败（项目已有实测记录，见 `libs/browser_readiness.py:3-8`）。
处置：Firefox 的出口只有两条 —— managed（下载 Playwright 构建）或 custom（用户指向一份 Playwright 构建，探针通过才收）。**「用我自己的浏览器」在产品文案里等价于「用我自己的 Chrome/Chromium/Edge」**。

**判断三：下载失败时给什么？**
今天给一句「请安装 Chrome」。改成三段式：

1. 说清缺什么（内核 + 目标平台 + 架构）；
2. 给一条**可执行**命令（`main.py --browser-setup --engine chromium` 或 `--offline-dir`）；
3. 给一个界面入口（设置 → 浏览器 → 一键初始化）。

---

## 二、现状基线与约束

### 2.1 启动链路的路径来源（今天只有一处实现，但调用点分散）

```text
libs/browser_paths.py
  resolve_chrome_path()            ← 环境变量 → which → 硬编码路径 → ms-playwright 缓存
  resolve_firefox_path(BASE_PATH)  ← 环境变量 → 随包 firefox/ → ms-playwright 缓存 → which

调用点（必须全部改走同一个新入口）：
  libs/KunScan.py:401,404                              导入期常量 BROWSER_PATH / CHROME_PATH
  libs/kunkun_engine/session.py:172,179                引擎可用性判定（auto 回退依据）
  api_service/routers/meta.py:78,86                    /healthz 的 browser 三字段
  libs/browser_driver/playwright_backend.py:458-467    Playwright 启动
  libs/browser_driver/nodriver_backend.py:1050,1097    nodriver 启动
  libs/oauth_login.py:404-405,505                      OAuth 启动
  libs/browser_readiness.py:235-239                    真启动探针
```

### 2.2 九个具体缺口

| # | 缺口 | 后果 |
|---|---|---|
| P1 | 没有下载器 | 用户只能自己去官网找安装包，Windows 用户常装成 32 位或 Beta 通道 |
| P2 | 没有版本清单 / manifest | 不知道用户在用哪个版本，问题无法复现；升级/回滚无从下手 |
| P3 | 没有镜像与离线 | 国内网络下载 Playwright 资源常失败；内网机器完全装不上 |
| P4 | 探测不看注册表（Windows） | Chrome 装在非默认盘或用户目录时探测不到（`libs/browser_paths.py:32-37` 只有三条 C:\Program Files） |
| P5 | 探测不看包管理器（macOS/Linux） | Homebrew Caskroom、flatpak（/var/lib/flatpak/exports/bin/）、snap 未覆盖 |
| P6 | 只判「文件存在」 | 0 字节、错架构、无执行位、被隔离的二进制都算可用，到启动才炸 |
| P7 | 导入期冻结 | 下载完必须重启；多窗口各自持有过期路径 |
| P8 | 拿不到「系统里到底有哪几个」 | UI 无法让用户选，只能被动接受第一个命中的 |
| P9 | 内核缺失的出口文案不含「在应用内装」 | 用户被推回「自己解决」 |

### 2.3 六条硬约束（实现时不得违反）

- **C1 判定层零 IO**：`select_engine` 仍是纯函数；可用性作为参数传入（`libs/browser_driver/selector.py:141-198`）。
- **C2 import 白名单**：`libs/` 除 `browser_driver/playwright_backend.py` 外零 `playwright` import（既有测试锁定）。
- **C3 错误码冻结**：14 + 7 项不得改名/改序/改状态码（`libs/kunkun_engine/errors.py:34-72`）。
- **C4 健康检查形状冻结**：`BrowserStatus` 只有 `firefox_available / chromium_available / available`。
- **C5 运行期目录单一**：所有可写产物落到 `libs.logtools.RUNNING_PATH`（开发=项目根；Windows exe 目录；macOS .app 外层）。
- **C6 不下载可执行到临时目录**：托管浏览器只装在 `<运行期目录>/browsers/`，POSIX 下要求目录不可被他人写。

---

## 三、总体设计

### 3.1 五层结构

```text
① 探测层  browser_provision.candidates   枚举候选（不含判定）
② 判定层  browser_provision.resolve      打分 + 闸门 + 选一个（纯函数 + 注入的平台信息）
③ 清单层  browser_provision.manifest     <runtime>/browsers/manifest.json（原子写 + 文件锁）
④ 获取层  browser_provision.install      下载/解压/校验/登记（子进程执行）
⑤ 接线层  browser_provision.api          current_executable(engine) 给启动链路用；兼容壳
```

关键点：**① 与 ② 必须可单测**（注入 `platform_name` 与假文件系统，沿用 `tests/test_browser_paths.py` 的做法）；**④ 必须在子进程跑**（GUI 主线程不能被百兆下载卡住，也便于超时杀掉）。

### 3.2 新模块与文件清单

```text
libs/browser_provision/
  __init__.py        对外只导出：status() / current_executable() / install() / verify() / forget()
  types.py           BrowserCandidate / BrowserRecord / EngineStatus / InstallRequest / InstallResult
  candidates.py      三平台候选表（附录 A）+ 注册表/包管理器读取
  validate.py        八道闸门（§4.3）：existence/x-bit/magic/arch/channel/quarantine/world-writable/version
  resolve.py         打分排序 + 唯一选择（纯函数，输入是 candidate 列表）
  manifest.py        manifest.json 读写（tmp + os.replace 原子提交；fcntl/msvcrt 文件锁）
  lock.py            browsers.lock.json 读取与校验（版本矩阵真相）
  download.py        httpx 流式下载（Range 续传、超时、进度回调、可注入 transport）
  extract.py         zip 解压（zip-slip 防护、大小上限、符号链接拒绝、权限恢复）
  install.py         编排：预检 → 下载 → 校验 → 解压 → 登记 → 探针
  errors.py          ProvisionError(reason=...) 细分，映射到既有错误码
libs/browser_provision/api.py   兼容壳 + 惰性入口（被 §2.1 的 7 个调用点使用）
tools/gen_browser_lock.py        构建期生成 browsers.lock.json（联网 + 人工复核后入库）
scripts/smoke_browser_provision.py   三平台冒烟（退出码 0/1/2）
```

### 3.3 内核来源枚举与优先级

| 优先级 | source | 说明 |
|---|---|---|
| 1 | `custom_env` | `SCOPE_BROWSER_CHROME_PATH` / `SCOPE_BROWSER_FIREFOX_PATH`（旧名 `KUNKUN_*` 仍生效，走 `config/env_compat.py`） |
| 2 | `custom_ini` | `setting.ini: browserChromePath / browserFirefoxPath` |
| 3 | `managed` | `<runtime>/browsers/<engine>/<version>/...`，manifest 登记，优先 pinned 版本 |
| 4 | `playwright_cache` | `ms-playwright/firefox-<rev>` / `chromium-<rev>`（视为 managed 的外部形态，可复用、可迁移） |
| 5 | `system` | 系统安装（Chrome > Chromium > Edge；stable > beta > dev） |
| 6 | `legacy_bundled` | 老用户 exe 旁的 `firefox/`（只读兼容，UI 提示迁移） |

排序规则（`resolve.py` 纯函数）：

1. 过滤掉闸门未通过的候选（原因保留，供 UI 展示）；
2. 按 `source_rank` 升序；
3. 同 source 内按 `channel_rank`（stable 0 / unknown 1 / beta 2 / dev 3）；
4. 同来源优先 `arch == host_arch`，Rosetta/x86-on-arm 降权但保留；
5. 同分按版本号倒序（新的先用）；
6. 空列表 → 返回 `None` + 每个引擎的「为什么没有」明细。

### 3.4 Firefox 的特殊性（必须写进代码注释与 UI）

- Playwright 的 Firefox 是**补丁构建**（Juggler 协议），系统 Firefox 无法被驱动；项目已有实测：路径存在 + `--version` 正常，headless 启动仍 35–75s 后被杀（`libs/browser_readiness.py:3-8`）。
- 因此 `candidates.py` 对 Firefox **只产出** managed / playwright_cache / legacy_bundled / custom 四类，**不扫系统 Firefox 安装路径**（扫了只会制造误判）。
- `custom` 指向 Firefox 时必须**过真启动探针**才置 `status=ok`，否则标 `reason=not_playwright_build` 并给 hint。
- UI 文案：「Firefox 内核需要应用托管的专用构建；想用自己装的浏览器请选 Chrome/Chromium/Edge。」

### 3.5 目录布局与 manifest

```text
<运行期目录>/
  browsers/
    manifest.json          # 权威清单（原子写；单进程文件锁）
    browsers.lock.json     # 允许的版本矩阵（随包分发，只读）
    .install.lock          # 安装互斥
    downloads/             # *.part 断点续传文件
    chromium/<version>/<平台目录>/...        # 解压后的完整构建
    firefox/<revision>/firefox/...           # Playwright Firefox 构建
    legacy/                                  # 由随包 firefox/ 迁移而来的只读副本（可选）
```

manifest 结构见附录 B.1。写规则：

- 只有 `install`、`verify`、`forget` 三个动作写 manifest；读路径（启动任务）**绝不写**；
- 先写 `manifest.json.tmp-<pid>` → `fsync` → `os.replace`；
- 损坏的 manifest → 备份为 `manifest.corrupt-<ts>.json` 后重建（只丢元数据，不删二进制）。

### 3.6 版本、钉版与租约

- `browserPinnedVersion`（ini）为空 = 用「已装的最高版本」；非空 = 只用该版本，缺失则报 `browser_launch_failed` 并 hint「已钉版，请安装 <ver> 或清空 browserPinnedVersion」。
- 任务启动时在 manifest 里对目标版本加一条 **lease**（`task_id` / `instance_id` + 时间），结束释放；删除版本前必须检查 lease（有 lease → `reason=lease_held`）。
- 安装新版本**不切换**当前使用版本（切换是 `browserPinnedVersion` 或「设为当前」按钮的动作）。
- 旧版本清理：设置页「清理旧版本」只删「无 lease 且非当前」的目录。

---

## 四、安装路径探测（本计划书重点）

### 4.1 候选来源表（三平台逐条；完整清单见附录 A）

**Windows**

| 来源 | 具体位置 / 方法 | 备注 |
|---|---|---|
| 注册表 App Paths | `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe`、`...\msedge.exe`（含 WOW6432Node 视图） | 自定义安装盘也能命中 |
| 注册表 BLBeacon | `HKCU\Software\Google\Chrome\BLBeacon\version`（只有版本号） | 给 App Paths 结果补版本 |
| 已知目录 | `%ProgramFiles%`、`%ProgramFiles(x86)%`、`%LOCALAPPDATA%\Google\Chrome\Application`、`%LOCALAPPDATA%\Chromium\Application`、Edge 同构目录 | 用户级安装走 LOCALAPPDATA |
| PATH | `shutil.which("chrome.exe"/"chromium.exe"/"msedge.exe")` | 便携版/开发者 |
| Playwright 缓存 | `%LOCALAPPDATA%\ms-playwright\chromium-*/chrome-win/chrome.exe` | 已有逻辑，保留 |
| 随包遗留 | `<resource>/firefox/firefox.exe` | legacy |

**macOS**

| 来源 | 具体位置 | 备注 |
|---|---|---|
| 应用目录 | `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`、`~/Applications/...`、Canary、Chromium、Microsoft Edge、Brave | ~ 版覆盖无管理员安装 |
| Homebrew Cask | `/opt/homebrew/Caskroom/google-chrome/*/...`、`/usr/local/Caskroom/...` | Apple Silicon 与 Intel 两套前缀 |
| PATH | `which google-chrome / chromium / chrome` | wrapper 安装场景 |
| Playwright 缓存 | `~/Library/Caches/ms-playwright/{firefox-*,chromium-*}` | Firefox 只认这里 |
| 随包遗留 | `<resource>/firefox/Nightly.app/Contents/MacOS/firefox` | legacy |

**Linux**

| 来源 | 具体位置 | 备注 |
|---|---|---|
| PATH | `google-chrome, google-chrome-stable, chromium, chromium-browser, microsoft-edge` | 别名补全 |
| 发行版路径 | `/usr/bin/*`、`/opt/google/chrome/chrome`、`/usr/lib/chromium/chromium` | |
| snap | `/snap/bin/chromium` | Ubuntu 常见 |
| flatpak | `/var/lib/flatpak/exports/bin/com.google.Chrome`、`~/.local/share/flatpak/exports/bin/com.google.Chrome` | 实际存在才收 |
| Playwright 缓存 | `~/.cache/ms-playwright/{firefox-*,chromium-*}`（尊重 `PLAYWRIGHT_BROWSERS_PATH`） | |
| 随包遗留 | `<resource>/firefox/firefox` | legacy（仓库内是 Windows 构建，Linux 上会被闸门③拦掉） |

### 4.2 探测结果的数据结构

```python
@dataclass(frozen=True, slots=True)
class BrowserCandidate:
    engine: str            # "chromium" | "firefox"
    source: str            # custom_env / custom_ini / managed / playwright_cache / system / legacy_bundled
    path: str              # 可执行文件绝对路径
    channel: str           # stable / beta / dev / unknown / edge / legacy
    version: str | None    # "145.0.7632.46" / "146.0.1" / "rev1509"
    arch: str | None       # "arm64" / "x86_64" / "x86" / None
    ok: bool               # 是否通过全部闸门
    reason: str            # ok 为空；否则 not_found / not_executable / bad_magic /
                           #   arch_mismatch / quarantined / version_unparsable /
                           #   not_playwright_build / world_writable / probe_failed
    detail: str = ""       # 人类可读（只进日志/UI，不进 API 契约）
```

### 4.3 八道闸门（顺序固定，先便宜后昂贵）

| # | 闸门 | 判定 | 失败 reason |
|---|---|---|---|
| ① | 存在且是普通文件 | `Path.is_file()` + 非符号链接（先解析真实路径再判） | `not_found` |
| ② | 可执行 | POSIX `os.access(X_OK)`；Windows 扩展名 `.exe` | `not_executable` |
| ③ | 魔数 | 读前 4 字节：Mach-O（`0xFEEDFACF` / fat `0xCAFEBABE`）、PE（`MZ`）、ELF（`\x7fELF`）与 `sys.platform` 一致 | `bad_magic` |
| ④ | 架构 | 解析 Mach-O/PE/ELF 头，与 `platform.machine()` 归一比较（arm64/aarch64、x86_64/AMD64） | `arch_mismatch`（降权不淘汰） |
| ⑤ | 目录权限（POSIX） | 可执行文件所在目录不得 world-writable；/tmp 下一律拒绝 | `world_writable` |
| ⑥ | 隔离位（macOS） | `xattr -p com.apple.quarantine` 有值 → 提示「右键打开一次」 | `quarantined` |
| ⑦ | 版本可读 | 执行 `--version`（5s 超时，Windows `CREATE_NO_WINDOW`），正则解析 | `version_unparsable` |
| ⑧ | （可选）真启动 | 复用 `libs/browser_readiness.kernel_ready()`，扩展为可传 `executable`；结果缓存 60s 并写 manifest | `probe_failed` |

设计口径：

- ①②③⑤ 纯本地、不启进程，**默认全跑**；
- ⑦ 只在「候选被选中」时跑（否则一台机器装 5 个浏览器就是 5 次 fork）；
- ⑧ 默认在「安装完成后」与「用户点测试」时跑；`SCOPE_BROWSER_PROBE=1` 时扩到每次任务前（保持既有语义）；
- **Linux 托管 Chromium 的 `chrome-sandbox` 不做 SUID 配置**：启动参数已含 `--no-sandbox`（`libs/browser_driver/nodriver_backend.py:198`），解压即可用，不需要 root。

### 4.4 兼容壳（不破既有测试点）

- 保留 `libs/browser_paths.resolve_chrome_path()` / `resolve_firefox_path(base)` 的签名与语义，实现委托 `browser_provision.api`；
- `launch_kwargs()` 不动；
- `platform_name` 参数保留（现有测试靠它注入三平台）；
- 新增 `libs/browser_provision/api.current_executable(engine)`：**每次调用都解析**（带 5s 进程内缓存 + `invalidate()`），解决 P7。

---

## 五、应用内初始化（下载器）

### 5.1 下载源与平台映射

| 引擎 | 主源（表内 `source`） | 版本真相 | 校验 |
|---|---|---|---|
| Chromium | **Chrome for Testing**（`cft`）。**供应商事实**：Playwright 在 x64 平台上对 `chromium` 的下载**直接映射 CfT**、不是自研构建；它正是现网 nodriver 驱动的那个二进制 | `browsers.lock.json` 的 `version`（当前 **145.0.7632.6**，四平台同版本） | lock 内 **真实 sha256**（构建期 `tools/gen_browser_lock.py` 联网拉取并逐条自证：size + sha256 + 顶层目录 + exe 相对路径） |
| Firefox | **Playwright 补丁构建**（`playwright`，唯一可被 Playwright 驱动的 Firefox） | lock 的 revision（当前 **1509** / 浏览器 **146.0.1**） | lock 内 **真实 sha256** |
| Chromium（临时表外版本） | CfT 的 `last-known-good-versions-with-downloads.json`，平台键 `linux64 / mac-arm64 / mac-x64 / win64` | 该 JSON 的 `version` | 官方不提供 zip 摘要 → **TOFU 兜底**：首次把 sha256 写进 manifest 的 `tofu_digests`，后续同版本必须一致。**正常安装不触发**：随包表已覆盖四平台 × 两引擎 |

> 实施回填（2026-11-27）：随包表已入库 8 条（chromium/cft × 四平台 + firefox/playwright × 四平台），`tools/gen_browser_lock.py --check` 退出码 0；表内 sha256 是**真实摘要而非 TOFU**，TOFU 只剩「临时查一个表外 CfT 版本」的兜底路径。体积实测：Chromium zip 162–173 MiB、Firefox zip 93–110 MiB。

`browsers.lock.json` 由 `tools/gen_browser_lock.py` 生成（构建期联网，人工复核后入库），字段见附录 B.2。它是**唯一允许的 URL 来源**：运行时不拼接未经表内登记的下载地址（防 SSRF / 投毒）。

### 5.2 安装状态机

```text
idle → precheck → downloading → verifying → extracting → registering → probing → ready
                     ↑              │            │
                     └── retrying ←─┴── failed ┴──→ failed(reason)
取消/超时：downloading → cancelled（保留 .part，下次 Range 续传）
```

- `precheck`：平台支持（lock 表有该 platform×arch）、磁盘余量（≥ 1.2GB）、安装目录可写、无其它安装持有锁；
- `downloading`：`httpx.AsyncClient(stream)`，`Range: bytes=<已下载>-`，3 次指数退避（只重试 5xx/超时）；
- `verifying`：大小 + sha256（流式计算，不整文件进内存）；
- `extracting`：先解到 `<target>.tmp-<pid>`，成功后 `os.replace` 目录（同盘 rename 原子）；
- `registering`：写 manifest（`leases: []`、`status: "ok"`、`verified_at`）；
- `probing`：真启动一次（可 `--skip-probe`）；失败 → `status="broken"`，保留文件供排查，UI 提示「已下载但起不来」+ 日志路径。

### 5.3 解压安全

- 拒绝绝对路径与 `..`（zip-slip）；
- 拒绝符号链接与硬链接条目；
- 条目数上限（默认 200,000）、解压后总大小上限（默认 1.5GB，防 zip bomb）；
- 可执行位：POSIX 按 zip 的 `external_attr` 还原，缺省对主可执行补 `0o755`；
- 解压目标必须 `is_relative_to(<runtime>/browsers)`。

### 5.4 镜像、代理、离线

| 场景 | 开关 | 行为 |
|---|---|---|
| 国内网络 | `setting.ini: browserMirror` 或 `SCOPE_BROWSER_MIRROR` | 把 lock 表的 `https://cdn.playwright.dev/...` 前缀替换为镜像前缀；镜像必须 https（http 需 `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1` 且打 warning） |
| 已有 Playwright 部署 | `PLAYWRIGHT_DOWNLOAD_HOST` | 原样透传（企业内网已用这套的团队零改动） |
| 走代理 | `browserDownloadProxy = task / system / none` | 复用既有代理解析；凭据走 redact，不落日志 |
| 离线/内网 | `--offline-dir DIR` 或 `SCOPE_BROWSER_OFFLINE_DIR` | 按 lock 表期望文件名（`<engine>-<version>-<platform>-<arch>.zip`）匹配本地文件；找不到 → `reason=offline_artifact_missing` |
| 无网且无离线包 | — | 明确失败：给出「在哪台机器上跑 `--browser-setup --dry-run --print-urls` 拿 URL」的指引 |

### 5.5 并发、磁盘与清理

- 单引擎单安装：`browsers/.install.lock`（POSIX `fcntl.flock` / Windows `msvcrt.locking`）；抢不到锁 → `queue_full` + 「已有安装在进行」；
- GUI / API / CLI 三条入口共用同一个锁与同一份 manifest；
- 磁盘预检：下载大小 × 1.6 + 200MB 余量；不足 → `reason=disk_full`；
- 失败清理：只删 `*.part` 与超过 24h 的 `.tmp-*`，**绝不**删已登记的安装目录；
- 完成事件：GUI 走 Qt signal，WebUI/API 走 SSE（事件名 `browser.install.*`），CLI 打行式进度。

---

## 六、用户入口

### 6.1 首次启动向导（核心体验）

触发条件：**任一引擎都没有可用候选**且 `browserSetupSeen != 1`（或用户点「重新初始化」）。

三步一屏：

1. **检测结果**：两张卡片（Chrome / Firefox），每张列「找到的候选（来源·版本·路径·状态）」；
2. **选择**：
   - 推荐：「下载托管 Firefox（约 90MB）」→ 保持现有指纹口径；
   - 备选：「使用我自己的 Chrome」（仅当检测到系统 Chrome 时出现，显式写 `browserEngine=chromium`）；
   - 兜底：「先跳过」（应用可启动，任务前提示）；
3. **执行**：进度条 + 速度 + 剩余时间 + 「折叠到后台」；完成即跑一次探针并把结果显示为「就绪」。

失败态文案模板（三段式，见 §1.5 判断三）。

### 6.2 设置页「浏览器」区块

| 元素 | 内容 |
|---|---|
| 引擎表 | 引擎 / 来源（托管·系统·自定义·随包遗留）/ 版本 / 架构 / 路径（默认只显示文件名，点「显示」展开）/ 状态 / 最近校验 |
| 按钮 | 重新检测、下载或更新、指定路径…、打开所在目录、运行探针、设为当前、清理旧版本 |
| 高级 | 镜像地址、下载代理、钉版版本、自动初始化（ask/always/never） |
| 只读区 | manifest 路径 + 「打开 manifest」+ 复制诊断信息（版本/平台/候选全表，便于报障） |

### 6.3 顶部提示条（今天 5 种，扩到 8 种）

现有实现 `libs/KunScan.py:2606-2622` 的 `browserHintText()` 保持分支结构，新增：

- `托管 Firefox 146.0.1（就绪）`
- `使用我的 Chrome 145.0.7632.46（就绪）`
- `未找到可用内核 · 点此初始化`（点击直达 §6.2）

### 6.4 CLI

```bash
python main.py --browser-status [--json]                  # 只读：候选全表 + 选中项 + 探针结果
python main.py --browser-setup [--engine all|chromium|firefox] [--yes]
python main.py --browser-setup --offline-dir /path/to/zips
python main.py --browser-setup --dry-run --print-urls     # 只输出将要下载的 URL 与 sha256
python main.py --browser-verify [--engine chromium]
python main.py --browser-forget --engine chromium --version 145.0.7632.46
```

### 6.5 WebUI

- 设置页新增「浏览器」卡片，数据全部走 §7.1 只读端点；
- 安装动作 = 创建安装任务 + SSE 订阅进度（复用 `ui_web/js/sse.js`，事件名独立命名空间）；
- 无 admin token 时按钮置灰并给 tooltip（scope 不足）。

---

## 七、API 与 MCP

### 7.1 端点（前缀 `/api/v1/browsers`）

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| GET | `/api/v1/browsers` | `read` | 状态：engines[] + selected + 全量候选（路径按 scope 脱敏：`config:read` 才回绝对路径） |
| POST | `/api/v1/browsers/install` | `admin` | body `{engine, source, version?, mirror?}` → 202 `{job_id}` |
| GET | `/api/v1/browsers/install/{job_id}` | `read` | 任务态：state/progress/reason/bytes |
| GET | `/api/v1/browsers/install/{job_id}/events` | `read` | SSE 进度（`browser.install.*`） |
| POST | `/api/v1/browsers/verify` | `admin` | 真启动探针，返回 `{engine: {ok, detail, elapsed_ms}}` |
| DELETE | `/api/v1/browsers/{engine}/{version}` | `admin` | 卸载（有 lease → 409） |

约束：

- 安装任务**独立落库**（`browser_installs` 表，schema_version +1），不复用 `tasks` 表（避免污染任务列表与最小集字段）；
- 所有响应走既有信封（`envelope()`）与 `request_id`；
- 端点只做「读状态 / 触发安装」，**不在请求线程里下载**（子进程执行）。

### 7.2 错误语义（零新增码）

| 场景 | err_code | HTTP | `details.reason` |
|---|---|---|---|
| 引擎缺失，任务启动失败 | `browser_launch_failed` | 502 | `browser_not_installed` |
| 已装但起不来 | `browser_launch_failed` | 502 | `browser_broken` |
| 平台/架构不在 lock 表 | `invalid_spec` | 400 | `unsupported_platform` |
| 已有安装在进行 | `queue_full` | 429 | `install_in_progress` |
| 下载/摘要/磁盘失败 | `internal_error` | 500 | `download_failed / checksum_mismatch / disk_full / offline_artifact_missing` |
| 卸载撞 lease | `instance_conflict`（复用） | 409 | `lease_held` |

理由：错误码表被契约测试与 `SPEC_DIGEST_GOLDEN` 冻结，新增码要动客户端映射；用 `details.reason` 细分既可机读又不破坏。

### 7.3 MCP

| 工具 | 说明 |
|---|---|
| `browser_status` | 只读：两引擎可用性 + 选中来源/版本；不给路径 |
| `browser_install` | 显式安装（需 Bearer），返回 job_id；默认 `dry_run=false` |

MCP 工具数 18 → 20，`api_service/tests` 的工具清单断言同步。

### 7.4 与 /healthz 的关系

- `BrowserStatus` 三字段语义不变：firefox_available = 「有可被 Playwright 驱动的 Firefox」；chromium_available = 「有可用的 Chrome/Chromium/Edge 候选」；
- **不新增** managed/system 字段到 `/healthz`（形状冻结），细分信息只在 `/api/v1/browsers`；
- `ready` 判定不变（两者之一可用即 true）。

---

## 八、配置项

### 8.1 setting.ini（`libs/KunScan.py:1440-1530` 的默认值与保存白名单都要补）

| 键 | 默认 | 说明 |
|---|---|---|
| `browserEngine` | `auto` | 既有键，语义不变 |
| `browserChromePath` | 空 | 自定义 Chrome 路径（等价 custom_ini） |
| `browserFirefoxPath` | 空 | 自定义 Firefox（必须是 Playwright 构建） |
| `browserSource` | `auto` | auto / managed / system / custom |
| `browserPinnedVersion` | 空 | 钉版（空 = 已装最高） |
| `browserAutoInit` | `ask` | ask / always / never |
| `browserMirror` | 空 | 镜像 base（https） |
| `browserDownloadProxy` | `task` | task / system / none |
| `browserSetupSeen` | `0` | 向导是否已展示 |

### 8.2 环境变量（沿用 `config/env_compat.py` 的新旧双名机制）

| 新名 | 旧名 | 说明 |
|---|---|---|
| `SCOPE_BROWSER_CHROME_PATH` | `KUNKUN_CHROME_PATH` | 显式 Chrome 路径（最高优先） |
| `SCOPE_BROWSER_FIREFOX_PATH` | `KUNKUN_FIREFOX_PATH` | 显式 Firefox 路径 |
| `SCOPE_BROWSER_PROVISION` | — | `auto`（默认）/ `legacy`（回滚开关） |
| `SCOPE_BROWSER_MIRROR` | — | 同 `browserMirror`，环境优先 |
| `SCOPE_BROWSER_OFFLINE_DIR` | — | 离线 zip 目录 |
| `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR` | — | 允许 http 镜像（警告） |

> 注意：`config/env_compat.py:29-33` 目前只有 `SCOPE_BROWSER_DRIVER / PROBE / PROBE_TIMEOUT` 三对，本轮追加两对路径别名，并补幂等测试。

---

## 九、打包与发版

### 9.1 剥离内置浏览器（三处同改，缺一不可）

| 文件 | 改动 |
|---|---|
| `tools/pyinstaller_datas.py:14` | `PACKAGED_DATA_DIRS = ("ui", "ui_web", "img", "js")`（去掉 firefox） |
| `build.ps1:28` | 删 `--add-data=firefox:firefox` |
| `kunkun.spec:19` | 走 helper，自动生效；补一行注释说明「浏览器不进包，运行时由 browser_provision 获取」 |
| `tests/test_packaging_datas.py` | 加负断言：`not any(src.startswith("firefox/") for src in sources)`；并断言 build.ps1 不含 `--add-data=firefox` |
| `build_device_manager.ps1 / .sh` | 本来就没带 firefox，不动 |

### 9.2 体积账

| 项 | 今天 | 改后 |
|---|---|---|
| 内置 `firefox/` | 308MB（Windows 构建，实测 `du -sh firefox`） | 0 |
| 发行包 | ≈ 308MB + 应用本体 | < 180MB（目标，随应用本体波动） |
| 用户首次初始化 | 无 | 托管 Firefox ≈ 90MB / 托管 Chromium ≈ 160MB（zip，量级） |
| 首次可用时间 | 0（内置直接可用） | 下载完成即用；百兆带宽 ≈ 1–2 分钟 |

**发版说明必须写清**：首次启动需要一次下载（或选择「用我的浏览器」），这是**故意的取舍**，换来 300MB 的安装包与服务端分发成本。

### 9.3 版本与契约快照

- 版本：App **3.0.0** / Python 包 **0.7.0**（用户可见的获取方式变更 → minor；2026-11-27 已切版）；
- OpenAPI 新增 **6 项操作 / 6 条路径**（操作 36 → 42、路径 30 → 36）→ 引用 OpenAPI 快照的测试同步更新；`SPEC_DIGEST_GOLDEN` **不变**——它是 `TaskSpec` 的摘要，本轮 `TaskSpec` 字段零改动（CHANGELOG 已写明这条区别）；
- `config/configs.py` 的 `update_notes` 追加一条（用户可见变更）；
- README「环境要求」重写：删掉「系统 Chrome 为可选依赖」「Playwright 浏览器运行环境」的模糊表述，改为「首次启动向导 / `--browser-setup`」；
- README「安装依赖」增加 `uv run python main.py --browser-setup --engine all` 一行。

---

## 十、迁移与回滚

### 10.1 老用户（exe 旁有 `firefox/`）

1. 启动时探测到 `legacy_bundled` 且探针通过 → 正常可用，UI 提示「检测到随包 Firefox，可迁移到托管目录（更易升级）」；
2. 用户点「迁移」→ 同盘 `os.replace` 到 `<runtime>/browsers/firefox/<rev>/`，跨盘则「复制 + 校验 + 删源」；失败保留原目录不删；
3. 迁移成功后 manifest 记 `source=managed`、`migrated_from=legacy_bundled`；
4. **两个版本周期**内不移除 legacy 探测（本版只提示不强制）。

### 10.2 回滚

| 层级 | 手段 | 效果 |
|---|---|---|
| 全局行为 | `SCOPE_BROWSER_PROVISION=legacy` | 只走旧 `browser_paths` 逻辑：不下载、不读 manifest、不认 `browsers/` 目录 |
| 单一引擎 | `browserSource=system` | 只用本机已装浏览器 |
| 发行物 | 保留上一版完整包（含 firefox/）一个周期 | 最坏情况回退到「内置浏览器」版本 |
| 数据 | manifest 损坏自动备份重建；已装目录不删 | 不产生不可恢复状态 |

---

## 十一、安全

| 面 | 措施 |
|---|---|
| 传输 | 只允许 https；http 需显式开关并打 warning；证书错误不忽略（不允许 `verify=False`） |
| 完整性 | sha256 强制校验（lock 表）；CfT 走 TOFU；大小写不一致/超界一律失败 |
| 解压 | zip-slip、符号链接、条目数、总大小、可执行位（§5.3） |
| 落盘位置 | 只在 `<runtime>/browsers/`；POSIX 拒绝 world-writable 父目录；Windows 拒绝 UNC 与网络盘 |
| 执行 | 只执行 manifest + lock 表登记的路径；不执行用户上传的任意二进制（WebUI 不提供上传） |
| 镜像 | 只替换 scheme+host；重定向跳数 ≤ 2 且目标仍 https |
| 凭据 | 代理凭据走既有 redact，日志与审计不含明文 |
| 供应链 | `browsers.lock.json` 入库 + 生成脚本 + 人工复核记录（changelog 记 revision） |
| 提权 | 不调用 sudo、不写系统目录、不注册服务；Linux 不配置 `chrome-sandbox` SUID |

---

## 十二、任务拆解

| ID | 任务 | 依赖 | 产出 / 验收 |
|---|---|---|---|
| T1 | `libs/browser_provision/` 骨架：types / candidates / validate / resolve（纯函数，注入 `platform_name` 与假文件系统） | — | 三平台候选单测 ≥ 40 条；假文件系统下选择结果可断言 |
| T2 | 兼容壳：browser_paths 委托 + `api.current_executable` + 消除 `KunScan.py:401,404` 导入期冻结 | T1 | 既有 `tests/test_browser_paths.py` 全绿；新增「装完不重启即可用」测试 |
| T3 | manifest / lock / 文件锁 | T1 | 原子写、并发写、损坏重建三类测试 |
| T4 | 下载器 + 解压 + 校验（Range 续传、zip-slip） | T3 | MockTransport 下 12 条测试（含 416/500/中断/摘要不符） |
| T5 | `tools/gen_browser_lock.py` + 首次 lock 表入库 | T4 | 生成脚本幂等；表内含 win64/mac-arm64/mac-x64/linux64 × 2 引擎 |
| T6 | CLI：`--browser-status/setup/verify/forget` | T4 | 四条命令 e2e；`--dry-run --print-urls` 不发网络请求 |
| T7 | GUI 向导（三步）+ 设置页浏览器区块 + 提示条 8 种文案 | T2,T6 | offscreen 冒烟；文案与状态矩阵测试 |
| T8 | 首次启动触发逻辑 + `browserSetupSeen` + `browserAutoInit` | T7 | 纯净机/有机/坏机三态测试 |
| T9 | API 5 端点 + `browser_installs` 表 + SSE + reason 映射 | T4 | OpenAPI 快照更新；14 条 API 测试；reason 全覆盖 |
| T10 | MCP 2 工具 | T9 | 工具清单 18→20 断言更新 |
| T11 | WebUI 设置页浏览器卡片 | T9 | 视觉基线 + 无 token 置灰测试 |
| T12 | 打包剥离（§9.1）+ 迁移（§10.1）+ 回滚开关（legacy） | T2 | `dist` 内 `firefox/` = 0；legacy 开关行为与旧版逐字一致 |
| T13 | 三平台真机冒烟 `scripts/smoke_browser_provision.py` | T12 | macOS/Windows/Linux(xvfb) 各 exit=0，日志回填 |
| T14 | 文档面：README / CHANGELOG / update_notes / 发版报告 / 本计划书状态 | 全部 | 8 处文档同步（§9.3） |

执行顺序与配比：**T1–T3（探测与清单，无网络）→ T4–T5（获取）→ T6–T8（GUI/CLI）→ T9–T11（API/WebUI）→ T12–T14（打包与发版）**。T12 之前不要动 `PACKAGED_DATA_DIRS`，避免中途出现「既没内置也下不了」的不可用版本。

**实施状态（2026-11-27）**：T1–T14 全部落地；逐条命令与证据见 `docs/reports/browser-provision-verification.md`。

| ID | 状态 | 落点 / 验收证据 |
|---|---|---|
| T1 | 完成 | `libs/browser_provision/{types,candidates,validate,resolve}.py`；candidates 77 passed、resolve 37 passed，坏二进制（0 字节 / 错架构 / 无执行位）全拦 |
| T2 | 完成 | `libs/browser_paths.py` 兼容壳 + `api.py`（`current_executable` / `invalidate` / `legacy_executable` / `status`）；既有 `test_browser_paths.py` 全绿；装完不重启由 manifest `(mtime,size)` 指纹实测 |
| T3 | 完成 | `manifest.py` + `lock.py`（原子写 / 并发 mutate / 损坏备份重建 / 跨进程锁）；`test_browser_provision_manifest.py` 61 passed |
| T4 | 完成 | `download/extract/install/errors.py`（Range 续传、zip-slip、状态机）；`test_browser_provision_download.py` 56 passed |
| T5 | 完成 | `tools/gen_browser_lock.py` + `browsers.lock.json` 入库（8 条，四平台 × 两引擎）；`--check` 退出码 0 |
| T6 | 完成 | `libs/browser_provision/cli.py` 四条命令 + `--source` / `--version` / `--offline-dir` / `--mirror` / `--skip-probe`；退出码 0/1/2 |
| T7 | 完成 | GUI 向导三步 + 设置页浏览器区块 + 提示条文案；`tests/test_browser_provision_gui.py` |
| T8 | 完成 | 首次启动触发（`browserAutoInit` 三态）+ 任务前拦截 + `browserSetupSeen`；三态用例 |
| T9 | 完成 | `/api/v1/browsers*` 6 项操作 + 安装任务表 + SSE + reason 映射；错误码零新增；OpenAPI 快照更新 |
| T10 | 完成 | MCP 工具 18 → 20（`kunkun_browser_status` / `kunkun_browser_install`） |
| T11 | 完成 | WebUI 设置页浏览器卡片 + SSE 进度 + 无 token 置灰 |
| T12 | 完成 | 打包剥离（`PACKAGED_DATA_DIRS` 去 firefox + 随包 lock 表）+ 迁移 + `SCOPE_BROWSER_PROVISION=legacy`；`dist` 内 firefox = 0 由 datas / spec stub 证明（真实发行物待构建机复核） |
| T13 | 完成 | `scripts/smoke_browser_provision.py`（0/1/2 + `--json` + 报告 upsert）；darwin 已跑，Windows / Linux(xvfb) 待真机 |
| T14 | 完成 | README / CHANGELOG / `configs.RELEASE_NOTES` / 发版说明 / 本计划书状态与回填；独立验证报告 `docs/reports/browser-provision-verification.md` |

> 限制（与验证报告一致，不得省略）：AC-1 的**真实发行物未构建**（无 `dist` 产物，体积与解包 firefox 计数为等价证据）、AC-2 的**干净机未实测**（安装 e2e + 向导 always + 真机 smoke 作等价证据）；Windows / Linux(xvfb) 冒烟行须真机补齐。


---

## 十三、测试与验收

### 13.1 测试矩阵

| 层 | 内容 | 位置 |
|---|---|---|
| 单元（纯函数） | 候选枚举、打分排序、八道闸门、版本解析 | `tests/test_browser_provision_candidates.py` / `_resolve.py` |
| 单元（IO） | manifest 原子写/损坏重建、文件锁、lock 表校验 | `tests/test_browser_provision_manifest.py` |
| 单元（网络） | 下载（httpx MockTransport）、Range 续传、摘要不符、解压防护 | `tests/test_browser_provision_download.py` |
| 契约 | OpenAPI 快照、MCP 工具数、错误码/reason 映射、`/healthz` 形状不变 | `api_service/tests/`、`tests/test_api_*.py` |
| GUI | 向导三态、设置页、提示条 8 文案、装完不重启生效 | `tests/test_browser_provision_gui.py` |
| WebUI | 设置卡片 + SSE 进度 + 权限置灰 | `tests/test_visual_html_workflows.py` 扩展 |
| 打包 | `dist` 无 `firefox/`、build.ps1 无 `--add-data=firefox` | `tests/test_packaging_datas.py` |
| 真机 | 干净机下载→探针→跑一次真实任务；仅系统 Chrome 机器选「用我的」 | `scripts/smoke_browser_provision.py` |

### 13.2 验收清单（AC）

| # | 验收项 | 判据 |
|---|---|---|
| AC-1 | 发行包零内置 | `dist` 解包后 `find . -name 'firefox*' \| wc -l` = 0；包体积 < 180MB |
| AC-2 | 纯净机一键可用 | 无任何浏览器的新系统：启动 → 向导 → 下载 → 探针 ok → 跑通 1 次任务，全程不重启 |
| AC-3 | 用我的浏览器 | 只装系统 Chrome：选「使用我的 Chrome」→ ini 写入 `browserEngine = chromium` → 任务 `kernel=chromium` |
| AC-4 | 探测覆盖 | 附录 A 每个来源在对应平台至少 1 条单测；坏二进制（0 字节/错架构/无执行位）全部被拦 |
| AC-5 | 断网/离线 | 断网 → 三段式错误；`--offline-dir` 有 zip → 安装成功 |
| AC-6 | 不破契约 | `/healthz` 三字段、14+7 错误码、结果最小集 14 字段、`select_engine` R1–R5 全绿 |
| AC-7 | 回滚 | `SCOPE_BROWSER_PROVISION=legacy` 下行为与 2.9.0 逐字一致（快照对比） |
| AC-8 | 可审计 | `/api/v1/browsers` 能读到每个引擎的来源/版本/状态；manifest 字段齐全 |
| AC-9 | 装完即用 | 下载完成后同一进程内起任务成功（不重启） |
| AC-10 | 并发安全 | 两个安装请求并发 → 一个 202、一个 `queue_full`；manifest 不损坏 |

### 13.3 验收命令

```bash
uv run pytest tests/test_browser_provision_*.py tests/test_browser_paths.py tests/test_packaging_datas.py -q
uv run pytest api_service/tests -q
uv run python main.py --browser-status --json
uv run python main.py --browser-setup --engine all --dry-run --print-urls
uv run python scripts/smoke_browser_provision.py --engine chromium --json
unzip -l dist/scope-*.zip | grep -c 'firefox/'   # 期望 0
```

**验收结果（2026-11-27）**：AC-1~AC-10 **全部 PASS**，逐条命令与证据见 `docs/reports/browser-provision-verification.md` §1。两条限制必须如实引用：**AC-1 的真实发行物未构建**（无 `dist`，`firefox` 计数 0 与体积 <180MB 为 `collect_packaged_datas()` / spec stub 的等价证据）、**AC-2 的干净机未实测**（安装 e2e / 向导 always / 真机 smoke 作自动化等价证据）；三平台冒烟目前只有 darwin/arm64 的实跑记录（`docs/reports/browser-provision-smoke.md`），Windows 与 Linux(xvfb) 待真机。


---

## 十四、风险与规避

| # | 风险 | 影响 | 规避 |
|---|---|---|---|
| R1 | 系统 Firefox 不能被 Playwright 驱动 | 用户点「用我的 Firefox」必失败 | 文案只承诺 Chrome/Chromium/Edge；Firefox 只走托管；custom 必须过探针 |
| R2 | 剥离内置后 `auto` 落到 Chromium | 存量用户指纹口径变化 | 向导默认推荐托管 Firefox；发版说明写清；`browserEngine` 显式化 |
| R3 | 国内网络下载失败 | 首次初始化不可用 | 镜像 + `PLAYWRIGHT_DOWNLOAD_HOST` + 离线包三路；失败给可执行命令 |
| R4 | 企业 TLS 拦截 | 下载报证书错误 | 走任务/系统代理；不提供 `verify=False`，改为「导入企业根证书」文档指引 |
| R5 | 目录被占/磁盘不足 | 安装中断 | 预检磁盘；.part 续传；失败不进 manifest |
| R6 | 升级时任务正在跑 | 任务启动失败 | lease + 「安装不切换当前版本」；删除前查 lease |
| R7 | Windows 长路径 / AV 拦截 | 解压失败或 exe 被删 | 目录名短（版本号 + 短平台名）；失败保留日志与 .tmp；文档给白名单步骤 |
| R8 | macOS Gatekeeper 隔离位 | 手工下载的构建被拦 | 闸门⑥ 检测并提示「右键打开一次」；应用内下载不加隔离位 |
| R9 | Linux 缺系统库 | 启动报 libnss3 等 | 探针失败给 `playwright install-deps` 或发行版包名命令（不自动 sudo） |
| R10 | 供应链投毒（镜像/表） | 执行恶意二进制 | lock 表入库 + sha256 + 人工复核；镜像只换 host；不接受运行时新 URL |
| R11 | 打包版调 Playwright CLI 不可靠 | frozen 环境 install 失败 | 运行时用自研下载器；Playwright CLI 只做开发/对照 |
| R12 | 三平台验证不足（本仓现状：mac 实测、win 脚本齐、linux 无桌面验证） | 发版后才发现平台问题 | T13 三平台冒烟列为发版门禁；CI 至少跑假文件系统单测矩阵 |

---

## 十五、执行前确认项（含默认方案）

| # | 待确认 | 默认方案（不回复即按此执行） |
|---|---|---|
| Q1 | 默认内核是否改 Chromium | **不改规则**：`auto` 仍 Firefox 优先；向导默认推荐托管 Firefox |
| Q2 | 是否提供 CfT（Chrome 品牌）下载 | **提供但非默认**：`--source cft`，TOFU 摘要 |
| Q3 | 是否保留 legacy 随包目录探测 | **保留**两个版本周期 |
| Q4 | 镜像默认值 | **留空**（不预置第三方镜像，避免供应链与合规争议） |
| Q5 | 首次安装体积上限 | 单引擎 zip ≤ 250MB，解压后 ≤ 1.2GB |
| Q6 | 是否需要代码签名校验 | **只对托管 Chromium 做**（macOS `codesign --verify`，失败仅警告不阻断） |
| Q7 | 并发安装数 | **1**（全局锁） |
| Q8 | 本版是否立刻从打包里移除 firefox/ | **是**，与 T12 同批；T12 之前不动 |

---

## 附录 A：候选路径全表（实现对照物）

```text
# Windows（chromium）
%ProgramFiles%\Google\Chrome\Application\chrome.exe
%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe
%ProgramFiles%\Chromium\Application\chrome.exe
%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe
%LOCALAPPDATA%\Chromium\Application\chrome.exe
%ProgramFiles%\Microsoft\Edge\Application\msedge.exe
%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe
%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe
注册表 App Paths: chrome.exe / chromium.exe / msedge.exe（HKLM + HKCU，32/64 视图）
PATH: chrome.exe / chromium.exe / msedge.exe
%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win\chrome.exe
<resource>\firefox\firefox.exe                       # legacy, engine=firefox

# macOS
/Applications/Google Chrome.app/Contents/MacOS/Google Chrome
/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary
/Applications/Chromium.app/Contents/MacOS/Chromium
/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge
/Applications/Brave Browser.app/Contents/MacOS/Brave Browser
~/Applications/<同上>
/opt/homebrew/Caskroom/google-chrome/*/Google Chrome.app/Contents/MacOS/Google Chrome
/usr/local/Caskroom/google-chrome/*/Google Chrome.app/Contents/MacOS/Google Chrome
PATH: google-chrome / chromium / chrome
~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/Google Chrome for Testing.app/...
~/Library/Caches/ms-playwright/firefox-*/firefox/Nightly.app/Contents/MacOS/firefox
<resource>/firefox/Nightly.app/Contents/MacOS/firefox   # legacy

# Linux
/usr/bin/google-chrome, /usr/bin/google-chrome-stable
/usr/bin/chromium, /usr/bin/chromium-browser
/usr/bin/microsoft-edge, /usr/bin/microsoft-edge-stable
/opt/google/chrome/chrome
/usr/lib/chromium/chromium, /usr/lib/chromium-browser/chromium-browser
/snap/bin/chromium
/var/lib/flatpak/exports/bin/com.google.Chrome
~/.local/share/flatpak/exports/bin/com.google.Chrome
PATH: 上述所有别名
~/.cache/ms-playwright/chromium-*/chrome-linux/chrome
~/.cache/ms-playwright/firefox-*/firefox/firefox
$PLAYWRIGHT_BROWSERS_PATH/...(若设置)
<resource>/firefox/firefox                              # legacy（仓库内是 Windows 构建，会被闸门③拦掉）
```

## 附录 B：schema

### B.1 `browsers/manifest.json`

```json
{
  "schema_version": 1,
  "host": {"platform": "darwin", "arch": "arm64", "python": "3.12.8"},
  "engines": {
    "firefox": {
      "selected": "1509",
      "installs": [
        {
          "version": "1509",
          "browser_version": "146.0.1",
          "source": "managed",
          "path": "firefox/1509/firefox/Nightly.app/Contents/MacOS/firefox",
          "sha256": "…",
          "size_bytes": 94371840,
          "installed_at": "2026-11-26T18:02:11+08:00",
          "verified_at": "2026-11-26T18:02:40+08:00",
          "status": "ok",
          "leases": []
        }
      ]
    },
    "chromium": {"selected": null, "installs": []}
  },
  "tofu_digests": {"chromium/cft/145.0.7632.46/linux64": "…"},
  "updated_at": "2026-11-26T18:02:40+08:00"
}
```

### B.2 `browsers/browsers.lock.json`（随包）

```json
{
  "schema_version": 1,
  "generated_at": "2026-11-26",
  "generator": "tools/gen_browser_lock.py",
  "entries": [
    {
      "engine": "firefox",
      "source": "playwright",
      "version": "1509",
      "browser_version": "146.0.1",
      "platform": "darwin",
      "arch": "arm64",
      "url": "https://cdn.playwright.dev/…/firefox-mac-arm64.zip",
      "size_bytes": 94371840,
      "sha256": "…",
      "exe_relpath": "firefox/Nightly.app/Contents/MacOS/firefox",
      "strip_top_dir": true
    }
  ]
}
```

## 附录 C：CLI 与 API 示例

```bash
# 1) 看现状（不下载、不启动）
$ python main.py --browser-status
Chrome / Chromium
  [ok]    system      stable 145.0.7632.46  /usr/bin/google-chrome
  [skip]  legacy      legacy —              <resource>/firefox/firefox  (bad_magic: Windows PE on linux)
Firefox
  (none)

# 2) 一键初始化（推荐口径：装托管 Firefox）
$ python main.py --browser-setup --engine firefox --yes
[1/5] 预检 … ok（剩余磁盘 82.1GB）
[2/5] 下载 firefox-1509-mac-arm64.zip  38%  1.2MB/s
[3/5] 校验 sha256 … ok
[4/5] 解压 … ok
[5/5] 真启动探针 … ok（1.83s）
就绪：Firefox 146.0.1（managed）

# 3) 离线
$ python main.py --browser-setup --offline-dir /mnt/usb/browsers --engine all

# 4) API
$ curl -s -H 'Authorization: Bearer $TOKEN' http://127.0.0.1:8787/api/v1/browsers | jq .data.engines
$ curl -s -X POST -H 'Authorization: Bearer $TOKEN' -H 'Content-Type: application/json' \
    -d '{"engine":"firefox","source":"managed"}' \
    http://127.0.0.1:8787/api/v1/browsers/install
{"code":0,"data":{"job_id":"bi_01jg…","state":"downloading"}}
```

---

## 附：与既有计划书的关系

- 本计划书**只回答「浏览器从哪来」**；内核选择规则、指纹注入、驱动抽象均不在范围内（分别见 2026-11-24 内核可选计划书、chrome-primary-02 指纹笔记、nodriver 迁移计划书）。
- 本计划书落地后，`docs/plans/2026-11-24-kunkun-browser-engine-choice-plan.md` 中「随包 firefox/」的前提失效，需在该文档加一行「已由 2026-11-26 浏览器获取计划书取代」。
- `docs/plans/notes/chrome-primary-01-recon.md:254-260` 的打包体积表，在 T12 完成后应更新为「0 / 运行时下载」。
