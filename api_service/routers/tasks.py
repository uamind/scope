"""任务路由：创建/查询/事件/结果/取消/重试/预览 + 产物下载（计划书 4.2-4.5 / 5.2 / 5.3 节）。

端点（全部挂在 /api/v1 下）：

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| POST | /tasks | tasks:write | 创建任务；支持 Idempotency-Key、?wait=N（<=30s）、dry_run |
| GET | /tasks | tasks:read | 列表：status/tag/时间过滤 + keyset cursor 分页 |
| POST | /tasks/preview | tasks:read | 只生成执行计划（dry_run，不启浏览器，目标 <300ms） |
| GET | /tasks/{id} | tasks:read | 详情 + 进度 |
| GET | /tasks/{id}/events | tasks:read | SSE 事件流 / ?format=json&since_seq= 增量 |
| GET | /tasks/{id}/results | tasks:read | 结果最小集（分页，字段对齐 4.5 节） |
| POST | /tasks/{id}/cancel | tasks:write | 取消（幂等） |
| POST | /tasks/{id}/retry | tasks:write | 复制 spec 重跑（生成新 task_id） |
| GET | /artifacts/{id} | tasks:read | 产物元信息 / ?download=1 下载（防路径穿越） |

关键约定：

- **调度层接入**：所有任务操作都走 app.state.supervisor（由 FastAPI lifespan 创建），
  路由层只做参数/信封转换；调度层异常统一用 exc.to_task_error() + exc.http_status
  转成 ApiError，稳定 err_code 仍是 5.1 节那 14 个，不新增；
- **幂等**：Idempotency-Key + spec_digest，24h 内同 key 同 spec 返回同一 task_id
  （首次 202、重放 200，4.2 节）；同 key 不同 spec 返回 422 invalid_spec。
  映射表 idempotency_keys 由本模块自建（storage.py 不在本任务 inScope，
  schema 版本仍为 1，已在交付说明里登记为后续迁移项）；单 worker 硬约束下
  用进程内 asyncio.Lock 串行化同 key 请求，避免并发重复创建；
- **dry_run**：spec.dry_run=true 按正常任务语义创建（202 + task_id），由子进程执行
  引擎的 dry_run 分支（只生成计划、不启动浏览器），终态 succeeded、结果为空；
  想同步拿计划且不建任务请用 POST /tasks/preview（200、无 task_id）；
- **T13**：修正早期"创建路径 dry_run 短路成 preview"的契约冲突（见修订记录）；
- **T5 占位路由**：已随真实端点实现删除（OpenAPI 不再出现；T14 起运行期兼容层也已移除）。

修订记录：
- T8 起占位路由删除；引用它的既有断言已随实现同步更新（T14 起连兼容重定向一并移除）。
- T13：POST /tasks 的 dry_run 不再短路成 preview，改为创建可轮询任务并交由
  引擎 dry_run 执行（supervisor -> runner_worker -> engine，不启动浏览器）；
  POST /tasks/preview 保持同步规划（200、无 task_id）。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from api_service import artifacts, storage
from api_service.auth import AuthContext, get_request_settings, require_scopes
from api_service.config import API_PREFIX, APISettings
from api_service.errors import ApiError, internal_error
from api_service.events import (
    SSE_CONTENT_TYPE,
    SSE_HEADERS,
    iter_events,
    sse_stream,
)
from api_service.models import (
    Envelope,
    EnvelopeJSONResponse,
    envelope,
    request_id_of,
)
from api_service.supervisor import (
    QueueFullError,
    SupervisorError,
    TaskRecord,
)
from libs.kunkun_engine.errors import ErrCode, FieldError, TaskError
from libs.kunkun_engine.planner import PlanError, build_task_plan
from libs.kunkun_engine.spec import (
    BrowserEngine,
    TaskPhase,
    TaskSpec,
    TaskState,
    VisitStatus,
)

#: 任务路由前缀（5.2 节）
router = APIRouter(prefix=f"{API_PREFIX}/tasks", tags=["tasks"])
#: 产物路由：/api/v1/artifacts/{id}（5.2 节，独立前缀）
artifacts_router = APIRouter(prefix=API_PREFIX, tags=["tasks"])

#: ?wait=N 的同步等待上限（5.1 节：wait=0..30）
MAX_WAIT_SECONDS: Final[int] = 30
#: 列表/结果/事件的默认与上限条数（5.1 节分页：默认 50，<=200）
DEFAULT_PAGE_LIMIT: Final[int] = 50
MAX_PAGE_LIMIT: Final[int] = 200
DEFAULT_EVENTS_LIMIT: Final[int] = 100
MAX_EVENTS_LIMIT: Final[int] = 500
#: 幂等键的请求头、有效期与长度上限（4.2 节：24h）
IDEMPOTENCY_HEADER: Final[str] = "Idempotency-Key"
IDEMPOTENCY_TTL_SECONDS: Final[int] = 24 * 3600
MAX_IDEMPOTENCY_KEY_LENGTH: Final[int] = 128
#: SSE 续传头（与 events.sse_stream 的 since_seq 对齐）
LAST_EVENT_ID_HEADER: Final[str] = "Last-Event-ID"

#: 幂等映射表：storage.py 不在 T8 inScope，这里自建一张附加表（不影响既有表结构）
_IDEMPOTENCY_TABLE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key         TEXT PRIMARY KEY,
    spec_digest TEXT NOT NULL,
    task_id     TEXT NOT NULL,
    created_at  TEXT NOT NULL
)
""".strip()

#: 同 key 并发请求的进程内串行锁（单 worker 是硬约束，见 3.2 节）
_IDEMPOTENCY_LOCKS: dict[str, asyncio.Lock] = {}


# --------------------------------------------------------------------------- #
# 附加 schema 与幂等映射
# --------------------------------------------------------------------------- #


def ensure_aux_schema(db_path: str | Path | None = None) -> None:
    """创建幂等映射表（幂等；由 lifespan 启动时调用，缺表时查询也会兜底）。"""
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute(_IDEMPOTENCY_TABLE_DDL)


def _idempotency_expired(created_at: str) -> bool:
    """判断幂等记录是否已超过 24h（时间解析失败按过期处理，避免永久复用）。"""
    try:
        created = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        return True
    if created.tzinfo is None:
        created = created.astimezone()
    return datetime.now().astimezone() - created > timedelta(seconds=IDEMPOTENCY_TTL_SECONDS)


def _lookup_idempotency(
    key: str, db_path: str | Path | None = None
) -> tuple[str, str] | None:
    """读取幂等映射，返回 (task_id, spec_digest)；不存在或已过期返回 None。"""
    try:
        conn = storage.get_connection(db_path)
        row = conn.execute(
            "SELECT task_id, spec_digest, created_at FROM idempotency_keys WHERE key = ?",
            (key,),
        ).fetchone()
    except sqlite3.OperationalError:
        # 表还没建（例如直接调用端点、跳过 lifespan 的场景）：补建后按未命中处理
        ensure_aux_schema(db_path)
        return None
    if row is None:
        return None
    if _idempotency_expired(str(row["created_at"])):
        _forget_idempotency(key, db_path)
        return None
    return str(row["task_id"]), str(row["spec_digest"])


