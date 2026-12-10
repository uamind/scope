"""设备实例端到端验收（需求 §11 AC-1/2/3/5/7/9）：真实 HTTP API + 本机 Chrome。

分工：`test_instances_core.py` / `test_instances_cdp.py` 用假 launcher、假 ws 覆盖单元面；
本文件起真实 uvicorn（真 `InstanceLauncher` + 真 nodriver + 真 CDP relay），用 Playwright 的
`connect_over_cdp` 扮演「外部 AI 客户端」，逐条跑需求文档 §11 的验收用例。

前置条件（缺一即整模块 skip，理由写在 skip reason 里）：

1. 本机存在可解析的 Chrome/Chromium（与 `/healthz` 同一判定源 `libs.browser_paths`）；
2. 已安装 `playwright`（只用它的 CDP 客户端，不下载浏览器，系统 Chrome 即可）。

命令::

    uv run pytest tests/test_instances_acceptance.py -q -s

`-s` 会打印每条 AC 的实测数据（耗时 / UA / 事件 seq / PID），本机验收报告直接引用这些行。
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from api_service import storage
from api_service.config import APISettings
from api_service.instances.launcher import InstanceLauncher
from api_service.main import create_app

#: 实例 REST 前缀
INSTANCES = "/api/v1/instances"

#: PNG 魔数（截图非空校验；不写转义序列，避免与字面量转义互相干扰）
PNG_MAGIC = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])

#: viewer 模式不该出现的页内光标节点选择器（页内注入才有）
CURSOR_SELECTOR = '[id^="__kunkun_cursor_"]'


# --------------------------------------------------------------------------- #
# 前置条件（无 Chrome / 无 playwright 时整模块 skip）
# --------------------------------------------------------------------------- #


def _chrome_available() -> bool:
    """本机是否有可解析的 Chrome/Chromium（与实例启动器同一判定源）。"""
    try:
        from libs.browser_paths import resolve_chrome_path

        return resolve_chrome_path() is not None
    except Exception:  # noqa: BLE001 - 判定失败按「没有」处理
        return False


def _playwright_available() -> bool:
    """是否已安装 playwright 的 Python 客户端。"""
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001 - 依赖缺失按「没有」处理
        return False
    return True


pytestmark = pytest.mark.skipif(
    not (_chrome_available() and _playwright_available()),
    reason=(
        "本机没有可解析的 Chrome/Chromium 或未安装 playwright，跳过实例端到端验收；"
        "状态机/配额/CDP 策略等单元面已由 tests/test_instances_core.py 与 "
        "tests/test_instances_cdp.py 覆盖"
    ),
)


def _chrome_version() -> str:
    """本机 Chrome 版本（报告与断言用；取不到返回空串）。"""
    try:
        from libs.browser_paths import resolve_chrome_path

        path = resolve_chrome_path()
    except Exception:  # noqa: BLE001
        return ""
    if path is None:
        return ""
    try:
        completed = subprocess.run(
            [str(path), "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except Exception:  # noqa: BLE001 - 取不到版本不影响验收
        return ""
    return (completed.stdout or completed.stderr).strip()


# --------------------------------------------------------------------------- #
# 本地被测站点（避免外网依赖；AC-2 的 goto / click / screenshot 都打在这里）
# --------------------------------------------------------------------------- #

_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>KunKun 验收页</title></head>
<body style="margin:0;font:16px/1.4 system-ui;background:#fff">
  <h1 id="title">KunKun 实例验收页</h1>
  <button id="btn"
    style="width:180px;height:72px;font-size:18px"
    onclick="window.__clicks=(window.__clicks||0)+1;document.getElementById('count').textContent=window.__clicks;"
  >点我</button>
  <p>点击次数：<span id="count">0</span></p>
</body>
</html>
"""


class _PageHandler(http.server.BaseHTTPRequestHandler):
    """极简被测站点：任何 GET 都回同一张页面。"""

    body = _PAGE_HTML.encode("utf-8")

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(self.body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args: Any) -> None:
        """静默访问日志。"""
        return


@pytest.fixture(scope="module")
def page_site() -> Iterator[str]:
    """本机被测站点地址（127.0.0.1 随机端口）。"""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, name="kunkun-acceptance-page", daemon=True
    )
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_address[1]) + "/acceptance"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


# --------------------------------------------------------------------------- #
# 真实 uvicorn（真 launcher + 真 relay）
# --------------------------------------------------------------------------- #


