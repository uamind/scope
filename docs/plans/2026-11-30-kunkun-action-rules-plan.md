# KunKun 自动化点击与操作规则（Action Rules v2）开发计划书

| 项 | 值 |
|---|---|
| 文档版本 | v1.1（2026-11-30 起草，2026-12-01 回填实现结果） |
| 状态 | **已实现**：M1–M4 全部交付（T1–T12），T13 按计划未启动 |
| 交付形态 | 外置 JSON 声明式规则 + 执行引擎 + 独立 AI 编写 skill |
| 上游依赖 | 现有 v1 规则系统、`DriverPage` 契约、录制器、`AutomationRunner` |
| 关联计划 | [自动化热更新规则](2026-06-19-kunkun-automation-hot-update-plan.md)、[nodriver 迁移](2026-11-23-kunkun-nodriver-migration-plan.md)、[API 服务](2026-11-23-kunkun-api-service-plan.md) |
| 关联 skill | `.claude/skills/kunkun-action-rules/`（本次同步交付） |

---

## 实现状态（2026-12-01）

**结论**：M1–M4 全部交付，T1–T12 完成，T13（nodriver 下跨域 OOPIF 攻坚）按计划未启动。
v1 规则零改动兼容；`automation_rules/rules.json` 仍是 3 条 v1 规则，校验
**0 error / 3 warning**（`通用三步` 的历史写法 `.*` 与 `:has-text(`）。

### 交付对照

| 计划任务 | 实际产出 | 状态 | 验证 |
|---|---|---|---|
| T1 模型与 schema | `libs/action_rule_models.py`（1432 行）、`libs/automation_models.py`（扩展） | 完成 | `tests/test_action_rule_models.py` 40 passed；`test_automation_models.py` + `test_automation_rule_loader.py` 43 passed |
| T2 校验器 + CLI | `libs/action_rule_validator.py`（1770 行）、`libs/action_rule_cli.py`（1266 行） | 完成 | `test_action_rule_validator.py` 71 passed / 1 xpassed；`test_action_rule_cli.py` 20 passed |
| T3 locator 与定位 | `libs/action_rule_locator.py`（1018 行） | 完成 | `test_action_rule_locator.py` 54 passed |
| T4 执行引擎核心 | `libs/action_rule_engine.py`（1910 行）、`libs/action_rule_runtime.py`（868 行） | 完成 | `test_action_rule_engine.py` 36、`test_action_rule_trace.py` 8、`test_action_rule_variables.py` 13 |
| T5 加载/匹配/分发 | `libs/automation_rule_loader.py`、`automation_rule_matcher.py`、`automation_dispatcher.py`、`kunkun_engine/automation.py` | 完成 | `test_action_rule_dispatch.py` 9、`loader_v2.py` 13、`matcher_v2.py` 11、`compat.py` 6 |
| T6 iframe 与高级步骤 | 引擎扩展：同源/跨域帧、`if`/`repeat`/`extract`/`sms`/`handler`、能力矩阵 | 完成 | fake + real fixture 实测，能力矩阵见 §5.7 |
| T7 录制 v2 + CLI 工具 | `libs/automation_recorder.py`（`ai_context.json`、`stable_score`、`suggested_actions`） | 完成 | `test_automation_recorder_v2.py` 10 passed |
| T8 测试与回归 | 13 个 `tests/test_action_rule_*.py` + `test_automation_recorder_v2.py` + 12 个本地 `http.server` fixture 页 | 完成 | v2 相关 **308 passed / 1 xpassed**；全仓 **2959 passed / 1 xpassed**；零真实网络、零真浏览器 |
| T9 文档与 skill 校准 | `docs/automation-rules.md` v2 章节、本计划书回填、skill 全套 | 完成 | 校验器 parity 55 例 0 差异；三个示例 0 error / 0 warning |

> 实际执行把原计划拆解做了合并：T7（Matcher v2）并入 T5，T8（高级步骤）并入 T6，
> T9（录制 v2）与 T10（explain/trace）并入 T7，最终以 T8 测试收口；能力覆盖不变，
> 团队看板编号与本文任务编号的对应关系见上表。

### 与原计划的差异（下文已按实现回填）

| 位置 | 原计划 | 实现 | 处理 |
|---|---|---|---|
| §4.4 `navigate.wait_until` | 未列取值 | 只接受 `domcontentloaded/load/networkidle`（`libs/browser_driver/contract.py` 不支持 `commit`） | 下文补取值说明 |
| §4.7 错误语义 | sms / handler 未单列 | `budget_exceeded`、`dangerous_action`、`coordinate_not_allowed`、`handler_not_allowed` 直接 failed；sms 失败按错误策略（默认 fallback） | 下文表格对齐 |
| §5.4 `sms` | 「未配置时返回 `sms_not_configured`」 | 同上，且不因未配置直接终止 | 下文明确 |
| §7.2 候选规则 | 示例含重复 `schema_version` 键；hostname 写成 `cwp8[.]tigjiz[.]cn$` | 实际是单键对象；`domain_patterns` 直接放原始 hostname（点号未转义） | 修正示例并提示启用前转义 |
| §9.1 日志 | `action_rule name=... result=ok` | 中文句 + `key=value`：`动作规则完成 rule=... steps=... clicks=... duration_ms=...` | 下文换成实际文案 |
| §11 任务表 | T1–T13 无状态列 | T1–T12 已交付，T13 未启动 | 表内加状态列 |

### 复现验收

```bash
# 全仓测试：2959 passed, 1 xpassed
# 仅 v2 相关：uv run pytest -q tests/test_action_rule_*.py tests/test_automation_recorder_v2.py
#             → 308 passed, 1 xpassed
uv run pytest -q

# 仓库规则基线：0 error / 3 warning（历史 v1 规则）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json

# skill 三个示例：0 error / 0 warning
for f in .claude/skills/kunkun-action-rules/examples/*.json; do
  uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$f"
done

# skill 脚本与运行时校验器逐条比对
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/rules.json --parity

# 风格
uvx ruff check libs/action_rule_*.py libs/automation_models.py
```


---

## 决策摘要（十个必答项的唯一结论）

| # | 问题 | 结论 | 代价 / 边界 |
|---|---|---|---|
| 1 | 规则是什么 | **外置 JSON 的声明式动作序列**：`match` 决定命中，`actions` 决定动作 | 不执行任意代码，不做图灵完备 |
| 2 | 谁来写 | 运营 / AI 依据录制产物编写；Python handler 仅作逃生舱 | AI 必须先过静态校验与 dry-run |
| 3 | 怎么匹配 | domain / url / title / frame_url / DOM / 正文六维打分 + `priority` + `min_score` | 规则写宽会误命中，校验器给出宽匹配告警 |
| 4 | 怎么执行 | 新增 `libs/action_rule_engine.py`，只依赖 `DriverPage` 契约 | 引擎不 import Playwright / nodriver |
| 5 | 点击怎么做 | 解析元素包围盒 → 滚动进视口 → 真实鼠标移动 + 点击 | `force=true` 才降级为 JS click |
| 6 | 失败怎么办 | 默认 `fallback` 回原有 AI 视觉流程；`abort` 才终止 | 规则永不阻断核心访问 |
| 7 | iframe 怎么办 | 主文档与同源帧双后端可用；跨域帧在 Playwright 后端可用，nodriver 走占位降级 | OOPIF 交互单独列为 T13 攻坚项 |
| 8 | 怎么加载 | 每次页面就绪读取规则文件；校验失败保留 last-good；原子替换；无需重启 | 单文件全量读取，规则规模预期 <200 条 |
| 9 | AI 怎么闭环 | 录制 → 起草 → 静态校验 → dry-run → 启用 → trace → 回滚 | 六个阶段缺一不可，skill 固化流程 |
| 10 | 交付边界 | 本期 12 个必做任务 + T13 可选攻坚，约 18 人日（不含 T13）；skill 独立于引擎先行可用 | 引擎未上线时 skill 只允许产出 `enabled=false` 草稿（现已实现；闸门保留给旧运行目录） |

---

## 一、背景与目标

### 1.1 用户原话与拆解

> 需要出开发计划书，关于自动化点击和操作规则 需要单独出一个skill规范化让使用的AI学会如何编写自己的规则，并且加载。

拆成五条可执行需求：

1. **开发计划书**：给出可实施、可验收、可分阶段交付的工程方案。
2. **自动化点击与操作规则**：让页面在命中特征后按预先写好的步骤自动点击、输入、等待、断言，不再依赖每一轮视觉识别。
3. **独立 skill**：把「如何写规则、如何校验、如何加载、如何回滚」固化成一份 AI 可直接执行的规范。
4. **AI 自编写**：AI 能从录制产物或页面 DOM 出发，自己写出规则草稿，而不是让人手写 JSON。
5. **加载**：规则写完后无需重新打包，下一次访问即生效；坏规则不影响主流程。

### 1.2 现状盘点

