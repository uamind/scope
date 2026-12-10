"""任务队列 Supervisor 与子进程执行器（计划书 3.2 / 4.2 / 4.4 节）。

本模块是 API 服务进程内唯一的任务调度器，负责：

- **入队**：创建 `tasks` 行（queued），检查队列上限（超出抛 `QueueFullError`
  → 路由层映射为 429 `queue_full`），并写 `task.queued` 事件；
- **领取**：用 `BEGIN IMMEDIATE` 事务把 queued 原子改成 preparing
  （`claim_queued_task`），即使发生重复调度也只会有一次成功；
- **执行**：`asyncio.Semaphore(KUNKUN_API_MAX_CONCURRENCY)` 控制服务级并发，
  再按 `token_id` 控制单 token 并发（默认 1）；每个任务一个 `multiprocessing`
  spawn 子进程（target = `api_service.runner_worker.main`），子进程自己写
  SQLite 事件与结果，父进程只通过 SQLite 观察（计划书 3.2 节）；
- **看门狗**：按 `poll_interval`（默认 500ms）轮询子进程存活；到
  `limits.timeout_seconds` 落 `timed_out` 并记录阶段；用户取消走三级流程
  「DB `cancel_requested` → SIGTERM → 宽限期后 kill」；
- **重启恢复**：`start()` 把上次进程残留的 queued/preparing/running 统一标
  `interrupted`，调用方之后可用 `retry()` 基于原 spec 重新提交；
- **事件去重**：任务级事件（task.queued/task.started/终态）在同一任务内只落一条，
  引擎与调度器的重复写入被 `SqliteTaskWriter` 写事务内的判重丢弃（4.4 节 exactly-once）；
- **终态 webhook**：任务落终态且 `spec.output.callback_url` 存在时异步投递一次
  （失败只追加 callback_failed 事件，不改 tasks 行；T12 接线）；
- **子进程资源与日志**：spawn 期间临时设置 `KUNKUN_TASK_CHILD=1`，`start()` 后立刻还原，
  父进程环境不残留标记；`libs.logtools` 据此在子进程禁用 loguru enqueue sink，避免每次
  spawn 新建 POSIX 信号量在 macOS 上累积到 ENOSPC（T16）。子进程退出后统一 `join()`
  并 `close()` Process 对象释放 sentinel fd（本模块不使用 Queue/Pipe）。

终态不可变（计划书 4.2 节）：子进程/父进程写终态都用 `update_task_status(only_active=True)`，
只有「超时」是唯一允许把 running/cancelled 覆盖成 timed_out 的路径。

本模块不 import FastAPI、PySide6 或 `libs.KunScan`，父进程与子进程都可以安全导入；
子进程侧入口在 `api_service.runner_worker`。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import signal
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from multiprocessing.context import SpawnContext
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable
from uuid import uuid4

from loguru import logger

from api_service import storage
from api_service.config import APISettings
from api_service.models import now_rfc3339
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.spec import (
    ACTIVE_TASK_STATES,
    TaskEvent,
    TaskEventType,
    TaskPhase,
    TaskSpec,
    TaskState,
    VisitResult,
)
from libs.logtools import TASK_CHILD_ENV

__all__ = [
    "ACTIVE_TASK_STATE_VALUES",
    "DEFAULT_CANCEL_GRACE_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_TASK_TTL_SECONDS",
    "SINGLETON_TASK_EVENT_TYPES",
    "TERMINAL_TASK_STATE_VALUES",
    "QueueFullError",
    "SqliteTaskWriter",
    "SupervisorError",
    "TaskEventWriter",
    "TaskLogWriter",
    "TaskNotFoundError",
    "TaskNotTerminalError",
    "TaskRecord",
    "TaskResultWriter",
    "TaskSupervisor",
    "WebhookDeliverer",
    "claim_queued_task",
    "create_task_row",
    "get_task_record",
    "mark_cancel_requested",
    "read_cancel_requested",
    "recover_interrupted_tasks",
    "update_task_status",
]

#: 任务 ID 前缀，形如 `tsk_01jb8q2m4x`（计划书 5.3 节样例）
TASK_ID_PREFIX: Final[str] = "tsk_"
#: 活动态/终态的字符串值：拼 SQL 的 IN 子句用
ACTIVE_TASK_STATE_VALUES: Final[tuple[str, ...]] = tuple(
    state.value for state in ACTIVE_TASK_STATES
)
TERMINAL_TASK_STATE_VALUES: Final[tuple[str, ...]] = tuple(
    state.value for state in TaskState if state.is_terminal
)
#: 父进程轮询子进程的默认间隔（计划书 3.2 节：500ms 轮询 + sentinel）
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 0.5
#: 取消三级流程中 SIGTERM → kill 的默认宽限期（计划书 3.2 节：5s）
DEFAULT_CANCEL_GRACE_SECONDS: Final[float] = 5.0
#: 任务行的默认保留期：created_at + 7 天（计划书 5.3 节 expires_at 样例）
DEFAULT_TASK_TTL_SECONDS: Final[int] = 7 * 24 * 3600
#: 停止调度器时等待子进程退出的兜底秒数
STOP_JOIN_TIMEOUT_SECONDS: Final[float] = 2.0

#: 任务级单例事件：同一任务只落一条（计划书 4.4 节 exactly-once）。
#: 引擎与调度器都会发 task.started / 终态事件，靠这份白名单做写入侧去重；
#: visit.* / task.phase 等按轮次或阶段重复出现的事件不在其中。
SINGLETON_TASK_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        TaskEventType.TASK_QUEUED.value,
        TaskEventType.TASK_STARTED.value,
        TaskEventType.TASK_SUCCEEDED.value,
        TaskEventType.TASK_FAILED.value,
        TaskEventType.TASK_CANCELLED.value,
        TaskEventType.TASK_TIMED_OUT.value,
    }
)

#: 终态 webhook 投递器签名：只接收 task_id，返回投递结果（供测试注入替身）
WebhookDeliverer = Callable[[str], Awaitable[Any]]


class SupervisorError(RuntimeError):
    """调度层业务异常：携带稳定错误码，供路由层映射成统一错误信封。

    本模块刻意不 import `api_service.errors`（它会拉起 FastAPI），
    子进程导入调度模块时保持轻量；路由层用 `err_code` / `http_status`
    / `to_task_error()` 即可转换为 `ApiError`。
    """

    err_code: ErrCode = ErrCode.INTERNAL_ERROR
    http_status: int = 500
    hint: str | None = None

    def to_task_error(self, *, retriable: bool | None = None) -> TaskError:
        """转换成契约层 `TaskError`（复用其信封序列化逻辑）。"""
        return TaskError.from_code(
            self.err_code, str(self), hint=self.hint, retriable=retriable
        )


class QueueFullError(SupervisorError):
    """队列已满：路由层应返回 429 `queue_full`（计划书 3.2 / 9.2 节第 5 项）。"""

    err_code: ErrCode = ErrCode.QUEUE_FULL
    http_status: int = 429
    hint: str | None = "请等待运行中的任务结束后重试，或调大 KUNKUN_API_QUEUE_SIZE"

    def __init__(self, depth: int, limit: int) -> None:
        super().__init__(
            f"任务队列已满（{depth}/{limit}），请稍后重试或等待运行中的任务结束"
        )
        self.depth = depth
        self.limit = limit


class TaskNotFoundError(SupervisorError):
    """任务不存在：路由层映射 404 `not_found`。"""

    err_code: ErrCode = ErrCode.NOT_FOUND
    http_status: int = 404
    hint: str | None = "请确认 task_id 是否正确，或先 GET /api/v1/tasks 列表"

    def __init__(self, task_id: str) -> None:
        super().__init__(f"任务不存在：{task_id}")
        self.task_id = task_id


class TaskNotTerminalError(SupervisorError):
    """任务仍在执行，不允许 retry（计划书 4.2 节：终态不可变、重跑生成新 task_id）。"""

    err_code: ErrCode = ErrCode.INVALID_SPEC
    http_status: int = 422
    hint: str | None = "请等待任务结束后再调用 retry，或先 POST /cancel 取消该任务"

    def __init__(self, task_id: str, status: TaskState) -> None:
        super().__init__(f"任务尚未结束（status={status.value}），无法 retry：{task_id}")
        self.task_id = task_id
        self.status = status


# --------------------------------------------------------------------------- #
# 任务记录与 SQLite 仓储
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TaskRecord:
    """`tasks` 表一行对应的只读视图（路由层/测试复用）。

    只暴露调度与生命周期需要的字段；结果最小集在 `task_results` 表（T8 读取）。
    """

    task_id: str
    status: TaskState
    phase: TaskPhase | None
    tag: str | None
    spec_json: str
    spec_digest: str
    dry_run: bool
    cancel_requested: bool
    pid: int | None
    exit_code: int | None
    error_code: str | None
    error_message: str | None
    summary: dict[str, Any] | None
    progress: dict[str, Any] | None
    token_id: str | None
    client_ip: str | None
    request_id: str | None
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    expires_at: str | None

    @property
    def is_terminal(self) -> bool:
        """是否已到终态（终态不可变）。"""
        return self.status.is_terminal

    @property
    def spec(self) -> TaskSpec:
        """把库里的 `spec_json` 解析回 TaskSpec（retry / 子进程使用）。"""
        return TaskSpec.model_validate_json(self.spec_json)

    @property
    def error(self) -> TaskError | None:
        """把 `error_code/error_message` 还原成 TaskError；无错误返回 None。"""
        if not self.error_code:
            return None
        try:
            code = ErrCode(self.error_code)
        except ValueError:
            code = ErrCode.INTERNAL_ERROR
        return TaskError.from_code(code, self.error_message or code.value)


def _new_task_id() -> str:
    """生成任务 ID：`tsk_` + 12 位随机 hex。"""
    return f"{TASK_ID_PREFIX}{uuid4().hex[:12]}"


def _rfc3339_after(seconds: int) -> str:
    """返回当前本地时间 + `seconds` 秒的 RFC3339 文本。"""
    moment = datetime.now().astimezone() + timedelta(seconds=int(seconds))
    return moment.isoformat(timespec="seconds")


def _loads_mapping(raw: Any) -> dict[str, Any] | None:
    """把库里的 JSON 文本解析成 dict；非法或非对象返回 None。"""
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _record_phase(raw: Any) -> TaskPhase | None:
    """把库里的 phase 文本解析成 TaskPhase；未知值返回 None（不阻断状态机）。"""
    if not raw:
        return None
    try:
        return TaskPhase(str(raw))
    except ValueError:
        logger.warning("忽略未知任务阶段: {}", raw)
        return None


def _row_to_record(row: sqlite3.Row | None) -> TaskRecord | None:
    """sqlite3.Row → TaskRecord（None 原样返回）。"""
    if row is None:
        return None
    return TaskRecord(
        task_id=str(row["task_id"]),
        status=TaskState(str(row["status"])),
        phase=_record_phase(row["phase"]),
        tag=row["tag"],
        spec_json=str(row["spec_json"]),
        spec_digest=str(row["spec_digest"]),
        dry_run=bool(row["dry_run"]),
        cancel_requested=bool(row["cancel_requested"]),
        pid=row["pid"],
        exit_code=row["exit_code"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        summary=_loads_mapping(row["summary_json"]),
        progress=_loads_mapping(row["progress_json"]),
        token_id=row["token_id"],
        client_ip=row["client_ip"],
        request_id=row["request_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        expires_at=row["expires_at"],
    )


def get_task_record(
    task_id: str, db_path: str | Path | None = None
) -> TaskRecord | None:
    """按 task_id 读取任务记录；不存在返回 None。"""
    conn = storage.get_connection(db_path)
    row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    return _row_to_record(row)


def _active_task_count(conn: sqlite3.Connection) -> int:
    """统计活动态任务数（queued/preparing/running），用于队列上限判断。"""
    placeholders = ",".join("?" for _ in ACTIVE_TASK_STATE_VALUES)
    row = conn.execute(
        f"SELECT COUNT(*) FROM tasks WHERE status IN ({placeholders})",
        ACTIVE_TASK_STATE_VALUES,
    ).fetchone()
    return 0 if row is None else int(row[0])


def create_task_row(
    *,
    spec: TaskSpec,
    db_path: str | Path | None = None,
    task_id: str | None = None,
    token_id: str | None = None,
    client_ip: str | None = None,
    request_id: str | None = None,
    tag: str | None = None,
    status: TaskState = TaskState.QUEUED,
    queue_size: int | None = None,
) -> str:
    """插入一条任务行并返回 task_id（queued；测试也可直接指定 status 造历史行）。

    `queue_size` 不为 None 时，在同一个 `BEGIN IMMEDIATE` 事务里统计活动态任务数，
    达到上限就抛 `QueueFullError`，避免并发提交瞬间突破队列上限。
    """
    resolved_id = task_id or _new_task_id()
    digest = spec.digest()
    now = now_rfc3339()
    expires_at = _rfc3339_after(DEFAULT_TASK_TTL_SECONDS)
    state_value = status.value if isinstance(status, TaskState) else str(status)

    attempts = 1 if task_id is not None else 3
    last_error: sqlite3.IntegrityError | None = None
    for _ in range(attempts):
        candidate = resolved_id if task_id is not None else _new_task_id()
        conn = storage.get_connection(db_path)
        try:
            with storage.transaction(conn, immediate=True):
                if queue_size is not None:
                    depth = _active_task_count(conn)
                    if depth >= int(queue_size):
                        raise QueueFullError(depth, int(queue_size))
                conn.execute(
                    """
                    INSERT INTO tasks(
                        task_id, status, phase, tag, spec_json, spec_digest, dry_run,
                        token_id, client_ip, request_id, created_at, updated_at, expires_at
                    ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        candidate,
                        state_value,
                        tag,
                        spec.canonical_json(),
                        digest,
                        1 if spec.dry_run else 0,
                        token_id,
                        client_ip,
                        request_id,
                        now,
                        now,
                        expires_at,
                    ),
                )
            return candidate
        except sqlite3.IntegrityError as exc:  # 极小概率的 task_id 撞车
            last_error = exc
            logger.warning("任务 ID 冲突，重新生成: {}", candidate)
    raise SupervisorError(f"创建任务失败：{last_error}")


