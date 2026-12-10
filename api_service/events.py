"""任务事件流：事件写入、SSE 生成器、JSON 增量与终态 webhook（计划书 4.4 / 7.5 节）。

本模块把 `task_events` 表变成可复用的对外事件通道，HTTP 端点由 T8 在
`api_service/routers/tasks.py` 接线；本文件只提供纯逻辑：

- `append_event`：`BEGIN IMMEDIATE` 事务内自增 seq 写一条事件（单任务内严格递增）；
- `iter_events` / `latest_event` / `find_terminal_event`：JSON 增量拉取
  （`?format=json&since_seq=` 的实现基础）；
- `sse_stream`：SSE 异步生成器（`event:` / `id:` / `data:` 三段 +
  `event: heartbeat` 心跳），终态事件发出后自动结束；
- `deliver_webhook`：只投递终态事件，头
  `X-Kunkun-Signature: sha256=<HMAC(secret, body)>`；失败按 1s/4s/16s 指数退避重试 3 次，
  最终失败只追加 `callback_failed` 事件，**绝不修改 tasks 行**（计划书 4.4 节）。

SSE 帧格式（计划书 4.4 节）::

    event: visit.completed
    id: 12
    data: {"seq":12,"task_id":"tsk_...","at":"...","type":"visit.completed","data":{...}}

    event: heartbeat
    data: {"at":"..."}

设计约束：
- 不 import FastAPI（HTTP 接线由路由层负责），只依赖 sqlite3 / loguru / httpx；
- `append_event` 的写入失败会抛出 sqlite3.Error，由调用方决定如何处理；
- webhook 的 secret 只从显式参数或环境变量 `KUNKUN_API_WEBHOOK_SECRET` 读取，
  不落库、不回显；失败事件里的 callback_url 已脱敏（去 userinfo / query / fragment）。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import sqlite3
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

import httpx
from loguru import logger

from api_service import storage
from api_service.models import now_rfc3339
from api_service.no_proxy import NO_PROXY_ENVS, sanitize_no_proxy
from libs.kunkun_engine.spec import TaskEventType, TaskPhase, TaskState

if TYPE_CHECKING:  # pragma: no cover - 仅类型检查
    from api_service.supervisor import TaskRecord

__all__ = [
    "DEFAULT_SSE_HEARTBEAT_SECONDS",
    "DEFAULT_SSE_POLL_INTERVAL_SECONDS",
    "DEFAULT_WEBHOOK_BACKOFF_SECONDS",
    "DEFAULT_WEBHOOK_MAX_RETRIES",
    "DEFAULT_WEBHOOK_TIMEOUT_SECONDS",
    "SSE_CONTENT_TYPE",
    "SSE_HEADERS",
    "TERMINAL_EVENT_BY_STATE",
    "TERMINAL_EVENT_TYPES",
    "WEBHOOK_SECRET_ENV",
    "WEBHOOK_SIGNATURE_HEADER",
    "TaskEventRecord",
    "WebhookDeliveryResult",
    "append_event",
    "build_heartbeat_frame",
    "deliver_webhook",
    "find_terminal_event",
    "format_sse_frame",
    "iter_events",
    "latest_event",
    "resolve_webhook_secret",
    "sign_webhook_body",
    "sse_stream",
    "validate_callback_url",
]

#: SSE 响应头：T8 的 StreamingResponse 直接复用（计划书 4.4 节）
SSE_CONTENT_TYPE: Final[str] = "text/event-stream; charset=utf-8"
SSE_HEADERS: Final[dict[str, str]] = {
    "Content-Type": SSE_CONTENT_TYPE,
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    # 让 nginx 等反向代理不要缓冲 SSE 帧
    "X-Accel-Buffering": "no",
}
#: 心跳间隔（计划书 4.4 节：15s）与轮询间隔（事件产生 → SSE < 1s，计划书 9.3 节）
DEFAULT_SSE_HEARTBEAT_SECONDS: Final[float] = 15.0
DEFAULT_SSE_POLL_INTERVAL_SECONDS: Final[float] = 0.2
#: webhook 签名头、secret 环境变量与重试策略（计划书 4.4 / 7.3 节）
WEBHOOK_SIGNATURE_HEADER: Final[str] = "X-Kunkun-Signature"
WEBHOOK_SECRET_ENV: Final[str] = "KUNKUN_API_WEBHOOK_SECRET"
DEFAULT_WEBHOOK_MAX_RETRIES: Final[int] = 3
DEFAULT_WEBHOOK_BACKOFF_SECONDS: Final[tuple[float, ...]] = (1.0, 4.0, 16.0)
DEFAULT_WEBHOOK_TIMEOUT_SECONDS: Final[float] = 10.0
#: 回调请求的 User-Agent，便于对方日志定位来源
WEBHOOK_USER_AGENT: Final[str] = "SCOPE-API/1 webhook"

#: 终态状态 → 终态事件类型（interrupted 没有专属事件，按 failed 事件投递）
TERMINAL_EVENT_BY_STATE: Final[dict[TaskState, TaskEventType]] = {
    TaskState.SUCCEEDED: TaskEventType.TASK_SUCCEEDED,
    TaskState.FAILED: TaskEventType.TASK_FAILED,
    TaskState.CANCELLED: TaskEventType.TASK_CANCELLED,
    TaskState.TIMED_OUT: TaskEventType.TASK_TIMED_OUT,
    TaskState.INTERRUPTED: TaskEventType.TASK_FAILED,
}
#: 终态事件类型集合（SSE 流用它决定何时结束）
TERMINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        TaskEventType.TASK_SUCCEEDED.value,
        TaskEventType.TASK_FAILED.value,
        TaskEventType.TASK_CANCELLED.value,
        TaskEventType.TASK_TIMED_OUT.value,
    }
)


# --------------------------------------------------------------------------- #
# 事件记录与写入
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TaskEventRecord:
    """`task_events` 的一行（SSE data 与 JSON 增量拉取的公共形状）。

    与 T1 的 `TaskEvent`（引擎侧内存模型）字段一一对应，但这里直接承载
    服务端分配的 `seq` 与落库时间 `at`；`data` 是事件载荷（已解析的 dict）。
    """

    task_id: str
    seq: int
    at: str
    type: str
    phase: str | None = None
    visit_index: int | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        """是否为终态事件（SSE 收到后即可结束流）。"""
        return self.type in TERMINAL_EVENT_TYPES

    def payload(self) -> dict[str, Any]:
        """返回 SSE data / webhook body 的 JSON 形状（计划书 4.4 节样例）。"""
        return {
            "seq": self.seq,
            "task_id": self.task_id,
            "at": self.at,
            "type": self.type,
            "data": self.data,
        }

    def payload_json(self) -> str:
        """返回紧凑 JSON（中文不转义），保证 SSE 与 webhook 字节一致。"""
        return json.dumps(self.payload(), ensure_ascii=False, separators=(",", ":"))

    def to_sse_frame(self) -> str:
        """渲染成 SSE 三段帧：event / id / data + 空行结尾。"""
        return f"event: {self.type}\nid: {self.seq}\ndata: {self.payload_json()}\n\n"


def _normalize_event_type(event_type: TaskEventType | str) -> str:
    """事件类型枚举 → 文本值。"""
    if isinstance(event_type, TaskEventType):
        return event_type.value
    text = str(event_type or "").strip()
    if not text:
        raise ValueError("事件类型不能为空")
    return text


def _decode_payload(raw: Any) -> dict[str, Any]:
    """解析库里的 payload_json；非法/非对象按空 dict 处理并告警。"""
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        logger.warning("任务事件 payload_json 解析失败: {}", raw)
        return {}
    return value if isinstance(value, dict) else {"value": value}


def _row_to_event(row: sqlite3.Row) -> TaskEventRecord:
    """sqlite3.Row → TaskEventRecord。"""
    visit_index = row["visit_index"]
    return TaskEventRecord(
        task_id=str(row["task_id"]),
        seq=int(row["seq"]),
        at=str(row["at"]),
        type=str(row["type"]),
        phase=None if row["phase"] is None else str(row["phase"]),
        visit_index=None if visit_index is None else int(visit_index),
        data=_decode_payload(row["payload_json"]),
    )


def append_event(
    task_id: str,
    event_type: TaskEventType | str,
    payload: Mapping[str, Any] | None = None,
    *,
    db_path: str | Path | None = None,
    phase: TaskPhase | str | None = None,
    visit_index: int | None = None,
    at: str | None = None,
) -> int:
    """在 `BEGIN IMMEDIATE` 事务里写一条事件并返回分配到的 seq。

    单任务内 seq 从 1 开始严格递增：并发写者会被写锁串行化，读到的永远是连续序号
    （计划书 4.4 节；SSE 的 `Last-Event-ID` / JSON 的 `since_seq` 都依赖这一点）。

    抛：
        ValueError：task_id / event_type 为空。
        sqlite3.Error：任务行不存在（外键）或数据库不可写。
    """
    resolved_task_id = str(task_id or "").strip()
    if not resolved_task_id:
        raise ValueError("append_event 需要非空 task_id")
    type_value = _normalize_event_type(event_type)
    phase_value = (
        phase.value
        if isinstance(phase, TaskPhase)
        else (str(phase) if phase is not None else None)
    )
    payload_text = (
        None
        if payload is None
        else json.dumps(dict(payload), ensure_ascii=False, default=str)
    )
    event_at = at or now_rfc3339()

    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM task_events WHERE task_id = ?",
            (resolved_task_id,),
        ).fetchone()
        seq = int(row[0]) if row is not None else 1
        conn.execute(
            """
            INSERT INTO task_events(task_id, seq, at, type, phase, visit_index, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resolved_task_id,
                seq,
                event_at,
                type_value,
                phase_value,
                visit_index,
                payload_text,
            ),
        )
    return seq