| 能力 | 位置 | 现状 | 缺口 |
|---|---|---|---|
| 规则加载 | `libs/automation_rule_loader.py:117` | 每页读取 `automation_rules/rules.json`，坏 JSON 整体丢弃 | 无 last-good、无原子写、无版本字段 |
| 规则模型 | `libs/automation_models.py:44` | `AutomationRule` 只有匹配字段 + `module/function` | 没有 `actions`、`match`、预算、错误策略 |
| 匹配 | `libs/automation_rule_matcher.py` | 域名 +60，每个 DOM 特征 +10，priority 优先 | 无 url / title / frame_url / 正文维度 |
| 分发 | `libs/automation_dispatcher.py:41` | 动态导入 Python 模块并调用 `async def` | 没有声明式执行分支 |
| 处理器 | `handlers/handler.py:159` | `tree_process` 用 Playwright locator 点 iframe 三步 | 属于代码，AI 自编写等于改运行目录代码 |
| 录制 | `libs/automation_recorder.py:293` | 产出 `candidate_rule.json`，只有签名，`module/function` 为空 | 没有动作草稿、没有候选元素排序、没有 AI 上下文 |
| 驱动契约 | `libs/browser_driver/contract.py:93` | `DriverPage` 只有 evaluate / 鼠标 / 键盘 / frames 等 21 个成员 | 没有 locator；iframe 交互要按契约自己拼 |
| 编排 | `libs/kunkun_engine/automation.py:124` | 白屏 → 规则路由 → 验证码 → 模拟点击 | 接入点已就绪，只需扩展分发 |
| AI 文档 | `.claude/skills/kunkun-cdp/`、`.claude/skills/kunkun-api/` | 讲实例与 API 怎么用 | 没有「规则怎么写、怎么加载」的规范 |

### 1.3 三个硬缺口

1. **规则只能指向 Python**：现有规则命中后必须导入 `module.function`。AI 要新增一条规则，实际动作是往运行目录写 Python 文件，既难校验，也扩大误操作面。
2. **录制只给签名、不给动作**：`candidate_rule.json` 里的 `dom_signatures` 只回答「这是哪个页面」，没有回答「进来以后点哪里、填什么、等到什么算成功」。
3. **没有编写闭环**：缺少「草稿 → 校验 → 演练 → 启用 → 观测 → 回滚」的统一流程，规则是否安全、是否真的能点中，全靠人肉试错。

### 1.4 目标（可验证）

| 目标 | 验收口径 |
|---|---|
| G1 零代码规则 | 新增一条点击/输入/等待规则，只改 `rules.json`，不新增或修改任何 `.py` 文件 |
| G2 精确匹配 | 给定域名 + 2 个 DOM 特征，目标页命中；同域不同页面不命中；误命中率在 30 页样本上为 0 |
| G3 可执行 | 主文档点击、输入、等待、断言四类动作在本地 fixture 页全部通过；同源 iframe 点击通过 |
| G4 失败回退 | 选择器缺失、超时、断言失败、预算超限四类故障都返回 `fallback`，原 AI 流程继续，进程无未捕获异常 |
| G5 热加载 | 修改 `rules.json` 后下一次访问生效，无需重启；坏 JSON 保留上一份可用规则 |
| G6 AI 闭环 | AI 按 skill 从录制产物产出一条规则，静态校验 0 error，dry-run 全部目标可解析，启用后 trace 可见 |
| G7 可观测 | 每次规则执行落一条 JSONL trace（步骤、耗时、结果、失败截图路径），日志可按 `rule=` 检索 |

### 1.5 非目标（本期明确不做）

- 不做通用 RPA：没有任意表达式、没有 `eval`、没有脚本节点、没有跨页面会话编排。
- 不做视觉坐标自动生成：坐标点击只在「录制产物 + 显式开关」下作为逃生舱，默认禁止。
- 不做 nodriver 下跨域 OOPIF 的完整交互：单列为 T13 技术攻坚，本期交付不依赖它。
- 不做云端规则市场、多租户、规则签名与远程下发。
- 不做验证码识别算法本身：验证码仍走现有 `captcha_solver`，规则只负责「点哪里、等什么」。
- 不做规则的可视化编辑器：编辑入口是录制产物 + JSON + skill。

---

## 二、五个必须先拍死的工程判断

### 2.1 规则是数据，不是脚本

规则文件由运行目录外的运营/AI 写入，必须具备三个性质：

- **可静态校验**：不执行就能判断字段、类型、步骤、预算、危险动作。
- **可回退**：任何一步失败都能回到规则命中前的状态语义——由调用方继续 AI 流程。
- **可解释**：每一步有 `id/label`，trace 能还原「点了哪个选择器、花了多久、为什么失败」。

因此 DSL 只保留有限的 18 个动作，嵌套深度上限 2，循环只允许固定次数。需要任意逻辑时，走 `handler` 逃生舱并接受人工评审。

### 2.2 选择器稳定性排序

规则最大的维护成本不是写，而是页面改版后的选择器漂移。编写规范固定以下优先级（从高到低）：

1. `role=button[name="满"]` —— 语义角色 + 可访问名称，最稳。
2. `text=满` / `text*=验证码` —— 可见文本，次稳；需限定容器时用 CSS 祖先。
3. `css=[data-testid="submit"]`、`css=#login-btn` —— 专供自动化的稳定属性。
4. `css=button.el-button--danger` —— 业务 class，可能随主题变化。
5. `css=div:nth-child(3) > button` —— 结构路径，最后手段。

禁止绝对 XPath（`/html/body/div[3]/...`）与框架内部哈希 class。每个目标至少给 1 条 `fallbacks`，首选失效时按顺序尝试。

### 2.3 iframe 能力矩阵

| 场景 | Playwright 后端 | nodriver 后端 | 本计划口径 |
|---|---|---|---|
| 主文档定位/点击/输入 | 可用 | 可用 | M2 必须通过 |
| 同源 iframe（`contentDocument` 可达） | 可用 | 可用 | M3 必须通过 |
| 跨域 iframe 内 `evaluate` | 可用（frame 独立会话） | OOPIF 占位，求值抛 `DriverError` | Playwright 走通；nodriver 返回 `cross_origin_frame` |
| 跨域 iframe 内点击 | frame 求值 + 主文档 iframe 偏移，可走真实鼠标 | 无求值能力 | nodriver 用坐标逃生舱或 handler |
| 嵌套跨域 iframe | 尽力而为 | 未覆盖 | 不在本期验收 |

结论：**主文档是 M2 的硬指标；同源帧与跨域帧在 M3 交付（跨域仅 Playwright）；nodriver 的 OOPIF 交互不阻塞本期，T13 单独立项。**

### 2.4 失败必须回退

规则命中的语义是「这条路径大概率能处理」，不是「页面一定按规则走」。任何一步失败，默认返回 `AutomationHandlerResult.fallback(...)`，由 `AutomationRunner` 继续验证码/模拟点击。只有显式 `on_error=abort` 才返回 `failed` 并停止 AI 重试，用于「已经产生不可逆副作用、继续点会重复提交」的场景。

### 2.5 AI 写规则的三道闸

1. **静态闸**：`validate` 必须 0 error；危险动作、坐标、`eval`、宽匹配在静态阶段拦截。
2. **解析闸**：`dryrun` 只解析不点击，每个 target 必须能定位到唯一可见元素，并打印 bbox/frame/文本。
3. **启用闸**：草稿默认 `enabled=false`；dry-run 通过后才改 `true`。首次启用后必须有一次带录制的真实演练，trace 落盘。

三道闸都通过，AI 才能把 `enabled` 改为 `true` 并热加载。

---

## 三、总体架构

### 3.1 分层

```mermaid
flowchart TD
    A[页面白屏完成] --> B[load_rules: v1/v2 解析 + 校验 + last-good]
    B --> C[collect_page_signature: url/hostname/title/dom/frame_url]
    C --> D[match_automation_rule: priority + score + min_score]
    D -->|未命中| Z[返回 False → AI 视觉流程]
    D -->|命中 v2| E[action_rule_engine.run]
    D -->|命中 v1| F[automation_dispatcher → Python handler]
    E -->|ok| G[返回 True：跳过 AI]
    E -->|fallback| Z
    E -->|failed| H[返回 True：终止，不再 AI 重试]
    F -->|ok/failed/fallback| G
```

### 3.2 一次访问的时序

1. `wait_page_ready_for_automation()` 完成白屏检测（现有逻辑保持原样）。
2. `run_automation_rule_routing()` 调用 `load_rules()`。
3. `collect_page_signature(page, rules)` 只探测候选规则声明的选择器，避免全页扫描。
4. `match_automation_rule()` 选唯一规则；v2 规则额外检查 `min_score` 与 `require_all_signatures`。
5. 分发：
   - `actions` 非空 → `run_action_rule(context)`；
   - 否则 `module/function` 非空 → 现有动态导入；
   - 两者都空 → `fallback(no_handler)`。
6. 引擎逐步执行，写 trace；成功返回 `ok`，失败按 `on_error` 返回 `fallback` 或 `failed`。
7. 调用方根据返回值决定是否进入验证码/模拟点击。

### 3.3 文件清单

