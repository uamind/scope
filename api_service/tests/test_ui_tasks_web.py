"""WebUI 任务页 + SSE 实时事件验收测试（T6）。

覆盖验收口径：

1. 任务列表渲染 6 列（任务/状态/阶段/标签/创建时间/结束时间）与状态徽章，cursor 分页可用；
2. 选中行打开抽屉，详情/事件/结果三个 tab 可切换；
3. 结果表按 4.5 节最小集展示（target_url / outbound_ip / visited_at / device / user_agent）；
4. SSE 事件按 seq 去重追加（重复 seq 丢弃），断线重连带 Last-Event-ID 头 + since_seq 续传，
   收到终态事件后自动关闭且不再重连；
5. 取消 / 重试按钮打到 /tasks/{id}/cancel、/tasks/{id}/retry，操作后刷新列表；
6. 截图落盘运行时目录 docs/design/ui-preview/.runtime/impl-web-tasks.png（≥1280×800）；
   已提交基线 docs/design/ui-preview/impl-web-tasks.png 只读，测试结束后其 (size, mtime_ns) 必须不变，
   基线仍由 tests/test_ui_visual_baseline.py 校验已提交文件。

浏览器用系统 Chrome（channel="chrome"）：没装就 pytest.skip 并写明原因。
API 与 SSE 全部由注入到页面的 fetch mock 提供（自己造 Response / ReadableStream），
因此不需要真实后端；静态文件仍由真实 uvicorn 提供，顺带验证 /ui 托管与视图懒加载。
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api_service import storage
from api_service.config import APISettings
from api_service.main import create_app

#: 仓库根目录
REPO_ROOT = Path(__file__).resolve().parents[2]
#: 已提交的 Web 视觉基线：本套件只读（T8 视觉基线按 impl-web-*.png ≥1280×800 复核它）
BASELINE_PATH = REPO_ROOT / "docs" / "design" / "ui-preview" / "impl-web-tasks.png"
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


#: RFC3339 样例
NOW = "2026-11-24T16:00:00+08:00"
LATER = "2026-11-24T16:02:00+08:00"


class _NoopSupervisor:
    """不启子进程的调度器替身：本测试只需要 /ui 静态托管。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        """模拟启动。"""
        return

    async def stop(self) -> None:
        """模拟停止。"""
        return