def _remember_idempotency(
    key: str, spec_digest: str, task_id: str, db_path: str | Path | None = None
) -> None:
    """写入/覆盖幂等映射（同 key 重放时刷新创建时间）。"""
    from api_service.models import now_rfc3339

    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute(
            "INSERT OR REPLACE INTO idempotency_keys(key, spec_digest, task_id, created_at)"
            " VALUES (?, ?, ?, ?)",
            (key, spec_digest, task_id, now_rfc3339()),
        )


def _forget_idempotency(key: str, db_path: str | Path | None = None) -> None:
    """删除幂等映射（任务行丢失或映射过期时使用）。"""
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute("DELETE FROM idempotency_keys WHERE key = ?", (key,))


def parse_idempotency_key(request: Request) -> str | None:
    """解析 Idempotency-Key 头：去空白、限长，非法值抛 422。

    参数：
        request：FastAPI 请求对象。

    返回：
        合法幂等键；未提供返回 None。
    """
    raw = request.headers.get(IDEMPOTENCY_HEADER)
    if raw is None:
        return None
    key = str(raw).strip()
    if not key:
        return None
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "Idempotency-Key 过长",
            hint=f"请使用不超过 {MAX_IDEMPOTENCY_KEY_LENGTH} 个字符的幂等键",
            retriable=False,
            fields=[
                FieldError(
                    field=IDEMPOTENCY_HEADER,
                    message=f"长度 {len(key)} 超过上限 {MAX_IDEMPOTENCY_KEY_LENGTH}",
                    hint="可用 UUID / 随机串，长度 8-128",
                )
            ],
        )
    if any(char.isspace() for char in key):
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "Idempotency-Key 不能包含空白字符",
            hint="请使用 UUID / 随机串作为幂等键",
            retriable=False,
            fields=[FieldError(field=IDEMPOTENCY_HEADER, message="包含空白字符")],
        )
    return key


# --------------------------------------------------------------------------- #
# 响应模型（5.3 节样例 + 4.5 节结果字段）
# --------------------------------------------------------------------------- #


class TaskCreatedData(BaseModel):
    """创建/重放/重试任务的返回数据（5.3 节样例的超集）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID（tsk_ 前缀，永不复用）")
    status: TaskState = Field(description="任务状态")
    phase: TaskPhase | None = Field(default=None, description="当前阶段")
    tag: str | None = Field(default=None, description="任务标签（browser.tag）")
    dry_run: bool = Field(default=False, description="是否为 dry_run 任务")
    created_at: str = Field(description="创建时间（RFC3339 带时区）")
    updated_at: str = Field(description="最近更新时间（RFC3339 带时区）")
    planned_visits: int = Field(description="计划访问轮数")
    poll_url: str = Field(description="详情轮询地址")
    stream_url: str = Field(description="SSE 事件流地址")
    results_url: str = Field(description="结果查询地址")
    cancel_url: str = Field(description="取消地址")
    expires_at: str | None = Field(default=None, description="任务行保留到期时间")
    finished_at: str | None = Field(default=None, description="终态时间")
    error: TaskError | None = Field(default=None, description="终态错误（如果失败）")
    replayed: bool = Field(default=False, description="true 表示命中 Idempotency-Key 重放")
    retried_from: str | None = Field(default=None, description="重试来源的原 task_id")


class TaskListItem(BaseModel):
    """任务列表项。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID")
    status: TaskState = Field(description="任务状态")
    phase: TaskPhase | None = Field(default=None, description="当前阶段")
    tag: str | None = Field(default=None, description="任务标签")
    dry_run: bool = Field(default=False, description="是否为 dry_run 任务")
    created_at: str = Field(description="创建时间")
    updated_at: str = Field(description="最近更新时间")
    started_at: str | None = Field(default=None, description="开始时间")
    finished_at: str | None = Field(default=None, description="终态时间")
    expires_at: str | None = Field(default=None, description="保留到期时间")
    error: TaskError | None = Field(default=None, description="终态错误")


class TaskListData(BaseModel):
    """GET /api/v1/tasks 的 data（keyset 分页）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[TaskListItem] = Field(description="本页任务列表（created_at 倒序）")
    count: int = Field(description="本页条数")
    total: int = Field(description="符合过滤条件的总条数")
    limit: int = Field(description="本页请求的 limit")
    next_cursor: str | None = Field(
        default=None, description="下一页 cursor（task_id）；null 表示没有更多"
    )


class TaskProgressData(BaseModel):
    """任务进度（5.3 节 progress）。"""

    model_config = ConfigDict(extra="forbid")

    planned_visits: int = Field(description="计划访问轮数")
    completed_visits: int = Field(description="已完成访问轮数")
    succeeded: int = Field(description="成功轮数")
    failed: int = Field(description="失败轮数")
    current_visit: int = Field(description="当前/下一轮序号（从 1 开始）")


class TaskDetailData(BaseModel):
    """GET /api/v1/tasks/{id} 的 data（5.3 节样例的超集）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID")
    status: TaskState = Field(description="任务状态")
    phase: TaskPhase | None = Field(default=None, description="当前阶段")
    tag: str | None = Field(default=None, description="任务标签")
    dry_run: bool = Field(default=False, description="是否为 dry_run 任务")
    spec_digest: str = Field(description="spec 的 sha256 摘要（幂等/审计对齐）")
    created_at: str = Field(description="创建时间")
    updated_at: str = Field(description="最近更新时间")
    started_at: str | None = Field(default=None, description="开始时间")
    finished_at: str | None = Field(default=None, description="终态时间")
    expires_at: str | None = Field(default=None, description="保留到期时间")
    progress: TaskProgressData = Field(description="进度")
    summary: dict[str, Any] | None = Field(default=None, description="任务摘要（终态）")
    error: TaskError | None = Field(default=None, description="终态错误")
    poll_url: str = Field(description="详情轮询地址")
    stream_url: str = Field(description="SSE 事件流地址")
    results_url: str = Field(description="结果查询地址")
    cancel_url: str = Field(description="取消地址")


class TaskActionData(BaseModel):
    """cancel 的返回数据（幂等）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID")
    status: TaskState = Field(description="取消后的任务状态")
    phase: TaskPhase | None = Field(default=None, description="当前阶段")
    cancel_requested: bool = Field(default=False, description="是否已登记取消请求")
    updated_at: str = Field(description="最近更新时间")
    finished_at: str | None = Field(default=None, description="终态时间")
    error: TaskError | None = Field(default=None, description="终态错误")
    already_terminal: bool = Field(
        default=False, description="true 表示调用前任务已是终态（幂等返回原状态）"
    )


class TaskEventsData(BaseModel):
    """?format=json 的增量事件拉取结果（4.4 节）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID")
    events: list[dict[str, Any]] = Field(description="事件列表（seq 升序，data 与 SSE 同形）")
    count: int = Field(description="本页事件条数")
    since_seq: int = Field(description="本次请求的起始 seq（不含）")
    next_seq: int = Field(description="下次续传应传的 since_seq")
    terminal: bool = Field(description="任务是否已到终态（true 时不会再有新事件）")


