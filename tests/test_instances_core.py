"""设备实例核心单元测试（2026-11-26 实例 / CDP 需求 §4.1 / §5 / §6 / §11）。

覆盖面（全部用假 launcher，不启动真 Chrome）：

1. 状态机：迁移表合法性、preparing -> ready、closing -> closed、failed、expired；
2. 配额：全局 429 / 单 token 429 / 同设备 409（带 Retry-After 与稳定 err_code）；
3. 设备绑定：device.mode 必填、device.id 定位、dry_run 只回计划（不启浏览器）；
4. TTL 与空闲回收：reap_once 推进到 expired，事件流带 ttl_expired / idle_timeout；
5. REST 错误码：instance_not_ready / instance_gone / not_found / invalid_spec / forbidden_scope；
6. CDP 面：票据（只存 hash、错误票据 401）、Chrome 形状发现端点、WS 入口委托 manager.proxy_cdp；
7. 观察台数据面：截图、语义动作、动作历史、SSE 事件 JSON 增量；
8. 服务能力：/healthz 实例总览、/capabilities 的 instances/cdp 字段、OpenAPI 端点。

真 Chrome 用例只在系统存在可解析的 Chrome/Chromium 时运行，缺失时 skip 并说明原因。
"""

from __future__ import annotations

import asyncio
import base64
import functools
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.auth import (
    INSTANCE_CDP_SCOPE,
    INSTANCE_READ_SCOPE,
    INSTANCE_WRITE_SCOPE,
    effective_scopes,
    generate_api_token,
    hash_token,
    make_salt,
    token_prefix_of,
)
from api_service.config import APISettings
from api_service.errors import ApiError
from api_service.instances.launcher import (
    DeviceSelection,
    InstanceLauncher,
    LaunchedSession,
)
from api_service.instances.manager import (
    ACTIVE_INSTANCE_STATES,
    INSTANCE_TRANSITIONS,
    InstanceManager,
    InstanceState,
)
from api_service.main import create_app, instance_token_principal
from libs.kunkun_engine.errors import ErrCode

#: 统一信封必备字段
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}


# --------------------------------------------------------------------------- #
# 假驱动 / 假 launcher（不启动真 Chrome）
# --------------------------------------------------------------------------- #


def png_bytes(width: int = 393, height: int = 873) -> bytes:
    """构造带合法 IHDR 的 PNG 字节（足够让 image_size_of 解析尺寸）。"""
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\r"
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + b"\x00" * 8
    )


class FakePage:
    """满足 DriverPage 子集的假页面：记录调用，返回固定形状的结果。

    `error` + `error_on` 用于注入驱动层异常（覆盖语义动作的错误映射：超时/导航中/
    target closed/截图失败等，见 tests 里的 7b 段）。
    """

    def __init__(self) -> None:
        self.url = "about:blank"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.error: BaseException | None = None
        self.error_on: set[str] = set()

    def _record(self, name: str, **payload: Any) -> None:
        self.calls.append((name, payload))

    def _maybe_raise(self, name: str) -> None:
        """按 `error_on` 注入异常（模拟驱动层 wait 超时 / 上下文销毁等）。"""
        if self.error is not None and name in self.error_on:
            raise self.error

    async def screenshot(self, path=None, type="png", quality=None, full_page=False, scale="device") -> bytes:
        self._maybe_raise("screenshot")
        self._record("screenshot", type=type, quality=quality, full_page=full_page)
        return png_bytes()

    async def evaluate(self, js: str, arg: Mapping[str, Any] | None = None) -> Any:
        self._maybe_raise("evaluate")
        self._record("evaluate", js=js)
        if "getBoundingClientRect" in js:
            return {"x": 100.0, "y": 200.0, "width": 40.0, "height": 20.0, "tag": "button"}
        if "focus()" in js:
            return True
        if "scrollIntoView" in js:
            return True
        if js.strip() == "document.title":
            return "Example Domain"
        return {"ok": True}

    async def navigate(self, url: str, wait_until: str = "domcontentloaded", timeout_ms: int | None = None) -> None:
        self._maybe_raise("navigate")
        self._record("navigate", url=url, wait_until=wait_until)
        self.url = url

    async def mouse_click(self, x, y, *, button="left", click_count=1, delay_ms=0) -> None:
        self._maybe_raise("mouse_click")
        self._record("mouse_click", x=x, y=y)

    async def mouse_move(self, x, y, steps: int = 1) -> None:
        self._maybe_raise("mouse_move")
        self._record("mouse_move", x=x, y=y)

    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        self._maybe_raise("type_text")
        self._record("type_text", length=len(text))

    async def press(self, key: str) -> None:
        self._maybe_raise("press")
        self._record("press", key=key)

    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        self._maybe_raise("wheel")
        self._record("wheel", dx=dx, dy=dy)

    async def wait_for_selector(self, selector: str, state: str = "visible", timeout_ms: int | None = None) -> Any:
        self._maybe_raise("wait_for_selector")
        self._record("wait_for_selector", selector=selector, state=state)
        return None

    async def wait_for_load_state(self, state: str = "load", timeout_ms: int | None = None) -> None:
        self._record("wait_for_load_state", state=state)

    async def wait(self, ms: int) -> None:
        self._record("wait", ms=ms)

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        self._record("wait_body_visible")

    def frames(self) -> list[Any]:
        return []

    @property
    def main_frame(self) -> Any:
        return self

    async def close(self) -> None:
        self._record("close")


class FakeContext:
    """满足 DriverContext 子集的假上下文。"""

    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.timeout_ms: int | None = None
        self.init_scripts: list[str] = []

    async def new_page(self) -> FakePage:
        return self.page

    async def add_init_script(self, js: str) -> None:
        self.init_scripts.append(js)

    def set_default_navigation_timeout(self, ms: int) -> None:
        self.timeout_ms = ms


class FakeDriver:
    """满足 BrowserDriver 子集的假驱动。"""

    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.context = FakeContext(page)
        self.closed = False

    async def new_context(self, options: Any | None = None) -> FakeContext:
        return self.context

    async def close(self) -> None:
        self.closed = True


class FakeLauncher(InstanceLauncher):
    """真实设备解析 + 假启动：设备库口径/资料目录与生产一致，只是不起 Chrome。"""

    def __init__(self, settings: APISettings, *, delay: float = 0.0) -> None:
        super().__init__(settings)
        self.delay = delay
        self.launch_calls: list[Any] = []
        self.sessions: list[LaunchedSession] = []
        self.proxy_checks: list[str] = []
        self.fail_with: ApiError | None = None
        #: 假浏览器 pid：默认 None（不做存活判定，也不等进程退出）；
        #: 崩溃用例会设成可控值并配合注入的 pid_check。
        self.pid: int | None = None
        #: 假 Chrome 浏览器级 ws 地址：默认回环（direct 模式可解析出调试端点），
        #: 非回环地址用来覆盖「direct 回落 relay」的分支。
        self.browser_ws_url: str | None = (
            "ws://127.0.0.1:9222/devtools/browser/fake"
        )
        self.page = FakePage()
        self.driver = FakeDriver(self.page)

    async def check_proxy(self, proxy: str | None) -> None:
        if proxy:
            self.proxy_checks.append(proxy)

    async def launch(self, plan: Any) -> LaunchedSession:
        self.launch_calls.append(plan)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_with is not None:
            raise self.fail_with
        session = LaunchedSession(
            plan=plan,
            driver=self.driver,
            context=self.driver.context,
            page=self.page,
            browser_ws_url=self.browser_ws_url,
            pid=self.pid,
        )
        self.sessions.append(session)
        return session


class FakeSupervisor:
    """不启动子进程的调度器替身（实例测试不碰任务队列）。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        storage.init_db(self.settings.db_path)

    async def stop(self) -> None:
        return None


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """指向临时目录的服务配置（不污染工作区 api_data/）。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