class _NoopSupervisor:
    """不启动任务子进程的调度器（实例验收不碰任务队列）。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        storage.init_db(self.settings.db_path)

    async def stop(self) -> None:
        return None


def _free_port() -> int:
    """向内核要一个空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _serve(server: Any) -> None:
    """在独立线程里跑 uvicorn.Server，并显式收尾自己创建的 loop。"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
        asyncio.set_event_loop(None)


@dataclass
class LiveApi:
    """真实服务的连接参数（token 只在这里出现，不进 URL）。"""

    base_url: str
    settings: APISettings
    token: str
    launcher: InstanceLauncher

    def profile_dir(self, instance_id: str) -> Path:
        """实例的 ephemeral 资料目录（按 --user-data-dir 认进程用）。"""
        return self.settings.instances_dir / instance_id / "profile"


@pytest.fixture(scope="module")
def live_api(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveApi]:
    """起真实 uvicorn：默认 InstanceLauncher（真 Chrome）+ 默认 relay。"""
    import uvicorn

    tmp = tmp_path_factory.mktemp("instance-acceptance")
    settings = APISettings(data_dir=tmp / "api", runtime_dir=tmp).with_overrides(
        max_instances=6,
        instance_token_limit=6,
        instance_ttl_seconds=600,
        instance_idle_seconds=0,
        rate_limit_per_minute=0,
    )
    launcher = InstanceLauncher(settings)
    application = create_app(
        settings, supervisor_factory=_NoopSupervisor, instance_launcher=launcher
    )
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            lifespan="on",
        )
    )
    thread = threading.Thread(
        target=_serve, args=(server,), name="kunkun-instance-acceptance", daemon=True
    )
    thread.start()
    base_url = "http://127.0.0.1:" + str(port)

    token = ""
    deadline = time.monotonic() + 30.0
    ready = False
    while time.monotonic() < deadline:
        try:
            # 探本机服务：显式 trust_env=False（不走用户代理；同时免疫 httpx 0.28
            # 在 NO_PROXY 含 [::1] 时建对象阶段抛 InvalidURL: Invalid port: ':1]'）。
            response = httpx.get(base_url + "/healthz", timeout=0.5, trust_env=False)
        except httpx.HTTPError:
            time.sleep(0.05)
            continue
        if response.status_code == 200:
            instances = (response.json().get("data") or {}).get("instances") or {}
            token_path = settings.token_file
            if instances.get("relay_available") and token_path.exists():
                token = token_path.read_text(encoding="utf-8").strip()
                ready = bool(token)
                if ready:
                    break
        time.sleep(0.05)
    if not ready:
        server.should_exit = True
        thread.join(timeout=10)
        pytest.fail(
            "实例验收服务 30s 内未就绪（/healthz 或 relay 不可用）：" + base_url
        )
    try:
        yield LiveApi(
            base_url=base_url, settings=settings, token=token, launcher=launcher
        )
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        storage.close_connections()


@pytest.fixture()
def api(live_api: LiveApi) -> Iterator[httpx.Client]:
    """带 Bearer 的 HTTP 客户端（REST 面）。"""
    headers = {"Authorization": "Bearer " + live_api.token}
    # 回环服务客户端：trust_env=False（同上：本机请求不走代理，也免疫 NO_PROXY 方括号条目）。
    with httpx.Client(
        base_url=live_api.base_url,
        headers=headers,
        timeout=httpx.Timeout(60.0, connect=5.0),
        trust_env=False,
    ) as client:
        yield client


# --------------------------------------------------------------------------- #
# REST helpers
# --------------------------------------------------------------------------- #


def create_instance(
    api: httpx.Client,
    *,
    mode: str = "wechat",
    device_id: str | None = None,
    headless: bool = True,
    overlay: str = "viewer",
    wait: float = 0.0,
    **extra: Any,
) -> dict[str, Any]:
    """POST /instances（默认 wait=0，拿 202 + preparing）。"""
    body: dict[str, Any] = {
        "device": {"mode": mode, "id": device_id},
        "browser": {"headless": headless},
        "overlay": {"mode": overlay, "label": "AI"},
    }
    body.update(extra)
    response = api.post(INSTANCES + "?wait=" + str(wait), json=body)
    assert response.status_code in {200, 202}, response.text
    return response.json()["data"]


def instance_view(api: httpx.Client, instance_id: str) -> dict[str, Any]:
    """GET /instances/{id} 的 data。"""
    response = api.get(INSTANCES + "/" + instance_id)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def wait_status(
    api: httpx.Client,
    instance_id: str,
    wanted: set[str],
    *,
    timeout: float,
    interval: float = 0.05,
) -> tuple[dict[str, Any], float]:
    """轮询到状态落在 wanted 里；返回 (最后一次视图, 耗时秒)。"""
    started = time.monotonic()
    deadline = started + timeout
    view = instance_view(api, instance_id)
    while time.monotonic() < deadline:
        if view["status"] in wanted:
            return view, time.monotonic() - started
        time.sleep(interval)
        view = instance_view(api, instance_id)
    return view, time.monotonic() - started


def wait_ready(
    api: httpx.Client, instance_id: str, *, timeout: float = 15.0
) -> dict[str, Any]:
    """等到 ready（AC-1 的 15s 口径）；失败即带 failure 报错。"""
    view, elapsed = wait_status(
        api, instance_id, {"ready", "failed", "closed", "expired"}, timeout=timeout
    )
    assert view["status"] == "ready", (
        "实例未在 "
        + str(timeout)
        + "s 内 ready："
        + str(view["status"])
        + " / "
        + str(view.get("failure"))
    )
    print("[ready] instance_id=" + instance_id + " 耗时=" + f"{elapsed:.2f}s")
    return view


def cdp_ws_url(api: httpx.Client, instance_id: str) -> str:
    """GET /instances/{id}/cdp 拿带票据的 ws 地址。"""
    response = api.get(INSTANCES + "/" + instance_id + "/cdp")
    assert response.status_code == 200, response.text
    ws_url = response.json()["data"]["cdp"]["ws_url"]
    assert ws_url.startswith("ws://") and "ticket=" in ws_url, ws_url
    return ws_url


def close_instance(api: httpx.Client, instance_id: str) -> dict[str, Any]:
    """DELETE /instances/{id}?force=true。"""
    response = api.delete(INSTANCES + "/" + instance_id + "?force=true")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def close_quietly(api: httpx.Client, instance_id: str) -> None:
    """收尾用：关实例，忽略一切异常（不掩盖真正的断言失败）。"""
    with contextlib.suppress(Exception):
        api.delete(INSTANCES + "/" + instance_id + "?force=true", timeout=30.0)


# --------------------------------------------------------------------------- #
# Playwright 外部客户端（扮演 AI）
# --------------------------------------------------------------------------- #


@dataclass
class CdpConn:
    """一条 CDP 连接（浏览器 + 默认上下文 + 主标签页面）。"""

    ws_url: str
    browser: Any
    context: Any
    page: Any

    def close(self) -> None:
        """只断开这条连接（不关实例）；协议错误吞掉。"""
        with contextlib.suppress(Exception):
            self.browser.close()


def connect_cdp(playwright: Any, ws_url: str) -> CdpConn:
    """用给定的 sync_playwright 实例 connect_over_cdp，并取主标签页面。

    Playwright 的 sync API 一个线程只允许一个 sync_playwright（它的 loop 用 greenlet
    在本线程里跑，第二个实例会报「inside the asyncio loop」），所以多实例场景必须共用
    同一个 playwright——这就是把 connect 拆出来的原因。
    """
    browser = playwright.chromium.connect_over_cdp(ws_url)
    contexts = browser.contexts
    context = contexts[0] if contexts else browser.new_context()
    pages = context.pages
    page = pages[0] if pages else context.new_page()
    return CdpConn(ws_url=ws_url, browser=browser, context=context, page=page)


@dataclass
class CdpClient:
    """单连接客户端：自带一个 sync_playwright 实例（一个测试内只用一个）。"""

    ws_url: str
    playwright: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None

    def connect(self) -> CdpClient:
        """连上中继 ws，并取主标签页面。"""
        from playwright.sync_api import sync_playwright

        self.playwright = sync_playwright().start()
        try:
            conn = connect_cdp(self.playwright, self.ws_url)
        except Exception:
            with contextlib.suppress(Exception):
                self.playwright.stop()
            raise
        self.browser = conn.browser
        self.context = conn.context
        self.page = conn.page
        return self

    def close(self) -> None:
        """断开连接（只断开，不关实例）；协议错误一律吞掉。"""
        with contextlib.suppress(Exception):
            self.browser.close()
        with contextlib.suppress(Exception):
            self.playwright.stop()
        self.browser = None
        self.playwright = None


# --------------------------------------------------------------------------- #
# SSE 采集器（观察台取数通道：status / frame / action / closed）
# --------------------------------------------------------------------------- #


@dataclass
class SseCollector:
    """后台线程读 SSE，按到达时间缓存事件（观察台的真实取数路径）。"""

    url: str
    token: str
    events: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    _lock: Any = field(default_factory=threading.Lock)
    _stop: Any = field(default_factory=threading.Event)
    _thread: Any = None
    _client: Any = None

    def start(self) -> SseCollector:
        """起读线程。"""
        self._thread = threading.Thread(
            target=self._run, name="kunkun-acceptance-sse", daemon=True
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "text/event-stream",
        }
        try:
            # SSE 长连接同样打本机回环：trust_env=False。
            with httpx.Client(
                timeout=httpx.Timeout(10.0, read=None), trust_env=False
            ) as client:
                self._client = client
                with client.stream("GET", self.url, headers=headers) as response:
                    if response.status_code != 200:
                        self.error = "HTTP " + str(response.status_code)
                        return
                    event: dict[str, Any] = {}
                    for line in response.iter_lines():
                        if self._stop.is_set():
                            return
                        if line == "":
                            if event:
                                self._record(event)
                                event = {}
                            continue
                        if line.startswith(":"):
                            continue
                        name, _, value = line.partition(":")
                        value = value.removeprefix(" ")
                        if name == "data":
                            event["data_raw"] = str(event.get("data_raw") or "") + value
                        elif name in {"event", "id"}:
                            event[name] = value
        except Exception as exc:  # noqa: BLE001 - 收尾时的连接关闭属正常
            if not self._stop.is_set():
                self.error = type(exc).__name__ + ": " + str(exc)

    def _record(self, event: Mapping[str, Any]) -> None:
        raw = str(event.get("data_raw") or "")
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"raw": raw}
        item = {
            "event": str(event.get("event") or ""),
            "id": event.get("id"),
            "data": payload,
            "received_at": time.monotonic(),
        }
        with self._lock:
            self.events.append(item)

    def snapshot(self) -> list[dict[str, Any]]:
        """当前已收到的事件（按到达顺序）。"""
        with self._lock:
            return list(self.events)

    def wait_for(
        self, predicate: Callable[[dict[str, Any]], bool], *, timeout: float
    ) -> dict[str, Any] | None:
        """等第一条满足 predicate 的事件。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in self.snapshot():
                if predicate(item):
                    return item
            time.sleep(0.01)
        return None

    def stop(self) -> None:
        """停采集：关连接 + join（daemon 线程兜底）。"""
        self._stop.set()
        with contextlib.suppress(Exception):
            if self._client is not None:
                self._client.close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