def free_port() -> int:
    """向内核要一个空闲端口（给真实 uvicorn 用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def sse_frame(event_type: str, seq: int, data: dict, task_id: str = "tsk_tasks_001") -> str:
    """构造一帧 SSE（event / id / data 三段 + 空行），与服务端 events.py 输出一致。"""
    payload = {
        "seq": seq,
        "task_id": task_id,
        "at": NOW,
        "type": event_type,
        "data": data,
    }
    return (
        "event: " + event_type + "\n"
        "id: " + str(seq) + "\n"
        "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
    )


def task_item(
    task_id: str,
    status: str,
    *,
    phase: str | None = None,
    tag: str = "api",
    dry_run: bool = False,
    created_at: str = NOW,
    finished_at: str | None = None,
    error: dict | None = None,
) -> dict:
    """GET /tasks 列表项样例（TaskListItem）。"""
    return {
        "task_id": task_id,
        "status": status,
        "phase": phase,
        "tag": tag,
        "dry_run": dry_run,
        "created_at": created_at,
        "updated_at": created_at,
        "started_at": created_at if status not in {"queued"} else None,
        "finished_at": finished_at,
        "expires_at": None,
        "error": error,
    }


def detail(
    task_id: str,
    status: str,
    *,
    phase: str | None = "visits",
    planned: int = 3,
    completed: int = 1,
    succeeded: int = 1,
    failed: int = 0,
    summary: dict | None = None,
    error: dict | None = None,
    tag: str = "api",
    dry_run: bool = False,
    finished_at: str | None = None,
) -> dict:
    """GET /tasks/{id} 详情样例（TaskDetailData）。"""
    return {
        "task_id": task_id,
        "status": status,
        "phase": phase,
        "tag": tag,
        "dry_run": dry_run,
        "spec_digest": "sha256:tasks-mock",
        "created_at": NOW,
        "updated_at": NOW,
        "started_at": NOW,
        "finished_at": finished_at,
        "expires_at": None,
        "progress": {
            "planned_visits": planned,
            "completed_visits": completed,
            "succeeded": succeeded,
            "failed": failed,
            "current_visit": min(completed + 1, max(planned, 1)),
        },
        "summary": summary,
        "error": error,
        "poll_url": "/api/v1/tasks/" + task_id,
        "stream_url": "/api/v1/tasks/" + task_id + "/events",
        "results_url": "/api/v1/tasks/" + task_id + "/results",
        "cancel_url": "/api/v1/tasks/" + task_id + "/cancel",
    }


def result_item(visit_index: int, ip: str, ua: str, platform: str) -> dict:
    """GET /tasks/{id}/results 的一条结果（4.5 节最小集）。"""
    return {
        "visit_index": visit_index,
        "status": "succeeded",
        "target_url": "https://example.com/landing?code=abc" + str(visit_index),
        "landing_url": "https://example.com/landing",
        "visited_at": NOW,
        "dwell_seconds": 12 + visit_index,
        "scan_count": 2,
        "clicked": False,
        "captcha_solved": False,
        "outbound_ip": ip,
        "user_agent": ua,
        "device": {
            "platform": platform,
            "width": 393,
            "height": 852,
            "pixel_ratio": 2.75,
            "renderer": "Mali-G715",
        },
        "proxy": {"kind": "socks5", "endpoint": "1.2.3.4:1080"},
        "artifacts": [],
    }


def event_payload(event_type: str, seq: int, data: dict) -> dict:
    """SSE data 与 ?format=json 共用的单个事件载荷（events.py 的 payload 形状）。"""
    return {"seq": seq, "task_id": "tsk_tasks_001", "at": NOW, "type": event_type, "data": data}


def build_scenario(sse_always_fails: bool = False) -> dict:
    """默认场景：两页列表、四个任务详情、一条结果页、两段 SSE 连接。

    sse_always_fails=True 时把 SSE 计划换成「连上就断」，并给一份 JSON 增量计划，
    用于验证 sse.js 的 ?format=json 轮询兜底。
    """
    ua_android = (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Version/4.0 Chrome/120.0 Mobile Safari/537.36 MicroMessenger/8.0.73"
    )
    ua_iphone = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.72"
    )
    terminal_summary = {
        "status": "succeeded",
        "phase": "finalizing",
        "planned_visits": 3,
        "completed_visits": 3,
        "succeeded": 3,
        "failed": 0,
        "outbound_ips": ["203.0.113.7", "198.51.100.24"],
        "clicked": 1,
        "captcha_solved": 1,
        "started_at": NOW,
        "finished_at": LATER,
        "duration_seconds": 96,
        "visit_results": [],
        "error": None,
        "dry_run": False,
    }
    failed_error = {
        "code": "proxy_unreachable",
        "message": "代理不可达",
        "hint": "换一条代理再试",
        "retriable": True,
        "fields": [],
    }
    scenario = {
        "page1": {
            "items": [
                task_item("tsk_tasks_001", "running", phase="visits", tag="api"),
                task_item("tsk_tasks_002", "succeeded", phase="finalizing", tag="batch-1124", finished_at=LATER),
            ],
            "count": 2,
            "total": 4,
            "limit": 20,
            "next_cursor": "tsk_tasks_002",
        },
        "page2": {
            "items": [
                task_item("tsk_tasks_003", "failed", phase="finalizing", tag="batch-1124", finished_at=LATER, error=failed_error),
                task_item("tsk_tasks_004", "queued", phase=None, tag="manual", dry_run=True),
            ],
            "count": 2,
            "total": 4,
            "limit": 20,
            "next_cursor": None,
        },
        "details": {
            "tsk_tasks_001": detail("tsk_tasks_001", "running"),
            "tsk_tasks_002": detail(
                "tsk_tasks_002", "succeeded", completed=3, succeeded=3, summary=terminal_summary, finished_at=LATER
            ),
            "tsk_tasks_003": detail(
                "tsk_tasks_003", "failed", completed=2, succeeded=1, failed=1, error=failed_error, finished_at=LATER
            ),
            "tsk_tasks_004": detail("tsk_tasks_004", "queued", phase=None, planned=1, completed=0, succeeded=0, dry_run=True),
            "tsk_tasks_005": detail("tsk_tasks_005", "queued", phase=None, planned=3, completed=0, succeeded=0),
        },
        # 终态事件之后，详情接口应返回终态（与真实服务端一致）
        "detailsAfterTerminal": {
            "tsk_tasks_001": detail(
                "tsk_tasks_001", "succeeded", completed=3, succeeded=3, summary=terminal_summary, finished_at=LATER
            )
        },
        "results": {
            "tsk_tasks_001": {
                "task_id": "tsk_tasks_001",
                "task_status": "running",
                "results": [result_item(1, "203.0.113.7", ua_android, "Android")],
                "count": 1,
                "total": 1,
                "limit": 20,
                "next_cursor": None,
            },
            "tsk_tasks_002": {
                "task_id": "tsk_tasks_002",
                "task_status": "succeeded",
                "results": [
                    result_item(1, "203.0.113.7", ua_android, "Android"),
                    result_item(2, "198.51.100.24", ua_iphone, "iPhone"),
                ],
                "count": 2,
                "total": 2,
                "limit": 20,
                "next_cursor": None,
            },
        },
        # ?format=json 轮询兜底：默认场景不用，留空
        "jsonPlan": [],
        # SSE：第 1 段推 1/2/3 且重复推一次 3 后断线；第 2 段补 4 再给终态 5
        "ssePlan": [
            {
                "frames": [
                    sse_frame("task.started", 1, {"phase": "visits"}),
                    sse_frame("visit.started", 2, {"visit_index": 1}),
                    sse_frame("visit.completed", 3, {"visit_index": 1, "ip": "203.0.113.7", "status": "succeeded"}),
                    sse_frame("visit.completed", 3, {"visit_index": 1, "ip": "203.0.113.7", "status": "succeeded"}),
                ],
                "fail": True,
            },
            {
                "frames": [
                    sse_frame("visit.completed", 4, {"visit_index": 2, "ip": "198.51.100.24", "status": "succeeded"}),
                    sse_frame("task.succeeded", 5, {"succeeded": 3, "failed": 0, "duration_seconds": 96}),
                ],
                "fail": False,
            },
        ],
        "cancel": {
            "task_id": "tsk_tasks_002",
            "status": "cancelled",
            "phase": "finalizing",
            "cancel_requested": True,
            "updated_at": LATER,
            "finished_at": LATER,
            "error": None,
            "already_terminal": True,
        },
        "fallbackSsePlan": [
            {"frames": [], "fail": True},
            {"frames": [], "fail": True},
            {"frames": [], "fail": True},
            {"frames": [], "fail": True},
        ],
        "fallbackJsonPlan": [
            {
                "events": [
                    event_payload("task.started", 1, {"phase": "visits"}),
                    event_payload("visit.completed", 2, {"visit_index": 1, "ip": "203.0.113.7"}),
                ],
                "terminal": False,
            },
            {
                "events": [event_payload("task.failed", 3, {"failed": 1, "message": "代理不可达"})],
                "terminal": True,
            },
        ],
        "retry": {
            "task_id": "tsk_tasks_005",
            "status": "queued",
            "phase": None,
            "tag": "batch-1124",
            "dry_run": False,
            "created_at": LATER,
            "updated_at": LATER,
            "planned_visits": 3,
            "poll_url": "/api/v1/tasks/tsk_tasks_005",
            "stream_url": "/api/v1/tasks/tsk_tasks_005/events",
            "results_url": "/api/v1/tasks/tsk_tasks_005/results",
            "cancel_url": "/api/v1/tasks/tsk_tasks_005/cancel",
            "expires_at": None,
            "finished_at": None,
            "error": None,
            "replayed": False,
            "retried_from": "tsk_tasks_002",
        },
    }
    if sse_always_fails:
        scenario["ssePlan"] = scenario["fallbackSsePlan"]
        scenario["jsonPlan"] = scenario["fallbackJsonPlan"]
    return scenario


#: 注入页面的 fetch mock：自己造 Response / ReadableStream，记录每次调用的方法与请求头
MOCK_TEMPLATE = r"""
(() => {
  const SCENARIO = __SCENARIO__;
  const calls = [];
  const state = { sseConnections: 0, jsonConnections: 0, terminalSeen: false };
  window.localStorage.setItem('kunkun.api.token', 'kk_tasks_web_test');
  window.__mock = { calls: calls, state: state };

  function envelope(data, status) {
    return new Response(
      JSON.stringify({ code: 0, message: 'ok', err_code: null, data: data, request_id: 'req_mock' }),
      { status: status || 200, headers: { 'content-type': 'application/json' } }
    );
  }

  function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  function sseResponse(frames, shouldFail) {
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      async start(controller) {
        for (let index = 0; index < frames.length; index += 1) {
          controller.enqueue(encoder.encode(frames[index]));
          await sleep(15);
        }
        if (shouldFail) {
          controller.error(new Error('mock disconnect'));
        } else {
          controller.close();
        }
      },
    });
    return new Response(stream, { status: 200, headers: { 'content-type': 'text/event-stream' } });
  }

  function pickDetail(taskId) {
    if (state.terminalSeen && SCENARIO.detailsAfterTerminal[taskId]) {
      return SCENARIO.detailsAfterTerminal[taskId];
    }
    return SCENARIO.details[taskId] || SCENARIO.details.tsk_tasks_001;
  }

  window.fetch = async function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    const method = (init && init.method) || 'GET';
    const split = url.split('?');
    const path = split[0].replace(location.origin, '');
    const query = split.length > 1 ? split[1] : '';
    const headers = Object.assign({}, (init && init.headers) || {});
    calls.push({ method: method, path: path, query: query, headers: headers });

    if (path === '/healthz') {
      return envelope({ ready: true, app_version: '2.7.0', api_version: '1', queue_depth: 0, running_tasks: 1 });
    }
    if (path === '/api/v1/capabilities') {
      return envelope({ api_version: '1' });
    }
    if (path === '/api/v1/tasks' && method === 'GET') {
      return envelope(query.indexOf('cursor=') >= 0 ? SCENARIO.page2 : SCENARIO.page1);
    }
    const eventsMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)\/events$/);
    if (eventsMatch) {
      if (query.indexOf('format=json') >= 0) {
        const plan = SCENARIO.jsonPlan || [];
        const step = plan.length
          ? plan[Math.min(state.jsonConnections, plan.length - 1)]
          : { events: [], terminal: false };
        state.jsonConnections += 1;
        if (step.terminal) state.terminalSeen = true;
        const rows = step.events || [];
        return envelope({
          task_id: eventsMatch[1],
          events: rows,
          count: rows.length,
          since_seq: 0,
          next_seq: rows.length ? rows[rows.length - 1].seq : 0,
          terminal: Boolean(step.terminal),
        });
      }
      const index = state.sseConnections;
      state.sseConnections += 1;
      const step = SCENARIO.ssePlan[Math.min(index, SCENARIO.ssePlan.length - 1)];
      if (index >= 1) state.terminalSeen = true;
      return sseResponse(step.frames || [], Boolean(step.fail));
    }
    const resultsMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)\/results$/);
    if (resultsMatch) {
      return envelope(SCENARIO.results[resultsMatch[1]] || SCENARIO.results.tsk_tasks_001);
    }
    if (/\/cancel$/.test(path) && method === 'POST') {
      return envelope(SCENARIO.cancel);
    }
    if (/\/retry$/.test(path) && method === 'POST') {
      return envelope(SCENARIO.retry, 202);
    }
    const detailMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)$/);
    if (detailMatch && method === 'GET') {
      return envelope(pickDetail(detailMatch[1]));
    }
    return envelope({}, 404);
  };
})();
"""


def build_mock_script(scenario: dict | None = None) -> str:
    """把场景渲染进 mock 脚本（JSON 内联，避免额外请求）。"""
    payload = scenario if scenario is not None else build_scenario()
    return MOCK_TEMPLATE.replace("__SCENARIO__", json.dumps(payload, ensure_ascii=False))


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
    """真实 uvicorn（随机端口 + 临时数据目录）：只提供 /ui 静态文件。"""
    import uvicorn

    tmp = tmp_path_factory.mktemp("ui-tasks-web")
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
    thread = threading.Thread(target=_serve, args=(server,), name="kunkun-ui-tasks-smoke", daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:" + str(port)
    deadline = time.monotonic() + 20.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get(base_url + "/ui/js/views/tasks.js", timeout=0.5).status_code == 200:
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
        pytest.skip("未安装 playwright（" + str(exc) + "），跳过 WebUI 任务页冒烟")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # noqa: BLE001 - 系统 Chrome 缺失/不可启动都按跳过处理
            pytest.skip("未安装系统 Chrome（channel=chrome），跳过 WebUI 任务页冒烟：" + str(exc))
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def tasks_page(chrome: Any, live_server: str):
    """开一个装满 mock 的页面，直接落到 #/tasks 且列表已渲染。"""
    opened: list[Any] = []

    def factory(scenario: dict | None = None) -> Any:
        page = chrome.new_page(viewport={"width": 1440, "height": 900})
        page.add_init_script(build_mock_script(scenario))
        page.goto(live_server + "/ui/#/tasks", wait_until="load")
        page.wait_for_selector("[data-view='tasks']", timeout=15000)
        page.wait_for_selector('[data-testid="task-rows"] tr[data-task-id]', timeout=15000)
        opened.append(page)
        return page

    try:
        yield factory
    finally:
        for page in opened:
            page.close()


