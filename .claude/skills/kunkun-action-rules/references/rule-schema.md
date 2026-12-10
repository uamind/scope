# Action Rules v2 规则契约

本文件是 `automation_rules/rules.json` 的字段字典，也是
`scripts/validate_rules.py` 的校验依据。写规则时先对照本表，再跑校验。

> 引擎与 CLI 已合入（见 `docs/plans/2026-11-30-kunkun-action-rules-plan.md` 的「实现状态」）。
> 本文件与 `libs/action_rule_models.py`、`libs/action_rule_validator.py` 同步；
> 校验器两份实现（skill 脚本 / libs）错误码与消息一致，`--parity` 可自检。

---

## 1. 文件结构

```json
{
  "schema_version": 2,
  "rules": []
}
```

- 顶层可以是数组，也可以是 `{"rules": [...]}`；推荐后者。
- `schema_version` 是文件级默认值，取值 `1` / `2`。
- 单条规则可用自己的 `schema_version` 覆盖文件级值。
- **合并到既有 v1 文件时，每条 v2 规则必须自带 `"schema_version": 2`**；否则会按 v1 解析，
  `actions` 不会生效。不要为了合并把整个文件改成 2，那会改变既有 v1 规则的
  `min_score` 默认值。

---

## 2. Rule 字段

| 字段 | 类型 | 默认 | 必填 | 说明 |
|---|---|---|---|---|
| `name` | string | — | 是 | 文件内唯一；建议 `{站点}_{意图}` |
| `enabled` | bool | `true` | 否 | 草稿固定 `false` |
| `priority` | int | `0` | 否 | 主排序键，大者优先 |
| `schema_version` | int | 文件级 | 否 | `1` 或 `2`；v2 规则显式写，合并时必需 |
| `match` | object | `{}` | v2 是 | 见 §3 |
| `domain_patterns` | string[] | `[]` | 否 | v1 兼容；与 `match.domain_patterns` 合并 |
| `dom_signatures` | array | `[]` | 否 | v1 兼容；与 `match.dom_signatures` 合并 |
| `actions` | Step[] | `[]` | v2 是 | 非空即进入声明式引擎 |
| `limits` | object | 见 §5 | 否 | 步数/时长/点击/导航/循环预算 |
| `on_error` | enum | `fallback` | 否 | `fallback` / `abort` |
| `trace` | enum | `summary` | 否 | `off` / `summary` / `full` |
| `variables` | object | `{}` | 否 | 规则级变量 |
| `module` | string | `""` | 否 | v1 handler 模块；与 `function` 成对 |
| `function` | string | `""` | 否 | v1 handler 函数；需 async |
| `requires_sms` | bool | `false` | 否 | 兼容字段；新规则用 `sms` 动作 |
| `metadata` | object | `{}` | 否 | 作者、状态、来源、开关 |

`metadata` 推荐键：

| 键 | 类型 | 用途 |
|---|---|---|
| `author` | string | `ai:<name>` 或人名；校验器对 v2 规则告警缺失 |
| `status` | string | `draft` / `validated` / `rehearsed` / `active` / `deprecated` |
| `source` | string | `recording:<path>` / `manual` / `issue:<id>` |
| `version` | int | 规则自身修订号 |
| `allow_dangerous` | bool | 放行危险词点击；需同时写 `reason` |
| `reason` | string | 放行理由 |
| `allow_coordinates` | bool | 放行坐标点击；需同时写 `coordinate_source` |
| `coordinate_source` | string | 坐标来源，建议 `recording:<path>` |
| `allow_handler` | bool | 放行 `handler` 动作 |
| `notes` | string | 回滚/维护备注 |

---

## 3. match 与计分

```json
{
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
```

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `domain_patterns` | string[] | `[]` | 对 hostname 做 `re.search`，忽略大小写 |
| `url_patterns` | string[] | `[]` | 对完整 URL 做 `re.search` |
| `title_patterns` | string[] | `[]` | 对页面标题做 `re.search` |
| `frame_urls` | string[] | `[]` | 子帧 URL 的子串匹配；跨域帧也可读 |
| `dom_signatures` | (string\|object)[] | `[]` | 字符串查主文档；对象查指定帧 |
| `text_any` | string[] | `[]` | 正文（截断 500 字）包含任一即得分 |
| `min_score` | int | v2=60 / v1=1 | 低于门槛淘汰 |
| `require_all_signatures` | bool | `false` | 为真时所有 DOM 签名必须存在 |

