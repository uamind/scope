# 规则编写实战手册

本手册把「看到一个页面 → 写出一条能跑、能回滚的规则」拆成可执行步骤。
字段定义见 [rule-schema.md](rule-schema.md)，引擎设计见
`docs/plans/2026-11-30-kunkun-action-rules-plan.md`。

---

## 1. 先判断：写规则还是写 handler

| 条件 | 选择 |
|---|---|
| 页面重复访问 ≥3 次，步骤固定 | 写规则 |
| 主文档或同源 iframe 内的点击/输入/等待 | 写规则 |
| 跨域 iframe，且当前后端是 Playwright | 写规则；演练时显式选 Playwright |
| 跨域 iframe，且当前后端是 nodriver | 先切 Playwright 演练；否则走 handler |
| 需要读接口、算签名、处理 canvas/滑块 | 走 handler |
| 需要跨页面会话、循环直到条件成立 | 走 handler 或拆成多条规则 |
| 一次性页面、步骤每次都不同 | 跳过规则 |

规则的目标是「把确定性步骤从视觉识别里拿掉」，不是替代所有自动化。

---

## 2. 探测：先拿事实，不猜选择器

### 2.1 录制

1. 主界面勾选「录制规则」。
2. 地址栏输入目标链接，点「访问」。
3. 白屏结束后，产物落在：

```text
automation_recordings/{hostname}/{YYYYMMDD_HHMMSS_micro}/
├── page_url.txt
├── title.txt
├── dom_snapshot.json
├── dom_summary.json
├── candidate_rule.json        # v2 候选规则：schema_version=2 / match / actions=[]
├── ai_context.json            # AI 上下文：frames / candidates / suggested_actions / warnings
├── all_dom.html               # 主文档 + 各 iframe 拼合，供 rg 检索
├── screenshot_before_pause.png  # 或 screenshot_after_resume.png（取决于是否 pause）
└── notes.md
```

### 2.2 读产物

```bash
REC=automation_recordings/<host>/<ts>

# 页面基础信息
jq -r '[.hostname, .title, .url] | @tsv' "$REC/dom_summary.json"

# 帧清单：URL + 可见元素数量
jq -r '.iframes[] | [.url, (.visible_selectors|length)] | @tsv' "$REC/dom_summary.json"

# 主文档可见元素：标签、文本、选择器
jq -r '.visible_selectors[] | [.tag, .text, .css_selector] | @tsv' "$REC/dom_summary.json"

# 在完整 DOM 里搜关键词，确认按钮归属
rg -n '满|是|能|登录|验证码' "$REC/all_dom.html" | head -30

# 候选元素按 stable_score 降序：分数、CSS、推荐 locator、fallback
jq -r '.candidates[] | [.stable_score, .css_selector, .locator, (.fallbacks|join(" | "))] | @tsv' \
  "$REC/ai_context.json" | sort -rn | head -20

# 帧清单：层级、URL、是否同源
jq -r '.frames[] | [.index, .url, (.same_origin|tostring)] | @tsv' "$REC/ai_context.json"

# 录制给出的动作草稿与质量提示
jq -r '.suggested_actions[]' "$REC/ai_context.json"
jq -r '.warnings[]' "$REC/ai_context.json"
```

`stable_score`：`role+name` 90 / `data-testid` 85 / `id` 80 / 文本 70 / `name` 属性 65 /
class 50 / 结构路径 20。**只把 ≥65 的元素当首选**；低于 65 必须配 fallback。

### 2.3 定帧

- 主文档元素：target 省略 `frame`。
- iframe 元素：写 `frame.url_contains`，值取 `dom_summary.json` 里的 iframe URL 片段。
- 同一页多个 iframe：优先用 URL 片段，其次用 `frame.index`（0 基，对应 `page.frames()[1:]`）。
- 跨域 iframe：先确认后端，见 §6。

---

## 3. 选择器决策树