def mock_calls(page: Any) -> list[dict]:
    """读取页面里记录的 mock 调用（方法 / 路径 / query / 请求头）。"""
    return page.evaluate("() => window.__mock.calls")


def open_drawer(page: Any, task_id: str) -> None:
    """点行打开抽屉并等抽屉显示出任务 ID。"""
    page.click('tr[data-task-id="' + task_id + '"]')
    page.wait_for_selector('[data-testid="task-drawer"]:not([hidden])', timeout=10000)
    page.wait_for_function(
        "(taskId) => document.querySelector('[data-testid=drawer-id]').textContent.trim() === taskId",
        arg=task_id,
    )


# --------------------------------------------------------------------------- #
# 1. 列表：6 列 + 状态徽章 + cursor 分页 + 过滤参数
# --------------------------------------------------------------------------- #


def test_task_list_columns_badges_and_cursor_pagination(tasks_page) -> None:
    """列表 6 列齐全、状态徽章正确；加载更多带上 cursor，过滤条件进查询串。"""
    page = tasks_page()
    headers = page.locator('[data-testid="task-table"] thead th').all_text_contents()
    assert headers == ["任务", "状态", "阶段", "标签", "创建时间", "结束时间"]

    rows = page.locator('[data-testid="task-rows"] tr[data-task-id]')
    assert rows.count() == 2
    first_text = rows.nth(0).inner_text()
    assert "tsk_tasks_001" in first_text
    assert "运行中" in first_text
    assert "visits" in first_text
    assert page.locator('[data-testid="task-rows"] tr[data-task-id="tsk_tasks_001"] .badge--run').count() >= 1
    assert page.locator('[data-testid="task-rows"] tr[data-task-id="tsk_tasks_002"] .badge--ok').count() == 1
    assert "共 4 条 · 已加载 2 条" in page.locator('[data-testid="list-meta"]').inner_text()

    # cursor 分页
    page.click('[data-testid="load-more"]')
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"task-rows\"] tr[data-task-id]').length === 4"
    )
    list_calls = [call for call in mock_calls(page) if call["path"] == "/api/v1/tasks" and call["method"] == "GET"]
    assert len(list_calls) == 2
    assert "cursor=tsk_tasks_002" in list_calls[1]["query"]
    assert page.locator('[data-testid="load-more"]').is_hidden()

    # 状态过滤 -> 查询串带 status=failed
    page.select_option('[data-filter="status"]', "failed")
    page.wait_for_function(
        "() => window.__mock.calls.filter((call) => call.path === '/api/v1/tasks' && call.query.indexOf('status=failed') >= 0).length >= 1"
    )
    # 标签过滤 -> tag=api
    page.fill('[data-filter="tag"]', "api")
    page.click('[data-testid="apply-filters"]')
    page.wait_for_function(
        "() => window.__mock.calls.filter((call) => call.path === '/api/v1/tasks' && call.query.indexOf('tag=api') >= 0).length >= 1"
    )
    # 时间过滤 -> created_after 进查询串
    page.fill('[data-filter="created_after"]', "2026-11-01")
    page.click('[data-testid="apply-filters"]')
    page.wait_for_function(
        "() => window.__mock.calls.filter((call) => call.path === '/api/v1/tasks' && call.query.indexOf('created_after=') >= 0).length >= 1"
    )


