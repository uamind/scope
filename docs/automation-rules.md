# KunKun 自动化热更新规则系统使用文档

本文档面向运营、配置与 AI 编写者，说明外置 JSON 规则文件的两种形态、匹配与分流、
校验与加载、回滚与观测。

- **v1 规则**：匹配字段 + `module/function`，命中后调用 Python handler（历史形态，
  现有 3 条规则保持原样运行）。
- **v2 规则**：`match + actions` 声明式动作序列，命中后由内置引擎执行
  点击/输入/等待/断言，**不需要写任何 Python**。

规则文件支持热更新：改完 `rules.json`，下一次页面白屏完成后的规则路由即生效，
无需重启、无需重新打包。

> **实现状态（2026-12-01）**：Action Rules v2 的模型、静态校验器、CLI、locator、
> 执行引擎、加载/匹配/分发改造、录制 v2 与测试已全部合入；v1 规则零改动兼容。
> 设计与验收记录见 [Action Rules v2 计划书](plans/2026-11-30-kunkun-action-rules-plan.md)；
> 字段字典与配方见 [skill: kunkun-action-rules](../.claude/skills/kunkun-action-rules/SKILL.md)。

---

## 一、实现状态与快速入口

| 能力 | 实现位置 | 状态 |
| --- | --- | --- |
| v2 模型与 schema | `libs/action_rule_models.py`、`libs/automation_models.py` | 已实现 |
| 静态校验器 | `libs/action_rule_validator.py`（运行时权威）<br>`.claude/skills/kunkun-action-rules/scripts/validate_rules.py`（单文件副本，`--parity` 对齐） | 已实现 |
| 命令行 | `libs/action_rule_cli.py`（validate/list/explain/draft/merge/enable/disable/trace） | 已实现 |
| locator 与元素定位 | `libs/action_rule_locator.py` | 已实现 |
| 执行引擎 | `libs/action_rule_engine.py`、`libs/action_rule_runtime.py` | 已实现 |
| 加载/匹配/分发 | `libs/automation_rule_loader.py`、`libs/automation_rule_matcher.py`、`libs/automation_dispatcher.py` | 已实现 |
| 录制 v2 | `libs/automation_recorder.py`（`candidate_rule.json` + `ai_context.json`） | 已实现 |
| skill | [.claude/skills/kunkun-action-rules](../.claude/skills/kunkun-action-rules/SKILL.md) | 已交付 |
| 测试与回归 | `tests/test_action_rule_*.py`、`tests/test_automation_recorder_v2.py` | 308 passed / 1 xpassed（v2 相关 13 个文件）；全仓 2959 passed / 1 xpassed |

日常最常用的四条命令（在仓库根目录或运行目录执行，二者规则路径一致）：

```bash
# 1) 静态校验（skill 脚本；--parity 顺带和运行时实现逐条比对）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json

# 2) 列出规则与状态（版本 / 启用 / 优先级 / 步数 / 门槛 / 作者）
uv run python -m libs.action_rule_cli list

# 3) 从录制产物生成 v2 草稿（默认 enabled=false、actions=[]）
uv run python -m libs.action_rule_cli draft --recording automation_recordings/<host>/<ts>

# 4) 汇总最近的 trace 与失败截图
uv run python -m libs.action_rule_cli trace --limit 10
```

---

## 二、规则文件位置

规则文件位于**运行目录**下（与程序运行数据同级，便于打包后热更新）：

```
{运行目录}/automation_rules/rules.json
```

同级的三个子目录：

| 路径 | 用途 | 谁写 |
| --- | --- | --- |
| `automation_rules/drafts/` | 未合并的规则草稿（`enabled=false`）与 `ai_context.json` | CLI `draft` / 人工 |
| `automation_rules/traces/{YYYYMMDD}/` | 每次规则执行的 JSONL trace 与失败截图 | 引擎 |
| `automation_recordings/{域名}/{时间戳}/` | 录制产物（DOM、候选元素、候选规则、AI 上下文） | 录制器 |