计分：域名 +60，URL +20，标题 +10，每个 frame_url +15，每个 DOM 签名 +10，
每段正文 +5。排序：`priority DESC → score DESC → 文件顺序`。

签名对象：

```json
{
  "frame_locator": "iframe",
  "element_locator": "button.el-button--danger"
}
```

- `frame_locator` 与 `element_locator` 都使用标准 CSS。
- 需要跨域帧特征时，优先用 `frame_urls` + 主文档签名，减少帧内求值依赖。
- 不要写 `:has-text()`、`:visible`、`:contains()`；v1 规则出现这些会告警，v2 直接报错。

---

## 4. actions

### 4.1 公共字段

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `action` | enum | — | 必填，见 §4.2 |
| `id` | string | `""` | 规则内唯一，进 trace |
| `label` | string | `""` | 人类可读说明 |
| `optional` | bool | `false` | 失败告警后继续 |
| `retry` | int | `0` | 0–3，仅定位/超时类失败重试 |
| `timeout_ms` | int | `5000` | 100–30000 |
| `on_error` | enum | 继承规则 | `abort` / `skip` / `fallback` |
| `target` | string\|object | — | 见 §5；多数动作必填 |

### 4.2 动作表

| action | 必填 | 可选 | 行为 |
|---|---|---|---|
| `click` | `target` 或 `point` | `button` `click_count` `force` `wait_after_ms` | 滚动到元素，鼠标移中心并点击 |
| `hover` | `target` | `wait_after_ms` | 悬停触发菜单 |
| `fill` | `target` `value` | `clear` `delay_ms` `submit` | 聚焦 → 全选 → 逐字输入 |
| `type` | `value` | `delay_ms` | 向当前焦点输入 |
| `press` | `key` | — | 按键；白名单见下 |
| `select` | `target` + 三选一 | — | 原生 select：`option_value` / `option_label` / `option_index` |
| `wait_for` | `target` | `state` `timeout_ms` | `visible` / `hidden` / `attached` |
| `wait_ms` | `ms` | — | 固定等待 0–10000 |
| `wait_idle` | — | `quiet_ms` `timeout_ms` | DOM 静默 |
| `scroll` | `target` 或 `dy` | `dx` | 滚轮到元素或方向 |
| `navigate` | `url` | `wait_until` | 仅 http/https；repeat 内禁止 |
| `assert` | 四选一 | `timeout_ms` | `target` / `text_contains` / `url_contains` / `title_contains` |
| `screenshot` | — | `name` | 截图进 trace 目录 |
| `extract` | `target` `save_as` | `attr` | `text/value/href/src/html` |
| `sms` | `purpose` | `timeout_s` `save_as` `phone_var` | 取验证码并写变量 |
| `handler` | `module` `function` | `args` | 逃生舱，需 `allow_handler` |
| `if` | `condition` `then` | `else` | 条件分支，深度 ≤2 |
| `repeat` | `times` `steps` | — | 固定次数，深度 ≤2 |

`press.key` 白名单：`Enter`、`Tab`、`Escape`、`Backspace`、`Delete`、
`ArrowUp/Down/Left/Right`、`Home`、`End`、`PageUp`、`PageDown`、`Space`、
`Meta+A`、`Control+A`。

`click` 细节：

- `target` 与 `point` 二选一；坐标默认报 `E009`。
- `force=true` 允许元素被遮挡时改走 JS click；trace 标 `untrusted=true`。
- `click_count` 为 1 或 2。
- `wait_after_ms` 为 0–5000。

`if.condition`：

```json
{"target": {"locator": "text=知道了", "timeout_ms": 800}}
{"text_contains": "活动"}
{"url_contains": "/home"}
{"title_contains": "个人中心"}
```

四选一；可加 `"negate": true`。

### 4.3 默认值与取值范围（与 `libs/action_rule_models.py` 常量一致）

