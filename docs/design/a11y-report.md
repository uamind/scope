# 可访问性与视觉一致性基线（T8）

> 范围：方案 A · Ops 控制台 —— 深色高密度桌面（PySide6 + QSS）与同源 WebUI（`/ui`，原生 ES Modules）。
> 检查器：`scripts/check_visual_tokens.py`（颜色来源 + WCAG 2.1 对比度，可独立运行，违规退出码 1）。
> 测试：`tests/test_ui_visual_baseline.py`（截图基线、令牌键集、报告新鲜度、声明与代码一致性）。
> 视觉基准：`docs/design/ui-preview/option-a.png`、`option-a-adv.png`；
> 实现截图：`impl-desktop-*.png`（1440×900，4 张）、`impl-web-*.png`（≥1280×800，3 张）。
> 口径：令牌唯一来源 `design/tokens.json` → `scripts/build_theme.py` 生成 QSS 与 `ui_web/tokens.css`；
> 颜色/圆角/字号只允许引用令牌或 `app.css` 组件类。

## 1. 摘要

| 维度 | 结论 |
| --- | --- |
| 颜色来源 | 3 个样式文件共 394 个字面颜色，全部来自 `design/tokens.json` 或中性灰（`app.css` 0 个字面颜色） |
| 正文对比度 | 20 项（2 主题 × 10 个地面）全部 ≥4.5:1，最低 11.04:1（深色选中行） |
| 按钮 / 控件对比度 | 16 项全部达标；深色危险按钮由 2.78:1 修复到 6.96:1（原 D1 已关闭，见 5.1） |
| 建议项对比度 | 20 项中 16 项达标；仅 `text/subtle` 占位 / 禁用 4 项低于 4.5:1（WCAG 1.4.3 豁免，见 5.2） |
| 键盘可达 | Web 全链路 Tab 可达、任务行 Enter/Space 打开抽屉、抽屉 tab 支持方向键；桌面关键路径显式 `setTabOrder`（S13 已修复，见 3.2） |
| 焦点可见 | 两套主题焦点描边 ≥3:1（深 4.11 / 浅 5.92）；桌面只有 1px 边框（见 3.3、S5） |
| 空状态朗读 | 路由级空状态 `role="status"` 可播报；视图内空状态与表单错误缺 live region（见 4.4、S8、S11） |

## 2. 对比度

### 2.1 门禁口径

- **正文 ≥4.5:1**：`text/primary` 叠在 10 个真实地面（页面底、面板、卡片、输入框、悬停行、激活行、表头、表格行、斑马纹行、选中行）。
- **按钮 ≥3.0:1**：主按钮（primary / hover / pressed）、次级按钮、危险按钮的文字与底色。
- **控件与焦点 ≥3.0:1**：焦点描边对页面底与面板底、进度条对轨道（WCAG 1.4.11 非文本对比）。
- **建议项只记录不门禁**：次级文本 `text/muted`、占位/禁用 `text/subtle`、徽章文字 —— WCAG 对禁用控件有豁免，11px 徽章另有讨论空间，但不达标一律进第 5 节。
- 中性灰（r=g=b）允许直接出现在样式里，不占用语义令牌位；函数式颜色（`rgb()` / `hsl()` / `color-mix()`）与颜色关键字（`white` / `black` …）一律判违规，因为它们绕过了令牌。

### 2.2 自动生成的对比度基线

本节由 `uv run python scripts/check_visual_tokens.py --markdown` 生成，测试会逐行比对，请勿手改。

<!-- BEGIN:check_visual_tokens -->
#### 颜色来源（令牌一致性）

| 文件 | 字面颜色 | 函数式颜色 | 结论 |
| --- | --- | --- | --- |
| `js/style_dark.qss` | 197 | 0 | 全部来自令牌或中性灰 ✓ |
| `js/style_light.qss` | 197 | 0 | 全部来自令牌或中性灰 ✓ |
| `ui_web/app.css` | 0 | 0 | 无字面颜色（全部 `var(--令牌)`）✓ |

门禁 36 项：**36 通过** · 0 已知偏差 · 0 违规；建议项 20 项，其中 4 项低于 4.5:1（只记录，见第 5 节）。

#### 正文（阈值 ≥ 4.5:1）