- 首次运行时若 `rules.json` 不存在，程序会自动写入一份**示例规则文件**并在日志提示。
- 修改 `rules.json` 后，下一次任务访问加载即生效，无需替换程序本体。
- 手工编辑前建议备份；用 CLI `merge/enable/disable` 时会自动备份并原子替换。

---

## 三、规则文件结构与版本

顶层推荐对象形式；也接受裸数组（等价于文件级 `schema_version=1`）：

```json
{
  "schema_version": 2,
  "rules": []
}
```

- `schema_version` 是**文件级默认值**，取值 `1` 或 `2`，缺省按 `1` 处理。
- 单条规则可用自己的 `schema_version` 覆盖文件级默认值。
- 同一文件允许 v1 与 v2 混排，加载器逐条归一化。
- **只要一条规则写了非空 `actions`，它就按 v2 解析**（即使没写 `schema_version`）；
  但把 v2 规则并入既有 v1 文件时仍建议显式写 `"schema_version": 2`，可读性最好。
- 整份文件不需要因为某条 v2 规则而改成 `2`：文件级版本会改变 v1 规则的
  `min_score` 缺省值（v1 缺省 `1`、v2 缺省 `60`）。

### 3.1 v1 字段（继续有效）

```json
{
  "name": "ecommerce_example",
  "enabled": true,
  "priority": 10,
  "domain_patterns": [".*[.]example-shop[.]com$"],
  "dom_signatures": [".cart-button", "#checkout"],
  "module": "handler",
  "function": "ecommerce_process",
  "requires_sms": false,
  "metadata": {"desc": "电商下单页示例规则"}
}
```

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 规则唯一名称。缺失或空白的条目会在加载时跳过。 |
| `enabled` | bool | 否 | 默认 `true`；`false` 不参与匹配。 |
| `priority` | int | 否 | 默认 `0`；多条规则同时命中时**高者胜出**。 |
| `domain_patterns` | string[] | 否 | 对 hostname 做 `re.search`（忽略大小写）。 |
| `dom_signatures` | (string\|object)[] | 否 | 字符串查主文档；对象 `{"frame_locator","element_locator"}` 查指定帧。 |
| `module` | string | 否* | 处理器模块路径，如 `handler`、`handlers.ecommerce_handler`。 |
| `function` | string | 否* | 处理器函数名，约定为 `process`（`async def`）。 |
| `requires_sms` | bool | 否 | 是否需要接码流程，默认 `false`。 |
| `metadata` | object | 否 | 自定义元数据；v2 校验会读取 `author/status/allow_*`。 |

> *`module`/`function` 不填时规则仍可命中，但分发阶段会因「未配置处理器」回退 AI。

v1 的 `domain_patterns` 与 `dom_signatures` 在加载时并入 `match`，因此 v1 与 v2
共用同一套匹配与 `is_actionable` 判定。

### 3.2 v2 字段（新增）

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `schema_version` | int | 文件级 | `1` 或 `2`；v2 规则显式写 |
| `match` | object | `{}` | 六维匹配条件，见 §4.1 |
| `actions` | Step[] | `[]` | 声明式动作序列；非空即走引擎 |
| `limits` | object | 见 §5.4 | 步数/时长/点击/导航/循环预算 |
| `on_error` | enum | `fallback` | `fallback` / `abort` |
| `trace` | enum | `summary` | `off` / `summary` / `full` |
| `variables` | object | `{}` | 规则级变量，支持 `${env.KUNKUN_RULE_*}` |

完整字段、动作表、locator 文法与错误码见
[references/rule-schema.md](../.claude/skills/kunkun-action-rules/references/rule-schema.md)。

### 3.3 规则有效性（`is_actionable`）

一条规则要参与匹配，必须同时满足：

1. `enabled` 为 `true`；
2. `name` 非空；
3. **至少有一个匹配条件**：`domain_patterns` / `url_patterns` / `title_patterns` /
   `frame_urls` / `dom_signatures` / `text_any` 任一非空（v1 的域名与 DOM 签名同样计入）。

不满足的规则在加载时记录 warning 并跳过（`跳过不可用自动化规则（无匹配条件）`）。

---

## 四、匹配与分流