# --------------------------------------------------------------------------- #
# 事件 / 进程 helper
# --------------------------------------------------------------------------- #


def _kind_of(event: Mapping[str, Any]) -> str:
    """事件类型（event: 行）。"""
    return str(event.get("event") or "")


def _action_of(event: Mapping[str, Any]) -> dict[str, Any]:
    """instance.action 的 data（非 action 事件返回空 dict）。"""
    if _kind_of(event) != "instance.action":
        return {}
    data = event.get("data")
    return dict(data) if isinstance(data, Mapping) else {}


def _frame_of(event: Mapping[str, Any]) -> dict[str, Any]:
    """instance.frame 的 data。"""
    if _kind_of(event) != "instance.frame":
        return {}
    data = event.get("data")
    return dict(data) if isinstance(data, Mapping) else {}


def chrome_pids(profile_dir: Path) -> list[int]:
    """按 --user-data-dir 找该实例的 Chrome 进程（主进程 + 子进程）。"""
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except Exception:  # noqa: BLE001
        return []
    needle = str(profile_dir)
    pids: list[int] = []
    for line in (completed.stdout or "").splitlines():
        stripped = line.strip()
        if not stripped or needle not in stripped:
            continue
        head, _, _command = stripped.partition(" ")
        try:
            pids.append(int(head))
        except ValueError:
            continue
    return pids