| 主题 | 组合 | 前景 → 背景 | 对比度 | 阈值 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 深色 | 正文 @ 页面底色 | `#d7dce6` → `#0b0e14` | 14.05 | 4.5 | ✓ |
| 深色 | 正文 @ 面板 / 侧栏 / 顶栏 | `#d7dce6` → `#0f131b` | 13.52 | 4.5 | ✓ |
| 深色 | 正文 @ 卡片 / 浮层 | `#d7dce6` → `#141a24` | 12.69 | 4.5 | ✓ |
| 深色 | 正文 @ 输入框 | `#d7dce6` → `#0b1220` | 13.61 | 4.5 | ✓ |
| 深色 | 正文 @ 悬停行 | `#d7dce6` → `#151b26` | 12.55 | 4.5 | ✓ |
| 深色 | 正文 @ 激活 / 按下 | `#d7dce6` → `#16233c` | 11.40 | 4.5 | ✓ |
| 深色 | 正文 @ 表头底 | `#d7dce6` → `#0d1119` | 13.74 | 4.5 | ✓ |
| 深色 | 正文 @ 表格行 | `#d7dce6` → `#0f131b` | 13.52 | 4.5 | ✓ |
| 深色 | 正文 @ 斑马纹行 | `#d7dce6` → `#0d1119` | 13.74 | 4.5 | ✓ |
| 深色 | 正文 @ 选中行 | `#d7dce6` → `#16263f` | 11.04 | 4.5 | ✓ |
| 浅色 | 正文 @ 页面底色 | `#1e2433` → `#f7f8fb` | 14.59 | 4.5 | ✓ |
| 浅色 | 正文 @ 面板 / 侧栏 / 顶栏 | `#1e2433` → `#ffffff` | 15.49 | 4.5 | ✓ |
| 浅色 | 正文 @ 卡片 / 浮层 | `#1e2433` → `#fbfcff` | 15.10 | 4.5 | ✓ |
| 浅色 | 正文 @ 输入框 | `#1e2433` → `#ffffff` | 15.49 | 4.5 | ✓ |
| 浅色 | 正文 @ 悬停行 | `#1e2433` → `#f1f4f9` | 14.05 | 4.5 | ✓ |
| 浅色 | 正文 @ 激活 / 按下 | `#1e2433` → `#e8eef8` | 13.29 | 4.5 | ✓ |
| 浅色 | 正文 @ 表头底 | `#1e2433` → `#f1f4f9` | 14.05 | 4.5 | ✓ |
| 浅色 | 正文 @ 表格行 | `#1e2433` → `#ffffff` | 15.49 | 4.5 | ✓ |
| 浅色 | 正文 @ 斑马纹行 | `#1e2433` → `#f8fafc` | 14.81 | 4.5 | ✓ |
| 浅色 | 正文 @ 选中行 | `#1e2433` → `#e8eefe` | 13.35 | 4.5 | ✓ |

#### 按钮（阈值 ≥ 3.0:1）

| 主题 | 组合 | 前景 → 背景 | 对比度 | 阈值 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 深色 | 主按钮 primary | `#ffffff` → `#2f6fe0` | 4.70 | 3.0 | ✓ |
| 深色 | 主按钮 hover | `#ffffff` → `#3b7cf0` | 3.94 | 3.0 | ✓ |
| 深色 | 主按钮 pressed | `#ffffff` → `#255bc0` | 6.29 | 3.0 | ✓ |
| 深色 | 次级按钮 secondary | `#d7dce6` → `#141a24` | 12.69 | 3.0 | ✓ |
| 深色 | 危险按钮 danger | `#0b0e14` → `#ff6b6b` | 6.96 | 3.0 | ✓ |
| 浅色 | 主按钮 primary | `#ffffff` → `#4f46e5` | 6.29 | 3.0 | ✓ |
| 浅色 | 主按钮 hover | `#ffffff` → `#6366f1` | 4.47 | 3.0 | ✓ |
| 浅色 | 主按钮 pressed | `#ffffff` → `#4338ca` | 7.90 | 3.0 | ✓ |
| 浅色 | 次级按钮 secondary | `#1e2433` → `#fbfcff` | 15.10 | 3.0 | ✓ |
| 浅色 | 危险按钮 danger | `#ffffff` → `#b83232` | 5.93 | 3.0 | ✓ |