# --------------------------------------------------------------------------- #
# 2. 抽屉：选中行打开 + 三个 tab
# --------------------------------------------------------------------------- #


def test_row_selection_opens_drawer_with_three_tabs(tasks_page) -> None:
    """点行打开抽屉，详情渲染进度，三个 tab 可互切。"""
    page = tasks_page()
    assert page.locator('[data-testid="task-drawer"]').is_hidden()
    open_drawer(page, "tsk_tasks_001")

    # 满载时「列表重渲染」与「详情 GET 回来」会和点击竞争：先轮询等这两处真的渲染出来
    # 再做同步断言（此前直接取值曾在满载时拿到占位「—」）。等待不改变断言覆盖。
    page.wait_for_function(
        "() => { const row = document.querySelector('[data-testid=task-rows] [data-task-id=tsk_tasks_001]');"
        " return !!row && row.getAttribute('aria-selected') === 'true'; }",
        timeout=10000,
    )
    page.wait_for_function(
        "() => { const node = document.querySelector('[data-testid=drawer-status]');"
        " return !!node && node.textContent.indexOf('运行中') >= 0; }",
        timeout=10000,
    )
    assert page.locator('[data-testid="task-rows"] tr[data-task-id="tsk_tasks_001"]').get_attribute("aria-selected") == "true"
    assert "运行中" in page.locator('[data-testid="drawer-status"]').inner_text()

    tabs = page.locator('[role="tab"]')
    assert tabs.count() == 3
    assert tabs.all_text_contents() == ["详情", "事件", "结果"]

    page.wait_for_function(
        "() => document.querySelector('[data-testid=detail-progress]').textContent.indexOf('1/3') >= 0"
    )
    assert page.locator('[data-testid="panel-detail"]').is_visible()

    page.click('[data-testid="tab-events"]')
    assert page.locator('[data-testid="panel-events"]').is_visible()
    assert page.locator('[data-testid="panel-detail"]').is_hidden()

    page.click('[data-testid="tab-results"]')
    assert page.locator('[data-testid="panel-results"]').is_visible()
    assert page.locator('[data-testid="panel-events"]').is_hidden()

    page.click('[data-testid="close-drawer"]')
    assert page.locator('[data-testid="task-drawer"]').is_hidden()