| 字段 | 默认 | 范围 / 取值 | 备注 |
|---|---|---|---|
| `timeout_ms`（步骤） | 5000 | 100–30000 | `target.timeout_ms` 缺省时继承它 |
| `retry` | 0 | 0–3 | 只对定位/超时/点击被遮挡重试 |
| `on_error`（步骤） | 继承规则 | `abort`/`skip`/`fallback` | 覆盖规则级 |
| `state` | `visible` | `visible`/`hidden`/`attached` | `wait_for` |
| `quiet_ms` | 500 | 100–3000 | `wait_idle` |
| `wait_until` | `domcontentloaded` | `domcontentloaded`/`load`/`networkidle` | **`commit` 不被驱动契约支持，校验报 E005** |
| `ms` | — | 0–10000 | `wait_ms` |
| `dx`/`dy` | 0 | 数字 | `scroll` |
| `button` | `left` | `left`/`right`/`middle` | `click` |
| `click_count` | 1 | 1–2 | `click` |
| `wait_after_ms` | 0 | 0–5000 | `click`/`hover` |
| `force` | false | bool | `click`，降级 JS 点击 |
| `clear` | true | bool | `fill` 先全选 |
| `delay_ms` | 30 | 0–200 | `fill`/`type` 逐字间隔 |
| `submit` | false | bool | `fill` 后回车 |
| `attr` | `text` | `text`/`value`/`href`/`src`/`html` | `extract` |
| `timeout_s` | 120 | 10–300 | `sms` |
| `save_as`（sms） | `sms_code` | 合法变量名 | `sms` |
| `phone_var` | `phone` | 合法变量名 | `sms` |
| `times` | 无（必填） | 1–20 | `repeat` 必须显式写 |
| `nth` | 0 | 0–50 | target 内 |
| `min_score` | v2=60 / v1=1 | 0–200 | match 内 |

嵌套：`if`/`repeat` 最多 2 层（顶层算第 1 层），第 3 层报 `E007`，运行时返回
`invalid_step`。`repeat` 内禁止 `navigate`。

---

## 5. target 与 locator

### 5.1 target

字符串形式等价于只有 `locator`，会收到 `W002` 告警。推荐对象形式：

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

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `locator` | string | — | 必填；见 §5.2 |
| `fallbacks` | string[] | `[]` | 首选失败后依次尝试 |
| `frame` | object | 无 | `{"url_contains": "..."}` 或 `{"index": 0}` |
| `nth` | int | `0` | 0–50；多元素取第几个，越界即失败（不静默取首个） |
| `timeout_ms` | int | 步骤级 | 100–30000 |
| `require_visible` | bool | `true` | 过滤不可见元素 |
| `scroll_into_view` | bool | `true` | 点击前滚动 |

`frame.index` 是 0 基，对应 `page.frames()[1:]` 的顺序；跨域帧也能按索引选中，
但能否求值取决于后端（见 §8）。

### 5.2 locator 文法

| 写法 | 匹配 | 示例 |
|---|---|---|
| `css=<sel>` | 标准 CSS；支持 open shadow root | `css=#login .submit` |
| `text=<s>` | 文本完全匹配，空白归一化 | `text=满` |
| `text*=<s>` | 文本包含 | `text*=验证码` |
| `role=<r>[name='<s>']` | 角色 + 可访问名完全匹配 | `role=button[name='是']` |
| `role=<r>[name*='<s>']` | 角色 + 名称包含 | `role=button[name*='登录']` |
| `xpath=<expr>` | 相对 XPath | `xpath=//button[@type='submit']` |
| `id=<id>` | 元素 id | `id=login-btn` |
| 裸字符串 | 按 CSS | `button.submit` |

支持角色：`button`、`link`、`textbox`、`checkbox`、`radio`、`combobox`、
`option`、`tab`、`menuitem`、`heading`、`img`。

禁止：

- `:has-text()`、`:visible`、`:contains()`；
- `>>` 链式语法（用 `target.frame`）；
- 绝对 XPath（`/html/...`）；
- `javascript:` 协议。

---

## 6. 变量