#### 焦点与控件（阈值 ≥ 3.0:1）

| 主题 | 组合 | 前景 → 背景 | 对比度 | 阈值 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 深色 | 焦点描边 @ 页面底 | `#2f6fe0` → `#0b0e14` | 4.11 | 3.0 | ✓ |
| 深色 | 焦点描边 @ 面板底 | `#2f6fe0` → `#0f131b` | 3.96 | 3.0 | ✓ |
| 深色 | 进度条 / 轨道 | `#2f6fe0` → `#16233c` | 3.34 | 3.0 | ✓ |
| 浅色 | 焦点描边 @ 页面底 | `#4f46e5` → `#f7f8fb` | 5.92 | 3.0 | ✓ |
| 浅色 | 焦点描边 @ 面板底 | `#4f46e5` → `#ffffff` | 6.29 | 3.0 | ✓ |
| 浅色 | 进度条 / 轨道 | `#4f46e5` → `#e8eef8` | 5.39 | 3.0 | ✓ |

#### 建议项（不门禁；4.5:1 仅为参考）

| 主题 | 组合 | 前景 → 背景 | 对比度 | 阈值 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 深色 | 次级文本 @ 页面底 | `#7f8a9d` → `#0b0e14` | 5.54 | 4.5 | ✓ |
| 深色 | 次级文本 @ 面板底 | `#7f8a9d` → `#0f131b` | 5.33 | 4.5 | ✓ |
| 深色 | 次级文本 @ 卡片底 | `#7f8a9d` → `#141a24` | 5.01 | 4.5 | ✓ |
| 深色 | 表头文本 | `#7f8a9d` → `#0d1119` | 5.42 | 4.5 | ✓ |
| 深色 | 占位符 / 禁用文字 | `#4d5768` → `#0b0e14` | 2.65 | 4.5 | ! 低于阈值（仅记录） |
| 深色 | 输入占位符 | `#4d5768` → `#0b1220` | 2.57 | 4.5 | ! 低于阈值（仅记录） |
| 深色 | ok 徽章 | `#38d39f` → `#0f2019` | 8.85 | 4.5 | ✓ |
| 深色 | run 徽章 | `#5aa2ff` → `#12213a` | 6.17 | 4.5 | ✓ |
| 深色 | fail 徽章 | `#ff6b6b` → `#2a1416` | 6.25 | 4.5 | ✓ |
| 深色 | wait 徽章 | `#7f8a9d` → `#151b26` | 4.95 | 4.5 | ✓ |
| 浅色 | 次级文本 @ 页面底 | `#666d7a` → `#f7f8fb` | 4.90 | 4.5 | ✓ |
| 浅色 | 次级文本 @ 面板底 | `#666d7a` → `#ffffff` | 5.21 | 4.5 | ✓ |
| 浅色 | 次级文本 @ 卡片底 | `#666d7a` → `#fbfcff` | 5.08 | 4.5 | ✓ |
| 浅色 | 表头文本 | `#666d7a` → `#f1f4f9` | 4.72 | 4.5 | ✓ |
| 浅色 | 占位符 / 禁用文字 | `#aab2c0` → `#f7f8fb` | 2.01 | 4.5 | ! 低于阈值（仅记录） |
| 浅色 | 输入占位符 | `#aab2c0` → `#ffffff` | 2.13 | 4.5 | ! 低于阈值（仅记录） |
| 浅色 | ok 徽章 | `#17694a` → `#e8f7ef` | 6.01 | 4.5 | ✓ |
| 浅色 | run 徽章 | `#2563eb` → `#eaf1fe` | 4.56 | 4.5 | ✓ |
| 浅色 | fail 徽章 | `#b83232` → `#fdecec` | 5.19 | 4.5 | ✓ |
| 浅色 | wait 徽章 | `#666d7a` → `#f1f4f9` | 4.72 | 4.5 | ✓ |
<!-- END:check_visual_tokens -->

## 3. 键盘可达

### 3.1 Web：Tab 顺序（登录门 → 外壳 → 视图）

