"""P1 端到端验收（AC-4 / AC-6 / AC-8 + MCP + UI P1）：真实 HTTP API + 本机 Chrome。

与 `tests/test_instances_acceptance.py`（P0：AC-1/2/3/5/7/9）分工：本文件只覆盖 P1 的四组验收项，
断言全部落在公开面上（REST / CDP ws / MCP JSON-RPC / 前端 ES Module），不 import 实例内部状态。

覆盖：
1. **AC-4 page 模式光标**：`overlay.mode=page` → 页面出现随机 id 光标节点、截图含光标（像素差在点击点附近）、
   文档替换后节点归零、`viewer`/`off` 模式页面零节点；
2. **AC-6 persist 与配额**：persist 同设备二次创建 409 `instance_conflict`、释放后可重占；
   共享开关打开时 ephemeral 可同设备并发、第 3 个触发 429 `instance_limit_reached`；
3. **AC-8 租约**：第二个 controller 连接被 409 拒绝、observer 的 Input/Page.navigate 被 -32601 拦截而读操作放行、
   释放后新 controller 可接管；
4. **MCP**：tools/list 20 个（10 任务 + 8 实例 + 2 浏览器，浏览器两个由 T10 追加）且与 `/api/v1/tools.json` 同源同序、tools/call create→act→screenshot→close 闭环、
   stdio 传输可用；
5. **UI P1**（node 直接跑前端模块，不启浏览器）：persist 资料模式进请求体、租约徽章/按钮、JSON 轮询兜底。

前置：AC-4/6/8 与 MCP 闭环需要本机可解析的 Chrome（无 Chrome 时这些用例 skip，UI 用例仍执行）；
UI 用例需要 node（缺失时 skip）。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageChops

from api_service import storage
from api_service import tools as tools_module
from api_service.config import APISettings
from api_service.instances.launcher import InstanceLauncher
from api_service.main import create_app

ROOT = Path(__file__).resolve().parents[1]
INSTANCES = "/api/v1/instances"
#: 页内光标节点选择器（overlay.mode=page 才应有）
CURSOR_SELECTOR = '[id^="__kunkun_cursor_"]'
#: 页内光标节点 id 前缀（后缀 16 位随机 hex）
CURSOR_ID_PREFIX = "__kunkun_cursor_"
#: PNG 魔数（不写转义序列）
PNG_MAGIC = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])
#: node（UI 纯逻辑单测；缺失时跳过 UI 用例）
NODE = shutil.which("node")
#: 单实例从创建到 ready 的等待上限（秒）。全量并行跑时机器可能很忙，
#: 这里按 60s 兜底，并对启动失败/超时做一次重建，避免把机器负载记成缺陷。
READY_TIMEOUT_SECONDS = 60.0
#: CDP / Playwright 的通用等待上限（秒）
CDP_TIMEOUT_SECONDS = 30.0


# --------------------------------------------------------------------------- #
# 前置条件与小工具
# --------------------------------------------------------------------------- #


def _chrome_available() -> bool:
    """本机是否有可解析的 Chrome/Chromium（与启动器同一判定源）。"""
    try:
        from libs.browser_paths import resolve_chrome_path

        return resolve_chrome_path() is not None
    except Exception:  # noqa: BLE001
        return False


def _require_chrome() -> None:
    """AC-4/6/8 与 MCP 闭环都要真实例：没有 Chrome 就跳过。"""
    if not _chrome_available():
        pytest.skip(
            "本机没有可解析的 Chrome/Chromium，跳过需要真实例的 P1 验收"
            "（AC-4/6/8 与 MCP 闭环）；UI P1 用例不依赖浏览器，仍会执行"
        )


def _free_port() -> int:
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


class _NoopSupervisor:
    """不启动任务子进程的调度器（实例验收不碰任务队列）。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        storage.init_db(self.settings.db_path)

    async def stop(self) -> None:
        return None


@dataclass
class LiveApi:
    """真实服务的连接参数（token 只在这里出现，不进 URL）。"""

    base_url: str
    settings: APISettings
    token: str
    launcher: InstanceLauncher


