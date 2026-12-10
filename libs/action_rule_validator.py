"""Action Rules v2 静态校验器（运行时权威实现）。

对 automation_rules/*.json 做纯静态检查：不启动浏览器、不加载规则运行时、不执行
规则里的任何字符串。规则契约见 docs/plans/2026-11-30-kunkun-action-rules-plan.md
第 4 章与 .claude/skills/kunkun-action-rules/references/rule-schema.md 第 8 节。

与 skill 内脚本的关系
--------------------
.claude/skills/kunkun-action-rules/scripts/validate_rules.py 是「引擎未上线时也能
用」的单文件副本，本模块是运行时权威实现：错误码、严重级别、检查口径与消息文本
与它保持一致（E001-E010、W001-W007、W009-W011），CLI 与 skill 文档可以互换使用。
只有三处是本模块更严格，且都只在脏输入上才可见：

- 文件不是合法 UTF-8 时返回 E001，而不是抛 UnicodeDecodeError；
- 任意脏 JSON 都不抛异常：button/state/attr/on_error 等字段不是字符串时先做类型
  判断再查白名单（skill 脚本在这些位置会抛 TypeError）；
- 病态深嵌套（depth >= 16）只报一次 E007 就停止下钻，避免 RecursionError；
- validate_text 收到非 str/bytes 入参时返回 E001，而不是让 json 抛 TypeError。

另外两处刻意与模型层不同的判定，均以驱动契约为准：

- navigate.wait_until 只接受 domcontentloaded / load / networkidle
  （libs/browser_driver/contract.py 明确说明两个后端都不支持 commit，
  所以 action_rule_models.WAIT_UNTIL_VALUES 里的 commit 在校验阶段被拒绝）；
- 步骤嵌套只允许 1 层（顶层 depth=1、嵌套 depth=2，再深报 E007），与 skill 脚本
  及计划书 4.4 节「if/repeat 深度 <= 2」一致；模型层的 MAX_STEP_DEPTH=3 只是
  防御式展开上限，不代表可以通过静态校验。

调用方式
--------
    from libs.action_rule_validator import validate_file

    report = validate_file("automation_rules/rules.json")
    report.ok            # 无 error
    report.issues        # list[Issue]
    report.as_dict()     # 机器可读，键与 CLI --json 一致
    report.should_fail(strict=True)

    # 规则加载器 / 测试：校验内存里的结构，不碰文件系统
    report = validate_payload({"rules": [...]})
    report = validate_text(raw_text)
    report = validate_rule(raw_rule, file_version=2, index=3)

错误码
------
E001 读取/JSON 解析失败、顶层结构错误      E002 规则非对象/name 缺失/重名
E003 正则编译失败                        E004 未知 action
E005 必填/类型/范围错误                  E006 locator 文法错误
E007 预算/嵌套/repeat 内 navigate 超限    E008 危险动作未声明
E009 坐标/handler/环境变量未放行          E010 启用但既无 actions 也无 handler
W001 域名正则过宽      W002 target 无 fallback     W003 v1 签名含非标准 CSS
W004 有 click 无等待/断言                  W005 v2 规则缺 metadata.author
W006 签名或 step.id 重复                   W007 启用但 metadata.status 仍是 draft
W009 无任何匹配条件                        W010 未知字段
W011 role 未限定 name
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from libs.action_rule_models import (
    ACTION_ASSERT,
    ACTION_CLICK,
    ACTION_EXTRACT,
    ACTION_FILL,
    ACTION_HANDLER,
    ACTION_HOVER,
    ACTION_IF,
    ACTION_NAMES,
    ACTION_NAVIGATE,
    ACTION_PRESS,
    ACTION_REPEAT,
    ACTION_SCREENSHOT,
    ACTION_SCROLL,
    ACTION_SELECT,
    ACTION_SMS,
    ACTION_TYPE,
    ACTION_WAIT_FOR,
    ACTION_WAIT_IDLE,
    ACTION_WAIT_MS,
    CLICK_BUTTONS,
    CLICK_COUNT_RANGE,
    DEFAULT_DELAY_MS,
    DEFAULT_MIN_SCORE_V1,
    DEFAULT_MIN_SCORE_V2,
    DEFAULT_PHONE_VAR,
    DEFAULT_SMS_SAVE_AS,
    DEFAULT_SMS_TIMEOUT_S,
    DEFAULT_WAIT_QUIET_MS,
    DELAY_MS_RANGE,
    EXTRACT_ATTRS,
    LIMIT_DEFAULTS,
    LIMIT_RANGES,
    MIN_SCORE_RANGE,
    NTH_RANGE,
    PRESS_COMBO_RE,
    PRESS_KEYS,
    QUIET_MS_RANGE,
    REPEAT_TIMES_RANGE,
    RETRY_RANGE,
    RULE_ERROR_POLICIES,
    SCHEMA_VERSION_V1,
    SCHEMA_VERSION_V2,
    SCHEMA_VERSIONS,
    SMS_DURATION_MARGIN_MS,
    SMS_TIMEOUT_RANGE,
    STEP_ERROR_POLICIES,
    STEP_TIMEOUT_RANGE,
    TRACE_LEVELS,
    WAIT_AFTER_RANGE,
    WAIT_MS_RANGE,
    WAIT_STATES,
    signature_key,
)

__all__ = [
    "SEVERITY_ERROR",
    "SEVERITY_WARNING",
    "Issue",
    "ValidationReport",
    "rule_file_items",
    "rule_file_schema_version",
    "validate_file",
    "validate_payload",
    "validate_rule",
    "validate_text",
]

# --------------------------------------------------------------------------- #
# 契约常量
# --------------------------------------------------------------------------- #

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

# 支持的角色（计划书 4.5 节）；引擎内置映射，不依赖框架 class。
ROLES: frozenset[str] = frozenset(
    {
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
)

# 驱动契约支持的三档等待状态（commit 被 contract.py 明确排除）。
WAIT_UNTIL_SUPPORTED: frozenset[str] = frozenset(
    {"domcontentloaded", "load", "networkidle"}
)

# 顶层步骤 depth=1，只允许 1 层嵌套（depth=2）；再深报 E007。
MAX_VALIDATED_STEP_DEPTH = 2
# 病态深嵌套的保护阈值：超过它只报一次 E007 就停止下钻。
MAX_STEP_RECURSION = 16
# 环境变量扫描的节点上限，避免病态输入拖死进程。
MAX_SCAN_NODES = 200_000

DANGEROUS_RE = re.compile(r"(删除|注销|退出登录|解绑|提现|转账|清空|重置密码|移除|退款)")
BAD_CSS_TOKENS: tuple[str, ...] = (
    ":has-text(",
    ":visible",
    ":contains(",
    ">>",
    "javascript:",
)
CATCH_ALL_PATTERNS = frozenset({".*", "^.*$", ".+", "^.+$"})
ABSOLUTE_XPATH_RE = re.compile(r"^\s*/[a-zA-Z]")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
ENV_RE = re.compile(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}")
ROLE_LOCATOR_RE = re.compile(r"^role=([a-z]+)(?:\[name(\*)?=([\"'])(.*?)\3\])?$")

# metadata 里三个放行开关（计划书 8.1/8.2 节）。
METADATA_PERMISSION_FLAGS: tuple[str, ...] = (
    "allow_dangerous",
    "allow_coordinates",
    "allow_handler",
)

RULE_KEYS: frozenset[str] = frozenset(
    {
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
)

MATCH_KEYS: frozenset[str] = frozenset(
    {
        "domain_patterns",
        "url_patterns",
        "title_patterns",
        "frame_urls",
        "dom_signatures",
        "text_any",
        "min_score",
        "require_all_signatures",
    }
)

# 预算字段与模型层 LIMIT_DEFAULTS 同源，避免两处各写一遍。
LIMIT_KEYS: frozenset[str] = frozenset(LIMIT_DEFAULTS)

TARGET_KEYS: frozenset[str] = frozenset(
    {
        "locator",
        "fallbacks",
        "frame",
        "nth",
        "timeout_ms",
        "require_visible",
        "scroll_into_view",
    }
)
FRAME_KEYS: frozenset[str] = frozenset({"url_contains", "index"})

ASSERT_TEXT_KEYS: tuple[str, ...] = ("text_contains", "url_contains", "title_contains")
CONDITION_POSITIVE_KEYS: tuple[str, ...] = ("target", *ASSERT_TEXT_KEYS)
CONDITION_KEYS: frozenset[str] = frozenset({*CONDITION_POSITIVE_KEYS, "negate"})

# select 的三个互斥取值字段：必须放行，否则会误报 W010。
SELECT_VALUE_KEYS: tuple[str, ...] = ("option_value", "option_label", "option_index")

STEP_COMMON_KEYS: frozenset[str] = frozenset(
    {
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
)
STEP_KEYS: frozenset[str] = STEP_COMMON_KEYS | frozenset(SELECT_VALUE_KEYS)


# --------------------------------------------------------------------------- #
# 结果对象
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Issue:
    """单条校验问题；code 以 E 开头是 error，以 W 开头是 warning。"""

    code: str
    severity: str
    message: str
    rule: str = ""
    step: str = ""

    @property
    def is_error(self) -> bool:
        return self.severity == SEVERITY_ERROR

    @property
    def location(self) -> str:
        where = self.rule or "<file>"
        if self.step:
            where = f"{where}#{self.step}"
        return where

    def render(self) -> str:
        return f"  [{self.code}] {self.location}: {self.message}"

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "rule": self.rule,
            "step": self.step,
            "message": self.message,
        }


@dataclass
class ValidationReport:
    """一次校验的汇总结果（可变累加器，按 code+message+rule+step 去重）。"""

    path: str = ""
    rules_total: int = 0
    rules_v1: int = 0
    rules_v2: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [issue for issue in self.issues if issue.is_error]

    @property
    def warnings(self) -> list[Issue]:
        return [issue for issue in self.issues if not issue.is_error]

    @property
    def ok(self) -> bool:
        """是否 0 error（warning 不影响 ok）。"""
        return not self.errors

    @property
    def error_codes(self) -> list[str]:
        """出现过的 error 码，按首次出现顺序去重。"""
        codes: list[str] = []
        for issue in self.errors:
            if issue.code not in codes:
                codes.append(issue.code)
        return codes

    def add(self, code: str, message: str, *, rule: str = "", step: str = "") -> None:
        """记录一条问题；完全相同的问题只留一条。"""
        severity = SEVERITY_ERROR if code.startswith("E") else SEVERITY_WARNING
        issue = Issue(code, severity, message, rule, step)
        if issue not in self.issues:
            self.issues.append(issue)

    def should_fail(self, *, strict: bool = False) -> bool:
        """CLI 退出码判定：有 error 失败；strict 下 warning 也算失败。"""
        if self.errors:
            return True
        return bool(strict and self.warnings)

    def as_dict(self) -> dict[str, Any]:
        """机器可读报告；键与 skill 脚本 --json 输出保持一致。"""
        return {
            "file": self.path,
            "rules_total": self.rules_total,
            "rules_v1": self.rules_v1,
            "rules_v2": self.rules_v2,
            "ok": self.ok,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "issues": [issue.as_dict() for issue in self.issues],
        }

    def render(self, *, quiet: bool = False, strict: bool = False) -> str:
        """人类可读输出；与 skill 脚本同格式，便于文档互换。"""
        if quiet:
            return (
                f"{self.path}: {len(self.errors)} error(s), "
                f"{len(self.warnings)} warning(s)"
            )
        lines = [
            f"file: {self.path}",
            f"rules: {self.rules_total} (v1={self.rules_v1}, v2={self.rules_v2})",
        ]
        if not self.issues:
            lines.append("ok: 0 error(s), 0 warning(s)")
            return "\n".join(lines)
        lines.extend(issue.render() for issue in self.issues)
        lines.append(
            f"summary: {len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        )
        if strict and self.warnings:
            lines.append("strict: warning 按失败计")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 基础谓词与通用检查
# --------------------------------------------------------------------------- #


def _is_int(value: Any) -> bool:
    """JSON 整数；布尔不算整数。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    """JSON 数字；布尔不算数字。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _in_range(value: Any, bounds: tuple[int, int]) -> bool:
    """value 是否为落在闭区间内的整数。"""
    return _is_int(value) and bounds[0] <= value <= bounds[1]


def _is_member(value: Any, allowed: frozenset[str]) -> bool:
    """value 是否为白名单内的字符串（先判类型，脏输入不会抛 TypeError）。"""
    return isinstance(value, str) and value in allowed


def _check_unknown_keys(
    raw: dict[str, Any],
    allowed: frozenset[str],
    report: ValidationReport,
    *,
    rule: str,
    step: str = "",
    where: str,
) -> None:
    """未知字段报 W010（多半是拼写错误），不阻断加载。"""
    for key in raw:
        if key in allowed:
            continue
        report.add(
            "W010",
            f"{where} 含未知字段 {key!r}，可能是拼写错误；确认后忽略",
            rule=rule,
            step=step,
        )


def _check_regex(value: Any, report: ValidationReport, *, rule: str, where: str) -> None:
    """域名/URL/标题正则：非空字符串 + 可编译 + 非全匹配。"""
    if not isinstance(value, str) or not value:
        report.add("E005", f"{where} 需要非空字符串", rule=rule)
        return
    try:
        re.compile(value, re.IGNORECASE)
    except re.error as exc:
        report.add("E003", f"{where} 正则编译失败：{exc}", rule=rule)
        return
    if value.strip() in CATCH_ALL_PATTERNS:
        report.add("W001", f"{where} 使用全匹配 {value!r}，会命中所有站点", rule=rule)


def _check_css(
    value: str,
    report: ValidationReport,
    *,
    rule: str,
    step: str = "",
    where: str,
    legacy: bool = False,
) -> None:
    """CSS 选择器检查；v1 遗留签名里的非标准片段只告警（W003）。"""
    if not value.strip():
        report.add("E006", f"{where} 选择器为空", rule=rule, step=step)
        return
    for token in BAD_CSS_TOKENS:
        if token in value:
            code = "W003" if legacy else "E006"
            report.add(
                code,
                f"{where} 含非标准 CSS 片段 {token!r}；"
                "改用 text= / role=，或用标准 CSS",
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
    report: ValidationReport,
    *,
    rule: str,
    step: str = "",
    where: str = "target.locator",
) -> str:
    """校验 locator 文法，返回可用于危险词扫描的文本片段。"""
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
        _check_css(
            text[len("css=") :].strip(), report, rule=rule, step=step, where=where
        )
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
        match = ROLE_LOCATOR_RE.match(text)
        if not match:
            report.add(
                "E006",
                f"{where} role 文法错误；示例 role=button[name='登录']",
                rule=rule,
                step=step,
            )
            return ""
        role = match.group(1)
        if not _is_member(role, ROLES):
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
    # 裸字符串按 CSS 处理
    _check_css(text, report, rule=rule, step=step, where=where)
    return ""


def _check_dangerous(
    text: str,
    report: ValidationReport,
    *,
    rule: str,
    step: str,
    allow_dangerous: bool,
) -> None:
    """点击目标文本命中危险词且未放行时报 E008。"""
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
# --------------------------------------------------------------------------- #
# target / condition
# --------------------------------------------------------------------------- #


def _validate_target(
    value: Any,
    report: ValidationReport,
    *,
    rule: str,
    step: str,
    allow_dangerous: bool,
) -> None:
    """target 可以是 locator 字符串或对象（计划书 4.5 节）。"""
    if isinstance(value, str):
        text = _check_locator(value, report, rule=rule, step=step)
        _check_dangerous(
            text, report, rule=rule, step=step, allow_dangerous=allow_dangerous
        )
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

    _check_unknown_keys(value, TARGET_KEYS, report, rule=rule, step=step, where="target")

    locator = value.get("locator")
    if not isinstance(locator, str) or not locator.strip():
        report.add("E005", "target.locator 必填", rule=rule, step=step)
    else:
        text = _check_locator(locator, report, rule=rule, step=step)
        _check_dangerous(
            text, report, rule=rule, step=step, allow_dangerous=allow_dangerous
        )
        _check_dangerous(
            locator, report, rule=rule, step=step, allow_dangerous=allow_dangerous
        )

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
                report.add(
                    "E005", "target.fallbacks 含非字符串项", rule=rule, step=step
                )
                continue
            fb_text = _check_locator(
                item,
                report,
                rule=rule,
                step=step,
                where=f"target.fallbacks[{index}]",
            )
            _check_dangerous(
                fb_text, report, rule=rule, step=step, allow_dangerous=allow_dangerous
            )
            _check_dangerous(
                item, report, rule=rule, step=step, allow_dangerous=allow_dangerous
            )

    frame = value.get("frame")
    if frame is not None:
        if not isinstance(frame, dict):
            report.add("E005", "target.frame 需要对象", rule=rule, step=step)
        else:
            _check_unknown_keys(
                frame, FRAME_KEYS, report, rule=rule, step=step, where="target.frame"
            )
            has_url = isinstance(frame.get("url_contains"), str) and bool(
                str(frame.get("url_contains", "")).strip()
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
                report.add(
                    "E005", "target.frame.index 需要 >= 0", rule=rule, step=step
                )

    nth = value.get("nth", 0)
    if not _in_range(nth, NTH_RANGE):
        report.add(
            "E005",
            f"target.nth 需要 {NTH_RANGE[0]}–{NTH_RANGE[1]} 的整数",
            rule=rule,
            step=step,
        )
    timeout = value.get("timeout_ms")
    if timeout is not None and not _in_range(timeout, STEP_TIMEOUT_RANGE):
        report.add(
            "E005",
            f"target.timeout_ms 需要 {STEP_TIMEOUT_RANGE[0]}–{STEP_TIMEOUT_RANGE[1]}",
            rule=rule,
            step=step,
        )
    for key in ("require_visible", "scroll_into_view"):
        if key in value and not isinstance(value[key], bool):
            report.add("E005", f"target.{key} 需要布尔值", rule=rule, step=step)


def _validate_condition(
    value: Any,
    report: ValidationReport,
    *,
    rule: str,
    step_id: str,
    allow_dangerous: bool,
) -> None:
    """if.condition：target/text_contains/url_contains/title_contains 四选一。"""
    if not isinstance(value, dict):
        report.add("E005", "if.condition 需要对象", rule=rule, step=step_id)
        return
    _check_unknown_keys(
        value, CONDITION_KEYS, report, rule=rule, step=step_id, where="condition"
    )
    positives = [key for key in CONDITION_POSITIVE_KEYS if key in value]
    if len(positives) != 1:
        report.add(
            "E005",
            "condition 需要且只允许 target/text_contains/url_contains/"
            "title_contains 之一",
            rule=rule,
            step=step_id,
        )
        return
    if "target" in value:
        _validate_target(
            value["target"],
            report,
            rule=rule,
            step=step_id,
            allow_dangerous=allow_dangerous,
        )
    else:
        key = positives[0]
        text = value.get(key)
        if not isinstance(text, str) or not text.strip():
            report.add(
                "E005", f"condition.{key} 需要非空字符串", rule=rule, step=step_id
            )
    if "negate" in value and not isinstance(value["negate"], bool):
        report.add("E005", "condition.negate 需要布尔值", rule=rule, step=step_id)


# --------------------------------------------------------------------------- #
# 步骤校验
# --------------------------------------------------------------------------- #


@dataclass
class StepStats:
    """一条规则的步骤统计，用于预算与 W004 判定。"""

    flat: int = 0
    clicks: int = 0
    repeats: int = 0
    has_click: bool = False
    has_wait_or_assert: bool = False
    max_sms_timeout_s: int = 0
    ids: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _StepContext:
    """步骤校验的共享上下文：报告、统计与放行开关。"""

    report: ValidationReport
    stats: StepStats
    rule: str
    depth: int = 1
    in_repeat: bool = False
    allow_dangerous: bool = False
    allow_coordinates: bool = False
    allow_handler: bool = False

    def child(self, *, in_repeat: bool | None = None) -> _StepContext:
        """进入一层嵌套：深度 +1，循环标记可继承或强制为 True。"""
        return replace(
            self,
            depth=self.depth + 1,
            in_repeat=self.in_repeat if in_repeat is None else in_repeat,
        )


def _validate_required_target(
    step: dict[str, Any],
    ctx: _StepContext,
    step_id: str,
    *,
    allow_dangerous: bool,
) -> None:
    """需要 target 的动作（hover/fill/select/wait_for/extract 等）。"""
    target = step.get("target")
    if target is None:
        ctx.report.add("E005", "该动作需要 target", rule=ctx.rule, step=step_id)
        return
    _validate_target(
        target,
        ctx.report,
        rule=ctx.rule,
        step=step_id,
        allow_dangerous=allow_dangerous,
    )


def _validate_click(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    has_target = step.get("target") is not None
    has_point = step.get("point") is not None
    if has_target == has_point:
        report.add(
            "E005", "click 需要 target 或 point 其中一个", rule=rule, step=step_id
        )
    if has_target:
        _validate_required_target(
            step, ctx, step_id, allow_dangerous=ctx.allow_dangerous
        )
    if has_point:
        point = step.get("point")
        if not ctx.allow_coordinates:
            report.add(
                "E009",
                "坐标点击默认禁止；改用 locator，或在 metadata.allow_coordinates=true "
                "时使用录制坐标",
                rule=rule,
                step=step_id,
            )
        if not (
            isinstance(point, list)
            and len(point) == 2
            and all(_is_number(item) for item in point)
        ):
            report.add(
                "E005", "point 需要 [x, y] 两个数字", rule=rule, step=step_id
            )
    button = step.get("button", "left")
    if not _is_member(button, CLICK_BUTTONS):
        report.add("E005", "button 需要 left/right/middle", rule=rule, step=step_id)
    count = step.get("click_count", 1)
    if not _in_range(count, CLICK_COUNT_RANGE):
        report.add(
            "E005",
            f"click_count 需要 {CLICK_COUNT_RANGE[0]}–{CLICK_COUNT_RANGE[1]}",
            rule=rule,
            step=step_id,
        )
    if "force" in step and not isinstance(step["force"], bool):
        report.add("E005", "force 需要布尔值", rule=rule, step=step_id)
    wait_after = step.get("wait_after_ms", 0)
    if not _in_range(wait_after, WAIT_AFTER_RANGE):
        report.add(
            "E005",
            f"wait_after_ms 需要 {WAIT_AFTER_RANGE[0]}–{WAIT_AFTER_RANGE[1]}",
            rule=rule,
            step=step_id,
        )
    ctx.stats.clicks += 1
    ctx.stats.has_click = True


def _validate_hover(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    _validate_required_target(step, ctx, step_id, allow_dangerous=ctx.allow_dangerous)


def _validate_fill(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    # 填入的文本本身不是「危险动作」，危险词只在点击目标上拦截。
    _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    if not isinstance(step.get("value"), str):
        report.add("E005", "fill 需要字符串 value", rule=rule, step=step_id)
    for key in ("clear", "submit"):
        if key in step and not isinstance(step[key], bool):
            report.add("E005", f"{key} 需要布尔值", rule=rule, step=step_id)
    delay = step.get("delay_ms", DEFAULT_DELAY_MS)
    if not _in_range(delay, DELAY_MS_RANGE):
        report.add(
            "E005",
            f"delay_ms 需要 {DELAY_MS_RANGE[0]}–{DELAY_MS_RANGE[1]}",
            rule=rule,
            step=step_id,
        )


def _validate_type(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    value = step.get("value")
    if not isinstance(value, str) or not value:
        report.add("E005", "type 需要非空字符串 value", rule=rule, step=step_id)
    delay = step.get("delay_ms", DEFAULT_DELAY_MS)
    if not _in_range(delay, DELAY_MS_RANGE):
        report.add(
            "E005",
            f"delay_ms 需要 {DELAY_MS_RANGE[0]}–{DELAY_MS_RANGE[1]}",
            rule=rule,
            step=step_id,
        )


def _validate_press(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    key = step.get("key")
    allowed = isinstance(key, str) and (
        key in PRESS_KEYS or re.match(PRESS_COMBO_RE, key) is not None
    )
    if not allowed:
        ctx.report.add(
            "E005",
            "press.key 需在白名单内：Enter/Tab/Escape/方向键/Space 或 "
            "Meta+A / Control+A",
            rule=ctx.rule,
            step=step_id,
        )


def _validate_select(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    present = [key for key in SELECT_VALUE_KEYS if key in step]
    if len(present) != 1:
        report.add(
            "E005",
            "select 需要 option_value/option_label/option_index 之一",
            rule=rule,
            step=step_id,
        )
    if "option_index" in step and not _is_int(step["option_index"]):
        report.add("E005", "option_index 需要整数", rule=rule, step=step_id)


def _validate_wait_for(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    state = step.get("state", "visible")
    if not _is_member(state, WAIT_STATES):
        report.add(
            "E005", "state 需要 visible/hidden/attached", rule=rule, step=step_id
        )
    ctx.stats.has_wait_or_assert = True


def _validate_wait_ms(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    ms = step.get("ms")
    if not _in_range(ms, WAIT_MS_RANGE):
        ctx.report.add(
            "E005",
            f"wait_ms 的 ms 需要 {WAIT_MS_RANGE[0]}–{WAIT_MS_RANGE[1]}",
            rule=ctx.rule,
            step=step_id,
        )
    ctx.stats.has_wait_or_assert = True


def _validate_wait_idle(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    quiet = step.get("quiet_ms", DEFAULT_WAIT_QUIET_MS)
    if not _in_range(quiet, QUIET_MS_RANGE):
        ctx.report.add(
            "E005",
            f"quiet_ms 需要 {QUIET_MS_RANGE[0]}–{QUIET_MS_RANGE[1]}",
            rule=ctx.rule,
            step=step_id,
        )
    ctx.stats.has_wait_or_assert = True


def _validate_scroll(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    if step.get("target") is not None:
        _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    elif "dy" not in step and "dx" not in step:
        report.add("E005", "scroll 需要 target 或 dx/dy", rule=rule, step=step_id)
    for key in ("dx", "dy"):
        if key in step and not _is_number(step[key]):
            report.add("E005", f"{key} 需要数字", rule=rule, step=step_id)


def _validate_navigate(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    url = step.get("url")
    if not isinstance(url, str) or not url.strip():
        report.add("E005", "navigate 需要非空 url", rule=rule, step=step_id)
    elif "${" not in url and not url.lower().startswith(("http://", "https://")):
        report.add(
            "E005",
            "navigate.url 只允许 http/https 或变量模板",
            rule=rule,
            step=step_id,
        )
    wait_until = step.get("wait_until", "domcontentloaded")
    if not _is_member(wait_until, WAIT_UNTIL_SUPPORTED):
        report.add(
            "E005",
            "wait_until 需要 domcontentloaded/load/networkidle",
            rule=rule,
            step=step_id,
        )
    if ctx.in_repeat:
        report.add("E007", "repeat 内禁止 navigate", rule=rule, step=step_id)


def _validate_assert(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    present = [key for key in CONDITION_POSITIVE_KEYS if key in step]
    if not present:
        report.add(
            "E005",
            "assert 需要 target/text_contains/url_contains/title_contains 之一",
            rule=rule,
            step=step_id,
        )
    if "target" in step:
        _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    for key in ASSERT_TEXT_KEYS:
        if key in step and (not isinstance(step[key], str) or not step[key].strip()):
            report.add(
                "E005", f"assert.{key} 需要非空字符串", rule=rule, step=step_id
            )
    ctx.stats.has_wait_or_assert = True


def _validate_screenshot(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    name = step.get("name")
    if name is not None and (not isinstance(name, str) or not SAFE_NAME_RE.match(name)):
        ctx.report.add(
            "E005",
            "screenshot.name 需要 1–64 位安全文件名",
            rule=ctx.rule,
            step=step_id,
        )


def _validate_extract(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    _validate_required_target(step, ctx, step_id, allow_dangerous=True)
    save_as = step.get("save_as")
    if not isinstance(save_as, str) or not IDENT_RE.match(save_as):
        report.add("E005", "extract.save_as 需要合法变量名", rule=rule, step=step_id)
    attr = step.get("attr", "text")
    if not _is_member(attr, EXTRACT_ATTRS):
        report.add(
            "E005", "extract.attr 需要 text/value/href/src/html", rule=rule, step=step_id
        )


def _validate_sms(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    purpose = step.get("purpose")
    if not isinstance(purpose, str) or not purpose.strip():
        report.add("E005", "sms.purpose 需要非空字符串", rule=rule, step=step_id)
    timeout_s = step.get("timeout_s", DEFAULT_SMS_TIMEOUT_S)
    if not _in_range(timeout_s, SMS_TIMEOUT_RANGE):
        report.add(
            "E005",
            f"sms.timeout_s 需要 {SMS_TIMEOUT_RANGE[0]}–{SMS_TIMEOUT_RANGE[1]}",
            rule=rule,
            step=step_id,
        )
    elif timeout_s > ctx.stats.max_sms_timeout_s:
        ctx.stats.max_sms_timeout_s = timeout_s
    save_as = step.get("save_as", DEFAULT_SMS_SAVE_AS)
    if not isinstance(save_as, str) or not IDENT_RE.match(save_as):
        report.add("E005", "sms.save_as 需要合法变量名", rule=rule, step=step_id)
    phone_var = step.get("phone_var", DEFAULT_PHONE_VAR)
    if not isinstance(phone_var, str) or not IDENT_RE.match(phone_var):
        report.add("E005", "sms.phone_var 需要合法变量名", rule=rule, step=step_id)


def _validate_handler(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    module = step.get("module")
    function = step.get("function")
    if not isinstance(module, str) or not module.strip():
        report.add("E005", "handler.module 必填", rule=rule, step=step_id)
    if not isinstance(function, str) or not function.strip():
        report.add("E005", "handler.function 必填", rule=rule, step=step_id)
    if not ctx.allow_handler:
        report.add(
            "E009",
            "handler 动作需要 metadata.allow_handler=true，并按代码变更评审",
            rule=rule,
            step=step_id,
        )
    if "args" in step and not isinstance(step["args"], dict):
        report.add("E005", "handler.args 需要对象", rule=rule, step=step_id)


def _validate_if(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    _validate_condition(
        step.get("condition"), report, rule=rule, step_id=step_id, allow_dangerous=True
    )
    then_steps = step.get("then")
    if not isinstance(then_steps, list) or not then_steps:
        report.add("E005", "if.then 需要非空步骤数组", rule=rule, step=step_id)
    else:
        _validate_child_steps(then_steps, ctx.child(), fallback=f"{step_id}.then")
    else_steps = step.get("else", [])
    if not isinstance(else_steps, list):
        report.add("E005", "if.else 需要步骤数组", rule=rule, step=step_id)
    else:
        _validate_child_steps(else_steps, ctx.child(), fallback=f"{step_id}.else")


def _validate_repeat(step: dict[str, Any], ctx: _StepContext, step_id: str) -> None:
    report, rule = ctx.report, ctx.rule
    times = step.get("times")
    if not _in_range(times, REPEAT_TIMES_RANGE):
        report.add(
            "E005",
            f"repeat.times 需要 {REPEAT_TIMES_RANGE[0]}–{REPEAT_TIMES_RANGE[1]}",
            rule=rule,
            step=step_id,
        )
    else:
        ctx.stats.repeats += times
    child_steps = step.get("steps")
    if not isinstance(child_steps, list) or not child_steps:
        report.add("E005", "repeat.steps 需要非空步骤数组", rule=rule, step=step_id)
    else:
        _validate_child_steps(
            child_steps, ctx.child(in_repeat=True), fallback=f"{step_id}.steps"
        )


def _validate_child_steps(
    steps: list[Any],
    ctx: _StepContext,
    *,
    fallback: str,
) -> None:
    """校验容器型动作的子步骤；超过递归保护阈值时停止下钻。"""
    if ctx.depth > MAX_STEP_RECURSION:
        return
    for index, child in enumerate(steps, 1):
        _validate_step(child, ctx, fallback_id=f"{fallback}.{index}")


_STEP_VALIDATORS: dict[str, Callable[[dict[str, Any], _StepContext, str], None]] = {
    ACTION_CLICK: _validate_click,
    ACTION_HOVER: _validate_hover,
    ACTION_FILL: _validate_fill,
    ACTION_TYPE: _validate_type,
    ACTION_PRESS: _validate_press,
    ACTION_SELECT: _validate_select,
    ACTION_WAIT_FOR: _validate_wait_for,
    ACTION_WAIT_MS: _validate_wait_ms,
    ACTION_WAIT_IDLE: _validate_wait_idle,
    ACTION_SCROLL: _validate_scroll,
    ACTION_NAVIGATE: _validate_navigate,
    ACTION_ASSERT: _validate_assert,
    ACTION_SCREENSHOT: _validate_screenshot,
    ACTION_EXTRACT: _validate_extract,
    ACTION_SMS: _validate_sms,
    ACTION_HANDLER: _validate_handler,
    ACTION_IF: _validate_if,
    ACTION_REPEAT: _validate_repeat,
}


def _resolve_step_id(step: dict[str, Any], ctx: _StepContext, fallback_id: str) -> str:
    """取步骤 id；缺失用位置 id，空串报 E005，重复报 W006。"""
    step_id = step.get("id")
    if step_id is None:
        return fallback_id
    if not isinstance(step_id, str) or not step_id.strip():
        ctx.report.add(
            "E005", "step.id 需要非空字符串", rule=ctx.rule, step=fallback_id
        )
        return fallback_id
    if step_id in ctx.stats.ids:
        ctx.report.add(
            "W006", f"step.id 重复：{step_id!r}", rule=ctx.rule, step=step_id
        )
    else:
        ctx.stats.ids.add(step_id)
    return step_id


def _validate_step_common(
    step: dict[str, Any], ctx: _StepContext, step_id: str
) -> None:
    """所有步骤共有的字段检查（optional/retry/timeout_ms/on_error/label）。"""
    report, rule = ctx.report, ctx.rule
    if "optional" in step and not isinstance(step["optional"], bool):
        report.add("E005", "optional 需要布尔值", rule=rule, step=step_id)
    retry = step.get("retry", 0)
    if not _in_range(retry, RETRY_RANGE):
        report.add(
            "E005",
            f"retry 需要 {RETRY_RANGE[0]}–{RETRY_RANGE[1]} 的整数",
            rule=rule,
            step=step_id,
        )
    timeout = step.get("timeout_ms")
    if timeout is not None and not _in_range(timeout, STEP_TIMEOUT_RANGE):
        report.add(
            "E005",
            f"timeout_ms 需要 {STEP_TIMEOUT_RANGE[0]}–{STEP_TIMEOUT_RANGE[1]}",
            rule=rule,
            step=step_id,
        )
    on_error = step.get("on_error")
    if on_error is not None and not _is_member(on_error, STEP_ERROR_POLICIES):
        report.add(
            "E005", "on_error 需要 abort/skip/fallback", rule=rule, step=step_id
        )
    if "label" in step and not isinstance(step["label"], str):
        report.add("E005", "label 需要字符串", rule=rule, step=step_id)


def _validate_step(raw: Any, ctx: _StepContext, *, fallback_id: str) -> None:
    """校验单个步骤（含容器型动作的递归）。"""
    report = ctx.report
    if not isinstance(raw, dict):
        report.add("E005", "步骤需要对象", rule=ctx.rule, step=fallback_id)
        return
    action = raw.get("action")
    if not isinstance(action, str) or action not in ACTION_NAMES:
        report.add(
            "E004",
            f"未知 action {action!r}；可用：{', '.join(sorted(ACTION_NAMES))}",
            rule=ctx.rule,
            step=fallback_id,
        )
        return

    step_id = _resolve_step_id(raw, ctx, fallback_id)
    _check_unknown_keys(
        raw, STEP_KEYS, report, rule=ctx.rule, step=step_id, where=f"step {action}"
    )
    ctx.stats.flat += 1
    if ctx.depth > MAX_VALIDATED_STEP_DEPTH:
        report.add(
            "E007",
            f"嵌套深度超过 {MAX_VALIDATED_STEP_DEPTH} 层",
            rule=ctx.rule,
            step=step_id,
        )
        if ctx.depth >= MAX_STEP_RECURSION:
            # 病态深嵌套：已经报过 E007，停止下钻，避免 RecursionError。
            return
    _validate_step_common(raw, ctx, step_id)
    _STEP_VALIDATORS[action](raw, ctx, step_id)
# --------------------------------------------------------------------------- #
# 预算 / match / 变量 / 环境变量
# --------------------------------------------------------------------------- #


def _validate_limits(
    value: Any, report: ValidationReport, *, rule: str
) -> dict[str, int]:
    """limits：字段白名单 + 每项取值范围，返回生效预算。"""
    if value is None:
        return dict(LIMIT_DEFAULTS)
    if not isinstance(value, dict):
        report.add("E005", "limits 需要对象", rule=rule)
        return dict(LIMIT_DEFAULTS)
    _check_unknown_keys(value, LIMIT_KEYS, report, rule=rule, where="limits")
    result = dict(LIMIT_DEFAULTS)
    for key, (low, high) in LIMIT_RANGES.items():
        if key not in value:
            continue
        item = value[key]
        if not _is_int(item) or not low <= item <= high:
            report.add("E007", f"limits.{key} 需要 {low}–{high}", rule=rule)
            continue
        result[key] = item
    return result


def _scan_env_refs(root: Any, report: ValidationReport, *, rule: str) -> None:
    """迭代扫描所有字符串里的环境变量引用，只允许 KUNKUN_RULE_ 前缀。"""
    stack: list[tuple[Any, str]] = [(root, "rule")]
    visited = 0
    while stack:
        value, where = stack.pop()
        visited += 1
        if visited > MAX_SCAN_NODES:
            return
        if isinstance(value, dict):
            stack.extend((item, f"{where}.{key}") for key, item in value.items())
            continue
        if isinstance(value, list):
            stack.extend(
                (item, f"{where}[{index}]") for index, item in enumerate(value)
            )
            continue
        if not isinstance(value, str):
            continue
        for env_name in ENV_RE.findall(value):
            if env_name.startswith("KUNKUN_RULE_"):
                continue
            report.add(
                "E009",
                f"{where} 引用环境变量 {env_name!r}；只允许 KUNKUN_RULE_ 前缀",
                rule=rule,
            )


def _validate_variables(value: Any, report: ValidationReport, *, rule: str) -> None:
    """rule.variables：变量名合法、值必须是标量。"""
    if value is None:
        return
    if not isinstance(value, dict):
        report.add("E005", "variables 需要对象", rule=rule)
        return
    for name, item in value.items():
        if not isinstance(name, str) or not IDENT_RE.match(name):
            report.add(
                "E005", f"变量名 {name!r} 非法；需要字母/数字/下划线", rule=rule
            )
        if not isinstance(item, (str, int, float, bool)):
            report.add(
                "E005", f"变量 {name!r} 的值需要字符串/数字/布尔", rule=rule
            )


def _check_signature(
    sig: Any,
    report: ValidationReport,
    *,
    rule: str,
    index: int,
    legacy: bool,
) -> str | None:
    """校验单个 dom_signature，返回去重 key（结构非法返回 None）。"""
    where = f"dom_signatures[{index}]"
    if isinstance(sig, str):
        _check_css(sig, report, rule=rule, where=where, legacy=legacy)
        return sig
    if isinstance(sig, dict):
        frame_locator = sig.get("frame_locator")
        element_locator = sig.get("element_locator")
        if not isinstance(frame_locator, str) or not isinstance(
            element_locator, str
        ):
            report.add(
                "E005", f"{where} 需要 frame_locator + element_locator", rule=rule
            )
            return None
        _check_css(
            frame_locator,
            report,
            rule=rule,
            where=f"{where}.frame_locator",
            legacy=legacy,
        )
        _check_css(
            element_locator,
            report,
            rule=rule,
            where=f"{where}.element_locator",
            legacy=legacy,
        )
        return signature_key(
            {"frame_locator": frame_locator, "element_locator": element_locator}
        )
    report.add("E005", f"{where} 需要 CSS 字符串或 frame 对象", rule=rule)
    return None


def _validate_match(
    raw: dict[str, Any],
    report: ValidationReport,
    *,
    rule: str,
    version: int,
) -> tuple[int, int]:
    """校验 match + v1 顶层兼容字段，返回 (非空条件维度数, min_score)。"""
    match_raw = raw.get("match")
    if match_raw is None:
        match_raw = {}
    if not isinstance(match_raw, dict):
        report.add("E005", "match 需要对象", rule=rule)
        match_raw = {}
    _check_unknown_keys(match_raw, MATCH_KEYS, report, rule=rule, where="match")

    def merged(name: str) -> list[Any]:
        """match.<name> 与 v1 顶层 <name> 合并（非数组报 E005）。"""
        items: list[Any] = []
        for source, label in (
            (match_raw.get(name), f"match.{name}"),
            (raw.get(name), name),
        ):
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

    url_patterns = merged("url_patterns")
    title_patterns = merged("title_patterns")
    for name, patterns in (
        ("url_patterns", url_patterns),
        ("title_patterns", title_patterns),
    ):
        for index, pattern in enumerate(patterns):
            _check_regex(pattern, report, rule=rule, where=f"{name}[{index}]")

    frame_urls = merged("frame_urls")
    for index, item in enumerate(frame_urls):
        if not isinstance(item, str) or not item.strip():
            report.add("E005", f"frame_urls[{index}] 需要非空字符串", rule=rule)

    signatures = merged("dom_signatures")
    seen_sig: set[str] = set()
    for index, sig in enumerate(signatures):
        key = _check_signature(
            sig,
            report,
            rule=rule,
            index=index,
            legacy=version == SCHEMA_VERSION_V1,
        )
        if key is None:
            continue
        if key in seen_sig:
            report.add("W006", f"dom_signatures[{index}] 重复：{key!r}", rule=rule)
        seen_sig.add(key)

    text_any = merged("text_any")
    for index, item in enumerate(text_any):
        if not isinstance(item, str) or not item.strip():
            report.add("E005", f"text_any[{index}] 需要非空字符串", rule=rule)

    min_score_default = (
        DEFAULT_MIN_SCORE_V2 if version >= SCHEMA_VERSION_V2 else DEFAULT_MIN_SCORE_V1
    )
    min_score = match_raw.get("min_score", min_score_default)
    if not _in_range(min_score, MIN_SCORE_RANGE):
        report.add("E005", "min_score 需要 0–200 的整数", rule=rule)
        min_score = min_score_default
    require_all = match_raw.get("require_all_signatures", False)
    if not isinstance(require_all, bool):
        report.add("E005", "require_all_signatures 需要布尔值", rule=rule)

    dimensions = (
        domain_patterns,
        url_patterns,
        title_patterns,
        frame_urls,
        signatures,
        text_any,
    )
    conditions = sum(1 for items in dimensions if items)
    return conditions, int(min_score)


# --------------------------------------------------------------------------- #
# 规则级校验
# --------------------------------------------------------------------------- #


def _validate_rule(
    raw: Any,
    index: int,
    file_version: int,
    report: ValidationReport,
    seen_names: set[str],
) -> None:
    """校验一条规则；所有问题都写进 report，绝不抛异常。"""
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

    _check_unknown_keys(raw, RULE_KEYS, report, rule=name, where="rule")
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
    if not _is_int(version) or version not in SCHEMA_VERSIONS:
        report.add("E005", "schema_version 需要 1 或 2", rule=name)
        version = SCHEMA_VERSION_V1

    actions_raw = raw.get("actions")
    if "actions" in raw and not isinstance(actions_raw, list):
        report.add("E005", "actions 需要数组", rule=name)
        actions_raw = []
    actions = actions_raw or []
    if actions and version == SCHEMA_VERSION_V1:
        version = SCHEMA_VERSION_V2

    conditions, _min_score = _validate_match(raw, report, rule=name, version=version)
    if conditions == 0:
        if actions:
            report.add("E005", "配置了 actions 但没有任何匹配条件", rule=name)
        else:
            report.add("W009", "规则没有任何匹配条件，加载时会被跳过", rule=name)

    for flag in METADATA_PERMISSION_FLAGS:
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
            "metadata.allow_coordinates=true 时还需要 metadata.coordinate_source"
            "（建议 recording:<path>）",
            rule=name,
        )

    limits = _validate_limits(raw.get("limits"), report, rule=name)

    stats = StepStats()
    ctx = _StepContext(
        report=report,
        stats=stats,
        rule=name,
        allow_dangerous=allow_dangerous,
        allow_coordinates=allow_coords,
        allow_handler=allow_handler,
    )
    for step_index, step in enumerate(actions, 1):
        _validate_step(step, ctx, fallback_id=f"step{step_index}")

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
            f"repeat 总次数 {stats.repeats} 超过 "
            f"max_repeat_total={limits['max_repeat_total']}",
            rule=name,
        )
    if (
        stats.max_sms_timeout_s
        and limits["max_duration_ms"]
        < stats.max_sms_timeout_s * 1000 + SMS_DURATION_MARGIN_MS
    ):
        report.add(
            "E007",
            f"sms.timeout_s={stats.max_sms_timeout_s} 需要 max_duration_ms 至少 "
            f"{stats.max_sms_timeout_s * 1000 + SMS_DURATION_MARGIN_MS}",
            rule=name,
        )
    if stats.has_click and not stats.has_wait_or_assert:
        report.add(
            "W004",
            "规则有 click 但没有任何 wait_for/wait_idle/assert；"
            "点击后缺少成功判据",
            rule=name,
        )

    on_error = raw.get("on_error", "fallback")
    if not _is_member(on_error, RULE_ERROR_POLICIES):
        report.add("E005", "on_error 需要 fallback/abort", rule=name)
    trace = raw.get("trace", "summary")
    if not _is_member(trace, TRACE_LEVELS):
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
            "规则 enabled=true，但既没有 actions 也没有 module/function；"
            "只会在命中后回退",
            rule=name,
        )
    if enabled and metadata.get("status") == "draft":
        report.add("W007", "enabled=true 但 metadata.status 仍是 draft", rule=name)
    if (actions or version >= SCHEMA_VERSION_V2) and not metadata.get("author"):
        report.add("W005", "缺少 metadata.author，规则作者难以追溯", rule=name)

    report.rules_total += 1
    if version >= SCHEMA_VERSION_V2:
        report.rules_v2 += 1
    else:
        report.rules_v1 += 1


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


def rule_file_items(payload: Any) -> list[Any] | None:
    """从解析后的 JSON 取出规则数组；顶层结构无法识别时返回 None。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        rules = payload.get("rules")
        if isinstance(rules, list):
            return rules
    return None