页面白屏检测通过后，KunKun 按以下顺序处理：

1. **采集页面签名**：URL、hostname、标题、命中的 DOM 选择器、可见正文摘要（截断）、
   iframe 元信息与子帧 URL。
2. **打分匹配**（见 §4.1）。
3. **选出唯一规则**：只考虑得分 > 0 且达到 `min_score` 的规则，排序键为
   `priority DESC → score DESC → 文件中原始顺序`，取第一条。
4. **分发**：
   - `actions` 非空 → v2 声明式引擎（此时 handler 不执行，避免双重副作用）；
   - 否则 `module`+`function` 非空 → 原 Python handler 链路；
   - 两者都空 → 回退 AI（`no_handler`）。
5. **无规则命中**：直接走原有 AI 视觉处理流程。

### 4.1 计分

| 维度 | v1 | v2 | 说明 |
| --- | --- | --- | --- |
| `domain_patterns` 任一命中 hostname | +60 | +60 | `re.search`，忽略大小写 |
| `url_patterns` 任一命中完整 URL | — | +20 | 同上 |
| `title_patterns` 任一命中标题 | — | +10 | 同上 |
| `frame_urls` 任一命中子帧 URL | — | +15 | 子串匹配，跨域帧也可读 |
| `dom_signatures` 每命中一个 | +10 | +10 | 字符串查主文档；对象查指定帧 |
| `text_any` 每命中一段正文 | — | +5 | 正文截断后匹配 |
| `min_score` 缺省 | `1` | `60` | 可达区间 0–200 |
| `require_all_signatures` | 支持 | 支持 | 为真时任一签名缺失即淘汰，不看总分 |

建议 v2 规则写 `min_score: 70` 以上（域名 + 至少一个 DOM/帧条件），既能命中目标页，
又不会串到同域其他页面。

### 4.2 热加载与 last-good

- 生效时机：下一次 `load_rules()`，即下一次「页面白屏完成 → 规则路由」。
- 不监听文件系统事件、不后台轮询、不需要重启。
- 文件读不动/JSON 坏掉/顶层结构不对：返回**上一次成功快照**，日志记录
  `rules_last_good_used path=... rules=...`。
- 单条规则非法：只跳过该条（日志 `跳过无效自动化规则条目 [index=...]`），其余照常。
- v2 规则在加载时还会过一遍静态校验，有 error 的规则被跳过并记 warning。
- 正在编辑的文件可能被读到半截：CLI 写文件走「临时文件 + 校验 + 原子替换」；
  手工编辑建议先写临时文件再 `mv`。

### 4.3 绝不阻断访问

规则文件损坏、handler 导入失败、handler 抛异常、引擎异常、定位超时——所有异常路径
都会记录日志并转成「回退」，最坏情况等于改造前的 AI 行为，**访问本身照常继续**。

唯一例外是 §5.5 的四类 fatal（预算超限、危险动作、坐标未放行、handler 未放行）：
它们让这条规则直接 `failed`、不再进入 AI 重试，但同样不会中断本次访问流程。

---

## 五、编写 v2 规则

### 5.1 最小示例

```json
{
  "schema_version": 2,
  "rules": [
    {
      "name": "site_intent",
      "enabled": false,
      "schema_version": 2,
      "priority": 60,
      "match": {
        "domain_patterns": ["(^|[.])example[.]com$"],
        "url_patterns": ["/path"],
        "dom_signatures": ["#app"],
        "min_score": 70
      },
      "actions": [
        {"id": "wait", "action": "wait_for",
         "target": {"locator": "role=button[name='提交']", "fallbacks": ["text=提交"], "timeout_ms": 15000}},
        {"id": "click", "action": "click",
         "target": {"locator": "role=button[name='提交']", "fallbacks": ["text=提交"]}},
        {"id": "done", "action": "assert", "text_contains": "成功", "timeout_ms": 8000}
      ],
      "limits": {"max_steps": 20, "max_duration_ms": 60000, "max_clicks": 10},
      "on_error": "fallback",
      "metadata": {
        "author": "ai:<name>",
        "status": "draft",
        "source": "recording:automation_recordings/<host>/<ts>",
        "version": 1
      }
    }
  ]
}
```