@contextmanager
def running_app(
    tmp_path: Path,
    *,
    delay: float = 0.0,
    pid_check: Callable[[int | None], bool] | None = None,
    **overrides: object,
) -> Iterator[tuple[TestClient, APISettings, FakeLauncher]]:
    """构造 app（注入 FakeSupervisor + FakeLauncher + 可控 pid 判活）并进入 lifespan。

    `pid_check` 默认恒 True（假实例没有真实进程）；崩溃用例注入可切换的判定函数。
    """
    settings = make_settings(tmp_path, **overrides)
    launcher = FakeLauncher(settings, delay=delay)
    resolved_pid_check = pid_check or (lambda _pid: True)

    def manager_factory(resolved_settings: APISettings) -> InstanceManager:
        return InstanceManager(
            resolved_settings,
            launcher=launcher,
            token_principal_resolver=instance_token_principal,
            pid_check=resolved_pid_check,
        )

    application = create_app(
        settings,
        supervisor_factory=FakeSupervisor,
        instance_manager_factory=manager_factory,
    )
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, settings, launcher
    finally:
        storage.close_connections()


def bearer(token: str) -> dict[str, str]:
    """Bearer 鉴权头。"""
    return {"Authorization": f"Bearer {token}"}


def admin_token(settings: APISettings) -> str:
    """读取首次启动引导 token（含全部 scope）。"""
    return settings.token_file.read_text(encoding="utf-8").strip()


def register_token(settings: APISettings, scopes: list[str]) -> str:
    """在库里登记一个受限 token，返回明文。"""
    token = generate_api_token()
    salt = make_salt()
    storage.create_api_token(
        name="instance-test",
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=scopes,
        db_path=settings.db_path,
    )
    return token


def manager_of(client: TestClient) -> InstanceManager:
    """取 lifespan 创建的实例管理器。"""
    manager = client.app.state.instance_manager
    assert isinstance(manager, InstanceManager)
    return manager


def run_in_app_loop(
    client: TestClient, func: Callable[..., Any], *args: Any, **kwargs: Any
) -> Any:
    """在**应用自己的事件循环**上执行一个 manager 协程（t30）。

    为什么不能 asyncio.run：TestClient 在 lifespan 期间用 anyio 的 BlockingPortal
    持有应用的 loop，manager 的 _launch_tasks / 后台回收协程都绑在这个 loop 上。
    测试线程再用 asyncio.run() 开**第二个 loop** 去 await 同一批 task，就会得到
    RuntimeError: Future attached to a different loop —— 只在启动 task 恰好还没结束时
    必现（属测试设计的隐性竞态，不是产品缺陷；产品语义不动）。

    约定：本文件所有「驱动 manager 协程」的调用都走这里。确实需要跨 loop 的场景
    （服务已停、portal 已关闭）才允许 asyncio.run，并在用例里注释原因。
    """
    portal = getattr(client, "portal", None)
    if portal is None:  # pragma: no cover - 本文件没有「服务已停」的 manager 用例
        raise RuntimeError(
            "run_in_app_loop 必须在 TestClient 的 lifespan 内调用（client.portal 不可用）"
        )
    return portal.call(functools.partial(func, *args, **kwargs))


#: UA 里的网络类型片段（随机取样会按代理类型改写成 WIFI/4G/5G，不算设备身份）
_NET_TYPE_RE = re.compile(r"NetType/[A-Za-z0-9]+")


def _mask_net_type(user_agent: Any) -> str:
    """抹平 UA 的网络类型，用于「同一台设备换 NetType 前后」的比对。"""
    return _NET_TYPE_RE.sub("NetType/*", str(user_agent or ""))


class _UnavailableRelay:
    """relay 未就绪的替身：available=False，任何连接都应被 manager 以 503 拒绝。"""

    available = False

    async def handle_cdp(self, binding: Any) -> None:  # pragma: no cover - 不会被调用
        raise AssertionError("relay 不可用时不应收到连接")


def ws_denial(client: TestClient, url: str, token: str | None = None) -> Any:
    """连 WS 并返回握手拒绝响应（Starlette 的 WebSocketDenialResponse 本身就是响应）。"""
    options: dict[str, Any] = (
        {"headers": {"Authorization": f"Bearer {token}"}} if token else {}
    )
    with pytest.raises(Exception) as info, client.websocket_connect(url, **options):
        pass
    return getattr(info.value, "response", info.value)


def create_instance(
    client: TestClient,
    token: str,
    *,
    wait: float = 10.0,
    mode: str = "wechat",
    device_id: str | None = None,
    **extra: Any,
) -> Any:
    """POST /api/v1/instances（默认同步等到 ready）。"""
    body: dict[str, Any] = {"device": {"mode": mode, "id": device_id}}
    body.update(extra)
    return client.post(
        f"/api/v1/instances?wait={wait}", json=body, headers=bearer(token)
    )


# --------------------------------------------------------------------------- #
# 1. 状态机
# --------------------------------------------------------------------------- #


def test_state_machine_transitions_are_declared() -> None:
    """迁移表：preparing -> ready -> closing -> closed，异常 failed，超时 expired。"""
    assert InstanceState.READY in INSTANCE_TRANSITIONS[InstanceState.PREPARING]
    assert InstanceState.FAILED in INSTANCE_TRANSITIONS[InstanceState.PREPARING]
    assert InstanceState.CLOSING in INSTANCE_TRANSITIONS[InstanceState.READY]
    assert InstanceState.EXPIRED in INSTANCE_TRANSITIONS[InstanceState.READY]
    assert InstanceState.CLOSED in INSTANCE_TRANSITIONS[InstanceState.CLOSING]
    # 终态不可复活
    for state in (InstanceState.CLOSED, InstanceState.FAILED, InstanceState.EXPIRED):
        assert INSTANCE_TRANSITIONS[state] == frozenset()
        assert state.is_terminal and not state.is_active
    assert {state.value for state in ACTIVE_INSTANCE_STATES} == {"preparing", "ready"}


def test_invalid_transition_is_rejected(monkeypatch) -> None:
    """非法迁移（closed -> ready）被拒绝且不改变状态。"""
    settings = make_settings(Path("/tmp") / "kunkun-instance-test")
    launcher = FakeLauncher(settings)
    manager = InstanceManager(settings, launcher=launcher, auto_load_relay=False)
    record = _make_record(manager, "ins_invalid_transition")
    manager._transition(record, InstanceState.READY, reason="preparing->ready")
    assert record.status is InstanceState.READY
    manager._transition(record, InstanceState.CLOSED, reason="close")
    assert record.status is InstanceState.CLOSED
    manager._transition(record, InstanceState.READY, reason="closed->ready")
    assert record.status is InstanceState.CLOSED


def _make_record(manager: InstanceManager, instance_id: str) -> Any:
    """手工构造一条记录（只测状态机，不落库）。"""
    now = manager._clock()
    from api_service.instances.manager import InstanceRecord

    record = InstanceRecord(
        instance_id=instance_id,
        mode="wechat",
        device={"device_id": f"dev_wechat_android_{instance_id[-3:]}"},
        device_id=f"dev_wechat_android_{instance_id[-3:]}",
        device_digest="d" * 64,
        headless=True,
        profile_mode="ephemeral",
        profile_key=None,
        overlay={"mode": "viewer"},
        cdp_mode="relay",
        cdp_role="controller",
        ticket_ttl_seconds=600,
        owner_token_id="tok_test",
        created_ts=now,
        expires_ts=now + 900,
        idle_seconds=300,
        ttl_seconds=900,
        last_active_ts=now,
    )
    manager._records[instance_id] = record
    return record


# --------------------------------------------------------------------------- #
# 2. 创建 + 就绪 + REST 查询
# --------------------------------------------------------------------------- #


def test_create_reaches_ready_and_list_returns_200(tmp_path: Path) -> None:
    """POST /instances?wait -> ready；GET 列表/详情返回 200 且不含票据明文。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        response = create_instance(client, token, wait=10)
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == ENVELOPE_KEYS
        data = body["data"]
        assert data["status"] == "ready"
        assert data["instance_id"].startswith("ins_")
        assert data["engine"] == "chromium" and data["driver"] == "nodriver"
        assert data["device"]["user_agent"]
        assert data["device"]["viewport"]["width"] > 0
        assert data["cdp"]["protocol"] == "1.3"
        assert data["overlay"]["mode"] == "viewer"
        assert launcher.launch_calls, "假 launcher 应该被调用一次"

        listing = client.get("/api/v1/instances", headers=bearer(token))
        assert listing.status_code == 200
        listed = listing.json()["data"]
        assert listed["count"] == 1
        assert listed["next_cursor"] is None
        item = listed["items"][0]
        assert item["instance_id"] == data["instance_id"]
        assert item["cdp"]["ticket_available"] is True
        assert "ticket" not in item["cdp"] or item["cdp"]["ticket"] is None

        detail = client.get(
            f"/api/v1/instances/{data['instance_id']}", headers=bearer(token)
        )
        assert detail.status_code == 200
        assert detail.json()["data"]["status"] == "ready"
        assert detail.json()["data"]["stats"]["actions"] == 0


def test_create_returns_202_then_ready(tmp_path: Path) -> None:
    """?wait=0 返回 202 preparing，轮询后转 ready。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        response = create_instance(client, token, wait=0)
        assert response.status_code == 202, response.text
        assert response.json()["data"]["status"] in {"preparing", "ready"}
        instance_id = response.json()["data"]["instance_id"]
        manager_of(client)
        assert client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).status_code == 200