| 文件 | 动作 | 职责 |
|---|---|---|
| `libs/action_rule_models.py` | 新增 | `ActionStep`、`ActionTarget`、`RuleLimits`、`StepResult` |
| `libs/action_rule_locator.py` | 新增 | locator 文法解析、角色映射、选择器校验 |
| `libs/action_rule_engine.py` | 新增 | 执行循环、预算、步骤分发、trace、失败截图 |
| `libs/action_rule_runtime.py` | 新增 | 页面适配：bbox、滚动、鼠标点击、输入、等待、iframe 偏移 |
| `libs/action_rule_validator.py` | 新增 | 静态校验（与 skill 内脚本同源规则） |
| `libs/action_rule_cli.py` | 新增 | `validate/list/explain/draft/merge/enable/disable` 子命令 |
| `libs/automation_models.py` | 修改 | `AutomationRule` 增加 `schema_version/actions/match/limits/on_error/trace/variables` |
| `libs/automation_rule_loader.py` | 修改 | 解析 v1/v2、保留 last-good、原子读、文件版本 |
| `libs/automation_rule_matcher.py` | 修改 | 增加 url/title/frame_url/text 计分与 `min_score` |
| `libs/automation_dispatcher.py` | 修改 | `actions` 优先进入引擎；保留 handler 分支 |
| `libs/automation_recorder.py` | 修改 | 产出 v2 草稿 + `ai_context.json` + 候选元素排序 |
| `handlers/handler.py` | 保持 | 逃生舱，不在本期删除 |
| `automation_rules/rules.json` | 保持兼容 | 现有 3 条 v1 规则原样可加载 |
| `tests/test_action_rule_*.py` | 新增 | 模型、校验、定位、引擎、集成、e2e |
| `.claude/skills/kunkun-action-rules/` | 新增 | AI 编写规范 + schema 参考 + 校验脚本 |

### 3.4 与现有编排的接入点

`run_automation_rule_routing()` 是唯一改动点：

```python
result = await dispatch_automation_handler(context)
```

改为：

```python
result = await dispatch_automation_rule(context)
# 内部：
# if rule.actions:      return await run_action_rule(context)
# if rule.module:       return await dispatch_automation_handler(context)
# return AutomationHandlerResult.fallback(error="no_handler")
```

保留 `dispatch_automation_handler` 作为纯 handler 分发函数；新增 `dispatch_automation_rule` 做路由。`run_automation_rule_routing` 增加一个可注入的 `dispatch_rule` 参数（默认指向新函数），`KunScan._runAutomationRuleRouting` 显式传入；既有测试仍可注入 `dispatch_automation_handler` 验证 handler 分支。

### 3.5 规则生命周期

```mermaid
stateDiagram-v2
    [*] --> draft: 录制 / AI 起草
    draft --> validated: validate 0 error
    validated --> rehearsed: dryrun + 真实演练
    rehearsed --> active: enabled=true
    active --> deprecated: 页面改版 / 下线
    deprecated --> draft: 重新录制
    active --> active: 修改 → 重新 validate
```

状态落在 `metadata.status`，取值 `draft|validated|rehearsed|active|deprecated`。校验器对 `enabled=true` 但状态不是 `active/rehearsed` 的规则给告警。

---

## 四、规则 DSL v2 规范

### 4.1 文件与版本

`automation_rules/rules.json` 顶层推荐对象形式：

```json
{
  "schema_version": 2,
  "rules": []
}
```

- `schema_version` 可省略，缺省按 v1 解析；单条规则可覆盖文件级版本。
- 同一文件允许 v1 与 v2 混排，加载器逐条归一化。
- v1 字段 `domain_patterns`、`dom_signatures`、`module`、`function`、`requires_sms` 继续有效。
- v2 新增 `match`、`actions`、`limits`、`on_error`、`trace`、`variables`。

### 4.2 Rule 字段

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 唯一名称，建议 `{站点}_{意图}`，如 `cwp8_survey_three_steps` |
| `enabled` | bool | `true` | 草稿必须显式 `false` |
| `priority` | int | `0` | 多规则命中时主排序键，大者优先 |
| `schema_version` | int | 文件级 | `1` 或 `2` |
| `match` | object | `{}` | v2 匹配条件，见 §4.3 |
| `domain_patterns` | string[] | `[]` | v1 兼容字段，合并进 `match` |
| `dom_signatures` | array | `[]` | v1 兼容字段，合并进 `match` |
| `actions` | Step[] | `[]` | v2 动作序列；非空即走引擎 |
| `limits` | object | 见 §4.7 | 步数、时长、点击、导航、循环预算 |
| `on_error` | enum | `fallback` | `fallback` / `abort` |
| `trace` | enum | `summary` | `off` / `summary` / `full` |
| `variables` | object | `{}` | 规则级变量，支持 `${env.KUNKUN_RULE_*}` |
| `module` / `function` | string | `""` | v1 逃生舱；`actions` 非空时被忽略 |
| `requires_sms` | bool | `false` | 兼容字段；新规则用 `sms` 动作 |
| `metadata` | object | `{}` | `author/status/source/version/allow_dangerous/allow_coordinates/allow_handler` |

### 4.3 Match 与打分

```json
{
  "match": {
    "domain_patterns": ["(^|[.])example[.]com$"],
    "url_patterns": ["/login"],
    "title_patterns": ["登录"],
    "frame_urls": ["popis.yvcxee.com"],
    "dom_signatures": [
      "#app",
      {"frame_locator": "iframe", "element_locator": "button.el-button--danger"}
    ],
    "text_any": ["立即登录", "获取验证码"],
    "min_score": 70,
    "require_all_signatures": false
  }
}
```

计分：

| 维度 | 分值 | 说明 |
|---|---|---|
| `domain_patterns` 任一命中 hostname | +60 | `re.search`，大小写不敏感 |
| `url_patterns` 任一命中完整 URL | +20 | 同上 |
| `title_patterns` 任一命中标题 | +10 | 同上 |
| `frame_urls` 任一命中所属帧 URL | +15 | 子串匹配，跨域帧也可用 |
| 每个 `dom_signatures` 命中 | +10 | 字符串在主文档；dict 在指定帧 |
| 每个 `text_any` 命中正文 | +5 | 正文截断 500 字 |
| `require_all_signatures=true` | 门槛 | 任一签名缺失即淘汰，不看总分 |

排序键：`priority DESC → score DESC → 文件原始顺序`。`min_score` 默认值：v2 为 `60`，v1 归一化为 `1`（保持现有行为）。建议 v2 规则写 `70` 以上，确保域名 + 至少一个 DOM 特征。

### 4.4 Action 步骤

#### 公共字段

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `action` | enum | 必填 | 见下表 |
| `id` | string | `""` | 规则内唯一，用于 trace 与错误定位 |
| `label` | string | `""` | 人类可读说明，进 trace |
| `optional` | bool | `false` | 失败只告警并继续 |
| `retry` | int | `0` | 0–3，仅对定位/超时类失败重试 |
| `timeout_ms` | int | `5000` | 100–30000 |
| `on_error` | enum | 继承规则 | `abort` / `skip` / `fallback` |

#### 动作清单

| action | 必填 | 可选 | 语义 |
|---|---|---|---|
| `click` | `target` 或 `point` | `button`、`click_count`、`force`、`wait_after_ms` | 滚动到元素，鼠标移到中心并点击 |
| `hover` | `target` | `wait_after_ms` | 悬停，触发菜单 |
| `fill` | `target`、`value` | `clear`、`delay_ms`、`submit` | 聚焦 → 全选 → 逐字输入 |
| `type` | `value` | `delay_ms` | 向当前焦点逐字输入 |
| `press` | `key` | — | 按键或组合键 |
| `select` | `target`、`option_value`/`option_label`/`option_index` | — | 原生 `<select>` 选项 |
| `wait_for` | `target` | `state`、`timeout_ms` | `visible` / `hidden` / `attached` |
| `wait_ms` | `ms` | — | 固定等待，0–10000 |
| `wait_idle` | — | `quiet_ms`、`timeout_ms` | DOM 静默，默认 500 ms |
| `scroll` | `target` 或 `dy` | `dx` | 滚轮到元素或指定方向 |
| `navigate` | `url` | `wait_until` | 规则内最多 3 次；`wait_until` 只接受 `domcontentloaded`/`load`/`networkidle`（缺省 `domcontentloaded`），`commit` 被驱动契约排除 |
| `assert` | 四选一 | `timeout_ms` | `target` / `text_contains` / `url_contains` / `title_contains` |
| `screenshot` | — | `name` | 截图进 trace 目录 |
| `extract` | `target`、`save_as` | `attr` | 取 `text/value/href/src/html` 存入变量 |
| `sms` | `purpose` | `timeout_s`、`save_as`、`phone_var` | 调现有接码 provider，码存入变量 |
| `handler` | `module`、`function` | `args` | 逃生舱，调 Python 处理器 |
| `if` | `condition`、`then` | `else` | 条件分支，深度 ≤2 |
| `repeat` | `times`、`steps` | — | 固定次数循环，深度 ≤2 |

`click` 的 `force=true` 表示定位成功但鼠标点击被遮挡时，降级为元素 `el.click()`。trace 标记 `untrusted=true`，校验器给告警。

### 4.5 Locator 文法

单个 target 的 `locator` 支持以下前缀；没有前缀按 CSS 处理：

| 写法 | 语义 | 示例 |
|---|---|---|
| `css=<selector>` | 标准 CSS 选择器 | `css=button.submit` |
| `text=<text>` | 文本完全匹配（空白归一化） | `text=满` |
| `text*=<text>` | 文本包含 | `text*=验证码` |
| `role=<role>[name='<text>']` | 角色 + 可访问名称完全匹配 | `role=button[name='是']` |
| `role=<role>[name*='<text>']` | 角色 + 名称包含 | `role=button[name*='登录']` |
| `xpath=<expr>` | XPath，允许 `//`，禁止绝对路径 | `xpath=//button[@type='submit']` |
| `id=<id>` | 元素 id | `id=login-btn` |
| 裸字符串 | 按 CSS 处理 | `button.submit` |

支持的角色：`button`、`link`、`textbox`、`checkbox`、`radio`、`combobox`、`option`、`tab`、`menuitem`、`heading`、`img`。角色映射由引擎内置，不依赖框架 class。

