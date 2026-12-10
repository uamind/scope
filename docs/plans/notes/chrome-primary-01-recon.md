# Chrome 主内核迁移 · 调研笔记 01：主浏览器判定链路与 Firefox 依赖面全图

> 仓库基线：`/Users/crymang/Works/KunKun`，`master` @ `f408989`（2026-11-24 `fix(ui): Windows 打包纳入 ui_web 并收口 a11y S5–S13`），工作区干净（`git status --porcelain` 无输出）。
> 采集方式：逐条 `read` / `grep` 核对源码，另跑一次运行期探针（`.venv/bin/python` 内 import `libs.browser_driver.selector` / `libs.browser_paths` / `libs.oauth_login`，并对 `DeviceDataDecode.json` 全量求值）。凡标【推断】的为推理结论，其余均有代码或实测支撑。
> 本文只服务《KunKun 主浏览器改为 Chrome 计划书》，不改任何代码。

---

## 0. 结论先行

| # | 结论 | 证据 | 强度 |
|---|---|---|---|
| K1 | 「主浏览器」不是一个显式配置项，而是 `select_engine` 的**缺省分支**：`engine=auto` + 未勾选外部浏览器 + Firefox 可用 → `firefox/playwright` | `libs/browser_driver/selector.py:181-183`、`:189-190` | 硬事实 |
| K2 | 唯一的「切 Chrome」用户开关是 GUI 的 `chromeCheckBox`（文案「使用外部浏览器」），而它**不落盘**：`saveIni` / `creIni` / `getIni` 三处都没有 `chrome` 键 | `libs/KunScan.py:1400-1461`、`:1333-1393`、`:1100-1101`、`setting.ini` 全文 | 硬事实 |
| K3 | 三个入口各自独立判定内核：GUI 读勾选框、引擎读 `spec.device.engine`、OAuth 读设备 UA 家族。三者互不同步 | `libs/KunScan.py:436-443`、`libs/kunkun_engine/session.py:256-263`、`libs/oauth_login.py:324-347` | 硬事实 |
| K4 | Firefox 的「专属」实现已基本收敛到两处：`Ruln.firefox_fingerprint_prefs` 与 `playwright_backend._firefox_launch_kwargs`；业务层不再直接碰内核 | `libs/Ruln.py:1909-1943`、`libs/browser_driver/playwright_backend.py:169-193` | 硬事实 |
| K5 | 真正「硬绑定 Firefox」的只剩三条：R4 BrowserScan 规则、`firefox/` 打包目录（308MB）、以及——开发机上 Firefox 根本不可用 | `selector.py:168-170`、`build.ps1:28`、`tools/pyinstaller_datas.py:14`、本机探针 | 硬事实 |
| K6 | 设备池 2474 条中按 UA 家族统计：Chromium 系 1979 台（80.0%）、Firefox 系 495 台（20.0%）。翻转默认值的代码成本很低，**真正的分歧在 iOS UA 那 20%** | `DeviceDataDecode.json` 全量实测（见 §5.3） | 硬事实 |

**一句话**：这不是「把 Chrome 从可选改成默认」的配置题，而是「`auto` 的语义要不要反写 + 三个入口要不要统一 + iOS UA 那 20% 怎么办」的设计题。代码面上需要动的关键点集中在 `selector.select_engine` 一个纯函数和三个入口的传参，Firefox 的运行时依赖已可保留为回退通道。

---

## 1. 内核判定链路全图

### 1.1 唯一判定点：`select_engine`（纯函数）

`libs/browser_driver/selector.py` 只有一个判定函数，不读环境变量、不碰磁盘、不缓存（`selector.py:3-5`、`tests/test_driver_selector.py:315-346` 断言了纯净性）。优先级从高到低（`selector.py:9-18` 表格 + `:168-190` 实现）：

| 规则 | 条件 | 结果 | 实现行 |
|---|---|---|---|
| R4 | `target_url` 命中 `browserscan.net` | firefox / playwright | `selector.py:169-170` |
| R3a | `engine="firefox"` 显式指定 | firefox / playwright | `selector.py:178-180` |
| R3b | `engine="chromium"` 或（auto 且 `chrome_flag`） | chromium / 驱动偏好 | `selector.py:173-177` |
| R2 | `engine="auto"` 且 `firefox_available=False` | chromium / 驱动偏好 | `selector.py:183` |
| R1 | `engine="auto"`（默认）+ 未勾选 | firefox / playwright | `selector.py:183`、`:189-190` |
| R5 | 确定内核为 Firefox 且 `proxy` 是 `http(s)://` | chromium / 驱动偏好 | `selector.py:186-187` |

配套常量与归一化：`ENGINE_AUTO="auto"`（`:62`）、`KERNEL_FIREFOX/CHROMIUM`（`:63-64`）、`BACKEND_NODRIVER/PLAYWRIGHT`（`:73-74`）、`BROWSERSCAN_HOST="browserscan.net"`（`:82`）、`HTTP_PROXY_SCHEMES={http,https}`（`:85`）；`normalize_engine` / `normalize_driver` 对 None/空串取默认（`:88-105`）；`resolve_backend`：`auto`→`nodriver`（`:108-114`）。

关键约束：**Firefox 内核恒由 Playwright 驱动**（`selector.py:189-190`），因为 nodriver 只支持 Chromium 系（`libs/browser_driver/nodriver_backend.py:141-142`，`launch()` 收到非 chromium 内核直接抛 `DriverError`，`:2979-2984`）。

### 1.2 `open_session`：解析 + 延迟导入 + 契约校验

`libs/browser_driver/__init__.py:164-226`：`options` 缺省 `LaunchOptions()`（`:189-190`）→ `select_engine(...)`（`:196-203`，`target_url` 缺省取 `options.target_url`）→ `options.with_resolution(kernel, backend)`（`:204`）→ 按 `BACKEND_TARGETS` 字符串映射 `importlib.import_module`（`:120-126`、`:134-161`）→ `driver_cls.launch(resolved_options)`（`:207`）→ `isinstance(driver, BrowserDriver)` 契约校验（`:217-226`）。后端模块缺失时抛 `DriverError` 而不是 `ImportError`（`:145-153`）。

注意：`open_session` 的 `chrome_flag` 形参缺省为 `None`（`:168`），`firefox_available` 缺省 `True`（`:169`）——**不传就等于「Firefox 可用」**。这一默认值在迁移时要单独审。