def claim_queued_task(
    task_id: str, db_path: str | Path | None = None
) -> bool:
    """原子领取：queued → preparing（`BEGIN IMMEDIATE`，计划书 3.2 节）。"""
    now = now_rfc3339()
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        cursor = conn.execute(
            """
            UPDATE tasks
               SET status = ?, phase = ?, started_at = COALESCE(started_at, ?), updated_at = ?
             WHERE task_id = ? AND status = ?
            """,
            (
                TaskState.PREPARING.value,
                TaskPhase.PREPARING.value,
                now,
                now,
                task_id,
                TaskState.QUEUED.value,
            ),
        )
        return cursor.rowcount == 1


def update_task_status(
    task_id: str,
    status: TaskState,
    *,
    db_path: str | Path | None = None,
    phase: TaskPhase | str | None = None,
    summary: Mapping[str, Any] | None = None,
    error: TaskError | None = None,
    exit_code: int | None = None,
    pid: int | None = None,
    only_active: bool = True,
    finished_at: str | None = None,
) -> bool:
    """更新任务状态与终态字段；返回是否命中一行。

    `only_active=True` 时只允许从活动态迁移，保证终态不可变；
    只有 supervisor 的超时收口会传 `only_active=False`（running/cancelled → timed_out）。
    """
    now = now_rfc3339()
    assignments: list[str] = ["status = ?", "updated_at = ?"]
    params: list[Any] = [status.value, now]
    if status.is_terminal:
        assignments.append("finished_at = ?")
        params.append(finished_at or now)
    if phase is not None:
        assignments.append("phase = ?")
        params.append(phase.value if isinstance(phase, TaskPhase) else str(phase))
    if summary is not None:
        assignments.append("summary_json = ?")
        params.append(
            json.dumps(dict(summary), ensure_ascii=False, default=str)
        )
    if error is not None:
        assignments.append("error_code = ?")
        params.append(error.code.value)
        assignments.append("error_message = ?")
        params.append(error.message)
    if exit_code is not None:
        assignments.append("exit_code = ?")
        params.append(int(exit_code))
    if pid is not None:
        assignments.append("pid = ?")
        params.append(int(pid))

    sql = f"UPDATE tasks SET {', '.join(assignments)} WHERE task_id = ?"
    params.append(task_id)
    if only_active:
        placeholders = ",".join("?" for _ in ACTIVE_TASK_STATE_VALUES)
        sql += f" AND status IN ({placeholders})"
        params.extend(ACTIVE_TASK_STATE_VALUES)

    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        cursor = conn.execute(sql, tuple(params))
    return cursor.rowcount == 1