现成样例（三个示例均为 `0 error / 0 warning`）：

- [iframe-three-steps.json](../.claude/skills/kunkun-action-rules/examples/iframe-three-steps.json)：
  跨域 iframe 内连点三步问卷。
- [login-sms.json](../.claude/skills/kunkun-action-rules/examples/login-sms.json)：
  填手机号 → 点获取验证码 → `sms` 取码 → 提交 → 断言跳转。
- [conditional-popup.json](../.claude/skills/kunkun-action-rules/examples/conditional-popup.json)：
  有弹窗就关，没有就跳过。

### 5.2 动作与 target

18 个动作：`click`、`hover`、`fill`、`type`、`press`、`select`、`wait_for`、
`wait_ms`、`wait_idle`、`scroll`、`navigate`、`assert`、`screenshot`、`extract`、
`sms`、`handler`、`if`、`repeat`。

target 推荐对象形式（字符串形式等价于只有 `locator`，校验器会给 `W002`）：

```json
{
  "locator": "role=button[name='登录']",
  "fallbacks": ["text=登录", "css=button.login"],
  "frame": {"url_contains": "popis.yvcxee.com"},
  "nth": 0,
  "timeout_ms": 8000,
  "require_visible": true,
  "scroll_into_view": true
}
```

locator 优先级与写法（详见 rule-schema §5）：

1. `role=button[name='登录']`（语义角色 + 可访问名，最稳）
2. `text=登录` / `text*=验证码`（可见文本）
3. `css=[data-testid='submit']`、`css=#login-btn`、`id=login-btn`
4. `css=button.el-button--danger`（业务 class）
5. `xpath=//button[@type='submit']`（仅相对路径）
6. 裸字符串按 CSS 处理，如 `button.submit`

禁止：`:has-text()`、`:visible`、`:contains()`、`>>` 链式、绝对 XPath、
`javascript:` 协议。

### 5.3 变量

- 语法 `${name}`；字面量写 `$${name}`。
- 内置：`url`、`hostname`、`title`、`now`、`run_id`。
- 环境：只允许 `${env.KUNKUN_RULE_*}`（其它前缀报 `E009`）。
- 规则级 `variables` 按声明顺序解析；`extract.save_as`、`sms.save_as` 产出步骤变量。
- 缺失变量 → 步骤失败 `variable_missing`，按错误策略处理。
- trace 对 `phone/mobile/code/token/password/secret/cookie` 类字段脱敏。

### 5.4 预算

| limits 键 | 默认 | 范围 | 语义 |
| --- | --- | --- | --- |
| `max_steps` | 30 | 1–80 | 扁平化后的步骤总数 |
| `max_duration_ms` | 90000 | 1000–300000 | 整条规则墙钟时长 |
| `max_clicks` | 50 | 1–200 | 实际执行的点击次数 |
| `max_navigations` | 3 | 0–5 | `navigate` 次数 |
| `max_repeat_total` | 20 | 1–50 | 所有 `repeat.times` 之和 |

含 `sms` 动作时，`max_duration_ms` 至少设为 `timeout_s × 1000 + 30000`，否则校验报
`E007`。步骤嵌套最多 2 层（顶层 + 1 层），`repeat` 内禁止 `navigate`。

### 5.5 错误策略

| 失败点 | 默认结果 | `optional=true` | `on_error=abort` |
| --- | --- | --- | --- |
| 定位失败 / 超时 / 点击被遮挡 | 回退 AI（`fallback`） | 告警并继续 | 终止（`failed`） |
| 断言失败 | 回退 AI | 告警并继续 | 终止 |
| 变量缺失 / sms 失败 / handler 异常 | 回退 AI | 告警并继续 | 终止 |
| 预算超限 `budget_exceeded` | **终止**，不再走 AI | 不适用 | 终止 |
| 危险动作拦截 `dangerous_action` | **终止** | 不适用 | 终止 |
| 坐标未放行 `coordinate_not_allowed` | **终止** | 不适用 | 终止 |
| `handler` 未放行 `handler_not_allowed` | **终止** | 不适用 | 终止 |
| 取消事件 | 回退（`cancelled`） | 不适用 | 不适用 |