### 1.3 入口 A：GUI 路径（`KunScan.open_browser_driver`）

`libs/KunScan.py:413-464`，两个 GUI 调用点：有代理 `:1733-1740`、无代理 `:1825-1832`；`chrome` 实参来自 `self.chrome`（`:1506-1515`、`:2061`、`:2097`）。

| 传入项 | 值 | 出处 |
|---|---|---|
| `engine` | `"chromium" if chrome else "auto"` | `KunScan.py:437` |
| `chrome_flag` | `bool(chrome)` | `KunScan.py:439` |
| `driver_pref` | `resolve_browser_driver()`（env `KUNKUN_BROWSER_DRIVER` > `configs.BROWSER_DRIVER="nodriver"`） | `KunScan.py:438`、`config/configs.py:205-207`、`:465-476` |
| `target_url` | 目标 URL | `KunScan.py:440` |
| `proxy` | 原始代理串（无协议按 socks5 处理） | `KunScan.py:441`、`selector.py:130-136` |
| `firefox_available` | `bool(BROWSER_PATH)`，而 `BROWSER_PATH = browser_paths.resolve_firefox_path(PATH)` 在 **import 期**求值一次 | `KunScan.py:396`、`:435` |
| 追加参数 | 仅当 `chrome and not target_is_browserscan and window_position` 时给 `--window-position=x,y` | `KunScan.py:444-448` |

最终 `kernel/backend` 由 `select_engine` 决定；GUI 侧不打日志「自动用了 Chrome」，只在 `:449` 打一行 `浏览器驱动: kernel=… backend=…`。

### 1.4 入口 B：引擎路径（`kunkun_engine.session.run_session`）

`libs/kunkun_engine/session.py:256-263`：

| 传入项 | 值 | 出处 |
|---|---|---|
| `engine` | `spec.device.engine.value`，缺省 `"auto"` | `spec.py:406-408` |
| `chrome_flag` | `spec.device.engine is BrowserEngine.CHROMIUM` | `session.py:259` |
| `driver_pref` | `_driver_preference(spec)`：`spec.browser.driver` 显式值，`auto` 时回落 `resolve_browser_driver()` | `session.py:141-146` |
| `proxy` | 本轮代理端点 | `session.py:261` |
| `firefox_available` | `_firefox_available()` → `resolve_firefox_path(BASE_PATH) is not None`，**每次调用重新求值** | `session.py:149-151`、`:255` |

与 GUI 路径的两处实质差异：① 不传 `browser_args`（`session.py:280-290` 的 `LaunchOptions` 无该字段赋值），所以**引擎路径永远没有 `--window-position`**；② `firefox_available` 是实时求值，不依赖 import 期快照。

### 1.5 入口 C：OAuth 登录（`libs/oauth_login.py`）

**这个入口不走 `select_engine` 做内核决策**（只有走到 nodriver 分支时，才在 `open_session` 内部间接走一次，而那里传的是显式 `engine="chromium"`，`oauth_login.py:660-673`）。判定链是：

1. `load_oauth_device(args)`（`:602`，设备模式缺省 `browser`，见 `OAUTH_DEFAULT_DEVICE_MODE`）
2. `should_launch_chromium(device)`（`:342-347`）→ `chrome_flag = device_kernel_family(device) == "chromium"` → `bool(should_use_chromium_for_device(chrome_flag, device))`
3. `device_kernel_family`（`:324-339`）：先匹配 Firefox UA 标记（`Firefox/`、`FxiOS/`，`:68`）→ `firefox`；再匹配 Chromium UA 标记（`Chrome/`、`CriOS/`、`Edg/`、`HuaweiBrowser/` 等，`:69-79`）→ `chromium`；再看 `device["browser"]` 是否属于 `{chrome,chromium,edge}`（`:80`、`:336-338`）；**都不匹配则回落 `firefox`**（`:339`）
4. 分派（`:603-606`）：`use_chromium and resolve_browser_driver()=="nodriver"` → `_launch_and_wait_nodriver`；否则 → `_launch_and_wait_playwright(args, device, use_chromium)`

Playwright 分支的内核分叉在 `:493-505`：Chromium 走 `_chromium_launch_args()`（`:408-424`，含 `Ruln.chromium_webrtc_args()`、`--disable-blink-features=AutomationControlled`）；Firefox 走 `Ruln.firefox_fingerprint_prefs`（`:499`）+ `_firefox_proxy_prefs`（`:502`）。

实测（对设备池全量求值，见 §5.3）：`wechat/android → chromium`、`wechat/iphone → firefox`、`qq/android → chromium`、`qq/iphone → firefox`、`soul/android → chromium`、`soul/iphone → firefox`——**OAuth 的内核只由 UA 文本决定，与 GUI 勾选框、`spec.device.engine` 完全无关。**

### 1.6 三入口对照表

| 维度 | GUI（KunScan） | 引擎（session） | OAuth |
|---|---|---|---|
| 内核意图来源 | `chromeCheckBox` 勾选态 | `spec.device.engine`（缺省 auto） | 设备 UA 家族（`device_kernel_family`） |
| 是否受勾选框影响 | 是 | 否 | 否 |
| 是否受 R4 BrowserScan 影响 | 是 | 是 | 否（未调用 `is_browserscan_url`） |
| 是否受 R5 http 代理回退影响 | 是（有代理入口）；无代理入口 proxy=None 不触发 | 是 | 否（未调用 `select_engine`） |
| `--window-position` | 仅 Chromium 且非 BrowserScan | 无此参数 | 无 |
| Firefox 可用性来源 | import 期 `BROWSER_PATH` | 每次 `_firefox_available()` | `bool(_resolve_executable(False))`（`oauth_login.py:673`，仅在显式 chromium 分支传参，实际不参与判定） |
| 最终 backend（Firefox） | playwright（恒） | playwright（恒） | playwright（`launch_persistent_context` 路径） |
| 最终 backend（Chromium） | 按驱动偏好（默认 nodriver） | 按驱动偏好 | nodriver 或 playwright 都可达 |

---

## 2. 「Chrome 是可选、Firefox 是主力」的全部证据点

### 2.1 GUI 勾选框：定义、生成链、接线

