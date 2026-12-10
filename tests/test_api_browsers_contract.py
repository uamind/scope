"""浏览器供给的对外契约测试（计划书 §7.1 / §7.2 / §7.4，T9 验收）。

与 api_service/tests/test_api_browsers.py 的分工：这里只冻结**跨模块的对外承诺**，
实现细节的单元测试留在 api_service/tests 里。

覆盖：

1. 六个端点挂在 /api/v1/browsers 下，方法与 scope 与计划书 §7.1 表格逐条一致；
2. OpenAPI 里每个操作都有中文 summary + description（AI 客户端直接读契约）；
3. 状态响应里每个候选都带 warnings[]，selected 为 null 时必须带 explanation
   （t1 复核新增的两条硬要求）；
4. 安装**不在请求线程里执行**：默认子进程入口是 install_worker_main，
   请求只做受理（202 + job_id）；
5. §7.2 的 9 条 reason 全部映射到既有错误码（ErrCode 仍是 21 个，零新增）；
6. /healthz 的 BrowserStatus 三字段形状冻结（细分信息只在新端点）；
7. browser_installs 是独立表（schema v3），tasks 表结构没被碰。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.audit import REDACTED_PATH
from api_service.auth import iter_route_scopes
from api_service.config import APISettings
from api_service.main import create_app
from api_service.routers import browsers as browsers_module
from libs.browser_provision import errors as provision_errors
from libs.browser_provision import resolve as provision_resolve
from libs.browser_provision import types as provision_types
from libs.kunkun_engine.errors import ErrCode

#: 浏览器端点表（计划书 §7.1 逐行）
EXPECTED_ENDPOINTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("GET", "/api/v1/browsers"): ("read",),
    ("POST", "/api/v1/browsers/install"): ("admin",),
    ("GET", "/api/v1/browsers/install/{job_id}"): ("read",),
    ("GET", "/api/v1/browsers/install/{job_id}/events"): ("read",),
    ("POST", "/api/v1/browsers/verify"): ("admin",),
    ("DELETE", "/api/v1/browsers/{engine}/{version}"): ("admin",),
}

#: §7.2 场景 → (既有 err_code, HTTP, details.reason)
EXPECTED_REASONS: tuple[tuple[str, str, int], ...] = (
    ("browser_not_installed", "browser_launch_failed", 502),
    ("browser_broken", "browser_launch_failed", 502),
    ("unsupported_platform", "invalid_spec", 400),
    ("install_in_progress", "queue_full", 429),
    ("download_failed", "internal_error", 500),
    ("checksum_mismatch", "internal_error", 500),
    ("disk_full", "internal_error", 500),
    ("offline_artifact_missing", "internal_error", 500),
    ("lease_held", "instance_conflict", 409),
)

#: tasks 表在 v1 就冻结的 23 个列（T9 不允许给它加浏览器字段）
TASKS_COLUMNS = {
    "task_id",
    "status",
    "phase",
    "tag",
    "spec_json",
    "spec_digest",
    "dry_run",
    "plan_json",
    "progress_json",
    "summary_json",
    "error_code",
    "error_message",
    "cancel_requested",
    "pid",
    "exit_code",
    "token_id",
    "client_ip",
    "request_id",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "expires_at",
}

#: 统一信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}
#: 当前宿主（测试里构造 lock 表用）
HOST = provision_types.host_info()


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path) -> APISettings:
    """临时数据目录的配置（不污染工作区 api_data/）。"""
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


@contextmanager
def running_client(settings: APISettings, **app_kwargs: Any) -> Iterator[Any]:
    """进入 lifespan 的测试客户端。"""
    application = create_app(settings, **app_kwargs)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, application
    finally:
        storage.close_connections()


def admin_headers(settings: APISettings) -> dict[str, str]:
    """首次启动写入的 admin token。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    return {"Authorization": f"Bearer {token}"}


def make_candidate(
    engine: str,
    *,
    ok: bool = True,
    path: str = "/opt/browser/chrome",
    reason: str = provision_types.REASON_OK,
) -> provision_types.BrowserCandidate:
    """构造一个候选（用于替掉真实探测）。"""
    return provision_types.BrowserCandidate(
        engine=engine,
        source=provision_types.SOURCE_SYSTEM,
        path=path,
        channel=provision_types.CHANNEL_STABLE,
        version="145.0.7632.46",
        arch=HOST.arch,
        ok=ok,
        reason=reason,
        detail="",
    )


# --------------------------------------------------------------------------- #
# 1. 端点与 scope
# --------------------------------------------------------------------------- #


def test_six_browser_endpoints_are_mounted_with_expected_scopes(tmp_path: Path) -> None:
    """§7.1 的六个端点：方法齐全、scope 逐条一致（read / admin）。"""
    application = create_app(make_settings(tmp_path))
    routes = {
        (route.path, method): route.scopes
        for route in iter_route_scopes(application)
        for method in route.methods
    }
    for (method, path), scopes in EXPECTED_ENDPOINTS.items():
        assert (path, method) in routes, f"缺少端点 {method} {path}"
        assert routes[(path, method)] == scopes, (
            f"{method} {path} 的 scope 应为 {scopes}，实际 {routes[(path, method)]}"
        )


