"""T8 任务路由测试（计划书 4.2-4.5 / 5.1-5.3 / 7.5 / 9.2 节）。

覆盖验收口径：

1. lifespan 创建 TaskSupervisor(settings) 并 await start()（残留活动态 -> interrupted），
   关闭时 await stop()，实例挂在 app.state.supervisor；
2. 任务端点全部走 app.state.supervisor；调度异常用 err_code/http_status 转 ApiError
   （queue_full 429 / not_found 404 / invalid_spec 422，不新增错误码）；
3. POST /tasks 返回 202 + task_id + poll_url/stream_url；同 Idempotency-Key 重放返回
   同一 task_id（200）；?wait=N 上限 30s；dry_run 创建可轮询任务（preview 保持同步规划）；
4. GET /tasks 过滤 + keyset 分页；GET /tasks/{id} 详情/进度/404；
5. GET /tasks/{id}/events 接 events.sse_stream，支持 Last-Event-ID 与 ?format=json&since_seq=；
6. cancel 幂等、retry 生成新 task_id；
7. 占位路由已删除，OpenAPI 只剩真实端点（T14 起不再保留兼容重定向）。

设计：注入 FakeSupervisor（不启动子进程、不启浏览器），DB 与运行目录都用 tmp_path；
同步用例 + FastAPI TestClient（仓库未引入 pytest-asyncio，避免新增依赖）。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from loguru import logger as loguru_logger

from api_service import storage
from api_service import supervisor as supervisor_mod
from api_service.auth import generate_api_token, hash_token, make_salt, token_prefix_of
from api_service.config import APISettings
from api_service.main import create_app
from api_service.routers import tasks as tasks_module
from api_service.supervisor import (
    QueueFullError,
    TaskNotFoundError,
    TaskNotTerminalError,
    TaskSupervisor,
)
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.spec import (
    TaskEventType,
    TaskSpec,
    TaskState,
)

#: 统一信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}

# --------------------------------------------------------------------------- #
# 合成设备库（预览需要；不依赖真实 2500 条设备库）
# --------------------------------------------------------------------------- #

WECHAT_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.73(0x28004957) "
    "NetType/4G Language/zh_CN"
)
WECHAT_ANDROID_UA_2 = (
    "Mozilla/5.0 (Linux; Android 13; SM-S9110) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/118.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.72(0x28004857) "
    "NetType/WIFI Language/zh_CN"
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
    """合成设备库：微信 2 Android + 1 iPhone（预览用例够用）。"""
    return {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    make_device(WECHAT_ANDROID_UA, version="14"),
                    make_device(WECHAT_ANDROID_UA_2, version="13"),
                ],
                "iphone": [
                    make_device(WECHAT_IPHONE_UA, platform="iPhone", version="17.0")
                ],
            },
            "browser": {"android": [], "iphone": []},
            "qq": {"android": [], "iphone": []},
            "soul": {"android": [], "iphone": []},
        },
    }


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


def make_spec_payload(**overrides: Any) -> dict[str, Any]:
    """构造一份合法的最小 TaskSpec JSON（可覆盖字段）。"""
    payload: dict[str, Any] = {
        "target": {"url": "https://example.com/landing"},
        "scan_mode": "wechat",
        "visits": {"task_count": 3},
        "dwell": {"min_seconds": 1, "max_seconds": 2},
        "interval": {"min_seconds": 0, "max_seconds": 1},
    }
    payload.update(overrides)
    return payload


def make_spec(**overrides: Any) -> TaskSpec:
    """构造合法 TaskSpec 对象（直接写库用）。"""
    return TaskSpec.model_validate(make_spec_payload(**overrides))


def admin_headers(settings: APISettings) -> dict[str, str]:
    """读取首次启动写入的 admin token 并构造鉴权头。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    assert token.startswith("kk_"), "引导 token 必须以 kk_ 开头"
    return {"Authorization": f"Bearer {token}"}


def scoped_headers(settings: APISettings, scopes: list[str]) -> dict[str, str]:
    """在库里登记一个受限 token 并返回鉴权头（scope 校验用）。"""
    token = generate_api_token()
    salt = make_salt()
    storage.create_api_token(
        name=f"test-{'-'.join(scopes)}",
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=scopes,
        db_path=settings.db_path,
    )
    return {"Authorization": f"Bearer {token}"}


