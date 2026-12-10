"""T6 Supervisor 与子进程执行器集成测试（计划书 3.2 / 4.2 / 9.1 节）。

覆盖验收口径：

1. 并发上限 2 时第 3 个任务保持 queued，直到有槽位才执行；
2. 取消运行中任务后 5s 内落 cancelled，子进程被回收（无残留进程）；
3. 超时任务落 timed_out 并记录阶段（phase）；
4. 重启后未完成任务被标 interrupted，retry 语义可用；
5. 队列上限返回 queue_full、单 token 并发、发 SIGTERM 不走取消时的 kill 兜底、
   执行器不可用时 failed + internal_error、事件/结果写入 SQLite。

设计：
- **不启动真实浏览器**：子进程执行器由 `runner_spec` 注入本文件生成的 fake runner
  （源码写到 `tmp_path` 并临时加入 `sys.path`，spawn 子进程会继承 sys.path）；
- **tmp DB 隔离**：每个用例用独立 `APISettings(data_dir=tmp_path)`；
- **同步用例 + asyncio.run**：仓库未引入 pytest-asyncio，避免新增依赖。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from api_service import storage
from api_service.config import APISettings
from api_service.supervisor import (
    QueueFullError,
    SqliteTaskWriter,
    TaskEventWriter,
    TaskNotTerminalError,
    TaskResultWriter,
    TaskSupervisor,
    claim_queued_task,
    create_task_row,
    get_task_record,
)
from libs.kunkun_engine.errors import ErrCode
from libs.kunkun_engine.spec import TaskEventType, TaskPhase, TaskSpec, TaskState

# --------------------------------------------------------------------------- #
# 子进程 fake runner 源码（写到 tmp_path，通过 runner_spec=module:attr 注入）
# --------------------------------------------------------------------------- #

FAKE_RUNNER_SOURCE = '''\
"""T6 集成测试用的子进程 fake runner：不启动任何浏览器。"""

from __future__ import annotations

import asyncio
import os
import time

from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.spec import (
    TaskEvent,
    TaskEventType,
    TaskPhase,
    TaskSpec,
    TaskState,
    TaskSummary,
    VisitResult,
)


def _sleep_seconds(default: float = 1.0) -> float:
    """fake 任务执行时长（测试通过环境变量调节，子进程继承父进程环境）。"""
    try:
        return max(0.0, float(os.environ.get("KUNKUN_FAKE_SLEEP_SECONDS", default)))
    except (TypeError, ValueError):
        return default


def _succeeded_summary() -> TaskSummary:
    """构造一个成功摘要（最小集）。"""
    return TaskSummary(
        status=TaskState.SUCCEEDED,
        phase=TaskPhase.FINALIZING,
        planned_visits=1,
        completed_visits=1,
        succeeded=1,
        outbound_ips=["203.0.113.7"],
    )


def _result(spec: TaskSpec) -> VisitResult:
    """构造一轮结果（验证 ResultSink 落库）。"""
    return VisitResult(
        visit_index=1,
        target_url=spec.resolved_urls[0],
        dwell_seconds=1,
        outbound_ip="203.0.113.7",
    )


async def run_sleep_task(spec, hooks, cancel_token):
    """睡一段时间后成功；用于并发/排队/事件用例。"""
    hooks.emit_event(
        TaskEvent(type=TaskEventType.TASK_PHASE, data={"phase": TaskPhase.VISITS.value})
    )
    hooks.emit_log("info", "fake runner 开始执行")
    await asyncio.sleep(_sleep_seconds())
    hooks.emit_result(_result(spec))
    return _succeeded_summary()


async def run_cancellable_task(spec, hooks, cancel_token):
    """响应取消信号：取消后返回 cancelled 摘要（模拟真实引擎的可中断点）。"""
    hooks.emit_event(
        TaskEvent(type=TaskEventType.TASK_PHASE, data={"phase": TaskPhase.RUNNING.value})
    )
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if cancel_token.cancelled:
            return TaskSummary(
                status=TaskState.CANCELLED,
                phase=TaskPhase.FINALIZING,
                error=TaskError.from_code(ErrCode.CANCELLED, "fake runner 收到取消信号"),
            )
        await asyncio.sleep(0.02)
    return _succeeded_summary()


async def run_stubborn_task(spec, hooks, cancel_token):
    """故意忽略取消信号：验证 supervisor 在 SIGTERM 宽限期后会 kill。"""
    hooks.emit_event(
        TaskEvent(type=TaskEventType.TASK_PHASE, data={"phase": TaskPhase.RUNNING.value})
    )
    await asyncio.sleep(30.0)
    return _succeeded_summary()
'''

#: fake runner 模块名（写到 tmp_path 后加入 sys.path）
FAKE_RUNNER_MODULE = "t6_fake_runner"

#: 进程被回收的等待上限（秒）
TERMINAL_TIMEOUT_SECONDS = 40.0


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


def build_spec(**overrides: object) -> TaskSpec:
    """构造一个合法的 TaskSpec（默认单个 https 目标）。"""
    payload: dict[str, Any] = {
        "target": {"url": "https://example.com/landing"},
        "browser": {"tag": "t6-test"},
    }
    payload.update(overrides)
    return TaskSpec.model_validate(payload)


def install_fake_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """把 fake runner 写到 tmp_path 并加入 sys.path，返回 `module:attr` 前缀。"""
    module_dir = tmp_path / "fake_runner"
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / f"{FAKE_RUNNER_MODULE}.py").write_text(
        FAKE_RUNNER_SOURCE, encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(module_dir))
    return FAKE_RUNNER_MODULE


def pid_is_alive(pid: int | None) -> bool:
    """判断进程是否仍存在（POSIX 用 kill(pid, 0)；已回收的进程返回 False）。"""
    if pid is None:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - 权限不足视为存活
        return True
    return True


async def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = TERMINAL_TIMEOUT_SECONDS,
    interval: float = 0.02,
    description: str = "条件",
) -> Any:
    """轮询等待 predicate 为真；超时抛 AssertionError（带描述便于定位）。"""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"等待{description}超时（{timeout}s），最后结果={last!r}")


def task_status(supervisor: TaskSupervisor, task_id: str) -> TaskState | None:
    """读取任务状态（不存在返回 None）。"""
    record = supervisor.get_task(task_id)
    return None if record is None else record.status


def event_types(db_path: Path, task_id: str) -> list[str]:
    """按 seq 顺序返回任务事件类型列表。"""
    conn = storage.get_connection(db_path)
    rows = conn.execute(
        "SELECT type FROM task_events WHERE task_id = ? ORDER BY seq", (task_id,)
    ).fetchall()
    return [str(row[0]) for row in rows]


def active_state_count(supervisor: TaskSupervisor, task_ids: list[str]) -> int:
    """同步辅助：返回当前活动（preparing+running）任务数，供轮询统计并发峰值。"""
    running = 0
    for task_id in task_ids:
        record = supervisor.get_task(task_id)
        if record is not None and record.status in {
            TaskState.PREPARING,
            TaskState.RUNNING,
        }:
            running += 1
    return running


class RecordingEventWriter:
    """测试用 fake TaskEventWriter：只把父进程生命周期事件记到内存。"""

    def __init__(self, sink: list[dict[str, Any]], task_id: str) -> None:
        self._sink = sink
        self._task_id = task_id

    def write_event(
        self,
        event_type: TaskEventType | str,
        *,
        data: dict[str, Any] | None = None,
        phase: TaskPhase | str | None = None,
        visit_index: int | None = None,
    ) -> int:
        """记录事件并返回伪 seq。"""
        type_value = (
            event_type.value if isinstance(event_type, TaskEventType) else str(event_type)
        )
        phase_value = phase.value if isinstance(phase, TaskPhase) else phase
        self._sink.append(
            {
                "task_id": self._task_id,
                "type": type_value,
                "data": dict(data or {}),
                "phase": phase_value,
                "visit_index": visit_index,
            }
        )
        return len(self._sink)


@pytest.fixture
def fake_runner_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """每个用例独立安装 fake runner 模块并返回模块名。"""
    return install_fake_runner(tmp_path, monkeypatch)


def close_db(settings: APISettings) -> None:
    """关闭当前线程的 SQLite 连接（避免测试间句柄残留）。"""
    storage.close_connections(settings.db_path)


# --------------------------------------------------------------------------- #
# 1. 并发上限 / 排队
# --------------------------------------------------------------------------- #


def test_concurrency_limit_keeps_third_task_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """并发 2 时只允许 2 个任务活动，第 3 个保持 queued 直到出现空槽。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "1.2")
    settings = make_settings(
        tmp_path, max_concurrency=2, token_concurrency=2, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        try:
            task_ids = [
                await supervisor.submit(
                    build_spec(browser={"tag": f"t6-concurrency-{index}"}),
                    token_id=f"tok_{index}",
                )
                for index in range(3)
            ]

            # 先等到前两个进入活动态：此时第三个必须还在 queued
            await wait_until(
                lambda: active_state_count(supervisor, task_ids) == 2,
                description="前两个任务进入活动态",
            )
            assert task_status(supervisor, task_ids[2]) is TaskState.QUEUED
            assert supervisor.pending_count == 1

            # 停留观察窗口内（远小于 fake sleep 1.2s）仍然只有 2 个活动
            await asyncio.sleep(0.4)
            assert active_state_count(supervisor, task_ids) == 2
            assert task_status(supervisor, task_ids[2]) is TaskState.QUEUED

            # 等全部终态，统计并发峰值
            observed_peak = 0
            deadline = time.monotonic() + TERMINAL_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                running = active_state_count(supervisor, task_ids)
                observed_peak = max(observed_peak, running)
                records = [supervisor.get_task(task_id) for task_id in task_ids]
                if all(record is not None and record.is_terminal for record in records):
                    break
                await asyncio.sleep(0.02)
            else:  # pragma: no cover - 只有超时才走到这里
                raise AssertionError("等待三个任务全部结束超时")

            assert observed_peak == 2
            for task_id in task_ids:
                record = supervisor.get_task(task_id)
                assert record is not None
                assert record.status is TaskState.SUCCEEDED
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 2. 队列上限
# --------------------------------------------------------------------------- #


def test_queue_full_raises_queue_full_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """活动任务数达到 KUNKUN_API_QUEUE_SIZE 时，再提交抛 429 queue_full。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "1.2")
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=2, queue_size=2
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        task_ids: list[str] = []
        try:
            task_ids.append(await supervisor.submit(build_spec()))
            task_ids.append(await supervisor.submit(build_spec()))
            with pytest.raises(QueueFullError) as excinfo:
                await supervisor.submit(build_spec())
            assert excinfo.value.err_code is ErrCode.QUEUE_FULL
            assert excinfo.value.http_status == 429
            # 队列满时不能留下第 3 行
            assert storage.count_tasks_by_status(
                ["queued", "preparing", "running"], settings.db_path
            ) == 2
        finally:
            for task_id in task_ids:
                await supervisor.cancel(task_id, wait=False)
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 3. 单 token 并发
# --------------------------------------------------------------------------- #


def test_per_token_concurrency_default_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """同一 token 的活动任务数受 token_concurrency 限制，另一个 token 不受影响。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "0.9")
    settings = make_settings(
        tmp_path, max_concurrency=2, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        try:
            first = await supervisor.submit(build_spec(), token_id="tok_same")
            second = await supervisor.submit(build_spec(), token_id="tok_same")

            await wait_until(
                lambda: active_state_count(supervisor, [first, second]) == 1,
                description="同一 token 的第一个任务进入活动态",
            )
            assert task_status(supervisor, second) is TaskState.QUEUED

            first_record = await supervisor.wait_for_terminal(
                first, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert first_record.status is TaskState.SUCCEEDED
            second_record = await supervisor.wait_for_terminal(
                second, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert second_record.status is TaskState.SUCCEEDED
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 4. 取消运行中任务
# --------------------------------------------------------------------------- #


def test_cancel_running_task_cancelled_within_5s_and_process_reaped(
    tmp_path: Path, fake_runner_module: str
) -> None:
    """取消运行中任务：5s 内落 cancelled，子进程被回收，无残留进程。"""
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_cancellable_task",
            poll_interval=0.05,
            cancel_grace_seconds=2.0,
        )
        await supervisor.start()
        try:
            task_id = await supervisor.submit(build_spec(), token_id="tok_cancel")
            await wait_until(
                lambda: task_status(supervisor, task_id) is TaskState.RUNNING,
                description="任务进入 running",
            )
            record = supervisor.get_task(task_id)
            assert record is not None
            pid = record.pid
            assert pid is not None

            started = time.monotonic()
            cancelled = await supervisor.cancel(task_id, wait=True, timeout=6.0)
            elapsed = time.monotonic() - started

            assert cancelled.status is TaskState.CANCELLED
            assert elapsed < 5.0, f"取消耗时 {elapsed:.2f}s 超过 5s 验收口径"
            assert supervisor.live_processes() == {}
            assert not pid_is_alive(pid)
            assert "task.cancelled" in event_types(settings.db_path, task_id)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


def test_cancel_queued_task_marks_cancelled_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """排队中的任务取消：立即落 cancelled（不启子进程），不影响正在跑的任务。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "0.8")
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=2, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        try:
            running = await supervisor.submit(build_spec(), token_id="tok_a")
            queued = await supervisor.submit(build_spec(), token_id="tok_b")
            await wait_until(
                lambda: task_status(supervisor, running) is TaskState.RUNNING,
                description="第一个任务进入 running",
            )
            assert task_status(supervisor, queued) is TaskState.QUEUED

            record = await supervisor.cancel(queued, wait=True, timeout=5.0)
            assert record.status is TaskState.CANCELLED
            assert supervisor.pending_count == 0
            assert task_status(supervisor, running) is not TaskState.CANCELLED

            running_record = await supervisor.wait_for_terminal(
                running, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert running_record.status is TaskState.SUCCEEDED
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 5. 超时
# --------------------------------------------------------------------------- #


def test_timeout_marks_timed_out_and_records_phase(
    tmp_path: Path, fake_runner_module: str
) -> None:
    """超过 limits.timeout_seconds：落 timed_out，并记录超时瞬间的阶段。"""
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_cancellable_task",
            poll_interval=0.05,
            cancel_grace_seconds=1.0,
            # 运维上限：把 spec 默认的 900s 钳到 4s，避免测试等 15 分钟
            max_timeout_seconds=4.0,
        )
        await supervisor.start()
        try:
            task_id = await supervisor.submit(build_spec(), token_id="tok_timeout")
            await wait_until(
                lambda: task_status(supervisor, task_id) is TaskState.RUNNING,
                description="任务进入 running",
            )
            await wait_until(
                lambda: (
                    supervisor.get_task(task_id) is not None
                    and supervisor.get_task(task_id).phase is TaskPhase.RUNNING
                ),
                description="任务阶段推进到 running（供超时记录）",
            )

            record = await supervisor.wait_for_terminal(
                task_id, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert record.status is TaskState.TIMED_OUT
            assert record.error_code == ErrCode.TASK_TIMEOUT.value
            assert record.phase is TaskPhase.RUNNING, f"阶段未记录: {record.phase}"
            assert record.summary is not None
            assert record.summary.get("status") == TaskState.TIMED_OUT.value
            assert supervisor.live_processes() == {}
            assert not pid_is_alive(record.pid)
            assert "task.timed_out" in event_types(settings.db_path, task_id)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 6. 取消升级到 kill
# --------------------------------------------------------------------------- #


def test_cancel_escalates_to_kill_when_worker_ignores_sigterm(
    tmp_path: Path, fake_runner_module: str
) -> None:
    """子进程忽略 SIGTERM 时，宽限期后 supervisor 强制 kill 并落 cancelled。"""
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_stubborn_task",
            poll_interval=0.05,
            cancel_grace_seconds=0.8,
        )
        await supervisor.start()
        try:
            task_id = await supervisor.submit(build_spec(), token_id="tok_kill")
            await wait_until(
                lambda: task_status(supervisor, task_id) is TaskState.RUNNING,
                description="任务进入 running",
            )
            record = supervisor.get_task(task_id)
            assert record is not None
            pid = record.pid

            started = time.monotonic()
            cancelled = await supervisor.cancel(task_id, wait=True, timeout=8.0)
            elapsed = time.monotonic() - started

            assert cancelled.status is TaskState.CANCELLED
            assert elapsed < 5.0
            assert supervisor.live_processes() == {}
            assert not pid_is_alive(pid)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 7. 重启恢复 + retry
# --------------------------------------------------------------------------- #


def test_restart_marks_interrupted_and_retry_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """启动时把 queued/preparing/running 标 interrupted；retry 复用 spec 生成新任务并跑成功。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "0.1")
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )
    storage.init_db(settings.db_path)
    spec = build_spec(browser={"tag": "t6-restart"})
    seeded: dict[TaskState, str] = {}
    for state in (TaskState.QUEUED, TaskState.PREPARING, TaskState.RUNNING):
        seeded[state] = create_task_row(
            spec=spec,
            db_path=settings.db_path,
            task_id=f"tsk_seed_{state.value}",
            status=state,
        )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        try:
            for state, task_id in seeded.items():
                record = supervisor.get_task(task_id)
                assert record is not None
                assert record.status is TaskState.INTERRUPTED, f"{state} 未被标记 interrupted"
                assert record.finished_at is not None
                assert record.error_message

            original = supervisor.get_task(seeded[TaskState.RUNNING])
            assert original is not None

            # retry：新 task_id + 相同 spec_digest，原任务保持不变
            new_task_id = await supervisor.retry(seeded[TaskState.RUNNING])
            assert new_task_id != seeded[TaskState.RUNNING]
            retried = await supervisor.wait_for_terminal(
                new_task_id, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert retried.status is TaskState.SUCCEEDED
            assert retried.spec_digest == original.spec_digest
            still_interrupted = supervisor.get_task(seeded[TaskState.RUNNING])
            assert still_interrupted is not None
            assert still_interrupted.status is TaskState.INTERRUPTED

            # 活动态任务不允许 retry
            active_id = await supervisor.submit(build_spec())
            with pytest.raises(TaskNotTerminalError):
                await supervisor.retry(active_id)
            await supervisor.cancel(active_id, wait=False)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


# --------------------------------------------------------------------------- #
# 8. 原子领取 / 执行器不可用 / 事件接口
# --------------------------------------------------------------------------- #


def test_claim_queued_task_is_atomic(tmp_path: Path) -> None:
    """BEGIN IMMEDIATE 原子领取：同一条 queued 只能被领取一次。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    task_id = create_task_row(
        spec=build_spec(), db_path=settings.db_path, task_id="tsk_claim_once"
    )
    try:
        assert claim_queued_task(task_id, settings.db_path) is True
        assert claim_queued_task(task_id, settings.db_path) is False
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        assert record.status is TaskState.PREPARING
        assert record.started_at is not None
    finally:
        close_db(settings)


def test_missing_runner_marks_failed_internal_error(
    tmp_path: Path,
) -> None:
    """runner_spec 指向不存在模块时：任务落 failed + internal_error（不悬挂 running）。"""
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec="t6_missing_runner_module:run_task",
            poll_interval=0.05,
        )
        await supervisor.start()
        try:
            task_id = await supervisor.submit(build_spec())
            record = await supervisor.wait_for_terminal(
                task_id, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert record.status is TaskState.FAILED
            assert record.error_code == ErrCode.INTERNAL_ERROR.value
            assert record.error_message is not None
            assert "任务执行器不可用" in record.error_message
            assert supervisor.live_processes() == {}
            assert "task.failed" in event_types(settings.db_path, task_id)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


def test_event_writer_fake_and_sqlite_sink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """父进程生命周期事件走 fake TaskEventWriter；子进程事件/结果真实写 SQLite。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "0.1")
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )
    recorded: list[dict[str, Any]] = []

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
            event_writer_factory=lambda task_id: RecordingEventWriter(recorded, task_id),
        )
        await supervisor.start()
        try:
            task_id = await supervisor.submit(build_spec())
            record = await supervisor.wait_for_terminal(
                task_id, timeout=TERMINAL_TIMEOUT_SECONDS
            )
            assert record.status is TaskState.SUCCEEDED

            parent_types = [item["type"] for item in recorded]
            assert "task.queued" in parent_types
            assert "task.started" in parent_types
            # 终态事件由子进程写 SQLite（父进程只在超时/取消/异常退出时补写），
            # 因此 fake 写入器只应看到 queued/started 这类生命周期事件。
            assert "task.succeeded" not in parent_types
            assert all(item["task_id"] == task_id for item in recorded)

            # 子进程侧：phase 事件 + 终态事件 + 一轮结果
            db_types = event_types(settings.db_path, task_id)
            assert "task.phase" in db_types
            assert "task.succeeded" in db_types
            conn = storage.get_connection(settings.db_path)
            result_row = conn.execute(
                "SELECT COUNT(*) FROM task_results WHERE task_id = ?", (task_id,)
            ).fetchone()
            assert result_row is not None and int(result_row[0]) == 1

            # 协议契合：默认 SQLite 写入器同时满足事件/结果写入接口
            writer = SqliteTaskWriter(settings.db_path, task_id)
            assert isinstance(writer, TaskEventWriter)
            assert isinstance(writer, TaskResultWriter)
        finally:
            await supervisor.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)