def rule_file_schema_version(payload: Any) -> int:
    """文件级 schema_version；缺省或非法按 v1（非法值由校验器报 E005）。"""
    if not isinstance(payload, dict):
        return SCHEMA_VERSION_V1
    declared = payload.get("schema_version", SCHEMA_VERSION_V1)
    if _is_int(declared) and declared in SCHEMA_VERSIONS:
        return declared
    return SCHEMA_VERSION_V1


def validate_payload(payload: Any, *, path: str = "") -> ValidationReport:
    """校验已解析的 JSON 结构（规则加载器、测试、CLI 共用）。"""
    report = ValidationReport(path=path)
    if isinstance(payload, dict):
        declared = payload.get("schema_version", SCHEMA_VERSION_V1)
        if not _is_int(declared) or declared not in SCHEMA_VERSIONS:
            report.add("E005", "文件级 schema_version 需要 1 或 2")
        file_version = rule_file_schema_version(payload)
        items = rule_file_items(payload)
        if items is None:
            report.add("E001", "顶层对象缺少 rules 数组")
            return report
    elif isinstance(payload, list):
        file_version = SCHEMA_VERSION_V1
        items = payload
    else:
        report.add("E001", "顶层需要规则数组或带 rules 的对象")
        return report

    seen_names: set[str] = set()
    for index, rule in enumerate(items, 1):
        _validate_rule(rule, index, file_version, report, seen_names)
    return report