def kill_pids(pids: list[int]) -> None:
    """SIGKILL 指定进程（不存在时忽略）。"""
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


def _policy_denial(call: Callable[[], Any]) -> str | None:
    """执行一条 CDP 调用；返回错误文本，成功返回 None。"""
    try:
        call()
    except Exception as exc:  # noqa: BLE001 - 期望的就是异常
        return type(exc).__name__ + ": " + str(exc)
    return None


# --------------------------------------------------------------------------- #
# AC-1 创建与就绪
# --------------------------------------------------------------------------- #


def test_ac1_create_instance_reaches_ready(api: httpx.Client) -> None:
    """AC-1：POST /instances -> 15s 内 ready；发现端点返回 Chrome 形状 + 协议 1.3。"""
    created = create_instance(api)
    instance_id = created["instance_id"]
    print("[AC-1] Chrome=" + (_chrome_version() or "<unknown>"))
    print("[AC-1] 创建响应 status=" + str(created["status"]) + " id=" + instance_id)
    try:
        assert created["status"] in {"preparing", "ready"}, created["status"]
        assert created["engine"] == "chromium" and created["driver"] == "nodriver"

        view = wait_ready(api, instance_id, timeout=15.0)
        assert view["device"]["device_id"].startswith("dev_wechat_")
        assert view["device"]["user_agent"]
        viewport = view["device"]["viewport"]
        assert int(viewport.get("width") or 0) > 0
        assert int(viewport.get("height") or 0) > 0
        print(
            "[AC-1] device="
            + str(view["device"]["device_id"])
            + " viewport="
            + str(viewport.get("width"))
            + "x"
            + str(viewport.get("height"))
            + " dpr="
            + str(viewport.get("dpr"))
        )

        version = api.get(INSTANCES + "/" + instance_id + "/cdp/json/version")
        assert version.status_code == 200, version.text
        payload = version.json()
        assert payload["Protocol-Version"] == "1.3"
        assert payload["Browser"].startswith("Chrome/")
        assert instance_id + "/cdp/ws" in payload["webSocketDebuggerUrl"]
        print(
            "[AC-1] /cdp/json/version Browser="
            + str(payload["Browser"])
            + " Protocol-Version="
            + str(payload["Protocol-Version"])
        )

        targets = api.get(INSTANCES + "/" + instance_id + "/cdp/json/list").json()
        assert [item["type"] for item in targets] == ["page"]
        assert targets[0]["webSocketDebuggerUrl"].startswith("ws://")
        print("[AC-1] /cdp/json/list targets=" + str(len(targets)))
    finally:
        close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# AC-2 Playwright 操控
