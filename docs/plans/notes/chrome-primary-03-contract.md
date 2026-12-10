# KunKun 主浏览器改为 Chrome · 配置 / UI / API / 打包四层契约与迁移方案（T3）

> **计划编号**：PLAN-20261124-CHROME-PRIMARY / T3 分册
> **关联需求**：「把主浏览器从 Firefox 改成 Chrome（系统 Chrome/Chromium，nodriver + Playwright 两种驱动），Firefox 降级为可选/回退内核」
> **本册范围**：桌面 UI、持久化、Spec 层、API/MCP 面、打包与依赖、文档面六层的**契约改动清单 + 推荐方案**
> **基线**：master `f408989`（工作区干净）；App `2.7.0` / Python 包 `0.4.0`（`config/configs.py:31-34`）
> **编写时间**：2026-11-24
> **纪律**：本册只写这一个文件，不改任何代码；所有代码位置均已用 read/grep 核实，写 `路径:行号` 或符号名。

---

## 零、结论（先行）

四层各给一个唯一建议，理由与证据在后面各节展开：

| 层 | 推荐动作 | 一句话理由 | 关键证据 |
|---|---|---|---|
| 桌面 UI | 新增 `browserEngineComboBox`（QComboBox 三选）顶替 `chromeCheckBox` 的槽位；`chromeCheckBox` 留在 `.ui` 里下移一行并 `setVisible(False)`，只作兼容垫片 | 保 objectName、保 `ADVANCED_PARAM_GROUPS` 仍是 25 个参数 / 8 个分组，5 处 `setChecked` 老调用零修改 | `ui/GUI.ui:713-717`、`libs/KunScan.py:198-207`、`tests/test_ui_run_view.py:102-117`、`tests/test_ui_advanced_params.py:37,62,117` |
| 持久化 | 新增 `browserEngine` 键（camelCase）写入 `saveIni` 白名单；**不加入** API 只读白名单 | 不写就跟不上现状（`chrome` 从未落盘）；不进白名单可保持 12 键契约冻结 | `libs/KunScan.py:1399-1467`、`api_service/routers/resources.py:402-423`、`api_service/tests/test_api_resources.py:797` |
| Spec 层 | **方案 (i)**：`DeviceSpec.engine` 保持 `auto` 默认，只改 `auto` 的解析规则 | 唯一不动 `SPEC_DIGEST_GOLDEN`、不动 OpenAPI/MCP schema、回滚成本最小的方案 | `libs/kunkun_engine/spec.py:406-408`、`tests/test_engine_spec.py:34`、`libs/browser_driver/selector.py:112-114` |
| API / MCP | schema 零改动；只把 `/healthz.ready` 的判定口径与 `browser_launch_failed` 的 hint 改成「以 Chrome 为主」，**不新增第 15 个错误码** | 14 码是冻结快照；`ready` 若不看 `chromium_available`，Chrome 缺失的机器会「健康但每个任务都失败」 | `api_service/routers/meta.py:63-79,135-139`、`api_service/tests/test_api_contract.py:60-76`、`libs/browser_driver/errors.py:51-53` |
| 打包 | 本版**不移除** `firefox/`（308MB）；下一版再评估移除，且必须先补「Firefox 缺失时 GUI 置灰 + 不硬依赖」 | 一旦移除，20.1% 的 iPhone/Safari-UA 设备与 OAuth 的 Firefox 分支会在没装 Firefox 的机器上直接不可用 | `build.ps1:28`、`tools/pyinstaller_datas.py:14`、`libs/oauth_login.py:325-347` |

**本册最需要提前说清的一件事**：`auto` 现在**不是一个中性值**——它是「Firefox」的别名。所以「把主浏览器改成 Chrome」在契约层不是「加一个默认值」，而是**改写 `auto` 的语义**，这一条会同时击穿 `selector` 的规则表（`tests/test_driver_selector.py` 的 auto 用例）、planner 的预览结论（`tests/test_engine_planner.py:279,281`）、以及 GUI 侧的 `chrome` 布尔语义（`libs/KunScan.py:408-410,437`）。后面第 3 节给的就是「怎样用最低成本改这一条」。

---

## 一、桌面 UI

### 1.1 现状（直接读 XML 的结果）

| 事实 | 证据 |
|---|---|
| 控件类型 `QCheckBox`，objectName `chromeCheckBox` | `ui/GUI.ui:713` |
| 所在容器 `QGroupBox name="envGroupBox"`，标题「设备与环境」 | `ui/GUI.ui:684-687` |
| 所在布局 `QGridLayout name="envLayout"`（`horizontalSpacing=10`、`verticalSpacing=8`） | `ui/GUI.ui:688-694` |
| 网格位置 **row=1, column=1**（同行 col=0 是 `autoWindowCheckBox`「窗口自动排序」；row=0 是 `scanModeComboBox`；row=2 跨两列是 `noEditWechatVerCheckBox`） | `ui/GUI.ui:705-725` |
| 文案「使用外部浏览器」 | `ui/GUI.ui:714-716` |
| **无显式 geometry**：只有 `<property name="text">`，尺寸由 `envLayout` 计算 | `ui/GUI.ui:713-718`（对照：`.ui` 中窗口级控件才有 `<rect>`） |
| tooltip 由生成器注入，不是 `.ui` 内容：「使用系统 Chrome/Chromium，而不是默认 Firefox。」 | `scripts/generate_qt_ui.py:76`、`ui/GUI_ui.py:1644` |

生成物链路（改 UI 必须走这条路，否则测试红）：

