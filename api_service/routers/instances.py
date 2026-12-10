"""实例路由：REST + SSE + CDP 发现 + WS 中转（需求文档 2026-11-26 §5.1）。

端点（全部挂在 /api/v1/instances 下）：

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| POST | /instances | instances:write | 创建实例；`?wait=0-30`、Idempotency-Key、dry_run |
| GET | /instances | instances:read | 列表：status/mode/device_id/tag + 游标分页 |
| GET | /instances/{id} | instances:read | 详情（票据默认脱敏） |
| DELETE | /instances/{id} | instances:write | 优雅释放；`?force=true` 强杀 |
| POST | /instances/{id}/keepalive | instances:write | 重置空闲计时（不延长 TTL 硬上限） |
| POST/DELETE | /instances/{id}/lease | instances:cdp | controller 租约申请/释放 |
| GET | /instances/{id}/cdp | instances:cdp | CDP 元数据（`?rotate=true` 轮换票据） |
| GET | /instances/{id}/cdp/json/version | instances:cdp | Chrome 形状发现端点（Bearer） |
| GET | /instances/{id}/cdp/json/list | instances:cdp | 目标列表（Bearer） |
| GET | /instances/{id}/cdp/t/{ticket}/json/version | 票据 | 路径票据形式的发现端点 |
| GET | /instances/{id}/cdp/t/{ticket}/json/list | 票据 | 同上 |
| WS | /instances/{id}/cdp/ws | instances:cdp / 票据 | CDP 主通道（委托 manager.proxy_cdp） |
| POST | /instances/{id}/screenshot | instances:read | 截图（base64 + 尺寸） |
| POST | /instances/{id}/actions | instances:write | 语义动作（不接 CDP 的客户端用） |
| GET | /instances/{id}/actions | instances:read | 动作历史（最近 200 条） |
| GET | /instances/{id}/events | instances:read | SSE：status/frame/action/closed |

约定：

- 路由层只做参数校验与信封转换，状态机/配额/票据/租约全部在
  `api_service.instances.manager.InstanceManager`；
- **WS 的鉴权不放在依赖里**：WebSocket 需要在握手阶段回 401/409/503 的统一信封，
  所以 `require_instance_cdp()` 对 WS 直接放行，真正的票据/角色校验在
  `manager.proxy_cdp` 内完成（它会用 `send_denial_response` 回 HTTP 状态）；
- 票据只出现在创建响应与 GET /cdp 的响应里，列表/详情不回显（§4.1 FR-1.4）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Final, Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Query, Request, WebSocket
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from api_service.auth import (
    INSTANCE_CDP_SCOPE,
    INSTANCE_READ_SCOPE,
    INSTANCE_WRITE_SCOPE,
    AuthContext,
    get_request_settings,
    require_instance_cdp,
    require_scopes,
)
from api_service.config import API_PREFIX
from api_service.errors import ApiError, internal_error, not_found
from api_service.events import SSE_CONTENT_TYPE
from api_service.instances.manager import (
    EVENT_CLOSED,
    InstanceCreateRequest,
    InstanceEvent,
    InstanceManager,
    InstanceOwner,
    InstanceState,
    iterate_events,
)
from api_service.models import (
    Envelope,
    EnvelopeJSONResponse,
    envelope,
    now_rfc3339,
    request_id_of,
)
from libs.kunkun_engine.errors import ErrCode, FieldError

#: 实例路由前缀（§5.1）
router = APIRouter(prefix=f"{API_PREFIX}/instances", tags=["instances"])

#: 创建接口的同步等待上限（秒）：与 §4.1 FR-1.1 的 `?wait=0-30` 一致
MAX_WAIT_SECONDS: Final[float] = 30.0
#: 列表 / 动作历史的默认与上限条数
DEFAULT_PAGE_LIMIT: Final[int] = 50
MAX_PAGE_LIMIT: Final[int] = 200
DEFAULT_ACTION_LIMIT: Final[int] = 200
#: SSE 心跳（秒）
SSE_HEARTBEAT_SECONDS: Final[float] = 15.0
#: SSE 响应头：禁用代理缓冲 + 关闭压缩，保证帧即时到达
SSE_HEADERS: Final[dict[str, str]] = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
#: 幂等键请求头（§4.3 FR-3.7）
IDEMPOTENCY_HEADER: Final[str] = "Idempotency-Key"
#: 续传头（§5.6：除 frame 外的事件都带 id）
LAST_EVENT_ID_HEADER: Final[str] = "Last-Event-ID"
#: 发现端点的 Chrome 版本兜底（relay 起来后可用 manager.set_browser_version 覆盖）
CHROME_VERSION_FALLBACK: Final[str] = "Chrome/131.0.0.0"
#: direct 模式透传 Chrome /json/list 的超时（loopback，2s 足够；超时回退浏览器级 ws）
DIRECT_TARGETS_TIMEOUT_SECONDS: Final[float] = 2.0
#: CDP 协议版本（§4.2 FR-2.9）
CDP_PROTOCOL_VERSION: Final[str] = "1.3"


# --------------------------------------------------------------------------- #
# 响应模型（§5.3 实例对象字段；对未知字段宽松，便于 relay 追加观测字段）
# --------------------------------------------------------------------------- #


class InstanceDeviceView(BaseModel):
    """设备摘要（§5.3 device：机型/系统/UA/视口/DPR）。"""

    model_config = ConfigDict(extra="allow")

    device_id: str | None = Field(default=None, description="设备 id（dev_<模式>_<分组>_<序号>）")
    mode: str | None = Field(default=None, description="扫码模式")
    group: str | None = Field(default=None, description="android / iphone")
    model: str = Field(default="", description="机型")
    platform: str = Field(default="", description="平台")
    os_version: str = Field(default="", description="系统版本")
    user_agent: str = Field(default="", description="设备 UA")
    viewport: dict[str, Any] = Field(default_factory=dict, description="视口 width/height/dpr")
    renderer: str = Field(default="", description="GPU 渲染器（WebGL）")


class InstanceProfileView(BaseModel):
    """资料目录（ephemeral / persist）。"""

    model_config = ConfigDict(extra="allow")

    mode: str | None = Field(default=None, description="ephemeral / persist")
    key: str | None = Field(default=None, description="persist 时的设备键")


class InstanceProxyView(BaseModel):
    """代理（脱敏：只回是否配置 + 摘要，不回显口令）。"""

    model_config = ConfigDict(extra="allow")

    configured: bool = Field(default=False, description="是否配置了实例级代理")
    digest: str | None = Field(default=None, description="代理端点摘要（不可逆）")


class InstanceCdpView(BaseModel):
    """CDP 元数据（详情默认不含票据明文）。"""

    model_config = ConfigDict(extra="allow")

    mode: str | None = Field(default=None, description="relay / direct")
    role: str | None = Field(default=None, description="controller / observer")
    protocol: str = Field(default=CDP_PROTOCOL_VERSION, description="CDP 协议版本")
    http_url: str | None = Field(default=None, description="HTTP 发现基址")
    discovery_url: str | None = Field(default=None, description="票据基址（仅 GET /cdp 返回）")
    ws_url: str | None = Field(default=None, description="CDP ws 地址（仅 GET /cdp 带票据）")
    ticket: str | None = Field(default=None, description="实例票据（只在此处出现一次）")
    ticket_expires_at: str | None = Field(default=None, description="票据过期时间（RFC3339）")
    ticket_available: bool | None = Field(default=None, description="详情里是否还有效")


class InstanceStatsView(BaseModel):
    """实例统计（帧/动作/消息计数）。"""

    model_config = ConfigDict(extra="allow")

    frames: int = Field(default=0, description="累计帧数")
    actions: int = Field(default=0, description="累计动作数")
    messages_in: int = Field(default=0, description="CDP 入站消息数")
    messages_out: int = Field(default=0, description="CDP 出站消息数")


class InstanceLinkView(BaseModel):
    """实例相关地址（§5.2 links）。"""

    model_config = ConfigDict(extra="allow")

    self: str = Field(description="详情地址")
    events: str = Field(description="SSE 事件地址")
    screenshot: str = Field(description="截图地址")
    actions: str = Field(description="动作地址")
    cdp: str = Field(description="CDP 元数据地址")


class InstanceFailureView(BaseModel):
    """失败原因（仅 failed / expired 有值）。"""

    model_config = ConfigDict(extra="allow")

    err_code: str | None = Field(default=None, description="稳定错误码")
    message: str | None = Field(default=None, description="人类可读原因")
    hint: str | None = Field(default=None, description="建议的下一步动作")


class InstanceViewData(BaseModel):
    """实例对象（§5.3）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str | None = Field(default=None, description="实例 id（ins_ 前缀）")
    status: str = Field(description="preparing/ready/closing/closed/failed/expired")
    engine: str = Field(default="chromium", description="固定 chromium")
    driver: str = Field(default="nodriver", description="固定 nodriver")
    headless: bool = Field(default=True, description="有头/无头")
    mode: str | None = Field(default=None, description="扫码模式")
    device: InstanceDeviceView = Field(
        default_factory=InstanceDeviceView, description="设备摘要"
    )
    profile: InstanceProfileView = Field(
        default_factory=InstanceProfileView, description="资料目录"
    )
    proxy: InstanceProxyView = Field(
        default_factory=InstanceProxyView, description="代理（脱敏）"
    )
    cdp: InstanceCdpView = Field(
        default_factory=InstanceCdpView, description="CDP 元数据"
    )
    overlay: dict[str, Any] = Field(default_factory=dict, description="光标呈现配置")
    clients: list[dict[str, Any]] = Field(default_factory=list, description="在线 CDP 客户端")
    stats: InstanceStatsView = Field(
        default_factory=InstanceStatsView, description="统计"
    )
    created_at: str | None = Field(default=None, description="创建时间")
    ready_at: str | None = Field(default=None, description="就绪时间")
    last_active_at: str | None = Field(default=None, description="最近活跃时间")
    expires_at: str | None = Field(default=None, description="TTL 到期时间")
    closed_at: str | None = Field(default=None, description="关闭时间")
    close_reason: str | None = Field(default=None, description="关闭原因（ttl_expired/idle_timeout/...）")
    failure: InstanceFailureView | None = Field(default=None, description="失败原因")
    tags: dict[str, str] = Field(default_factory=dict, description="调用方标签")
    links: dict[str, str] = Field(default_factory=dict, description="相关地址")


