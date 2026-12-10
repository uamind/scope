"""WebUI 静态托管、登录门与 hash 路由验收测试（T4）。

覆盖验收口径：

1. GET /ui/ 返回 200 且是 index.html，/ui/js/api.js 与 /ui/tokens.css 等静态资源 200；
2. 挂载 /ui 之后 /api/v1/version 与 /healthz 行为不变（互不遮蔽）；
3. /ui 响应带同源 CSP（default-src 'self'，无 unsafe-inline）；
4. 未登录显示登录门，输入合法 token 进 #/run，刷新保持登录；
5. 6 个 hash 页面互切不整页刷新，未知路由回退 #/run；
6. fetch 封装对 401/403/422/429 给出中文可行动提示，401 自动清 token 回登录门。

浏览器用系统 Chrome（channel="chrome"）：机器没装就 pytest.skip 并写明原因。
"""

from __future__ import annotations

import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.config import APISettings
from api_service.main import UI_WEB_DIR, create_app

#: 信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}

#: 裸色值（#rgb/#rrggbb/#rrggbbaa）：WebUI 只允许 tokens.css 变量，HTML 里不该出现
BARE_HEX_PATTERN = re.compile(r"#[0-9a-fA-F]{3,8}\b")

#: 页面里调用真实 api.js 的探针脚本：统一把 ApiError 序列化回 Python 断言
PROBE_REQUEST = """
async ([path, options]) => {
  const api = await import('/ui/js/api.js');
  try {
    await api.request(path, options);
    return null;
  } catch (error) {
    return {
      status: error.status,
      errCode: error.errCode,
      hint: error.hint,
      message: error.message,
      retryAfter: error.retryAfter,
    };
  }
}
"""

#: 把已吊销 token 写进 localStorage 后请求受保护端点：验证 401 自动回登录门
PROBE_REVOKED = """
async (revokedToken) => {
  const api = await import('/ui/js/api.js');
  api.setToken(revokedToken);
  try {
    await api.request('/capabilities');
    return { status: 0, cleared: false };
  } catch (error) {
    return {
      status: error.status,
      errCode: error.errCode,
      hint: error.hint,
      cleared: api.getToken() === '',
    };
  }
}
"""


class _NoopSupervisor:
    """不启子进程的调度器替身：静态资源/版本/capabilities 都不碰任务执行。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings
        self.started = False

    async def start(self) -> None:
        """模拟调度器启动（建表已在 lifespan 里做过，这里只置位）。"""
        self.started = True

    async def stop(self) -> None:
        """模拟调度器停止。"""
        self.started = False


class _DenyLimiter:
    """把限流判定钉死为「令牌耗尽」，用于验证 429 的中文提示（Retry-After=7）。"""

    enabled = True
    limit_per_window = 1
    window_seconds = 60

    def check(self, key: str) -> float:
        """任何 key 都返回建议重试秒数（服务端据此产出 429 + Retry-After）。"""
        return 7.0


def make_settings(tmp_path: Path) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


def free_port() -> int:
    """向内核要一个空闲端口（给真实 uvicorn 用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def settings(tmp_path: Path) -> APISettings:
    """每个用例独立的数据目录。"""
    return make_settings(tmp_path)


@pytest.fixture
def client(settings: APISettings) -> Iterator[TestClient]:
    """进入 lifespan 的 TestClient（静态托管不需要真实调度器）。"""
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        storage.close_connections()


# --------------------------------------------------------------------------- #
# 1. 静态托管：/ui/ 与静态资源
# --------------------------------------------------------------------------- #


def test_ui_web_dir_resolves_to_source_tree() -> None:
    """资源目录解析到 ui_web/，骨架文件齐全（打包态由 RESOURCE_PATH 命中同一份）。"""
    assert (UI_WEB_DIR / "index.html").is_file()
    assert (UI_WEB_DIR / "tokens.css").is_file()
    assert (UI_WEB_DIR / "js" / "api.js").is_file()
    assert (UI_WEB_DIR / "js" / "router.js").is_file()


def test_ui_index_served(client: TestClient) -> None:
    """GET /ui/ 返回 200 text/html，且就是带登录门与 7 项导航的 index.html。"""
    response = client.get("/ui/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert 'id="loginGate"' in body
    assert '<script type="module" src="js/router.js"></script>' in body
    # 左侧导航 7 项：6 个 hash 页面（run/tasks/instances/devices/proxies/settings）+ API 文档外链
    assert body.count('nav-item"') == 7
    for route in ("run", "tasks", "instances", "devices", "proxies", "settings"):
        assert 'data-route="' + route + '"' in body
    # 颜色/字号只走 tokens.css 与 app.css 变量，HTML 里不允许裸 hex
    assert BARE_HEX_PATTERN.search(body) is None


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/ui/js/api.js", "javascript"),
        ("/ui/js/router.js", "javascript"),
        ("/ui/tokens.css", "text/css"),
        ("/ui/index.html", "text/html"),
    ],
)
def test_ui_static_assets(client: TestClient, path: str, content_type: str) -> None:
    """静态资源直接可下载（浏览器按 ES Module / CSS 加载，无需任何构建步骤）。"""
    response = client.get(path)
    assert response.status_code == 200
    assert content_type in response.headers["content-type"]
    assert response.content