- `scripts/generate_qt_ui.py:25-26`：`UI_FILE=ui/GUI.ui` → `PY_FILE=ui/GUI_ui.py`；
- `:204-207`：先 `pyside6-uic` 生成，再 `postprocess_generated_ui()`（注入 `_apply_generated_tooltips` 与控件注解），最后 `shutil.copyfile` 成 `ui/GUI.py`；
- `tests/test_ui_shell.py:237-250` 断言 `GUI.py == GUI_ui.py`，且 `.ui` 里每个 widget/layout/spacer 名都出现在生成物里；
- `tests/test_ui_shell.py:156-186` 把 `chromeCheckBox` 列进 `legacy_names`，只断言 `hasattr`——**这是"保名字"的唯一硬约束，不约束控件类型**。

### 1.2 三选落点：三个方案的代价对比

| 方案 | 做法 | 破坏面 | 结论 |
|---|---|---|---|
| A. 保名换类 | 把 `chromeCheckBox` 直接改成 `QComboBox` | `tests/test_ui_advanced_params.py:37,62,117` 与 `tests/test_ui_run_view.py:190,193` 共 5 处 `setChecked()` 抛 `AttributeError`；生产代码 `libs/KunScan.py:3751` 的 `isChecked()` 互斥校验、`:2514-2528` 的 `chromeChange` 一并失效 | 否。省一个控件，换来 5 处测试 + 1 处校验 + 1 个槽函数同时改 |
| B. 双控件并列 | 新增 `browserEngineComboBox`，`chromeCheckBox` 原位保留为「仅 Chrome」独立开关 | 零测试改动，但同一屏两个控件表达同一件事，用户随时会勾出矛盾状态；`collectAdvancedValidationIssues` 要处理 3 种组合 | 否。可读性与可测性双输 |
| **C. 顶替 + 兼容垫片（推荐）** | 新增 `browserEngineComboBox` 放进 `envGroupBox` 的 **row=1, column=1**；`chromeCheckBox` 移到新的一行 `row=3 column=0 colspan=2` 并 `setVisible(False)`；`ADVANCED_PARAM_GROUPS` 里用新控件占原槽位 | 组内仍 4 个控件、总数仍 25 → `tests/test_ui_run_view.py:102-114` 不红；`legacy_names` 仍能 `hasattr`；5 处 `setChecked` 仍可用（垫片依旧 `QCheckBox`，`toggled` 仍连到 `chromeChange`） | **是**。唯一需要接受的是「一个不可见控件专门用于兼容」，v3 再删 |

方案 C 的两个实现细节必须写进任务单，否则会踩坑：

1. **隐藏后不能留在 `ADVANCED_PARAM_GROUPS` 里**。`tests/test_ui_run_view.py:117` 对组内每个控件断言 `param.isVisibleTo(ui.advancedConfigPage)`，隐藏控件必然 False。所以槽位替换是必须动作，不是可选优化。
2. **隐藏控件在 `QGridLayout` 里不占位**（Qt 布局跳过不可见子项），所以把垫片塞进 `row=3` 不会把「设备与环境」卡片撑出空白行。

### 1.3 控件命名、选项值与语义映射

- 新控件：`browserEngineComboBox`（`QComboBox`），accessibleName **「浏览器内核」**；
- 选项（`addItem(文案, data)`，data 直接等于 `BrowserEngine` 的枚举值，GUI→Spec 映射变成恒等）：

| 显示文案 | data | 语义 |
|---|---|---|
| 自动（优先 Chrome，无 Chrome 回退 Firefox） | `auto` | 跟随 `KUNKUN_PRIMARY_ENGINE`（默认 chromium），Chrome 不可用时回退 Firefox |
| 仅 Chrome / Chromium | `chromium` | 强制 Chromium；Chrome 缺失 → 直接失败并提示安装 |
| 仅 Firefox | `firefox` | 强制 Gecko，只能由 Playwright 驱动 |

- 填充与信号接线照抄现成范式：`libs/KunScan.py:3051-3060`（`scanModeComboBox` 的 `clear()` → `addItem` → `findData` → `setCurrentIndex` → `currentIndexChanged.connect`）。新增槽 `onBrowserEngineChanged(*_)`：写 `self.browserEngine` → 回写垫片 `chromeCheckBox.setChecked(engine=="chromium")`（`blockSignals` 防递归）→ `saveIni(cPath)`。
- 垫片兼容逻辑集中在 `chromeChange`（`libs/KunScan.py:2514-2528`）：改为「勾选 → `browserEngineComboBox.setCurrentIndex(chromium)`；取消勾选 → 回 `auto`」。顺带删掉 `:2517-2526` 那段已注释死的 messagebox 死代码（它把「安装 Chrome 路径」提示写死在里面，正好是本册第 5.2 节要重做的东西）。

### 1.4 与 `apply_accessibility()` / `setTabOrder` 的衔接

- 现有 a11y 接线在 `libs/KunScan.py:2848-2882`：`named` 元组（`:2854-2861`）写 accessibleName，`order` 元组（`:2866-2874`）串 Tab 链，缺失控件静默跳过。
- 改动：`named` 追加 `("browserEngineComboBox", "浏览器内核")`；`order` 在 `"scanModeComboBox"` 之后插入 `"browserEngineComboBox"`（当前是 urlLineEdit → scanModeComboBox → scanLowLineEdit，插入后 Tab 链仍线性）。
- 垫片不进 `named`、不进 `order`、且 `setVisible(False)` 后本身也不可聚焦。
- `ui/GUI.ui` 里**不能**出现 `<tabstops>`：`tests/test_ui_visual_baseline.py:472` 明确断言 `"<tabstops>" not in ui`。Tab 顺序只能是代码行为，这条现有约束继续成立。
- a11y 报告 `docs/design/a11y-report.md`（`tests/test_ui_visual_baseline.py:31`）建议补一行「内核三选：`browserEngineComboBox` 已具备 accessibleName 且进入 Tab 链」；测试只断言 `setTabOrder`/`apply_accessibility` 字样存在（`:473-476`），不会因缺失而红。