# --------------------------------------------------------------------------- #
# 3. 结果 tab：最小集字段
# --------------------------------------------------------------------------- #


def test_results_tab_shows_minimal_set_fields(tasks_page) -> None:
    """结果表展示 target_url / outbound_ip / visited_at / device / user_agent。"""
    page = tasks_page()
    open_drawer(page, "tsk_tasks_002")
    page.click('[data-testid="tab-results"]')
    page.wait_for_selector('[data-testid="result-rows"] tr[data-visit-index="1"]', timeout=10000)

    headers = page.locator('[data-testid="result-table"] thead th').all_text_contents()
    assert headers == ["轮次", "目标 URL", "出口 IP", "访问时间", "设备", "UA"]

    row = page.locator('[data-testid="result-rows"] tr[data-visit-index="1"]')
    url_cell = row.locator("td").nth(1)
    assert url_cell.get_attribute("title") == "https://example.com/landing?code=abc1"
    assert "example.com/landing" in url_cell.inner_text()
    row_text = row.inner_text()
    assert "203.0.113.7" in row_text
    assert "Android" in row_text and "393×852" in row_text
    ua_cell = row.locator("td").nth(5)
    assert "MicroMessenger" in ua_cell.get_attribute("title")
    # 缩写保留两端：开头是 Mozilla/5.0，结尾是模式标识 MicroMessenger
    ua_text = ua_cell.inner_text()
    assert ua_text.startswith("Mozilla/5.0")
    assert "MicroMessenger" in ua_text
    # visited_at 渲染成本地时间（MM-DD HH:mm:ss）
    assert "11-24" in row_text
    # 第二行（iPhone）也在
    assert page.locator('[data-testid="result-rows"] tr[data-visit-index="2"]').count() == 1
    assert "共 2 条结果 · 已加载 2 条" in page.locator('[data-testid="results-meta"]').inner_text()