def test_dry_run_returns_plan_without_launching(tmp_path: Path) -> None:
    """dry_run：回设备与启动计划，不启动浏览器、不产生实例 id。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        response = create_instance(
            client,
            token,
            wait=0,
            dry_run=True,
            browser={"profile": "persist", "headless": True},
            proxy={"endpoint": "socks5://127.0.0.1:1080"},
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["dry_run"] is True
        assert data["instance_id"] is None
        assert data["plan"]["engine"] == "chromium"
        assert data["plan"]["profile"]["mode"] == "persist"
        assert data["plan"]["proxy"]["configured"] is True
        assert launcher.launch_calls == [], "dry_run 不能启动浏览器"
        assert client.get("/api/v1/instances", headers=bearer(token)).json()["data"][
            "count"
        ] == 0
        # dry_run 也不应该在磁盘上建资料目录
        assert not (settings.instances_dir / "ins_dryrun").exists()


# --------------------------------------------------------------------------- #
# 3. 配额与设备锁
# --------------------------------------------------------------------------- #


def test_global_quota_returns_429_with_retry_after(tmp_path: Path) -> None:
    """全局实例上限（2）：第 3 个返回 429 instance_limit_reached + Retry-After。"""
    # 允许共享设备：本用例只验证配额，避免随机取样撞同一台设备被设备锁拦成 409
    with running_app(
        tmp_path, max_instances=2, instance_token_limit=3, instance_allow_shared_device=True
    ) as (
        client,
        settings,
        _launcher,
    ):
        token = admin_token(settings)
        assert create_instance(client, token, wait=5).status_code == 200
        assert create_instance(client, token, wait=5).status_code == 200
        third = create_instance(client, token, wait=5)
        assert third.status_code == 429, third.text
        body = third.json()
        assert body["err_code"] == "instance_limit_reached"
        assert body["code"] == 429
        assert body["data"]["retriable"] is True
        assert body["data"]["scope"] == "global"
        assert third.headers.get("Retry-After") == "1"


def test_token_quota_returns_429(tmp_path: Path) -> None:
    """单 token 上限（默认 1）：同 token 第 2 个返回 429（scope=token）。"""
    with running_app(
        tmp_path, max_instances=4, instance_token_limit=1, instance_allow_shared_device=True
    ) as (
        client,
        settings,
        _launcher,
    ):
        token = admin_token(settings)
        assert create_instance(client, token, wait=5).status_code == 200
        second = create_instance(client, token, wait=5)
        assert second.status_code == 429
        assert second.json()["data"]["scope"] == "token"


def test_same_device_conflict_returns_409(tmp_path: Path) -> None:
    """同设备并发 1：显式同一 device.id 第二次返回 409 instance_conflict。"""
    with running_app(tmp_path, max_instances=4, instance_token_limit=4) as (
        client,
        settings,
        launcher,
    ):
        token = admin_token(settings)
        device = launcher.resolve_device("wechat")
        first = create_instance(
            client, token, wait=5, device_id=device.device_id
        )
        assert first.status_code == 200, first.text
        second = create_instance(client, token, wait=5, device_id=device.device_id)
        assert second.status_code == 409, second.text
        body = second.json()
        assert body["err_code"] == "instance_conflict"
        assert body["data"]["device_id"] == device.device_id


def test_invalid_device_id_returns_422(tmp_path: Path) -> None:
    """device.id 不在设备库：422 invalid_spec，字段级提示齐全。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        response = create_instance(
            client, token, wait=0, device_id="dev_wechat_android_9999"
        )
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["err_code"] == "invalid_spec"
        assert body["data"]["fields"][0]["field"] == "device.id"


