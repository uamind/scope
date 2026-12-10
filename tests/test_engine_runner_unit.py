"""引擎 runner（libs/kunkun_engine/runner.py）单元测试。

用 fake session 跑端到端：3 次访问成功聚合、单轮失败、取消、超时、计划失败、
会话异常收敛；不启动真实浏览器。
"""

import asyncio
from pathlib import Path

import pytest

from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.hooks import AsyncioCancelToken, TaskHooks
from libs.kunkun_engine.planner import PlanBundle, PlanError
from libs.kunkun_engine.runner import TaskRunner
from libs.kunkun_engine.session import SessionResult
from libs.kunkun_engine.spec import (
    BrowserEngine,
    PlannedDevice,
    PlannedVisit,
    TaskEventType,
    TaskPlan,
    TaskSpec,
    TaskState,
    VisitStatus,
    spec_digest,
)


class RecordingProgress:
    """收集 task 事件，模拟服务层事件表/SSE sink。"""

    def __init__(self) -> None:
        self.events = []

    def on_event(self, event) -> None:
        self.events.append(event)


class RecordingResult:
    """收集单轮结果，模拟结果表/报告 sink。"""

    def __init__(self) -> None:
        self.results = []

    def on_result(self, result) -> None:
        self.results.append(result)


def _spec(**overrides) -> TaskSpec:
    """构造 3 轮微信访问的最小 spec（停留 1 秒、间隔 0，便于快速单测）。"""
    payload = {
        "target": {"url": "https://example.test/landing"},
        "scan_mode": "wechat",
        "visits": {
            "task_count": 3,
            "scan_count": {"min": 1, "max": 1},
            "scan_once_ratio": 1.0,
        },
        "dwell": {"min_seconds": 1, "max_seconds": 1},
        "interval": {"min_seconds": 0, "max_seconds": 0},
        "device": {"android_ratio": 0.5, "engine": "chromium"},
    }
    payload.update(overrides)
    return TaskSpec(**payload)


def _device(index: int) -> dict:
    """最小完整设备记录（session 需要 width/height/renderer）。"""
    return {
        "userAgent": f"UA-{index}",
        "platform": "Android",
        "width": 393,
        "height": 873,
        "pixelRatio": 3.0,
        "renderer": "Adreno (TM) 740",
    }


def _bundle(spec: TaskSpec, count: int = 3) -> PlanBundle:
    """构造与 spec 一致的 3 轮计划（visit_index/target/device 齐备）。"""
    visits = [
        PlannedVisit(
            visit_index=index + 1,
            target_url="https://example.test/landing",
            device=PlannedDevice(
                id=f"wechat-android-{index:03d}",
                platform="Android",
                user_agent=f"UA-{index}",
                engine=BrowserEngine.CHROMIUM,
            ),
            proxy=None,
            scan_count=1,
            dwell_seconds=1,
            interval_seconds=0,
        )
        for index in range(count)
    ]
    plan = TaskPlan(
        spec=spec,
        spec_digest=spec_digest(spec),
        scan_mode=spec.scan_mode,
        targets=["https://example.test/landing"],
        visits=visits,
    )
    return PlanBundle(plan=plan, devices=[_device(index) for index in range(count)])


def _plan_builder(spec: TaskSpec, bundle: PlanBundle):
    """返回固定计划的 plan_builder（跳过真实设备池）。"""

    def build(_spec: TaskSpec) -> PlanBundle:
        assert _spec is spec
        return bundle

    return build


def _hooks():
    """构造带录制 sink 的 TaskHooks。"""
    progress = RecordingProgress()
    result = RecordingResult()
    return TaskHooks(progress=progress, result=result), progress, result