| # | 元素 | 说明 |
| --- | --- | --- |
| 1 | `#loginToken` | 登录门（`role="dialog"`，未登录时唯一可达区域）：API Token 输入 |
| 2 | `#loginSubmit` | 登录门：进入控制台（`type="submit"`，回车等价） |
| 3 | 左栏 5 个导航项 | `#/run` → `#/tasks` → `#/devices` → `#/proxies` → `#/settings`（`<a>` 原生可聚焦） |
| 4 | API 文档外链 | `/docs`，`target="_blank" rel="noopener"` |
| 5 | `#refreshStatus` | 顶栏：刷新状态 |
| 6 | `#logoutButton` | 顶栏：退出登录 |
| 7 | `#viewRoot` 内控件 | 当前视图（表格行 `tabindex="0"`、按钮、输入框…） |

- `#viewRoot` 自身是 `tabindex="-1"`：不进 Tab 链，留作「路由切换后编程聚焦」的落点（目前未使用，见 S6）。
- 装饰性 SVG 全部 `aria-hidden="true" focusable="false"`，不占 Tab 位；导航项用 `aria-label` 给出中文名（图标按钮只有图标）。
- 登录门显示时整块 `#appShell` 是 `hidden`，因此 Tab 链不会穿透到半截界面。

### 3.2 桌面：Tab 顺序

- `ui/GUI.ui` 仍**没有** `<tabstops>` 段；`libs/KunScan.py` 的 `Ui_Widget.apply_accessibility()` 对关键路径显式调用 `QWidget.setTabOrder`（S13 已修复）：
  目标地址 → 访问模式 → 扫码下限 → 扫码上限 → 停留下限 → 停留上限 → 添加任务。
- 低频控件（代理检测、更多参数、导航按钮）保持 Qt 创建顺序，展开/收起不会再打乱主路径。
- 同一次调用里给导航与关键输入设置 `setAccessibleName`（S10 已修复）：主导航 / 目标地址 / 普通代理 / 流量代理 / 窗口标识 / 访问模式。
- 桌面表格用 `QTableWidget`：方向键移动当前行即触发 `itemSelectionChanged`，抽屉随之刷新（`libs/KunScan.py`），不需要鼠标。

### 3.3 焦点可见

| 端 | 实现 | 对比度 | 结论 |
| --- | --- | --- | --- |
| Web | `:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px }`（`app.css`） | 深 4.11:1 / 浅 5.92:1（对页面底） | ✓ 达到 3:1，且是 2px 外描边 |
| Web 输入框 | `border-color: var(--focus-ring)`（`app.css` `.input:focus`） | 同上 | ✓ |
| 桌面按钮 | `QPushButton:focus { border: 2px solid #2f6fe0 }` | 3.72:1（对按钮底 `#141a24`） | ✓ 3:1 + 2px 内描边（S5 已修复） |
| 桌面输入 | `QLineEdit:focus` 等 6 类控件同款 2px 内描边 | 4.11:1（对页面底） | ✓ 同上（S5 已修复） |
| 表格选中行 | Web `aria-selected` + 底 `#16263f`；桌面 `item:selected` | 文本 11.04:1（深） | ✓ |

### 3.4 键盘操作清单

| 操作 | 按键 | 实现位置 |
| --- | --- | --- |
| 打开任务抽屉 | `Enter` / `Space`（行 `tabindex="0"`） | `ui_web/js/views/tasks.js` 表格行 keydown |
| 切换简易 / 高级 | `Enter` / `Space`（`aria-pressed` 按钮） | `ui_web/js/views/run.js` |
| 切抽屉三 tab | `Enter` / `Space` | `ui_web/js/views/tasks.js`（缺方向键，见 S7） |
| 提交登录 / 表单 | `Enter`（原生 `<form>` 提交） | `ui_web/index.html`、各视图 `<form>` |
| 桌面切页 / 选任务 | `Tab` + 方向键 | `uiNavList`、`taskTableWidget` 原生行为 |

## 4. ARIA 使用

### 4.1 登录门

- `#loginGate`：`role="dialog"` + `aria-modal="true"` + `aria-labelledby="loginTitle"`（标题 `#loginTitle` 为 `<h1>`）。
- `#loginToken`：`<label for="loginToken">` 真实关联（不是占位符冒充标签），`type="password"`、`autocomplete="off"`。
- `#loginError`：`role="alert"`（assertive），失效 token / 校验失败时写入文本即朗读；隐藏用 `hidden` 而非空文本。

