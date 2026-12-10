"""任务执行器 runner（计划书 §4.3 / §4.4 / §4.5）。

async run_task(spec, hooks, cancel_token) -> TaskSummary：

1. planner 把 spec 展开成 TaskPlan + 完整设备记录（可 dry_run 只出计划）；
2. 串行执行每一轮访问：构造 TaskContext -> session.run_session -> VisitResult；
3. 通过 hooks 推送 task.started / task.phase / visit.started / visit.completed /
   visit.failed / 终态事件，并把每条 VisitResult 推给 ResultSink；
4. 取消令牌中途生效返回 cancelled；超时返回 timed_out；单轮失败聚合成 failed。

session_factory 与 plan_builder 均可注入：单测用 fake session 验证端到端聚合，
不需要真实浏览器。本模块不 import PySide6，也不 import libs.KunScan。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from loguru import logger

from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.hooks import CancelToken, TaskHooks
from libs.kunkun_engine.observability import (
    format_kernel_distribution,
    summarize_kernel_distribution,
)
from libs.kunkun_engine.planner import PlanBundle, PlanError, build_task_plan_bundle
from libs.kunkun_engine.session import SessionResult, run_session
from libs.kunkun_engine.spec import (
    DeviceInfo,
    PlannedVisit,
    ProxyInfo,
    TaskEvent,
    TaskEventType,
    TaskPhase,
    TaskPlan,
    TaskSpec,
    TaskState,
    TaskSummary,
    VisitResult,
    VisitStatus,
    spec_digest,
)
from libs.kunkun_engine.visit import async_task_sleep
from libs.run_paths import runs_root
from libs.task_report import build_task_report_path

__all__ = ["TaskRunner", "run_task"]

SessionFactory = Callable[..., Awaitable[SessionResult]]
PlanBuilder = Callable[..., PlanBundle | TaskPlan]


def _now() -> datetime:
    """返回带本地时区的当前时间（与 spec 模型保持一致）。"""
    return datetime.now().astimezone()


class _TokenEvent:
    """把 CancelToken 适配成线程 Event 风格的 is_set()，供可取消 sleep 复用。"""

    __slots__ = ("_token",)

    def __init__(self, token: CancelToken | None) -> None:
        self._token = token

    def is_set(self) -> bool:
        return bool(self._token is not None and self._token.cancelled)


class TaskRunner:
    """把 TaskSpec 执行成 TaskSummary 的引擎执行器（EngineRunner 协议实现）。

    session_factory / plan_builder / sleep / clock 都可注入，便于单测与子进程复用。
    timeout_seconds 用于单测覆盖超时路径；None 时取 spec.limits.timeout_seconds。
    """

    def __init__(
        self,
        *,
        session_factory: SessionFactory | None = None,
        plan_builder: PlanBuilder | None = None,
        run_root: str | Path | None = None,
        run_id: str = "",
        timeout_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[..., Awaitable[bool]] | None = None,
    ) -> None:
        self._session_factory = session_factory or run_session
        self._plan_builder = plan_builder or build_task_plan_bundle
        if run_root is not None:
            # API 链路显式传 <data_dir>/runs（api_service/runner_worker.py），
            # 原样采用，不被下面的默认值覆盖。
            self._run_root = Path(run_root)
        else:
            # 默认根复用 libs.run_paths.runs_root()：产物根只有 <运行期目录>/runs
            # 一处定义，与 GUI 链路同源，不会拼出 runs/runs 嵌套（计划书 T3）。
            self._run_root = Path(runs_root())
        self._run_id = run_id
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._sleep = sleep or async_task_sleep
        self._last_visit_result: VisitResult | None = None

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------

    async def run_task(
        self,
        spec: TaskSpec,
        hooks: TaskHooks | None = None,
        cancel_token: CancelToken | None = None,
    ) -> TaskSummary:
        """执行一次完整任务；不抛业务异常，失败信息写入 TaskSummary.error。"""
        hooks = hooks or TaskHooks.empty()
        started_at = _now()
        started_clock = self._clock()
        results: list[VisitResult] = []
        planned_visits = 0
        cancelled = False
        timed_out = False
        fatal: TaskError | None = None

        if cancel_token is not None and cancel_token.cancelled:
            summary = self._summary(
                spec,
                started_at,
                started_clock,
                status=TaskState.CANCELLED,
                planned=0,
                results=[],
                error=TaskError.from_code(ErrCode.CANCELLED, "任务开始前已取消"),
            )
            self._emit_terminal(hooks, summary)
            return summary

        try:
            hooks.emit_event(
                TaskEvent(
                    type=TaskEventType.TASK_STARTED,
                    data={"phase": TaskPhase.PREPARING.value},
                )
            )
            bundle = self._plan_builder(spec)
            if isinstance(bundle, TaskPlan):
                bundle = PlanBundle(plan=bundle, devices=[])
            plan = bundle.plan
            devices = list(bundle.devices)
            planned_visits = len(plan.visits)

            if spec.dry_run:
                summary = self._summary(
                    spec,
                    started_at,
                    started_clock,
                    status=TaskState.SUCCEEDED,
                    planned=planned_visits,
                    results=[],
                    dry_run=True,
                )
                self._emit_terminal(hooks, summary)
                return summary

            run_dir = self._run_dir(spec)
            run_dir.mkdir(parents=True, exist_ok=True)
            deadline = self._deadline(spec, started_clock)
            hooks.emit_event(
                TaskEvent(
                    type=TaskEventType.TASK_PHASE,
                    data={"phase": TaskPhase.RUNNING.value},
                )
            )

            for index, visit in enumerate(plan.visits):
                if cancel_token is not None and cancel_token.cancelled:
                    cancelled = True
                    break
                if deadline is not None and self._clock() >= deadline:
                    timed_out = True
                    break

                device = devices[index] if index < len(devices) else {}
                ctx = self._build_context(spec, visit, run_dir, index)
                outcome = await self._run_visit(
                    spec, visit, device, ctx, hooks, cancel_token, deadline
                )
                if outcome == "cancelled":
                    cancelled = True
                    break
                if outcome == "timed_out":
                    timed_out = True
                    break
                visit_result = self._last_visit_result
                results.append(visit_result)

                if index < len(plan.visits) - 1 and visit.interval_seconds > 0:
                    interval_outcome = await self._wait_interval(
                        visit.interval_seconds, cancel_token, deadline
                    )
                    if interval_outcome == "cancelled":
                        cancelled = True
                        break
                    if interval_outcome == "timed_out":
                        timed_out = True
                        break
        except PlanError as exc:
            fatal = exc.error
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 执行器约定不向上抛业务异常
            logger.info("任务执行异常: {}", exc)
            fatal = TaskError.from_code(
                ErrCode.INTERNAL_ERROR,
                f"任务执行异常: {type(exc).__name__}: {exc}",
            )

        if timed_out:
            status = TaskState.TIMED_OUT
            error = TaskError.from_code(
                ErrCode.TASK_TIMEOUT,
                f"任务超过 {self._timeout_of(spec)} 秒未完成",
            )
        elif cancelled:
            status = TaskState.CANCELLED
            error = TaskError.from_code(ErrCode.CANCELLED, "任务被取消")
        elif fatal is not None:
            status = TaskState.FAILED
            error = fatal
        elif any(item.status is VisitStatus.FAILED for item in results):
            status = TaskState.FAILED
            error = next(
                item.error
                for item in results
                if item.status is VisitStatus.FAILED
            )
        else:
            status = TaskState.SUCCEEDED
            error = None

        summary = self._summary(
            spec,
            started_at,
            started_clock,
            status=status,
            planned=planned_visits,
            results=results,
            error=error,
        )
        self._report_kernel_distribution(hooks, results)
        self._emit_terminal(hooks, summary)
        return summary

    # ------------------------------------------------------------------
    # 单轮执行
    # ------------------------------------------------------------------

    async def _run_visit(
        self,
        spec: TaskSpec,
        visit: PlannedVisit,
        device: dict,
        ctx: TaskContext,
        hooks: TaskHooks,
        cancel_token: CancelToken | None,
        deadline: float | None,
    ) -> str:
        """执行一轮访问；返回 ok / failed / cancelled / timed_out。"""
        # 会话还没开始：内核字段走 VisitResult 默认值（None/False），表示「本轮
        # 尚未进入内核选择」，不做任何猜测（计划书 §4.6）。
        self._last_visit_result = VisitResult(
            visit_index=visit.visit_index,
            status=VisitStatus.SKIPPED,
            target_url=visit.target_url,
            dwell_seconds=visit.dwell_seconds,
            scan_count=visit.scan_count,
        )
        proxy = visit.proxy.endpoint if visit.proxy is not None else None
        hooks.emit_event(
            TaskEvent(
                type=TaskEventType.VISIT_STARTED,
                data={
                    "visit_index": visit.visit_index,
                    "device": {
                        "id": visit.device.id,
                        "platform": visit.device.platform,
                    },
                    "proxy": proxy,
                },
            )
        )
        try:
            call = self._session_factory(
                spec, device, proxy, ctx, hooks, cancel_token, visit=visit
            )
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise TimeoutError
                result = await asyncio.wait_for(call, timeout=remaining)
            else:
                result = await call
        except TimeoutError:
            self._last_visit_result = self._visit_result_failed(
                visit,
                TaskError.from_code(ErrCode.TASK_TIMEOUT, "单轮访问超时"),
                device,
            )
            self._emit_visit(hooks, self._last_visit_result)
            return "timed_out"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 单轮异常收敛为 failed 结果
            logger.info("单轮访问异常: {}", exc)
            self._last_visit_result = self._visit_result_failed(
                visit,
                TaskError.from_code(
                    ErrCode.INTERNAL_ERROR,
                    f"单轮访问异常: {type(exc).__name__}: {exc}",
                ),
            )
            self._emit_visit(hooks, self._last_visit_result)
            return "failed"

        if result.error is not None and result.error.code is ErrCode.CANCELLED:
            self._last_visit_result = self._visit_result_failed(
                visit, result.error, result=result
            )
            return "cancelled"
        if not result.ok:
            error = result.error or TaskError.from_code(
                ErrCode.INTERNAL_ERROR, "访问未完成"
            )
            self._last_visit_result = self._visit_result_failed(
                visit, error, result=result
            )
            self._emit_visit(hooks, self._last_visit_result)
            return "failed"

        self._last_visit_result = VisitResult(
            visit_index=visit.visit_index,
            status=VisitStatus.SUCCEEDED,
            target_url=visit.target_url,
            landing_url=result.landing_url,
            dwell_seconds=result.dwell_seconds or visit.dwell_seconds,
            scan_count=visit.scan_count,
            clicked=result.clicked,
            captcha_solved=result.captcha_solved,
            outbound_ip=result.outbound_ip,
            user_agent=(
                visit.device.user_agent if spec.output.include_user_agent else None
            ),
            device=self._device_info(device),
            proxy=self._proxy_info(visit),
            kernel=result.kernel,
            backend=result.backend,
            engine_mismatch=result.engine_mismatch,
        )
        self._emit_visit(hooks, self._last_visit_result)
        return "ok"

    def _visit_result_failed(
        self,
        visit: PlannedVisit,
        error: TaskError,
        device: dict | None = None,
        result: SessionResult | None = None,
    ) -> VisitResult:
        """构造失败的 VisitResult（保留计划中的目标/停留/扫码信息）。

        失败轮同样要带本轮实际内核/后端与冲突标记：给了 SessionResult 就原样
        透传，否则「显式选 Chrome 却静默回退 / 启动失败用了别的内核」在结果侧
        永远查不出来（计划书 §4.6）。没有 SessionResult（单轮超时、会话异常）
        时保持 None/False，表示本轮没拿到内核结论。
        """
        return VisitResult(
            visit_index=visit.visit_index,
            status=VisitStatus.FAILED,
            target_url=visit.target_url,
            dwell_seconds=visit.dwell_seconds,
            scan_count=visit.scan_count,
            error=error,
            device=self._device_info(device or {}),
            proxy=self._proxy_info(visit),
            kernel=result.kernel if result is not None else None,
            backend=result.backend if result is not None else None,
            engine_mismatch=result.engine_mismatch if result is not None else False,
        )

    @staticmethod
    def _proxy_info(visit: PlannedVisit) -> ProxyInfo | None:
        """把计划里的代理转成结果模型的 ProxyInfo（已脱敏端点）。"""
        if visit.proxy is None:
            return None
        return ProxyInfo(kind=visit.proxy.kind, endpoint=visit.proxy.endpoint)

    @staticmethod
    def _device_info(device: dict) -> DeviceInfo | None:
        """把设备记录转成结果模型的最小设备信息。"""
        if not device:
            return None
        return DeviceInfo(
            platform=str(device.get("platform") or ""),
            width=int(device.get("width") or 0),
            height=int(device.get("height") or 0),
            pixel_ratio=float(device.get("pixelRatio") or 1.0),
            renderer=str(device["renderer"]) if device.get("renderer") else None,
        )

    def _emit_visit(self, hooks: TaskHooks, result: VisitResult) -> None:
        """推送单轮完成/失败事件与结果 sink。"""
        event_type = (
            TaskEventType.VISIT_COMPLETED
            if result.status is VisitStatus.SUCCEEDED
            else TaskEventType.VISIT_FAILED
        )
        hooks.emit_event(
            TaskEvent(
                type=event_type,
                data=result.model_dump(mode="json", exclude_none=True),
            )
        )
        hooks.emit_result(result)

    async def _wait_interval(
        self,
        seconds: int,
        cancel_token: CancelToken | None,
        deadline: float | None,
    ) -> str:
        """等待任务间隔；取消返回 cancelled，超时返回 timed_out。"""
        token_event = _TokenEvent(cancel_token)
        call = self._sleep(seconds, token_event)
        try:
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return "timed_out"
                completed = await asyncio.wait_for(call, timeout=remaining)
            else:
                completed = await call
        except TimeoutError:
            return "timed_out"
        if not completed or token_event.is_set():
            return "cancelled"
        return "ok"

    # ------------------------------------------------------------------
    # 计划/上下文/摘要辅助
    # ------------------------------------------------------------------

    def _run_dir(self, spec: TaskSpec) -> Path:
        """任务运行目录：<run_root>/<run_id 或 spec_digest 前缀>。"""
        run_id = self._run_id or spec_digest(spec)[:16]
        return self._run_root / run_id

    def _build_context(
        self, spec: TaskSpec, visit: PlannedVisit, run_dir: Path, index: int
    ) -> TaskContext:
        """构造一轮访问的 TaskContext（目录隔离 + 自动化比例来自 spec）。"""
        run_dir.mkdir(parents=True, exist_ok=True)
        trace_dir = run_dir / f"run-{index + 1}"
        trace_dir.mkdir(parents=True, exist_ok=True)
        report_path = build_task_report_path(run_dir, spec.browser.tag)
        return TaskContext(
            report_path=str(report_path),
            scan_mode=spec.scan_mode.value,
            trace_dir=str(trace_dir),
            captcha_rate=spec.automation.captcha.rate,
            simulate_click_enabled=spec.automation.simulate_click.enabled,
            simulate_click_rate=spec.automation.simulate_click.rate,
            record_automation=spec.browser.record_automation,
        )

    def _timeout_of(self, spec: TaskSpec) -> float:
        """实际生效的超时秒数：单测覆盖值优先，否则取 spec.limits.timeout_seconds。"""
        if self._timeout_seconds is not None:
            return float(self._timeout_seconds)
        return float(spec.limits.timeout_seconds)

    def _deadline(self, spec: TaskSpec, started_clock: float) -> float | None:
        """返回截止时钟；超时值 <= 0 表示不设超时（仅单测覆盖时出现）。"""
        timeout = self._timeout_of(spec)
        if timeout <= 0:
            return None
        return started_clock + timeout

    def _summary(
        self,
        spec: TaskSpec,
        started_at: datetime,
        started_clock: float,
        *,
        status: TaskState,
        planned: int,
        results: list[VisitResult],
        error: TaskError | None = None,
        dry_run: bool = False,
    ) -> TaskSummary:
        """聚合 TaskSummary（计数、出口 IP 去重、点击/验证码统计、耗时）。"""
        succeeded = sum(1 for item in results if item.status is VisitStatus.SUCCEEDED)
        failed = sum(1 for item in results if item.status is VisitStatus.FAILED)
        outbound_ips: list[str] = []
        for item in results:
            if item.outbound_ip and item.outbound_ip not in outbound_ips:
                outbound_ips.append(item.outbound_ip)
        duration = max(0, int(self._clock() - started_clock))
        return TaskSummary(
            status=status,
            phase=TaskPhase.FINALIZING,
            planned_visits=planned,
            completed_visits=len(results),
            succeeded=succeeded,
            failed=failed,
            outbound_ips=outbound_ips,
            clicked=sum(1 for item in results if item.clicked),
            captcha_solved=sum(1 for item in results if item.captcha_solved),
            started_at=started_at,
            finished_at=_now(),
            duration_seconds=duration,
            visit_results=results,
            error=error,
            dry_run=dry_run,
        )

    def _emit_terminal(self, hooks: TaskHooks, summary: TaskSummary) -> None:
        """推送终态事件（task.succeeded/failed/cancelled/timed_out）。"""
        mapping = {
            TaskState.SUCCEEDED: TaskEventType.TASK_SUCCEEDED,
            TaskState.FAILED: TaskEventType.TASK_FAILED,
            TaskState.CANCELLED: TaskEventType.TASK_CANCELLED,
            TaskState.TIMED_OUT: TaskEventType.TASK_TIMED_OUT,
        }
        event_type = mapping.get(summary.status, TaskEventType.TASK_FAILED)
        hooks.emit_event(
            TaskEvent(
                type=event_type,
                data={"summary": summary.model_dump(mode="json", exclude_none=True)},
            )
        )

    @staticmethod
    def _report_kernel_distribution(
        hooks: TaskHooks, results: list[VisitResult]
    ) -> None:
        """任务级内核分布与 mismatch 占比（计划书 §4.6）：追加一条 info 日志。

        不改 TaskSummary 的字段（终态事件载荷保持冻结），只在任务收尾时把
        「这一轮任务实际用了哪些内核、多少轮发生冲突」写进日志 sink；需要
        结构化统计时用 libs.kunkun_engine.observability 对 payload_json 聚合。
        """
        if not results:
            return
        summary = summarize_kernel_distribution(results)
        hooks.emit_log(
            "info",
            f"内核分布: {format_kernel_distribution(summary)}",
            summary,
        )


async def run_task(
    spec: TaskSpec,
    hooks: TaskHooks | None = None,
    cancel_token: CancelToken | None = None,
) -> TaskSummary:
    """模块级便捷入口：用默认 TaskRunner 执行一次任务。"""
    return await TaskRunner().run_task(spec, hooks, cancel_token)