按顺序选，命中即停：

1. 元素有 `role` + 可访问名称 → `role=button[name='登录']`。
2. 元素有稳定可见文本 → `text=登录`；文本会变时用 `text*=登录`。
3. 元素有 `data-testid` / `data-*` 专用属性 → `css=[data-testid='submit']`。
4. 元素有稳定 `id` → `css=#login-btn` 或 `id=login-btn`。
5. 元素有稳定 `name` 属性 → `css=input[name='phone']`。
6. 业务 class 稳定 → `css=button.el-button--danger`。
7. 结构路径 → 最后手段；避免 `nth-child` 长链。

每个 target 至少写 1 条 fallback；首选与 fallback 尽量走不同维度
（例如 `role+name` 配 `text`，再配 `css`）。

不要使用：

- 框架生成的哈希 class（`css-1x2y3z`、`el-tooltip__popper--hidden` 这类随构建变化的值）；
- 绝对 XPath；
- `:has-text()`、`:visible`；
- 纯坐标。

---

## 4. 起草模板

先让 CLI 生成骨架（`enabled=false`、`actions=[]`，并把 `ai_context` 路径写进 metadata）：

```bash
uv run python -m libs.action_rule_cli draft \
  --recording automation_recordings/<host>/<ts>
# 默认输出 automation_rules/drafts/<name>.json；--out / --name / --dry-run 可覆盖
```