class TaskResultDevice(BaseModel):
    """结果里的设备信息（4.5 节 device）。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(default="", description="平台，例如 Android")
    width: int = Field(default=0, description="视口宽度 CSS 像素")
    height: int = Field(default=0, description="视口高度 CSS 像素")
    pixel_ratio: float = Field(default=1.0, description="设备像素比")
    renderer: str | None = Field(default=None, description="WebGL 渲染器")


class TaskResultProxy(BaseModel):
    """结果里的代理信息（已脱敏，4.5 节 proxy）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="socks5", description="代理协议")
    endpoint: str = Field(default="", description="脱敏后的 ip:port")


class TaskResultItem(BaseModel):
    """单轮结果最小集：字段固定、英文键、单位后缀明确（4.5 节）。"""

    model_config = ConfigDict(extra="forbid")

    visit_index: int = Field(description="轮次序号，从 1 开始")
    status: VisitStatus = Field(description="本轮状态")
    target_url: str = Field(description="码字链接：本轮目标 URL")
    landing_url: str | None = Field(default=None, description="落地页 URL（包装页取最终地址）")
    visited_at: str = Field(description="访问时间（RFC3339 带时区）")
    dwell_seconds: int = Field(default=0, description="停留秒数")
    scan_count: int = Field(default=0, description="扫码次数")
    clicked: bool = Field(default=False, description="是否发生自动点击")
    captcha_solved: bool = Field(default=False, description="是否处理过验证码")
    outbound_ip: str | None = Field(default=None, description="出口 IP")
    user_agent: str | None = Field(default=None, description="完整 UA")
    device: TaskResultDevice | None = Field(default=None, description="设备信息")
    proxy: TaskResultProxy | None = Field(default=None, description="代理信息")
    artifacts: list[str] = Field(default_factory=list, description="本轮产物 artifact_id 列表")


class TaskResultsData(BaseModel):
    """GET /api/v1/tasks/{id}/results 的 data（分页）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(description="任务 ID")
    task_status: TaskState = Field(description="任务当前状态")
    results: list[TaskResultItem] = Field(description="结果列表（visit_index 升序）")
    count: int = Field(description="本页条数")
    total: int = Field(description="该任务结果总条数")
    limit: int = Field(description="本页请求的 limit")
    next_cursor: int | None = Field(
        default=None, description="下一页 cursor（visit_index）；null 表示没有更多"
    )


class TaskPreviewDevice(BaseModel):
    """预览里的设备计划（5.3 节 device_plan[]）。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="设备 ID，例如 wechat-android-014")
    platform: str = Field(default="", description="平台")
    user_agent: str = Field(default="", description="设备完整 UA")
    engine: BrowserEngine = Field(default=BrowserEngine.AUTO, description="实际使用的内核")


