"""Action Rules v2 声明式规则的共享值对象。

本模块是 Action Rules v2 DSL 的唯一模型层：规则加载器、静态校验器、locator、
执行引擎、录制器与 CLI 都从这里取字段名、默认值与取值范围，避免同一份契约在
多个模块里各写一遍。

契约来源：
- 计划书 docs/plans/2026-11-30-kunkun-action-rules-plan.md 的 4.2-4.9、9.2 节；
- skill references/rule-schema.md 的 2-7 节。

设计约束（与 libs/automation_models.py 一致）：

- 全部是 dataclass(frozen=True) 值对象，构造后不再变化；
- 所有 from_dict 都是防御式解析：入参可以是任何 JSON 形态（None、str、list、
  数字、脏 dict、超深嵌套），坏字段回退默认值，绝不抛异常；
- 字段名与 JSON 键一一对应，仅 Python 关键字冲突的三处改名：
  then 变成 then_steps、else 变成 else_steps、步骤数组 steps 变成 repeat_steps，
  序列化时（as_dict）还原成原键；
- 数值型字段按 schema 声明的范围在运行时裁剪：静态校验器负责报 E005/E007，
  模型只保证引擎拿到的一定是安全值；
- 模态字段（state/on_error/attr/wait_until/button）非法值回落到安全默认，
  未知 action 则原样保留，交由校验器报 E004、引擎报 unknown_action。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields, replace
from typing import Any

__all__ = [
    # action 常量
    "ACTION_ASSERT",
    "ACTION_CLICK",
    "ACTION_EXTRACT",
    "ACTION_FILL",
    "ACTION_HANDLER",
    "ACTION_HOVER",
    "ACTION_IF",
    "ACTION_NAMES",
    "ACTION_NAVIGATE",
    "ACTION_PRESS",
    "ACTION_REPEAT",
    "ACTION_SCREENSHOT",
    "ACTION_SCROLL",
    "ACTION_SELECT",
    "ACTION_SMS",
    "ACTION_TYPE",
    "ACTION_WAIT_FOR",
    "ACTION_WAIT_IDLE",
    "ACTION_WAIT_MS",
    # 其它常量
    "CLICK_BUTTONS",
    "CLICK_COUNT_RANGE",
    "CONTAINER_ACTIONS",
    "DEFAULT_DELAY_MS",
    "DEFAULT_MIN_SCORE_V1",
    "DEFAULT_MIN_SCORE_V2",
    "DEFAULT_PHONE_VAR",
    "DEFAULT_SMS_SAVE_AS",
    "DEFAULT_SMS_TIMEOUT_S",
    "DEFAULT_STEP_TIMEOUT_MS",
    "DEFAULT_WAIT_QUIET_MS",
    "DELAY_MS_RANGE",
    "EXTRACT_ATTRS",
    "LIMIT_DEFAULTS",
    "LIMIT_RANGES",
    "MANDATORY_TARGET_ACTIONS",
    "MAX_STEP_DEPTH",
    "MIN_SCORE_RANGE",
    "NTH_RANGE",
    "PRESS_COMBO_RE",
    "PRESS_KEYS",
    "QUIET_MS_RANGE",
    "REPEAT_TIMES_RANGE",
    "RETRY_RANGE",
    "RULE_ERROR_POLICIES",
    "SCHEMA_VERSIONS",
    "SCHEMA_VERSION_V1",
    "SCHEMA_VERSION_V2",
    "SMS_DURATION_MARGIN_MS",
    "SMS_TIMEOUT_RANGE",
    "STEP_ERROR_POLICIES",
    "STEP_STATUSES",
    "STEP_STATUS_ABORTED",
    "STEP_STATUS_FAILED",
    "STEP_STATUS_OK",
    "STEP_STATUS_SKIPPED",
    "STEP_TIMEOUT_RANGE",
    "TRACE_LEVELS",
    "WAIT_AFTER_RANGE",
    "WAIT_MS_RANGE",
    "WAIT_STATES",
    "WAIT_UNTIL_VALUES",
    # 值对象
    "ActionCondition",
    "ActionFrame",
    "ActionStep",
    "ActionTarget",
    "RuleLimits",
    "RuleMatch",
    "StepResult",
    # 解析工具
    "as_bool",
    "as_int",
    "as_plain_dict",
    "as_scalar_vars",
    "as_sig_list",
    "as_str",
    "as_str_list",
    "parse_int",
    "signature_key",
]

# --------------------------------------------------------------------------- #
# schema 版本
# --------------------------------------------------------------------------- #

SCHEMA_VERSION_V1 = 1
SCHEMA_VERSION_V2 = 2
SCHEMA_VERSIONS = (SCHEMA_VERSION_V1, SCHEMA_VERSION_V2)

# --------------------------------------------------------------------------- #
# action 清单（计划书 4.4 节 / rule-schema 4.2 节）
# --------------------------------------------------------------------------- #

ACTION_CLICK = "click"
ACTION_HOVER = "hover"
ACTION_FILL = "fill"
ACTION_TYPE = "type"
ACTION_PRESS = "press"
ACTION_SELECT = "select"
ACTION_WAIT_FOR = "wait_for"
ACTION_WAIT_MS = "wait_ms"
ACTION_WAIT_IDLE = "wait_idle"
ACTION_SCROLL = "scroll"
ACTION_NAVIGATE = "navigate"
ACTION_ASSERT = "assert"
ACTION_SCREENSHOT = "screenshot"
ACTION_EXTRACT = "extract"
ACTION_SMS = "sms"
ACTION_HANDLER = "handler"
ACTION_IF = "if"
ACTION_REPEAT = "repeat"

ACTION_NAMES: frozenset[str] = frozenset(
    {
        ACTION_CLICK,
        ACTION_HOVER,
        ACTION_FILL,
        ACTION_TYPE,
        ACTION_PRESS,
        ACTION_SELECT,
        ACTION_WAIT_FOR,
        ACTION_WAIT_MS,
        ACTION_WAIT_IDLE,
        ACTION_SCROLL,
        ACTION_NAVIGATE,
        ACTION_ASSERT,
        ACTION_SCREENSHOT,
        ACTION_EXTRACT,
        ACTION_SMS,
        ACTION_HANDLER,
        ACTION_IF,
        ACTION_REPEAT,
    }
)

# 必须带 target 才能执行的动作；click/scroll/assert 允许用坐标或文本替代。
MANDATORY_TARGET_ACTIONS: frozenset[str] = frozenset(
    {
        ACTION_HOVER,
        ACTION_FILL,
        ACTION_SELECT,
        ACTION_WAIT_FOR,
        ACTION_EXTRACT,
    }
)

# 容器型动作：子树共享同一预算与变量作用域。
CONTAINER_ACTIONS: frozenset[str] = frozenset({ACTION_IF, ACTION_REPEAT})

# --------------------------------------------------------------------------- #
# 枚举与白名单
# --------------------------------------------------------------------------- #

WAIT_STATES: frozenset[str] = frozenset({"visible", "hidden", "attached"})
CLICK_BUTTONS: frozenset[str] = frozenset({"left", "right", "middle"})
EXTRACT_ATTRS: frozenset[str] = frozenset({"text", "value", "href", "src", "html"})
WAIT_UNTIL_VALUES: frozenset[str] = frozenset(
    {"domcontentloaded", "load", "networkidle", "commit"}
)
STEP_ERROR_POLICIES: frozenset[str] = frozenset({"abort", "skip", "fallback"})
RULE_ERROR_POLICIES: frozenset[str] = frozenset({"fallback", "abort"})
TRACE_LEVELS: frozenset[str] = frozenset({"off", "summary", "full"})

PRESS_KEYS: frozenset[str] = frozenset(
    {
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
)
# 组合键只允许 Meta+A / Control+A（全选，供 fill 的 clear 语义使用）。
PRESS_COMBO_RE = r"^(?:Meta|Control)\+[A-Z]$"

# --------------------------------------------------------------------------- #
# step 结果状态（计划书 5.1 / 9.2 节）
# --------------------------------------------------------------------------- #

STEP_STATUS_OK = "ok"
STEP_STATUS_FAILED = "failed"
STEP_STATUS_SKIPPED = "skipped"
STEP_STATUS_ABORTED = "aborted"
STEP_STATUSES: frozenset[str] = frozenset(
    {STEP_STATUS_OK, STEP_STATUS_FAILED, STEP_STATUS_SKIPPED, STEP_STATUS_ABORTED}
)

# --------------------------------------------------------------------------- #
# 默认值与取值域
# --------------------------------------------------------------------------- #

DEFAULT_STEP_TIMEOUT_MS = 5_000
STEP_TIMEOUT_RANGE = (100, 30_000)
RETRY_RANGE = (0, 3)
CLICK_COUNT_RANGE = (1, 2)
WAIT_AFTER_RANGE = (0, 5_000)
WAIT_MS_RANGE = (0, 10_000)
DEFAULT_WAIT_QUIET_MS = 500
QUIET_MS_RANGE = (100, 3_000)
DEFAULT_DELAY_MS = 30
DELAY_MS_RANGE = (0, 200)
DEFAULT_SMS_TIMEOUT_S = 120
SMS_TIMEOUT_RANGE = (10, 300)
DEFAULT_PHONE_VAR = "phone"
DEFAULT_SMS_SAVE_AS = "sms_code"
REPEAT_TIMES_RANGE = (1, 20)
NTH_RANGE = (0, 50)

# 嵌套深度上限：顶层步骤深度为 1，与校验器 E007（depth > 2 报错）同口径。
MAX_STEP_DEPTH = 3

# 匹配打分默认门槛：v1 只要命中即可（1），v2 建议 70、缺省 60。
DEFAULT_MIN_SCORE_V1 = 1
DEFAULT_MIN_SCORE_V2 = 60
MIN_SCORE_RANGE = (0, 200)

# sms 动作的时长下限余量（计划书 4.7 节）。
SMS_DURATION_MARGIN_MS = 30_000

LIMIT_DEFAULTS: dict[str, int] = {
    "max_steps": 30,
    "max_duration_ms": 90_000,
    "max_clicks": 50,
    "max_navigations": 3,
    "max_repeat_total": 20,
}
LIMIT_RANGES: dict[str, tuple[int, int]] = {
    "max_steps": (1, 80),
    "max_duration_ms": (1_000, 300_000),
    "max_clicks": (1, 200),
    "max_navigations": (0, 5),
    "max_repeat_total": (1, 50),
}


# --------------------------------------------------------------------------- #
# 解析工具：把任意 JSON 值收敛为契约类型，绝不抛异常
# --------------------------------------------------------------------------- #


def as_str(value: Any, default: str = "") -> str:
    """把标量收敛为字符串；None / 容器 / 布尔 / 无法转换时返回 default。"""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return default


def parse_int(value: Any) -> int | None:
    """解析 JSON 整数；布尔、无穷、非数字字符串与容器返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _clamp(value: int, minimum: int | None, maximum: int | None) -> int:
    """把整数裁剪进 [minimum, maximum]；None 表示该侧不限制。"""
    if minimum is not None and value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


