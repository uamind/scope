"""T7 事件流单元测试（计划书 4.4 / 7.5 / 9.1 节）。

覆盖验收口径：

- `append_event` 在单任务内 seq 从 1 严格递增（含多线程并发写）；
- `iter_events(since_seq=...)` 可续传、可 limit 分页；
- `sse_stream` 输出 `event:` / `id:` / `data:` 三段帧，终态后自动结束，
  活动任务无事件时输出 `event: heartbeat` 心跳；
- webhook：`X-Kunkun-Signature: sha256=<HMAC-SHA256(secret, body)>` 正确，
  失败按 1s/4s/16s 重试 3 次（共 4 次尝试），最终失败只追加 `callback_failed` 事件，
  不修改 tasks 行（状态/updated_at/error 均不变）。

所有 webhook 用例使用 `httpx.MockTransport`，不产生真实网络请求；sleep 用假函数注入，
不真实等待退避时间。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from api_service import storage
from api_service.config import APISettings
from api_service.events import (
    DEFAULT_WEBHOOK_BACKOFF_SECONDS,
    SSE_CONTENT_TYPE,
    SSE_HEADERS,
    WEBHOOK_SECRET_ENV,
    WEBHOOK_SIGNATURE_HEADER,
    TaskEventRecord,
    append_event,
    build_heartbeat_frame,
    deliver_webhook,
    find_terminal_event,
    format_sse_frame,
    iter_events,
    latest_event,
    sign_webhook_body,
    sse_stream,
    validate_callback_url,
)
from api_service.supervisor import create_task_row, get_task_record, update_task_status
from libs.kunkun_engine.spec import TaskSpec, TaskState

# --------------------------------------------------------------------------- #
# 测试辅助
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


def build_spec(callback_url: str | None = None) -> TaskSpec:
    """构造一个合法的 TaskSpec；callback_url 可选（webhook 用例使用）。"""
    payload: dict[str, Any] = {
        "target": {"url": "https://example.com/landing"},
        "browser": {"tag": "t7-events"},
    }
    if callback_url is not None:
        payload["output"] = {"callback_url": callback_url}
    return TaskSpec.model_validate(payload)


def create_task(
    settings: APISettings,
    *,
    callback_url: str | None = None,
    status: TaskState | None = None,
    summary: dict[str, Any] | None = None,
) -> str:
    """插入一行任务（可选直接落终态），返回 task_id。"""
    task_id = create_task_row(
        spec=build_spec(callback_url), db_path=settings.db_path
    )
    if status is not None:
        update_task_status(
            task_id,
            status,
            db_path=settings.db_path,
            summary=summary if summary is not None else {"planned_visits": 1},
        )
    return task_id


def event_types(settings: APISettings, task_id: str) -> list[str]:
    """返回任务事件类型列表（按 seq 升序）。"""
    return [event.type for event in iter_events(task_id, db_path=settings.db_path)]


def parse_sse_frame(frame: str) -> dict[str, Any]:
    """解析一帧 SSE：返回 {event/id/data/...} 与原始文本（data 不自动 JSON 化）。"""
    assert isinstance(frame, str)
    assert frame.endswith("\n\n"), f"SSE 帧必须以空行结尾: {frame!r}"
    fields: dict[str, str] = {}
    for line in frame[:-2].split("\n"):
        name, separator, value = line.partition(": ")
        assert separator == ": ", f"SSE 行必须形如 'field: value': {line!r}"
        assert name in {"event", "id", "data"}, f"未知 SSE 字段: {name!r}"
        assert name not in fields, f"SSE 字段重复: {name!r}"
        fields[name] = value
    return fields


@pytest.fixture
def settings(tmp_path: Path) -> APISettings:
    """每个用例独立 tmp DB，并保证结束时关闭连接。"""
    resolved = make_settings(tmp_path)
    storage.init_db(resolved.db_path)
    try:
        yield resolved
    finally:
        storage.close_connections(resolved.db_path)


# --------------------------------------------------------------------------- #
# 1. append_event / seq / since_seq
# --------------------------------------------------------------------------- #


def test_append_event_assigns_strictly_increasing_seq(settings: APISettings) -> None:
    """单任务内 seq 从 1 开始严格递增，事件字段（at/phase/data）完整落库。"""
    task_id = create_task(settings)
    seqs = [
        append_event(task_id, "task.queued", {"queue_position": 1}, db_path=settings.db_path),
        append_event(
            task_id,
            "task.phase",
            {"phase": "running"},
            phase="running",
            db_path=settings.db_path,
        ),
        append_event(
            task_id,
            "visit.completed",
            {"visit_index": 1, "outbound_ip": "203.0.113.7"},
            phase="running",
            visit_index=1,
            db_path=settings.db_path,
        ),
    ]
    assert seqs == [1, 2, 3]

    events = list(iter_events(task_id, db_path=settings.db_path))
    assert [event.seq for event in events] == [1, 2, 3]
    assert [event.type for event in events] == [
        "task.queued",
        "task.phase",
        "visit.completed",
    ]
    assert all(event.task_id == task_id for event in events)
    assert all(event.at for event in events)
    assert events[2].phase == "running"
    assert events[2].visit_index == 1
    assert events[2].data["outbound_ip"] == "203.0.113.7"


def test_append_event_is_atomic_across_threads(settings: APISettings) -> None:
    """并发写事件时 seq 仍连续且不重复（BEGIN IMMEDIATE 串行化）。"""
    task_id = create_task(settings)
    workers = 4
    per_worker = 5
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for item in range(per_worker):
                append_event(
                    task_id,
                    "visit.started",
                    {"thread": index, "item": item},
                    db_path=settings.db_path,
                )
        except BaseException as exc:  # noqa: BLE001 - 测试需要收集线程异常
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(worker, range(workers)))

    assert errors == []
    seqs = [event.seq for event in iter_events(task_id, db_path=settings.db_path)]
    assert seqs == list(range(1, workers * per_worker + 1))


def test_iter_events_since_seq_resume_and_limit(settings: APISettings) -> None:
    """since_seq 续传：只返回 seq > since_seq 的事件；limit 控制分页。"""
    task_id = create_task(settings)
    for index in range(5):
        append_event(task_id, "task.phase", {"index": index}, db_path=settings.db_path)

    resumed = list(iter_events(task_id, 2, db_path=settings.db_path))
    assert [event.seq for event in resumed] == [3, 4, 5]
    assert [event.data["index"] for event in resumed] == [2, 3, 4]

    assert list(iter_events(task_id, 5, db_path=settings.db_path)) == []
    assert [event.seq for event in iter_events(task_id, 0, limit=2, db_path=settings.db_path)] == [1, 2]
    assert latest_event(task_id, settings.db_path).seq == 5  # type: ignore[union-attr]
    assert find_terminal_event(task_id, settings.db_path) is None


def test_event_record_sse_frame_and_heartbeat_format(settings: APISettings) -> None:
    """TaskEventRecord 渲染的 event/id/data 三段与心跳帧格式可解析。"""
    task_id = create_task(settings)
    append_event(
        task_id,
        "visit.completed",
        {"visit_index": 1},
        phase="running",
        visit_index=1,
        db_path=settings.db_path,
    )
    record = latest_event(task_id, settings.db_path)
    assert record is not None
    frame = format_sse_frame(record)
    parsed = parse_sse_frame(frame)
    assert parsed["event"] == "visit.completed"
    assert parsed["id"] == "1"
    payload = json.loads(parsed["data"])
    assert payload == {
        "seq": 1,
        "task_id": task_id,
        "at": record.at,
        "type": "visit.completed",
        "data": {"visit_index": 1},
    }
    assert frame == record.to_sse_frame()

    heartbeat = parse_sse_frame(build_heartbeat_frame("2026-11-23T13:02:15+08:00"))
    assert heartbeat["event"] == "heartbeat"
    assert "id" not in heartbeat
    assert json.loads(heartbeat["data"]) == {"at": "2026-11-23T13:02:15+08:00"}


# --------------------------------------------------------------------------- #
# 2. SSE 流
# --------------------------------------------------------------------------- #


def test_sse_stream_emits_three_part_frames_and_stops_on_terminal(
    settings: APISettings,
) -> None:
    """终态任务：SSE 依次发出全部事件（event/id/data 三段），终态后生成器结束。"""
    task_id = create_task(settings)
    append_event(task_id, "task.queued", {"queue_position": 1}, db_path=settings.db_path)
    append_event(
        task_id,
        "task.phase",
        {"phase": "visits"},
        phase="visits",
        db_path=settings.db_path,
    )
    update_task_status(
        task_id, TaskState.SUCCEEDED, db_path=settings.db_path, summary={"planned_visits": 1}
    )
    append_event(
        task_id,
        "task.succeeded",
        {"summary": {"planned_visits": 1}, "error": None},
        phase="finalizing",
        db_path=settings.db_path,
    )

    async def scenario() -> list[str]:
        return [
            frame
            async for frame in sse_stream(
                task_id,
                db_path=settings.db_path,
                poll_interval=0.01,
                heartbeat_seconds=0.05,
            )
        ]

    frames = asyncio.run(scenario())
    assert len(frames) == 3
    parsed = [parse_sse_frame(frame) for frame in frames]
    assert [item["event"] for item in parsed] == [
        "task.queued",
        "task.phase",
        "task.succeeded",
    ]
    assert [item["id"] for item in parsed] == ["1", "2", "3"]
    assert all(json.loads(item["data"])["task_id"] == task_id for item in parsed)
    # 终态事件后流自动结束（不会多出心跳帧）
    assert "heartbeat" not in [item["event"] for item in parsed]
    # T8 直接复用的响应头常量
    assert SSE_CONTENT_TYPE.startswith("text/event-stream")
    assert SSE_HEADERS["Content-Type"] == SSE_CONTENT_TYPE
    assert SSE_HEADERS["Cache-Control"] == "no-cache"


def test_sse_stream_since_seq_resume(settings: APISettings) -> None:
    """SSE 从 since_seq 之后续传，不重复已消费的事件。"""
    task_id = create_task(settings)
    for index in range(3):
        append_event(task_id, "task.phase", {"index": index}, db_path=settings.db_path)
    update_task_status(task_id, TaskState.SUCCEEDED, db_path=settings.db_path)
    append_event(task_id, "task.succeeded", {"summary": None, "error": None}, db_path=settings.db_path)

    async def scenario() -> list[str]:
        return [
            frame
            async for frame in sse_stream(
                task_id,
                1,
                db_path=settings.db_path,
                poll_interval=0.01,
                heartbeat_seconds=0.05,
            )
        ]

    parsed = [parse_sse_frame(frame) for frame in asyncio.run(scenario())]
    assert [item["id"] for item in parsed] == ["2", "3", "4"]
    assert parsed[-1]["event"] == "task.succeeded"


def test_sse_stream_emits_heartbeat_for_active_task(settings: APISettings) -> None:
    """活动任务且无新事件时，按 heartbeat_seconds 输出心跳帧（无 id、data 带 at）。"""
    task_id = create_task(settings)

    async def scenario() -> str:
        generator = sse_stream(
            task_id,
            db_path=settings.db_path,
            heartbeat_seconds=0.05,
            poll_interval=0.01,
        )
        try:
            return await asyncio.wait_for(generator.__anext__(), timeout=2.0)
        finally:
            await generator.aclose()

    frame = asyncio.run(scenario())
    parsed = parse_sse_frame(frame)
    assert parsed["event"] == "heartbeat"
    assert "id" not in parsed
    assert json.loads(parsed["data"])["at"]


def test_sse_stream_delivers_live_events_then_terminal(settings: APISettings) -> None:
    """SSE 持续轮询：先发历史事件，再发新追加事件，终态后自然结束。"""
    task_id = create_task(settings)
    append_event(task_id, "task.queued", {"queue_position": 1}, db_path=settings.db_path)

    async def scenario() -> list[str]:
        generator = sse_stream(
            task_id,
            db_path=settings.db_path,
            heartbeat_seconds=5.0,
            poll_interval=0.01,
        )
        frames: list[str] = []
        try:
            first = await asyncio.wait_for(generator.__anext__(), timeout=2.0)
            frames.append(first)
            assert parse_sse_frame(first)["id"] == "1"

            # 流开启后追加的事件应被后续轮询发出
            append_event(
                task_id,
                "visit.completed",
                {"visit_index": 1},
                phase="running",
                visit_index=1,
                db_path=settings.db_path,
            )
            second = await asyncio.wait_for(generator.__anext__(), timeout=2.0)
            frames.append(second)
            assert parse_sse_frame(second)["event"] == "visit.completed"

            update_task_status(
                task_id,
                TaskState.SUCCEEDED,
                db_path=settings.db_path,
                summary={"planned_visits": 1},
            )
            append_event(
                task_id,
                "task.succeeded",
                {"summary": {"planned_visits": 1}, "error": None},
                db_path=settings.db_path,
            )
            third = await asyncio.wait_for(generator.__anext__(), timeout=2.0)
            frames.append(third)
            assert parse_sse_frame(third)["event"] == "task.succeeded"

            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(generator.__anext__(), timeout=2.0)
        finally:
            await generator.aclose()
        return frames

    assert len(asyncio.run(scenario())) == 3


def test_sse_stream_ends_when_task_already_terminal_without_events(
    settings: APISettings,
) -> None:
    """终态任务即使没有事件，SSE 也不会无限心跳（直接结束）。"""
    task_id = create_task(settings, status=TaskState.CANCELLED)

    async def scenario() -> list[str]:
        return [
            frame
            async for frame in sse_stream(
                task_id,
                db_path=settings.db_path,
                poll_interval=0.01,
                heartbeat_seconds=0.05,
            )
        ]

    assert asyncio.run(scenario()) == []


# --------------------------------------------------------------------------- #
# 3. webhook
# --------------------------------------------------------------------------- #


def test_webhook_signature_and_success(settings: APISettings) -> None:
    """成功投递：body 为终态事件 JSON，签名头为对原始 body 的 HMAC-SHA256。"""
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    update_task_status(
        task_id, TaskState.SUCCEEDED, db_path=settings.db_path, summary={"planned_visits": 1}
    )
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True})

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is True
    assert result.attempts == 1
    assert result.status_code == 200
    assert result.event_type == "task.succeeded"
    assert len(captured) == 1

    request = captured[0]
    assert str(request.url) == "https://inner.example/hook"
    assert request.headers["Content-Type"].startswith("application/json")
    assert request.headers[WEBHOOK_SIGNATURE_HEADER] == sign_webhook_body(
        "s3cret", request.content
    )
    expected_hex = hmac.new(b"s3cret", request.content, hashlib.sha256).hexdigest()
    assert request.headers[WEBHOOK_SIGNATURE_HEADER] == f"sha256={expected_hex}"

    body = json.loads(request.content)
    assert body["task_id"] == task_id
    assert body["type"] == "task.succeeded"
    assert body["data"]["summary"] == {"planned_visits": 1}
    assert body["data"]["error"] is None
    # 成功投递不应留下 callback_failed 事件
    assert "callback_failed" not in event_types(settings, task_id)


def test_webhook_retries_three_times_then_records_callback_failed(
    settings: APISettings,
) -> None:
    """持续失败：按 1s/4s/16s 重试 3 次（共 4 次尝试），只追加 callback_failed，不改任务状态。"""
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    update_task_status(
        task_id, TaskState.SUCCEEDED, db_path=settings.db_path, summary={"planned_visits": 2}
    )
    before = get_task_record(task_id, settings.db_path)
    assert before is not None

    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "unavailable"})

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            sleep=fake_sleep,
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is False
    assert result.attempts == 4  # 首次 + 3 次重试
    assert result.status_code == 503
    assert result.error == "HTTP 503"
    assert attempts == 4
    assert sleeps == list(DEFAULT_WEBHOOK_BACKOFF_SECONDS) == [1.0, 4.0, 16.0]

    # 任务状态/错误字段/updated_at 全部不被污染
    after = get_task_record(task_id, settings.db_path)
    assert after is not None
    assert after.status is TaskState.SUCCEEDED
    assert after.updated_at == before.updated_at
    assert after.error_code is None
    assert after.summary == {"planned_visits": 2}

    failures = [event for event in iter_events(task_id, db_path=settings.db_path) if event.type == "callback_failed"]
    assert len(failures) == 1
    payload = failures[0].data
    assert payload["attempts"] == 4
    assert payload["status_code"] == 503
    assert payload["reason"] == "delivery_failed"
    assert payload["event"]["type"] == "task.succeeded"
    assert "s3cret" not in json.dumps(payload)


def test_webhook_stops_retrying_after_success(settings: APISettings) -> None:
    """前两次失败、第三次成功：只重试到成功为止，不写 callback_failed。"""
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    update_task_status(task_id, TaskState.SUCCEEDED, db_path=settings.db_path)
    responses = [500, 502, 200]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(responses.pop(0))

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            sleep=fake_sleep,
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is True
    assert result.attempts == 3
    assert result.status_code == 200
    assert sleeps == [1.0, 4.0]
    assert "callback_failed" not in event_types(settings, task_id)


def test_webhook_skips_without_callback_url(settings: APISettings) -> None:
    """没有 output.callback_url：跳过投递、不发请求、不写事件。"""
    task_id = create_task(settings)
    update_task_status(task_id, TaskState.SUCCEEDED, db_path=settings.db_path)
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不应被调用
        nonlocal called
        called += 1
        return httpx.Response(200)

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is False
    assert result.skipped_reason == "no_callback_url"
    assert called == 0
    assert event_types(settings, task_id) == []


def test_webhook_skips_without_secret(
    settings: APISettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未配置 webhook secret：拒绝发送无法验签的回调，并记录 callback_failed。"""
    monkeypatch.delenv(WEBHOOK_SECRET_ENV, raising=False)
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    update_task_status(task_id, TaskState.SUCCEEDED, db_path=settings.db_path)
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        nonlocal called
        called += 1
        return httpx.Response(200)

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret=None,
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is False
    assert result.skipped_reason == "webhook_secret_missing"
    assert called == 0
    failures = [event for event in iter_events(task_id, db_path=settings.db_path) if event.type == "callback_failed"]
    assert len(failures) == 1
    assert failures[0].data["reason"] == "webhook_secret_missing"
    assert get_task_record(task_id, settings.db_path).status is TaskState.SUCCEEDED  # type: ignore[union-attr]