### 1.5 顶部提示条必须一起改

`browserHintLabel` 现在的文案是写死的 `Firefox 可用`（`ui/GUI.ui:119-121` → `ui/GUI_ui.py:1729`），运行时只被涂了个 `status="warning"` 属性（`libs/KunScan.py:3208`），**从不刷新文案**。主内核换成 Chrome 后这条状态就是错的，必须改成运行时计算：

- `CHROME_PATH`/`BROWSER_PATH` 已经在模块级解析（`libs/KunScan.py:396,399`），直接可用；
- 建议文案：`Chrome 可用（主内核）` / `Chrome 未找到 · 自动回退 Firefox` / `仅 Firefox 可用`，并在「仅 Chrome」但无 Chrome 时置 `status="danger"`。

---

## 二、持久化（setting.ini）

### 2.1 现状：只写不读，且 `chrome` 从未落盘

| 事实 | 证据 |
|---|---|
| 文件名为 `setting.ini`，无 section 头，`key = value` 行 | `config/configs.py:158`、`api_service/routers/resources.py:1067-1068` |
| 写入：`saveIni()` 按 `params` 白名单从 `self.__dict__` 过滤后整文件重写 | `libs/KunScan.py:1399-1467` |
| **`chrome` 不在 `params` 白名单里** → 勾选状态从来不写盘 | `libs/KunScan.py:1400-1461`（对照 `:826` `self.chrome = None`） |
| 现有键（实测 `setting.ini` 60 行）：`url`、`proxyUrl`、`scanMode`、`captchaEnabled`… 全部 camelCase，**没有任何内核相关键** | `setting.ini:1-60` |
| **全仓没有任何 setting.ini 读取路径**：`ConfigParser` / `readlines()` / `split('=')` 在 `libs/`、`main.py`、`KunScan.py` 中均无命中；唯一读取方是 API 的只读脱敏视图 | grep 结果 + `api_service/routers/resources.py:1125-1186` |
| 因此 GUI 每次启动的初值来自 `Widget.__init__` 的硬编码默认（`self.chrome = None`，复选框初值 `False`） | `libs/KunScan.py:792-871`、`:2908` |

**结论（必须写进计划书）**：今天 `setting.ini` 是「写给人看 / 给 API 读」的旁路，**不是 GUI 的回填来源**。所以"给新键加默认值"这一步本身不会让 UI 记住上次选择——这是既有行为，不是本次引入的缺陷。

### 2.2 新键设计

| 项 | 值 |
|---|---|
| 键名 | `browserEngine` |
| 取值 | `auto` / `chromium` / `firefox`（与 `BrowserEngine` 枚举字面量一致，禁止另造词） |
| 缺省 | `auto` |
| 写入点 | `libs/KunScan.py:1400` 的 `params` 集合加一行；`:792-871` 加 `self.browserEngine = "auto"`；`onBrowserEngineChanged` 里 `saveIni(cPath)` |
| API 只读视图 | **不加**。白名单是 12 键且被 `api_service/tests/test_api_resources.py:797` 断言 `len(CONFIG_WHITELIST) == 12`，加第 13 键等于改一处对外契约 + 改 `RuntimeSettingsView`（`extra="forbid"`）+ 改快照测试 |

### 2.3 迁移语义（老配置 → 新配置）

要点：**老配置 100% 没有这个键**，所以"缺键语义"就是全量用户的现状路径，必须显式写清。

| 场景 | 行为 | 是否变化点 |
|---|---|---|
| `setting.ini` 无 `browserEngine`（全部存量用户） | 取值 `auto` | **是**：`auto` 的运行时解析从 Firefox 变为「Chromium 优先」（第 3 节），用户什么都没点，内核已经换了 |
| `browserEngine = auto` | 同上 | 同上 |
| `browserEngine = chromium` | 强制 Chromium；Chrome 缺失 → 失败 + 可读提示 | 与老「勾选外部浏览器」等价 |
| `browserEngine = firefox` | 强制 Firefox | 与老「不勾选」等价 |
| 用户手工写了非法值（如 `chrome`） | 归一化为 `auto` 并 warning，不抛异常 | 与 `setScanMode` 的容错范式一致（`libs/KunScan.py:2494-2499`） |

**明确不做的事**：本版不实现「全量 setting.ini 回填 GUI」（需要一次读 60 个键、补 60 个类型转换与校验，风险远大于收益）。要写就单独立项，本册只留一句技术债备注。**代价要写清**：即"把内核选成『仅 Firefox』，重启应用后界面回到『自动』"——因为界面初值来自 `Widget.__init__`，不来自 ini。

---

## 三、Spec 层：三个方案的硬对比

### 3.1 现状

| 事实 | 证据 |
|---|---|
| `BrowserEngine(auto/chromium/firefox)` 三值枚举 | `libs/kunkun_engine/spec.py:89-95` |
| `DeviceSpec.engine` 默认 `AUTO`，描述写「auto/chromium/firefox」 | `libs/kunkun_engine/spec.py:406-408` |
| `PlannedDevice.engine` 默认 `AUTO`（预览输出字段） | `libs/kunkun_engine/spec.py:700-702` |
| 契约冻结约定：任何字段/默认值变更必须同步 `SPEC_DIGEST_GOLDEN` | `libs/kunkun_engine/spec.py:13-14`、`tests/test_engine_spec.py:34` |
| 黄金摘要有专门测试 | `tests/test_engine_spec.py:465-467` |
| 每个叶子字段都必须有摘要敏感性样例（新增字段 = 新增样例，否则红） | `tests/test_engine_spec.py:508-556` |
| `auto` 当前等于 Firefox（R1），Firefox 不可用才 Chromium（R2） | `libs/browser_driver/selector.py:112-114` |
| 引擎侧把 `engine==chromium` 映射成 `chrome_flag=True`，其余一律 `auto` | `libs/kunkun_engine/session.py:255-263`（`:259`） |
| GUI 侧同样：勾选 `chrome` → `engine="chromium"`，否则 `auto` | `libs/KunScan.py:437` |
| planner 把 `auto` 直接判成 Firefox，并在预览里发 warning | `libs/kunkun_engine/planner.py:373-377`、`:483-487` |