# --------------------------------------------------------------------------- #


def test_ac2_playwright_goto_click_screenshot(
    api: httpx.Client, page_site: str
) -> None:
    """AC-2：connect_over_cdp -> goto -> click -> screenshot；断开不影响实例。"""
    created = create_instance(api)
    instance_id = created["instance_id"]
    try:
        wait_ready(api, instance_id)
        client = CdpClient(cdp_ws_url(api, instance_id)).connect()
        try:
            page = client.page
            page.goto(page_site, wait_until="domcontentloaded", timeout=20000)
            assert page.url.startswith(page_site), page.url
            assert page.title() == "KunKun 验收页", page.title()
            print("[AC-2] goto ok url=" + page.url + " title=" + page.title())

            page.click("#btn")
            clicks = page.evaluate("window.__clicks")
            assert clicks == 1, clicks
            assert page.evaluate("document.getElementById('count').textContent") == "1"
            print("[AC-2] click ok window.__clicks=" + str(clicks))

            shot = page.screenshot()
            assert shot[: len(PNG_MAGIC)] == PNG_MAGIC, shot[:8]
            assert len(shot) > 1000, len(shot)
            print("[AC-2] screenshot ok bytes=" + str(len(shot)))

            reported = str(getattr(client.browser, "version", "") or "")
            print("[AC-2] browser.version=" + (reported or "<empty>"))
            version_endpoint = api.get(
                INSTANCES + "/" + instance_id + "/cdp/json/version"
            ).json()
            print(
                "[AC-2] /cdp/json/version Browser=" + str(version_endpoint["Browser"])
            )
            if reported:
                assert str(version_endpoint["Browser"]).endswith(reported), (
                    version_endpoint["Browser"],
                    reported,
                )
                assert "131.0.0.0" not in str(version_endpoint["Browser"]), (
                    "发现端点还在回兜底版本：relay 没有把真实版本报给 manager"
                )
        finally:
            client.close()

        after = instance_view(api, instance_id)
        assert after["status"] == "ready", after["status"]
        print("[AC-2] 断开 CDP 后实例状态=" + after["status"])
    finally:
        close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# AC-3 观察台：action / frame 事件 + viewer 光标零页面影响
# --------------------------------------------------------------------------- #