**禁止**：`:has-text()`、`:visible`、`:contains()`、`>>` 链式语法、绝对 XPath、`javascript:`。这些在 `querySelectorAll` 下不会按预期工作，校验器直接报错并给替代写法。

#### Target 对象

```json
{
  "locator": "role=button[name='满']",
  "fallbacks": ["text=满", "css=button.el-button--danger"],
  "frame": {"url_contains": "popis.yvcxee.com"},
  "nth": 0,
  "timeout_ms": 8000,
  "require_visible": true,
  "scroll_into_view": true
}
```

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `locator` | string | 必填 | 见上表 |
| `fallbacks` | string[] | `[]` | 首选失败后按顺序尝试 |
| `frame` | object | 无 | `{"url_contains": "..."}` 或 `{"index": 0}`（0 基，对应 `page.frames()[1:]`） |
| `nth` | int | `0` | 多元素时取第几个，越界即失败，不静默取首个 |
| `timeout_ms` | int | 步骤级 | 轮询上限 |
| `require_visible` | bool | `true` | 过滤 `display:none/visibility:hidden/零尺寸` |
| `scroll_into_view` | bool | `true` | 点击前滚动 |

### 4.6 变量与插值

- 语法：`${name}`；字面量 `$${name}` 转义。
- 内置：`url`、`hostname`、`title`、`now`（ISO8601）、`run_id`。
- 环境：`${env.KUNKUN_RULE_*}`，只允许 `KUNKUN_RULE_` 前缀；其它环境变量解析失败。
- 规则级：`variables`，按声明顺序解析，可引用内置、环境与更早的变量。
- 步骤产出：`extract.save_as`、`sms.save_as`（默认 `sms_code`）。
- 缺失变量 → 步骤失败 `variable_missing`，按错误策略处理；trace 中变量值默认脱敏，`phone`、`code`、`token`、`password` 类键显示为 `***`。

### 4.7 预算、错误与 trace

`limits` 默认值：

| 字段 | 默认 | 范围 | 语义 |
|---|---|---|---|
| `max_steps` | 30 | 1–80 | 扁平化后的步骤总数，加载时校验 |
| `max_duration_ms` | 90000 | 1000–300000 | 整条规则墙钟时长 |
| `max_clicks` | 50 | 1–200 | 实际执行的 click 次数 |
| `max_navigations` | 3 | 0–5 | `navigate` 次数 |
| `max_repeat_total` | 20 | 1–50 | 所有 `repeat.times` 之和 |

含 sms 动作时，max_duration_ms 至少设为 timeout_s × 1000 + 30000 毫秒。

错误语义：

| 失败点 | 错误码 | 默认结果 | `optional=true` | `on_error=abort` |
|---|---|---|---|---|
| 定位失败 / 超时 / 点击被遮挡 | `locator_not_found`/`timeout`/`click_blocked` | `fallback` | 告警并继续 | `failed` |
| 断言失败 | `assert_failed` | `fallback` | 告警并继续 | `failed` |
| 变量缺失 | `variable_missing` | `fallback` | 告警并继续 | `failed` |
| 接码未配置 / 平台错误 / 超时 | `sms_not_configured`/`sms_provider_error`/`sms_timeout` | `fallback` | 告警并继续 | `failed` |
| 预算超限 | `budget_exceeded` | `failed`（不进入 AI） | 不适用 | `failed` |
| 危险动作拦截 | `dangerous_action` | `failed` | 不适用 | `failed` |
| 坐标未放行 | `coordinate_not_allowed` | `failed` | 不适用 | `failed` |
| `handler` 未放行 | `handler_not_allowed` | `failed` | 不适用 | `failed` |
| 取消事件 | `cancelled` | `fallback` | 不适用 | 不适用 |

`FATAL_CODES` 只有四类（`budget_exceeded`/`dangerous_action`/`coordinate_not_allowed`/
`handler_not_allowed`）；其余失败都遵循 `on_error`，默认回退 AI。

trace 默认 `summary`：一行 JSONL 记录整条规则；`full` 记录每一步。字段见 §9.2。失败时额外落一张 `failure-{step_id}.png`。

### 4.8 示例：iframe 三步问卷

```json
{
  "name": "cwp8_survey_three_steps",
  "enabled": false,
  "priority": 80,
  "schema_version": 2,
  "match": {
    "domain_patterns": ["cwp8[.]tigjiz[.]cn$"],
    "frame_urls": ["popis.yvcxee.com"],
    "dom_signatures": [
      {"frame_locator": "iframe", "element_locator": "button.el-button--danger"}
    ],
    "min_score": 70
  },
  "actions": [
    {"id": "wait_q1", "action": "wait_for", "target": {"locator": "role=button[name='满']", "frame": {"url_contains": "popis.yvcxee.com"}, "timeout_ms": 15000}},
    {"id": "q1", "action": "click", "target": {"locator": "role=button[name='满']", "fallbacks": ["text=满"], "frame": {"url_contains": "popis.yvcxee.com"}}},
    {"id": "wait_q2", "action": "wait_for", "target": {"locator": "role=button[name='是']", "frame": {"url_contains": "popis.yvcxee.com"}}},
    {"id": "q2", "action": "click", "target": {"locator": "role=button[name='是']", "fallbacks": ["text=是"], "frame": {"url_contains": "popis.yvcxee.com"}}},
    {"id": "wait_q3", "action": "wait_for", "target": {"locator": "role=button[name='能']", "frame": {"url_contains": "popis.yvcxee.com"}}},
    {"id": "q3", "action": "click", "target": {"locator": "role=button[name='能']", "fallbacks": ["text=能"], "frame": {"url_contains": "popis.yvcxee.com"}}},
    {"id": "done", "action": "assert", "text_contains": "成功", "timeout_ms": 8000, "optional": true}
  ],
  "limits": {"max_steps": 20, "max_duration_ms": 60000, "max_clicks": 10},
  "on_error": "fallback",
  "metadata": {
    "author": "ai:lead",
    "status": "draft",
    "source": "recording:automation_recordings/cwp8.tigjiz.cn/20260620_222627_886002",
    "version": 1
  }
}
```

> 注意：该样例的目标在跨域 iframe 内。Playwright 后端可直接跑；nodriver 后端会在 `frame` 定位阶段返回 `cross_origin_frame` 并回退。演练时显式设置 `SCOPE_BROWSER_DRIVER=playwright`。

### 4.9 v1 兼容与归一化

| v1 写法 | v2 内部表示 | 行为 |
|---|---|---|
| `domain_patterns` | `match.domain_patterns` | 原样 |
| `dom_signatures` 字符串 | `match.dom_signatures` | 主文档探测 |
| `dom_signatures` dict | `match.dom_signatures` | 帧内探测 |
| `module/function` 且无 `actions` | handler 分支 | 与现在完全一致 |
| `module/function` 且有 `actions` | 引擎分支 | handler 被忽略，trace 记录 `handler_skipped` |
| 无 `min_score` | `1` | 命中域名即达门槛 |

现有 3 条规则零改动即可加载；`tests/test_automation_end_to_end.py` 作为回归基线。

---

## 五、执行引擎设计

### 5.1 执行循环

```python
async def run_action_rule(context) -> AutomationHandlerResult:
    rule, page = context.rule, context.page
    if not rule or not rule.actions: return fallback("no_actions")
    if page is None: return fallback("no_page")
    budget = Budget(rule.limits)
    trace = TraceWriter(rule, context)
    vars = VariableScope(rule, context)
    try:
        for step in flatten(rule.actions):
            budget.check(step)
            if cancelled(context): return fallback("cancelled")
            await execute_step(step, page, vars, budget, trace)
        return AutomationHandlerResult.ok(detail=f"action_rule:{rule.name}")
    except StepFailure as exc:
        trace.failure(exc)
        if rule.on_error == "abort": return AutomationHandlerResult.failed(exc.code, str(exc))
        return AutomationHandlerResult.fallback(exc.code, str(exc))
    except Exception as exc:
        trace.failure(exc)
        return AutomationHandlerResult.fallback("engine_error", str(exc))
```

### 5.2 定位器解析

`libs/action_rule_locator.py` 负责：

1. 解析 locator 前缀与角色语法，产出 `LocatorSpec(kind, value, name, exact)`。
2. 把角色映射为 CSS 候选集合，例如 `button` →
   `button, [role="button"], input[type="button"], input[type="submit"]`。
3. 生成一段在目标帧内执行的 JS：
   - `querySelectorAll` 遍历（含 open shadow root 递归）；
   - 过滤不可见元素；
   - 计算 `getBoundingClientRect()` 与中心点；
   - 文本匹配只看**直属文本节点**并归一化空白（避免祖先命中）；
   - 角色匹配用 `aria-label || aria-labelledby || innerText || textContent || value ||
     placeholder || title || alt` 计算可访问名。
4. 返回 `[{index, x, y, w, h, text, tag, matchedBy}]`；Python 侧按 `nth` 取唯一元素。
5. 超时轮询：每 100 ms 重试，直到 `timeout_ms`。

iframe 解析：

- `frame.url_contains`：在 `page.frames()[1:]` 中找首个 URL 包含子串的帧；找不到 → `frame_not_found`。
- `frame.index`：取 `page.frames()[1:][index]`；越界 → `frame_not_found`。
- 同源帧：直接在主页面的 JS 里用 `iframe.contentDocument` 逐层下钻，坐标累加 iframe 的 `getBoundingClientRect()`。
- 跨域帧：在 `DriverFrame.evaluate` 内定位，再在主文档按 iframe 顺序取偏移；偏移找不到时，Playwright 后端降级为帧内 `el.click()`（trace `untrusted=true`），nodriver 返回 `cross_origin_frame`。