def test_openapi_browser_operations_have_chinese_summary_and_description(
    tmp_path: Path,
) -> None:
    """契约可读性：每个浏览器操作都有中文 summary 与 description（给 AI 读）。"""
    application = create_app(make_settings(tmp_path))
    schema = application.openapi()
    paths = schema["paths"]
    for (method, path) in EXPECTED_ENDPOINTS:
        assert path in paths, path
        assert method.lower() in paths[path], (path, method)
        operation = paths[path][method.lower()]
        for field in ("summary", "description"):
            text = operation.get(field) or ""
            assert any("\u4e00" <= char <= "\u9fff" for char in text), (path, method, field)


def test_status_endpoint_does_not_launch_browsers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """状态端点只读候选：不跑真启动探针（prober 恒 None）。"""
    settings = make_settings(tmp_path)
    seen: dict[str, Any] = {}

    def fake_status(**kwargs: Any) -> provision_resolve.ProvisionReport:
        seen.update(kwargs)
        return provision_resolve.resolve_all(
            [make_candidate("chromium")], host_arch=HOST.arch
        )

    monkeypatch.setattr(browsers_module.provision_api, "status", fake_status)
    monkeypatch.setattr(
        browsers_module,
        "default_prober",
        lambda *args, **kwargs: pytest.fail("状态端点不允许跑真启动探针"),
    )
    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    assert response.status_code == 200
    assert set(response.json()) == ENVELOPE_KEYS
    # status() 不接受/不透传 prober：状态端点绝不 fork 浏览器
    assert "prober" not in seen or seen["prober"] is None


# --------------------------------------------------------------------------- #
# 2. t1 复核新增的两条硬要求
# --------------------------------------------------------------------------- #


def test_candidates_carry_warnings_and_missing_selection_carries_explanation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个候选带 warnings[]；selected 为 null 时 explanation 逐条说明为什么没有。"""
    settings = make_settings(tmp_path)
    report = provision_resolve.resolve_all(
        [
            make_candidate("chromium"),
            make_candidate(
                "firefox",
                ok=False,
                path="/opt/firefox/firefox",
                reason=provision_types.REASON_NOT_PLAYWRIGHT_BUILD,
            ),
        ],
        host_arch=HOST.arch,
    )
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )

    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    data = response.json()["data"]
    for engine in data["engines"]:
        for item in engine["candidates"]:
            assert "warnings" in item and isinstance(item["warnings"], list)
        if engine["selected"] is None:
            assert engine["explanation"].strip(), engine["engine"]
            assert engine["reason"] in {
                provision_types.SELECTION_NO_CANDIDATE,
                provision_types.SELECTION_ALL_REJECTED,
            }

    firefox = data["engines"][1]
    assert firefox["selected"] is None
    assert "not_playwright_build" in firefox["explanation"]
    assert data["selected"]["firefox"]["explanation"] == firefox["explanation"]


def test_paths_are_redacted_without_config_read_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有 config:read：候选/安装/lock 的绝对路径一律 <redacted-path>，detail 为 null。"""
    settings = make_settings(tmp_path)
    report = provision_resolve.resolve_all(
        [make_candidate("chromium", path="/Users/someone/Chrome")], host_arch=HOST.arch
    )
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )
    data = browsers_module.build_status(settings, masked=True)

    rendered = json.dumps(data.model_dump(mode="json"), ensure_ascii=False)
    assert "/Users/someone/Chrome" not in rendered
    assert REDACTED_PATH in rendered
    chromium = data.engines[0]
    assert chromium.selected is not None
    assert chromium.selected.path == REDACTED_PATH
    assert chromium.selected.detail is None


# --------------------------------------------------------------------------- #
# 3. 安装不在请求线程里执行
# --------------------------------------------------------------------------- #


