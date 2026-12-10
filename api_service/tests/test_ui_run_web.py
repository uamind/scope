"""WebUI 运行台（简易/高级双模 + 预演/运行）验收测试（T5）。

覆盖验收口径：

1. 简易态可见参数控件正好 6 个；高级态 8 组 25 项齐全；
2. 简易/高级共用同一份 store，互切不丢值（含高级独有字段）；
3. 预演打 POST /api/v1/tasks/preview，渲染预计耗时、轮数与设备计划；
4. 运行打 POST /api/v1/tasks 后轮询 GET /tasks/{id} 到终态，显示 succeeded / failed 摘要；
5. dry_run 自检按钮把 dry_run=true 发出去并展示 dry_run 摘要；
6. 必填缺失时前端拦下，不发创建请求；
7. 截图落盘运行时目录 docs/design/ui-preview/.runtime/impl-web-run.png（1440 宽、≥800 高）；
   已提交基线 docs/design/ui-preview/impl-web-run.png 只读，测试结束后其 (size, mtime_ns) 必须不变，
   基线仍由 tests/test_ui_visual_baseline.py 校验已提交文件。

浏览器用系统 Chrome（channel="chrome"）：没装就 pytest.skip 并写明原因。
API 全部由 page.route 注入 mock 信封，因此不需要真实后端逻辑；静态文件仍由真实 uvicorn 提供，
顺带验证 /ui 静态托管与视图懒加载在真实浏览器里可用。
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api_service import storage
from api_service.config import APISettings
from api_service.main import create_app

#: 仓库根目录（截图与 WebUI 目录都以它为基准）
REPO_ROOT = Path(__file__).resolve().parents[2]
#: 已提交的 Web 视觉基线：本套件只读（T8 视觉基线按 impl-web-*.png ≥1280×800 复核它）
BASELINE_PATH = REPO_ROOT / "docs" / "design" / "ui-preview" / "impl-web-run.png"
#: 截图落盘位置：运行时目录（.gitignore 已忽略），跑测试不再改写被跟踪的基线
SCREENSHOT_PATH = BASELINE_PATH.parent / ".runtime" / BASELINE_PATH.name


def baseline_stamp() -> tuple[int, int]:
    """已提交基线的 (字节数, mtime_ns)：跑测试前后必须一字不差。"""
    assert BASELINE_PATH.is_file(), f"缺少已提交基线：{BASELINE_PATH}"
    stat = BASELINE_PATH.stat()
    return stat.st_size, stat.st_mtime_ns


def assert_screenshot_is_runtime_only() -> None:
    """截图目标必须是「不在被跟踪文件集合里」的运行时路径，否则跑测试就会改脏基线。"""
    assert ".runtime" in SCREENSHOT_PATH.parts, f"截图应落运行时目录：{SCREENSHOT_PATH}"
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(SCREENSHOT_PATH)],
        cwd=str(REPO_ROOT),
        check=False,
    )
    reason = f"运行时截图路径未被 .gitignore 忽略：{SCREENSHOT_PATH}"
    assert ignored.returncode == 0, reason


#: 时间戳样例（RFC3339 带时区）
NOW = "2026-11-24T16:00:00+08:00"
END = "2026-11-24T16:01:36+08:00"

#: 裸色值（#rgb/#rrggbb/#rrggbbaa）：Web 端只允许 tokens.css 变量与 app.css 组件类
BARE_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")

#: 高级态 8 组标题（顺序与 run.js 的 ADVANCED_GROUPS 一致）
ADVANCED_TITLES = [
    "访问与代理",
    "任务参数",
    "间隔与次数",
    "设备与环境",
    "网络与代理策略",
    "自动化",
    "输出与回调",
    "队列与限制",
]


class _NoopSupervisor:
    """不启子进程的调度器替身：本测试只需要 /ui 静态托管。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        """模拟启动（建表已在 lifespan 完成）。"""
        return

    async def stop(self) -> None:
        """模拟停止。"""
        return