class FakeSupervisor:
    """不启动子进程的调度器替身：任务行真实落库，状态推进由测试控制。

    与 TaskSupervisor 保持同名方法签名（submit/get_task/wait_for_terminal/
    cancel/retry/start/stop），因此路由层无需感知替身的存在。
    """

    def __init__(self, settings: APISettings, *, auto_finish: float | None = None) -> None:
        self.settings = settings
        self.db_path = settings.db_path
        self.auto_finish = auto_finish
        self.started = False
        self.stopped = False
        self.recovered: list[str] = []
        self.calls: list[tuple[str, Any]] = []
        self.submit_error: Exception | None = None
        self.get_error: Exception | None = None
        self.cancel_error: Exception | None = None
        self.retry_error: Exception | None = None
        self._background: list[asyncio.Task[Any]] = []

    async def start(self) -> None:
        """建表 + 标记残留活动态（与真实调度器同语义）。"""
        storage.init_db(self.db_path)
        self.recovered = supervisor_mod.recover_interrupted_tasks(self.db_path)
        self.started = True

    async def stop(self) -> None:
        """取消后台推进任务。"""
        self.stopped = True
        for task in self._background:
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
        self._background.clear()

    async def submit(
        self,
        spec: TaskSpec,
        *,
        token_id: str | None = None,
        client_ip: str | None = None,
        request_id: str | None = None,
        tag: str | None = None,
    ) -> str:
        """创建任务行并写 task.queued 事件；auto_finish 时稍后自动成功。"""
        self.calls.append(("submit", spec))
        if self.submit_error is not None:
            raise self.submit_error
        task_id = supervisor_mod.create_task_row(
            spec=spec,
            db_path=self.db_path,
            token_id=token_id,
            client_ip=client_ip,
            request_id=request_id,
            tag=tag or spec.browser.tag,
        )
        writer = supervisor_mod.SqliteTaskWriter(self.db_path, task_id)
        writer.write_event(
            TaskEventType.TASK_QUEUED,
            data={"queue_position": 1, "planned_visits": spec.visits.task_count},
        )
        if self.auto_finish is not None:
            self._background.append(
                asyncio.create_task(self._finish_later(task_id, self.auto_finish))
            )
        return task_id

    async def _finish_later(self, task_id: str, delay: float) -> None:
        """延迟落终态（模拟子进程完成，供 ?wait=N 用例使用）。"""
        await asyncio.sleep(max(0.0, delay))
        self.finish(task_id, TaskState.SUCCEEDED)

    def finish(
        self,
        task_id: str,
        status: TaskState,
        *,
        summary: dict[str, Any] | None = None,
        error: TaskError | None = None,
    ) -> None:
        """把任务推进到指定终态并写终态事件（测试辅助）。"""
        supervisor_mod.update_task_status(
            task_id, status, db_path=self.db_path, summary=summary, error=error
        )
        event_type = {
            TaskState.SUCCEEDED: TaskEventType.TASK_SUCCEEDED,
            TaskState.FAILED: TaskEventType.TASK_FAILED,
            TaskState.CANCELLED: TaskEventType.TASK_CANCELLED,
            TaskState.TIMED_OUT: TaskEventType.TASK_TIMED_OUT,
        }.get(status, TaskEventType.TASK_FAILED)
        supervisor_mod.SqliteTaskWriter(self.db_path, task_id).write_event(
            event_type,
            data={"summary": summary, "error": error.to_data() if error else None},
        )

    def get_task(self, task_id: str):
        """读取任务记录（与真实调度器同语义）。"""
        self.calls.append(("get_task", task_id))
        if self.get_error is not None:
            raise self.get_error
        return supervisor_mod.get_task_record(task_id, self.db_path)

    async def wait_for_terminal(self, task_id: str, *, timeout: float = 60.0):
        """轮询等待终态；超时返回当前记录（不抛异常）。"""
        self.calls.append(("wait_for_terminal", task_id))
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            record = supervisor_mod.get_task_record(task_id, self.db_path)
            if record is not None and record.is_terminal:
                return record
            await asyncio.sleep(0.01)
        return supervisor_mod.get_task_record(task_id, self.db_path)

    async def cancel(self, task_id: str, *, wait: bool = False, timeout: float | None = None):
        """幂等取消：活动态落 cancelled，终态原样返回。"""
        self.calls.append(("cancel", task_id))
        if self.cancel_error is not None:
            raise self.cancel_error
        record = supervisor_mod.get_task_record(task_id, self.db_path)
        if record is None:
            raise TaskNotFoundError(task_id)
        if not record.is_terminal:
            error = TaskError.from_code(ErrCode.CANCELLED, "任务在测试替身中被取消")
            self.finish(task_id, TaskState.CANCELLED, error=error)
        return supervisor_mod.get_task_record(task_id, self.db_path)

    async def retry(
        self,
        task_id: str,
        *,
        token_id: str | None = None,
        client_ip: str | None = None,
        request_id: str | None = None,
        tag: str | None = None,
    ) -> str:
        """终态任务复制 spec 生成新任务；活动态抛 TaskNotTerminalError。"""
        self.calls.append(("retry", task_id))
        if self.retry_error is not None:
            raise self.retry_error
        record = supervisor_mod.get_task_record(task_id, self.db_path)
        if record is None:
            raise TaskNotFoundError(task_id)
        if not record.is_terminal:
            raise TaskNotTerminalError(task_id, record.status)
        return await self.submit(
            record.spec,
            token_id=token_id if token_id is not None else record.token_id,
            client_ip=client_ip,
            request_id=request_id,
            tag=tag if tag is not None else record.tag,
        )