- 定义：`ui/GUI.ui:713-717` `QCheckBox name="chromeCheckBox"`，文本「使用外部浏览器」（`:715`）。
- 生成物：`ui/GUI.py:677-680`（控件）、`:1644`（tooltip）、`:1785`（文本）；`ui/GUI_ui.py` 是同样 1893 行的**第二份生成副本**（`head` 两文件前 12 行一致，行数同为 1893）。
- tooltip 原文在 `scripts/generate_qt_ui.py:76`：「使用系统 Chrome/Chromium，而不是默认 Firefox。」——**「默认 Firefox」这句人话被写死在生成脚本里**，是文档级证据。
- 接线：`libs/KunScan.py:2903-2934` 的 `checkbox_configs` 表，其中 `(self.chromeCheckBox, False, self.chromeChange)`（`:2908`），循环体是 `setChecked(checked)` **先**、`clicked.connect(slot)` **后**（`:2932-2934`）→ 启动时的 `setChecked(False)` 不会触发槽函数，`self.chrome` 保持 `None`（`:826`）。
- 槽函数：`chromeChange`（`:2514-2528`）只做 `self.chrome = True/False`，**不调用 `saveIni`**；且连的是 `clicked` 而非 `toggled`，程序化 `setChecked()` 不会同步到 `self.chrome`。
- 校验规则：`gameModeCheckBox` 与 `chromeCheckBox` 互斥（`:3751-3752`），即「专注/无头模式」永不走 Chrome。
- 参数分组：`chromeCheckBox` 属于 `envGroupBox`「设备与环境」组的 4 个控件之一（`:198-207`）。

### 2.2 持久化面：三处都不含 `chrome`

| 环节 | 位置 | 结论 |
|---|---|---|
| 默认生成 | `KunScan.py:1333-1393`（`creIni`） | 键表里没有 `chrome` |
| 保存白名单 | `KunScan.py:1400-1461`（`saveIni` 的 `params` 集合） | 没有 `chrome`；且有 `recordAutomationEnabled` 而 `creIni` 里没有（既有不对称） |
| 读取 | `KunScan.py:1085-1102`（`getIni`） | `if hasattr(self, key): setattr(self, key, value)`——**通用回填，读到 `chrome` 会写成字符串** |
| 启动时回填勾选态 | `KunScan.py:2932-2934` | 勾选态写死 `False`，从不读 `self.chrome` |
| 运行期再同步 | `KunScan.py:2639-2655` | `wifi/noProxy/gameMode/proxySelect/enNetType/noEditWechatVer` 都从控件重新取，**唯独没有 `chrome`** |
| 仓库内 `setting.ini` | `setting.ini:1-60` | 无 `chrome` 键；`scanMode = browser`（`:24`） |

补充：仓库里**不存在**名为 `settable` 的机制（全仓 `grep -i setable/settable` 零命中）；实际意义上的「可保存配置键」就是上面 `saveIni` 的 `params` 集合，`chrome` 不在其中。

两个直接后果：
1. **勾选状态不跨进程存活**，每次启动都回到「未勾选」→ `auto` → Firefox（Firefox 可用时）。
2. `getIni` 的 `setattr` 是字符串赋值：若有人在 `setting.ini` 手写 `chrome = False`，`self.chrome` 会变成非空字符串 `"False"`（truthy）→ `open_browser_driver` 的 `chrome` 为真 → **反而切成 Chromium**。迁移时若要把勾选态落盘，必须走 `parse_bool`（参照 `:1121-1137` 的用法），不能沿用裸 `setattr`。

### 2.3 `should_use_chromium_for_device()` 的实际语义

`libs/KunScan.py:408-410`：

```python
def should_use_chromium_for_device(chrome: bool | None, device: dict) -> bool:
    """仅用户指定外部浏览器时使用 Chromium，否则 QQ 模式继续使用 Firefox 伪装。"""
    return bool(chrome)
```

- 形参 `device` **从未被使用**；行为恒等于 `bool(chrome)`。函数名与 docstring 都在讲「按设备」，实现是「按开关」。
- 现存调用方只有 OAuth 一处（`oauth_login.py:344-347`），且传入的 `chrome_flag` 是**自己刚算出来的 UA 家族布尔**，于是 `device` 又一次被浪费。
- 历史（`git show 8a17bdf -- libs/KunScan.py`）：在 `8a17bdf`（2026-05-14「修正QQ模式浏览器与UA数据源」）**之前**，同一函数是 `bool(chrome) or bool(device.get("forceChromium")) or is_qq_user_agent(UA) or is_qq_user_agent(originalUserAgent)`，docstring 为「QQ 模式必须使用 Chromium/WebView 内核，避免 Firefox 无法通过 QQ 落地页规则」。也就是说：**今天「QQ 强制 Chromium」的语义是被主动移除的**，只留下 `forceChromium` 数据字段（见 §5.2）。

### 2.4 `auto` 为什么落到 Firefox，以及 `firefox_available` 从哪来

R1 的实现就是「`firefox_available` 为真则 Firefox」（`selector.py:183`）。`firefox_available` 有四个独立来源，口径并不统一：

| 来源 | 表达式 | 求值时机 | 位置 |
|---|---|---|---|
| GUI | `bool(BROWSER_PATH)`，`BROWSER_PATH = resolve_firefox_path(PATH)`，`PATH = resource_path() = BASE_PATH` | **import 期一次** | `KunScan.py:395-396`、`:435`、`:375-381` |
| 引擎 | `resolve_firefox_path(BASE_PATH) is not None` | 每会话一次 | `session.py:149-151` |
| OAuth | `bool(_resolve_executable(False))` → `resolve_firefox_path(RESOURCE_PATH)` | 每个 nodriver 分支一次（不参与内核判定） | `oauth_login.py:402-405`、`:673` |
| 健康检查 | `resolve_firefox_path(settings.resource_dir)` / `resolve_chrome_path()` | 每次请求 | `api_service/routers/meta.py:63-79` |

`resolve_firefox_path` 的解析顺序（`libs/browser_paths.py:147-175`）：`KUNKUN_FIREFOX_PATH` 环境变量 → `base/firefox/...`（按平台候选，Windows `firefox/firefox.exe`） → `ms-playwright` 缓存中的 `firefox-*`（按 revision 倒序） → `shutil.which("firefox"/"firefox-bin")` → None。`resolve_chrome_path`（`:178-196`）：`KUNKUN_CHROME_PATH` → `which(google-chrome/chromium/chrome…)` → 平台固定路径 → playwright 缓存 `chromium-*`。