### 3.2 三方案对比

| 维度 | (i) 保持 AUTO，改解析规则 | (ii) 新增 `primary_engine` 字段 + CLI/API 暴露 | (iii) 直接改默认值为 `chromium` |
|---|---|---|---|
| 契约破坏面（schema） | **0**：字段集合、默认值、枚举全不变 | 大：`DeviceSpec` 加字段 → `TASK_SPEC_GROUP_FIELDS["DeviceSpec"]` 快照（`api_service/tests/test_api_contract.py:101-108`）要改；OpenAPI 与 MCP `inputSchema` 同步变 | 中：字段集合不变，但 `device.engine.default` 从 `auto` 变 `chromium`，OpenAPI/MCP schema 的 `default` 字段一起变 |
| `SPEC_DIGEST_GOLDEN` | 不变（`tests/test_engine_spec.py:34` 不用动） | **必须改**（`:34`），且 `DIGEST_ALTERNATIVES` 要补新字段条目，否则 `:552-556` 的叶子覆盖断言直接红 | **必须改**（默认值进 canonical JSON） |
| 幂等键影响 | 无 | 所有历史 `spec_digest`（存于 `api_service/routers/tasks.py` 的幂等表）与新 spec 不再可比，老 `Idempotency-Key` 重放语义改变 | 无（字段集合没变，但同一 payload 的 digest 值全变） |
| API / MCP 客户端影响 | 只有「语义」变：不传 `device.engine` 的调用方从 Firefox 变 Chromium | 客户端要学新字段；不学也不会坏（有默认值），但两套表达（`engine` 与 `primary_engine`）必然长期并存 | 客户端不传也一样变；但 `auto` 变成「必须显式写」才可达，枚举里留着一个事实上不可达的默认值 |
| 回滚成本 | **一行**（配置开关切回 firefox 即可，见 3.4） | 高（要回滚字段 + schema + 快照 + 幂等） | 中（要回滚默认值 + 黄金摘要） |
| 必须同批改的测试 | `tests/test_driver_selector.py`（SELECT_CASES 里所有 auto 用例期望反转）、`tests/test_engine_planner.py:279,281` | 上面两项 + `tests/test_engine_spec.py` + `api_service/tests/test_api_contract.py` + `api_service/tests/test_mcp_tools.py:413-417` | `tests/test_engine_spec.py:34` + planner 两处 + selector 用例 |

### 3.3 推荐：方案 (i)，但规则要写准

**推荐 (i)**，理由按权重：

1. **它是唯一能保住「字段面冻结」的方案**。`spec.py` 头部把字段/默认值变更定义为破坏性契约变更（`:13-14`），而这次要改的是**行为**，不是**形状**。
2. **回滚成本决定灰度能不能做**。方案 (i) 的回滚是改一个常量/环境变量；方案 (ii) 的回滚要动 schema 与幂等摘要，实操上等于"再发一版"。
3. **`auto` 本来就该是"自动"**，它现在硬绑 Firefox 是历史包袱（`selector.py:112-114`）。把它真正做成"自动（按可用性 + 设备 UA 家族）"，比新增一个 `primary_engine` 更符合语义，也顺手消掉 `oauth_login.py` 的第二套判定。

**规则必须写成两段，别写成一刀切 "auto→chromium"**：

- **(i-a) 一刀切**：`auto` → Chromium（Chrome 可解析时），否则 Firefox。实现最省，但会把「Safari/WebView UA 的设备」也推到 Chromium 内核——而项目自己明确说过不要这么做：`libs/oauth_login.py:325-331` 的文档串写着「Safari/移动应用 WebView UA 沿用项目既有默认分支走 Firefox……避免出现 Safari UA + Chromium」。iPhone 设备占设备库 20.1%（497/2474），这批 UA 恰好多为无浏览器标记的 WebKit UA。
- **(i-b) UA 家族优先 + Chrome 兜底（推荐给 T2 裁决）**：把 `libs/oauth_login.py:324-341` 的 `device_kernel_family()` 提升为**全局共享规则**（落到 `libs/browser_driver/selector.py` 或 `libs/device_config.py`），`auto` 改为「按设备 UA 家族选内核；Chromium 家族且 Chrome 不可解析时回退 Firefox；Firefox 家族保持 Firefox」。这样 OAuth 与任务侧第一次共用同一个真相，也不用再维护两套。
  > 这条规则的**最终取值属于 T2（指纹一致性）的裁决范围**，T3 只锁「规则住在哪、谁调用、怎么回滚」，不替 T2 拍 UA 家族的取舍。

无论 (i-a) 还是 (i-b)，实现落点是同一处：`select_engine()`（`libs/browser_driver/selector.py:70-122`）。建议的签名演进：

```python
def select_engine(
    engine: str = ENGINE_AUTO,
    driver_pref: str | None = None,
    chrome_flag: bool | None = None,
    target_url: str | None = None,
    proxy: str | None = None,
    firefox_available: bool = True,
    chromium_available: bool = True,      # 新增，keyword 带默认值，向后兼容
    device: dict | None = None,           # 仅 (i-b) 需要；用于 UA 家族
) -> tuple[str, str]: ...
```