def test_firefox_engine_is_rejected(tmp_path: Path) -> None:
    """engine 只能是 chromium（CDP 只在 Chromium 可用）：422 invalid_spec。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        response = client.post(
            "/api/v1/instances",
            json={"device": {"mode": "wechat"}, "browser": {"engine": "firefox"}},
            headers=bearer(token),
        )
        assert response.status_code == 422
        assert response.json()["err_code"] == "invalid_spec"
        assert any(
            item["field"].endswith("browser.engine")
            for item in response.json()["data"]["fields"]
        )


def test_proxy_unreachable_returns_409(tmp_path: Path) -> None:
    """代理不可达（test_connectivity=true）：409 proxy_unreachable，不静默直连。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)

        async def _boom(proxy: str | None) -> None:
            raise ApiError(ErrCode.PROXY_UNREACHABLE, "代理不可达", retriable=True)

        launcher.check_proxy = _boom  # type: ignore[method-assign]
        response = create_instance(
            client,
            token,
            wait=0,
            proxy={"endpoint": "socks5://127.0.0.1:1080", "test_connectivity": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["err_code"] == "proxy_unreachable"


def test_shared_device_allows_parallel_ephemeral_but_persist_stays_exclusive(
    tmp_path: Path,
) -> None:
    """KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE=1：ephemeral 可共享设备，persist 仍互斥。"""
    with running_app(
        tmp_path, max_instances=4, instance_token_limit=4, instance_allow_shared_device=True
    ) as (client, settings, launcher):
        token = admin_token(settings)
        device = launcher.resolve_device("wechat")
        first = create_instance(client, token, wait=5, device_id=device.device_id)
        assert first.status_code == 200, first.text
        second = create_instance(
            client,
            token,
            wait=5,
            device_id=device.device_id,
            browser={"profile": "ephemeral", "headless": True},
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["profile"]["mode"] == "ephemeral"
        persist = create_instance(
            client, token, wait=5, device_id=device.device_id, browser={"profile": "persist"}
        )
        assert persist.status_code == 409, persist.text
        assert persist.json()["err_code"] == "instance_conflict"
        assert persist.json()["data"]["profile"] == "persist"
        # 关掉第一个实例后设备锁不会误伤仍在运行的实例
        client.delete(
            f"/api/v1/instances/{first.json()['data']['instance_id']}",
            headers=bearer(token),
        )
        assert (
            client.get(
                f"/api/v1/instances/{second.json()['data']['instance_id']}",
                headers=bearer(token),
            ).json()["data"]["status"]
            == "ready"
        )


def test_instance_config_defaults_and_env_overrides(tmp_path: Path) -> None:
    """实例相关环境变量：KUNKUN_API_MAX_INSTANCES / KUNKUN_API_INSTANCE_CDP_IDLE 生效。"""
    from api_service.config import (
        DEFAULT_INSTANCE_CDP_IDLE_SECONDS,
        load_settings,
        validate_bind,
    )

    assert DEFAULT_INSTANCE_CDP_IDLE_SECONDS == 120
    default = make_settings(tmp_path)
    assert default.instance_cdp_idle_seconds == 120
    assert default.max_instances == 2 and default.instance_token_limit == 1
    loader_env = {
        "KUNKUN_API_MAX_INSTANCES": "3",
        "KUNKUN_API_INSTANCE_TOKEN_LIMIT": "2",
        "KUNKUN_API_INSTANCE_TTL": "120",
        "KUNKUN_API_INSTANCE_IDLE_TIMEOUT": "60",
        "KUNKUN_API_INSTANCE_MAX_CONNECTIONS": "6",
        "KUNKUN_API_INSTANCE_CDP_IDLE": "90",
    }
    loaded = load_settings(loader_env)
    validate_bind(loaded)
    assert loaded.max_instances == 3
    assert loaded.instance_token_limit == 2
    assert loaded.instance_ttl_seconds == 120
    assert loaded.instance_idle_seconds == 60
    assert loaded.instance_max_connections == 6
    assert loaded.instance_cdp_idle_seconds == 90

# --------------------------------------------------------------------------- #
# 4. TTL / 空闲回收 / 服务重启
# --------------------------------------------------------------------------- #


def test_ttl_expiry_marks_expired_and_emits_closed_event(tmp_path: Path) -> None:
    """TTL 到期：reap_once 推进到 expired，事件流带 reason=ttl_expired。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5, ttl_seconds=30).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        record = manager.require(instance_id)
        expired = run_in_app_loop(client, manager.reap_once, now=record.expires_ts + 1)
        assert instance_id in expired
        assert manager.require(instance_id).status is InstanceState.EXPIRED

        detail = client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).json()["data"]
        assert detail["status"] == "expired"
        assert detail["close_reason"] == "ttl_expired"

        events = client.get(
            f"/api/v1/instances/{instance_id}/events?format=json&since_seq=0",
            headers=bearer(token),
        ).json()["data"]
        closed = [
            item
            for item in events["events"]
            if item.get("type") == "instance.closed"
        ]
        assert closed and closed[-1]["reason"] == "ttl_expired", events
        assert events["terminal"] is True
        # 终态后 CDP 元数据不可用
        assert (
            client.get(
                f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
            ).status_code
            == 410
        )


def test_idle_timeout_reclaims_instance(tmp_path: Path) -> None:
    """空闲回收：超过 idle_timeout_seconds 未活动即 expired（reason=idle_timeout）。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(
            client, token, wait=5, idle_timeout_seconds=60
        ).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        record = manager.require(instance_id)
        reclaimed = run_in_app_loop(
            client, manager.reap_once, now=record.last_active_ts + 61
        )
        assert instance_id in reclaimed
        assert manager.require(instance_id).status is InstanceState.EXPIRED
        assert manager.require(instance_id).close_reason == "idle_timeout"


def test_keepalive_resets_idle_timer_but_not_ttl(tmp_path: Path) -> None:
    """keepalive 刷新 last_active_at，但不延长 expires_at 硬上限。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(
            client, token, wait=5, idle_timeout_seconds=60
        ).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        record = manager.require(instance_id)
        original_expires = record.expires_ts
        record.last_active_ts -= 50
        stale = record.last_active_ts
        response = client.post(
            f"/api/v1/instances/{instance_id}/keepalive", headers=bearer(token)
        )
        assert response.status_code == 200
        assert manager.require(instance_id).last_active_ts > stale
        assert manager.require(instance_id).expires_ts == original_expires


def test_service_restart_marks_lingering_instances_closed(tmp_path: Path) -> None:
    """服务重启恢复：残留活动态实例统一 closed（reason=service_restart），旧 id 仍可查。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        # 模拟「进程崩溃后重启」：DB 里仍是 ready，但内存记录已丢
        storage.update_instance(
            instance_id, {"status": "ready"}, db_path=settings.db_path
        )
        manager_of(client)._records.clear()
        affected = storage.close_active_instances(db_path=settings.db_path)
        assert affected == 1
        detail = client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).json()["data"]
        assert detail["status"] == "closed"
        assert detail["close_reason"] == "service_restart"
        health = client.get("/healthz").json()["data"]
        assert health["instances"]["active"] == 0


# --------------------------------------------------------------------------- #
# 4b. 崩溃检测：relay 上报 + pid 判活兜底（需求 §4.1 FR-1.12 / AC-9）
# --------------------------------------------------------------------------- #


def test_on_browser_lost_marks_instance_failed(tmp_path: Path) -> None:
    """relay 上报「浏览器已断」：READY → failed，instance.closed 带 reason/err_code。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        launcher.pid = 424242
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)

        run_in_app_loop(
            client, manager.on_browser_lost, instance_id, reason="browser_crashed"
        )

        record = manager.require(instance_id)
        assert record.status is InstanceState.FAILED
        assert record.close_reason == "browser_crashed"
        detail = client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).json()["data"]
        assert detail["status"] == "failed"
        assert detail["close_reason"] == "browser_crashed"
        assert detail["failure"]["err_code"] == "browser_launch_failed"
        assert "浏览器进程已退出" in detail["failure"]["message"]
        events = client.get(
            f"/api/v1/instances/{instance_id}/events?format=json", headers=bearer(token)
        ).json()["data"]
        closed = [
            item
            for item in events["events"]
            if item.get("type") == "instance.closed"
        ]
        assert closed, events
        assert closed[-1]["reason"] == "browser_crashed"
        assert closed[-1]["status"] == "failed"
        assert closed[-1]["err_code"] == "browser_launch_failed"
        assert events["terminal"] is True
        # 终态后 CDP 立即不可用
        assert (
            client.get(
                f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
            ).status_code
            == 410
        )


def test_reap_once_detects_crash_via_pid_check(tmp_path: Path) -> None:
    """pid 判活兜底：进程消失后 reap_once 转 failed；进程存活时不得误判。"""
    alive = {"value": True}
    with running_app(
        tmp_path, pid_check=lambda _pid: alive["value"]
    ) as (client, settings, launcher):
        token = admin_token(settings)
        launcher.pid = 424242
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)

        # 进程存活：一轮回收不改状态（防误判）
        assert run_in_app_loop(client, manager.reap_once) == []
        assert manager.require(instance_id).status is InstanceState.READY

        # 模拟 kill -9：进程消失 → 下一轮回收转 failed
        alive["value"] = False
        assert instance_id in run_in_app_loop(client, manager.reap_once)
        record = manager.require(instance_id)
        assert record.status is InstanceState.FAILED
        assert record.close_reason == "browser_crashed"


def test_on_browser_lost_is_idempotent(tmp_path: Path) -> None:
    """重复上报 + 回收器兜底：状态机只推进一次，instance.closed 只 emit 一次。"""
    alive = {"value": True}
    with running_app(
        tmp_path, pid_check=lambda _pid: alive["value"]
    ) as (client, settings, launcher):
        token = admin_token(settings)
        launcher.pid = 424242
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)

        run_in_app_loop(client, manager.on_browser_lost, instance_id)
        run_in_app_loop(client, manager.on_browser_lost, instance_id)  # 第二次：幂等
        alive["value"] = False
        assert run_in_app_loop(client, manager.reap_once) == []  # 已终态，回收器不再处理

        assert manager.require(instance_id).status is InstanceState.FAILED
        events = client.get(
            f"/api/v1/instances/{instance_id}/events?format=json", headers=bearer(token)
        ).json()["data"]["events"]
        closed = [item for item in events if item.get("type") == "instance.closed"]
        assert len(closed) == 1, events
        assert closed[0]["reason"] == "browser_crashed"


def test_on_browser_lost_ignores_preparing_and_closed(tmp_path: Path) -> None:
    """防误判：准备中与已主动关闭的实例都不会被改写成 failed。"""
    with running_app(tmp_path / "preparing", delay=2.0) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=0).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        run_in_app_loop(client, manager.on_browser_lost, instance_id)
        assert manager.require(instance_id).status is InstanceState.PREPARING
        # 强制关闭准备中的实例，避免启动任务拖到收尾
        client.delete(
            f"/api/v1/instances/{instance_id}?force=true", headers=bearer(token)
        )

    with running_app(tmp_path / "closed") as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        client.delete(f"/api/v1/instances/{instance_id}", headers=bearer(token))
        run_in_app_loop(client, manager.on_browser_lost, instance_id)
        assert manager.require(instance_id).status is InstanceState.CLOSED


# --------------------------------------------------------------------------- #
# 5. REST 错误码
# --------------------------------------------------------------------------- #


def test_not_ready_errors_before_ready(tmp_path: Path) -> None:
    """preparing 阶段的 CDP/截图/动作一律 409 instance_not_ready。"""
    with running_app(tmp_path, delay=5.0) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=0)
        assert created.status_code == 202
        instance_id = created.json()["data"]["instance_id"]
        for method, path, payload in (
            ("get", f"/api/v1/instances/{instance_id}/cdp", None),
            ("post", f"/api/v1/instances/{instance_id}/screenshot", {}),
            ("post", f"/api/v1/instances/{instance_id}/actions", {"action": "click", "x": 1, "y": 2}),
        ):
            response = getattr(client, method)(
                path, headers=bearer(token), **({"json": payload} if payload is not None else {})
            )
            assert response.status_code == 409, (path, response.text)
            assert response.json()["err_code"] == "instance_not_ready"
        # 强杀，避免抑制启动任务拖到收尾
        assert client.delete(
            f"/api/v1/instances/{instance_id}?force=true", headers=bearer(token)
        ).status_code == 200


def test_unknown_instance_returns_404(tmp_path: Path) -> None:
    """不存在的实例 id：404 not_found。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        response = client.get("/api/v1/instances/ins_missing", headers=bearer(token))
        assert response.status_code == 404
        assert response.json()["err_code"] == "not_found"


def test_delete_then_gone(tmp_path: Path) -> None:
    """释放后：DELETE 幂等返回 closed，CDP/截图 410 instance_gone。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        first = client.delete(f"/api/v1/instances/{instance_id}", headers=bearer(token))
        assert first.status_code == 200
        assert first.json()["data"]["status"] == "closed"
        second = client.delete(f"/api/v1/instances/{instance_id}", headers=bearer(token))
        assert second.status_code == 200
        assert second.json()["data"]["status"] == "closed"
        gone = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        )
        assert gone.status_code == 410
        assert gone.json()["err_code"] == "instance_gone"
        assert launcher.driver.closed is True
        # ephemeral 资料目录关闭即删
        assert not (settings.instances_dir / instance_id).exists()


def test_launch_failure_marks_failed(tmp_path: Path) -> None:
    """Chrome 起不来：状态转 failed，failure 带 err_code，事件流有 closed。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        launcher.fail_with = ApiError(
            ErrCode.BROWSER_LAUNCH_FAILED, "浏览器启动失败：模拟", retriable=True
        )
        response = create_instance(client, token, wait=10)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["status"] == "failed"
        assert data["failure"]["err_code"] == "browser_launch_failed"
        instance_id = data["instance_id"]
        events = client.get(
            f"/api/v1/instances/{instance_id}/events?format=json",
            headers=bearer(token),
        ).json()["data"]
        assert any(item.get("reason") == "browser_launch_failed" for item in events["events"])
        # failed 是终态：不能重连 CDP
        assert (
            client.get(
                f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
            ).status_code
            == 410
        )


def test_scopes_are_enforced(tmp_path: Path) -> None:
    """scope：只读 token 能看不能建；instances:read 不蕴含 instances:cdp。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        reader = register_token(settings, ["instances:read"])
        assert client.get("/api/v1/instances", headers=bearer(reader)).status_code == 200
        created = client.post(
            "/api/v1/instances", json={"device": {"mode": "wechat"}}, headers=bearer(reader)
        )
        assert created.status_code == 403
        assert created.json()["err_code"] == "forbidden_scope"
        assert created.json()["data"]["required_scopes"] == [INSTANCE_WRITE_SCOPE]

        writer = register_token(settings, [INSTANCE_WRITE_SCOPE])
        created_ok = create_instance(client, writer, wait=5)
        assert created_ok.status_code == 200, created_ok.text
        instance_id = created_ok.json()["data"]["instance_id"]
        cdp = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(writer)
        )
        assert cdp.status_code == 403
        assert cdp.json()["data"]["required_scopes"] == [INSTANCE_CDP_SCOPE]
        # read 蕴含 instances:read
        assert INSTANCE_READ_SCOPE in effective_scopes(["read"])


# --------------------------------------------------------------------------- #
# 6. CDP 面：票据、发现端点、WS 入口
# --------------------------------------------------------------------------- #


def test_instance_ticket_and_authorize_helpers() -> None:
    """CDP 鉴权辅助：票据优先（query/path 都可），无凭证回 401 unauthorized。"""
    from api_service.auth import authorize_instance_cdp, instance_ticket_of

    class FakeConnection:
        def __init__(self, query=None, path=None):
            self.query_params = query or {}
            self.path_params = path or {}
            self.headers: dict[str, str] = {}
            self.client = None

    assert instance_ticket_of(FakeConnection(query={"ticket": "tk_q"})) == "tk_q"
    assert instance_ticket_of(FakeConnection(path={"ticket": "tk_p"})) == "tk_p"
    assert instance_ticket_of(FakeConnection()) is None
    # 有票据时不再查 token（真实性由 manager.verify_ticket 负责）
    assert authorize_instance_cdp(FakeConnection(query={"ticket": "tk_q"})) is None
    with pytest.raises(ApiError) as info:
        authorize_instance_cdp(FakeConnection())
    assert info.value.http_status == 401
    assert info.value.code is ErrCode.UNAUTHORIZED

def test_cdp_metadata_issues_ticket_and_discovery(tmp_path: Path) -> None:
    """GET /cdp 返回 ws_url + 票据；票据基址发现端点可用，错误票据 401。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]

        meta = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        )
        assert meta.status_code == 200, meta.text
        cdp = meta.json()["data"]["cdp"]
        assert cdp["ticket"].startswith("tk_")
        assert cdp["ws_url"].startswith("ws://")
        assert "ticket=" in cdp["ws_url"] and "role=controller" in cdp["ws_url"]
        assert cdp["protocol"] == "1.3"
        # 库里只存 hash（明文不得落库）
        row = storage.get_instance(instance_id, db_path=settings.db_path)
        assert row["ticket_hash"] != cdp["ticket"]
        assert len(row["ticket_hash"]) == 64

        version = client.get(
            f"/api/v1/instances/{instance_id}/cdp/json/version", headers=bearer(token)
        )
        assert version.status_code == 200
        assert version.json()["Protocol-Version"] == "1.3"
        assert version.json()["webSocketDebuggerUrl"].startswith("ws://")

        by_ticket = client.get(
            f"/api/v1/instances/{instance_id}/cdp/t/{cdp['ticket']}/json/version"
        )
        assert by_ticket.status_code == 200
        assert by_ticket.json()["Protocol-Version"] == "1.3"
        targets = client.get(
            f"/api/v1/instances/{instance_id}/cdp/t/{cdp['ticket']}/json/list"
        )
        assert targets.status_code == 200
        assert targets.json()[0]["type"] == "page"

        bad = client.get(
            f"/api/v1/instances/{instance_id}/cdp/t/tk_bogus/json/version"
        )
        assert bad.status_code == 401
        assert bad.json()["err_code"] == "cdp_unauthorized"


