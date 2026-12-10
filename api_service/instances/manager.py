"""实例管理器：状态机、配额、设备锁、TTL/空闲回收、票据、事件总线与 CDP 入口。

职责（需求文档 2026-11-26 §4.1 / §4.2 / §6）：

1. **状态机**：`preparing -> ready -> closing -> closed`，异常 `failed`、超时 `expired`；
   每次状态变更都写 `instances` 表并推一条 `instance.status` 事件；
2. **配额与锁**：全局 `KUNKUN_API_MAX_INSTANCES`、单 token 上限、同设备并发 1；
   超限 429 `instance_limit_reached`（带 Retry-After），同设备占用 409 `instance_conflict`；
3. **回收**：TTL 硬上限 + 空闲回收 + controller 租约过期，统一由后台 reaper 推进；
4. **票据**：实例级短时票据（默认 10 分钟），库里只存 hash，关闭即吊销；
5. **事件**：`instance.status` / `instance.frame` / `instance.action` / `instance.closed`
   的内存事件日志（帧不入日志、其余带 seq 支持 Last-Event-ID 续传）；
6. **CDP 入口**：`proxy_cdp(websocket, instance_id, ticket, role)` 校验票据/角色/租约后
   把连接交给 relay（`api_service.instances.cdp_relay.build_relay`）；relay 未就绪时
   返回 `instance_not_ready`（503）。

manager ↔ relay 契约（cdp-engineer 按这个实现即可）：

- relay 对象只需两个成员：`available: bool` 与
  `async handle_cdp(binding: RelayBinding) -> None`；
- `RelayBinding` 提供 `websocket / instance_id / client_id / role / runtime / manager`，
  `runtime` 里有 `driver / context / page / browser_ws_url / device / plan / overlay`；
- relay 观测到输入/导航/滚动后调用 `manager.publish_action(...)`，
  screencast 帧调用 `manager.publish_frame(...)`，两者都会实时推给 SSE 订阅者；
- relay 可选实现 `async on_instance_ready(runtime)` / `async on_instance_closing(instance_id)`，
  manager 在所有状态推进点 best-effort 调用（失败只告警，不影响状态机）。

本模块不 import PySide6 / libs.KunScan；单 worker（uvicorn 单进程）是硬约束，
配额、锁、事件总线都在进程内存里，重启后由 `start()` 统一把残留实例标 closed。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib
import json
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Final, Literal, Protocol, runtime_checkable
from uuid import uuid4

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from api_service import storage
from api_service.config import (
    MAX_INSTANCE_TICKET_TTL_SECONDS,
    MAX_INSTANCE_TTL_SECONDS,
    MIN_INSTANCE_TTL_SECONDS,
    APISettings,
)
from api_service.errors import (
    ApiError,
    cdp_unauthorized,
    instance_conflict,
    instance_gone,
    instance_lease_held,
    instance_limit_reached,
    instance_not_ready,
    invalid_spec,
    not_found,
)
from api_service.instances.launcher import (
    INSTANCE_DRIVER,
    INSTANCE_ENGINE,
    DeviceSelection,
    InstanceLauncher,
    LaunchedSession,
    LaunchPlan,
    pid_alive,
)
from libs.kunkun_engine.errors import ErrCode, FieldError

__all__ = [
    "ACTIVE_INSTANCE_STATES",
    "DEFAULT_PAGE_LIMIT",
    "EVENT_ACTION",
    "EVENT_CLOSED",
    "EVENT_FRAME",
    "EVENT_STATUS",
    "INSTANCE_ID_PREFIX",
    "INSTANCE_ORDER",
    "INSTANCE_TRANSITIONS",
    "MAX_PAGE_LIMIT",
    "RELAY_FACTORY_NAME",
    "RELAY_MODULE_NAME",
    "TICKET_PREFIX",
    "CdpRelay",
    "DeviceRequest",
    "InstanceBrowserRequest",
    "InstanceCdpRequest",
    "InstanceCreateRequest",
    "InstanceEvent",
    "InstanceManager",
    "InstanceOwner",
    "InstanceState",
    "InstanceSubscription",
    "OverlayRequest",
    "ProxyRequest",
    "RelayBinding",
]

#: 实例 id / 票据前缀（与需求文档 §5.2 样例一致）
INSTANCE_ID_PREFIX: Final[str] = "ins_"
TICKET_PREFIX: Final[str] = "tk_"
#: 票据随机字节数（§4.6 FR-6.9：32 字节随机）
TICKET_BYTES: Final[int] = 32
#: 事件名（§5.6）
EVENT_STATUS: Final[str] = "instance.status"
EVENT_FRAME: Final[str] = "instance.frame"
EVENT_ACTION: Final[str] = "instance.action"
EVENT_CLOSED: Final[str] = "instance.closed"
#: 每实例内存事件日志上限（帧不入日志）
EVENT_LOG_LIMIT: Final[int] = 500
#: 订阅队列上限：非帧事件不丢；帧只保留最新 2 帧（§4.4 FR-4.3 背压）
EVENT_QUEUE_SIZE: Final[int] = 256
FRAME_QUEUE_SIZE: Final[int] = 2
#: 列表/动作历史默认与上限条数
DEFAULT_PAGE_LIMIT: Final[int] = 50
MAX_PAGE_LIMIT: Final[int] = 200
DEFAULT_ACTION_LIMIT: Final[int] = 200
#: 幂等键有效期（§4.3 FR-3.7：短时间内重放不重复起 Chrome）
IDEMPOTENCY_TTL_SECONDS: Final[int] = 600
#: relay 模块与工厂名（cdp-engineer 交付 api_service/instances/cdp_relay.py）
RELAY_MODULE_NAME: Final[str] = "api_service.instances.cdp_relay"
RELAY_FACTORY_NAME: Final[str] = "build_relay"
#: 终态记录的保留条数（防止进程内无限增长；DB 里的行不删）
TERMINAL_RECORD_KEEP: Final[int] = 64
#: 租约续租的最小间隔（避免每条消息都写内存时间）
LEASE_RENEW_INTERVAL_SECONDS: Final[float] = 1.0
#: direct 调试模式的固定警示文案（写进 GET /cdp 的 cdp.warning，避免调用方误当生产通道）
DIRECT_MODE_WARNING: Final[str] = (
    "direct 为调试模式：直连 Chrome 调试端口（仅回环），"
    "无票据 / 策略 / 审计 / 观察台光标，生产请用 relay"
)
#: direct 端点不可用时的原因（视图里如实展示，GET /cdp 直接 409）
DIRECT_UNAVAILABLE_REASON: Final[str] = (
    "实例没有可用的回环调试端点（Chrome 未暴露 remote-debugging-port "
    "或地址不在 127.0.0.1/localhost/::1）；direct 不可用，请改用 cdp.mode=relay"
)


class InstanceState(str, Enum):
    """实例状态机（需求文档 §4.1 FR-1.2）。"""

    PREPARING = "preparing"
    READY = "ready"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"
    EXPIRED = "expired"

    @property
    def is_active(self) -> bool:
        """活动态（占用配额、可被回收）。"""
        return self in ACTIVE_INSTANCE_STATES

    @property
    def is_terminal(self) -> bool:
        """终态（不可复活，CDP/截图/动作一律 instance_gone）。"""
        return self in TERMINAL_INSTANCE_STATES


#: 活动态集合
ACTIVE_INSTANCE_STATES: Final[frozenset[InstanceState]] = frozenset(
    {InstanceState.PREPARING, InstanceState.READY}
)
#: 终态集合
TERMINAL_INSTANCE_STATES: Final[frozenset[InstanceState]] = frozenset(
    {InstanceState.CLOSED, InstanceState.FAILED, InstanceState.EXPIRED}
)
#: 合法迁移表（越界迁移直接拒绝并告警，不静默改状态）
INSTANCE_TRANSITIONS: Final[dict[InstanceState, frozenset[InstanceState]]] = {
    InstanceState.PREPARING: frozenset(
        {
            InstanceState.READY,
            InstanceState.CLOSING,
            InstanceState.CLOSED,
            InstanceState.FAILED,
        }
    ),
    InstanceState.READY: frozenset(
        {
            InstanceState.CLOSING,
            InstanceState.CLOSED,
            InstanceState.FAILED,
            InstanceState.EXPIRED,
        }
    ),
    InstanceState.CLOSING: frozenset(
        {InstanceState.CLOSED, InstanceState.EXPIRED, InstanceState.FAILED}
    ),
    InstanceState.CLOSED: frozenset(),
    InstanceState.FAILED: frozenset(),
    InstanceState.EXPIRED: frozenset(),
}
#: 状态排序（列表/诊断用，按生命周期顺序）
INSTANCE_ORDER: Final[tuple[InstanceState, ...]] = (
    InstanceState.PREPARING,
    InstanceState.READY,
    InstanceState.CLOSING,
    InstanceState.CLOSED,
    InstanceState.FAILED,
    InstanceState.EXPIRED,
)


# --------------------------------------------------------------------------- #
# 请求模型（§5.2 创建请求；engine 只能是 chromium）
# --------------------------------------------------------------------------- #


class DeviceRequest(BaseModel):
    """`device`：设备绑定（mode 必填，id 可选，缺省从该模式池随机取样）。"""

    model_config = ConfigDict(extra="forbid")

    mode: str = Field(description="扫码模式：wechat / browser / qq / soul（必填）")
    id: str | None = Field(
        default=None,
        description="设备 id，形如 dev_wechat_android_042；null 表示从该模式池随机取样",
    )
    android_ratio: float = Field(
        default=0.5, ge=0.0, le=1.0, description="随机取样时 Android 占比（0-1）"
    )
    seed: int | None = Field(
        default=None, ge=0, description="可选随机种子；同一种子可复现同一台设备"
    )


class ProxyRequest(BaseModel):
    """`proxy`：实例级代理（不继承系统代理，失败不降级直连）。"""

    model_config = ConfigDict(extra="forbid")

    endpoint: str | None = Field(
        default=None, description="代理端点 ip:port 或 scheme://host:port；null 表示直连"
    )
    test_connectivity: bool = Field(
        default=False, description="是否在创建时验证代理可达（不可达返回 409 proxy_unreachable）"
    )


class InstanceBrowserRequest(BaseModel):
    """`browser`：内核/有头无头/资料目录/locale/导航超时。"""

    model_config = ConfigDict(extra="forbid")

    engine: Literal["chromium"] = Field(
        default="chromium", description="实例固定 chromium（CDP 只在 Chromium 可用）"
    )
    headless: bool = Field(default=True, description="true=无头；false=有头可见窗口")
    profile: Literal["ephemeral", "persist"] = Field(
        default="ephemeral",
        description="ephemeral=临时资料目录（关闭即删）；persist=按设备键持久化（同设备互斥）",
    )
    locale: str = Field(default="zh-CN", description="浏览器语言（默认 zh-CN）")
    navigation_timeout_ms: int = Field(
        default=120_000, ge=1_000, le=3_600_000, description="单次导航超时（毫秒）"
    )


class InstanceCdpRequest(BaseModel):
    """`cdp`：传输模式、默认角色与票据 TTL。"""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["relay", "direct"] = Field(
        default="relay", description="relay=经 SCOPE 中转（有策略/观测）；direct=仅调试"
    )
    role: Literal["controller", "observer"] = Field(
        default="controller", description="连接默认角色：controller 可输入，observer 只读"
    )
    ticket_ttl_seconds: int = Field(
        default=600,
        ge=30,
        le=MAX_INSTANCE_TICKET_TTL_SECONDS,
        description=f"票据有效期（秒，30-{MAX_INSTANCE_TICKET_TTL_SECONDS}）",
    )


class OverlayRequest(BaseModel):
    """`overlay`：光标呈现模式（viewer 观察台合成 / page 页内注入 / off）。"""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["viewer", "page", "off"] = Field(
        default="viewer", description="viewer=观察台合成（默认）；page=页内注入；off=不绘制"
    )
    label: str = Field(default="AI", description="动作来源标签前缀（[AI] / [手动] / [脚本]）")
    show_input: bool = Field(default=False, description="是否显示输入内容摘要（密码框永久脱敏）")


class InstanceCreateRequest(BaseModel):
    """`POST /api/v1/instances` 的请求体（§5.2）。"""

    model_config = ConfigDict(extra="forbid")

    device: DeviceRequest = Field(description="设备绑定（mode 必填）")
    proxy: ProxyRequest = Field(default_factory=ProxyRequest, description="实例级代理")
    browser: InstanceBrowserRequest = Field(
        default_factory=InstanceBrowserRequest, description="内核/有头无头/资料目录"
    )
    cdp: InstanceCdpRequest = Field(default_factory=InstanceCdpRequest, description="CDP 传输")
    overlay: OverlayRequest = Field(default_factory=OverlayRequest, description="光标呈现")
    ttl_seconds: int = Field(
        default=900,
        ge=MIN_INSTANCE_TTL_SECONDS,
        le=MAX_INSTANCE_TTL_SECONDS,
        description=f"实例硬存活上限（秒，{MIN_INSTANCE_TTL_SECONDS}-{MAX_INSTANCE_TTL_SECONDS}）",
    )
    idle_timeout_seconds: int | None = Field(
        default=None,
        ge=0,
        le=MAX_INSTANCE_TTL_SECONDS,
        description="空闲回收秒数；null 表示用服务默认（0 表示关闭空闲回收）",
    )
    tags: dict[str, str] = Field(default_factory=dict, description="调用方标签（列表可按 tag 过滤）")
    dry_run: bool = Field(
        default=False, description="true=只返回设备与启动计划，不启动 Chrome、不占用配额"
    )


@dataclass(frozen=True, slots=True)
class InstanceOwner:
    """创建者身份（token 维度配额与审计用）。"""

    token_id: str | None = None
    name: str = ""
    token_prefix: str = ""
    ip: str | None = None


# --------------------------------------------------------------------------- #
# 事件总线
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class InstanceEvent:
    """一条实例事件（帧事件 seq=0，表示不进日志、不补发）。"""

    instance_id: str
    type: str
    seq: int
    data: dict[str, Any]
    at: str

    def payload(self) -> dict[str, Any]:
        """SSE data 形状（§5.6）：type/instance_id/seq/... 平铺。

        `type` 与 SSE 的 `event:` 行同值（instance.status / instance.frame /
        instance.action / instance.closed）：SSE 帧靠 event 行区分，而
        `?format=json` 的增量轮询只有 data，必须靠这个字段才能分辨事件类型。
        """
        return {"type": self.type, "instance_id": self.instance_id, **self.data}


class InstanceSubscription:
    """SSE 订阅句柄：队列 + 自动退订。"""

    __slots__ = ("_closed", "_manager", "instance_id", "queue")

    def __init__(self, instance_id: str, manager: InstanceManager) -> None:
        self.instance_id = instance_id
        self.queue: asyncio.Queue[InstanceEvent] = asyncio.Queue(maxsize=EVENT_QUEUE_SIZE)
        self._manager = manager
        self._closed = False

    def close(self) -> None:
        """退订（幂等）。"""
        if self._closed:
            return
        self._closed = True
        self._manager._unsubscribe(self.instance_id, self.queue)


# --------------------------------------------------------------------------- #
# relay 契约
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class InstanceRuntime:
    """一个 ready 实例的运行时视图（relay 唯一入口）。"""

    instance_id: str
    session: LaunchedSession
    device: DeviceSelection
    plan: LaunchPlan
    overlay: dict[str, Any]
    cdp_mode: str
    headless: bool

    @property
    def driver(self) -> Any:
        """浏览器驱动（BrowserDriver 契约对象）。"""
        return self.session.driver

    @property
    def context(self) -> Any:
        """浏览器上下文（DriverContext 契约对象）。"""
        return self.session.context

    @property
    def page(self) -> Any:
        """主页面（DriverPage 契约对象）。"""
        return self.session.page

    @property
    def browser_ws_url(self) -> str | None:
        """Chrome 浏览器级 CDP ws 地址（relay 内部连接用；None 表示后端未暴露）。"""
        return self.session.browser_ws_url

    @property
    def viewport(self) -> dict[str, Any]:
        """设备视口（观察台坐标换算的不变量，§7.8）。"""
        record = self.device.record
        return {
            "width": int(record.get("width") or 0),
            "height": int(record.get("height") or 0),
            "dpr": float(record.get("pixelRatio") or 1.0),
        }


@dataclass(slots=True)
class RelayBinding:
    """一条 CDP 客户端连接的全部上下文（传给 relay.handle_cdp）。"""

    manager: InstanceManager
    websocket: Any
    instance_id: str
    client_id: str
    role: str
    runtime: InstanceRuntime
    principal: dict[str, Any] = field(default_factory=dict)

    def publish_frame(self, frame: Mapping[str, Any]) -> None:
        """推一帧（relay 的 screencast 回调）。"""
        self.manager.publish_frame(self.instance_id, frame)

    def publish_action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        """记一条动作（relay 观测到 Input/Page 方法时调用）。"""
        return self.manager.publish_action(self.instance_id, action)

    def touch(self) -> None:
        """刷新实例活跃时间 + 续租。"""
        self.manager.touch(self.instance_id)
        self.manager.renew_lease(self.instance_id, self.client_id)


@runtime_checkable
class CdpRelay(Protocol):
    """relay 契约（cdp-engineer 实现 `api_service/instances/cdp_relay.py`）。"""

    @property
    def available(self) -> bool:
        """relay 是否就绪（False 时 CDP 连接一律 instance_not_ready）。"""
        ...

    async def handle_cdp(self, binding: RelayBinding) -> None:
        """接管一条已鉴权的 CDP 连接，直到客户端断开。"""
        ...


# --------------------------------------------------------------------------- #
# 实例记录
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class InstanceRecord:
    """进程内的实例状态（DB 行是它的持久镜像）。"""

    instance_id: str
    mode: str
    device: dict[str, Any]
    device_id: str
    device_digest: str
    headless: bool
    profile_mode: str
    profile_key: str | None
    overlay: dict[str, Any]
    cdp_mode: str
    cdp_role: str
    ticket_ttl_seconds: int
    owner_token_id: str | None
    created_ts: float
    expires_ts: float
    idle_seconds: int
    ttl_seconds: int
    last_active_ts: float
    tags: dict[str, str] = field(default_factory=dict)
    status: InstanceState = InstanceState.PREPARING
    plan: LaunchPlan | None = None
    session: LaunchedSession | None = None
    ticket_hash: str = ""
    ticket_plain: str | None = None
    ticket_expires_ts: float = 0.0
    ready_ts: float | None = None
    closed_ts: float | None = None
    failure: dict[str, Any] | None = None
    close_reason: str | None = None
    pid: int | None = None
    client_ip: str | None = None
    request_id: str | None = None
    seq: int = 1
    frames: int = 0
    actions: int = 0
    messages_in: int = 0
    messages_out: int = 0
    browser_version: str | None = None
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)
    state_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_touch_persist_ts: float = 0.0


@dataclass(slots=True)
class _Lease:
    """controller 租约（§4.2 FR-2.6：同实例最多一个 controller，TTL 60s）。"""

    client_id: str
    expires_ts: float


# --------------------------------------------------------------------------- #
# manager
# --------------------------------------------------------------------------- #


class InstanceManager:
    """设备实例管理器（单 worker 进程内唯一真相）。"""

    def __init__(
        self,
        settings: APISettings,
        *,
        launcher: Any | None = None,
        clock: Callable[[], float] | None = None,
        relay: Any | None = None,
        token_principal_resolver: Callable[[Any], Mapping[str, Any]] | None = None,
        reaper_interval: float = 1.0,
        auto_load_relay: bool = True,
        pid_check: Callable[[int | None], bool] | None = None,
    ) -> None:
        self.settings = settings
        self._launcher = launcher or InstanceLauncher(settings)
        self._clock = clock or time.time
        #: 进程存活判定（默认 os.kill(pid, 0)；测试可注入，避免依赖真实 pid）
        self._pid_check = pid_check or pid_alive
        self._relay = relay
        self._token_principal_resolver = token_principal_resolver
        self._reaper_interval = max(0.05, float(reaper_interval))
        self._auto_load_relay = auto_load_relay
        self._records: dict[str, InstanceRecord] = OrderedDict()
        self._device_locks: dict[str, set[str]] = {}
        self._leases: dict[str, _Lease] = {}
        self._events: dict[str, deque[InstanceEvent]] = {}
        self._subscribers: dict[str, set[asyncio.Queue[InstanceEvent]]] = {}
        self._launch_tasks: dict[str, asyncio.Task[None]] = {}
        self._idempotency: OrderedDict[str, tuple[str, str, float]] = OrderedDict()
        self._reaper_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._started = False
        self._last_action_purge_ts = 0.0

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        """启动：把残留活动态实例标 closed（service_restart）+ 起回收协程 + 加载 relay。"""
        if self._started:
            return
        self._started = True
        self._stopping = False
        try:
            lingering = storage.close_active_instances(
                reason="service_restart", db_path=self.settings.db_path
            )
            if lingering:
                logger.info(
                    "服务重启：{} 个残留实例已标记 closed（reason=service_restart）",
                    lingering,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("重启恢复实例状态失败: {}（{}）", type(exc).__name__, exc)
        if self._relay is None and self._auto_load_relay:
            self._relay = self._load_relay()
        self._reaper_task = asyncio.create_task(self._reaper_loop(), name="instance-reaper")
        logger.info(
            "实例管理器已启动: 全局上限={} 单token上限={} TTL={}s 空闲={}s relay={}",
            self.settings.max_instances,
            self.settings.instance_token_limit,
            self.settings.instance_ttl_seconds,
            self.settings.instance_idle_seconds,
            bool(self._relay is not None and getattr(self._relay, "available", False)),
        )

    async def stop(self) -> None:
        """停止：取消回收协程与启动任务，关闭所有活动实例（reason=service_stop）。"""
        self._stopping = True
        task = self._reaper_task
        self._reaper_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.info("实例回收协程退出异常: {}", type(exc).__name__)
        for instance_id in list(self._records):
            record = self._records.get(instance_id)
            if record is None or record.status.is_terminal:
                continue
            try:
                await self._terminate(
                    record,
                    InstanceState.CLOSED,
                    reason="service_stop",
                    force=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭实例失败: {}（{}）", instance_id, type(exc).__name__)
        for launch in list(self._launch_tasks.values()):
            launch.cancel()
        self._launch_tasks.clear()
        for queue_set in self._subscribers.values():
            for queue in queue_set:
                queue.put_nowait(
                    InstanceEvent(
                        instance_id="",
                        type=EVENT_CLOSED,
                        seq=0,
                        data={"reason": "service_stop"},
                        at=self._now_rfc(),
                    )
                )
        self._subscribers.clear()
        self._started = False
        logger.info("实例管理器已停止")

    # ------------------------------------------------------------------ 只读查询
    def get(self, instance_id: str) -> dict[str, Any] | None:
        """读实例视图（内存优先，其次回落到 DB 里的历史行，见 FR-1.13）。"""
        record = self._records.get(str(instance_id))
        if record is not None:
            return self._view(record)
        row = storage.get_instance(str(instance_id), self.settings.db_path)
        return None if row is None else self._view_from_row(row)

    def require(self, instance_id: str) -> InstanceRecord:
        """取内存记录；不存在抛 404 not_found（REST 语义）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            raise not_found(f"实例不存在：{instance_id}")
        return record

    def require_runtime(self, instance_id: str) -> InstanceRuntime:
        """取 ready 实例的运行时；非 ready 抛 instance_not_ready，终态抛 instance_gone。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                raise not_found(f"实例不存在：{instance_id}")
            raise instance_gone(message=f"实例已是终态（{row.get('status')}）")
        if record.status.is_terminal:
            raise instance_gone(
                message=f"实例已关闭（{record.status.value}）",
                data={"instance_id": record.instance_id, "status": record.status.value},
            )
        if record.status is not InstanceState.READY or record.session is None:
            raise instance_not_ready(
                data={"instance_id": record.instance_id, "status": record.status.value}
            )
        return self._runtime(record)

    def list(
        self,
        *,
        statuses: Sequence[str] | None = None,
        mode: str | None = None,
        device_id: str | None = None,
        tag: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """列表（DB 为准 + 内存补充统计）：返回 (视图列表, next_cursor)。"""
        rows = storage.list_instances(
            statuses=statuses,
            mode=mode,
            device_id=device_id,
            tag=tag,
            limit=limit,
            cursor=cursor,
            db_path=self.settings.db_path,
        )
        items = []
        for row in rows:
            record = self._records.get(str(row["instance_id"]))
            items.append(self._view(record) if record is not None else self._view_from_row(row))
        next_cursor = str(rows[-1]["created_at"]) if len(rows) >= int(limit) else None
        return items, next_cursor

    def list_actions(self, instance_id: str, *, limit: int = DEFAULT_ACTION_LIMIT) -> list[dict[str, Any]]:
        """动作历史（§5.1 GET /actions：最近 200 条）。"""
        self.require(instance_id)
        return storage.list_instance_actions(
            str(instance_id), limit=limit, db_path=self.settings.db_path
        )

    def summary(self) -> dict[str, Any]:
        """实例总览（/healthz 与 /capabilities 使用）。"""
        by_status = {state.value: 0 for state in INSTANCE_ORDER}
        for record in self._records.values():
            by_status[record.status.value] = by_status.get(record.status.value, 0) + 1
        active = sum(by_status[state.value] for state in ACTIVE_INSTANCE_STATES)
        relay = self._relay
        return {
            "active": active,
            "total": len(self._records),
            "max_instances": self.settings.max_instances,
            "token_limit": self.settings.instance_token_limit,
            "by_status": by_status,
            "relay_available": bool(relay is not None and getattr(relay, "available", False)),
            "cdp_protocol": "1.3",
        }

    # ------------------------------------------------------------------ 创建
    async def create(
        self,
        payload: InstanceCreateRequest,
        *,
        owner: InstanceOwner | None = None,
        request_id: str | None = None,
        client_ip: str | None = None,
        idempotency_key: str | None = None,
        wait: float = 0.0,
        base_url: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """创建实例：返回 (视图或 dry_run 计划, replayed)。

        流程：幂等命中 -> 配额 -> 设备解析 -> dry_run 短路 -> 设备锁 -> 登记 ->
        签发票据 -> 后台启动（`wait>0` 时等到 ready/failed 或超时）。

        `base_url` 用于在创建响应里拼绝对的 CDP ws/discovery 地址（与 §5.2 响应一致）。
        """
        owner = owner or InstanceOwner()
        request_digest = _request_digest(payload)
        replayed_id = self._lookup_idempotency(idempotency_key, request_digest)
        if replayed_id is not None:
            record = self._records.get(replayed_id)
            if record is not None:
                return (
                    self._view(record, base_url=base_url, include_ticket=True),
                    True,
                )
            row = storage.get_instance(replayed_id, self.settings.db_path)
            if row is not None:
                return self._view_from_row(row), True

        self._assert_quota(owner)
        device = self._launcher.resolve_device(
            payload.device.mode,
            payload.device.id,
            android_ratio=payload.device.android_ratio,
            seed=payload.device.seed,
        )
        if payload.dry_run:
            plan = self._build_plan("ins_dryrun", device, payload, create_profile=False)
            return self._dry_run_view(plan), False

        # 同设备并发 1（§4.1 FR-1.14）；persist 资料目录永久互斥（FR-1.9），
        # ephemeral 可在 KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE=1 时共享
        #（需求文档 §13.2 Q2 的默认建议：默认单设备 1 实例）。
        holders = self._device_locks.get(device.device_id) or set()
        shared_ephemeral = bool(self.settings.instance_allow_shared_device) and (
            payload.browser.profile != "persist"
        )
        if holders and not shared_ephemeral:
            raise instance_conflict(
                message="该设备已被其他实例占用",
                data={
                    "device_id": device.device_id,
                    "instance_id": min(holders),
                    "mode": device.mode,
                    "profile": payload.browser.profile,
                },
            )
        if payload.proxy.test_connectivity:
            await self._launcher.check_proxy(payload.proxy.endpoint)

        instance_id = f"{INSTANCE_ID_PREFIX}{uuid4().hex[:10]}"
        plan = self._build_plan(instance_id, device, payload)
        now = self._clock()
        idle_seconds = (
            self.settings.instance_idle_seconds
            if payload.idle_timeout_seconds is None
            else int(payload.idle_timeout_seconds)
        )
        record = InstanceRecord(
            instance_id=instance_id,
            mode=device.mode,
            device=device.summary(),
            device_id=device.device_id,
            device_digest=device.digest,
            headless=plan.headless,
            profile_mode=plan.profile_mode,
            profile_key=plan.profile_key,
            overlay=payload.overlay.model_dump(),
            cdp_mode=payload.cdp.mode,
            cdp_role=payload.cdp.role,
            ticket_ttl_seconds=int(payload.cdp.ticket_ttl_seconds),
            owner_token_id=owner.token_id,
            created_ts=now,
            expires_ts=now + int(payload.ttl_seconds),
            idle_seconds=idle_seconds,
            ttl_seconds=int(payload.ttl_seconds),
            last_active_ts=now,
            tags=dict(payload.tags),
            plan=plan,
            client_ip=client_ip,
            request_id=request_id,
        )
        self._records[instance_id] = record
        self._device_locks.setdefault(device.device_id, set()).add(instance_id)
        self._events[instance_id] = deque(maxlen=EVENT_LOG_LIMIT)
        try:
            storage.insert_instance(self._row_of(record), db_path=self.settings.db_path)
        except Exception as exc:  # 落库失败必须回滚内存登记
            self._records.pop(instance_id, None)
            self._release_device_lock(device.device_id, instance_id)
            self._events.pop(instance_id, None)
            raise ApiError(
                ErrCode.INTERNAL_ERROR,
                f"登记实例失败：{type(exc).__name__}",
                retriable=True,
            ) from exc

        self._remember_idempotency(idempotency_key, request_digest, instance_id)
        # §4.1 FR-1.3：ready 的定义包含「票据已签发」，创建时就发出去，
        # 这样 202 响应与 GET /cdp 拿到的是同一张票（关闭实例即吊销）。
        # direct 调试模式例外：直连 Chrome 调试端口不走 SCOPE 鉴权，不签票据。
        if payload.cdp.mode != "direct":
            record.ticket_ttl_seconds = int(payload.cdp.ticket_ttl_seconds)
            self._issue_ticket_record(record, ttl_seconds=payload.cdp.ticket_ttl_seconds)
        self._emit_status(record, reason="created")
        self._launch_tasks[instance_id] = asyncio.create_task(
            self._launch(record), name=f"instance-launch-{instance_id}"
        )
        self._prune_terminal()
        if wait and wait > 0:
            await self.wait_ready(instance_id, timeout=float(wait))
        logger.info(
            "实例已登记: instance_id={} mode={} device={} profile={} headless={} request_id={}",
            instance_id,
            device.mode,
            device.device_id,
            plan.profile_mode,
            plan.headless,
            request_id,
        )
        return self._view(record, base_url=base_url, include_ticket=True), False

    def plan_only(
        self, payload: InstanceCreateRequest, *, owner: InstanceOwner | None = None
    ) -> dict[str, Any]:
        """dry_run：只解析设备并返回启动计划（不启动 Chrome、不占配额）。"""
        del owner
        device = self._launcher.resolve_device(
            payload.device.mode,
            payload.device.id,
            android_ratio=payload.device.android_ratio,
            seed=payload.device.seed,
        )
        return self._dry_run_view(self._build_plan("ins_dryrun", device, payload))

    async def wait_ready(self, instance_id: str, *, timeout: float | None = None) -> None:
        """等待实例离开 preparing（ready/failed 都算“有结论”）；超时静默返回。"""
        record = self._records.get(str(instance_id))
        if record is None:
            return
        if record.status is not InstanceState.PREPARING:
            return
        try:
            await asyncio.wait_for(record.ready_event.wait(), timeout=timeout)
        except TimeoutError:
            return

    # ------------------------------------------------------------------ 启动/失败
    async def _launch(self, record: InstanceRecord) -> None:
        """后台启动协程：成功转 ready，失败转 failed（不自动复活）。"""
        plan = record.plan
        if plan is None:  # pragma: no cover - 防御：create 一定给了 plan
            await self._fail(
                record,
                ApiError(ErrCode.INTERNAL_ERROR, "实例启动计划缺失", retriable=False),
            )
            return
        try:
            session = await self._launcher.launch(plan)
        except asyncio.CancelledError:
            raise
        except ApiError as exc:
            await self._fail(record, exc)
            return
        except Exception as exc:  # noqa: BLE001
            await self._fail(
                record,
                ApiError(
                    ErrCode.BROWSER_LAUNCH_FAILED,
                    f"浏览器启动失败：{type(exc).__name__}: {exc}",
                    retriable=True,
                ),
            )
            return
        if self._stopping or record.status is not InstanceState.PREPARING:
            # 关闭/回收已经介入（closing 或终态）：本次启动结果直接丢弃，不覆盖状态机
            await session.close()
            return
        record.session = session
        record.pid = session.pid
        self._transition(record, InstanceState.READY, reason="ready")
        record.ready_ts = self._clock()
        record.last_active_ts = record.ready_ts
        record.ready_event.set()
        await self._notify_relay_ready(record)

    async def _fail(
        self, record: InstanceRecord, error: ApiError, *, reason: str | None = None
    ) -> None:
        """启动/运行失败：转 failed，记录 failure，通知订阅者并释放资源。

        `reason` 是事件与 `close_reason` 里的人类可读原因（默认用 err_code）：
        启动失败 → `browser_launch_failed`；运行期浏览器崩溃 → `browser_crashed`
        （需求文档 §4.1 FR-1.12 / AC-9）。幂等：已是终态直接返回，避免
        「崩溃检测 + relay 钩子」双通道重复推进状态机。
        """
        if record.status.is_terminal:
            return
        resolved_reason = reason or error.code.value
        record.failure = {
            "err_code": error.code.value,
            "message": error.message,
            "hint": error.hint,
        }
        self._transition(record, InstanceState.FAILED, reason=resolved_reason)
        record.closed_ts = self._clock()
        record.ready_event.set()
        # 运行期崩溃也要把 session 收干净（Chrome 已死，driver.close 可能超时/报错）
        session = record.session
        record.session = None
        if session is not None:
            try:
                await asyncio.wait_for(session.close(), timeout=10.0)
            except Exception as exc:  # noqa: BLE001 - 收尾失败不影响 failed 判定
                logger.info(
                    "失败实例的浏览器收尾失败: instance_id={} {}",
                    record.instance_id,
                    type(exc).__name__,
                )
        self._emit_closed(record, reason=resolved_reason, err_code=error.code.value)
        await self._release(record)
        logger.warning(
            "实例进入 failed: instance_id={} reason={} err_code={} message={}",
            record.instance_id,
            resolved_reason,
            error.code.value,
            error.message,
        )

    async def on_browser_lost(
        self, instance_id: str, *, reason: str = "browser_crashed"
    ) -> None:
        """relay 上报「浏览器已断」：只推进 READY 实例（§4.1 FR-1.12 / AC-9）。

        调用方是 relay 的 `report_browser_lost()`（Chrome 退出 / 渲染进程崩溃 /
        被 kill -9 都会让客户端与观测连接的上游 ws 断开）。约定：

        - **只处理活动记录**：记录不存在、PREPARING、CLOSING、已终态一律直接返回，
          避免和 `close_instance` / TTL 回收 / `on_instance_closing` 抢状态机
          （防误判：主动关闭的实例不会被 relay 的一次断连改写成 failed）；
        - **幂等**：`_fail` 内部再判一次终态，relay 重复上报不会重复 emit；
        - **错误码不新增**：err_code 复用既有 `browser_launch_failed`（21 项冻结），
          事件的 `reason` 用 `browser_crashed`，`failure.message` 说明浏览器进程已退出。
        """
        record = self._records.get(str(instance_id or ""))
        if record is None or record.status is not InstanceState.READY:
            return
        await self._fail(
            record,
            ApiError(
                ErrCode.BROWSER_LAUNCH_FAILED,
                "浏览器进程已退出（CDP 连接断开）",
                hint="实例不可复活，请重新 POST /api/v1/instances 创建",
                retriable=True,
            ),
            reason=reason or "browser_crashed",
        )

    # ------------------------------------------------------------------ 关闭/回收
    async def close_instance(
        self, instance_id: str, *, force: bool = False, reason: str = "client_request"
    ) -> dict[str, Any]:
        """释放实例（幂等）：优雅关闭转 closed；已终态直接回视图。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                raise not_found(f"实例不存在：{instance_id}")
            return self._view_from_row(row)
        if record.status.is_terminal:
            return self._view(record)
        await self._terminate(
            record, InstanceState.CLOSED, reason=reason, force=bool(force)
        )
        return self._view(record)

    async def _terminate(
        self,
        record: InstanceRecord,
        final_state: InstanceState,
        *,
        reason: str,
        force: bool = False,
    ) -> None:
        """关闭流程：closing -> 释放 session/资料目录 -> 终态 + closed 事件。"""
        async with record.state_lock:
            if record.status.is_terminal:
                return
            if record.status is InstanceState.READY or record.status is InstanceState.PREPARING:
                self._transition(record, InstanceState.CLOSING, reason=reason)
            task = self._launch_tasks.get(record.instance_id)
            if task is not None and not task.done():
                if force:
                    task.cancel()
                else:
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
                    except (TimeoutError, asyncio.CancelledError):
                        task.cancel()
            self._launch_tasks.pop(record.instance_id, None)
            session = record.session
            record.session = None
            if session is not None:
                try:
                    await asyncio.wait_for(session.close(), timeout=10.0)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "关闭实例浏览器超时/失败: instance_id={} {}",
                        record.instance_id,
                        type(exc).__name__,
                    )
            record.closed_ts = self._clock()
            record.close_reason = reason
            self._transition(record, final_state, reason=reason)
            record.ready_event.set()
            self._emit_closed(record, reason=reason)
            await self._release(record)
            logger.info(
                "实例已关闭: instance_id={} status={} reason={} force={}",
                record.instance_id,
                final_state.value,
                reason,
                force,
            )

    async def reap_once(self, *, now: float | None = None) -> list[str]:
        """推进一轮回收（TTL / 空闲 / 租约过期 / 动作清理）；返回被回收的实例 id。"""
        timestamp = self._clock() if now is None else float(now)
        reclaimed: list[str] = []
        for record in list(self._records.values()):
            if record.status not in ACTIVE_INSTANCE_STATES:
                continue
            if (
                record.status is InstanceState.READY
                and record.pid
                and record.session is not None
                and not self._pid_check(record.pid)
            ):
                # §4.1 FR-1.12 / AC-9：Chrome 崩溃（kill -9）→ 一个回收周期内转
                # failed、CDP 关闭、事件带原因。1s 周期满足「2s 内」的验收口径；
                # relay 已经上报过时 on_browser_lost 幂等返回，不会重复 emit。
                logger.info(
                    "实例浏览器进程已消失，转 failed: instance_id={} pid={}",
                    record.instance_id,
                    record.pid,
                )
                await self.on_browser_lost(record.instance_id, reason="browser_crashed")
                if record.status.is_terminal:
                    reclaimed.append(record.instance_id)
                continue
            if timestamp >= record.expires_ts:
                await self._terminate(
                    record, InstanceState.EXPIRED, reason="ttl_expired"
                )
                reclaimed.append(record.instance_id)
                continue
            if (
                record.idle_seconds > 0
                and record.status is InstanceState.READY
                and timestamp - record.last_active_ts >= record.idle_seconds
            ):
                await self._terminate(
                    record, InstanceState.EXPIRED, reason="idle_timeout"
                )
                reclaimed.append(record.instance_id)
        for instance_id, lease in list(self._leases.items()):
            if lease.expires_ts <= timestamp:
                self._leases.pop(instance_id, None)
                logger.info("controller 租约过期: instance_id={}", instance_id)
        await self._purge_actions(timestamp)
        return reclaimed

    async def _reaper_loop(self) -> None:
        """后台回收协程（1s 一轮；单 worker，开销可忽略）。"""
        while not self._stopping:
            try:
                await asyncio.sleep(self._reaper_interval)
                await self.reap_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("实例回收循环异常: {}: {}", type(exc).__name__, exc)

    async def _purge_actions(self, now: float) -> None:
        """动作表保留 7 天（§6）；每小时最多清理一次。"""
        if now - self._last_action_purge_ts < 3600:
            return
        self._last_action_purge_ts = now
        cutoff = datetime.fromtimestamp(now - 7 * 24 * 3600).astimezone().isoformat(
            timespec="seconds"
        )
        try:
            removed = storage.purge_instance_actions(
                before=cutoff, db_path=self.settings.db_path
            )
            if removed:
                logger.info("清理过期实例动作 {} 条", removed)
        except Exception as exc:  # noqa: BLE001
            logger.warning("清理过期实例动作失败: {}（{}）", type(exc).__name__, exc)

    async def _release(self, record: InstanceRecord) -> None:
        """释放实例占用的进程内资源：设备锁、租约、客户端、票据、relay 回调。"""
        self._release_device_lock(record.device_id, record.instance_id)
        self._leases.pop(record.instance_id, None)
        record.ticket_plain = None
        record.ticket_expires_ts = self._clock()
        try:
            for row in storage.list_instance_clients(
                record.instance_id, active_only=True, db_path=self.settings.db_path
            ):
                storage.close_instance_client(
                    instance_id=record.instance_id,
                    client_id=str(row.get("client_id")),
                    db_path=self.settings.db_path,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭实例客户端记录失败: {}（{}）", record.instance_id, exc)
        relay = self._relay
        hook = getattr(relay, "on_instance_closing", None) if relay is not None else None
        if hook is not None:
            try:
                result = hook(record.instance_id)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                logger.info("relay.on_instance_closing 失败: {}", type(exc).__name__)

    # ------------------------------------------------------------------ 续命/配额
    def keepalive(self, instance_id: str) -> dict[str, Any]:
        """重置空闲计时（不延长 ttl_seconds 硬上限，§4.1 FR-1.7）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                raise not_found(f"实例不存在：{instance_id}")
            raise instance_gone(message=f"实例已关闭（{row.get('status')}）")
        if record.status.is_terminal:
            raise instance_gone(message=f"实例已关闭（{record.status.value}）")
        self.touch(record.instance_id)
        return self._view(record)

    def touch(self, instance_id: str) -> None:
        """刷新 last_active_at（节流落库，避免每条 CDP 消息都写 SQLite）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None or record.status.is_terminal:
            return
        now = self._clock()
        record.last_active_ts = now
        if now - record.last_touch_persist_ts >= 2.0:
            record.last_touch_persist_ts = now
            self._persist(record, ["last_active_at"])

    def _release_device_lock(self, device_id: str, instance_id: str) -> None:
        """释放设备锁（同设备允许共享时只摘掉自己那一条）。"""
        holders = self._device_locks.get(device_id)
        if not holders:
            return
        holders.discard(instance_id)
        if not holders:
            self._device_locks.pop(device_id, None)

    def _assert_quota(self, owner: InstanceOwner) -> None:
        """全局 / 单 token 配额检查（§4.1 FR-1.14）。"""
        active = [r for r in self._records.values() if r.status.is_active]
        if len(active) >= self.settings.max_instances:
            raise instance_limit_reached(
                message=f"实例数已达全局上限 {self.settings.max_instances}",
                retry_after=1.0,
                data={
                    "scope": "global",
                    "active": len(active),
                    "max_instances": self.settings.max_instances,
                },
            )
        if owner.token_id:
            owned = [r for r in active if r.owner_token_id == owner.token_id]
            if len(owned) >= self.settings.instance_token_limit:
                raise instance_limit_reached(
                    message=(
                        "该 token 的实例数已达上限 "
                        f"{self.settings.instance_token_limit}"
                    ),
                    retry_after=1.0,
                    data={
                        "scope": "token",
                        "active": len(owned),
                        "token_limit": self.settings.instance_token_limit,
                    },
                )

    # ------------------------------------------------------------------ 票据
    def issue_ticket(
        self,
        instance_id: str,
        *,
        ttl_seconds: int | None = None,
        rotate: bool = False,
    ) -> str:
        """签发（或复用）实例票据；返回明文（只在本次响应里出现）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                raise not_found(f"实例不存在：{instance_id}")
            raise instance_gone(message=f"实例已关闭（{row.get('status')}）")
        if record.status.is_terminal:
            raise instance_gone(message=f"实例已关闭（{record.status.value}）")
        if record.status is not InstanceState.READY:
            raise instance_not_ready(
                data={"instance_id": record.instance_id, "status": record.status.value}
            )
        if rotate:
            record.ticket_plain = None
            record.ticket_expires_ts = 0.0
        return self._issue_ticket_record(record, ttl_seconds=ttl_seconds)

    def _issue_ticket_record(
        self, record: InstanceRecord, *, ttl_seconds: int | None = None
    ) -> str:
        """给记录签发（或复用）票据：只写内存 + 落 hash，不校验状态。

        创建流程在 preparing 阶段就把票据发出去（ready 后立即可用），
        因此这里不要求 status=ready；可用性由 `verify_ticket` 的 ready 判定把关。
        """
        now = self._clock()
        if record.ticket_plain and now < record.ticket_expires_ts:
            return record.ticket_plain
        ttl = int(ttl_seconds or record.ticket_ttl_seconds)
        ttl = max(30, min(ttl, MAX_INSTANCE_TICKET_TTL_SECONDS))
        ticket = f"{TICKET_PREFIX}{secrets.token_urlsafe(TICKET_BYTES)}"
        record.ticket_plain = ticket
        record.ticket_hash = _hash_ticket(ticket)
        record.ticket_expires_ts = now + ttl
        self._persist(
            record,
            ["ticket_hash", "ticket_expires_at"],
            extra={"ticket_expires_at": self._rfc(record.ticket_expires_ts)},
        )
        logger.info(
            "实例票据已签发: instance_id={} ttl={}s ticket_hash={}…",
            record.instance_id,
            ttl,
            record.ticket_hash[:12],
        )
        return ticket

    def verify_ticket(self, instance_id: str, ticket: str | None) -> bool:
        """校验票据：实例必须 ready、未过期、hash 常量时间比较（§4.6 FR-6.9）。"""
        if not ticket:
            return False
        record = self._records.get(str(instance_id or ""))
        if record is None or record.status is not InstanceState.READY:
            return False
        if not record.ticket_hash or not record.ticket_plain:
            return False
        if self._clock() >= record.ticket_expires_ts:
            return False
        expected = _hash_ticket(str(ticket))
        return hmac.compare_digest(expected, record.ticket_hash)

    def cdp_metadata(
        self,
        instance_id: str,
        *,
        base_url: str,
        rotate: bool = False,
        role: str | None = None,
    ) -> dict[str, Any]:
        """CDP 元数据（§5.1 GET /cdp）：ws/http/discovery 地址 + 票据有效期。"""
        record = self.require(instance_id)
        if record.status.is_terminal:
            raise instance_gone(message=f"实例已关闭（{record.status.value}）")
        resolved_role = str(role or record.cdp_role or "controller")
        if record.cdp_mode == "direct":
            if self._direct_endpoint(record) is None:
                # 请求了 direct 但拿不到回环端点：明确失败，提示改用 relay，
                # 绝不悄悄返回 relay 地址让调用方以为 direct 生效（§4.2 FR-2.3）
                raise instance_not_ready(
                    message="direct 调试端点不可用：实例没有可用的回环调试端口",
                    hint=(
                        "请改用 cdp.mode=relay（经 SCOPE 中转，带策略/审计/观察台），"
                        "或确认 Chrome 调试端口绑定在 127.0.0.1/localhost/::1"
                    ),
                    data={"instance_id": record.instance_id, "cdp_mode": "direct"},
                )
            # direct 调试模式不签票据：直连端点不走 SCOPE 鉴权，
            # 票据只会出现在无用字段里（还会把 hash 写进库）
            return self._cdp_block(
                record, base_url=base_url, ticket=None, role=resolved_role
            )
        ticket = self.issue_ticket(record.instance_id, rotate=rotate)
        return self._cdp_block(record, base_url=base_url, ticket=ticket, role=resolved_role)

    # ------------------------------------------------------------------ relay 接入
    @property
    def relay(self) -> Any | None:
        """当前 relay（None 表示尚未交付/未就绪）。"""
        return self._relay

    def attach_relay(self, relay: Any | None) -> None:
        """挂载 relay（测试或 cdp-engineer 的模块可直接注入）。"""
        self._relay = relay
        logger.info(
            "实例 relay 已挂载: {} available={}",
            type(relay).__name__ if relay is not None else "None",
            bool(relay is not None and getattr(relay, "available", False)),
        )

    def _load_relay(self) -> Any | None:
        """尝试加载 `api_service.instances.cdp_relay.build_relay(manager)`（缺失时返回 None）。"""
        try:
            module = importlib.import_module(RELAY_MODULE_NAME)
        except ImportError:
            logger.info("CDP relay 模块尚未交付（{}），实例 CDP 连接将返回 instance_not_ready", RELAY_MODULE_NAME)
            return None
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载 CDP relay 模块失败: {}（{}）", type(exc).__name__, exc)
            return None
        factory = getattr(module, RELAY_FACTORY_NAME, None)
        if not callable(factory):
            logger.warning("CDP relay 模块缺少 {}，忽略", RELAY_FACTORY_NAME)
            return None
        try:
            relay = factory(self)
        except Exception as exc:  # noqa: BLE001
            logger.warning("构建 CDP relay 失败: {}（{}）", type(exc).__name__, exc)
            return None
        return relay

    async def _notify_relay_ready(self, record: InstanceRecord) -> None:
        """通知 relay 实例已就绪（best-effort；relay 可据此建立内部 CDP 连接）。"""
        relay = self._relay
        hook = getattr(relay, "on_instance_ready", None) if relay is not None else None
        if hook is None or record.session is None:
            return
        try:
            result = hook(self._runtime(record))
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001
            logger.info("relay.on_instance_ready 失败: {}", type(exc).__name__)

    # ------------------------------------------------------------------ CDP WS 入口
    async def proxy_cdp(
        self,
        websocket: Any,
        instance_id: str,
        ticket: str | None = None,
        role: str | None = None,
    ) -> None:
        """`WS /api/v1/instances/{id}/cdp/ws` 的唯一入口（路由只负责参数透传）。

        校验顺序（与 §5.8 错误码对齐）：实例存在 -> 活动态 -> 票据/角色 ->
        controller 租约 -> relay 是否就绪 -> 交给 relay.handle_cdp。
        """
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                await self._deny_ws(websocket, 404, ErrCode.NOT_FOUND, "实例不存在")
                return
            await self._deny_ws(
                websocket,
                410,
                ErrCode.INSTANCE_GONE,
                f"实例已关闭（{row.get('status')}）",
                data={"instance_id": instance_id, "status": row.get("status")},
            )
            return
        if record.status.is_terminal:
            await self._deny_ws(
                websocket,
                410,
                ErrCode.INSTANCE_GONE,
                f"实例已关闭（{record.status.value}）",
                data={"instance_id": record.instance_id, "status": record.status.value},
            )
            return
        if record.status is not InstanceState.READY or record.session is None:
            await self._deny_ws(
                websocket,
                409,
                ErrCode.INSTANCE_NOT_READY,
                "实例尚未就绪，CDP 连接被驳回",
                data={"instance_id": record.instance_id, "status": record.status.value},
            )
            return

        resolved_role = str(role or record.cdp_role or "controller").strip().lower()
        if resolved_role not in {"controller", "observer"}:
            await self._deny_ws(
                websocket,
                401,
                ErrCode.CDP_UNAUTHORIZED,
                f"role 不合法：{role!r}",
                data={"allowed_roles": ["controller", "observer"]},
            )
            return

        try:
            principal = self._authenticate_ws(websocket, record, ticket)
        except ApiError as exc:
            await self._deny_ws(
                websocket,
                exc.http_status,
                exc.code,
                exc.message,
                hint=exc.hint,
                data=exc.data,
            )
            return

        relay = self._relay
        client_id = f"cli_{uuid4().hex[:10]}"
        runtime = self._runtime(record)
        try:
            self.register_client(
                record.instance_id,
                client_id,
                resolved_role,
                remote_addr=_ws_remote_addr(websocket),
                user_agent=_ws_user_agent(websocket),
            )
        except ApiError as exc:
            await self._deny_ws(
                websocket,
                exc.http_status,
                exc.code,
                exc.message,
                hint=exc.hint,
                data=exc.data,
            )
            return
        if relay is None or not getattr(relay, "available", False):
            self.unregister_client(record.instance_id, client_id)
            await self._deny_ws(
                websocket,
                503,
                ErrCode.INSTANCE_NOT_READY,
                "CDP 中转通道尚未就绪",
                hint="relay 未加载（api_service.instances.cdp_relay 未交付），请稍后重试",
                data={"instance_id": record.instance_id, "relay_available": False},
            )
            return
        if resolved_role == "controller":
            try:
                self.acquire_lease(record.instance_id, client_id)
            except ApiError as exc:
                self.unregister_client(record.instance_id, client_id)
                await self._deny_ws(
                    websocket,
                    exc.http_status,
                    exc.code,
                    exc.message,
                    hint=exc.hint,
                    data=exc.data,
                )
                return
        self.touch(record.instance_id)
        # 握手在这里完成：拒绝路径（401/409/503）用 send_denial_response 回 HTTP 状态，
        # 通过之后才 accept；relay 拿到的就是已接受的连接，只负责 CDP 帧。
        accept = getattr(websocket, "accept", None)
        if accept is not None:
            try:
                await accept()
            except Exception as exc:  # noqa: BLE001 - 握手失败：退租并放弃本次连接
                logger.info(
                    "CDP WS 握手失败: instance_id={} {}",
                    record.instance_id,
                    type(exc).__name__,
                )
                self.release_lease(record.instance_id, client_id)
                self.unregister_client(record.instance_id, client_id)
                return
        binding = RelayBinding(
            manager=self,
            websocket=websocket,
            instance_id=record.instance_id,
            client_id=client_id,
            role=resolved_role,
            runtime=runtime,
            principal=dict(principal),
        )
        try:
            await relay.handle_cdp(binding)
        finally:
            self.release_lease(record.instance_id, client_id)
            self.unregister_client(record.instance_id, client_id)

    async def _deny_ws(
        self,
        websocket: Any,
        http_status: int,
        code: ErrCode,
        message: str,
        *,
        hint: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        """拒绝 WS 握手：优先回 HTTP 状态 + 统一信封，做不到时用 1008 关闭。"""
        body = {
            "code": int(http_status),
            "message": message,
            "err_code": code.value,
            "data": {"hint": hint, "retriable": code in {ErrCode.INSTANCE_NOT_READY, ErrCode.INSTANCE_LEASE_HELD}, **dict(data or {})},
            "request_id": None,
        }
        send_denial = getattr(websocket, "send_denial_response", None)
        if send_denial is not None:
            try:
                from starlette.responses import JSONResponse

                await send_denial(JSONResponse(body, status_code=int(http_status)))
                return
            except Exception as exc:  # noqa: BLE001
                logger.info("WS denial 响应发送失败，降级为 close: {}", type(exc).__name__)
        close = getattr(websocket, "close", None)
        if close is not None:
            try:
                await close(code=1008, reason=code.value)
            except Exception as exc:  # noqa: BLE001 - 连接已断时忽略
                logger.debug("WS 关闭失败（连接可能已断）: {}", type(exc).__name__)

    def _authenticate_ws(
        self, websocket: Any, record: InstanceRecord, ticket: str | None
    ) -> dict[str, Any]:
        """WS 鉴权：实例票据优先，其次 API token（Header）+ instances:cdp scope。"""
        if ticket:
            if not self.verify_ticket(record.instance_id, ticket):
                raise cdp_unauthorized(message="实例票据无效或已过期")
            return {"kind": "ticket", "token_id": record.owner_token_id}
        resolver = self._token_principal_resolver
        if resolver is None:
            raise cdp_unauthorized(message="缺少实例票据（?ticket=）或 API token")
        principal = resolver(websocket)
        scopes = frozenset(principal.get("scopes") or ())
        if "instances:cdp" not in scopes and "admin" not in scopes:
            raise cdp_unauthorized(
                message="token 缺少 instances:cdp scope",
                data={"required_scopes": ["instances:cdp"]},
            )
        return dict(principal)

    # ------------------------------------------------------------------ 客户端与租约
    def register_client(
        self,
        instance_id: str,
        client_id: str,
        role: str,
        *,
        remote_addr: str | None = None,
        user_agent: str | None = None,
    ) -> dict[str, Any]:
        """登记 CDP 客户端（超过连接上限抛 429 instance_limit_reached）。"""
        active = storage.list_instance_clients(
            instance_id, active_only=True, db_path=self.settings.db_path
        )
        if len(active) >= self.settings.instance_max_connections:
            raise instance_limit_reached(
                message=f"该实例连接数已达上限 {self.settings.instance_max_connections}",
                data={
                    "scope": "instance_connections",
                    "active": len(active),
                    "max_connections": self.settings.instance_max_connections,
                },
            )
        storage.append_instance_client(
            instance_id=instance_id,
            client_id=client_id,
            role=role,
            remote_addr=remote_addr,
            user_agent=user_agent,
            db_path=self.settings.db_path,
        )
        logger.info(
            "CDP 客户端已连接: instance_id={} client_id={} role={}",
            instance_id,
            client_id,
            role,
        )
        return {"client_id": client_id, "role": role, "connected_at": self._now_rfc()}

    def unregister_client(self, instance_id: str, client_id: str) -> None:
        """登记 CDP 客户端断开（行保留，只写 disconnected_at）。"""
        try:
            storage.close_instance_client(
                instance_id=instance_id,
                client_id=client_id,
                db_path=self.settings.db_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.info("记录 CDP 客户端断开失败: {}（{}）", client_id, type(exc).__name__)
        self.release_lease(instance_id, client_id)

    def clients(self, instance_id: str) -> list[dict[str, Any]]:
        """实例的在线 CDP 客户端（详情 clients 字段）。"""
        try:
            return storage.list_instance_clients(
                instance_id, active_only=True, db_path=self.settings.db_path
            )
        except Exception:  # noqa: BLE001
            return []

    def acquire_lease(self, instance_id: str, client_id: str) -> None:
        """申请 controller 租约（同实例已有他人持有时 409 instance_lease_held）。"""
        now = self._clock()
        lease = self._leases.get(instance_id)
        if lease is not None and lease.client_id != client_id and lease.expires_ts > now:
            raise instance_lease_held(
                data={
                    "instance_id": instance_id,
                    "holder": lease.client_id,
                    "lease_expires_at": self._rfc(lease.expires_ts),
                }
            )
        self._leases[instance_id] = _Lease(
            client_id=client_id,
            expires_ts=now + float(self.settings.instance_lease_seconds),
        )

    def renew_lease(self, instance_id: str, client_id: str) -> None:
        """续租（输入或心跳触发；非持有者调用无效）。"""
        lease = self._leases.get(instance_id)
        if lease is None or lease.client_id != client_id:
            return
        lease.expires_ts = self._clock() + float(self.settings.instance_lease_seconds)

    def release_lease(self, instance_id: str, client_id: str) -> None:
        """释放租约（只释放自己持有的）。"""
        lease = self._leases.get(instance_id)
        if lease is not None and lease.client_id == client_id:
            self._leases.pop(instance_id, None)

    def lease_holder(self, instance_id: str) -> str | None:
        """当前 controller 的 client_id（没有或已过期返回 None）。"""
        lease = self._leases.get(instance_id)
        if lease is None or lease.expires_ts <= self._clock():
            return None
        return lease.client_id

    def lease_info(self, instance_id: str) -> dict[str, Any] | None:
        """租约详情（client_id + RFC3339 到期时间）；没有租约返回 None。"""
        lease = self._leases.get(instance_id)
        if lease is None:
            return None
        return {
            "client_id": lease.client_id,
            "expires_at": self._rfc(lease.expires_ts),
            "expired": lease.expires_ts <= self._clock(),
        }

    def direct_endpoint(self, instance_id: str) -> dict[str, Any] | None:
        """实例的 direct 回环端点（供 /cdp/json/version|list 透传真实端点）。

        非 direct 实例、实例未就绪、端点非回环时返回 None（调用方走 relay 形状）。
        """
        record = self._records.get(str(instance_id or ""))
        if record is None or record.cdp_mode != "direct":
            return None
        return self._direct_endpoint(record)

    def set_browser_version(self, instance_id: str, version: str | None) -> None:
        """relay 上报真实 Chrome 版本（发现端点 /json/version 用它，缺省用兜底常量）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            return
        record.browser_version = None if version is None else str(version)[:64]

    def browser_version(self, instance_id: str) -> str | None:
        """已上报的 Chrome 版本（没有返回 None）。"""
        record = self._records.get(str(instance_id or ""))
        return None if record is None else record.browser_version

    # ------------------------------------------------------------------ 事件
    def subscribe(self, instance_id: str) -> InstanceSubscription:
        """订阅实例事件（SSE 与测试用）；队列满时丢弃最旧的非帧事件。"""
        subscription = InstanceSubscription(instance_id, self)
        self._subscribers.setdefault(instance_id, set()).add(subscription.queue)
        return subscription

    def _unsubscribe(self, instance_id: str, queue: asyncio.Queue[InstanceEvent]) -> None:
        subscribers = self._subscribers.get(instance_id)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(instance_id, None)

    def events_since(self, instance_id: str, since_seq: int = 0) -> list[InstanceEvent]:
        """回放 seq > since_seq 的事件（帧不补发）。"""
        log = self._events.get(str(instance_id or ""))
        if not log:
            return []
        return [event for event in log if event.seq > int(since_seq)]

    def _emit(self, event: InstanceEvent) -> None:
        """推事件给所有订阅者；帧走「丢旧留新」，其余事件队列满时丢最旧。"""
        if event.type != EVENT_FRAME:
            log = self._events.setdefault(event.instance_id, deque(maxlen=EVENT_LOG_LIMIT))
            log.append(event)
        for queue in list(self._subscribers.get(event.instance_id, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover - 并发安全兜底
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover
                pass

    def _emit_status(self, record: InstanceRecord, *, reason: str | None = None) -> None:
        """推一条 instance.status（带 seq，支持 Last-Event-ID 续传）。"""
        seq = record.seq
        record.seq = seq + 1
        data: dict[str, Any] = {
            "seq": seq,
            "status": record.status.value,
            "at": self._now_rfc(),
        }
        if reason:
            data["reason"] = reason
        self._emit(
            InstanceEvent(
                instance_id=record.instance_id,
                type=EVENT_STATUS,
                seq=seq,
                data=data,
                at=self._rfc(self._clock()) or self._now_rfc(),
            )
        )

    def _emit_closed(self, record: InstanceRecord, *, reason: str, err_code: str | None = None) -> None:
        """推一条 instance.closed（终态事件，观察台据此收尾）。"""
        seq = record.seq
        record.seq = seq + 1
        data: dict[str, Any] = {
            "seq": seq,
            "status": record.status.value,
            "reason": reason,
            "at": self._now_rfc(),
        }
        if err_code:
            data["err_code"] = err_code
        self._emit(
            InstanceEvent(
                instance_id=record.instance_id,
                type=EVENT_CLOSED,
                seq=seq,
                data=data,
                at=self._rfc(self._clock()) or self._now_rfc(),
            )
        )

    def publish_status(self, instance_id: str, status: str, **extra: Any) -> None:
        """relay 辅助状态（观察台状态徽章）；不改进程内状态机。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            return
        seq = record.seq
        record.seq = seq + 1
        data: dict[str, Any] = {"seq": seq, "status": status, "at": self._now_rfc()}
        data.update(extra)
        self._emit(
            InstanceEvent(
                instance_id=record.instance_id,
                type=EVENT_STATUS,
                seq=seq,
                data=data,
                at=self._now_rfc(),
            )
        )

    def publish_frame(self, instance_id: str, frame: Mapping[str, Any]) -> None:
        """推一帧 screencast（§5.6：instance.frame 不带 id，丢帧不补发）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            return
        record.frames += 1
        payload = dict(frame)
        payload.setdefault("seq", 0)
        payload.setdefault("at", self._now_rfc())
        self._emit(
            InstanceEvent(
                instance_id=record.instance_id,
                type=EVENT_FRAME,
                seq=0,
                data=payload,
                at=str(payload["at"]),
            )
        )

    def publish_action(self, instance_id: str, action: Mapping[str, Any]) -> dict[str, Any]:
        """记一条动作：落 instance_actions + 推 instance.action（§5.6 / §6）。"""
        record = self._records.get(str(instance_id or ""))
        if record is None:
            row = storage.get_instance(str(instance_id or ""), self.settings.db_path)
            if row is None:
                raise not_found(f"实例不存在：{instance_id}")
            raise instance_gone(message=f"实例已关闭（{row.get('status')}）")
        seq = record.seq
        record.seq = seq + 1
        payload: dict[str, Any] = {
            "seq": seq,
            "source": str(action.get("source") or "ai"),
            "kind": str(action.get("kind") or "unknown"),
            "at": self._now_rfc(),
        }
        for key in ("x", "y", "label", "target_id", "method", "digest"):
            if action.get(key) is not None:
                payload[key] = action[key]
        payload.setdefault("instance_id", record.instance_id)
        try:
            storage.append_instance_action(
                instance_id=record.instance_id,
                seq=seq,
                at=str(payload["at"]),
                source=str(payload["source"]),
                kind=str(payload["kind"]),
                x=_as_float(payload.get("x")),
                y=_as_float(payload.get("y")),
                label=None if payload.get("label") is None else str(payload["label"]),
                target_id=None
                if payload.get("target_id") is None
                else str(payload["target_id"]),
                method=None if payload.get("method") is None else str(payload["method"]),
                digest=None if payload.get("digest") is None else str(payload["digest"]),
                db_path=self.settings.db_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("写入实例动作失败: {}（{}）", record.instance_id, type(exc).__name__)
        record.actions += 1
        record.last_active_ts = self._clock()
        self._emit(
            InstanceEvent(
                instance_id=record.instance_id,
                type=EVENT_ACTION,
                seq=seq,
                data=payload,
                at=str(payload["at"]),
            )
        )
        return payload

    # ------------------------------------------------------------------ 运行时动作
    def runtime_of(self, instance_id: str) -> InstanceRuntime:
        """`require_runtime` 的别名（语义化命名，供路由与 relay 使用）。"""
        return self.require_runtime(instance_id)

    async def screenshot(
        self,
        instance_id: str,
        *,
        format: str = "png",
        quality: int | None = None,
        full_page: bool = False,
        source: str = "ai",
    ) -> dict[str, Any]:
        """截图（§5.1 POST /screenshot）：返回 base64 + 尺寸 + 设备视口。"""
        runtime = self.require_runtime(instance_id)
        resolved_format = str(format or "png").lower()
        if resolved_format not in {"png", "jpeg"}:
            raise invalid_spec(
                fields=[FieldError(field="format", message="只支持 png / jpeg")]
            )
        try:
            payload = await runtime.page.screenshot(
                type=resolved_format,
                quality=quality if resolved_format == "jpeg" else None,
                full_page=bool(full_page),
            )
        except Exception as exc:  # 驱动异常收口成稳定 err_code
            from api_service.instances import actions as actions_module

            raise actions_module.map_action_exception(exc, action="screenshot") from exc
        image = bytes(payload)
        width, height = image_size_of(image)
        self.publish_action(
            instance_id,
            {
                "source": source,
                "kind": "screenshot",
                "label": f"截图 {width}x{height}",
            },
        )
        return {
            "instance_id": instance_id,
            "format": resolved_format,
            "image_base64": base64.b64encode(image).decode("ascii"),
            "width": width,
            "height": height,
            "bytes": len(image),
            "full_page": bool(full_page),
            "device": runtime.viewport,
        }

    async def run_action(
        self,
        instance_id: str,
        payload: Mapping[str, Any],
        *,
        source: str = "ai",
        allow_private_targets: bool = False,
    ) -> dict[str, Any]:
        """语义动作（§5.5）：在实例主页面上执行并记一条 instance.action。"""
        from api_service.instances import actions as actions_module

        runtime = self.require_runtime(instance_id)
        result = await actions_module.run_semantic_action(
            runtime.page,
            payload,
            viewport=runtime.viewport,
            overlay_label=str(runtime.overlay.get("label") or "AI"),
            allow_private_targets=bool(allow_private_targets),
        )
        action = {
            "source": source,
            "kind": str(payload.get("action") or "unknown"),
            "label": result.pop("_label", payload.get("label")),
            "target_id": result.pop("_target_id", None),
            "method": result.pop("_method", None),
        }
        if result.get("x") is not None and result.get("y") is not None:
            action["x"] = result["x"]
            action["y"] = result["y"]
        published = self.publish_action(instance_id, action)
        result["action"] = action_kind(payload)
        result["instance_id"] = instance_id
        result["seq"] = published.get("seq")
        return result

    # ------------------------------------------------------------------ 内部工具
    def _runtime(self, record: InstanceRecord) -> InstanceRuntime:
        """把记录包装成 relay 用的运行时视图。"""
        if record.session is None or record.plan is None:  # pragma: no cover - 由调用方保证
            raise instance_not_ready(
                data={"instance_id": record.instance_id, "status": record.status.value}
            )
        selection = record.plan.device
        return InstanceRuntime(
            instance_id=record.instance_id,
            session=record.session,
            device=selection,
            plan=record.plan,
            overlay=dict(record.overlay),
            cdp_mode=record.cdp_mode,
            headless=record.headless,
        )

    def _build_plan(
        self,
        instance_id: str,
        device: DeviceSelection,
        payload: InstanceCreateRequest,
        *,
        create_profile: bool = True,
    ) -> LaunchPlan:
        """按请求构造启动计划（内部口径与 §5.2 默认值一致）。

        `create_profile=False` 用于 dry_run：只算路径，不建目录、不占磁盘。
        """
        return self._launcher.build_plan(
            instance_id,
            device,
            headless=payload.browser.headless,
            proxy=payload.proxy.endpoint,
            profile_mode=payload.browser.profile,
            locale=payload.browser.locale,
            navigation_timeout_ms=payload.browser.navigation_timeout_ms,
            overlay_mode=payload.overlay.mode,
            cdp_mode=payload.cdp.mode,
            create_profile=create_profile,
        )

    def _dry_run_view(self, plan: LaunchPlan) -> dict[str, Any]:
        """dry_run 返回：设备摘要 + 启动计划 + 说明（不含路径、不占配额）。"""
        return {
            "dry_run": True,
            "instance_id": None,
            "status": "planned",
            "device": plan.device.summary(),
            "plan": plan.summary(),
            "cdp": {"mode": plan.cdp_mode, "protocol": "1.3"},
            "created_at": None,
            "expires_at": None,
        }

    def _direct_endpoint(self, record: InstanceRecord) -> dict[str, Any] | None:
        """direct 调试模式的回环端点（§4.2 FR-2.3；由 launcher.LaunchedSession 提供）。

        direct 是「直连 Chrome 调试端口」的调试模式：端口本来就只监听 127.0.0.1，
        实例关闭后随进程失效。`direct_available` 为 False（未暴露调试端口 / 地址非
        回环）时返回 None，由调用方回落到 relay 并给出 `direct_unavailable` 原因
        ——绝不假装 direct 生效。
        """
        session = record.session
        if session is None or not bool(getattr(session, "direct_available", False)):
            return None
        endpoint = getattr(session, "direct_endpoint", None)
        websocket_url = str(getattr(endpoint, "websocket_url", "") or "")
        http_url = str(getattr(endpoint, "http_url", "") or "")
        if not websocket_url or not http_url:
            return None
        return {"websocket_url": websocket_url, "http_url": http_url}

    def _cdp_block(
        self,
        record: InstanceRecord,
        *,
        base_url: str,
        ticket: str | None,
        role: str,
    ) -> dict[str, Any]:
        """CDP 元数据块（§5.2 响应里的 cdp 字段；direct 与 relay 两种形态）。"""
        direct = self._direct_endpoint(record) if record.cdp_mode == "direct" else None
        if direct is not None:
            return {
                "mode": "direct",
                "role": role,
                "protocol": "1.3",
                "http_url": direct["http_url"],
                "discovery_url": direct["http_url"],
                "ws_url": direct["websocket_url"],
                "ticket": None,
                "ticket_expires_at": None,
                "direct_available": True,
                "warning": DIRECT_MODE_WARNING,
            }
        if record.cdp_mode == "direct":
            # 视图路径（create 响应/详情）：direct 端点还没起来时如实说明，
            # 不回落成 relay 地址（GET /cdp 会直接 409，见 cdp_metadata）。
            return {
                "mode": "direct",
                "role": role,
                "protocol": "1.3",
                "http_url": None,
                "discovery_url": None,
                "ws_url": None,
                "ticket": None,
                "ticket_expires_at": None,
                "direct_available": False,
                "direct_unavailable": DIRECT_UNAVAILABLE_REASON,
            }
        base = str(base_url).rstrip("/")
        http_url = f"{base}/api/v1/instances/{record.instance_id}/cdp"
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        ws_url = f"{ws_base}/api/v1/instances/{record.instance_id}/cdp/ws"
        discovery = f"{http_url}/t/{ticket}" if ticket else None
        if ticket:
            ws_url = f"{ws_url}?ticket={ticket}&role={role}"
        block: dict[str, Any] = {
            "mode": record.cdp_mode,
            "role": role,
            "protocol": "1.3",
            "http_url": http_url,
            "discovery_url": discovery,
            "ws_url": ws_url,
            "ticket": ticket,
            "ticket_expires_at": self._rfc(record.ticket_expires_ts)
            if record.ticket_expires_ts
            else None,
        }
        return block

    def _masked_cdp_block(self, record: InstanceRecord) -> dict[str, Any]:
        """列表/详情用的 CDP 块：不出 ws 地址与票据，direct 只给可用性。

        `GET /cdp` 拿真实地址；这里只回答「是不是 direct、direct 现在能不能用」。
        """
        direct_available = bool(
            record.cdp_mode == "direct" and self._direct_endpoint(record) is not None
        )
        block: dict[str, Any] = {
            "mode": record.cdp_mode,
            "role": record.cdp_role,
            "protocol": "1.3",
            "http_url": f"/api/v1/instances/{record.instance_id}/cdp",
            "discovery_url": None,
            "ws_url": None,
            "ticket": None,
            "ticket_expires_at": self._rfc(record.ticket_expires_ts)
            if record.ticket_expires_ts
            else None,
            "ticket_available": bool(record.ticket_plain),
            "direct_available": direct_available,
        }
        if record.cdp_mode == "direct" and not direct_available:
            block["direct_unavailable"] = DIRECT_UNAVAILABLE_REASON
        return block

    def _view(
        self,
        record: InstanceRecord,
        *,
        base_url: str | None = None,
        include_ticket: bool = False,
    ) -> dict[str, Any]:
        """活动实例的对外视图（§5.3 字段，票据默认脱敏）。

        只有创建响应与 GET /cdp 会带票据明文；列表/详情一律 `include_ticket=False`。
        """
        base = f"/api/v1/instances/{record.instance_id}"
        ticket = (
            record.ticket_plain
            if include_ticket and base_url and record.ticket_plain
            else None
        )
        cdp_block = (
            self._cdp_block(
                record, base_url=str(base_url), ticket=ticket, role=record.cdp_role
            )
            if base_url
            else None
        )
        view = {
            "instance_id": record.instance_id,
            "status": record.status.value,
            "engine": INSTANCE_ENGINE,
            "driver": INSTANCE_DRIVER,
            "headless": record.headless,
            "mode": record.mode,
            "device": record.device,
            "profile": {"mode": record.profile_mode, "key": record.profile_key},
            "proxy": {
                "configured": bool(record.plan.proxy if record.plan else None),
                "digest": self._proxy_digest(record),
            },
            "cdp": cdp_block
            if cdp_block is not None
            else self._masked_cdp_block(record),
            "overlay": record.overlay,
            "clients": self.clients(record.instance_id),
            "stats": {
                "frames": record.frames,
                "actions": record.actions,
                "messages_in": record.messages_in,
                "messages_out": record.messages_out,
            },
            "created_at": self._rfc(record.created_ts),
            "ready_at": self._rfc(record.ready_ts),
            "last_active_at": self._rfc(record.last_active_ts),
            "expires_at": self._rfc(record.expires_ts),
            "closed_at": self._rfc(record.closed_ts),
            "close_reason": record.close_reason,
            "failure": record.failure,
            "tags": record.tags,
            "links": {
                "self": base,
                "events": base + "/events",
                "screenshot": base + "/screenshot",
                "actions": base + "/actions",
                "cdp": base + "/cdp",
            },
        }
        return view

    def _view_from_row(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """DB 行的对外视图（进程重启后仍可查到历史实例，§4.1 FR-1.13）。"""
        instance_id = str(row.get("instance_id"))
        base = f"/api/v1/instances/{instance_id}"
        failure = None
        if row.get("failure_json"):
            try:
                failure = json.loads(str(row["failure_json"]))
            except ValueError:  # pragma: no cover - 脏数据兜底
                failure = {"err_code": ErrCode.INTERNAL_ERROR.value, "message": "解析失败"}
        tags = {}
        if row.get("tags_json"):
            try:
                tags = json.loads(str(row["tags_json"]))
            except ValueError:  # pragma: no cover
                tags = {}
        status = str(row.get("status") or InstanceState.CLOSED.value)
        return {
            "instance_id": instance_id,
            "status": status,
            "engine": str(row.get("engine") or INSTANCE_ENGINE),
            "driver": str(row.get("driver") or INSTANCE_DRIVER),
            "headless": bool(row.get("headless")),
            "mode": str(row.get("mode") or ""),
            "device": {
                "device_id": row.get("device_id"),
                "mode": row.get("mode"),
                "group": None,
                "model": "",
                "platform": "",
                "os_version": "",
                "user_agent": "",
                "viewport": {"width": 0, "height": 0, "dpr": 1.0},
                "renderer": "",
            },
            "profile": {"mode": row.get("profile_mode"), "key": row.get("profile_key")},
            "proxy": {"configured": bool(row.get("proxy_digest")), "digest": row.get("proxy_digest")},
            "cdp": {
                "mode": row.get("cdp_mode"),
                "role": None,
                "protocol": "1.3",
                "http_url": base + "/cdp",
                "ticket_expires_at": row.get("ticket_expires_at"),
                "ticket_available": False,
            },
            "overlay": {"mode": row.get("overlay_mode")},
            "clients": [],
            "stats": {"frames": 0, "actions": 0, "messages_in": 0, "messages_out": 0},
            "created_at": row.get("created_at"),
            "ready_at": row.get("ready_at"),
            "last_active_at": row.get("last_active_at"),
            "expires_at": row.get("expires_at"),
            "closed_at": row.get("closed_at"),
            "close_reason": row.get("close_reason"),
            "failure": failure,
            "tags": tags,
            "links": {
                "self": base,
                "events": base + "/events",
                "screenshot": base + "/screenshot",
                "actions": base + "/actions",
                "cdp": base + "/cdp",
            },
        }

    def _proxy_digest(self, record: InstanceRecord) -> str | None:
        """代理端点摘要（脱敏：只留 scheme + host:port 的 sha256 前缀，不回显口令）。"""
        proxy = record.plan.proxy if record.plan else None
        if not proxy:
            return None
        return hashlib.sha256(str(proxy).encode("utf-8")).hexdigest()[:16]

    def _row_of(self, record: InstanceRecord) -> dict[str, Any]:
        """记录 -> DB 行（insert 用，列名与 INSTANCE_COLUMNS 对齐）。"""
        return {
            "instance_id": record.instance_id,
            "status": record.status.value,
            "mode": record.mode,
            "device_id": record.device_id,
            "device_digest": record.device_digest,
            "engine": INSTANCE_ENGINE,
            "driver": INSTANCE_DRIVER,
            "headless": 1 if record.headless else 0,
            "profile_mode": record.profile_mode,
            "profile_key": record.profile_key,
            "proxy_digest": self._proxy_digest(record),
            "overlay_mode": str(record.overlay.get("mode") or "viewer"),
            "ticket_hash": record.ticket_hash,
            "ticket_expires_at": self._rfc(record.ticket_expires_ts)
            or self._rfc(record.created_ts),
            "owner_token_id": record.owner_token_id,
            "pid": record.pid,
            "cdp_mode": record.cdp_mode,
            "created_at": self._rfc(record.created_ts),
            "ready_at": self._rfc(record.ready_ts),
            "last_active_at": self._rfc(record.last_active_ts),
            "expires_at": self._rfc(record.expires_ts),
            "closed_at": self._rfc(record.closed_ts),
            "failure_json": None
            if record.failure is None
            else json.dumps(record.failure, ensure_ascii=False, sort_keys=True),
            "tags_json": json.dumps(record.tags, ensure_ascii=False, sort_keys=True),
            "close_reason": record.close_reason,
            "client_ip": record.client_ip,
            "request_id": record.request_id,
        }

    def _persist(
        self,
        record: InstanceRecord,
        columns: Iterable[str],
        *,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        """按需落库（失败只告警：状态机不能被 SQLite 抖动带崩）。"""
        row = self._row_of(record)
        if extra:
            row.update(dict(extra))
        payload = {name: row.get(name) for name in columns if name in row}
        if not payload:
            return
        try:
            storage.update_instance(
                record.instance_id, payload, db_path=self.settings.db_path
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "实例状态落库失败: instance_id={}（{}）", record.instance_id, type(exc).__name__
            )

    def _transition(
        self, record: InstanceRecord, new_state: InstanceState, *, reason: str | None = None
    ) -> None:
        """状态迁移（校验合法迁移；越界迁移直接拒绝）。"""
        if record.status is new_state:
            return
        allowed = INSTANCE_TRANSITIONS.get(record.status, frozenset())
        if new_state not in allowed:
            logger.warning(
                "拒绝非法实例状态迁移: instance_id={} {} -> {}（reason={}）",
                record.instance_id,
                record.status.value,
                new_state.value,
                reason,
            )
            return
        previous = record.status
        record.status = new_state
        if new_state is InstanceState.READY:
            record.ready_ts = record.ready_ts or self._clock()
        if new_state.is_terminal:
            record.closed_ts = record.closed_ts or self._clock()
            record.close_reason = record.close_reason or reason
        self._persist(
            record,
            ["status", "ready_at", "closed_at", "close_reason", "failure_json", "pid"],
        )
        self._emit_status(record, reason=reason)
        logger.info(
            "实例状态: instance_id={} {} -> {}（reason={}）",
            record.instance_id,
            previous.value,
            new_state.value,
            reason,
        )

    def _now_rfc(self) -> str:
        """当前时间（RFC3339 带时区）。"""
        return self._rfc(self._clock()) or ""

    def _rfc(self, timestamp: float | None) -> str | None:
        """epoch 秒 -> RFC3339（带本地时区）。"""
        if timestamp is None:
            return None
        try:
            return (
                datetime.fromtimestamp(float(timestamp))
                .astimezone()
                .isoformat(timespec="seconds")
            )
        except (OverflowError, OSError, ValueError):  # pragma: no cover
            return None

    # ------------------------------------------------------------------ 幂等
    def _lookup_idempotency(self, key: str | None, digest: str) -> str | None:
        """幂等命中：同 key 同 digest 返回旧 instance_id；不同 digest 抛 422。"""
        if not key:
            return None
        entry = self._idempotency.get(str(key))
        if entry is None:
            return None
        instance_id, stored_digest, created = entry
        if self._clock() - created > IDEMPOTENCY_TTL_SECONDS:
            self._idempotency.pop(str(key), None)
            return None
        if stored_digest != digest:
            raise invalid_spec(
                fields=[
                    FieldError(
                        field="Idempotency-Key",
                        message="同一幂等键对应的请求体不一致",
                        hint="换一个 Idempotency-Key，或原样重放首次请求",
                    )
                ]
            )
        return instance_id

    def _remember_idempotency(self, key: str | None, digest: str, instance_id: str) -> None:
        """登记幂等映射（进程内，TTL 600s；实例被回收后重放会落到 DB 视图）。"""
        if not key:
            return
        self._idempotency[str(key)] = (instance_id, digest, self._clock())
        while len(self._idempotency) > 256:
            self._idempotency.popitem(last=False)

    def _prune_terminal(self) -> None:
        """终态记录只保留最近 N 条（DB 行不动，避免进程内无限增长）。"""
        terminal = [
            record
            for record in self._records.values()
            if record.status.is_terminal
        ]
        overflow = len(terminal) - TERMINAL_RECORD_KEEP
        if overflow <= 0:
            return
        for record in terminal[:overflow]:
            self._records.pop(record.instance_id, None)
            if not self._subscribers.get(record.instance_id):
                self._events.pop(record.instance_id, None)


# --------------------------------------------------------------------------- #
# 模块级工具
# --------------------------------------------------------------------------- #


def _hash_ticket(ticket: str) -> str:
    """票据摘要：sha256 hex（库里只存它，§4.6 FR-6.9）。"""
    return hashlib.sha256(str(ticket).encode("utf-8")).hexdigest()


def _request_digest(payload: InstanceCreateRequest) -> str:
    """创建请求摘要（幂等键 + 请求体必须一致）。"""
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_float(value: Any) -> float | None:
    """宽松转 float（动作坐标）；非法值返回 None。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def action_kind(payload: Mapping[str, Any]) -> str:
    """规范化动作名（§5.5 的 9 个动作）。"""
    return str(payload.get("action") or "").strip().lower()


def image_size_of(image: bytes) -> tuple[int, int]:
    """从 PNG / JPEG 字节头解析图片尺寸（不引入 Pillow 依赖）。"""
    if len(image) >= 24 and image[:8] == b"\x89PNG\r\n\x1a\n" and image[12:16] == b"IHDR":
        width = int.from_bytes(image[16:20], "big")
        height = int.from_bytes(image[20:24], "big")
        return width, height
    if len(image) >= 4 and image[:2] == b"\xff\xd8":
        index = 2
        length = len(image)
        while index + 9 < length:
            if image[index] != 0xFF:
                index += 1
                continue
            marker = image[index + 1]
            index += 2
            if marker in (0xD8, 0xD9):
                continue
            if index + 2 > length:
                break
            segment_length = int.from_bytes(image[index : index + 2], "big")
            if marker in (
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            ):
                height = int.from_bytes(image[index + 3 : index + 5], "big")
                width = int.from_bytes(image[index + 5 : index + 7], "big")
                return width, height
            index += max(2, segment_length)
    return 0, 0


def _ws_remote_addr(websocket: Any) -> str | None:
    """WS 客户端地址（只取 host，与 HTTP 侧 client_ip 口径一致）。"""
    client = getattr(websocket, "client", None)
    host = getattr(client, "host", None)
    return str(host) if host else None


def _ws_user_agent(websocket: Any) -> str | None:
    """WS 握手的 User-Agent（截断到 256 字符，避免脏数据撑爆表）。"""
    headers = getattr(websocket, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("user-agent")
    except Exception:  # noqa: BLE001
        return None
    return None if not value else str(value)[:256]


async def iterate_events(
    subscription: InstanceSubscription,
    *,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[InstanceEvent | None]:
    """把订阅队列转成异步迭代（None 表示该发心跳）。"""
    while True:
        try:
            event = await asyncio.wait_for(subscription.queue.get(), timeout=heartbeat_seconds)
        except TimeoutError:
            yield None
            continue
        yield event
