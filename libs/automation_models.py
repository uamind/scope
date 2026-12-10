"""自动化热更新规则系统的共享数据模型。

本模块定义外部 JSON 规则系统与各内部模块（规则加载器、匹配器、分发器、
录制器、处理器）之间的共享契约。所有模型均为不可变值对象
(@dataclass(frozen=True))，并对外部输入保持防御式解析，绝不在坏数据上抛异常。

Action Rules v2（计划书 docs/plans/2026-11-30-kunkun-action-rules-plan.md 4.2 节）：

- AutomationRule 在保留 v1 字段的同时新增 schema_version / match / actions /
  limits / on_error / trace / variables；
- v1 的顶层 domain_patterns 与 dom_signatures 会被归一化进 match（保序去重），
  domain_patterns / dom_signatures 两个属性继续保持可读，旧代码无需改动；
- actions 非空一律按 v2 解析（即使没写 schema_version）；
- match / actions / limits / variables 的字段语义与默认值集中在
  libs/action_rule_models.py，本模块只负责承载与归一化。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from libs.action_rule_models import (
    RULE_ERROR_POLICIES,
    SCHEMA_VERSION_V1,
    SCHEMA_VERSION_V2,
    SCHEMA_VERSIONS,
    TRACE_LEVELS,
    ActionStep,
    RuleLimits,
    RuleMatch,
    as_bool,
    as_int,
    as_scalar_vars,
    as_sig_list,
    as_str,
    as_str_list,
    parse_int,
)


@dataclass(frozen=True)
class AutomationRule:
    """单条外部 JSON 规则（v1 / v2 共用）。

    前半段是 v1 兼容字段，后半段是 v2 新增字段；from_dict / __post_init__ 会把
    两套写法归一化成同一份内部表示，调用方只需要读 match / actions / limits。
    """

    name: str
    enabled: bool = True
    priority: int = 0
    domain_patterns: list[str] = field(default_factory=list)  # 匹配 hostname 的正则
    dom_signatures: list[str | dict] = field(
        default_factory=list
    )  # CSS 选择器或 {frame_locator, element_locator}
    module: str = ""  # 例如 "handlers.ecommerce_handler"
    function: str = ""  # 例如 "process"
    requires_sms: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    # ---- Action Rules v2 ------------------------------------------------- #

    schema_version: int = SCHEMA_VERSION_V1
    match: RuleMatch = field(default_factory=RuleMatch)
    actions: list[ActionStep] = field(default_factory=list)
    limits: RuleLimits = field(default_factory=RuleLimits)
    on_error: str = "fallback"
    trace: str = "summary"
    variables: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """把 v1/v2 写法归一化成同一份内部表示（frozen 对象，用 object.__setattr__）。

        - actions 容忍 dict 项与非列表输入，非法步骤丢弃（静态校验器负责报错）
        - schema_version 非法时按 actions 是否非空推导；actions 非空即 v2
        - v1 顶层 domain_patterns / dom_signatures 并入 match（保序去重）
        - match.min_score 缺省时按版本落到 1（v1）/60（v2）
        - limits / on_error / trace / variables / metadata 做类型收敛
        """
        raw_actions = self.actions if isinstance(self.actions, list) else []
        actions: list[ActionStep] = []
        for item in raw_actions:
            if isinstance(item, ActionStep):
                actions.append(item)
            elif isinstance(item, dict):
                step = ActionStep.from_dict(item)
                if step is not None:
                    actions.append(step)

        declared = parse_int(self.schema_version)
        version = (
            declared
            if declared in SCHEMA_VERSIONS
            else (SCHEMA_VERSION_V2 if actions else SCHEMA_VERSION_V1)
        )
        if version == SCHEMA_VERSION_V1 and actions:
            version = SCHEMA_VERSION_V2

        match = self.match
        if not isinstance(match, RuleMatch):
            match = RuleMatch.from_dict(match, schema_version=version)
        match = match.merge_legacy(self.domain_patterns, self.dom_signatures)
        if match.min_score is None:
            match = replace(match, min_score=match.effective_min_score(version))

        limits = (
            self.limits
            if isinstance(self.limits, RuleLimits)
            else RuleLimits.from_dict(self.limits)
        )

        object.__setattr__(self, "schema_version", version)
        object.__setattr__(self, "actions", actions)
        object.__setattr__(self, "match", match)
        object.__setattr__(self, "domain_patterns", list(match.domain_patterns))
        object.__setattr__(self, "dom_signatures", list(match.dom_signatures))
        object.__setattr__(self, "limits", limits)
        object.__setattr__(
            self,
            "on_error",
            self.on_error if self.on_error in RULE_ERROR_POLICIES else "fallback",
        )
        object.__setattr__(
            self, "trace", self.trace if self.trace in TRACE_LEVELS else "summary"
        )
        object.__setattr__(self, "variables", as_scalar_vars(self.variables))
        object.__setattr__(
            self,
            "metadata",
            dict(self.metadata) if isinstance(self.metadata, dict) else {},
        )

    @classmethod
    def from_dict(
        cls,
        data: Any,
        *,
        default_schema_version: int = SCHEMA_VERSION_V1,
    ) -> AutomationRule | None:
        """从解析后的 JSON 对象安全构建规则。

        - data 非 dict 时返回 None
        - name 缺失或空白时返回 None
        - 版本：单条 schema_version 优先，其次 default_schema_version（加载器传
          文件级版本），actions 非空强制 v2
        - domain_patterns / dom_signatures 强制转换为 list，丢弃非字符串项
        - v2 字段逐项防御式解析，坏字段回退默认值
        - 任何未预期异常都兜底返回 None，绝不向上抛

        传 default_schema_version 的是规则加载器：文件中每条规则可以省略
        schema_version，此时按文件级版本解析（计划书 4.1 节）。
        """
        if not isinstance(data, dict):
            return None

        name_raw = data.get("name")
        if not isinstance(name_raw, str) or not name_raw.strip():
            return None

        file_version = (
            default_schema_version
            if default_schema_version in SCHEMA_VERSIONS
            else SCHEMA_VERSION_V1
        )
        declared = parse_int(data.get("schema_version"))
        version = declared if declared in SCHEMA_VERSIONS else file_version

        try:
            raw_actions = data.get("actions")
            actions: list[ActionStep] = []
            if isinstance(raw_actions, list):
                for item in raw_actions:
                    step = ActionStep.from_dict(item)
                    if step is not None:
                        actions.append(step)
            if actions and version == SCHEMA_VERSION_V1:
                version = SCHEMA_VERSION_V2

            metadata_raw = data.get("metadata")
            metadata = dict(metadata_raw) if isinstance(metadata_raw, dict) else {}

            return cls(
                name=name_raw.strip(),
                enabled=as_bool(data.get("enabled"), True),
                priority=as_int(data.get("priority"), 0),
                domain_patterns=as_str_list(data.get("domain_patterns")),
                dom_signatures=as_sig_list(data.get("dom_signatures")),
                module=as_str(data.get("module"), ""),
                function=as_str(data.get("function"), ""),
                requires_sms=as_bool(data.get("requires_sms"), False),
                metadata=metadata,
                schema_version=version,
                match=RuleMatch.from_dict(
                    data.get("match"), schema_version=version
                ),
                actions=actions,
                limits=RuleLimits.from_dict(data.get("limits")),
                on_error=as_str(data.get("on_error"), "fallback"),
                trace=as_str(data.get("trace"), "summary"),
                variables=as_scalar_vars(data.get("variables")),
            )
        except Exception:  # noqa: BLE001 - 兜底：坏数据绝不向上抛
            return None

    # ---- 判定 ------------------------------------------------------------ #

    @property
    def is_actionable(self) -> bool:
        """是否可作为有效规则参与匹配。

        启用 + name 非空 + 至少一个匹配条件（域名/URL/标题/帧/正文/DOM 签名）。
        v1 与 v2 共用同一判定：v1 的 domain_patterns / dom_signatures 已在
        __post_init__ 归一化进 match。
        """
        return bool(self.enabled and self.name and self.match.has_conditions)

    @property
    def is_v2(self) -> bool:
        """是否按 v2 解析（显式 schema_version=2，或 actions 非空）。"""
        return self.schema_version >= SCHEMA_VERSION_V2

    @property
    def has_actions(self) -> bool:
        """是否配置了声明式动作序列（非空即走引擎）。"""
        return bool(self.actions)

    @property
    def has_handler(self) -> bool:
        """是否配置了 v1 handler 逃生舱（module + function 都非空）。"""
        return bool(
            str(self.module or "").strip() and str(self.function or "").strip()
        )

    @property
    def min_score(self) -> int:
        """生效的匹配门槛（v2 缺省 60，v1 缺省 1）。"""
        return self.match.effective_min_score(self.schema_version)

    @property
    def allow_dangerous(self) -> bool:
        """metadata.allow_dangerous=true 时放行危险词点击。"""
        return self.metadata.get("allow_dangerous") is True

    @property
    def allow_coordinates(self) -> bool:
        """metadata.allow_coordinates=true 时放行坐标点击。"""
        return self.metadata.get("allow_coordinates") is True

    @property
    def allow_handler(self) -> bool:
        """metadata.allow_handler=true 时放行 handler 动作。"""
        return self.metadata.get("allow_handler") is True

    @property
    def author(self) -> str:
        """metadata.author（校验器 W005 关注该字段）。"""
        return as_str(self.metadata.get("author"), "")

    @property
    def status(self) -> str:
        """metadata.status（draft/validated/rehearsed/active/deprecated）。"""
        return as_str(self.metadata.get("status"), "")

    def flat_steps(self) -> list[ActionStep]:
        """深度优先展开全部步骤（含 if/repeat 子树），用于预算与统计。"""
        collected: list[ActionStep] = []
        for step in self.actions:
            collected.extend(step.flat_steps())
        return collected


@dataclass(frozen=True)
class PageSignature:
    """白屏完成后采集的页面快照。"""

    url: str = ""
    hostname: str = ""
    title: str = ""
    matched_selectors: list[str] = field(default_factory=list)  # 命中的 dom_signatures
    top_text: str = ""  # 可见正文文本摘要（截断）
    iframe_info: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class AutomationHandlerContext:
    """传入处理器的上下文。"""

    page: Any = None  # Playwright Page，保持 Any 避免导入耦合
    rule: AutomationRule | None = None
    signature: PageSignature | None = None
    captcha_config: Any = None
    cancel_event: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AutomationHandlerResult:
    """处理器返回结果。"""

    handled: bool = False  # 处理器是否已完全解决页面
    need_ai_fallback: bool = True  # 调用方是否仍需走传统 AI 验证码/点击流程
    error: str | None = None
    detail: str = ""

    @classmethod
    def ok(cls, detail: str = "") -> AutomationHandlerResult:
        """处理完成且无需 AI 回退。"""
        return cls(handled=True, need_ai_fallback=False, error=None, detail=detail)

    @classmethod
    def fallback(
        cls, error: str | None = None, detail: str = ""
    ) -> AutomationHandlerResult:
        """未处理，交回调用方继续 AI 流程。"""
        return cls(handled=False, need_ai_fallback=True, error=error, detail=detail)

    @classmethod
    def failed(cls, error: str, detail: str = "") -> AutomationHandlerResult:
        """失败且不应再用 AI 重试（例如未配置短信 / 短信超时）。"""
        return cls(handled=False, need_ai_fallback=False, error=error, detail=detail)


@dataclass(frozen=True)
class OrderedClickPoint:
    """带顺序信息的点击坐标点。"""

    x: int
    y: int
    label: str = ""
    order: int | None = None


@dataclass(frozen=True)
class ClickSequence:
    """有序点选序列（用于验证码点选排序）。"""

    points: list[OrderedClickPoint] = field(default_factory=list)
    instruction: str = ""  # 验证码问题/指令摘要
    sequence_certain: bool = False  # 仅在顺序被确定性判定时为 True

    @property
    def ordered_points(self) -> list[OrderedClickPoint]:
        """当每个点都有非 None 整数 order 时按 order 升序返回，否则保持原始顺序。

        防御性：仅当所有点的 order 均为 int（且非 None）时才排序，避免
        混入非整数类型导致 sorted 抛 TypeError，保证绝不抛异常。
        """
        if self.points and all(isinstance(p.order, int) for p in self.points):
            return sorted(self.points, key=lambda p: p.order)  # type: ignore[arg-type, return-value]
        return list(self.points)


@dataclass(frozen=True)
class RecordedDomainArtifact:
    """描述一个录制输出文件夹。"""

    domain: str = ""
    timestamp: str = ""
    directory: str = ""  # 时间戳文件夹的绝对路径
    url: str = ""
    title: str = ""
    files: list[str] = field(default_factory=list)