class InstanceCreateData(InstanceViewData):
    """创建响应（在实例对象上追加 replayed / dry_run / plan 字段）。"""

    replayed: bool = Field(default=False, description="是否命中 Idempotency-Key 重放")
    dry_run: bool = Field(default=False, description="dry_run 只返回设备与启动计划")
    plan: dict[str, Any] | None = Field(default=None, description="dry_run 的启动计划")


class InstanceListData(BaseModel):
    """列表响应。"""

    model_config = ConfigDict(extra="allow")

    items: list[InstanceViewData] = Field(description="实例列表（created_at 倒序）")
    count: int = Field(description="本次返回条数")
    next_cursor: str | None = Field(default=None, description="下一页游标（null 表示到底）")
    filters: dict[str, Any] = Field(default_factory=dict, description="生效的过滤条件")


class InstanceCdpData(BaseModel):
    """CDP 元数据响应（含票据明文，只在这里返回）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    status: str = Field(description="实例状态")
    cdp: InstanceCdpView = Field(description="CDP 地址与票据")


class InstanceScreenshotData(BaseModel):
    """截图响应（base64 + 尺寸）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    format: str = Field(description="png / jpeg")
    image_base64: str = Field(description="图片 base64（不含 data: 前缀）")
    width: int = Field(description="图像宽度（像素）")
    height: int = Field(description="图像高度（像素）")
    bytes: int = Field(description="图像字节数")
    full_page: bool = Field(default=False, description="是否整页截图")
    device: dict[str, Any] = Field(default_factory=dict, description="设备视口 width/height/dpr")