def mark_cancel_requested(
    task_id: str, db_path: str | Path | None = None
) -> bool:
    """写 `cancel_requested=1`（三级取消的第一级）；返回是否命中活动态行。"""
    now = now_rfc3339()
    placeholders = ",".join("?" for _ in ACTIVE_TASK_STATE_VALUES)
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        cursor = conn.execute(
            f"""
            UPDATE tasks SET cancel_requested = 1, updated_at = ?
             WHERE task_id = ? AND status IN ({placeholders})
            """,
            (now, task_id, *ACTIVE_TASK_STATE_VALUES),
        )
        return cursor.rowcount == 1


def read_cancel_requested(
    task_id: str, db_path: str | Path | None = None
) -> bool:
    """读取 `cancel_requested`（子进程轮询取消位用）。"""
    conn = storage.get_connection(db_path)
    row = conn.execute(
        "SELECT cancel_requested FROM tasks WHERE task_id = ?", (task_id,)
    ).fetchone()
    return bool(row and int(row[0]))


def recover_interrupted_tasks(
    db_path: str | Path | None = None,
    *,
    reason: str = "服务重启导致任务中断，可调用 retry 基于原 spec 重新提交",
) -> list[str]:
    """把上次进程残留的活动态任务统一标 `interrupted`（计划书 4.2 节）。

    返回被标记的 task_id 列表；队列中的任务也会被标记，retry 才能复用 spec。
    """
    now = now_rfc3339()
    placeholders = ",".join("?" for _ in ACTIVE_TASK_STATE_VALUES)
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        rows = conn.execute(
            f"SELECT task_id FROM tasks WHERE status IN ({placeholders})",
            ACTIVE_TASK_STATE_VALUES,
        ).fetchall()
        task_ids = [str(row[0]) for row in rows]
        if task_ids:
            conn.execute(
                f"""
                UPDATE tasks
                   SET status = ?, finished_at = COALESCE(finished_at, ?),
                       updated_at = ?, error_message = COALESCE(error_message, ?)
                 WHERE status IN ({placeholders})
                """,
                (
                    TaskState.INTERRUPTED.value,
                    now,
                    now,
                    reason,
                    *ACTIVE_TASK_STATE_VALUES,
                ),
            )
    if task_ids:
        logger.warning("已将 {} 个未完成任务标记为 interrupted", len(task_ids))
    return task_ids


# --------------------------------------------------------------------------- #
# 事件/结果写入的最小接口（T7 可在其上加 SSE、webhook；本任务只定义协议与 SQLite 实现）
# --------------------------------------------------------------------------- #


@runtime_checkable
class TaskEventWriter(Protocol):
    """任务生命周期事件写入方（父进程用它写 queued/started/终态事件）。"""

    def write_event(
        self,
        event_type: TaskEventType | str,
        *,
        data: Mapping[str, Any] | None = None,
        phase: TaskPhase | str | None = None,
        visit_index: int | None = None,
    ) -> int:
        """写入一条事件并返回本轮分配的 seq。"""
        ...


@runtime_checkable
class TaskResultWriter(Protocol):
    """单轮结果写入方（实现方通常同时实现 ResultSink 的 `on_result`）。"""

    def on_result(self, result: VisitResult) -> None:
        """写入一轮访问结果。"""
        ...