def as_int(
    value: Any,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """解析整数并裁剪进给定范围；无法解析时返回 default（不裁剪默认值）。"""
    parsed = parse_int(value)
    if parsed is None:
        return default
    return _clamp(parsed, minimum, maximum)


_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


def as_bool(value: Any, default: bool = False) -> bool:
    """解析布尔值，兼容 true/false/1/0/yes/no/on/off 字符串。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUE_STRINGS:
            return True
        if token in _FALSE_STRINGS:
            return False
    return default


def as_str_list(value: Any) -> list[str]:
    """把任意输入收敛为 list[str]；非列表返回空列表，过滤非字符串项。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _as_non_empty_str_list(value: Any) -> list[str]:
    """同 as_str_list，额外丢弃空白字符串（正则/URL 片段/正文关键字用）。"""
    return [item for item in as_str_list(value) if item.strip()]


def signature_key(signature: str | dict) -> str:
    """把 dom_signatures 单项转成去重/比对用的 key。

    字符串原样返回；{frame_locator, element_locator} 拼接为
    frame_locator>>>element_locator，与历史匹配器口径一致。
    """
    if isinstance(signature, str):
        return signature
    if isinstance(signature, dict):
        frame = signature.get("frame_locator")
        element = signature.get("element_locator")
        if isinstance(frame, str) and isinstance(element, str):
            return f"{frame}>>>{element}"
    return ""


def as_sig_list(value: Any) -> list[str | dict]:
    """把任意输入收敛为 dom_signatures 列表。

    保留字符串项，以及同时含字符串 frame_locator 与 element_locator 的 dict 项
    （复制为只含这两个键的新 dict，避免外部引用穿透 frozen 语义），丢弃其余
    类型与空字符串。
    """
    if not isinstance(value, list):
        return []
    result: list[str | dict] = []
    for item in value:
        if isinstance(item, str):
            if item.strip():
                result.append(item)
            continue
        if isinstance(item, dict):
            frame = item.get("frame_locator")
            element = item.get("element_locator")
            if isinstance(frame, str) and isinstance(element, str):
                result.append({"frame_locator": frame, "element_locator": element})
    return result


def as_plain_dict(value: Any) -> dict[str, Any]:
    """把任意输入收敛为浅拷贝的 dict（键转成 str）；非 dict 返回空 dict。"""
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def as_scalar_vars(value: Any) -> dict[str, Any]:
    """把 rule.variables 收敛为 str 到 str/int/float/bool 的映射。

    非 dict 返回空 dict；丢弃空键与非标量值（dict/list/None），与 rule-schema
    第 6 节的变量契约一致。
    """
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(item, (bool, int, float, str)):
            result[key] = item
    return result


def _merge_unique(first: list[Any], second: list[Any], key: Any) -> list[Any]:
    """按 key 合并两个列表并保序去重（先出现者胜出）。"""
    merged: list[Any] = []
    seen: set[str] = set()
    for item in list(first) + list(second):
        item_key = key(item)
        if not item_key or item_key in seen:
            continue
        seen.add(item_key)
        merged.append(item)
    return merged


def _as_point(value: Any) -> tuple[float, float] | None:
    """解析 click.point：[x, y]（或 {x, y}）转成 (x, y) 浮点对。"""
    raw_x: Any
    raw_y: Any
    if isinstance(value, (list, tuple)) and len(value) == 2:
        raw_x, raw_y = value[0], value[1]
    elif isinstance(value, dict):
        raw_x, raw_y = value.get("x"), value.get("y")
    else:
        return None
    try:
        x = float(raw_x)
        y = float(raw_y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (x, y)


def _assign(data: dict[str, Any], key: str, value: Any, default: Any) -> None:
    """把与默认值不同的字段写进 dict，保持录制/合并输出精简。"""
    if value != default:
        data[key] = value


# --------------------------------------------------------------------------- #
# ActionFrame：target.frame
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActionFrame:
    """目标所在的子帧：{url_contains: ...} 或 {index: 0}。

    index 为 0 基，对应 page.frames()[1:] 的顺序；两键互斥，都缺省时
    from_dict 返回 None（表示主文档）。
    """

    url_contains: str = ""
    index: int | None = None

    @property
    def has_url(self) -> bool:
        """是否按 URL 子串选帧。"""
        return bool(self.url_contains.strip())

    @property
    def has_index(self) -> bool:
        """是否按下标选帧。"""
        return self.index is not None

    @property
    def is_empty(self) -> bool:
        """是否两个选帧条件都没有。"""
        return not (self.has_url or self.has_index)

    @property
    def label(self) -> str:
        """trace 里使用的帧标识：URL 子串，或 index:序号。"""
        if self.has_url:
            return self.url_contains
        if self.index is not None:
            return f"index:{self.index}"
        return ""

    @classmethod
    def from_dict(cls, data: Any) -> ActionFrame | None:
        """防御式解析；非 dict 或无有效条件时返回 None。"""
        if not isinstance(data, dict):
            return None
        url = as_str(data.get("url_contains"), "").strip()
        index: int | None = None
        parsed_index = parse_int(data.get("index"))
        if parsed_index is not None and parsed_index >= 0:
            index = parsed_index
        if not url and index is None:
            return None
        return cls(url_contains=url, index=index)

    def as_dict(self) -> dict[str, Any]:
        """导回 JSON 形态（只写已设置的条件）。"""
        data: dict[str, Any] = {}
        if self.has_url:
            data["url_contains"] = self.url_contains
        if self.index is not None:
            data["index"] = self.index
        return data


# --------------------------------------------------------------------------- #
# ActionTarget：locator + fallbacks + frame + 显示/滚动选项
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActionTarget:
    """元素定位目标（计划书 4.5 节、rule-schema 5.1 节）。"""

    locator: str = ""
    fallbacks: list[str] = field(default_factory=list)
    frame: ActionFrame | None = None
    nth: int = 0
    timeout_ms: int | None = None
    require_visible: bool = True
    scroll_into_view: bool = True

    @property
    def is_empty(self) -> bool:
        """是否没有首选 locator（既无法定位也没有退路）。"""
        return not self.locator.strip()

    @property
    def has_fallback(self) -> bool:
        """是否配置了至少一条备用定位。"""
        return bool(self.fallbacks)

    @property
    def locators(self) -> list[str]:
        """按优先级展开的定位串：首选在前，fallback 依次在后。"""
        ordered = [self.locator] if self.locator.strip() else []
        ordered.extend(item for item in self.fallbacks if item.strip())
        return ordered

    @property
    def frame_label(self) -> str:
        """trace 用的帧标识；主文档为空串。"""
        return self.frame.label if self.frame is not None else ""

    def timeout_with_default(self, default_ms: int = DEFAULT_STEP_TIMEOUT_MS) -> int:
        """目标级 timeout 优先，缺省回落到 default_ms。"""
        return self.timeout_ms if self.timeout_ms is not None else default_ms

    @classmethod
    def from_dict(cls, data: Any) -> ActionTarget | None:
        """解析 target。

        - None 返回 None（该步没有 target）
        - 字符串表示只有首选 locator 的简写形式
        - dict 逐字段解析；frame 无有效条件时视为主文档
        - 其它类型返回 None
        """
        if data is None:
            return None
        if isinstance(data, str):
            locator = data.strip()
            return cls(locator=locator) if locator else None
        if not isinstance(data, dict):
            return None

        timeout: int | None = None
        if data.get("timeout_ms") is not None:
            timeout = as_int(
                data.get("timeout_ms"),
                DEFAULT_STEP_TIMEOUT_MS,
                minimum=STEP_TIMEOUT_RANGE[0],
                maximum=STEP_TIMEOUT_RANGE[1],
            )

        return cls(
            locator=as_str(data.get("locator"), "").strip(),
            fallbacks=[
                item.strip()
                for item in as_str_list(data.get("fallbacks"))
                if item.strip()
            ],
            frame=ActionFrame.from_dict(data.get("frame")),
            nth=as_int(
                data.get("nth"),
                0,
                minimum=NTH_RANGE[0],
                maximum=NTH_RANGE[1],
            ),
            timeout_ms=timeout,
            require_visible=as_bool(data.get("require_visible"), True),
            scroll_into_view=as_bool(data.get("scroll_into_view"), True),
        )

    def as_dict(self) -> dict[str, Any]:
        """导回 JSON 对象形态（省略默认值）。"""
        data: dict[str, Any] = {}
        _assign(data, "locator", self.locator, "")
        _assign(data, "fallbacks", list(self.fallbacks), [])
        if self.frame is not None:
            data["frame"] = self.frame.as_dict()
        _assign(data, "nth", self.nth, 0)
        if self.timeout_ms is not None:
            data["timeout_ms"] = self.timeout_ms
        _assign(data, "require_visible", self.require_visible, True)
        _assign(data, "scroll_into_view", self.scroll_into_view, True)
        return data


# --------------------------------------------------------------------------- #
# ActionCondition：if.condition
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActionCondition:
    """if 的判定条件：target/text_contains/url_contains/title_contains 四选一。

    可加 negate（rule-schema 4.2 节）。
    """

    target: ActionTarget | None = None
    text_contains: str = ""
    url_contains: str = ""
    title_contains: str = ""
    negate: bool = False

    @property
    def kind(self) -> str:
        """条件类型：target/text_contains/url_contains/title_contains。

        未设置任何条件时返回空串。
        """
        if self.target is not None:
            return "target"
        if self.text_contains.strip():
            return "text_contains"
        if self.url_contains.strip():
            return "url_contains"
        if self.title_contains.strip():
            return "title_contains"
        return ""

    @property
    def is_empty(self) -> bool:
        """是否没有任何可判定条件。"""
        return self.kind == ""

    @property
    def text_value(self) -> str:
        """非 target 条件的匹配串（target 条件返回空串）。"""
        if self.target is not None:
            return ""
        return {
            "text_contains": self.text_contains,
            "url_contains": self.url_contains,
            "title_contains": self.title_contains,
        }.get(self.kind, "")

    @classmethod
    def from_dict(cls, data: Any) -> ActionCondition | None:
        """防御式解析；非 dict 或四类条件全缺时返回 None。"""
        if not isinstance(data, dict):
            return None
        target = ActionTarget.from_dict(data.get("target"))
        text = as_str(data.get("text_contains"), "")
        url = as_str(data.get("url_contains"), "")
        title = as_str(data.get("title_contains"), "")
        if target is None and not (text.strip() or url.strip() or title.strip()):
            return None
        return cls(
            target=target,
            text_contains=text,
            url_contains=url,
            title_contains=title,
            negate=as_bool(data.get("negate"), False),
        )

    def as_dict(self) -> dict[str, Any]:
        """导回 JSON 对象形态（省略空条件与 negate=false）。"""
        data: dict[str, Any] = {}
        if self.target is not None:
            data["target"] = self.target.as_dict()
        if self.text_contains.strip():
            data["text_contains"] = self.text_contains
        if self.url_contains.strip():
            data["url_contains"] = self.url_contains
        if self.title_contains.strip():
            data["title_contains"] = self.title_contains
        if self.negate:
            data["negate"] = True
        return data


# --------------------------------------------------------------------------- #
# ActionStep：单条声明式动作
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActionStep:
    """单条声明式动作（计划书 4.4 节、rule-schema 4.1/4.2 节）。

    then_steps / else_steps / repeat_steps 分别对应 JSON 的 then / else / steps；
    times 只对 repeat 有意义。
    """

    action: str = ""
    id: str = ""
    label: str = ""
    optional: bool = False
    retry: int = 0
    timeout_ms: int = DEFAULT_STEP_TIMEOUT_MS
    on_error: str = ""

    target: ActionTarget | None = None
    point: tuple[float, float] | None = None

    value: str = ""
    key: str = ""
    state: str = "visible"
    ms: int = 0
    quiet_ms: int = DEFAULT_WAIT_QUIET_MS
    dx: int = 0
    dy: int = 0
    url: str = ""
    wait_until: str = "domcontentloaded"
    text_contains: str = ""
    url_contains: str = ""
    title_contains: str = ""
    name: str = ""
    attr: str = "text"
    save_as: str = ""
    purpose: str = ""
    timeout_s: int = DEFAULT_SMS_TIMEOUT_S
    phone_var: str = DEFAULT_PHONE_VAR
    module: str = ""
    function: str = ""
    args: dict[str, Any] = field(default_factory=dict)

    condition: ActionCondition | None = None
    then_steps: list[ActionStep] = field(default_factory=list)
    else_steps: list[ActionStep] = field(default_factory=list)
    repeat_steps: list[ActionStep] = field(default_factory=list)
    times: int = 1

    option_value: str = ""
    option_label: str = ""
    option_index: int | None = None

    button: str = "left"
    click_count: int = 1
    force: bool = False
    wait_after_ms: int = 0
    clear: bool = True
    delay_ms: int = DEFAULT_DELAY_MS
    submit: bool = False

    # -- 常用判定 ---------------------------------------------------------- #

    @property
    def is_known_action(self) -> bool:
        """action 是否在 DSL 清单内。"""
        return self.action in ACTION_NAMES

    @property
    def is_container(self) -> bool:
        """是否为 if / repeat 这类带子树的容器步骤。"""
        return self.action in CONTAINER_ACTIONS

    @property
    def target_required(self) -> bool:
        """该动作是否必须带 target（click/scroll/assert 可用替代条件）。"""
        return self.action in MANDATORY_TARGET_ACTIONS

    @property
    def trace_id(self) -> str:
        """trace 与错误定位用的步骤标识：优先 id，否则用 action 名。"""
        return self.id or self.action

    @property
    def locator_label(self) -> str:
        """trace 用的首选 locator（无 target 时为空串）。"""
        return self.target.locator if self.target is not None else ""

    @property
    def frame_label(self) -> str:
        """trace 用的帧标识（主文档为空串）。"""
        return self.target.frame_label if self.target is not None else ""

    @property
    def resolved_save_as(self) -> str:
        """写入变量的目标名：extract/sms 缺省时补 schema 默认。"""
        if self.save_as.strip():
            return self.save_as
        return DEFAULT_SMS_SAVE_AS if self.action == ACTION_SMS else ""

    @property
    def child_steps(self) -> list[ActionStep]:
        """容器步骤的全部子步骤（then + else + steps）。"""
        return [*self.then_steps, *self.else_steps, *self.repeat_steps]

    def effective_timeout_ms(self) -> int:
        """实际轮询上限：target.timeout_ms 优先，其次步骤 timeout_ms。"""
        if self.target is not None and self.target.timeout_ms is not None:
            return self.target.timeout_ms
        return self.timeout_ms

    def flat_steps(self) -> list[ActionStep]:
        """深度优先返回自身与所有嵌套步骤（与校验器 stats.flat 同口径）。"""
        collected: list[ActionStep] = [self]
        for child in self.child_steps:
            collected.extend(child.flat_steps())
        return collected

    # -- 解析与序列化 ------------------------------------------------------ #

    @classmethod
    def from_dict(
        cls,
        data: Any,
        *,
        depth: int = 1,
        default_timeout_ms: int | None = None,
    ) -> ActionStep | None:
        """防御式解析单条步骤。

        - 非 dict（含 None/str/list/数字）返回 None，调用方丢弃该步
        - action 缺失或非字符串返回 None：没有动作名既无法执行也无法定位
        - 未知 action 原样保留：校验器报 E004，引擎据此报 unknown_action
        - 嵌套超过 MAX_STEP_DEPTH 时丢弃更深分支，避免恶意深嵌套拖垮解析
        """
        if not isinstance(data, dict):
            return None
        raw_action = data.get("action")
        if not isinstance(raw_action, str):
            return None
        action = raw_action.strip()
        if not action:
            return None

        timeout_default = default_timeout_ms or DEFAULT_STEP_TIMEOUT_MS

        on_error = as_str(data.get("on_error"), "")
        if on_error not in STEP_ERROR_POLICIES:
            on_error = ""
        state = as_str(data.get("state"), "visible")
        if state not in WAIT_STATES:
            state = "visible"
        wait_until = as_str(data.get("wait_until"), "domcontentloaded")
        if wait_until not in WAIT_UNTIL_VALUES:
            wait_until = "domcontentloaded"
        attr = as_str(data.get("attr"), "text")
        if attr not in EXTRACT_ATTRS:
            attr = "text"
        button = as_str(data.get("button"), "left")
        if button not in CLICK_BUTTONS:
            button = "left"

        option_index = parse_int(data.get("option_index"))
        if option_index is not None and option_index < 0:
            option_index = None

        if depth < MAX_STEP_DEPTH:
            child_depth = depth + 1
            then_steps = _as_steps(
                data.get("then"),
                depth=child_depth,
                default_timeout_ms=timeout_default,
            )
            else_steps = _as_steps(
                data.get("else"),
                depth=child_depth,
                default_timeout_ms=timeout_default,
            )
            repeat_steps = _as_steps(
                data.get("steps"),
                depth=child_depth,
                default_timeout_ms=timeout_default,
            )
        else:
            then_steps = []
            else_steps = []
            repeat_steps = []

        return cls(
            action=action,
            id=as_str(data.get("id"), "").strip(),
            label=as_str(data.get("label"), ""),
            optional=as_bool(data.get("optional"), False),
            retry=as_int(
                data.get("retry"),
                0,
                minimum=RETRY_RANGE[0],
                maximum=RETRY_RANGE[1],
            ),
            timeout_ms=as_int(
                data.get("timeout_ms"),
                timeout_default,
                minimum=STEP_TIMEOUT_RANGE[0],
                maximum=STEP_TIMEOUT_RANGE[1],
            ),
            on_error=on_error,
            target=ActionTarget.from_dict(data.get("target")),
            point=_as_point(data.get("point")),
            value=as_str(data.get("value"), ""),
            key=as_str(data.get("key"), ""),
            state=state,
            ms=as_int(
                data.get("ms"),
                0,
                minimum=WAIT_MS_RANGE[0],
                maximum=WAIT_MS_RANGE[1],
            ),
            quiet_ms=as_int(
                data.get("quiet_ms"),
                DEFAULT_WAIT_QUIET_MS,
                minimum=QUIET_MS_RANGE[0],
                maximum=QUIET_MS_RANGE[1],
            ),
            dx=as_int(data.get("dx"), 0),
            dy=as_int(data.get("dy"), 0),
            url=as_str(data.get("url"), "").strip(),
            wait_until=wait_until,
            text_contains=as_str(data.get("text_contains"), ""),
            url_contains=as_str(data.get("url_contains"), ""),
            title_contains=as_str(data.get("title_contains"), ""),
            name=as_str(data.get("name"), "").strip(),
            attr=attr,
            save_as=as_str(data.get("save_as"), "").strip(),
            purpose=as_str(data.get("purpose"), "").strip(),
            timeout_s=as_int(
                data.get("timeout_s"),
                DEFAULT_SMS_TIMEOUT_S,
                minimum=SMS_TIMEOUT_RANGE[0],
                maximum=SMS_TIMEOUT_RANGE[1],
            ),
            phone_var=as_str(data.get("phone_var"), DEFAULT_PHONE_VAR).strip()
            or DEFAULT_PHONE_VAR,
            module=as_str(data.get("module"), "").strip(),
            function=as_str(data.get("function"), "").strip(),
            args=as_plain_dict(data.get("args")),
            condition=ActionCondition.from_dict(data.get("condition")),
            then_steps=then_steps,
            else_steps=else_steps,
            repeat_steps=repeat_steps,
            times=as_int(
                data.get("times"),
                1,
                minimum=REPEAT_TIMES_RANGE[0],
                maximum=REPEAT_TIMES_RANGE[1],
            ),
            option_value=as_str(data.get("option_value"), ""),
            option_label=as_str(data.get("option_label"), ""),
            option_index=option_index,
            button=button,
            click_count=as_int(
                data.get("click_count"),
                1,
                minimum=CLICK_COUNT_RANGE[0],
                maximum=CLICK_COUNT_RANGE[1],
            ),
            force=as_bool(data.get("force"), False),
            wait_after_ms=as_int(
                data.get("wait_after_ms"),
                0,
                minimum=WAIT_AFTER_RANGE[0],
                maximum=WAIT_AFTER_RANGE[1],
            ),
            clear=as_bool(data.get("clear"), True),
            delay_ms=as_int(
                data.get("delay_ms"),
                DEFAULT_DELAY_MS,
                minimum=DELAY_MS_RANGE[0],
                maximum=DELAY_MS_RANGE[1],
            ),
            submit=as_bool(data.get("submit"), False),
        )

    def as_dict(self) -> dict[str, Any]:
        """导回 JSON 对象形态（省略默认值、还原 then/else/steps 键）。"""
        data: dict[str, Any] = {"action": self.action}
        _assign(data, "id", self.id, "")
        _assign(data, "label", self.label, "")
        _assign(data, "optional", self.optional, False)
        _assign(data, "retry", self.retry, 0)
        _assign(data, "timeout_ms", self.timeout_ms, DEFAULT_STEP_TIMEOUT_MS)
        _assign(data, "on_error", self.on_error, "")
        if self.target is not None:
            data["target"] = self.target.as_dict()
        if self.point is not None:
            data["point"] = [self.point[0], self.point[1]]
        _assign(data, "value", self.value, "")
        _assign(data, "key", self.key, "")
        _assign(data, "state", self.state, "visible")
        _assign(data, "ms", self.ms, 0)
        _assign(data, "quiet_ms", self.quiet_ms, DEFAULT_WAIT_QUIET_MS)
        _assign(data, "dx", self.dx, 0)
        _assign(data, "dy", self.dy, 0)
        _assign(data, "url", self.url, "")
        _assign(data, "wait_until", self.wait_until, "domcontentloaded")
        _assign(data, "text_contains", self.text_contains, "")
        _assign(data, "url_contains", self.url_contains, "")
        _assign(data, "title_contains", self.title_contains, "")
        _assign(data, "name", self.name, "")
        _assign(data, "attr", self.attr, "text")
        _assign(data, "save_as", self.save_as, "")
        _assign(data, "purpose", self.purpose, "")
        _assign(data, "timeout_s", self.timeout_s, DEFAULT_SMS_TIMEOUT_S)
        _assign(data, "phone_var", self.phone_var, DEFAULT_PHONE_VAR)
        _assign(data, "module", self.module, "")
        _assign(data, "function", self.function, "")
        _assign(data, "args", dict(self.args), {})
        if self.condition is not None:
            data["condition"] = self.condition.as_dict()
        if self.then_steps:
            data["then"] = [step.as_dict() for step in self.then_steps]
        if self.else_steps:
            data["else"] = [step.as_dict() for step in self.else_steps]
        if self.repeat_steps:
            data["steps"] = [step.as_dict() for step in self.repeat_steps]
        _assign(data, "times", self.times, 1)
        _assign(data, "option_value", self.option_value, "")
        _assign(data, "option_label", self.option_label, "")
        if self.option_index is not None:
            data["option_index"] = self.option_index
        _assign(data, "button", self.button, "left")
        _assign(data, "click_count", self.click_count, 1)
        _assign(data, "force", self.force, False)
        _assign(data, "wait_after_ms", self.wait_after_ms, 0)
        _assign(data, "clear", self.clear, True)
        _assign(data, "delay_ms", self.delay_ms, DEFAULT_DELAY_MS)
        _assign(data, "submit", self.submit, False)
        return data


def _as_steps(
    value: Any,
    *,
    depth: int,
    default_timeout_ms: int | None = None,
) -> list[ActionStep]:
    """把 JSON 数组解析成步骤列表；非列表返回空列表，逐项丢弃非法步骤。"""
    if not isinstance(value, list):
        return []
    steps: list[ActionStep] = []
    for item in value:
        step = ActionStep.from_dict(
            item, depth=depth, default_timeout_ms=default_timeout_ms
        )
        if step is not None:
            steps.append(step)
    return steps


# --------------------------------------------------------------------------- #
# RuleMatch：match 与打分门槛
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RuleMatch:
    """规则的匹配条件（计划书 4.3 节、rule-schema 3 节）。

    v1 的顶层 domain_patterns / dom_signatures 由 AutomationRule.from_dict
    归一化进来（见 merge_legacy 方法），因此匹配器只看 match 即可。
    """

    domain_patterns: list[str] = field(default_factory=list)
    url_patterns: list[str] = field(default_factory=list)
    title_patterns: list[str] = field(default_factory=list)
    frame_urls: list[str] = field(default_factory=list)
    dom_signatures: list[str | dict] = field(default_factory=list)
    text_any: list[str] = field(default_factory=list)
    min_score: int | None = None
    require_all_signatures: bool = False

    @property
    def condition_count(self) -> int:
        """非空匹配维度的个数（与校验器 conditions 同口径，用于 W009/E005）。"""
        dimensions = (
            self.domain_patterns,
            self.url_patterns,
            self.title_patterns,
            self.frame_urls,
            self.dom_signatures,
            self.text_any,
        )
        return sum(1 for items in dimensions if items)

    @property
    def has_conditions(self) -> bool:
        """是否存在至少一个匹配条件；无条件的规则加载时会被跳过。"""
        return self.condition_count > 0

    def effective_min_score(self, schema_version: int = SCHEMA_VERSION_V2) -> int:
        """返回生效门槛：显式 min_score 优先，否则 v2=60 / v1=1。"""
        if self.min_score is not None:
            return _clamp(self.min_score, *MIN_SCORE_RANGE)
        if schema_version >= SCHEMA_VERSION_V2:
            return DEFAULT_MIN_SCORE_V2
        return DEFAULT_MIN_SCORE_V1

    def merge_legacy(
        self,
        domain_patterns: Any = None,
        dom_signatures: Any = None,
    ) -> RuleMatch:
        """把 v1 顶层字段并入本对象（保序去重，先出现的胜出）。

        无 v1 字段时原样返回 self，避免无谓复制。
        """
        legacy_domains = as_str_list(domain_patterns)
        legacy_sigs = as_sig_list(dom_signatures)
        if not legacy_domains and not legacy_sigs:
            return self
        return replace(
            self,
            domain_patterns=_merge_unique(
                self.domain_patterns, legacy_domains, key=lambda item: item
            ),
            dom_signatures=_merge_unique(
                self.dom_signatures, legacy_sigs, key=signature_key
            ),
        )

    @classmethod
    def from_dict(
        cls, data: Any, *, schema_version: int = SCHEMA_VERSION_V1
    ) -> RuleMatch:
        """防御式解析 match。

        min_score 缺省或不合法时按 schema_version 落到 1（v1）/60（v2），
        保证调用方拿到的是可直接比对的整数门槛。
        """
        version = (
            schema_version if schema_version in SCHEMA_VERSIONS else SCHEMA_VERSION_V1
        )
        if not isinstance(data, dict):
            return cls(
                min_score=DEFAULT_MIN_SCORE_V2
                if version >= SCHEMA_VERSION_V2
                else DEFAULT_MIN_SCORE_V1
            )

        min_score: int | None = None
        if data.get("min_score") is not None:
            parsed = parse_int(data.get("min_score"))
            if parsed is not None:
                min_score = _clamp(parsed, *MIN_SCORE_RANGE)
        if min_score is None:
            min_score = (
                DEFAULT_MIN_SCORE_V2
                if version >= SCHEMA_VERSION_V2
                else DEFAULT_MIN_SCORE_V1
            )

        return cls(
            domain_patterns=_as_non_empty_str_list(data.get("domain_patterns")),
            url_patterns=_as_non_empty_str_list(data.get("url_patterns")),
            title_patterns=_as_non_empty_str_list(data.get("title_patterns")),
            frame_urls=_as_non_empty_str_list(data.get("frame_urls")),
            dom_signatures=as_sig_list(data.get("dom_signatures")),
            text_any=_as_non_empty_str_list(data.get("text_any")),
            min_score=min_score,
            require_all_signatures=as_bool(data.get("require_all_signatures"), False),
        )

    def as_dict(self) -> dict[str, Any]:
        """导回 JSON 形态（省略空维度与未设置的 min_score）。"""
        data: dict[str, Any] = {}
        _assign(data, "domain_patterns", list(self.domain_patterns), [])
        _assign(data, "url_patterns", list(self.url_patterns), [])
        _assign(data, "title_patterns", list(self.title_patterns), [])
        _assign(data, "frame_urls", list(self.frame_urls), [])
        _assign(
            data,
            "dom_signatures",
            [
                dict(item) if isinstance(item, dict) else item
                for item in self.dom_signatures
            ],
            [],
        )
        _assign(data, "text_any", list(self.text_any), [])
        if self.min_score is not None:
            data["min_score"] = self.min_score
        _assign(data, "require_all_signatures", self.require_all_signatures, False)
        return data


# --------------------------------------------------------------------------- #
# RuleLimits：预算
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RuleLimits:
    """规则预算（计划书 4.7 节、rule-schema 7 节）。

    from_dict 会把越界值裁剪进 LIMIT_RANGES：静态校验器负责报 E007，
    运行时只保证引擎拿到安全值。
    """

    max_steps: int = LIMIT_DEFAULTS["max_steps"]
    max_duration_ms: int = LIMIT_DEFAULTS["max_duration_ms"]
    max_clicks: int = LIMIT_DEFAULTS["max_clicks"]
    max_navigations: int = LIMIT_DEFAULTS["max_navigations"]
    max_repeat_total: int = LIMIT_DEFAULTS["max_repeat_total"]

    @classmethod
    def from_dict(cls, data: Any) -> RuleLimits:
        """防御式解析；缺字段用默认值，越界值裁剪进声明范围。"""
        if not isinstance(data, dict):
            return cls()
        return cls(
            **{
                key: as_int(
                    data.get(key),
                    LIMIT_DEFAULTS[key],
                    minimum=LIMIT_RANGES[key][0],
                    maximum=LIMIT_RANGES[key][1],
                )
                for key in LIMIT_DEFAULTS
            }
        )

    def as_dict(self) -> dict[str, int]:
        """导回 JSON 形态（全量输出，CLI/list 便于展示）。"""
        return {key: getattr(self, key) for key in LIMIT_DEFAULTS}

    @staticmethod
    def duration_floor_for_sms(timeout_s: int) -> int:
        """含 sms 动作时 max_duration_ms 的下限（计划书 4.7 节）。"""
        return max(0, timeout_s) * 1000 + SMS_DURATION_MARGIN_MS

    def satisfies_sms_budget(self, timeout_s: int) -> bool:
        """当前 max_duration_ms 是否覆盖一次短信等待。"""
        return self.max_duration_ms >= self.duration_floor_for_sms(timeout_s)


# --------------------------------------------------------------------------- #
# StepResult：单步执行结果（trace 行）
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StepResult:
    """单步执行结果，可直接转成计划书 9.2 节的 step trace 行。"""

    step_id: str = ""
    action: str = ""
    status: str = STEP_STATUS_OK
    duration_ms: int = 0
    attempts: int = 1
    locator: str = ""
    frame: str = ""
    matched_by: str = ""
    bbox: tuple[int, int, int, int] | None = None
    untrusted: bool = False
    screenshot: str = ""
    error_code: str = ""
    error: str = ""
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def is_ok(self) -> bool:
        """步骤是否成功。"""
        return self.status == STEP_STATUS_OK

    @property
    def is_failed(self) -> bool:
        """步骤是否失败或被终止。"""
        return self.status in {STEP_STATUS_FAILED, STEP_STATUS_ABORTED}

    @property
    def is_skipped(self) -> bool:
        """步骤是否被跳过（optional 或 on_error=skip）。"""
        return self.status == STEP_STATUS_SKIPPED

    @classmethod
    def for_step(cls, step: ActionStep, **overrides: Any) -> StepResult:
        """以步骤为模板构造结果；未知关键字静默忽略（防御式，不抛异常）。"""
        values: dict[str, Any] = {
            "step_id": step.id,
            "action": step.action,
            "locator": step.locator_label,
            "frame": step.frame_label,
        }
        values.update(overrides)
        allowed = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in values.items() if key in allowed})

    @classmethod
    def success(cls, step: ActionStep, **overrides: Any) -> StepResult:
        """构造成功结果。"""
        return cls.for_step(step, **{"status": STEP_STATUS_OK, **overrides})

    @classmethod
    def failure(
        cls,
        step: ActionStep,
        error_code: str = "",
        error: str = "",
        **overrides: Any,
    ) -> StepResult:
        """构造失败结果（error_code 建议用引擎的错误码常量）。"""
        return cls.for_step(
            step,
            **{
                "status": STEP_STATUS_FAILED,
                "error_code": error_code,
                "error": error,
                **overrides,
            },
        )

    @classmethod
    def skip(cls, step: ActionStep, detail: str = "", **overrides: Any) -> StepResult:
        """构造跳过结果。"""
        return cls.for_step(
            step,
            **{"status": STEP_STATUS_SKIPPED, "detail": detail, **overrides},
        )

    @classmethod
    def from_dict(cls, data: Any) -> StepResult | None:
        """从 dict 还原（trace 回放/测试用）；非 dict 返回 None。"""
        if not isinstance(data, dict):
            return None
        bbox: tuple[int, int, int, int] | None = None
        raw_bbox = data.get("bbox")
        if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
            numbers = [parse_int(item) for item in raw_bbox]
            if all(item is not None for item in numbers):
                bbox = (
                    numbers[0],
                    numbers[1],
                    numbers[2],
                    numbers[3],
                )
        status = as_str(data.get("status", data.get("result")), STEP_STATUS_OK)
        return cls(
            step_id=as_str(data.get("step_id", data.get("id")), "").strip(),
            action=as_str(data.get("action"), "").strip(),
            status=status or STEP_STATUS_OK,
            duration_ms=as_int(data.get("duration_ms"), 0, minimum=0),
            attempts=as_int(data.get("attempts"), 1, minimum=1),
            locator=as_str(data.get("locator"), ""),
            frame=as_str(data.get("frame"), ""),
            matched_by=as_str(data.get("matched_by"), ""),
            bbox=bbox,
            untrusted=as_bool(data.get("untrusted"), False),
            screenshot=as_str(data.get("screenshot"), ""),
            error_code=as_str(data.get("error_code", data.get("error")), ""),
            error=as_str(data.get("error"), ""),
            detail=as_str(data.get("detail"), ""),
            data=as_plain_dict(data.get("data")),
        )

    def to_trace_dict(self) -> dict[str, Any]:
        """输出计划书 9.2 节的 step 行（ts 由 trace 写入方补）。"""
        row: dict[str, Any] = {
            "event": "step",
            "id": self.step_id,
            "action": self.action,
            "result": self.status,
            "duration_ms": self.duration_ms,
        }
        if self.locator:
            row["locator"] = self.locator
        if self.frame:
            row["frame"] = self.frame
        if self.matched_by:
            row["matched_by"] = self.matched_by
        if self.bbox is not None:
            row["bbox"] = list(self.bbox)
        if self.untrusted:
            row["untrusted"] = True
        if self.screenshot:
            row["screenshot"] = self.screenshot
        if self.error_code:
            row["error"] = self.error_code
        elif self.error:
            row["error"] = self.error
        if self.detail:
            row["detail"] = self.detail
        if self.data:
            row["data"] = dict(self.data)
        return row

    def as_dict(self) -> dict[str, Any]:
        """输出全字段 dict（调试与测试断言用）。"""
        return {
            "step_id": self.step_id,
            "action": self.action,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "attempts": self.attempts,
            "locator": self.locator,
            "frame": self.frame,
            "matched_by": self.matched_by,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "untrusted": self.untrusted,
            "screenshot": self.screenshot,
            "error_code": self.error_code,
            "error": self.error,
            "detail": self.detail,
            "data": dict(self.data),
        }