- 规则级 `on_error`：`fallback`（默认）/ `abort`；步骤级 `on_error` 覆盖规则级。
- `retry`（0–3）只对定位/超时/点击被遮挡类失败生效。

### 5.6 trace

每次规则执行落一个 JSONL：

```
{运行目录}/automation_rules/traces/{YYYYMMDD}/{host}-{HHMMSS}-{rule}.jsonl
{运行目录}/automation_rules/traces/{YYYYMMDD}/{host}-{HHMMSS}-{rule}-failure-{step_id}.png
```

| 模式 | 内容 |
| --- | --- |
| `off` | 不写文件、不落截图 |
| `summary`（默认） | `start` + `end` 两行 |
| `full` | `start` + 每步一行 + `end` |

`start` 行含 `rule/host/url/schema_version/steps/last_good/capabilities`（后端与
iframe/影子 DOM 能力矩阵）；`step` 行含 `id/action/locator/frame/matched_by/bbox/
duration_ms/result/untrusted`，帧内 JS 兜底时额外带 `data.degraded`；`end` 行含
`result/duration_ms/clicks/error`。写盘失败只记日志，不影响规则结果。

### 5.7 后端与 iframe

| 场景 | Playwright | nodriver |
| --- | --- | --- |
| 主文档定位/点击/输入 | 可用（真实鼠标 + 键盘） | 可用 |
| 同源 iframe（1 层 / 嵌套 2 层） | 可用（偏移逐层累加，`isTrusted=true`） | 可用（沿用计划书能力矩阵） |
| 跨域 iframe 定位 | 可用（帧内求值） | 不可用：求值抛 `DriverError` → `cross_origin_frame` |
| 跨域 iframe 点击 | 偏移可达走真实鼠标；不可达退回帧内 JS（trace `untrusted=true`） | 不可用，返回 `cross_origin_frame` |
| 跨域 iframe 输入 | 帧内聚焦 + 真实键盘 | 不可用 |

> 本期的 real fixture 实测集中在 Playwright；nodriver 行沿用计划书能力矩阵（未单独实测），
> 实际后端以 `capabilities` 行和 trace 的 `error` 为准。

查看当前后端：

```bash
uv run python -c "from config.configs import resolve_browser_driver; print(resolve_browser_driver())"
```

规则里用了 `frame` 时，跨域场景先确认后端；nodriver 下先用
`SCOPE_BROWSER_DRIVER=playwright` 演练，或改用 `handler`。

---

## 六、校验、演练与发布

### 6.1 静态校验

两条等价入口，任选其一（错误码、级别、消息文本一致）：

```bash
# skill 脚本（引擎/仓库不可用时也能跑；--parity 与运行时实现逐条比对）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json

# 运行时 CLI
uv run python -m libs.action_rule_cli validate automation_rules/rules.json
```

共同参数：

| 参数 | 作用 |
| --- | --- |
| `--json` | 机器可读报告（键：file/rules_total/rules_v1/rules_v2/ok/errors/warnings/issues） |
| `--strict` | warning 也按失败计 |
| `--quiet` | 只输出一行汇总 |

skill 脚本额外支持 `--parity`：把同一份文件交给 `libs/action_rule_validator.py` 再校验
一次，逐条比对 `(code, severity, rule, step, message)`；仓库内应输出 `parity: ok`。

退出码：`0` 通过；`1` 有 error（或 `--strict` 下有 warning / parity 不一致）；
`2` 参数错误。

当前仓库基线：

```text
$ uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json
file: automation_rules/rules.json
rules: 3 (v1=3, v2=0)
  [W001] 通用三步: domain_patterns[0] 使用全匹配 '.*'，会命中所有站点
  [W003] 通用三步: dom_signatures[0].element_locator 含非标准 CSS 片段 ':has-text('...
  [W003] 通用三步: dom_signatures[1].element_locator 含非标准 CSS 片段 ':has-text('...
summary: 0 error(s), 3 warning(s)
```

