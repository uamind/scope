"""CDP 中继 / 策略 / 票据 / 光标 / screencast 单元测试（2026-11-26 实例需求 §4.2 / §4.4 / §7 / 附录 A）。

覆盖面（全部用假 ws / 假上游连接 / 假事件总线，不启动真 Chrome）：

1. 策略表：默认拦截集合、-32601 错误帧、observer 只读、admin 白名单、主标签关闭；
2. 票据：relay 二次校验失败即关闭；有效票据继续；
3. session 过滤：自身 screencast session 不发给客户端、别人的 session 事件丢弃、
   自己 attach 出来的 session 事件放行；
4. 输入拦截：Input.* / Page.navigate / Runtime.evaluate -> instance.action（kind/x/y/标签）；
5. id 重映射：两个客户端同时用 id=1 不串号；响应 id 还原；
6. 限速与上限：201 msg/s 断开（1008）、单消息上限（1009）、空闲断开（1001）、
   上游断开（1011）、observer 输入被拒；
7. overlay：22px / 190ms / 550ms / 2.2s 常量、内联样式 + WAAPI、单节点幂等、
   同位置去重、导航重置、page/viewer/off 三模式；
8. screencast：11 字段齐全、缺 device_* / dpr 的退化、帧队列上限 2、ack 节流、
   pause/resume；
9. relay 契约：build_relay / available / upstream_url 回落 / on_instance_ready 预热观测 /
   on_instance_closing 断开客户端。
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from api_service.instances.cdp_policy import (
    ADMIN_ALLOW_ENV,
    ADMIN_ONLY_METHODS,
    CDP_POLICY_ERR_CODE,
    DENIED_METHODS,
    POLICY_ERROR_CODE,
    CdpPolicy,
    PolicyDecision,
    parse_admin_allow,
    policy_error_message,
)
from api_service.instances.cdp_relay import (
    CLOSE_GOING_AWAY,
    CLOSE_INTERNAL,
    CLOSE_POLICY,
    CLOSE_TOO_BIG,
    MAX_MESSAGE_BYTES,
    CdpRelay,
    action_from_cdp,
    build_relay,
)
from api_service.instances.manager import RelayBinding
from api_service.instances.overlay import (
    BUBBLE_MAX_WIDTH_PX,
    BUBBLE_MS,
    CURSOR_EASING,
    CURSOR_MOVE_MS,
    CURSOR_SIZE_PX,
    CURSOR_Z_INDEX,
    DEDUPE_WINDOW_MS,
    RIPPLE_MS,
    RIPPLE_SIZE_PX,
    CursorPainter,
    action_to_visual,
    build_clear_script,
    build_paint_script,
    cursor_node_id,
    format_label,
)
from api_service.instances.screencast import (
    FRAME_FIELDS,
    FrameBuffer,
    Screencast,
    ScreencastOptions,
    frame_payload,
)

# --------------------------------------------------------------------------- #
# 夹具：假 manager / 假 ws / 假上游连接 / 假页面
# --------------------------------------------------------------------------- #


class FakeManager:
    """只实现 relay 用到的那几个 manager 成员。"""

    def __init__(self, *, ticket_valid: bool = True, **settings: Any) -> None:
        self.actions: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        self.statuses: list[dict[str, Any]] = []
        self.version: str | None = None
        self.touched = 0
        self.leases = 0
        self.ticket_valid = ticket_valid
        self.lost: list[dict[str, Any]] = []
        self.view_status: str | None = None
        self.settings = SimpleNamespace(
            instance_max_connections=settings.get("instance_max_connections", 4)
        )

    def publish_action(self, instance_id: str, action: dict[str, Any]) -> dict[str, Any]:
        payload = {"seq": len(self.actions) + 1, "instance_id": instance_id}
        payload.update({key: value for key, value in action.items() if value is not None})
        self.actions.append(payload)
        return payload

    def publish_frame(self, instance_id: str, frame: dict[str, Any]) -> None:
        self.frames.append(dict(frame))

    def publish_status(self, instance_id: str, status: str, **extra: Any) -> None:
        self.statuses.append({"instance_id": instance_id, "status": status, **extra})

    def touch(self, instance_id: str) -> None:
        self.touched += 1

    def renew_lease(self, instance_id: str, client_id: str) -> None:
        self.leases += 1

    def set_browser_version(self, instance_id: str, version: str | None) -> None:
        self.version = version

    def get(self, instance_id: str) -> dict[str, Any] | None:
        """实例视图替身（relay 只用 status 判断是否已终态）。"""
        return {"instance_id": instance_id, "status": self.view_status}

    async def on_browser_lost(
        self, instance_id: str, *, reason: str = "browser_crashed"
    ) -> dict[str, Any]:
        """relay 上报「浏览器已断」（AC-9 的 relay 半边）。"""
        self.lost.append({"instance_id": instance_id, "reason": reason})
        return {"status": "failed"}

    def verify_ticket(self, instance_id: str, ticket: str | None) -> bool:
        return bool(self.ticket_valid)


class FakePage:
    """DriverPage 子集：只记录 evaluate 的脚本。"""

    def __init__(self, *, result: Any = True) -> None:
        self.url = "about:blank"
        self.scripts: list[str] = []
        self.result = result

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        self.scripts.append(js)
        return self.result


#: 这些方法由假上游自动回空响应（不需要测试逐条推结果）
AUTO_RESPOND_METHODS = frozenset(
    {
        "Page.enable",
        "Page.startScreencast",
        "Page.stopScreencast",
        "Page.screencastFrameAck",
        "Target.detachFromTarget",
        "Target.closeTarget",
        "Emulation.setUserAgentOverride",
        "Emulation.setDeviceMetricsOverride",
        "Emulation.setTouchEmulationEnabled",
        "Page.addScriptToEvaluateOnNewDocument",
        "Page.captureScreenshot",
    }
)


class FakeTransport:
    """假上游 CDP 连接（websockets 的最小替身）。"""

    def __init__(self, *, auto_respond: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.raw: list[str] = []
        self.auto_respond = auto_respond

    async def send(self, payload: str) -> None:
        self.raw.append(payload)
        body = json.loads(payload)
        self.sent.append(body)
        if self.auto_respond and body.get("method") in AUTO_RESPOND_METHODS:
            self.incoming.put_nowait(json.dumps({"id": body.get("id"), "result": {}}))

    async def recv(self) -> Any:
        item = await self.incoming.get()
        if item is None:
            raise RuntimeError("upstream closed")
        return item

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(None)

    def push(self, payload: dict[str, Any]) -> None:
        self.incoming.put_nowait(json.dumps(payload))

    def methods(self) -> list[str]:
        return [str(item.get("method")) for item in self.sent]

    def find(self, method: str) -> list[dict[str, Any]]:
        return [item for item in self.sent if item.get("method") == method]


class FakeConnector:
    """按顺序发假上游连接（每次 connect 一条）。"""

    def __init__(self, *, auto_respond: bool = False) -> None:
        self.transports: list[FakeTransport] = []
        self.urls: list[str] = []
        self.auto_respond = auto_respond

    async def connect(self, url: str) -> FakeTransport:
        transport = FakeTransport(auto_respond=self.auto_respond)
        self.urls.append(url)
        self.transports.append(transport)
        return transport


class FakeWebSocket:
    """Starlette WebSocket 的最小替身（receive / send_text / close + query_params）。"""

    def __init__(self, query: str = "") -> None:
        self.query_params = {
            key: value for key, value in (item.split("=", 1) for item in query.split("&") if item)
        }
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.sent: list[Any] = []
        self.closed: tuple[int, str] | None = None

    async def receive(self) -> dict[str, Any]:
        item = await self.incoming.get()
        if item is None:
            return {"type": "websocket.disconnect"}
        return item

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)
        self.incoming.put_nowait(None)


class StepClock:
    """每次读取前进固定步长的单调时钟（限速 / ack 节流用）。"""

    def __init__(self, step: float = 1.0, start: float = 100.0) -> None:
        self.step = step
        self.now = start

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def make_runtime(**overrides: Any) -> SimpleNamespace:
    """InstanceRuntime 的鸭子替身（relay 只按属性访问）。"""
    runtime = SimpleNamespace(
        instance_id="ins_test",
        driver=None,
        page=FakePage(),
        context=None,
        overlay={"mode": "viewer", "label": "AI", "show_input": False},
        cdp_mode="relay",
        headless=True,
        browser_ws_url="ws://127.0.0.1:9222/devtools/browser/fake",
        viewport={"width": 393, "height": 873, "dpr": 2.75},
        device=SimpleNamespace(device_id="dev_test"),
        plan=SimpleNamespace(instance_id="ins_test"),
    )
    for key, value in overrides.items():
        setattr(runtime, key, value)
    return runtime


def make_binding(
    manager: FakeManager,
    ws: FakeWebSocket,
    runtime: SimpleNamespace,
    *,
    role: str = "controller",
    client_id: str = "cli_1",
    principal: dict[str, Any] | None = None,
) -> RelayBinding:
    """构造 manager 真实使用的 RelayBinding（含 touch 行为）。"""
    return RelayBinding(
        manager=manager,
        websocket=ws,
        instance_id=runtime.instance_id,
        client_id=client_id,
        role=role,
        runtime=runtime,
        principal=dict(principal or {"kind": "ticket"}),
    )


def ws_message(
    method: str,
    *,
    request_id: int = 1,
    params: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """一条客户端 CDP 消息（Starlette receive 形状）。"""
    body: dict[str, Any] = {"id": request_id, "method": method, "params": params or {}}
    if session_id:
        body["sessionId"] = session_id
    return {"type": "websocket.receive", "text": json.dumps(body)}


async def until(predicate: Any, *, timeout: float = 2.0) -> None:
    """等待条件成立（轮询；失败抛 AssertionError）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("条件未在超时内满足")


