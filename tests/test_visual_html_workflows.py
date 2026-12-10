import asyncio
import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from libs import auto_reply
from libs.auto_reply import AutoReplyConfig, AutoReplyStatus
from libs.browser_paths import resolve_chrome_path

ROOT = Path(__file__).resolve().parents[1]
CHAT_HTML = ROOT / "tests" / "fixtures" / "auto_reply_chat.html"


async def _open_fixture_page(html_path: Path):
    chrome_path = resolve_chrome_path()
    if not chrome_path:
        pytest.skip("未找到可用于 Playwright 的 Chrome/Chromium")
    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(
        headless=True,
        executable_path=chrome_path,
    )
    context = await browser.new_context(
        viewport={"width": 436, "height": 930},
        is_mobile=True,
        has_touch=True,
    )
    page = await context.new_page()
    await page.goto(html_path.as_uri(), wait_until="networkidle")
    return playwright, browser, context, page


async def _close_browser(playwright, browser):
    await browser.close()
    await playwright.stop()


class _LegacyAutoReplyPage:
    """过渡适配：让真实 Playwright Page 同时满足浏览器驱动契约的点击成员。

    libs/auto_reply.py 不在本次 Playwright→nodriver 迁移范围（计划书 §2.1），
    仍直接使用 Playwright 的 keyboard / locator；但 captcha_solver 共享的点击
    helper 已改走契约 touch_tap / mouse_move / mouse_click。本适配器只补这三个
    成员，其余属性透传给真实 Page，测试行为与迁移前一致。
    """

    def __init__(self, page):
        self._page = page

    def __getattr__(self, name):
        return getattr(self._page, name)

    async def touch_tap(self, x, y):
        await self._page.touchscreen.tap(x, y)

    async def mouse_move(self, x, y, steps=1):
        await self._page.mouse.move(x, y, steps=steps)

    async def mouse_click(self, x, y, **_kwargs):
        await self._page.mouse.click(x, y)


def test_local_chat_html_is_replied_by_automatic_reply_pipeline(monkeypatch):
    async def scenario():
        playwright, browser, _context, page = await _open_fixture_page(CHAT_HTML)
        try:
            prompts = []
            points = await page.evaluate(
                """() => {
                    const center = (selector) => {
                        const rect = document.querySelector(selector).getBoundingClientRect();
                        return {x: Math.round(rect.x + rect.width / 2), y: Math.round(rect.y + rect.height / 2)};
                    };
                    return {input: center('#replyInput'), submit: center('#sendButton')};
                }"""
            )

            def fake_vision(image_bytes, prompt, config, system_prompt=None):
                assert image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                prompts.append(prompt)
                return (
                    '{"action":"reply","confidence":0.98,"reply_text":"价格是99，今天可以发货。",'
                    f'"input_point":{{"x":{points["input"]["x"]},"y":{points["input"]["y"]}}},'
                    f'"submit_point":{{"x":{points["submit"]["x"]},"y":{points["submit"]["y"]}}},'
                    '"click_points":[],"reason":"看到聊天问题和回复输入框"}'
                )

            monkeypatch.setattr(auto_reply, "_call_claude_vision", fake_vision)
            config = AutoReplyConfig.from_raw(
                enabled="1",
                default_reply="价格是99，今天可以发货。",
                tone_preset="default",
            )

            result = await auto_reply.async_run_auto_reply(
                _LegacyAutoReplyPage(page), config
            )
            sent = await page.evaluate("document.body.dataset.replySent")
            input_value = await page.evaluate(
                "document.querySelector('#replyInput').value"
            )

            assert result.status == AutoReplyStatus.SENT
            assert result.reply == "价格是99，今天可以发货。"
            assert sent == "价格是99，今天可以发货。"
            assert input_value == "价格是99，今天可以发货。"
            assert prompts and "页面上下文文字" in prompts[0]
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


