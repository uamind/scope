"""Action Rules v2 的声明式执行引擎（计划书 5.1 / 5.5 / 5.6 节）。

run_action_rule(context) 是唯一入口：命中 v2 规则后由分发层调用，按 actions 顺序
执行步骤，返回 AutomationHandlerResult：

- 全部成功 → ok(detail="action_rule:<name>")；
- 失败 → 按错误码与 on_error 策略返回 fallback（回到 AI 视觉流程）或 failed
  （终止，不再浪费 AI 重试）。

本轮（T4）覆盖的原语：click / hover / fill / type / press / select / wait_for /
wait_ms / wait_idle / scroll / navigate / assert / screenshot；iframe 与高级步骤
（if / repeat / extract / sms / handler）由后续任务实现，遇到时返回
unsupported_action 并按错误策略处理，不会静默跳过。

设计要点：

- 页面操作只依赖 DriverPage 契约（经 libs.action_rule_runtime 适配），本模块不
  import playwright / nodriver；
- 定位只依赖 libs.action_rule_locator（帧内 CSS 坐标），iframe 偏移通过可注入的
  offset_provider 接入，点击/输入/select 只有这一处偏移入口；
- 预算（max_steps / max_duration_ms / max_clicks / max_navigations）超限一律
  failed（计划书 4.7 节）；
- 危险词点击默认拦截（failed），坐标点击需 metadata.allow_coordinates=true；
- 变量插值支持「美元符 + 大括号」语法、双美元符字面量转义，以及 env.KUNKUN_RULE_*
  环境变量前缀；缺失变量 → variable_missing；
- trace 写 JSONL（summary 只写 start/end，full 每步一行），失败额外落
  failure-<step_id>.png；写盘失败只记日志，绝不影响规则结果；
- 每个步骤执行前检查 cancel_event，取消返回 fallback("cancelled")。
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import uuid4

from config.configs import AUTOMATION_RULES_DIR_NAME
from libs.action_rule_locator import (
    CROSS_ORIGIN_FRAME,
    FRAME_NOT_FOUND,
    LOCATE_ERROR,
    LOCATOR_NOT_FOUND,
    LocateResult,
    LocatorMatch,
    locate_target,
    target_label,
)
from libs.action_rule_models import (
    ACTION_NAMES,
    CONTAINER_ACTIONS,
    DEFAULT_PHONE_VAR,
    DEFAULT_SMS_SAVE_AS,
    PRESS_COMBO_RE,
    PRESS_KEYS,
    STEP_STATUS_OK,
    STEP_STATUS_SKIPPED,
    TRACE_LEVELS,
    WAIT_MS_RANGE,
    WAIT_STATES,
    ActionCondition,
    ActionStep,
    RuleLimits,
    StepResult,
    as_str,
)
from libs.action_rule_runtime import (
    backend_label,
    click_at,
    click_match,
    element_hit_test,
    extract_value,
    fill_focused,
    fill_match,
    focus_match,
    force_click,
    hover_js,
    hover_match,
    iframe_offset,
    page_text,
    page_title,
    press_key,
    safe_page_url,
    screenshot_to,
    scroll_by,
    select_option,
    wait_for_idle,
    wait_ms,
)
from libs.automation_dispatcher import dispatch_automation_handler
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    AutomationRule,
)
from libs.browser_driver.errors import DriverError
from libs.logtools import RUNNING_PATH, logger
from libs.sms_models import SmsCodeRequest
from libs.sms_provider import (
    SmsNotConfiguredError,
    SmsProviderError,
    get_default_sms_provider,
)

__all__ = [
    "DANGEROUS_RE",
    "ERR_ASSERT_FAILED",
    "ERR_BUDGET",
    "ERR_CANCELLED",
    "ERR_CLICK_BLOCKED",
    "ERR_COORDINATES",
    "ERR_DANGEROUS",
    "ERR_DRIVER",
    "ERR_ENGINE",
    "ERR_HANDLER_FAILED",
    "ERR_HANDLER_NOT_ALLOWED",
    "ERR_INVALID_STEP",
    "ERR_NO_ACTIONS",
    "ERR_NO_PAGE",
    "ERR_NO_RULE",
    "ERR_SCREENSHOT_FAILED",
    "ERR_SELECT_FAILED",
    "ERR_SMS_NOT_CONFIGURED",
    "ERR_SMS_PROVIDER",
    "ERR_SMS_TIMEOUT",
    "ERR_STEP",
    "ERR_TIMEOUT",
    "ERR_UNKNOWN_ACTION",
    "ERR_UNSUPPORTED_ACTION",
    "ERR_VARIABLE_MISSING",
    "FATAL_CODES",
    "RETRYABLE_CODES",
    "ActionRuleExecutor",
    "Budget",
    "HandlerPassthrough",
    "StepFailure",
    "TraceWriter",
    "VariableMissing",
    "VariableScope",
    "interpolate",
    "is_cancelled",
    "redact_variables",
    "run_action_rule",
]

# --------------------------------------------------------------------------- #
# 错误码（trace / 日志 / on_error 判定共用）
# --------------------------------------------------------------------------- #

ERR_NO_RULE: Final = "no_rule"
ERR_NO_PAGE: Final = "no_page"
ERR_NO_ACTIONS: Final = "no_actions"
ERR_CANCELLED: Final = "cancelled"
ERR_BUDGET: Final = "budget_exceeded"
ERR_UNKNOWN_ACTION: Final = "unknown_action"
ERR_UNSUPPORTED_ACTION: Final = "unsupported_action"
ERR_INVALID_STEP: Final = "invalid_step"
ERR_VARIABLE_MISSING: Final = "variable_missing"
ERR_ASSERT_FAILED: Final = "assert_failed"
ERR_TIMEOUT: Final = "timeout"
ERR_CLICK_BLOCKED: Final = "click_blocked"
ERR_SELECT_FAILED: Final = "select_failed"
ERR_SCREENSHOT_FAILED: Final = "screenshot_failed"
ERR_DANGEROUS: Final = "dangerous_action"
ERR_COORDINATES: Final = "coordinate_not_allowed"
ERR_DRIVER: Final = "driver_error"
ERR_STEP: Final = "step_error"
ERR_ENGINE: Final = "engine_error"
ERR_SMS_NOT_CONFIGURED: Final = "sms_not_configured"
ERR_SMS_PROVIDER: Final = "sms_provider_error"
ERR_SMS_TIMEOUT: Final = "sms_timeout"
ERR_HANDLER_NOT_ALLOWED: Final = "handler_not_allowed"
ERR_HANDLER_FAILED: Final = "handler_failed"

#: 预算超限与策略拦截：直接 failed，不进入 AI 回退（计划书 4.7 节）。
FATAL_CODES: Final[frozenset[str]] = frozenset(
    {ERR_BUDGET, ERR_DANGEROUS, ERR_COORDINATES, ERR_HANDLER_NOT_ALLOWED}
)
#: 只对定位/超时类失败重试（step.retry）。
RETRYABLE_CODES: Final[frozenset[str]] = frozenset(
    {LOCATOR_NOT_FOUND, LOCATE_ERROR, FRAME_NOT_FOUND, ERR_TIMEOUT, ERR_CLICK_BLOCKED}
)

#: 重试与轮询之间的等待（毫秒）。
RETRY_DELAY_MS: Final = 200
POLL_INTERVAL_MS: Final = 100
#: navigate 的 wait_until 合法值（驱动契约不支持 commit）。
NAVIGATE_WAIT_UNTIL: Final[frozenset[str]] = frozenset(
    {"domcontentloaded", "load", "networkidle"}
)
#: 断言失败时附带的正文摘要长度。
ASSERT_BODY_EXCERPT: Final = 200
#: if 条件里 target 探测的默认超时（计划书示例用 800–1000 ms）。
CONDITION_TIMEOUT_MS: Final = 800
#: trace 子目录名（RUNNING_PATH/automation_rules/traces/YYYYMMDD/）。
TRACES_DIR_NAME: Final = "traces"
#: 环境变量前缀：只允许 env.KUNKUN_RULE_*。
ENV_PREFIX: Final = "KUNKUN_RULE_"
#: 危险词：点击目标命中且未 allow_dangerous 时拦截（与校验器 E008 同一张表）。
DANGEROUS_RE: Final = re.compile(
    r"(删除|注销|退出登录|解绑|提现|转账|清空|重置密码|移除|退款)"
)
#: 变量插值：双美元符 + 大括号是字面量转义，单美元符 + 大括号是取值。
INTERP_RE: Final = re.compile(r"\$\$\{([^}]*)\}|\$\{([^}]*)\}")
#: 变量值脱敏的键名匹配（计划书 4.6 节）。
SENSITIVE_KEY_RE: Final = re.compile(
    r"(phone|mobile|code|token|password|secret|cookie)", re.IGNORECASE
)


class StepFailure(Exception):
    """单步失败：code 是稳定错误码，message 是人类可读说明。"""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        step_id: str = "",
        action: str = "",
        abort: bool = False,
    ) -> None:
        self.code = code
        self.message = message
        self.step_id = step_id
        self.action = action
        self.abort = abort
        super().__init__(f"{code}: {message}" if message else code)


class VariableMissing(Exception):
    """变量插值时引用了未定义的变量。"""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"变量缺失: {name}")


class HandlerPassthrough(Exception):
    """handler 步骤的透传信号：把 Python 处理器的 AutomationHandlerResult 原样返回。"""

    def __init__(self, result: AutomationHandlerResult) -> None:
        self.result = result
        super().__init__(f"handler passthrough handled={result.handled}")


def _safe_slug(text: Any, fallback: str = "item", limit: int = 40) -> str:
    """把任意文本收敛成安全文件名片段（保留中文，去掉路径分隔符）。"""
    cleaned = re.sub(r"[^\w.-]+", "_", str(text or ""), flags=re.UNICODE)
    cleaned = cleaned.strip("._-")
    return (cleaned or fallback)[: max(1, limit)]


def redact_variables(values: Mapping[str, Any]) -> dict[str, Any]:
    """按敏感键名脱敏变量快照（phone/mobile/code/token/password/secret/cookie）。"""
    result: dict[str, Any] = {}
    for key, value in values.items():
        result[key] = "***" if SENSITIVE_KEY_RE.search(str(key)) else value
    return result


@dataclass
class VariableScope:
    """规则级变量作用域：内置变量 + 环境变量前缀 + 规则 variables + 步骤产出。"""

    values: dict[str, Any] = field(default_factory=dict)

    def set(self, name: str, value: Any) -> None:
        """写入变量（非字符串统一转成字符串，保持插值行为一致）。"""
        self.values[str(name)] = value if isinstance(value, str) else str(value)

    def resolve(self, name: str) -> str | None:
        """解析变量名：本地变量优先，其次受限的环境变量前缀。"""
        if name in self.values:
            return str(self.values[name])
        if name.startswith("env."):
            env_name = name[len("env.") :]
            if env_name.startswith(ENV_PREFIX):
                value = os.environ.get(env_name)
                if value is not None:
                    return value
        return None

    def interpolate(self, text: str) -> str:
        """按变量语法插值；字面量转义还原；缺失变量抛 VariableMissing。"""

        def _replace(match: re.Match[str]) -> str:
            literal = match.group(1)
            if literal is not None:
                return "$" + "{" + literal + "}"
            name = (match.group(2) or "").strip()
            resolved = self.resolve(name)
            if resolved is None:
                raise VariableMissing(name)
            return resolved

        return INTERP_RE.sub(_replace, str(text))

    def snapshot(self) -> dict[str, Any]:
        """脱敏后的变量快照（trace/日志用）。"""
        return redact_variables(self.values)


def interpolate(text: str, scope: VariableScope) -> str:
    """模块级插值入口，等价 scope.interpolate(text)。"""
    return scope.interpolate(text)


# --------------------------------------------------------------------------- #
# 预算
# --------------------------------------------------------------------------- #


class Budget:
    """一条规则的执行预算：步数 / 时长 / 点击 / 导航 / 循环总次数。

    所有越界一律抛 StepFailure(budget_exceeded)：计划书 4.7 节规定预算超限直接
    failed，不进入 AI 回退。
    """

    def __init__(
        self,
        limits: RuleLimits,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.limits = limits if isinstance(limits, RuleLimits) else RuleLimits()
        self.clock = clock
        self.steps = 0
        self.clicks = 0
        self.navigations = 0
        self.repeat_total = 0
        self._started: float | None = None

    def start(self) -> None:
        """记录整条规则的起始时刻。"""
        self._started = self.clock()

    @property
    def elapsed_ms(self) -> int:
        """已消耗的墙钟毫秒数。"""
        if self._started is None:
            return 0
        return int(max(0.0, self.clock() - self._started) * 1000)

    def remaining_ms(self) -> int | None:
        """剩余时长预算；未 start 时返回 None。"""
        if self._started is None:
            return None
        return int(self.limits.max_duration_ms - self.elapsed_ms)

    def check_deadline(self) -> None:
        """时长预算检查。"""
        remaining = self.remaining_ms()
        if remaining is not None and remaining <= 0:
            raise StepFailure(
                ERR_BUDGET,
                f"整条规则超过 max_duration_ms={self.limits.max_duration_ms}",
            )

    def begin_step(self, step: ActionStep) -> None:
        """步骤开始前：检查时长并把步数计入 max_steps。"""
        self.check_deadline()
        self.steps += 1
        if self.steps > self.limits.max_steps:
            raise StepFailure(
                ERR_BUDGET,
                f"步骤数超过 max_steps={self.limits.max_steps}",
                step_id=step.trace_id,
                action=step.action,
            )

    def ensure_time(self, ms: int) -> None:
        """确认剩余时长足够等待 ms 毫秒（不足即预算超限）。"""
        self.check_deadline()
        remaining = self.remaining_ms()
        if remaining is None:
            return
        if ms > remaining:
            raise StepFailure(
                ERR_BUDGET,
                f"剩余预算 {remaining}ms 不足以等待 {ms}ms",
            )

    def register_click(self) -> None:
        """登记一次真实点击，超过 max_clicks 即预算超限。"""
        self.clicks += 1
        if self.clicks > self.limits.max_clicks:
            raise StepFailure(
                ERR_BUDGET, f"点击次数超过 max_clicks={self.limits.max_clicks}"
            )

    def register_navigation(self) -> None:
        """登记一次 navigate，超过 max_navigations 即预算超限。"""
        self.navigations += 1
        if self.navigations > self.limits.max_navigations:
            raise StepFailure(
                ERR_BUDGET,
                f"导航次数超过 max_navigations={self.limits.max_navigations}",
            )

    def register_repeat(self, times: int) -> None:
        """登记 repeat 的循环次数，累计超过 max_repeat_total 即预算超限。"""
        self.repeat_total += max(0, times)
        if self.repeat_total > self.limits.max_repeat_total:
            raise StepFailure(
                ERR_BUDGET,
                f"循环总次数超过 max_repeat_total={self.limits.max_repeat_total}",
            )


# --------------------------------------------------------------------------- #
# trace
# --------------------------------------------------------------------------- #


class TraceWriter:
    """JSONL trace 写入器：summary 只写 start/end，full 每步一行。

    文件：RUNNING_PATH/automation_rules/traces/YYYYMMDD/host-HHMMSS-rule.jsonl
    写盘失败只记日志并停止写入，绝不影响规则结果（计划书 5.5 节）。
    """

    def __init__(
        self,
        *,
        rule: str,
        mode: str = "summary",
        host: str = "",
        base_dir: Path | str | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.mode = mode if mode in TRACE_LEVELS else "summary"
        self.rule = _safe_slug(rule, "rule")
        self.host = _safe_slug(host, "unknown", limit=60)
        self.clock = clock
        self._now = datetime.now()
        self._directory = self._resolve_directory(base_dir)
        self._stem = f"{self.host}-{self._now.strftime('%H%M%S')}-{self.rule}"
        self._handle: Any = None
        self._broken = False
        self._shot_counter = 0

    def _resolve_directory(self, base_dir: Path | str | None) -> Path:
        """trace 目录：显式 base_dir 优先，否则落到运行目录下。"""
        day = self._now.strftime("%Y%m%d")
        root = (
            Path(base_dir)
            if base_dir is not None
            else Path(RUNNING_PATH) / AUTOMATION_RULES_DIR_NAME / TRACES_DIR_NAME
        )
        return root / day

    @property
    def directory(self) -> Path:
        """trace 与截图所在目录。"""
        return self._directory

    @property
    def path(self) -> Path | None:
        """trace 文件路径；mode=off 时返回 None。"""
        if self.mode == "off":
            return None
        return self._directory / f"{self._stem}.jsonl"

    def _ensure_directory(self) -> bool:
        """确保目录存在；失败只记一次日志。"""
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            return True
        except OSError as exc:
            if not self._broken:
                logger.warning(f"trace 目录创建失败 dir={self._directory} error={exc}")
                self._broken = True
            return False

    def _write(self, row: Mapping[str, Any]) -> None:
        """追加一行 JSON；任何异常都不外泄。"""
        target = self.path
        if target is None or self._broken:
            return
        if self._handle is None:
            if not self._ensure_directory():
                return
            try:
                self._handle = target.open("a", encoding="utf-8")
            except OSError as exc:
                logger.warning(f"trace 文件打开失败 path={target} error={exc}")
                self._broken = True
                return
        payload = {"ts": datetime.now().astimezone().isoformat(timespec="seconds")}
        payload.update(dict(row))
        try:
            self._handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._handle.flush()
        except (OSError, TypeError, ValueError) as exc:
            logger.warning(f"trace 写入失败 path={target} error={exc}")
            self._broken = True

    def start(
        self,
        *,
        url: str = "",
        schema_version: int = 2,
        steps: int = 0,
        last_good: bool = False,
        capabilities: Mapping[str, Any] | None = None,
    ) -> None:
        """写 start 行（summary/full 都写）；capabilities 记录后端能力矩阵。"""
        row: dict[str, Any] = {
            "event": "start",
            "rule": self.rule,
            "host": self.host,
            "url": url,
            "schema_version": schema_version,
            "steps": steps,
            "last_good": bool(last_good),
        }
        if capabilities:
            row["capabilities"] = dict(capabilities)
        self._write(row)

    def step(self, result: StepResult) -> None:
        """写 step 行（仅 full 模式）。"""
        if self.mode != "full":
            return
        row = dict(result.to_trace_dict())
        if result.data:
            row["data"] = redact_variables(result.data)
        self._write(row)

    def end(
        self,
        *,
        result: str,
        duration_ms: int = 0,
        clicks: int = 0,
        error: str | None = None,
    ) -> None:
        """写 end 行并关闭文件句柄。"""
        self._write(
            {
                "event": "end",
                "result": result,
                "duration_ms": int(duration_ms),
                "clicks": int(clicks),
                "error": error,
            }
        )
        self.close()

    def close(self) -> None:
        """关闭文件句柄（幂等）。"""
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError as exc:
                logger.debug(f"trace 文件关闭失败 error={exc}")
            finally:
                self._handle = None

    def screenshot_path(self, name: str = "") -> Path:
        """截图落盘路径：默认用 stem 加序号，显式 name 走安全文件名。"""
        self._ensure_directory()
        if name:
            return self._directory / f"{_safe_slug(name, 'shot', limit=64)}.png"
        self._shot_counter += 1
        return self._directory / f"{self._stem}-shot-{self._shot_counter}.png"

    def failure_shot_path(self, step_id: str) -> Path | None:
        """失败截图路径；mode=off 时返回 None（不落盘）。"""
        if self.mode == "off":
            return None
        self._ensure_directory()
        return self._directory / f"{self._stem}-failure-{_safe_slug(step_id, 'step', limit=32)}.png"


# --------------------------------------------------------------------------- #
# 取消检查
# --------------------------------------------------------------------------- #


def is_cancelled(context: Any) -> bool:
    """context.cancel_event 是否已置位；没有事件或读取失败都视为未取消。"""
    event = getattr(context, "cancel_event", None)
    if event is None:
        return False
    try:
        return bool(event.is_set())
    except Exception:  # noqa: BLE001 - 取消事件实现各异，读取失败按未取消处理
        return False


# --------------------------------------------------------------------------- #
# 执行器
# --------------------------------------------------------------------------- #


class ActionRuleExecutor:
    """单条 v2 规则的执行器：预算 + trace + 变量作用域 + 步骤分发。"""

    def __init__(
        self,
        rule: AutomationRule,
        page: Any,
        context: AutomationHandlerContext | None = None,
        *,
        clock: Callable[[], float] = monotonic,
        rng: Any = None,
        trace: TraceWriter | None = None,
        trace_base_dir: Path | str | None = None,
        offset_provider: Callable[[Any, str], Any] | None = None,
        logger: Any = logger,
    ) -> None:
        self._rule = rule
        self._page = page
        self._context = context
        self._clock = clock
        self._rng = rng if rng is not None else random.Random()
        self._logger = logger
        self._trace = trace
        self._trace_base_dir = trace_base_dir
        self._offset_provider = offset_provider
        self._budget = Budget(rule.limits, clock=clock)
        self._vars = VariableScope()
        # repeat 嵌套层数：>0 时 navigate 被禁止（校验器 E007 同口径）
        self._repeat_depth = 0
        self._handlers: dict[str, Callable[..., Any]] = {
            "click": self._handle_click,
            "hover": self._handle_hover,
            "fill": self._handle_fill,
            "type": self._handle_type,
            "press": self._handle_press,
            "select": self._handle_select,
            "wait_for": self._handle_wait_for,
            "wait_ms": self._handle_wait_ms,
            "wait_idle": self._handle_wait_idle,
            "scroll": self._handle_scroll,
            "navigate": self._handle_navigate,
            "assert": self._handle_assert,
            "screenshot": self._handle_screenshot,
            "if": self._handle_if,
            "repeat": self._handle_repeat,
            "extract": self._handle_extract,
            "sms": self._handle_sms,
            "handler": self._handle_handler,
        }

    # -- 入口 -------------------------------------------------------------- #

    async def run(self) -> AutomationHandlerResult:
        """执行整条规则并按错误策略映射成 AutomationHandlerResult。"""
        rule = self._rule
        trace = self._ensure_trace()
        trace.start(
            url=safe_page_url(self._page),
            schema_version=rule.schema_version,
            steps=len(rule.flat_steps()),
            last_good=bool(self._extra().get("last_good", False)),
            capabilities=self._capabilities(),
        )
        self._budget.start()
        try:
            await self._init_variables()
            await self._execute_steps(rule.actions, depth=1)
        except HandlerPassthrough as exc:
            # handler 步骤：Python 处理器结果原样透传（计划书 5.4 节）
            self._finish_trace(
                trace, result="handler", error=exc.result.error
            )
            return exc.result
        except StepFailure as exc:
            self._logger.warning(
                f"动作规则失败 rule={rule.name} code={exc.code} detail={exc.message}"
            )
            self._finish_trace(trace, result=self._trace_result(exc), error=exc.code)
            return self._result_for(exc)
        except Exception as exc:  # noqa: BLE001 - 引擎异常必须降级，不得阻断访问流程
            detail = f"{type(exc).__name__}: {exc}"
            self._logger.warning(f"动作规则执行异常 rule={rule.name} error={detail}")
            self._finish_trace(trace, result=ERR_ENGINE, error=detail)
            return AutomationHandlerResult.fallback(error=ERR_ENGINE, detail=detail)
        self._finish_trace(trace, result="ok", error=None)
        self._logger.info(
            f"动作规则完成 rule={rule.name} steps={self._budget.steps} "
            f"clicks={self._budget.clicks} duration_ms={self._budget.elapsed_ms}"
        )
        return AutomationHandlerResult.ok(detail=f"action_rule:{rule.name}")

    # -- 变量 -------------------------------------------------------------- #

    async def _init_variables(self) -> None:
        """初始化内置变量与规则级 variables（按声明顺序解析）。"""
        await self._refresh_builtins()
        self._vars.set("now", datetime.now().astimezone().isoformat(timespec="seconds"))
        run_id = as_str(self._extra().get("run_id"), "") or uuid4().hex[:12]
        self._vars.set("run_id", run_id)
        for name, raw in (self._rule.variables or {}).items():
            try:
                self._vars.set(name, self._vars.interpolate(str(raw)))
            except VariableMissing as exc:
                raise StepFailure(
                    ERR_VARIABLE_MISSING,
                    f"规则变量 {name!r} 引用了未定义变量 {exc.name!r}",
                ) from exc

    async def _refresh_builtins(self) -> None:
        """刷新 url / hostname / title 三个内置变量（导航后调用）。"""
        url = safe_page_url(self._page)
        self._vars.set("url", url)
        self._vars.set("hostname", urlsplit(url).hostname or "")
        self._vars.set("title", await page_title(self._page))

    def _i(self, text: str) -> str:
        """对单个字符串做变量插值，缺失变量映射成 variable_missing。"""
        try:
            return self._vars.interpolate(text)
        except VariableMissing as exc:
            raise StepFailure(
                ERR_VARIABLE_MISSING, f"变量缺失：{exc.name!r}"
            ) from exc

    def _interpolate_target(self, target: Any) -> Any:
        """对 target 的 locator/fallbacks 做插值（帧与其它选项原样保留）。"""
        locator = self._i(target.locator) if target.locator else ""
        fallbacks = [self._i(item) for item in target.fallbacks]
        return replace(target, locator=locator, fallbacks=fallbacks)

    # -- 步骤循环 ---------------------------------------------------------- #

    async def _execute_steps(self, steps: list[ActionStep], *, depth: int) -> None:
        """顺序执行一组步骤（顶层与 if/repeat 子树共用同一套预算与 trace）。"""
        for step in steps:
            await self._run_step(step, depth=depth)

    async def _run_step(self, step: ActionStep, *, depth: int = 1) -> None:
        """执行单个步骤：深度检查 → 取消检查 → 预算 → 重试 → 错误策略 → trace。"""
        if depth > 2:
            raise StepFailure(
                ERR_INVALID_STEP,
                f"步骤嵌套深度 {depth} 超过 2 层（校验器 E007）",
                step_id=step.trace_id,
                action=step.action,
            )
        step_id = step.trace_id
        if self._is_cancelled():
            raise StepFailure(
                ERR_CANCELLED,
                "取消事件已触发",
                step_id=step_id,
                action=step.action,
            )
        self._budget.begin_step(step)
        started = self._clock()
        outcome: StepResult | None = None
        failure: StepFailure | None = None
        attempts = 0
        while True:
            attempts += 1
            try:
                outcome = await self._dispatch(step, depth)
            except HandlerPassthrough:
                raise
            except StepFailure as exc:
                failure = exc
                if (
                    exc.code == ERR_CANCELLED
                    or attempts > max(0, step.retry)
                    or exc.code not in RETRYABLE_CODES
                ):
                    break
                await self._page.wait(RETRY_DELAY_MS)
                continue
            failure = None
            break

        duration_ms = int(max(0.0, self._clock() - started) * 1000)
        if failure is None:
            self._trace_step(
                self._decorate(outcome, step, duration_ms=duration_ms, attempts=attempts)
            )
            return

        result = StepResult.failure(
            step,
            failure.code,
            failure.message,
            duration_ms=duration_ms,
            attempts=attempts,
        )
        shot = await self._capture_failure(step)
        if shot:
            result = replace(result, screenshot=shot)
        if step.optional or step.on_error == "skip":
            skipped = replace(
                result,
                status=STEP_STATUS_SKIPPED,
                detail=failure.message or failure.code,
            )
            self._trace_step(skipped)
            return
        self._trace_step(result)
        raise StepFailure(
            failure.code,
            failure.message,
            step_id=step_id,
            action=step.action,
            abort=step.on_error == "abort" or failure.abort,
        ) from failure

    async def _dispatch(self, step: ActionStep, depth: int = 1) -> StepResult | None:
        """把步骤交给对应处理器，并把驱动异常统一转成 StepFailure。

        容器步骤（if/repeat）额外拿到当前深度，用于子步骤的嵌套上限检查。
        """
        handler = self._handlers.get(step.action)
        if handler is None:
            if step.action in ACTION_NAMES:
                raise StepFailure(
                    ERR_UNSUPPORTED_ACTION,
                    f"动作 {step.action!r} 由后续高级步骤任务实现",
                    step_id=step.trace_id,
                    action=step.action,
                )
            raise StepFailure(
                ERR_UNKNOWN_ACTION,
                f"未知动作 {step.action!r}",
                step_id=step.trace_id,
                action=step.action,
            )
        try:
            if step.action in CONTAINER_ACTIONS:
                return await handler(step, depth=depth)
            return await handler(step)
        except (StepFailure, HandlerPassthrough):
            raise
        except DriverError as exc:
            raise StepFailure(
                ERR_DRIVER, str(exc), step_id=step.trace_id, action=step.action
            ) from exc
        except Exception as exc:
            # 单步异常统一转成 step_error，交给 on_error 策略
            raise StepFailure(
                ERR_STEP,
                f"{type(exc).__name__}: {exc}",
                step_id=step.trace_id,
                action=step.action,
            ) from exc

    def _decorate(
        self,
        outcome: StepResult | None,
        step: ActionStep,
        *,
        duration_ms: int,
        attempts: int,
    ) -> StepResult:
        """补齐时长/重试次数等公共字段。"""
        base = outcome if outcome is not None else StepResult.for_step(step)
        return replace(
            base,
            step_id=step.id or base.step_id,
            action=step.action,
            status=STEP_STATUS_OK,
            duration_ms=duration_ms,
            attempts=attempts,
        )

    # -- trace / 错误策略 -------------------------------------------------- #

    def _ensure_trace(self) -> TraceWriter:
        """惰性创建 trace 写入器（复用显式注入的实例便于测试）。"""
        if self._trace is None:
            self._trace = TraceWriter(
                rule=self._rule.name,
                mode=self._rule.trace,
                host=urlsplit(safe_page_url(self._page)).hostname or "",
                base_dir=self._trace_base_dir,
                clock=self._clock,
            )
        return self._trace

    def _trace_step(self, result: StepResult) -> None:
        """写 step 行（非 full 模式由 TraceWriter 自行忽略）。"""
        if self._trace is not None:
            self._trace.step(result)

    def _finish_trace(self, trace: TraceWriter, *, result: str, error: str | None) -> None:
        """写 end 行（失败码进 result 与 error）。"""
        trace.end(
            result=result,
            duration_ms=self._budget.elapsed_ms,
            clicks=self._budget.clicks,
            error=error,
        )

    async def _capture_failure(self, step: ActionStep) -> str:
        """失败截图：写进 trace 目录，失败只记日志（绝不影响错误策略）。"""
        trace = self._trace
        if trace is None:
            return ""
        path = trace.failure_shot_path(step.trace_id)
        if path is None:
            return ""
        try:
            await screenshot_to(self._page, str(path))
        except Exception as exc:  # noqa: BLE001 - 截图失败不得掩盖原始失败
            self._logger.warning(f"失败截图落盘失败 step={step.trace_id} error={exc}")
            return ""
        return str(path)

    def _trace_result(self, exc: StepFailure) -> str:
        """trace end 行的 result 标签：ok / failed / fallback / cancelled。"""
        if exc.code == ERR_CANCELLED:
            return "cancelled"
        if exc.abort or exc.code in FATAL_CODES or self._rule.on_error == "abort":
            return "failed"
        return "fallback"

    def _result_for(self, exc: StepFailure) -> AutomationHandlerResult:
        """按错误码与 on_error 映射最终结果。"""
        detail = f"{exc.code}: {exc.message}" if exc.message else exc.code
        if exc.code == ERR_CANCELLED:
            return AutomationHandlerResult.fallback(
                error=ERR_CANCELLED, detail=detail
            )
        if exc.abort or exc.code in FATAL_CODES or self._rule.on_error == "abort":
            return AutomationHandlerResult.failed(error=exc.code, detail=detail)
        return AutomationHandlerResult.fallback(error=exc.code, detail=detail)

    # -- 通用工具 ---------------------------------------------------------- #

    def _extra(self) -> Mapping[str, Any]:
        """context.extra 的安全视图。"""
        extra = getattr(self._context, "extra", None)
        return extra if isinstance(extra, Mapping) else {}

    def _capabilities(self) -> dict[str, Any]:
        """trace 能力矩阵：后端、同源/跨域帧、影子 DOM、坐标与逃生舱开关。"""
        backend = backend_label(self._page)
        if backend == "nodriver":
            cross_origin = "no"
        elif backend == "playwright":
            cross_origin = "yes"
        else:
            cross_origin = "unknown"
        return {
            "backend": backend,
            "same_origin_frame": "yes",
            "cross_origin_frame": cross_origin,
            "in_frame_js_click": "yes",
            "shadow_dom": "yes",
            "coordinates": self._rule.allow_coordinates,
            "handler": self._rule.allow_handler,
        }

    def _degraded(self, kind: str) -> dict[str, Any]:
        """降级标记：写进 trace step 行的 data，说明走了帧内 JS 兜底。"""
        return {"degraded": kind, "offset": "missing"}

    def _is_cancelled(self) -> bool:
        """当前执行是否已被取消。"""
        return is_cancelled(self._context)

    async def _locate(
        self,
        step: ActionStep,
        *,
        target: Any = None,
        timeout_ms: int | None = None,
    ) -> LocateResult:
        """按步骤 target 定位，失败抛 StepFailure（错误码沿用 locator）。"""
        raw_target = target if target is not None else step.target
        if raw_target is None:
            raise StepFailure(
                ERR_INVALID_STEP,
                f"{step.action} 需要 target",
                step_id=step.trace_id,
                action=step.action,
            )
        resolved = self._interpolate_target(raw_target)
        if not resolved.locators:
            raise StepFailure(
                ERR_INVALID_STEP,
                f"{step.action} 的 target 没有可用 locator",
                step_id=step.trace_id,
                action=step.action,
            )
        timeout = timeout_ms if timeout_ms is not None else step.effective_timeout_ms()
        result = await locate_target(
            self._page, resolved, timeout_ms=max(1, int(timeout))
        )
        if not result.ok:
            raise StepFailure(
                result.error_code or LOCATOR_NOT_FOUND,
                result.detail or f"定位失败: {target_label(resolved)}",
                step_id=step.trace_id,
                action=step.action,
            )
        return result

    async def _offset_for(
        self, result: LocateResult
    ) -> tuple[float, float] | None:
        """iframe 点击偏移。

        - 主文档固定 (0, 0)；
        - 子帧默认走 runtime.iframe_offset（同源 contentDocument 下钻、跨域按 src 匹配），
          也可由 context.extra["offset_provider"](frame, frame_label) 覆盖；
        - 返回 None 表示偏移不可用，调用方降级为帧内 JS 点击/聚焦（trace untrusted）。
        """
        if result.frame is None or not result.frame_label:
            return (0.0, 0.0)
        if self._offset_provider is not None:
            try:
                offset = await self._offset_provider(result.frame, result.frame_label)
            except Exception as exc:
                # 偏移解析失败按步骤错误处理（不静默吞掉）
                raise StepFailure(
                    ERR_STEP, f"iframe 偏移解析失败：{exc}"
                ) from exc
        else:
            offset = await iframe_offset(self._page, result.frame_label)
        if offset is None:
            return None
        if not isinstance(offset, (tuple, list)) or len(offset) != 2:
            return None
        try:
            return (float(offset[0]), float(offset[1]))
        except (TypeError, ValueError):
            return None

    def _dangerous_hit(self, step: ActionStep, match: LocatorMatch | None) -> str:
        """点击目标是否命中危险词（未 allow_dangerous 时返回命中词）。"""
        if self._rule.allow_dangerous:
            return ""
        candidates: list[str] = []
        if match is not None and match.text:
            candidates.append(match.text)
        if step.label:
            candidates.append(step.label)
        if step.target is not None:
            candidates.append(step.target.locator)
            candidates.extend(step.target.fallbacks)
        for text in candidates:
            found = DANGEROUS_RE.search(text or "")
            if found:
                return found.group(0)
        return ""

    # -- 交互步骤 ---------------------------------------------------------- #

    async def _handle_click(self, step: ActionStep) -> StepResult | None:
        """真实鼠标点击：定位 → 命中测试 → 鼠标移动 + 抖动 + 点击。"""
        if step.target is not None and step.point is not None:
            raise StepFailure(
                ERR_INVALID_STEP,
                "click 的 target 与 point 只能二选一",
                step_id=step.trace_id,
                action=step.action,
            )
        if step.target is None and step.point is None:
            raise StepFailure(
                ERR_INVALID_STEP,
                "click 需要 target 或 point",
                step_id=step.trace_id,
                action=step.action,
            )

        if step.point is not None:
            if not self._rule.allow_coordinates:
                raise StepFailure(
                    ERR_COORDINATES,
                    "坐标点击需要 metadata.allow_coordinates=true 与 metadata.coordinate_source",
                    step_id=step.trace_id,
                    action=step.action,
                )
            x, y = step.point
            self._budget.register_click()
            await click_at(
                self._page,
                x,
                y,
                button=step.button,
                click_count=step.click_count,
                rng=self._rng,
            )
            result = StepResult.for_step(
                step, status=STEP_STATUS_OK, matched_by="point"
            )
        else:
            located = await self._locate(step)
            match = located.match
            if match is None:
                raise StepFailure(
                    ERR_STEP,
                    "定位成功但没有返回元素信息",
                    step_id=step.trace_id,
                    action=step.action,
                )
            blocked_word = self._dangerous_hit(step, match)
            if blocked_word:
                raise StepFailure(
                    ERR_DANGEROUS,
                    f"点击目标含危险词 {blocked_word!r}；确认业务意图后设 "
                    "metadata.allow_dangerous=true 并补 metadata.reason",
                    step_id=step.trace_id,
                    action=step.action,
                )
            offset = await self._offset_for(located)
            untrusted = False
            degraded: dict[str, Any] = {}
            if offset is None:
                # 跨域帧偏移不可用：帧内 JS 点击（isTrusted=false，trace 标 untrusted）
                self._budget.register_click()
                outcome = await force_click(self._page, match, frame=located.frame)
                if not outcome.ok:
                    raise StepFailure(
                        CROSS_ORIGIN_FRAME,
                        f"iframe 偏移不可用且帧内 JS 点击失败（{outcome.reason}）",
                        step_id=step.trace_id,
                        action=step.action,
                    )
                untrusted = True
                degraded = self._degraded("in_frame_js_click")
            else:
                hit = await element_hit_test(
                    self._page, match, frame=located.frame
                )
                if not hit.hit:
                    if not step.force:
                        raise StepFailure(
                            ERR_CLICK_BLOCKED,
                            f"点击位置被 {hit.tag or '未知元素'} 遮挡（{hit.reason}）；"
                            "确认后可用 force=true 走 JS 点击",
                            step_id=step.trace_id,
                            action=step.action,
                        )
                    self._budget.register_click()
                    outcome = await force_click(
                        self._page, match, frame=located.frame
                    )
                    if not outcome.ok:
                        raise StepFailure(
                            ERR_CLICK_BLOCKED,
                            f"force 点击失败：{outcome.reason}",
                            step_id=step.trace_id,
                            action=step.action,
                        )
                    untrusted = True
                    degraded = self._degraded("force_js_click")
                else:
                    self._budget.register_click()
                    await click_match(
                        self._page,
                        match,
                        offset=offset,
                        button=step.button,
                        click_count=step.click_count,
                        rng=self._rng,
                    )
            result = StepResult.for_step(
                step,
                status=STEP_STATUS_OK,
                matched_by=match.matched_by,
                bbox=match.bbox,
                untrusted=untrusted,
                frame=located.frame_label or step.frame_label,
                data=degraded,
            )

        if step.wait_after_ms:
            self._budget.ensure_time(step.wait_after_ms)
            await wait_ms(self._page, step.wait_after_ms)
        return result

    async def _handle_hover(self, step: ActionStep) -> StepResult | None:
        """悬停：定位后把鼠标移到元素中心（不点击），用于触发菜单。"""
        located = await self._locate(step)
        match = located.match
        if match is None:
            raise StepFailure(
                ERR_STEP, "定位成功但没有返回元素信息", step_id=step.trace_id
            )
        offset = await self._offset_for(located)
        untrusted = False
        degraded: dict[str, Any] = {}
        if offset is None:
            if not await hover_js(self._page, match, frame=located.frame):
                raise StepFailure(
                    CROSS_ORIGIN_FRAME,
                    "iframe 偏移不可用且帧内 hover 派发失败",
                    step_id=step.trace_id,
                    action=step.action,
                )
            untrusted = True
            degraded = self._degraded("in_frame_hover")
        else:
            await hover_match(self._page, match, offset=offset)
        if step.wait_after_ms:
            self._budget.ensure_time(step.wait_after_ms)
            await wait_ms(self._page, step.wait_after_ms)
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            matched_by=match.matched_by,
            bbox=match.bbox,
            untrusted=untrusted,
            frame=located.frame_label or step.frame_label,
            data=degraded,
        )

    async def _handle_fill(self, step: ActionStep) -> StepResult | None:
        """输入框填写：定位 → 命中测试 → 点击聚焦 → 全选 → 逐字输入。"""
        if step.target is None:
            raise StepFailure(
                ERR_INVALID_STEP, "fill 需要 target", step_id=step.trace_id
            )
        value = self._i(step.value)
        located = await self._locate(step)
        match = located.match
        if match is None:
            raise StepFailure(
                ERR_STEP, "定位成功但没有返回元素信息", step_id=step.trace_id
            )
        offset = await self._offset_for(located)
        untrusted = False
        degraded: dict[str, Any] = {}
        if offset is None:
            if not await focus_match(self._page, match, frame=located.frame):
                raise StepFailure(
                    CROSS_ORIGIN_FRAME,
                    "iframe 偏移不可用且帧内聚焦失败",
                    step_id=step.trace_id,
                    action=step.action,
                )
            await fill_focused(
                self._page, value, clear=step.clear, delay_ms=step.delay_ms
            )
            untrusted = True
            degraded = self._degraded("in_frame_focus_fill")
        else:
            hit = await element_hit_test(
                self._page, match, frame=located.frame
            )
            if not hit.hit:
                raise StepFailure(
                    ERR_CLICK_BLOCKED,
                    f"输入框被 {hit.tag or '未知元素'} 遮挡（{hit.reason}）",
                    step_id=step.trace_id,
                    action=step.action,
                )
            self._budget.register_click()
            await fill_match(
                self._page,
                match,
                value,
                offset=offset,
                clear=step.clear,
                delay_ms=step.delay_ms,
                rng=self._rng,
            )
        if step.submit:
            await press_key(self._page, "Enter")
        if step.wait_after_ms:
            self._budget.ensure_time(step.wait_after_ms)
            await wait_ms(self._page, step.wait_after_ms)
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            matched_by=match.matched_by,
            bbox=match.bbox,
            untrusted=untrusted,
            frame=located.frame_label or step.frame_label,
            data=degraded,
        )

    async def _handle_type(self, step: ActionStep) -> StepResult | None:
        """向当前焦点逐字输入（不重新定位）。"""
        value = self._i(step.value)
        if not value:
            raise StepFailure(
                ERR_INVALID_STEP, "type 需要非空 value", step_id=step.trace_id
            )
        await self._page.type_text(value, delay_ms=max(0, step.delay_ms))
        return None

    async def _handle_press(self, step: ActionStep) -> StepResult | None:
        """按键或组合键：白名单与校验器 E005 一致。"""
        key = (step.key or "").strip()
        if not key:
            raise StepFailure(
                ERR_INVALID_STEP, "press 需要 key", step_id=step.trace_id
            )
        if key not in PRESS_KEYS and PRESS_COMBO_RE.match(key) is None:
            raise StepFailure(
                ERR_INVALID_STEP,
                f"press.key 不在白名单：{key!r}（允许 Enter/Tab/Escape/方向键/"
                "Space 或 Meta+A / Control+A）",
                step_id=step.trace_id,
            )
        await press_key(self._page, key)
        return None

    async def _handle_select(self, step: ActionStep) -> StepResult | None:
        """原生 select：定位到 select 元素后按 value/label/index 选值并派发 change。"""
        if step.target is None:
            raise StepFailure(
                ERR_INVALID_STEP, "select 需要 target", step_id=step.trace_id
            )
        chosen: list[str] = []
        if step.option_value != "":
            chosen.append("option_value")
        if step.option_label != "":
            chosen.append("option_label")
        if step.option_index is not None:
            chosen.append("option_index")
        if len(chosen) != 1:
            raise StepFailure(
                ERR_INVALID_STEP,
                "select 需要 option_value/option_label/option_index 之一",
                step_id=step.trace_id,
                action=step.action,
            )
        located = await self._locate(step)
        match = located.match
        if match is None:
            raise StepFailure(
                ERR_STEP, "定位成功但没有返回元素信息", step_id=step.trace_id
            )
        # select 在目标帧内用 elementFromPoint 求值：坐标必须是帧内坐标，不加主文档偏移
        outcome = await select_option(
            self._page,
            match,
            frame=located.frame,
            option_value=step.option_value if "option_value" in chosen else None,
            option_label=step.option_label if "option_label" in chosen else None,
            option_index=step.option_index if "option_index" in chosen else None,
        )
        if not outcome.ok:
            raise StepFailure(
                ERR_SELECT_FAILED,
                f"select 失败：{outcome.error}（共 {outcome.options} 个选项）；"
                "自定义下拉请改用 click 步骤",
                step_id=step.trace_id,
                action=step.action,
            )
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            matched_by=match.matched_by,
            bbox=match.bbox,
            frame=located.frame_label or step.frame_label,
            data={
                "option_value": outcome.value,
                "option_text": outcome.text,
                "option_index": outcome.index,
            },
        )

    # -- 等待步骤 ---------------------------------------------------------- #

    async def _handle_wait_for(self, step: ActionStep) -> StepResult | None:
        """等待元素状态：visible / hidden / attached（计划书 4.4 节）。"""
        if step.target is None:
            raise StepFailure(
                ERR_INVALID_STEP, "wait_for 需要 target", step_id=step.trace_id
            )
        state = step.state if step.state in WAIT_STATES else "visible"
        timeout = max(1, int(step.effective_timeout_ms()))
        if state == "hidden":
            await self._wait_hidden(step, timeout)
            return None
        target = replace(
            self._interpolate_target(step.target),
            require_visible=state == "visible",
        )
        result = await locate_target(self._page, target, timeout_ms=timeout)
        if not result.ok:
            raise StepFailure(
                result.error_code or ERR_TIMEOUT,
                f"等待 {state} 超时：{target_label(target)}（{result.detail}）",
                step_id=step.trace_id,
                action=step.action,
            )
        match = result.match
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            matched_by=match.matched_by if match is not None else "",
            bbox=match.bbox if match is not None else None,
            frame=result.frame_label or step.frame_label,
        )

    async def _wait_hidden(self, step: ActionStep, timeout_ms: int) -> None:
        """hidden 语义：元素不存在或不可见即满足；仍可见则轮询到超时。"""
        if step.target is None:
            raise StepFailure(ERR_INVALID_STEP, "wait_for 需要 target")
        target = replace(self._interpolate_target(step.target), require_visible=True)
        deadline = self._clock() + timeout_ms / 1000
        while True:
            probe = await locate_target(
                self._page, target, timeout_ms=1, poll_interval_ms=1
            )
            if not probe.ok and probe.error_code in {LOCATOR_NOT_FOUND, FRAME_NOT_FOUND}:
                return
            if probe.ok:
                if self._clock() >= deadline:
                    raise StepFailure(
                        ERR_TIMEOUT,
                        f"等待 hidden 超时：{target_label(target)} 仍可见",
                        step_id=step.trace_id,
                        action=step.action,
                    )
                await self._page.wait(POLL_INTERVAL_MS)
                continue
            raise StepFailure(
                probe.error_code or ERR_TIMEOUT,
                probe.detail or "等待 hidden 失败",
                step_id=step.trace_id,
                action=step.action,
            )

    async def _handle_wait_ms(self, step: ActionStep) -> StepResult | None:
        """固定等待：预算不足直接 budget_exceeded。"""
        ms = max(0, min(int(step.ms), WAIT_MS_RANGE[1]))
        self._budget.ensure_time(ms)
        await wait_ms(self._page, ms)
        return None

    async def _handle_wait_idle(self, step: ActionStep) -> StepResult | None:
        """等待 DOM 静默：quiet_ms 内规模/文本/图片数不变。"""
        timeout = max(1, int(step.effective_timeout_ms()))
        remaining = self._budget.remaining_ms()
        if remaining is not None:
            timeout = max(1, min(timeout, remaining))
        settled = await wait_for_idle(
            self._page, quiet_ms=step.quiet_ms, timeout_ms=timeout
        )
        if not settled:
            raise StepFailure(
                ERR_TIMEOUT,
                f"wait_idle 超时：{timeout}ms 内 DOM 未静默",
                step_id=step.trace_id,
                action=step.action,
            )
        return None

    async def _handle_scroll(self, step: ActionStep) -> StepResult | None:
        """滚动：有 target 时滚到元素中心，否则按 dx/dy 派发真实滚轮。"""
        if step.target is not None:
            target = replace(step.target, scroll_into_view=True)
            result = await self._locate(step, target=target)
            match = result.match
            return StepResult.for_step(
                step,
                status=STEP_STATUS_OK,
                matched_by=match.matched_by if match is not None else "",
                bbox=match.bbox if match is not None else None,
                frame=result.frame_label or step.frame_label,
            )
        if step.dx == 0 and step.dy == 0:
            raise StepFailure(
                ERR_INVALID_STEP,
                "scroll 需要 target 或非零 dx/dy",
                step_id=step.trace_id,
                action=step.action,
            )
        await scroll_by(self._page, step.dx, step.dy)
        return None

    async def _handle_navigate(self, step: ActionStep) -> StepResult | None:
        """页面导航：只允许 http/https，计入 max_navigations 预算。"""
        if self._repeat_depth > 0:
            raise StepFailure(
                ERR_INVALID_STEP,
                "repeat 内禁止 navigate（校验器 E007）",
                step_id=step.trace_id,
                action=step.action,
            )
        url = self._i(step.url).strip()
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise StepFailure(
                ERR_INVALID_STEP,
                f"navigate 只允许 http/https：{url!r}",
                step_id=step.trace_id,
                action=step.action,
            )
        wait_until = (
            step.wait_until
            if step.wait_until in NAVIGATE_WAIT_UNTIL
            else "domcontentloaded"
        )
        self._budget.register_navigation()
        await self._page.navigate(
            url,
            wait_until=wait_until,
            timeout_ms=max(1, step.effective_timeout_ms()),
        )
        await self._refresh_builtins()
        return None

    # -- 断言 / 截图 ------------------------------------------------------- #

    async def _handle_assert(self, step: ActionStep) -> StepResult | None:
        """断言：target / text_contains / url_contains / title_contains（四选一）。"""
        timeout = max(1, int(step.effective_timeout_ms()))
        if step.target is not None:
            target = self._interpolate_target(step.target)
            result = await locate_target(self._page, target, timeout_ms=timeout)
            if result.ok:
                match = result.match
                return StepResult.for_step(
                    step,
                    status=STEP_STATUS_OK,
                    matched_by=match.matched_by if match is not None else "",
                    bbox=match.bbox if match is not None else None,
                    frame=result.frame_label or step.frame_label,
                )
            raise StepFailure(
                ERR_ASSERT_FAILED,
                await self._assert_detail(
                    f"{target_label(target)} 未出现（{result.error_code}：{result.detail}）"
                ),
                step_id=step.trace_id,
                action=step.action,
            )

        checks = {
            name: self._i(getattr(step, name))
            for name in ("text_contains", "url_contains", "title_contains")
            if getattr(step, name).strip()
        }
        if not checks:
            raise StepFailure(
                ERR_INVALID_STEP,
                "assert 需要 target/text_contains/url_contains/title_contains 之一",
                step_id=step.trace_id,
                action=step.action,
            )
        deadline = self._clock() + timeout / 1000
        while True:
            if await self._assertions_hold(checks):
                return None
            if self._clock() >= deadline:
                break
            await self._page.wait(POLL_INTERVAL_MS)
        summary = ", ".join(f"{name}={value!r}" for name, value in checks.items())
        raise StepFailure(
            ERR_ASSERT_FAILED,
            await self._assert_detail(f"断言条件未满足：{summary}"),
            step_id=step.trace_id,
            action=step.action,
        )

    async def _assertions_hold(self, checks: Mapping[str, str]) -> bool:
        """逐条检查断言条件（AND 语义）。"""
        text_needle = checks.get("text_contains")
        if text_needle is not None:
            body = await page_text(self._page, limit=1_000_000)
            if text_needle not in body:
                return False
        url_needle = checks.get("url_contains")
        if url_needle is not None and url_needle not in safe_page_url(self._page):
            return False
        title_needle = checks.get("title_contains")
        if title_needle is not None:
            document_title = await page_title(self._page)
            return title_needle in document_title
        return True

    async def _assert_detail(self, reason: str) -> str:
        """断言失败说明：原因 + 当前 URL / 标题 / 正文前 200 字。"""
        url = safe_page_url(self._page)
        title = await page_title(self._page)
        body = (await page_text(self._page, limit=ASSERT_BODY_EXCERPT)).replace(
            "\n", " "
        )
        return f"断言失败：{reason}；url={url}；title={title}；body={body}"

    async def _handle_screenshot(self, step: ActionStep) -> StepResult | None:
        """截图进 trace 目录（name 缺省时按序号命名）。"""
        trace = self._ensure_trace()
        path = trace.screenshot_path(step.name)
        try:
            await screenshot_to(self._page, str(path))
        except Exception as exc:
            # 截图失败按步骤错误处理（不吞掉）
            raise StepFailure(
                ERR_SCREENSHOT_FAILED,
                f"截图失败：{exc}",
                step_id=step.trace_id,
                action=step.action,
            ) from exc
        return StepResult.for_step(
            step, status=STEP_STATUS_OK, screenshot=str(path)
        )

    # -- 高级步骤 ----------------------------------------------------------- #

    async def _handle_if(
        self, step: ActionStep, *, depth: int = 1
    ) -> StepResult | None:
        """条件分支：condition 求值不抛异常；then/else 子树共享预算与变量作用域。"""
        condition = step.condition
        if condition is None or condition.is_empty:
            raise StepFailure(
                ERR_INVALID_STEP,
                "if 需要 condition（target/text_contains/url_contains/title_contains 之一）",
                step_id=step.trace_id,
                action=step.action,
            )
        matched = await self._eval_condition(condition)
        branch = step.then_steps if matched else step.else_steps
        if branch:
            await self._execute_steps(branch, depth=depth + 1)
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            data={
                "condition": condition.kind,
                "negate": condition.negate,
                "matched": matched,
                "branch_steps": len(branch),
            },
        )

    async def _eval_condition(self, condition: ActionCondition) -> bool:
        """求值 if 条件：target 只检查存在性；任何异常都按 False 处理。"""
        kind = condition.kind
        matched = False
        if kind == "target" and condition.target is not None:
            target = self._interpolate_target(condition.target)
            timeout = target.timeout_with_default(CONDITION_TIMEOUT_MS)
            remaining = self._budget.remaining_ms()
            if remaining is not None:
                timeout = max(1, min(timeout, remaining))
            try:
                result = await locate_target(self._page, target, timeout_ms=timeout)
            except Exception:  # noqa: BLE001 - 条件求值绝不抛异常
                matched = False
            else:
                matched = bool(result.ok)
        elif kind == "text_contains":
            body = await page_text(self._page, limit=1_000_000)
            matched = self._i(condition.text_contains) in body
        elif kind == "url_contains":
            matched = self._i(condition.url_contains) in safe_page_url(self._page)
        elif kind == "title_contains":
            document_title = await page_title(self._page)
            matched = self._i(condition.title_contains) in document_title
        if condition.negate:
            return not matched
        return matched

    async def _handle_repeat(
        self, step: ActionStep, *, depth: int = 1
    ) -> StepResult | None:
        """固定次数循环：计入 max_repeat_total；循环体内禁止 navigate（校验器 E007）。"""
        if not step.repeat_steps:
            raise StepFailure(
                ERR_INVALID_STEP,
                "repeat 需要非空 steps",
                step_id=step.trace_id,
                action=step.action,
            )
        times = max(1, int(step.times))
        self._budget.register_repeat(times)
        self._repeat_depth += 1
        try:
            for _ in range(times):
                if self._is_cancelled():
                    raise StepFailure(
                        ERR_CANCELLED,
                        "取消事件已触发",
                        step_id=step.trace_id,
                        action=step.action,
                    )
                await self._execute_steps(step.repeat_steps, depth=depth + 1)
        finally:
            self._repeat_depth -= 1
        return StepResult.for_step(
            step, status=STEP_STATUS_OK, data={"times": times}
        )

    async def _handle_extract(self, step: ActionStep) -> StepResult | None:
        """只读取值：text/value/href/src/html 写入变量（text 500 字、html 2000 字）。"""
        save_as = step.resolved_save_as
        if not save_as:
            raise StepFailure(
                ERR_INVALID_STEP,
                "extract 需要 save_as（合法变量名）",
                step_id=step.trace_id,
                action=step.action,
            )
        located = await self._locate(step)
        match = located.match
        if match is None:
            raise StepFailure(
                ERR_STEP, "定位成功但没有返回元素信息", step_id=step.trace_id
            )
        limit = 2000 if step.attr == "html" else 500
        outcome = await extract_value(
            self._page, match, frame=located.frame, attr=step.attr, limit=limit
        )
        if not outcome.ok:
            raise StepFailure(
                ERR_STEP,
                f"extract 失败：{outcome.error}",
                step_id=step.trace_id,
                action=step.action,
            )
        self._vars.set(save_as, outcome.value)
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            matched_by=match.matched_by,
            bbox=match.bbox,
            frame=located.frame_label or step.frame_label,
            data={"saved": save_as, "attr": step.attr, "length": len(outcome.value)},
        )

    async def _handle_sms(self, step: ActionStep) -> StepResult | None:
        """短信验证码：申请号码 → 等码 → 写入变量；未配置/超时按错误策略处理。"""
        purpose = (step.purpose or "").strip()
        if not purpose:
            raise StepFailure(
                ERR_INVALID_STEP,
                "sms 需要 purpose",
                step_id=step.trace_id,
                action=step.action,
            )
        save_as = step.resolved_save_as or DEFAULT_SMS_SAVE_AS
        phone_var = step.phone_var or DEFAULT_PHONE_VAR
        timeout_s = max(1, int(step.timeout_s))
        remaining = self._budget.remaining_ms()
        if remaining is not None:
            timeout_s = max(1, min(timeout_s, max(1, remaining // 1000)))
        provider = self._resolve_sms_provider()
        phone = self._vars.resolve(phone_var) or ""
        request = SmsCodeRequest(
            project=purpose,
            domain=self._vars.resolve("hostname") or "",
            phone_hint=phone,
            scene=purpose,
            timeout_seconds=timeout_s,
        )
        try:
            order_id = await provider.request_number(request)
        except SmsNotConfiguredError as exc:
            raise StepFailure(
                ERR_SMS_NOT_CONFIGURED,
                f"接码平台未配置（purpose={purpose}）",
                step_id=step.trace_id,
                action=step.action,
            ) from exc
        except SmsProviderError as exc:
            raise StepFailure(
                ERR_SMS_PROVIDER,
                f"接码平台错误：{exc}",
                step_id=step.trace_id,
                action=step.action,
            ) from exc
        try:
            result = await provider.wait_code(order_id, timeout_s)
        finally:
            await self._release_sms(provider, order_id)
        if not result.success:
            raise StepFailure(
                result.error or ERR_SMS_TIMEOUT,
                result.message or "接码超时",
                step_id=step.trace_id,
                action=step.action,
            )
        self._vars.set(save_as, result.code)
        if result.phone_number and not phone:
            self._vars.set(phone_var, result.phone_number)
        return StepResult.for_step(
            step,
            status=STEP_STATUS_OK,
            data={
                "purpose": purpose,
                "saved": save_as,
                "phone": result.phone_number,
                "code": result.code,
            },
        )

    def _resolve_sms_provider(self) -> Any:
        """优先用 context.extra 注入的 provider（测试/上层可替换），否则用默认 provider。"""
        injected = self._extra().get("sms_provider")
        if injected is not None and hasattr(injected, "request_number"):
            return injected
        return get_default_sms_provider()

    async def _release_sms(self, provider: Any, order_id: str) -> None:
        """释放号码：任何异常只记日志，不影响步骤结果。"""
        if not order_id:
            return
        with contextlib.suppress(Exception):
            await provider.release_number(order_id)

    async def _handle_handler(self, step: ActionStep) -> StepResult | None:
        """逃生舱：调用既有 Python 处理器并把结果原样透传（需 metadata.allow_handler）。"""
        if not self._rule.allow_handler:
            raise StepFailure(
                ERR_HANDLER_NOT_ALLOWED,
                "handler 动作需要 metadata.allow_handler=true 并按代码变更评审",
                step_id=step.trace_id,
                action=step.action,
            )
        module = (step.module or "").strip()
        function = (step.function or "").strip()
        if not module or not function:
            raise StepFailure(
                ERR_INVALID_STEP,
                "handler 需要 module 与 function",
                step_id=step.trace_id,
                action=step.action,
            )
        handler_rule = AutomationRule(
            name=f"{self._rule.name}#handler",
            module=module,
            function=function,
            metadata=dict(self._rule.metadata),
        )
        extra = dict(self._extra())
        extra["handler_args"] = dict(step.args)
        handler_context = AutomationHandlerContext(
            page=self._page,
            rule=handler_rule,
            signature=getattr(self._context, "signature", None),
            captcha_config=getattr(self._context, "captcha_config", None),
            cancel_event=getattr(self._context, "cancel_event", None),
            extra=extra,
        )
        started = self._clock()
        result = await dispatch_automation_handler(handler_context)
        duration_ms = int(max(0.0, self._clock() - started) * 1000)
        self._trace_step(
            StepResult.for_step(
                step,
                status=STEP_STATUS_OK,
                duration_ms=duration_ms,
                data={
                    "handler": f"{module}.{function}",
                    "handled": result.handled,
                    "need_ai_fallback": result.need_ai_fallback,
                    "error": result.error or "",
                },
            )
        )
        raise HandlerPassthrough(result)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


async def run_action_rule(
    context: AutomationHandlerContext,
) -> AutomationHandlerResult:
    """v2 声明式规则的执行入口：由分发层在 rule.actions 非空时调用。"""
    rule = getattr(context, "rule", None)
    page = getattr(context, "page", None)
    if rule is None:
        return AutomationHandlerResult.fallback(
            error=ERR_NO_RULE, detail="context.rule 为空"
        )
    if page is None:
        return AutomationHandlerResult.fallback(
            error=ERR_NO_PAGE, detail="context.page 为空"
        )
    if not getattr(rule, "actions", None):
        return AutomationHandlerResult.fallback(
            error=ERR_NO_ACTIONS, detail=f"规则 {rule.name!r} 没有 actions"
        )

    extra = getattr(context, "extra", None)
    settings: Mapping[str, Any] = extra if isinstance(extra, Mapping) else {}
    clock = settings.get("clock")
    rng = settings.get("rng")
    trace = settings.get("trace")
    offset_provider = settings.get("offset_provider")
    try:
        executor = ActionRuleExecutor(
            rule,
            page,
            context,
            clock=clock if callable(clock) else monotonic,
            rng=rng,
            trace=trace if isinstance(trace, TraceWriter) else None,
            trace_base_dir=settings.get("trace_dir"),
            offset_provider=offset_provider if callable(offset_provider) else None,
        )
        return await executor.run()
    except Exception as exc:  # noqa: BLE001 - 引擎异常必须降级，不得阻断访问流程
        detail = f"{type(exc).__name__}: {exc}"
        logger.warning(f"动作规则入口异常 rule={getattr(rule, 'name', '?')} error={detail}")
        return AutomationHandlerResult.fallback(error=ERR_ENGINE, detail=detail)