async def open_client(
    relay: CdpRelay,
    manager: FakeManager,
    connector: FakeConnector,
    *,
    runtime: SimpleNamespace | None = None,
    role: str = "controller",
    client_id: str = "cli_1",
    query: str = "",
    principal: dict[str, Any] | None = None,
) -> tuple[FakeWebSocket, FakeTransport, asyncio.Task]:
    """起一条 relay 客户端连接，返回 (ws, upstream, task)。"""
    runtime = runtime or make_runtime()
    ws = FakeWebSocket(query)
    binding = make_binding(
        manager, ws, runtime, role=role, client_id=client_id, principal=principal
    )
    existing = len(connector.transports)
    task = asyncio.create_task(relay.handle_cdp(binding))
    await until(lambda: len(connector.transports) > existing)
    return ws, connector.transports[-1], task


async def close_client(ws: FakeWebSocket, task: asyncio.Task, relay: CdpRelay) -> None:
    """优雅断开（客户端 disconnect 帧）并等 relay 收尾。"""
    ws.incoming.put_nowait({"type": "websocket.disconnect"})
    try:
        await asyncio.wait_for(task, timeout=2.0)
    except TimeoutError:  # pragma: no cover - 收尾异常时强制取消
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await relay.shutdown()


# --------------------------------------------------------------------------- #
# 1. 策略表
# --------------------------------------------------------------------------- #


REQUIRED_DENIED = (
    "Emulation.setUserAgentOverride",
    "Emulation.setDeviceMetricsOverride",
    "Emulation.setTimezoneOverride",
    "Emulation.setLocaleOverride",
    "Emulation.setGeolocationOverride",
    "Network.setUserAgentOverride",
    "Browser.close",
    "Browser.crash",
    "Page.setBypassCSP",
    "Security.setIgnoreCertificateErrors",
)


def test_required_fingerprint_methods_are_denied() -> None:
    """附录 A.2 的关键方法都在默认拦截表里。"""
    for method in REQUIRED_DENIED:
        assert method in DENIED_METHODS, method
    for method in ("Fetch.enable", "Target.createTarget", "Target.createBrowserContext"):
        assert method in ADMIN_ONLY_METHODS, method
    # FR-2.2：Playwright / Puppeteer 连上就注入 utility script，默认放行但要审计
    from api_service.instances.cdp_policy import SCRIPT_INJECTION_METHODS

    assert "Page.addScriptToEvaluateOnNewDocument" in SCRIPT_INJECTION_METHODS
    assert "Page.addScriptToEvaluateOnNewDocument" not in ADMIN_ONLY_METHODS
    assert CdpPolicy().evaluate("Page.addScriptToEvaluateOnNewDocument").allowed is True


def test_policy_allows_read_only_cdp() -> None:
    """默认放行：Page / DOM / Runtime / Input / Target 的常规方法与只读 Network。"""
    policy = CdpPolicy()
    for method in (
        "Page.enable",
        "Page.captureScreenshot",
        "DOM.getDocument",
        "Runtime.evaluate",
        "Input.dispatchMouseEvent",
        "Target.getTargets",
        "Target.attachToTarget",
        "Network.enable",
        "Browser.getVersion",
        "SystemInfo.getInfo",
    ):
        decision = policy.evaluate(method)
        assert decision.allowed is True, (method, decision.reason)


def test_policy_denies_fingerprint_methods_with_32601() -> None:
    """被拦截的方法返回 -32601 + cdp_policy_denied，并带可读原因。"""
    policy = CdpPolicy()
    for method in REQUIRED_DENIED:
        decision = policy.evaluate(method)
        assert decision.allowed is False, method
        error = decision.to_error(request_id=7, session_id="S1")
        assert error["id"] == 7
        assert error["sessionId"] == "S1"
        assert error["error"]["code"] == POLICY_ERROR_CODE == -32601
        assert error["error"]["data"]["err_code"] == CDP_POLICY_ERR_CODE == "cdp_policy_denied"
        assert method in error["error"]["message"]
        assert error["error"]["data"]["retriable"] is False
    raw = policy_error_message(PolicyDecision(False, "Emulation.setUserAgentOverride", "改 UA"), request_id=3)
    assert json.loads(raw)["error"]["code"] == -32601


def test_observer_role_is_read_only() -> None:
    """observer 的 Input.* 与导航被拦，Runtime.evaluate / 截图放行（AC-8）。"""
    policy = CdpPolicy()
    for method in (
        "Input.dispatchMouseEvent",
        "Input.insertText",
        "Input.dispatchKeyEvent",
        "Input.dispatchTouchEvent",
        "Page.navigate",
        "Page.reload",
    ):
        decision = policy.evaluate(method, role="observer")
        assert decision.allowed is False, method
        assert "observer" in decision.reason
    for method in ("Page.captureScreenshot", "DOM.getDocument", "Runtime.evaluate", "Page.enable"):
        assert policy.evaluate(method, role="observer").allowed is True
    assert policy.evaluate("Input.dispatchMouseEvent", role="controller").allowed is True


def test_admin_only_methods_and_admin_allow() -> None:
    """A.3：默认拦截；admin / 白名单 / 非主标签关闭时放行。"""
    policy = CdpPolicy()
    denied = policy.evaluate("Target.createTarget", params={"url": "https://a.example"})
    assert denied.allowed is False and denied.admin_only is True
    assert policy.evaluate("Target.createTarget", admin=True).allowed is True
    allowed = CdpPolicy(admin_allow=frozenset({"Fetch.enable"}))
    assert allowed.evaluate("Fetch.enable").allowed is True
    assert allowed.evaluate("Target.createTarget").allowed is False


def test_main_target_close_requires_admin_but_side_target_is_allowed() -> None:
    """主标签关闭默认拦截；副标签关闭放行（FR-2.7 / A.3）。"""
    policy = CdpPolicy()
    main = policy.evaluate(
        "Target.closeTarget", params={"targetId": "T-MAIN"}, main_target_id="T-MAIN"
    )
    assert main.allowed is False
    side = policy.evaluate(
        "Target.closeTarget", params={"targetId": "T-SIDE"}, main_target_id="T-MAIN"
    )
    assert side.allowed is True
    assert policy.evaluate("Target.closeTarget", params={"targetId": "T-MAIN"}, main_target_id="T-MAIN", admin=True).allowed is True


def test_admin_allow_from_settings_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """白名单来源：settings 字段 > 环境变量；逗号分隔字符串可解析。"""
    settings = SimpleNamespace(instance_cdp_admin_allow="Fetch.enable, Page.addScriptToEvaluateOnNewDocument")
    policy = CdpPolicy.from_settings(settings)
    assert policy.admin_allow == frozenset({"Fetch.enable", "Page.addScriptToEvaluateOnNewDocument"})
    monkeypatch.setenv(ADMIN_ALLOW_ENV, "Target.createTarget")
    assert CdpPolicy.from_settings(SimpleNamespace()).admin_allow == frozenset({"Target.createTarget"})
    assert parse_admin_allow(" a , ,b ") == frozenset({"a", "b"})
    assert parse_admin_allow(None) == frozenset()


# --------------------------------------------------------------------------- #
# 2. 票据 / 连接入口
# --------------------------------------------------------------------------- #


def test_relay_ticket_is_rechecked_before_forwarding() -> None:
    """票据二次校验失败：连接被关闭（1008），上游一条命令都不发。"""

    async def scenario() -> None:
        manager = FakeManager(ticket_valid=False)
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws = FakeWebSocket("ticket=tk_bad")
        task = asyncio.create_task(
            relay.handle_cdp(make_binding(manager, ws, make_runtime()))
        )
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_POLICY
        assert connector.transports == [], "票据无效时不得连浏览器"
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_relay_rejects_missing_browser_endpoint() -> None:
    """驱动没暴露 CDP 端点：连接带原因关闭（1011），不静默挂起。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        runtime = make_runtime(browser_ws_url=None)
        ws = FakeWebSocket()
        task = asyncio.create_task(
            relay.handle_cdp(make_binding(manager, ws, runtime))
        )
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_INTERNAL
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 3. 输入拦截 + id 重映射
# --------------------------------------------------------------------------- #


def test_click_is_intercepted_and_forwarded_with_remapped_id() -> None:
    """mousePressed -> instance.action(kind=click) + 转发；响应 id 还原给客户端。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            ws_message(
                "Input.dispatchMouseEvent",
                request_id=11,
                params={"type": "mousePressed", "x": 120, "y": 240, "button": "left", "clickCount": 1},
            )
        )
        await until(lambda: manager.actions and "Input.dispatchMouseEvent" in upstream.methods())
        action = manager.actions[0]
        assert action["kind"] == "click"
        assert (action["x"], action["y"]) == (120.0, 240.0)
        assert action["label"] == "点击 (120, 240)"
        assert action["source"] == "ai"
        assert action["method"] == "Input.dispatchMouseEvent"
        forwarded = upstream.find("Input.dispatchMouseEvent")[0]
        assert forwarded["id"] == 1, "relay 用自己的 id 空间转发"
        upstream.push({"id": forwarded["id"], "result": {}})
        await until(lambda: ws.sent)
        assert ws.sent[0] == {"id": 11, "result": {}}
        await close_client(ws, task, relay)
        assert manager.touched >= 1 and manager.leases >= 1, "输入必须续租"

    asyncio.run(scenario())