def iter_events(
    task_id: str,
    since_seq: int = 0,
    *,
    limit: int | None = None,
    db_path: str | Path | None = None,
) -> Iterator[TaskEventRecord]:
    """按 seq 升序返回 `seq > since_seq` 的事件（JSON 增量拉取/SSE 的基础）。

    `limit` 用于 `?format=json` 分页；任务不存在时返回空迭代器。
    """
    sql = (
        "SELECT task_id, seq, at, type, phase, visit_index, payload_json"
        " FROM task_events WHERE task_id = ? AND seq > ? ORDER BY seq"
    )
    params: list[Any] = [str(task_id), max(0, int(since_seq))]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(0, int(limit)))
    conn = storage.get_connection(db_path)
    cursor = conn.execute(sql, tuple(params))
    try:
        for row in cursor:
            yield _row_to_event(row)
    finally:
        cursor.close()


def latest_event(
    task_id: str, db_path: str | Path | None = None
) -> TaskEventRecord | None:
    """返回该任务最新一条事件；没有事件返回 None。"""
    conn = storage.get_connection(db_path)
    row = conn.execute(
        "SELECT task_id, seq, at, type, phase, visit_index, payload_json"
        " FROM task_events WHERE task_id = ? ORDER BY seq DESC LIMIT 1",
        (str(task_id),),
    ).fetchone()
    return None if row is None else _row_to_event(row)