def test_run_task_executes_three_visits_and_aggregates_summary(tmp_path):
    """fake session 跑完 3 次访问并聚合 summary / 事件 / 结果。"""
    spec = _spec()
    bundle = _bundle(spec)
    calls = []

    async def fake_session(
        _spec_, device, proxy, ctx, _hooks_, _cancel, *, visit=None
    ) -> SessionResult:
        calls.append((visit.visit_index, device, proxy, ctx))
        return SessionResult(
            ok=True,
            outbound_ip=f"203.0.113.{visit.visit_index}",
            landing_url="https://example.test/landing",
            clicked=visit.visit_index == 2,
            captcha_solved=False,
            dwell_seconds=visit.dwell_seconds,
        )

    hooks, progress, result_sink = _hooks()
    runner = TaskRunner(
        session_factory=fake_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-abc",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert [call[0] for call in calls] == [1, 2, 3]
    assert all(call[2] is None for call in calls)
    assert summary.status is TaskState.SUCCEEDED
    assert summary.planned_visits == 3
    assert summary.completed_visits == 3
    assert summary.succeeded == 3
    assert summary.failed == 0
    assert summary.outbound_ips == [
        "203.0.113.1",
        "203.0.113.2",
        "203.0.113.3",
    ]
    assert summary.clicked == 1
    assert summary.captcha_solved == 0
    assert summary.error is None
    assert summary.dry_run is False
    assert len(summary.visit_results) == 3
    assert all(item.status is VisitStatus.SUCCEEDED for item in summary.visit_results)
    assert summary.visit_results[0].user_agent == "UA-0"
    assert summary.visit_results[0].device is not None
    assert summary.visit_results[0].device.platform == "Android"

    events = [event.type for event in progress.events]
    assert events[0] is TaskEventType.TASK_STARTED
    assert TaskEventType.TASK_PHASE in events
    assert events.count(TaskEventType.VISIT_STARTED) == 3
    assert events.count(TaskEventType.VISIT_COMPLETED) == 3
    assert events[-1] is TaskEventType.TASK_SUCCEEDED
    assert len(result_sink.results) == 3

    for index in range(3):
        run_dir = tmp_path / "task-abc" / f"run-{index + 1}"
        assert run_dir.is_dir()
        ctx = calls[index][3]
        assert isinstance(ctx, TaskContext)
        assert ctx.trace_dir == str(run_dir)
        assert ctx.report_path.startswith(str(tmp_path / "task-abc"))
        assert ctx.scan_mode == "wechat"
        assert ctx.captcha_rate == 1.0


def test_run_task_dry_run_skips_sessions(tmp_path):
    """dry_run 只生成计划，不调用 session，但会推送成功终态。"""
    spec = _spec(dry_run=True)
    bundle = _bundle(spec)
    calls = []

    async def fake_session(*args, **kwargs):
        calls.append(args)
        return SessionResult(ok=True)

    hooks, progress, _ = _hooks()
    runner = TaskRunner(
        session_factory=fake_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-dry",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert calls == []
    assert summary.status is TaskState.SUCCEEDED
    assert summary.dry_run is True
    assert summary.planned_visits == 3
    assert summary.completed_visits == 0
    assert progress.events[-1].type is TaskEventType.TASK_SUCCEEDED


def test_run_task_aggregates_visit_failure(tmp_path):
    """第二轮失败：summary 记 failed=1，终态 failed，事件含 visit.failed。"""
    spec = _spec()
    bundle = _bundle(spec)

    async def fake_session(
        _spec_, device, proxy, ctx, _hooks_, _cancel, *, visit=None
    ) -> SessionResult:
        if visit.visit_index == 2:
            return SessionResult(
                ok=False,
                error=TaskError.from_code(
                    ErrCode.BROWSER_LAUNCH_FAILED, "浏览器启动失败（fake）"
                ),
            )
        return SessionResult(ok=True, outbound_ip="203.0.113.9")

    hooks, progress, result_sink = _hooks()
    runner = TaskRunner(
        session_factory=fake_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-fail",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert summary.status is TaskState.FAILED
    assert summary.planned_visits == 3
    assert summary.completed_visits == 3
    assert summary.succeeded == 2
    assert summary.failed == 1
    assert summary.error is not None
    assert summary.error.code is ErrCode.BROWSER_LAUNCH_FAILED
    assert progress.events[-1].type is TaskEventType.TASK_FAILED
    assert any(
        event.type is TaskEventType.VISIT_FAILED for event in progress.events
    )
    assert len(result_sink.results) == 3


def test_run_task_returns_cancelled_when_token_cancelled_midway(tmp_path):
    """取消令牌在第一轮中途生效：返回 cancelled，后续轮次不再执行。"""
    spec = _spec()
    bundle = _bundle(spec)
    token = AsyncioCancelToken()
    calls = []

    async def fake_session(
        _spec_, device, proxy, ctx, _hooks_, cancel, *, visit=None
    ) -> SessionResult:
        calls.append(visit.visit_index)
        cancel.cancel()
        return SessionResult(ok=True, outbound_ip="203.0.113.7")

    hooks, progress, _ = _hooks()
    runner = TaskRunner(
        session_factory=fake_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-cancel",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, token))

    assert calls == [1]
    assert summary.status is TaskState.CANCELLED
    assert summary.completed_visits == 1
    assert summary.error is not None
    assert summary.error.code is ErrCode.CANCELLED
    assert progress.events[-1].type is TaskEventType.TASK_CANCELLED


def test_run_task_times_out_with_injected_timeout(tmp_path):
    """超时：wait_for 中断慢 session，返回 timed_out（单测用注入的短超时）。"""
    spec = _spec()
    bundle = _bundle(spec)

    async def slow_session(*args, **kwargs) -> SessionResult:
        await asyncio.sleep(5)
        return SessionResult(ok=True)

    hooks, progress, _ = _hooks()
    runner = TaskRunner(
        session_factory=slow_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-timeout",
        timeout_seconds=0.05,
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert summary.status is TaskState.TIMED_OUT
    assert summary.error is not None
    assert summary.error.code is ErrCode.TASK_TIMEOUT
    assert summary.completed_visits == 0
    assert progress.events[-1].type is TaskEventType.TASK_TIMED_OUT


def test_run_task_maps_plan_error_to_failed_summary(tmp_path):
    """计划阶段失败（设备池为空）：不抛异常，summary 带稳定错误码。"""
    spec = _spec()

    def failing_plan_builder(_spec):
        raise PlanError(
            TaskError.from_code(ErrCode.DEVICE_POOL_EMPTY, "设备池为空（fake）")
        )

    hooks, progress, _ = _hooks()
    runner = TaskRunner(
        plan_builder=failing_plan_builder,
        run_root=tmp_path,
        run_id="task-plan-error",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert summary.status is TaskState.FAILED
    assert summary.error is not None
    assert summary.error.code is ErrCode.DEVICE_POOL_EMPTY
    assert summary.planned_visits == 0
    assert progress.events[-1].type is TaskEventType.TASK_FAILED


def test_run_task_converts_unexpected_session_exception(tmp_path):
    """session 抛未知异常：收敛为单轮 internal_error，其余轮次继续。"""
    spec = _spec()
    bundle = _bundle(spec)
    calls = []

    async def flaky_session(
        _spec_, device, proxy, ctx, _hooks_, _cancel, *, visit=None
    ) -> SessionResult:
        calls.append(visit.visit_index)
        if visit.visit_index == 2:
            raise RuntimeError("boom")
        return SessionResult(ok=True)

    hooks, progress, _ = _hooks()
    runner = TaskRunner(
        session_factory=flaky_session,
        plan_builder=_plan_builder(spec, bundle),
        run_root=tmp_path,
        run_id="task-flaky",
    )
    summary = asyncio.run(runner.run_task(spec, hooks, None))

    assert calls == [1, 2, 3]
    assert summary.status is TaskState.FAILED
    assert summary.succeeded == 2
    assert summary.failed == 1
    assert summary.error is not None
    assert summary.error.code is ErrCode.INTERNAL_ERROR


def test_default_run_root_is_the_shared_runs_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认 run_root 与 GUI 同一个 <运行期目录>/runs，且不会出现 runs/runs 嵌套（T3）。

    产物根的唯一真相是 libs/run_paths.runs_root()：引擎默认根必须复用它，
    而不是自己再拼一次 "runs"，否则会落到 <运行期目录>/runs/runs。
    """
    from libs import run_paths
    from libs.logtools import RUNNING_PATH

    engine_root = Path(TaskRunner()._run_root)

    # 1) 引擎默认根 == GUI 产物根 == <运行期目录>/runs
    assert engine_root == run_paths.runs_root() == Path(RUNNING_PATH) / "runs"
    assert engine_root.parent == Path(RUNNING_PATH)
    assert engine_root.name == "runs"

    # 2) GUI 任务目录与引擎任务目录都直接挂在同一个 runs/ 下（父目录就是它，
    #    父目录的父目录是运行期目录 —— 中间没有多套一层 runs/）
    gui_dir = run_paths.new_gui_task_dir("wechat", create=False)
    assert gui_dir.parent == engine_root
    assert gui_dir.parent.parent == Path(RUNNING_PATH)

    spec = _spec()
    run_dir = TaskRunner()._run_dir(spec)
    assert run_dir.parent == engine_root
    assert run_dir.parent.parent == Path(RUNNING_PATH)
    assert run_dir.name == spec_digest(spec)[:16]

    # 3) 单一真相：换掉 run_paths 的运行期目录，引擎默认根跟着变（不是各自硬编码）
    monkeypatch.setattr(run_paths, "RUNNING_PATH", Path("/tmp/kunkun-runtime"))
    assert Path(TaskRunner()._run_root) == Path("/tmp/kunkun-runtime/runs")


def test_explicit_api_run_root_is_not_replaced(tmp_path: Path) -> None:
    """API 链路显式传的 <data_dir>/runs 原样采用，不被默认根覆盖（T3）。"""
    api_root = tmp_path / "api" / "runs"
    runner = TaskRunner(run_root=api_root, run_id="task-1")

    assert Path(runner._run_root) == api_root
    assert runner._run_dir(_spec()) == api_root / "task-1"
