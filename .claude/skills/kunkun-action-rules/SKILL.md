---
name: kunkun-action-rules
description: KunKun 自动化点击与操作规则的编写、校验与热加载规范。当用户要求「给某站点写自动化规则 / 把录制结果变成规则 / 自动点击、填表、等验证码 / 修改 automation_rules/rules.json / 规则不生效排查」时使用。核心口径：声明式 actions，无需 Python；先录制拿选择器，再校验、dry-run、热加载；不确定就回退 AI 视觉流程。
whenToUse: 需要为重复访问的站点编写或修改自动化点击/输入/等待/断言规则、从 automation_recordings 生成规则草稿、校验或合并 rules.json、排查规则不命中/点击失败/热加载不生效时。
metadata:
  repo: ~/Works/KunKun
  rules_file: automation_rules/rules.json
  recordings: automation_recordings/
  schema: references/rule-schema.md
  playbook: references/authoring-playbook.md
  validator: scripts/validate_rules.py
  plan: docs/plans/2026-11-30-kunkun-action-rules-plan.md
  examples: examples/
---

# KunKun 自动化点击与操作规则

本 skill 只讲**怎么写、怎么校验、怎么加载**。引擎实现与任务拆解见
`docs/plans/2026-11-30-kunkun-action-rules-plan.md`；字段字典见
`references/rule-schema.md`；实战配方见 `references/authoring-playbook.md`。

> **状态（2026-12-01）**：v2 模型、校验器、CLI、locator、引擎、加载/匹配/分发、
> 录制 v2 已全部合入；仓库内 `engine=ready`、`cli=ready`。本 skill 的命令、示例、
> 校验器与 `libs/` 实现同源（三个示例 0 error / 0 warning，校验器 `--parity` 通过）。

**一句话**：从录制产物拿选择器 → 写 `match + actions` 草稿 →
`validate` 0 error → dry-run 全部可定位 → 合并并 `enabled=true` →
看 trace；失败就 `enabled=false` 回滚。

---

## 0. 能力闸门（每次开工先跑）

```bash
cd ~/Works/KunKun

# 引擎与 CLI 是否已上线
test -f libs/action_rule_engine.py && echo "engine=ready" || echo "engine=missing"
uv run python -m libs.action_rule_cli --help >/dev/null 2>&1 \
  && echo "cli=ready" || echo "cli=missing"

# 当前浏览器后端
uv run python -c "from config.configs import resolve_browser_driver; print('driver=' + resolve_browser_driver())"

# 规则文件、校验器与现有规则
ls -l automation_rules/rules.json
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py automation_rules/rules.json
uv run python -m libs.action_rule_cli list

# 校验器是否与运行时实现同源（仓库内应输出 parity: ok）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/rules.json --parity
```

判定：

| 状态 | 能做什么 |
|---|---|
| `engine=ready` + `cli=ready`（当前仓库） | 全流程：起草、校验、dry-run、启用、观测 |
| `engine=missing`（旧运行目录/瘦客户端） | 只产出 `enabled=false` 草稿 + 静态校验；**明确告知用户：v2 规则当前只会回退 AI 流程** |
| `cli=missing` | 跳过 dry-run；只做静态校验，草稿保持禁用 |
| `driver=nodriver` + 跨域 iframe | 先用 `SCOPE_BROWSER_DRIVER=playwright` 演练，或改用 `handler` |

---

## 1. 什么时候写规则

写：

- 同一站点重复访问 ≥3 次，步骤固定；
- 主文档或同源 iframe 内的点击、输入、等待、断言；
- 需要把「每轮视觉识别」降成「命中特征后直接执行」。

跳过：

- 一次性页面、步骤每次不同；
- 需要读接口、算签名、处理 canvas/滑块；
- 需要跨页面会话或「循环到条件成立」；
- 规则只能靠坐标硬点。

这些场景走 `handler` 逃生舱，按代码变更评审。

---

## 2. 六步闭环

| 步骤 | 动作 | 产物 |
|---|---|---|
| 1 探测 | 勾选「录制规则」→ 测试访问 | `automation_recordings/{host}/{ts}/`（含 `ai_context.json`） |
| 2 起草 | `action_rule_cli draft --recording <dir>`，再按 `ai_context.suggested_actions` 补 `actions` | `automation_rules/drafts/{name}.json`，`enabled=false` |
| 3 校验 | `validate_rules.py <draft>`（或 `action_rule_cli validate`） | 0 error；warning 逐条解释 |
| 4 演练 | `action_rule_cli explain --rule <name>`（不点击）+ 真实访问一次 | 每个 target 唯一可见；trace `result=ok` |
| 5 启用 | `action_rule_cli merge --draft ...` → `enable --rule ...` | 下一次访问生效 |
| 6 观测 | `action_rule_cli trace --rule <name>`；失败 `disable` 回滚 | 连续 3 次成功，或 `enabled=false` |