class TaskPreviewProxy(BaseModel):
    """预览里的代理计划（5.3 节 proxy_plan[]；预览不做连通性预检）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="socks5", description="代理协议")
    endpoint: str = Field(default="", description="脱敏后的 ip:port")
    reachable: bool | None = Field(default=None, description="连通性预检结果；预览恒为 null")
    outbound_ip: str | None = Field(default=None, description="出口 IP；预览恒为 null")


class TaskPreviewData(BaseModel):
    """POST /api/v1/tasks/preview 的 data（5.3 节预览样例）。"""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool = Field(default=True, description="恒为 true：只生成计划，不启浏览器")
    estimated_duration_seconds: int = Field(description="预计耗时（秒）")
    estimated_visits: int = Field(description="计划访问轮数")
    planned_visits: int = Field(description="计划访问轮数（与 estimated_visits 相同）")
    targets: list[str] = Field(description="本次计划覆盖的目标 URL（去重后）")
    device_plan: list[TaskPreviewDevice] = Field(description="按设备去重的设备计划")
    proxy_plan: list[TaskPreviewProxy] = Field(description="按端点去重的代理计划")
    warnings: list[str] = Field(default_factory=list, description="计划期提示（给 AI 读）")
    spec_digest: str = Field(description="spec 摘要（与正式任务一致时可直接落任务）")
    elapsed_ms: int = Field(description="本次预览耗时（毫秒）")
    note: str | None = Field(default=None, description="补充说明（dry_run / 不启浏览器）")


class ArtifactData(BaseModel):
    """GET /api/v1/artifacts/{id} 的元信息 data。"""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(description="产物 ID（art_ 前缀）")
    task_id: str | None = Field(default=None, description="所属任务 ID")
    kind: str = Field(description="产物类型：screenshot/report/log/file")
    file_name: str = Field(description="文件名（不含目录）")
    sha256: str | None = Field(default=None, description="文件内容的 sha256")
    size_bytes: int | None = Field(default=None, description="文件字节数")
    content_type: str | None = Field(default=None, description="MIME 类型")
    created_at: str = Field(description="登记时间")
    download_url: str = Field(description="下载地址（?download=1）")

# --------------------------------------------------------------------------- #
# 公共工具：调度层访问、错误映射、任务视图
# --------------------------------------------------------------------------- #


def _supervisor_of(request: Request) -> Any:
    """取 lifespan 创建的调度器（任务端点的唯一执行入口）。"""
    supervisor = getattr(request.app.state, "supervisor", None)
    if supervisor is None:
        raise internal_error("任务调度器尚未就绪，请稍后重试")
    return supervisor


def _api_error_from_supervisor(exc: SupervisorError) -> ApiError:
    """调度层异常 → ApiError（沿用 err_code/http_status，不新增错误码）。"""
    task_error = exc.to_task_error()
    data: dict[str, Any] = {}
    if isinstance(exc, QueueFullError):
        data = {"queue_depth": getattr(exc, "depth", None), "queue_size": getattr(exc, "limit", None)}
    return ApiError(
        task_error.code,
        task_error.message,
        hint=task_error.hint,
        retriable=task_error.retriable,
        fields=task_error.fields,
        data=data,
        http_status=exc.http_status,
    )


def _task_links(task_id: str) -> dict[str, str]:
    """返回任务相关的四个对外地址（5.3 节 poll_url/stream_url 等）。"""
    base = f"{API_PREFIX}/tasks/{task_id}"
    return {
        "poll_url": base,
        "stream_url": f"{base}/events",
        "results_url": f"{base}/results",
        "cancel_url": f"{base}/cancel",
    }


def _phase_or_none(raw: Any) -> TaskPhase | None:
    """把库里的 phase 文本解析成枚举；未知值返回 None（不阻断读取）。"""
    if raw is None or not str(raw).strip():
        return None
    try:
        return TaskPhase(str(raw))
    except ValueError:
        logger.warning("忽略未知任务阶段: {}", raw)
        return None


def _error_from_columns(code: Any, message: Any) -> TaskError | None:
    """把 error_code/error_message 两列还原成 TaskError；无错误返回 None。"""
    if not code:
        return None
    try:
        err_code = ErrCode(str(code))
    except ValueError:
        err_code = ErrCode.INTERNAL_ERROR
    return TaskError.from_code(err_code, str(message or err_code.value))


def _planned_visits(record: TaskRecord) -> int:
    """从 spec_json 读计划轮数；spec 损坏时返回 0（详情仍可读）。"""
    try:
        return int(record.spec.visits.task_count)
    except Exception:  # noqa: BLE001 - spec 损坏不应导致详情 500
        logger.warning("任务 spec 解析失败，planned_visits 记为 0: task_id={}", record.task_id)
        return 0


def _task_progress(record: TaskRecord, db_path: str | Path | None) -> TaskProgressData:
    """按 task_results 与任务状态计算进度（5.3 节 progress）。"""
    planned = _planned_visits(record)
    conn = storage.get_connection(db_path)
    row = conn.execute(
        """
        SELECT COUNT(*) AS total,
               COALESCE(SUM(CASE WHEN status = 'succeeded' THEN 1 ELSE 0 END), 0) AS succeeded,
               COALESCE(SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), 0) AS failed
          FROM task_results WHERE task_id = ?
        """,
        (record.task_id,),
    ).fetchone()
    completed = int(row["total"] or 0) if row is not None else 0
    succeeded = int(row["succeeded"] or 0) if row is not None else 0
    failed = int(row["failed"] or 0) if row is not None else 0
    current = completed + 1 if record.status.is_active and planned > 0 else completed
    if planned > 0:
        current = max(0, min(current, planned))
    return TaskProgressData(
        planned_visits=planned,
        completed_visits=completed,
        succeeded=succeeded,
        failed=failed,
        current_visit=current,
    )


def _created_data(record: TaskRecord) -> TaskCreatedData:
    """把任务记录转成创建接口的返回数据。"""
    return TaskCreatedData(
        task_id=record.task_id,
        status=record.status,
        phase=record.phase,
        tag=record.tag,
        dry_run=record.dry_run,
        created_at=record.created_at,
        updated_at=record.updated_at,
        planned_visits=_planned_visits(record),
        expires_at=record.expires_at,
        finished_at=record.finished_at,
        error=record.error,
        **_task_links(record.task_id),
    )


def _detail_data(record: TaskRecord, db_path: str | None) -> TaskDetailData:
    """把任务记录转成详情接口的返回数据。"""
    return TaskDetailData(
        task_id=record.task_id,
        status=record.status,
        phase=record.phase,
        tag=record.tag,
        dry_run=record.dry_run,
        spec_digest=record.spec_digest,
        created_at=record.created_at,
        updated_at=record.updated_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        expires_at=record.expires_at,
        progress=_task_progress(record, db_path),
        summary=record.summary,
        error=record.error,
        **_task_links(record.task_id),
    )


def _json_response(
    data: BaseModel, *, request: Request, message: str = "ok", status_code: int = 200
) -> EnvelopeJSONResponse:
    """把响应模型渲染成统一信封（可指定 HTTP 状态码）。"""
    return EnvelopeJSONResponse(
        status_code=status_code,
        content=envelope(
            data.model_dump(mode="json"), message=message, request_id=request_id_of(request)
        ),
    )


def _created_response(
    record: TaskRecord,
    *,
    request: Request,
    status_code: int,
    message: str,
    replayed: bool = False,
    retried_from: str | None = None,
) -> EnvelopeJSONResponse:
    """渲染创建/重放/重试任务的统一信封（202 或 200）。"""
    data = _created_data(record).model_copy(
        update={"replayed": replayed, "retried_from": retried_from}
    )
    return _json_response(data, request=request, message=message, status_code=status_code)


def _created_message(record: TaskRecord) -> str:
    """按任务状态给出创建响应的 message（queued/finished/状态名）。"""
    if record.is_terminal:
        return "finished"
    return "queued" if record.status is TaskState.QUEUED else record.status.value


def _require_task(supervisor: Any, task_id: str) -> TaskRecord:
    """读取任务；不存在抛 404（保持 err_code=not_found）。"""
    try:
        record = supervisor.get_task(task_id)
    except SupervisorError as exc:  # pragma: no cover - 现有实现不会抛
        raise _api_error_from_supervisor(exc) from exc
    if record is None:
        raise ApiError(
            ErrCode.NOT_FOUND,
            f"任务不存在：{task_id}",
            hint="请确认 task_id 是否正确，或先 GET /api/v1/tasks 列表",
            retriable=False,
        )
    return record


async def _submit_spec(
    supervisor: Any,
    spec: TaskSpec,
    context: AuthContext,
    request: Request,
) -> str:
    """提交任务并返回 task_id；队列满等调度异常统一转 ApiError。"""
    try:
        return await supervisor.submit(
            spec,
            token_id=context.token_id,
            client_ip=context.ip,
            request_id=request_id_of(request),
        )
    except SupervisorError as exc:
        raise _api_error_from_supervisor(exc) from exc


async def _wait_or_current(supervisor: Any, task_id: str, wait: int) -> TaskRecord:
    """同步等待最多 wait 秒；到点未完成时返回当前记录（5.1 节 wait 语义）。"""
    try:
        return await supervisor.wait_for_terminal(task_id, timeout=float(wait))
    except SupervisorError as exc:
        raise _api_error_from_supervisor(exc) from exc


async def _maybe_wait(supervisor: Any, record: TaskRecord, wait: int) -> TaskRecord:
    """已到终态或 wait=0 时不等待，否则按 wait 秒同步等待。"""
    if wait <= 0 or record.is_terminal:
        return record
    return await _wait_or_current(supervisor, record.task_id, wait)


def _normalize_time_filter(field: str, raw: str | None) -> str | None:
    """把 RFC3339 时间过滤参数规范化为与库里一致的可比较文本。"""
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"{field} 不是合法的 RFC3339 时间",
            hint="示例：2026-11-23T13:00:02+08:00",
            retriable=False,
            fields=[FieldError(field=field, message=str(exc), hint="使用 RFC3339 带时区时间")],
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.isoformat(timespec="seconds")


def _query_tasks(
    *,
    db_path: str | Path | None,
    statuses: list[str] | None,
    tag: str | None,
    created_after: str | None,
    created_before: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[sqlite3.Row], int, str | None]:
    """keyset 分页查询任务行，返回 (行, 匹配总数, 下一页 cursor)。

    排序为 created_at DESC + task_id DESC；cursor 传上一页最后一条 task_id，
    条件用 (created_at, task_id) 严格小于，避免 offset 分页在并发插入时漂移。
    """
    conn = storage.get_connection(db_path)
    where: list[str] = []
    params: list[Any] = []
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        where.append(f"status IN ({placeholders})")
        params.extend(statuses)
    if tag:
        where.append("tag = ?")
        params.append(tag)
    if created_after:
        where.append("created_at >= ?")
        params.append(created_after)
    if created_before:
        where.append("created_at <= ?")
        params.append(created_before)

    total_sql = "SELECT COUNT(*) FROM tasks"
    if where:
        total_sql += " WHERE " + " AND ".join(where)
    total_row = conn.execute(total_sql, tuple(params)).fetchone()
    total = int(total_row[0]) if total_row is not None else 0

    page_where = list(where)
    page_params = list(params)
    if cursor:
        cursor_row = conn.execute(
            "SELECT created_at FROM tasks WHERE task_id = ?", (cursor,)
        ).fetchone()
        if cursor_row is None:
            raise ApiError(
                ErrCode.INVALID_SPEC,
                "cursor 无效：找不到对应任务",
                hint="请使用上一页返回的 next_cursor",
                retriable=False,
                fields=[FieldError(field="cursor", message="cursor 指向的任务不存在")],
            )
        cursor_created = str(cursor_row["created_at"])
        page_where.append("(created_at < ? OR (created_at = ? AND task_id < ?))")
        page_params.extend([cursor_created, cursor_created, cursor])

    sql = "SELECT * FROM tasks"
    if page_where:
        sql += " WHERE " + " AND ".join(page_where)
    sql += " ORDER BY created_at DESC, task_id DESC LIMIT ?"
    page_params.append(limit + 1)
    rows = conn.execute(sql, tuple(page_params)).fetchall()
    next_cursor: str | None = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = str(rows[-1]["task_id"])
    return rows, total, next_cursor


def _row_to_list_item(row: sqlite3.Row) -> TaskListItem:
    """sqlite3.Row → 任务列表项。"""
    data = storage.row_to_dict(row) or {}
    return TaskListItem(
        task_id=str(data.get("task_id") or ""),
        status=TaskState(str(data.get("status") or TaskState.QUEUED.value)),
        phase=_phase_or_none(data.get("phase")),
        tag=data.get("tag"),
        dry_run=bool(data.get("dry_run")),
        created_at=str(data.get("created_at") or ""),
        updated_at=str(data.get("updated_at") or ""),
        started_at=data.get("started_at"),
        finished_at=data.get("finished_at"),
        expires_at=data.get("expires_at"),
        error=_error_from_columns(data.get("error_code"), data.get("error_message")),
    )


def _build_preview(spec: TaskSpec, settings: APISettings) -> TaskPreviewData:
    """把 TaskSpec 展开成预览数据（不建任务、不启浏览器、不测代理）。

    复用引擎 planner 的 build_task_plan；设备池空/计划失败分别映射成
    409 device_pool_empty 与规划层错误码。
    """
    started = time.perf_counter()
    preview_spec = spec.model_copy(update={"dry_run": True})
    try:
        plan = build_task_plan(
            preview_spec,
            runtime_dir=settings.runtime_dir,
            resource_dir=settings.resource_dir,
        )
    except PlanError as exc:
        error = exc.error
        raise ApiError(
            error.code,
            error.message,
            hint=error.hint,
            retriable=error.retriable,
            fields=error.fields,
        ) from exc
    except (FileNotFoundError, ValueError) as exc:
        logger.warning("预览生成失败: {}（{}）", type(exc).__name__, exc)
        raise ApiError(
            ErrCode.DEVICE_POOL_EMPTY,
            "设备池不可用，无法生成执行计划",
            hint="请在设备管理工具或 js/DeviceDataDecode.json 补齐该模式设备池",
            retriable=False,
            data={"detail": f"设备库不可用（{type(exc).__name__}）"},
        ) from exc

    devices: dict[str, TaskPreviewDevice] = {}
    proxies: dict[tuple[str, str], TaskPreviewProxy] = {}
    for visit in plan.visits:
        devices.setdefault(
            visit.device.id,
            TaskPreviewDevice(
                id=visit.device.id,
                platform=visit.device.platform,
                user_agent=visit.device.user_agent,
                engine=visit.device.engine,
            ),
        )
        if visit.proxy is not None:
            proxies.setdefault(
                (visit.proxy.kind, visit.proxy.endpoint),
                TaskPreviewProxy(
                    kind=visit.proxy.kind,
                    endpoint=visit.proxy.endpoint,
                    reachable=None,
                    outbound_ip=None,
                ),
            )

    warnings = list(plan.warnings)
    if proxies:
        warnings.append(
            "预览不做代理连通性预检；如需确认出口 IP，请调用 POST /api/v1/proxies/test"
        )
    elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    return TaskPreviewData(
        dry_run=True,
        estimated_duration_seconds=int(plan.estimated_duration_seconds),
        estimated_visits=plan.visit_count,
        planned_visits=plan.visit_count,
        targets=list(plan.targets),
        device_plan=list(devices.values()),
        proxy_plan=list(proxies.values()),
        warnings=warnings,
        spec_digest=plan.spec_digest,
        elapsed_ms=elapsed_ms,
    )


# --------------------------------------------------------------------------- #
# 1. POST /api/v1/tasks —— 创建任务（幂等 / wait / dry_run）
# --------------------------------------------------------------------------- #


@router.post(
    "",
    response_model=Envelope[TaskCreatedData],
    status_code=202,
    summary="创建扫码任务（异步执行，支持幂等键与同步等待）",
    description=(
        "创建一次扫码访问任务：立即返回 task_id 与 poll_url/stream_url，任务在子进程中执行。"
        "幂等：带 Idempotency-Key 且 spec 相同，24h 内重复请求返回同一 task_id（首次 202、重放 200）；"
        "同 key 不同 spec 返回 422 invalid_spec。等待：?wait=N（0-30 秒）到点未完成返回 202 + 当前状态，"
        "完成则返回 200。dry_run=true 仍是正常任务：返回 202 + task_id，子进程只生成执行计划、"
        "不启动浏览器，终态 succeeded 且 results 为空；只想同步拿计划、不建任务请用 POST /tasks/preview。"
        "队列满返回 429 queue_full；spec 非法返回 422 invalid_spec（data.fields[] 指明字段）。"
    ),
    responses={
        200: {"description": "幂等重放 / wait 到期前已完成"},
        202: {"description": "任务已入队（含 dry_run 任务；或 wait 到点仍未完成）"},
        429: {"description": "队列已满（queue_full）"},
    },
)
async def create_task(
    payload: TaskSpec,
    request: Request,
    wait: int = Query(
        default=0,
        ge=0,
        le=MAX_WAIT_SECONDS,
        description=f"同步等待秒数（0-{MAX_WAIT_SECONDS}，0 表示立即返回）",
    ),
    _context: AuthContext = Depends(require_scopes("tasks:write")),
) -> Any:
    """创建任务（幂等；dry_run 作为 spec 字段透传给调度层与引擎）。"""
    settings = get_request_settings(request)
    supervisor = _supervisor_of(request)
    # 幂等键先校验：非法请求头在落任务之前就拒绝，dry_run 任务同样适用
    idempotency_key = parse_idempotency_key(request)

    if idempotency_key is None:
        task_id = await _submit_spec(supervisor, payload, _context, request)
        record = await _maybe_wait(supervisor, _require_task(supervisor, task_id), wait)
        return _created_response(
            record,
            request=request,
            status_code=200 if record.is_terminal else 202,
            message=_created_message(record),
        )

    lock = _IDEMPOTENCY_LOCKS.setdefault(idempotency_key, asyncio.Lock())
    async with lock:
        existing = _lookup_idempotency(idempotency_key, settings.db_path)
        if existing is not None:
            stored_task_id, stored_digest = existing
            if stored_digest != payload.digest():
                raise ApiError(
                    ErrCode.INVALID_SPEC,
                    "同一个 Idempotency-Key 不能用于不同的 spec",
                    hint="重复请求请保持 spec 完全一致；新任务请换一个 Idempotency-Key",
                    retriable=False,
                    fields=[
                        FieldError(
                            field=IDEMPOTENCY_HEADER,
                            message="该 key 已绑定另一份 spec",
                            hint="可用 UUID 生成新的幂等键",
                        )
                    ],
                )
            record = supervisor.get_task(stored_task_id)
            if record is None:
                logger.warning(
                    "幂等映射指向的任务已不存在，重新创建: key={} task_id={}",
                    idempotency_key,
                    stored_task_id,
                )
                _forget_idempotency(idempotency_key, settings.db_path)
            else:
                record = await _maybe_wait(supervisor, record, wait)
                replayed_finished = record.is_terminal or wait == 0
                logger.info(
                    "幂等重放: key={} task_id={} status={}",
                    idempotency_key,
                    record.task_id,
                    record.status.value,
                )
                return _created_response(
                    record,
                    request=request,
                    status_code=200 if replayed_finished else 202,
                    message="replayed" if replayed_finished else record.status.value,
                    replayed=True,
                )

        task_id = await _submit_spec(supervisor, payload, _context, request)
        _remember_idempotency(idempotency_key, payload.digest(), task_id, settings.db_path)
        record = await _maybe_wait(supervisor, _require_task(supervisor, task_id), wait)
        return _created_response(
            record,
            request=request,
            status_code=200 if record.is_terminal else 202,
            message=_created_message(record),
        )


# --------------------------------------------------------------------------- #
# 2. GET /api/v1/tasks —— 列表（status/tag/时间过滤 + cursor 分页）
# --------------------------------------------------------------------------- #


@router.get(
    "",
    response_model=Envelope[TaskListData],
    summary="任务列表（状态/标签/时间过滤 + cursor 分页）",
    description=(
        "按 created_at 倒序返回任务；status 可重复传（如 ?status=queued&status=running），"
        "tag 精确匹配，created_after/created_before 为 RFC3339 时间。分页用 keyset cursor："
        "把响应里的 next_cursor 作为下一次 ?cursor= 传入，null 表示没有更多。只读、幂等。"
    ),
)
async def list_tasks(
    request: Request,
    status: list[TaskState] | None = Query(
        default=None, description="按状态过滤（可重复传多个）"
    ),
    tag: str | None = Query(default=None, max_length=32, description="按标签精确过滤"),
    created_after: str | None = Query(
        default=None, description="创建时间下限（RFC3339，含）"
    ),
    created_before: str | None = Query(
        default=None, description="创建时间上限（RFC3339，含）"
    ),
    limit: int = Query(
        default=DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description=f"每页条数（1-{MAX_PAGE_LIMIT}）",
    ),
    cursor: str | None = Query(
        default=None, max_length=64, description="上一页 next_cursor（task_id）"
    ),
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> dict[str, Any]:
    """返回任务列表（keyset 分页）。

    列表是纯 DB 读（不占用调度器内存队列），因此只依赖 settings.db_path；
    其余任务端点仍统一走 app.state.supervisor。
    """
    settings = get_request_settings(request)
    rows, total, next_cursor = _query_tasks(
        db_path=settings.db_path,
        statuses=[item.value for item in status] if status else None,
        tag=tag,
        created_after=_normalize_time_filter("created_after", created_after),
        created_before=_normalize_time_filter("created_before", created_before),
        limit=limit,
        cursor=cursor,
    )
    items = [_row_to_list_item(row) for row in rows]
    data = TaskListData(
        items=items, count=len(items), total=total, limit=limit, next_cursor=next_cursor
    )
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 3. POST /api/v1/tasks/preview —— 只生成计划（不启浏览器）
# --------------------------------------------------------------------------- #


@router.post(
    "/preview",
    response_model=Envelope[TaskPreviewData],
    summary="预演任务执行计划（同步规划，不创建任务、不启浏览器）",
    description=(
        "把 TaskSpec 展开成执行计划：设备（去重）、代理（去重）、目标 URL、预计耗时与告警。"
        "不创建任务、不启动浏览器、不消耗代理流量，目标 <300ms，适合 AI 先看后跑。"
        "设备池为空返回 409 device_pool_empty；spec 非法返回 422 invalid_spec。"
    ),
    responses={409: {"description": "该模式设备池为空（device_pool_empty）"}},
)
async def preview_task(
    payload: TaskSpec,
    request: Request,
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> dict[str, Any]:
    """返回任务执行计划（同步规划，不创建任务；dry_run 任务请用 POST /tasks）。"""
    settings = get_request_settings(request)
    preview = _build_preview(payload, settings).model_copy(
        update={"note": "预演不创建任务、不启动浏览器、不消耗代理流量"}
    )
    logger.info(
        "任务预览: visits={} elapsed_ms={} spec_digest={}",
        preview.estimated_visits,
        preview.elapsed_ms,
        preview.spec_digest,
    )
    return envelope(
        preview.model_dump(mode="json"), message="preview", request_id=request_id_of(request)
    )


# --------------------------------------------------------------------------- #
# 4. GET /api/v1/tasks/{task_id} —— 详情 + 进度
# --------------------------------------------------------------------------- #


@router.get(
    "/{task_id}",
    response_model=Envelope[TaskDetailData],
    summary="任务详情与进度",
    description=(
        "返回任务状态、阶段、进度（计划/完成/成功/失败/当前轮）、摘要与终态错误。"
        "poll_url 可用于轮询，stream_url 为 SSE 事件流，results_url 为结果查询。"
        "任务不存在返回 404 not_found。只读、幂等。"
    ),
)
async def get_task_detail(
    task_id: str,
    request: Request,
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> dict[str, Any]:
    """返回单个任务的详情与进度。"""
    settings = get_request_settings(request)
    supervisor = _supervisor_of(request)
    record = _require_task(supervisor, task_id)
    data = _detail_data(record, settings.db_path)
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))

# --------------------------------------------------------------------------- #
# 结果序列化（4.5 节字段）
# --------------------------------------------------------------------------- #


def _decode_json_mapping(raw: Any) -> dict[str, Any]:
    """解析 task_results.payload_json；非法/非对象按空 dict 处理。"""
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        logger.warning("任务结果 payload_json 解析失败，改用结构化列兜底")
        return {}
    return value if isinstance(value, dict) else {}


def _as_int(value: Any, default: int = 0) -> int:
    """尽量把任意值转成 int（失败返回 default）。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """尽量把任意值转成 float（失败返回 default）。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _pick(payload: dict[str, Any], key: str, fallback: Any) -> Any:
    """优先取 payload 里的值；None 时回退到结构化列。"""
    value = payload.get(key)
    return fallback if value is None else value


def _serialize_result_row(row: sqlite3.Row) -> TaskResultItem:
    """把 task_results 一行还原成 4.5 节的结果最小集。

    优先用 payload_json（VisitResult 的完整 JSON），缺字段时回退到结构化列，
    保证历史数据与部分写入的行也能读出完整字段集。
    """
    payload = _decode_json_mapping(row["payload_json"])
    raw_status = str(_pick(payload, "status", row["status"]) or VisitStatus.SUCCEEDED.value)
    try:
        status = VisitStatus(raw_status)
    except ValueError:
        logger.warning("忽略未知访问状态，按 failed 处理: {}", raw_status)
        status = VisitStatus.FAILED

    landing = _pick(payload, "landing_url", None)
    landing_url = str(landing) if landing else None
    outbound = _pick(payload, "outbound_ip", row["outbound_ip"])
    user_agent = _pick(payload, "user_agent", row["user_agent"])

    device: TaskResultDevice | None = None
    device_payload = payload.get("device")
    if isinstance(device_payload, dict):
        device = TaskResultDevice(
            platform=str(device_payload.get("platform") or ""),
            width=_as_int(device_payload.get("width"), 0),
            height=_as_int(device_payload.get("height"), 0),
            pixel_ratio=_as_float(device_payload.get("pixel_ratio"), 1.0),
            renderer=(
                str(device_payload["renderer"]) if device_payload.get("renderer") else None
            ),
        )

    proxy: TaskResultProxy | None = None
    proxy_payload = payload.get("proxy")
    if isinstance(proxy_payload, dict):
        proxy = TaskResultProxy(
            kind=str(proxy_payload.get("kind") or "socks5"),
            endpoint=str(proxy_payload.get("endpoint") or ""),
        )

    artifacts_value = payload.get("artifacts") or []
    artifact_ids = (
        [str(item) for item in artifacts_value]
        if isinstance(artifacts_value, (list, tuple))
        else []
    )

    return TaskResultItem(
        visit_index=_as_int(_pick(payload, "visit_index", row["visit_index"]), 0),
        status=status,
        target_url=str(_pick(payload, "target_url", row["url"]) or ""),
        landing_url=landing_url,
        visited_at=str(_pick(payload, "visited_at", row["created_at"]) or row["created_at"]),
        dwell_seconds=_as_int(_pick(payload, "dwell_seconds", row["dwell_seconds"]), 0),
        scan_count=_as_int(_pick(payload, "scan_count", 0), 0),
        clicked=bool(_pick(payload, "clicked", row["clicked"])),
        captcha_solved=bool(_pick(payload, "captcha_solved", row["captcha_solved"])),
        outbound_ip=str(outbound) if outbound else None,
        user_agent=str(user_agent) if user_agent else None,
        device=device,
        proxy=proxy,
        artifacts=artifact_ids,
    )


def _fetch_results(
    task_id: str, *, since_index: int, limit: int, db_path: str | Path | None
) -> tuple[list[TaskResultItem], int, int | None]:
    """分页读取任务结果，返回 (结果, 总数, 下一页 cursor)。"""
    conn = storage.get_connection(db_path)
    total_row = conn.execute(
        "SELECT COUNT(*) FROM task_results WHERE task_id = ?", (task_id,)
    ).fetchone()
    total = int(total_row[0]) if total_row is not None else 0
    rows = conn.execute(
        """
        SELECT * FROM task_results
         WHERE task_id = ? AND visit_index > ?
         ORDER BY visit_index
         LIMIT ?
        """,
        (task_id, max(0, int(since_index)), limit + 1),
    ).fetchall()
    next_cursor: int | None = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = int(rows[-1]["visit_index"]) if rows else None
    return [_serialize_result_row(row) for row in rows], total, next_cursor


# --------------------------------------------------------------------------- #
# 5. GET /api/v1/tasks/{task_id}/events —— SSE / JSON 增量
# --------------------------------------------------------------------------- #


def _effective_since_seq(request: Request, since_seq: int) -> int:
    """合并 ?since_seq= 与 Last-Event-ID 头，取较大者（SSE 断线续传，4.4 节）。"""
    raw = request.headers.get(LAST_EVENT_ID_HEADER)
    if raw is None or not str(raw).strip():
        return max(0, int(since_seq))
    try:
        header_seq = int(str(raw).strip())
    except ValueError as exc:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"{LAST_EVENT_ID_HEADER} 必须是整数事件序号",
            hint="请把收到的最后一个 SSE 帧的 id 原样放进该头",
            retriable=False,
            fields=[
                FieldError(
                    field=LAST_EVENT_ID_HEADER,
                    message=str(exc),
                    hint="例如 Last-Event-ID: 12",
                )
            ],
        ) from exc
    if header_seq < 0:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"{LAST_EVENT_ID_HEADER} 不能为负数",
            retriable=False,
            fields=[FieldError(field=LAST_EVENT_ID_HEADER, message="必须 >= 0")],
        )
    return max(max(0, int(since_seq)), header_seq)


@router.get(
    "/{task_id}/events",
    response_model=None,
    summary="任务事件流（SSE 实时 / ?format=json 增量拉取）",
    description=(
        "默认返回 SSE：event/id/data 三段帧 + 15s 心跳，终态事件后自动结束；"
        "用 Last-Event-ID（或 ?since_seq=）续传，不会丢事件。"
        "?format=json 返回增量事件数组（data 与 SSE 同形），配合 next_seq 轮询。"
        "任务不存在返回 404 not_found。"
    ),
    responses={
        200: {
            "description": "SSE 事件流或 JSON 增量；text/event-stream 与 application/json 二选一",
            "content": {
                "text/event-stream": {},
                "application/json": {},
            },
        }
    },
)
async def task_events(
    task_id: str,
    request: Request,
    format: Literal["sse", "json"] = Query(
        default="sse", description="sse=实时事件流；json=增量拉取"
    ),
    since_seq: int = Query(default=0, ge=0, description="从该 seq 之后开始（不含）"),
    limit: int = Query(
        default=DEFAULT_EVENTS_LIMIT,
        ge=1,
        le=MAX_EVENTS_LIMIT,
        description=f"json 增量单次最多返回条数（1-{MAX_EVENTS_LIMIT}）",
    ),
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> Any:
    """返回 SSE 事件流或 JSON 增量事件。"""
    settings = get_request_settings(request)
    supervisor = _supervisor_of(request)
    record = _require_task(supervisor, task_id)
    effective_since = _effective_since_seq(request, since_seq)

    if format == "json":
        events = list(
            iter_events(
                task_id, effective_since, limit=limit, db_path=settings.db_path
            )
        )
        data = TaskEventsData(
            task_id=task_id,
            events=[event.payload() for event in events],
            count=len(events),
            since_seq=effective_since,
            next_seq=events[-1].seq if events else effective_since,
            terminal=record.is_terminal,
        )
        return envelope(
            data.model_dump(mode="json"), request_id=request_id_of(request)
        )

    stream = sse_stream(
        task_id, effective_since, db_path=settings.db_path
    )
    return StreamingResponse(
        stream, media_type=SSE_CONTENT_TYPE, headers=dict(SSE_HEADERS)
    )


# --------------------------------------------------------------------------- #
# 6. GET /api/v1/tasks/{task_id}/results —— 结果最小集（分页）
# --------------------------------------------------------------------------- #


@router.get(
    "/{task_id}/results",
    response_model=Envelope[TaskResultsData],
    summary="任务结果列表（4.5 节最小集，分页）",
    description=(
        "返回每轮访问的结果最小集：target_url/landing_url、outbound_ip、visited_at + dwell_seconds、"
        "device + user_agent，以及 scan_count/clicked/captcha_solved/status/artifacts。"
        "按 visit_index 升序分页：下一次传 ?cursor=上一页的 next_cursor。任务不存在返回 404。"
    ),
)
async def task_results(
    task_id: str,
    request: Request,
    limit: int = Query(
        default=DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description=f"每页条数（1-{MAX_PAGE_LIMIT}）",
    ),
    cursor: int = Query(
        default=0, ge=0, description="上一页 next_cursor（visit_index），0 表示第一页"
    ),
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> dict[str, Any]:
    """返回任务结果最小集（分页）。"""
    settings = get_request_settings(request)
    supervisor = _supervisor_of(request)
    record = _require_task(supervisor, task_id)
    results, total, next_cursor = _fetch_results(
        task_id, since_index=cursor, limit=limit, db_path=settings.db_path
    )
    data = TaskResultsData(
        task_id=task_id,
        task_status=record.status,
        results=results,
        count=len(results),
        total=total,
        limit=limit,
        next_cursor=next_cursor,
    )
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 7. POST /api/v1/tasks/{task_id}/cancel —— 取消（幂等）
# --------------------------------------------------------------------------- #


@router.post(
    "/{task_id}/cancel",
    response_model=Envelope[TaskActionData],
    summary="取消任务（幂等；排队中立即取消，运行中走三级取消）",
    description=(
        "取消任务：排队中的任务立即落 cancelled；运行中的任务先登记取消位再发 SIGTERM，"
        "宽限期后强制回收。终态任务重复调用返回原状态（already_terminal=true），不会报错。"
        "?wait=true 时最多等待宽限期 + 2 秒。任务不存在返回 404 not_found。"
    ),
)
async def cancel_task(
    task_id: str,
    request: Request,
    wait: bool = Query(default=False, description="是否等待取消落地（宽限期 + 2s）"),
    _context: AuthContext = Depends(require_scopes("tasks:write")),
) -> dict[str, Any]:
    """取消任务（幂等）。"""
    supervisor = _supervisor_of(request)
    before = _require_task(supervisor, task_id)
    already_terminal = before.is_terminal
    try:
        record = await supervisor.cancel(task_id, wait=bool(wait))
    except SupervisorError as exc:
        raise _api_error_from_supervisor(exc) from exc
    data = TaskActionData(
        task_id=record.task_id,
        status=record.status,
        phase=record.phase,
        cancel_requested=record.cancel_requested,
        updated_at=record.updated_at,
        finished_at=record.finished_at,
        error=record.error,
        already_terminal=already_terminal,
    )
    logger.info(
        "取消任务: task_id={} before={} after={} already_terminal={}",
        task_id,
        before.status.value,
        record.status.value,
        already_terminal,
    )
    return envelope(
        data.model_dump(mode="json"),
        message="cancelled" if record.status is TaskState.CANCELLED else record.status.value,
        request_id=request_id_of(request),
    )


# --------------------------------------------------------------------------- #
# 8. POST /api/v1/tasks/{task_id}/retry —— 复制 spec 重跑
# --------------------------------------------------------------------------- #


@router.post(
    "/{task_id}/retry",
    response_model=Envelope[TaskCreatedData],
    status_code=202,
    summary="重试任务（复制原 spec，生成新 task_id）",
    description=(
        "基于终态任务的原 spec 创建新任务并返回新 task_id（retried_from 指向原任务）。"
        "任务未到终态返回 422 invalid_spec（先 cancel 或等待结束）；任务不存在返回 404；"
        "队列满返回 429 queue_full。retry 本身不幂等：每次调用都会生成新 task_id。"
    ),
    responses={
        202: {"description": "新任务已入队"},
        422: {"description": "任务未到终态（invalid_spec）"},
    },
)
async def retry_task(
    task_id: str,
    request: Request,
    wait: int = Query(
        default=0,
        ge=0,
        le=MAX_WAIT_SECONDS,
        description=f"同步等待秒数（0-{MAX_WAIT_SECONDS}，0 表示立即返回）",
    ),
    _context: AuthContext = Depends(require_scopes("tasks:write")),
) -> Any:
    """重试任务：复制 spec 生成新任务。"""
    supervisor = _supervisor_of(request)
    _require_task(supervisor, task_id)
    try:
        new_task_id = await supervisor.retry(
            task_id,
            token_id=_context.token_id,
            client_ip=_context.ip,
            request_id=request_id_of(request),
        )
    except SupervisorError as exc:
        raise _api_error_from_supervisor(exc) from exc
    record = await _maybe_wait(supervisor, _require_task(supervisor, new_task_id), wait)
    logger.info("任务重试: 原 task_id={} 新 task_id={}", task_id, new_task_id)
    return _created_response(
        record,
        request=request,
        status_code=200 if record.is_terminal else 202,
        message=_created_message(record),
        retried_from=task_id,
    )


# --------------------------------------------------------------------------- #
# 9. GET /api/v1/artifacts/{artifact_id} —— 产物元信息 / 下载
# --------------------------------------------------------------------------- #


def _artifact_download_url(artifact_id: str) -> str:
    """产物下载地址（5.2 节 /artifacts/{id}）。"""
    return f"{API_PREFIX}/artifacts/{artifact_id}?download=1"


@artifacts_router.get(
    "/artifacts/{artifact_id}",
    response_model=Envelope[ArtifactData],
    summary="产物元信息与下载（防路径穿越）",
    description=(
        "默认返回产物元信息（sha256/尺寸/类型/文件名，只读库、不依赖文件存在）；"
        "?download=1 直接返回文件二进制，下载前把路径解析到 <data_dir>/runs/ 之下："
        "../ 穿越、符号链接逃逸与越界路径一律 400 invalid_spec，记录或文件不存在返回 404 not_found。"
    ),
    responses={
        200: {
            "description": "download=1 时返回文件二进制，否则返回元信息信封",
            "content": {
                "application/json": {},
                "application/octet-stream": {},
            },
        },
        400: {"description": "产物路径非法（路径穿越/符号链接逃逸）"},
        404: {"description": "产物记录或文件不存在（not_found）"},
    },
)
async def artifact_detail(
    artifact_id: str,
    request: Request,
    download: bool = Query(default=False, description="true 时返回文件二进制"),
    _context: AuthContext = Depends(require_scopes("tasks:read")),
) -> Any:
    """返回产物元信息或文件下载。"""
    settings = get_request_settings(request)
    record = artifacts.get_artifact(artifact_id, settings.db_path)
    if record is None:
        raise ApiError(
            ErrCode.NOT_FOUND,
            f"产物不存在：{artifact_id}",
            hint="请确认 artifact_id 是否正确，或先 GET /api/v1/tasks/{task_id}/results",
            retriable=False,
        )
    if not download:
        # 元信息只依赖数据库行：文件被 TTL 清理后仍可查（便于诊断）
        data = ArtifactData(
            **record.to_dict(),
            download_url=_artifact_download_url(record.artifact_id),
        )
        return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))

    try:
        file_path = artifacts.resolve_artifact_file(record, settings.db_path)
    except artifacts.ArtifactPathError as exc:
        logger.warning(
            "拒绝下载越界产物: artifact_id={} error={}", artifact_id, exc
        )
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "产物路径非法，已拒绝下载",
            hint="产物必须位于 <data_dir>/runs/ 之下，且不能是符号链接逃逸",
            retriable=False,
            http_status=400,
        ) from exc
    except artifacts.ArtifactNotFoundError as exc:
        raise ApiError(
            ErrCode.NOT_FOUND,
            "产物文件不存在或已过期",
            hint="请重新运行任务生成产物，或确认 TTL 清理策略",
            retriable=False,
        ) from exc

    return FileResponse(
        path=file_path,
        media_type=record.content_type or artifacts.DEFAULT_CONTENT_TYPE,
        filename=record.file_name,
    )