三个调用点必须同批改：`libs/KunScan.py:436-443`、`libs/kunkun_engine/session.py:255-263`、`libs/browser_driver/__init__.py:196-204`。`tests/test_driver_selector.py:130-137` 用的是 6 个位置参数，新增 keyword-only 参数不会破坏它。

### 3.4 灰度开关（沿用既有范式）

`config/configs.py:205-207` 已有 `BROWSER_DRIVER` / `BROWSER_DRIVER_ALLOWED` / `BROWSER_DRIVER_ENV` 三元组与解析函数 `resolve_browser_driver()`（`:466-476`，优先级：显式值 > 环境变量 > 常量）。照抄一份：

```python
PRIMARY_ENGINE = "chromium"                 # auto 的解析目标
PRIMARY_ENGINE_ALLOWED = ("chromium", "firefox")
PRIMARY_ENGINE_ENV = "KUNKUN_PRIMARY_ENGINE"
```

- `KUNKUN_PRIMARY_ENGINE=firefox` = 一键回到迁移前行为（`auto` 仍解析为 Firefox）；
- 不做第二套 N 值开关；`auto/chromium/firefox` 三值仍只在 spec/UI 层表达。

### 3.5 顺手必须收掉的「第二个真相」

| 位置 | 现状 | 建议 |
|---|---|---|
| `libs/kunkun_engine/planner.py:373-377` | `_resolve_planned_engine` 把 `auto` 判成 Firefox，与运行时判定**各自硬编码** | 改为调用共享解析（同 `select_engine`），保证「预览说 Chromium，跑起来也是 Chromium」 |
| `libs/kunkun_engine/planner.py:483-487` | 预览 warning 文案写死「auto 沿用旧 GUI 默认 Firefox 内核」 | 文案改成「auto 解析为 X（依据 PRIMARY_ENGINE / Chrome 可用性）」，并把 X 填进 warning |
| `libs/KunScan.py:408-410` | `should_use_chromium_for_device()` 恒等于 `bool(chrome)`，函数名骗人 | 若走 (i-b)，改为按内核家族判定；否则至少在 docstring 写明「本函数只表达 GUI 勾选」 |
| `libs/oauth_login.py:342-347` | OAuth 的独立判定（不经 `select_engine`） | 保留其「跟随设备 UA 家族」的本意，但把 `device_kernel_family` 抽出共享，避免第三次复制 |

---

## 四、API / MCP 面

### 4.1 字段面：一个不动、两个要动

| 对象 | 现状 | 本次动作 |
|---|---|---|
| `BrowserStatus.firefox_available / chromium_available / available` | `api_service/models.py:103-110`，由 `api_service/routers/meta.py:63-79` 填值 | **字段不动**（`api_service/tests/test_api_meta.py:136-141` 断言字段集合）；只改 `available`/就绪口径的用法（见 4.4） |
| `Capabilities.browser_engines` | `api_service/models.py:239`，从 `BrowserEngine` 枚举生成（`meta.py:218`） | **不动**：值域仍是 `["auto","chromium","firefox"]` |
| `TaskSpec.device.engine` | `spec.py:406-408` | **不动**（方案 (i)） |
| `TaskSpec` 的 OpenAPI `default` | 由 pydantic 生成 | 不动 |

### 4.2 OpenAPI 契约快照：位置与更新方式

- 快照本体不是独立 JSON 文件，而是**测试里的常量**：`api_service/tests/test_api_contract.py`，包括端点集合 `CORE_ENDPOINTS`（`:39-58`）、14 个错误码 `EXPECTED_ERR_CODES`（`:60-76`）、`TaskSpec` 分组字段 `TASK_SPEC_GROUP_FIELDS`（`:95-114`，`DeviceSpec` 在 `:101-108`）、结果最小集（`:126-141`）。
- 方案 (i) 下**这套快照一行都不用改**——这是选它的第 4 个理由。
- 只有走方案 (ii) 才需要改 `TASK_SPEC_GROUP_FIELDS["DeviceSpec"]`（加 `primary_engine`）+ 补一条 schema 默认值断言。

### 4.3 MCP：不需要新参数

- `kunkun_run_task` 的 `inputSchema` 直接由 `TaskSpec.model_json_schema()` 生成并内联 `$defs`（`api_service/tools.py:15-18,285-315`，`RUN_TASK_INPUT_SCHEMA` 在 `:1189`）。**方案 (i) 不改 spec，所以 MCP schema 零改动**。
- 10 个工具无一处需要暴露「内核」参数：内核是任务内配置，不是工具切换项。现有 `api_service/tools.py` 里连 `firefox`/`chromium` 字样都没有（唯一相关文案是 `_STATUS_DESCRIPTION` 里的「浏览器内核可解析性」），无需改。
- 唯一可见变化：`kunkun_preview_task` 的 `warnings` 会是新文案（`api_service/routers/tasks.py:446,853-867` 把 `plan.warnings` 透传出去）。属于提示文本变化，不是 schema 变化。

### 4.4 Chrome 不可用时到底返回什么

**推荐：不新增错误码，仍用 `browser_launch_failed`（502），只把「何时发现」和「提示什么」改掉。**