def test_ticket_rotation_invalidates_old_ticket(tmp_path: Path) -> None:
    """?rotate=true 轮换票据：旧票据立刻失效。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        first = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        ).json()["data"]["cdp"]["ticket"]
        rotated = client.get(
            f"/api/v1/instances/{instance_id}/cdp?rotate=true", headers=bearer(token)
        ).json()["data"]["cdp"]["ticket"]
        assert rotated != first
        assert (
            client.get(
                f"/api/v1/instances/{instance_id}/cdp/t/{first}/json/version"
            ).status_code
            == 401
        )
        assert (
            client.get(
                f"/api/v1/instances/{instance_id}/cdp/t/{rotated}/json/version"
            ).status_code
            == 200
        )


def test_ws_returns_503_when_relay_unavailable(tmp_path: Path) -> None:
    """relay 不可用：WS 握手回 503 instance_not_ready（不是静默断开）。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        ticket = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        ).json()["data"]["cdp"]["ticket"]
        # t2 交付后真实 relay 默认可用；这里显式换成一个 available=False 的替身，
        # 覆盖「relay 缺失/未就绪」这条降级路径（部署缺模块时就是它）。
        manager_of(client).attach_relay(_UnavailableRelay())
        assert client.get("/healthz").json()["data"]["instances"]["relay_available"] is False
        response = ws_denial(
            client,
            f"/api/v1/instances/{instance_id}/cdp/ws?ticket={ticket}&role=controller",
        )
        assert response.status_code == 503
        payload = response.json()
        assert payload["err_code"] == "instance_not_ready"
        assert payload["data"]["relay_available"] is False


