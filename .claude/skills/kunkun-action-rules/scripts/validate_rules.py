#!/usr/bin/env python3
"""KunKun 自动化规则静态校验器（v1 + Action Rules v2）。

用法：
    uv run python .claude/skills/kunkun-action-rules/scripts/validate_rules.py \
        automation_rules/rules.json
    ... --json
    ... --strict        # warning 也按失败计
    ... --quiet         # 只输出汇总行
    ... --parity        # 与 libs/action_rule_validator.py 逐条比对

退出码：0 通过；1 有 error（或 strict 下有 warning / parity 不一致）；2 参数错误。

本脚本只做静态检查：不启动浏览器、不导入 KunKun 运行时、不读运行目录。

与运行时实现的关系
------------------
- 运行时权威实现是 `libs/action_rule_validator.py`（加载器、CLI、测试都用它）；
  本文件是「引擎/仓库不可用时也能独立跑」的单文件副本。
- 两者错误码、严重级别、检查口径与消息文本一致（E001–E010、W001–W007、W009–W011）；
  `--parity` 会把同一份文件分别交给两边，逐条比对
  (code, severity, rule, step, message)，仓库内应输出 `parity: ok`；
  仓库外找不到 libs 时输出 skipped。
- 差异只应出现在病态输入上：非 UTF-8 文件、字段类型脏到无法判定、病态深嵌套。
  这些位置本脚本同样只报 E001/E005/E007，不抛异常。

规则契约见同目录 ../references/rule-schema.md；命令与错误码在
../references/authoring-playbook.md 与 ../SKILL.md 里成文。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# 契约常量
# --------------------------------------------------------------------------- #

ACTIONS = {
    "click",
    "hover",
    "fill",
    "type",
    "press",
    "select",
    "wait_for",
    "wait_ms",
    "wait_idle",
    "scroll",
    "navigate",
    "assert",
    "screenshot",
    "extract",
    "sms",
    "handler",
    "if",
    "repeat",
}

ROLES = {
    "button",
    "link",
    "textbox",
    "checkbox",
    "radio",
    "combobox",
    "option",
    "tab",
    "menuitem",
    "heading",
    "img",
}

PRESS_KEYS = {
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Space",
}

TARGET_KEYS = {
    "locator",
    "fallbacks",
    "frame",
    "nth",
    "timeout_ms",
    "require_visible",
    "scroll_into_view",
}
FRAME_KEYS = {"url_contains", "index"}
RULE_KEYS = {
    "name",
    "enabled",
    "priority",
    "schema_version",
    "match",
    "domain_patterns",
    "dom_signatures",
    "actions",
    "limits",
    "on_error",
    "trace",
    "variables",
    "module",
    "function",
    "requires_sms",
    "metadata",
}
MATCH_KEYS = {
    "domain_patterns",
    "url_patterns",
    "title_patterns",
    "frame_urls",
    "dom_signatures",
    "text_any",
    "min_score",
    "require_all_signatures",
}
LIMIT_KEYS = {
    "max_steps",
    "max_duration_ms",
    "max_clicks",
    "max_navigations",
    "max_repeat_total",
}
STEP_COMMON_KEYS = {
    "action",
    "id",
    "label",
    "optional",
    "retry",
    "timeout_ms",
    "on_error",
    "target",
    "point",
    "value",
    "key",
    "state",
    "ms",
    "quiet_ms",
    "dx",
    "dy",
    "url",
    "wait_until",
    "text_contains",
    "url_contains",
    "title_contains",
    "name",
    "attr",
    "save_as",
    "purpose",
    "timeout_s",
    "phone_var",
    "module",
    "function",
    "args",
    "condition",
    "then",
    "else",
    "steps",
    "times",
    "button",
    "click_count",
    "force",
    "wait_after_ms",
    "clear",
    "delay_ms",
    "submit",
    "label_text",
    "index",
}

DANGEROUS_RE = re.compile(
    r"(删除|注销|退出登录|解绑|提现|转账|清空|重置密码|移除|退款)"
)
BAD_CSS_TOKENS = (":has-text(", ":visible", ":contains(", ">>", "javascript:")
ABSOLUTE_XPATH_RE = re.compile(r"^\s*/[a-zA-Z]")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
ENV_RE = re.compile(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass
class Issue:
    code: str
    severity: str
    message: str
    rule: str = ""
    step: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "rule": self.rule,
            "step": self.step,
            "message": self.message,
        }

    def render(self) -> str:
        where = self.rule or "<file>"
        if self.step:
            where += f"#{self.step}"
        return f"  [{self.code}] {where}: {self.message}"


@dataclass
class Report:
    path: str
    rules_total: int = 0
    rules_v1: int = 0
    rules_v2: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def add(self, code: str, message: str, *, rule: str = "", step: str = "") -> None:
        severity = "error" if code.startswith("E") else "warning"
        for issue in self.issues:
            if (
                issue.code == code
                and issue.message == message
                and issue.rule == rule
                and issue.step == step
            ):
                return
        self.issues.append(Issue(code, severity, message, rule, step))

    def as_dict(self) -> dict[str, Any]:
        return {
            "file": self.path,
            "rules_total": self.rules_total,
            "rules_v1": self.rules_v1,
            "rules_v2": self.rules_v2,
            "ok": not self.errors,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "issues": [i.as_dict() for i in self.issues],
        }


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_member(value: Any, allowed: set[str] | frozenset[str]) -> bool:
    """value 是否为白名单内的字符串；先判类型，脏输入（list/dict/数字）不抛 TypeError。"""
    return isinstance(value, str) and value in allowed


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _check_keys(
    raw: dict[str, Any],
    allowed: set[str],
    report: Report,
    *,
    rule: str,
    step: str = "",
    where: str,
) -> None:
    for key in raw:
        if key not in allowed:
            report.add(
                "W010",
                f"{where} 含未知字段 {key!r}，可能是拼写错误；确认后忽略",
                rule=rule,
                step=step,
            )


def _check_regex(value: Any, report: Report, *, rule: str, where: str) -> None:
    if not isinstance(value, str) or not value:
        report.add("E005", f"{where} 需要非空字符串", rule=rule)
        return
    try:
        re.compile(value, re.IGNORECASE)
    except re.error as exc:
        report.add("E003", f"{where} 正则编译失败：{exc}", rule=rule)
        return
    if value.strip() in {".*", "^.*$", ".+", "^.+$"}:
        report.add("W001", f"{where} 使用全匹配 {value!r}，会命中所有站点", rule=rule)


def _check_css(
    value: str,
    report: Report,
    *,
    rule: str,
    step: str = "",
    where: str,
    legacy: bool = False,
) -> None:
    if not value.strip():
        report.add("E006", f"{where} 选择器为空", rule=rule, step=step)
        return
    for token in BAD_CSS_TOKENS:
        if token in value:
            code = "W003" if legacy else "E006"
            report.add(
                code,
                f"{where} 含非标准 CSS 片段 {token!r}；改用 text= / role=，或用标准 CSS",
                rule=rule,
                step=step,
            )
            return
    if value.lstrip().startswith("//"):
        report.add(
            "E006",
            f"{where} 以 // 开头但不是 xpath=；XPath 请显式写 xpath=",
            rule=rule,
            step=step,
        )


def _check_locator(
    value: Any,
    report: Report,
    *,
    rule: str,
    step: str = "",
    where: str = "target.locator",
) -> str:
    """校验 locator，并返回可用于危险词扫描的文本片段。"""
    if not isinstance(value, str) or not value.strip():
        report.add("E006", f"{where} 需要非空 locator 字符串", rule=rule, step=step)
        return ""
    text = value.strip()
    if "\n" in text or "\r" in text:
        report.add("E006", f"{where} 含换行", rule=rule, step=step)
        return ""
    if text.startswith(">>") or " >> " in text:
        report.add(
            "E006",
            f"{where} 使用 >> 链式语法；改用 target.frame 指定帧",
            rule=rule,
            step=step,
        )
        return ""

    if text.startswith("text*="):
        body = text[len("text*=") :].strip()
        if not body:
            report.add("E006", f"{where} text*= 缺文本", rule=rule, step=step)
        return body
    if text.startswith("text="):
        body = text[len("text=") :].strip()
        if not body:
            report.add("E006", f"{where} text= 缺文本", rule=rule, step=step)
        return body
    if text.startswith("css="):
        body = text[len("css=") :].strip()
        _check_css(body, report, rule=rule, step=step, where=where)
        return ""
    if text.startswith("id="):
        body = text[len("id=") :].strip()
        if not body or " " in body:
            report.add("E006", f"{where} id= 需要单个元素 id", rule=rule, step=step)
        return ""
    if text.startswith("xpath="):
        body = text[len("xpath=") :].strip()
        if not body:
            report.add("E006", f"{where} xpath= 缺表达式", rule=rule, step=step)
        elif ABSOLUTE_XPATH_RE.match(body):
            report.add(
                "E006",
                f"{where} 使用绝对 XPath；改用 // 开头的相对路径",
                rule=rule,
                step=step,
            )
        if "javascript:" in body.lower():
            report.add("E006", f"{where} 含 javascript: 协议", rule=rule, step=step)
        return ""
    if text.startswith("role="):
        match = re.match(
            r'^role=([a-z]+)(?:\[name(\*)?=(["\'])(.*?)\3\])?$',
            text,
        )
        if not match:
            report.add(
                "E006",
                f"{where} role 文法错误；示例 role=button[name='登录']",
                rule=rule,
                step=step,
            )
            return ""
        role = match.group(1)
        if role not in ROLES:
            report.add(
                "E006",
                f"{where} 未支持的角色 {role!r}；可用：{', '.join(sorted(ROLES))}",
                rule=rule,
                step=step,
            )
        name = match.group(4)
        if not name:
            report.add(
                "W011",
                f"{where} role 未限定 name，可能命中多个元素",
                rule=rule,
                step=step,
            )
        return name or ""
    # 裸字符串按 CSS
    _check_css(text, report, rule=rule, step=step, where=where)
    return ""


def _check_dangerous(
    text: str,
    report: Report,
    *,
    rule: str,
    step: str,
    allow_dangerous: bool,
) -> None:
    if not text or allow_dangerous:
        return
    found = DANGEROUS_RE.search(text)
    if found:
        report.add(
            "E008",
            f"点击目标文本含危险词 {found.group(0)!r}；确认业务意图后设 "
            "metadata.allow_dangerous=true，并补 metadata.reason",
            rule=rule,
            step=step,
        )


def _validate_target(
    value: Any,
    report: Report,
    *,
    rule: str,
    step: str,
    allow_dangerous: bool,
) -> None:
    if isinstance(value, str):
        text = _check_locator(value, report, rule=rule, step=step)
        _check_dangerous(text, report, rule=rule, step=step, allow_dangerous=allow_dangerous)
        report.add(
            "W002",
            "target 只有单个 locator，没有 fallbacks；页面改版后没有退路",
            rule=rule,
            step=step,
        )
        return
    if not isinstance(value, dict):
        report.add("E005", "target 必须是 locator 字符串或对象", rule=rule, step=step)
        return
    _check_keys(value, TARGET_KEYS, report, rule=rule, step=step, where="target")
    locator = value.get("locator")
    if not isinstance(locator, str) or not locator.strip():
        report.add("E005", "target.locator 必填", rule=rule, step=step)
    else:
        text = _check_locator(locator, report, rule=rule, step=step)
        _check_dangerous(text, report, rule=rule, step=step, allow_dangerous=allow_dangerous)
        _check_dangerous(locator, report, rule=rule, step=step, allow_dangerous=allow_dangerous)

    fallbacks = value.get("fallbacks", [])
    if not isinstance(fallbacks, list):
        report.add("E005", "target.fallbacks 需要字符串数组", rule=rule, step=step)
    else:
        if not fallbacks:
            report.add(
                "W002",
                "target 没有 fallbacks；建议至少给 1 条备用定位",
                rule=rule,
                step=step,
            )
        for index, item in enumerate(fallbacks):
            if not isinstance(item, str):
                report.add("E005", "target.fallbacks 含非字符串项", rule=rule, step=step)
                continue
            fb_text = _check_locator(
                item,
                report,
                rule=rule,
                step=step,
                where=f"target.fallbacks[{index}]",
            )
            _check_dangerous(fb_text, report, rule=rule, step=step, allow_dangerous=allow_dangerous)
            _check_dangerous(item, report, rule=rule, step=step, allow_dangerous=allow_dangerous)

    frame = value.get("frame")
    if frame is not None:
        if not isinstance(frame, dict):
            report.add("E005", "target.frame 需要对象", rule=rule, step=step)
        else:
            _check_keys(frame, FRAME_KEYS, report, rule=rule, step=step, where="target.frame")
            has_url = (
                isinstance(frame.get("url_contains"), str)
                and bool(frame.get("url_contains", "").strip())
            )
            has_index = _is_int(frame.get("index"))
            if not has_url and not has_index:
                report.add(
                    "E005",
                    "target.frame 需要 url_contains 或 index",
                    rule=rule,
                    step=step,
                )
            if has_index and frame.get("index", 0) < 0:
                report.add("E005", "target.frame.index 需要 >= 0", rule=rule, step=step)

    nth = value.get("nth", 0)
    if not _is_int(nth) or nth < 0 or nth > 50:
        report.add("E005", "target.nth 需要 0–50 的整数", rule=rule, step=step)
    timeout = value.get("timeout_ms")
    if timeout is not None and (not _is_int(timeout) or not 100 <= timeout <= 30000):
        report.add("E005", "target.timeout_ms 需要 100–30000", rule=rule, step=step)
    for key in ("require_visible", "scroll_into_view"):
        if key in value and not isinstance(value[key], bool):
            report.add("E005", f"target.{key} 需要布尔值", rule=rule, step=step)


# --------------------------------------------------------------------------- #
# 步骤校验
# --------------------------------------------------------------------------- #


@dataclass
class StepStats:
    flat: int = 0
    clicks: int = 0
    repeats: int = 0
    has_click: bool = False
    has_wait_or_assert: bool = False
    max_sms_timeout_s: int = 0
    ids: set[str] = field(default_factory=set)


CONDITION_KEYS = {"target", "text_contains", "url_contains", "title_contains", "negate"}
SELECT_KEYS = {"option_value", "option_label", "option_index"}


def _need_target(
    step: dict[str, Any],
    report: Report,
    *,
    rule: str,
    step_id: str,
    allow_dangerous: bool,
) -> None:
    target = step.get("target")
    if target is None:
        report.add("E005", "该动作需要 target", rule=rule, step=step_id)
        return
    _validate_target(target, report, rule=rule, step=step_id, allow_dangerous=allow_dangerous)


def _validate_condition(
    value: Any,
    report: Report,
    *,
    rule: str,
    step_id: str,
    allow_dangerous: bool,
) -> None:
    if not isinstance(value, dict):
        report.add("E005", "if.condition 需要对象", rule=rule, step=step_id)
        return
    _check_keys(value, CONDITION_KEYS, report, rule=rule, step=step_id, where="condition")
    positives = [
        key
        for key in ("target", "text_contains", "url_contains", "title_contains")
        if key in value
    ]
    if len(positives) != 1:
        report.add(
            "E005",
            "condition 需要且只允许 target/text_contains/url_contains/title_contains 之一",
            rule=rule,
            step=step_id,
        )
        return
    if "target" in value:
        _validate_target(
            value["target"], report, rule=rule, step=step_id, allow_dangerous=allow_dangerous
        )
    else:
        text = value.get(positives[0])
        if not isinstance(text, str) or not text.strip():
            report.add("E005", f"condition.{positives[0]} 需要非空字符串", rule=rule, step=step_id)
    if "negate" in value and not isinstance(value["negate"], bool):
        report.add("E005", "condition.negate 需要布尔值", rule=rule, step=step_id)


def _validate_step(
    raw: Any,
    report: Report,
    *,
    rule: str,
    stats: StepStats,
    depth: int,
    in_repeat: bool,
    limits: dict[str, int],
    allow_dangerous: bool,
    allow_coords: bool,
    allow_handler: bool,
    fallback_id: str,
) -> None:
    if not isinstance(raw, dict):
        report.add("E005", "步骤需要对象", rule=rule, step=fallback_id)
        return
    action = raw.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        report.add(
            "E004",
            f"未知 action {action!r}；可用：{', '.join(sorted(ACTIONS))}",
            rule=rule,
            step=fallback_id,
        )
        return

    step_id = raw.get("id")
    if step_id is None:
        step_id = fallback_id
    elif not isinstance(step_id, str) or not step_id.strip():
        report.add("E005", "step.id 需要非空字符串", rule=rule, step=fallback_id)
        step_id = fallback_id
    elif step_id in stats.ids:
        report.add("W006", f"step.id 重复：{step_id!r}", rule=rule, step=step_id)
    else:
        stats.ids.add(step_id)

    _check_keys(raw, STEP_COMMON_KEYS | SELECT_KEYS, report, rule=rule, step=step_id, where=f"step {action}")

    stats.flat += 1
    if depth > 2:
        report.add("E007", "嵌套深度超过 2 层", rule=rule, step=step_id)

    if "optional" in raw and not isinstance(raw["optional"], bool):
        report.add("E005", "optional 需要布尔值", rule=rule, step=step_id)
    retry = raw.get("retry", 0)
    if not _is_int(retry) or not 0 <= retry <= 3:
        report.add("E005", "retry 需要 0–3 的整数", rule=rule, step=step_id)
    timeout = raw.get("timeout_ms")
    if timeout is not None and (not _is_int(timeout) or not 100 <= timeout <= 30000):
        report.add("E005", "timeout_ms 需要 100–30000", rule=rule, step=step_id)
    on_error = raw.get("on_error")
    if on_error is not None and not _is_member(on_error, {"abort", "skip", "fallback"}):
        report.add("E005", "on_error 需要 abort/skip/fallback", rule=rule, step=step_id)
    if "label" in raw and not isinstance(raw["label"], str):
        report.add("E005", "label 需要字符串", rule=rule, step=step_id)

    if action == "click":
        has_target = raw.get("target") is not None
        has_point = raw.get("point") is not None
        if has_target == has_point:
            report.add("E005", "click 需要 target 或 point 其中一个", rule=rule, step=step_id)
        if has_target:
            _need_target(
                raw, report, rule=rule, step_id=step_id, allow_dangerous=allow_dangerous
            )
        if has_point:
            point = raw.get("point")
            if not allow_coords:
                report.add(
                    "E009",
                    "坐标点击默认禁止；改用 locator，或在 metadata.allow_coordinates=true 时使用录制坐标",
                    rule=rule,
                    step=step_id,
                )
            if not (
                isinstance(point, list)
                and len(point) == 2
                and all(_is_number(v) for v in point)
            ):
                report.add("E005", "point 需要 [x, y] 两个数字", rule=rule, step=step_id)
        button = raw.get("button", "left")
        if not _is_member(button, {"left", "right", "middle"}):
            report.add("E005", "button 需要 left/right/middle", rule=rule, step=step_id)
        count = raw.get("click_count", 1)
        if not _is_int(count) or not 1 <= count <= 2:
            report.add("E005", "click_count 需要 1–2", rule=rule, step=step_id)
        if "force" in raw and not isinstance(raw["force"], bool):
            report.add("E005", "force 需要布尔值", rule=rule, step=step_id)
        wait_after = raw.get("wait_after_ms", 0)
        if not _is_int(wait_after) or not 0 <= wait_after <= 5000:
            report.add("E005", "wait_after_ms 需要 0–5000", rule=rule, step=step_id)
        stats.clicks += 1
        stats.has_click = True

    elif action == "hover":
        _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=allow_dangerous)

    elif action == "fill":
        _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        if "value" not in raw or not isinstance(raw.get("value"), str):
            report.add("E005", "fill 需要字符串 value", rule=rule, step=step_id)
        for key in ("clear", "submit"):
            if key in raw and not isinstance(raw[key], bool):
                report.add("E005", f"{key} 需要布尔值", rule=rule, step=step_id)
        delay = raw.get("delay_ms", 30)
        if not _is_int(delay) or not 0 <= delay <= 200:
            report.add("E005", "delay_ms 需要 0–200", rule=rule, step=step_id)

    elif action == "type":
        value = raw.get("value")
        if not isinstance(value, str) or not value:
            report.add("E005", "type 需要非空字符串 value", rule=rule, step=step_id)
        delay = raw.get("delay_ms", 30)
        if not _is_int(delay) or not 0 <= delay <= 200:
            report.add("E005", "delay_ms 需要 0–200", rule=rule, step=step_id)

    elif action == "press":
        key = raw.get("key")
        allowed = isinstance(key, str) and (
            key in PRESS_KEYS or re.match(r"^(Meta|Control)\+[A-Z]$", key)
        )
        if not allowed:
            report.add(
                "E005",
                "press.key 需在白名单内：Enter/Tab/Escape/方向键/Space 或 Meta+A / Control+A",
                rule=rule,
                step=step_id,
            )

    elif action == "select":
        _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        present = [key for key in SELECT_KEYS if key in raw]
        if len(present) != 1:
            report.add(
                "E005",
                "select 需要 option_value/option_label/option_index 之一",
                rule=rule,
                step=step_id,
            )
        if "option_index" in raw and not _is_int(raw["option_index"]):
            report.add("E005", "option_index 需要整数", rule=rule, step=step_id)

    elif action == "wait_for":
        _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        state = raw.get("state", "visible")
        if not _is_member(state, {"visible", "hidden", "attached"}):
            report.add("E005", "state 需要 visible/hidden/attached", rule=rule, step=step_id)
        stats.has_wait_or_assert = True

    elif action == "wait_ms":
        ms = raw.get("ms")
        if not _is_int(ms) or not 0 <= ms <= 10000:
            report.add("E005", "wait_ms 的 ms 需要 0–10000", rule=rule, step=step_id)
        stats.has_wait_or_assert = True

    elif action == "wait_idle":
        quiet = raw.get("quiet_ms", 500)
        if not _is_int(quiet) or not 100 <= quiet <= 3000:
            report.add("E005", "quiet_ms 需要 100–3000", rule=rule, step=step_id)
        stats.has_wait_or_assert = True

    elif action == "scroll":
        if raw.get("target") is not None:
            _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        elif "dy" not in raw and "dx" not in raw:
            report.add("E005", "scroll 需要 target 或 dx/dy", rule=rule, step=step_id)
        for key in ("dx", "dy"):
            if key in raw and not _is_number(raw[key]):
                report.add("E005", f"{key} 需要数字", rule=rule, step=step_id)

    elif action == "navigate":
        url = raw.get("url")
        if not isinstance(url, str) or not url.strip():
            report.add("E005", "navigate 需要非空 url", rule=rule, step=step_id)
        elif "${" not in url and not url.lower().startswith(("http://", "https://")):
            report.add("E005", "navigate.url 只允许 http/https 或变量模板", rule=rule, step=step_id)
        wait_until = raw.get("wait_until", "domcontentloaded")
        if not _is_member(wait_until, {"domcontentloaded", "load", "networkidle"}):
            report.add("E005", "wait_until 需要 domcontentloaded/load/networkidle", rule=rule, step=step_id)
        if in_repeat:
            report.add("E007", "repeat 内禁止 navigate", rule=rule, step=step_id)

    elif action == "assert":
        present = [
            key
            for key in ("target", "text_contains", "url_contains", "title_contains")
            if key in raw
        ]
        if not present:
            report.add("E005", "assert 需要 target/text_contains/url_contains/title_contains 之一", rule=rule, step=step_id)
        if "target" in raw:
            _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        for key in ("text_contains", "url_contains", "title_contains"):
            if key in raw and (not isinstance(raw[key], str) or not raw[key].strip()):
                report.add("E005", f"assert.{key} 需要非空字符串", rule=rule, step=step_id)
        stats.has_wait_or_assert = True

    elif action == "screenshot":
        name = raw.get("name")
        if name is not None and (not isinstance(name, str) or not SAFE_NAME_RE.match(name)):
            report.add("E005", "screenshot.name 需要 1–64 位安全文件名", rule=rule, step=step_id)

    elif action == "extract":
        _need_target(raw, report, rule=rule, step_id=step_id, allow_dangerous=True)
        save_as = raw.get("save_as")
        if not isinstance(save_as, str) or not IDENT_RE.match(save_as):
            report.add("E005", "extract.save_as 需要合法变量名", rule=rule, step=step_id)
        attr = raw.get("attr", "text")
        if not _is_member(attr, {"text", "value", "href", "src", "html"}):
            report.add("E005", "extract.attr 需要 text/value/href/src/html", rule=rule, step=step_id)

    elif action == "sms":
        purpose = raw.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            report.add("E005", "sms.purpose 需要非空字符串", rule=rule, step=step_id)
        timeout_s = raw.get("timeout_s", 120)
        if not _is_int(timeout_s) or not 10 <= timeout_s <= 300:
            report.add("E005", "sms.timeout_s 需要 10–300", rule=rule, step=step_id)
        elif timeout_s > stats.max_sms_timeout_s:
            stats.max_sms_timeout_s = timeout_s
        save_as = raw.get("save_as", "sms_code")
        if not isinstance(save_as, str) or not IDENT_RE.match(save_as):
            report.add("E005", "sms.save_as 需要合法变量名", rule=rule, step=step_id)
        phone_var = raw.get("phone_var", "phone")
        if not isinstance(phone_var, str) or not IDENT_RE.match(phone_var):
            report.add("E005", "sms.phone_var 需要合法变量名", rule=rule, step=step_id)

    elif action == "handler":
        module = raw.get("module")
        function = raw.get("function")
        if not isinstance(module, str) or not module.strip():
            report.add("E005", "handler.module 必填", rule=rule, step=step_id)
        if not isinstance(function, str) or not function.strip():
            report.add("E005", "handler.function 必填", rule=rule, step=step_id)
        if not allow_handler:
            report.add(
                "E009",
                "handler 动作需要 metadata.allow_handler=true，并按代码变更评审",
                rule=rule,
                step=step_id,
            )
        if "args" in raw and not isinstance(raw["args"], dict):
            report.add("E005", "handler.args 需要对象", rule=rule, step=step_id)

    elif action == "if":
        _validate_condition(
            raw.get("condition"), report, rule=rule, step_id=step_id, allow_dangerous=True
        )
        then_steps = raw.get("then")
        if not isinstance(then_steps, list) or not then_steps:
            report.add("E005", "if.then 需要非空步骤数组", rule=rule, step=step_id)
        else:
            for index, child in enumerate(then_steps, 1):
                _validate_step(
                    child,
                    report,
                    rule=rule,
                    stats=stats,
                    depth=depth + 1,
                    in_repeat=in_repeat,
                    limits=limits,
                    allow_dangerous=allow_dangerous,
                    allow_coords=allow_coords,
                    allow_handler=allow_handler,
                    fallback_id=f"{step_id}.then.{index}",
                )
        else_steps = raw.get("else", [])
        if not isinstance(else_steps, list):
            report.add("E005", "if.else 需要步骤数组", rule=rule, step=step_id)
        else:
            for index, child in enumerate(else_steps, 1):
                _validate_step(
                    child,
                    report,
                    rule=rule,
                    stats=stats,
                    depth=depth + 1,
                    in_repeat=in_repeat,
                    limits=limits,
                    allow_dangerous=allow_dangerous,
                    allow_coords=allow_coords,
                    allow_handler=allow_handler,
                    fallback_id=f"{step_id}.else.{index}",
                )

    elif action == "repeat":
        times = raw.get("times")
        if not _is_int(times) or not 1 <= times <= 20:
            report.add("E005", "repeat.times 需要 1–20", rule=rule, step=step_id)
        else:
            stats.repeats += times
        child_steps = raw.get("steps")
        if not isinstance(child_steps, list) or not child_steps:
            report.add("E005", "repeat.steps 需要非空步骤数组", rule=rule, step=step_id)
        else:
            for index, child in enumerate(child_steps, 1):
                _validate_step(
                    child,
                    report,
                    rule=rule,
                    stats=stats,
                    depth=depth + 1,
                    in_repeat=True,
                    limits=limits,
                    allow_dangerous=allow_dangerous,
                    allow_coords=allow_coords,
                    allow_handler=allow_handler,
                    fallback_id=f"{step_id}.steps.{index}",
                )


def _validate_limits(value: Any, report: Report, *, rule: str) -> dict[str, int]:
    defaults = {
        "max_steps": 30,
        "max_duration_ms": 90000,
        "max_clicks": 50,
        "max_navigations": 3,
        "max_repeat_total": 20,
    }
    if value is None:
        return defaults
    if not isinstance(value, dict):
        report.add("E005", "limits 需要对象", rule=rule)
        return defaults
    _check_keys(value, LIMIT_KEYS, report, rule=rule, where="limits")
    result = dict(defaults)
    ranges = {
        "max_steps": (1, 80),
        "max_duration_ms": (1000, 300000),
        "max_clicks": (1, 200),
        "max_navigations": (0, 5),
        "max_repeat_total": (1, 50),
    }
    for key, (low, high) in ranges.items():
        if key not in value:
            continue
        item = value[key]
        if not _is_int(item) or not low <= item <= high:
            report.add("E007", f"limits.{key} 需要 {low}–{high}", rule=rule)
            continue
        result[key] = item
    return result


# --------------------------------------------------------------------------- #
# 规则级校验
# --------------------------------------------------------------------------- #


def _scan_env_refs(value: Any, report: Report, *, rule: str, path: str = "rule") -> None:
    """递归扫描所有字符串里的 ${env.NAME}，只允许 KUNKUN_RULE_ 前缀。"""
    if isinstance(value, dict):
        for key, item in value.items():
            _scan_env_refs(item, report, rule=rule, path=f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _scan_env_refs(item, report, rule=rule, path=f"{path}[{index}]")
        return
    if not isinstance(value, str):
        return
    for env_name in ENV_RE.findall(value):
        if not env_name.startswith("KUNKUN_RULE_"):
            report.add(
                "E009",
                f"{path} 引用环境变量 {env_name!r}；只允许 KUNKUN_RULE_ 前缀",
                rule=rule,
            )


def _validate_variables(value: Any, report: Report, *, rule: str) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        report.add("E005", "variables 需要对象", rule=rule)
        return
    for name, item in value.items():
        if not isinstance(name, str) or not IDENT_RE.match(name):
            report.add("E005", f"变量名 {name!r} 非法；需要字母/数字/下划线", rule=rule)
        if not isinstance(item, (str, int, float, bool)):
            report.add("E005", f"变量 {name!r} 的值需要字符串/数字/布尔", rule=rule)
            continue


def _validate_match(
    raw: dict[str, Any],
    report: Report,
    *,
    rule: str,
    version: int,
) -> tuple[int, int]:
    """校验 match + 顶层兼容字段，返回 (条件数, min_score)。"""
    match_raw = raw.get("match")
    if match_raw is None:
        match_raw = {}
    if not isinstance(match_raw, dict):
        report.add("E005", "match 需要对象", rule=rule)
        match_raw = {}
    _check_keys(match_raw, MATCH_KEYS, report, rule=rule, where="match")

    def merged(name: str) -> list[Any]:
        items: list[Any] = []
        for source, label in ((match_raw.get(name), f"match.{name}"), (raw.get(name), name)):
            if source is None:
                continue
            if not isinstance(source, list):
                report.add("E005", f"{label} 需要数组", rule=rule)
                continue
            items.extend(source)
        return items

    domain_patterns = merged("domain_patterns")
    for index, pattern in enumerate(domain_patterns):
        _check_regex(pattern, report, rule=rule, where=f"domain_patterns[{index}]")

    for name in ("url_patterns", "title_patterns"):
        patterns = merged(name)
        for index, pattern in enumerate(patterns):
            _check_regex(pattern, report, rule=rule, where=f"{name}[{index}]")

    frame_urls = merged("frame_urls")
    for index, item in enumerate(frame_urls):
        if not isinstance(item, str) or not item.strip():
            report.add("E005", f"frame_urls[{index}] 需要非空字符串", rule=rule)

    signatures = merged("dom_signatures")
    seen_sig: set[str] = set()
    for index, sig in enumerate(signatures):
        if isinstance(sig, str):
            _check_css(
                sig,
                report,
                rule=rule,
                where=f"dom_signatures[{index}]",
                legacy=(version == 1),
            )
            key = sig
        elif isinstance(sig, dict):
            frame_locator = sig.get("frame_locator")
            element_locator = sig.get("element_locator")
            if not isinstance(frame_locator, str) or not isinstance(element_locator, str):
                report.add(
                    "E005",
                    f"dom_signatures[{index}] 需要 frame_locator + element_locator",
                    rule=rule,
                )
                continue
            _check_css(
                frame_locator,
                report,
                rule=rule,
                where=f"dom_signatures[{index}].frame_locator",
                legacy=(version == 1),
            )
            _check_css(
                element_locator,
                report,
                rule=rule,
                where=f"dom_signatures[{index}].element_locator",
                legacy=(version == 1),
            )
            key = f"{frame_locator}>>>{element_locator}"
        else:
            report.add(
                "E005",
                f"dom_signatures[{index}] 需要 CSS 字符串或 frame 对象",
                rule=rule,
            )
            continue
        if key in seen_sig:
            report.add("W006", f"dom_signatures[{index}] 重复：{key!r}", rule=rule)
        seen_sig.add(key)

    text_any = merged("text_any")
    for index, item in enumerate(text_any):
        if not isinstance(item, str) or not item.strip():
            report.add("E005", f"text_any[{index}] 需要非空字符串", rule=rule)

    min_score_default = 60 if version >= 2 else 1
    min_score = match_raw.get("min_score", min_score_default)
    if not _is_int(min_score) or not 0 <= min_score <= 200:
        report.add("E005", "min_score 需要 0–200 的整数", rule=rule)
        min_score = min_score_default
    require_all = match_raw.get("require_all_signatures", False)
    if not isinstance(require_all, bool):
        report.add("E005", "require_all_signatures 需要布尔值", rule=rule)

    conditions = sum(
        bool(items)
        for items in (domain_patterns, merged("url_patterns"), merged("title_patterns"), frame_urls, signatures, text_any)
    )
    return conditions, int(min_score)


def _validate_rule(
    raw: Any,
    index: int,
    file_version: int,
    report: Report,
    seen_names: set[str],
) -> None:
    if not isinstance(raw, dict):
        report.add("E002", f"第 {index} 条规则不是对象")
        return
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        report.add("E002", f"第 {index} 条规则缺少非空 name")
        name = f"<rule-{index}>"
    elif name in seen_names:
        report.add("E002", f"规则名重复：{name!r}", rule=name)
    else:
        seen_names.add(name)

    _check_keys(raw, RULE_KEYS, report, rule=name, where="rule")
    _scan_env_refs(raw, report, rule=name)

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        report.add("E005", "enabled 需要布尔值", rule=name)
        enabled = True

    priority = raw.get("priority", 0)
    if not _is_int(priority):
        report.add("E005", "priority 需要整数", rule=name)

    metadata = raw.get("metadata", {})
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        report.add("E005", "metadata 需要对象", rule=name)
        metadata = {}

    version = raw.get("schema_version", file_version)
    if not _is_int(version) or version not in {1, 2}:
        report.add("E005", "schema_version 需要 1 或 2", rule=name)
        version = 1

    has_actions_field = "actions" in raw
    actions_raw = raw.get("actions")
    if has_actions_field and not isinstance(actions_raw, list):
        report.add("E005", "actions 需要数组", rule=name)
        actions_raw = []
    actions = actions_raw or []
    if actions and version == 1:
        version = 2

    conditions, _min_score = _validate_match(raw, report, rule=name, version=version)
    if conditions == 0:
        if actions:
            report.add("E005", "配置了 actions 但没有任何匹配条件", rule=name)
        else:
            report.add("W009", "规则没有任何匹配条件，加载时会被跳过", rule=name)

    for flag in ("allow_dangerous", "allow_coordinates", "allow_handler"):
        if flag in metadata and not isinstance(metadata.get(flag), bool):
            report.add("E005", f"metadata.{flag} 需要布尔值", rule=name)
    allow_dangerous = metadata.get("allow_dangerous") is True
    allow_coords = metadata.get("allow_coordinates") is True
    allow_handler = metadata.get("allow_handler") is True
    if allow_dangerous and not str(metadata.get("reason", "")).strip():
        report.add(
            "E008",
            "metadata.allow_dangerous=true 时还需要 metadata.reason",
            rule=name,
        )
    if allow_coords and not isinstance(metadata.get("coordinate_source"), str):
        report.add(
            "E009",
            "metadata.allow_coordinates=true 时还需要 metadata.coordinate_source（建议 recording:<path>）",
            rule=name,
        )

    limits = _validate_limits(raw.get("limits"), report, rule=name)

    stats = StepStats()
    for step_index, step in enumerate(actions, 1):
        _validate_step(
            step,
            report,
            rule=name,
            stats=stats,
            depth=1,
            in_repeat=False,
            limits=limits,
            allow_dangerous=allow_dangerous,
            allow_coords=allow_coords,
            allow_handler=allow_handler,
            fallback_id=f"step{step_index}",
        )

    if stats.flat > limits["max_steps"]:
        report.add(
            "E007",
            f"扁平化步骤数 {stats.flat} 超过 max_steps={limits['max_steps']}",
            rule=name,
        )
    if stats.clicks > limits["max_clicks"]:
        report.add(
            "E007",
            f"click 数 {stats.clicks} 超过 max_clicks={limits['max_clicks']}",
            rule=name,
        )
    if stats.repeats > limits["max_repeat_total"]:
        report.add(
            "E007",
            f"repeat 总次数 {stats.repeats} 超过 max_repeat_total={limits['max_repeat_total']}",
            rule=name,
        )
    if stats.max_sms_timeout_s and limits["max_duration_ms"] < stats.max_sms_timeout_s * 1000 + 30000:
        report.add(
            "E007",
            f"sms.timeout_s={stats.max_sms_timeout_s} 需要 max_duration_ms 至少 "
            f"{stats.max_sms_timeout_s * 1000 + 30000}",
            rule=name,
        )
    if stats.has_click and not stats.has_wait_or_assert:
        report.add(
            "W004",
            "规则有 click 但没有任何 wait_for/wait_idle/assert；点击后缺少成功判据",
            rule=name,
        )

    on_error = raw.get("on_error", "fallback")
    if not _is_member(on_error, {"fallback", "abort"}):
        report.add("E005", "on_error 需要 fallback/abort", rule=name)
    trace = raw.get("trace", "summary")
    if not _is_member(trace, {"off", "summary", "full"}):
        report.add("E005", "trace 需要 off/summary/full", rule=name)

    module = raw.get("module", "")
    function = raw.get("function", "")
    if not isinstance(module, str):
        report.add("E005", "module 需要字符串", rule=name)
        module = ""
    if not isinstance(function, str):
        report.add("E005", "function 需要字符串", rule=name)
        function = ""
    if bool(module) != bool(function):
        report.add("E005", "module 与 function 需要成对出现", rule=name)
    if "requires_sms" in raw and not isinstance(raw["requires_sms"], bool):
        report.add("E005", "requires_sms 需要布尔值", rule=name)

    _validate_variables(raw.get("variables"), report, rule=name)

    if enabled and not actions and not (module and function):
        report.add(
            "E010",
            "规则 enabled=true，但既没有 actions 也没有 module/function；只会在命中后回退",
            rule=name,
        )
    if enabled and metadata.get("status") == "draft":
        report.add("W007", "enabled=true 但 metadata.status 仍是 draft", rule=name)
    if (actions or version >= 2) and not metadata.get("author"):
        report.add("W005", "缺少 metadata.author，规则作者难以追溯", rule=name)

    report.rules_total += 1
    if version >= 2:
        report.rules_v2 += 1
    else:
        report.rules_v1 += 1


# --------------------------------------------------------------------------- #
# 文件入口
# --------------------------------------------------------------------------- #


def validate_file(path: Path, *, strict: bool = False) -> Report:
    report = Report(path=str(path))
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        # UnicodeError：文件不是合法 UTF-8；与 libs/action_rule_validator 同口径报 E001。
        report.add("E001", f"读取失败：{exc}")
        return report
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        report.add("E001", f"JSON 解析失败：{exc}")
        return report

    file_version = 1
    if isinstance(parsed, list):
        rules = parsed
    elif isinstance(parsed, dict):
        version_raw = parsed.get("schema_version", 1)
        if not _is_int(version_raw) or version_raw not in {1, 2}:
            report.add("E005", "文件级 schema_version 需要 1 或 2")
        else:
            file_version = version_raw
        rules = parsed.get("rules")
        if not isinstance(rules, list):
            report.add("E001", "顶层对象缺少 rules 数组")
            return report
    else:
        report.add("E001", "顶层需要规则数组或带 rules 的对象")
        return report

    seen_names: set[str] = set()
    for index, rule in enumerate(rules, 1):
        _validate_rule(rule, index, file_version, report, seen_names)
    return report


def _render(report: Report, *, quiet: bool = False, strict: bool = False) -> str:
    if quiet:
        return f"{report.path}: {len(report.errors)} error(s), {len(report.warnings)} warning(s)"
    lines = [
        f"file: {report.path}",
        f"rules: {report.rules_total} (v1={report.rules_v1}, v2={report.rules_v2})",
    ]
    if not report.issues:
        lines.append("ok: 0 error(s), 0 warning(s)")
        return "\n".join(lines)
    lines.extend(issue.render() for issue in report.issues)
    lines.append(f"summary: {len(report.errors)} error(s), {len(report.warnings)} warning(s)")
    if strict and report.warnings:
        lines.append("strict: warning 按失败计")
    return "\n".join(lines)


def _runtime_validator() -> Any | None:
    """加载运行时权威校验器（libs.action_rule_validator）；仓库外运行返回 None。

    从本脚本向上找含 libs/action_rule_validator.py 的目录并前置到 sys.path；找不到
    就返回 None，调用方退化为「只跑本文件副本」。不启动浏览器、不读运行目录。
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "libs" / "action_rule_validator.py").is_file():
            if str(parent) not in sys.path:
                sys.path.insert(0, str(parent))
            break
    try:
        from libs import action_rule_validator as module
    except Exception:  # noqa: BLE001 - 仓库外没有 libs 属于正常情况
        return None
    return module