def test_ac3_viewer_cursor_action_and_frame_events(
    live_api: LiveApi, api: httpx.Client, page_site: str
) -> None:
    """AC-3：点击 (120,240) -> 300ms 内 action 到观察台；帧事件 11 字段；DOM 无光标节点。"""
    created = create_instance(api)
    instance_id = created["instance_id"]
    collector = SseCollector(
        live_api.base_url + INSTANCES + "/" + instance_id + "/events", live_api.token
    ).start()
    client: CdpClient | None = None
    try:
        wait_ready(api, instance_id)
        client = CdpClient(cdp_ws_url(api, instance_id)).connect()
        page = client.page
        page.goto(page_site, wait_until="domcontentloaded", timeout=20000)

        page.mouse.move(60, 90)
        moved = collector.wait_for(
            lambda event: (
                _action_of(event).get("kind") == "move"
                and float(_action_of(event).get("x") or -1) == 60.0
                and float(_action_of(event).get("y") or -1) == 90.0
            ),
            timeout=3.0,
        )
        assert moved is not None, "move 动作未到观察台；SSE error=" + str(
            collector.error
        )
        print("[AC-3] move 事件 seq=" + str(moved["data"].get("seq")))

        started = time.monotonic()
        page.mouse.click(120, 240)
        clicked = collector.wait_for(
            lambda event: (
                _action_of(event).get("kind") == "click"
                and float(_action_of(event).get("x") or -1) == 120.0
                and float(_action_of(event).get("y") or -1) == 240.0
            ),
            timeout=2.0,
        )
        assert clicked is not None, "click 动作未到观察台；SSE error=" + str(
            collector.error
        )
        latency_ms = (clicked["received_at"] - started) * 1000.0
        print("[AC-3] click 事件到观察台耗时=" + f"{latency_ms:.0f}ms")
        assert latency_ms <= 300.0, (
            f"光标动作 {latency_ms:.0f}ms 才到观察台（口径 ≤300ms）"
        )

        action = _action_of(clicked)
        assert action["source"] == "ai"
        assert str(action["label"]).startswith("点击")
        assert action["target_id"], action
        assert int(action["seq"]) >= 1
        assert action["at"]
        print(
            "[AC-3] click action="
            + json.dumps(
                {key: action.get(key) for key in ("kind", "x", "y", "label", "source")},
                ensure_ascii=False,
            )
        )

        frame_event = collector.wait_for(
            lambda event: bool(_frame_of(event)), timeout=5.0
        )
        assert frame_event is not None, "5s 内没有 instance.frame；SSE error=" + str(
            collector.error
        )
        frame = _frame_of(frame_event)
        for name in (
            "target_id",
            "format",
            "width",
            "height",
            "device_width",
            "device_height",
            "page_scale_factor",
            "scroll_offset_x",
            "scroll_offset_y",
            "data",
            "at",
        ):
            assert name in frame, "帧缺字段 " + name
        assert frame["format"] == "jpeg"
        assert str(frame["data"]).startswith("/9j/"), str(frame["data"])[:16]
        assert int(frame["width"]) > 0 and int(frame["height"]) > 0
        assert float(frame["page_scale_factor"]) > 0
        print(
            "[AC-3] frame "
            + str(frame["width"])
            + "x"
            + str(frame["height"])
            + " device="
            + str(frame["device_width"])
            + "x"
            + str(frame["device_height"])
            + " bytes="
            + str(len(str(frame["data"])))
        )

        cursor_nodes = page.evaluate(
            "document.querySelectorAll(" + json.dumps(CURSOR_SELECTOR) + ").length"
        )
        assert cursor_nodes == 0, "viewer 模式下页面不该出现光标节点"
        assert page.evaluate("document.getElementById('__dsh_agent_cursor__') === null")
        print("[AC-3] 页面 DOM 光标节点=0（viewer 模式零页面影响）")

        actions = api.get(INSTANCES + "/" + instance_id + "/actions").json()["data"]
        kinds = [item["kind"] for item in actions["items"]]
        assert "click" in kinds and "move" in kinds, kinds
        assert any(
            item["kind"] == "click" and float(item.get("x") or -1) == 120.0
            for item in actions["items"]
        )
        print("[AC-3] 动作时间线 kinds=" + str(kinds[-6:]))
        denied = [item for item in actions["items"] if item["kind"] == "denied"]
        if denied:
            print(
                "[AC-3] 策略拒绝审计 method="
                + str([item.get("method") for item in denied])
            )
    finally:
        if client is not None:
            client.close()
        collector.stop()
        close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# AC-5 实例隔离
# --------------------------------------------------------------------------- #