# ===========================================================================
# T11 · WebUI 设置页「浏览器」卡片（计划书 §6.5）
#
# 三个必覆盖点：
# 1. 卡片真的把「引擎 / 来源 / 版本 / 状态 + 告警」渲染出来（告警不是纯就绪）；
# 2. 无 admin token 时安装/探针置灰并给 tooltip（指定路径/打开目录是桌面端专有）；
# 3. 安装进度走 SSE（browser.install.* 独立命名空间），成功后自动重新检测。
#
# 这里不起真 api_service：用 stdlib 静态服务器托管 ui_web/，再用 add_init_script
# 把 fetch 换成按 URL 路由的假实现。断言全部落在真实 Chromium 渲染出的 DOM 上。
# ===========================================================================

WEB_ROOT = ROOT / "ui_web"


class _QuietStaticHandler(SimpleHTTPRequestHandler):
    """只服务 ui_web/ 的静态文件；日志静音，避免 pytest 输出被请求行刷屏。"""

    # Python 3.12 的 mimetypes 在部分系统上把 .js 认成 text/plain，显式钉住 ES Module 类型。
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".css": "text/css",
        ".html": "text/html",
    }

    def log_message(self, *args):  # noqa: D401 - 覆盖 stdlib 的日志钩子
        return


@pytest.fixture()
def web_ui_server():
    """把 ui_web/ 起在一个随机端口的本地静态服务器上（ES Module 不能用 file://）。"""
    handler = partial(_QuietStaticHandler, directory=str(WEB_ROOT))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def _launch_webui_page():
    """起一个真实 Chromium（headless），返回 (playwright, browser, context, page)。"""
    chrome_path = resolve_chrome_path()
    if not chrome_path:
        pytest.skip("未找到可用于 Playwright 的 Chrome/Chromium")
    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(
        headless=True,
        executable_path=chrome_path,
    )
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    return playwright, browser, context, page


def _candidate_view(**overrides):
    base = {
        "engine": "chromium",
        "source": "system",
        "path": "<redacted-path>",
        "channel": "stable",
        "version": "145.0.7632.46",
        "arch": "arm64",
        "ok": True,
        "reason": "ok",
        "warnings": [],
        "detail": None,
    }
    base.update(overrides)
    return base


def _engine_view(engine, *, selected=None, available=True, explanation="", installs=(), candidates=()):
    return {
        "engine": engine,
        "available": available,
        "selected": selected,
        "reason": "" if selected else "no_candidate",
        "explanation": explanation,
        "candidates": list(candidates),
        "installs": list(installs),
        "lock_versions": [],
        "warnings": [],
    }


def _browsers_payload(engines, *, available=True, masked=True, lock=None, warnings=()):
    return {
        "checked_at": "2026-11-27T09:00:00+08:00",
        "host": {"platform": "darwin", "arch": "arm64"},
        "paths_masked": masked,
        "available": available,
        "selected": {},
        "engines": list(engines),
        "lock": lock
        or {
            "found": True,
            "path": "<redacted-path>",
            "origin": "source",
            "platform": "darwin",
            "arch": "arm64",
            "versions": {"chromium": ["145.0.7632.46"], "firefox": ["146.0.1"]},
            "note": None,
        },
        "manifest": {
            "schema_version": 1,
            "updated_at": "2026-11-27T08:00:00+08:00",
            "installs": 1,
            "corrupt": False,
        },
        "warnings": list(warnings),
    }