def find_terminal_event(
    task_id: str, db_path: str | Path | None = None
) -> TaskEventRecord | None:
    """返回该任务最后一条终态事件（webhook 优先复用已落库的终态事件）。"""
    placeholders = ",".join("?" for _ in TERMINAL_EVENT_TYPES)
    conn = storage.get_connection(db_path)
    row = conn.execute(
        "SELECT task_id, seq, at, type, phase, visit_index, payload_json"
        f" FROM task_events WHERE task_id = ? AND type IN ({placeholders})"
        " ORDER BY seq DESC LIMIT 1",
        (str(task_id), *sorted(TERMINAL_EVENT_TYPES)),
    ).fetchone()
    return None if row is None else _row_to_event(row)


# --------------------------------------------------------------------------- #
# SSE
# --------------------------------------------------------------------------- #


def format_sse_frame(event: TaskEventRecord) -> str:
    """把事件渲染成 SSE 帧（`event:` / `id:` / `data:` 三段）。"""
    return event.to_sse_frame()


def build_heartbeat_frame(at: str | None = None) -> str:
    """构造 SSE 心跳帧（仅 event + data，无 id；计划书 4.4 节）。"""
    timestamp = at or now_rfc3339()
    payload = json.dumps({"at": timestamp}, ensure_ascii=False, separators=(",", ":"))
    return f"event: heartbeat\ndata: {payload}\n\n"