def test_default_install_spawn_targets_worker_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认子进程工厂：multiprocessing spawn + install_worker_main（下载不在请求线程）。"""
    manager = browsers_module.BrowserInstallManager(make_settings(tmp_path))
    assert manager.spawn is browsers_module._default_spawn

    captured: dict[str, Any] = {}

    class FakeProcess:
        pid = 999

        def start(self) -> None:
            return None

        def join(self, timeout: float | None = None) -> None:
            return None

        def is_alive(self) -> bool:
            return False

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

    class FakeContext:
        def Process(self, **kwargs: Any) -> FakeProcess:  # noqa: N802
            captured.update(kwargs)
            return FakeProcess()

    monkeypatch.setattr(
        browsers_module.multiprocessing, "get_context", lambda method: FakeContext()
    )
    spec = browsers_module.InstallSpawnSpec(
        job_id="bjob_contract",
        db_path=str(tmp_path / "api" / "kunkun.db"),
        browsers_root=str(tmp_path / "browsers"),
        engine="chromium",
        version="145.0.7632.6",
    )
    browsers_module._default_spawn(spec)

    assert captured["target"] is browsers_module.install_worker_main
    assert captured["args"] == (spec,)


def test_install_endpoint_returns_job_id_without_downloading(tmp_path: Path) -> None:
    """受理即返回：202 + job_id，请求线程只做 precheck（子进程由注入的替身接走）。"""
    settings = make_settings(tmp_path)
    browsers = Path(tmp_path) / "browsers"
    browsers.mkdir(parents=True, exist_ok=True)
    (browsers / "browsers.lock.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-11-27T00:00:00Z",
                "generator": "contract-tests",
                "entries": [
                    {
                        "engine": "chromium",
                        "source": "cft",
                        "version": "145.0.7632.6",
                        "browser_version": "145.0.7632.6",
                        "platform": HOST.platform_name,
                        "arch": HOST.arch,
                        "url": "https://mirror.example/chromium.zip",
                        "size_bytes": 1024,
                        "sha256": "a" * 64,
                        "exe_relpath": "chrome-linux64/chrome",
                        "strip_top_dir": False,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    spawned: list[Any] = []

    class FakeProcess:
        pid = 1001

        def join(self, timeout: float | None = None) -> None:
            return None

        def is_alive(self) -> bool:
            return True

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

    def spawn(spec: Any) -> FakeProcess:
        spawned.append(spec)
        return FakeProcess()

    with running_client(settings, browser_install_spawn=spawn) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["job_id"].startswith("bjob_")
    assert len(spawned) == 1
    assert spawned[0].engine == "chromium"


# --------------------------------------------------------------------------- #
# 4. 错误语义：零新增码
# --------------------------------------------------------------------------- #


def test_reason_vocabulary_maps_to_frozen_error_codes() -> None:
    """§7.2 的 9 条 reason → 既有 err_code / HTTP 状态，逐条一致。

    注意：invalid_spec 的**默认**状态码是 422，而 §7.2 表格要求
    unsupported_platform 回 400 —— 这是表格对默认映射的显式覆盖，
    所以这里断言 API 层的实际出口（_provision_error），而不是
    ERR_CODE_HTTP_STATUS 的默认值。
    """
    for reason, err_code, http_status in EXPECTED_REASONS:
        assert provision_errors.error_code_for(reason) == err_code, reason
        assert provision_errors.http_status_for(reason) == http_status, reason
        error = browsers_module._provision_error(reason, "detail")
        assert error.code is ErrCode(err_code), reason
        assert error.http_status == http_status, reason
        assert error.data["reason"] == reason
        # 信封里的 code 取实际 HTTP 状态码（既有约定），err_code 才是稳定字符串
        assert error.to_envelope("req_x")["err_code"] == err_code


def test_error_code_table_is_unchanged_by_provision_reasons() -> None:
    """供给层的全部 reason 都不会引入新错误码（ErrCode 仍是 21 个）。"""
    assert len(ErrCode) == 21
    allowed = {code.value for code in ErrCode}
    for reason in provision_errors.REASONS:
        assert provision_errors.error_code_for(reason) in allowed, reason
    # 供给层细分 reason 一律不构成新码
    for extra in ("worker_crashed", "internal_error", "unregistered_reason"):
        assert provision_errors.error_code_for(extra) in allowed


# --------------------------------------------------------------------------- #
# 5. /healthz 形状与独立落库
# --------------------------------------------------------------------------- #


def test_healthz_browser_block_keeps_three_fields(tmp_path: Path) -> None:
    """/healthz 的 BrowserStatus 三字段不变（细分信息只在 /api/v1/browsers）。"""
    settings = make_settings(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.get("/healthz")

    body = response.json()
    assert set(body["data"]["browser"]) == {
        "firefox_available",
        "chromium_available",
        "available",
    }
    assert set(body) == ENVELOPE_KEYS
    assert "managed" not in json.dumps(body, ensure_ascii=False)


def test_browser_installs_is_an_independent_table(tmp_path: Path) -> None:
    """schema v3：browser_installs 独立落库，tasks 表结构保持 v1 的 23 列。"""
    db_path = tmp_path / "api" / "kunkun.db"
    storage.init_db(db_path)
    assert storage.get_schema_version(db_path) == 3
    assert "browser_installs" in storage.TABLES
    assert "tasks" in storage.TABLES

    conn = storage.get_connection(db_path)
    task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
    assert task_columns == TASKS_COLUMNS
    install_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(browser_installs)")
    }
    assert {"job_id", "engine", "source", "version", "state", "progress", "reason"} <= (
        install_columns
    )
    # 两张表没有共享主键/字段耦合：browser_installs 不引用 tasks
    assert "task_id" not in install_columns
    assert "job_id" not in task_columns