再按 `ai_context.suggested_actions` 补 `actions`，保存到
`automation_rules/drafts/{name}.json`：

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
        "frame_urls": ["frame.example.com"],
        "dom_signatures": ["#app"],
        "min_score": 70
      },
      "actions": [
        {"id": "wait", "action": "wait_for",
         "target": {"locator": "role=button[name='提交']",
                    "fallbacks": ["text=提交"],
                    "timeout_ms": 15000}},
        {"id": "click", "action": "click",
         "target": {"locator": "role=button[name='提交']",
                    "fallbacks": ["text=提交"]}},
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

要点：

- `enabled=false`，`metadata.status=draft`。
- 每条 v2 规则写 `"schema_version": 2`，合并进 v1 文件时才不会退化。
- `match` 至少 1 个域名/URL + 1 个 DOM/帧/正文条件；`min_score` ≥70。
- `actions` 以 `wait_for` 开头，以 `assert` 结尾。
- 每个 target 都有 `fallbacks`。

---

## 5. 六个配方

### 5.1 iframe 内点按钮

```json
{"id": "wait", "action": "wait_for",
 "target": {"locator": "role=button[name='满']",
            "fallbacks": ["text=满", "css=button.el-button--danger"],
            "frame": {"url_contains": "popis.yvcxee.com"},
            "timeout_ms": 15000}},
{"id": "click", "action": "click",
 "target": {"locator": "role=button[name='满']",
            "fallbacks": ["text=满"],
            "frame": {"url_contains": "popis.yvcxee.com"}}},
{"id": "done", "action": "assert", "text_contains": "成功", "timeout_ms": 8000, "optional": true}
```

跨域帧 + nodriver 会在定位阶段回退；用
`SCOPE_BROWSER_DRIVER=playwright` 演练，或改用 handler。

### 5.2 登录：手机号 + 验证码

```json
"variables": {"phone": "${env.KUNKUN_RULE_PHONE}"},
"actions": [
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
]
```

手机号放环境变量，规则文件里不落明文。

- `sms` 未配置时返回 `sms_not_configured`，**按错误策略处理（默认回退 AI，不终止）**；
  平台报错是 `sms_provider_error`，等码超时是 `sms_timeout`。
- 含 sms 动作时，`max_duration_ms` 至少设为 `timeout_s × 1000 + 30000` 毫秒，
  否则校验报 `E007`。

### 5.3 条件弹窗：有则关，无则跳过

```json
{"id": "popup", "action": "if",
 "condition": {"target": {"locator": "text=知道了", "fallbacks": ["text=关闭"], "timeout_ms": 1000}},
 "then": [
   {"action": "click", "target": {"locator": "text=知道了", "fallbacks": ["text=关闭"]}},
   {"action": "wait_idle", "quiet_ms": 500}
 ],
 "else": [{"action": "wait_ms", "ms": 200}]}
```

条件里的 `timeout_ms` 要短（500–1500），否则每次都要等满。

### 5.4 列表滚动 + 点击目标

```json
{"id": "scan", "action": "repeat", "times": 5,
 "steps": [
   {"action": "scroll", "dy": 600},
   {"action": "wait_idle", "quiet_ms": 400},
   {"action": "if",
    "condition": {"target": {"locator": "text=目标商品", "timeout_ms": 800}},
    "then": [{"action": "click", "target": {"locator": "text=目标商品", "fallbacks": ["css=.item"]}}]}
 ]},
{"id": "done", "action": "assert", "text_contains": "详情", "timeout_ms": 8000}
```

`repeat` 内禁止 `navigate`；命中后仍会继续循环，必要时用 `assert` 或拆成两条规则。

### 5.5 提取 + 断言

```json
{"id": "price", "action": "extract",
 "target": {"locator": "css=.price", "fallbacks": ["css=[data-price]"]},
 "attr": "text", "save_as": "price"},
{"id": "check", "action": "assert", "text_contains": "¥", "timeout_ms": 3000}
```

`extract` 只读；变量可在后续 `fill`、`navigate`、`assert.text_contains` 中使用。

### 5.6 handler 逃生舱

```json
{"id": "complex", "action": "handler",
 "module": "handler", "function": "site_process",
 "args": {"scene": "login"}}
```

需要 `metadata.allow_handler=true`；`handlers/<module>.py` 内的函数必须是
`async def`，返回 `AutomationHandlerResult`。按代码变更评审，不当作普通 JSON 修改。

---

## 6. 后端与 iframe 检查

```bash
uv run python -c "from config.configs import resolve_browser_driver; print(resolve_browser_driver())"
```

| 结果 | 主文档 | 同源 iframe | 跨域 iframe |
|---|---|---|---|
| `playwright` | 可用（真实鼠标 + 键盘） | 可用（偏移逐层累加） | 可用：偏移可达走真实鼠标，不可达退回帧内 JS（trace `untrusted=true`）；输入走帧内聚焦 + 真实键盘 |
| `nodriver` | 可用 | 可用 | 定位受限；求值/点击返回 `cross_origin_frame` |

演练跨域帧：

```bash
SCOPE_BROWSER_DRIVER=playwright uv run python main.py
```

生产运行是否切 Playwright，由运行参数决定；规则文件只描述动作，不绑定后端。

---

## 7. 校验与解读

```bash
# skill 脚本（仓库外也能跑）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/drafts/<name>.json

# 运行时 CLI（同一套错误码与消息文本）
uv run python -m libs.action_rule_cli validate automation_rules/drafts/<name>.json

# 与运行时实现逐条比对（仓库内应输出 parity: ok）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/drafts/<name>.json --parity
```

目标：`0 error(s)`；新写的 v2 规则还要求 `0 warning`。warning 逐条判断：

| 告警 | 处理 |
|---|---|
| `W001` 域名过宽 | 改成具体 hostname，保留子域用 `(^|[.])example[.]com$` |
| `W002` 无 fallback | 至少补 1 条不同维度的定位 |
| `W004` 无等待/断言 | 末尾补 `assert`，点击前补 `wait_for` |
| `W005` 缺 author | 补 `metadata.author` |
| `W007` 状态 draft | 演练通过后再改 `active` |
| `W011` role 缺 name | 补 `[name='...']`，避免命中多个 |

常见 error：

| 码 | 处理 |
|---|---|
| `E003` | 正则里的点用 `[.]`，不要裸写 `\.` 导致转义层级混乱 |
| `E006` | 去掉 `:has-text`，改 `text=` / `role=`；XPath 只写相对路径 |
| `E008` | 确认危险动作意图；确需执行时补 `allow_dangerous` + `reason` |
| `E009` | 坐标改 locator；环境变量改 `KUNKUN_RULE_` 前缀 |
| `E010` | 补 `actions`，或先把 `enabled` 设为 false |

---

## 8. 演练

### 8.1 静态解析（不点击）

```bash
# 纯静态：不开浏览器，只解析 locator/frame/超时
uv run python -m libs.action_rule_cli explain --rule <name>

# 只读定位：打开页面打印命中元素与 bbox，不点击（打不开浏览器退出码 3）
uv run python -m libs.action_rule_cli explain \
  --rule <name> --url "<目标 URL>"
```

检查每个 target：

- 命中 1 个元素（不是 0，也不是多个）；
- bbox 在视口内或可滚动到；
- frame URL 与录制一致；
- 文本/角色与预期一致。

引擎缺失（旧运行目录）时跳过这步，规则保持 `enabled=false`，并告知用户当前只会回退 AI。

### 8.2 真实演练

1. 勾选「录制规则」。
2. 用目标链接访问一次。
3. 看 trace：

```bash
uv run python -m libs.action_rule_cli trace --rule <name> --limit 5
# 或直接看文件
ls -lt automation_rules/traces/$(date +%Y%m%d)/ | head
```

4. 期望 `end` 行 `result=ok`；失败看 `error` 与 `*-failure-<step_id>.png`。
5. 连续 3 次成功后，才把 `metadata.status` 改为 `active`。

---

## 9. 加载：合并、启用、回滚

### 9.1 合并草稿

首选 CLI（查重 → 校验 → 备份 → 原子替换，备份保留最近 5 份）：

```bash
uv run python -m libs.action_rule_cli merge \
  --draft automation_rules/drafts/<name>.json
# 同名默认拒绝；确认覆盖加 --replace；只看计划加 --dry-run
```

没有 CLI 时用下面的 jq 流程：

```bash
set -euo pipefail
NAME=<rule-name>
DRAFT=automation_rules/drafts/$NAME.json
RULES=automation_rules/rules.json

# 0) 备份
cp "$RULES" "$RULES.bak.$(date +%Y%m%d%H%M%S)"

# 1) 草稿自检
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$DRAFT"

# 2) 查重
if jq -e --arg n "$NAME" 'any(.rules[]?; .name == $n)' "$RULES" >/dev/null; then
  echo "规则名已存在，先改名或删除旧规则"
  exit 1
fi

# 3) 合并到同目录临时文件
TMP="$RULES.tmp.$$"
trap 'rm -f "$TMP"' EXIT
jq --slurpfile d "$DRAFT" '.rules += $d[0].rules' "$RULES" > "$TMP"

# 4) 合并后自检，通过才替换
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$TMP"
mv "$TMP" "$RULES"
```

注意：`jq` 重写后格式会变化，但语义保持。`schema_version` 保留在每条规则上。

### 9.2 启用

```bash
uv run python -m libs.action_rule_cli enable --rule <name>
# 停用：disable --rule <name>；两者都支持 --rules <path> 与 --dry-run
```

等价的 jq 写法：

```bash
set -euo pipefail
NAME=<rule-name>
RULES=automation_rules/rules.json
TMP="$RULES.tmp.$$"
trap 'rm -f "$TMP"' EXIT

jq --arg n "$NAME" \
  '(.rules) |= map(if .name == $n then (.enabled = true | .metadata = ((.metadata // {}) + {"status": "active"})) else . end)' \
  "$RULES" > "$TMP"

uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$TMP"
mv "$TMP" "$RULES"
```

生效时机：下一次页面白屏完成后的规则路由；不需要重启。

### 9.3 验证生效

```bash
rg -n "命中自动化规则|动作规则完成|动作规则失败|rules_last_good_used|跳过无效自动化规则条目" logs/ | tail -20
```

期望看到：

- `命中自动化规则 rule=<name> hostname=... matched_selectors=[...]`；
- `动作规则完成 rule=<name> steps=<n> clicks=<n> duration_ms=<n>`；
- 没有 `动作规则失败`；没有 `rules_last_good_used`（有就说明新文件没读进来）。

### 9.4 回滚

```bash
uv run python -m libs.action_rule_cli disable --rule <name>
# 或直接恢复备份
cp automation_rules/rules.json.bak.<ts> automation_rules/rules.json
```

手工改的等价写法：

```bash
set -euo pipefail
NAME=<rule-name>
TMP="automation_rules/rules.json.tmp.$$"
trap 'rm -f "$TMP"' EXIT
jq --arg n "$NAME" \
  '(.rules) |= map(if .name == $n then (.enabled = false | .metadata = ((.metadata // {}) + {"status": "deprecated"})) else . end)' \
  automation_rules/rules.json > "$TMP"
mv "$TMP" automation_rules/rules.json
```

或直接用备份：

```bash
cp automation_rules/rules.json.bak.<ts> automation_rules/rules.json
```

回滚后下一次访问恢复 AI 流程。

---

## 10. 故障排查

| 现象 | 先查 | 处理 |
|---|---|---|
| 规则不命中 | 日志 `未命中自动化规则，回退 AI 流程 hostname=...`；`min_score` | 用 `explain` 看分值；补签名或降低门槛（不低于 60） |
| 命中后立即回退 | trace 第一条失败 | 看 `error`：`locator_not_found` / `frame_not_found` / `cross_origin_frame` / `timeout` |
| 点击被遮挡 | failure 截图 + `error=click_blocked` | 先加 `if` 关弹窗；仍失败才评估 `force=true`（trace `untrusted=true`） |
| 输入为空 | trace `variable_missing` | 检查 `variables` / `sms.save_as` 名称 / `env.KUNKUN_RULE_*` 是否设置 |
| 填错字段 | bbox 与 `matched_by` | 用 `role+name` 收窄，或加 `nth` |
| 规则重复执行 | trace 多个 `start` | 检查访问流程是否重复触发；同一页面只应命中一次 |
| 改了不生效 | 文件 mtime / 运行目录 | `jq .` 校验；确认编辑的是 `RUNNING_PATH` 下的文件；注意 `rules_last_good_used` |
| 合并后整份失效 | 日志 `读取/解析自动化规则文件失败` | 用备份恢复；下次先 `validate` 临时文件再 `mv`，或直接用 `merge` |

---

## 11. 提交前检查清单

- [ ] 规则名唯一，格式 `{站点}_{意图}`。
- [ ] `enabled=false`，`metadata.status=draft`。
- [ ] 每条 v2 规则带 `"schema_version": 2`。
- [ ] `match` 有域名/URL 条件 + 至少 1 个 DOM/帧/正文条件，`min_score` ≥70。
- [ ] 每个 target 有 `fallbacks`，首选是 `role` 或 `text`。
- [ ] 每个 `click` 前有 `wait_for`，规则末尾有 `assert`。
- [ ] 没有坐标、没有 `eval`、没有 `:has-text`。
- [ ] 危险动作有 `allow_dangerous` + `reason`（或已改掉）。
- [ ] 变量不落明文；环境变量只用 `KUNKUN_RULE_*`。
- [ ] `limits` 在默认范围内；步骤数 ≤30；嵌套 ≤2 层。
- [ ] 校验 0 error（新 v2 规则还要求 0 warning）；`--parity` 通过。
- [ ] dry-run 每个 target 唯一可见；真实演练连续 3 次 `ok`。
- [ ] 用 `merge`/`enable` 写入（自动备份 + 校验 + 原子替换）；启用后看日志与 `trace`。
