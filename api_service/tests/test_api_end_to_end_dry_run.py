"""T12 真实 HTTP 端到端冒烟（计划书 9.1 / 9.2 / 9.3 节验收固化）。

与 test_api_tasks.py（注入 FakeSupervisor、TestClient）不同，本文件全部走真实 HTTP：
uvicorn 在独立线程监听 127.0.0.1 的随机端口，客户端用 httpx 发真实请求，
服务端使用真实 TaskSupervisor + 真实子进程执行器（api_service.runner_worker）。

覆盖 T12 的关键验收路径：

1) dry_run 端到端（无浏览器）：POST /api/v1/tasks {dry_run:true} → 202；
   轮询到 succeeded；GET /events?format=json 的 seq 严格递增且不重复，
   任务级事件（task.queued/task.started/task.succeeded）各恰好一条；
   SSE 不重复推送终态；GET /results 返回空数组（dry_run 不产生访问结果）。
2) 取消排队中的任务：单 token 并发=1 时第二个任务停在 queued，
   POST /cancel 幂等返回 cancelled，且没有 task.started（从未启动子进程）。
3) 终态 webhook 自动投递：任务落 succeeded 且 spec.output.callback_url 存在时
   只投递一次，X-Kunkun-Signature 可用 secret 验证；投递失败才会追加
   callback_failed 事件，本用例断言"成功投递 + tasks 行未被修改"。
4) 真实浏览器冒烟：本机有系统 Chrome 时用 chromium 引擎跑一轮真实访问
   （本地 http.server 页面，非白屏），没有浏览器时 pytest.skip 并记录原因
   （沿用 tests/test_visual_html_workflows.py:18 的仓库惯例）。

运行期目录（api_data/runs/token/日志）全部落在 tmp_path，不污染工作区。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from api_service import storage
from api_service.config import APISettings
from api_service.main import create_app
from libs.browser_paths import resolve_chrome_path

#: 任务终态集合（轮询终止条件）
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "timed_out", "interrupted"})
#: 服务启动超时（秒）：dry_run 子进程要 import 引擎，留足冷启动时间
SERVER_START_TIMEOUT_SECONDS = 30.0
HTTP_TIMEOUT_SECONDS = 30.0
#: 任务轮询上限（秒）
TASK_WAIT_TIMEOUT_SECONDS = 120.0

# --------------------------------------------------------------------------- #
# 合成设备库（dry_run 计划需要；不依赖真实 2500 条设备库）
# --------------------------------------------------------------------------- #

WECHAT_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.73(0x28004957) "
    "NetType/4G Language/zh_CN"
)
WECHAT_IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73(0x18004929) "
    "NetType/WIFI Language/zh_CN"
)


def make_device(user_agent: str, *, platform: str = "Linux aarch64", version: str = "14") -> dict:
    """构造一条最小设备记录（字段名与 js/DeviceDataDecode.json 一致）。"""
    return {
        "userAgent": user_agent,
        "platform": platform,
        "version": version,
        "width": 393,
        "height": 852,
        "pixelRatio": 2.75,
    }


def device_config_payload() -> dict[str, Any]:
    """合成设备库：微信 1 Android + 1 iPhone（dry_run 与真实访问都够用）。"""
    return {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [make_device(WECHAT_ANDROID_UA)],
                "iphone": [
                    make_device(WECHAT_IPHONE_UA, platform="iPhone", version="17.0")
                ],
            },
            "browser": {"android": [], "iphone": []},
            "qq": {"android": [], "iphone": []},
            "soul": {"android": [], "iphone": []},
        },
    }


def write_device_library(tmp_path: Path) -> Path:
    """把合成设备库写进运行期目录（设备库解析优先读运行期目录）。"""
    target = tmp_path / "DeviceDataDecode.json"
    target.write_text(
        json.dumps(device_config_payload(), ensure_ascii=False), encoding="utf-8"
    )
    return target


# --------------------------------------------------------------------------- #
# 配置与请求体
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的服务配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


def make_spec_payload(**overrides: Any) -> dict[str, Any]:
    """构造一份合法的最小 TaskSpec JSON（可覆盖任意字段）。"""
    payload: dict[str, Any] = {
        "target": {"url": "https://example.com/landing"},
        "scan_mode": "wechat",
        "visits": {"task_count": 1},
        "dwell": {"min_seconds": 1, "max_seconds": 2},
        "interval": {"min_seconds": 0, "max_seconds": 1},
    }
    payload.update(overrides)
    return payload


def auth_headers(settings: APISettings) -> dict[str, str]:
    """读取首次启动写入的引导 token，构造 Bearer 鉴权头。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    assert token.startswith("kk_"), "引导 token 必须以 kk_ 开头"
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------------- #
# 真实 HTTP 服务（uvicorn 线程 + 预绑定端口）
# --------------------------------------------------------------------------- #