这 3 条 warning 是既有 v1 规则的历史写法（`通用三步`），不影响运行；新写 v2 规则要求
`0 error / 0 warning`。

### 6.2 列出规则

```bash
uv run python -m libs.action_rule_cli list [--json] [path]
```

表格列：`# NAME VER EN PRI STEPS MIN ERR STATUS AUTHOR`（`VER` 版本、`EN` 是否启用、
`STEPS` 扁平化步数、`MIN` 生效门槛、`ERR` 该条 error 数）。

### 6.3 从录制生成草稿

```bash
uv run python -m libs.action_rule_cli draft \
  --recording automation_recordings/<host>/<ts> \
  --out automation_rules/drafts/<name>.json \
  [--name <rule-name>] [--dry-run] [--json]
```

- 默认输出 `automation_rules/drafts/<name>.json`，同级再写 `<name>.ai_context.json`。
- 草稿固定 `enabled=false`、`actions=[]`、`metadata.status=draft`，并把
  `ai_context` 路径写进 `metadata`。
- `--dry-run` 只打印不写盘。

### 6.4 只解析不点击（dry-run）

```bash
uv run python -m libs.action_rule_cli explain --rule <name>
uv run python -m libs.action_rule_cli explain --rule <name> --url "https://..."
```

- 不带 `--url`：纯静态解析（每个 target 的 locator 展开、frame、超时、match 维度）。
- 带 `--url`：打开页面做只读定位，打印每个 target 命中的元素与 bbox，**不点击**。
- 退出码 `3` 表示运行时不可用（浏览器/驱动打不开页面）。

判读标准：每个 target 命中 1 个可见元素；bbox 在视口内或可滚动到；frame URL 与录制一致。

### 6.5 合并草稿

```bash
uv run python -m libs.action_rule_cli merge \
  --draft automation_rules/drafts/<name>.json \
  [--rules automation_rules/rules.json] [--replace] [--dry-run]
```

流程固定为「查重 → 写临时文件 → 校验通过 → 备份 → 原子替换」：

- 同名规则默认拒绝合并，确认覆盖才加 `--replace`；
- 合并后自动 `validate`，有 error 不落盘；
- 备份 `rules.json.bak.{ts}`，只保留最近 5 份；
- `--dry-run` 只打印计划。

### 6.6 启停

```bash
uv run python -m libs.action_rule_cli enable  --rule <name> [--rules PATH] [--dry-run]
uv run python -m libs.action_rule_cli disable --rule <name> [--rules PATH] [--dry-run]
```

`enable` 置 `enabled=true` + `metadata.status=active`；`disable` 置 `enabled=false` +
`metadata.status=deprecated`；两者都会先校验再原子替换并留备份。

### 6.7 trace 汇总

```bash
uv run python -m libs.action_rule_cli trace [--dir automation_rules/traces] \
  [--date YYYYMMDD] [--rule <name>] [--limit 20] [--json]
```

输出汇总行（总数 / ok / fallback / failed / 平均耗时）与逐条表（`RULE RESULT MS CLICKS
STEPS ERROR SHOTS FILE`），末尾列出失败截图路径。

### 6.8 手工合并（无 CLI 时）

```bash
set -euo pipefail
NAME=<rule-name>
DRAFT=automation_rules/drafts/$NAME.json
RULES=automation_rules/rules.json
cp "$RULES" "$RULES.bak.$(date +%Y%m%d%H%M%S)"
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$DRAFT"
TMP="$RULES.tmp.$$"
trap 'rm -f "$TMP"' EXIT
jq --slurpfile d "$DRAFT" '.rules += $d[0].rules' "$RULES" > "$TMP"
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$TMP"
mv "$TMP" "$RULES"
```

---

## 七、观测与回滚

生效与失败都看日志（关键字可直接 `rg`）：

```bash
rg -n "命中自动化规则|动作规则完成|动作规则失败|rules_last_good_used|跳过无效自动化规则条目" logs/
```