- 语法 `${name}`；字面量写 `$${name}`。
- 内置：`url`、`hostname`、`title`、`now`、`run_id`。
- 环境：只允许 `${env.KUNKUN_RULE_*}`；其它前缀报 `E009`。
- 规则级 `variables` 按声明顺序解析，可引用内置、环境与更早变量。
- `extract.save_as` 与 `sms.save_as` 写入步骤变量；`sms` 默认 `sms_code`。
- 缺失变量导致步骤失败 `variable_missing`。
- trace 对 `phone/mobile/code/token/password/secret/cookie` 脱敏。

---

## 7. limits 与错误策略

| limits 键 | 默认 | 范围 |
|---|---|---|
| `max_steps` | 30 | 1–80 |
| `max_duration_ms` | 90000 | 1000–300000 |
| `max_clicks` | 50 | 1–200 |
| `max_navigations` | 3 | 0–5 |
| `max_repeat_total` | 20 | 1–50 |

含 sms 动作时，max_duration_ms 至少设为 timeout_s × 1000 + 30000 毫秒。

嵌套：`if`/`repeat` 最多 2 层（顶层算第 1 层），第 3 层报 `E007`，运行时返回
`invalid_step`。`repeat.times` 必须显式写（1–20），`repeat` 内禁止 `navigate`。

错误策略：

- 规则级 `on_error`：`fallback`（默认，回到 AI 视觉流程）/ `abort`（终止，不再 AI 重试）。
- 步骤级 `on_error` 覆盖规则级：`abort` / `skip` / `fallback`。
- `optional=true`：失败只告警，继续下一步。
- 预算超限、危险动作拦截：直接 `failed`，不进入 AI。

---

## 8. 运行时能力与后端

| 场景 | Playwright | nodriver |
|---|---|---|
| 主文档定位/点击/输入 | 可用（真实鼠标 + 键盘） | 可用 |
| 同源 iframe（1 层） | 可用：`contentDocument` 下钻 + iframe 偏移，`isTrusted=true` | 可用 |
| 同源 iframe（嵌套 2 层） | 可用：偏移逐层累加 | 可用 |
| 跨域 iframe 定位 | 可用（帧内求值） | 受限；求值抛 `DriverError` → `cross_origin_frame` |
| 跨域 iframe 点击（偏移可用） | 真实鼠标（`isTrusted=true`） | 不可用 |
| 跨域 iframe 点击（偏移不可用） | 帧内 JS click，trace `untrusted=true` + `data.degraded=in_frame_js_click` | 返回 `cross_origin_frame` |
| 跨域 iframe 输入 | 帧内聚焦 + 真实键盘 | 不可用 |
| 嵌套跨域 iframe | 尽力而为 | 未覆盖 |

`start` 行的 `capabilities` 会把当时的后端与能力写进 trace（`backend`、
`same_origin_frame`、`cross_origin_frame`、`in_frame_js_click`、`shadow_dom`、
`coordinates`、`handler`），排查时先看这一行。

规则里用了 `frame` 时，先确认当前后端：

```bash
uv run python -c "from config.configs import resolve_browser_driver; print(resolve_browser_driver())"
```

结果是 `nodriver` 且目标是跨域 iframe：先用
`SCOPE_BROWSER_DRIVER=playwright` 演练，或改用 `handler`。

---

## 9. 校验错误码

