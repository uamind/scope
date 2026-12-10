# 项目改名 · 换图标 · 换介绍：候选方案

> 状态：待 YG 选型。选完后按「落地清单」一次性改名（代码 / 图标 / 文案同批）。
> 预览图：`design/branding/preview/compare-sheet.png`（每行一个方案：256 深色 / 256 浅色 / 64 / 32 / 16，最后一行是现有 logo 对照）

## 现状（改造前）

| 项 | 现值 | 位置 |
| --- | --- | --- |
| 英文名 | `KunKun` | `config/configs.py: APP_NAME`、`api_service/main.py` FastAPI title |
| 中文名 | `万能扫码器`（副名 `然专用`） | `config/configs.py: APP_NAME_ZH / APP_ALTERNATE_NAME_ZH` |
| 窗口标题 | `KunKun` | `ui/GUI.ui` + 生成的 `ui/GUI.py` / `ui/GUI_ui.py` |
| Web 控制台标题 | `KunKun · Ops 控制台` | `ui_web/index.html` |
| 包名 | `kunkun` | `pyproject.toml`、`uv.lock`、`kunkun.spec` |
| 图标 | 蓝青渐变底 + 白色 K 字标 + 黄点 | `img/logo*.svg/.png/.ico`、`scripts/generate_icons.py` |

**必须一起改、且容易被漏的点**：`tests/test_packaging_datas.py` / `SPEC_DIGEST_GOLDEN` 对 spec 与 datas 做断言；`KUNKUN_BROWSER_DRIVER`、`KUNKUN_BROWSER_PROBE`、`KUNKUN_BROWSER_PROBE_TIMEOUT` 三个环境变量；`kunkun_engine` 包目录名；`kunkun-device-manager` 打包产物名；`[tool.kunkun.release]` 段名；API/MCP 的 Bearer token 与报告文件名前缀保持不动（属对外契约，改名不要碰）。

---

## 方案 A · 靶心（推荐）

- **名称**：`Scope` / `ScopeOps`，中文 **巡界**
- **图标**：白色靶环 + 青色内环 + 黄色靶心，左右两条半透明缺口暗示扫码线
- **介绍（短）**：巡界 Scope — 面向移动端环境的指纹浏览器任务台：设备伪装、指纹注入、验证码识别、批量上粉与可审计的任务报告，一套引擎同时服务桌面、Web 控制台与 API。
- **介绍（长）**：把「扫码 → 上粉 → 出报告」这条链路做成可复用的执行引擎。桌面端负责编排与巡检视图，Web 控制台负责远程盯盘，API / MCP 负责把能力交给其它系统；设备、代理、指纹、内核四层配置全部落到单一样板，任务产物按次归档。
- **气质**：精确、监控感、目标感；和现有深色 Ops 控制台（`#2f6fe0` 主色 + 青色高光）天然同源。
- **风险**：`Scope` 在英文里过于泛用（搜不到人），建议 `ScopeOps` 或中文名做主识别。

## 方案 B · 信号台

- **名称**：`Signal` / `SignalDeck`，中文 **讯台**
- **图标**：左右对称的声波/信号弧，中心黄点；左侧白、右侧青，表示「双向通道」
- **介绍（短）**：讯台 SignalDeck — 多账号、多设备的移动端会话中台：一台机器调度 N 个独立指纹环境，代理与内核随时切换，全程可观测。
- **介绍（长）**：核心不是「扫一次码」，而是「维持 N 条稳定通道」。每个环境独立资料目录、独立代理、独立指纹，崩溃自动回收；带 CDP 中继，外部 Playwright / Puppeteer / CDP 客户端都能接管同一实例。
- **气质**：通讯、广播、多路并发。适合你想强调「规模化调度」而不是「扫码动作」。
- **风险**：`Signal` 与同名加密通讯软件重名，署名时需带后缀。

## 方案 C · 鹰眼

- **名称**：`Iris` / `IrisOps`，中文 **鹰眼**
- **图标**：白色眼形轮廓 + 紫色虹膜 + 黄色虚线光圈（视觉 AI 识别）
- **介绍（短）**：鹰眼 Iris — 给自动化装上眼睛：验证码、自动回复、页面状态全部由视觉识别判断，识别失败自动重试并留证。
- **介绍（长）**：把「看得懂页面」当作第一能力。截图 → 多 Key 轮询的视觉模型 → 坐标点击，失败有冷却与降级；每条判断都落截图，事后可复盘。
- **气质**：视觉识别、监控、审视。最贴合项目里最重的那块（`libs` 里的验证码/自动回复识别 + 截图留证）。
- **风险**：眼睛类图标在工具赛道非常饱和，辨识度靠配色（紫）撑。