class InstanceScreenshotRequest(BaseModel):
    """截图请求体。"""

    model_config = ConfigDict(extra="forbid")

    format: Literal["png", "jpeg"] = Field(default="png", description="图片格式")
    quality: int | None = Field(default=None, ge=1, le=100, description="JPEG 质量（1-100）")
    full_page: bool = Field(default=False, description="是否整页截图")


class InstanceActionRequest(BaseModel):
    """语义动作请求体（§5.5）。"""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        description="navigate / click / hover / type / press / scroll / wait_for / evaluate / screenshot"
    )
    url: str | None = Field(default=None, description="navigate 的目标 URL")
    selector: str | None = Field(default=None, description="click/hover/type/scroll/wait_for 的选择器")
    x: float | None = Field(default=None, description="click/hover 的视口 X（CSS 像素）")
    y: float | None = Field(default=None, description="click/hover 的视口 Y（CSS 像素）")
    text: str | None = Field(default=None, description="type 的文本（不回显）")
    clear: bool | None = Field(default=None, description="type 前是否清空输入框（默认 true）")
    key: str | None = Field(default=None, description="press 的按键名")
    delta_x: float | None = Field(default=None, description="scroll 的水平位移")
    delta_y: float | None = Field(default=None, description="scroll 的垂直位移")
    expression: str | None = Field(default=None, description="evaluate 的表达式")
    await_promise: bool | None = Field(default=None, description="evaluate 是否等待 Promise")
    wait_until: str | None = Field(default=None, description="navigate 的等待条件")
    state: str | None = Field(default=None, description="wait_for 的等待状态")
    timeout_ms: int | None = Field(default=None, ge=1, description="动作超时（毫秒）")
    format: Literal["png", "jpeg"] | None = Field(default=None, description="screenshot 的格式")
    quality: int | None = Field(default=None, ge=1, le=100, description="screenshot 的 JPEG 质量")
    full_page: bool | None = Field(default=None, description="screenshot 是否整页")
    label: str | None = Field(default=None, description="动作标签（观察台时间线展示）")


class InstanceActionResultData(BaseModel):
    """语义动作结果（扁平；不同动作返回不同字段）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    action: str = Field(description="动作名")
    seq: int | None = Field(default=None, description="动作事件序号（观察台对齐用）")


class InstanceActionItem(BaseModel):
    """动作历史条目。"""

    model_config = ConfigDict(extra="allow")

    seq: int = Field(description="事件序号")
    at: str = Field(description="动作时间（RFC3339）")
    source: str = Field(description="来源：ai / manual / script")
    kind: str = Field(description="动作类型")
    x: float | None = Field(default=None, description="视口 X")
    y: float | None = Field(default=None, description="视口 Y")
    label: str | None = Field(default=None, description="动作标签")
    target_id: str | None = Field(default=None, description="目标 id")
    method: str | None = Field(default=None, description="对应 CDP 方法")


class InstanceActionsData(BaseModel):
    """动作历史响应。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    items: list[InstanceActionItem] = Field(description="动作（seq 升序）")
    count: int = Field(description="本次返回条数")