# --------------------------------------------------------------------------- #
# 2. 与既有 API 互不遮蔽
# --------------------------------------------------------------------------- #


def test_existing_api_and_healthz_unaffected(client: TestClient) -> None:
    """挂载 /ui 后 /api/v1 与 /healthz 行为不变，404 也各自独立。"""
    version = client.get("/api/v1/version")
    assert version.status_code == 200
    body = version.json()
    assert set(body) >= ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["data"]["api_prefix"] == "/api/v1"

    health = client.get("/healthz")
    assert health.status_code in (200, 503)
    assert set(health.json()) >= ENVELOPE_KEYS

    assert client.get("/api/v1/nope").status_code == 404
    assert client.get("/ui/nope.js").status_code == 404


def test_ui_without_trailing_slash_redirects(client: TestClient) -> None:
    """GET /ui（无尾斜杠）307 到 /ui/：用户在地址栏手输 /ui 也能进控制台。"""
    response = client.get("/ui", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"].endswith("/ui/")


def test_ui_security_headers(client: TestClient) -> None:
    """/ui 响应带同源 CSP 与 nosniff，且禁用中间缓存（升级后不跑旧骨架）。"""
    response = client.get("/ui/")
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-cache"
    # API 响应不受 WebUI CSP 影响
    assert "content-security-policy" not in client.get("/api/v1/version").headers


# --------------------------------------------------------------------------- #
# 3. 浏览器冒烟：登录门 / 导航 / hash 路由 / 错误提示
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def live_server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, APISettings, Any]]:
    """起一个真实 uvicorn（随机端口 + 临时数据目录），让浏览器跑同源 WebUI。"""
    import uvicorn

    settings = make_settings(tmp_path_factory.mktemp("ui-web"))
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    port = free_port()
    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="kunkun-ui-smoke", daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:" + str(port)
    deadline = time.monotonic() + 20.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get(base_url + "/ui/", timeout=0.5).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    if not ready:
        server.should_exit = True
        thread.join(timeout=10)
        pytest.fail("uvicorn 20s 内未就绪：" + base_url + "/ui/")
    try:
        yield base_url, settings, application
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        storage.close_connections()


@pytest.fixture(scope="module")
def chrome(live_server: tuple[str, APISettings, Any]):
    """系统 Chrome（channel=chrome）一个 module 一个浏览器；没装就 skip 并写明原因。"""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失时的显式跳过
        pytest.skip("未安装 playwright（" + str(exc) + "），跳过 WebUI 浏览器冒烟")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # noqa: BLE001 - 系统 Chrome 缺失/不可启动都按跳过处理
            pytest.skip("未安装系统 Chrome（channel=chrome），跳过 WebUI 冒烟：" + str(exc))
        try:
            yield browser
        finally:
            browser.close()


def _login(page: Any, token: str) -> None:
    """在登录门里填 token 并提交，等到外壳接管。"""
    page.fill("#loginToken", token)
    page.click("#loginSubmit")
    page.wait_for_function("() => globalThis.__kunkunRouter && globalThis.__kunkunRouter.loggedIn()")


def test_webui_login_gate_nav_and_hash_routes(chrome, live_server) -> None:
    """未登录显示登录门；合法 token 进 #/run 且刷新保持；6 页互切不整页刷新。"""
    base_url, settings, _application = live_server
    token = settings.token_file.read_text(encoding="utf-8").strip()
    page = chrome.new_page(viewport={"width": 1440, "height": 900})
    page_errors: list[str] = []
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    try:
        page.goto(base_url + "/ui/", wait_until="load")
        assert page.locator("#loginGate").is_visible()
        assert page.locator("#appShell").evaluate("el => el.hidden") is True

        # 左侧导航 7 项：6 个 hash 页面 + 1 个 API 文档外链
        assert page.locator(".app-rail .nav-item").count() == 7
        assert page.locator(".app-rail .nav-item[data-route]").count() == 6

        _login(page, token)
        assert page.evaluate("() => location.hash") == "#/run"
        assert page.locator("#appShell").evaluate("el => el.hidden") is False
        assert page.locator("#loginGate").evaluate("el => el.hidden") is True
        # token 只进 localStorage，不进 URL
        assert page.evaluate("() => window.localStorage.getItem('kunkun.api.token')") == token
        assert token not in page.url

        # 刷新保持登录（token 已验证，无需重输）
        page.reload(wait_until="load")
        page.wait_for_function("() => globalThis.__kunkunRouter && globalThis.__kunkunRouter.loggedIn()")
        assert page.evaluate("() => location.hash") == "#/run"
        assert page.locator("#appShell").evaluate("el => el.hidden") is False

        # 6 个页面互切：window 上的标记存活 == 没有整页刷新
        page.evaluate("() => { globalThis.__uiSmokeMarker = 'kept'; }")
        for route in ("tasks", "instances", "devices", "proxies", "settings", "run"):
            page.click('.app-rail .nav-item[data-route="' + route + '"]')
            # hash 先变、hashchange 回调后跑：等主区域真正切到该路由再断言
            page.wait_for_function(
                "(name) => location.hash === '#/' + name"
                " && document.querySelector('#viewRoot').dataset.route === name",
                arg=route,
            )
            assert page.evaluate("() => globalThis.__uiSmokeMarker") == "kept"
            assert page.evaluate("() => document.querySelector('#viewRoot').dataset.route") == route
            # 视图随任务逐个接入：未落地时是 .empty 占位，落地后是视图根节点；
            # 这里只断言「主区域渲染了内容，不白屏、不抛错」，避免新增视图就要改本用例
            assert page.locator("#viewRoot > *").count() >= 1

        # 未知路由回退 #/run，同样不整页刷新
        page.evaluate("() => { location.hash = '#/no-such-page'; }")
        page.wait_for_function("() => location.hash === '#/run'")
        assert page.evaluate("() => globalThis.__uiSmokeMarker") == "kept"
        assert page.evaluate("() => globalThis.__kunkunRouter.current()") == "run"

        # 退出登录：清 token 回登录门（token 不残留）
        page.click("#logoutButton")
        assert page.locator("#loginGate").is_visible()
        assert page.evaluate("() => window.localStorage.getItem('kunkun.api.token')") is None

        assert page_errors == []
    finally:
        page.close()