def test_ac5_two_instances_are_isolated(
    live_api: LiveApi, api: httpx.Client, page_site: str
) -> None:
    """AC-5：两实例不同设备/资料目录/进程，cookie 不串，关 A 不影响 B。"""
    created_a = create_instance(api, mode="wechat")
    id_a = created_a["instance_id"]
    created_b = create_instance(api, mode="browser")
    id_b = created_b["instance_id"]
    playwright: Any = None
    conn_a: CdpConn | None = None
    conn_b: CdpConn | None = None
    try:
        view_a = wait_ready(api, id_a)
        view_b = wait_ready(api, id_b)
        assert view_a["device"]["device_id"] != view_b["device"]["device_id"]
        assert view_a["device"]["user_agent"] != view_b["device"]["user_agent"]
        assert view_a["device"]["device_id"].startswith("dev_wechat_")
        assert view_b["device"]["device_id"].startswith("dev_browser_")

        profile_a = live_api.profile_dir(id_a)
        profile_b = live_api.profile_dir(id_b)
        assert profile_a != profile_b
        assert profile_a.is_dir() and profile_b.is_dir()
        pids_a = chrome_pids(profile_a)
        pids_b = chrome_pids(profile_b)
        assert pids_a, "实例 A 没有对应的 Chrome 进程"
        assert pids_b, "实例 B 没有对应的 Chrome 进程"
        assert not (set(pids_a) & set(pids_b)), "两实例共用进程：" + str(
            sorted(set(pids_a) & set(pids_b))
        )
        print(
            "[AC-5] A pid="
            + str(sorted(pids_a))
            + " B pid="
            + str(sorted(pids_b))
            + "（互不重叠）"
        )

        from playwright.sync_api import sync_playwright

        playwright = sync_playwright().start()
        conn_a = connect_cdp(playwright, cdp_ws_url(api, id_a))
        conn_b = connect_cdp(playwright, cdp_ws_url(api, id_b))
        page_a = conn_a.page
        page_b = conn_b.page
        page_a.goto(page_site, wait_until="domcontentloaded", timeout=20000)
        page_a.evaluate("document.cookie = 'kunkun_accept_a=1; path=/'")
        assert "kunkun_accept_a=1" in page_a.evaluate("document.cookie")
        page_b.goto(page_site, wait_until="domcontentloaded", timeout=20000)
        cookie_b = page_b.evaluate("document.cookie")
        assert "kunkun_accept_a" not in str(cookie_b), cookie_b
        print("[AC-5] cookie 隔离 ok（B 看不到 A 的 cookie）")

        assert page_a.evaluate("navigator.userAgent") == view_a["device"]["user_agent"]
        assert page_b.evaluate("navigator.userAgent") == view_b["device"]["user_agent"]
        print(
            "[AC-5] UA A="
            + str(view_a["device"]["user_agent"])[:60]
            + " ... / B="
            + str(view_b["device"]["user_agent"])[:60]
            + " ..."
        )

        close_instance(api, id_a)
        assert instance_view(api, id_a)["status"] == "closed"
        assert instance_view(api, id_b)["status"] == "ready"
        page_b.goto(
            page_site + "?after=1", wait_until="domcontentloaded", timeout=20000
        )
        assert "kunkun_accept_a" not in str(page_b.evaluate("document.cookie"))
        assert page_b.screenshot()[: len(PNG_MAGIC)] == PNG_MAGIC
        print("[AC-5] 关 A 后 B 仍 ready 且可继续操作")
    finally:
        for item in (conn_a, conn_b):
            if item is not None:
                item.close()
        if playwright is not None:
            with contextlib.suppress(Exception):
                playwright.stop()
        close_quietly(api, id_a)
        close_quietly(api, id_b)


# --------------------------------------------------------------------------- #
# AC-7 指纹保护（策略拦截）
# --------------------------------------------------------------------------- #