### 4.2 状态条与主区域

- 顶栏 `[data-testid="status-strip"]`：`role="status"` + `aria-live="polite"`，API 就绪 / 版本 / 队列三枚徽章变化会被播报。
- `#viewRoot`：`aria-busy` 在路由切换期间置 `true`，渲染完成置 `false`；`aria-live="polite"`。
- 导航项：当前页有 `aria-current="page"`（并有 `is-active` 视觉态），不是只靠颜色区分。

### 4.3 表格 / 抽屉 / 分段控件

- 任务行：`aria-selected` 随抽屉打开同步（`true` / `false`），选中态同时有背景色。
- 抽屉：`aria-label="任务详情抽屉"`；三 tab 为 `role="tablist"` + `role="tab"` + `aria-selected`。
- 简易/高级：`role="group" aria-label="界面模式"` + `aria-pressed`。
- 一致性缺口：tab 缺 `aria-controls` / `role="tabpanel"`（S7）。

### 4.4 空状态朗读

| 位置 | 现状 | 结论 |
| --- | --- | --- |
| 路由级占位 / 视图加载失败 | `<section class="empty" role="status">`（`router.js`） | ✓ 进入即播报 |
| 设备池为空（409 `device_pool_empty`） | `<section class="card" data-role="empty-state">`，无 role / live | ✗ 只有视觉展示（S8） |
| 任务表空 / 结果为空 | `.table__empty` 纯文本 | ✗ 不播报（随 S8 一并处理） |
| 表单校验错误（`.form-error`） | 仅 `hidden` 切换 | ✗ 不播报（S11） |
| 桌面空状态 QLabel | `uiRole="empty-state"` + QLabel 文本，Qt 自动暴露为 static text | △ 可被读到，但无 `setAccessibleName` / 变更播报（S10） |

## 5. 遗留问题（已列明的偏差与建议）

本节是检查器的数据源：带 `a11y-deviation` 注释的条目视为「已列明」，默认不判失败；`--strict` 仍会失败，修完请连同本条一起删掉。

### 5.1 门禁偏差（0 项，原 D1 已修复）

- **D1 · `dark.button.danger` · 已修复：2.78:1 → 6.96:1（要求 ≥3.0:1）** — 深色危险按钮 `#ff6b6b` 底 + `text/inverse`（`#0b0e14`）字。
  - 最小修复（T9 推荐 ①，T12 已采用）：`scripts/build_theme.py` 的 danger 规则把 `color` 从 `accent/on` 改为 `text/inverse`，调色板不动（深色 `status/danger` 仍是 `#ff6b6b`）。
  - 连带修复：浅色 `semantic/fail` 改指新增的 `status_strong/danger`（`#b83232`），危险按钮白字对比度 4.84 → 5.93:1；深色 `status_strong` 取值与 `status` 相同，视觉不变。
  - 验收：`a11y-deviation` 声明已删除，`--strict` 转绿（0 已知偏差 / 0 违规）。
  - 端到端说明：Web `.btn--danger` 已由发版任务（T10）把 `color` 改为 `var(--text-inverse)`（`ui_web/app.css`），深色 6.96:1 / 浅色 5.93:1，与桌面 QSS 两端一致。检查器按令牌组合计算，不解析组件最终取色，该组合由组件测试与评审兜底。

### 5.2 建议项（不门禁，4 项低于 4.5:1）

