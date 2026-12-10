"""T8 结果与产物 API 测试（计划书 4.5 / 5.2 / 7.4 节）。

覆盖验收口径：

1. GET /tasks/{id}/results 字段与 4.5 节完全一致（含码字链接、出口 IP、访问时间+
   停留、设备+UA 四项最小集），payload_json 缺失时用结构化列兜底；
2. 结果分页：visit_index 升序 + cursor 续页 + total；
3. 产物登记（sha256/尺寸/类型）、元信息查询、?download=1 下载；
4. 下载路径穿越（../ 与符号链接逃逸）被拒 400，文件缺失 404；
5. TTL 清理只删过期产物（行 + 文件）。

设计：注入 MinimalSupervisor（不启动子进程），DB 与 runs/ 都在 tmp_path。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import artifacts, storage
from api_service import supervisor as supervisor_mod
from api_service.auth import generate_api_token, hash_token, make_salt, token_prefix_of
from api_service.config import APISettings
from api_service.main import create_app
from libs.kunkun_engine.spec import (
    DeviceInfo,
    ProxyInfo,
    TaskSpec,
    VisitResult,
    VisitStatus,
)

#: 4.5 节结果最小集的字段集合（一个不能多、一个不能少）
RESULT_FIELDS = {
    "visit_index",
    "status",
    "target_url",
    "landing_url",
    "visited_at",
    "dwell_seconds",
    "scan_count",
    "clicked",
    "captcha_solved",
    "outbound_ip",
    "user_agent",
    "device",
    "proxy",
    "artifacts",
}

WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.73 NetType/WIFI"
)


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


def make_spec_payload(**overrides: Any) -> dict[str, Any]:
    """构造一份合法的最小 TaskSpec JSON。"""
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
    return {"Authorization": f"Bearer {token}"}


def scoped_headers(settings: APISettings, scopes: list[str]) -> dict[str, str]:
    """登记一个受限 token 并返回鉴权头。"""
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


class MinimalSupervisor:
    """只读调度器替身：结果/产物端点只需要 get_task + 生命周期钩子。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings
        self.db_path = settings.db_path
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        storage.init_db(self.db_path)
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    def get_task(self, task_id: str):
        return supervisor_mod.get_task_record(task_id, self.db_path)


@contextmanager
def running_app(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, APISettings]]:
    """构造 app（注入 MinimalSupervisor）并进入 lifespan。"""
    settings = make_settings(tmp_path)

    def factory(resolved: APISettings) -> MinimalSupervisor:
        return MinimalSupervisor(resolved)

    application = create_app(settings, supervisor_factory=factory)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, settings
    finally:
        storage.close_connections()


def insert_task(settings: APISettings, **spec_overrides: Any) -> str:
    """直接插一条 queued 任务行（results/artifacts 端点只依赖任务存在）。"""
    return supervisor_mod.create_task_row(
        spec=make_spec(**spec_overrides), db_path=settings.db_path
    )


def full_result(visit_index: int = 1) -> VisitResult:
    """构造一轮完整结果（覆盖 4.5 节全部字段）。"""
    return VisitResult(
        visit_index=visit_index,
        status=VisitStatus.SUCCEEDED,
        target_url="https://example.com/landing",
        landing_url="https://example.com/landing-final",
        visited_at=datetime(
            2026, 11, 23, 13, 2, 11, tzinfo=timezone(timedelta(hours=8))
        ),
        dwell_seconds=12,
        scan_count=3,
        clicked=True,
        captcha_solved=False,
        outbound_ip="203.0.113.7",
        user_agent=WECHAT_UA,
        device=DeviceInfo(
            platform="Android",
            width=393,
            height=852,
            pixel_ratio=2.75,
            renderer="Adreno (TM) 740",
        ),
        proxy=ProxyInfo(kind="socks5", endpoint="1.2.3.4:1080"),
        artifacts=["art_000000000001"],
    )