### 2.5 spec / planner 层的默认值

- `DeviceSpec.engine` 缺省 `BrowserEngine.AUTO`（`libs/kunkun_engine/spec.py:406-408`）；`BrowserEngine` 三值 `auto/chromium/firefox`（`:89-94`），docstring 直接写「auto 复用 should_use_chromium_for_device 规则」（`:90`）。
- `planner._resolve_planned_engine`（`libs/kunkun_engine/planner.py:373-377`）：**只有显式 chromium 才记 chromium，其余一律记 firefox**，docstring「auto 沿用旧 GUI 默认 Firefox」。
- 计划告警文案（`planner.py:483-487`）：「device.engine=auto 沿用旧 GUI 默认 Firefox 内核；如需系统 Chrome 请显式传 device.engine=chromium」——**这是对外 API 层最直白的一处「默认 Firefox」声明**。
- WebUI 表单默认 `'device.engine': 'auto'`（`ui_web/js/store.js:29`），下拉选项来自 `ENGINE_OPTIONS`（`ui_web/js/views/run.js:108`）。
- 能力声明把三个值都报出去：`browser_engines=[engine.value for engine in BrowserEngine]`（`api_service/routers/meta.py:218`，模型字段 `api_service/models.py:239`）。

### 2.6 本机实测：开发机上 Firefox 根本不可用

在 macOS 开发机上跑探针：

```
resolve_firefox_path('.'): None
resolve_chrome_path(): /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
```

原因是仓库内 `firefox/` 是 **Windows 构建**（含 `firefox.exe`、`xul.dll` 等，`du -sh firefox` = 308M），而 Darwin 候选路径是 `firefox/Nightly.app/...`、`firefox/firefox` 之类（`browser_paths.py:23-28`），一个都不存在；`~/Library/Caches/ms-playwright` 也不存在。

于是本机 `auto` 实际落到 Chromium/nodriver：

```
auto/no-chrome/ff_avail=True       -> ('firefox', 'playwright')
auto/no-chrome/ff_avail=False      -> ('chromium', 'nodriver')
auto/chrome/ff_avail=True          -> ('chromium', 'nodriver')
auto/no-chrome/http-proxy          -> ('chromium', 'nodriver')
auto/no-chrome/socks5              -> ('firefox', 'playwright')
explicit-firefox+nodriver          -> ('firefox', 'playwright')
browserscan+chrome                 -> ('firefox', 'playwright')
browserscan+http-proxy             -> ('firefox', 'playwright')
```

**这条事实很重要**：所谓「Firefox 是主力」在生产包里靠的是把 `firefox/` 打进发行物（`build.ps1:28`），而不是靠任何代码常量。开发机与 CI 上（没有 `firefox/`、没有 playwright 缓存）行为已经是 Chromium。也就是说，本次迁移在大多数开发/测试环境上是「把既成事实写进契约」。

---

## 3. 勾选 Chrome 后三个入口的行为差异

| 现象 | GUI 入口 | 引擎入口 | OAuth 入口 |
|---|---|---|---|
| 勾选/指定 Chrome 后真的用 Chromium | 是（`KunScan.py:437`） | 是（`session.py:259`） | 取决于 UA 家族，不看「勾选」 |
| `--window-position` 只在 Chromium 追加 | 是（`KunScan.py:444-448`，条件含 `not target_is_browserscan`） | 否（无 `browser_args`） | 否 |
| BrowserScan 强制回退 Firefox（R4） | 是，并打日志「BrowserScan 检测页强制使用 Firefox…」（`KunScan.py:430-434`） | 是（`selector.py:169-170`） | 否（无 BrowserScan 判定） |
| http(s) 代理导致 Firefox→Chromium 回退（R5） | 仅「有代理」入口；「无代理」入口 `proxy=None`（`KunScan.py:1827`） | 是 | 否 |
| 是否走 `launch_persistent_context` | 否（统一 `open_session`） | 否（统一 `open_session`） | 是（Playwright 分支，`oauth_login.py:16` 注释说明契约无 persistent context） |

三条规则的细节：

1. **`--window-position` 只给 Chromium**：`KunScan.py:428` 的 docstring 明写「迁移前 Firefox 分支没有该参数」；代码在 `:444-448` 拼接，`open_session` 透传到后端，而 Firefox launch kwargs 只把 `options.browser_args` 追加进 `args`（`playwright_backend.py:191`）。所以本参数在 Firefox 下本来就是空元组，加不加都无副作用——迁移后若希望两类内核窗口位置一致，需要**主动**给 Firefox 也补上。
2. **R4 优先于 R5**：`selector.py:24-34` 的注释明确 R4 是唯一跳过 R5 的分支；实测 `browserscan+http-proxy → ('firefox','playwright')` 与注释一致。这条规则的**产品来历**是 `config/configs.py:136` 的一句旧发行说明：「BrowserScan 检测页强制使用 Firefox，不再切换 Chromium」。
3. **R5 的物理原因**：Firefox 的代理只能靠 prefs 配 socks（`playwright_backend.py:174-186` 只处理 `_SOCKS_SCHEMES`），`selector.py:84` 的注释「Firefox 的 prefs 只能配 socks」是同一事实的记录。Chromium 侧走 `--proxy-server`，带认证时还要起本地转发器（`nodriver_backend.py:2990-2993`）。

---

## 4. Firefox 专属依赖面

### 4.1 `Ruln` 的 Firefox prefs（26 个键）

`libs/Ruln.py:1909-1943` `firefox_fingerprint_prefs(device, fingerprint_profile=None)`，键按用途归类：

| 类别 | 键 |
|---|---|
| UA/平台 | `general.useragent.override`、`general.platform.override`、`intl.accept_languages` |
| 自动化面收敛 | `dom.webdriver.enabled`、`general.webdriver.override`、`marionette.enabled`、`devtools.debugger.remote-enabled`、`devtools.chrome.enabled` |
| RFP 让位 | `privacy.resistFingerprinting`、`privacy.resistFingerprinting.letterboxing` |
| WebGL 保活 | `webgl.disabled`、`webgl.force-enabled`、`webgl.enable-webgl2`、`webgl.min_capability_mode`、`webgl.disable-fail-if-major-performance-caveat` |
| 权限/通知 | `permissions.default.geo`、`dom.webnotifications.enabled`、`dom.push.enabled` |
| 硬件指纹 | `general.deviceMemory.override`、`general.maxTouchPoints.override` |
| WebRTC（来自 `firefox_webrtc_prefs()`，`:1897-1906`） | `media.peerconnection.enabled`、`media.navigator.enabled`、`media.getusermedia.screensharing.enabled`、`media.peerconnection.ice.no_host`、`media.peerconnection.ice.proxy_only_if_behind_proxy`、`media.peerconnection.ice.default_address_only` |