def test_action_from_cdp_maps_all_input_methods() -> None:
    """输入类方法 -> 动作映射（§7.4）：move / drag / click / scroll / key / type / navigate / evaluate。"""
    move = action_from_cdp(
        "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 10, "y": 20}, target_id="T"
    )
    assert move["kind"] == "move" and move["await_draw"] is False
    drag = action_from_cdp(
        "Input.dispatchMouseEvent",
        {"type": "mouseMoved", "x": 30, "y": 40, "buttons": 1},
        target_id="T",
    )
    assert drag["kind"] == "drag" and drag["label"] == "拖拽到 (30, 40)"
    assert action_from_cdp(
        "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 1, "y": 2}
    ) is None
    scroll = action_from_cdp(
        "Input.dispatchMouseEvent",
        {"type": "mouseWheel", "x": 5, "y": 6, "deltaX": 0, "deltaY": 480},
        target_id="T",
    )
    assert scroll["kind"] == "scroll" and scroll["label"] == "向下滚动 480"
    assert scroll["delta_y"] == 480.0
    key = action_from_cdp(
        "Input.dispatchKeyEvent",
        {"type": "keyDown", "key": "Enter"},
        target_id="T",
        point=(100.0, 200.0),
    )
    assert key["kind"] == "key" and key["label"] == "按键 Enter"
    assert (key["x"], key["y"]) == (100.0, 200.0)
    assert action_from_cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter"}) is None
    typed = action_from_cdp("Input.insertText", {"text": "kunkun"}, target_id="T")
    assert typed["kind"] == "type" and typed["label"] == "输入 6 个字符"
    assert typed["digest"] and "kunkun" not in json.dumps(typed), "输入明文不得出现在动作里"
    navigation = action_from_cdp("Page.navigate", {"url": "https://example.com/a?b=1"}, target_id="T")
    assert navigation["kind"] == "navigate"
    assert navigation["label"] == "打开 example.com"
    assert (navigation["x"], navigation["y"]) == (0.0, 0.0)
    evaluate = action_from_cdp("Runtime.evaluate", {"expression": "1+1"}, target_id="T")
    assert evaluate["kind"] == "evaluate" and evaluate["label"] == "执行脚本"
    assert action_from_cdp("Page.enable", {}) is None


def test_two_clients_keep_independent_id_namespaces() -> None:
    """两个客户端同时用 id=1：上游 id 不重复，响应各回各家。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        runtime = make_runtime()
        ws_a = FakeWebSocket()
        ws_b = FakeWebSocket()
        task_a = asyncio.create_task(
            relay.handle_cdp(make_binding(manager, ws_a, runtime, client_id="cli_a"))
        )
        task_b = asyncio.create_task(
            relay.handle_cdp(make_binding(manager, ws_b, runtime, client_id="cli_b"))
        )
        await until(lambda: len(connector.transports) == 2)
        upstream_a, upstream_b = connector.transports
        ws_a.incoming.put_nowait(ws_message("Page.enable", request_id=1))
        ws_b.incoming.put_nowait(ws_message("Page.enable", request_id=1))
        await until(lambda: upstream_a.sent and upstream_b.sent)
        assert upstream_a.sent[0]["id"] == 1
        assert upstream_b.sent[0]["id"] == 1
        upstream_a.push({"id": 1, "result": {"from": "a"}})
        upstream_b.push({"id": 1, "result": {"from": "b"}})
        await until(lambda: ws_a.sent and ws_b.sent)
        assert ws_a.sent == [{"id": 1, "result": {"from": "a"}}]
        assert ws_b.sent == [{"id": 1, "result": {"from": "b"}}]
        await asyncio.gather(
            *[close_client(ws, task, relay) for ws, task in ((ws_a, task_a), (ws_b, task_b))]
        )
        await relay.shutdown()

    asyncio.run(scenario())


def test_browser_get_version_response_updates_manager() -> None:
    """Browser.getVersion 的响应顺手把真实 Chrome 版本报给 manager。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(ws_message("Browser.getVersion", request_id=5))
        await until(lambda: upstream.sent)
        upstream.push({"id": upstream.sent[0]["id"], "result": {"product": "Chrome/152.0.7977.169"}})
        await until(lambda: manager.version is not None)
        assert manager.version == "Chrome/152.0.7977.169"
        assert ws.sent[0] == {"id": 5, "result": {"product": "Chrome/152.0.7977.169"}}
        await close_client(ws, task, relay)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 4. session 归属过滤
# --------------------------------------------------------------------------- #


def test_session_events_are_filtered_by_ownership() -> None:
    """只回传自己 attach 的 session 事件；别人的 session 与 screencast session 丢弃。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        bridge.own_sessions.add("OBS-SESSION")
        upstream.push(
            {
                "method": "Page.screencastFrame",
                "sessionId": "OBS-SESSION",
                "params": {"data": "x"},
            }
        )
        upstream.push({"method": "Page.frameNavigated", "sessionId": "FOREIGN", "params": {}})
        upstream.push(
            {
                "method": "Target.attachedToTarget",
                "params": {"sessionId": "MINE", "targetInfo": {"targetId": "T1", "type": "page"}},
            }
        )
        upstream.push({"method": "Page.frameNavigated", "sessionId": "MINE", "params": {}})
        await until(lambda: len(ws.sent) >= 2)
        methods = [item.get("method") for item in ws.sent]
        assert "Page.screencastFrame" not in methods
        assert "FOREIGN" not in json.dumps(ws.sent)
        assert methods == ["Target.attachedToTarget", "Page.frameNavigated"]
        assert bridge.sessions["MINE"] == "cli_1"
        assert bridge.targets["T1"]["type"] == "page"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_attach_response_claims_session_and_routes_events() -> None:
    """Target.attachToTarget 的响应把 session 登记给发起者，后续事件才放行。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            ws_message("Target.attachToTarget", request_id=2, params={"targetId": "T7", "flatten": True})
        )
        await until(lambda: upstream.sent)
        upstream.push({"id": upstream.sent[0]["id"], "result": {"sessionId": "S7"}})
        await until(lambda: ws.sent)
        assert ws.sent[0] == {"id": 2, "result": {"sessionId": "S7"}}
        upstream.push({"method": "Page.loadEventFired", "sessionId": "S7", "params": {}})
        await until(lambda: len(ws.sent) >= 2)
        assert ws.sent[1]["method"] == "Page.loadEventFired"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 5. 策略 / 限速 / 断开路径
# --------------------------------------------------------------------------- #


def test_denied_method_returns_error_and_keeps_connection() -> None:
    """策略拦截：客户端收到 -32601，连接不断，后续命令仍可用。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            ws_message("Emulation.setUserAgentOverride", request_id=3, params={"userAgent": "x"})
        )
        await until(lambda: ws.sent)
        error = ws.sent[0]
        assert error["id"] == 3
        assert error["error"]["code"] == -32601
        assert error["error"]["data"]["err_code"] == "cdp_policy_denied"
        assert upstream.sent == [], "被拦截的方法不得转发到 Chrome"
        assert manager.actions[-1]["kind"] == "denied"
        ws.incoming.put_nowait(ws_message("Page.enable", request_id=4))
        await until(lambda: upstream.sent)
        assert upstream.sent[0]["method"] == "Page.enable"
        assert ws.closed is None, "策略拦截不得断开连接"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_observer_input_is_denied_but_reads_pass() -> None:
    """observer 发点击 -> CDP error；发 Runtime.evaluate -> 转发。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector, role="observer")
        ws.incoming.put_nowait(
            ws_message("Input.dispatchMouseEvent", request_id=8, params={"type": "mousePressed", "x": 1, "y": 2})
        )
        await until(lambda: ws.sent)
        assert ws.sent[0]["error"]["code"] == -32601
        assert "observer" in ws.sent[0]["error"]["message"]
        ws.incoming.put_nowait(ws_message("Runtime.evaluate", request_id=9, params={"expression": "1"}))
        await until(lambda: upstream.sent)
        assert upstream.methods() == ["Runtime.evaluate"]
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_rate_limit_closes_connection_after_200_messages() -> None:
    """每连接 200 msg/s：第 201 条断开（1008），且只有 200 条被转发。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        clock = StepClock(step=0.0)  # 时钟不前进 -> 令牌桶不补充
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False, clock=clock)
        ws, upstream, task = await open_client(relay, manager, connector)
        for index in range(201):
            ws.incoming.put_nowait(ws_message("Page.enable", request_id=index + 1))
        await until(lambda: ws.closed is not None, timeout=5.0)
        assert ws.closed[0] == CLOSE_POLICY
        assert len(upstream.find("Page.enable")) == 200
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_oversized_message_closes_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """单条消息 8MB 上限（这里把上限调小验证路径）：超限断开 1009。"""
    import api_service.instances.cdp_relay as relay_module

    monkeypatch.setattr(relay_module, "MAX_MESSAGE_BYTES", 64)

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            {"type": "websocket.receive", "text": json.dumps({"id": 1, "method": "Page.enable", "params": {"pad": "x" * 200}})}
        )
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_TOO_BIG
        assert upstream.sent == []
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()
        assert MAX_MESSAGE_BYTES == 8 * 1024 * 1024

    asyncio.run(scenario())


def test_idle_client_is_disconnected() -> None:
    """空闲断开（FR-2.8）：默认 120s，这里调成 50ms 验证路径。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(
            manager, connect=connector.connect, auto_screencast=False, idle_seconds=0.05
        )
        ws, _upstream, task = await open_client(relay, manager, connector)
        await until(lambda: ws.closed is not None, timeout=2.0)
        assert ws.closed[0] == CLOSE_GOING_AWAY
        assert "idle" in ws.closed[1]
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_upstream_close_closes_client() -> None:
    """浏览器 CDP 断开：客户端收到 1011（manager 侧把实例推向 failed）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        await upstream.close()
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_INTERNAL
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_upstream_close_reports_browser_lost_to_manager() -> None:
    """AC-9 的 relay 半边：上游 CDP 断开必须通知 manager.on_browser_lost（且只报一次）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        await upstream.close()
        await until(lambda: ws.closed is not None)
        await until(lambda: manager.lost)
        assert manager.lost == [{"instance_id": "ins_test", "reason": "browser_crashed"}]
        assert ws.closed[0] == CLOSE_INTERNAL
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()
        assert manager.lost == [
            {"instance_id": "ins_test", "reason": "browser_crashed"}
        ], "同一实例只上报一次浏览器断开"

    asyncio.run(scenario())