def test_ws_rejects_bad_ticket_with_401(tmp_path: Path) -> None:
    """WS 无票据/错票据：握手 401 cdp_unauthorized。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        response = ws_denial(
            client, f"/api/v1/instances/{instance_id}/cdp/ws?ticket=tk_bogus"
        )
        assert response.status_code == 401
        assert response.json()["err_code"] == "cdp_unauthorized"


def test_ws_delegates_to_relay_and_releases_lease(tmp_path: Path) -> None:
    """relay 就绪时：manager.proxy_cdp 把连接交给 relay，断开后释放租约。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        ticket = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        ).json()["data"]["cdp"]["ticket"]

        seen: list[Any] = []

        class Relay:
            available = True

            async def handle_cdp(self, binding: Any) -> None:
                # manager 已在委托前完成 accept，relay 只负责 CDP 帧
                seen.append(binding)
                binding.publish_action(
                    {"source": "ai", "kind": "click", "x": 120, "y": 240, "label": "点击登录"}
                )
                await binding.websocket.send_json({"type": "ok"})
                await binding.websocket.receive_text()

        manager.attach_relay(Relay())
        with client.websocket_connect(
            f"/api/v1/instances/{instance_id}/cdp/ws?ticket={ticket}&role=controller"
        ) as ws:
            assert ws.receive_json() == {"type": "ok"}
            ws.send_text("bye")
        assert seen and seen[0].instance_id == instance_id
        assert seen[0].role == "controller"
        assert seen[0].runtime.browser_ws_url.startswith("ws://")
        assert manager.lease_holder(instance_id) is None, "断开后租约必须释放"


def test_ws_accepts_api_token_header_without_ticket(tmp_path: Path) -> None:
    """WS 的第二条鉴权路径：Authorization 头 + instances:cdp（票据之外的脚本/MCP 用法）。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = register_token(settings, [INSTANCE_WRITE_SCOPE, INSTANCE_CDP_SCOPE])
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        seen: list[Any] = []

        class Relay:
            available = True

            async def handle_cdp(self, binding: Any) -> None:
                seen.append(binding)
                await binding.websocket.send_json(
                    {"principal": binding.principal.get("kind")}
                )
                await binding.websocket.receive_text()

        manager.attach_relay(Relay())
        with client.websocket_connect(
            f"/api/v1/instances/{instance_id}/cdp/ws?role=observer",
            headers={"Authorization": f"Bearer {token}"},
        ) as ws:
            assert ws.receive_json() == {"principal": "token"}
            ws.send_text("bye")
        assert seen and seen[0].role == "observer"


def test_ws_token_without_cdp_scope_returns_401(tmp_path: Path) -> None:
    """没有 instances:cdp 的 token 连 WS：401 cdp_unauthorized（票据/角色不合法同一出口）。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        admin = admin_token(settings)
        created = create_instance(client, admin, wait=5).json()["data"]
        instance_id = created["instance_id"]
        limited = register_token(settings, [INSTANCE_WRITE_SCOPE])
        response = ws_denial(
            client, f"/api/v1/instances/{instance_id}/cdp/ws", limited
        )
        assert response.status_code == 401
        assert response.json()["err_code"] == "cdp_unauthorized"

def test_lease_held_returns_409(tmp_path: Path) -> None:
    """同一实例第二个 controller：409 instance_lease_held。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        manager = manager_of(client)
        manager.acquire_lease(instance_id, "cli_first")
        second = client.post(
            f"/api/v1/instances/{instance_id}/lease?client_id=cli_second",
            headers=bearer(token),
        )
        assert second.status_code == 409, second.text
        assert second.json()["err_code"] == "instance_lease_held"
        released = client.delete(
            f"/api/v1/instances/{instance_id}/lease?client_id=cli_first",
            headers=bearer(token),
        )
        assert released.status_code == 200
        assert manager.lease_holder(instance_id) is None


# --------------------------------------------------------------------------- #
# 6b. direct 调试模式（§4.2 FR-2.3：仅回环，随机端口，不签票据）
# --------------------------------------------------------------------------- #


def test_direct_mode_returns_loopback_endpoint_without_ticket(tmp_path: Path) -> None:
    """cdp.mode=direct：GET /cdp 直接回 Chrome 回环调试端点，且不签票据。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(
            client, token, wait=5, cdp={"mode": "direct"}
        ).json()["data"]
        instance_id = created["instance_id"]
        # create 响应（已 ready）就是 direct 块，且不带票据
        assert created["cdp"]["mode"] == "direct"
        assert created["cdp"]["ticket"] is None
        assert created["cdp"]["ws_url"] == launcher.browser_ws_url

        meta = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        )
        assert meta.status_code == 200, meta.text
        cdp = meta.json()["data"]["cdp"]
        assert cdp["mode"] == "direct"
        assert cdp["ws_url"] == launcher.browser_ws_url
        assert cdp["http_url"].startswith("http://127.0.0.1:9222")
        assert cdp["discovery_url"] == cdp["http_url"]
        assert cdp["ticket"] is None and cdp["ticket_expires_at"] is None
        assert "调试模式" in cdp["warning"]
        assert cdp["protocol"] == "1.3"

        # direct 不签票据：库里没有 hash，详情显示 direct_available 且票据不可用
        row = storage.get_instance(instance_id, db_path=settings.db_path)
        assert row["ticket_hash"] == ""
        detail = client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).json()["data"]
        assert detail["cdp"]["mode"] == "direct"
        assert detail["cdp"]["direct_available"] is True
        assert detail["cdp"]["ticket_available"] is False


def test_direct_mode_without_loopback_endpoint_returns_409(tmp_path: Path) -> None:
    """请求了 direct 但端点非回环：GET /cdp 回 409 instance_not_ready（hint 指向 relay）。"""
    with running_app(tmp_path) as (client, settings, launcher):
        launcher.browser_ws_url = "ws://10.1.2.3:9222/devtools/browser/remote"
        token = admin_token(settings)
        created = create_instance(
            client, token, wait=5, cdp={"mode": "direct"}
        ).json()["data"]
        instance_id = created["instance_id"]

        meta = client.get(
            f"/api/v1/instances/{instance_id}/cdp", headers=bearer(token)
        )
        assert meta.status_code == 409, meta.text
        body = meta.json()
        assert body["err_code"] == "instance_not_ready"
        assert "relay" in str(body["data"].get("hint") or "")

        # 详情视图如实标注 direct 不可用，且不回落成 relay 地址
        detail = client.get(
            f"/api/v1/instances/{instance_id}", headers=bearer(token)
        ).json()["data"]
        assert detail["cdp"]["mode"] == "direct"
        assert detail["cdp"]["direct_available"] is False
        assert "direct_unavailable" in detail["cdp"]
        assert detail["cdp"]["ws_url"] is None
        # direct 不签票据
        assert storage.get_instance(instance_id, db_path=settings.db_path)[
            "ticket_hash"
        ] == ""


def test_direct_mode_discovery_endpoints_passthrough(
    tmp_path: Path, monkeypatch
) -> None:
    """direct 模式的 /json/version 与 /json/list 透传真实回环端点（不指向 relay）。"""
    from api_service.routers import instances as instances_router

    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(
            client, token, wait=5, cdp={"mode": "direct"}
        ).json()["data"]
        instance_id = created["instance_id"]

        # 透传成功：Chrome 自己的 /json/version 覆盖 Browser 版本与 ws
        real_version = {
            "Browser": "Chrome/158.0.8127.37",
            "Protocol-Version": "1.3",
            "webSocketDebuggerUrl": launcher.browser_ws_url,
            "User-Agent": "Mozilla/5.0 (Linux; Android 16; PLS120)",
        }
        monkeypatch.setattr(
            instances_router, "_direct_version", lambda http_url, **kwargs: real_version
        )
        version = client.get(
            f"/api/v1/instances/{instance_id}/cdp/json/version", headers=bearer(token)
        )
        assert version.status_code == 200, version.text
        payload = version.json()
        assert payload["direct"] is True
        assert payload["webSocketDebuggerUrl"] == launcher.browser_ws_url
        assert payload["Protocol-Version"] == "1.3"
        assert payload["Browser"] == "Chrome/158.0.8127.37"

        # 透传失败：回落到实例自己的回环 ws 与兜底版本（仍然是 direct 口径）
        monkeypatch.setattr(
            instances_router, "_direct_version", lambda http_url, **kwargs: None
        )
        fallback_version = client.get(
            f"/api/v1/instances/{instance_id}/cdp/json/version", headers=bearer(token)
        ).json()
        assert fallback_version["webSocketDebuggerUrl"] == launcher.browser_ws_url
        assert fallback_version["direct"] is True

        forwarded = [
            {
                "id": "PAGE1",
                "type": "page",
                "title": "Example",
                "url": "https://example.com/",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/PAGE1",
            }
        ]
        monkeypatch.setattr(
            instances_router, "_direct_targets", lambda http_url, **kwargs: forwarded
        )
        listed = client.get(
            f"/api/v1/instances/{instance_id}/cdp/json/list", headers=bearer(token)
        )
        assert listed.status_code == 200, listed.text
        assert listed.json() == forwarded

        # 透传失败：仍给浏览器级 ws，并明确标注原因（不假装有真实 target）
        monkeypatch.setattr(
            instances_router, "_direct_targets", lambda http_url, **kwargs: None
        )
        fallback = client.get(
            f"/api/v1/instances/{instance_id}/cdp/json/list", headers=bearer(token)
        ).json()
        assert fallback[0]["webSocketDebuggerUrl"] == launcher.browser_ws_url
        assert fallback[0]["direct"] is True
        assert "direct_unavailable" in fallback[0]