| 日志 | 含义 |
| --- | --- |
| `命中自动化规则 rule=<name> hostname=... matched_selectors=[...]` | 路由命中，附带得分维度 |
| `规则 <name> 已完整处理页面，跳过 AI 流程` | 引擎/handler 返回「已处理」 |
| `动作规则完成 rule=<name> steps=<n> clicks=<n> duration_ms=<n>` | 执行成功 |
| `动作规则失败 rule=<name> code=<code> detail=...` | 执行失败，按错误策略回退或终止 |
| `rules_last_good_used path=... rules=<n>` | 本次用上一份可用规则 |
| `跳过无效自动化规则条目 [index=...]` | 单条坏规则被跳过，其余继续 |

回滚：

1. `uv run python -m libs.action_rule_cli disable --rule <name>`（或手工 `enabled=false`）；
2. 或直接恢复备份 `cp automation_rules/rules.json.bak.<ts> automation_rules/rules.json`；
3. 回滚后下一次访问即恢复 AI 流程，无需重启；
4. 在 `metadata.notes` 记一行回滚原因和日期，避免同一条规则被反复试错。

---

## 八、接码（SMS）

### 8.1 v1 规则

`requires_sms=true` 时处理器走接码流程，坐标回填放在 `metadata.sms_action_points`：

```json
{
  "name": "sms_login_example",
  "enabled": true,
  "priority": 30,
  "domain_patterns": [".*[.]example-login[.]com$"],
  "dom_signatures": ["#phone-input"],
  "module": "handlers.sms_required_handler",
  "function": "process",
  "requires_sms": true,
  "metadata": {
    "sms_action_points": {
      "phone_input_point": [120, 240],
      "send_code_button_point": [320, 240],
      "sms_code_input_point": [120, 300],
      "confirm_button_point": [220, 360]
    }
  }
}
```

### 8.2 v2 规则

用 `sms` 动作替代坐标回填：

```json
{"id": "code", "action": "sms", "purpose": "login", "timeout_s": 120, "save_as": "sms_code"}
```

- 号码从 `variables.phone` 或 `phone_var`（默认 `phone`）读取，取码结果写入
  `save_as`（默认 `sms_code`）。
- 当前接码平台为 **stub（未配置真实平台）**：`sms_not_configured`，按错误策略处理
  （默认回退 AI，不会误点）。
- `timeout_s` 范围 10–300，默认 120；记得同步抬高 `limits.max_duration_ms`。

---

## 九、多点序列验证码

「按题面顺序依次点击」类验证码，识别结果可携带每个点的题面顺序（`order`）：

- **当且仅当所有点都带有效整数 `order`** 时，按 `order` 升序稳定排序后依次点击；
- 只要有任何一个点缺少有效 `order`，**保留识别原始顺序**。

该保守策略由 `libs/captcha_ordering.py` 实现，永不抛异常。

---

## 十、测试访问录制模式

1. 在主界面勾选 **「录制规则」**；
2. 地址栏输入目标链接，点 **「访问」**；
3. 白屏结束后，产物落在 `{运行目录}/automation_recordings/{域名}/{时间戳}/`：

| 文件 | 内容 |
| --- | --- |
| `page_url.txt` / `title.txt` | 页面 URL 与标题 |
| `dom_snapshot.json` | 完整 DOM 快照（html + 至多 50 个可见交互元素） |
| `dom_summary.json` | 精简摘要（不含原始 html） |
| `candidate_rule.json` | **v2 候选规则**：`schema_version=2`、`match`、`actions=[]`、`enabled=false`、`min_score=70` |
| `ai_context.json` | AI 编写上下文：`frames/candidates/suggested_actions/warnings` |
| `all_dom.html` | 主文档 + 各 iframe 拼合，便于 `rg` 检索 |
| `screenshot_before_pause.png` | 页面截图 |
| `notes.md` | 人工待办说明 |

`ai_context.json` 的用法：