def free_port() -> int:
    """向内核要一个空闲端口（给真实 uvicorn 用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def envelope(data: Any, code: int = 0, message: str = "ok") -> dict:
    """构造服务端统一信封（成功 code=0，失败给 err_code）。"""
    return {
        "code": code,
        "message": message,
        "err_code": None if code == 0 else "invalid_spec",
        "data": data,
        "request_id": "req_ui_run_test",
    }


def preview_data() -> dict:
    """POST /tasks/preview 的样例 data（TaskPreviewData）。"""
    return {
        "dry_run": True,
        "estimated_duration_seconds": 96,
        "estimated_visits": 3,
        "planned_visits": 3,
        "targets": ["https://example.com/landing"],
        "device_plan": [
            {
                "id": "wechat-android-014",
                "platform": "Android",
                "user_agent": "Mozilla/5.0 (Linux; Android 14) MicroMessenger/8.0.73",
                "engine": "chromium",
            },
            {
                "id": "wechat-iphone-007",
                "platform": "iPhone",
                "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5) MicroMessenger/8.0.72",
                "engine": "firefox",
            },
        ],
        "proxy_plan": [
            {"kind": "socks5", "endpoint": "1.2.3.4:1080", "reachable": None, "outbound_ip": None}
        ],
        "warnings": ["流量代理比例 0%，本次全部走普通代理"],
        "spec_digest": "sha256:webui-mock",
        "elapsed_ms": 42,
        "note": "预演不创建任务、不启动浏览器、不消耗代理流量",
    }


def created_data(task_id: str, dry_run: bool) -> dict:
    """POST /tasks 的样例 data（TaskCreatedData）。"""
    return {
        "task_id": task_id,
        "status": "queued",
        "phase": None,
        "tag": "api",
        "dry_run": dry_run,
        "created_at": NOW,
        "updated_at": NOW,
        "planned_visits": 1 if dry_run else 3,
        "poll_url": "/api/v1/tasks/" + task_id,
        "stream_url": "/api/v1/tasks/" + task_id + "/events",
        "results_url": "/api/v1/tasks/" + task_id + "/results",
        "cancel_url": "/api/v1/tasks/" + task_id + "/cancel",
        "expires_at": None,
        "finished_at": None,
        "error": None,
        "replayed": False,
        "retried_from": None,
    }


def progress_data(planned: int, completed: int) -> dict:
    """TaskProgressData 样例。"""
    return {
        "planned_visits": planned,
        "completed_visits": completed,
        "succeeded": completed,
        "failed": 0,
        "current_visit": min(completed + 1, max(planned, 1)),
    }


def detail_running(task_id: str, planned: int, completed: int, dry_run: bool = False) -> dict:
    """GET /tasks/{id}：运行中。"""
    return {
        "task_id": task_id,
        "status": "running",
        "phase": "visits",
        "tag": "api",
        "dry_run": dry_run,
        "spec_digest": "sha256:webui-mock",
        "created_at": NOW,
        "updated_at": NOW,
        "started_at": NOW,
        "finished_at": None,
        "expires_at": None,
        "progress": progress_data(planned, completed),
        "summary": None,
        "error": None,
        "poll_url": "/api/v1/tasks/" + task_id,
        "stream_url": "/api/v1/tasks/" + task_id + "/events",
        "results_url": "/api/v1/tasks/" + task_id + "/results",
        "cancel_url": "/api/v1/tasks/" + task_id + "/cancel",
    }


def detail_succeeded(task_id: str, planned: int, dry_run: bool = False) -> dict:
    """GET /tasks/{id}：成功终态（带 summary 摘要）。"""
    summary = {
        "status": "succeeded",
        "phase": "finalizing",
        "planned_visits": planned,
        "completed_visits": planned,
        "succeeded": planned,
        "failed": 0,
        "outbound_ips": [] if dry_run else ["203.0.113.7", "198.51.100.24"],
        "clicked": 0 if dry_run else 2,
        "captcha_solved": 0 if dry_run else 1,
        "started_at": NOW,
        "finished_at": END,
        "duration_seconds": 1 if dry_run else 96,
        "visit_results": [],
        "error": None,
        "dry_run": dry_run,
    }
    detail = detail_running(task_id, planned, planned, dry_run=dry_run)
    detail.update({"status": "succeeded", "phase": "finalizing", "finished_at": END, "summary": summary})
    return detail


def detail_failed(task_id: str, planned: int) -> dict:
    """GET /tasks/{id}：失败终态（带任务级错误）。"""
    error = {
        "code": "proxy_unreachable",
        "message": "代理不可达",
        "hint": "换一条代理再试，或勾选不使用代理",
        "retriable": True,
        "fields": [],
    }
    summary = {
        "status": "failed",
        "phase": "finalizing",
        "planned_visits": planned,
        "completed_visits": planned,
        "succeeded": 1,
        "failed": 1,
        "outbound_ips": ["203.0.113.7"],
        "clicked": 0,
        "captcha_solved": 0,
        "started_at": NOW,
        "finished_at": END,
        "duration_seconds": 12,
        "visit_results": [],
        "error": error,
        "dry_run": False,
    }
    detail = detail_running(task_id, planned, planned)
    detail.update({"status": "failed", "phase": "finalizing", "finished_at": END, "summary": summary, "error": error})
    return detail


def install_mocks(page: Any, recorder: dict) -> None:
    """把 /healthz 与 /api/v1/** 全部换成 mock 信封，静态资源照常走真实服务端。"""

    def fulfill(route: Any, payload: dict, status: int = 200) -> None:
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handle_health(route: Any) -> None:
        fulfill(
            route,
            envelope(
                {
                    "status": "ok",
                    "alive": True,
                    "ready": True,
                    "app_version": "2.7.0",
                    "api_version": "1",
                    "queue_depth": 0,
                    "running_tasks": 0,
                }
            ),
        )

    def handle_api(route: Any) -> None:
        request = route.request
        method = request.method
        path = urlparse(request.url).path
        body: Any = None
        if request.post_data:
            try:
                body = json.loads(request.post_data)
            except ValueError:
                body = request.post_data
        recorder["calls"].append({"method": method, "path": path, "body": body})
        scenario = recorder["scenario"]

        if path.endswith("/api/v1/capabilities"):
            fulfill(route, envelope({"api_version": "1", "scopes": ["read"]}))
            return
        if path.endswith("/api/v1/tasks/preview") and method == "POST":
            fulfill(route, envelope(preview_data()))
            return
        if path.endswith("/api/v1/tasks") and method == "POST":
            dry_run = bool(isinstance(body, dict) and body.get("dry_run"))
            task_id = scenario.get("dry_task_id", "tsk_webui_dry") if dry_run else scenario.get("task_id", "tsk_webui_0001")
            recorder["created"].append({"task_id": task_id, "dry_run": dry_run, "body": body})
            fulfill(route, envelope(created_data(task_id, dry_run)), status=202)
            return
        if "/api/v1/tasks/" in path and method == "GET":
            task_id = path.rsplit("/", 1)[-1]
            index = recorder["polls"].get(task_id, 0)
            recorder["polls"][task_id] = index + 1
            planned = int(scenario.get("planned", 3))
            running_ticks = int(scenario.get("running_ticks", 1))
            terminal = str(scenario.get("terminal", "succeeded"))
            dry_run = bool(scenario.get("dry_run", False))
            if index < running_ticks:
                fulfill(route, envelope(detail_running(task_id, planned, min(index + 1, planned), dry_run=dry_run)))
            elif terminal == "failed":
                fulfill(route, envelope(detail_failed(task_id, planned)))
            else:
                fulfill(route, envelope(detail_succeeded(task_id, planned, dry_run=dry_run)))
            return
        fulfill(route, envelope(None, code=404, message="未 mock 的接口：" + path), status=404)

    page.route("**/healthz", handle_health)
    page.route("**/api/v1/**", handle_api)