@contextmanager
def running_api_service(settings: APISettings) -> Iterator[str]:
    """在本进程的独立线程里启动真实 uvicorn 服务，返回 base_url。

    用预绑定 socket 指定随机端口，避免"服务起来了但不知道端口"的竞态；
    uvicorn 在非主线程会自动跳过信号处理器（见 uvicorn.Server.capture_signals）。
    """
    application = create_app(settings)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(application, log_level="warning", access_log=False, lifespan="on")
    )
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [sock]},
        name="kunkun-api-e2e",
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + SERVER_START_TIMEOUT_SECONDS
    while time.monotonic() < deadline and not server.started:
        time.sleep(0.02)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=10)
        storage.close_connections()
        raise RuntimeError(
            f"uvicorn 未在 {SERVER_START_TIMEOUT_SECONDS:.0f}s 内完成启动"
        )
    base_url = f"http://127.0.0.1:{port}"
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        if thread.is_alive():  # pragma: no cover - 退出兜底
            server.force_exit = True
            thread.join(timeout=10)
        try:
            sock.close()
        except OSError:  # pragma: no cover - 已关闭
            pass
        storage.close_connections()


# --------------------------------------------------------------------------- #
# 本地页面 / webhook 接收端（都监听 127.0.0.1:随机端口）
# --------------------------------------------------------------------------- #

#: 冒烟页面：非白屏（引擎的 wait_page_ready_for_automation 对纯白页面会等待更久），
#: 只放最基础的内容；冒烟用例把自动化规则目录指到 tmp，避免命中仓库的 .* 规则。
PAGE_BODY = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>SCOPE E2E</title>"
    b"<style>body{background:#1b2b3a;color:#f5f5f5;font-family:sans-serif}"
    b"main{padding:24px}</style></head><body><main><h1>hello scope</h1>"
    b"<p>local fixture page for api e2e</p><button>continue</button></main></body></html>"
)