@contextmanager
def running_app(
    tmp_path: Path,
    *,
    auto_finish: float | None = None,
    device_payload: dict[str, Any] | None = None,
    **settings_overrides: object,
) -> Iterator[tuple[TestClient, APISettings, FakeSupervisor]]:
    """构造 app（注入 FakeSupervisor）并进入 lifespan，退出时清理连接。"""
    settings = make_settings(tmp_path, **settings_overrides)
    payload = device_config_payload() if device_payload is None else device_payload
    (tmp_path / "DeviceDataDecode.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    holder: dict[str, FakeSupervisor] = {}

    def factory(resolved: APISettings) -> FakeSupervisor:
        fake = FakeSupervisor(resolved, auto_finish=auto_finish)
        holder["supervisor"] = fake
        return fake

    application = create_app(settings, supervisor_factory=factory)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, settings, holder["supervisor"]
    finally:
        storage.close_connections()


def insert_result_row(
    db_path: Path,
    task_id: str,
    visit_index: int,
    *,
    status: str = "succeeded",
) -> None:
    """直接写一行 task_results（payload_json 留空，用于结构化列兜底断言）。"""
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute(
            """
            INSERT OR REPLACE INTO task_results(
                task_id, visit_index, url, status, outbound_ip, user_agent,
                dwell_seconds, clicked, captcha_solved, trace_path, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (
                task_id,
                visit_index,
                f"https://example.com/visit-{visit_index}",
                status,
                "203.0.113.7",
                WECHAT_ANDROID_UA,
                9.0,
                1,
                0,
                "2026-11-23T13:00:02+08:00",
            ),
        )

# --------------------------------------------------------------------------- #
# 1. lifespan：创建/启动/停止 TaskSupervisor，并做重启恢复
# --------------------------------------------------------------------------- #


def test_lifespan_starts_supervisor_and_recovers_interrupted(tmp_path: Path) -> None:
    """lifespan 创建真实 TaskSupervisor(settings)：start 把残留活动态标 interrupted，stop 回收。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    queued_id = supervisor_mod.create_task_row(
        spec=make_spec(), db_path=settings.db_path, status=TaskState.QUEUED
    )
    running_id = supervisor_mod.create_task_row(
        spec=make_spec(), db_path=settings.db_path, status=TaskState.RUNNING
    )

    application = create_app(settings)
    with TestClient(application, raise_server_exceptions=False) as client:
        supervisor = application.state.supervisor
        assert isinstance(supervisor, TaskSupervisor)
        assert supervisor.is_running is True
        for task_id in (queued_id, running_id):
            record = supervisor.get_task(task_id)
            assert record is not None
            assert record.status is TaskState.INTERRUPTED
            assert record.finished_at, "重启恢复必须写 finished_at"
            assert record.error_message
        # 健康检查能看到调度器就绪后的队列/运行计数（无活动任务）
        health = client.get("/healthz").json()["data"]
        assert health["queue_depth"] == 0
    assert supervisor.is_running is False
    storage.close_connections()


# --------------------------------------------------------------------------- #
# 2. POST /tasks：202 + 链接、scope、校验、dry_run、幂等、wait
# --------------------------------------------------------------------------- #


def test_create_task_returns_202_with_links(tmp_path: Path) -> None:
    """创建任务：202 + task_id + poll_url/stream_url（5.3 节样例）。"""
    with running_app(tmp_path) as (client, settings, _fake):
        response = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=admin_headers(settings)
        )

    assert response.status_code == 202
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["message"] == "queued"
    assert body["err_code"] is None
    assert response.headers["X-Request-Id"] == body["request_id"]

    data = body["data"]
    task_id = data["task_id"]
    assert task_id.startswith("tsk_")
    assert data["status"] == "queued"
    assert data["planned_visits"] == 3
    assert data["tag"] == "api"
    assert data["created_at"]
    assert data["expires_at"]
    assert data["poll_url"] == f"/api/v1/tasks/{task_id}"
    assert data["stream_url"] == f"/api/v1/tasks/{task_id}/events"
    assert data["results_url"] == f"/api/v1/tasks/{task_id}/results"
    assert data["cancel_url"] == f"/api/v1/tasks/{task_id}/cancel"
    assert data["replayed"] is False


def test_create_task_requires_tasks_write_scope(tmp_path: Path) -> None:
    """缺 tasks:write 返回 403 forbidden_scope（带 required_scopes）。"""
    with running_app(tmp_path) as (client, settings, _fake):
        forbidden = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(),
            headers=scoped_headers(settings, ["tasks:read"]),
        )
        allowed = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=admin_headers(settings)
        )

    assert forbidden.status_code == 403
    body = forbidden.json()
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["tasks:write"]
    assert allowed.status_code == 202


def test_create_task_validation_errors_use_invalid_spec(tmp_path: Path) -> None:
    """spec 非法（超限/未知字段/坏 URL）统一 422 invalid_spec + data.fields[]。"""
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        too_many = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(visits={"task_count": 21}),
            headers=headers,
        )
        extra_field = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(unknown_field=True),
            headers=headers,
        )
        bad_url = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(target={"url": "ftp://example.com/x"}),
            headers=headers,
        )

    assert too_many.status_code == 422
    body = too_many.json()
    assert body["err_code"] == "invalid_spec"
    assert any("task_count" in item["field"] for item in body["data"]["fields"])

    assert extra_field.status_code == 422
    assert extra_field.json()["err_code"] == "invalid_spec"

    assert bad_url.status_code == 422
    assert bad_url.json()["err_code"] == "invalid_spec"


def test_create_task_dry_run_creates_pollable_task(tmp_path: Path) -> None:
    """dry_run=true 按正常任务创建：202 + task_id + poll_url，可轮询到 succeeded 且结果为空。"""
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        response = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(dry_run=True),
            headers=headers,
        )
        task_id = response.json()["data"]["task_id"]
        pending = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()["data"]

        # 子进程执行引擎的 dry_run 分支：只生成计划，不启动浏览器 -> succeeded + 无结果
        fake.finish(task_id, TaskState.SUCCEEDED, summary={"dry_run": True})
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()["data"]
        results = client.get(f"/api/v1/tasks/{task_id}/results", headers=headers)
        listing = client.get("/api/v1/tasks", headers=headers).json()["data"]

    assert response.status_code == 202
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["task_id"].startswith("tsk_")
    assert data["status"] == "queued"
    assert data["dry_run"] is True
    assert data["poll_url"] == f"/api/v1/tasks/{task_id}"
    assert data["stream_url"] == f"/api/v1/tasks/{task_id}/events"

    assert pending["dry_run"] is True
    assert pending["status"] in {"queued", "preparing", "running"}

    assert detail["status"] == "succeeded"
    assert detail["dry_run"] is True
    assert detail["summary"]["dry_run"] is True

    assert results.status_code == 200
    results_data = results.json()["data"]
    assert results_data["results"] == [], "dry_run 任务不应产生访问结果"
    assert results_data["total"] == 0
    assert listing["total"] == 1, "dry_run 必须落一条可查询任务行"

    # dry_run 作为 spec 字段透传给调度层（不再短路成 preview）
    submitted = [payload for name, payload in fake.calls if name == "submit"]
    assert submitted and submitted[0].dry_run is True