def test_fetch_wrapper_error_hints(chrome, live_server) -> None:
    """api.js 对 401/403/422/429 给中文可行动提示；401 自动清 token 回登录门。"""
    base_url, settings, application = live_server
    token = settings.token_file.read_text(encoding="utf-8").strip()
    admin_headers = {"Authorization": "Bearer " + token}
    page = chrome.new_page(viewport={"width": 1440, "height": 900})
    page_errors: list[str] = []
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    try:
        page.goto(base_url + "/ui/", wait_until="load")
        _login(page, token)

        # 401：无效 token（显式传入，不改动已保存 token，也不弹登录门）
        unauthorized = page.evaluate(
            PROBE_REQUEST, ["/capabilities", {"token": "kk_not_a_real_token"}]
        )
        assert unauthorized["status"] == 401
        assert unauthorized["errCode"] == "unauthorized"
        assert "登录门" in unauthorized["hint"]
        assert page.locator("#loginGate").evaluate("el => el.hidden") is True

        # 403：签发一个只带 config:read 的 token，去打需要 tasks:read 的列表
        issued = httpx.post(
            base_url + "/api/v1/admin/tokens",
            headers=admin_headers,
            json={"label": "ui-smoke-readonly", "scopes": ["config:read"]},
            timeout=10.0,
        )
        assert issued.status_code == 201, issued.text
        created = issued.json()["data"]
        readonly_token = created["token"]
        forbidden = page.evaluate(
            PROBE_REQUEST, ["/tasks", {"token": readonly_token, "query": {"limit": 1}}]
        )
        assert forbidden["status"] == 403
        assert forbidden["errCode"] == "forbidden_scope"
        assert "scope" in forbidden["hint"]

        # 422：写请求参数不合法（空 body 打 /tasks/preview）
        invalid = page.evaluate(
            PROBE_REQUEST, ["/tasks/preview", {"method": "POST", "body": {}, "token": token}]
        )
        assert invalid["status"] == 422
        assert invalid["errCode"] == "invalid_spec"
        assert "校验" in invalid["hint"]

        # 429：限流判定钉死为拒绝（Retry-After=7），提示里要说清等多久
        original_limiter = application.state.rate_limiter
        application.state.rate_limiter = _DenyLimiter()
        try:
            limited = page.evaluate(PROBE_REQUEST, ["/capabilities", {"token": token}])
        finally:
            application.state.rate_limiter = original_limiter
        assert limited["status"] == 429
        assert limited["errCode"] == "rate_limited"
        assert "频繁" in limited["hint"]
        assert limited["retryAfter"] == 7

        # 真 401：吊销 token 后，用「已保存的 token」请求 -> 清 localStorage + 回登录门
        revoked = httpx.delete(
            base_url + "/api/v1/admin/tokens/" + str(created["token_id"]),
            headers=admin_headers,
            timeout=10.0,
        )
        assert revoked.status_code == 200, revoked.text
        expired = page.evaluate(PROBE_REVOKED, readonly_token)
        assert expired["status"] == 401
        assert expired["errCode"] == "unauthorized"
        assert expired["cleared"] is True
        page.wait_for_function("() => document.getElementById('loginGate').hidden === false")
        assert page.locator("#appShell").evaluate("el => el.hidden") is True
        assert page.evaluate("() => window.localStorage.getItem('kunkun.api.token')") is None

        # 重新登录仍然可用（回登录门不是死胡同）
        _login(page, token)
        assert page.locator("#appShell").evaluate("el => el.hidden") is False
        assert page.evaluate("() => location.hash") == "#/run"

        assert page_errors == []
    finally:
        page.close()