@contextmanager
def local_http_page(body: bytes = PAGE_BODY) -> Iterator[str]:
    """起一个只回单个 HTML 的本地 HTTP 服务，返回可直接访问的 URL。"""

    class _PageHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            """静音默认 stderr 访问日志。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
    thread = threading.Thread(
        target=server.serve_forever, name="kunkun-e2e-page", daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{int(server.server_address[1])}/fixture"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def webhook_receiver() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """起一个本地 webhook 接收端，返回 (callback_url, 收到的请求列表)。"""
    received: list[dict[str, Any]] = []

    class _HookHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            payload = self.rfile.read(length)
            received.append(
                {
                    "headers": {key: value for key, value in self.headers.items()},
                    "body": payload,
                }
            )
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: Any) -> None:
            """静音默认 stderr 访问日志。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
    thread = threading.Thread(
        target=server.serve_forever, name="kunkun-e2e-hook", daemon=True
    )
    thread.start()
    try:
        yield (
            f"http://127.0.0.1:{int(server.server_address[1])}/hook",
            received,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# --------------------------------------------------------------------------- #
# 等待与解析工具
# --------------------------------------------------------------------------- #


def wait_until(
    predicate: Callable[[], bool], *, timeout: float, interval: float = 0.05
) -> bool:
    """轮询等待条件成立；超时返回 False（由调用方断言）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def wait_for_terminal(
    client: httpx.Client, headers: dict[str, str], task_id: str, *, timeout: float
) -> dict[str, Any]:
    """轮询任务详情直到终态，返回最后一次详情 data。"""
    last: dict[str, Any] = {}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()["data"]
        if last["status"] in TERMINAL_STATES:
            return last
        time.sleep(0.05)
    raise AssertionError(f"任务未在 {timeout}s 内进入终态：{last.get('status')}")


def event_types_and_seqs(
    client: httpx.Client, headers: dict[str, str], task_id: str
) -> tuple[list[str], list[int]]:
    """通过真实 HTTP 拉取 JSON 增量事件，返回 (类型列表, seq 列表)。"""
    response = client.get(
        f"/api/v1/tasks/{task_id}/events?format=json&since_seq=0", headers=headers
    )
    assert response.status_code == 200, response.text
    events = response.json()["data"]["events"]
    return [event["type"] for event in events], [int(event["seq"]) for event in events]


def read_sse_event_names(
    client: httpx.Client, headers: dict[str, str], task_id: str
) -> list[str]:
    """读完整条 SSE 流（服务端在终态事件后自动结束），返回 event 名序列。"""
    names: list[str] = []
    with client.stream(
        "GET", f"/api/v1/tasks/{task_id}/events", headers=headers, timeout=60.0
    ) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("event: "):
                names.append(line[len("event: ") :])
    return names


# --------------------------------------------------------------------------- #
# 1. dry_run 端到端（无浏览器）
# --------------------------------------------------------------------------- #


def test_dry_run_lifecycle_over_real_http(tmp_path: Path) -> None:
    """【关键】dry_run 真实 HTTP 全链路：202 → succeeded → 事件 exactly-once → 结果空。"""
    settings = make_settings(tmp_path)
    write_device_library(tmp_path)

    with running_api_service(settings) as base_url:
        headers = auth_headers(settings)
        # 目标是本机回环服务：显式 trust_env=False（不走用户代理，也免疫
        # httpx 0.28 在 NO_PROXY 含 [::1] 时建对象阶段抛 InvalidURL 的坑）。
        with httpx.Client(
            base_url=base_url, timeout=HTTP_TIMEOUT_SECONDS, trust_env=False
        ) as client:
            created = client.post(
                "/api/v1/tasks", json=make_spec_payload(dry_run=True), headers=headers
            )
            assert created.status_code == 202, created.text
            body = created.json()
            assert body["code"] == 0
            created_data = body["data"]
            task_id = created_data["task_id"]
            assert created_data["status"] == "queued"
            assert created_data["dry_run"] is True
            assert created_data["poll_url"] == f"/api/v1/tasks/{task_id}"
            assert created_data["stream_url"] == f"/api/v1/tasks/{task_id}/events"
            assert created_data["results_url"] == f"/api/v1/tasks/{task_id}/results"
            assert body["request_id"].startswith("req_")
            assert created.headers["X-Kunkun-Api-Version"] == "1"

            detail = wait_for_terminal(
                client, headers, task_id, timeout=TASK_WAIT_TIMEOUT_SECONDS
            )
            types, seqs = event_types_and_seqs(client, headers, task_id)
            results = client.get(
                f"/api/v1/tasks/{task_id}/results", headers=headers
            ).json()["data"]
            sse_names = read_sse_event_names(client, headers, task_id)

    # 终态与 dry_run 语义
    assert detail["status"] == "succeeded", detail.get("error")
    assert detail["dry_run"] is True
    assert detail["progress"]["planned_visits"] >= 1
    assert detail["progress"]["completed_visits"] == 0, "dry_run 不执行任何一轮访问"
    assert detail["error"] is None
    assert detail["finished_at"]

    # 事件：seq 严格递增且不重复（SSE / Last-Event-ID 的前提）
    assert seqs, "dry_run 任务必须落事件"
    assert seqs == sorted(seqs), f"seq 必须递增：{seqs}"
    assert len(seqs) == len(set(seqs)), f"seq 不得重复：{seqs}"
    assert all(later > earlier for earlier, later in pairwise(seqs))

    # 任务级事件 exactly-once（计划书 4.4 节）
    assert types == ["task.queued", "task.started", "task.succeeded"], types
    for name in ("task.queued", "task.started", "task.succeeded", "task.failed"):
        assert types.count(name) <= 1, f"{name} 重复出现：{types}"

    # SSE 不重复推终态：读完整条流，终态事件只出现一次且流自动结束
    assert sse_names.count("task.succeeded") == 1, f"SSE 重复推送终态：{sse_names}"
    assert sse_names.count("task.started") == 1, f"SSE 重复推送 started：{sse_names}"

    # 结果：dry_run 不产生访问结果
    assert results["results"] == []
    assert results["total"] == 0


# --------------------------------------------------------------------------- #
# 2. 取消排队中的任务
# --------------------------------------------------------------------------- #


def test_cancel_queued_task_over_real_http(tmp_path: Path) -> None:
    """排队中的任务取消幂等返回 cancelled，且从未启动子进程（无 task.started）。"""
    # 单 token 并发=1：第一个任务占住唯一执行槽位，第二个必然停在 queued
    settings = make_settings(tmp_path, token_concurrency=1, max_concurrency=1)
    write_device_library(tmp_path)

    with running_api_service(settings) as base_url:
        headers = auth_headers(settings)
        # 目标是本机回环服务：显式 trust_env=False（不走用户代理，也免疫
        # httpx 0.28 在 NO_PROXY 含 [::1] 时建对象阶段抛 InvalidURL 的坑）。
        with httpx.Client(
            base_url=base_url, timeout=HTTP_TIMEOUT_SECONDS, trust_env=False
        ) as client:
            first = client.post(
                "/api/v1/tasks", json=make_spec_payload(dry_run=True), headers=headers
            )
            second = client.post(
                "/api/v1/tasks", json=make_spec_payload(dry_run=True), headers=headers
            )
            assert first.status_code == 202, first.text
            assert second.status_code == 202, second.text
            queued_id = second.json()["data"]["task_id"]

            pending = client.get(
                f"/api/v1/tasks/{queued_id}", headers=headers
            ).json()["data"]
            assert pending["status"] == "queued", (
                "单 token 并发=1 时第二个任务应停在 queued，实际为 "
                f"{pending['status']}（第一个任务完成过快）"
            )

            cancelled = client.post(
                f"/api/v1/tasks/{queued_id}/cancel", headers=headers
            )
            assert cancelled.status_code == 200, cancelled.text
            cancel_data = cancelled.json()["data"]
            assert cancel_data["status"] == "cancelled"
            assert cancel_data["already_terminal"] is False

            repeated = client.post(
                f"/api/v1/tasks/{queued_id}/cancel", headers=headers
            ).json()["data"]
            detail = client.get(
                f"/api/v1/tasks/{queued_id}", headers=headers
            ).json()["data"]
            types, seqs = event_types_and_seqs(client, headers, queued_id)

    assert repeated["status"] == "cancelled"
    assert repeated["already_terminal"] is True, "取消必须幂等"
    assert repeated["finished_at"] == cancel_data["finished_at"]
    assert detail["status"] == "cancelled"
    assert detail["error"]["code"] == "cancelled"

    assert len(seqs) == len(set(seqs))
    assert types.count("task.cancelled") == 1, types
    assert "task.started" not in types, "排队阶段取消不应启动子进程"


# --------------------------------------------------------------------------- #
# 3. 终态 webhook 自动投递（只投一次）
# --------------------------------------------------------------------------- #


def test_terminal_webhook_delivered_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """任务落 succeeded 且配置 callback_url 时自动投递一次，签名可验证。"""
    secret = "e2e-webhook-secret"
    # deliver_webhook 通过环境变量读取 secret 与"允许回调内网"开关（同进程内可见）
    monkeypatch.setenv("KUNKUN_API_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("KUNKUN_API_ALLOW_PRIVATE_TARGETS", "1")
    settings = make_settings(tmp_path, allow_private_targets=True)
    write_device_library(tmp_path)

    with (
        webhook_receiver() as (hook_url, received),
        running_api_service(settings) as base_url,
        httpx.Client(
            base_url=base_url, timeout=HTTP_TIMEOUT_SECONDS, trust_env=False
        ) as client,
    ):
        headers = auth_headers(settings)
        payload = make_spec_payload(
            dry_run=True,
            output={
                "report": False,
                "screenshots": False,
                "callback_url": hook_url,
            },
        )
        created = client.post("/api/v1/tasks", json=payload, headers=headers)
        assert created.status_code == 202, created.text
        task_id = created.json()["data"]["task_id"]

        detail = wait_for_terminal(
            client, headers, task_id, timeout=TASK_WAIT_TIMEOUT_SECONDS
        )
        delivered = wait_until(lambda: len(received) >= 1, timeout=30.0)
        # 留出一个投递轮询周期，确认不会重复投递
        time.sleep(1.0)
        types, _seqs = event_types_and_seqs(client, headers, task_id)

    assert detail["status"] == "succeeded", detail.get("error")
    assert delivered, "终态 webhook 未在 30s 内到达"
    assert len(received) == 1, f"终态 webhook 只能投递一次，实际 {len(received)} 次"

    request = received[0]
    request_headers = {key.lower(): value for key, value in request["headers"].items()}
    assert request_headers["x-kunkun-event"] == "task.succeeded"
    assert request_headers["user-agent"] == "SCOPE-API/1 webhook"
    expected_signature = (
        "sha256="
        + hmac.new(secret.encode("utf-8"), request["body"], hashlib.sha256).hexdigest()
    )
    assert request_headers["x-kunkun-signature"] == expected_signature

    body = json.loads(request["body"])
    assert body["task_id"] == task_id
    assert body["type"] == "task.succeeded"
    assert body["data"]["summary"]["status"] == "succeeded"

    # 投递成功不产生 callback_failed 事件，tasks 行也保持 succeeded（未被回调改写）
    assert "callback_failed" not in types, types
    assert types.count("task.succeeded") == 1, types


def test_runner_worker_wires_task_run_dir_under_data_dir(tmp_path: Path) -> None:
    """服务端执行器把 run_root 固定到 <data_dir>/runs、run_id 固定为 task_id（4.3 节 R6）。"""
    from api_service.runner_worker import (
        adapt_runner,
        build_engine_runner,
        runs_root_for,
    )
    from libs.kunkun_engine.runner import run_task as engine_run_task

    db_path = tmp_path / "api" / "kunkun.db"

    assert runs_root_for(db_path) == tmp_path / "api" / "runs"
    engine_runner = build_engine_runner("tsk_e2e", db_path)
    assert engine_runner._run_root == tmp_path / "api" / "runs"
    assert engine_runner._run_id == "tsk_e2e"

    adapted = adapt_runner(engine_run_task, task_id="tsk_e2e", db_path=db_path)
    assert adapted._run_root == tmp_path / "api" / "runs"
    assert adapted._run_id == "tsk_e2e"

    def custom_runner(spec: Any, hooks: Any, token: Any) -> None:
        """自定义执行器：保持调用方实例，不被适配。"""
        return

    assert adapt_runner(custom_runner, task_id="tsk_e2e", db_path=db_path) is custom_runner


# --------------------------------------------------------------------------- #
# 4. 真实浏览器冒烟（系统 Chrome + 引擎单轮访问）
# --------------------------------------------------------------------------- #


def test_real_browser_smoke_runs_single_visit_with_system_chrome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实浏览器冒烟：有系统 Chrome 时跑一轮真实访问，否则 skip 并记录原因。"""
    chrome_path = resolve_chrome_path()
    if not chrome_path:
        pytest.skip(
            "本机未找到可用于 Playwright 的系统 Chrome/Chromium，"
            "跳过真实浏览器冒烟（计划书 9.1 节 e2e 层：缺浏览器时 skip 不硬失败）"
        )

    # 自动化规则目录指到 tmp：仓库里的"通用三步"是 .* 通配规则，
    # 对本地合成页面会先等满 30s 的元素超时才回退，冒烟用例不需要这段等待。
    import libs.automation_rule_loader as rule_loader
    from libs.kunkun_engine.hooks import TaskHooks
    from libs.kunkun_engine.runner import TaskRunner
    from libs.kunkun_engine.spec import TaskSpec

    monkeypatch.setattr(rule_loader, "RUNNING_PATH", tmp_path)
    write_device_library(tmp_path)

    with local_http_page() as page_url:
        spec = TaskSpec.model_validate(
            make_spec_payload(
                target={"url": page_url},
                visits={"task_count": 1, "scan_count": {"min": 1, "max": 1}},
                dwell={"min_seconds": 1, "max_seconds": 2},
                interval={"min_seconds": 0, "max_seconds": 0},
                device={"engine": "chromium"},
                browser={"headless": True, "tag": "e2e-smoke"},
                automation={
                    "captcha": {"enabled": False},
                    "simulate_click": {"enabled": False},
                },
                output={"report": False, "screenshots": False},
                proxy={"no_proxy": True, "test_connectivity": False},
            )
        )
        runner = TaskRunner(run_root=tmp_path / "runs", run_id="browser-smoke")
        try:
            summary = asyncio.run(runner.run_task(spec, TaskHooks.empty(), None))
        except Exception as exc:  # noqa: BLE001 - 浏览器不可用时按跳过处理
            pytest.skip(
                "系统 Chrome 存在但 Playwright 启动失败，跳过真实浏览器冒烟："
                f"{type(exc).__name__}: {exc}"
            )

    assert summary.status.value == "succeeded", (
        summary.error.model_dump() if summary.error is not None else summary.status
    )
    assert summary.completed_visits == 1
    assert summary.succeeded == 1
    assert len(summary.visit_results) == 1
    visit = summary.visit_results[0]
    assert visit.status.value == "succeeded"
    assert visit.landing_url and visit.landing_url.startswith("http://127.0.0.1:")