def test_observation_close_reports_browser_lost() -> None:
    """观测连接（screencast）断开同样触发上报，即使当时没有客户端连接。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector(auto_respond=True)
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            screencast_options=ScreencastOptions(idle_pause_seconds=None),
            clock=StepClock(step=5.0),
        )
        runtime = make_runtime(
            page=SimpleNamespace(
                url="about:blank",
                _tab=SimpleNamespace(target=SimpleNamespace(targetId="T-MAIN")),
            )
        )
        ready_task = asyncio.create_task(relay.on_instance_ready(runtime))
        await until(lambda: connector.transports)
        observation = connector.transports[0]
        get_targets = observation.find("Target.getTargets")[0]
        observation.push(
            {
                "id": get_targets["id"],
                "result": {"targetInfos": [{"targetId": "T-MAIN", "type": "page", "url": "about:blank"}]},
            }
        )
        await until(lambda: observation.find("Target.attachToTarget"))
        attach = observation.find("Target.attachToTarget")[0]
        observation.push({"id": attach["id"], "result": {"sessionId": "S-OBS"}})
        await asyncio.wait_for(ready_task, timeout=5.0)
        await observation.close()
        await until(lambda: manager.lost)
        assert manager.lost == [{"instance_id": "ins_test", "reason": "browser_crashed"}]
        await relay.shutdown()

    asyncio.run(scenario())


def test_normal_instance_close_does_not_report_browser_lost() -> None:
    """正常关闭实例（closing -> closed）不得被误报成 browser_crashed。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, _upstream, task = await open_client(relay, manager, connector)
        await relay.on_instance_closing("ins_test")
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_GOING_AWAY
        await asyncio.sleep(0.02)
        assert manager.lost == [], "正常关闭不能触发浏览器断开上报"
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_missing_manager_hook_is_tolerated() -> None:
    """老版本 manager 没有 on_browser_lost：relay 只记日志，连接照常关闭。"""

    class LegacyManager(FakeManager):
        on_browser_lost = None

    async def scenario() -> None:
        manager = LegacyManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        await upstream.close()
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_INTERNAL
        assert manager.lost == []
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_status_is_not_published_after_terminal_state() -> None:
    """实例已终态时不再推 status=ready（浏览器崩溃后客户端断开不得覆盖失败徽章）。"""

    async def scenario() -> None:
        manager = FakeManager()
        manager.view_status = "failed"
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, _upstream, task = await open_client(relay, manager, connector)
        await asyncio.sleep(0.02)
        assert manager.statuses == [], "终态实例的 attach 不应推 ready 徽章"
        await close_client(ws, task, relay)
        assert manager.statuses == [], "终态实例的 detach 也不应推 ready 徽章"

    asyncio.run(scenario())


def test_default_rate_limit_is_200_per_second() -> None:
    """relay 默认限速常量为 200 msg/s。"""
    from api_service.instances import cdp_relay

    assert cdp_relay.DEFAULT_RATE_LIMIT == 200
    assert cdp_relay.DEFAULT_IDLE_SECONDS == 120.0


# --------------------------------------------------------------------------- #
# 6. overlay（光标）
# --------------------------------------------------------------------------- #


def test_cursor_constants_match_spec() -> None:
    """§7.2 / §7.3 参数：22px、190ms、550ms 涟漪、2.2s 气泡、层级与节流。"""
    assert CURSOR_SIZE_PX == 22
    assert CURSOR_MOVE_MS == 190
    assert CURSOR_EASING == "cubic-bezier(.22,.85,.24,1)"
    assert RIPPLE_MS == 550
    assert RIPPLE_SIZE_PX == 34
    assert BUBBLE_MS == 2200
    assert BUBBLE_MAX_WIDTH_PX == 280
    assert CURSOR_Z_INDEX == 2147483647
    assert DEDUPE_WINDOW_MS == 40
    assert cursor_node_id("ins_1").startswith("__kunkun_cursor_")
    assert cursor_node_id("ins_1") != cursor_node_id("ins_1")


def test_action_to_visual_mapping() -> None:
    """动作 -> 视觉：点击带坐标、导航回左上、evaluate 中心脉冲、滚动带方向箭头。"""
    click = action_to_visual({"kind": "click", "source": "ai", "x": 120, "y": 240, "label": "点击 (120, 240)"})
    assert click["x"] == 120.0 and click["y"] == 240.0
    assert click["ripple"] is True
    assert click["label"] == "[AI] 点击 (120, 240)"
    navigate = action_to_visual({"kind": "navigate", "source": "ai", "label": "打开 example.com"})
    assert (navigate["x"], navigate["y"]) == (0.0, 0.0)
    evaluate = action_to_visual({"kind": "evaluate", "source": "script", "label": "执行脚本"})
    assert evaluate["x"] is None and evaluate["y"] is None and evaluate["ripple"] is True
    assert evaluate["label"] == "[脚本] 执行脚本"
    scroll = action_to_visual({"kind": "scroll", "delta_y": 480, "label": "向下滚动 480"})
    assert scroll["arrow"] == "↓"
    assert format_label("manual", "点击") == "[手动] 点击"
    assert format_label("ai", "") == "[AI]"
    assert format_label("ai", "x" * 200).endswith("x")


def test_paint_script_is_inline_style_and_waapi() -> None:
    """注入脚本：单节点幂等、全内联样式、WAAPI、固定层级、aria-hidden，不含 style 标签。"""
    node_id = "__kunkun_cursor_test__"
    script = build_paint_script(
        node_id,
        action_to_visual({"kind": "click", "x": 12, "y": 34, "label": "点击 (12, 34)"}),
    )
    assert node_id in script
    assert "getElementById" in script
    assert "documentElement.appendChild" in script
    assert "position:fixed" in script
    assert "pointer-events:none" in script
    assert "z-index:2147483647" in script
    assert "setAttribute('aria-hidden', 'true')" in script
    assert "190ms cubic-bezier(.22,.85,.24,1)" in script
    assert ".animate(" in script
    assert "opacity: .95" in script and "scale(1.6)" in script
    assert "duration: 550" in script
    assert "duration: 2200" in script
    assert "max-width:280px" in script
    assert "prefers-reduced-motion" in script
    assert "<style" not in script
    assert "catch (err)" in script and "return false" in script
    clear = build_clear_script(node_id)
    assert node_id in clear and "removeChild" in clear


def test_painter_dedupes_same_position_and_repeats_clicks() -> None:
    """同位置 move 去重；点击强制重绘；导航后 reset 让同坐标重新绘制。"""

    async def scenario() -> None:
        page = FakePage()
        painter = CursorPainter(mode="page", node_id="__kk__")
        move = {"kind": "move", "x": 10, "y": 20, "label": ""}
        assert await painter.paint(page, move) is True
        assert await painter.paint(page, move) is False, "同位置 move 必须去重"
        click = {"kind": "click", "x": 10, "y": 20, "label": "点击 (10, 20)"}
        assert await painter.paint(page, click) is True
        assert await painter.paint(page, click) is True, "点击不受同位置去重影响"
        painter.reset()
        assert await painter.paint(page, move) is True
        assert len(page.scripts) == 4
        assert painter.painted == 4 and painter.skipped == 1

    asyncio.run(scenario())


def test_painter_modes() -> None:
    """viewer / off 模式不写页面；page 模式才注入；best-effort 吞掉 evaluate 异常。"""

    async def scenario() -> None:
        page = FakePage()
        action = {"kind": "click", "x": 1, "y": 2, "label": "点击 (1, 2)"}
        viewer = CursorPainter(mode="viewer")
        assert viewer.active is False and viewer.cursor_visible is True
        assert await viewer.paint(page, action) is False
        off = CursorPainter(mode="off")
        assert off.active is False and off.cursor_visible is False
        assert await off.paint(page, action) is False
        assert page.scripts == []

        class BrokenPage:
            async def evaluate(self, js: str, arg: Any = None) -> Any:
                raise RuntimeError("页面阻断执行")

        painter = CursorPainter(mode="page")
        assert await painter.paint(BrokenPage(), action) is False
        assert painter.failed == 1
        assert await painter.clear(page) is True

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 7. screencast
# --------------------------------------------------------------------------- #


def frame_params(
    index: int = 0,
    *,
    width: int = 393,
    height: int = 873,
    device: bool = True,
    scale: float = 2.75,
) -> dict[str, Any]:
    """Page.screencastFrame 的 params（可缺 device_* / dpr 验证退化）。"""
    metadata: dict[str, Any] = {
        "width": width,
        "height": height,
        "scrollOffsetX": 0,
        "scrollOffsetY": 0,
    }
    if device:
        metadata["deviceWidth"] = width
        metadata["deviceHeight"] = height
    if scale:
        metadata["pageScaleFactor"] = scale
    return {"data": "frame-" + str(index), "sessionId": 100 + index, "metadata": metadata}


def test_frame_payload_has_all_11_fields() -> None:
    """instance.frame 字段固定为 11 个（UI 已按此归一化，不得改名）。"""
    payload = frame_payload(frame_params(3), target_id="T1", viewport={"width": 393, "height": 873})
    assert tuple(payload) == FRAME_FIELDS
    assert len(payload) == 11
    assert payload["target_id"] == "T1"
    assert payload["format"] == "jpeg"
    assert (payload["width"], payload["height"]) == (393, 873)
    assert (payload["device_width"], payload["device_height"]) == (393, 873)
    assert payload["page_scale_factor"] == 2.75
    assert payload["data"] == "frame-3"
    assert payload["at"]