---

## 3. 十条硬规则

1. **先录制，不猜选择器**。选择器来自 `dom_summary.json` / `all_dom.html`，不从记忆里编。
2. **match 要窄**：至少 1 个域名/URL 条件 + 1 个 DOM/帧/正文条件；`min_score` ≥70；禁止只写 `".*"`。
3. **每个 target 至少 1 条 fallback**；首选 `role+name` 或 `text`，CSS 兜底。
4. **每个 click 前有 `wait_for`，每条规则末尾有 `assert`**；避免「点完就算成功」。
5. **草稿必须 `enabled=false` + `metadata.status=draft`**；校验、演练通过后才启用。
6. **禁止坐标、`eval`、`:has-text()`、`javascript:`**；坐标只在 `allow_coordinates` + 录制来源下作为逃生舱。
7. **危险词默认拦截**：删除/注销/退出登录/解绑/提现/转账/清空/重置密码/移除/退款；确需执行时补 `allow_dangerous` + `reason`。
8. **变量不落明文**：手机号/验证码/token 用 `${env.KUNKUN_RULE_*}` 或 `sms` 动作；环境变量只用 `KUNKUN_RULE_` 前缀。
9. **预算内**：≤30 步、≤90 秒、≤50 次点击；嵌套 ≤2 层；`repeat` 内禁止 `navigate`。
10. **每次 v2 规则自带 `"schema_version": 2`**；合并进既有 v1 文件时尤其重要。

---

## 4. 最小模板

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

字段速查：`references/rule-schema.md`。现成样例：

- `examples/iframe-three-steps.json`
- `examples/login-sms.json`
- `examples/conditional-popup.json`

---

## 5. 选择器与 iframe

优先级：

1. `role=button[name='登录']`
2. `text=登录` / `text*=验证码`
3. `css=[data-testid='submit']`、`css=#login-btn`
4. `css=button.el-button--danger`
5. 结构路径（最后手段）

iframe：

- 主文档：target 省略 `frame`。
- 同源/跨域帧：写 `"frame": {"url_contains": "frame.example.com"}`，值取录制产物里的 iframe URL 片段。
- 多帧：优先 URL 片段，其次 `"frame": {"index": 0}`（0 基，对应 `page.frames()[1:]`）。
- 跨域 + `nodriver`：定位/点击会返回 `cross_origin_frame`；切 Playwright 演练或走 handler。

---

## 6. 校验

```bash
# skill 脚本（仓库外也能跑）
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
  automation_rules/drafts/<name>.json

# 运行时 CLI（同一套错误码与消息）
uv run python -m libs.action_rule_cli validate automation_rules/drafts/<name>.json
```

- 退出码 `0`：无 error；`1`：有 error（`--strict` 时 warning 也算，`--parity` 不一致也算）。
- `--json`：机器可读，便于逐条修；`--quiet` 只看汇总。
- `--parity`：与 `libs/action_rule_validator.py` 逐条比对，仓库内应输出 `parity: ok`。
- 目标：`0 error(s)`，v2 新规则还要求 `0 warning`。warning 按下表处理：

| 告警 | 处理 |
|---|---|
| `W001` | 收窄域名正则 |
| `W002` | 补 fallback |
| `W004` | 补 `wait_for` / `assert` |
| `W005` | 补 `metadata.author` |
| `W007` | 演练通过后再改 `status=active` |
| `W011` | 给 role 补 `[name='...']` |

常见 error 修复见 `references/rule-schema.md` §9。

---

## 7. 演练

```bash
# 纯静态：只解析 locator/frame/超时，不开浏览器
uv run python -m libs.action_rule_cli explain --rule <name>

# 只读定位：打开页面，打印每个 target 命中的元素与 bbox，不点击
uv run python -m libs.action_rule_cli explain \
  --rule <name> --url "<目标 URL>"

# 打开浏览器失败时退出码是 3
```

判读：

- 每个 target 命中 1 个可见元素；
- bbox 在视口内或可滚动到；
- frame URL 与录制一致；
- 文本/角色与预期一致。

然后勾选「录制规则」真实访问一次，看 trace：

```bash
uv run python -m libs.action_rule_cli trace --rule <name> --limit 5
# 或直接看文件
ls -lt automation_rules/traces/$(date +%Y%m%d)/ | head
```

期望 `result=ok`；失败看 `end` 行的 `error` 与 `*-failure-<step_id>.png`。
连续 3 次成功后才启用。

---

## 8. 加载、启用、回滚

### 8.1 合并草稿

首选 CLI（查重 → 写临时文件 → 校验通过 → 备份 → 原子替换）：

```bash
uv run python -m libs.action_rule_cli merge \
  --draft automation_rules/drafts/<name>.json
# 同名规则默认拒绝合并；确认覆盖加 --replace；只看计划加 --dry-run
```