### 5.3 原语实现

| 原语 | 实现 | 备注 |
|---|---|---|
| 点击 | `scrollIntoView({block:"center"})` → 重新取 bbox → `mouse_move(x,y,steps=8)` → 30–90 ms 抖动 → `mouse_click` | 抖动由可注入 RNG 控制，测试固定种子 |
| 输入 | 点击聚焦 → `Meta+A`（macOS）/`Control+A`（Windows）→ `type_text(value, delay_ms=30)` | 走真实键盘事件，`isTrusted=true` |
| 按键 | `press(key)` | 只允许白名单：Enter/Tab/Escape/Backspace/方向键/Space/Meta+A/Control+A |
| 滚动 | `wheel(dx, dy)` 或元素 `scrollIntoView` | 不使用 `window.scrollBy` 纯 JS 滚动 |
| 等待 | 轮询 `evaluate` + `wait(100)` | `wait_idle` 用 DOM 变更计数 + 静默窗口 |
| 断言 | 复用定位器；文本断言取 `body.innerText` | 失败带当前 URL、标题、正文前 200 字 |

点击前检查命中测试：`document.elementFromPoint(cx, cy)` 是否为目标或其后代；被遮挡时先尝试滚动与等待，仍失败且 `force=true` 才 `el.click()`。

### 5.4 高级步骤

- `if`：条件求值不抛异常；`target` 条件只检查存在性，不点击；分支步骤递归执行，共享同一预算与变量作用域。
- `repeat`：固定次数，`times` 累加进 `max_repeat_total`；循环体内允许 `wait_ms` 与 `click`，禁止 `navigate`（校验器拦截）。
- `extract`：只读，结果写入变量；`html` 截断 2000 字，`text` 截断 500 字。
- `sms`：调用 `get_default_sms_provider()`；未配置时返回 `sms_not_configured`，**按错误策略处理（默认回退 AI，不终止）**；号码从 `${phone}` 或 `phone_var` 读取，取码写入 `save_as`（默认 `sms_code`），trace 脱敏。
- `handler`：仅当 `metadata.allow_handler=true` 时允许；调用现有 `dispatch_automation_handler`，返回结果直接透传；用于 DSL 覆盖不了的场景。

### 5.5 trace

每次规则执行生成一个 JSONL 文件：

```text
{RUNNING_PATH}/automation_rules/traces/{YYYYMMDD}/{hostname}-{HHMMSS}-{rule}.jsonl
```

`summary` 模式只写首尾两行（`start` / `end`）；`full` 模式每步一行。失败截图：

```text
{RUNNING_PATH}/automation_rules/traces/{YYYYMMDD}/{hostname}-{HHMMSS}-{rule}-failure-{step_id}.png
```

`start` 行额外写 `capabilities`（`backend`/`same_origin_frame`/`cross_origin_frame`/
`in_frame_js_click`/`shadow_dom`/`coordinates`/`handler`）；`full` 模式的 step 行在
帧内 JS 兜底时带 `data.degraded=in_frame_js_click`，并把 `untrusted` 标为 `true`。

### 5.6 取消与并发

- 每个步骤前检查 `context.cancel_event`；取消返回 `fallback("cancelled")`，不抛异常。
- 一条规则在一个页面只执行一次；`AutomationRunner` 的顺序保证没有并发重入。
- trace 写入用追加模式 + 单行 flush；写盘失败只记日志，不影响规则结果。
- 变量作用域按执行实例创建，不跨页面共享。

### 5.7 能力矩阵与降级

| 能力 | 主文档 | 同源 iframe | 跨域 iframe（Playwright） | 跨域 iframe（nodriver） |
|---|---|---|---|---|
| 定位 | ✅ | ✅ | ✅ | ⚠️ 仅 URL/占位 |
| 真实鼠标点击 | ✅ | ✅（累加偏移） | ✅（偏移可用） | ❌ |
| JS 点击降级 | ✅ `force` | ✅ `force` | ✅ 帧内 `force` | ❌ |
| 输入 | ✅ | ✅ | ✅ | ❌ |
| 断言文本 | ✅ | ✅ | ✅ | ⚠️ 仅主文档 |

图例：✅ 交付验收；⚠️ 部分可用并记录告警；❌ 返回明确错误码，由调用方回退。

---

## 六、匹配与加载

### 6.1 Matcher v2

- `PageSignature` 增加 `frame_urls: list[str]`，由 `collect_page_signature()` 从 `page.frames()` 读取（跨域占位帧的 URL 也可读）。
- 计分函数拆成 `score_rule_v2(signature, rule) -> int`，保持纯同步、不抛异常。
- `require_all_signatures` 在计分前做门槛检查。
- 正则编译失败按未命中处理，并记录一次 warning；同一规则的正则只编译一次（加载时缓存）。
- 保留 v1 计分路径，避免现有测试与线上行为漂移。

### 6.2 Loader v2

- 解析顺序：文件 JSON → 顶层 `schema_version` → 逐条 `from_dict`（v1/v2）→ 归一化 → 校验 → 返回。
- **last-good**：模块级缓存 `{绝对路径: (rules, file_version)}`（上限 32 条路径，不按
  mtime 失效）。**只在「读不到 / JSON 坏 / 顶层结构不对」时**返回上一次成功快照，并记
  `rules_last_good_used`。文件合法但条目全被跳过时返回空列表：`{"rules": []}` 被视为
  「显式清空」，不回退。
- **原子读**：先 `read_text`，再 `json.loads`；捕获 `OSError/JSONDecodeError/UnicodeError`。
- **原子写**（供 CLI/API 使用）：写 `rules.json.tmp` → `fsync` → `os.replace`；备份 `rules.json.bak.{ts}`，保留最近 5 份。
- 加载结果附带 `RuleLoadReport`（`file_version/total/loaded/skipped/error/last_good`），
  CLI 与日志共用。

### 6.3 Dispatcher 路由

```python
async def dispatch_automation_rule(context):
    rule = context.rule
    if rule is None: return fallback("no_rule")
    if rule.actions:
        return await run_action_rule(context)
    if rule.module and rule.function:
        return await dispatch_automation_handler(context)
    return fallback("no_handler", f"规则 {rule.name!r} 既无 actions 也无 handler")
```

`actions` 与 `module` 同时存在时，引擎优先，handler 不执行；trace 记录 `handler_skipped=true`，避免双重副作用。

### 6.4 热加载边界

- 生效时机：下一次 `load_rules()`，即下一次「页面白屏完成 → 规则路由」。
- 不监听文件系统事件；不后台线程轮询；不需要重启。
- 修改中的文件可能被读到半截：CLI 用原子替换规避；手工编辑建议先写临时文件再 `mv`。
- 规则文件解析失败：保留 last-good；日志 `读取/解析自动化规则文件失败: <path> (<error>)`，
  命中快照时再记 `rules_last_good_used path=... rules=... error=...`。
  （原计划的「连续 3 次失败升级 error」未实现：每次失败已经是 error 级，无需计数。）

### 6.5 规则规模与性能

- 预期 <200 条；单次加载 <20 ms。
- `collect_page_signature()` 只探测候选规则声明的选择器，去重后一次性 `evaluate`，避免 O(规则数) 次往返。
- 同一 URL 的签名可缓存 3 秒（仅内存），页面导航后失效；缓存键含 `page.url` 与 DOM 根节点数量。
  **实现状态：未做**。当前 `collect_page_signature()` 每次页面路由调用一次，规则规模 <200 时
  单次开销可忽略；等出现「多规则重复探测同一选择器」的实测瓶颈再加。

---

## 七、AI 自编写与加载闭环

### 7.1 六阶段

```mermaid
flowchart LR
    P1[1 探测<br/>录制/实例 DOM] --> P2[2 起草<br/>match + actions]
    P2 --> P3[3 静态校验<br/>validate 0 error]
    P3 --> P4[4 解析演练<br/>dryrun 全部可定位]
    P4 --> P5[5 启用<br/>enabled=true + 热加载]
    P5 --> P6[6 观测/回滚<br/>trace + disable]
    P6 -->|选择器漂移| P2
```

每一阶段的产物与退出标准：

| 阶段 | 产物 | 退出标准 |
|---|---|---|
| 1 探测 | `automation_recordings/{host}/{ts}/` 下的 `dom_snapshot.json`、`dom_summary.json`、`candidate_rule.json` | 页面 URL、标题、iframe URL、可见元素清单齐全 |
| 2 起草 | 规则 JSON（`enabled=false`），写入 `automation_rules/drafts/{name}.json` | `match` 至少 1 个域名/URL 条件 + 1 个 DOM/帧/正文条件；`actions` ≥1 |
| 3 校验 | 校验报告（文本或 JSON） | 0 error；warning 逐条解释 |
| 4 演练 | `dryrun` 报告 + 首次真实运行 trace | 每个 target 解析到唯一可见元素；真实运行 `result=ok` |
| 5 启用 | `rules.json` 合并后的规则 | 下一次访问日志出现 `action_rule=... result=ok` |
| 6 观测 | trace、截图、日志 | 连续 3 次访问成功；失败可按 §9.4 定位 |

### 7.2 录制产物 v2