def test_dry_run_idempotency_and_wait(tmp_path: Path) -> None:
    """幂等键与 ?wait=N 对 dry_run 任务同样生效（重放 200 同一 id、wait 到点返回 200）。"""
    with running_app(tmp_path, auto_finish=0.05) as (client, settings, _fake):
        key_headers = {**admin_headers(settings), "Idempotency-Key": "dry-run-001"}
        first = client.post(
            "/api/v1/tasks", json=make_spec_payload(dry_run=True), headers=key_headers
        )
        replay = client.post(
            "/api/v1/tasks?wait=3",
            json=make_spec_payload(dry_run=True),
            headers=key_headers,
        )
        waited = client.post(
            "/api/v1/tasks?wait=3",
            json=make_spec_payload(dry_run=True),
            headers={**admin_headers(settings), "Idempotency-Key": "dry-run-002"},
        )
        listing = client.get("/api/v1/tasks", headers=admin_headers(settings)).json()[
            "data"
        ]

    assert first.status_code == 202
    first_id = first.json()["data"]["task_id"]
    assert replay.status_code == 200
    assert replay.json()["data"]["task_id"] == first_id
    assert replay.json()["data"]["replayed"] is True
    assert waited.status_code == 200
    assert waited.json()["data"]["status"] == "succeeded"
    assert waited.json()["data"]["dry_run"] is True
    assert listing["total"] == 2


def test_dry_run_runs_via_supervisor_subprocess_without_browser(
    tmp_path: Path, monkeypatch
) -> None:
    """真实 supervisor + 真实 engine：dry_run 任务在子进程执行且不启动浏览器。"""
    # 把 Playwright 浏览器目录指向空目录：若真的准备启动浏览器会失败，dry_run 仍应成功
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))
    settings = make_settings(tmp_path)
    (tmp_path / "DeviceDataDecode.json").write_text(
        json.dumps(device_config_payload(), ensure_ascii=False), encoding="utf-8"
    )
    application = create_app(settings)
    dry_run_payload = make_spec_payload(
        dry_run=True,
        visits={"task_count": 1},
        dwell={"min_seconds": 1, "max_seconds": 1},
        interval={"min_seconds": 0, "max_seconds": 0},
    )
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            headers = admin_headers(settings)
            created = client.post(
                "/api/v1/tasks", json=dry_run_payload, headers=headers
            )
            task_id = created.json()["data"]["task_id"]

            deadline = time.monotonic() + 60.0
            detail = created.json()["data"]
            while time.monotonic() < deadline:
                detail = client.get(
                    f"/api/v1/tasks/{task_id}", headers=headers
                ).json()["data"]
                if detail["status"] in {
                    "succeeded",
                    "failed",
                    "cancelled",
                    "timed_out",
                    "interrupted",
                }:
                    break
                time.sleep(0.1)

            events = client.get(
                f"/api/v1/tasks/{task_id}/events?format=json", headers=headers
            ).json()["data"]
            results = client.get(
                f"/api/v1/tasks/{task_id}/results", headers=headers
            ).json()["data"]
    finally:
        storage.close_connections()

    assert created.status_code == 202
    assert detail["status"] == "succeeded", detail.get("error")
    assert detail["dry_run"] is True
    assert detail["progress"]["completed_visits"] == 0, "dry_run 不执行任何一轮访问"
    event_types = [event["type"] for event in events["events"]]
    assert "task.started" in event_types, "必须走 supervisor 子进程（task.started）"
    assert "task.succeeded" in event_types, "子进程必须落终态事件"
    assert events["terminal"] is True
    assert results["results"] == []
    assert results["total"] == 0


def test_repeated_dry_run_subprocesses_do_not_leak_enqueue_sinks(
    tmp_path: Path, monkeypatch
) -> None:
    """T16 回归：同一 app 内连续 5 个 dry_run 子进程任务全部成功，且子进程不再创建
    enqueue=True 的 loguru sink（每个 enqueue sink 都会建 POSIX 信号量，长跑会 ENOSPC）。

    断言点：
    1. 5 个任务全部 succeeded（期间任何 ENOSPC 都会让子进程落 failed）；
    2. 每个子进程日志都含 task_child=True / file_sink_enqueue=False，且无 ENOSPC 字样；
    3. 父进程环境不残留 KUNKUN_TASK_CHILD（spawn 标记只在 start() 期间设置）；
    4. 任务结束后没有残留的 kunkun-task-* 子进程。
    """
    monkeypatch.delenv("KUNKUN_TASK_CHILD", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))
    # 5 个任务 + 轮询会超过默认 60 次/分钟控制面限流；该用例只验证子进程资源，关闭限流
    settings = make_settings(tmp_path, rate_limit_per_minute=0)
    (tmp_path / "DeviceDataDecode.json").write_text(
        json.dumps(device_config_payload(), ensure_ascii=False), encoding="utf-8"
    )
    application = create_app(settings)
    dry_run_payload = make_spec_payload(
        dry_run=True,
        visits={"task_count": 1},
        dwell={"min_seconds": 1, "max_seconds": 1},
        interval={"min_seconds": 0, "max_seconds": 0},
    )
    task_ids: list[str] = []
    terminal_states = {
        "succeeded",
        "failed",
        "cancelled",
        "timed_out",
        "interrupted",
    }
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            headers = admin_headers(settings)
            for index in range(5):
                created = client.post(
                    "/api/v1/tasks", json=dry_run_payload, headers=headers
                )
                assert created.status_code == 202, created.text
                task_id = created.json()["data"]["task_id"]
                task_ids.append(task_id)
                deadline = time.monotonic() + 60.0
                detail = created.json()["data"]
                while time.monotonic() < deadline:
                    detail = client.get(
                        f"/api/v1/tasks/{task_id}", headers=headers
                    ).json()["data"]
                    if detail["status"] in terminal_states:
                        break
                    time.sleep(0.05)
                assert detail["status"] == "succeeded", (
                    f"第 {index + 1} 个 dry_run 子进程任务失败: "
                    f"status={detail['status']} error={detail.get('error')}"
                )
                assert detail["dry_run"] is True
                events = client.get(
                    f"/api/v1/tasks/{task_id}/events?format=json", headers=headers
                ).json()["data"]["events"]
                assert "task.started" in [event["type"] for event in events]
    finally:
        storage.close_connections()

    # 2. 每个子进程日志都证明 child 标记生效 + enqueue 已关闭 + 无 ENOSPC
    for task_id in task_ids:
        log_path = settings.data_dir / "runs" / task_id / "logs" / "runner.log"
        assert log_path.is_file(), f"缺少子进程任务日志: {log_path}"
        log_text = log_path.read_text(encoding="utf-8")
        assert "task_child=True" in log_text
        assert "file_sink_enqueue=False" in log_text
        assert "No space left on device" not in log_text
        assert "ENOSPC" not in log_text

    # 3. spawn 标记不得泄漏到父进程环境
    assert "KUNKUN_TASK_CHILD" not in os.environ

    # 4. 子进程都已 join/close，没有残留的 kunkun-task-* 进程
    leftovers = [
        child
        for child in multiprocessing.active_children()
        if child.name.startswith("kunkun-task-")
    ]
    assert leftovers == [], f"存在未回收的任务子进程: {leftovers}"