# --------------------------------------------------------------------------- #
# 7. 观察台数据面：截图 / 动作 / 事件
# --------------------------------------------------------------------------- #


def test_screenshot_returns_png_with_size(tmp_path: Path) -> None:
    """POST /screenshot：base64 + 尺寸；设备视口随响应返回。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        response = client.post(
            f"/api/v1/instances/{instance_id}/screenshot",
            json={"format": "png"},
            headers=bearer(token),
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert base64.b64decode(data["image_base64"])[:8] == b"\x89PNG\r\n\x1a\n"
        assert (data["width"], data["height"]) == (393, 873)
        assert data["device"]["width"] == created["device"]["viewport"]["width"]
        assert launcher.page.calls[-1][0] == "screenshot"


def test_semantic_actions_and_history(tmp_path: Path) -> None:
    """语义动作：click/navigate/type 生效并落动作历史 + instance.action 事件。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]

        clicked = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "click", "selector": "button.login", "label": "点击登录"},
            headers=bearer(token),
        )
        assert clicked.status_code == 200, clicked.text
        result = clicked.json()["data"]
        assert result["clicked"] is True
        assert (result["x"], result["y"]) == (100.0, 200.0)
        # seq=1 created 状态、seq=2 ready 状态，动作从 seq=3 开始
        assert result["seq"] == 3

        typed = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "type", "selector": "#q", "text": "kunkun"},
            headers=bearer(token),
        )
        assert typed.status_code == 200, typed.text
        assert typed.json()["data"]["length"] == 6
        # 不回显明文
        assert "kunkun" not in typed.text

        navigated = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "navigate", "url": "https://example.com/landing"},
            headers=bearer(token),
        )
        assert navigated.status_code == 200, navigated.text
        assert navigated.json()["data"]["url"] == "https://example.com/landing"

        history = client.get(
            f"/api/v1/instances/{instance_id}/actions", headers=bearer(token)
        ).json()["data"]
        assert history["count"] == 3
        assert [item["kind"] for item in history["items"]] == ["click", "type", "navigate"]

        events = client.get(
            f"/api/v1/instances/{instance_id}/events?format=json", headers=bearer(token)
        ).json()["data"]
        kinds = [item.get("kind") for item in events["events"] if item.get("kind")]
        assert kinds[:3] == ["click", "type", "navigate"]
        assert all(item["source"] == "ai" for item in events["events"] if item.get("kind"))
        # selector 点击先取元素中心点再派发真实鼠标事件
        called = [name for name, _payload in launcher.page.calls]
        assert "evaluate" in called and "mouse_click" in called
        assert "type_text" in called and "navigate" in called


def test_action_validation_errors(tmp_path: Path) -> None:
    """动作参数非法：422 invalid_spec；私网目标 422 invalid_target_url。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        unknown = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "teleport"},
            headers=bearer(token),
        )
        assert unknown.status_code == 422
        assert unknown.json()["data"]["fields"][0]["field"] == "action"

        missing = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "click"},
            headers=bearer(token),
        )
        assert missing.status_code == 422
        assert missing.json()["data"]["fields"][0]["field"] in {"x", "selector"}

        private_target = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": "navigate", "url": "http://127.0.0.1:8080/admin"},
            headers=bearer(token),
        )
        assert private_target.status_code == 422
        assert private_target.json()["err_code"] == "invalid_target_url"


def test_events_sse_stream_emits_frames(tmp_path: Path) -> None:
    """SSE：先补发历史事件，收到 instance.closed 后自动结束。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        client.delete(f"/api/v1/instances/{instance_id}", headers=bearer(token))
        with client.stream(
            "GET",
            f"/api/v1/instances/{instance_id}/events?since_seq=0",
            headers=bearer(token),
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())
        assert "event: instance.status" in body
        assert "event: instance.closed" in body
        assert "id: " in body



# --------------------------------------------------------------------------- #
# 7b. 语义动作错误语义：驱动异常收口成 4xx（wait 超时 / 导航中 evaluate 不再 500）
# --------------------------------------------------------------------------- #


def _driver_error(kind: str, message: str, hint: str | None = None) -> Any:
    """构造驱动层 DriverError（模拟 nodriver 的 wait/evaluate/closed/... 异常）。"""
    from libs.browser_driver.errors import DriverError

    return DriverError(kind, message, hint)


@pytest.mark.parametrize(
    (
        "action",
        "extra",
        "error",
        "method",
        "status",
        "err_code",
        "retriable",
        "hint_keyword",
    ),
    [
        (
            "wait_for",
            {"selector": "#never", "timeout_ms": 500},
            TimeoutError("等待元素超时"),
            "wait_for_selector",
            409,
            "instance_not_ready",
            True,
            "timeout_ms",
        ),
        (
            "wait_for",
            {"selector": "#never"},
            _driver_error("wait", "wait_for_selector timeout"),
            "wait_for_selector",
            409,
            "instance_not_ready",
            True,
            "evaluate",
        ),
        (
            "evaluate",
            {"expression": "document.title"},
            _driver_error("evaluate", "Execution context was destroyed."),
            "evaluate",
            409,
            "instance_not_ready",
            True,
            "导航",
        ),
        (
            "evaluate",
            {"expression": "document.title"},
            _driver_error("closed", "Target closed"),
            "evaluate",
            409,
            "instance_not_ready",
            True,
            "导航",
        ),
        (
            "navigate",
            {"url": "https://example.com/landing"},
            _driver_error("navigate", "net::ERR_TIMED_OUT"),
            "navigate",
            409,
            "instance_not_ready",
            True,
            "导航",
        ),
        (
            "evaluate",
            {"expression": "throw new Error('x')"},
            _driver_error("evaluate", "Error: x is not defined"),
            "evaluate",
            422,
            "invalid_spec",
            False,
            "expression",
        ),
        (
            "click",
            {"x": 1, "y": 2},
            _driver_error("unsupported", "pause 不支持"),
            "mouse_click",
            422,
            "invalid_spec",
            False,
            "支持",
        ),
        (
            "click",
            {"x": 1, "y": 2},
            _driver_error("screenshot", "render process crashed"),
            "mouse_click",
            502,
            "browser_launch_failed",
            True,
            "重建",
        ),
        (
            "evaluate",
            {"expression": "1 + 1"},
            ValueError("boom"),
            "evaluate",
            500,
            "internal_error",
            True,
            "request_id",
        ),
    ],
)
def test_action_driver_errors_map_to_stable_codes(
    tmp_path: Path,
    action: str,
    extra: dict[str, Any],
    error: BaseException,
    method: str,
    status: int,
    err_code: str,
    retriable: bool,
    hint_keyword: str,
) -> None:
    """驱动层异常 → 4xx + 稳定 err_code/hint；只有未知异常才是 500（带可行动 hint）。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        launcher.page.error = error
        launcher.page.error_on = {method}

        response = client.post(
            f"/api/v1/instances/{instance_id}/actions",
            json={"action": action, **extra},
            headers=bearer(token),
        )
        assert response.status_code == status, response.text
        body = response.json()
        assert body["err_code"] == err_code
        assert body["data"]["retriable"] is retriable
        assert hint_keyword in str(body["data"].get("hint") or ""), body["data"]
        assert str(body["request_id"]).startswith("req_")
        # 失败的动作不写 instance.action（不留假动作时间线）
        history = client.get(
            f"/api/v1/instances/{instance_id}/actions", headers=bearer(token)
        ).json()["data"]
        assert history["count"] == 0


def test_screenshot_endpoint_maps_driver_failure(tmp_path: Path) -> None:
    """POST /screenshot 的驱动异常按 kind 映射：截图失败 → 502 browser_launch_failed。"""
    with running_app(tmp_path) as (client, settings, launcher):
        token = admin_token(settings)
        created = create_instance(client, token, wait=5).json()["data"]
        instance_id = created["instance_id"]
        launcher.page.error = _driver_error("screenshot", "capture failed")
        launcher.page.error_on = {"screenshot"}

        response = client.post(
            f"/api/v1/instances/{instance_id}/screenshot",
            json={"format": "png"},
            headers=bearer(token),
        )
        assert response.status_code == 502, response.text
        body = response.json()
        assert body["err_code"] == "browser_launch_failed"
        assert body["data"]["retriable"] is True


# --------------------------------------------------------------------------- #
# 8. 服务能力（/healthz、/capabilities、OpenAPI）
# --------------------------------------------------------------------------- #


def test_healthz_reports_instance_summary(tmp_path: Path) -> None:
    """/healthz 增加实例总览：没有实例时 active=0，且反映 relay 是否就绪（FR-1.13）。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        data = client.get("/healthz").json()["data"]
        assert data["instances"]["active"] == 0
        assert data["instances"]["max_instances"] == settings.max_instances
        # relay 已由 t2 交付（api_service/instances/cdp_relay.py 可 import 即 available）
        assert data["instances"]["relay_available"] is True
        token = admin_token(settings)
        create_instance(client, token, wait=5)
        assert client.get("/healthz").json()["data"]["instances"]["active"] == 1