`build_candidate_rule()` 输出的是**单条规则对象**（`automation_recordings/.../` 下的
`candidate_rule.json` 就长这样，不是文件级 `{rules: [...]}` 包装）：

```json
{
  "name": "cwp8.tigjiz.cn-draft",
  "enabled": false,
  "priority": 0,
  "schema_version": 2,
  "domain_patterns": ["cwp8.tigjiz.cn"],
  "dom_signatures": ["button.el-button.el-button--danger"],
  "match": {
    "domain_patterns": ["cwp8.tigjiz.cn"],
    "frame_urls": ["popis.yvcxee.com"],
    "dom_signatures": [
      {"frame_locator": "iframe", "element_locator": "button.el-button--danger"}
    ],
    "min_score": 70
  },
  "actions": [],
  "on_error": "fallback",
  "module": "",
  "function": "",
  "requires_sms": false,
  "metadata": {
    "author": "recorder",
    "status": "draft",
    "source": "recording",
    "recorded_url": "https://...",
    "version": 1
  }
}
```

- 顶层 `domain_patterns`/`dom_signatures` 保留 v1 兼容形态（主文档选择器，最多 5 条），
  `match` 里另给帧 URL 与帧内签名；旧工具仍能读。
- `actions` 为空数组，等待 AI 依据 `ai_context.suggested_actions` 补全。
- `domain_patterns` 里放的是**原始 hostname**（`cwp8.tigjiz.cn`，点号未转义，按正则
  解释时等价于任意字符）。启用前建议收窄成 `(^|[.])cwp8[.]tigjiz[.]cn$`。
- 转录成规则文件时由 `action_rule_cli draft` 包装成 `{"schema_version":2,"rules":[...]}`，
  并把 `metadata.source` 改写成 `recording:<路径>`、追加 `metadata.ai_context=<路径>`。

新增 `ai_context.json`：

| 字段 | 内容 |
|---|---|
| `url/title/hostname` | 页面基础信息 |
| `frames[]` | `index/url/selectors[]/same_origin` |
| `candidates[]` | 每个可见交互元素的 `tag/text/role/id/classes/placeholder/css_selector/stable_score/reasons[]` |
| `suggested_actions[]` | 依据元素类型给出的动作草稿：`button → click`、`input[type=text] → fill`、`iframe → frame 目标` |
| `warnings[]` | 重复选择器、跨域帧、无稳定属性等 |

`stable_score` 规则：`role+name` 90；`data-testid` 85；`id` 80；`text` 70；`name` 属性 65；`class` 50；结构路径 20。AI 只选 `stable_score ≥ 65` 的元素作为首选，低于 65 必须提供 fallback。

### 7.3 CLI

```bash
# 静态校验（v1 + v2 混排）
uv run python -m libs.action_rule_cli validate automation_rules/rules.json

# 列出规则与状态
uv run python -m libs.action_rule_cli list

# 从录制产物生成草稿（不启用）
uv run python -m libs.action_rule_cli draft \
  --recording automation_recordings/cwp8.tigjiz.cn/20260620_222627_886002 \
  --out automation_rules/drafts/cwp8_survey.json

# 只解析不点击：打印每个 target 的命中元素、bbox、frame
uv run python -m libs.action_rule_cli explain \
  --rule cwp8_survey_three_steps --url "https://..."

# 合并草稿到正式文件（原子替换 + 备份）
uv run python -m libs.action_rule_cli merge \
  --draft automation_rules/drafts/cwp8_survey.json

# 启停（都会先校验再原子替换并留备份）
uv run python -m libs.action_rule_cli enable --rule cwp8_survey_three_steps
uv run python -m libs.action_rule_cli disable --rule cwp8_survey_three_steps

# trace 汇总（含失败截图路径）
uv run python -m libs.action_rule_cli trace --rule cwp8_survey_three_steps --limit 5
```

实现后的可用参数：

| 子命令 | 主要参数 |
|---|---|
| `validate` | `[path]` `--json` `--strict` `--quiet` |
| `list` | `[path]` `--json` |
| `explain` | `--rule` `--rules` `--url` `--json` |
| `draft` | `--recording`（必填）`--out` `--name` `--dry-run` `--json` |
| `merge` | `--draft`（必填）`--rules` `--replace` `--dry-run` |
| `enable` / `disable` | `--rule`（必填）`--rules` `--dry-run` |
| `trace` | `--dir` `--date YYYYMMDD` `--rule` `--limit` `--json` |

默认路径：规则 `automation_rules/rules.json`、草稿 `automation_rules/drafts/`、
trace `automation_rules/traces/`。

命令退出码：`0` 通过；`1` 有 error（`--strict` 时 warning 也算）；`2` 参数错误；
`3` 运行时不可用（`explain --url` 打不开浏览器）。

skill 内的 `scripts/validate_rules.py` 与 `libs.action_rule_validator` 同源同码：
错误码、级别与消息文本一致，`--parity` 可对同一份文件逐条比对
`(code, severity, rule, step, message)`，
仓库内应输出 `parity: ok`。

### 7.4 skill 规范

skill 目录：

```text
.claude/skills/kunkun-action-rules/
├── SKILL.md
├── references/
│   ├── rule-schema.md          # 字段、动作、locator 文法、错误码
│   └── authoring-playbook.md   # 选择器策略、配方、故障排查、检查清单
├── scripts/
│   └── validate_rules.py       # 单文件静态校验器（仓库外也能跑；--parity 与 libs 对齐）
└── examples/
    ├── iframe-three-steps.json
    ├── login-sms.json
    └── conditional-popup.json
```

skill 必须回答四个问题：

1. **什么时候该写规则**：重复访问、步骤确定、页面有稳定特征；一次性页面不建规则。
2. **怎么写**：match 窄、target 有 fallback、每步有超时、危险动作显式声明、草稿默认禁用。
3. **怎么校验与演练**：命令、错误码、dry-run 判读、真实演练观察点。
4. **怎么加载与回滚**：备份、原子合并、`enabled` 开关、热加载生效时机、trace 检索。

skill 的「能力闸门」：执行前先检查 `libs/action_rule_engine.py` 是否存在、
`python -m libs.action_rule_cli --help` 是否可用、当前后端是什么。**仓库内三项均已就绪**；
闸门保留给「在旧运行目录/瘦客户端上工作」的场景：引擎缺失时只允许产出 `enabled=false`
草稿，并明确告知用户当前运行时只会回退 AI 流程。

交付状态（2026-12-01）：`SKILL.md` + 2 篇 references + 3 个示例 + 单文件校验器全部就位，
三个示例均为 `0 error / 0 warning`；skill 通过 `~/.dsh/skills/kunkun-action-rules`
软链挂载，加载不影响 `kunkun-api`、`kunkun-cdp`。

### 7.5 质量门与错误码

静态校验错误码（完整表在 `references/rule-schema.md`）：

| 码 | 含义 | 典型修复 |
|---|---|---|
| `E001` | JSON 解析失败 | 用 `jq .` 定位行号 |
| `E002` | rule 非对象 / name 缺失 / 重名 | 补 `name`，保证唯一 |
| `E003` | 正则编译失败 | 用 `[.]` 替代 `\.`，避免裸反斜杠 |
| `E004` | 未知 action | 查 §4.4 动作表 |
| `E005` | 必填字段缺失 | 补 target/value/key |
| `E006` | locator 文法错误 | 去掉 `:has-text`，改用 `text=` |
| `E007` | 步骤/预算超限 | 拆分规则或提高 limits（需说明理由） |
| `E008` | 危险动作未声明 | 确认意图后设 `metadata.allow_dangerous=true` |
| `E009` | 坐标/handler/环境变量未放行 | 改用 locator；或补对应 `allow_*` 与 `reason` |
| `E010` | 启用但无 actions/handler | 补动作或先设 `enabled=false` |
| `W001` | 域名 `.*` 过宽 | 收窄到具体 hostname |
| `W002` | 无 fallback | 至少补 1 条 |
| `W003` | 非标准 CSS 伪类 | 改 `text=` / `role=` |
| `W004` | 点击后无等待/断言 | 补 `wait_for` 或 `assert` |
| `W005` | 无 `metadata.author` | 补作者与来源 |
| `W006` | 重复签名 | 去重 |
| `W007` | 启用但状态为 draft | 先演练再改 `active` |

### 7.6 回滚

1. `disable --rule NAME` 或手工 `enabled=false`。
2. 合并前备份自动保留；`rules.json.bak.{ts}` 可直接 `cp` 回去。
3. 回滚后下一次访问即恢复 AI 流程，无需重启。
4. 在 `metadata.notes` 记录回滚原因与日期，避免同一条规则被反复试错。

---

## 八、治理

### 8.1 危险动作

点击目标的文本/可访问名命中以下词时，校验器报 `E008`：

```text
删除 / 注销 / 退出登录 / 解绑 / 提现 / 转账 / 清空 / 重置密码 / 移除 / 退款
```

`metadata.allow_dangerous=true` 才放行，且必须同时提供 `metadata.reason`。支付/下单类动作不在默认拦截表内，但建议在 `metadata.notes` 写清业务意图。

### 8.2 变量与环境

- 规则文件不落明文手机号、验证码、token、密码；用 `${env.KUNKUN_RULE_*}` 或 `sms` 动作。
- 环境变量只允许 `KUNKUN_RULE_` 前缀，避免规则把进程环境带进 URL。
- trace 脱敏键：`phone`、`mobile`、`code`、`token`、`password`、`secret`、`cookie`。
- `navigate` 的 URL 只允许 `http/https`；变量插值后再次校验协议。