def _webui_stub_script(*, scopes, browsers, install_accepted=None, sse_frames=(), verify=None):
    """构造 add_init_script：预置 token + 按 URL 路由的 fetch 假实现。"""

    def envelope(data):
        return {"code": 0, "message": "", "data": data, "request_id": "req-test"}

    routes = [
        {
            "match": "/api/v1/capabilities",
            "body": envelope(
                {
                    "app_version": "2.9.0",
                    "package_version": "2.9.0",
                    "api_version": "v1",
                    "scopes": list(scopes),
                    "scan_modes": ["wechat", "browser"],
                    "browser_engines": ["chromium", "firefox"],
                    "limits": {},
                    "feature_flags": {"tasks": True, "events_sse": True},
                }
            ),
        },
        {
            "match": "/api/v1/config",
            "body": envelope(
                {
                    "settings": {},
                    "settings_source": "setting.ini",
                    "settings_available": True,
                    "withheld_keys": [],
                    "warnings": [],
                    "service": {},
                }
            ),
        },
        {"match": "/api/v1/tools.json", "body": envelope({"tools": []})},
        {
            "match": "/healthz",
            "body": envelope(
                {
                    "ready": True,
                    "app_version": "2.9.0",
                    "api_version": "v1",
                    "queue_depth": 0,
                    "running_tasks": 0,
                }
            ),
        },
        {
            "match": "/api/v1/browsers/install",
            "method": "POST",
            "status": 202,
            "body": envelope(install_accepted or {}),
        },
        {"match": "/api/v1/browsers/verify", "method": "POST", "body": envelope(verify or {})},
        {"match": "/browsers/install/", "method": "GET", "sse": True, "frames": list(sse_frames)},
        {"match": "/api/v1/browsers", "body": envelope(browsers)},
    ]

    template = """
(() => {
  const TOKEN = 'kk_webui_test_token';
  try { window.localStorage.setItem('kunkun.api.token', TOKEN); } catch (error) {}
  const routes = __ROUTES__;
  const calls = [];
  window.__webuiCalls = calls;
  window.fetch = async function (input, init) {
    const url = String(input && input.url ? input.url : input);
    const method = String((init && init.method) || 'GET').toUpperCase();
    const headers = (init && init.headers) || {};
    calls.push({ url: url, method: method, headers: headers });
    const route = routes.find(function (item) {
      return (!item.method || item.method === method) && url.indexOf(item.match) >= 0;
    });
    if (!route) {
      return new Response(JSON.stringify({ code: 404, message: 'no stub: ' + url }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (route.sse) {
      const frames = route.frames || [];
      const stream = new ReadableStream({
        start(controller) {
          const encoder = new TextEncoder();
          frames.forEach(function (frame) { controller.enqueue(encoder.encode(frame)); });
          controller.close();
        },
      });
      return new Response(stream, {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' },
      });
    }
    return new Response(JSON.stringify(route.body || {}), {
      status: route.status || 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
})();
"""
    return template.replace("__ROUTES__", json.dumps(routes, ensure_ascii=False))