def _issue_signature(report: Any) -> list[tuple[str, str, str, str, str]]:
    """把报告压成可比较的 (code, severity, rule, step, message) 序列。"""
    return sorted(
        (i.code, i.severity, i.rule, i.step, i.message) for i in report.issues
    )


def compare_with_runtime(path: Path) -> tuple[bool, str]:
    """与运行时权威实现逐条比对；找不到 libs 时视为跳过（返回 True）。"""
    module = _runtime_validator()
    if module is None:
        return True, "parity: skipped（未找到 libs/action_rule_validator.py）"
    mine = validate_file(path)
    theirs = module.validate_file(path)
    left, right = _issue_signature(mine), _issue_signature(theirs)
    counts = (mine.rules_total, mine.rules_v1, mine.rules_v2)
    their_counts = (theirs.rules_total, theirs.rules_v1, theirs.rules_v2)
    if left == right and counts == their_counts:
        return True, f"parity: ok（{len(left)} 条问题与 libs 完全一致）"
    only_mine = [item for item in left if item not in right]
    only_theirs = [item for item in right if item not in left]
    header = (
        f"parity: mismatch（skill={len(left)} libs={len(right)}；"
        f"计数 {counts} vs {their_counts}）"
    )
    lines = [header]
    lines.extend(f"  only skill: {item}" for item in only_mine[:10])
    lines.extend(f"  only libs:  {item}" for item in only_theirs[:10])
    return False, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="validate_rules.py",
        description="KunKun 自动化规则静态校验（v1 + Action Rules v2）",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default="automation_rules/rules.json",
        help="规则文件路径（默认 automation_rules/rules.json）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--strict", action="store_true", help="warning 也按失败计")
    parser.add_argument("--quiet", action="store_true", help="只输出汇总行")
    parser.add_argument(
        "--parity",
        action="store_true",
        help=(
        "与运行时权威实现 libs/action_rule_validator.py 逐条比对 "
        "(code, severity, rule, step, message)（仓库外自动跳过）"
    ),
    )
    args = parser.parse_args(argv)

    target = Path(args.path).expanduser()
    if args.parity:
        ok, text = compare_with_runtime(target)
        print(text)
        return 0 if ok else 1
    report = validate_file(target, strict=args.strict)

    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        print(_render(report, quiet=args.quiet, strict=args.strict))

    if report.errors:
        return 1
    if args.strict and report.warnings:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