| 项 | 现状 | 建议 |
|---|---|---|
| 错误码集合 | 14 个且被快照冻结（`api_service/tests/test_api_contract.py:60-76`、`libs/kunkun_engine/errors.py:34-50`） | 不加第 15 个码。加码 = 改快照 + 改 `ERR_CODE_HTTP_STATUS`（`errors.py:59-74`）+ 所有客户端错误映射表 |
| 驱动层映射 | `DriverErrorKind.LAUNCH → "browser_launch_failed"`，其余 → `internal_error`（`libs/browser_driver/errors.py:51-53`） | 不变 |
| 发现时机 | Chrome 缺失时先 `resolve_chrome_path()` 返 None（`libs/browser_driver/nodriver_backend.py:1013-1020` 交给 nodriver 自动发现），最终在 launch 处失败 → `DriverError.launch`（`libs/browser_driver/__init__.py:206-216`） | 保留这条路径，但**把 hint 写成人话**：「未找到 Chrome/Chromium：安装 Chrome、设置 `KUNKUN_CHROME_PATH`，或把内核切回『仅 Firefox』」 |
| `/healthz.ready` | `ready = browser.available`（= firefox 或 chromium 任一），`api_service/routers/meta.py:135-139` | **改成以主内核为准**：`auto`/`chromium` 时要求 `chromium_available`；否则「健康但每个任务都失败」，探针会把坏机器当好的。`available` 字段保留原义（至少一个可解析）以免破坏字段契约 |
| `browserStatus.available` 语义 | 「至少一种内核可解析」 | 不改含义，只改 `ready` 的判定表达式——这是「新增能力」而非「改字段」 |

设计原则一句话：**Chrome 缺失是「环境未就绪」，不是「新的一类业务错误」**。用 503 的就绪位 + 502 的启动失败 + 可读 hint 表达，比加码更省客户端成本。

---

## 五、打包与依赖

### 5.1 现状

| 事实 | 证据 |
|---|---|
| Windows 打包用 `build.ps1` 直调 pyinstaller，`--add-data` 五行：`ui`、`ui_web`、`img`、`js/DeviceDataEncode.json`、`firefox` | `build.ps1:24-28`（`firefox` 是 `:28`） |
| macOS/Linux 走 `kunkun.spec`，datas 来自 `collect_packaged_datas()` | `build.sh:7`、`kunkun.spec:14-19` |
| 打包目录白名单 `("ui","ui_web","img","js","firefox")` | `tools/pyinstaller_datas.py:14` |
| `firefox/` 实测 308MB（`du -sh`），且不进 Git（`.gitignore:99`） | 本地实测 + `.gitignore:99`、`README.md:108` |
| Chrome **不是打包物**：解析顺序 = `KUNKUN_CHROME_PATH` → `PATH`(`which`) → 平台标准安装目录 → Playwright 缓存 | `libs/browser_paths.py:178-196`（候选见 `:32-56`） |
| 打包一致性测试**没有**任何 firefox 断言（只断言 ui_web 必进、DeviceDataDecode 必不进） | `tests/test_packaging_datas.py:19-28,31-58` |

### 5.2 Chrome 缺失时的运行时检查与用户可读提示

现状是「静默降级 + 最终一句启动失败」：`resolve_chrome_path()` 返 `None` → `_resolve_browser_executable()` 交给 nodriver 自动发现（`nodriver_backend.py:1013-1020`）→ 失败才抛 `DriverError.launch`（`libs/browser_driver/__init__.py:207-216`），hint 只有「检查浏览器可执行文件、代理与 user_data_dir 配置」——对普通用户等于没说。

建议三处补检查，**都不改错误码**：

1. **启动即提示**（GUI）：`CHROME_PATH`（`libs/KunScan.py:399`）为 `None` 时，`browserHintLabel` 直接显示「Chrome 未找到 · 自动回退 Firefox」并置 `status="warning"`；用户在「仅 Chrome」下点运行时，用 `runValidationLabel`（`libs/KunScan.py:3768`）拦一句「当前内核为『仅 Chrome』但未检测到 Chrome/Chromium」。
2. **服务即提示**（API）：`/healthz` 的 `browser.chromium_available=false` + `ready=false`（见 4.4），外加一条 `warnings` 文案（`api_service/routers/resources.py` 已有 warnings 字段范式）。
3. **失败即提示**（CLI/打包态）：`DriverError.launch` 的 hint 换成 5.4 节那句可执行建议。

### 5.3 「Firefox 是否还随包分发（308MB）」的决策

| 选项 | 收益 | 代价 | 是否推荐 |
|---|---|---|---|
| 立即移除 `firefox/` | 发行包 −308MB | ① 显式「仅 Firefox」在没有 Firefox 的机器上直接不可用；② OAuth 会对 Safari/WebView UA 设备（iPhone 占 20.1%）走 Firefox 分支（`libs/oauth_login.py:603` → `:342-347` → `:325-341`），这批设备立刻无法登录；③ 当前 Firefox 是回退内核，移除后「回退」变成「用户自备」 | 否 |
| 保留到本版发完，下一版再移除 | 本版把「Chrome 为主」跑通，问题可归因；体积优化独立可回滚 | 多带一版 308MB | **是** |
| 永不移除 | 零风险 | 永久背 308MB | 否（除非 Firefox 长期保持高使用率） |

移除时的**前置条件清单**（写进下一版任务单）：

1. `tools/pyinstaller_datas.py:14` 从 `PACKAGED_DATA_DIRS` 去掉 `"firefox"`（`tests/test_packaging_datas.py` 无断言，不会红）；
2. `build.ps1:28` 删 `--add-data=firefox:firefox`（测试亦无断言）；
3. `kunkun.spec:16-19` 注释同步（那里写着 datas 含 `firefox/`）；
4. `resolve_firefox_path()`（`libs/browser_paths.py:147-175`）继续保留 ms-playwright 缓存与 `PATH` 兜底——移除打包物不等于禁止用户自装；
5. GUI 在 `BROWSER_PATH is None` 时把「仅 Firefox」选项置灰并给 tooltip，而不是让用户选了再失败；
6. `libs/oauth_login.py` 的 Safari/WebView → firefox 分支要有兜底（Firefox 缺失时降级到 Chromium 并提示），否则 iPhone 设备登录会整片失败。