def _sse_frame(event, payload):
    return "event: " + event + "\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def test_webui_browser_card_renders_candidates_and_scope_gating(web_ui_server):
    """§6.5：卡片渲染引擎/来源/版本/状态 + 告警；read-only token 下 admin 按钮置灰。"""

    async def scenario():
        playwright, browser, _context, page = await _launch_webui_page()
        try:
            firefox = _candidate_view(
                engine="firefox",
                source="managed",
                version="146.0.1",
                warnings=["quarantined"],
            )
            payload = _browsers_payload(
                [
                    _engine_view(
                        "chromium",
                        selected=_candidate_view(),
                        candidates=[_candidate_view()],
                    ),
                    _engine_view(
                        "firefox",
                        selected=firefox,
                        candidates=[firefox],
                        installs=[
                            {
                                "version": "146.0.1",
                                "status": "ok",
                                "browser_version": "146.0.1",
                                "size_bytes": 1024,
                                "installed_at": "2026-11-27T08:00:00+08:00",
                                "verified_at": "2026-11-27T08:30:00+08:00",
                                "leases": 0,
                                "path": "<redacted-path>",
                            }
                        ],
                    ),
                ]
            )
            await page.add_init_script(
                _webui_stub_script(scopes=["read"], browsers=payload)
            )
            await page.goto(web_ui_server + "/index.html#/settings")
            await page.wait_for_selector('[data-testid="browser-rows"] tr')

            rows = await page.eval_on_selector_all(
                '[data-testid="browser-rows"] tr', "els => els.map((el) => el.innerText)"
            )
            text = "\n".join(rows)
            assert "Chrome / Chromium" in text
            assert "145.0.7632.46" in text
            assert "托管" in text and "146.0.1" in text
            # 隔离位告警必须显示成「警告 + 右键打开一次」，不能只显示「就绪」
            assert "警告" in text
            assert "带隔离位" in text and "右键打开一次" in text

            assert await page.inner_text('[data-testid="browser-host"]') == "darwin/arm64"
            assert await page.inner_text('[data-testid="browser-summary"]') == "可用 · 1 条告警"
            assert "版本矩阵" in await page.inner_text('[data-testid="browser-lock"]')
            assert "146.0.1" in await page.inner_text('[data-testid="browser-lock"]')

            install_button = page.locator('[data-testid="browser-install"]')
            verify_button = page.locator('[data-testid="browser-verify"]')
            assert await install_button.is_disabled() is True
            assert "admin" in (await install_button.get_attribute("title") or "")
            assert await verify_button.is_disabled() is True
            assert "admin" in (await verify_button.get_attribute("title") or "")
            # 重新检测只读，仍可用
            assert await page.locator('[data-testid="browser-reload"]').is_disabled() is False
            # 指定路径 / 打开目录：桌面端专有，置灰并说明去处
            for testid in ("browser-path", "browser-dir"):
                button = page.locator('[data-testid="' + testid + '"]')
                assert await button.is_disabled() is True
                assert "桌面端" in (await button.get_attribute("title") or "")
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_webui_browser_install_streams_sse_progress_and_refreshes(web_ui_server):
    """§6.5：安装 = POST 受理 + SSE 订阅（独立命名空间），终态后自动重新检测。"""

    async def scenario():
        playwright, browser, _context, page = await _launch_webui_page()
        try:
            # 只有 chromium 缺失 → 卡片默认把安装引擎切到 chromium
            payload = _browsers_payload(
                [
                    _engine_view(
                        "chromium",
                        selected=None,
                        available=False,
                        explanation="未发现 Chrome / Chromium：已检查自定义路径、托管安装、系统安装目录、PATH",
                        candidates=[
                            _candidate_view(ok=False, reason="bad_magic", detail="空文件（0 字节）")
                        ],
                    ),
                    _engine_view("firefox", selected=_candidate_view(engine="firefox", source="managed", version="146.0.1")),
                ],
                available=True,
            )
            frames = [
                _sse_frame(
                    "browser.install.progress",
                    {
                        "job_id": "bjob_test",
                        "engine": "chromium",
                        "state": "downloading",
                        "terminal": False,
                        "ok": False,
                        "progress": 0.5,
                        "bytes_done": 50 * 1024 * 1024,
                        "bytes_total": 100 * 1024 * 1024,
                        "message": "下载中",
                        "reason": "",
                        "err_code": None,
                    },
                ),
                _sse_frame(
                    "browser.install.succeeded",
                    {
                        "job_id": "bjob_test",
                        "engine": "chromium",
                        "state": "ready",
                        "terminal": True,
                        "ok": True,
                        "progress": 1.0,
                        "bytes_done": 100 * 1024 * 1024,
                        "bytes_total": 100 * 1024 * 1024,
                        "message": "已安装，跳过",
                        "reason": "",
                        "err_code": None,
                    },
                ),
            ]
            await page.add_init_script(
                _webui_stub_script(
                    scopes=["read", "admin"],
                    browsers=payload,
                    install_accepted={
                        "job_id": "bjob_test",
                        "engine": "chromium",
                        "source": "managed",
                        "version": None,
                        "state": "precheck",
                        "poll_url": "/api/v1/browsers/install/bjob_test",
                        "events_url": "/api/v1/browsers/install/bjob_test/events",
                        "created_at": "2026-11-27T09:00:00+08:00",
                    },
                    sse_frames=frames,
                )
            )
            await page.goto(web_ui_server + "/index.html#/settings")
            await page.wait_for_selector('[data-testid="browser-install"]:not([disabled])')

            assert await page.input_value('[data-testid="browser-engine"]') == "chromium"
            await page.click('[data-testid="browser-install"]')

            await page.wait_for_function(
                """() => {
                    const bar = document.querySelector('[data-testid="browser-progress-bar"]');
                    const state = document.querySelector('[data-testid="browser-install-state"]');
                    return Boolean(bar) && bar.style.width === '100%' && Boolean(state) &&
                        state.textContent === '就绪';
                }""",
                timeout=8000,
            )
            assert "100%" in await page.inner_text('[data-testid="browser-install-text"]')

            calls = await page.evaluate("window.__webuiCalls")
            install_post = [
                call
                for call in calls
                if call["method"] == "POST" and "/api/v1/browsers/install" in call["url"]
            ]
            assert install_post, "没有发出安装受理请求"
            assert install_post[0]["headers"].get("Authorization") == "Bearer kk_webui_test_token"
            body = install_post[0]["headers"].get("Content-Type")
            assert body is None or "application/json" in body

            event_calls = [
                call
                for call in calls
                if call["method"] == "GET" and "/browsers/install/bjob_test/events" in call["url"]
            ]
            assert event_calls, "没有订阅安装 SSE"
            assert event_calls[0]["headers"].get("Authorization") == "Bearer kk_webui_test_token"

            # 终态后自动重新检测：/api/v1/browsers 至少被读两次（初始 + 装完）
            status_calls = [
                call
                for call in calls
                if call["method"] == "GET" and call["url"].endswith("/api/v1/browsers")
            ]
            assert len(status_calls) >= 2
            assert "订阅已结束" in await page.inner_text('[data-testid="browser-install-mode"]')
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_webui_browser_card_explains_missing_kernel(web_ui_server):
    """§6.5：没有可用内核时给「为什么没有」+ 版本矩阵缺失提示，并保持安装按钮可用。"""

    async def scenario():
        playwright, browser, _context, page = await _launch_webui_page()
        try:
            broken = _candidate_view(ok=False, reason="bad_magic", detail="空文件（0 字节）")
            payload = _browsers_payload(
                [
                    _engine_view(
                        "chromium",
                        selected=None,
                        available=False,
                        explanation="候选全部被闸门拦下（1 条）：system stable 145.0.7632.46 <redacted-path>：bad_magic（空文件）",
                        candidates=[broken],
                    ),
                    _engine_view(
                        "firefox",
                        selected=None,
                        available=False,
                        explanation="未发现可驱动的 Firefox：只认应用托管的 Playwright 专用构建",
                    ),
                ],
                available=False,
                lock={
                    "found": False,
                    "path": "<redacted-path>",
                    "origin": "runtime",
                    "platform": "darwin",
                    "arch": "arm64",
                    "versions": {},
                    "note": "缺少版本矩阵表（browsers.lock.json）：可探测不可装",
                },
                warnings=["lock_missing"],
            )
            await page.add_init_script(
                _webui_stub_script(scopes=["read", "admin"], browsers=payload)
            )
            await page.goto(web_ui_server + "/index.html#/settings")
            await page.wait_for_selector('[data-testid="browser-rows"] tr')

            assert await page.inner_text('[data-testid="browser-summary"]') == "未找到可用内核"
            explanation = await page.inner_text('[data-testid="browser-explanation"]')
            assert "闸门" in explanation and "bad_magic" in explanation
            lock_text = await page.inner_text('[data-testid="browser-lock"]')
            assert "版本矩阵缺失" in lock_text
            assert "browsers.lock.json" in lock_text
            rows = await page.eval_on_selector_all(
                '[data-testid="browser-rows"] tr', "els => els.map((el) => el.innerText)"
            )
            assert all("未找到" in row for row in rows)
            # 有 admin 时安装按钮可用（缺内核正是需要安装的场景）
            assert await page.locator('[data-testid="browser-install"]').is_disabled() is False
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_webui_browser_install_failure_shows_reason_and_error_state(web_ui_server):
    """§6.5：SSE 失败帧要把 reason / err_code 显示出来，进度条转错误态。"""

    async def scenario():
        playwright, browser, _context, page = await _launch_webui_page()
        try:
            payload = _browsers_payload(
                [
                    _engine_view(
                        "chromium",
                        selected=None,
                        available=False,
                        explanation="未发现 Chrome / Chromium",
                    ),
                    _engine_view("firefox", selected=_candidate_view(engine="firefox", version="146.0.1")),
                ],
                available=True,
            )
            frames = [
                _sse_frame(
                    "browser.install.failed",
                    {
                        "job_id": "bjob_fail",
                        "engine": "chromium",
                        "state": "failed",
                        "terminal": True,
                        "ok": False,
                        "progress": 0.42,
                        "bytes_done": 42 * 1024 * 1024,
                        "bytes_total": 100 * 1024 * 1024,
                        "message": "下载校验失败",
                        "reason": "checksum_mismatch",
                        "err_code": "internal_error",
                    },
                )
            ]
            await page.add_init_script(
                _webui_stub_script(
                    scopes=["read", "admin"],
                    browsers=payload,
                    install_accepted={
                        "job_id": "bjob_fail",
                        "engine": "chromium",
                        "source": "managed",
                        "version": None,
                        "state": "precheck",
                        "poll_url": "/api/v1/browsers/install/bjob_fail",
                        "events_url": "/api/v1/browsers/install/bjob_fail/events",
                        "created_at": "2026-11-27T09:00:00+08:00",
                    },
                    sse_frames=frames,
                )
            )
            await page.goto(web_ui_server + "/index.html#/settings")
            await page.wait_for_selector('[data-testid="browser-install"]:not([disabled])')
            await page.click('[data-testid="browser-install"]')

            await page.wait_for_function(
                """() => {
                    const error = document.querySelector('[data-testid="browser-error"]');
                    return Boolean(error) && error.hidden === false &&
                        error.textContent.indexOf('checksum_mismatch') >= 0;
                }""",
                timeout=8000,
            )
            error_text = await page.inner_text('[data-testid="browser-error"]')
            assert "安装失败" in error_text
            assert "checksum_mismatch" in error_text
            assert "internal_error" in error_text
            track_class = await page.get_attribute(
                '[data-testid="browser-progress-bar"]', "class"
            )
            assert track_class is not None
            assert "progress--err" in await page.eval_on_selector(
                ".progress", "el => el.className"
            )
            assert await page.inner_text('[data-testid="browser-install-state"]') == "失败"
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_webui_browser_verify_reports_probe_result(web_ui_server):
    """§6.5：运行探针 = POST /browsers/verify，结果（通过 + 耗时）要回显。"""

    async def scenario():
        playwright, browser, _context, page = await _launch_webui_page()
        try:
            payload = _browsers_payload(
                [
                    _engine_view(
                        "chromium",
                        selected=_candidate_view(engine="chromium", source="managed"),
                    ),
                    _engine_view("firefox", selected=None, available=False),
                ],
                available=True,
            )
            verify_payload = {
                "ok": True,
                "results": [
                    {
                        "engine": "chromium",
                        "version": "145.0.7632.46",
                        "ok": True,
                        "detail": "启动成功",
                        "elapsed_ms": 812,
                        "checked_at": "2026-11-27T09:10:00+08:00",
                    }
                ],
                "checked_at": "2026-11-27T09:10:00+08:00",
            }
            await page.add_init_script(
                _webui_stub_script(
                    scopes=["read", "admin"], browsers=payload, verify=verify_payload
                )
            )
            await page.goto(web_ui_server + "/index.html#/settings")
            await page.wait_for_selector('[data-testid="browser-verify"]:not([disabled])')
            await page.click('[data-testid="browser-verify"]')

            await page.wait_for_function(
                """() => {
                    const text = document.querySelector('[data-testid="browser-install-text"]');
                    const state = document.querySelector('[data-testid="browser-install-state"]');
                    return Boolean(text) && text.textContent.indexOf('812ms') >= 0 &&
                        Boolean(state) && state.textContent === '就绪';
                }""",
                timeout=8000,
            )
            text = await page.inner_text('[data-testid="browser-install-text"]')
            assert "Chrome / Chromium 145.0.7632.46：通过" in text
            assert "812ms" in text

            calls = await page.evaluate("window.__webuiCalls")
            verify_calls = [
                call
                for call in calls
                if call["method"] == "POST" and "/api/v1/browsers/verify" in call["url"]
            ]
            assert verify_calls, "没有发出探针请求"
            assert verify_calls[0]["headers"].get("Authorization") == "Bearer kk_webui_test_token"
            # 探针完成后同样自动重新检测（候选状态可能从 broken 变回 ok）
            status_calls = [
                call
                for call in calls
                if call["method"] == "GET" and call["url"].endswith("/api/v1/browsers")
            ]
            assert len(status_calls) >= 2
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())