def test_task_child_env_disables_logtools_enqueue_sink(monkeypatch) -> None:
    """T16 单元证据：只有 KUNKUN_TASK_CHILD=1 的进程才关闭 loguru enqueue sink。

    主进程（GUI / API 服务）保持 enqueue=True，日志行为与之前一致；子进程 0 个
    enqueue handler（不会创建 multiprocessing.Queue / POSIX 信号量）。
    """
    import libs.logtools as logtools

    monkeypatch.delenv("KUNKUN_TASK_CHILD", raising=False)
    # 主进程：GUI / 服务进程行为不变
    assert logtools.TASK_CHILD_ENV == "KUNKUN_TASK_CHILD"
    assert logtools.is_task_child_process() is False
    assert logtools.TASK_FILE_LOG_ENQUEUE is True
    parent_handlers = list(loguru_logger._core.handlers.values())
    assert any(getattr(handler, "_enqueue", False) for handler in parent_handlers), (
        "主进程必须保留 enqueue=True 的文件 sink（GUI/服务日志行为不变）"
    )

    # 任务子进程：同样 import libs.logtools，但标记存在 -> enqueue=False
    child_script = (
        "import json\n"
        "from loguru import logger\n"
        "from libs.logtools import TASK_FILE_LOG_ENQUEUE, is_task_child_process\n"
        "handlers = list(logger._core.handlers.values())\n"
        "print(json.dumps({\n"
        "    'child': is_task_child_process(),\n"
        "    'flag': TASK_FILE_LOG_ENQUEUE,\n"
        "    'enqueue_handlers': sum(\n"
        "        1 for handler in handlers if getattr(handler, '_enqueue', False)\n"
        "    ),\n"
        "}))\n"
    )
    project_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["KUNKUN_TASK_CHILD"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", child_script],
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload == {"child": True, "flag": False, "enqueue_handlers": 0}
    # 子进程里设置的环境变量不会反向影响父进程
    assert "KUNKUN_TASK_CHILD" not in os.environ


def test_idempotency_key_replays_same_task(tmp_path: Path) -> None:
    """同 Idempotency-Key + 同 spec：首次 202、重放 200 且同一 task_id；不同 spec 422。"""
    headers_key = {"Idempotency-Key": "order-2026-11-23-001"}
    with running_app(tmp_path) as (client, settings, _fake):
        headers = {**admin_headers(settings), **headers_key}
        first = client.post("/api/v1/tasks", json=make_spec_payload(), headers=headers)
        second = client.post("/api/v1/tasks", json=make_spec_payload(), headers=headers)
        conflict = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(scan_mode="qq"),
            headers=headers,
        )
        listing = client.get("/api/v1/tasks", headers=admin_headers(settings)).json()

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["message"] == "replayed"
    first_id = first.json()["data"]["task_id"]
    assert second.json()["data"]["task_id"] == first_id
    assert second.json()["data"]["replayed"] is True
    assert listing["data"]["total"] == 1, "幂等重放不能重复建任务"

    assert conflict.status_code == 422
    body = conflict.json()
    assert body["err_code"] == "invalid_spec"
    assert body["data"]["fields"][0]["field"] == "Idempotency-Key"


def test_idempotency_key_length_is_validated(tmp_path: Path) -> None:
    """超长 Idempotency-Key 直接 422，避免无界写入映射表。"""
    with running_app(tmp_path) as (client, settings, _fake):
        response = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(),
            headers={**admin_headers(settings), "Idempotency-Key": "k" * 200},
        )

    assert response.status_code == 422
    assert response.json()["err_code"] == "invalid_spec"


def test_dry_run_still_validates_idempotency_key(tmp_path: Path) -> None:
    """非法幂等键在任务落库前就 422（参数优先校验，dry_run 任务同样适用）。"""
    with running_app(tmp_path) as (client, settings, fake):
        response = client.post(
            "/api/v1/tasks",
            json=make_spec_payload(dry_run=True),
            headers={**admin_headers(settings), "Idempotency-Key": "k" * 200},
        )
        assert fake.calls == []

    assert response.status_code == 422
    assert response.json()["err_code"] == "invalid_spec"