def _load_task_record(
    task_id: str, db_path: str | Path | None
) -> TaskRecord | None:
    """延迟 import 调度层读取任务行，避免 events ↔ supervisor 模块级循环依赖。"""
    from api_service.supervisor import get_task_record

    return get_task_record(task_id, db_path)


async def sse_stream(
    task_id: str,
    since_seq: int = 0,
    *,
    heartbeat_seconds: float = DEFAULT_SSE_HEARTBEAT_SECONDS,
    poll_interval: float = DEFAULT_SSE_POLL_INTERVAL_SECONDS,
    db_path: str | Path | None = None,
    stop_on_terminal: bool = True,
) -> AsyncIterator[str]:
    """SSE 异步生成器：先补发历史事件，再持续轮询新事件并定期心跳。

    参数：
        task_id：任务 ID（调用方应在 HTTP 层先校验存在性并鉴权）。
        since_seq：从该 seq 之后开始（`Last-Event-ID` 或 `?since_seq=`）。
        heartbeat_seconds：无事件时的心跳间隔，默认 15s（计划书 4.4 节）。
        poll_interval：DB 轮询间隔，默认 0.2s（事件 → SSE < 1s，计划书 9.3 节）。
        stop_on_terminal：True 时发出终态事件后自动结束；False 则持续心跳直到调用方断开。

    产出：
        str 类型的 SSE 帧（UTF-8 文本，帧之间以空行分隔），可直接交给
        `starlette.responses.StreamingResponse`（配合 `SSE_HEADERS`）。
    """
    if heartbeat_seconds <= 0:
        raise ValueError("heartbeat_seconds 必须 > 0")
    if poll_interval <= 0:
        raise ValueError("poll_interval 必须 > 0")

    last_seq = max(0, int(since_seq))
    last_output = time.monotonic()
    while True:
        events = list(iter_events(task_id, last_seq, db_path=db_path))
        if events:
            for event in events:
                last_seq = event.seq
                last_output = time.monotonic()
                yield event.to_sse_frame()
                if stop_on_terminal and event.is_terminal:
                    return
            # 还有新事件时立刻再查一轮，降低“事件产生 → SSE 到达”的延迟
            continue
        if stop_on_terminal:
            record = _load_task_record(task_id, db_path)
            if record is None or record.is_terminal:
                return
        now = time.monotonic()
        if now - last_output >= heartbeat_seconds:
            last_output = now
            yield build_heartbeat_frame()
        await asyncio.sleep(poll_interval)


# --------------------------------------------------------------------------- #
# Webhook
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class WebhookDeliveryResult:
    """一次 webhook 投递的结果（供调用方/测试断言，不落库）。"""

    task_id: str
    delivered: bool
    attempts: int = 0
    status_code: int | None = None
    error: str | None = None
    skipped_reason: str | None = None
    callback_url: str | None = None
    event_seq: int | None = None
    event_type: str | None = None


def resolve_webhook_secret(explicit: str | None = None) -> str | None:
    """解析 webhook secret：显式参数 > 环境变量 `KUNKUN_API_WEBHOOK_SECRET`。

    返回 None 表示未配置（此时不投递，避免发送无法验签的回调）。
    """
    raw = explicit if explicit is not None else os.environ.get(WEBHOOK_SECRET_ENV, "")
    value = str(raw or "").strip()
    return value or None