def test_frame_payload_falls_back_when_metadata_is_missing() -> None:
    """缺 device_* 退化为帧尺寸，缺 dpr 退化为 1（§4.4 FR-4.5 / §7.8）。"""
    payload = frame_payload(
        frame_params(1, device=False, scale=0.0),
        target_id=None,
        viewport={"width": 393, "height": 873},
    )
    assert (payload["device_width"], payload["device_height"]) == (393, 873)
    assert payload["page_scale_factor"] == 1.0
    assert payload["target_id"] == ""


def test_frame_buffer_keeps_only_latest_two() -> None:
    """背压：队列上限 2，丢旧留新（§4.4 FR-4.3 / §7.9）。"""
    buffer = FrameBuffer(2)
    for index in range(5):
        buffer.push({"data": "f" + str(index)})
    assert len(buffer) == 2
    assert buffer.pushed == 5 and buffer.dropped == 3
    assert [frame["data"] for frame in buffer.drain()] == ["f3", "f4"]
    assert len(buffer) == 0


def test_screencast_starts_acks_and_applies_backpressure() -> None:
    """start 走 attach + startScreencast；连推 5 帧只保留最新 2 帧；ack 逐帧回。"""

    async def scenario() -> None:
        client = FakeClient()
        published: list[dict[str, Any]] = []
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(fps=5, idle_pause_seconds=None),
            viewport={"width": 393, "height": 873},
            on_frame=published.append,
            clock=StepClock(step=1.0),
        )
        assert await screencast.start() is True
        assert client.methods()[:3] == ["Target.attachToTarget", "Page.enable", "Page.startScreencast"]
        assert screencast.session_id == "SESSION-1"
        for index in range(5):
            await screencast.handle_frame(frame_params(index), session_id="SESSION-1")
        assert screencast.buffered == 2, "帧队列上限 2"
        assert screencast.dropped == 3
        assert len(client.find("Page.screencastFrameAck")) == 5
        await asyncio.sleep(0)
        assert len(published) == 2
        assert [item["data"] for item in published] == ["frame-3", "frame-4"]
        assert all(tuple(item) == FRAME_FIELDS for item in published)
        await screencast.stop()
        assert client.find("Page.stopScreencast")
        assert client.find("Target.detachFromTarget")

    asyncio.run(scenario())


def test_screencast_ignores_foreign_session_and_oversized_frames() -> None:
    """非本 screencast session 的帧与超 8MB 的帧都丢弃（但照样 ack 防止卡帧）。"""

    async def scenario() -> None:
        client = FakeClient()
        published: list[dict[str, Any]] = []
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(idle_pause_seconds=None),
            on_frame=published.append,
            clock=StepClock(step=10.0),
        )
        await screencast.start()
        assert await screencast.handle_frame(frame_params(0), session_id="OTHER") is None
        huge = frame_params(1)
        huge["data"] = "x" * (8 * 1024 * 1024 + 1)
        assert await screencast.handle_frame(huge, session_id="SESSION-1") is None
        assert screencast.dropped_large == 1
        assert screencast.frames == 0
        assert len(client.find("Page.screencastFrameAck")) == 1
        await screencast.stop()

    asyncio.run(scenario())


def test_screencast_pause_and_resume() -> None:
    """按需暂停：pause 发 stopScreencast，resume 重新 startScreencast 并清暂停标记。"""
    import api_service.instances.screencast as module

    async def scenario() -> None:
        client = FakeClient()
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(idle_pause_seconds=None),
            clock=StepClock(step=1.0),
        )
        await screencast.start()
        await screencast.pause(reason="no_viewer")
        assert screencast.paused is True and screencast.pause_reason == "no_viewer"
        await screencast.resume()
        assert screencast.paused is False
        assert len(client.find("Page.startScreencast")) == 2
        client.methods().count("Page.stopScreencast")
        assert client.find("Page.stopScreencast"), "pause 必须真的停帧"
        await screencast.stop()
        assert client.find("Page.stopScreencast")[-1]["params"] == {}
        assert module.IDLE_PAUSE_SECONDS == 5.0

    asyncio.run(scenario())