def test_wait_seconds_limits_and_sync_finish(tmp_path: Path) -> None:
    """?wait=N：上限 30（31 报 422）；wait=1 且任务已完成时返回 200。"""
    with running_app(tmp_path, auto_finish=0.05) as (client, settings, _fake):
        headers = admin_headers(settings)
        too_long = client.post(
            f"/api/v1/tasks?wait={tasks_module.MAX_WAIT_SECONDS + 1}",
            json=make_spec_payload(),
            headers=headers,
        )
        waited = client.post(
            "/api/v1/tasks?wait=3", json=make_spec_payload(), headers=headers
        )
        not_waited = client.post(
            "/api/v1/tasks?wait=0", json=make_spec_payload(), headers=headers
        )

    assert too_long.status_code == 422
    assert too_long.json()["err_code"] == "invalid_spec"

    assert waited.status_code == 200
    waited_body = waited.json()
    assert waited_body["message"] == "finished"
    assert waited_body["data"]["status"] == "succeeded"
    assert waited_body["data"]["finished_at"]

    assert not_waited.status_code == 202
    assert not_waited.json()["data"]["status"] == "queued"


def test_preview_endpoint_returns_plan_fast(tmp_path: Path) -> None:
    """POST /tasks/preview：200 + 计划（目标 <300ms），不创建任务、不启浏览器。"""
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        started = time.perf_counter()
        response = client.post(
            "/api/v1/tasks/preview", json=make_spec_payload(), headers=headers
        )
        wall_ms = int(round((time.perf_counter() - started) * 1000))
        listing = client.get("/api/v1/tasks", headers=headers).json()["data"]

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "preview"
    data = body["data"]
    assert data["dry_run"] is True
    assert data["estimated_visits"] == 3
    assert data["elapsed_ms"] < 300, "预览规划耗时必须 <300ms（计划书 5.3 节）"
    assert wall_ms < 300, f"预览端到端耗时 {wall_ms}ms 超过 300ms"
    assert data["spec_digest"] and len(data["spec_digest"]) == 64
    # planner 的设备 id 形如 wechat-<分组>-<任务序号>，1-20 轮内最多 3 条计划
    device_ids = {item["id"] for item in data["device_plan"]}
    assert device_ids and all(item.startswith("wechat-") for item in device_ids)
    assert 1 <= len(device_ids) <= 3
    assert all(item["user_agent"] for item in data["device_plan"])
    assert data["note"] and "不创建任务" in data["note"]
    assert listing["total"] == 0


def test_preview_empty_device_pool_returns_409(tmp_path: Path) -> None:
    """设备池为空时预览返回 409 device_pool_empty（不伪造计划）。"""
    empty_pool = {
        "schemaVersion": 2,
        "modes": {
            mode: {"android": [], "iphone": []}
            for mode in ("wechat", "browser", "qq", "soul")
        },
    }
    with running_app(tmp_path, device_payload=empty_pool) as (client, settings, _fake):
        response = client.post(
            "/api/v1/tasks/preview",
            json=make_spec_payload(),
            headers=admin_headers(settings),
        )

    assert response.status_code == 409
    body = response.json()
    assert body["err_code"] == "device_pool_empty"
    assert body["code"] == 409


# --------------------------------------------------------------------------- #
# 3. GET /tasks：过滤 + keyset 分页
# --------------------------------------------------------------------------- #


def test_list_tasks_filters_and_cursor_pagination(tmp_path: Path) -> None:
    """列表：status/tag 过滤、keyset cursor 分页、非法过滤参数 422。"""
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        task_ids: list[str] = []
        for index in range(5):
            response = client.post(
                "/api/v1/tasks",
                json=make_spec_payload(browser={"tag": f"tag-{index}"}),
                headers=headers,
            )
            task_ids.append(response.json()["data"]["task_id"])

        fake.finish(
            task_ids[0],
            TaskState.CANCELLED,
            error=TaskError.from_code(ErrCode.CANCELLED, "测试取消"),
        )
        fake.finish(
            task_ids[1],
            TaskState.FAILED,
            error=TaskError.from_code(ErrCode.INTERNAL_ERROR, "测试失败"),
        )

        page1 = client.get("/api/v1/tasks?limit=2", headers=headers).json()["data"]
        page2 = client.get(
            f"/api/v1/tasks?limit=2&cursor={page1['next_cursor']}", headers=headers
        ).json()["data"]
        page3 = client.get(
            f"/api/v1/tasks?limit=2&cursor={page2['next_cursor']}", headers=headers
        ).json()["data"]
        cancelled = client.get("/api/v1/tasks?status=cancelled", headers=headers).json()[
            "data"
        ]
        by_tag = client.get(
            "/api/v1/tasks?tag=tag-3", headers=headers
        ).json()["data"]
        bad_status = client.get("/api/v1/tasks?status=nope", headers=headers)
        bad_time = client.get(
            "/api/v1/tasks?created_after=not-a-time", headers=headers
        )

    assert page1["total"] == 5
    assert page1["count"] == 2 and page1["next_cursor"]
    assert page2["count"] == 2 and page2["next_cursor"]
    assert page3["count"] == 1 and page3["next_cursor"] is None
    seen = [
        item["task_id"]
        for page in (page1, page2, page3)
        for item in page["items"]
    ]
    assert sorted(seen) == sorted(task_ids), "分页必须覆盖全部任务且不重复"

    assert cancelled["total"] == 1
    assert cancelled["items"][0]["status"] == "cancelled"
    assert cancelled["items"][0]["error"]["code"] == "cancelled"
    assert by_tag["total"] == 1
    assert by_tag["items"][0]["tag"] == "tag-3"

    assert bad_status.status_code == 422
    assert bad_status.json()["err_code"] == "invalid_spec"
    assert bad_time.status_code == 422
    assert bad_time.json()["err_code"] == "invalid_spec"