```bash
REC=automation_recordings/<host>/<ts>

# 帧清单：层级、URL、是否同源、选择器数量
jq -r '.frames[] | [.index, .url, (.same_origin|tostring)] | @tsv' "$REC/ai_context.json"

# 候选元素按 stable_score 降序：分数、选择器、推荐 locator
jq -r '.candidates[] | [.stable_score, .css_selector, .locator] | @tsv' "$REC/ai_context.json" | sort -rn | head

# 编排建议与录制质量提示
jq -r '.suggested_actions[] | [.action, .target.locator] | @tsv' "$REC/ai_context.json"
jq -r '.warnings[]' "$REC/ai_context.json"
```

`stable_score`：`role+name` 90 / `data-testid` 85 / `id` 80 / 文本 70 / `name` 属性 65 /
class 50 / 结构路径 20。**AI 只把 ≥65 的元素作为首选**，低于 65 必须给 fallback。

### 10.1 从录制到正式规则

```bash
# 1) 生成草稿（enabled=false、actions=[]）
uv run python -m libs.action_rule_cli draft --recording automation_recordings/<host>/<ts>

# 2) 依据 ai_context.suggested_actions 补全 actions；保留 role/text 首选 + CSS fallback

# 3) 校验到 0 error/0 warning
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/drafts/<name>.json

# 4) 只解析不点击
uv run python -m libs.action_rule_cli explain --rule <name>

# 5) 合并 → 演练 → 启用 → 看 trace（连续 3 次 ok 再保留）
uv run python -m libs.action_rule_cli merge --draft automation_rules/drafts/<name>.json
uv run python -m libs.action_rule_cli enable --rule <name>
uv run python -m libs.action_rule_cli trace --rule <name> --limit 5
```

> 录制是**纯旁路逻辑**：仅在「测试访问」路径下、勾选「录制规则」时启用，批量任务
> 不录制；任何采集/写盘失败都只记录日志，不影响访问本身。

---

## 十一、常见问题

**Q：改了 `rules.json` 不生效？**
先 `jq . automation_rules/rules.json` 看 JSON 是否合法；再确认改的是**运行目录**下的
文件（打包后 `RUNNING_PATH` 与仓库不是同一处）；然后看日志有没有
`rules_last_good_used`（说明新文件解析失败，回退到了旧快照）。v2 规则还要确认
`enabled=true`、`actions` 非空、`min_score` 门槛真的够。

**Q：v2 规则命中了但什么都没做？**
看 trace：没有 trace 文件说明没走到引擎（可能是 `actions` 为空，或者命中的是另一条
v1 规则）；有 trace 就看第一个失败步骤的 `error` 与 `*-failure-*.png`。

**Q：为什么 `actions` 写了却被当 v1 处理？**
不会。只要 `actions` 非空就按 v2 解析。反过来，v1 规则不要写空 `actions: []` 以外的
声明式字段（`limits/trace/variables` 在 v1 下不生效）。

**Q：两条规则都可能命中怎么办？**
用 `priority` 区分，高者胜出；priority 相同比 score；再相同按文件顺序。建议每条规则都
配 `domain_patterns` + 至少一个 DOM/帧条件。

**Q：跨域 iframe 点不动？**
看 trace 的 `error`：`cross_origin_frame` 说明当前后端（多为 nodriver）无法在帧内求值
或点不中；换 `SCOPE_BROWSER_DRIVER=playwright` 演练，或把这段交给 `handler`。

**Q：会不会把正常访问搞崩？**
不会。规则系统、录制、接码 stub、引擎的所有异常路径都设计为优雅降级，最坏退回到
改造前的 AI 视觉流程；只有预算超限、危险动作、坐标/未放行的 handler 这四类会直接终止。

---

## 十二、延伸阅读

- 字段字典与错误码：[rule-schema.md](../.claude/skills/kunkun-action-rules/references/rule-schema.md)
- 编写配方与排查清单：[authoring-playbook.md](../.claude/skills/kunkun-action-rules/references/authoring-playbook.md)
- skill 入口：[SKILL.md](../.claude/skills/kunkun-action-rules/SKILL.md)
- 计划书与实现状态：[2026-11-30-kunkun-action-rules-plan.md](plans/2026-11-30-kunkun-action-rules-plan.md)
- 现有规则：[automation_rules/rules.json](../automation_rules/rules.json)