class FakeClient:
    """假 CDP client（screencast 只需要 send）。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {"method": method, "params": dict(params or {}), "session_id": session_id}
        )
        if method == "Target.attachToTarget":
            return {"sessionId": "SESSION-1"}
        return {}

    def methods(self) -> list[str]:
        return [item["method"] for item in self.calls]

    def find(self, method: str) -> list[dict[str, Any]]:
        return [item for item in self.calls if item["method"] == method]


# --------------------------------------------------------------------------- #
# 8. relay 契约与观测连接
# --------------------------------------------------------------------------- #


def test_build_relay_and_upstream_url() -> None:
    """build_relay 工厂 + upstream_url 的三级回落（runtime / 驱动字符串 / 驱动对象）。"""
    manager = FakeManager()
    relay = build_relay(manager)
    assert relay.available is True
    runtime = make_runtime()
    assert relay.upstream_url(runtime) == "ws://127.0.0.1:9222/devtools/browser/fake"
    no_url = make_runtime(browser_ws_url=None)
    assert relay.upstream_url(no_url) is None
    no_url.driver = SimpleNamespace(cdp_endpoint="ws://127.0.0.1:9333/devtools/browser/x")
    assert relay.upstream_url(no_url) == "ws://127.0.0.1:9333/devtools/browser/x"
    no_url.driver = SimpleNamespace(
        cdp_endpoint=SimpleNamespace(websocket_url="ws://127.0.0.1:9444/devtools/browser/y")
    )
    assert relay.upstream_url(no_url) == "ws://127.0.0.1:9444/devtools/browser/y"


def test_main_target_prefers_driver_page_target_id() -> None:
    """两个 about:blank target（业务页 + 锚点 tab）时用驱动页面的 targetId 选主标签。"""

    from api_service.instances.cdp_relay import _pick_page_target, _runtime_target_id

    page = SimpleNamespace(_tab=SimpleNamespace(target=SimpleNamespace(targetId="T-BUSINESS")))
    runtime = make_runtime(page=page)
    assert _runtime_target_id(runtime) == "T-BUSINESS"
    infos = [
        {"targetId": "T-ANCHOR", "type": "page", "url": "about:blank"},
        {"targetId": "T-BUSINESS", "type": "page", "url": "about:blank"},
        {"targetId": "T-IFRAME", "type": "iframe", "url": "https://a.example"},
    ]
    assert _pick_page_target(infos, runtime)["targetId"] == "T-BUSINESS"
    plain = make_runtime(page=SimpleNamespace(url="https://example.com/landing"))
    infos_2 = [
        {"targetId": "T-A", "type": "page", "url": "about:blank"},
        {"targetId": "T-B", "type": "page", "url": "https://example.com/landing"},
    ]
    assert _pick_page_target(infos_2, plain)["targetId"] == "T-B"
    assert _pick_page_target([], plain) is None


def test_secondary_page_targets_are_hidden_from_clients() -> None:
    """P0 只暴露主标签：锚点 tab 不出现在 getTargets / targetCreated / attachedToTarget。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        page = SimpleNamespace(
            url="about:blank",
            _tab=SimpleNamespace(target=SimpleNamespace(targetId="T-BUSINESS")),
        )
        runtime = make_runtime(page=page)
        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(ws_message("Target.getTargets", request_id=1))
        await until(lambda: upstream.sent)
        upstream.push(
            {
                "id": upstream.sent[0]["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "T-ANCHOR", "type": "page", "url": "about:blank"},
                        {"targetId": "T-BUSINESS", "type": "page", "url": "about:blank"},
                        {"targetId": "T-SW", "type": "service_worker", "url": "https://a.example/sw.js"},
                    ]
                },
            }
        )
        await until(lambda: ws.sent)
        assert [info["targetId"] for info in ws.sent[0]["result"]["targetInfos"]] == [
            "T-BUSINESS",
            "T-SW",
        ]
        upstream.push(
            {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T-ANCHOR", "type": "page"}}}
        )
        upstream.push(
            {"method": "Target.attachedToTarget", "params": {"sessionId": "S-ANCHOR", "targetInfo": {"targetId": "T-ANCHOR", "type": "page"}}}
        )
        upstream.push(
            {"method": "Page.frameNavigated", "sessionId": "S-ANCHOR", "params": {}}
        )
        upstream.push(
            {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T-BUSINESS", "type": "page"}}}
        )
        await until(lambda: len(ws.sent) >= 2)
        await asyncio.sleep(0.02)
        assert [item.get("method") for item in ws.sent[1:]] == ["Target.targetCreated"]
        assert ws.sent[1]["params"]["targetInfo"]["targetId"] == "T-BUSINESS"
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert "S-ANCHOR" not in bridge.sessions, "隐藏 target 的 session 也不得登记"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_on_instance_ready_starts_observation_and_publishes_frames() -> None:
    """观测连接：getTargets -> attach 主标签 -> startScreencast；帧推给 manager（11 字段）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector(auto_respond=True)
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            screencast_options=ScreencastOptions(idle_pause_seconds=None),
            clock=StepClock(step=5.0),
        )
        runtime = make_runtime()
        ready_task = asyncio.create_task(relay.on_instance_ready(runtime))
        await until(lambda: connector.transports)
        observation = connector.transports[0]
        get_targets = observation.find("Target.getTargets")[0]
        assert "Target.getTargets" in observation.methods()
        observation.push(
            {
                "id": get_targets["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "T-MAIN", "type": "page", "url": "about:blank"},
                        {"targetId": "T-IFRAME", "type": "iframe", "url": "https://a.example"},
                    ]
                },
            }
        )
        await until(lambda: observation.find("Target.attachToTarget"))
        attach = observation.find("Target.attachToTarget")[0]
        assert attach["params"] == {"targetId": "T-MAIN", "flatten": True}
        observation.push({"id": attach["id"], "result": {"sessionId": "S-OBS"}})
        await asyncio.wait_for(ready_task, timeout=5.0)
        assert observation.find("Page.startScreencast")
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert bridge.main_target_id == "T-MAIN"
        assert "S-OBS" in bridge.own_sessions
        observation.push(
            {"method": "Page.screencastFrame", "sessionId": "S-OBS", "params": frame_params(7)}
        )
        await until(lambda: manager.frames)
        frame = manager.frames[0]
        assert tuple(frame) == FRAME_FIELDS
        assert frame["target_id"] == "T-MAIN"
        assert frame["data"] == "frame-7"
        await relay.on_instance_closing("ins_test")
        assert observation.closed is True

    asyncio.run(scenario())


def test_client_never_receives_relay_screencast_session() -> None:
    """relay 自己的 screencast session 事件即使出现在客户端连接上也必须丢弃。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        bridge.own_sessions.add("S-OBS")
        upstream.push({"method": "Page.screencastFrame", "sessionId": "S-OBS", "params": {}})
        upstream.push({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T9", "type": "page"}}})
        await until(lambda: ws.sent)
        await asyncio.sleep(0.02)
        assert [item.get("method") for item in ws.sent] == ["Target.targetCreated"]
        assert bridge.targets["T9"]["type"] == "page"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_on_instance_closing_disconnects_clients() -> None:
    """实例关闭：所有客户端收到 1001，桥被移除。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, _upstream, task = await open_client(relay, manager, connector)
        await until(lambda: manager.statuses)
        assert manager.statuses[-1]["controller_connected"] is True
        await relay.on_instance_closing("ins_test")
        await until(lambda: ws.closed is not None)
        assert ws.closed[0] == CLOSE_GOING_AWAY
        assert relay.bridge("ins_test") is None
        await asyncio.gather(task, return_exceptions=True)
        await relay.shutdown()

    asyncio.run(scenario())


def test_page_mode_paints_cursor_before_forwarding_click() -> None:
    """page 模式：点击在转发前先画一次光标（≤1 次 evaluate），viewer 模式不写页面。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        page = FakePage()
        runtime = make_runtime(page=page, overlay={"mode": "page", "label": "AI"})
        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(
            ws_message(
                "Input.dispatchMouseEvent",
                request_id=1,
                params={"type": "mousePressed", "x": 120, "y": 240, "button": "left"},
            )
        )
        await until(lambda: upstream.sent)
        assert len(page.scripts) == 1, "一次点击只允许一次页内绘制"
        assert "getElementById" in page.scripts[0]
        assert manager.actions[-1]["kind"] == "click"
        await close_client(ws, task, relay)
        assert relay.bridge("ins_test") is None

    asyncio.run(scenario())


def test_viewer_mode_does_not_write_page() -> None:
    """viewer 模式（默认）零页面 DOM 写入，只产生 instance.action 事件。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        page = FakePage()
        runtime = make_runtime(page=page)
        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(
            ws_message(
                "Input.dispatchMouseEvent",
                request_id=1,
                params={"type": "mousePressed", "x": 5, "y": 6, "button": "left"},
            )
        )
        await until(lambda: upstream.sent)
        assert page.scripts == []
        assert manager.actions[-1]["kind"] == "click"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_mouse_move_is_not_awaited_and_still_forwarded() -> None:
    """高频移动不阻塞转发（后台绘制），且不产生气泡文案。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        page = FakePage()
        runtime = make_runtime(page=page, overlay={"mode": "page", "label": "AI"})
        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(
            ws_message(
                "Input.dispatchMouseEvent",
                request_id=1,
                params={"type": "mouseMoved", "x": 33, "y": 44},
            )
        )
        await until(lambda: upstream.sent)
        await until(lambda: page.scripts)
        assert manager.actions[-1]["kind"] == "move"
        assert "getElementById" in page.scripts[0]
        await close_client(ws, task, relay)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 9. P1：screencast 降级 / 多标签 bootstrap / direct / 配置
# --------------------------------------------------------------------------- #


#: 新标签 bootstrap 载荷（与 launcher.device_bootstrap 同形状）
BASIC_BOOTSTRAP: dict[str, Any] = {
    "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) TestUA",
    "platform": "iPhone",
    "accept_language": "zh-CN,zh;q=0.9",
    "viewport": {"width": 390, "height": 844, "dpr": 3.0},
    "mobile": True,
    "has_touch": True,
    "max_touch_points": 5,
    "init_scripts": ["window.__ruln__ = 1;", "Object.defineProperty(navigator,'webdriver',{get:()=>false});"],
}


def png_bytes(width: int = 390, height: int = 844) -> bytes:
    """构造带合法 IHDR 的 PNG（足够 image_pixels 解析尺寸）。"""
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0d"
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + b"\x00" * 8
    )


def jpeg_bytes(width: int = 200, height: int = 100) -> bytes:
    """构造带 SOF0 的 JPEG（足够 image_pixels 解析尺寸）。"""
    sof = (
        b"\xff\xc0"
        + (17).to_bytes(2, "big")
        + b"\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03"
        + b"\x01\x11\x00" * 3
    )
    return b"\xff\xd8" + sof + b"\xff\xd9"


def test_config_multi_tab_and_admin_allow_defaults_and_env() -> None:
    """KUNKUN_INSTANCE_ALLOW_MULTI_TAB 默认 0；admin 白名单支持配置字段与两个环境变量名。"""
    from api_service.config import APISettings, load_settings, validate_cdp_admin_allow

    settings = APISettings()
    assert settings.instance_allow_multi_tab is False
    assert settings.instance_cdp_admin_allow == ""
    loaded = load_settings(
        {
            "KUNKUN_INSTANCE_ALLOW_MULTI_TAB": "1",
            "KUNKUN_INSTANCE_CDP_ADMIN_ALLOW": "Fetch.enable,Page.addScriptToEvaluateOnNewDocument",
        }
    )
    assert loaded.instance_allow_multi_tab is True
    assert loaded.instance_cdp_admin_allow == (
        "Fetch.enable,Page.addScriptToEvaluateOnNewDocument"
    )
    alias = load_settings({"KUNKUN_API_INSTANCE_ALLOW_MULTI_TAB": "true"})
    assert alias.instance_allow_multi_tab is True
    alias_allow = load_settings(
        {"KUNKUN_API_INSTANCE_CDP_ADMIN_ALLOW": "Target.createTarget"}
    )
    assert alias_allow.instance_cdp_admin_allow == "Target.createTarget"
    assert validate_cdp_admin_allow("Fetch.enable, Page.addScriptToEvaluateOnNewDocument") == (
        "Fetch.enable",
        "Page.addScriptToEvaluateOnNewDocument",
    )


def test_config_rejects_malformed_admin_allow() -> None:
    """写错的 admin 白名单在启动时就拒绝（否则用户以为放行了、实际仍被拦）。"""
    from api_service.config import APISettings, validate_bind

    with pytest.raises(ValueError):
        validate_bind(APISettings(instance_cdp_admin_allow="fetch-enable"))
    with pytest.raises(ValueError):
        validate_bind(APISettings(instance_cdp_admin_allow="Fetch"))
    with pytest.raises(ValueError):
        validate_bind(APISettings(instance_cdp_admin_allow="Fetch.enable.Page"))
    # 尾随逗号 / 空白是常见手误，按「去空」处理而不是拒绝
    validate_bind(APISettings(instance_cdp_admin_allow=" Fetch.enable , Page.enable ,"))


def test_policy_multi_tab_switch() -> None:
    """多标签关闭时 createTarget 拦截并给出开启方式；开启后放行，createBrowserContext 仍拦。"""
    policy = CdpPolicy()
    denied = policy.evaluate("Target.createTarget")
    assert denied.allowed is False
    assert "KUNKUN_INSTANCE_ALLOW_MULTI_TAB" in denied.hint
    multi = CdpPolicy(allow_multi_tab=True)
    assert multi.evaluate("Target.createTarget").allowed is True
    assert multi.evaluate("Target.createBrowserContext").allowed is False
    assert policy.with_multi_tab(True).evaluate("Target.createTarget").allowed is True
    settings = SimpleNamespace(
        instance_allow_multi_tab=True,
        instance_cdp_admin_allow="Fetch.enable",
    )
    from_settings = CdpPolicy.from_settings(settings)
    assert from_settings.allow_multi_tab is True
    assert from_settings.evaluate("Target.createTarget").allowed is True
    assert from_settings.evaluate("Fetch.enable").allowed is True


def test_image_pixels_parses_png_and_jpeg() -> None:
    """降级路径的帧尺寸解析：PNG IHDR / JPEG SOF0 / base64 文本与字节。"""
    import base64

    from api_service.instances.screencast import image_pixels

    assert image_pixels(png_bytes(390, 844)) == (390, 844)
    assert image_pixels(jpeg_bytes(200, 100)) == (200, 100)
    assert image_pixels(base64.b64encode(png_bytes(12, 34)).decode()) == (12, 34)
    assert image_pixels(base64.b64encode(jpeg_bytes(56, 78))) == (56, 78)
    assert image_pixels(b"not-an-image") == (0, 0)


class FallbackClient(FakeClient):
    """假 CDP client：startScreencast 失败、captureScreenshot 返回固定图片。"""

    def __init__(self, *, fail_start: bool = True, data: str | None = None) -> None:
        super().__init__()
        self.fail_start = fail_start
        self.data = (
            data
            if data is not None
            else __import__("base64").b64encode(png_bytes(390, 844)).decode()
        )
        self.captures = 0

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {"method": method, "params": dict(params or {}), "session_id": session_id}
        )
        if method == "Target.attachToTarget":
            return {"sessionId": "SESSION-1"}
        if method == "Page.startScreencast" and self.fail_start:
            raise RuntimeError("screencast unavailable")
        if method == "Page.captureScreenshot":
            self.captures += 1
            return {"data": self.data}
        return {}


def test_screencast_falls_back_to_screenshots() -> None:
    """FR-4.4：startScreencast 失败 -> 500ms captureScreenshot，frame 仍是 11 字段。"""

    async def scenario() -> None:
        client = FallbackClient()
        published: list[dict[str, Any]] = []
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(idle_pause_seconds=None, fallback_interval=0.05),
            viewport={"width": 390, "height": 844},
            on_frame=published.append,
            clock=StepClock(step=1.0),
        )
        assert await screencast.start() is True
        assert screencast.mode == "screenshot"
        assert screencast.degraded is True
        await until(lambda: len(published) >= 2, timeout=2.0)
        frame = published[0]
        assert tuple(frame) == FRAME_FIELDS
        assert (frame["width"], frame["height"]) == (390, 844)
        assert (frame["device_width"], frame["device_height"]) == (390, 844)
        assert frame["format"] == "jpeg"
        stats = screencast.stats()
        assert stats["mode"] == "screenshot" and stats["degraded"] is True
        assert stats["fallback_frames"] >= 2
        assert "screencast unavailable" in str(stats["last_error"])
        await screencast.stop()
        assert screencast.mode == "off"
        assert client.find("Target.detachFromTarget")
        assert not client.find("Page.stopScreencast"), "降级模式没有 screencast 可停"

    asyncio.run(scenario())


def test_screencast_fallback_pause_resume() -> None:
    """降级模式同样支持暂停 / 恢复（暂停后不再出帧，恢复后继续）。"""

    async def scenario() -> None:
        client = FallbackClient()
        published: list[dict[str, Any]] = []
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(idle_pause_seconds=None, fallback_interval=0.05),
            viewport={"width": 390, "height": 844},
            on_frame=published.append,
            clock=StepClock(step=1.0),
        )
        await screencast.start()
        await until(lambda: published, timeout=2.0)
        await screencast.pause(reason="no_viewer")
        assert screencast.paused is True
        await asyncio.sleep(0.15)
        baseline = len(published)
        await asyncio.sleep(0.15)
        assert len(published) == baseline, "暂停后不得继续截图"
        await screencast.resume()
        await until(lambda: len(published) > baseline, timeout=2.0)
        await screencast.stop()

    asyncio.run(scenario())