| # | 组合 | 现值 | 建议令牌值 | 建议后 | 责任方 |
| --- | --- | --- | --- | --- | --- |
| S1 | 深色 `text/muted` | `#7f8a9d`（原 `#6f7a8d`） | 已采用 | 5.01–5.54:1 ✓ | T12 已修复 |
| S2 | 浅色 `text/muted` | `#666d7a`（原 `#8a93a6`） | 已采用 | 4.72–5.21:1 ✓ | T12 已修复 |
| S3 | 占位符 / 禁用文字 `text/subtle`（2.01–2.65:1） | 深浅 `#4d5768` / `#aab2c0` | 占位符改用 `text/muted`；禁用态保留（WCAG 1.4.3 豁免） | ≥4.9:1 | T1 / T2（未处理，豁免） |
| S4 | 浅色徽章：ok · fail · wait | `#17694a` / `#b83232` / `#666d7a` | 已采用（`semantic/ok`、`semantic/fail` → `status_strong`） | 6.01 / 5.19 / 4.72:1 ✓ | T12 已修复 |
| S5 | 桌面焦点只有 1px 边框 | `border-color` | `:focus` 追加 `outline` 等价的 2px 效果（QSS 用 `border: 2px`）或叠 `background-color: bg/active` | — | T2/T3 |
| S6 | 路由切换后焦点留在导航项 | `#viewRoot` `tabindex="-1"` 未使用 | `renderRoute()` 成功后 `nodes.viewRoot.focus()` + 更新 `document.title` | — | T4 |
| S7 | tab 缺 `aria-controls` / `tabpanel` / 方向键 | `role="tab"` | 补 `role="tabpanel"` + `ArrowLeft/Right` 切换 | — | T6 |
| S8 | 视图内空状态无 live region | `data-role="empty-state"` | 容器加 `role="status"` + `aria-live="polite"`（或复用 `router.renderEmpty`） | — | T5/T7 |
| S9 | QSS 死选择器 `QLabel#emptyState` | 无同名控件，实际靠 `uiRole="empty-state"` | 删掉该选择器，只留属性选择器 | — | T2 |
| S10 | 桌面无 `setAccessibleName` / `Description` | 图标按钮只有 tooltip | 给导航按钮与关键输入加 `setAccessibleName`；任务状态变化用 `QAccessible.updateAccessibility` 播报 | — | T3 |
| S11 | 表单错误 `.form-error` 不播报 | `hidden` 切换 | 加 `role="alert"`（或 `aria-live="assertive"`） | — | T5/T6/T7 |
| S12 | `#viewRoot` 整块 `aria-live="polite"`，密集刷新会逐段朗读 | — | 改为只播报标题/状态的独立 live region，主区域用 `aria-busy` 即可 | — | T4 |
| S13 | 桌面 Tab 顺序依赖 .ui 创建顺序 | 无 `<tabstops>` / 无 `setTabOrder` | 对关键路径显式 `setTabOrder`（目标地址 → 模式 → 轮数 → 添加任务） | — | T3 |

> 说明：S5–S13 已随后续 a11y 收口修复：焦点 2px 内描边（S5）、路由切换聚焦 `#viewRoot`（S6）、抽屉 tab 补齐 `tabpanel`/方向键（S7）、视图空状态加 `role=status`（S8）、删除 `QLabel#emptyState` 死选择器（S9）、桌面 `setAccessibleName`（S10）、表单错误 `role=alert`（S11）、`#viewRoot` 去掉整块 `aria-live`（S12）、关键路径 `setTabOrder`（S13）。
> 说明：S1/S2/S4 已于 T12 落地（`design/tokens.json` + `scripts/build_theme.py` 重新生成，第 2.2 节为重新生成后的基线）；
> S3 的占位符 / 禁用文字保留（WCAG 1.4.3 对禁用控件豁免），若要让占位符也达到 4.5:1，可后续把 `placeholder` 改用 `text/muted`。

### 5.3 未覆盖范围

- 未跑 axe / Lighthouse 类自动化规则集（本项目零 npm 依赖）；本报告只覆盖颜色、对比度、键盘顺序、焦点可见、ARIA 与空状态朗读。
- 未做读屏软件实测（VoiceOver / NVDA）：结论来自标记结构与 ARIA 语义的静态核对。
- 桌面 Qt 的跨平台差异（Windows/Linux 的 Tab 顺序与 DPI 缩放下焦点框宽度）未实测，仅按 Qt 默认行为推断。
- 检查器按「令牌组合」计算对比度，不解析组件最终选了哪个 on-色令牌；组件若绕开语义别名自行选色（例如未来新增按钮直接写 `--on-primary`），门禁不会发现，需靠评审与组件测试兜底（见 5.1 端到端说明）。
- T12 只改令牌与生成器，未重新生成 `impl-desktop-*.png` / `impl-web-*.png`（尺寸基线不变）；截图里的颜色仍是修复前的旧令牌，视觉复核请以重新构建后的界面为准。
