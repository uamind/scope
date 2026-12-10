"""任务子进程执行入口（计划书 3.2 / 4.2 / 4.3 节）。

一个任务一个进程：supervisor 用 `multiprocessing.get_context("spawn")` 启动本模块的
`main(task_id, db_path, runner_spec)`，子进程负责：

1. 从 `tasks.spec_json` 读回 TaskSpec（父进程已校验，这里防御性再解析一次）；
2. 构造 `TaskHooks`（事件/结果/日志都写 SQLite，接口用 T1 的 Protocol，真实实现是
   `api_service.supervisor.SqliteTaskWriter`）；
3. 解析注入的执行器（`runner_spec` 形如 `module:attr`；默认按
   `DEFAULT_RUNNER_CANDIDATES` 找 `libs.kunkun_engine.runner:run_task`，找不到就写
   `failed + internal_error`，不会静默卡住任务）；
4. `asyncio.run` 跑完执行器，把终态写回 `tasks` 并落终态事件；
5. SIGTERM/SIGINT 通过 `AsyncioCancelToken` 转成取消信号（三级取消的第二级），
   同时轮询 DB 的 `cancel_requested` 位（第一级），并保留一个本地超时兜底，
   保证父进程崩溃后子进程也不会无限运行。

子进程由 supervisor 以 `KUNKUN_TASK_CHILD=1` 环境启动：`libs.logtools` 据此把
loguru 文件 sink 的 `enqueue` 关掉（每个 enqueue sink 都会创建一套 POSIX 信号量，
macOS 上反复 spawn 会累积到 ENOSPC，T16）；本模块自己的任务日志 sink 本来就是
`enqueue=False`。

约定：执行器不向调用方抛异常（T1 `EngineRunner` 协议），但本入口仍会兜住所有异常并写
`failed`，因为「任务卡在 running」比「任务失败」更难排查。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import os
import signal
import sqlite3
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from loguru import logger

from api_service import storage
from api_service.config import RUNS_DIR_NAME
from api_service.models import now_rfc3339
from api_service.supervisor import (
    SqliteTaskWriter,
    get_task_record,
    read_cancel_requested,
    update_task_status,
)
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.hooks import AsyncioCancelToken, TaskHooks
from libs.kunkun_engine.spec import (
    TaskEventType,
    TaskPhase,
    TaskSpec,
    TaskState,
    TaskSummary,
)
from libs.logtools import TASK_FILE_LOG_ENQUEUE, is_task_child_process

__all__ = [
    "CANCEL_POLL_INTERVAL_SECONDS",
    "DEFAULT_RUNNER_CANDIDATES",
    "RunnerUnavailableError",
    "adapt_runner",
    "build_engine_runner",
    "main",
    "resolve_runner",
    "runs_root_for",
]

#: 子进程轮询 DB `cancel_requested` 的间隔（秒）
CANCEL_POLL_INTERVAL_SECONDS: Final[float] = 0.2
#: 子进程本地超时兜底的额外宽限（秒）：父进程看门狗可能已死，孩子自己也要退出
LOCAL_TIMEOUT_GRACE_SECONDS: Final[float] = 5.0
#: 本地超时兜底仍无效时（执行器完全忽略取消）强制退出的等待秒数
LOCAL_TIMEOUT_HARD_EXIT_SECONDS: Final[float] = 5.0
#: 任务子进程日志文件名（`<data_dir>/runs/<task_id>/logs/`）
TASK_LOG_FILE_NAME: Final[str] = "runner.log"
#: 默认执行器候选（"module:attr"）：T4 落地在 libs.kunkun_engine.runner 或 session
DEFAULT_RUNNER_CANDIDATES: Final[tuple[str, ...]] = (
    "libs.kunkun_engine.runner:run_task",
    "libs.kunkun_engine.session:run_task",
    "libs.kunkun_engine:run_task",
)
#: 终态 → 事件类型（计划书 4.4 节）
_TERMINAL_EVENT_TYPES: Final[dict[TaskState, TaskEventType]] = {
    TaskState.SUCCEEDED: TaskEventType.TASK_SUCCEEDED,
    TaskState.FAILED: TaskEventType.TASK_FAILED,
    TaskState.CANCELLED: TaskEventType.TASK_CANCELLED,
    TaskState.TIMED_OUT: TaskEventType.TASK_TIMED_OUT,
}


class RunnerUnavailableError(RuntimeError):
    """执行器不可用：默认候选全部导入失败或 `runner_spec` 指向不存在。"""


def main(task_id: str, db_path: str, runner_spec: str | None = None) -> int:
    """子进程入口：跑一个任务，返回 0；失败时抛 `SystemExit(1)` 以留下非零 exitcode。

    参数：
        task_id：`tasks` 表主键（父进程创建，同时写入 `KUNKUN_RUN_ID` 环境变量）。
        db_path：SQLite 数据库路径（父子进程唯一通信通道）。
        runner_spec：可选执行器路径 `module:attr`；None 表示按默认候选解析。
    """
    os.environ["KUNKUN_RUN_ID"] = str(task_id)
    resolved_db_path = Path(db_path).expanduser()
    code = 1
    try:
        code = int(asyncio.run(_run_child(str(task_id), resolved_db_path, runner_spec)))
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - 子进程入口必须兜底所有异常
        logger.opt(exception=exc).error(
            "任务子进程未捕获异常: task_id={} error={}", task_id, type(exc).__name__
        )
        _record_child_crash(str(task_id), resolved_db_path, exc)
        code = 1
    if code:
        raise SystemExit(code)
    return 0


async def _run_child(task_id: str, db_path: Path, runner_spec: str | None) -> int:
    """子进程主流程：读 spec → 构造 hooks → 执行 → 写终态。"""
    storage.init_db(db_path)
    record = get_task_record(task_id, db_path)
    if record is None:
        logger.error("子进程找不到任务行，直接退出: task_id={}", task_id)
        return 1
    if record.is_terminal:
        logger.info(
            "任务已是终态，子进程无需执行: task_id={} status={}", task_id, record.status
        )
        return 0

    writer = SqliteTaskWriter(db_path, task_id)
    hooks = TaskHooks(progress=writer, result=writer, log=writer)
    log_sink = _setup_task_logging(task_id, db_path)
    try:
        if record.cancel_requested:
            error = TaskError.from_code(ErrCode.CANCELLED, "任务在子进程启动前已被取消")
            _finalize(task_id, db_path, writer, TaskState.CANCELLED, error=error)
            return 0
        try:
            spec = TaskSpec.model_validate_json(record.spec_json)
        except Exception as exc:
            error = TaskError.from_code(ErrCode.INVALID_SPEC, f"任务 spec 解析失败：{exc}")
            _finalize(task_id, db_path, writer, TaskState.FAILED, error=error)
            return 1
        try:
            runner = adapt_runner(
                resolve_runner(runner_spec), task_id=task_id, db_path=db_path
            )
        except RunnerUnavailableError as exc:
            error = TaskError.from_code(ErrCode.INTERNAL_ERROR, str(exc))
            logger.error("任务执行器不可用: task_id={} error={}", task_id, exc)
            _finalize(task_id, db_path, writer, TaskState.FAILED, error=error)
            return 1

        _mark_running(task_id, db_path)
        token = AsyncioCancelToken()
        try:
            summary = await _execute(task_id, db_path, spec, hooks, token, runner)
        except asyncio.CancelledError:
            token.cancel()
            error = TaskError.from_code(ErrCode.CANCELLED, "任务协程被取消")
            _finalize(task_id, db_path, writer, TaskState.CANCELLED, error=error)
            return 0
        except Exception as exc:
            logger.opt(exception=exc).error(
                "任务执行器抛出异常: task_id={} error={}", task_id, type(exc).__name__
            )
            if token.cancelled:
                error = TaskError.from_code(ErrCode.CANCELLED, "任务已被取消")
                _finalize(task_id, db_path, writer, TaskState.CANCELLED, error=error)
            else:
                error = TaskError.from_code(
                    ErrCode.INTERNAL_ERROR,
                    f"执行器异常：{type(exc).__name__}: {exc}",
                )
                _finalize(task_id, db_path, writer, TaskState.FAILED, error=error)
            return 0

        status, error = _resolve_final_status(summary, token)
        _finalize(
            task_id,
            db_path,
            writer,
            status,
            phase=summary.phase,
            summary=summary.model_dump(mode="json"),
            error=error,
        )
        return 0
    finally:
        if log_sink is not None:
            try:
                logger.remove(log_sink)
            except ValueError:  # pragma: no cover - sink 已移除
                pass


async def _execute(
    task_id: str,
    db_path: Path,
    spec: TaskSpec,
    hooks: TaskHooks,
    token: AsyncioCancelToken,
    runner: Any,
) -> TaskSummary:
    """在取消轮询 + 本地超时兜底两个看护任务下执行 runner。"""
    loop = asyncio.get_running_loop()
    _install_signal_handlers(token, loop)
    cancel_watch = asyncio.create_task(
        _poll_cancel_flag(task_id, db_path, token), name=f"watch-cancel-{task_id}"
    )
    timeout_watch = asyncio.create_task(
        _watch_local_timeout(task_id, spec.limits.timeout_seconds, token),
        name=f"watch-timeout-{task_id}",
    )
    try:
        return await _invoke_runner(runner, spec, hooks, token)
    finally:
        for watcher in (cancel_watch, timeout_watch):
            watcher.cancel()
        await asyncio.gather(cancel_watch, timeout_watch, return_exceptions=True)


async def _invoke_runner(
    runner: Any, spec: TaskSpec, hooks: TaskHooks, token: AsyncioCancelToken
) -> TaskSummary:
    """按 EngineRunner 协议调用执行器（兼容函数、带 run_task 的对象与 awaitable）。"""
    if hasattr(runner, "run_task") and not inspect.isfunction(runner):
        result = runner.run_task(spec, hooks, token)
    elif callable(runner):
        result = runner(spec, hooks, token)
    else:
        raise TypeError(f"执行器不可调用：{runner!r}")
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, TaskSummary):
        return result
    if isinstance(result, Mapping):
        return TaskSummary.model_validate(dict(result))
    raise TypeError(
        f"执行器返回类型不合法：{type(result).__name__}（期望 TaskSummary）"
    )


def runs_root_for(db_path: str | Path) -> Path:
    """返回任务运行目录根：与 artifacts / 日志一致的 <data_dir>/runs（计划书 4.3 节）。"""
    return Path(db_path).expanduser().parent / RUNS_DIR_NAME


def build_engine_runner(task_id: str, db_path: str | Path) -> Any:
    """构造"任务级运行目录"的引擎执行器：<data_dir>/runs/<task_id>/run-<n>/。

    计划书 4.3 节要求产物按请求级目录隔离（风险 R6：旧实现用全局 CountNumber 计数
    + rmtree，多实例会互删）。模块级 `libs.kunkun_engine.runner:run_task` 用的是
    默认 run_root（<运行期目录>/runs）+ spec_digest 前缀，服务端不能直接用，
    因此这里显式构造 TaskRunner，把 run_id 固定为 task_id。
    """
    from libs.kunkun_engine.runner import TaskRunner

    return TaskRunner(run_root=runs_root_for(db_path), run_id=str(task_id))


def adapt_runner(runner: Any, *, task_id: str, db_path: str | Path) -> Any:
    """把模块级引擎执行器换成任务级目录的执行器；其它执行器原样返回。

    只有默认候选 `libs.kunkun_engine.runner:run_task` 需要适配（它自带默认目录）；
    显式注入的 runner_spec（测试替身/自定义执行器）保持调用方给的实例。
    """
    module_name = str(getattr(runner, "__module__", ""))
    function_name = str(getattr(runner, "__name__", ""))
    if module_name == "libs.kunkun_engine.runner" and function_name == "run_task":
        return build_engine_runner(task_id, db_path)
    return runner


def resolve_runner(runner_spec: str | None) -> Any:
    """解析执行器：显式 `module:attr` 优先，否则按默认候选逐个尝试。

    抛：
        RunnerUnavailableError：所有候选都不可用（入口会把它写成 failed + internal_error）。
    """
    candidates = (runner_spec,) if runner_spec else DEFAULT_RUNNER_CANDIDATES
    errors: list[str] = []
    for candidate in candidates:
        module_name, _, attr_name = candidate.partition(":")
        try:
            module = importlib.import_module(module_name)
            runner = getattr(module, attr_name) if attr_name else module
            if runner is None:
                raise AttributeError(f"{candidate} 解析为 None")
            logger.info("任务执行器已就绪: {}", candidate)
            return runner
        except Exception as exc:  # noqa: BLE001 - 逐个候选尝试，最后统一报错
            errors.append(f"{candidate} -> {type(exc).__name__}: {exc}")
    raise RunnerUnavailableError(
        "任务执行器不可用（T4 内核尚未就绪或 runner_spec 配置错误）："
        + "；".join(errors)
    )


def _resolve_final_status(
    summary: TaskSummary, token: AsyncioCancelToken
) -> tuple[TaskState, TaskError | None]:
    """把 runner 返回的摘要归一化为终态 + 错误对象（保证终态不可变）。"""
    status = summary.status if isinstance(summary.status, TaskState) else TaskState.FAILED
    error = summary.error
    if token.cancelled and status is TaskState.SUCCEEDED:
        status = TaskState.CANCELLED
    if not status.is_terminal:
        status = TaskState.FAILED
    if status is TaskState.FAILED and error is None:
        error = TaskError.from_code(ErrCode.INTERNAL_ERROR, "执行器返回失败但未提供错误信息")
    if status is TaskState.TIMED_OUT and error is None:
        error = TaskError.from_code(ErrCode.TASK_TIMEOUT, "任务执行超时")
    if status is TaskState.CANCELLED and error is None:
        error = TaskError.from_code(ErrCode.CANCELLED, "任务已被取消")
    return status, error


def _mark_running(task_id: str, db_path: Path) -> None:
    """把任务从 preparing 推进到 running（仅活动态可迁移）。"""
    now = now_rfc3339()
    active = (TaskState.QUEUED.value, TaskState.PREPARING.value)
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute(
            """
            UPDATE tasks
               SET status = ?, pid = ?, started_at = COALESCE(started_at, ?), updated_at = ?
             WHERE task_id = ? AND status IN (?, ?)
            """,
            (TaskState.RUNNING.value, os.getpid(), now, now, task_id, *active),
        )


def _finalize(
    task_id: str,
    db_path: Path,
    writer: SqliteTaskWriter,
    status: TaskState,
    *,
    phase: TaskPhase | str | None = None,
    summary: Mapping[str, Any] | None = None,
    error: TaskError | None = None,
    exit_code: int = 0,
) -> bool:
    """写终态行 + 终态事件；父进程已抢先写入终态时返回 False（保持终态不可变）。"""
    phase_value = phase.value if isinstance(phase, TaskPhase) else phase
    updated = update_task_status(
        task_id,
        status,
        db_path=db_path,
        phase=phase_value,
        summary=summary,
        error=error,
        exit_code=exit_code,
    )
    if not updated:
        logger.warning(
            "任务终态未落库（可能已被 supervisor 写入终态）: task_id={} status={}",
            task_id,
            status,
        )
        return False
    event_type = _TERMINAL_EVENT_TYPES.get(status)
    if event_type is not None:
        existing = _find_terminal_event(task_id, db_path)
        if existing is None:
            writer.write_event(
                event_type,
                data={
                    "summary": dict(summary) if summary is not None else None,
                    "error": error.to_data() if error is not None else None,
                },
                phase=phase_value,
            )
        else:
            # 引擎已通过 hooks 发过终态事件（计划书 4.4 节 exactly-once）：
            # 这里不再补写，避免 SSE / webhook 侧看到两条终态事件。
            logger.debug(
                "终态事件已由引擎写入，跳过补写: task_id={} type={} seq={}",
                task_id,
                event_type.value,
                existing.seq,
            )
    logger.info(
        "任务子进程结束: task_id={} status={} phase={} error={}",
        task_id,
        status.value,
        phase_value,
        None if error is None else error.code.value,
    )
    return True


async def _poll_cancel_flag(
    task_id: str, db_path: Path, token: AsyncioCancelToken
) -> None:
    """每 CANCEL_POLL_INTERVAL_SECONDS 读一次 DB，看到取消位就取消令牌。"""
    while not token.cancelled:
        try:
            if read_cancel_requested(task_id, db_path):
                logger.info("检测到 cancel_requested，转为取消: task_id={}", task_id)
                token.cancel()
                return
        except sqlite3.Error as exc:  # pragma: no cover - 读失败下次再试
            logger.debug("轮询 cancel_requested 失败: task_id={} error={}", task_id, exc)
        await asyncio.sleep(CANCEL_POLL_INTERVAL_SECONDS)


async def _watch_local_timeout(
    task_id: str, timeout_seconds: int, token: AsyncioCancelToken
) -> None:
    """本地超时兜底：父进程看门狗失联时，子进程自己也要在超时后退出。

    两级兜底：先取消令牌（正常引擎会在可中断点退出）；若执行器完全忽略取消，
    再等 `LOCAL_TIMEOUT_HARD_EXIT_SECONDS` 后强制退出，避免父进程崩溃后
    留下永不结束的孤儿浏览器进程。
    """
    await asyncio.sleep(max(0.1, float(timeout_seconds)) + LOCAL_TIMEOUT_GRACE_SECONDS)
    if token.cancelled:
        return
    logger.warning(
        "任务子进程本地超时兜底触发（父进程可能已失联）: task_id={} timeout={}s",
        task_id,
        timeout_seconds,
    )
    token.cancel()
    await asyncio.sleep(LOCAL_TIMEOUT_HARD_EXIT_SECONDS)
    logger.critical(
        "执行器在本地超时后仍未响应取消，子进程强制退出: task_id={}", task_id
    )
    os._exit(3)


def _install_signal_handlers(token: AsyncioCancelToken, loop: asyncio.AbstractEventLoop) -> None:
    """SIGTERM/SIGINT → 取消令牌（子进程内 asyncio.Event，计划书 3.2 节）。"""

    def _handle(signum: int, _frame: Any) -> None:
        logger.warning(
            "任务子进程收到信号 {}，转为取消: task_id={}",
            signum,
            os.environ.get("KUNKUN_RUN_ID", "-"),
        )
        loop.call_soon_threadsafe(token.cancel)

    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(signum, _handle)
        except (ValueError, OSError, AttributeError):  # pragma: no cover - 非主线程
            logger.debug("无法安装信号处理器: signal={}", signum)


def _setup_task_logging(task_id: str, db_path: Path) -> int | None:
    """安装任务级文件日志 `<data_dir>/runs/<task_id>/logs/runner.log`。"""
    try:
        log_dir = Path(db_path).parent / RUNS_DIR_NAME / task_id / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        sink_id = logger.add(
            str(log_dir / TASK_LOG_FILE_NAME),
            level="INFO",
            encoding="utf-8",
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | {message}",
            enqueue=False,
            backtrace=False,
            diagnose=False,
        )
        logger.info(
            "任务子进程启动: task_id={} pid={} task_child={} file_sink_enqueue={}",
            task_id,
            os.getpid(),
            is_task_child_process(),
            TASK_FILE_LOG_ENQUEUE,
        )
        return sink_id
    except Exception as exc:  # pragma: no cover - 日志目录不可写不影响任务
        logger.warning("任务子进程日志不可用: task_id={} error={}", task_id, exc)
        return None


def _find_terminal_event(task_id: str, db_path: Path) -> Any:
    """返回库内已有的终态事件；查询失败时返回 None（交由后续写入兜底）。

    延迟 import `api_service.events`：该模块依赖 httpx，只在真正需要判重时加载，
    子进程启动路径保持轻量。
    """
    try:
        from api_service.events import find_terminal_event

        return find_terminal_event(task_id, db_path=db_path)
    except sqlite3.Error as exc:  # pragma: no cover - 事件表故障时按"没有"处理
        logger.warning(
            "读取终态事件失败，按缺失处理: task_id={} error={}", task_id, exc
        )
        return None


def _record_child_crash(task_id: str, db_path: Path, exc: BaseException) -> None:
    """子进程顶层异常兜底：尽力把 failed + internal_error 写回 DB。"""
    try:
        if not Path(db_path).exists():
            return
        storage.init_db(db_path)
        writer = SqliteTaskWriter(db_path, task_id)
        error = TaskError.from_code(
            ErrCode.INTERNAL_ERROR,
            f"任务子进程异常退出：{type(exc).__name__}: {exc}",
        )
        _finalize(task_id, db_path, writer, TaskState.FAILED, error=error)
    except Exception:  # pragma: no cover - 兜底写入失败只记日志
        logger.exception("子进程兜底写入终态失败: task_id={}", task_id)


if __name__ == "__main__":  # pragma: no cover - 调试入口
    if len(sys.argv) < 3:
        print("用法: python -m api_service.runner_worker <task_id> <db_path> [runner_spec]")
        raise SystemExit(2)
    main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