@runtime_checkable
class TaskLogWriter(Protocol):
    """任务级日志写入方（实现方通常同时实现 LogSink 的 `on_log`）。"""

    def on_log(
        self,
        level: str,
        message: str,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        """写入一条任务日志。"""
        ...


def _event_type_value(value: TaskEventType | str) -> str:
    """事件类型枚举 → 文本值。"""
    return value.value if isinstance(value, TaskEventType) else str(value)


def _normalize_log_level(level: str) -> str:
    """把外部日志级别归一化为 loguru 接受的名字。"""
    name = str(level or "info").strip().upper()
    if name == "WARN":
        return "WARNING"
    if name in {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}:
        return name
    return "INFO"


class SqliteTaskWriter:
    """把事件/结果/日志写入 SQLite 的最小实现（T7 会在此基础上加 SSE 与 webhook）。

    一个实例绑定一个任务：`on_event/on_result/on_log` 直接满足引擎的三个 sink 协议，
    `write_event` 供 supervisor 写生命周期事件。写入失败只告警不抛异常，
    避免事件表故障反向拖垮执行内核。
    """

    __slots__ = ("_db_path", "_task_id")

    def __init__(self, db_path: str | Path, task_id: str) -> None:
        self._db_path = Path(db_path).expanduser()
        self._task_id = task_id

    @property
    def task_id(self) -> str:
        """绑定的任务 ID。"""
        return self._task_id

    def write_event(
        self,
        event_type: TaskEventType | str,
        *,
        data: Mapping[str, Any] | None = None,
        phase: TaskPhase | str | None = None,
        visit_index: int | None = None,
    ) -> int:
        """写入一条任务事件（seq = 该任务当前最大值 + 1），返回 seq。"""
        type_value = _event_type_value(event_type)
        phase_value = phase.value if isinstance(phase, TaskPhase) else phase
        payload = (
            None
            if data is None
            else json.dumps(dict(data), ensure_ascii=False, default=str)
        )
        at = now_rfc3339()
        conn = storage.get_connection(self._db_path)
        try:
            with storage.transaction(conn, immediate=True):
                if type_value in SINGLETON_TASK_EVENT_TYPES:
                    # exactly-once（计划书 4.4 节）：引擎与调度器都会发 task.started /
                    # 终态事件，这里在同一个写事务里判重，先写的赢，重复的直接返回原 seq。
                    duplicate = conn.execute(
                        "SELECT seq FROM task_events WHERE task_id = ? AND type = ? LIMIT 1",
                        (self._task_id, type_value),
                    ).fetchone()
                    if duplicate is not None:
                        logger.debug(
                            "任务级事件已存在，跳过重复写入: task_id={} type={} seq={}",
                            self._task_id,
                            type_value,
                            duplicate[0],
                        )
                        return int(duplicate[0])
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM task_events WHERE task_id = ?",
                    (self._task_id,),
                ).fetchone()
                seq = int(row[0]) if row is not None else 1
                conn.execute(
                    """
                    INSERT INTO task_events(task_id, seq, at, type, phase, visit_index, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self._task_id,
                        seq,
                        at,
                        type_value,
                        phase_value,
                        visit_index,
                        payload,
                    ),
                )
                if phase_value is not None:
                    conn.execute(
                        "UPDATE tasks SET phase = ?, updated_at = ? WHERE task_id = ?",
                        (str(phase_value), at, self._task_id),
                    )
            return seq
        except sqlite3.Error as exc:
            logger.warning("写入任务事件失败: task_id={} type={} error={}", self._task_id, type_value, exc)
            return 0

    def on_event(self, event: TaskEvent) -> None:
        """ProgressSink 实现：把引擎事件落库，并按需更新任务阶段。"""
        payload = dict(event.data)
        phase: str | None = None
        if event.type is TaskEventType.TASK_PHASE:
            raw_phase = payload.get("phase")
            phase = str(raw_phase) if raw_phase else None
        elif event.type is TaskEventType.TASK_STARTED:
            phase = TaskPhase.PREPARING.value
        raw_index = payload.get("visit_index")
        visit_index = (
            int(raw_index)
            if isinstance(raw_index, int) and not isinstance(raw_index, bool)
            else None
        )
        self.write_event(event.type, data=payload, phase=phase, visit_index=visit_index)

    def on_result(self, result: VisitResult) -> None:
        """ResultSink 实现：把一轮结果写入 `task_results`（T8 读取）。"""
        payload = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
        conn = storage.get_connection(self._db_path)
        try:
            with storage.transaction(conn, immediate=True):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO task_results(
                        task_id, visit_index, url, status, outbound_ip, user_agent,
                        dwell_seconds, clicked, captcha_solved, trace_path,
                        payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        self._task_id,
                        int(result.visit_index),
                        str(result.target_url),
                        result.status.value,
                        result.outbound_ip,
                        result.user_agent,
                        float(result.dwell_seconds),
                        1 if result.clicked else 0,
                        1 if result.captcha_solved else 0,
                        payload,
                        now_rfc3339(),
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("写入任务结果失败: task_id={} error={}", self._task_id, exc)

    def on_log(
        self,
        level: str,
        message: str,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        """LogSink 实现：写 loguru（父进程已配置 logs/api，子进程另有任务级文件 sink）。"""
        text = str(message)
        if context:
            detail = ", ".join(f"{key}={value!r}" for key, value in context.items())
            text = f"{text} | {detail}"
        logger.bind(task_id=self._task_id).log(_normalize_log_level(level), text)


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #

#: 子进程入口签名：main(task_id, db_path, runner_spec) -> 退出码
WorkerTarget = Callable[[str, str, str | None], int]

#: 默认子进程入口（延迟 import，避免 supervisor ↔ runner_worker 循环导入）
_WORKER_TARGET: WorkerTarget | None = None


def _resolve_worker_target() -> WorkerTarget:
    """返回默认子进程入口 `api_service.runner_worker.main`。"""
    global _WORKER_TARGET
    if _WORKER_TARGET is None:
        from api_service.runner_worker import main as runner_worker_main

        _WORKER_TARGET = runner_worker_main
    return _WORKER_TARGET


def _default_webhook_deliverer(db_path: str | Path) -> WebhookDeliverer:
    """构造默认 webhook 投递器：延迟 import events，避免 supervisor ↔ events 循环依赖。

    `events.deliver_webhook` 自身负责：只投递终态、校验 callback_url、签名、
    失败重试与"失败只追加 callback_failed 事件、绝不改 tasks 行"（计划书 4.4 节）。
    这里只把它适配成 `task_id -> 结果` 的单参协程，便于测试注入替身。
    """

    async def _deliver(task_id: str) -> Any:
        from api_service.events import deliver_webhook

        return await deliver_webhook(task_id, db_path=db_path)

    return _deliver


@dataclass(slots=True)
class _LiveTask:
    """父进程侧跟踪的一个运行中子进程。"""

    task_id: str
    process: BaseProcess
    token_key: str
    timeout_seconds: float
    timeout_at: float
    started_monotonic: float
    terminate_sent_at: float | None = None
    kill_sent: bool = False
    timeout_triggered: bool = False
    timeout_phase: str | None = None
    cancel_requested: bool = False


class TaskSupervisor:
    """内存队列 + DB 状态机 + 子进程生命周期管理（计划书 3.2 节）。

    典型用法（FastAPI lifespan）::

        supervisor = TaskSupervisor(settings)
        await supervisor.start()
        try:
            task_id = await supervisor.submit(spec, token_id=ctx.token_id)
            ...
        finally:
            await supervisor.stop()

    并发与队列：
        - 服务级并发 = `settings.max_concurrency`（`KUNKUN_API_MAX_CONCURRENCY`）；
        - 单 token 并发 = `settings.token_concurrency`（默认 1）；
        - 队列上限 = `settings.queue_size`（活动态行数，超出抛 `QueueFullError`）。
    """

    def __init__(
        self,
        settings: APISettings,
        *,
        db_path: str | Path | None = None,
        runner_spec: str | None = None,
        worker_target: WorkerTarget | None = None,
        event_writer_factory: Callable[[str], TaskEventWriter] | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        cancel_grace_seconds: float = DEFAULT_CANCEL_GRACE_SECONDS,
        max_timeout_seconds: float | None = None,
        webhook_deliverer: WebhookDeliverer | None = None,
    ) -> None:
        """构造调度器（不启动；需要 `await start()`）。

        参数：
            settings：服务配置（并发/队列/token 并发上限都来自这里）。
            db_path：数据库路径，默认 `settings.db_path`；测试可注入 tmp 路径。
            runner_spec：子进程里执行器的 "module:attr" 路径；None 表示由
                `api_service.runner_worker` 按默认候选（libs.kunkun_engine.runner 等）解析。
            worker_target：子进程入口，默认 `api_service.runner_worker.main`。
            event_writer_factory：生命周期事件写入器工厂（默认 SQLite 实现；
                测试可注入 fake 以验证最小接口）。
            poll_interval：父进程轮询子进程的间隔秒数（默认 0.5s）。
            cancel_grace_seconds：SIGTERM 后等待退出的宽限期（默认 5s，之后 kill）。
            max_timeout_seconds：任务超时的运维上限（None=完全按 spec）；
                实际超时 = min(spec.limits.timeout_seconds, 该值)。
            webhook_deliverer：终态 webhook 投递器（默认 events.deliver_webhook）；
                测试可注入替身，避免真实网络请求。
        """
        self.settings = settings
        self.db_path = (
            Path(db_path).expanduser() if db_path is not None else Path(settings.db_path)
        )
        self.queue_size = int(settings.queue_size)
        self.max_concurrency = int(settings.max_concurrency)
        self.token_concurrency = int(settings.token_concurrency)
        self.runner_spec = runner_spec
        self.poll_interval = max(0.01, float(poll_interval))
        self.cancel_grace_seconds = max(0.1, float(cancel_grace_seconds))
        self.max_timeout_seconds = (
            None if max_timeout_seconds is None else max(0.05, float(max_timeout_seconds))
        )
        self._worker_target = worker_target
        self._event_writer_factory = event_writer_factory
        self._context: SpawnContext = multiprocessing.get_context("spawn")
        self._semaphore = asyncio.Semaphore(max(1, self.max_concurrency))
        self._pending: deque[str] = deque()
        self._live: dict[str, _LiveTask] = {}
        self._token_live: Counter[str] = Counter()
        self._terminal_events: dict[str, asyncio.Event] = {}
        #: 终态 webhook：task_id -> 投递任务（保证每个任务最多投递一次）
        self._webhook_deliverer = webhook_deliverer or _default_webhook_deliverer(self.db_path)
        self._webhook_tasks: dict[str, asyncio.Task[Any]] = {}
        self._webhook_scheduled: set[str] = set()
        self._dispatcher: asyncio.Task[None] | None = None
        self._watchdog: asyncio.Task[None] | None = None
        self._wakeup: asyncio.Event | None = None
        self._stopping = False

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    @property
    def is_running(self) -> bool:
        """调度器是否已启动且未在停止。"""
        return self._dispatcher is not None and not self._stopping

    @property
    def pending_count(self) -> int:
        """仍在内存队列里等待执行槽位的任务数。"""
        return len(self._pending)

    @property
    def live_count(self) -> int:
        """当前持有子进程的任务数。"""
        return len(self._live)

    async def start(self) -> None:
        """启动调度：建表、标记残留任务 interrupted、拉起调度循环与看门狗。"""
        if self._dispatcher is not None:
            logger.debug("任务调度器已在运行，忽略重复 start()")
            return
        storage.init_db(self.db_path)
        recover_interrupted_tasks(self.db_path)
        self._semaphore = asyncio.Semaphore(max(1, self.max_concurrency))
        self._pending.clear()
        self._live.clear()
        self._token_live.clear()
        self._terminal_events.clear()
        self._webhook_tasks.clear()
        self._webhook_scheduled.clear()
        self._wakeup = asyncio.Event()
        self._stopping = False
        self._dispatcher = asyncio.create_task(
            self._dispatch_loop(), name="kunkun-task-dispatch"
        )
        self._watchdog = asyncio.create_task(
            self._watch_loop(), name="kunkun-task-watchdog"
        )
        logger.info(
            "任务调度器已启动：并发={}，单 token 并发={}，队列上限={}，轮询={}s",
            self.max_concurrency,
            self.token_concurrency,
            self.queue_size,
            self.poll_interval,
        )

    async def stop(self) -> None:
        """停止调度：取消循环、终止子进程；未落终态的活动行留给下次 start 标 interrupted。"""
        if self._dispatcher is None and self._watchdog is None and not self._live:
            return
        self._stopping = True
        if self._wakeup is not None:
            self._wakeup.set()
        tasks = [task for task in (self._dispatcher, self._watchdog) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._dispatcher = None
        self._watchdog = None
        await self._shutdown_live_tasks()
        await self._cancel_webhook_tasks()
        logger.info("任务调度器已停止")

    # ------------------------------------------------------------------ #
    # 对外操作：提交 / 查询 / 取消 / 重试 / 等待
    # ------------------------------------------------------------------ #

    async def submit(
        self,
        spec: TaskSpec,
        *,
        token_id: str | None = None,
        client_ip: str | None = None,
        request_id: str | None = None,
        tag: str | None = None,
    ) -> str:
        """创建任务行并放进内存队列，返回 task_id（状态 queued）。

        队列满时抛 `QueueFullError`（路由层映射 429 queue_full）。
        """
        self._ensure_started()
        task_id = create_task_row(
            spec=spec,
            db_path=self.db_path,
            token_id=token_id,
            client_ip=client_ip,
            request_id=request_id,
            tag=tag or spec.browser.tag,
            queue_size=self.queue_size,
        )
        self._pending.append(task_id)
        self._write_event(
            task_id,
            TaskEventType.TASK_QUEUED,
            data={
                "queue_position": len(self._pending),
                "planned_visits": spec.visits.task_count,
            },
        )
        self._wake()
        logger.info(
            "任务已入队: task_id={} tag={} 排队数={} token={}",
            task_id,
            spec.browser.tag,
            len(self._pending),
            token_id,
        )
        return task_id

    def get_task(self, task_id: str) -> TaskRecord | None:
        """读取任务记录（不存在返回 None）。"""
        return get_task_record(task_id, self.db_path)

    def live_processes(self) -> dict[str, BaseProcess]:
        """当前运行中的任务子进程（测试断言"无残留进程"用）。"""
        return {task_id: live.process for task_id, live in self._live.items()}

    async def wait_for_terminal(
        self, task_id: str, *, timeout: float = 60.0
    ) -> TaskRecord:
        """等待任务落终态；超时返回当前记录（不抛异常，调用方自行判断）。"""
        record = self.get_task(task_id)
        if record is None:
            raise TaskNotFoundError(task_id)
        if record.is_terminal:
            return record
        event = self._terminal_events.setdefault(task_id, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=max(0.01, float(timeout)))
        except TimeoutError:
            logger.warning("等待任务终态超时: task_id={} timeout={}s", task_id, timeout)
        finally:
            self._terminal_events.pop(task_id, None)
        latest = self.get_task(task_id)
        if latest is None:
            raise TaskNotFoundError(task_id)
        return latest

    async def cancel(
        self,
        task_id: str,
        *,
        wait: bool = False,
        timeout: float | None = None,
    ) -> TaskRecord:
        """取消任务（幂等）：排队中直接落 cancelled；运行中走三级取消。

        `wait=True` 时最多等到宽限期 + 2 秒，返回取消后的记录。
        """
        record = self.get_task(task_id)
        if record is None:
            raise TaskNotFoundError(task_id)
        if record.is_terminal:
            logger.debug("任务已是终态，取消幂等返回: task_id={} status={}", task_id, record.status)
            return record

        # 第一级：排队中的任务直接出队 + 落 cancelled，不需要子进程
        if task_id in self._pending:
            self._pending.remove(task_id)
            error = TaskError.from_code(ErrCode.CANCELLED, "任务在排队阶段被取消")
            if update_task_status(
                task_id, TaskState.CANCELLED, db_path=self.db_path, error=error
            ):
                self._write_event(
                    task_id,
                    TaskEventType.TASK_CANCELLED,
                    data={"summary": None, "error": error.to_data()},
                )
            self._signal_terminal(task_id)
            self._schedule_webhook(task_id)
            self._wake()
            logger.info("排队中的任务已取消: task_id={}", task_id)
            return self.get_task(task_id) or record

        # 运行中 / 刚领取：DB 标记 + SIGTERM（宽限期后由看门狗 kill）
        mark_cancel_requested(task_id, self.db_path)
        live = self._live.get(task_id)
        if live is None:
            error = TaskError.from_code(ErrCode.CANCELLED, "任务在启动前被取消")
            if update_task_status(
                task_id, TaskState.CANCELLED, db_path=self.db_path, error=error
            ):
                self._write_event(
                    task_id,
                    TaskEventType.TASK_CANCELLED,
                    data={"summary": None, "error": error.to_data()},
                )
            self._signal_terminal(task_id)
            self._schedule_webhook(task_id)
            logger.info("尚未启动子进程的任务已取消: task_id={}", task_id)
            return self.get_task(task_id) or record

        live.cancel_requested = True
        self._request_terminate(live)
        logger.info("已请求取消运行中任务: task_id={} pid={}", task_id, live.process.pid)
        if not wait:
            return self.get_task(task_id) or record
        return await self.wait_for_terminal(
            task_id,
            timeout=timeout
            if timeout is not None
            else self.cancel_grace_seconds + 2.0,
        )

    async def retry(
        self,
        task_id: str,
        *,
        token_id: str | None = None,
        client_ip: str | None = None,
        request_id: str | None = None,
        tag: str | None = None,
    ) -> str:
        """基于已有任务的 spec 生成新任务（终态任务才允许），返回新 task_id。"""
        record = self.get_task(task_id)
        if record is None:
            raise TaskNotFoundError(task_id)
        if not record.is_terminal:
            raise TaskNotTerminalError(task_id, record.status)
        try:
            spec = record.spec
        except Exception as exc:  # pydantic 解析失败属于数据损坏
            raise SupervisorError(f"原任务 spec 无法解析，无法 retry：{exc}") from exc
        new_task_id = await self.submit(
            spec,
            token_id=token_id if token_id is not None else record.token_id,
            client_ip=client_ip if client_ip is not None else record.client_ip,
            request_id=request_id,
            tag=tag if tag is not None else record.tag,
        )
        logger.info(
            "任务 retry: 原 task_id={} status={} -> 新 task_id={}",
            task_id,
            record.status,
            new_task_id,
        )
        return new_task_id

    # ------------------------------------------------------------------ #
    # 调度循环
    # ------------------------------------------------------------------ #

    def _ensure_started(self) -> None:
        """要求调度器已启动（未启动直接调用 submit 属于编程错误）。"""
        if self._dispatcher is None:
            raise RuntimeError("任务调度器尚未启动，请先 await supervisor.start()")

    def _wake(self) -> None:
        """唤醒调度循环重新检查队列。"""
        if self._wakeup is not None:
            self._wakeup.set()

    async def _wait_for_work(self) -> None:
        """等待新提交/子进程退出/轮询超时，避免空转。"""
        if self._wakeup is None:
            await asyncio.sleep(self.poll_interval)
            return
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout=self.poll_interval)
        except TimeoutError:
            pass
        finally:
            self._wakeup.clear()

    async def _dispatch_loop(self) -> None:
        """调度循环：挑一个可执行任务 → 抢信号量 → 原子领取 → 拉起子进程。"""
        logger.debug("任务调度循环启动")
        try:
            while not self._stopping:
                task_id = self._next_dispatchable()
                if task_id is None:
                    await self._wait_for_work()
                    continue
                if len(self._live) >= self.max_concurrency:
                    await self._wait_for_work()
                    continue
                try:
                    await asyncio.wait_for(
                        self._semaphore.acquire(),
                        timeout=max(1.0, self.poll_interval * 5),
                    )
                except TimeoutError:
                    logger.debug("等待执行槽位超时，下一轮重试")
                    continue
                launched = False
                try:
                    if task_id in self._pending:
                        self._pending.remove(task_id)
                    try:
                        launched = self._launch(task_id)
                    except Exception as exc:  # noqa: BLE001 - 单个任务异常不能拖垮调度循环
                        logger.opt(exception=exc).error(
                            "拉起任务子进程异常: task_id={}", task_id
                        )
                        self._finalize_failure(
                            task_id,
                            TaskError.from_code(
                                ErrCode.INTERNAL_ERROR,
                                f"任务调度异常：{type(exc).__name__}: {exc}",
                            ),
                            phase=TaskPhase.PREPARING,
                        )
                        launched = False
                finally:
                    if not launched:
                        self._semaphore.release()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - 调度循环兜底，避免静默退出
            logger.exception("任务调度循环异常退出")

    def _next_dispatchable(self) -> str | None:
        """返回下一个可执行任务：跳过已取消/已终态的行，并遵守单 token 并发。"""
        pending = list(self._pending)
        for index, task_id in enumerate(pending):
            record = get_task_record(task_id, self.db_path)
            if record is None:
                if task_id in self._pending:
                    self._pending.remove(task_id)
                continue
            if record.status is not TaskState.QUEUED:
                if task_id in self._pending:
                    self._pending.remove(task_id)
                if record.is_terminal:
                    self._signal_terminal(task_id)
                continue
            token_key = record.token_id or ""
            if self._token_live[token_key] < self.token_concurrency:
                return task_id
            if index == 0:
                logger.debug(
                    "token 并发已满，暂缓调度: token={} live={}",
                    record.token_id,
                    self._token_live[token_key],
                )
        return None

    def _launch(self, task_id: str) -> bool:
        """领取并拉起一个子进程；返回 False 表示未启动（调用方需归还信号量）。"""
        if not claim_queued_task(task_id, self.db_path):
            logger.warning("任务领取失败（状态已变化或已被取消）: task_id={}", task_id)
            return False
        record = get_task_record(task_id, self.db_path)
        if record is None:
            logger.error("任务行在领取后消失: task_id={}", task_id)
            return False
        try:
            spec = record.spec
        except Exception as exc:
            error = TaskError.from_code(ErrCode.INVALID_SPEC, f"任务 spec 无法解析：{exc}")
            self._finalize_failure(task_id, error, phase=TaskPhase.PREPARING)
            return False

        target = self._worker_target or _resolve_worker_target()
        process = self._context.Process(
            target=target,
            args=(task_id, str(self.db_path), self.runner_spec),
            name=f"kunkun-task-{task_id}",
        )
        # 子进程标记：spawn 的环境是 start() 时刻的快照。libs/logtools 在 import 期
        # 看到该标记就禁用 enqueue=True sink（每个 enqueue sink 都会建一套 POSIX
        # 信号量，macOS 上反复 spawn 会累积到 ENOSPC，T16）。start() 后立即还原，
        # 保证父进程环境变量不泄漏、GUI/服务进程的 enqueue=True 行为不变。
        previous_child_flag = os.environ.get(TASK_CHILD_ENV)
        os.environ[TASK_CHILD_ENV] = "1"
        start_error: Exception | None = None
        try:
            process.start()
        except Exception as exc:  # noqa: BLE001 - 统一转任务失败并释放 Process 资源
            start_error = exc
        finally:
            _restore_env_var(TASK_CHILD_ENV, previous_child_flag)
        if start_error is not None:
            error = TaskError.from_code(
                ErrCode.INTERNAL_ERROR,
                f"任务子进程启动失败：{type(start_error).__name__}: {start_error}",
            )
            self._finalize_failure(task_id, error, phase=TaskPhase.PREPARING)
            logger.opt(exception=start_error).error(
                "任务子进程启动失败: task_id={}", task_id
            )
            _safe_close_process(process)
            return False

        timeout_seconds = float(spec.limits.timeout_seconds)
        if self.max_timeout_seconds is not None:
            timeout_seconds = min(timeout_seconds, self.max_timeout_seconds)
        timeout_seconds = max(0.05, timeout_seconds)
        started = time.monotonic()
        live = _LiveTask(
            task_id=task_id,
            process=process,
            token_key=record.token_id or "",
            timeout_seconds=timeout_seconds,
            timeout_at=started + timeout_seconds,
            started_monotonic=started,
        )
        self._live[task_id] = live
        self._token_live[live.token_key] += 1
        try:
            conn = storage.get_connection(self.db_path)
            with storage.transaction(conn, immediate=True):
                conn.execute(
                    "UPDATE tasks SET pid = ?, updated_at = ? WHERE task_id = ?",
                    (process.pid, now_rfc3339(), task_id),
                )
        except sqlite3.Error as exc:
            logger.warning("写入任务 pid 失败: task_id={} error={}", task_id, exc)
        self._write_event(
            task_id,
            TaskEventType.TASK_STARTED,
            data={"pid": process.pid, "phase": TaskPhase.PREPARING.value},
        )
        logger.info(
            "任务子进程已启动: task_id={} pid={} timeout={:.1f}s",
            task_id,
            process.pid,
            timeout_seconds,
        )
        return True

    # ------------------------------------------------------------------ #
    # 看门狗：超时 / 宽限期 kill / 回收
    # ------------------------------------------------------------------ #

    async def _watch_loop(self) -> None:
        """看门狗循环：按 poll_interval 检查子进程存活与超时。"""
        logger.debug("任务看门狗循环启动")
        try:
            while not self._stopping:
                await asyncio.sleep(self.poll_interval)
                try:
                    self._poll_live_tasks()
                except Exception:  # pragma: no cover - 看门狗自身兜底
                    logger.exception("任务看门狗轮询异常")
        except asyncio.CancelledError:
            raise

    def _poll_live_tasks(self) -> None:
        """回收已退出的子进程，并对超时/取消到期的进程发信号。"""
        now = time.monotonic()
        for live in list(self._live.values()):
            try:
                alive = live.process.is_alive()
            except (AssertionError, ValueError):  # pragma: no cover - 已关闭的进程
                alive = False
            if not alive:
                self._finalize_live(live, finalize=True)
                continue
            if not live.timeout_triggered and now >= live.timeout_at:
                record = get_task_record(live.task_id, self.db_path)
                live.timeout_triggered = True
                live.timeout_phase = (
                    record.phase.value if record is not None and record.phase else None
                )
                mark_cancel_requested(live.task_id, self.db_path)
                self._request_terminate(live)
                logger.warning(
                    "任务超时，发送 SIGTERM: task_id={} phase={} timeout={:.1f}s",
                    live.task_id,
                    live.timeout_phase,
                    live.timeout_seconds,
                )
                continue
            if (
                live.terminate_sent_at is not None
                and not live.kill_sent
                and now - live.terminate_sent_at >= self.cancel_grace_seconds
            ):
                self._kill_process(live)
                live.kill_sent = True
                logger.warning(
                    "任务子进程在取消宽限期后仍未退出，已强制 kill: task_id={} pid={}",
                    live.task_id,
                    live.process.pid,
                )

    def _request_terminate(self, live: _LiveTask) -> None:
        """记录终止时间并发送 SIGTERM（幂等：重复调用不会重复发信号）。"""
        if live.terminate_sent_at is not None:
            return
        live.terminate_sent_at = time.monotonic()
        _send_sigterm(live.process)

    def _kill_process(self, live: _LiveTask) -> None:
        """强制 kill 子进程（SIGKILL / TerminateProcess）。"""
        try:
            live.process.kill()
        except Exception as exc:  # pragma: no cover - 进程已退出时忽略
            logger.warning("强制 kill 子进程失败: task_id={} error={}", live.task_id, exc)

    def _finalize_live(self, live: _LiveTask, *, finalize: bool) -> None:
        """回收一个已退出（或被 kill）的子进程：写入终态后释放槽位并唤醒等待方。"""
        task_id = live.task_id
        try:
            live.process.join(timeout=STOP_JOIN_TIMEOUT_SECONDS)
        except (AssertionError, ValueError):  # pragma: no cover - 已关闭的进程
            pass
        exit_code = live.process.exitcode
        if finalize:
            try:
                self._finalize_after_exit(live, exit_code)
            except Exception:  # pragma: no cover - 落库失败也要释放资源
                logger.exception("任务终态落库失败: task_id={}", task_id)
        self._forget_live(live)
        self._signal_terminal(task_id)
        self._schedule_webhook(task_id)
        logger.debug(
            "任务子进程已回收: task_id={} exit_code={} finalize={}",
            task_id,
            exit_code,
            finalize,
        )

    def _finalize_after_exit(self, live: _LiveTask, exit_code: int | None) -> None:
        """根据子进程退出后的 DB 状态决定是否需要父进程补写终态。"""
        task_id = live.task_id
        record = get_task_record(task_id, self.db_path)
        if record is None:
            logger.error("任务行在子进程退出后消失: task_id={}", task_id)
            return
        if live.timeout_triggered:
            # 超时是唯一允许覆盖终态的路径：子进程收到 SIGTERM 后通常先写 cancelled，
            # 父进程要把它统一改成 timed_out（计划书 4.2 节）；但若任务在超时前
            # 已自行成功/失败，则保留原终态，避免误判。
            if record.status in {
                TaskState.SUCCEEDED,
                TaskState.FAILED,
                TaskState.TIMED_OUT,
            }:
                logger.info(
                    "超时触发前任务已自行落终态，保留原结果: task_id={} status={}",
                    task_id,
                    record.status,
                )
                return
            self._finalize_timeout(live, record, exit_code)
            return
        if record.is_terminal:
            logger.debug("子进程已自行写入终态，父进程不再覆盖: task_id={} status={}", task_id, record.status)
            return
        if record.cancel_requested or live.cancel_requested:
            error = TaskError.from_code(ErrCode.CANCELLED, "任务已被取消")
            updated = update_task_status(
                task_id,
                TaskState.CANCELLED,
                db_path=self.db_path,
                error=error,
                exit_code=exit_code,
            )
            if updated:
                self._write_event(
                    task_id,
                    TaskEventType.TASK_CANCELLED,
                    data={"summary": record.summary, "error": error.to_data()},
                )
            logger.info("已取消任务: task_id={} exit_code={}", task_id, exit_code)
            return
        error = TaskError.from_code(
            ErrCode.INTERNAL_ERROR,
            f"任务子进程异常退出（exitcode={exit_code}）",
        )
        updated = update_task_status(
            task_id,
            TaskState.FAILED,
            db_path=self.db_path,
            error=error,
            exit_code=exit_code,
        )
        if updated:
            self._write_event(
                task_id,
                TaskEventType.TASK_FAILED,
                data={"summary": record.summary, "error": error.to_data()},
            )
        logger.error("任务子进程异常退出，已落 failed: task_id={} exit_code={}", task_id, exit_code)

    def _finalize_timeout(
        self, live: _LiveTask, record: TaskRecord, exit_code: int | None
    ) -> None:
        """超时收口：cancelled/running → timed_out，并记录超时瞬间的阶段。"""
        phase = live.timeout_phase or (
            record.phase.value if record.phase is not None else None
        )
        error = TaskError.from_code(
            ErrCode.TASK_TIMEOUT,
            f"任务执行超过 limits.timeout_seconds（{live.timeout_seconds:g} 秒），已强制终止",
        )
        summary = dict(record.summary or {})
        summary.update(
            {
                "status": TaskState.TIMED_OUT.value,
                "phase": phase,
                "error": error.model_dump(mode="json"),
            }
        )
        updated = update_task_status(
            live.task_id,
            TaskState.TIMED_OUT,
            db_path=self.db_path,
            phase=phase,
            summary=summary,
            error=error,
            exit_code=exit_code,
            only_active=False,
        )
        if updated:
            self._write_event(
                live.task_id,
                TaskEventType.TASK_TIMED_OUT,
                data={"summary": summary, "error": error.to_data(), "phase": phase},
            )
        logger.warning("任务已落 timed_out: task_id={} phase={}", live.task_id, phase)

    def _finalize_failure(
        self, task_id: str, error: TaskError, *, phase: TaskPhase | None
    ) -> None:
        """父进程侧失败收口（spec 解析失败/子进程启动失败）。"""
        updated = update_task_status(
            task_id, TaskState.FAILED, db_path=self.db_path, phase=phase, error=error
        )
        if updated:
            self._write_event(
                task_id,
                TaskEventType.TASK_FAILED,
                data={"summary": None, "error": error.to_data()},
            )
        self._signal_terminal(task_id)
        self._schedule_webhook(task_id)
        self._wake()
        logger.error("任务启动失败: task_id={} error={}", task_id, error.message)

    def _forget_live(self, live: _LiveTask) -> None:
        """从内存登记表移除任务并归还信号量/并发计数。"""
        if self._live.pop(live.task_id, None) is None:
            return
        token_key = live.token_key
        remaining = self._token_live.get(token_key, 0) - 1
        if remaining > 0:
            self._token_live[token_key] = remaining
        else:
            self._token_live.pop(token_key, None)
        self._semaphore.release()
        try:
            process_alive = live.process.is_alive()
        except (AssertionError, ValueError):  # pragma: no cover - 进程已关闭
            process_alive = False
        if not process_alive:
            # join() 已回收子进程；close() 释放 sentinel fd。本模块不用 Queue/Pipe，
            # 因此没有额外的管道/队列需要关闭（T16 资源释放确认）。
            _safe_close_process(live.process)
        self._wake()

    async def _shutdown_live_tasks(self) -> None:
        """停止时终止全部子进程：SIGTERM → 宽限期 → kill；不覆盖终态（留给下次 start 标 interrupted）。"""
        if not self._live:
            return
        logger.info("停止调度器：终止 {} 个运行中的任务子进程", len(self._live))
        for live in list(self._live.values()):
            self._request_terminate(live)
        deadline = time.monotonic() + self.cancel_grace_seconds
        while self._live and time.monotonic() < deadline:
            await asyncio.sleep(min(self.poll_interval, 0.1))
            for live in list(self._live.values()):
                try:
                    alive = live.process.is_alive()
                except (AssertionError, ValueError):  # pragma: no cover
                    alive = False
                if not alive:
                    self._finalize_live(live, finalize=False)
        for live in list(self._live.values()):
            self._kill_process(live)
            try:
                live.process.join(timeout=STOP_JOIN_TIMEOUT_SECONDS)
            except (AssertionError, ValueError):  # pragma: no cover
                pass
            self._finalize_live(live, finalize=False)

    # ------------------------------------------------------------------ #
    # 事件与终态通知
    # ------------------------------------------------------------------ #

    def _event_writer(self, task_id: str) -> TaskEventWriter:
        """按任务构造事件写入器（默认 SQLite 实现，测试可注入 fake）。"""
        if self._event_writer_factory is not None:
            return self._event_writer_factory(task_id)
        return SqliteTaskWriter(self.db_path, task_id)

    def _write_event(
        self,
        task_id: str,
        event_type: TaskEventType,
        *,
        data: Mapping[str, Any] | None = None,
        phase: TaskPhase | str | None = None,
        visit_index: int | None = None,
    ) -> None:
        """写一条生命周期事件；失败只告警，绝不影响调度主流程。"""
        try:
            self._event_writer(task_id).write_event(
                event_type, data=data, phase=phase, visit_index=visit_index
            )
        except Exception:  # pragma: no cover - 事件写入失败不阻断调度
            logger.exception("写入任务事件失败: task_id={} type={}", task_id, event_type)

    def _signal_terminal(self, task_id: str) -> None:
        """唤醒等待该任务终态的协程。"""
        event = self._terminal_events.pop(task_id, None)
        if event is not None:
            event.set()

    # ------------------------------------------------------------------ #
    # 终态 webhook（计划书 4.4 节）
    # ------------------------------------------------------------------ #

    def _schedule_webhook(self, task_id: str) -> None:
        """任务落终态后按需触发一次 webhook 投递（同一任务最多一次）。

        只有同时满足下面三点才投递：任务行存在且已是终态、spec 可解析、
        `spec.output.callback_url` 非空。其余判断（secret、URL 合法性、重试、
        callback_failed 事件）全部交给 `events.deliver_webhook`，避免调度器复制业务规则。
        """
        if self._stopping or task_id in self._webhook_scheduled:
            return
        record = get_task_record(task_id, self.db_path)
        if record is None or not record.is_terminal:
            return
        try:
            spec = record.spec
        except Exception as exc:  # noqa: BLE001 - spec 损坏只告警，不影响主流程
            logger.warning(
                "webhook 跳过：任务 spec 无法解析 task_id={} error={}", task_id, exc
            )
            return
        if not spec.output.callback_url:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - 调度器只在事件循环内被调用
            logger.debug("当前没有事件循环，跳过 webhook 调度: task_id={}", task_id)
            return
        self._webhook_scheduled.add(task_id)
        delivery = loop.create_task(
            self._deliver_webhook(task_id), name=f"kunkun-webhook-{task_id}"
        )
        self._webhook_tasks[task_id] = delivery
        delivery.add_done_callback(
            lambda _done, tid=task_id: self._webhook_tasks.pop(tid, None)
        )

    async def _deliver_webhook(self, task_id: str) -> None:
        """执行一次投递；任何异常都只记日志（投递失败不应影响任务终态）。"""
        try:
            result = await self._webhook_deliverer(task_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 投递失败已由 events 侧记录
            logger.warning(
                "webhook 投递异常: task_id={} error={}（失败只记 callback_failed，不改任务态）",
                task_id,
                f"{type(exc).__name__}: {exc}",
            )
            return
        logger.info(
            "webhook 投递结束: task_id={} delivered={} attempts={} reason={}",
            task_id,
            getattr(result, "delivered", None),
            getattr(result, "attempts", None),
            getattr(result, "skipped_reason", None),
        )

    async def _cancel_webhook_tasks(self) -> None:
        """停止调度器时取消未完成的投递（best-effort，不阻塞退出）。"""
        pending = list(self._webhook_tasks.values())
        self._webhook_tasks.clear()
        self._webhook_scheduled.clear()
        for delivery in pending:
            delivery.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _restore_env_var(name: str, previous: str | None) -> None:
    """把环境变量还原为 spawn 前的值（None 表示删除），避免污染父进程环境。"""
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


def _safe_close_process(process: BaseProcess) -> None:
    """尽力关闭 Process 对象，释放 sentinel fd（本模块不使用 Queue/Pipe）。

    `Process.close()` 在进程仍运行时会抛 ValueError，这里吞掉并保持 best-effort，
    避免清理阶段反过来影响调度主流程。
    """
    try:
        process.close()
    except (AssertionError, ValueError, AttributeError):  # pragma: no cover - 已关闭
        pass


def _send_sigterm(process: BaseProcess) -> None:
    """给子进程发 SIGTERM（POSIX）；失败时退回 `process.terminate()`。"""
    pid = process.pid
    if pid is None:  # pragma: no cover - start() 之后 pid 必然存在
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:  # pragma: no cover - Windows/权限差异兜底
        try:
            process.terminate()
        except Exception:
            logger.warning("发送 SIGTERM 失败: pid={}", pid)