# --------------------------------------------------------------------------- #
# 4. SSE：去重 / 断线续传 / 终态关闭（并落盘截图）
# --------------------------------------------------------------------------- #


def test_sse_events_dedupe_resume_and_terminal_close(tasks_page) -> None:
    """事件按 seq 去重追加；断线后带 Last-Event-ID 续传；终态后不再重连；落盘截图。"""
    page = tasks_page()
    open_drawer(page, "tsk_tasks_001")
    page.click('[data-testid="tab-events"]')

    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"event-list\"] li[data-role=\"event-row\"]').length === 5",
        timeout=20000,
    )
    seqs = page.eval_on_selector_all(
        '[data-testid="event-list"] li[data-role="event-row"]',
        "nodes => nodes.map((node) => node.getAttribute('data-seq'))",
    )
    assert seqs == ["1", "2", "3", "4", "5"], "重复的 seq 3 只能出现一次"

    sse_calls = [
        call
        for call in mock_calls(page)
        if call["path"].endswith("/events") and "format=json" not in call["query"]
    ]
    assert len(sse_calls) == 2, "第 1 段断线后应重连一次"
    assert sse_calls[0]["headers"].get("Last-Event-ID") in (None, "")
    assert sse_calls[1]["headers"].get("Last-Event-ID") == "3"
    assert "since_seq=3" in sse_calls[1]["query"]
    assert sse_calls[1]["headers"].get("Authorization") == "Bearer kk_tasks_web_test"

    page.wait_for_function(
        "() => document.querySelector('[data-testid=stream-status]').getAttribute('data-state') === 'closed'"
    )
    status_text = page.locator('[data-testid="stream-status"]').inner_text()
    assert "终态" in status_text
    # 终态后不再重连（多等一会确认没有第 3 次连接）
    page.wait_for_timeout(800)
    assert len(
        [
            call
            for call in mock_calls(page)
            if call["path"].endswith("/events") and "format=json" not in call["query"]
        ]
    ) == 2

    # 截图：列表 + 抽屉事件流（终态）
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