没有 CLI 时用下面的 jq 流程：

```bash
set -euo pipefail
NAME=<rule-name>
DRAFT=automation_rules/drafts/$NAME.json
RULES=automation_rules/rules.json

cp "$RULES" "$RULES.bak.$(date +%Y%m%d%H%M%S)"
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$DRAFT"

# 查重（命中输出 true，退出码 0）
if jq -e --arg n "$NAME" 'any(.rules[]?; .name == $n)' "$RULES" >/dev/null; then
  echo "规则名已存在，先改名或删除旧规则"
  exit 1
fi

TMP="$RULES.tmp.$$"
trap 'rm -f "$TMP"' EXIT
jq --slurpfile d "$DRAFT" '.rules += $d[0].rules' "$RULES" > "$TMP"
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$TMP"
mv "$TMP" "$RULES"
```

### 8.2 启用

```bash
uv run python -m libs.action_rule_cli enable --rule <name>
# 只是看计划：加 --dry-run；想改别的文件：--rules <path>
```

等价的 jq 流程（无 CLI 时）：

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

### 8.3 验证

```bash
rg -n "命中自动化规则|动作规则完成|动作规则失败|rules_last_good_used|跳过无效自动化规则条目" logs/ | tail -30
```

期望看到：

- `命中自动化规则 rule=<name> hostname=... matched_selectors=[...]`
- `动作规则完成 rule=<name> steps=<n> clicks=<n> duration_ms=<n>`
- 没有 `动作规则失败` / `rules_last_good_used`（后者说明新文件没读进来）

### 8.4 回滚

```bash
uv run python -m libs.action_rule_cli disable --rule <name>
# 或直接恢复备份（merge/enable/disable 每次都会留一份，保留最近 5 份）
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
uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py "$TMP"
mv "$TMP" automation_rules/rules.json
```

回滚后下一次访问恢复 AI 流程。

---

## 9. 故障排查

| 现象 | 先查 | 处理 |
|---|---|---|
| 不命中 | 日志 `未命中自动化规则，回退 AI 流程 hostname=...`、`min_score` | `explain` 看 score 明细；补签名/URL 条件，或把门槛降到 ≥60 |
| 命中后回退 | trace 第一条失败 | 看 `error`：`locator_not_found` / `frame_not_found` / `cross_origin_frame` / `timeout` |
| 点击被遮挡 | failure 截图 + `error=click_blocked` | 先加 `if` 关弹窗；仍失败才评估 `force=true`（trace 标 `untrusted`） |
| 输入为空 | `variable_missing` | 检查 `variables` / `sms.save_as` / `env.KUNKUN_RULE_*` |
| 填错字段 | bbox / `matched_by` | 用 `role+name` 收窄，必要时 `nth` |
| 改完不生效 | 文件 mtime、`RUNNING_PATH` | `jq .` 校验；确认改的是运行目录下的文件；看有没有 `rules_last_good_used` |
| 合并后整份失效 | 日志 `读取/解析自动化规则文件失败` | 用备份恢复；下次先 `validate` 临时文件再 `mv`，或直接用 `merge` |

---

## 10. 完成清单

- [ ] 能力闸门已跑，知道引擎/CLI/后端状态。
- [ ] 规则来自录制产物，不是猜的。
- [ ] `enabled=false`、`status=draft`、每条规则 `schema_version=2`。
- [ ] match 窄，`min_score` ≥70。
- [ ] 每个 target 有 fallback，首选 role/text。
- [ ] click 前有 wait_for，末尾有 assert。
- [ ] 无坐标、无 eval、无 `:has-text`。
- [ ] 变量不落明文，环境变量只用 `KUNKUN_RULE_*`。
- [ ] 校验 0 error。
- [ ] dry-run 每个 target 唯一可见；真实演练连续 3 次 `ok`。
- [ ] 合并前备份、合并后校验、启用后看日志。
- [ ] 交付时说明：规则名、作用、生效条件、回滚方式。

---

## 11. 参考

- 字段与错误码（静态 + 运行时）：[references/rule-schema.md](references/rule-schema.md)
- 配方与加载命令：[references/authoring-playbook.md](references/authoring-playbook.md)
- 引擎计划书与实现状态：`docs/plans/2026-11-30-kunkun-action-rules-plan.md`
- 运维视角说明：`docs/automation-rules.md`
- 校验器：`scripts/validate_rules.py`（`--parity` 与 `libs/action_rule_validator.py` 对齐）
- CLI：`python -m libs.action_rule_cli`（validate/list/explain/draft/merge/enable/disable/trace）
- 样例：`examples/`（三个示例均 0 error / 0 warning）
- 实例 DOM 探测：`kunkun-cdp` skill（打开实例、取 DOM、看动作时间线）
- 现有 v1 规则：`automation_rules/rules.json`