Chromium 的对应能力走命令行：`Ruln.chromium_webrtc_args()`（`:1886-1894`，5 个 `--force/--disable/--enforce-webrtc*` 参数）。两套并存，互不 import。

### 4.2 调用点只有两处

`grep "firefox_fingerprint_prefs\("` 全仓只有：
- `libs/browser_driver/playwright_backend.py:188`（`_firefox_launch_kwargs`，`:169-193`：socks prefs + 全量指纹 prefs + `options.browser_args`）
- `libs/oauth_login.py:499`（Playwright 登录的 Firefox 分支）

也就是说，Firefox 的启动偏好已经在驱动层收口，`libs/KunScan.py` 与 `libs/kunkun_engine/*` 都没有 Firefox 专属分支（`KunScan.py` 里带 `firefox` 的只剩 8 行：`resolve_firefox_path` 求值 1 处、`firefox_available` 传参 2 处、注释/日志 5 处，见 §6）。这大幅降低了「Firefox 降级为回退内核」的改动面。

### 4.3 JS 注入层与内核无关

`Ruln.wechatRulnAsync`（`Ruln.py:2146-2604`）只通过 `context.add_init_script` 注入，`:2148` 的注释明说「JS 脚本本身与内核无关（计划书 §4.4）」。JS 里确实有内核分支，但方向是「伪装成 Chromium 时抹掉 Firefox 痕迹」：`shouldExposeChromium`（`:1029-1033`、`:1098`、`:1450-1456`、`:1873`），例如 `if (shouldExposeChromium) safeDelete(window, 'mozRTCPeerConnection')`（`:1456`）。所以「Firefox 依赖」不在这层。

### 4.4 代理能力差异

- Firefox：只能 socks（`playwright_backend.py:175-186`；`selector.py:84-85`）→ 这是**限制**，不是能力。
- Chromium：`--proxy-server` + 认证场景本地转发器（`nodriver_backend.py:2990-2993`），http(s)/socks 都可。

### 4.5 打包/发行面（体积大头）

| 位置 | 内容 |
|---|---|
| `firefox/`（工作区） | 308MB，Windows 构建（`firefox.exe`、`xul.dll`、`omni.ja`…）；`.gitignore:99` `/firefox/`，`git ls-files firefox` = 0 个文件，即**不入 Git 但要在构建机上存在** |
| `build.ps1:28` | `--add-data=firefox:firefox` |
| `tools/pyinstaller_datas.py:14` | `PACKAGED_DATA_DIRS = ("ui","ui_web","img","js","firefox")`；`:28-29` 目录不存在时**静默跳过** |
| `kunkun.spec` | `datas = collect_packaged_datas()`（`:19`），即 firefox/ 的实际入包取决于构建机是否有该目录 |
| `README.md:108` | 「`firefox/` 浏览器二进制不进入 Git。」 |
| `docs/plans/2026-11-23-kunkun-nodriver-migration-plan.md:28` | 「`--add-data=firefox:firefox`（约 308MB）随包分发」 |

**待确认的现状裂缝【推断】**：由于 `collect_packaged_datas` 遇到缺失目录就跳过，构建机没有 `firefox/` 时打出来的包 `firefox_available=False`，`auto` 自动落 Chromium——也就是说「Firefox 主力」在部分发行物里可能早已不成立。迁移计划应把「发行物是否必须带 Firefox」当作显式决策（见 §7 Q6）。

### 4.6 「只有 Firefox 才能做到」的能力：结论是没有

逐项核对后，不存在功能性独占：

- `general.useragent.override` / `general.platform.override`：Chromium 侧用 CDP `Emulation.setUserAgentOverride` + `userAgentMetadata` 等价实现（`nodriver_backend.py:2200-2244`、`:727-778`）。
- `general.deviceMemory.override` / `maxTouchPoints.override`：Chromium 侧由 JS 注入层覆盖（`Ruln.py:750-751` 注释即说明 deviceMemory 档位要按 Chromium 语义取 2 的幂）。
- 启动期 prefs 的「先于页面 JS」时序优势：Chromium 侧用 `Page.addScriptToEvaluateOnNewDocument` + 首次 reload 保证同样时序（`nodriver_backend.py:24-26`、`:2200-2244`），属**工程差异**而非能力缺失。
- BrowserScan（R4）：这是**产品规则**，不是技术不可能。`configs.py:136` 只留下一句历史结论，`logs/` 与 `docs/reports/` 里没有「Chromium 过不了 BrowserScan」的对照数据 → **证据不足，需 T2（指纹一致性）与测试口径给出结论后才能决定 R4 去留**。

---

## 5. 设备池事实与 legacy 引擎线索

### 5.1 `DeviceDataDecode.json` 结构（schemaVersion=2）

顶层只有两个键：`schemaVersion=2`、`modes`；模式四值 `wechat/browser/qq/soul`（与 `libs/device_config.py:19-20` 的 `DEVICE_CONFIG_SCHEMA_VERSION=2`、`DEVICE_MODES` 一致）；每模式再按 `android/iphone` 分组（`device_config.py:21`）。实际计数：

| 模式 | android | iphone | 小计 |
|---|---|---|---|
| wechat | 191 | 56 | 247 |
| browser | 871 | 57 | 928 |
| qq | 515 | 177 | 692 |
| soul | 400 | 207 | 607 |
| **合计** | **1977** | **497** | **2474** |

iPhone 占比 = 497 / 2474 = **20.09%**（与 lead 给的 20.1% 一致）。另有 `js/DeviceDataDecode.json` 是同一份数据的副本，打包时按 `EXCLUDED_DATA_FILE_NAMES = {"DeviceDataDecode.json"}` 排除（`tools/pyinstaller_datas.py:7`、`:33-34`）。