def test_webhook_rejects_private_callback_url_unless_allowed(
    settings: APISettings,
) -> None:
    """回环/内网 callback_url 默认跳过；显式 allow_private=True 才允许投递。"""
    assert validate_callback_url("http://127.0.0.1:8787/hook") is not None
    assert validate_callback_url("http://169.254.169.254/latest") is not None
    assert validate_callback_url("http://[::1]:8787/hook") is not None
    assert validate_callback_url("https://inner.example/hook") is None
    assert validate_callback_url("http://127.0.0.1:8787/hook", allow_private=True) is None
    assert validate_callback_url("ftp://inner.example/hook") is not None

    task_id = create_task(settings, callback_url="http://127.0.0.1:8787/hook")
    update_task_status(task_id, TaskState.SUCCEEDED, db_path=settings.db_path)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(204)

    async def scenario() -> tuple[Any, Any]:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        skipped = await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )
        allowed = await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            allow_private=True,
            db_path=settings.db_path,
        )
        return skipped, allowed

    skipped, allowed = asyncio.run(scenario())
    assert skipped.delivered is False
    assert skipped.skipped_reason == "invalid_callback_url"
    assert allowed.delivered is True
    assert len(calls) == 1
    failures = [event for event in iter_events(task_id, db_path=settings.db_path) if event.type == "callback_failed"]
    assert len(failures) == 1
    assert failures[0].data["reason"] == "invalid_callback_url"