def test_ac7_policy_blocks_fingerprint_override(
    api: httpx.Client, page_site: str
) -> None:
    """AC-7：Emulation.setUserAgentOverride 被拦截，navigator.userAgent 不变。"""
    created = create_instance(api)
    instance_id = created["instance_id"]
    client: CdpClient | None = None
    try:
        view = wait_ready(api, instance_id)
        client = CdpClient(cdp_ws_url(api, instance_id)).connect()
        page = client.page
        page.goto(page_site, wait_until="domcontentloaded", timeout=20000)
        ua_before = page.evaluate("navigator.userAgent")
        assert ua_before == view["device"]["user_agent"]
        session = client.context.new_cdp_session(page)

        ua_error = _policy_denial(
            lambda: session.send(
                "Emulation.setUserAgentOverride",
                {"userAgent": "Mozilla/5.0 (KunKunAcceptance) KunKun/0.0"},
            )
        )
        assert ua_error is not None, "Emulation.setUserAgentOverride 未被策略拦截"
        assert (
            "策略拦截" in ua_error
            or "cdp_policy_denied" in ua_error
            or "-32601" in ua_error
        ), ua_error
        print("[AC-7] Emulation.setUserAgentOverride -> " + ua_error[:160])

        ua_after = page.evaluate("navigator.userAgent")
        assert ua_after == ua_before, "UA 被改掉了：" + ua_after
        print("[AC-7] navigator.userAgent 未变（长度 " + str(len(ua_after)) + "）")

        network_error = _policy_denial(
            lambda: session.send(
                "Network.setUserAgentOverride", {"userAgent": "Mozilla/5.0 (Evil)"}
            )
        )
        assert network_error is not None, "Network.setUserAgentOverride 未被策略拦截"
        print("[AC-7] Network.setUserAgentOverride -> " + network_error[:120])

        metrics_error = _policy_denial(
            lambda: session.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1, "height": 1, "deviceScaleFactor": 1, "mobile": False},
            )
        )
        assert metrics_error is not None, (
            "Emulation.setDeviceMetricsOverride 未被策略拦截"
        )
        print("[AC-7] Emulation.setDeviceMetricsOverride -> " + metrics_error[:120])

        assert page.evaluate("navigator.userAgent") == ua_before
        assert page.evaluate("innerWidth") > 0
        assert instance_view(api, instance_id)["status"] == "ready"
        print("[AC-7] 拦截后连接仍可用，实例状态=ready")
    finally:
        if client is not None:
            client.close()
        close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# AC-9 崩溃（kill Chrome）
# --------------------------------------------------------------------------- #


def test_ac9_crash_marks_instance_failed(
    live_api: LiveApi, api: httpx.Client, page_site: str
) -> None:
    """AC-9：kill Chrome 主进程后 2s 内 failed、CDP 断开、事件带原因。"""
    created = create_instance(api)
    instance_id = created["instance_id"]
    collector = SseCollector(
        live_api.base_url + INSTANCES + "/" + instance_id + "/events", live_api.token
    ).start()
    client: CdpClient | None = None
    problems: list[str] = []
    try:
        wait_ready(api, instance_id)
        client = CdpClient(cdp_ws_url(api, instance_id)).connect()
        client.page.goto(page_site, wait_until="domcontentloaded", timeout=20000)

        profile = live_api.profile_dir(instance_id)
        pids = chrome_pids(profile)
        assert pids, "找不到实例的 Chrome 进程：" + str(profile)
        print("[AC-9] 杀掉 Chrome 进程 pid=" + str(sorted(pids)))

        killed_at = time.monotonic()
        kill_pids(pids)
        view, elapsed = wait_status(
            api, instance_id, {"failed", "closed", "expired"}, timeout=2.0
        )
        print(
            "[AC-9] 进程死亡后状态="
            + str(view["status"])
            + " 耗时="
            + f"{elapsed:.2f}s"
        )

        if view["status"] != "failed":
            later, later_elapsed = wait_status(
                api, instance_id, {"failed", "closed", "expired"}, timeout=3.0
            )
            print(
                "[AC-9] 再等 "
                + f"{later_elapsed:.2f}s 后状态="
                + str(later["status"])
                + "（Chrome 已死，状态机未跟进）"
            )
            problems.append("2s 内状态未变 failed（实际 " + str(view["status"]) + "）")

        closed_event = collector.wait_for(
            lambda event: _kind_of(event) == "instance.closed", timeout=3.0
        )
        if closed_event is None:
            problems.append("事件流没有 instance.closed")
        else:
            data = dict(closed_event.get("data") or {})
            print("[AC-9] closed event=" + json.dumps(data, ensure_ascii=False)[:200])
            if not data.get("reason"):
                problems.append("instance.closed 缺少 reason")
            if data.get("status") != "failed":
                problems.append(
                    "instance.closed 的 status 不是 failed：" + str(data.get("status"))
                )

        disconnected = False
        if client is not None:
            error = _policy_denial(lambda: client.page.evaluate("1 + 1"))
            disconnected = error is not None
            print("[AC-9] CDP 客户端调用结果=" + (error or "<仍然可用>")[:160])
        if not disconnected:
            problems.append("Chrome 死亡后 CDP 客户端仍然可用")

        if problems:
            raise AssertionError("AC-9 未通过：" + "；".join(problems))
        print("[AC-9] failed 判定耗时=" + f"{time.monotonic() - killed_at:.2f}s")
    finally:
        if client is not None:
            client.close()
        collector.stop()
        close_quietly(api, instance_id)