### 5.2 `forceChromium`：一条死字段的考古

| 事实 | 证据 |
|---|---|
| 全池只有 qq 模式带 `forceChromium`，共 692 条（515 android + 177 iphone），值**全部为 false** | 全量遍历 `DeviceDataDecode.json` |
| 写入点 | `device_config.normalize_device_record` 的 qq 分支（`libs/device_config.py:128-134`，`"forceChromium": False` 在 `:132`）、soul 分支（`:89-95`，`:93`） |
| 清除点 | `make_browser_device`（`:175-180`，`:178` `browser_device.pop("forceChromium", None)`）——生成 browser 模式设备时丢弃 |
| **读取点** | **没有**。全仓 `grep forceChromium` 只命中 `device_config.py`、`tests/test_device_config.py:61/94`、`tests/test_scan_mode.py:84`、一份 2026-10-20 的 soul 计划书、以及两份 JSON 数据 |
| 来历 | `git show 8a17bdf` 显示该字段原本参与内核判定（`chrome || forceChromium || is_qq_user_agent(UA) || is_qq_user_agent(originalUA)`）；`8a17bdf`（2026-05-14）把判定改成 `bool(chrome)`，字段留在数据里没清 |

结论：**`forceChromium` 当前完全不生效**，是「QQ 曾强制 Chromium」时代的遗留字段。迁移时可以作为「设备级内核意图」的落点（复用现成字段）或直接清理，二选一。

### 5.3 按 UA 家族统计（用 `oauth_login.device_kernel_family` 全量求值）

| 模式/分组 | chromium 判定 | firefox 判定 |
|---|---|---|
| wechat/android | 191 | 0 |
| wechat/iphone | 0 | 56 |
| browser/android | 869 | 2 |
| browser/iphone | 4 | 53 |
| qq/android | 515 | 0 |
| qq/iphone | 0 | 177 |
| soul/android | 400 | 0 |
| soul/iphone | 0 | 207 |
| **合计** | **1979（80.0%）** | **495（20.0%）** |

6 台「错位」设备（2 台 Android 无 `Chrome/` 标记、4 台 iPhone 带 `CriOS/`）说明：UA 家族判定与平台分组不是同一件事，迁移时若按平台分组决策会漏掉这 6 台。

### 5.4 对迁移的含义

1. 设备库**不需要改**：翻转默认内核是运行期决策，`DeviceDataDecode/Encode` 的格式、字段、烘焙流程都可以不动。
2. 真正要决策的是 **495 台 iOS/Safari 系 UA 在 Chromium 下怎么活**。`nodriver_backend._build_user_agent_metadata`（`:727-778`）的注释已经承认这条路：设备 UA 里没有 Chrome 版本时（iPhone 微信/Safari UA）→ 用真实内核 UA-CH 兜底，保证 `sec-ch-ua*` 一定存在。而真实 iPhone Safari **不发** `sec-ch-ua`——这是可被检测的语义错位【推断，需 T2 用 `docs/reports/nodriver_fingerprint_compare_*.json` 与真机对照确认】。
3. 既有对照数据可用：`docs/reports/nodriver_fingerprint_compare_2026-11-24.json`（20 台设备、`devices[].runs[]` 按 backend 分桶、`semantics` 段对比 nodriver/playwright 的 evaluate/scroll/frame 语义），同目录还有 `…_2026-11-23.json` 与 `…_none_2026-11-23.json`（injection=none 对照）。该文件自己记录 `firefoxAvailable: false`、`chromeExecutable: /Applications/Google Chrome.app/…`——即**既有 Chromium 指纹数据是在「Firefox 不可用」的机器上采集的**，缺少同机 Firefox 基线。

---

## 6. 「主浏览器」还被硬编码/隐含在哪些地方

| 位置 | 原文要点 | 性质 |
|---|---|---|
| `README.md:3` | 驱动层由「nodriver（Chromium，CDP 直连）与 Playwright（Firefox 内核 + Chromium 回滚通道）」构成 | 项目定位 |
| `README.md:8` | 「nodriver（Chromium，CDP 直连，默认）」 | 默认值声明 |
| `README.md:37-38` | 环境要求：系统 Chrome/Chromium（nodriver 用）+ Playwright 浏览器（Firefox 内核与回滚通道用） | 依赖声明 |
| `README.md:47-53` | 「nodriver 直接驱动系统已安装的 Chrome/Chromium…项目不再把 `firefox/` 二进制作为源码追踪」 | 依赖声明 |
| `README.md:60-63` | 「默认：Chromium 走 nodriver，Firefox 恒走 Playwright」/「整链路回滚…」 | 默认值声明 |
| `README.md:69` | 内核规则复述：`engine=auto` 且 Firefox 可用 → Firefox；勾选/显式 chromium → Chromium；BrowserScan 强制 Firefox；http(s) 代理回退 | 规则文档 |
| `README.md:108` | 「`firefox/` 浏览器二进制不进入 Git」 | 仓库约定 |
| `docs/plans/2026-11-23-…-nodriver-migration-plan.md:30` | 「**Firefox 是主力内核，Chromium 是可选内核**」 | 权威结论句 |
| 同上 `:51` | 要彻底移除 Playwright「必须先放弃 Firefox 内核并迁移 `firefox_fingerprint_prefs`…单独立项」 | 前置条件 |
| 同上 `:525-526` | 确认项 #2「是否把默认内核从 Firefox 改为 Chromium」→「**否**——单独立项，不在本计划范围」 | **本次迁移的立项依据** |
| `config/configs.py:136` | 「BrowserScan 检测页强制使用 Firefox，不再切换 Chromium」 | 历史决策句（R4 来历） |
| `config/configs.py:151` | 「QQ模式默认继续使用 Firefox 伪装访问，只有勾选外部浏览器时才切换 Chrome/Chromium」 | 历史决策句（`should_use_chromium_for_device` 来历） |
| `config/configs.py:72` | 「修复firefox没有使用底层代理的问题…`network.proxy.socks`」 | 历史决策句 |
| `config/configs.py:205-207` | `BROWSER_DRIVER="nodriver"`、允许值、env 名 | 配置默认值 |
| `scripts/generate_qt_ui.py:76` | `chromeCheckBox` tooltip：「使用系统 Chrome/Chromium，而不是默认 Firefox。」 | 生成脚本文案 |
| `ui/GUI.py:1644` / `ui/GUI_ui.py:1644` | 同上 tooltip 的生成结果 | 生成物 |
| `ui/GUI.ui:713-717` | 勾选框文本「使用外部浏览器」 | UI 文案 |
| `.claude/skills/kunkun-api/SKILL.md:123` | `device.engine` 默认 `auto`；「本机无 Playwright 浏览器时用 `chromium`」 | 对外技能文档 |
| `SKILL.md:237` | 「本机若无 Playwright 浏览器…`firefox_available=false`；此时用 `device.engine="chromium"`，否则任务落 `browser_launch_failed`」 | 对外排障口径 |
| `setting.ini:24` | `scanMode = browser`（缺省扫描模式）；全文无 `chrome` 键 | 运行期缺省 |
| `ui_web/js/store.js:29` | `'device.engine': 'auto'` | WebUI 表单缺省 |
| `ui_web/js/views/run.js:108` | 内核下拉 `ENGINE_OPTIONS`，标签「内核」 | WebUI 文案 |
| `api_service/routers/meta.py:218` / `models.py:239` | 能力接口回报 `browser_engines=[auto,chromium,firefox]` | 对外契约 |
| `api_service/routers/tasks.py:420` | 计划回报字段 `engine: BrowserEngine = Field(default=BrowserEngine.AUTO)` | 对外契约缺省 |
| `libs/kunkun_engine/session.py:6-7` | 模块 docstring：「auto/未勾选 Chrome 时用 Firefox」 | 代码注释 |
| `libs/KunScan.py:409` | docstring：「否则 QQ 模式继续使用 Firefox 伪装」 | 代码注释 |
| `kunkun.spec:51` | 「nodriver 是 Chromium 主路径，playwright 是 Firefox…」 | 打包注释 |
| `tests/test_driver_selector.py:240-246` | `select_engine()` 无参默认断言 `== (KERNEL_FIREFOX, BACKEND_PLAYWRIGHT)` | **测试口径锁死默认** |
| `tests/test_driver_selector.py:81-96` | R4 / R5 的行为断言（含 id 命名 `R4-browserscan-forces-firefox`、`R5-http-proxy-falls-back-chromium`） | 测试口径 |
| `tests/test_ui_advanced_params.py:55-67` / `tests/test_ui_run_view.py:188-194` | 「专注模式与外部浏览器互斥」断言 | 测试口径 |