def test_sse_falls_back_to_json_polling(tasks_page) -> None:
    """SSE 连续失败后自动降级 ?format=json 轮询；事件照样去重追加，终态停止轮询。"""
    page = tasks_page(scenario=build_scenario(sse_always_fails=True))
    open_drawer(page, "tsk_tasks_001")
    page.click('[data-testid="tab-events"]')

    page.wait_for_function(
        "() => document.querySelector('[data-testid=stream-status]').getAttribute('data-state') === 'fallback'",
        timeout=25000,
    )
    assert "降级" in page.locator('[data-testid="stream-status"]').inner_text()

    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=event-list] li[data-role=event-row]').length === 3",
        timeout=25000,
    )
    seqs = page.eval_on_selector_all(
        '[data-testid="event-list"] li[data-role="event-row"]',
        "nodes => nodes.map((node) => node.getAttribute('data-seq'))",
    )
    assert seqs == ["1", "2", "3"]
    page.wait_for_function(
        "() => document.querySelector('[data-testid=stream-status]').getAttribute('data-state') === 'closed'"
    )

    calls = mock_calls(page)
    sse_calls = [
        call for call in calls if call["path"].endswith("/events") and "format=json" not in call["query"]
    ]
    json_calls = [
        call for call in calls if call["path"].endswith("/events") and "format=json" in call["query"]
    ]
    assert len(sse_calls) >= 3, "SSE 应重试到上限后才降级"
    assert len(json_calls) >= 2
    page.wait_for_timeout(1600)
    later = [
        call
        for call in mock_calls(page)
        if call["path"].endswith("/events") and "format=json" in call["query"]
    ]
    assert len(later) == len(json_calls), "终态后应停止 JSON 轮询"