def test_task_detail_progress_and_404(tmp_path: Path) -> None:
    """详情：状态/进度/摘要/链接齐全；未知任务 404 not_found。"""
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        created = client.post("/api/v1/tasks", json=make_spec_payload(), headers=headers)
        task_id = created.json()["data"]["task_id"]
        insert_result_row(settings.db_path, task_id, 1, status="succeeded")
        insert_result_row(settings.db_path, task_id, 2, status="failed")

        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        missing = client.get("/api/v1/tasks/tsk_does_not_exist", headers=headers)

    assert detail.status_code == 200
    data = detail.json()["data"]
    assert data["task_id"] == task_id
    assert data["status"] == "queued"
    assert data["spec_digest"] and len(data["spec_digest"]) == 64
    progress = data["progress"]
    assert progress["planned_visits"] == 3
    assert progress["completed_visits"] == 2
    assert progress["succeeded"] == 1
    assert progress["failed"] == 1
    assert progress["current_visit"] == 3
    assert data["summary"] is None
    assert data["error"] is None
    assert data["poll_url"] == f"/api/v1/tasks/{task_id}"

    assert missing.status_code == 404
    body = missing.json()
    assert body["err_code"] == "not_found"
    assert body["code"] == 404


# --------------------------------------------------------------------------- #
# 4. GET /tasks/{id}/events：JSON 增量 + SSE
# --------------------------------------------------------------------------- #


def test_events_json_incremental_and_resume(tmp_path: Path) -> None:
    """?format=json：since_seq / Limit-Event-ID 续传、next_seq 与 terminal 字段。"""
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        task_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]
        writer = supervisor_mod.SqliteTaskWriter(settings.db_path, task_id)
        writer.write_event(TaskEventType.TASK_STARTED, data={"pid": 1234})
        writer.write_event(
            TaskEventType.VISIT_COMPLETED,
            data={"visit_index": 1, "outbound_ip": "203.0.113.7"},
            visit_index=1,
        )

        page = client.get(
            f"/api/v1/tasks/{task_id}/events?format=json", headers=headers
        ).json()["data"]
        resumed = client.get(
            f"/api/v1/tasks/{task_id}/events?format=json&since_seq={page['next_seq']}",
            headers=headers,
        ).json()["data"]
        by_header = client.get(
            f"/api/v1/tasks/{task_id}/events?format=json",
            headers={**headers, "Last-Event-ID": "2"},
        ).json()["data"]
        bad_format = client.get(
            f"/api/v1/tasks/{task_id}/events?format=xml", headers=headers
        )
        bad_header = client.get(
            f"/api/v1/tasks/{task_id}/events?format=json",
            headers={**headers, "Last-Event-ID": "abc"},
        )
        missing = client.get(
            "/api/v1/tasks/tsk_missing/events?format=json", headers=headers
        )

    assert page["count"] == 3, "queued + started + visit.completed"
    assert page["since_seq"] == 0
    assert page["next_seq"] == 3
    assert page["terminal"] is False
    assert [event["type"] for event in page["events"]] == [
        "task.queued",
        "task.started",
        "visit.completed",
    ]
    assert page["events"][1]["data"]["pid"] == 1234
    assert page["events"][2]["data"]["outbound_ip"] == "203.0.113.7"

    assert resumed["count"] == 0
    assert resumed["next_seq"] == page["next_seq"]
    assert by_header["count"] == 1
    assert by_header["events"][0]["seq"] == 3

    assert bad_format.status_code == 422
    assert bad_header.status_code == 422
    assert bad_header.json()["err_code"] == "invalid_spec"
    assert missing.status_code == 404


def test_events_sse_stream_frames_and_terminal_end(tmp_path: Path) -> None:
    """SSE：帧为 event/id/data 三段，终态事件后自动结束（不会挂住）。"""
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        task_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]
        fake.finish(task_id, TaskState.SUCCEEDED, summary={"outbound_ips": ["203.0.113.7"]})

        response = client.get(f"/api/v1/tasks/{task_id}/events", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    text = response.text
    assert "event: task.succeeded" in text
    assert "id: 2" in text
    assert "data: {" in text
    assert '"task_id":"' + task_id + '"' in text


def test_events_sse_uses_last_event_id(tmp_path: Path, monkeypatch) -> None:
    """SSE 续传：Last-Event-ID 会作为 since_seq 传给 events.sse_stream。"""
    captured: dict[str, Any] = {}

    async def fake_stream(task_id: str, since_seq: int = 0, **_kwargs: Any):
        captured["task_id"] = task_id
        captured["since_seq"] = since_seq
        yield "event: heartbeat\ndata: {}\n\n"

    monkeypatch.setattr(tasks_module, "sse_stream", fake_stream)
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        task_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]
        response = client.get(
            f"/api/v1/tasks/{task_id}/events",
            headers={**headers, "Last-Event-ID": "7"},
        )

    assert response.status_code == 200
    assert captured["task_id"] == task_id
    assert captured["since_seq"] == 7
    assert "event: heartbeat" in response.text


# --------------------------------------------------------------------------- #
# 5. cancel / retry
# --------------------------------------------------------------------------- #