---

## 7. 翻转默认值要动的代码点清单

| # | 文件 | 符号 / 位置 | 为什么必须动 | 建议形态（待计划书定） |
|---|---|---|---|---|
| 1 | `libs/browser_driver/selector.py` | `select_engine` 的 R1/R2 分支（`:181-183`） | 这里是**唯一真正决定 auto=Firefox 的地方**；不改这里，其余全是补丁 | 方案 A：R1 直接返回 Chromium（不再看 `firefox_available`），即「auto 默认 Chromium」；方案 B：新增 `ENGINE_CHROMIUM_FIRST` 之类枚举，保留 `auto` 旧语义 |
| 2 | `libs/KunScan.py` | `should_use_chromium_for_device`（`:408-410`） | 名不副实（`device` 未用）；OAuth 依赖它；翻转后语义要重写成「返回内核意图」或直接删掉 | 直接返回 `device.engine`/布尔意图，或替换为统一 `select_engine` 调用 |
| 3 | `libs/KunScan.py` | `chromeChange` + `self.chrome`（`:826`、`:2514-2528`、`:2908`） | 勾选语义翻转（勾选=Chrome 还是 勾选=回退 Firefox）；当前只在 `clicked` 时同步、且不落盘 | 勾选态改成 `parse_bool` 读写的 ini 键，并在启动时回填控件 |
| 4 | `libs/KunScan.py` | `open_browser_driver`（`:436-448`） | `engine="chromium" if chrome else "auto"` 写死了「不勾选=auto」；翻转后要传显式内核 | 传 `engine=<解析后的意图>`，并给 Firefox 也补 `--window-position` |
| 5 | `libs/kunkun_engine/spec.py` | `DeviceSpec.engine` 默认（`:406-408`） | 若决定「默认值落在 spec 层」，这里是 API/MCP 的缺省入口 | 视 Q1 决策改默认值为 `chromium` 或新增枚举 |
| 6 | `libs/kunkun_engine/planner.py` | `_resolve_planned_engine`（`:373-377`）+ 告警（`:483-487`） | `auto` 被硬记成 FIREFOX；告警文案对调用方是明确指引 | 跟随 #1/#5 改；告警文案同步改写 |
| 7 | `libs/oauth_login.py` | `device_kernel_family` / `should_launch_chromium`（`:324-347`）、分派（`:591-606`） | 第三个独立判定；不接 `select_engine`，与主流程口径必然分叉 | 改成调用 `select_engine`（engine 由设备或参数给出），或显式声明「OAuth 仍按 UA 家族」 |
| 8 | `libs/browser_driver/playwright_backend.py` | `_firefox_launch_kwargs`（`:169-193`） | Firefox 从「默认」变「回退」，本函数要保留但不能是唯一可用的 prefs 通道 | 保留；确认 Firefox 回退时 `KUNKUN_BROWSER_DRIVER` 与内核的交叉约束 |
| 9 | `ui/GUI.ui:713-717` + `ui/GUI.py:677/1644/1785` + `ui/GUI_ui.py` 同位置 + `scripts/generate_qt_ui.py:76` | `chromeCheckBox` 文本与 tooltip | 文案「使用外部浏览器」在 Chrome 为主后语义反转；tooltip 里「而不是默认 Firefox」会变成错话 | 改 `GUI.ui` + 生成脚本，再重新生成两份 `GUI*.py` |
| 10 | `tests/test_driver_selector.py` | `:240-246` 默认断言、`:81-96` R4/R5 用例、`:40-103` 矩阵（12 组参数化） | 测试当前**显式锁定**了 `select_engine() == (firefox, playwright)` | 跟随新规则改期望值；R4 去留决定用例存废 |
| 11 | `libs/device_config.py` | `forceChromium` 写入（`:93`、`:132`）、`make_browser_device` pop（`:178`） | 死字段；若采用「设备级内核意图」则可复活 | 清理或启用，二选一（随 Q1 落地） |
| 12 | `build.ps1:28` + `tools/pyinstaller_datas.py:14` + `kunkun.spec` | `--add-data=firefox:firefox` / `PACKAGED_DATA_DIRS` | 308MB 的 Firefox 是否继续随包，直接决定回退通道是否开箱可用 | 视 Q6 决策 |
| 13 | `README.md`（3/8/37-38/47-53/60-63/69/108）、`docs/plans/`、`.claude/skills/kunkun-api/SKILL.md:123/237`、`api_service/` 文档 | 默认值描述 | 对外口径必须先改，否则文档与行为相反 | 计划书 §发版衔接里列清单 |
| 14 | `config/configs.py` | `BROWSER_DRIVER`（`:205`）与 `resolve_browser_driver`（`:465-476`） | 驱动默认与内核默认是两件事；翻转内核后默认驱动仍应为 nodriver | 一般不需要改，但要写进「不要动」清单以免误伤 |