def validate_text(text: str | bytes, *, path: str = "") -> ValidationReport:
    """解析并校验规则文件文本；JSON/解码错误返回 E001，不抛异常。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        report = ValidationReport(path=path)
        report.add("E001", f"JSON 解析失败：{exc}")
        return report
    except UnicodeError as exc:
        # bytes 入参不是合法 UTF-8 时，json 在解码阶段抛 UnicodeDecodeError
        # （ValueError 的子类，不会被上面的 JSONDecodeError 捕获）。
        report = ValidationReport(path=path)
        report.add("E001", f"JSON 解析失败：字节不是合法 UTF-8（{exc}）")
        return report
    except RecursionError:
        report = ValidationReport(path=path)
        report.add("E001", "JSON 解析失败：嵌套层级过深")
        return report
    except TypeError:
        report = ValidationReport(path=path)
        report.add("E001", "JSON 解析失败：入参不是字符串或字节")
        return report
    return validate_payload(payload, path=path)


def validate_file(path: str | Path) -> ValidationReport:
    """读取并校验规则文件；读取/解码失败返回 E001。"""
    report = ValidationReport(path=str(path))
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        report.add("E001", f"读取失败：{exc}")
        return report
    return validate_text(text, path=str(path))


def validate_rule(
    raw: Any,
    *,
    file_version: int = SCHEMA_VERSION_V1,
    index: int = 1,
    path: str = "",
) -> ValidationReport:
    """校验单条规则（加载器逐条筛选、测试构造用）。"""
    report = ValidationReport(path=path)
    version = (
        file_version
        if _is_int(file_version) and file_version in SCHEMA_VERSIONS
        else SCHEMA_VERSION_V1
    )
    _validate_rule(raw, index, version, report, set())
    return report
