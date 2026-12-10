"""CDP 中转（需求文档 §4.2 FR-2.1..FR-2.11 / §4.6 FR-6.5..FR-6.9 / 附录 A）。

数据面结构：

- **每个客户端一条上游连接**：manager 校验票据/角色/租约后才把已 accept 的 ws 交给
  relay（binding.websocket），relay 再用自己的连接连 Chrome 浏览器级 ws（
  runtime.browser_ws_url）。因此每个客户端天然拥有独立的 session 命名空间，
  Playwright / Puppeteer 的 Target.setAutoAttach 不会互相打断；
- **观测连接独立**：screencast 在自己的连接上 Target.attachToTarget 主标签，
  该 session 记入 bridge.own_sessions，**永不发给客户端**（FR-2.9）；
- **session 归属表**：Target.attachToTarget 的响应 / Target.attachedToTarget 事件把
  sessionId 登记到发起它的客户端；只有自己 session 的事件才回传，其余丢弃；
- **id 重映射**：客户端的 id 空间互相独立，relay 用自增 id 转发并在响应时还原，
  两个客户端同时用 id=1 也不会串；
- **策略**：cdp_policy.CdpPolicy（-32601 + 连接不断）；**输入拦截**：Input.* /
  Page.navigate / Runtime.evaluate 生成 instance.action（§5.6）并驱动光标；
- **限流**：每连接 200 msg/s（令牌桶）、单消息 8MB、连接数上限取
  settings.instance_max_connections（manager 已先做一次，这里兜底）。

对外契约（manager 侧，见 api_service/instances/__init__.py）：

    build_relay(manager) -> CdpRelay
    CdpRelay.available: bool
    async CdpRelay.handle_cdp(binding) -> None
    async CdpRelay.on_instance_ready(runtime) -> None      # 可选钩子
    async CdpRelay.on_instance_closing(instance_id) -> None # 可选钩子

测试注入点：connect（上游连接工厂）、clock（单调时钟）、policy、screencast_options。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final
from urllib.parse import urlsplit

from loguru import logger

from api_service.instances.cdp_policy import (
    SCRIPT_INJECTION_METHODS,
    CdpPolicy,
    PolicyDecision,
    policy_error_message,
)
from api_service.instances.overlay import CursorPainter
from api_service.instances.screencast import (
    Screencast,
    ScreencastOptions,
)

__all__ = [
    "ACTION_PAYLOAD_KEYS",
    "CLOSE_GOING_AWAY",
    "CLOSE_INTERNAL",
    "CLOSE_POLICY",
    "CLOSE_TOO_BIG",
    "DEFAULT_IDLE_SECONDS",
    "DEFAULT_RATE_LIMIT",
    "MAX_MESSAGE_BYTES",
    "CdpRelay",
    "action_from_cdp",
    "build_relay",
    "direct_metadata_of",
]

#: 单条 CDP 消息上限 8MB（FR-6.6）
MAX_MESSAGE_BYTES: Final[int] = 8 * 1024 * 1024
#: 每连接消息上限（FR-6.6：200 msg/s）
DEFAULT_RATE_LIMIT: Final[int] = 200
#: 空闲断开（FR-2.8：默认 120s）
DEFAULT_IDLE_SECONDS: Final[float] = 120.0
#: 客户端发送队列上限（客户端读得慢时丢最旧，避免内存膨胀）
SEND_QUEUE_SIZE: Final[int] = 256
#: 未完成请求表上限（客户端乱发 id 时不无限增长）
MAX_PENDING_REQUESTS: Final[int] = 4096
#: 上游连接 / 观测连接超时
CONNECT_TIMEOUT_SECONDS: Final[float] = 10.0
OBSERVATION_TIMEOUT_SECONDS: Final[float] = 10.0
#: 新标签指纹 bootstrap 的单步超时（FR-2.11：客户端 attach 前完成 Emulation/init script）
BOOTSTRAP_TIMEOUT_SECONDS: Final[float] = 5.0
#: WS close codes
CLOSE_GOING_AWAY: Final[int] = 1001
CLOSE_POLICY: Final[int] = 1008
CLOSE_TOO_BIG: Final[int] = 1009
CLOSE_INTERNAL: Final[int] = 1011
CLOSE_TRY_AGAIN: Final[int] = 1013
#: 允许进 instance.action 的字段（与 manager.publish_action 白名单一致）
ACTION_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {"source", "kind", "x", "y", "label", "target_id", "method", "digest"}
)
#: admin 判定用的 scope（§5.9：AI 只拿 instances:*，admin 才能放开 admin 白名单）
ADMIN_SCOPE: Final[str] = "admin"

#: 需要把「排除 page」的过滤器改写的 CDP 方法（FR-2.2 兼容 Puppeteer）
AUTO_ATTACH_METHODS: Final[frozenset[str]] = frozenset(
    {"Target.setAutoAttach", "Target.setDiscoverTargets"}
)


def rewrite_target_filter(method: str, params: Mapping[str, Any]) -> dict[str, Any] | None:
    """改写客户端的 Target 过滤器：去掉「排除 page」的条目，返回新 params。

    背景（FR-2.2 / P1 兼容）：Chrome 158 的 tab-target 模型把页面挂在 tab 下，
    Puppeteer 25 的浏览器级 setAutoAttach 因此显式排除 page（只订阅 tab），再在
    tab 会话里二次 attach 页面。SCOPE 的 relay 只暴露页面（tab 目标对客户端隐藏，
    见 hide_tab_targets），如果原样转发这个过滤器，页面永远不会 attach，
    Puppeteer 会一直等 tab 子目标（t12 实测 15s 不返回）。

    这里把排除 page 的条目去掉，让页面像「老版 Chrome」一样直接在浏览器级 attach；
    其它类型的排除条目（browser / service_worker 等）保持原样。
    返回 None 表示无需改写（未传 filter 或没有排除 page 的条目）。
    """
    if method not in AUTO_ATTACH_METHODS:
        return None
    entries = params.get("filter")
    if not isinstance(entries, (list, tuple)):
        return None
    kept: list[Any] = []
    changed = False
    excludes_tab = False
    has_catch_all = False
    for entry in entries:
        if isinstance(entry, Mapping):
            kind = str(entry.get("type") or "")
            if kind == "tab" and bool(entry.get("exclude")):
                excludes_tab = True
            if not kind:
                has_catch_all = True
            if kind == "page" and bool(entry.get("exclude")):
                changed = True
                continue
        kept.append(entry)
    if not changed:
        return None
    # Chrome 的校验：filter 不能同时允许 tab 与 page（页面挂在 tab 下）。
    # relay 隐藏 tab 目标、走「页面直接在浏览器级 attach」的老语义，所以这里补一条
    # 排除 tab 的规则（放在最前面，优先级最高）。
    if not excludes_tab:
        kept.insert(0, {"type": "tab", "exclude": True})
    if not has_catch_all:
        kept.append({})
    rewritten = dict(params)
    rewritten["filter"] = kept
    return rewritten


# --------------------------------------------------------------------------- #
# 上游连接
# --------------------------------------------------------------------------- #


class _WebsocketsTransport:
    """websockets 客户端连接的最小适配（只用到 send / recv / close）。"""

    __slots__ = ("_connection",)

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    async def send(self, payload: str) -> None:
        await self._connection.send(payload)

    async def recv(self) -> Any:
        return await self._connection.recv()

    async def close(self) -> None:
        await self._connection.close()


async def _default_connect(url: str) -> _WebsocketsTransport:
    """默认上游连接工厂（websockets 已在依赖里，不新增依赖）。"""
    import websockets

    connection = await websockets.connect(
        url,
        max_size=MAX_MESSAGE_BYTES,
        open_timeout=CONNECT_TIMEOUT_SECONDS,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=2,
        max_queue=16,
    )
    return _WebsocketsTransport(connection)


class _CdpConnection:
    """一条 CDP 连接的 JSON-RPC 客户端（读循环 + 请求 id -> Future + 事件回调）。"""

    __slots__ = (
        "_clock",
        "_closed",
        "_next_id",
        "_on_close",
        "_on_event",
        "_pending",
        "_reader",
        "_transport",
        "closed",
    )

    def __init__(
        self,
        transport: Any,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_close: Callable[[], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._transport = transport
        self._on_event = on_event
        self._on_close = on_close
        self._clock = clock or time.monotonic
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._closed = False
        self.closed = asyncio.Event()

    async def start(self) -> None:
        """启动读循环。"""
        self._reader = asyncio.create_task(self._read_loop(), name="cdp-connection-reader")

    async def send_raw(self, payload: str) -> None:
        """发送一条原始文本（客户端消息已经是 JSON 时直接透传）。"""
        await self._transport.send(payload)

    async def send(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """发一条 CDP 命令并等待 result（超时抛 TimeoutError）。"""
        if self._closed:
            raise RuntimeError("CDP 连接已关闭")
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        message: dict[str, Any] = {
            "id": request_id,
            "method": method,
            "params": dict(params or {}),
        }
        if session_id:
            message["sessionId"] = session_id
        await self.send_raw(json.dumps(message, ensure_ascii=False))
        try:
            response = await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError:
            self._pending.pop(request_id, None)
            raise
        if "error" in response:
            error = response.get("error") or {}
            raise RuntimeError(
                "CDP 调用失败 " + method + ": " + str(error.get("message") or error)
            )
        result = response.get("result")
        return dict(result) if isinstance(result, Mapping) else {}

    async def _read_loop(self) -> None:
        """读上游消息：id 命中 pending 就完成 Future，其余交给事件回调。"""
        try:
            while not self._closed:
                raw = await self._transport.recv()
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", "replace")
                if not isinstance(raw, str):
                    continue
                if len(raw.encode("utf-8", "ignore")) > MAX_MESSAGE_BYTES:
                    continue
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                request_id = message.get("id")
                if isinstance(request_id, int) and request_id in self._pending:
                    future = self._pending.pop(request_id)
                    if not future.done():
                        future.set_result(message)
                    continue
                handler = self._on_event
                if handler is not None:
                    try:
                        handler(message)
                    except Exception as exc:  # noqa: BLE001 - 回调异常不杀读循环
                        logger.debug("CDP 事件回调异常（忽略）: {}", type(exc).__name__)
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception as exc:  # noqa: BLE001 - 对端断开
            logger.info("CDP 上游连接断开: {}", type(exc).__name__)
        finally:
            self._closed = True
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(RuntimeError("CDP 连接已断开"))
            self._pending.clear()
            callback = self._on_close
            if callback is not None:
                try:
                    callback()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("CDP 连接关闭回调异常（忽略）: {}", type(exc).__name__)
            self.closed.set()

    async def close(self) -> None:
        """关闭读循环与底层连接（幂等）。"""
        self._closed = True
        task = self._reader
        self._reader = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            await self._transport.close()
        except Exception as exc:  # noqa: BLE001 - 关闭阶段只记日志
            logger.debug("CDP 上游关闭失败（忽略）: {}", type(exc).__name__)


class _RateLimiter:
    """令牌桶限速（默认 200 msg/s，容量 = 速率）。"""

    __slots__ = ("_capacity", "_clock", "_last", "_tokens", "rate")

    def __init__(
        self,
        rate: int = DEFAULT_RATE_LIMIT,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rate = float(max(1, int(rate)))
        self._capacity = self.rate
        self._tokens = self.rate
        self._clock = clock or time.monotonic
        self._last = self._clock()

    def allow(self) -> bool:
        """取一个令牌；没有余量返回 False。"""
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self.rate)
        if self._tokens < 1.0:
            return False
        self._tokens -= 1.0
        return True


# --------------------------------------------------------------------------- #
# 输入拦截：CDP 方法 -> instance.action（§7.4 动作 -> 视觉映射）
# --------------------------------------------------------------------------- #


def _number(value: Any) -> float | None:
    """坐标 / 数值归一化（None 或非法值返回 None）。"""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _host_of(url: str) -> str:
    """从 URL 取主机名（导航标签用，不含路径与凭据）。"""
    text = str(url or "")
    try:
        return urlsplit(text).hostname or text
    except ValueError:  # pragma: no cover - 非法 URL 兜底
        return text


def _make_action(
    kind: str,
    *,
    label: str | None,
    target_id: str | None,
    method: str,
    x: float | None = None,
    y: float | None = None,
    digest: str | None = None,
    await_draw: bool = False,
) -> dict[str, Any]:
    """构造一条动作字典（字段与 manager.publish_action 白名单一致）。"""
    return {
        "source": "ai",
        "kind": kind,
        "x": x,
        "y": y,
        "label": label,
        "target_id": target_id,
        "method": method,
        "digest": digest,
        "await_draw": await_draw,
    }


def action_from_cdp(
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    target_id: str | None = None,
    point: tuple[float, float] | None = None,
) -> dict[str, Any] | None:
    """把一条输入类 CDP 方法翻译成 instance.action（不是输入方法返回 None）。

    - Input.dispatchMouseEvent：mouseMoved -> move / drag，mousePressed -> click，
      mouseWheel -> scroll；mouseReleased 不重复上报（涟漪只在按下前画一次）；
    - Input.insertText -> type（只记字数与 sha256 摘要，不回显明文，§7.10）；
    - Input.dispatchKeyEvent（keyDown / rawKeyDown）-> key；
    - Input.dispatchTouchEvent（touchStart）-> touch；
    - Page.navigate / Page.reload / Page.navigateToHistoryEntry -> navigate；
    - Runtime.evaluate -> evaluate（无坐标，中心脉冲，附录 B / Q3）；
    - Target.activateTarget -> switch。
    """
    params = params or {}
    name = str(method or "")
    if name == "Input.dispatchMouseEvent":
        event_type = str(params.get("type") or "")
        x = _number(params.get("x"))
        y = _number(params.get("y"))
        button = str(params.get("button") or "left")
        buttons = int(params.get("buttons") or 0)
        if event_type == "mousePressed":
            if button == "right":
                label = "右击 (" + str(int(x or 0)) + ", " + str(int(y or 0)) + ")"
            elif button == "middle":
                label = "中键点击 (" + str(int(x or 0)) + ", " + str(int(y or 0)) + ")"
            else:
                label = "点击 (" + str(int(x or 0)) + ", " + str(int(y or 0)) + ")"
            return _make_action(
                "click",
                label=label,
                target_id=target_id,
                method=name,
                x=x,
                y=y,
                await_draw=True,
            )
        if event_type == "mouseMoved":
            if buttons & 1:
                return _make_action(
                    "drag",
                    label="拖拽到 (" + str(int(x or 0)) + ", " + str(int(y or 0)) + ")",
                    target_id=target_id,
                    method=name,
                    x=x,
                    y=y,
                )
            return _make_action(
                "move", label=None, target_id=target_id, method=name, x=x, y=y
            )
        if event_type == "mouseWheel":
            delta_x = _number(params.get("deltaX")) or 0.0
            delta_y = _number(params.get("deltaY")) or 0.0
            action = _make_action(
                "scroll",
                label=_scroll_label(delta_x, delta_y),
                target_id=target_id,
                method=name,
                x=x,
                y=y,
            )
            action["delta_x"] = delta_x
            action["delta_y"] = delta_y
            return action
        return None
    if name == "Input.insertText":
        text = str(params.get("text") or "")
        if not text:
            return None
        digest = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()[:16]
        x, y = point if point is not None else (None, None)
        return _make_action(
            "type",
            label="输入 " + str(len(text)) + " 个字符",
            target_id=target_id,
            method=name,
            x=x,
            y=y,
            digest=digest,
        )
    if name == "Input.dispatchKeyEvent":
        event_type = str(params.get("type") or "")
        if event_type not in {"keyDown", "rawKeyDown"}:
            return None
        key = str(params.get("key") or params.get("code") or "")
        if not key:
            return None
        x, y = point if point is not None else (None, None)
        return _make_action(
            "key",
            label="按键 " + key,
            target_id=target_id,
            method=name,
            x=x,
            y=y,
        )
    if name == "Input.dispatchTouchEvent":
        if str(params.get("type") or "") != "touchStart":
            return None
        points = params.get("touchPoints") or []
        first = points[0] if isinstance(points, list) and points else {}
        x = _number(first.get("x")) if isinstance(first, Mapping) else None
        y = _number(first.get("y")) if isinstance(first, Mapping) else None
        return _make_action(
            "touch",
            label="触摸 (" + str(int(x or 0)) + ", " + str(int(y or 0)) + ")",
            target_id=target_id,
            method=name,
            x=x,
            y=y,
            await_draw=True,
        )
    if name == "Page.navigate":
        return _make_action(
            "navigate",
            label="打开 " + _host_of(str(params.get("url") or "")),
            target_id=target_id,
            method=name,
            x=0.0,
            y=0.0,
            await_draw=True,
        )
    if name == "Page.reload":
        return _make_action(
            "navigate",
            label="刷新页面",
            target_id=target_id,
            method=name,
            x=0.0,
            y=0.0,
            await_draw=True,
        )
    if name == "Page.navigateToHistoryEntry":
        return _make_action(
            "navigate",
            label="切换历史页面",
            target_id=target_id,
            method=name,
            x=0.0,
            y=0.0,
            await_draw=True,
        )
    if name == "Runtime.evaluate":
        return _make_action(
            "evaluate", label="执行脚本", target_id=target_id, method=name
        )
    if name == "Target.activateTarget":
        return _make_action(
            "switch", label="切换标签", target_id=target_id, method=name
        )
    return None


def _scroll_label(delta_x: float, delta_y: float) -> str:
    """滚动标签：方向 + 距离（§7.4）。"""
    if delta_y:
        direction = "向下" if delta_y > 0 else "向上"
        return direction + "滚动 " + str(int(abs(delta_y)))
    if delta_x:
        direction = "向右" if delta_x > 0 else "向左"
        return direction + "滚动 " + str(int(abs(delta_x)))
    return "滚动"


# --------------------------------------------------------------------------- #
# 单实例桥（观测连接 + screencast + 光标 + 客户端集合）
# --------------------------------------------------------------------------- #


class _InstanceBridge:
    """一个实例的中转状态：观测连接、screencast、光标绘制器与在线客户端。"""

    def __init__(self, relay: CdpRelay, instance_id: str, runtime: Any) -> None:
        self.relay = relay
        self.manager = relay.manager
        self.instance_id = instance_id
        self.runtime = runtime
        self.viewport: dict[str, Any] = dict(getattr(runtime, "viewport", {}) or {})
        overlay = dict(getattr(runtime, "overlay", {}) or {})
        self.overlay_mode = str(overlay.get("mode") or "viewer")
        self.overlay_label = str(overlay.get("label") or "AI")
        self.painter = CursorPainter(
            mode=self.overlay_mode,
            label=self.overlay_label,
            clock=relay.clock,
        )
        self.targets: dict[str, dict[str, Any]] = {}
        self.main_target_id: str | None = None
        #: 驱动页面的真实 targetId（观测连接建立前就能用，用于隐藏锚点 tab）
        self.main_target_hint: str | None = _runtime_target_id(runtime)
        self.clients: dict[str, Any] = {}
        self.sessions: dict[str, str] = {}
        self.own_sessions: set[str] = set()
        self.screencast: Screencast | None = None
        self.screencast_error: str | None = None
        self._observation: _CdpConnection | None = None
        self._frames: asyncio.Queue | None = None
        self._frame_worker: asyncio.Task | None = None
        self._closed = False
        self._browser_lost_reported = False
        self._lost_task: asyncio.Task | None = None
        #: 新标签 bootstrap 载荷（launcher 注入的 UA/视口/触摸/init script）
        bootstrap = dict(getattr(runtime, "bootstrap", None) or {})
        if not bootstrap:
            session = getattr(runtime, "session", None)
            bootstrap = dict(getattr(session, "bootstrap", None) or {})
        self.bootstrap = bootstrap
        #: targetId -> 观测连接上的 bootstrap sessionId（保持 attach，防止 Emulation 回滚）
        self.bootstrap_sessions: dict[str, str] = {}
        self.bootstrap_ok = 0
        self.bootstrap_failures = 0
        #: bootstrap 失败后置位：后续 Target.createTarget 继续拦截（fail closed）
        self.multi_tab_broken = False
        #: 观测连接建立时就存在的副标签（nodriver 的 about:blank 锚点 tab）：
        #: 即使开启多标签也不暴露，保证 Playwright 的 contexts[0].pages[0] 是主标签。
        self.anchor_targets: set[str] = set()
        self.actions = 0
        self.frames = 0

    # ------------------------------------------------------------------ 生命周期
    @property
    def closed(self) -> bool:
        """桥是否已关闭（实例关闭后不再接受新客户端）。"""
        return self._closed

    @property
    def visible_target_id(self) -> str | None:
        """客户端可见的主标签 targetId（观测连接建立前用驱动页面的提示值）。"""
        return self.main_target_id or self.main_target_hint

    def is_visible_target(self, target_id: Any, target_type: Any) -> bool:
        """该 target 是否对客户端可见。

        规则（FR-2.2 / FR-2.7 / FR-2.11）：
        - tab 目标一律隐藏（relay 用「页面直接在浏览器级 attach」的老 Chrome 语义，
          见 rewrite_target_filter；Puppeteer 的 tab 模型因此不会挂住）；
        - 非 page 目标（browser_ui / worker 等）可见；
        - 观测连接建立时就存在的副 page（nodriver 锚点 tab）始终隐藏，避免
          Playwright 的 contexts[0].pages[0] 落到没有指纹注入的锚点上；
        - 多标签关闭（P0 默认）时只暴露主标签；开启后新建的标签全部可见。
        """
        kind = str(target_type or "")
        if kind == "tab":
            return not self.relay.hide_tab_targets
        if kind != "page":
            return True
        target_key = str(target_id or "")
        if target_key in self.anchor_targets:
            return False
        if not self.relay.hide_secondary_pages:
            return True
        main = self.visible_target_id
        if not main:
            return True
        return target_key == main

    async def start_observation(self) -> bool:
        """建立观测连接：拿目标列表 -> attach 主标签 -> 启动 screencast。"""
        if self._closed:
            return False
        if self._observation is not None:
            return self.screencast is not None
        url = self.relay.upstream_url(self.runtime)
        if not url:
            self.screencast_error = "实例没有可用的 Chrome CDP ws 地址"
            logger.info("观测连接跳过: instance_id={} 原因={}", self.instance_id, self.screencast_error)
            return False
        try:
            transport = await self.relay.connect(url)
        except Exception as exc:  # noqa: BLE001 - 观测失败不影响 CDP 转发
            self.screencast_error = "观测连接失败：" + type(exc).__name__
            logger.info("观测连接失败: instance_id={} error={}", self.instance_id, self.screencast_error)
            return False
        connection = _CdpConnection(
            transport,
            on_event=self._on_observation_event,
            on_close=self._on_observation_closed,
            clock=self.relay.clock,
        )
        await connection.start()
        self._observation = connection
        self._frames = asyncio.Queue(maxsize=2)
        self._frame_worker = asyncio.create_task(
            self._frame_loop(), name="instance-frame-worker"
        )
        try:
            targets = await connection.send(
                "Target.getTargets", timeout=OBSERVATION_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001
            self.screencast_error = "Target.getTargets 失败：" + type(exc).__name__
            logger.info("观测连接取目标失败: instance_id={} error={}", self.instance_id, type(exc).__name__)
            return False
        infos = [item for item in (targets.get("targetInfos") or []) if isinstance(item, Mapping)]
        for info in infos:
            self.note_target(info)
        page = _pick_page_target(infos, self.runtime)
        if page is None:
            self.screencast_error = "实例没有 page 类型 target"
            return False
        self.main_target_id = str(page.get("targetId") or "") or None
        # 观测连接建立时就存在的其它 page = nodriver 锚点 tab（实例生命周期内不关业务页，
        # 锚点只用于省内存）；即使开启多标签也不给客户端看，避免页面顺序错乱。
        self.anchor_targets = {
            str(item.get("targetId") or "")
            for item in infos
            if str(item.get("type") or "") == "page"
            and str(item.get("targetId") or "")
            and str(item.get("targetId") or "") != self.main_target_id
        }
        if not self.relay.auto_screencast:
            return True
        screencast = Screencast(
            connection,
            target_id=self.main_target_id,
            options=self.relay.screencast_options,
            viewport=self.viewport,
            on_frame=self.publish_frame,
            clock=self.relay.clock,
        )
        started = await screencast.start()
        if started and screencast.session_id:
            self.own_sessions.add(screencast.session_id)
            self.screencast = screencast
            return True
        self.screencast_error = screencast.last_error or "screencast 启动失败"
        logger.info(
            "screencast 不可用（CDP 仍可用）: instance_id={} 原因={}",
            self.instance_id,
            self.screencast_error,
        )
        return False

    async def close(self, reason: str = "instance_closed") -> None:
        """关闭桥：断开客户端、停 screencast、关观测连接、清页内光标。"""
        if self._closed:
            return
        self._closed = True
        for client in list(self.clients.values()):
            try:
                await client.close_ws(CLOSE_GOING_AWAY, reason)
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 CDP 客户端失败（忽略）: {}", type(exc).__name__)
        self.clients.clear()
        self.sessions.clear()
        worker = self._frame_worker
        self._frame_worker = None
        if worker is not None and not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        screencast = self.screencast
        self.screencast = None
        if screencast is not None:
            await screencast.stop()
        connection = self._observation
        self._observation = None
        if connection is not None:
            await connection.close()
        page = getattr(self.runtime, "page", None)
        if page is not None and self.painter.active:
            try:
                await self.painter.clear(page)
            except Exception as exc:  # noqa: BLE001
                logger.debug("清除页内光标失败（忽略）: {}", type(exc).__name__)
        lost_task = self._lost_task
        self._lost_task = None
        if lost_task is not None and not lost_task.done():
            await asyncio.gather(lost_task, return_exceptions=True)

    # ------------------------------------------------------------------ 客户端
    async def attach(self, client: Any) -> None:
        """登记客户端并推进观察台状态徽章（controller / observer）。"""
        self.clients[client.client_id] = client
        self._publish_status()
        screencast = self.screencast
        if screencast is not None and screencast.paused:
            await screencast.resume()

    async def detach(self, client: Any) -> None:
        """注销客户端；没有观众时按需暂停 screencast（FR-4.3）。"""
        self.clients.pop(client.client_id, None)
        for session_id, owner in list(self.sessions.items()):
            if owner == client.client_id:
                self.sessions.pop(session_id, None)
        self._publish_status()
        if not self.clients and self.screencast is not None:
            await self.screencast.pause(reason="no_viewer")

    def claim_session(self, session_id: str, client_id: str) -> None:
        """登记 session 归属（只回传客户端自己 session 的事件）。"""
        if session_id:
            self.sessions[session_id] = client_id

    def release_session(self, session_id: str) -> None:
        """session 关闭后释放归属。"""
        self.sessions.pop(session_id, None)

    def note_target(self, info: Mapping[str, Any]) -> None:
        """记录 / 更新一个 target（target 映射表，P1 多标签用）。"""
        target_id = str(info.get("targetId") or "")
        if not target_id:
            return
        self.targets[target_id] = {
            "target_id": target_id,
            "type": str(info.get("type") or ""),
            "url": str(info.get("url") or ""),
            "title": str(info.get("title") or ""),
            "attached": bool(info.get("attached")),
            "browser_context_id": str(info.get("browserContextId") or ""),
        }

    def drop_target(self, target_id: Any) -> None:
        """target 关闭后从映射表移除。"""
        if target_id:
            self.targets.pop(str(target_id), None)

    # ------------------------------------------------------------------ 动作 / 帧
    async def on_action(self, action: Mapping[str, Any]) -> None:
        """上报一次动作：落库 + SSE + 光标（page 模式；点击先画后按）。"""
        if self._closed:
            return
        kind = str(action.get("kind") or "")
        if kind == "navigate":
            self.painter.reset()
        payload = {key: value for key, value in action.items() if key in ACTION_PAYLOAD_KEYS}
        try:
            published = self.manager.publish_action(self.instance_id, payload)
            seq = published.get("seq") if isinstance(published, Mapping) else None
        except Exception as exc:  # noqa: BLE001 - 上报失败不影响转发
            logger.debug("实例动作上报失败（忽略）: {}: {}", type(exc).__name__, exc)
            seq = None
        self.actions += 1
        screencast = self.screencast
        if screencast is not None:
            screencast.note_activity()
            if screencast.paused:
                await screencast.resume()
        page = getattr(self.runtime, "page", None)
        if page is None or not self.painter.active:
            if seq is not None:
                logger.debug("实例动作: instance_id={} kind={} seq={}", self.instance_id, kind, seq)
            return
        if bool(action.get("await_draw")):
            await self.painter.paint(page, action)
        else:
            self.painter.schedule(page, action)

    def publish_action(self, action: Mapping[str, Any]) -> None:
        """只落库 / 推事件，不画光标（脚本注入这类没有可视动作的事件）。"""
        if self._closed:
            return
        payload = {key: value for key, value in action.items() if key in ACTION_PAYLOAD_KEYS}
        publisher = getattr(self.manager, "publish_action", None)
        if not callable(publisher):
            return
        try:
            publisher(self.instance_id, payload)
        except Exception as exc:  # noqa: BLE001 - 审计失败不影响转发
            logger.debug("脚本注入审计失败（忽略）: {}", type(exc).__name__)

    def publish_frame(self, frame: Mapping[str, Any]) -> None:
        """把一帧交给事件总线（manager.publish_frame -> SSE instance.frame）。"""
        if self._closed:
            return
        self.frames += 1
        publisher = getattr(self.manager, "publish_frame", None)
        if not callable(publisher):
            return
        try:
            publisher(self.instance_id, dict(frame))
        except Exception as exc:  # noqa: BLE001
            logger.debug("帧广播失败（忽略）: {}: {}", type(exc).__name__, exc)

    async def report_browser_lost(self, reason: str = "browser_crashed") -> None:
        """上报「浏览器已断」（§4.1 FR-1.12 / AC-9）：只报一次，状态推进交给 manager。

        manager 侧约定（可选钩子，缺失时只记日志，由回收器的 pid 判活兜底）：

            async def on_browser_lost(self, instance_id: str, *, reason: str = "browser_crashed") -> None:
                # 仅在 record.status is READY 时推进 failed 并推 instance.closed
                ...

        触发点：任一客户端上游 CDP 断开，或 relay 自己的观测连接断开（Chrome 退出、
        渲染进程崩溃、浏览器被杀都会让 ws 断）。relay 自己不改进程内状态机，
        避免双写。
        """
        if self._closed or self._browser_lost_reported:
            return
        self._browser_lost_reported = True
        reporter = getattr(self.manager, "on_browser_lost", None)
        if not callable(reporter):
            logger.info(
                "浏览器 CDP 已断开，但 manager 没有 on_browser_lost 钩子（等待回收兜底）: instance_id={}",
                self.instance_id,
            )
            return
        try:
            result = reporter(self.instance_id, reason=reason)
        except TypeError:  # 兼容不接受 reason 关键字的 manager 版本
            try:
                result = reporter(self.instance_id)
            except Exception as exc:  # noqa: BLE001 - 上报失败不阻断收尾
                logger.warning(
                    "上报浏览器断开失败: instance_id={} error={}",
                    self.instance_id,
                    type(exc).__name__,
                )
                return
        except Exception as exc:  # noqa: BLE001 - 上报失败不阻断收尾
            logger.warning(
                "上报浏览器断开失败: instance_id={} error={}",
                self.instance_id,
                type(exc).__name__,
            )
            return
        if inspect.isawaitable(result):
            try:
                await result
            except Exception as exc:  # noqa: BLE001 - 状态推进失败只告警
                logger.warning(
                    "浏览器断开状态推进失败: instance_id={} error={}",
                    self.instance_id,
                    type(exc).__name__,
                )
                return
        logger.info(
            "已上报浏览器断开: instance_id={} reason={}", self.instance_id, reason
        )

    def _schedule_browser_lost(self) -> None:
        """在事件循环里安排一次「浏览器已断」上报（回调是同步上下文）。"""
        if self._closed or self._browser_lost_reported:
            return
        try:
            self._lost_task = asyncio.create_task(
                self.report_browser_lost(), name="instance-browser-lost"
            )
        except RuntimeError:  # pragma: no cover - 无事件循环时忽略
            return

    def set_browser_version(self, version: str) -> None:
        """上报真实 Chrome 版本（发现端点 /json/version 用）。"""
        setter = getattr(self.manager, "set_browser_version", None)
        if not callable(setter):
            return
        try:
            setter(self.instance_id, version)
        except Exception as exc:  # noqa: BLE001
            logger.debug("上报 Chrome 版本失败（忽略）: {}", type(exc).__name__)

    # ------------------------------------------------------------------ 新标签 bootstrap
    async def bootstrap_target(self, target_id: str) -> tuple[bool, str]:
        """给新标签下发设备 Emulation 与 init script（FR-2.11，P1 多标签）。

        在 relay 把 Target.createTarget 的响应交回客户端之前调用，因此客户端
        attach 时新标签已经是设备指纹；bootstrap session 保持 attach（不 detach），
        避免 Emulation 覆盖随 session 结束被回滚。失败返回 (False, 原因)，
        由调用方关掉标签并保持拦截。
        """
        payload = self.bootstrap
        if not payload:
            return False, "缺少设备 bootstrap 载荷（launcher 未注入 UA/视口/init script）"
        observation = self._observation
        if observation is None:
            return False, "relay 观测连接未就绪"
        try:
            attached = await observation.send(
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
                timeout=BOOTSTRAP_TIMEOUT_SECONDS,
            )
            session_id = str((attached or {}).get("sessionId") or "")
            if not session_id:
                return False, "Target.attachToTarget 未返回 sessionId"
            self.own_sessions.add(session_id)
            viewport = payload.get("viewport") or {}
            await observation.send(
                "Emulation.setUserAgentOverride",
                {
                    "userAgent": str(payload.get("user_agent") or ""),
                    "acceptLanguage": str(payload.get("accept_language") or ""),
                    "platform": str(payload.get("platform") or ""),
                },
                session_id=session_id,
                timeout=BOOTSTRAP_TIMEOUT_SECONDS,
            )
            await observation.send(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": int(viewport.get("width") or 0),
                    "height": int(viewport.get("height") or 0),
                    "deviceScaleFactor": float(viewport.get("dpr") or 1.0),
                    "mobile": bool(payload.get("mobile", True)),
                    # screen* 与屏幕方向必须和视口一致：缺了 Chrome 会把没有
                    # viewport meta 的页面按 980px 移动布局撑开，新标签视口与主标签
                    # 不一致（真机手测发现）。
                    "screenWidth": int(viewport.get("width") or 0),
                    "screenHeight": int(viewport.get("height") or 0),
                    "screenOrientation": dict(
                        payload.get("screen_orientation")
                        or {"type": "portraitPrimary", "angle": 0}
                    ),
                },
                session_id=session_id,
                timeout=BOOTSTRAP_TIMEOUT_SECONDS,
            )
            await observation.send(
                "Emulation.setTouchEmulationEnabled",
                {
                    "enabled": bool(payload.get("has_touch", True)),
                    "maxTouchPoints": int(payload.get("max_touch_points") or 5),
                },
                session_id=session_id,
                timeout=BOOTSTRAP_TIMEOUT_SECONDS,
            )
            for script in payload.get("init_scripts") or ():
                await observation.send(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": str(script)},
                    session_id=session_id,
                    timeout=BOOTSTRAP_TIMEOUT_SECONDS,
                )
        except Exception as exc:  # noqa: BLE001 - bootstrap 失败要 fail closed
            self.bootstrap_failures += 1
            self.multi_tab_broken = True
            reason = type(exc).__name__ + ": " + str(exc)[:120]
            logger.warning(
                "新标签 bootstrap 失败（后续多标签保持拦截）: instance_id={} target={} 原因={}",
                self.instance_id,
                target_id,
                reason,
            )
            return False, reason
        self.bootstrap_sessions[target_id] = session_id
        self.bootstrap_ok += 1
        logger.info(
            "新标签指纹已下发: instance_id={} target={} session={} scripts={}",
            self.instance_id,
            target_id,
            session_id,
            len(payload.get("init_scripts") or ()),
        )
        return True, ""

    async def close_bootstrapped_target(self, target_id: str) -> None:
        """bootstrap 失败时关掉刚建出来的标签（不让它带着空白指纹留下）。"""
        session_id = self.bootstrap_sessions.pop(target_id, None)
        if session_id:
            self.own_sessions.discard(session_id)
        observation = self._observation
        if observation is None:
            return
        try:
            await observation.send(
                "Target.closeTarget", {"targetId": target_id},
                timeout=BOOTSTRAP_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - 收尾失败只记日志
            logger.debug("关闭 bootstrap 失败标签失败（忽略）: {}", type(exc).__name__)

    def stats(self) -> dict[str, Any]:
        """实例中转统计（/healthz、诊断与测试用）。"""
        screencast = self.screencast
        return {
            "instance_id": self.instance_id,
            "clients": len(self.clients),
            "actions": self.actions,
            "frames": self.frames,
            "targets": len(self.targets),
            "main_target_id": self.main_target_id,
            "overlay": self.painter.stats(),
            "screencast": screencast.stats() if screencast is not None else None,
            "screencast_error": self.screencast_error,
            "multi_tab": {
                "enabled": self.relay.allow_multi_tab,
                "broken": self.multi_tab_broken,
                "bootstrapped": self.bootstrap_ok,
                "failures": self.bootstrap_failures,
                "sessions": len(self.bootstrap_sessions),
                "bootstrap_ready": bool(self.bootstrap),
            },
            "own_sessions": sorted(self.own_sessions),
            "closed": self._closed,
        }

    # ------------------------------------------------------------------ 观测连接
    def _on_observation_event(self, message: dict[str, Any]) -> None:
        """观测连接事件：screencast 帧 + bootstrap session 清理。"""
        method = str(message.get("method") or "")
        session_id = message.get("sessionId")
        params = message.get("params") or {}
        if method in {"Target.detachedFromTarget", "Target.targetDestroyed"}:
            self._forget_bootstrap(params)
            return
        if method != "Page.screencastFrame":
            return
        if session_id and str(session_id) not in self.own_sessions:
            return
        queue = self._frames
        if queue is None:
            return
        try:
            queue.put_nowait((dict(message.get("params") or {}), session_id))
        except asyncio.QueueFull:
            logger.debug("screencast 帧积压，丢弃当前帧: instance_id={}", self.instance_id)

    def _forget_bootstrap(self, params: Mapping[str, Any]) -> None:
        """target / session 关闭后清掉 bootstrap 归属（幂等）。"""
        target_id = str(params.get("targetId") or "")
        if target_id:
            self.bootstrap_sessions.pop(target_id, None)
        session_id = str(params.get("sessionId") or "")
        if session_id:
            self.own_sessions.discard(session_id)
            for target, bound in list(self.bootstrap_sessions.items()):
                if bound == session_id:
                    self.bootstrap_sessions.pop(target, None)

    def _on_observation_closed(self) -> None:
        """观测连接断开：screencast 不可用，并把「浏览器已断」上报给 manager。"""
        self.screencast_error = self.screencast_error or "观测连接已断开"
        self._schedule_browser_lost()

    async def _frame_loop(self) -> None:
        """串行处理 screencast 帧（ack 节流在这里发生）。"""
        queue = self._frames
        if queue is None:  # pragma: no cover - start_observation 先建队列
            return
        try:
            while True:
                params, session_id = await queue.get()
                screencast = self.screencast
                if screencast is None:
                    continue
                await screencast.handle_frame(params, session_id=session_id)
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("screencast 帧处理退出: {}", type(exc).__name__)

    def _publish_status(self) -> None:
        """推一条观察台状态（controller 是否在线 / 在线客户端数）。

        实例已经进入终态（closed / failed / expired）时不再推：浏览器崩溃后客户端
        断开也会走到这里，若再发一条 status=ready 会覆盖 UI 的失败徽章。
        """
        if self._closed:
            return
        getter = getattr(self.manager, "get", None)
        if callable(getter):
            view: Any = None
            try:
                view = getter(self.instance_id)
            except Exception as exc:  # noqa: BLE001 - 状态查询失败按未终态处理
                logger.debug("查询实例状态失败（忽略）: {}", type(exc).__name__)
            if isinstance(view, Mapping) and str(view.get("status") or "") in {
                "closed",
                "failed",
                "expired",
            }:
                return
        publisher = getattr(self.manager, "publish_status", None)
        if not callable(publisher):
            return
        controller = any(
            str(getattr(client, "role", "")) == "controller" for client in self.clients.values()
        )
        try:
            publisher(
                self.instance_id,
                "ready",
                controller_connected=controller,
                clients=len(self.clients),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("状态广播失败（忽略）: {}", type(exc).__name__)


def _runtime_target_id(runtime: Any) -> str | None:
    """从驱动页面对象上取 Chrome targetId（nodriver: page._tab.target.targetId）。

    实例的启动器会在 about:blank 业务页之外额外保留一个锚点 tab（nodriver 的内存
    优化），两个 target 的 url 都是 about:blank；只按 url 匹配会挑错页面，导致
    screencast 采到锚点窗口（视口与设备记录不一致）。所以优先用驱动页面的真实
    targetId 定位主标签。
    """
    page = getattr(runtime, "page", None)
    if page is None:
        return None
    for path in (
        ("_tab", "target", "targetId"),
        ("_tab", "target", "target_id"),
        ("target", "targetId"),
        ("_target", "targetId"),
    ):
        node: Any = page
        for attribute in path:
            node = getattr(node, attribute, None)
            if node is None:
                break
        if isinstance(node, str) and node.strip():
            return node.strip()
    return None


def _pick_page_target(infos: list[Mapping[str, Any]], runtime: Any) -> Mapping[str, Any] | None:
    """从 Target.getTargets 结果里挑主标签。

    优先级：驱动页面的真实 targetId > 与 runtime.page.url 一致的 page > about:blank
    （实例启动后主页面就是 about:blank）> 第一个非 devtools 的 page。
    """
    pages = [
        info
        for info in infos
        if str(info.get("type") or "") == "page"
        and not str(info.get("url") or "").startswith("devtools://")
    ]
    if not pages:
        return None
    target_id = _runtime_target_id(runtime)
    if target_id:
        for info in pages:
            if str(info.get("targetId") or "") == target_id:
                return info
    page_url = str(getattr(getattr(runtime, "page", None), "url", "") or "")
    if page_url:
        for info in pages:
            if str(info.get("url") or "") == page_url:
                return info
    for info in pages:
        if str(info.get("url") or "") in {"about:blank", ""}:
            return info
    return pages[0]


# --------------------------------------------------------------------------- #
# 单条客户端连接
# --------------------------------------------------------------------------- #


class _ClientSession:
    """一条已鉴权的 CDP 客户端连接（独立上游连接 + id 重映射 + 策略 + 限速）。"""

    def __init__(self, relay: CdpRelay, bridge: _InstanceBridge, binding: Any) -> None:
        self.relay = relay
        self.bridge = bridge
        self.binding = binding
        self.ws = binding.websocket
        self.instance_id = binding.instance_id
        self.client_id = binding.client_id
        self.role = str(binding.role or "controller").strip().lower() or "controller"
        self.admin = ADMIN_SCOPE in set((binding.principal or {}).get("scopes") or ())
        self.policy: CdpPolicy = relay.policy
        self.messages_in = 0
        self.messages_out = 0
        self.denied = 0
        self.rate_limited = 0
        self.dropped_events = 0
        self.dropped_messages = 0
        self._limiter = _RateLimiter(relay.rate_limit, clock=relay.clock)
        self._next_relay_id = 0
        self._requests: OrderedDict[int, int] = OrderedDict()
        self._methods: dict[int, str] = {}
        self._attach_targets: dict[int, str] = {}
        self._sessions: dict[str, str] = {}
        self._cursor: tuple[float, float] | None = None
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=SEND_QUEUE_SIZE)
        self._writer: asyncio.Task | None = None
        #: 挂起的 Target.createTarget 响应（等新标签 bootstrap 完成再回给客户端）
        self._deferred_tasks: set[asyncio.Task] = set()
        self._upstream: _CdpConnection | None = None
        self._closing = False
        self.closed_reason: str | None = None

    # ------------------------------------------------------------------ 主循环
    async def run(self) -> None:
        """接管连接直到客户端断开或出错（异常不外抛，只记状态）。"""
        if not await self._verify_ticket():
            return
        url = self.relay.upstream_url(self.bridge.runtime)
        if not url:
            await self._fail(CLOSE_INTERNAL, "实例没有可用的 Chrome CDP 端点")
            return
        try:
            transport = await self.relay.connect(url)
        except Exception as exc:  # noqa: BLE001 - 上游连不上：明确关闭原因
            logger.warning(
                "CDP 上游连接失败: instance_id={} error={}",
                self.instance_id,
                type(exc).__name__,
            )
            await self._fail(CLOSE_INTERNAL, "连接 Chrome CDP 失败：" + type(exc).__name__)
            return
        self._upstream = _CdpConnection(
            transport,
            on_event=self._on_upstream_message,
            on_close=self._on_upstream_closed,
            clock=self.relay.clock,
        )
        await self._upstream.start()
        self._writer = asyncio.create_task(self._write_loop(), name="cdp-client-writer")
        await self.bridge.attach(self)
        try:
            await self._read_client_loop()
        finally:
            await self._cleanup()

    async def _verify_ticket(self) -> bool:
        """二次校验实例票据（manager 已校验；这里防止 ticket 中途被轮换）。"""
        ticket = _query_param(self.ws, "ticket")
        if not ticket:
            return True
        verifier = getattr(self.relay.manager, "verify_ticket", None)
        if not callable(verifier):
            return True
        try:
            valid = bool(verifier(self.instance_id, ticket))
        except Exception:  # noqa: BLE001
            valid = False
        if valid:
            return True
        await self._fail(CLOSE_POLICY, "实例票据无效或已过期")
        return False

    async def _read_client_loop(self) -> None:
        """读客户端消息（带空闲断开，FR-2.8 默认 120s）。"""
        idle = self.relay.idle_seconds
        while True:
            try:
                message = await asyncio.wait_for(self.ws.receive(), timeout=idle)
            except TimeoutError:
                self.closed_reason = "idle_timeout"
                await self.close_ws(CLOSE_GOING_AWAY, "idle timeout")
                return
            except asyncio.CancelledError:  # pragma: no cover - 正常取消
                raise
            except Exception:  # noqa: BLE001 - 客户端断开
                return
            if not isinstance(message, Mapping):
                continue
            if message.get("type") == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:
                raw = message.get("bytes")
                if raw is None:
                    continue
                text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            await self._on_client_text(str(text))

    # ------------------------------------------------------------------ 客户端消息
    async def _on_client_text(self, text: str) -> None:
        """处理一条客户端 CDP 消息：限速 -> 策略 -> 动作 -> 重映射转发。"""
        self.messages_in += 1
        if len(text.encode("utf-8", "ignore")) > MAX_MESSAGE_BYTES:
            self.dropped_messages += 1
            await self._fail(CLOSE_TOO_BIG, "单条 CDP 消息超过 8MB")
            return
        try:
            message = json.loads(text)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return
        request_id = message.get("id")
        session_id = message.get("sessionId")
        params = message.get("params")
        if not isinstance(params, Mapping):
            params = {}
        if isinstance(request_id, int) and not self._limiter.allow():
            self.rate_limited += 1
            logger.warning(
                "CDP 客户端超过 200 msg/s，断开: instance_id={} client_id={}",
                self.instance_id,
                self.client_id,
            )
            await self._fail(CLOSE_POLICY, "超过每连接 200 msg/s 限制")
            return
        decision = self.policy.evaluate(
            method,
            role=self.role,
            params=params,
            main_target_id=self.bridge.main_target_id,
            admin=self.admin,
        )
        if not decision.allowed:
            await self._deny(decision, request_id=request_id, session_id=session_id)
            return
        if method == "Target.createTarget" and self.bridge.multi_tab_broken:
            await self._deny(
                PolicyDecision(
                    allowed=False,
                    method=method,
                    reason="上一次新标签指纹 bootstrap 失败，多标签创建已暂停（fail closed）",
                    err_code="cdp_policy_denied",
                    hint=(
                        "检查 relay 日志（新标签 bootstrap）后重启实例；"
                        "或设置 KUNKUN_INSTANCE_ALLOW_MULTI_TAB=0 回到 P0 单主标签"
                    ),
                ),
                request_id=request_id,
                session_id=session_id if isinstance(session_id, str) else None,
            )
            return
        self._touch()
        action = action_from_cdp(
            method,
            params,
            target_id=self._target_of(session_id),
            point=self._cursor,
        )
        if action is not None:
            if action.get("x") is not None and action.get("y") is not None:
                self._cursor = (float(action["x"]), float(action["y"]))
            await self.bridge.on_action(action)
        if method in SCRIPT_INJECTION_METHODS:
            # FR-2.2：默认放行脚本注入（Playwright / Puppeteer 的 utility script），
            # 但落一条 script 审计动作（只存摘要，不回显脚本内容）。
            self.bridge.publish_action(
                {
                    "source": "ai",
                    "kind": "script",
                    "label": "注入新文档脚本",
                    "method": method,
                    "target_id": self._target_of(session_id),
                    "digest": hashlib.sha256(
                        str(params.get("source") or "").encode("utf-8", "ignore")
                    ).hexdigest()[:16],
                }
            )
        rewritten = rewrite_target_filter(method, params)
        await self._forward(
            method,
            rewritten or params,
            request_id=request_id,
            session_id=session_id,
            raw=text,
            rewritten=rewritten is not None,
        )

    async def _deny(
        self,
        decision: PolicyDecision,
        *,
        request_id: Any = None,
        session_id: str | None = None,
    ) -> None:
        """回 CDP error（-32601），连接不断，并记一条 denied 动作（FR-6.5 审计）。"""
        self.denied += 1
        self._enqueue_text(
            policy_error_message(
                decision,
                request_id=request_id,
                session_id=session_id if isinstance(session_id, str) else None,
            )
        )
        try:
            self.bridge.manager.publish_action(
                self.instance_id,
                {
                    "source": "ai",
                    "kind": "denied",
                    "label": decision.method,
                    "method": decision.method,
                    "target_id": self.bridge.main_target_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - 审计失败不影响拒绝
            logger.debug("策略拒绝审计失败（忽略）: {}", type(exc).__name__)

    async def _forward(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        request_id: Any,
        session_id: Any,
        raw: str,
        rewritten: bool = False,
    ) -> None:
        """转发一条命令给上游（有 id 时重映射；无 id 且未改写时原样透传）。"""
        upstream = self._upstream
        if upstream is None:
            return
        if not isinstance(request_id, int):
            if rewritten:
                body: dict[str, Any] = {"method": method, "params": dict(params)}
                if isinstance(session_id, str) and session_id:
                    body["sessionId"] = session_id
                await upstream.send_raw(json.dumps(body, ensure_ascii=False))
            else:
                await upstream.send_raw(raw)
            self.messages_out += 1
            return
        self._next_relay_id += 1
        relay_id = self._next_relay_id
        self._requests[relay_id] = request_id
        self._methods[relay_id] = method
        if method == "Target.attachToTarget":
            self._attach_targets[relay_id] = str(params.get("targetId") or "")
        while len(self._requests) > MAX_PENDING_REQUESTS:
            stale_id, _stale_client_id = self._requests.popitem(last=False)
            self._methods.pop(stale_id, None)
            self._attach_targets.pop(stale_id, None)
        payload: dict[str, Any] = {
            "id": relay_id,
            "method": method,
            "params": dict(params),
        }
        if isinstance(session_id, str) and session_id:
            payload["sessionId"] = session_id
        await upstream.send_raw(json.dumps(payload, ensure_ascii=False))
        self.messages_out += 1

    # ------------------------------------------------------------------ 上游消息
    def _on_upstream_message(self, message: dict[str, Any]) -> None:
        """上游消息分发：响应回给发起者，事件按 session 归属过滤后回传。"""
        relay_id = message.get("id")
        if isinstance(relay_id, int) and "method" not in message:
            self._route_response(message, relay_id)
            return
        method = str(message.get("method") or "")
        session_id = message.get("sessionId")
        if not self._visible_target_event(method, message.get("params") or {}):
            # P0 只暴露主标签：锚点 tab 的创建 / 附加事件不发给客户端
            self.dropped_events += 1
            return
        if session_id:
            session_key = str(session_id)
            if session_key in self.bridge.own_sessions:
                self.dropped_events += 1
                return
            if session_key not in self._sessions:
                if method == "Target.attachedToTarget":
                    params = message.get("params") or {}
                    info = params.get("targetInfo") or {}
                    child = str(params.get("sessionId") or session_key)
                    self._claim_session(child, str(info.get("targetId") or ""))
                elif not method.startswith("Target."):
                    self.dropped_events += 1
                    return
        elif method == "Target.attachedToTarget":
            params = message.get("params") or {}
            info = params.get("targetInfo") or {}
            child = str(params.get("sessionId") or "")
            if child:
                self._claim_session(child, str(info.get("targetId") or ""))
        self._track_target(method, message.get("params") or {})
        self._enqueue(message)

    def _route_response(self, message: dict[str, Any], relay_id: int) -> None:
        """把上游响应回给发起它的客户端（id 还原）。"""
        original_id = self._requests.pop(relay_id, None)
        if original_id is None:
            return
        method = self._methods.pop(relay_id, "")
        payload = dict(message)
        payload["id"] = original_id
        if method == "Target.getTargets":
            self._filter_targets(payload)
        if method == "Target.attachToTarget":
            result = payload.get("result") or {}
            attached_session = result.get("sessionId") if isinstance(result, Mapping) else None
            target_id = self._attach_targets.pop(relay_id, "")
            if attached_session:
                self._claim_session(str(attached_session), target_id)
        if method == "Browser.getVersion":
            result = payload.get("result") or {}
            product = result.get("product") if isinstance(result, Mapping) else None
            if isinstance(product, str) and product.strip():
                self.bridge.set_browser_version(product.strip())
        if method == "Target.createTarget":
            result = payload.get("result") or {}
            target_id = (
                str(result.get("targetId") or "") if isinstance(result, Mapping) else ""
            )
            if target_id:
                # FR-2.11：先把响应挂起，bootstrap 完成后再交回客户端
                self._defer_create_target(payload, target_id)
                return
        self._enqueue(payload)

    def _defer_create_target(self, payload: dict[str, Any], target_id: str) -> None:
        """挂起 Target.createTarget 响应，等新标签 bootstrap 完成再回给客户端。"""
        task = asyncio.create_task(
            self._finish_create_target(payload, target_id),
            name="cdp-create-target-bootstrap",
        )
        self._deferred_tasks.add(task)
        task.add_done_callback(self._deferred_tasks.discard)

    async def _finish_create_target(
        self, payload: dict[str, Any], target_id: str
    ) -> None:
        """bootstrap 成功 -> 原样回响应；失败 -> 关标签 + 明确 CDP error。"""
        ok, reason = await self.bridge.bootstrap_target(target_id)
        if ok:
            self._enqueue(payload)
            return
        await self.bridge.close_bootstrapped_target(target_id)
        frame: dict[str, Any] = {
            "id": payload.get("id"),
            "error": {
                "code": -32601,
                "message": "新标签指纹 bootstrap 失败，已关闭该标签：" + reason,
                "data": {
                    "err_code": "cdp_policy_denied",
                    "method": "Target.createTarget",
                    "reason": reason,
                    "retriable": True,
                    "hint": (
                        "确认实例仍 ready 且 relay 观测连接正常；后续 Target.createTarget "
                        "会保持拦截，重启实例可恢复"
                    ),
                },
            },
        }
        if isinstance(payload.get("sessionId"), str):
            frame["sessionId"] = payload["sessionId"]
        self._enqueue(frame)

    def _visible_target_event(self, method: str, params: Mapping[str, Any]) -> bool:
        """target 相关事件是否可见（P0 隐藏主标签之外的 page）。"""
        if method not in {
            "Target.targetCreated",
            "Target.targetInfoChanged",
            "Target.attachedToTarget",
        }:
            return True
        info = params.get("targetInfo")
        if not isinstance(info, Mapping):
            return True
        return self.bridge.is_visible_target(info.get("targetId"), info.get("type"))

    def _filter_targets(self, payload: dict[str, Any]) -> None:
        """过滤 Target.getTargets 的响应（只留主标签，FR-2.11）。"""
        result = payload.get("result")
        if not isinstance(result, dict):
            return
        infos = result.get("targetInfos")
        if not isinstance(infos, list):
            return
        result["targetInfos"] = [
            info
            for info in infos
            if not isinstance(info, Mapping)
            or self.bridge.is_visible_target(info.get("targetId"), info.get("type"))
        ]

    def _claim_session(self, session_id: str, target_id: str) -> None:
        """登记 session -> 目标归属（同时写入 bridge 的全局归属表）。"""
        if not session_id:
            return
        self._sessions[session_id] = target_id or self.bridge.main_target_id or ""
        self.bridge.claim_session(session_id, self.client_id)

    def _track_target(self, method: str, params: Mapping[str, Any]) -> None:
        """维护 target 映射表（targetCreated / targetInfoChanged / destroyed / attached）。"""
        if method in {"Target.targetCreated", "Target.targetInfoChanged"}:
            info = params.get("targetInfo")
            if isinstance(info, Mapping):
                self.bridge.note_target(info)
        elif method == "Target.targetDestroyed":
            self.bridge.drop_target(params.get("targetId"))
        elif method == "Target.attachedToTarget":
            info = params.get("targetInfo")
            if isinstance(info, Mapping):
                self.bridge.note_target(info)
        elif method == "Target.detachedFromTarget":
            session_key = str(params.get("sessionId") or "")
            if session_key:
                self._sessions.pop(session_key, None)
                self.bridge.release_session(session_key)

    def _target_of(self, session_id: Any) -> str | None:
        """动作归属的 targetId（无 session 时用主标签）。"""
        if isinstance(session_id, str) and session_id:
            return self._sessions.get(session_id) or self.bridge.main_target_id
        return self.bridge.main_target_id

    def _on_upstream_closed(self) -> None:
        """上游断开：关闭客户端（manager 侧会把实例推向 failed）。"""
        if self._closing:
            return
        self.closed_reason = "upstream_closed"
        self.bridge._schedule_browser_lost()

        def _schedule() -> None:
            task = asyncio.create_task(self.close_ws(CLOSE_INTERNAL, "浏览器 CDP 连接已断开"))
            self._background = task

        try:
            _schedule()
        except RuntimeError:  # pragma: no cover - 无事件循环
            pass

    # ------------------------------------------------------------------ 客户端写出
    def _enqueue(self, payload: Mapping[str, Any]) -> None:
        """把上游消息排进客户端发送队列（队列满时丢最旧）。"""
        self._enqueue_text(json.dumps(payload, ensure_ascii=False))

    def _enqueue_text(self, text: str) -> None:
        """把一段 JSON 文本排进客户端发送队列（满时丢最旧）。"""
        if self._queue.full():
            try:
                self._queue.get_nowait()
                self.dropped_messages += 1
            except asyncio.QueueEmpty:  # pragma: no cover - 并发兜底
                pass
        try:
            self._queue.put_nowait(text)
        except asyncio.QueueFull:  # pragma: no cover - 并发兜底
            self.dropped_messages += 1

    async def _write_loop(self) -> None:
        """串行写客户端（保证 upstream 事件顺序与 id 还原顺序一致）。"""
        try:
            while True:
                text = await self._queue.get()
                if text is None:
                    return
                await self.ws.send_text(text)
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception:  # noqa: BLE001 - 客户端断开
            return

    # ------------------------------------------------------------------ 关闭
    def _touch(self) -> None:
        """刷新实例活跃时间并续租 controller 租约（FR-2.6：输入即续租）。"""
        toucher = getattr(self.binding, "touch", None)
        if callable(toucher):
            try:
                toucher()
                return
            except Exception as exc:  # noqa: BLE001
                logger.debug("续租失败（忽略）: {}", type(exc).__name__)
        touch = getattr(self.relay.manager, "touch", None)
        if callable(touch):
            try:
                touch(self.instance_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug("刷新实例活跃时间失败（忽略）: {}", type(exc).__name__)

    async def _fail(self, code: int, message: str) -> None:
        """关闭连接前尽量告知原因（relay 已无法回 HTTP 状态）。"""
        self._enqueue_text(
            json.dumps(
                {
                    "method": "KunkunRelay.error",
                    "params": {"message": message, "err_code": "cdp_connection_closed"},
                },
                ensure_ascii=False,
            )
        )
        await self.close_ws(code, message)

    async def close_ws(self, code: int, reason: str) -> None:
        """关闭客户端 ws（幂等；由 manager 的 finally 负责注销客户端与租约）。"""
        if self._closing:
            return
        self._closing = True
        self.closed_reason = self.closed_reason or reason
        try:
            await self.ws.close(code=code, reason=str(reason)[:120])
        except Exception as exc:  # noqa: BLE001 - 连接已断时忽略
            logger.debug("关闭 CDP 客户端失败（忽略）: {}", type(exc).__name__)

    async def _cleanup(self) -> None:
        """收尾：停写循环、关上游、从桥里摘掉自己。"""
        self._closing = True
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:  # pragma: no cover - 队列满时直接取消写循环
            pass
        writer = self._writer
        self._writer = None
        if writer is not None and not writer.done():
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
        deferred = list(self._deferred_tasks)
        self._deferred_tasks.clear()
        for task in deferred:
            if not task.done():
                task.cancel()
        if deferred:
            await asyncio.gather(*deferred, return_exceptions=True)
        upstream = self._upstream
        self._upstream = None
        if upstream is not None:
            await upstream.close()
        try:
            await self.bridge.detach(self)
        except Exception as exc:  # noqa: BLE001
            logger.debug("注销 CDP 客户端失败（忽略）: {}", type(exc).__name__)


def direct_metadata_of(session: Any) -> dict[str, Any] | None:
    """从 LaunchedSession 取 direct 调试元数据（不可用返回 None）。

    manager 侧（backend-core）读取的正是 session.direct_endpoint / direct_available，
    这里给 relay 与测试一个同口径入口，避免两套 URL 拼装逻辑。
    """
    if session is None or not bool(getattr(session, "direct_available", False)):
        return None
    endpoint = getattr(session, "direct_endpoint", None)
    websocket_url = str(getattr(endpoint, "websocket_url", "") or "")
    http_url = str(getattr(endpoint, "http_url", "") or "")
    if not websocket_url or not http_url:
        return None
    return {
        "mode": "direct",
        "role": "controller",
        "protocol": "1.3",
        "ws_url": websocket_url,
        "http_url": http_url,
        "discovery_url": http_url,
        "ticket": None,
        "ticket_expires_at": None,
        "warning": (
            "direct 为调试模式：直连 Chrome 调试端口（仅回环），"
            "无票据 / 策略 / 审计 / 光标，生产请用 relay"
        ),
    }


def _query_param(websocket: Any, name: str) -> str | None:
    """从 ws 的 query_params 里取一个查询参数（没有返回 None）。"""
    params = getattr(websocket, "query_params", None)
    if params is None:
        return None
    try:
        value = params.get(name)
    except Exception:  # noqa: BLE001
        return None
    return None if value is None else str(value)


# --------------------------------------------------------------------------- #
# relay（manager 挂载入口）
# --------------------------------------------------------------------------- #


class CdpRelay:
    """CDP 中转：每个实例一个桥，每个客户端一条上游连接。"""

    def __init__(
        self,
        manager: Any,
        *,
        connect: Callable[[str], Awaitable[Any]] | None = None,
        policy: CdpPolicy | None = None,
        clock: Callable[[], float] | None = None,
        screencast_options: ScreencastOptions | None = None,
        rate_limit: int = DEFAULT_RATE_LIMIT,
        idle_seconds: float | None = None,
        auto_screencast: bool = True,
        allow_multi_tab: bool | None = None,
        hide_secondary_pages: bool | None = None,
        hide_tab_targets: bool = True,
    ) -> None:
        self.manager = manager
        self._connect = connect or _default_connect
        self.clock = clock or time.monotonic
        settings = getattr(manager, "settings", None)
        if allow_multi_tab is None:
            allow_multi_tab = bool(getattr(settings, "instance_allow_multi_tab", False))
        self.allow_multi_tab = bool(allow_multi_tab)
        if policy is None:
            self.policy = CdpPolicy.from_settings(
                settings, allow_multi_tab=self.allow_multi_tab
            )
        else:
            # 外部注入的策略也要跟随实例的多标签开关，避免出现「relay 放行 / 策略拦截」
            self.policy = policy.with_multi_tab(self.allow_multi_tab)
        self.screencast_options = screencast_options or ScreencastOptions()
        self.auto_screencast = bool(auto_screencast)
        self.rate_limit = int(rate_limit)
        self.max_connections = int(
            getattr(settings, "instance_max_connections", 4) or 4
        )
        configured_idle = getattr(settings, "instance_cdp_idle_seconds", None)
        self.idle_seconds = float(
            idle_seconds
            if idle_seconds is not None
            else (configured_idle or DEFAULT_IDLE_SECONDS)
        )
        #: 是否对客户端隐藏 Chrome 的 tab 目标（FR-2.2）：隐藏后客户端只看到页面
        #: target，配合 rewrite_target_filter 走「老版 Chrome」的 attach 语义，
        #: Puppeteer / chrome-devtools-mcp 才能正常握手；置 False 仅用于协议调试。
        self.hide_tab_targets = bool(hide_tab_targets)
        #: 与多标签联动（FR-2.7 / FR-2.11）：关闭多标签时只暴露主标签
        self.hide_secondary_pages = (
            not self.allow_multi_tab
            if hide_secondary_pages is None
            else bool(hide_secondary_pages)
        )
        self._bridges: dict[str, _InstanceBridge] = {}
        self._lock = asyncio.Lock()
        self.started_at = time.time()

    # ------------------------------------------------------------------ 连接
    async def connect(self, url: str) -> Any:
        """建立一条上游 CDP 连接（默认 websockets；测试可注入 connect 工厂）。"""
        return await self._connect(url)

    # ------------------------------------------------------------------ 契约
    @property
    def available(self) -> bool:
        """relay 已就绪（模块加载成功即 True）。"""
        return True

    async def handle_cdp(self, binding: Any) -> None:
        """接管一条已鉴权、已 accept 的 CDP 连接，直到客户端断开。"""
        bridge = await self._bridge_for(binding.instance_id, binding.runtime)
        if bridge.closed:
            await binding.websocket.close(code=CLOSE_GOING_AWAY, reason="instance closed")
            return
        if len(bridge.clients) >= self.max_connections:
            logger.warning(
                "CDP 连接数超限: instance_id={} clients={} max={}",
                binding.instance_id,
                len(bridge.clients),
                self.max_connections,
            )
            try:
                await binding.websocket.close(code=CLOSE_TRY_AGAIN, reason="connection limit")
            except Exception as exc:  # noqa: BLE001 - 连接可能已断
                logger.debug("连接数超限时关闭失败（忽略）: {}", type(exc).__name__)
            return
        session = _ClientSession(self, bridge, binding)
        await session.run()

    async def on_instance_ready(self, runtime: Any) -> None:
        """实例就绪：预热观测连接（首帧尽量在 1s 内出现，FR-4.1）。"""
        bridge = await self._bridge_for(runtime.instance_id, runtime)
        try:
            await asyncio.wait_for(
                bridge.start_observation(), timeout=OBSERVATION_TIMEOUT_SECONDS
            )
        except TimeoutError:
            bridge.screencast_error = "观测连接超时"
            logger.info("观测连接超时: instance_id={}", runtime.instance_id)
        except Exception as exc:  # noqa: BLE001 - 观测失败不影响 CDP 转发
            bridge.screencast_error = type(exc).__name__
            logger.info(
                "观测连接初始化失败: instance_id={} error={}",
                runtime.instance_id,
                type(exc).__name__,
            )

    async def on_instance_closing(self, instance_id: str) -> None:
        """实例关闭：断开所有客户端与观测连接（不自动复活）。"""
        bridge = self._bridges.pop(str(instance_id), None)
        if bridge is not None:
            await bridge.close(reason="instance_closed")

    # ------------------------------------------------------------------ 诊断
    async def _bridge_for(self, instance_id: str, runtime: Any) -> _InstanceBridge:
        """取 / 建实例桥（并发安全）。"""
        key = str(instance_id)
        async with self._lock:
            bridge = self._bridges.get(key)
            if bridge is None:
                bridge = _InstanceBridge(self, key, runtime)
                self._bridges[key] = bridge
            return bridge

    def bridge(self, instance_id: str) -> _InstanceBridge | None:
        """取实例桥（测试 / 诊断用）。"""
        return self._bridges.get(str(instance_id))

    def stats(self, instance_id: str | None = None) -> dict[str, Any]:
        """统计信息：指定实例返回它的桥统计，否则返回全局概览。"""
        if instance_id is not None:
            bridge = self._bridges.get(str(instance_id))
            return bridge.stats() if bridge is not None else {}
        return {
            "available": self.available,
            "instances": len(self._bridges),
            "rate_limit": self.rate_limit,
            "idle_seconds": self.idle_seconds,
            "max_connections": self.max_connections,
            "hide_secondary_pages": self.hide_secondary_pages,
            "policy": {
                "admin_allow": sorted(self.policy.admin_allow),
                "deny_extra": sorted(self.policy.deny_extra),
            },
        }

    def target_map(self, instance_id: str) -> dict[str, dict[str, Any]]:
        """实例的 target 映射表（P1 多标签 / 发现端点扩展用）。"""
        bridge = self._bridges.get(str(instance_id))
        return dict(bridge.targets) if bridge is not None else {}

    def direct_metadata(self, instance_id: str) -> dict[str, Any] | None:
        """direct 调试模式的 CDP 元数据（仅回环；不可用返回 None）。

        与 manager 的 cdp 块对齐：direct 直连 Chrome 随机 remote-debugging-port，
        无票据 / 无策略 / 无审计 / 无光标（§4.2 FR-2.3），实例关闭即失效。
        """
        bridge = self._bridges.get(str(instance_id))
        session = getattr(bridge.runtime, "session", None) if bridge is not None else None
        return direct_metadata_of(session)

    def upstream_url(self, runtime: Any) -> str | None:
        """Chrome 浏览器级 CDP ws 地址（runtime.browser_ws_url -> 驱动 cdp_endpoint）。"""
        url = getattr(runtime, "browser_ws_url", None)
        if isinstance(url, str) and url.strip():
            return url.strip()
        driver = getattr(runtime, "driver", None)
        endpoint = getattr(driver, "cdp_endpoint", None)
        if isinstance(endpoint, str) and endpoint.strip():
            return endpoint.strip()
        websocket_url = getattr(endpoint, "websocket_url", None)
        if isinstance(websocket_url, str) and websocket_url.strip():
            return websocket_url.strip()
        return None

    async def shutdown(self) -> None:
        """关闭全部实例桥（服务停止 / 测试收尾用）。"""
        for instance_id in list(self._bridges):
            bridge = self._bridges.pop(instance_id, None)
            if bridge is not None:
                await bridge.close(reason="relay_shutdown")


def build_relay(manager: Any) -> CdpRelay:
    """manager 的 relay 工厂（RELAY_FACTORY_NAME 指向本函数）。"""
    return CdpRelay(manager)