| 码 | 级别 | 含义 | 修复 |
|---|---|---|---|
| `E001` | error | 读取/JSON 解析失败 / 顶层结构错误 | `jq . rules.json` |
| `E002` | error | 规则非对象 / name 缺失 / 重名 | 补唯一 `name` |
| `E003` | error | 正则编译失败 | 用 `[.]` 替代 `\.` |
| `E004` | error | 未知 action | 查 §4.2 |
| `E005` | error | 必填/类型/范围错误 | 按消息补字段 |
| `E006` | error | locator 文法错误 | 去 `:has-text`，改 `text=` / `role=` |
| `E007` | error | 预算/嵌套/重复内 navigate 超限 | 拆分规则 |
| `E008` | error | 危险词点击未声明 | 补 `allow_dangerous` + `reason` |
| `E009` | error | 坐标/handler/环境变量未放行 | 改用 locator，或补对应 `allow_*` |
| `E010` | error | 启用但无 actions 且无 handler | 补动作或设 `enabled=false` |
| `W001` | warning | 域名 `.*` 过宽 | 收窄 |
| `W002` | warning | target 无 fallback | 至少补 1 条 |
| `W003` | warning | v1 签名含非标准 CSS | 新规则改 `role=`/`text=` |
| `W004` | warning | 有 click 但无等待/断言 | 补 `wait_for`/`assert` |
| `W005` | warning | v2 规则缺 `metadata.author` | 补作者 |
| `W006` | warning | 签名或 step.id 重复 | 去重 |
| `W007` | warning | 启用但状态仍 draft | 演练后改 `active` |
| `W009` | warning | 规则无任何匹配条件 | 补域名/URL/DOM/帧/正文条件 |
| `W010` | warning | 未知字段 | 检查拼写 |
| `W011` | warning | role 未限定 name | 补 `[name='...']` |

退出码：`0` 通过；`1` 有 error（`--strict` 时 warning 也算）；`2` 参数错误。

---

## 10. 运行时错误码

静态校验通过不等于运行时一定成功。步骤失败写进 trace 的 `error` / `end` 行，并按
`optional` / `on_error` 决定回退还是终止：

| 码 | 触发 | 默认结果 |
|---|---|---|
| `locator_invalid` | locator 文法无法解析 | fallback |
| `locator_not_found` | 超时仍没找到可见元素 | fallback |
| `locate_error` | 定位过程中驱动报错 | fallback |
| `frame_not_found` | `frame.url_contains` / `frame.index` 没命中 | fallback |
| `cross_origin_frame` | 偏移不可达且帧内兜底失败；nodriver 跨域求值失败 | fallback |
| `timeout` | 等待/轮询超时 | fallback |
| `click_blocked` | 命中测试发现元素被遮挡 | fallback |
| `assert_failed` | 断言条件不满足 | fallback |
| `variable_missing` | `${name}` 未定义 | fallback |
| `select_failed` | 原生 select 设值失败 | fallback |
| `sms_not_configured` | 接码平台未配置 | fallback |
| `sms_provider_error` | 接码平台报错 | fallback |
| `sms_timeout` | 等码超时 | fallback |
| `invalid_step` | 嵌套超 2 层、repeat 内 navigate、缺 condition/save_as 等 | fallback |
| `unsupported_action` | 动作未实现（正常不应出现） | fallback |
| `driver_error` | 驱动层异常 | fallback |
| `budget_exceeded` | 步数/时长/点击/导航/循环超预算 | **failed** |
| `dangerous_action` | 点击目标命中危险词且未放行 | **failed** |
| `coordinate_not_allowed` | 用坐标但未放行 | **failed** |
| `handler_not_allowed` | `handler` 未放行 | **failed** |
| `cancelled` | 取消事件置位 | fallback |

`optional=true` 时，除 `failed` 类以外都记为 skipped 并继续；`on_error=abort` 一律终止。
`handler` 动作的返回结果原样透传给上层（不再包一层 failed）。

---

## 11. 校验命令

```bash
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/rules.json

# 只看汇总
... --quiet

# 机器可读
... --json

# warning 也当失败
... --strict

# 与运行时实现逐条比对（仓库内应输出 parity: ok）
... --parity
```

同一契约由 CLI 提供（两份实现错误码/级别/消息文本一致，可互换）：

```bash
uv run python -m libs.action_rule_cli validate automation_rules/rules.json
uv run python -m libs.action_rule_cli list
uv run python -m libs.action_rule_cli explain --rule <name> [--url "https://..."]
uv run python -m libs.action_rule_cli draft --recording <recording-dir>
uv run python -m libs.action_rule_cli merge --draft automation_rules/drafts/<name>.json
uv run python -m libs.action_rule_cli enable|disable --rule <name>
uv run python -m libs.action_rule_cli trace --rule <name> --limit 5
```

CLI 退出码：`0` 通过；`1` 有 error（`--strict` 时 warning 也算）；`2` 参数错误；
`3` 运行时不可用（`explain --url` 打不开浏览器）。