### 8.3 文件完整性

- 手工编辑前备份；CLI 合并使用原子替换。
- 规则文件权限保持当前用户可读写，不额外放宽。
- 解析失败直接记 error 日志（每次失败都是 error，不做计数升级）；last-good 生效时在
  trace 的 `start` 行标记 `last_good=true`。

### 8.4 审计

- 每条规则必须有 `metadata.author`、`metadata.source`、`metadata.version`。
- 启停操作写日志：`rule_toggle name=... enabled=... by=...`。
- 规则变更建议在 `docs/releases/` 或 CHANGELOG 留一行，不强制。

### 8.5 权限边界

- 规则文件是本地受信配置，写入权限等同本机用户权限；不引入额外服务端审批。
- `handler` 动作等于执行本地 Python，校验器对未声明 `allow_handler` 的规则报错；评审时按代码变更对待。
- API 侧（若后续开放 `/automation/rules`）只允许 `admin` scope；本期不实现写接口。

---

## 九、观测与运维

### 9.1 日志字段

实现采用「中文句 + `key=value`」，可直接 `rg`：

```text
命中自动化规则 rule=<name> hostname=<host> matched_selectors=[...]
规则 <name> 已完整处理页面，跳过 AI 流程
动作规则完成 rule=<name> steps=<n> clicks=<n> duration_ms=<n>
动作规则失败 rule=<name> code=<error_code> detail=<message>
rules_last_good_used path=<path> rules=<n> error=<reason>
跳过无效自动化规则条目 [index=<i>] <reason>: <snippet>
跳过不可用自动化规则（无匹配条件）: name=<name>
```

关键日志点：加载（规则数/跳过数/last-good）、命中（rule + 得分维度）、每步失败
（step/action/locator/code 在 trace 里，日志给汇总 code）、结束（steps/clicks/duration）。

### 9.2 trace schema

`start` 行：

```json
{"ts":"2026-11-30T12:00:00+08:00","event":"start","rule":"cwp8_survey_three_steps","host":"cwp8.tigjiz.cn","url":"https://...","schema_version":2,"steps":7,"last_good":false,"capabilities":{"backend":"playwright","same_origin_frame":"yes","cross_origin_frame":"yes","in_frame_js_click":"yes","shadow_dom":"yes","coordinates":false,"handler":false}}
```

`step` 行（full 模式；帧内 JS 兜底时额外带 `data` 与 `untrusted=true`）：

```json
{"ts":"...","event":"step","id":"q1","action":"click","locator":"role=button[name='满']","frame":"popis.yvcxee.com","matched_by":"role","bbox":[120,240,80,32],"duration_ms":143,"result":"ok","untrusted":false}
{"ts":"...","event":"step","id":"q1","action":"click","locator":"role=button[name='满']","frame":"popis.yvcxee.com","matched_by":"role","bbox":[120,240,80,32],"duration_ms":143,"result":"ok","untrusted":true,"data":{"degraded":"in_frame_js_click","offset":"missing"}}
```

`end` 行：

```json
{"ts":"...","event":"end","result":"ok","duration_ms":1840,"clicks":3,"error":null}
```

### 9.3 指标

桌面端不做 Prometheus，只做日志聚合：

| 指标 | 来源 | 用途 |
|---|---|---|
| 规则命中率 | `命中 / 有规则页面` | 判断规则覆盖是否有效 |
| 规则成功率 | `result=ok / 命中` | 选择器漂移预警 |
| 回退率 | `result=fallback / 命中` | 定位问题的主要信号 |
| 平均耗时 | `duration_ms` | 预算是否合理 |
| 每规则失败 Top3 | `error` 聚合 | 维护优先级 |

### 9.4 常见故障

| 现象 | 可能原因 | 定位 | 修复 |
|---|---|---|---|
| 规则不命中 | 域名正则不匹配 / `min_score` 过高 / 签名不在主文档 | 日志 `未命中自动化规则，回退 AI 流程 hostname=...` | 用 `explain` 打印 score 明细，收窄或补签名 |
| 命中后回退 | 选择器失效 / 元素被遮挡 / 超时 | trace 的 `error` 与 failure 截图 | 补 fallback、延长 timeout、先关弹窗 |
| 点击错元素 | `nth` 越界后静默取首个（旧行为） | trace `matched_by` 与 bbox | 新引擎越界即失败；用 `role+name` 收窄 |
| 输入为空 | `clear` 后未聚焦 / 变量缺失 | trace `variable_missing` | 补变量或先 `click` 聚焦 |
| iframe 定位失败 | 跨域帧 + nodriver / URL 子串不匹配 | `cross_origin_frame` / `frame_not_found` | 切 Playwright 演练；或改用 handler |
| 规则改了不生效 | 文件未保存 / JSON 损坏 / 读的是另一个运行目录 | 日志 `读取/解析自动化规则文件失败` / `rules_last_good_used` | `jq .` 校验；确认 `RUNNING_PATH` |
| 规则重复执行 | 同一页面多次进入路由 | trace 出现多个 start | 检查访问流程是否重复触发；引擎侧加页面级幂等键 |

---

## 十、测试计划

### 10.1 单元测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_action_rule_models.py` | v1/v2 解析、默认值、非法类型、冻结不可变 |
| `tests/test_action_rule_locator.py` | 文法解析、角色映射、非法伪类、xpath 限制 |
| `tests/test_action_rule_validator.py` | E001–E010、W001–W007、strict 模式、JSON 输出 |
| `tests/test_action_rule_engine.py` | 假 page 驱动：成功、超时、optional、retry、预算、abort |
| `tests/test_action_rule_variables.py` | 内置/环境/规则/步骤产出、脱敏、缺失变量 |
| `tests/test_action_rule_trace.py` | summary/full 行数、失败截图路径、写盘失败降级 |

### 10.2 集成测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_action_rule_dispatch.py` | actions 优先、handler 兼容、双空回退、异常隔离 |
| `tests/test_action_rule_loader_v2.py` | 混排、last-good、坏 JSON、原子写、并发读 |
| `tests/test_action_rule_matcher_v2.py` | 六维计分、min_score、require_all、frame_urls |
| `tests/test_action_rule_compat.py` | 现有 3 条 v1 规则命中与 handler 行为不变 |
| `tests/test_automation_recorder_v2.py` | candidate v2、ai_context、stable_score、去重 |

### 10.3 端到端

用本地静态页 + `http.server` 起 fixture，覆盖：

1. 主文档按钮点击 → 文本变化 → assert 通过。
2. 输入框 fill → 提交 → URL 变化。
3. 同源 iframe 按钮点击。
4. 条件弹窗：存在则关闭，不存在则跳过。
5. 选择器缺失 → fallback，后续 AI 流程被调用一次。
6. 预算超限 → failed，不进入 AI。
7. 坏 JSON → last-good，规则仍可命中。
8. 热加载：改文件后下一次访问使用新规则。

### 10.4 验收矩阵

| 目标 | 用例 | 通过标准 |
|---|---|---|
| G1 | 新增一条规则，`git diff --stat` 只有 JSON/MD | 无 `.py` 变更 |
| G2 | 30 页样本（10 正 / 20 负） | 正样本全命中，负样本 0 命中 |
| G3 | fixture 1–4 | 全部 `result=ok` |
| G4 | fixture 5–6 | 5 返回 fallback 且 AI 被调用一次；6 返回 failed 且 AI 未调用 |
| G5 | 修改规则不重启 | 下一次访问生效；坏 JSON 保留 last-good |
| G6 | skill 全流程走一遍 | validate 0 error、dryrun 全解析、trace 可见 |
| G7 | 检查 trace 与日志 | 字段齐全、失败有截图、可按 rule 检索 |

实测（2026-12-01）：

| 目标 | 证据 |
|---|---|
| G1 | v2 示例与仓库规则全部是 JSON；`libs/` 变更只为引擎与加载，没有为规则新增 Python |
| G2 | `tests/test_action_rule_matcher_v2.py` 11 例覆盖六维计分、`min_score`、`require_all_signatures`、帧 URL |
| G3 | `tests/test_action_rule_engine.py` 36 例 + `tests/fixtures/action_rule_pages/` 12 个本地页 |
| G4 | 失败码映射用例（fallback / failed / optional / retry / 取消） |
| G5 | `test_action_rule_loader_v2.py` 13 例：坏 JSON → last-good、`{"rules":[]}` 尊重、并发读 |
| G6 | skill 三个示例 0 error / 0 warning；`draft` 产物校验通过；`explain` 静态解析可用 |
| G7 | `test_action_rule_trace.py` 8 例：summary/full 行数与字段、失败截图路径、写盘失败降级 |

回归命令：

```bash
uv run pytest -q                                   # 全仓 2959 passed, 1 xpassed
uv run pytest -q tests/test_action_rule_*.py tests/test_automation_recorder_v2.py  # 308 passed, 1 xpassed
uvx ruff check libs/action_rule_*.py libs/automation_models.py
uv run pytest -q tests/test_automation_end_to_end.py tests/test_automation_rule_loader.py
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json
```

---

## 十一、任务拆解、里程碑与排期

### 11.1 任务表