def sign_webhook_body(secret: str, body: bytes | str) -> str:
    """计算 `X-Kunkun-Signature` 头值：`sha256=<HMAC-SHA256(secret, body)>`。"""
    payload = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    digest = hmac.new(str(secret).encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _is_private_or_local_host(host: str | None) -> bool:
    """判断主机是否为回环/内网/链路本地等禁止回调的地址（literal IP + localhost）。

    域名不做 DNS 解析（DNS rebinding 的完整防护属于 T11 的 SSRF 加固），这里先挡住
    明显的字面量内网地址，避免最基本的 SSRF 误用。
    """
    text = str(host or "").strip().lower().strip("[]")
    if not text:
        return True
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _resolve_allow_private(allow_private: bool | None) -> bool:
    """解析是否允许回调内网地址：显式参数 > 环境变量（与 APISettings 同一开关名）。"""
    if allow_private is not None:
        return bool(allow_private)
    raw = os.environ.get("KUNKUN_API_ALLOW_PRIVATE_TARGETS", "")
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def validate_callback_url(url: str, *, allow_private: bool = False) -> str | None:
    """校验回调 URL；合法返回 None，不合法返回中文原因。

    规则与 TaskSpec 的 `output.callback_url` 一致（仅 http/https + 非空主机），
    并额外拒绝内网/回环字面量地址（计划书 7.4 节；完整白名单由 T11 补）。
    """
    text = str(url or "").strip()
    if not text:
        return "callback_url 不能为空"
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        return f"callback_url 不是合法 URL：{exc}"
    if parsed.scheme.lower() not in {"http", "https"}:
        return "callback_url 协议必须是 http 或 https"
    if not parsed.hostname:
        return "callback_url 缺少主机名"
    if not allow_private and _is_private_or_local_host(parsed.hostname):
        return "callback_url 指向内网/回环地址（需显式允许内网回调）"
    return None


def _redact_callback_url(url: str) -> str:
    """脱敏回调 URL：去掉 userinfo、query、fragment，只保留 scheme://host[:port]/path。"""
    try:
        parsed = urlsplit(str(url or ""))
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        path = parsed.path or "/"
        scheme = parsed.scheme or "http"
        return f"{scheme}://{host}{port}{path}"
    except ValueError:
        return "<invalid-url>"


def _resolve_task_record(
    task: TaskRecord | str, db_path: str | Path | None
) -> TaskRecord | None:
    """接受 TaskRecord 或 task_id，统一拿到任务记录。"""
    if isinstance(task, str):
        return _load_task_record(task, db_path)
    if getattr(task, "task_id", None):
        return task
    return None


def _terminal_event_for(
    record: TaskRecord, db_path: str | Path | None
) -> TaskEventRecord:
    """取（必要时补写）任务的终态事件：worker 已写过就复用，否则按任务行补一条。"""
    existing = find_terminal_event(record.task_id, db_path=db_path)
    if existing is not None:
        return existing
    event_type = TERMINAL_EVENT_BY_STATE.get(record.status, TaskEventType.TASK_FAILED)
    payload: dict[str, Any] = {
        "summary": record.summary,
        "error": record.error.to_data() if record.error is not None else None,
    }
    event_at = record.finished_at or now_rfc3339()
    seq = append_event(
        record.task_id,
        event_type,
        payload,
        db_path=db_path,
        phase=record.phase,
        at=event_at,
    )
    return TaskEventRecord(
        task_id=record.task_id,
        seq=seq,
        at=event_at,
        type=event_type.value,
        phase=record.phase.value if record.phase is not None else None,
        data=payload,
    )


def _event_from_mapping(
    task_id: str, event: Mapping[str, Any]
) -> TaskEventRecord:
    """把外部传入的事件 dict（SSE data 形状）转成 TaskEventRecord。"""
    raw_data = event.get("data")
    data = dict(raw_data) if isinstance(raw_data, Mapping) else {}
    raw_index = event.get("visit_index")
    visit_index = (
        int(raw_index)
        if isinstance(raw_index, int) and not isinstance(raw_index, bool)
        else None
    )
    return TaskEventRecord(
        task_id=str(event.get("task_id") or task_id),
        seq=int(event.get("seq") or 0),
        at=str(event.get("at") or now_rfc3339()),
        type=str(event.get("type") or TaskEventType.TASK_FAILED.value),
        phase=None if event.get("phase") is None else str(event.get("phase")),
        visit_index=visit_index,
        data=data,
    )


def _record_callback_failure(
    task_id: str,
    db_path: str | Path | None,
    *,
    callback_url: str | None,
    attempts: int,
    status_code: int | None,
    error: str | None,
    reason: str | None = None,
    event: TaskEventRecord | None = None,
) -> None:
    """追加 `callback_failed` 事件；只写 task_events，绝不碰 tasks 行（计划书 4.4 节）。"""
    payload: dict[str, Any] = {
        "callback_url": callback_url,
        "attempts": attempts,
        "status_code": status_code,
        "error": error,
        "reason": reason,
        "event": None
        if event is None
        else {"type": event.type, "seq": event.seq},
    }
    try:
        append_event(
            task_id, TaskEventType.CALLBACK_FAILED, payload, db_path=db_path
        )
    except sqlite3.Error as exc:  # pragma: no cover - 事件表故障不能影响主流程
        logger.warning("写入 callback_failed 事件失败: task_id={} error={}", task_id, exc)


#: 兼容别名：T18 时归一函数落在本模块的私有名 _sanitize_no_proxy；T23 把它提升到
#: api_service.no_proxy 之后，这里只做 re-export —— 既有测试与文档引用的是旧名字，
#: 「同一个坑的两处修复共用一份实现」比改名更重要。
_sanitize_no_proxy = sanitize_no_proxy


async def deliver_webhook(
    task: TaskRecord | str,
    event: TaskEventRecord | Mapping[str, Any] | None = None,
    *,
    db_path: str | Path | None = None,
    secret: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    max_retries: int = DEFAULT_WEBHOOK_MAX_RETRIES,
    backoff_seconds: Sequence[float] = DEFAULT_WEBHOOK_BACKOFF_SECONDS,
    timeout_seconds: float = DEFAULT_WEBHOOK_TIMEOUT_SECONDS,
    allow_private: bool | None = None,
) -> WebhookDeliveryResult:
    """把任务的终态事件 POST 到 `output.callback_url`（计划书 4.4 节）。

    行为：
    - 只投递终态任务；非终态/无 callback_url/无 secret/URL 非法时跳过（结果带 skipped_reason）；
    - 请求头 `X-Kunkun-Signature: sha256=<HMAC-SHA256(secret, body)>`，
      body 是终态事件的紧凑 JSON（与 SSE data 同一形状）；
    - 失败按 `backoff_seconds`（默认 1s/4s/16s）重试 `max_retries` 次（默认 3 次，
      即最多 4 次尝试）；最终失败只追加 `callback_failed` 事件，**不修改任务状态**；
    - `transport` / `sleep` 可注入（单测用 httpx.MockTransport 与假 sleep，不真正等待）。

    参数：
        task：`TaskRecord` 或 task_id。
        event：可显式指定要投递的终态事件；None 时复用数据库里的终态事件，没有则补写一条。
        secret：webhook secret；None 时读环境变量 `KUNKUN_API_WEBHOOK_SECRET`。
        allow_private：是否允许回调内网/回环地址；None 时读环境变量
            `KUNKUN_API_ALLOW_PRIVATE_TARGETS`（与 APISettings 同名开关）。
    """
    record = _resolve_task_record(task, db_path)
    if record is None:
        return WebhookDeliveryResult(
            task_id=str(task), delivered=False, skipped_reason="task_not_found"
        )
    task_id = record.task_id
    if not record.status.is_terminal:
        return WebhookDeliveryResult(
            task_id=task_id, delivered=False, skipped_reason="task_not_terminal"
        )

    try:
        spec = record.spec
    except Exception as exc:  # spec 损坏属于内部数据问题，不写回调请求
        logger.warning("webhook 跳过：任务 spec 无法解析 task_id={} error={}", task_id, exc)
        return WebhookDeliveryResult(
            task_id=task_id, delivered=False, skipped_reason="spec_unreadable"
        )
    callback_url = spec.output.callback_url
    if not callback_url:
        return WebhookDeliveryResult(
            task_id=task_id, delivered=False, skipped_reason="no_callback_url"
        )
    redacted_url = _redact_callback_url(callback_url)

    validation_error = validate_callback_url(
        callback_url, allow_private=_resolve_allow_private(allow_private)
    )
    if validation_error is not None:
        logger.warning(
            "webhook 跳过：非法/内网 callback_url task_id={} url={} reason={}",
            task_id,
            redacted_url,
            validation_error,
        )
        _record_callback_failure(
            task_id,
            db_path,
            callback_url=redacted_url,
            attempts=0,
            status_code=None,
            error=validation_error,
            reason="invalid_callback_url",
        )
        return WebhookDeliveryResult(
            task_id=task_id,
            delivered=False,
            skipped_reason="invalid_callback_url",
            error=validation_error,
            callback_url=redacted_url,
        )

    resolved_secret = resolve_webhook_secret(secret)
    if resolved_secret is None:
        logger.warning(
            "webhook 跳过：未配置 {}（不允许发送无法验签的回调）task_id={}",
            WEBHOOK_SECRET_ENV,
            task_id,
        )
        _record_callback_failure(
            task_id,
            db_path,
            callback_url=redacted_url,
            attempts=0,
            status_code=None,
            error=f"未配置环境变量 {WEBHOOK_SECRET_ENV}",
            reason="webhook_secret_missing",
        )
        return WebhookDeliveryResult(
            task_id=task_id,
            delivered=False,
            skipped_reason="webhook_secret_missing",
            callback_url=redacted_url,
        )

    if event is None:
        event_record = _terminal_event_for(record, db_path)
    elif isinstance(event, TaskEventRecord):
        event_record = event
    else:
        event_record = _event_from_mapping(task_id, event)
    if not event_record.is_terminal:
        logger.warning(
            "webhook 跳过：传入事件不是终态事件 task_id={} type={}",
            task_id,
            event_record.type,
        )
        return WebhookDeliveryResult(
            task_id=task_id,
            delivered=False,
            skipped_reason="event_not_terminal",
            callback_url=redacted_url,
            event_seq=event_record.seq,
            event_type=event_record.type,
        )

    body_bytes = event_record.payload_json().encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": WEBHOOK_USER_AGENT,
        WEBHOOK_SIGNATURE_HEADER: sign_webhook_body(resolved_secret, body_bytes),
        "X-Kunkun-Event": event_record.type,
        "X-Kunkun-Event-Id": str(event_record.seq),
    }
    sleep_fn = sleep or asyncio.sleep
    retries = max(0, int(max_retries))
    attempts = 0
    status_code: int | None = None
    last_error: str | None = None

    timeout = httpx.Timeout(max(0.1, float(timeout_seconds)))
    # 建 client 前防御性归一 NO_PROXY：否则 NO_PROXY 里带 [::1] 的机器会在下一行
    # 建对象阶段直接抛 InvalidURL（httpx 0.28 的 trust_env 解析），webhook 永远投不出去。
    # 实现在 api_service.no_proxy（与 mcp_server.build_http_client 共用同一份）。
    sanitize_no_proxy()
    async with httpx.AsyncClient(
        transport=transport, timeout=timeout, follow_redirects=False
    ) as client:
        for attempt in range(1, retries + 2):
            attempts = attempt
            try:
                response = await client.post(
                    callback_url, content=body_bytes, headers=headers
                )
                status_code = int(response.status_code)
            except Exception as exc:  # noqa: BLE001 - 网络错误统一重试
                last_error = f"{type(exc).__name__}: {exc}"
                status_code = None
            else:
                if 200 <= status_code < 300:
                    logger.info(
                        "webhook 投递成功: task_id={} url={} attempts={} status={} event={}",
                        task_id,
                        redacted_url,
                        attempts,
                        status_code,
                        event_record.type,
                    )
                    return WebhookDeliveryResult(
                        task_id=task_id,
                        delivered=True,
                        attempts=attempts,
                        status_code=status_code,
                        callback_url=redacted_url,
                        event_seq=event_record.seq,
                        event_type=event_record.type,
                    )
                last_error = f"HTTP {status_code}"
            logger.warning(
                "webhook 投递失败（第 {}/{} 次）: task_id={} url={} error={}",
                attempt,
                retries + 1,
                task_id,
                redacted_url,
                last_error,
            )
            if attempt <= retries:
                if backoff_seconds:
                    index = min(attempt - 1, len(backoff_seconds) - 1)
                    delay = max(0.0, float(backoff_seconds[index]))
                else:
                    delay = 0.0
                await sleep_fn(delay)

    _record_callback_failure(
        task_id,
        db_path,
        callback_url=redacted_url,
        attempts=attempts,
        status_code=status_code,
        error=last_error,
        reason="delivery_failed",
        event=event_record,
    )
    logger.error(
        "webhook 投递最终失败，已记录 callback_failed: task_id={} attempts={} error={}",
        task_id,
        attempts,
        last_error,
    )
    return WebhookDeliveryResult(
        task_id=task_id,
        delivered=False,
        attempts=attempts,
        status_code=status_code,
        error=last_error,
        callback_url=redacted_url,
        event_seq=event_record.seq,
        event_type=event_record.type,
    )