---

## 8. 待计划书决策的问题清单

**Q1 默认内核翻转的落点在哪一层？**
- A. 只改 `selector.select_engine` 的 R1（`engine=auto` 默认 Chromium），GUI/引擎/OAuth 三个入口不动 —— 改动最小，但 `auto` 的旧语义被静默改写
- B. 改 `spec.DeviceSpec.engine` 默认值为 `chromium`，GUI 侧同步 —— 对外 API 默认值随之变，兼容性影响可评估
- C. 新增枚举（如 `chromium-first` / `firefox-compat`），保留 `auto` 语义不变 —— 兼容最好，代价是枚举与文案扩张
> 建议先在这三项上定一个，因为 #4/#5/#6/#7 的改法全部由它派生。

**Q2 GUI 那个勾选框怎么办？**
- A. 保留「使用外部浏览器」，语义保持「勾选=Chromium」（翻转后它变成恒真冗余）
- B. 反转为「使用 Firefox 兼容模式」（勾选=回退 Firefox）
- C. 换成三值下拉「自动 / Chrome / Firefox」，与 API 的 `browser_engines` 对齐

**Q3 那 495 台 iOS/Safari 系 UA（20.0%）在 Chromium 下怎么处理？**
- A. 保留子规则：iOS UA 仍走 Firefox/Playwright（等于「Chrome 为主，Safari 系回退」）
- B. 一起走 Chromium，接受 `sec-ch-ua*` 与真机 Safari 不一致的偏差
- C. 按内核过滤设备池，iOS 设备不进入 Chromium 任务
> 该项需要 T2（指纹一致性）给出 BrowserScan / 真机对照结论后才能定。

**Q4 R4（BrowserScan 强制 Firefox）保留还是删除？**
- A. 保留，作为唯一显式例外（Chrome 为主 + BrowserScan 特例）
- B. 删除，改为 `engine` 显式指定才走 Firefox
- C. 改成配置开关（默认开/关待定）
> 现状只有 `config/configs.py:136` 一句历史结论支撑，缺对照数据。

**Q5 OAuth 入口是否同步翻转？**
- A. 同步：改 `device_kernel_family` 兜底（当前兜底是 firefox，`oauth_login.py:339`）为 chromium
- B. 不同步：OAuth 继续按 UA 家族走（iPhone 登录恒 Firefox）
- C. OAuth 也接显式参数（新增 `--engine`），由调用方决定

**Q6 发行物是否继续带 `firefox/`（约 308MB）？**
- A. 继续带（回退内核开箱即用）
- B. 去掉，改为运行时依赖 Playwright 缓存 / `KUNKUN_FIREFOX_PATH`
- C. 拆两个发行包（轻量 Chromium-only + 完整回退包）

---

> 补充：`forceChromium` 死字段的处置（清理 / 复活为「设备级内核意图」）不单列决策项，随 Q1 的落地方案一起定（见 §5.2、§7 第 11 项）。

---

## 附 A. 证据采集与复现命令

```bash
# 1) 判定矩阵（本机）
.venv/bin/python - <<'EOF'
from libs.browser_driver.selector import select_engine
print(select_engine(engine="auto", chrome_flag=False, firefox_available=True))
print(select_engine(engine="auto", chrome_flag=False, firefox_available=False))
print(select_engine(engine="auto", chrome_flag=True, firefox_available=True))
EOF

# 2) 浏览器路径解析（本机 → 只有 Chrome）
.venv/bin/python -c "from libs import browser_paths as b; print(b.resolve_firefox_path('.'), b.resolve_chrome_path())"

# 3) 设备池计数与 UA 家族
.venv/bin/python - <<'EOF'
import json
from libs.oauth_login import device_kernel_family
d=json.load(open('DeviceDataDecode.json'))
for m,v in d['modes'].items():
    print(m, {g: len(a) for g,a in v.items()})
EOF

# 4) forceChromium 的考古
git show 8a17bdf -- libs/KunScan.py | grep -A 8 'def should_use_chromium_for_device'
```

## 附 B. 未核实 / 存疑项（交给后续任务）

1. **R4 的技术必要性**：没有找到「Chromium 过不了 BrowserScan」的对照记录；`docs/reports/` 里的 `nodriver_fingerprint_compare_*.json` 采集于 `firefoxAvailable=false` 的机器，缺同机 Firefox 基线 → 归 T2。
2. **发行物实际是否含 `firefox/`**：`collect_packaged_datas` 静默跳过缺失目录（`tools/pyinstaller_datas.py:28-29`），需查历史发行包才能确认「Firefox 主力」在已发布版本中是否成立。
3. **`--window-position` 在 Firefox 下的实际观感**：代码上 Firefox 不收该参数（`playwright_backend.py:191` 只追加 `browser_args`，而 GUI 仅在 chrome 时传），现场表现需实测确认。
4. **`self.chrome` 为 `None` 与 `False` 是否完全等价**：代码上 `bool(None) == bool(False)`，两条路径等价；但 `getIni` 的字符串回填（`KunScan.py:1100-1101`）会让「手工写 ini」产生第三态，迁移时必须显式处理。
5. **OAuth 的 `launch_persistent_context` 依赖**：`oauth_login.py:16` 注释说明冻结的 `BrowserDriver` 契约没有 persistent context 能力，因此 Firefox/Playwright 分支暂时不能并入 `open_session`；若 Firefox 降级为回退内核，这条契约缺口仍需保留一条 Playwright 直连路径（属 T3 配置与契约范围）。