def test_screencast_fallback_disabled_returns_false() -> None:
    """关闭降级时保持原语义：start 返回 False 并 detach（不假装在采集）。"""

    async def scenario() -> None:
        client = FallbackClient()
        screencast = Screencast(
            client,
            target_id="T1",
            options=ScreencastOptions(
                idle_pause_seconds=None, fallback_enabled=False
            ),
            viewport={"width": 390, "height": 844},
            on_frame=lambda frame: None,
            clock=StepClock(step=1.0),
        )
        assert await screencast.start() is False
        assert screencast.mode == "off"
        assert "screencast unavailable" in str(screencast.last_error)
        assert client.find("Target.detachFromTarget")

    asyncio.run(scenario())


def test_launcher_direct_endpoint_and_bootstrap_payload() -> None:
    """direct 端点只认回环；bootstrap 载荷与设备记录同口径（FR-2.3 / FR-2.11）。"""
    from api_service.instances.launcher import (
        DeviceSelection,
        LaunchedSession,
        device_bootstrap,
        direct_endpoint_of,
    )

    endpoint = direct_endpoint_of("ws://127.0.0.1:9222/devtools/browser/x")
    assert endpoint is not None
    assert endpoint.websocket_url == "ws://127.0.0.1:9222/devtools/browser/x"
    assert endpoint.http_url == "http://127.0.0.1:9222"
    assert direct_endpoint_of("ws://10.0.0.5:9222/devtools/browser/x") is None
    assert direct_endpoint_of("ws://example.com:9222/devtools/browser/x") is None
    assert direct_endpoint_of(None) is None

    session = LaunchedSession(
        plan=None, driver=None, context=None, page=None,
        browser_ws_url="ws://localhost:9333/devtools/browser/y",
    )
    assert session.direct_available is True
    assert session.direct_endpoint is not None
    assert session.direct_endpoint.http_url == "http://localhost:9333"
    offline = LaunchedSession(plan=None, driver=None, context=None, page=None)
    assert offline.direct_available is False
    assert offline.direct_endpoint is None

    selection = DeviceSelection(
        mode="wechat",
        device_id="dev_wechat_iphone_001",
        group="iphone",
        record={"userAgent": "UA", "width": 390, "height": 844, "pixelRatio": 3.0, "platform": "iPhone"},
        digest="abc",
    )
    payload = device_bootstrap(selection, init_scripts=["a", " ", "b"])
    assert payload["user_agent"] == "UA"
    assert payload["viewport"] == {"width": 390, "height": 844, "dpr": 3.0}
    # 与驱动层 _resolve_emulation 同口径：非 Android（iPhone）走桌面布局
    assert payload["mobile"] is False and payload["has_touch"] is True
    assert payload["screen_orientation"] == {"type": "portraitPrimary", "angle": 0}
    assert payload["init_scripts"] == ["a", "b"]
    android = DeviceSelection(
        mode="wechat",
        device_id="dev_wechat_android_001",
        group="android",
        record={
            "userAgent": "Mozilla/5.0 (Linux; Android 16) TestUA",
            "width": 393,
            "height": 873,
            "pixelRatio": 2.75,
            "platform": "Linux aarch64",
        },
        digest="def",
    )
    android_payload = device_bootstrap(android)
    assert android_payload["mobile"] is True
    assert android_payload["screen_orientation"] == {
        "type": "portraitPrimary",
        "angle": 0,
    }


def test_relay_direct_metadata() -> None:
    """direct 元数据与 manager 的 cdp 块对齐；非回环返回 None（回落 relay）。"""
    from api_service.instances.cdp_relay import direct_metadata_of
    from api_service.instances.launcher import LaunchedSession

    session = LaunchedSession(
        plan=None, driver=None, context=None, page=None,
        browser_ws_url="ws://127.0.0.1:9222/devtools/browser/x",
    )
    meta = direct_metadata_of(session)
    assert meta is not None
    assert meta["mode"] == "direct"
    assert meta["ws_url"].startswith("ws://127.0.0.1:9222/")
    assert meta["http_url"] == "http://127.0.0.1:9222"
    assert meta["ticket"] is None
    assert "调试" in meta["warning"]
    assert direct_metadata_of(
        LaunchedSession(plan=None, driver=None, context=None, page=None)
    ) is None
    assert direct_metadata_of(None) is None