## 方案 D · 指纹

- **名称**：`Trace` / `TraceLab`，中文 **迹线**
- **图标**：多层指纹弧 + 中心黄点
- **介绍（短）**：迹线 Trace — 指纹环境的实验室：一台机器上并行的 N 个「干净身份」，UA、Canvas、WebGL、触摸、时区逐项可对齐、可对比、可回归。
- **介绍（长）**：以「指纹一致性」为主卖点。内置指纹驱动对比、运行时对比、采集矩阵等脚本，能对同一台设备的多个内核做逐项打点，输出差异报告。
- **气质**：身份、隐匿、实验室。偏技术向、偏内行。
- **风险**：指纹语义容易被误读成生物识别/安全风控方向，对外介绍要写清楚是「浏览器指纹」。

## 方案 E · 棱镜

- **名称**：`Prism`，中文 **棱镜**
- **图标**：极简白箭头 + 右侧三色出射光条（蓝 / 青 / 橙），纯深色底
- **介绍（短）**：棱镜 Prism — 一次输入，多路输出。同一份任务规格同时跑桌面、Web、API 三种入口，结果口径完全一致。
- **介绍（长）**：强调「单一真相」：TaskSpec 一份契约、错误码一套、结果最小集一套、报告格式一套。所有入口都只是同一内核的外壳。
- **气质**：工程感、极简、偏开发者工具。最克制、最不像「黑产工具」的一个。
- **风险**：`Prism` 重名最严重（设计/图表/ORM 都叫这个），几乎必须加后缀。

## 方案 F · 光栅

- **名称**：`Strobe` / `Scanwave`，中文 **光栅**
- **图标**：白青条形码柱 + 黄色扫描线 + 青点
- **介绍（短）**：光栅 Strobe — 条码/二维码/页面状态一次扫穿，扫完即出结构化结果与截图证据。
- **介绍（长）**：最直白的「扫码器」继承者，把项目最原始的用途说透，同时用紫红配色甩掉旧蓝青印象。
- **气质**：直接、识别度高、功能即名字。
- **风险**：太贴「扫码」，会框住未来往指纹/调度方向的想象；紫红在深色桌面里略跳。

---

## 选型建议

| 你更想强调 | 选 |
| --- | --- |
| 调度规模 / 多账号并发 | **B 讯台 SignalDeck** |
| 视觉识别 / 自动化决策能力 | **C 鹰眼 Iris** |
| 指纹一致性与技术深度 | **D 迹线 Trace** |
| 工程整洁 / 给开发者看 | **E 棱镜 Prism** |
| 保留「扫码」认知、最快被记住 | **F 光栅 Strobe** |
| 稳妥、和现有深色 Ops 视觉最搭 | **A 巡界 Scope**（我的默认推荐） |

## 落地清单（选定后一次性执行）

1. `config/configs.py`：`APP_NAME` / `APP_NAME_ZH` / `APP_ALTERNATE_NAME_ZH` / 描述文案。
2. `pyproject.toml`：`[project] name`、`description`、`[tool.<newname>.release]`；同步 `uv.lock`。
3. `scripts/generate_icons.py`：换成选中方案的绘制参数，跑一遍产出 `img/logo-{16..256}.png`、`logo.ico`、`logo.svg`（第二套 `logo2.*` 作浅色/副品牌变体）。
4. `ui/GUI.ui` → `python scripts/generate_qt_ui.py` 生成 `ui/GUI.py`、`ui/GUI_ui.py`（窗口标题、关于页文案）。
5. `ui_web/index.html` 的 `<title>` 与顶栏品牌名；`design/tokens.json` 的 `meta.name`。
6. `api_service/main.py` 的 FastAPI `title`；MCP server 名称。
7. `kunkun.spec` 的 `name` / `icon`、`build.ps1` / `build_device_manager.*`；跑 `tests/test_packaging_datas.py` 与 `SPEC_DIGEST_GOLDEN` 更新。
8. README 首段、`CHANGELOG.md` 新版本条目、`docs/` 里引用了旧名的地方。
9. 环境变量与包目录是否改名：`KUNKUN_*` → `<NEW>_*`、`libs/kunkun_engine` → `libs/<new>_engine`。**建议做兼容读取**（旧变量名仍生效，日志提示迁移），避免已经写死在脚本/部署里的调用静默失效。