def _serve(server: Any) -> None:
    """在独立线程里跑 uvicorn.Server，并显式收尾自己创建的 loop（计划书 §三 F2）。

    不用 ``threading.Thread(target=server.run)``：那会把 loop 的生命周期交给
    ``uvicorn.Server.run()`` 内部的 ``asyncio.run``，收尾是否 cancel 得干净取决于
    uvicorn 与 Python 的版本组合。这里由夹具自己持有 loop：serve() 返回后先 cancel 全部
    未完成任务并 gather 掉，再 shutdown_asyncgens() / shutdown_default_executor()，
    最后才 close()——收尾顺序确定，不依赖上游实现，也就不会在已关闭的 loop 上留下回调
    （``RuntimeError: Event loop is closed`` 打到 stderr）。"""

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
        # 与 asyncio.run 的收尾顺序对齐：默认线程池也要收，否则它会在 loop.close() 后
        # 继续存活（旧实现走 asyncio.run，本来就会关它）。
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
        asyncio.set_event_loop(None)


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """真实 uvicorn（随机端口 + 临时数据目录）：只提供 /ui 静态文件与 404 兜底。"""
    import uvicorn

    tmp = tmp_path_factory.mktemp("ui-run-web")
    settings = APISettings(data_dir=tmp / "api", runtime_dir=tmp)
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    port = free_port()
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
    thread = threading.Thread(target=_serve, args=(server,), name="kunkun-ui-run-smoke", daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:" + str(port)
    deadline = time.monotonic() + 20.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get(base_url + "/ui/js/views/run.js", timeout=0.5).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    if not ready:
        server.should_exit = True
        thread.join(timeout=10)
        pytest.fail("uvicorn 20s 内未就绪：" + base_url + "/ui/")
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        storage.close_connections()


@pytest.fixture(scope="module")
def chrome(live_server: str):
    """系统 Chrome（channel=chrome）一个 module 一个浏览器；没装就 skip 并写明原因。"""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失时的显式跳过
        pytest.skip("未安装 playwright（" + str(exc) + "），跳过 WebUI 运行台冒烟")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # noqa: BLE001 - 系统 Chrome 缺失/不可启动都按跳过处理
            pytest.skip("未安装系统 Chrome（channel=chrome），跳过 WebUI 运行台冒烟：" + str(exc))
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def run_page(chrome: Any, live_server: str):
    """按需开页面：注入 token + mock 全部 API，直接落到 #/run。"""
    opened: list[Any] = []

    def factory(scenario: dict | None = None):
        page = chrome.new_page(viewport={"width": 1440, "height": 900})
        page.add_init_script("window.localStorage.setItem('kunkun.api.token', 'kk_webui_run_test');")
        recorder = {
            "calls": [],
            "polls": {},
            "created": [],
            "scenario": dict(scenario or {}),
        }
        install_mocks(page, recorder)
        page.goto(live_server + "/ui/#/run", wait_until="load")
        page.wait_for_selector("[data-view='run']", timeout=15000)
        opened.append(page)
        return page, recorder

    try:
        yield factory
    finally:
        for page in opened:
            page.close()


def panel(mode: str) -> str:
    """模式面板选择器。"""
    return '[data-mode-panel="' + mode + '"]'


def value_of(page: Any, mode: str, key: str) -> str:
    """读取某个模式面板里某个参数控件的当前值。"""
    return page.locator(panel(mode) + ' [data-param="' + key + '"]').input_value()


# --------------------------------------------------------------------------- #
# 1. 静态资源：视图与 store 由真实 /ui 托管
# --------------------------------------------------------------------------- #


def test_run_view_assets_served(tmp_path: Path) -> None:
    """run.js / store.js 走 /ui 静态托管可下载（零构建，浏览器直接 import）。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            run_js = client.get("/ui/js/views/run.js")
            store_js = client.get("/ui/js/store.js")
    finally:
        storage.close_connections()
    assert run_js.status_code == 200
    assert "javascript" in run_js.headers["content-type"]
    assert "export function mount" in run_js.text
    assert "ADVANCED_GROUPS" in run_js.text
    assert store_js.status_code == 200
    assert "export function buildSpec" in store_js.text
    # 颜色只能来自 tokens.css / app.css：视图里不允许出现 #rgb/#rrggbb 裸色值
    assert BARE_HEX.search(run_js.text) is None
    assert BARE_HEX.search(store_js.text) is None


# --------------------------------------------------------------------------- #
# 2. 双模：6 控件 / 8 组 25 项 / 互切不丢值
# --------------------------------------------------------------------------- #


def test_dual_mode_counts_and_value_roundtrip(run_page) -> None:
    """简易态 6 个控件；高级态 8 组 25 项；两态互切同一份值不丢。"""
    page, _recorder = run_page()
    simple = panel("simple")
    advanced = panel("advanced")

    assert page.locator(simple + " [data-param]").count() == 6
    assert page.locator(advanced).is_hidden()

    # 简易态填 6 项
    page.fill(simple + ' [data-param="target.url"]', "https://example.com/landing")
    page.select_option(simple + ' [data-param="scan_mode"]', "qq")
    page.fill(simple + ' [data-param="visits.task_count"]', "2")
    page.select_option(simple + ' [data-param="scan_range"]', "2-6")
    page.fill(simple + ' [data-param="dwell_seconds"]', "15")
    page.fill(simple + ' [data-param="proxy.normal"]', "1.2.3.4:1080")

    # 切高级：8 组 25 项，值全部带过来
    page.click('[data-mode="advanced"]')
    assert page.locator(advanced).is_visible()
    assert page.locator(".param-group").count() == 8
    assert page.locator(advanced + " [data-param]").count() == 25
    assert page.locator(".param-group > summary").all_text_contents() == ADVANCED_TITLES

    assert value_of(page, "advanced", "target.url") == "https://example.com/landing"
    assert value_of(page, "advanced", "scan_mode") == "qq"
    assert value_of(page, "advanced", "visits.task_count") == "2"
    assert value_of(page, "advanced", "visits.scan_count.min") == "2"
    assert value_of(page, "advanced", "visits.scan_count.max") == "6"
    assert value_of(page, "advanced", "dwell.min_seconds") == "15"
    assert value_of(page, "advanced", "dwell.max_seconds") == "15"
    assert value_of(page, "advanced", "proxy.normal") == "1.2.3.4:1080"
    assert value_of(page, "advanced", "visits.scan_once_ratio") == "50"

    # 改高级：轮数 3、视觉预算 30、关掉报告
    page.fill(advanced + ' [data-param="visits.task_count"]', "3")
    page.fill(advanced + ' [data-param="limits.max_vision_calls"]', "30")
    page.uncheck(advanced + ' [data-param="output.report"]')

    # 切回简易：轮数与停留跟着变
    page.click('[data-mode="simple"]')
    assert page.locator(simple).is_visible()
    assert value_of(page, "simple", "visits.task_count") == "3"
    assert value_of(page, "simple", "dwell_seconds") == "15"
    assert value_of(page, "simple", "scan_range") == "2-6"

    # 再切高级：高级独有值没丢
    page.click('[data-mode="advanced"]')
    assert value_of(page, "advanced", "limits.max_vision_calls") == "30"
    assert page.locator(advanced + ' [data-param="output.report"]').is_checked() is False


# --------------------------------------------------------------------------- #
# 3. 预演
# --------------------------------------------------------------------------- #


def test_preview_calls_api_and_renders_plan(run_page) -> None:
    """预演打 /tasks/preview，渲染预计耗时、轮数、设备计划与 warnings。"""
    page, recorder = run_page()
    page.fill(panel("simple") + ' [data-param="target.url"]', "https://example.com/landing")
    page.fill(panel("simple") + ' [data-param="visits.task_count"]', "3")
    page.click('[data-testid="preview"]')

    page.wait_for_selector('[data-testid="preview-result"]:not([hidden])')
    preview_calls = [call for call in recorder["calls"] if call["path"].endswith("/api/v1/tasks/preview")]
    assert len(preview_calls) == 1
    body = preview_calls[0]["body"]
    assert body["target"]["url"] == "https://example.com/landing"
    assert body["visits"]["task_count"] == 3
    assert body["dry_run"] is False

    badges = page.locator('[data-testid="preview-badges"]').inner_text()
    assert "预计 96 秒" in badges
    assert "3 轮" in badges
    assert "2 台设备" in badges

    devices = page.locator('[data-testid="preview-devices"]').inner_text()
    assert "wechat-android-014" in devices
    assert "wechat-iphone-007" in devices
    assert "Android" in devices and "iPhone" in devices
    assert "chromium" in devices

    warnings = page.locator('[data-testid="preview-warnings"]').inner_text()
    assert "流量代理比例 0%" in warnings
    assert "服务端预估：96 秒" in page.locator('[data-testid="estimate"]').inner_text()


# --------------------------------------------------------------------------- #
# 4. 运行 -> 轮询 -> 终态摘要（并落盘截图）
# --------------------------------------------------------------------------- #


def test_run_creates_task_and_polls_to_success(run_page) -> None:
    """运行打 /tasks，轮询到 succeeded 后显示 task_id 与成功摘要，并落盘截图。"""
    page, recorder = run_page({"task_id": "tsk_webui_0001", "running_ticks": 1, "planned": 3})
    page.fill(panel("simple") + ' [data-param="target.url"]', "https://example.com/landing")
    page.click('[data-testid="run"]')

    page.wait_for_selector('[data-testid="task-card"]:not([hidden])')
    assert page.locator('[data-testid="task-id"]').inner_text() == "tsk_webui_0001"
    create_calls = [
        call for call in recorder["calls"] if call["method"] == "POST" and call["path"].endswith("/api/v1/tasks")
    ]
    assert len(create_calls) == 1
    assert create_calls[0]["body"]["dry_run"] is False
    assert create_calls[0]["body"]["target"]["url"] == "https://example.com/landing"

    page.wait_for_function(
        "() => document.querySelector('[data-role=task-status]').textContent.trim() === '成功'"
    )
    summary = page.locator('[data-testid="task-summary"]').inner_text()
    assert "成功 3 / 失败 0" in summary
    assert "用时 96 秒" in summary
    assert "203.0.113.7" in summary
    assert page.locator('[data-testid="task-progress-text"]').inner_text() == "3/3 轮 · 100%"
    assert page.evaluate("() => document.querySelector('[data-role=task-progress-bar]').style.width") == "100%"
    # 轮询确实发生了（创建 1 次 + 多次详情）
    assert recorder["polls"].get("tsk_webui_0001", 0) >= 2

    # 切到别的页面再回来：现场（任务卡 + task_id）从 store 恢复，且不会重复创建任务
    page.click('.app-rail .nav-item[data-route="settings"]')
    page.wait_for_function("() => document.querySelector('[data-view=run]') === null")
    page.click('.app-rail .nav-item[data-route="run"]')
    page.wait_for_selector("[data-view='run']")
    assert page.locator('[data-testid="task-id"]').inner_text() == "tsk_webui_0001"
    create_again = [
        call for call in recorder["calls"] if call["method"] == "POST" and call["path"].endswith("/api/v1/tasks")
    ]
    assert len(create_again) == 1

    # 截图：切到高级态，带上预演结果与任务卡
    page.click('[data-mode="advanced"]')
    page.click('[data-testid="preview"]')
    page.wait_for_selector('[data-testid="preview-result"]:not([hidden])')
    assert_screenshot_is_runtime_only()
    baseline_before = baseline_stamp()
    SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)
    assert SCREENSHOT_PATH.is_file() and SCREENSHOT_PATH.stat().st_size > 0
    with Image.open(SCREENSHOT_PATH) as image:
        assert image.width >= 1280
        assert image.height >= 800
    # 防回归：写盘不得碰已提交基线（否则跑完测试 git 工作区变脏、基线被悄悄替换）
    assert baseline_stamp() == baseline_before, "测试写盘污染了已提交的视觉基线"


def test_dry_run_self_check_and_failure_summary(run_page) -> None:
    """dry_run 自检把 dry_run=true 发出去；失败任务展示 err_code 与 hint。"""
    page, recorder = run_page(
        {"dry_task_id": "tsk_webui_dry", "running_ticks": 0, "planned": 1, "dry_run": True}
    )
    page.fill(panel("simple") + ' [data-param="target.url"]', "https://example.com/dry")
    page.click('[data-testid="dry-run"]')

    page.wait_for_selector('[data-testid="task-card"]:not([hidden])')
    create_calls = [
        call for call in recorder["calls"] if call["method"] == "POST" and call["path"].endswith("/api/v1/tasks")
    ]
    assert len(create_calls) == 1
    assert create_calls[0]["body"]["dry_run"] is True
    assert page.locator('[data-testid="task-id"]').inner_text() == "tsk_webui_dry"
    page.wait_for_function(
        "() => document.querySelector('[data-role=task-status]').textContent.trim() === '成功'"
    )
    assert "dry_run（未启动浏览器）" in page.locator('[data-testid="task-summary"]').inner_text()


def test_failed_task_shows_actionable_reason(run_page) -> None:
    """失败终态显示中文失败原因（err_code + message + hint）。"""
    page, recorder = run_page(
        {"task_id": "tsk_webui_fail", "running_ticks": 0, "planned": 2, "terminal": "failed"}
    )
    page.fill(panel("simple") + ' [data-param="target.url"]', "https://example.com/fail")
    page.click('[data-testid="run"]')
    page.wait_for_selector('[data-testid="task-card"]:not([hidden])')
    page.wait_for_function(
        "() => document.querySelector('[data-role=task-status]').textContent.trim() === '失败'"
    )
    error = page.locator('[data-testid="task-error"]').inner_text()
    assert "proxy_unreachable" in error
    assert "代理不可达" in error
    assert "换一条代理再试" in error
    assert "成功 1 / 失败 1" in page.locator('[data-testid="task-summary"]').inner_text()
    assert recorder["polls"].get("tsk_webui_fail", 0) >= 1


def test_validation_blocks_submit_without_target(run_page) -> None:
    """必填缺失：展开校验提示并且不发任何创建/预演请求。"""
    page, recorder = run_page()
    page.click('[data-testid="run"]')
    assert page.locator('[data-testid="validation"]').is_visible()
    assert "目标地址必填" in page.locator('[data-testid="validation-items"]').inner_text()
    page.click('[data-testid="preview"]')
    assert not [
        call
        for call in recorder["calls"]
        if call["method"] == "POST" and call["path"].endswith("/api/v1/tasks")
    ]
    assert not [call for call in recorder["calls"] if call["path"].endswith("/api/v1/tasks/preview")]