def test_relay_bootstraps_new_target_before_releasing_response() -> None:
    """多标签：createTarget 的响应要等新标签 Emulation + init script 下发完才回客户端。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector(auto_respond=True)
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            auto_screencast=False,
            allow_multi_tab=True,
            clock=StepClock(step=5.0),
        )
        assert relay.hide_secondary_pages is False, "多标签开启时不能隐藏副标签"
        runtime = make_runtime(
            page=SimpleNamespace(
                url="about:blank",
                _tab=SimpleNamespace(target=SimpleNamespace(targetId="T-MAIN")),
            ),
            bootstrap=BASIC_BOOTSTRAP,
        )
        ready = asyncio.create_task(relay.on_instance_ready(runtime))
        await until(lambda: connector.transports)
        observation = connector.transports[0]
        get_targets = observation.find("Target.getTargets")[0]
        observation.push(
            {
                "id": get_targets["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "T-MAIN", "type": "page", "url": "about:blank"}
                    ]
                },
            }
        )
        await asyncio.wait_for(ready, timeout=5.0)

        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(
            ws_message("Target.createTarget", request_id=7, params={"url": "about:blank"})
        )
        await until(lambda: upstream.sent)
        upstream.push({"id": upstream.sent[0]["id"], "result": {"targetId": "T-NEW"}})
        await until(lambda: observation.find("Target.attachToTarget"))
        attach = observation.find("Target.attachToTarget")[0]
        assert attach["params"] == {"targetId": "T-NEW", "flatten": True}
        observation.push({"id": attach["id"], "result": {"sessionId": "S-NEW"}})
        await until(lambda: ws.sent)
        assert ws.sent[0] == {"id": 7, "result": {"targetId": "T-NEW"}}
        ua_call = observation.find("Emulation.setUserAgentOverride")[0]
        assert ua_call["params"]["userAgent"] == BASIC_BOOTSTRAP["user_agent"]
        assert ua_call["sessionId"] == "S-NEW"
        metrics = observation.find("Emulation.setDeviceMetricsOverride")[0]
        assert metrics["params"] == {
            "width": 390,
            "height": 844,
            "deviceScaleFactor": 3.0,
            "mobile": True,
            "screenWidth": 390,
            "screenHeight": 844,
            "screenOrientation": {"type": "portraitPrimary", "angle": 0},
        }
        assert observation.find("Emulation.setTouchEmulationEnabled")[0]["params"][
            "enabled"
        ] is True
        scripts = observation.find("Page.addScriptToEvaluateOnNewDocument")
        assert [item["params"]["source"] for item in scripts] == BASIC_BOOTSTRAP[
            "init_scripts"
        ]
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert bridge.bootstrap_ok == 1 and bridge.bootstrap_failures == 0
        assert bridge.bootstrap_sessions == {"T-NEW": "S-NEW"}
        assert "S-NEW" in bridge.own_sessions
        assert bridge.stats()["multi_tab"]["bootstrapped"] == 1
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_relay_denies_when_target_bootstrap_fails() -> None:
    """bootstrap 失败：关掉新标签、回明确 CDP error，并保持后续拦截（fail closed）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector(auto_respond=True)
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            auto_screencast=False,
            allow_multi_tab=True,
            clock=StepClock(step=5.0),
        )
        runtime = make_runtime(
            page=SimpleNamespace(url="about:blank"),
            bootstrap=BASIC_BOOTSTRAP,
        )
        ready = asyncio.create_task(relay.on_instance_ready(runtime))
        await until(lambda: connector.transports)
        observation = connector.transports[0]
        get_targets = observation.find("Target.getTargets")[0]
        observation.push(
            {
                "id": get_targets["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "T-MAIN", "type": "page", "url": "about:blank"}
                    ]
                },
            }
        )
        await asyncio.wait_for(ready, timeout=5.0)

        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        ws.incoming.put_nowait(
            ws_message("Target.createTarget", request_id=7, params={"url": "about:blank"})
        )
        await until(lambda: upstream.sent)
        upstream.push({"id": upstream.sent[0]["id"], "result": {"targetId": "T-BAD"}})
        await until(lambda: observation.find("Target.attachToTarget"))
        attach = observation.find("Target.attachToTarget")[0]
        observation.push(
            {"id": attach["id"], "error": {"code": -32000, "message": "attach rejected"}}
        )
        await until(lambda: ws.sent)
        error = ws.sent[0]
        assert error["id"] == 7
        assert error["error"]["code"] == -32601
        assert "bootstrap" in error["error"]["message"]
        assert error["error"]["data"]["method"] == "Target.createTarget"
        assert observation.find("Target.closeTarget"), "失败的新标签必须被关掉"
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert bridge.multi_tab_broken is True
        ws.incoming.put_nowait(
            ws_message("Target.createTarget", request_id=8, params={"url": "about:blank"})
        )
        await until(lambda: len(ws.sent) >= 2)
        assert ws.sent[1]["error"]["code"] == -32601
        assert len(upstream.find("Target.createTarget")) == 1, "broken 之后不得再发上游"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_multi_tab_hides_anchor_tab_but_shows_new_tabs() -> None:
    """多标签开启时仍隐藏 nodriver 锚点 tab，但客户端新建的标签可见。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector(auto_respond=True)
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            auto_screencast=False,
            allow_multi_tab=True,
            clock=StepClock(step=5.0),
        )
        runtime = make_runtime(
            page=SimpleNamespace(
                url="about:blank",
                _tab=SimpleNamespace(target=SimpleNamespace(targetId="T-MAIN")),
            )
        )
        ready = asyncio.create_task(relay.on_instance_ready(runtime))
        await until(lambda: connector.transports)
        observation = connector.transports[0]
        get_targets = observation.find("Target.getTargets")[0]
        observation.push(
            {
                "id": get_targets["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "T-ANCHOR", "type": "page", "url": "about:blank"},
                        {"targetId": "T-MAIN", "type": "page", "url": "about:blank"},
                    ]
                },
            }
        )
        await asyncio.wait_for(ready, timeout=5.0)
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert bridge.anchor_targets == {"T-ANCHOR"}
        assert bridge.is_visible_target("T-ANCHOR", "page") is False
        assert bridge.is_visible_target("T-MAIN", "page") is True
        assert bridge.is_visible_target("T-NEW", "page") is True
        assert bridge.is_visible_target("T-IFRAME", "iframe") is True
        await relay.shutdown()

    asyncio.run(scenario())


def test_allow_multi_tab_shows_secondary_targets() -> None:
    """多标签开启时副标签事件正常透传（hide_secondary_pages 联动）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(
            manager,
            connect=connector.connect,
            auto_screencast=False,
            allow_multi_tab=True,
        )
        runtime = make_runtime(
            page=SimpleNamespace(
                url="about:blank",
                _tab=SimpleNamespace(target=SimpleNamespace(targetId="T-MAIN")),
            )
        )
        ws, upstream, task = await open_client(relay, manager, connector, runtime=runtime)
        upstream.push(
            {
                "method": "Target.targetCreated",
                "params": {"targetInfo": {"targetId": "T-SIDE", "type": "page", "url": "about:blank"}},
            }
        )
        await until(lambda: ws.sent)
        assert ws.sent[0]["params"]["targetInfo"]["targetId"] == "T-SIDE"
        await close_client(ws, task, relay)

    asyncio.run(scenario())



# --------------------------------------------------------------------------- #
# 10. P1 兼容：Puppeteer / chrome-devtools-mcp 握手（FR-2.2）
# --------------------------------------------------------------------------- #


def test_rewrite_target_filter_for_puppeteer() -> None:
    """Puppeteer 的「排除 page」过滤器被改写成「排除 tab」，页面才能在浏览器级 attach。"""
    from api_service.instances.cdp_relay import rewrite_target_filter

    rewritten = rewrite_target_filter(
        "Target.setAutoAttach",
        {"autoAttach": True, "filter": [{"type": "page", "exclude": True}, {}]},
    )
    assert rewritten == {
        "autoAttach": True,
        "filter": [{"type": "tab", "exclude": True}, {}],
    }
    only_exclude = rewrite_target_filter(
        "Target.setAutoAttach", {"filter": [{"type": "page", "exclude": True}]}
    )
    assert only_exclude["filter"] == [{"type": "tab", "exclude": True}, {}]
    # 已经排除 tab 的不重复加
    already = rewrite_target_filter(
        "Target.setAutoAttach",
        {"filter": [{"type": "tab", "exclude": True}, {"type": "page", "exclude": True}, {}]},
    )
    assert already["filter"] == [{"type": "tab", "exclude": True}, {}]
    # 不影响其它类型 / 其它方法 / 没有 filter 的调用
    assert rewrite_target_filter(
        "Target.setAutoAttach", {"filter": [{"type": "browser", "exclude": True}]}
    ) is None
    assert rewrite_target_filter("Target.setAutoAttach", {"autoAttach": True}) is None
    assert rewrite_target_filter(
        "Page.enable", {"filter": [{"type": "page", "exclude": True}]}
    ) is None


def test_client_auto_attach_filter_is_rewritten_upstream() -> None:
    """客户端握手用的 setAutoAttach 过滤器必须在转发前改写（否则 Puppeteer 会挂住）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            ws_message(
                "Target.setAutoAttach",
                request_id=3,
                params={
                    "autoAttach": True,
                    "waitForDebuggerOnStart": True,
                    "flatten": True,
                    "filter": [{"type": "page", "exclude": True}, {}],
                },
            )
        )
        await until(lambda: upstream.sent)
        forwarded = upstream.find("Target.setAutoAttach")[0]
        assert forwarded["params"]["filter"] == [{"type": "tab", "exclude": True}, {}]
        assert forwarded["params"]["waitForDebuggerOnStart"] is True
        upstream.push({"id": forwarded["id"], "result": {}})
        await until(lambda: ws.sent)
        assert ws.sent[0] == {"id": 3, "result": {}}
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_tab_targets_are_hidden_from_clients() -> None:
    """tab 目标（Chrome 的 tab-target 模型）对客户端一律隐藏，页面照常可见。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        upstream.push(
            {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "TAB-1", "type": "tab"}}}
        )
        upstream.push(
            {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T-MAIN", "type": "page"}}}
        )
        upstream.push(
            {
                "method": "Target.attachedToTarget",
                "params": {"sessionId": "S-TAB", "targetInfo": {"targetId": "TAB-1", "type": "tab"}},
            }
        )
        upstream.push(
            {
                "method": "Target.attachedToTarget",
                "params": {"sessionId": "S-MAIN", "targetInfo": {"targetId": "T-MAIN", "type": "page"}},
            }
        )
        ws.incoming.put_nowait(ws_message("Target.getTargets", request_id=9))
        await until(lambda: upstream.sent)
        upstream.push(
            {
                "id": upstream.find("Target.getTargets")[0]["id"],
                "result": {
                    "targetInfos": [
                        {"targetId": "TAB-1", "type": "tab"},
                        {"targetId": "T-MAIN", "type": "page", "url": "about:blank"},
                        {"targetId": "SW-1", "type": "service_worker"},
                    ]
                },
            }
        )
        await until(lambda: len(ws.sent) >= 3)
        methods = [(item.get("method"), (item.get("params") or {}).get("targetInfo", {}).get("type")) for item in ws.sent[:2]]
        assert methods == [("Target.targetCreated", "page"), ("Target.attachedToTarget", "page")]
        targets = [item for item in ws.sent if "result" in item and "targetInfos" in item["result"]]
        assert [info["targetId"] for info in targets[0]["result"]["targetInfos"]] == [
            "T-MAIN",
            "SW-1",
        ]
        bridge = relay.bridge("ins_test")
        assert bridge is not None
        assert "S-TAB" not in bridge.sessions, "隐藏 tab 的 session 不得登记"
        await close_client(ws, task, relay)

    asyncio.run(scenario())


def test_script_injection_is_allowed_and_audited() -> None:
    """脚本注入默认放行（客户端 utility script），但落 kind=script 审计动作（只存摘要）。"""

    async def scenario() -> None:
        manager = FakeManager()
        connector = FakeConnector()
        relay = CdpRelay(manager, connect=connector.connect, auto_screencast=False)
        ws, upstream, task = await open_client(relay, manager, connector)
        ws.incoming.put_nowait(
            ws_message(
                "Page.addScriptToEvaluateOnNewDocument",
                request_id=4,
                params={"source": "Object.defineProperty(navigator,'x',{value:1})"},
            )
        )
        await until(lambda: upstream.sent and manager.actions)
        assert upstream.methods() == ["Page.addScriptToEvaluateOnNewDocument"]
        action = manager.actions[-1]
        assert action["kind"] == "script"
        assert action["method"] == "Page.addScriptToEvaluateOnNewDocument"
        assert action["digest"] and "defineProperty" not in json.dumps(action, ensure_ascii=False)
        upstream.push({"id": upstream.sent[0]["id"], "result": {"identifier": "1"}})
        await until(lambda: ws.sent)
        assert ws.sent[0] == {"id": 4, "result": {"identifier": "1"}}
        await close_client(ws, task, relay)

    asyncio.run(scenario())