| ID | 任务 | 产出 | 依赖 | 人日 | 状态 |
|---|---|---|---|---|---|
| T1 | 模型与 schema | `action_rule_models.py`、`AutomationRule` 扩展、v1 归一化 | — | 1.5 | 已交付 |
| T2 | 静态校验器 + CLI validate | `action_rule_validator.py`、`action_rule_cli.py`、错误码 | T1 | 1.5 | 已交付 |
| T3 | locator 解析与定位 | `action_rule_locator.py`、角色映射、shadow DOM | T1 | 2 | 已交付 |
| T4 | 执行引擎核心 | click/fill/wait/assert、预算、取消、trace | T2,T3 | 2 | 已交付 |
| T5 | 分发与加载改造 | dispatcher 路由、last-good、原子写 | T4 | 1 | 已交付（含 Matcher v2） |
| T6 | iframe 与后端适配 | 同源帧、跨域帧、能力降级 | T3,T4 | 2 | 已交付（含高级步骤） |
| T7 | Matcher v2 | frame_urls、url/title/text、min_score | T1 | 1 | 并入 T5 |
| T8 | 高级步骤 | if/repeat/extract/sms/handler | T4 | 1.5 | 并入 T6 |
| T9 | 录制 v2 | candidate v2、ai_context、stable_score | T1 | 1.5 | 已交付（含 CLI 工具） |
| T10 | explain/dryrun + trace 工具 | CLI explain、trace 汇总、失败截图 | T4,T6 | 1 | 已交付 |
| T11 | skill 包与文档 | `SKILL.md`、schema、playbook、examples、校验脚本 | T2 | 1 | 已交付 |
| T12 | 测试与回归 | 单元/集成/e2e、v1 兼容、性能 | T5–T11 | 2 | 已交付（v2 相关 308 passed / 1 xpassed） |
| T13 | OOPIF 交互攻坚（可选） | nodriver 帧级点击/求值可行性报告或 PoC | T6 | 2 | 未启动 |

合计约 18 人日（不含 T13）；按 1 人并行 2–3 天一个里程碑。

### 11.2 里程碑

| 里程碑 | 范围 | 出口标准 | 累计人日 |
|---|---|---|---|
| **M1 契约与校验** | T1–T2 | 模型冻结；`validate` 可对现有文件给出稳定报告；skill 脚本同源 | 3 |
| **M2 主文档可执行** | T3–T5 | fixture 1/2/5/6 通过；v1 回归通过；坏 JSON 保留 last-good | 8 |
| **M3 iframe 与高级步骤** | T6–T8 | 同源帧通过；Playwright 跨域帧通过；if/repeat/sms 通过 | 12.5 |
| **M4 编写闭环交付** | T9–T12 | 录制 v2、explain、skill、e2e 全绿；文档更新 | 18 |

### 11.3 排期

```mermaid
gantt
    title Action Rules v2 交付排期（人日）
    dateFormat  YYYY-MM-DD
    axisFormat  %m-%d
    section M1
    T1 模型与 schema           :t1, 2026-12-01, 2d
    T2 校验器与 CLI            :t2, after t1, 2d
    section M2
    T3 locator 与定位          :t3, after t2, 2d
    T4 引擎核心               :t4, after t3, 2d
    T5 分发与加载             :t5, after t4, 1d
    section M3
    T6 iframe 适配            :t6, after t5, 2d
    T7 Matcher v2             :t7, after t5, 1d
    T8 高级步骤               :t8, after t6, 2d
    section M4
    T9 录制 v2                :t9, after t7, 2d
    T10 explain/trace         :t10, after t8, 1d
    T11 skill 与文档          :t11, after t2, 1d
    T12 测试与回归            :t12, after t10, 2d
```

**推荐顺序**：T1 → T2 → T11（skill 先可用）→ T3 → T4 → T5 → T7 → T6 → T8 → T9 → T10 → T12。T13 在 M4 后按真实站点需求决定是否启动。

---

## 十二、风险与备选

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 选择器随页面改版漂移 | 高 | 规则回退率升高 | `role/text` 优先、强制 fallback、trace 聚合失败 Top3、每周巡检 |
| AI 写出「看起来对」的规则 | 中 | 误点/空转 | 三道闸 + 危险词拦截 + 草稿默认禁用 |
| 跨域 iframe 在 nodriver 下不可用 | 高 | iframe 站点只能回退 | 能力矩阵前置说明；Playwright 演练；T13 攻坚 |
| 规则文件被写坏 | 中 | 全部规则失效 | 原子写 + last-good + `jq .` 校验 |
| 规则过多导致匹配变慢 | 低 | 页面就绪延迟 | 选择器去重、签名缓存、规则上限 200 |
| `force` 点击绕过可点击性检查 | 中 | 点到遮挡层/误触 | 默认 false；校验告警；trace 标 `untrusted` |
| `handler` 被滥用 | 低 | 回到「写 Python」老路 | `allow_handler` 显式声明 + 评审 |
| 环境变量泄露 | 低 | 规则把本地配置带进 URL | `KUNKUN_RULE_` 前缀白名单 + 变量脱敏 |

**备选方案**：如果 T6 跨域帧在 Playwright 下也遇到偏移映射问题，降级为「帧内 JS click + 显式 `untrusted` 标记」，并把真实鼠标点击作为 T13 的后续优化；功能可用性优先于事件可信度。

---

## 附录 A：完整规则示例（条件弹窗 + 登录）

```json
{
  "schema_version": 2,
  "rules": [
    {
      "name": "example_login_with_sms",
      "schema_version": 2,
      "enabled": false,
      "priority": 60,
      "match": {
        "domain_patterns": ["(^|[.])example[.]com$"],
        "url_patterns": ["/login"],
        "dom_signatures": ["input[name='phone']", "input[name='code']"],
        "min_score": 70
      },
      "variables": {
        "phone": "${env.KUNKUN_RULE_PHONE}"
      },
      "actions": [
        {"id": "close_popup", "action": "if",
         "condition": {"target": {"locator": "text=知道了", "fallbacks": ["text=关闭"], "timeout_ms": 800}},
         "then": [{"action": "click", "target": {"locator": "text=知道了", "fallbacks": ["text=关闭"]}}]},
        {"id": "phone", "action": "fill",
         "target": {"locator": "css=input[name='phone']", "fallbacks": ["css=#phone"]},
         "value": "${phone}"},
        {"id": "send", "action": "click",
         "target": {"locator": "role=button[name='获取验证码']", "fallbacks": ["text*=验证码"]}},
        {"id": "code", "action": "sms", "purpose": "login", "timeout_s": 120, "save_as": "sms_code"},
        {"id": "fill_code", "action": "fill",
         "target": {"locator": "css=input[name='code']", "fallbacks": ["css=#code"]},
         "value": "${sms_code}"},
        {"id": "submit", "action": "click",
         "target": {"locator": "role=button[name='登录']", "fallbacks": ["text=登录"]}},
        {"id": "done", "action": "assert", "url_contains": "/home", "timeout_ms": 10000}
      ],
      "limits": {"max_steps": 20, "max_duration_ms": 180000, "max_clicks": 10},
      "on_error": "fallback",
      "metadata": {
        "author": "ai:lead",
        "status": "draft",
        "source": "manual",
        "version": 1,
        "allow_dangerous": false
      }
    }
  ]
}
```

---

## 附录 B：skill 包与加载

安装（本机）：

```bash
ln -sfn "$HOME/Works/KunKun/.claude/skills/kunkun-action-rules" \
  "$HOME/.dsh/skills/kunkun-action-rules"
```

验证：

```bash
ls -l "$HOME/.dsh/skills/kunkun-action-rules"
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/rules.json
```

skill 的加载语义有两层：

1. **skill 本身被 AI 加载**：DSH 启动时扫描 `~/.dsh/skills`，symlink 指向本仓库；新会话即可在 skill 目录看到。
2. **规则被运行时加载**：规则写入 `automation_rules/rules.json`，下一次页面路由生效，无需重启。

### 实测（2026-12-01）

```text
$ ls -l ~/.dsh/skills/ | grep kunkun
kunkun-action-rules -> /Users/crymang/Works/KunKun/.claude/skills/kunkun-action-rules
kunkun-api          -> /Users/crymang/Works/KunKun/.claude/skills/kunkun-api

$ readlink -f ~/.dsh/skills/kunkun-action-rules
/Users/crymang/Works/KunKun/.claude/skills/kunkun-action-rules
```

| 检查 | 结果 |
|---|---|
| `kunkun-action-rules/SKILL.md` frontmatter | `name/description/whenToUse/metadata` 齐备，`description` 187 字符 |
| `kunkun-api`、`kunkun-cdp` | 未被改动；frontmatter 均正常。`kunkun-api` 有 `~/.dsh` 软链指向仓库内目录；`kunkun-cdp` 无 `~/.dsh` 软链，走项目内 `.claude/skills` 发现 |
| skill 内相对链接 | SKILL.md 与 references、docs 与计划书互链：0 条缺失 |
| examples | 三个示例均解析为 v2（`schema_version=2`），校验 0 error / 0 warning |

---

## 附录 C：术语

| 术语 | 含义 |
|---|---|
| v1 规则 | 只有匹配字段 + `module/function` 的现有规则 |
| v2 规则 | 带 `match` + `actions` 的声明式规则 |
| target | 一个待定位元素：locator + fallback + frame + nth |
| locator | 引擎自定义的元素描述文法，不是 Playwright locator |
| dry-run | 只解析 target、不点击的演练 |
| last-good | 最近一次成功加载的规则快照 |
| OOPIF | 跨站隔离 iframe（独立 target） |
| trust click | 通过鼠标/触摸事件派发的点击；JS `el.click()` 记为 `untrusted` |