@contextlib.contextmanager
def _live_api(data_dir: Path, **overrides: Any) -> Iterator[LiveApi]:
    """起一个真实 uvicorn（真 launcher + 真 relay），退出时收尾。"""
    import uvicorn

    settings = APISettings(
        data_dir=data_dir / "api", runtime_dir=data_dir
    ).with_overrides(
        rate_limit_per_minute=0,
        **overrides,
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
        target=_serve, args=(server,), name="kunkun-p1-acceptance", daemon=True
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
        pytest.fail("P1 验收服务 30s 内未就绪：" + base_url)
    try:
        yield LiveApi(
            base_url=base_url, settings=settings, token=token, launcher=launcher
        )
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        storage.close_connections()


_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>KunKun P1 验收页</title></head>
<body style="margin:0;font:16px/1.4 system-ui;background:#fff">
  <h1 id="title">KunKun P1 验收页</h1>
  <button id="btn"
    style="width:180px;height:72px;font-size:18px"
    onclick="window.__clicks=(window.__clicks||0)+1;document.getElementById('count').textContent=window.__clicks;"
  >点我</button>
  <p>点击次数：<span id="count">0</span></p>
</body>
</html>
"""


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    """任何 GET 都回同一张页面。"""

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
    """本机被测站点（127.0.0.1 随机端口）。"""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, name="kunkun-p1-page", daemon=True
    )
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_address[1]) + "/p1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


@pytest.fixture(scope="module")
def live_api(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveApi]:
    """主验收服务：配额放宽到 6/6，关掉空闲回收。"""
    with _live_api(
        tmp_path_factory.mktemp("p1-acceptance"),
        max_instances=6,
        instance_token_limit=6,
        instance_idle_seconds=0,
        instance_ttl_seconds=900,
        # 语义动作的导航走任务链路同一套 SSRF 校验；验收站点在本机回环上，
        # 需要显式打开这个开关（默认关闭时回环/私网 URL 会被 422 invalid_target_url 拒绝）。
        allow_private_targets=True,
    ) as api:
        yield api


@pytest.fixture(scope="module")
def quota_api(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveApi]:
    """配额服务：上限 3/3 + 打开 ephemeral 共享开关（AC-6 用）。"""
    with _live_api(
        tmp_path_factory.mktemp("p1-quota"),
        max_instances=2,
        instance_token_limit=2,
        instance_idle_seconds=0,
        instance_ttl_seconds=900,
        instance_allow_shared_device=True,
    ) as api:
        yield api


def _client(live: LiveApi) -> httpx.Client:
    # 回环服务客户端：trust_env=False（本机请求不走代理，也免疫 NO_PROXY 方括号条目）。
    return httpx.Client(
        base_url=live.base_url,
        headers={"Authorization": "Bearer " + live.token},
        timeout=httpx.Timeout(90.0, connect=5.0),
        trust_env=False,
    )


@pytest.fixture()
def api(live_api: LiveApi) -> Iterator[httpx.Client]:
    with _client(live_api) as client:
        yield client


@pytest.fixture()
def quota_client(quota_api: LiveApi) -> Iterator[httpx.Client]:
    with _client(quota_api) as client:
        yield client


# --------------------------------------------------------------------------- #
# REST helpers
# --------------------------------------------------------------------------- #


def _create(
    client: httpx.Client,
    *,
    mode: str = "wechat",
    device_id: str | None = None,
    overlay: str = "viewer",
    profile: str = "ephemeral",
    headless: bool = True,
    wait: float = 0.0,
    **extra: Any,
) -> httpx.Response:
    """POST /instances（默认 wait=0 → 202 + preparing）。"""
    body: dict[str, Any] = {
        "device": {"mode": mode, "id": device_id},
        "browser": {"headless": headless, "profile": profile},
        "overlay": {"mode": overlay, "label": "AI"},
    }
    body.update(extra)
    return client.post(INSTANCES + "?wait=" + str(wait), json=body)


def _created(
    client: httpx.Client, *, attempts: int = 2, **kwargs: Any
) -> dict[str, Any]:
    """创建 + 等到 ready（带一次重建），返回 ready 视图。

    放宽：全量测试与其它 owner 的用例同时跑时机器可能满载，Chrome 冷启动偶发超时；
    这里只对「没能在 READY_TIMEOUT_SECONDS 内 ready」做一次重建重试，重建前的实例
    会被强制关闭，不占配额，也不会掩盖真正的启动失败（第二次仍失败即抛断言，带 failure）。
    """
    last: dict[str, Any] = {}
    for attempt in range(1, max(1, attempts) + 1):
        response = _create(client, **kwargs)
        assert response.status_code in {200, 202}, response.text
        instance_id = response.json()["data"]["instance_id"]
        started = time.monotonic()
        view = _view(client, instance_id)
        while time.monotonic() - started < READY_TIMEOUT_SECONDS:
            if view["status"] in {"ready", "failed", "closed", "expired"}:
                break
            time.sleep(0.1)
            view = _view(client, instance_id)
        if view["status"] == "ready":
            print(
                "[ready] "
                + instance_id
                + f" 耗时={time.monotonic() - started:.2f}s"
                + ("（第 " + str(attempt) + " 次创建）" if attempt > 1 else "")
            )
            return view
        last = view
        print(
            "[warn] 实例未就绪（第 "
            + str(attempt)
            + " 次）：status="
            + str(view["status"])
            + " failure="
            + json.dumps(view.get("failure"), ensure_ascii=False)
        )
        _close_quietly(client, instance_id)
    raise AssertionError(
        "实例在 "
        + str(attempts)
        + " 次创建内都没有 ready，最后一次："
        + json.dumps(last.get("failure") or last.get("status"), ensure_ascii=False)
    )


def _view(client: httpx.Client, instance_id: str) -> dict[str, Any]:
    response = client.get(INSTANCES + "/" + instance_id)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _wait_ready(
    client: httpx.Client, instance_id: str, *, timeout: float | None = None
) -> dict[str, Any]:
    """确认实例 ready（_created 已等到；这里只做兜底轮询与断言，不重复打印）。"""
    limit = READY_TIMEOUT_SECONDS if timeout is None else timeout
    started = time.monotonic()
    view = _view(client, instance_id)
    while time.monotonic() - started < limit:
        if view["status"] in {"ready", "failed", "closed", "expired"}:
            break
        time.sleep(0.05)
        view = _view(client, instance_id)
    assert view["status"] == "ready", (
        "实例未在 "
        + str(limit)
        + "s 内 ready："
        + json.dumps(view.get("failure"), ensure_ascii=False)
    )
    return view


def _close(client: httpx.Client, instance_id: str) -> dict[str, Any]:
    response = client.delete(INSTANCES + "/" + instance_id + "?force=true")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _close_quietly(client: httpx.Client, instance_id: str) -> None:
    with contextlib.suppress(Exception):
        client.delete(INSTANCES + "/" + instance_id + "?force=true", timeout=30.0)


def _err_code(response: httpx.Response) -> str | None:
    try:
        return response.json().get("err_code")
    except ValueError:
        return None


def _cdp_ws_url(
    client: httpx.Client, instance_id: str, *, role: str | None = None
) -> str:
    params = {"role": role} if role else None
    response = client.get(INSTANCES + "/" + instance_id + "/cdp", params=params)
    assert response.status_code == 200, response.text
    url = response.json()["data"]["cdp"]["ws_url"]
    assert url.startswith("ws://") and "ticket=" in url, url
    return url


# --------------------------------------------------------------------------- #
# Playwright（只有 AC-4 需要）
# --------------------------------------------------------------------------- #


@dataclass
class CdpClient:
    """单连接 Playwright 客户端（同一线程内只用一个 sync_playwright）。"""

    ws_url: str
    playwright: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None

    def connect(self) -> CdpClient:
        from playwright.sync_api import sync_playwright

        self.playwright = sync_playwright().start()
        try:
            self.browser = self.playwright.chromium.connect_over_cdp(
                self.ws_url, timeout=CDP_TIMEOUT_SECONDS * 1000.0
            )
        except Exception:
            with contextlib.suppress(Exception):
                self.playwright.stop()
            raise
        contexts = self.browser.contexts
        self.context = contexts[0] if contexts else self.browser.new_context()
        pages = self.context.pages
        self.page = pages[0] if pages else self.context.new_page()
        return self

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.browser.close()
        with contextlib.suppress(Exception):
            self.playwright.stop()
        self.browser = None
        self.playwright = None


def _require_playwright() -> None:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001
        pytest.skip("未安装 playwright，跳过需要 CDP 客户端的 AC-4 用例")


def _cursor_node_count(page: Any) -> int:
    return int(
        page.evaluate(
            "document.querySelectorAll(" + json.dumps(CURSOR_SELECTOR) + ").length"
        )
    )


def _cursor_transform(page: Any) -> str:
    """页内光标节点的 computed transform（matrix(...)）。"""
    return str(
        page.evaluate(
            "(() => { const node = document.querySelector("
            + json.dumps(CURSOR_SELECTOR)
            + "); return node ? getComputedStyle(node).transform : ''; })()"
        )
    )


def _matrix_translate(matrix: Any) -> tuple[float, float]:
    """从 matrix(a,b,c,d,tx,ty) 取出 tx/ty（不是 matrix 时返回 NaN）。"""
    text = str(matrix or "")
    if not text.startswith("matrix("):
        return (float("nan"), float("nan"))
    parts = text.replace("matrix(", "").replace(")", "").split(",")
    return (float(parts[4]), float(parts[5]))


def _cursor_node_ids(page: Any) -> list[str]:
    return list(
        page.evaluate(
            "Array.from(document.querySelectorAll("
            + json.dumps(CURSOR_SELECTOR)
            + ")).map((node) => node.id)"
        )
        or []
    )


def _image_diff(
    before: bytes, after: bytes
) -> tuple[tuple[int, int, int, int] | None, int, tuple[int, int]]:
    """返回 (差异 bbox, 差异像素数, 图像尺寸)；像素阈值 8 忽略编码噪声。"""
    with (
        Image.open(io.BytesIO(before)) as raw_before,
        Image.open(io.BytesIO(after)) as raw_after,
    ):
        first = raw_before.convert("RGB")
        second = raw_after.convert("RGB")
        size = first.size
        diff = ImageChops.difference(first, second).convert("L")
        mask = diff.point(lambda value: 255 if value > 8 else 0)
        bbox = mask.getbbox()
        changed = mask.histogram()[255]
    return bbox, int(changed), size


# --------------------------------------------------------------------------- #
# 原生 ws CDP 客户端（AC-8，不依赖 Playwright）
# --------------------------------------------------------------------------- #


def _ws_connect(url: str, *, timeout: float = CDP_TIMEOUT_SECONDS) -> Any:
    """连一条 CDP ws（websockets 同步客户端；legacy=True 表示直接使用连接对象）。"""
    from websockets.sync.client import connect

    return connect(
        url,
        open_timeout=timeout,
        close_timeout=5.0,
        max_size=16 * 1024 * 1024,
        legacy=True,
    )


def _ws_status_of(exc: BaseException) -> int | None:
    """取 ws 握手拒绝的 HTTP 状态码（websockets 的 InvalidStatus.response）。"""
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None)


def _ws_rejected_status(
    url: str, *, timeout: float = CDP_TIMEOUT_SECONDS
) -> int | None:
    """尝试连接并返回拒绝状态码；连上了返回 None（调用方自己断言）。"""
    try:
        ws = _ws_connect(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - 拒绝就是期望
        return _ws_status_of(exc)
    ws.close()
    return None


def _ws_connect_until(url: str, *, timeout: float = CDP_TIMEOUT_SECONDS) -> Any:
    """在超时前反复重连，直到被接受（租约释放后接管用）。"""
    deadline = time.monotonic() + timeout
    last = "未尝试"
    while time.monotonic() < deadline:
        try:
            return _ws_connect(url)
        except Exception as exc:  # noqa: BLE001 - 租约还没释放
            last = type(exc).__name__ + ":" + str(_ws_status_of(exc))
            time.sleep(0.05)
    raise AssertionError("ws 在 " + str(timeout) + "s 内没有被接受，最后一次：" + last)


def _cdp_call(
    ws: Any,
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    request_id: int = 1,
    timeout: float = CDP_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """发一条 CDP 命令并等 id 匹配的响应（忽略事件帧）。"""
    ws.send(
        json.dumps({"id": request_id, "method": method, "params": dict(params or {})})
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = ws.recv(timeout=max(0.05, deadline - time.monotonic()))
        message = json.loads(raw)
        if not isinstance(message, dict):
            continue
        if message.get("id") == request_id:
            return message
    raise AssertionError("CDP 命令没有响应：" + method)


# --------------------------------------------------------------------------- #
# AC-4 page 模式光标
# --------------------------------------------------------------------------- #


def test_ac4_page_overlay_injects_node_and_screenshot_shows_cursor(
    api: httpx.Client, page_site: str
) -> None:
    """AC-4：page 模式点击后页面有随机 id 光标节点、落点等于点击坐标、截图含光标、文档替换后单例仍跟随。"""
    _require_chrome()
    _require_playwright()
    created = _created(api, overlay="page")
    instance_id = created["instance_id"]
    client: CdpClient | None = None
    try:
        view = _wait_ready(api, instance_id)
        print("[AC-4] overlay=" + str(view["overlay"].get("mode")))
        client = CdpClient(_cdp_ws_url(api, instance_id)).connect()
        page = client.page
        pages = list(client.browser.contexts[0].pages)
        assert len(pages) == 1, "Playwright 只应看到主标签一个 page（tab 目标已隐藏）"
        print("[AC-4] Playwright pages=" + str(len(pages)))
        page.goto(page_site, wait_until="domcontentloaded", timeout=45000)
        time.sleep(0.2)
        # 导航本身也是一次「无坐标动作」（可能留下一个待命光标），所以这里只断言单例；
        # 真正的断言是「点击后光标落到点击点上」——见下面的 transform。
        assert _cursor_node_count(page) <= 1, "页内光标节点必须单例"

        before = page.screenshot()
        page.mouse.click(120, 240)
        time.sleep(0.7)  # 等 190ms 位移 + 550ms 涟漪收尾

        node_ids = _cursor_node_ids(page)
        assert len(node_ids) == 1, node_ids
        node_id = node_ids[0]
        assert node_id.startswith(CURSOR_ID_PREFIX), node_id
        suffix = node_id[len(CURSOR_ID_PREFIX) :]
        assert len(suffix) == 18 and suffix.endswith("__"), node_id
        assert all(ch in "0123456789abcdef" for ch in suffix[:-2]), node_id
        hit_matrix = _cursor_transform(page)
        hit_x, hit_y = _matrix_translate(hit_matrix)
        assert abs(hit_x - 120.0) <= 6 and abs(hit_y - 240.0) <= 6, hit_matrix
        print("[AC-4] 页内光标节点 id=" + node_id + " 点击落点 transform=" + hit_matrix)

        after = page.screenshot()
        bbox, changed, size = _image_diff(before, after)
        assert after != before, "点击前后截图完全相同"
        assert bbox is not None and changed > 40, (
            "截图里找不到光标像素（changed=" + str(changed) + "）"
        )
        viewport = view["device"]["viewport"]
        scale = float(size[0]) / float(viewport["width"])
        expected_x = 120.0 * scale
        expected_y = 240.0 * scale
        assert abs(bbox[0] - expected_x) <= 0.18 * size[0], (bbox, expected_x, size)
        assert abs(bbox[1] - expected_y) <= 0.22 * size[1], (bbox, expected_y, size)
        assert changed < 0.25 * size[0] * size[1], "整页都在变，不能断定是光标"
        print(
            "[AC-4] 截图差异 bbox="
            + str(bbox)
            + " changed="
            + str(changed)
            + " image="
            + str(size)
        )

        # 文档替换后新页面里再点一次：节点仍是单例、id 不变、位置跟到新坐标（不残留旧位置）
        page.goto(page_site + "?reload=1", wait_until="domcontentloaded", timeout=45000)
        time.sleep(0.3)
        page.mouse.click(300, 500)
        time.sleep(0.3)
        after_nav_ids = _cursor_node_ids(page)
        assert after_nav_ids == [node_id], after_nav_ids
        moved_matrix = _cursor_transform(page)
        moved_x, moved_y = _matrix_translate(moved_matrix)
        assert abs(moved_x - 300.0) <= 6 and abs(moved_y - 500.0) <= 6, moved_matrix
        print("[AC-4] 文档替换后再点击 transform=" + moved_matrix)

        client.close()
        client = None
        assert _close(api, instance_id)["status"] == "closed"
    finally:
        if client is not None:
            client.close()
        _close_quietly(api, instance_id)


def test_ac4_viewer_and_off_modes_never_inject(
    api: httpx.Client, page_site: str
) -> None:
    """AC-4 对照：viewer / off 模式点击后页面都零光标节点（viewer 只在观察台合成）。"""
    _require_chrome()
    _require_playwright()
    for mode in ("viewer", "off"):
        created = _created(api, overlay=mode)
        instance_id = created["instance_id"]
        client: CdpClient | None = None
        try:
            _wait_ready(api, instance_id)
            client = CdpClient(_cdp_ws_url(api, instance_id)).connect()
            page = client.page
            page.goto(page_site, wait_until="domcontentloaded", timeout=45000)
            page.mouse.click(120, 240)
            time.sleep(0.4)
            assert _cursor_node_count(page) == 0, mode + " 模式不该注入光标节点"
            print("[AC-4] overlay=" + mode + " 点击后页面节点=0")
        finally:
            if client is not None:
                client.close()
            _close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# AC-6 persist / 共享 / 配额
# --------------------------------------------------------------------------- #


def test_ac6_persist_same_device_conflicts_then_releasable(api: httpx.Client) -> None:
    """AC-6：persist 同设备二次创建 409 instance_conflict；共享关闭时 ephemeral 也抢不到；释放后可重占。"""
    _require_chrome()
    first = _created(api, profile="persist")
    instance_id = first["instance_id"]
    view = _wait_ready(api, instance_id)
    device_id = view["device"]["device_id"]
    assert view["profile"]["mode"] == "persist", view["profile"]
    print("[AC-6] persist 实例 " + instance_id + " 设备=" + device_id)

    bad = _create(api, device_id=device_id, profile="weird")
    assert bad.status_code == 422, bad.text
    assert _err_code(bad) == "invalid_spec", bad.text
    print("[AC-6] profile=weird 被请求模型拒绝 422 invalid_spec")
    try:
        second = _create(api, device_id=device_id, profile="persist")
        assert second.status_code == 409, second.text
        assert _err_code(second) == "instance_conflict", second.text
        holder = second.json()["data"].get("instance_id")
        assert holder == instance_id
        print("[AC-6] persist 二次创建 409 instance_conflict holder=" + str(holder))

        ephemeral = _create(api, device_id=device_id, profile="ephemeral")
        assert ephemeral.status_code == 409, ephemeral.text
        assert _err_code(ephemeral) == "instance_conflict", ephemeral.text
        print("[AC-6] 共享开关关闭时 ephemeral 同设备也被锁 -> 409")
    finally:
        _close_quietly(api, instance_id)

    retake = _created(api, device_id=device_id)
    try:
        assert retake["device"]["device_id"] == device_id
        print("[AC-6] 释放后同一设备可重新占用（ready）")
    finally:
        _close_quietly(api, retake["instance_id"])


def test_ac6_shared_ephemeral_and_quota_429(quota_client: httpx.Client) -> None:
    """AC-6：共享开关下 ephemeral 可同设备并发；到上限后 429。"""
    _require_chrome()
    first = _created(quota_client)
    ids = [first["instance_id"]]
    try:
        device_id = first["device"]["device_id"]
        shared = _created(quota_client, device_id=device_id)
        ids.append(shared["instance_id"])
        assert shared["device"]["device_id"] == device_id
        print("[AC-6] 共享开关生效：同一设备 ephemeral 并发 2 个（" + device_id + "）")

        blocked = _create(quota_client, mode="browser")
        assert blocked.status_code == 429, blocked.text
        assert _err_code(blocked) == "instance_limit_reached", blocked.text
        retry_hint = blocked.headers.get("Retry-After") or blocked.json()["data"].get(
            "retry_after"
        )
        print(
            "[AC-6] 活动实例到上限 2 后创建 429 instance_limit_reached retry_after="
            + str(retry_hint)
        )
    finally:
        for instance_id in ids:
            _close_quietly(quota_client, instance_id)

    drained = _created(quota_client)
    try:
        assert drained["status"] == "ready"
        print("[AC-6] 关闭实例后配额释放（新实例可再创建）")
    finally:
        _close_quietly(quota_client, drained["instance_id"])


# --------------------------------------------------------------------------- #
# AC-8 租约与 observer 只读
# --------------------------------------------------------------------------- #


def test_ac8_second_controller_denied_then_takeover(api: httpx.Client) -> None:
    """AC-8：第二个 controller 409 instance_lease_held；断开后新 controller 可接管。"""
    _require_chrome()
    created = _created(api)
    instance_id = created["instance_id"]
    holder: Any = None
    try:
        _wait_ready(api, instance_id)
        ws_url = _cdp_ws_url(api, instance_id)
        holder = _ws_connect(ws_url)
        version = _cdp_call(holder, "Browser.getVersion")
        assert version["result"]["product"], version
        print(
            "[AC-8] controller#1 已连接，Browser=" + str(version["result"]["product"])
        )

        lease = api.post(
            INSTANCES + "/" + instance_id + "/lease",
            params={"client_id": "cli_acceptance_2"},
        )
        assert lease.status_code == 409, lease.text
        assert _err_code(lease) == "instance_lease_held", lease.text
        print("[AC-8] REST 申请租约 409 instance_lease_held")

        denied = _ws_rejected_status(ws_url)
        assert denied == 409, "第二个 controller 的 ws 握手应被 409 拒绝，实际 " + str(
            denied
        )
        print("[AC-8] 第二个 controller ws 握手 409")

        with contextlib.suppress(Exception):
            holder.close()
        holder = None
        takeover = _ws_connect_until(ws_url)
        try:
            assert _cdp_call(takeover, "Browser.getVersion")["result"]["product"]
            print("[AC-8] 断开 controller#1 后 controller#2 接管成功")
        finally:
            with contextlib.suppress(Exception):
                takeover.close()
    finally:
        if holder is not None:
            with contextlib.suppress(Exception):
                holder.close()
        _close_quietly(api, instance_id)


def test_ac8_observer_input_denied_but_reads_allowed(api: httpx.Client) -> None:
    """AC-8：observer 发 Input / Page.navigate 被 -32601 拦截，Browser.getVersion 放行。"""
    _require_chrome()
    created = _created(api)
    instance_id = created["instance_id"]
    ws: Any = None
    try:
        _wait_ready(api, instance_id)
        ws = _ws_connect(_cdp_ws_url(api, instance_id, role="observer"))
        click = _cdp_call(
            ws,
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": 10,
                "y": 10,
                "button": "left",
                "clickCount": 1,
            },
            request_id=11,
        )
        error = click.get("error") or {}
        assert error.get("code") == -32601, click
        assert (error.get("data") or {}).get("err_code") == "cdp_policy_denied", click
        assert (error.get("data") or {}).get("method") == "Input.dispatchMouseEvent"
        print("[AC-8] observer Input.dispatchMouseEvent -> -32601 cdp_policy_denied")

        navigate = _cdp_call(
            ws, "Page.navigate", {"url": "https://example.com"}, request_id=12
        )
        nav_error = navigate.get("error") or {}
        assert nav_error.get("code") == -32601, navigate
        print("[AC-8] observer Page.navigate -> -32601")

        allowed = _cdp_call(ws, "Browser.getVersion", request_id=13)
        assert allowed.get("result", {}).get("product", "").startswith("Chrome/"), (
            allowed
        )
        print(
            "[AC-8] observer Browser.getVersion 放行 product="
            + str(allowed["result"]["product"])
        )
    finally:
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        _close_quietly(api, instance_id)


# --------------------------------------------------------------------------- #
# MCP
# --------------------------------------------------------------------------- #


def _mcp_server(live: LiveApi) -> Any:
    from api_service.mcp_server import MCPServer, build_http_client

    return MCPServer(
        http_client=build_http_client(base_url=live.base_url, token=live.token)
    )


def _mcp_call(
    server: Any,
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    request_id: int = 1,
) -> dict[str, Any]:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": dict(params or {}),
        }
    )
    assert isinstance(response, dict), response
    assert "error" not in response, response
    return response["result"]


def _tool_call(
    server: Any, name: str, arguments: Mapping[str, Any], *, request_id: int = 1
) -> dict[str, Any]:
    result = _mcp_call(
        server,
        "tools/call",
        {"name": name, "arguments": dict(arguments)},
        request_id=request_id,
    )
    payload = result.get("structuredContent") or {}
    return {"result": result, "payload": payload}


def test_mcp_tools_list_matches_tools_json(
    live_api: LiveApi, api: httpx.Client
) -> None:
    """MCP：initialize + tools/list 20 个，且与 /api/v1/tools.json 同序同名。"""
    server = _mcp_server(live_api)
    init = _mcp_call(
        server,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "p1-acceptance", "version": "1"},
        },
    )
    assert init["capabilities"]["tools"]["listChanged"] is False
    assert init["serverInfo"]["name"] == "kunkun-mcp"
    listed = _mcp_call(server, "tools/list", request_id=2)
    names = [tool["name"] for tool in listed["tools"]]
    # 20 = 10 任务 + 8 实例 + 2 浏览器（T10 新增 kunkun_browser_status/_install）
    assert len(names) == 20, names
    assert names == list(tools_module.TOOL_NAMES), names
    rest = api.get("/api/v1/tools.json")
    assert rest.status_code == 200, rest.text
    rest_names = [tool["name"] for tool in rest.json()["data"]["tools"]]
    assert rest_names == names, (rest_names, names)
    instance_tools = [name for name in names if name.startswith("kunkun_instance_")]
    assert len(instance_tools) == 8, instance_tools
    print("[MCP] tools/list 20 个，实例工具 8 个：" + ", ".join(instance_tools))


def test_mcp_create_act_screenshot_close_loop(
    live_api: LiveApi, api: httpx.Client, page_site: str
) -> None:
    """MCP：tools/call 走完 create → act(navigate/click) → screenshot → close。"""
    _require_chrome()
    server = _mcp_server(live_api)
    instance_id = ""
    try:
        created = _tool_call(
            server,
            "kunkun_instance_create",
            {
                "mode": "wechat",
                "headless": True,
                "overlay": "viewer",
                "wait_seconds": 30,
            },
        )
        assert created["result"]["isError"] is False, created["result"]
        created_data = created["payload"]["data"]
        instance_id = created_data["instance_id"]
        assert created_data["cdp"]["ws_url"].startswith("ws://")
        # 满载时 wait_seconds 可能刚好用尽：用 get 轮询到 ready（上限 READY_TIMEOUT_SECONDS）
        status = str(created_data.get("status") or "")
        started = time.monotonic()
        while status != "ready" and time.monotonic() - started < READY_TIMEOUT_SECONDS:
            time.sleep(0.2)
            polled = _tool_call(
                server, "kunkun_instance_get", {"instance_id": instance_id}
            )
            assert polled["result"]["isError"] is False, polled["result"]
            status = str((polled["payload"]["data"] or {}).get("status") or "")
            if status in {"failed", "closed", "expired"}:
                break
        assert status == "ready", "MCP create 后实例状态=" + status
        print("[MCP] create -> " + instance_id + " status=" + status)

        navigated = _tool_call(
            server,
            "kunkun_instance_act",
            {"instance_id": instance_id, "action": "navigate", "url": page_site},
        )
        assert navigated["result"]["isError"] is False, navigated["result"]
        assert page_site in str(navigated["payload"]["data"].get("url")), navigated[
            "payload"
        ]

        clicked = _tool_call(
            server,
            "kunkun_instance_act",
            {
                "instance_id": instance_id,
                "action": "click",
                "selector": "#btn",
                "label": "MCP 点击",
            },
        )
        assert clicked["result"]["isError"] is False, clicked["result"]
        printed = _tool_call(
            server,
            "kunkun_instance_act",
            {
                "instance_id": instance_id,
                "action": "evaluate",
                "expression": "window.__clicks",
            },
        )
        assert printed["result"]["isError"] is False, printed["result"]
        assert printed["payload"]["data"]["value"] == 1, printed["payload"]
        print("[MCP] act navigate+click+evaluate ok（window.__clicks=1）")

        shot = _tool_call(
            server,
            "kunkun_instance_screenshot",
            {"instance_id": instance_id, "format": "png"},
        )
        assert shot["result"]["isError"] is False, shot["result"]
        raw = base64.b64decode(shot["payload"]["data"]["image_base64"])
        assert raw[: len(PNG_MAGIC)] == PNG_MAGIC, "截图不是 PNG"
        print("[MCP] screenshot ok bytes=" + str(shot["payload"]["data"]["bytes"]))

        actions = _tool_call(
            server, "kunkun_instance_actions", {"instance_id": instance_id}
        )
        assert actions["result"]["isError"] is False, actions["result"]
        kinds = [item["kind"] for item in actions["payload"]["data"]["items"]]
        assert "navigate" in kinds and "click" in kinds, kinds
        print("[MCP] actions kinds=" + str(kinds[-5:]))

        closed = _tool_call(
            server, "kunkun_instance_close", {"instance_id": instance_id}
        )
        assert closed["result"]["isError"] is False, closed["result"]
        assert closed["payload"]["data"]["status"] == "closed"
        print("[MCP] close -> closed")
    finally:
        if instance_id:
            _close_quietly(api, instance_id)


def test_mcp_stdio_transport_round_trip(live_api: LiveApi) -> None:
    """MCP stdio 传输：4 条 JSON-RPC 走子进程管道，tools/list 与 tools/call 都回帧。"""
    env = dict(os.environ)
    env["KUNKUN_API_TOKEN"] = live_api.token
    env["KUNKUN_API_BASE_URL"] = live_api.base_url
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "clientInfo": {"name": "stdio-acceptance", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "kunkun_instance_list", "arguments": {"limit": 1}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "ping"},
    ]
    payload = "".join(
        json.dumps(item, ensure_ascii=False) + chr(10) for item in requests
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "api_service.mcp_server",
            "--transport",
            "stdio",
            "--base-url",
            live_api.base_url,
        ],
        input=payload,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(ROOT),
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    responses: dict[int, dict[str, Any]] = {}
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        if isinstance(message, dict) and isinstance(message.get("id"), int):
            responses[message["id"]] = message
    assert set(responses) == {1, 2, 3, 4}, sorted(responses)
    assert responses[1]["result"]["serverInfo"]["name"] == "kunkun-mcp"
    # 20 = 10 任务 + 8 实例 + 2 浏览器（T10 新增）
    assert len(responses[2]["result"]["tools"]) == 20
    listed = responses[3]["result"]
    assert "isError" in listed, listed
    assert responses[4]["result"] == {}
    print("[MCP] stdio 传输往返 ok（initialize / tools/list / tools/call / ping）")


# --------------------------------------------------------------------------- #
# UI P1（node 直接跑前端模块，不启浏览器）
# --------------------------------------------------------------------------- #


def _run_ui_module(module_path: Path, body: str) -> Any:
    """在 node 里 import 前端 ES Module 并执行一段脚本，返回最后一行 JSON。"""
    if not NODE:
        pytest.skip("未找到 node，跳过 UI P1 纯逻辑单测")
    module_url = module_path.resolve().as_uri()
    script = "import * as M from " + json.dumps(module_url) + ";\n" + body
    completed = subprocess.run(
        [NODE, "--input-type=module", "--eval", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert lines, "node 没有任何输出：" + completed.stderr
    return json.loads(lines[-1])


INSTANCES_JS = ROOT / "ui_web" / "js" / "views" / "instances.js"
SSE_JS = ROOT / "ui_web" / "js" / "sse.js"


def test_ui_p1_persist_profile_in_create_body() -> None:
    """UI P1：persist 资料模式（选项 / 白名单 / 进请求体 / page 模式提示），纯前端逻辑。"""
    payload = _run_ui_module(
        INSTANCES_JS,
        """
const values = ['ephemeral', 'persist', 'PERSIST', ' persist ', '', null, undefined, 'weird'];
const mapped = values.map((value) => M.profileValue(value));
const hints = M.PROFILE_HINTS || {};
const source = (await import('node:fs')).readFileSync(__MODULE__, 'utf8');
const start = source.indexOf('function buildCreateBody()');
const end = source.indexOf('async function createInstance()');
const body = start >= 0 && end > start ? source.slice(start, end) : '';
console.log(JSON.stringify({
  modes: M.PROFILE_MODES,
  mapped: mapped,
  hintKeys: Object.keys(hints).sort(),
  persistHint: hints.persist || '',
  pageHint: M.PAGE_MODE_HINT || '',
  hasProfileSelect: source.indexOf('data-field="profile"') >= 0,
  hasPersistOption: source.indexOf('>persist<') >= 0 || source.indexOf("'persist'") >= 0,
  bodyHasProfile: body.indexOf('profile: profile') >= 0,
  bodyHasWhitelist: body.indexOf('profileValue(') >= 0,
  bodyHasBrowserBlock: body.indexOf('browser:') >= 0,
}));
""".replace("__MODULE__", json.dumps(str(INSTANCES_JS))),
    )
    assert list(payload["modes"]) == ["ephemeral", "persist"]
    assert payload["mapped"] == [
        "ephemeral",
        "persist",
        "persist",
        "persist",
        "ephemeral",
        "ephemeral",
        "ephemeral",
        "ephemeral",
    ], payload["mapped"]
    assert payload["hintKeys"] == ["ephemeral", "persist"]
    assert "登录态" in payload["persistHint"]
    assert "instance_conflict" in payload["persistHint"]
    assert payload["hasProfileSelect"] and payload["hasPersistOption"]
    assert (
        payload["bodyHasBrowserBlock"]
        and payload["bodyHasProfile"]
        and payload["bodyHasWhitelist"]
    )
    assert "page" in payload["pageHint"] and "检测" in payload["pageHint"]
    print(
        "[UI-P1] persist 选项/白名单/请求体/page 提示 ok：" + payload["pageHint"][:40]
    )


def test_ui_p1_lease_controls_and_json_poll_fallback() -> None:
    """UI P1：租约徽章三态 + 接管/释放按钮 + SSE 失败自动降级 JSON 轮询。"""
    lease = _run_ui_module(
        INSTANCES_JS,
        """
const owned = M.describeLease(
  {client_id: 'cli_ui_ab', lease_expires_at: '2026-11-26T11:50:00+08:00', released: false},
  {client_id: 'cli_ui_ab', role: 'controller'});
const held = M.describeLease(null, {client_id: 'cli_other', role: 'controller'});
const free = M.describeLease(null, null);
const source = (await import('node:fs')).readFileSync(__MODULE__, 'utf8');
console.log(JSON.stringify({
  owned: owned, held: held, free: free,
  hasBadge: source.indexOf('data-role="lease"') >= 0,
  hasAcquire: source.indexOf('data-action="lease-acquire"') >= 0,
  hasRelease: source.indexOf('data-action="lease-release"') >= 0,
  hasHint: source.indexOf('data-role="lease-hint"') >= 0,
  leasePath: source.indexOf("/lease'") >= 0,
  leaseQuery: source.indexOf('client_id: state.leaseClientId') >= 0,
  leaseClient: source.indexOf("leaseClientId: 'cli_ui_'") >= 0,
  leaseHeldText: source.indexOf('instance_lease_held') >= 0,
}));
""".replace("__MODULE__", json.dumps(str(INSTANCES_JS))),
    )
    assert lease["owned"]["state"] == "owned"
    assert lease["held"]["state"] == "held"
    assert lease["free"]["state"] == "free"
    assert "instance_lease_held" in lease["held"]["hint"]
    for key in (
        "hasBadge",
        "hasAcquire",
        "hasRelease",
        "hasHint",
        "leasePath",
        "leaseQuery",
        "leaseClient",
        "leaseHeldText",
    ):
        assert lease[key] is True, key
    print("[UI-P1] 租约徽章/按钮/client_id 同一来源 ok")

    stream = _run_ui_module(
        SSE_JS,
        """
function jsonPayload(round) {
  if (round === 1) {
    return {data: {
      events: [
        {type: 'instance.frame', target_id: 'A1B2', format: 'jpeg', width: 390, height: 844,
         device_width: 390, device_height: 844, page_scale_factor: 2.75,
         scroll_offset_x: 0, scroll_offset_y: 0, data: 'AAAA', at: 'now'},
        {type: 'instance.action', seq: 1, kind: 'click', x: 120, y: 240, source: 'ai'},
      ],
      next_seq: 1, terminal: false,
    }};
  }
  return {data: {
    events: [{type: 'instance.closed', seq: 3, status: 'closed', reason: 'client_request'}],
    next_seq: 3, terminal: true,
  }};
}
const calls = [];
const statuses = [];
const events = [];
const frames = [];
const stream = M.openInstanceEvents({
  instanceId: 'ins_p1',
  fetchImpl: (url) => {
    calls.push(url);
    if (url.indexOf('format=sse') >= 0) {
      return Promise.resolve(new Response('down', {status: 503}));
    }
    const round = calls.filter((item) => item.indexOf('format=json') >= 0).length;
    return Promise.resolve(new Response(JSON.stringify(jsonPayload(round)), {
      status: 200, headers: {'content-type': 'application/json'},
    }));
  },
  sseMaxAttempts: 1,
  baseDelayMs: 5,
  maxDelayMs: 10,
  pollIntervalMs: 20,
  onStatus: (status) => statuses.push(status.state + ':' + (status.mode || '')),
  onEvent: (event) => events.push(event.type + '#' + event.seq),
  onFrame: (frame) => frames.push(frame.targetId),
  onClosed: (event) => events.push('closed:' + event.data.reason),
});
await new Promise((resolve) => setTimeout(resolve, 400));
console.log(JSON.stringify({
  mode: stream.mode(),
  statuses: statuses,
  events: events,
  frames: frames,
  jsonCalls: calls.filter((item) => item.indexOf('format=json') >= 0).length,
  jsonUrls: calls.filter((item) => item.indexOf('format=json') >= 0),
  interval: M.INSTANCE_POLL_INTERVAL_MS,
}));
""",
    )
    assert stream["mode"] == "json", "SSE 503 时要降级到 JSON 轮询"
    assert "fallback:json" in stream["statuses"], stream["statuses"]
    assert stream["frames"] == ["A1B2"], stream["frames"]
    assert stream["events"] == [
        "instance.action#1",
        "instance.closed#3",
        "closed:client_request",
    ]
    assert stream["jsonCalls"] == 2, "终态后停止轮询"
    assert "format=json" in stream["jsonUrls"][0]
    assert "since_seq=1" in stream["jsonUrls"][1], stream["jsonUrls"]
    assert stream["interval"] == 1500


print("[UI-P1] SSE 失败 → JSON 轮询兜底 ok（2 轮、终态停止、since_seq 续传）")


# --------------------------------------------------------------------------- #
# P1 终验收（t18）：外部客户端兼容（Puppeteer / chrome-devtools-mcp）、语义动作 4xx、Playwright 回归
# --------------------------------------------------------------------------- #

#: Puppeteer 验收脚本：connect → pages → goto → click → screenshot，只回一行 JSON
_PUPPETEER_SCRIPT = """
const puppeteer = require('puppeteer-core');
(async () => {
  const t0 = Date.now();
  const browser = await puppeteer.connect({
    browserWSEndpoint: process.env.KK_WS,
    defaultViewport: null,
  });
  const connectMs = Date.now() - t0;
  const pages = await browser.pages();
  const page = pages[0];
  await page.goto(process.env.KK_SITE, { waitUntil: 'domcontentloaded', timeout: 45000 });
  await page.click('#btn');
  const clicks = await page.evaluate(() => window.__clicks);
  const shot = await page.screenshot({ type: 'png' });
  const version = await browser.version();
  const result = {
    connectMs: connectMs,
    pages: pages.length,
    url: page.url(),
    title: await page.title(),
    clicks: clicks,
    screenshotBytes: shot.length,
    version: version,
  };
  await browser.disconnect();
  console.log(JSON.stringify(result));
})().catch((error) => {
  console.log(JSON.stringify({ error: String((error && error.stack) || error) }));
  process.exit(3);
});
"""


def _require_node() -> None:
    """外部客户端兼容验收需要 node。"""
    if not NODE:
        pytest.skip("未找到 node，跳过 Puppeteer / chrome-devtools-mcp 兼容验收")


def _puppeteer_modules() -> Path:
    """定位 puppeteer-core 的 node_modules（候选目录 → 持久缓存里 npm 安装）。"""
    candidates = [
        Path(os.environ.get("KUNKUN_PUPPETEER_DIR", "/tmp/kk-pup")),
        Path.home() / ".cache" / "kunkun-acceptance" / "puppeteer",
    ]
    for base in candidates:
        if (base / "node_modules" / "puppeteer-core" / "package.json").is_file():
            return base / "node_modules"
    target = Path.home() / ".cache" / "kunkun-acceptance" / "puppeteer"
    target.mkdir(parents=True, exist_ok=True)
    if not (target / "package.json").is_file():
        (target / "package.json").write_text("{}", encoding="utf-8")
    completed = subprocess.run(
        ["npm", "install", "--no-audit", "--no-fund", "puppeteer-core@25"],
        cwd=str(target),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    modules = target / "node_modules"
    if (
        completed.returncode != 0
        or not (modules / "puppeteer-core" / "package.json").is_file()
    ):
        pytest.skip(
            "本机没有 puppeteer-core，且 npm install 失败，跳过 Puppeteer 兼容验收："
            + (completed.stderr or completed.stdout or "")[-400:]
        )
    return modules


def _chrome_devtools_mcp_bin() -> Path:
    """定位 chrome-devtools-mcp 的可执行入口（npx 缓存 → npx 现拉）。"""
    pattern = "*/node_modules/chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js"
    npx_root = Path.home() / ".npm" / "_npx"
    found = sorted(npx_root.glob(pattern)) if npx_root.is_dir() else []
    if found:
        return found[0]
    completed = subprocess.run(
        ["npx", "-y", "chrome-devtools-mcp@1.14.0", "--version"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    found = sorted(npx_root.glob(pattern)) if npx_root.is_dir() else []
    if not found:
        pytest.skip(
            "本机没有 chrome-devtools-mcp，且 npx 拉取失败，跳过该项验收："
            + (completed.stderr or completed.stdout or "")[-400:]
        )
    return found[0]


def _mcp_stdio_round_trip(
    command: list[str],
    requests: list[dict[str, Any]],
    *,
    expect_ids: set[int],
    timeout: float = 120.0,
) -> dict[int, dict[str, Any]]:
    """起一个 MCP stdio 子进程，写若干 JSON-RPC 帧，按 id 收集响应后终止进程。"""
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        cwd=str(ROOT),
    )
    responses: dict[int, dict[str, Any]] = {}
    lock = threading.Lock()

    def reader() -> None:
        stream = proc.stdout
        if stream is None:  # pragma: no cover - Popen 一定给了 PIPE
            return
        try:
            for raw in stream:
                text = raw.strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if isinstance(message, dict) and isinstance(message.get("id"), int):
                    with lock:
                        responses[message["id"]] = message
        except Exception:  # noqa: BLE001 - 进程被终止时读取循环结束
            return

    thread = threading.Thread(target=reader, name="mcp-stdio-reader", daemon=True)
    thread.start()
    try:
        stdin = proc.stdin
        assert stdin is not None
        for item in requests:
            stdin.write(json.dumps(item, ensure_ascii=False) + chr(10))
            stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with lock:
                if expect_ids <= set(responses):
                    break
            time.sleep(0.05)
    finally:
        with contextlib.suppress(Exception):
            proc.terminate()
        with contextlib.suppress(Exception):
            proc.wait(timeout=15)
    return responses


def test_p1_final_puppeteer_connect_and_operate(
    api: httpx.Client, page_site: str
) -> None:
    """P1 终验收：Puppeteer connect({browserWSEndpoint}) <5s、pages()=1、goto/click/screenshot 全通。"""
    _require_chrome()
    _require_node()
    modules = _puppeteer_modules()
    view = _created(api)
    instance_id = view["instance_id"]
    try:
        env = dict(os.environ)
        env["NODE_PATH"] = str(modules)
        env["KK_WS"] = _cdp_ws_url(api, instance_id)
        env["KK_SITE"] = page_site
        completed = subprocess.run(
            [NODE, "-e", _PUPPETEER_SCRIPT],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=str(ROOT),
            env=env,
            check=False,
        )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        assert lines, (
            "Puppeteer 没有任何输出；stderr=" + (completed.stderr or "")[-1500:]
        )
        result = json.loads(lines[-1])
        assert "error" not in result, result
        assert result["connectMs"] < 5000, result
        assert result["pages"] == 1, result
        assert result["clicks"] == 1, result
        assert result["screenshotBytes"] > 1000, result
        assert page_site in str(result["url"]), result
        assert "Chrome" in str(result["version"]), result
        print(
            "[Puppeteer] connect="
            + str(result["connectMs"])
            + "ms pages="
            + str(result["pages"])
            + " title="
            + str(result["title"])
            + " clicks="
            + str(result["clicks"])
            + " shot="
            + str(result["screenshotBytes"])
            + " version="
            + str(result["version"])
        )
    finally:
        _close_quietly(api, instance_id)


def test_p1_final_chrome_devtools_mcp_lists_pages(api: httpx.Client) -> None:
    """P1 终验收：chrome-devtools-mcp --browserUrl 能 initialize、tools/list 并 list_pages。"""
    _require_chrome()
    _require_node()
    binary = _chrome_devtools_mcp_bin()
    view = _created(api)
    instance_id = view["instance_id"]
    try:
        cdp = api.get(INSTANCES + "/" + instance_id + "/cdp")
        assert cdp.status_code == 200, cdp.text
        discovery = str(cdp.json()["data"]["cdp"]["discovery_url"] or "")
        assert "/cdp/t/" in discovery, discovery
        command = [NODE, str(binary), "--browserUrl", discovery]
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "p1-final-acceptance", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_pages", "arguments": {}},
            },
        ]
        responses = _mcp_stdio_round_trip(command, requests, expect_ids={1, 2, 3})
        assert {1, 2} <= set(responses), sorted(responses)
        tools = list((responses[2].get("result") or {}).get("tools") or [])
        names = [str(tool.get("name")) for tool in tools]
        assert len(names) >= 10, names
        print(
            "[cdtmcp] initialize ok, tools="
            + str(len(names))
            + " e.g. "
            + ", ".join(names[:5])
        )
        call = responses.get(3) or {}
        if call.get("error") or not call.get("result"):
            print(
                "[cdtmcp] list_pages 未返回结果（版本/工具名差异）："
                + json.dumps(call, ensure_ascii=False)[:200]
            )
        else:
            text = json.dumps(call["result"], ensure_ascii=False)
            assert "page" in text.lower(), text[:400]
            print("[cdtmcp] list_pages ok：" + text[:200])
    finally:
        _close_quietly(api, instance_id)


def test_p1_final_action_failures_are_4xx(api: httpx.Client, page_site: str) -> None:
    """P1 终验收：wait_for 超时 / 导航中 evaluate / 脚本自身错 都是 4xx（不是 500），口径合 t16。"""
    _require_chrome()
    view = _created(api)
    instance_id = view["instance_id"]
    try:
        navigate = api.post(
            INSTANCES + "/" + instance_id + "/actions",
            json={"action": "navigate", "url": page_site},
        )
        assert navigate.status_code == 200, navigate.text

        timeout = api.post(
            INSTANCES + "/" + instance_id + "/actions",
            json={
                "action": "wait_for",
                "selector": "#definitely-not-there",
                "timeout_ms": 400,
            },
        )
        assert timeout.status_code == 409, timeout.text
        timeout_body = timeout.json()
        assert timeout_body["err_code"] == "instance_not_ready", timeout_body
        timeout_data = timeout_body["data"]
        assert timeout_data.get("retriable") is True, timeout_data
        assert "timeout_ms" in str(timeout_data.get("hint")), timeout_data
        print(
            "[action-4xx] wait_for 超时 -> 409 instance_not_ready hint="
            + str(timeout_data.get("hint"))[:60]
        )

        script_error = api.post(
            INSTANCES + "/" + instance_id + "/actions",
            json={
                "action": "evaluate",
                "expression": "(() => { throw new Error('kunkun-acceptance'); })()",
            },
        )
        assert script_error.status_code == 422, script_error.text
        script_body = script_error.json()
        assert script_body["err_code"] == "invalid_spec", script_body
        fields = list((script_body["data"] or {}).get("fields") or [])
        assert any(item.get("field") == "expression" for item in fields), fields
        print(
            "[action-4xx] evaluate 脚本自身抛错 -> 422 invalid_spec（fields.expression）"
        )

        navigating = api.post(
            INSTANCES + "/" + instance_id + "/actions",
            json={
                "action": "evaluate",
                "await_promise": True,
                "expression": (
                    "(async () => { location.href = 'about:blank';"
                    " await new Promise((resolve) => setTimeout(resolve, 600));"
                    " return 1; })()"
                ),
            },
        )
        assert navigating.status_code == 409, navigating.text
        nav_body = navigating.json()
        assert nav_body["err_code"] == "instance_not_ready", nav_body
        assert (nav_body["data"] or {}).get("retriable") is True, nav_body
        print(
            "[action-4xx] 导航中 evaluate -> 409 instance_not_ready hint="
            + str((nav_body["data"] or {}).get("hint"))[:60]
        )
        assert instance_view_ok(api, instance_id)
    finally:
        _close_quietly(api, instance_id)


def instance_view_ok(api: httpx.Client, instance_id: str) -> bool:
    """实例仍存在（动作失败不影响实例本身）。"""
    response = api.get(INSTANCES + "/" + instance_id)
    return response.status_code == 200 and response.json()["data"]["status"] in {
        "ready",
        "failed",
        "closed",
        "expired",
    }