def test_webhook_skips_non_terminal_task(settings: APISettings) -> None:
    """非终态任务不投递（计划书 4.4 节：仅终态投递一次）。"""
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    called = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        nonlocal called
        called += 1
        return httpx.Response(200)

    async def scenario() -> Any:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        return await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )

    result = asyncio.run(scenario())
    assert result.delivered is False
    assert result.skipped_reason == "task_not_terminal"
    assert called == 0
    assert event_types(settings, task_id) == []


def test_webhook_uses_provided_terminal_event_and_creates_missing_one(
    settings: APISettings,
) -> None:
    """显式传入终态事件时按该事件投递；未传且库里没有终态事件时自动补写一条。"""
    task_id = create_task(settings, callback_url="https://inner.example/hook")
    update_task_status(
        task_id, TaskState.FAILED, db_path=settings.db_path, summary=None
    )
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200)

    explicit_event = TaskEventRecord(
        task_id=task_id,
        seq=99,
        at="2026-11-23T13:02:11+08:00",
        type="task.failed",
        data={"error": {"code": "internal_error"}},
    )

    async def scenario() -> tuple[Any, Any]:
        record = get_task_record(task_id, settings.db_path)
        assert record is not None
        explicit = await deliver_webhook(
            record,
            explicit_event,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )
        auto = await deliver_webhook(
            record,
            secret="s3cret",
            transport=httpx.MockTransport(handler),
            db_path=settings.db_path,
        )
        return explicit, auto

    explicit, auto = asyncio.run(scenario())
    assert explicit.delivered is True and explicit.event_seq == 99
    assert auto.delivered is True
    assert [body["type"] for body in bodies] == ["task.failed", "task.failed"]
    assert bodies[0]["seq"] == 99
    # 自动补写的终态事件 seq=1（此前没有任何事件），事件类型按任务终态映射
    generated = find_terminal_event(task_id, settings.db_path)
    assert generated is not None
    assert generated.seq == 1
    assert generated.type == "task.failed"