---

## 六、文档面：「默认 Firefox」表述清单

逐条给文件、原文片段、建议改法（行号为当前 HEAD）。

| # | 文件:行 | 原文片段 | 建议改法 |
|---|---|---|---|
| 1 | `README.md:3` | 「浏览器驱动层由 nodriver（Chromium，CDP 直连）与 Playwright（Firefox 内核 + Chromium 回滚通道）双后端构成」 | 改为「主内核为 Chromium（nodriver 驱动，Playwright 回退），Firefox 为可选/回退内核」 |
| 2 | `README.md:8` | 「nodriver（Chromium，CDP 直连，默认）+ Playwright（Firefox 内核与 Chromium 回滚通道）」 | 这里的「默认」指**驱动**默认，容易与**内核**默认混淆；拆成两句：「驱动默认 nodriver；内核默认 Chromium」 |
| 3 | `README.md:37` | 「系统 Chrome/Chromium（nodriver 驱动使用，自动解析安装路径）」 | 升级为**硬要求**：「系统 Chrome/Chromium（主内核，必需；自动解析安装路径）」 |
| 4 | `README.md:38` | 「Playwright 浏览器运行环境（Firefox 内核与 Chromium 回滚通道使用）」 | 改为「**可选**：仅在选用 Firefox 内核或显卡兼容回退时需要」 |
| 5 | `README.md:47` | 「如需要安装 Playwright 浏览器（Firefox 内核与回滚通道）」 | 保留，补一句「不再默认安装」 |
| 6 | `README.md:53` | 「nodriver 直接驱动系统已安装的 Chrome/Chromium，不需要额外下载浏览器」 | 补「这是默认主力路径」 |
| 7 | `README.md:60` | 「# 默认：Chromium 走 nodriver，Firefox 恒走 Playwright」 | 改为「# 内核默认 Chromium；Firefox 需显式选择」，并把回滚命令语境改成「回到 Firefox 主内核」 |
| 8 | `README.md:69` | 整条内核规则：「engine=auto 且 Firefox 可用时走 Firefox（Playwright）；勾选外部浏览器或 engine=chromium 时走 Chromium……」 | **按新 R1–R5 表整体重写**（auto 的解析目标改为 Chromium 优先），并补 `KUNKUN_PRIMARY_ENGINE` 开关说明 |
| 9 | `README.md:108` | 「`firefox/` 浏览器二进制不进入 Git」 | 追加「（下一版起也不再随发行包分发）」 |
| 10 | `docs/plans/2026-11-23-kunkun-nodriver-migration-plan.md:30` | 「`auto` 与「未勾选 Chrome」都走 **Firefox**……也就是说 **Firefox 是主力内核，Chromium 是可选内核**」 | 加历史注记「（2026-11-24 起该结论被 PLAN-20261124-CHROME-PRIMARY 反转）」；顺手把失效行号 `libs/KunScan.py:243` 更正为 `:408` |
| 11 | 同文件 `:51` | 「`auto` 语义等价于 Firefox（`libs/KunScan.py:243`）」 | 同上，行号更正 + 注记 |
| 12 | 同文件 `:526` | 「是否把默认内核从 Firefox 改为 Chromium \| **否**——单独立项」 | 改为「**是**——已立项 PLAN-20261124-CHROME-PRIMARY」 |
| 13 | `.claude/skills/kunkun-api/SKILL.md:123` | 「`device.engine` \| `auto` \| `auto`/`chromium`/`firefox`；本机无 Playwright 浏览器时用 `chromium`（系统 Chrome）」 | 改为「默认 `auto` = 解析为 Chromium（Chrome 不可用才回退 Firefox）；要 Gecko 必须显式 `firefox`」 |
| 14 | `.claude/skills/kunkun-api/SKILL.md:237` | 「**浏览器缺失**：本机若无 Playwright 浏览器……`firefox` 不可用……此时用 `device.engine="chromium"`」 | 反转口径：`chromium` 是默认路径，**Chrome 缺失才是主失败场景**；Firefox 缺失只影响显式 `firefox` |
| 15 | `docs/plans/2026-11-23-kunkun-api-service-plan.md:239` | 「`engine` \| enum：`auto\|chromium\|firefox`，默认 `auto` \| 规则同 `should_use_chromium_for_device`（`KunScan.py:703`）」 | 行号已漂移（现 `:408`）；改为「规则见 `libs/browser_driver/selector.py` 的 R1–R5 表」 |
| 16 | `docs/plans/2026-11-23-kunkun-api-service-plan.md:857` | 「`browser_launch_failed` \| `browser_paths.resolve_firefox_path` 返回 `None`、Playwright 缓存」 | 改为「`resolve_chrome_path()` 返回 `None`（主内核）或 Playwright 缓存缺失（仅 Firefox）」 |
| 17 | `docs/plans/2026-11-23-kunkun-api-service-plan.md:840` | 「白名单 `("ui","img","js","firefox")`」 | 已漂移（现为 `("ui","ui_web","img","js","firefox")`）；移除 firefox 时同步删掉该项 |
| 18 | `CHANGELOG.md` | 本次变更照 project 规范必须新增条目（`README.md:119`：每次修改同步版本号 + 配置说明） | 新增「内核默认改为 Chromium」条目，并注明 `SPEC_DIGEST_GOLDEN` **未变**、`auto` 语义变化、回滚开关 |