def test_stop_terminates_live_child_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_runner_module: str
) -> None:
    """stop() 必须回收所有子进程，避免测试/服务退出后留下孤儿浏览器进程。"""
    monkeypatch.setenv("KUNKUN_FAKE_SLEEP_SECONDS", "5.0")
    settings = make_settings(
        tmp_path, max_concurrency=1, token_concurrency=1, queue_size=10
    )

    async def scenario() -> None:
        supervisor = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
            cancel_grace_seconds=0.8,
        )
        await supervisor.start()
        task_id = await supervisor.submit(build_spec())
        await wait_until(
            lambda: task_status(supervisor, task_id) is TaskState.RUNNING,
            description="任务进入 running",
        )
        record = supervisor.get_task(task_id)
        assert record is not None
        pid = record.pid

        await supervisor.stop()
        assert supervisor.live_processes() == {}
        assert not pid_is_alive(pid)

        # 正常 stop 不覆盖终态：残留的活动行会在下次 start() 时标 interrupted
        restarted = TaskSupervisor(
            settings,
            runner_spec=f"{fake_runner_module}:run_sleep_task",
            poll_interval=0.05,
        )
        await restarted.start()
        try:
            latest = restarted.get_task(task_id)
            assert latest is not None
            assert latest.status in {
                TaskState.INTERRUPTED,
                TaskState.CANCELLED,
                TaskState.SUCCEEDED,
            }
        finally:
            await restarted.stop()

    try:
        asyncio.run(scenario())
    finally:
        close_db(settings)