# --------------------------------------------------------------------------- #
# 5. 取消 / 重试：端点正确 + 列表刷新
# --------------------------------------------------------------------------- #


def test_cancel_and_retry_call_endpoints_and_refresh_list(tasks_page) -> None:
    """取消打 /cancel、重试打 /retry，两者都刷新列表；重试后抽屉跟到新任务。"""
    page = tasks_page()
    open_drawer(page, "tsk_tasks_002")
    list_calls_before = len(
        [call for call in mock_calls(page) if call["path"] == "/api/v1/tasks" and call["method"] == "GET"]
    )

    page.click('[data-testid="cancel-task"]')
    page.wait_for_function(
        "(taskId) => window.__mock.calls.some((call) => call.method === 'POST' && call.path === '/api/v1/tasks/' + taskId + '/cancel')",
        arg="tsk_tasks_002",
    )
    page.wait_for_function(
        "(count) => window.__mock.calls.filter((call) => call.path === '/api/v1/tasks' && call.method === 'GET').length > count",
        arg=list_calls_before,
    )
    assert "取消" in page.locator('[data-testid="drawer-notice"]').inner_text()

    page.click('[data-testid="retry-task"]')
    page.wait_for_function(
        "(taskId) => window.__mock.calls.some((call) => call.method === 'POST' && call.path === '/api/v1/tasks/' + taskId + '/retry')",
        arg="tsk_tasks_002",
    )
    page.wait_for_function(
        "() => document.querySelector('[data-testid=drawer-id]').textContent.trim() === 'tsk_tasks_005'",
        timeout=10000,
    )
    assert "tsk_tasks_005" in page.locator('[data-testid="drawer-notice"]').inner_text()
    calls = mock_calls(page)
    assert any(
        call["method"] == "POST" and call["path"] == "/api/v1/tasks/tsk_tasks_002/cancel" for call in calls
    )
    assert any(
        call["method"] == "POST" and call["path"] == "/api/v1/tasks/tsk_tasks_002/retry" for call in calls
    )


# --------------------------------------------------------------------------- #
# 6. 静态资源：tasks.js / sse.js 由 /ui 托管且无裸色值
# --------------------------------------------------------------------------- #


def test_tasks_view_assets_served(tmp_path: Path) -> None:
    """tasks.js / sse.js 走 /ui 静态托管可下载（浏览器直接 import），且无裸 hex。"""
    import re

    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            tasks_js = client.get("/ui/js/views/tasks.js")
            sse_js = client.get("/ui/js/sse.js")
    finally:
        storage.close_connections()
    assert tasks_js.status_code == 200
    assert "javascript" in tasks_js.headers["content-type"]
    assert "export function mount" in tasks_js.text
    assert "openTaskEvents" in tasks_js.text
    assert sse_js.status_code == 200
    assert "openTaskEventStream" in sse_js.text
    assert "TERMINAL_EVENT_TYPES" in sse_js.text
    bare_hex = re.compile(r"#[0-9a-fA-F]{3,8}\b")
    assert bare_hex.search(tasks_js.text) is None
    assert bare_hex.search(sse_js.text) is None