class InstanceEventsData(BaseModel):
    """事件增量响应（?format=json 轮询兜底）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    events: list[dict[str, Any]] = Field(description="事件数组（data 形状与 SSE 一致）")
    count: int = Field(description="本次返回条数")
    since_seq: int = Field(description="本次起点（不含）")
    next_seq: int = Field(description="下次轮询起点")
    terminal: bool = Field(description="实例是否已终态（终态后无需再轮询）")


class InstanceLeaseData(BaseModel):
    """租约响应（§4.2 FR-2.6）。"""

    model_config = ConfigDict(extra="allow")

    instance_id: str = Field(description="实例 id")
    role: str = Field(description="租约角色（controller）")
    client_id: str = Field(description="持租约的客户端 id")
    lease_expires_at: str = Field(description="租约到期时间（RFC3339）")
    released: bool = Field(default=False, description="本次是否执行了释放")


# --------------------------------------------------------------------------- #
# 公共工具
# --------------------------------------------------------------------------- #


def _manager_of(request: Any) -> InstanceManager:
    """取 lifespan 创建的实例管理器（唯一执行入口）。"""
    manager = getattr(getattr(request, "app", None), "state", None)
    resolved = getattr(manager, "instance_manager", None) if manager is not None else None
    if resolved is None:
        raise internal_error("实例管理器尚未就绪，请稍后重试")
    return resolved


def _json_response(
    data: BaseModel | dict[str, Any],
    *,
    request: Request,
    status_code: int = 200,
    message: str = "ok",
) -> EnvelopeJSONResponse:
    """把响应模型渲染成统一信封（可指定 HTTP 状态码）。"""
    payload = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    return EnvelopeJSONResponse(
        status_code=status_code,
        content=envelope(payload, message=message, request_id=request_id_of(request)),
    )


def _owner_of(context: AuthContext | None) -> InstanceOwner:
    """把鉴权上下文转成创建者身份（token 维度配额与审计）。"""
    if context is None:  # pragma: no cover - 依赖保证非空
        return InstanceOwner()
    return InstanceOwner(
        token_id=context.token_id,
        name=context.name,
        token_prefix=context.token_prefix,
        ip=context.ip,
    )


def _base_url(request: Any) -> str:
    """当前服务的对外基址（用于拼 ws/http 地址，兼容反向代理的 Host 头）。"""
    try:
        return str(request.base_url).rstrip("/")
    except Exception:  # noqa: BLE001
        settings = get_request_settings(request)
        return f"http://{settings.host}:{settings.port}"


def _parse_status_filter(status: str | None) -> list[str] | None:
    """解析 `?status=ready,failed`：多值逗号分隔，未知状态抛 422。"""
    if status is None or not str(status).strip():
        return None
    values = [item.strip().lower() for item in str(status).split(",") if item.strip()]
    known = {state.value for state in InstanceState}
    unknown = [item for item in values if item not in known]
    if unknown:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "status 过滤值不合法",
            hint="可选：" + ", ".join(sorted(known)),
            retriable=False,
            fields=[FieldError(field="status", message="未知状态: " + ", ".join(unknown))],
        )
    return values


# --------------------------------------------------------------------------- #
# 1. POST /api/v1/instances —— 创建
# --------------------------------------------------------------------------- #


@router.post(
    "",
    response_model=Envelope[InstanceCreateData],
    status_code=202,
    summary="创建设备实例（异步启动；支持 wait / dry_run / Idempotency-Key）",
    description=(
        "为一个设备起一台独立 Chromium 实例并签发实例级 CDP 地址。默认 202 立即返回 "
        "status=preparing，随后用 GET /api/v1/instances/{id} 轮询到 ready（p50 ≤ 8s）；"
        "?wait=5（0-30）会同步等到 ready/failed 再返回。dry_run=true 只返回设备与启动计划，"
        "不启动 Chrome、不占配额。幂等：同 Idempotency-Key + 同请求体重放返回同一实例（replayed=true）。"
        "配额：全局 KUNKUN_API_MAX_INSTANCES（默认 2）、单 token 默认 1、同设备并发 1；"
        "超限 429 instance_limit_reached、设备被占 409 instance_conflict。"
    ),
    responses={
        202: {"description": "已受理（status=preparing）"},
        200: {"description": "wait>0 已就绪 / dry_run 计划"},
        409: {"description": "设备被占用（instance_conflict）"},
        429: {"description": "配额已满（instance_limit_reached）"},
    },
)
async def create_instance(
    payload: InstanceCreateRequest,
    request: Request,
    wait: float = Query(
        default=0.0,
        ge=0.0,
        le=MAX_WAIT_SECONDS,
        description=f"同步等待就绪的秒数（0-{int(MAX_WAIT_SECONDS)}，默认 0 立即返回）",
    ),
    context: AuthContext = Depends(require_scopes(INSTANCE_WRITE_SCOPE)),
) -> EnvelopeJSONResponse:
    """创建实例：登记 + 后台启动（wait>0 时同步等就绪）。"""
    manager = _manager_of(request)
    idempotency_key = request.headers.get(IDEMPOTENCY_HEADER)
    view, replayed = await manager.create(
        payload,
        owner=_owner_of(context),
        request_id=request_id_of(request),
        client_ip=getattr(getattr(request, "client", None), "host", None),
        idempotency_key=None if not idempotency_key else str(idempotency_key)[:128],
        wait=wait,
        base_url=_base_url(request),
    )
    data = InstanceCreateData(**view)
    data.replayed = replayed
    if payload.dry_run:
        return _json_response(data, request=request, message="dry_run")
    if wait > 0:
        return _json_response(
            data, request=request, status_code=200, message=str(data.status)
        )
    return _json_response(data, request=request, status_code=202, message="accepted")


# --------------------------------------------------------------------------- #
# 2. GET /api/v1/instances —— 列表
# --------------------------------------------------------------------------- #


@router.get(
    "",
    response_model=Envelope[InstanceListData],
    summary="实例列表（status/mode/device_id/tag 过滤 + 游标分页）",
    description=(
        "按 created_at 倒序返回实例，含已关闭的历史实例（进程重启后旧 id 仍可查，status=closed）。"
        "票据不出现在列表里（只有 cdp.ticket_available）。分页用 ?cursor=上一页的 next_cursor。"
    ),
)
async def list_instances(
    request: Request,
    status: str | None = Query(default=None, description="状态过滤（逗号分隔，例如 ready,failed）"),
    mode: str | None = Query(default=None, description="模式过滤：wechat/browser/qq/soul"),
    device_id: str | None = Query(default=None, description="设备 id 过滤"),
    tag: str | None = Query(default=None, description="标签过滤（tags 里的任意值）"),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT, description="每页条数"),
    cursor: str | None = Query(default=None, description="上一页返回的 next_cursor"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_READ_SCOPE)),
) -> EnvelopeJSONResponse:
    """列出实例（DB 为准，进程内记录补充统计与客户端）。"""
    manager = _manager_of(request)
    statuses = _parse_status_filter(status)
    items, next_cursor = manager.list(
        statuses=statuses,
        mode=mode,
        device_id=device_id,
        tag=tag,
        limit=limit,
        cursor=cursor,
    )
    data = InstanceListData(
        items=[InstanceViewData(**item) for item in items],
        count=len(items),
        next_cursor=next_cursor,
        filters={
            "status": statuses,
            "mode": mode,
            "device_id": device_id,
            "tag": tag,
            "limit": limit,
        },
    )
    return _json_response(data, request=request)


# --------------------------------------------------------------------------- #
# 3. GET /api/v1/instances/{id} —— 详情
# --------------------------------------------------------------------------- #


@router.get(
    "/{instance_id}",
    response_model=Envelope[InstanceViewData],
    summary="实例详情（状态 + 设备摘要 + CDP 元数据 + 客户端 + 统计）",
    description=(
        "返回单实例的完整状态。票据默认脱敏（只给 ticket_available 与过期时间），"
        "需要可用地址请调 GET /api/v1/instances/{id}/cdp。实例不存在返回 404 not_found；"
        "已关闭的实例仍可查到（status=closed / failed / expired）。"
    ),
)
async def get_instance(
    instance_id: str,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_READ_SCOPE)),
) -> EnvelopeJSONResponse:
    """返回实例详情。"""
    manager = _manager_of(request)
    view = manager.get(instance_id)
    if view is None:
        raise not_found(f"实例不存在：{instance_id}")
    return _json_response(InstanceViewData(**view), request=request)


# --------------------------------------------------------------------------- #
# 4. DELETE /api/v1/instances/{id} —— 释放
# --------------------------------------------------------------------------- #


@router.delete(
    "/{instance_id}",
    response_model=Envelope[InstanceViewData],
    summary="释放实例（优雅关闭；?force=true 强杀）",
    description=(
        "优雅关闭：状态先转 closing，关闭浏览器与 ephemeral 资料目录后转 closed，"
        "CDP 连接立即断开、票据立即吊销；persist 资料目录保留。幂等：已终态直接回视图。"
        "?force=true 跳过硬等待（启动中的实例会被打断）。实例不存在返回 404。"
    ),
)
async def delete_instance(
    instance_id: str,
    request: Request,
    force: bool = Query(default=False, description="true=强杀（不等待启动/关闭完成）"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_WRITE_SCOPE)),
) -> EnvelopeJSONResponse:
    """释放实例并返回终态视图。"""
    manager = _manager_of(request)
    view = await manager.close_instance(
        instance_id, force=force, reason="client_request"
    )
    return _json_response(InstanceViewData(**view), request=request, message="closed")


# --------------------------------------------------------------------------- #
# 5. POST /api/v1/instances/{id}/keepalive —— 续命
# --------------------------------------------------------------------------- #


@router.post(
    "/{instance_id}/keepalive",
    response_model=Envelope[InstanceViewData],
    summary="重置实例空闲计时（不延长 TTL 硬上限）",
    description=(
        "把 last_active_at 重置为当前时间，从而重置空闲回收计时；ttl_seconds 的硬上限不变"
        "（到期仍会 expired）。实例已终态返回 410 instance_gone。"
    ),
)
async def keepalive_instance(
    instance_id: str,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_WRITE_SCOPE)),
) -> EnvelopeJSONResponse:
    """刷新活跃时间并返回视图。"""
    manager = _manager_of(request)
    view = manager.keepalive(instance_id)
    return _json_response(InstanceViewData(**view), request=request, message="keepalive")


# --------------------------------------------------------------------------- #
# 6. lease —— controller 租约（§4.2 FR-2.6）
# --------------------------------------------------------------------------- #


@router.post(
    "/{instance_id}/lease",
    response_model=Envelope[InstanceLeaseData],
    summary="申请 controller 租约（同实例同时只允许一个 controller）",
    description=(
        "为当前调用方的 client_id 申请 controller 租约（默认 60s，输入或心跳续租）。"
        "已被其他 client 持有时返回 409 instance_lease_held，可改用 role=observer 旁观。"
    ),
)
async def acquire_instance_lease(
    instance_id: str,
    request: Request,
    client_id: str | None = Query(default=None, description="客户端标识（缺省生成一个）"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_CDP_SCOPE)),
) -> EnvelopeJSONResponse:
    """申请 controller 租约。"""
    manager = _manager_of(request)
    record = manager.require(instance_id)
    if record.status.is_terminal:
        raise ApiError(
            ErrCode.INSTANCE_GONE,
            f"实例已关闭（{record.status.value}）",
            retriable=False,
        )
    resolved = client_id or f"cli_{uuid4().hex[:10]}"
    manager.acquire_lease(instance_id, resolved)
    lease = manager.lease_info(instance_id) or {}
    data = InstanceLeaseData(
        instance_id=instance_id,
        role="controller",
        client_id=resolved,
        lease_expires_at=str(lease.get("expires_at") or now_rfc3339()),
        released=False,
    )
    return _json_response(data, request=request, message="leased")


@router.delete(
    "/{instance_id}/lease",
    response_model=Envelope[InstanceLeaseData],
    summary="释放 controller 租约",
    description="释放当前 client 持有的 controller 租约；非持有者调用是幂等空操作。",
)
async def release_instance_lease(
    instance_id: str,
    request: Request,
    client_id: str | None = Query(default=None, description="客户端标识（与申请时一致）"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_CDP_SCOPE)),
) -> EnvelopeJSONResponse:
    """释放 controller 租约。"""
    manager = _manager_of(request)
    manager.require(instance_id)
    resolved = client_id or ""
    if resolved:
        manager.release_lease(instance_id, resolved)
    lease = manager.lease_info(instance_id) or {}
    data = InstanceLeaseData(
        instance_id=instance_id,
        role="controller",
        client_id=resolved,
        lease_expires_at=str(lease.get("expires_at") or now_rfc3339()),
        released=True,
    )
    return _json_response(data, request=request, message="released")


# --------------------------------------------------------------------------- #
# 7. CDP 元数据与发现端点
# --------------------------------------------------------------------------- #


@router.get(
    "/{instance_id}/cdp",
    response_model=Envelope[InstanceCdpData],
    summary="CDP 元数据：ws/http/discovery 地址 + 票据（可 rotate）",
    description=(
        "返回可直接用的 CDP 地址：ws_url（带 ticket 与 role 的查询参数）、http_url 与 "
        "discovery_url（票据基址，供只吃 baseURL 的客户端）。票据默认 10 分钟、关闭实例即失效；"
        "?rotate=true 立即轮换（旧票据立刻作废）。preparing 阶段返回 409 instance_not_ready。"
    ),
)
async def get_instance_cdp(
    instance_id: str,
    request: Request,
    rotate: bool = Query(default=False, description="true=立刻轮换票据"),
    role: str | None = Query(default=None, description="该地址默认角色：controller/observer"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_CDP_SCOPE)),
) -> EnvelopeJSONResponse:
    """返回实例的 CDP 元数据（含票据明文）。"""
    manager = _manager_of(request)
    record = manager.require(instance_id)
    cdp = manager.cdp_metadata(
        instance_id, base_url=_base_url(request), rotate=rotate, role=role
    )
    data = InstanceCdpData(
        instance_id=instance_id,
        status=record.status.value,
        cdp=InstanceCdpView(**cdp),
    )
    return _json_response(data, request=request)


def _chrome_version(manager: InstanceManager, instance_id: str) -> str:
    """发现端点报告的 Chrome 版本（优先用 relay 上报的真实版本）。"""
    resolver = getattr(manager, "browser_version", None)
    if callable(resolver):
        try:
            version = resolver(instance_id)
        except Exception:  # noqa: BLE001
            version = None
        if isinstance(version, str) and version.strip():
            return version.strip()
    return CHROME_VERSION_FALLBACK


def _ws_url_of(manager: InstanceManager, instance_id: str, base_url: str, *, ticket: str | None = None, role: str = "controller") -> str:
    """拼 CDP ws 地址（带票据时附 ticket/role 查询参数）。"""
    ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")
    url = f"{ws_base}{API_PREFIX}/instances/{instance_id}/cdp/ws"
    if ticket:
        url = f"{url}?ticket={ticket}&role={role}"
    return url


def _direct_version(
    http_url: str, *, timeout: float = DIRECT_TARGETS_TIMEOUT_SECONDS
) -> dict[str, Any] | None:
    """直连模式下透传 Chrome 自己的 /json/version（真实 Browser 版本）；失败返回 None。"""
    try:
        # 探测目标是实例自己的回环调试端口（127.0.0.1 / ::1）：绝不能走用户代理。
        # trust_env=False 同时免疫 httpx 0.28 的已知坑——trust_env=True 时它会把
        # NO_PROXY 的每一项解析成 URLPattern，含 [::1] 的条目会让**建 client 阶段**
        # 直接抛 InvalidURL: Invalid port: ':1]'，表现为实例探活 500。
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(f"{str(http_url).rstrip('/')}/json/version")
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # noqa: BLE001 - 端点抖动不 500，回落兜底版本
        logger.info("direct /json/version 透传失败: {}", type(exc).__name__)
        return None
    return dict(payload) if isinstance(payload, Mapping) else None


async def _version_payload(
    manager: InstanceManager, instance_id: str, base_url: str, ticket: str | None
) -> dict[str, Any]:
    """Chrome 形状的 /json/version 响应（Puppeteer / chrome-devtools-mcp 握手用）。

    direct 调试模式（§4.2 FR-2.3）透传实例自己的回环调试端点（含真实 Browser 版本），
    否则回 SCOPE 中转 ws。
    """
    view = manager.get(instance_id) or {}
    device = view.get("device") or {}
    direct = manager.direct_endpoint(instance_id)
    if direct is not None:
        forwarded = await asyncio.to_thread(_direct_version, direct["http_url"])
        payload: dict[str, Any] = {
            "Browser": str(
                (forwarded or {}).get("Browser") or _chrome_version(manager, instance_id)
            ),
            "Protocol-Version": CDP_PROTOCOL_VERSION,
            "User-Agent": str(
                (forwarded or {}).get("User-Agent") or device.get("user_agent") or ""
            ),
            "V8-Version": str((forwarded or {}).get("V8-Version") or "0"),
            "WebKit-Version": str((forwarded or {}).get("WebKit-Version") or "0"),
            "webSocketDebuggerUrl": str(
                (forwarded or {}).get("webSocketDebuggerUrl")
                or direct["websocket_url"]
            ),
            "direct": True,
            "warning": "direct 调试模式：直连 Chrome 调试端口（仅回环），无票据/策略/审计",
        }
        return payload
    return {
        "Browser": _chrome_version(manager, instance_id),
        "Protocol-Version": CDP_PROTOCOL_VERSION,
        "User-Agent": str(device.get("user_agent") or ""),
        "V8-Version": "0",
        "WebKit-Version": "0",
        "webSocketDebuggerUrl": _ws_url_of(manager, instance_id, base_url, ticket=ticket),
    }


def _direct_targets(http_url: str, *, timeout: float = DIRECT_TARGETS_TIMEOUT_SECONDS) -> list[dict[str, Any]] | None:
    """直连模式下透传 Chrome 自己的 /json/list（真实 page target）；失败返回 None。"""
    try:
        # 探测目标是实例自己的回环调试端口（127.0.0.1 / ::1）：绝不能走用户代理。
        # trust_env=False 同时免疫 httpx 0.28 的已知坑——trust_env=True 时它会把
        # NO_PROXY 的每一项解析成 URLPattern，含 [::1] 的条目会让**建 client 阶段**
        # 直接抛 InvalidURL: Invalid port: ':1]'，表现为实例探活 500。
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(f"{str(http_url).rstrip('/')}/json/list")
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # noqa: BLE001 - 端点抖动不 500，回落浏览器级 ws
        logger.info("direct /json/list 透传失败: {}", type(exc).__name__)
        return None
    if not isinstance(payload, list):
        return None
    return [dict(item) for item in payload if isinstance(item, Mapping)]


async def _targets_payload(
    manager: InstanceManager, instance_id: str, base_url: str, ticket: str | None
) -> list[dict[str, Any]]:
    """Chrome 形状的 /json/list 响应（relay 只有主标签；direct 透传真实 target 列表）。"""
    direct = manager.direct_endpoint(instance_id)
    if direct is not None:
        forwarded = await asyncio.to_thread(_direct_targets, direct["http_url"])
        if forwarded is not None:
            return forwarded
        # 透传失败：仍给出浏览器级 ws（Chrome 的 /json/version 同样用它），并标注原因
        return [
            {
                "description": "direct 端点 /json/list 透传失败，仅提供浏览器级 ws",
                "devtoolsFrontendUrl": "",
                "id": f"{instance_id}-main",
                "title": "about:blank",
                "type": "page",
                "url": "about:blank",
                "webSocketDebuggerUrl": direct["websocket_url"],
                "direct": True,
                "direct_unavailable": "Chrome /json/list 不可达",
            }
        ]
    view = manager.get(instance_id) or {}
    device = view.get("device") or {}
    viewport = device.get("viewport") or {}
    target_id = f"{instance_id}-main"
    ws_url = _ws_url_of(manager, instance_id, base_url, ticket=ticket)
    return [
        {
            "description": "",
            "devtoolsFrontendUrl": "",
            "id": target_id,
            "title": "about:blank",
            "type": "page",
            "url": "about:blank",
            "webSocketDebuggerUrl": ws_url,
            "deviceWidth": viewport.get("width"),
            "deviceHeight": viewport.get("height"),
            "deviceScaleFactor": viewport.get("dpr"),
        }
    ]


@router.get(
    "/{instance_id}/cdp/json/version",
    summary="Chrome 形状 CDP 发现端点（Bearer）",
    description=(
        "返回 {\"Browser\", \"Protocol-Version\", \"webSocketDebuggerUrl\"} 形状的 JSON，"
        "供 Puppeteer connect({browserURL}) 与 chrome-devtools-mcp --browserUrl 直接握手。"
        "鉴权走 API token（Header），票据形式的等价端点见 /cdp/t/{ticket}/json/version。"
    ),
)
async def cdp_json_version(
    instance_id: str,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_CDP_SCOPE)),
) -> dict[str, Any]:
    """返回 Chrome 形状的版本信息（免信封，与真实 Chrome 一致）。"""
    manager = _manager_of(request)
    manager.require_runtime(instance_id)
    return await _version_payload(manager, instance_id, _base_url(request), ticket=None)


@router.get(
    "/{instance_id}/cdp/json/list",
    summary="Chrome 形状 CDP 目标列表（Bearer）",
    description=(
        "返回 [{\"id\", \"type\": \"page\", \"url\", \"webSocketDebuggerUrl\"}] 形状的目标列表。"
        "P0 只有主标签；多标签能力由 relay 在 P1 扩展。"
    ),
)
async def cdp_json_list(
    instance_id: str,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_CDP_SCOPE)),
) -> list[dict[str, Any]]:
    """返回 Chrome 形状的目标列表（免信封）。"""
    manager = _manager_of(request)
    manager.require_runtime(instance_id)
    return await _targets_payload(manager, instance_id, _base_url(request), ticket=None)


@router.get(
    "/{instance_id}/cdp/t/{ticket}/json/version",
    summary="票据基址版的 CDP 发现端点（无需 Header）",
    description=(
        "与 /cdp/json/version 等价，但用路径段里的实例票据替代 Authorization 头，"
        "供只支持 base URL 的客户端（如 chrome-devtools-mcp --browserUrl）使用。"
        "票据无效返回 401 cdp_unauthorized。"
    ),
)
async def cdp_json_version_by_ticket(
    instance_id: str,
    ticket: str,
    request: Request,
    _context: AuthContext | None = Depends(require_instance_cdp()),
) -> dict[str, Any]:
    """按路径票据返回 Chrome 形状版本信息。"""
    manager = _manager_of(request)
    manager.require_runtime(instance_id)
    if not manager.verify_ticket(instance_id, ticket):
        raise ApiError(
            ErrCode.CDP_UNAUTHORIZED,
            "实例票据无效或已过期",
            hint="请重新 GET /api/v1/instances/{id}/cdp 获取新票据",
            retriable=False,
        )
    return await _version_payload(manager, instance_id, _base_url(request), ticket=ticket)


@router.get(
    "/{instance_id}/cdp/t/{ticket}/json/list",
    summary="票据基址版的目标列表",
    description=(
        "与 /cdp/json/list 等价，用路径段票据鉴权。票据无效返回 401 cdp_unauthorized。"
    ),
)
async def cdp_json_list_by_ticket(
    instance_id: str,
    ticket: str,
    request: Request,
    _context: AuthContext | None = Depends(require_instance_cdp()),
) -> list[dict[str, Any]]:
    """按路径票据返回 Chrome 形状目标列表。"""
    manager = _manager_of(request)
    manager.require_runtime(instance_id)
    if not manager.verify_ticket(instance_id, ticket):
        raise ApiError(
            ErrCode.CDP_UNAUTHORIZED,
            "实例票据无效或已过期",
            retriable=False,
        )
    return await _targets_payload(manager, instance_id, _base_url(request), ticket=ticket)


@router.websocket("/{instance_id}/cdp/ws")
async def instance_cdp_ws(
    websocket: WebSocket,
    instance_id: str,
    ticket: str | None = Query(default=None, description="实例票据（替代 API token）"),
    role: str | None = Query(default=None, description="controller / observer"),
    _context: AuthContext | None = Depends(require_instance_cdp()),
) -> None:
    """CDP 主通道：全部校验与转发都委托 `manager.proxy_cdp`。"""
    manager = _manager_of(websocket)
    await manager.proxy_cdp(websocket, instance_id, ticket, role)


# --------------------------------------------------------------------------- #
# 8. 截图
# --------------------------------------------------------------------------- #


@router.post(
    "/{instance_id}/screenshot",
    response_model=Envelope[InstanceScreenshotData],
    summary="实例截图（png / jpeg，可整页）",
    description=(
        "对实例主页面截图，返回 base64 + 像素尺寸 + 设备视口。preparing 阶段返回 409 "
        "instance_not_ready；实例已关闭返回 410 instance_gone。每次截图都会记一条 "
        "instance.action（观察台时间线可见）。"
    ),
)
async def screenshot_instance(
    instance_id: str,
    payload: InstanceScreenshotRequest,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_READ_SCOPE)),
) -> EnvelopeJSONResponse:
    """截图并返回 base64。"""
    manager = _manager_of(request)
    result = await manager.screenshot(
        instance_id,
        format=payload.format,
        quality=payload.quality,
        full_page=payload.full_page,
    )
    return _json_response(InstanceScreenshotData(**result), request=request)


# --------------------------------------------------------------------------- #
# 9. 语义动作
# --------------------------------------------------------------------------- #


@router.post(
    "/{instance_id}/actions",
    response_model=Envelope[InstanceActionResultData],
    summary="执行语义动作（不接 CDP 的客户端用）",
    description=(
        "九种动作：navigate / click / hover / type / press / scroll / wait_for / evaluate / "
        "screenshot。click/hover 支持 selector 或 x/y（视口 CSS 像素）；type 只回长度、"
        "不回显明文；evaluate 结果上限 64KB（超出截断并标 truncated）。每个动作都会产生 "
        "instance.action 事件（观察台画光标）并落 instance_actions。"
    ),
)
async def run_instance_action(
    instance_id: str,
    payload: InstanceActionRequest,
    request: Request,
    _context: AuthContext = Depends(require_scopes(INSTANCE_WRITE_SCOPE)),
) -> EnvelopeJSONResponse:
    """执行一个语义动作。"""
    manager = _manager_of(request)
    settings = get_request_settings(request)
    result = await manager.run_action(
        instance_id,
        payload.model_dump(exclude_none=True),
        allow_private_targets=bool(settings.allow_private_targets),
    )
    return _json_response(InstanceActionResultData(**result), request=request)


# --------------------------------------------------------------------------- #
# 10. 动作历史
# --------------------------------------------------------------------------- #


@router.get(
    "/{instance_id}/actions",
    response_model=Envelope[InstanceActionsData],
    summary="动作历史（最近 N 条，seq 升序）",
    description=(
        "返回实例的动作时间线（落库保留 7 天）。每条带 seq/at/source/kind/x/y/label/method，"
        "观察台可用它重建最近操作。默认 200 条，最多 500 条。"
    ),
)
async def list_instance_actions(
    instance_id: str,
    request: Request,
    limit: int = Query(default=DEFAULT_ACTION_LIMIT, ge=1, le=500, description="返回条数"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_READ_SCOPE)),
) -> EnvelopeJSONResponse:
    """返回动作历史。"""
    manager = _manager_of(request)
    items = manager.list_actions(instance_id, limit=limit)
    data = InstanceActionsData(
        instance_id=instance_id,
        items=[InstanceActionItem(**item) for item in items],
        count=len(items),
    )
    return _json_response(data, request=request)


# --------------------------------------------------------------------------- #
# 11. 事件流（SSE / JSON 增量）
# --------------------------------------------------------------------------- #


def _effective_since_seq(request: Request, since_seq: int) -> int:
    """合并 ?since_seq= 与 Last-Event-ID 头（取较大者，§5.6 续传语义）。"""
    raw = request.headers.get(LAST_EVENT_ID_HEADER)
    if raw is None or not str(raw).strip():
        return max(0, int(since_seq))
    try:
        header_seq = int(str(raw).strip())
    except ValueError as exc:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"{LAST_EVENT_ID_HEADER} 必须是整数事件序号",
            retriable=False,
            fields=[FieldError(field=LAST_EVENT_ID_HEADER, message=str(exc))],
        ) from exc
    return max(max(0, int(since_seq)), max(0, header_seq))


def format_sse_event(event: InstanceEvent) -> str:
    """把一条实例事件渲染成 SSE 帧（帧事件不带 id，§5.6）。"""
    data = json.dumps(event.payload(), ensure_ascii=False)
    lines = [f"event: {event.type}"]
    if event.type != "instance.frame" and event.seq:
        lines.append(f"id: {event.seq}")
    lines.append(f"data: {data}")
    return "\n".join(lines) + "\n\n"


def format_heartbeat() -> str:
    """SSE 心跳（注释帧，客户端可忽略）。"""
    return ": keep-alive\n\n"


async def _event_stream(
    manager: InstanceManager, instance_id: str, since_seq: int, request: Request
) -> AsyncIterator[str]:
    """SSE 生成器：先补发历史，再实时推送；closed 事件后自动结束。"""
    subscription = manager.subscribe(instance_id)
    try:
        for event in manager.events_since(instance_id, since_seq):
            yield format_sse_event(event)
            if event.type == EVENT_CLOSED:
                return
        record = manager.get(instance_id) or {}
        if str(record.get("status") or "") in {"closed", "failed", "expired"}:
            return
        async for event in iterate_events(
            subscription, heartbeat_seconds=SSE_HEARTBEAT_SECONDS
        ):
            if await request.is_disconnected():
                return
            if event is None:
                yield format_heartbeat()
                continue
            yield format_sse_event(event)
            if event.type == EVENT_CLOSED:
                return
    finally:
        subscription.close()


@router.get(
    "/{instance_id}/events",
    response_model=None,
    summary="实例事件流（SSE：status/frame/action/closed）",
    description=(
        "默认返回 SSE：event/id/data 三段帧，15s 心跳，instance.closed 后自动结束。"
        "instance.frame 不带 id（丢帧不补发），其余事件带 id 支持 Last-Event-ID 续传。"
        "?format=json 返回增量事件数组（data 与 SSE 同形），配合 next_seq 轮询；"
        "两种形态的 data 都带 type 字段（与 SSE 的 event 行同值：instance.status / "
        "instance.frame / instance.action / instance.closed），轮询时按它区分事件类型，"
        "不要对整条 data 做等值比较（后续版本可能追加字段）。"
    ),
    responses={
        200: {
            "description": "SSE 事件流或 JSON 增量",
            "content": {"text/event-stream": {}, "application/json": {}},
        }
    },
)
async def instance_events(
    instance_id: str,
    request: Request,
    format: Literal["sse", "json"] = Query(default="sse", description="sse=实时流；json=增量"),
    since_seq: int = Query(default=0, ge=0, description="从该 seq 之后开始（不含）"),
    _context: AuthContext = Depends(require_scopes(INSTANCE_READ_SCOPE)),
) -> Any:
    """返回实例事件流或增量事件。"""
    manager = _manager_of(request)
    view = manager.get(instance_id)
    if view is None:
        raise not_found(f"实例不存在：{instance_id}")
    effective_since = _effective_since_seq(request, since_seq)
    if format == "json":
        events = manager.events_since(instance_id, effective_since)
        payloads = [event.payload() for event in events]
        next_seq = events[-1].seq if events else effective_since
        data = InstanceEventsData(
            instance_id=instance_id,
            events=payloads,
            count=len(payloads),
            since_seq=effective_since,
            next_seq=next_seq,
            terminal=str(view.get("status") or "") in {"closed", "failed", "expired"},
        )
        return _json_response(data, request=request)
    return StreamingResponse(
        _event_stream(manager, instance_id, effective_since, request),
        media_type=SSE_CONTENT_TYPE,
        headers=dict(SSE_HEADERS),
    )