def insert_bare_result(
    settings: APISettings, task_id: str, visit_index: int = 1
) -> None:
    """直接写一行只有结构化列的 task_results（payload_json=NULL，用于兜底断言）。"""
    conn = storage.get_connection(settings.db_path)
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
                "https://example.com/visit-1",
                "succeeded",
                "203.0.113.9",
                WECHAT_UA,
                9.0,
                1,
                0,
                "2026-11-23T13:02:11+08:00",
            ),
        )


def insert_artifact_row(
    settings: APISettings,
    artifact_id: str,
    rel_path: str,
    *,
    task_id: str | None = None,
    created_at: str = "2026-11-23T13:00:02+08:00",
) -> None:
    """直接插一行产物记录（用于构造越界/缺失等异常场景）。"""
    conn = storage.get_connection(settings.db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute(
            """
            INSERT OR REPLACE INTO artifacts(
                artifact_id, task_id, kind, rel_path, sha256, size_bytes,
                content_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                task_id,
                "screenshot",
                rel_path,
                None,
                None,
                "image/png",
                created_at,
            ),
        )

# --------------------------------------------------------------------------- #
# 1. GET /tasks/{id}/results：4.5 节字段与兜底
# --------------------------------------------------------------------------- #


def test_results_fields_match_contract(tmp_path: Path) -> None:
    """结果字段与 4.5 节完全一致（四项最小集齐全：链接/出口 IP/时间+停留/设备+UA）。"""
    with running_app(tmp_path) as (client, settings):
        task_id = insert_task(settings)
        supervisor_mod.SqliteTaskWriter(settings.db_path, task_id).on_result(
            full_result(1)
        )
        response = client.get(
            f"/api/v1/tasks/{task_id}/results", headers=admin_headers(settings)
        )

    assert response.status_code == 200
    body = response.json()
    data = body["data"]
    assert data["task_id"] == task_id
    assert data["task_status"] == "queued"
    assert data["count"] == 1
    assert data["total"] == 1
    assert data["limit"] == 50
    assert data["next_cursor"] is None

    item = data["results"][0]
    assert set(item) == RESULT_FIELDS, "结果字段必须严格等于 4.5 节最小集"
    assert item["visit_index"] == 1
    assert item["status"] == "succeeded"
    # 码字链接
    assert item["target_url"] == "https://example.com/landing"
    assert item["landing_url"] == "https://example.com/landing-final"
    # 访问时间 + 停留
    assert item["visited_at"] == "2026-11-23T13:02:11+08:00"
    assert item["dwell_seconds"] == 12
    # 出口 IP / UA / 设备
    assert item["outbound_ip"] == "203.0.113.7"
    assert item["user_agent"] == WECHAT_UA
    assert set(item["device"]) == {
        "platform",
        "width",
        "height",
        "pixel_ratio",
        "renderer",
    }
    assert item["device"]["platform"] == "Android"
    assert item["device"]["width"] == 393
    assert item["device"]["height"] == 852
    assert item["device"]["pixel_ratio"] == pytest.approx(2.75)
    assert item["device"]["renderer"] == "Adreno (TM) 740"
    assert item["proxy"] == {"kind": "socks5", "endpoint": "1.2.3.4:1080"}
    assert item["scan_count"] == 3
    assert item["clicked"] is True
    assert item["captcha_solved"] is False
    assert item["artifacts"] == ["art_000000000001"]


def test_results_fall_back_to_structured_columns(tmp_path: Path) -> None:
    """payload_json 缺失（历史/部分写入）时用结构化列兜底，字段仍齐全。"""
    with running_app(tmp_path) as (client, settings):
        task_id = insert_task(settings)
        insert_bare_result(settings, task_id, 1)
        response = client.get(
            f"/api/v1/tasks/{task_id}/results", headers=admin_headers(settings)
        )

    assert response.status_code == 200
    item = response.json()["data"]["results"][0]
    assert set(item) == RESULT_FIELDS
    assert item["visit_index"] == 1
    assert item["status"] == "succeeded"
    assert item["target_url"] == "https://example.com/visit-1"
    assert item["landing_url"] is None
    assert item["visited_at"] == "2026-11-23T13:02:11+08:00"
    assert item["dwell_seconds"] == 9
    assert item["scan_count"] == 0
    assert item["clicked"] is True
    assert item["captcha_solved"] is False
    assert item["outbound_ip"] == "203.0.113.9"
    assert item["user_agent"] == WECHAT_UA
    assert item["device"] is None
    assert item["proxy"] is None
    assert item["artifacts"] == []


def test_results_cursor_pagination(tmp_path: Path) -> None:
    """结果分页：visit_index 升序 + cursor 续页 + 末页 next_cursor=null。"""
    with running_app(tmp_path) as (client, settings):
        headers = admin_headers(settings)
        task_id = insert_task(settings)
        writer = supervisor_mod.SqliteTaskWriter(settings.db_path, task_id)
        for index in range(1, 6):
            writer.on_result(full_result(index))

        page1 = client.get(
            f"/api/v1/tasks/{task_id}/results?limit=2", headers=headers
        ).json()["data"]
        page2 = client.get(
            f"/api/v1/tasks/{task_id}/results?limit=2&cursor={page1['next_cursor']}",
            headers=headers,
        ).json()["data"]
        page3 = client.get(
            f"/api/v1/tasks/{task_id}/results?limit=2&cursor={page2['next_cursor']}",
            headers=headers,
        ).json()["data"]

    assert [item["visit_index"] for item in page1["results"]] == [1, 2]
    assert page1["next_cursor"] == 2
    assert page1["total"] == 5
    assert [item["visit_index"] for item in page2["results"]] == [3, 4]
    assert page2["next_cursor"] == 4
    assert [item["visit_index"] for item in page3["results"]] == [5]
    assert page3["next_cursor"] is None
    assert page3["count"] == 1


def test_results_404_scope_and_bounds(tmp_path: Path) -> None:
    """未知任务 404；缺 tasks:read 403；limit/cursor 越界 422。"""
    with running_app(tmp_path) as (client, settings):
        headers = admin_headers(settings)
        task_id = insert_task(settings)
        missing = client.get("/api/v1/tasks/tsk_missing/results", headers=headers)
        forbidden = client.get(
            f"/api/v1/tasks/{task_id}/results",
            headers=scoped_headers(settings, ["tasks:write"]),
        )
        too_many = client.get(
            f"/api/v1/tasks/{task_id}/results?limit=500", headers=headers
        )
        bad_cursor = client.get(
            f"/api/v1/tasks/{task_id}/results?cursor=-1", headers=headers
        )

    assert missing.status_code == 404
    assert missing.json()["err_code"] == "not_found"
    assert forbidden.status_code == 403
    assert forbidden.json()["data"]["required_scopes"] == ["tasks:read"]
    assert too_many.status_code == 422
    assert too_many.json()["err_code"] == "invalid_spec"
    assert bad_cursor.status_code == 422


# --------------------------------------------------------------------------- #
# 2. 产物：登记、元信息、下载、scope
# --------------------------------------------------------------------------- #


def test_artifact_metadata_and_download(tmp_path: Path) -> None:
    """产物元信息含 sha256/尺寸/类型；?download=1 返回原始字节，且不泄漏绝对路径。"""
    content = b"\x89PNG\r\n\x1a\nT8-ARTIFACT"
    with running_app(tmp_path) as (client, settings):
        headers = admin_headers(settings)
        task_id = insert_task(settings)
        runs_dir = settings.runs_dir
        file_path = runs_dir / "task-1" / "shot.png"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(content)
        record = artifacts.register_artifact(
            task_id, file_path, kind="screenshot", db_path=settings.db_path
        )

        meta = client.get(f"/api/v1/artifacts/{record.artifact_id}", headers=headers)
        download = client.get(
            f"/api/v1/artifacts/{record.artifact_id}?download=1", headers=headers
        )
        forbidden = client.get(
            f"/api/v1/artifacts/{record.artifact_id}",
            headers=scoped_headers(settings, ["devices:read"]),
        )

    assert meta.status_code == 200
    data = meta.json()["data"]
    assert data["artifact_id"] == record.artifact_id
    assert data["task_id"] == task_id
    assert data["kind"] == "screenshot"
    assert data["file_name"] == "shot.png"
    assert data["sha256"] == hashlib.sha256(content).hexdigest()
    assert data["size_bytes"] == len(content)
    assert data["content_type"] == "image/png"
    assert data["download_url"].endswith("?download=1")
    assert str(tmp_path) not in meta.text, "元信息不得泄漏本机绝对路径"

    assert download.status_code == 200
    assert download.content == content
    assert download.headers["content-type"].startswith("image/png")
    assert "shot.png" in download.headers.get("content-disposition", "")

    assert forbidden.status_code == 403
    assert forbidden.json()["data"]["required_scopes"] == ["tasks:read"]


def test_artifact_path_traversal_is_rejected(tmp_path: Path) -> None:
    """../ 穿越、绝对路径与符号链接逃逸一律 400，且不返回文件内容。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    with running_app(tmp_path) as (client, settings):
        headers = admin_headers(settings)
        task_id = insert_task(settings)
        runs_dir = settings.runs_dir
        runs_dir.mkdir(parents=True, exist_ok=True)

        insert_artifact_row(settings, "art_dotdot", "../secret.txt", task_id=task_id)
        insert_artifact_row(settings, "art_absolute", str(secret), task_id=task_id)
        link = runs_dir / "escape-link.txt"
        if not link.exists():
            link.symlink_to(secret)
        insert_artifact_row(settings, "art_symlink", "escape-link.txt", task_id=task_id)

        dotdot = client.get(
            "/api/v1/artifacts/art_dotdot?download=1", headers=headers
        )
        absolute = client.get(
            "/api/v1/artifacts/art_absolute?download=1", headers=headers
        )
        symlink = client.get(
            "/api/v1/artifacts/art_symlink?download=1", headers=headers
        )

    for response in (dotdot, absolute, symlink):
        assert response.status_code == 400
        body = response.json()
        assert body["err_code"] == "invalid_spec"
        assert body["code"] == 400
        assert "TOP-SECRET-CONTENT" not in response.text
        assert str(tmp_path) not in response.text


def test_artifact_missing_record_and_file(tmp_path: Path) -> None:
    """产物记录不存在 404；记录在但文件被删也 404（元信息仍可查）。"""
    with running_app(tmp_path) as (client, settings):
        headers = admin_headers(settings)
        task_id = insert_task(settings)
        runs_dir = settings.runs_dir
        file_path = runs_dir / "gone.log"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("task log", encoding="utf-8")
        record = artifacts.register_artifact(
            task_id, file_path, kind="log", db_path=settings.db_path
        )
        file_path.unlink()

        unknown = client.get("/api/v1/artifacts/art_missing", headers=headers)
        meta = client.get(f"/api/v1/artifacts/{record.artifact_id}", headers=headers)
        download = client.get(
            f"/api/v1/artifacts/{record.artifact_id}?download=1", headers=headers
        )

    assert unknown.status_code == 404
    assert unknown.json()["err_code"] == "not_found"
    assert meta.status_code == 200
    assert download.status_code == 404
    assert download.json()["err_code"] == "not_found"


# --------------------------------------------------------------------------- #
# 3. 产物模块单元：登记校验、列表、删除、TTL 清理
# --------------------------------------------------------------------------- #


def test_register_artifact_rejects_paths_outside_runs(tmp_path: Path) -> None:
    """登记只接受 runs/ 之下的普通文件；越界或不存在都抛 ArtifactPathError。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    try:
        with pytest.raises(artifacts.ArtifactPathError):
            artifacts.register_artifact(None, outside, db_path=settings.db_path)
        with pytest.raises(artifacts.ArtifactPathError):
            artifacts.register_artifact(
                None, tmp_path / "missing.bin", db_path=settings.db_path
            )
    finally:
        storage.close_connections()


def test_register_list_and_delete_artifact(tmp_path: Path) -> None:
    """登记返回 sha256/尺寸/类型；list_artifacts 可按 kind 过滤；删除同时清文件。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    # artifacts.task_id 有外键约束，先造一条真实任务行
    supervisor_mod.create_task_row(
        spec=make_spec(), db_path=settings.db_path, task_id="tsk_demo"
    )
    runs_dir = settings.runs_dir / "tsk_demo"
    runs_dir.mkdir(parents=True, exist_ok=True)
    report = runs_dir / "report.json"
    report.write_bytes(b'{"ok": true}')
    try:
        record = artifacts.register_artifact(
            "tsk_demo", report, kind="report", db_path=settings.db_path
        )
        assert record.sha256 == hashlib.sha256(b'{"ok": true}').hexdigest()
        assert record.size_bytes == len(b'{"ok": true}')
        assert record.content_type == "application/json"
        assert record.rel_path == "tsk_demo/report.json"

        listed = artifacts.list_artifacts("tsk_demo", db_path=settings.db_path)
        assert [item.artifact_id for item in listed] == [record.artifact_id]
        assert artifacts.list_artifacts(
            "tsk_demo", kind="screenshot", db_path=settings.db_path
        ) == []
        fetched = artifacts.get_artifact(record.artifact_id, settings.db_path)
        assert fetched == record

        assert artifacts.delete_artifact(record.artifact_id, db_path=settings.db_path)
        assert not report.exists()
        assert artifacts.get_artifact(record.artifact_id, settings.db_path) is None
    finally:
        storage.close_connections()


def test_cleanup_expired_artifacts_removes_rows_and_files(tmp_path: Path) -> None:
    """TTL 清理只删过期产物（行 + 文件），保留新鲜产物；ttl_days=0 关闭清理。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    # artifacts.task_id 有外键约束，先造一条真实任务行
    supervisor_mod.create_task_row(
        spec=make_spec(), db_path=settings.db_path, task_id="tsk_ttl"
    )
    runs_dir = settings.runs_dir / "tsk_ttl"
    runs_dir.mkdir(parents=True, exist_ok=True)
    fresh = runs_dir / "fresh.txt"
    fresh.write_text("fresh", encoding="utf-8")
    old = runs_dir / "old.txt"
    old.write_text("old", encoding="utf-8")
    try:
        fresh_record = artifacts.register_artifact(
            "tsk_ttl", fresh, db_path=settings.db_path
        )
        old_record = artifacts.register_artifact(
            "tsk_ttl", old, db_path=settings.db_path
        )
        conn = storage.get_connection(settings.db_path)
        with storage.transaction(conn, immediate=True):
            conn.execute(
                "UPDATE artifacts SET created_at = ? WHERE artifact_id = ?",
                ("2026-11-01T00:00:00+08:00", old_record.artifact_id),
            )

        assert (
            artifacts.cleanup_expired_artifacts(db_path=settings.db_path, ttl_days=0)
            == []
        ), "ttl_days=0 表示关闭清理"

        removed = artifacts.cleanup_expired_artifacts(
            db_path=settings.db_path,
            ttl_days=7,
            now=datetime(2026, 11, 23, 13, 0, 0, tzinfo=timezone(timedelta(hours=8))),
        )
        assert removed == [old_record.artifact_id]
        assert not old.exists()
        assert fresh.exists()
        assert artifacts.get_artifact(old_record.artifact_id, settings.db_path) is None
        assert (
            artifacts.get_artifact(fresh_record.artifact_id, settings.db_path)
            is not None
        )
    finally:
        storage.close_connections()