def test_capabilities_has_instance_fields(tmp_path: Path) -> None:
    """/capabilities：feature_flags.instances、limits.max_instances、cdp.protocol。"""
    with running_app(tmp_path) as (client, settings, _launcher):
        data = client.get(
            "/api/v1/capabilities", headers=bearer(admin_token(settings))
        ).json()["data"]
        assert data["feature_flags"]["instances"] is True
        assert data["feature_flags"]["cdp"] is True
        assert data["limits"]["max_instances"] == settings.max_instances
        assert data["limits"]["instance_token_limit"] == settings.instance_token_limit
        assert data["cdp"]["protocol"] == "1.3"
        assert "instances:read" in data["scopes"]
        assert "instances:write" in data["scopes"]
        assert "instances:cdp" in data["scopes"]


def test_openapi_lists_instance_endpoints(tmp_path: Path) -> None:
    """OpenAPI 里能看到全部实例端点（需求 §5.1）。"""
    with running_app(tmp_path) as (client, _settings, _launcher):
        paths = client.get("/api/v1/openapi.json").json()["paths"]
        for path in (
            "/api/v1/instances",
            "/api/v1/instances/{instance_id}",
            "/api/v1/instances/{instance_id}/keepalive",
            "/api/v1/instances/{instance_id}/lease",
            "/api/v1/instances/{instance_id}/cdp",
            "/api/v1/instances/{instance_id}/cdp/json/version",
            "/api/v1/instances/{instance_id}/cdp/json/list",
            "/api/v1/instances/{instance_id}/cdp/t/{ticket}/json/version",
            "/api/v1/instances/{instance_id}/cdp/t/{ticket}/json/list",
            "/api/v1/instances/{instance_id}/screenshot",
            "/api/v1/instances/{instance_id}/actions",
            "/api/v1/instances/{instance_id}/events",
        ):
            assert path in paths, f"OpenAPI 缺少 {path}"
        for operation in paths["/api/v1/instances"].values():
            assert any("\u4e00" <= ch <= "\u9fff" for ch in operation["summary"])


# --------------------------------------------------------------------------- #
# 9. 启动器（真实设备库口径，不启 Chrome）
# --------------------------------------------------------------------------- #


def test_launcher_resolves_device_from_device_library(tmp_path: Path) -> None:
    """设备解析复用 device_config：有 UA/视口/像素比，且 device.id 可回映射。"""
    settings = make_settings(tmp_path)
    launcher = InstanceLauncher(settings)
    selection = launcher.resolve_device("wechat")
    assert isinstance(selection, DeviceSelection)
    assert selection.mode == "wechat"
    assert selection.device_id.startswith("dev_wechat_")
    assert selection.record.get("userAgent")
    assert int(selection.record.get("width") or 0) > 0
    assert selection.index is not None
    # 用同一个 device.id 再解析两次：结果必须稳定（同设备同摘要）
    again = launcher.resolve_device("wechat", selection.device_id)
    third = launcher.resolve_device("wechat", selection.device_id)
    assert again.device_id == selection.device_id == third.device_id
    assert again.digest == third.digest
    assert again.index == selection.index
    # 随机取样会按任务链路同一规则改写 UA 的网络类型（→ NetType/WIFI），
    # 按 id 取到的是池内原始 UA：两者只允许差 NetType 片段
    assert _mask_net_type(again.record.get("userAgent", "")) == _mask_net_type(
        selection.record.get("userAgent", "")
    )
    assert again.record.get("width") == selection.record.get("width")


def test_launcher_seed_is_reproducible(tmp_path: Path) -> None:
    """同一种子可复现同一台设备（§4.1 FR-1.8）。"""
    settings = make_settings(tmp_path)
    launcher = InstanceLauncher(settings)
    first = launcher.resolve_device("wechat", seed=20261126)
    second = launcher.resolve_device("wechat", seed=20261126)
    assert first.device_id == second.device_id


def test_launcher_profile_directories(tmp_path: Path) -> None:
    """资料目录：ephemeral 每实例一个；persist 同设备共用（§4.1 FR-1.9）。"""
    settings = make_settings(tmp_path)
    launcher = InstanceLauncher(settings)
    device = launcher.resolve_device("wechat")
    ephemeral = launcher.build_plan("ins_ephemeral_1", device, profile_mode="ephemeral")
    assert ephemeral.profile_dir == settings.instances_dir / "ins_ephemeral_1" / "profile"
    assert ephemeral.profile_dir.is_dir()
    assert ephemeral.user_data_dir == str(ephemeral.profile_dir)

    persist_a = launcher.build_plan("ins_persist_a", device, profile_mode="persist")
    persist_b = launcher.build_plan("ins_persist_b", device, profile_mode="persist")
    assert persist_a.profile_dir == persist_b.profile_dir
    assert persist_a.profile_dir.parent == settings.instance_profiles_dir
    assert persist_a.profile_key == persist_b.profile_key


# --------------------------------------------------------------------------- #
# 10. 真 Chrome 冒烟（无 Chrome 时 skip，理由清晰）
# --------------------------------------------------------------------------- #


def _chrome_available() -> bool:
    """本机是否有可解析的 Chrome/Chromium（与 /healthz 同一判定源）。"""
    try:
        from libs.browser_paths import resolve_chrome_path

        return resolve_chrome_path() is not None
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(
    not _chrome_available(),
    reason="本机没有可解析的 Chrome/Chromium，跳过真实实例启动用例；状态机/配额/错误码已由假 launcher 覆盖",
)
def test_real_chrome_instance_becomes_ready(tmp_path: Path) -> None:
    """真 Chrome 冒烟：创建实例 -> ready -> UA 与设备记录逐字一致 -> 关闭。"""
    settings = make_settings(tmp_path)
    application = create_app(settings, supervisor_factory=FakeSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            token = settings.token_file.read_text(encoding="utf-8").strip()
            response = client.post(
                "/api/v1/instances?wait=30",
                json={"device": {"mode": "wechat"}, "browser": {"headless": True}},
                headers=bearer(token),
            )
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert data["status"] == "ready", data.get("failure")
            # 用语义动作在实例自己的事件循环里 evaluate，避免跨线程/跨 loop 取页面
            probe = client.post(
                f"/api/v1/instances/{data['instance_id']}/actions",
                json={"action": "evaluate", "expression": "navigator.userAgent"},
                headers=bearer(token),
            )
            assert probe.status_code == 200, probe.text
            assert probe.json()["data"]["value"] == data["device"]["user_agent"]
            webdriver = client.post(
                f"/api/v1/instances/{data['instance_id']}/actions",
                json={"action": "evaluate", "expression": "navigator.webdriver === false"},
                headers=bearer(token),
            )
            assert webdriver.json()["data"]["value"] is True
            closed = client.delete(
                f"/api/v1/instances/{data['instance_id']}", headers=bearer(token)
            )
            assert closed.status_code == 200
            assert closed.json()["data"]["status"] == "closed"
    finally:
        storage.close_connections()