> WebUI 面（同属"配置/UI"层，顺带登记）：`ui_web/js/store.js:29` 的默认值 `'device.engine': 'auto'` 与 `ui_web/js/views/run.js:31-35` 的 `ENGINE_OPTIONS`（`自动 auto` / `Chromium` / `Firefox`）在方案 (i) 下**代码不用改**，但 `run.js:32` 的文案建议与桌面端统一为「自动（优先 Chrome）」，避免两个前端对同一个 `auto` 给出不同暗示（`:108` 是它在高级参数里的落点）。

---

## 七、收尾：改动点 × 层 × 破坏面 × 是否需灰度

| # | 改动点 | 层 | 证据（落点） | 破坏面 | 需灰度？ |
|---|---|---|---|---|---|
| 1 | 新增 `browserEngineComboBox`，`chromeCheckBox` 下移隐藏 | 桌面 UI | `ui/GUI.ui:713-718`、`libs/KunScan.py:198-207,3051-3060` | 低（组内仍 4 控件/总数 25） | 否 |
| 2 | `ADVANCED_PARAM_GROUPS` 槽位替换 | 桌面 UI | `libs/KunScan.py:198-207` | 中（`tests/test_ui_run_view.py:102-117` 是唯一守门人） | 否 |
| 3 | a11y 名 + Tab 链插入 | 桌面 UI | `libs/KunScan.py:2854-2874` | 低 | 否 |
| 4 | `chromeChange` 改兼容垫片 + 删死 messagebox | 桌面 UI | `libs/KunScan.py:2514-2528` | 低 | 否 |
| 5 | `browserHintLabel` 运行时文案 | 桌面 UI | `ui/GUI.ui:119-121`、`libs/KunScan.py:3208` | 低 | 否 |
| 6 | `setting.ini` 新增 `browserEngine` | 持久化 | `libs/KunScan.py:1399-1467` | 低（`chrome` 现在根本不落盘，属净增） | 否 |
| 7 | `auto` 解析规则改写 + `chromium_available` 入参 | Spec/驱动 | `libs/browser_driver/selector.py:70-122`、三处调用点 | **高**：`tests/test_driver_selector.py` 的 auto 用例期望整体反转 | **是**（`KUNKUN_PRIMARY_ENGINE`） |
| 8 | `_resolve_planned_engine` + 预览 warning 同源 | Spec/planner | `libs/kunkun_engine/planner.py:373-377,483-487` | 中：`tests/test_engine_planner.py:279,281` 必须同批改 | 是（同一开关） |
| 9 | `should_use_chromium_for_device` 语义澄清 | 驱动 | `libs/KunScan.py:408-410` | 中：OAuth 间接依赖（`libs/oauth_login.py:342-347`） | 是 |
| 10 | `device_kernel_family` 提升为共享规则 | 驱动 | `libs/oauth_login.py:324-341` | 中（T2 裁决取值） | 是 |
| 11 | `/healthz.ready` 改为按主内核判 | API | `api_service/routers/meta.py:135-139` | 中：`api_service/tests/test_api_meta.py:162-175` 的 503 用例语义要复核 | 否（语义更严格，不破坏字段） |
| 12 | launch 失败 hint 可读化 | API/驱动 | `libs/browser_driver/__init__.py:207-216`、`libs/browser_driver/errors.py:51-53` | 低（错误码不变） | 否 |
| 13 | 打包 datas 是否去 `firefox` | 打包 | `build.ps1:28`、`tools/pyinstaller_datas.py:14`、`kunkun.spec:16-19` | 高（若本版就删） | 本版**不删** |
| 14 | 文档 18 条口径修正 | 文档 | 见第六节 | 低 | 否 |
| 15 | `SPEC_DIGEST_GOLDEN` | Spec | `tests/test_engine_spec.py:34` | **0**（方案 (i) 不动） | — |
| 16 | OpenAPI / MCP schema 快照 | API | `api_service/tests/test_api_contract.py:95-114` | **0**（方案 (i) 不动） | — |

### 推荐组合方案（一句话版）

> **UI 三选（C 方案）+ ini 新键不进白名单 + Spec 保持 `auto` 只改解析规则（(i)，取值由 T2 定 (i-a)/(i-b)）+ `/healthz.ready` 按主内核判 + 本版保留 `firefox/` 分发 + 文档 18 条同批改**，全部能力由一个 `KUNKUN_PRIMARY_ENGINE` 开关兜住回滚。

三条硬性配比（少一条就不该开工）：

1. **第 7、8、9 项必须同批提交**。只改 `selector` 不改 planner，会出现「预览说 Firefox、实跑 Chromium」的静默漂移；只改 `selector` 不改 `should_use_chromium_for_device`，OAuth 会继续按旧规则选内核。
2. **第 13 项（删 firefox）不得与本次同版**。它会让 iPhone/Safari-UA 设备（20.1%）与 OAuth Firefox 分支在没有 Firefox 的机器上直接不可用，而这两个问题的验证成本远高于一版 308MB。
3. **第 11 项（`/healthz.ready`）必须与第 7 项同版**。否则灰度期间探针会把「Chrome 缺失」的机器判成健康，把一次可预期的环境问题放大成整批任务 502。

### 执行前需确认的三件事

1. **`auto` 的取值规则由 T2 定**：本文档只锁 (i) 这个方案形态与落点；「一刀切 Chromium」还是「UA 家族优先」需要 T2 用指纹对照数据给结论（`docs/reports/nodriver_fingerprint_compare_*.json` 已有基线）。
2. **iPhone/Safari-UA 设备的期望内核**：`libs/oauth_login.py:325-331` 的既有判断（Safari UA 不配 Chromium）是否继续成立？若成立，(i-a) 一刀切方案直接出局。
3. **`setting.ini` 是否值得补全量回填**：本次明确不做（只保证新键写入），用户重启后界面回到「自动」是可接受现状还是必须修，需要产品确认。
