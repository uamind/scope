"""引擎与调用方之间的注入接口：进度、结果、日志与取消（计划书 3.3 / 4.3 节）。

执行内核只依赖这里的 Protocol，不依赖任何 GUI / FastAPI / SQLite 实现：

- ProgressSink：任务事件回调（写入 SQLite 事件表、推 SSE、更新 GUI 表格）；
- ResultSink：单轮结果回调（写结果表、产物登记、报告落盘）；
- LogSink：任务级日志回调（写 runs/<task_id>/logs/）；
- TaskHooks：三个 sink 的容器，提供空实现安全的 emit_* 便捷方法；
- EngineRunner：执行器协议，async run_task(spec, hooks, cancel_token)；
- CancelToken / AsyncioCancelToken：统一取消语义（计划书 4.2 三级取消）。

本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from loguru import logger

from libs.kunkun_engine.spec import TaskEvent, TaskSpec, TaskSummary, VisitResult

__all__ = [
    "AsyncioCancelToken",
    "CancelToken",
    "EngineRunner",
    "LogSink",
    "ProgressSink",
    "ResultSink",
    "TaskHooks",
]

#: loguru 支持的级别名；未知级别统一回退到 INFO
_LOGURU_LEVELS: frozenset[str] = frozenset(
    {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
)


def _loguru_level(level: str) -> str:
    """把外部传入的日志级别名归一化为 loguru 接受的级别。"""
    name = str(level or "info").strip().upper()
    if name == "WARN":
        return "WARNING"
    return name if name in _LOGURU_LEVELS else "INFO"


@runtime_checkable
class ProgressSink(Protocol):
    """进度事件接收方（实现方通常是服务层事件表写入器或 GUI 适配器）。"""

    def on_event(self, event: TaskEvent) -> None:
        """接收一条任务事件；实现方负责分配 seq 与持久化。"""
        ...


@runtime_checkable
class ResultSink(Protocol):
    """单轮结果接收方（实现方通常是结果表/报告/产物登记）。"""

    def on_result(self, result: VisitResult) -> None:
        """接收一轮访问结果。"""
        ...


@runtime_checkable
class LogSink(Protocol):
    """任务级日志接收方（实现方通常是 runs/<task_id>/logs/ 文件 sink）。"""

    def on_log(
        self,
        level: str,
        message: str,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        """接收一条任务日志。"""
        ...


@runtime_checkable
class CancelToken(Protocol):
    """取消令牌协议：引擎在每个可中断点轮询 cancelled / await wait()。"""

    @property
    def cancelled(self) -> bool:
        """是否已被请求取消。"""
        ...

    async def wait(self, timeout: float | None = None) -> bool:
        """等待取消信号；返回 True 表示已取消，超时返回 False。"""
        ...


class AsyncioCancelToken:
    """基于 asyncio.Event 的取消令牌（单事件循环内使用）。

    服务层收到取消请求时可调用 cancel()；子进程收到 SIGTERM 时同样调用
    cancel()，引擎在下一个可中断点退出并写 cancelled 终态。
    """

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        """请求取消（幂等）。"""
        self._event.set()

    @property
    def cancelled(self) -> bool:
        """是否已被请求取消。"""
        return self._event.is_set()

    async def wait(self, timeout: float | None = None) -> bool:
        """等待取消信号；返回 True 表示已取消，超时返回 False。"""
        if self._event.is_set():
            return True
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            return False
        return True


@dataclass(slots=True)
class TaskHooks:
    """任务执行期注入的三个 sink 容器；任何一项都可以为 None（空实现）。"""

    progress: ProgressSink | None = None
    result: ResultSink | None = None
    log: LogSink | None = None

    @classmethod
    def empty(cls) -> TaskHooks:
        """返回三个 sink 都为空的容器（dry_run / 单测使用）。"""
        return cls()

    def emit_event(self, event: TaskEvent) -> None:
        """向 ProgressSink 推送一条事件；未注入时静默跳过。"""
        if self.progress is not None:
            self.progress.on_event(event)

    def emit_result(self, result: VisitResult) -> None:
        """向 ResultSink 推送一轮结果；未注入时静默跳过。"""
        if self.result is not None:
            self.result.on_result(result)

    def emit_log(
        self,
        level: str,
        message: str,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        """向 LogSink 推送一条日志；未注入时回退到 loguru，保证日志不丢。"""
        if self.log is not None:
            self.log.on_log(level, message, context)
            return
        if context:
            detail = ", ".join(f"{key}={value!r}" for key, value in context.items())
            message = f"{message} | {detail}"
        logger.log(_loguru_level(level), message)


@runtime_checkable
class EngineRunner(Protocol):
    """执行器协议：一次调用跑完一个任务，返回任务摘要。

    实现方（T4 的 SessionRunner）约定：
    - 不向调用方抛异常，失败信息写入 TaskSummary.error；
    - 通过 hooks 实时推送事件与单轮结果；
    - 每个可中断点轮询 cancel_token，取消后返回 status=cancelled 的摘要。
    """

    async def run_task(
        self,
        spec: TaskSpec,
        hooks: TaskHooks,
        cancel_token: CancelToken,
    ) -> TaskSummary:
        """执行一次完整任务并返回摘要。"""
        ...