def test_cancel_is_idempotent_and_scoped(tmp_path: Path) -> None:
    """取消幂等：首次 cancelled，再次返回 already_terminal；缺 scope 403。"""
    with running_app(tmp_path) as (client, settings, _fake):
        headers = admin_headers(settings)
        task_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]

        first = client.post(f"/api/v1/tasks/{task_id}/cancel", headers=headers)
        second = client.post(f"/api/v1/tasks/{task_id}/cancel", headers=headers)
        forbidden = client.post(
            f"/api/v1/tasks/{task_id}/cancel",
            headers=scoped_headers(settings, ["tasks:read"]),
        )
        missing = client.post(
            "/api/v1/tasks/tsk_missing/cancel", headers=headers
        )

    assert first.status_code == 200
    assert first.json()["data"]["status"] == "cancelled"
    assert first.json()["data"]["already_terminal"] is False
    assert first.json()["data"]["error"]["code"] == "cancelled"

    assert second.status_code == 200
    assert second.json()["data"]["status"] == "cancelled"
    assert second.json()["data"]["already_terminal"] is True

    assert forbidden.status_code == 403
    assert forbidden.json()["data"]["required_scopes"] == ["tasks:write"]
    assert missing.status_code == 404
    assert missing.json()["err_code"] == "not_found"


def test_retry_creates_new_task_id(tmp_path: Path) -> None:
    """retry：终态任务复制 spec 生成新 task_id；活动任务 422；未知任务 404。"""
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        original_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]
        fake.finish(original_id, TaskState.SUCCEEDED, summary={"completed_visits": 3})

        retried = client.post(f"/api/v1/tasks/{original_id}/retry", headers=headers)
        active_id = retried.json()["data"]["task_id"]
        not_terminal = client.post(
            f"/api/v1/tasks/{active_id}/retry", headers=headers
        )
        missing = client.post("/api/v1/tasks/tsk_missing/retry", headers=headers)

    assert retried.status_code == 202
    data = retried.json()["data"]
    assert data["task_id"].startswith("tsk_")
    assert data["task_id"] != original_id, "retry 必须生成新 task_id"
    assert data["retried_from"] == original_id
    assert data["status"] == "queued"

    assert not_terminal.status_code == 422
    assert not_terminal.json()["err_code"] == "invalid_spec"
    assert missing.status_code == 404


# --------------------------------------------------------------------------- #
# 6. 调度层异常 -> 稳定 err_code（不新增错误码）
# --------------------------------------------------------------------------- #


def test_supervisor_errors_map_to_stable_err_codes(tmp_path: Path) -> None:
    """queue_full 429 / not_found 404 / invalid_spec 422 都由 supervisor 异常映射而来。"""
    stable_codes = {code.value for code in ErrCode}
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        task_id = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        ).json()["data"]["task_id"]

        fake.submit_error = QueueFullError(100, 100)
        queued_full = client.post(
            "/api/v1/tasks", json=make_spec_payload(), headers=headers
        )
        fake.submit_error = None

        fake.get_error = TaskNotFoundError(task_id)
        detail_404 = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        fake.get_error = None

        fake.retry_error = TaskNotTerminalError(task_id, TaskState.RUNNING)
        retry_422 = client.post(f"/api/v1/tasks/{task_id}/retry", headers=headers)
        fake.retry_error = None

    assert queued_full.status_code == 429
    full_body = queued_full.json()
    assert full_body["err_code"] == "queue_full"
    assert full_body["code"] == 429
    assert full_body["data"]["queue_depth"] == 100
    assert full_body["data"]["queue_size"] == 100
    assert full_body["data"]["retriable"] is True

    assert detail_404.status_code == 404
    assert detail_404.json()["err_code"] == "not_found"

    assert retry_422.status_code == 422
    assert retry_422.json()["err_code"] == "invalid_spec"

    for body in (full_body, detail_404.json(), retry_422.json()):
        assert body["err_code"] in stable_codes, "不得新增 err_code"


# --------------------------------------------------------------------------- #
# 7. 路由走 app.state.supervisor + OpenAPI 不含占位路由
# --------------------------------------------------------------------------- #


def test_task_routes_use_app_state_supervisor(tmp_path: Path) -> None:
    """任务端点通过 app.state.supervisor 执行（提交/查询/取消都记录调用）。"""
    with running_app(tmp_path) as (client, settings, fake):
        headers = admin_headers(settings)
        created = client.post("/api/v1/tasks", json=make_spec_payload(), headers=headers)
        task_id = created.json()["data"]["task_id"]
        client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        client.post(f"/api/v1/tasks/{task_id}/cancel", headers=headers)

        assert client.app.state.supervisor is fake
        called = [name for name, _payload in fake.calls]
        assert "submit" in called
        assert "get_task" in called
        assert "cancel" in called
        assert fake.started is True


def test_openapi_lists_real_task_endpoints_only(tmp_path: Path) -> None:
    """OpenAPI：真实任务端点齐全、带中文 summary，且不含任何内部占位路径。"""
    with running_app(tmp_path) as (client, _settings, _fake):
        schema = client.get("/api/v1/openapi.json").json()

    paths = schema["paths"]
    assert [path for path in paths if path.startswith("/api/v1/_")] == []
    for path in (
        "/api/v1/tasks",
        "/api/v1/tasks/preview",
        "/api/v1/tasks/{task_id}",
        "/api/v1/tasks/{task_id}/events",
        "/api/v1/tasks/{task_id}/results",
        "/api/v1/tasks/{task_id}/cancel",
        "/api/v1/tasks/{task_id}/retry",
        "/api/v1/artifacts/{artifact_id}",
    ):
        assert path in paths, f"OpenAPI 缺少 {path}"
    for path, operations in paths.items():
        for method, operation in operations.items():
            if method not in {"get", "post", "put", "delete", "patch"}:
                continue
            summary = operation.get("summary") or ""
            assert any("一" <= char <= "鿿" for char in summary), (
                f"{method.upper()} {path} 缺少中文 summary"
            )
