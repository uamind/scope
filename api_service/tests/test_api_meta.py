"""api_service meta 路由与存储层单元测试（计划书 5.1 / 5.2 / 7.5 节）。

覆盖验收口径：

- `/healthz` 返回统一信封，`ready` 反映浏览器/设备库/DB 检查结果（未就绪 503）；
- `/api/v1/version` 的 app/package/api 三版本与 `config/configs.py` 一致；
- `request_id` 生成与回显（响应头 + body），客户端可透传合法 ID；
- OpenAPI 里能看到 meta / tasks / resources / admin 全部真实端点（T14 起已无占位路由），
  以及 T12 收口新增的免鉴权 `/api/v1/tools.json`；
- 全局异常处理器：校验错误 → 422 invalid_spec、未捕获异常 → 500 internal_error、
  未知路径 → 404 not_found，全部是统一信封；
- SQLite：tmp 路径可建表写入、db_path 注水可测、WAL + busy_timeout、审计可写。
"""

from __future__ import annotations

import importlib
import threading
from pathlib import Path

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from api_service import storage
from api_service.auth import require_scopes
from api_service.config import API_VERSION, APISettings
from api_service.main import create_app
from api_service.models import (
    BrowserStatus,
    DatabaseStatus,
    DeviceLibraryStatus,
    now_rfc3339,
)
from config import configs

#: 信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置，避免污染工作区 api_data/。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


@pytest.fixture
def settings(tmp_path: Path) -> APISettings:
    """每个用例独立的数据目录。"""
    return make_settings(tmp_path)


@pytest.fixture
def app(settings: APISettings):
    """用临时配置构造 app（lifespan 里建表 + 引导 token）。"""
    application = create_app(settings)
    try:
        yield application
    finally:
        storage.close_connections()


@pytest.fixture
def client(app):
    """进入 lifespan 的 TestClient。"""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def auth_headers(settings: APISettings) -> dict[str, str]:
    """读取引导 token 并构造鉴权头。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    return {"Authorization": f"Bearer {token}"}


def insert_task(db_path: Path, task_id: str, status: str = "queued") -> None:
    """直接插一行任务（T5 只验证建表可写与队列统计，不引入 T6 的状态机）。"""
    conn = storage.get_connection(db_path)
    timestamp = now_rfc3339()
    with storage.transaction(conn, immediate=True):
        conn.execute(
            "INSERT INTO tasks(task_id, status, spec_json, spec_digest, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, status, "{}", f"digest-{task_id}", timestamp, timestamp),
        )


def all_ready(monkeypatch) -> None:
    """把三项就绪检查都打桩为通过（不依赖本机是否装了浏览器）。"""
    meta_router = importlib.import_module("api_service.routers.meta")
    monkeypatch.setattr(
        meta_router,
        "resolve_browser_status",
        lambda settings: BrowserStatus(
            firefox_available=True, chromium_available=False, available=True
        ),
    )
    monkeypatch.setattr(
        meta_router,
        "resolve_device_library_status",
        lambda settings: DeviceLibraryStatus(
            available=True,
            file_name="DeviceDataDecode.json",
            device_count=247,
            mode_counts={"wechat": 247},
        ),
    )
    monkeypatch.setattr(
        meta_router,
        "resolve_database_status",
        lambda settings: DatabaseStatus(ok=True, schema_version=storage.SCHEMA_VERSION),
    )


# --------------------------------------------------------------------------- #
# 1. /healthz
# --------------------------------------------------------------------------- #


def test_healthz_returns_envelope_and_matches_status(client) -> None:
    """`/healthz` 免鉴权返回信封，HTTP 状态与 ready 严格对应（200/503）。"""
    response = client.get("/healthz")

    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["request_id"].startswith("req_")
    assert response.headers["X-Request-Id"] == body["request_id"]
    assert response.headers["X-Kunkun-Api-Version"] == API_VERSION

    data = body["data"]
    assert data["alive"] is True
    assert (response.status_code == 200) is bool(data["ready"])
    assert data["status"] == ("ok" if data["ready"] else "degraded")
    assert body["code"] == (0 if data["ready"] else 503)
    # 就绪检查的三项必须都在，且分项字段齐全（计划书 7.5 节）
    assert set(data["browser"]) == {
        "firefox_available",
        "chromium_available",
        "available",
    }
    assert data["device_library"]["available"] in {True, False}
    assert data["database"]["ok"] in {True, False}
    assert data["queue_depth"] is not None
    assert data["api_version"] == API_VERSION
    assert data["checked_at"]


def test_healthz_ready_when_checks_pass(client, monkeypatch) -> None:
    """三项检查都通过：200、ready=true、status=ok。"""
    all_ready(monkeypatch)

    response = client.get("/healthz")

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["ready"] is True
    assert body["data"]["status"] == "ok"
    assert body["data"]["browser"]["available"] is True
    assert body["data"]["device_library"]["device_count"] == 247


def test_healthz_503_when_browser_missing(client, monkeypatch) -> None:
    """浏览器不可解析时 `ready=false` 且返回 503（便于探针摘流，10.3 节）。"""
    all_ready(monkeypatch)
    meta_router = importlib.import_module("api_service.routers.meta")
    monkeypatch.setattr(
        meta_router,
        "resolve_browser_status",
        lambda settings: BrowserStatus(
            firefox_available=False, chromium_available=False, available=False
        ),
    )

    response = client.get("/healthz")

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == 503
    assert body["message"] == "degraded"
    assert body["err_code"] is None
    assert body["data"]["ready"] is False
    assert body["data"]["status"] == "degraded"


def test_healthz_503_when_device_library_missing(client, monkeypatch) -> None:
    """设备库不可读时同样 `ready=false`（7.5 节 ready 的第二项检查）。"""
    all_ready(monkeypatch)
    meta_router = importlib.import_module("api_service.routers.meta")
    monkeypatch.setattr(
        meta_router,
        "resolve_device_library_status",
        lambda settings: DeviceLibraryStatus(
            available=False, file_name="", device_count=0, mode_counts={}, error="设备库不可用（FileNotFoundError）"
        ),
    )

    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json()["data"]["device_library"]["available"] is False


def test_healthz_reports_queue_depth(client, settings: APISettings) -> None:
    """`queue_depth` 反映排队/运行中的任务数（T6 队列复用该统计）。"""
    insert_task(settings.db_path, "tsk_queued", "queued")
    insert_task(settings.db_path, "tsk_running", "running")
    insert_task(settings.db_path, "tsk_done", "succeeded")

    response = client.get("/healthz")

    data = response.json()["data"]
    assert data["queue_depth"] == 2
    assert data["running_tasks"] == 1


# --------------------------------------------------------------------------- #
# 2. /api/v1/version
# --------------------------------------------------------------------------- #


def test_version_matches_configs(client) -> None:
    """三版本与 `config/configs.py` 一致（计划书 9.2 节第 10 项）。"""
    response = client.get("/api/v1/version")

    assert response.status_code == 200  # 免鉴权
    body = response.json()
    data = body["data"]
    assert data["app_name"] == configs.APP_NAME
    assert data["app_version"] == configs.APP_VERSION
    assert data["package_version"] == configs.PYPROJECT_PACKAGE_VERSION
    assert data["api_version"] == API_VERSION
    assert data["api_prefix"] == "/api/v1"
    assert data["openapi_url"] == "/api/v1/openapi.json"
    assert body["request_id"].startswith("req_")


# --------------------------------------------------------------------------- #
# 3. request_id 生成与回显
# --------------------------------------------------------------------------- #


def test_request_id_is_generated_and_unique(client) -> None:
    """未带 X-Request-Id 时服务生成，两个请求的 ID 不同。"""
    first = client.get("/api/v1/version").json()["request_id"]
    second = client.get("/api/v1/version").json()["request_id"]

    assert first.startswith("req_")
    assert second.startswith("req_")
    assert first != second


def test_request_id_is_echoed_from_client_header(client) -> None:
    """客户端透传合法 X-Request-Id 时原样回显（body + 响应头）。"""
    response = client.get(
        "/api/v1/version", headers={"X-Request-Id": "trace-abc-123"}
    )

    assert response.json()["request_id"] == "trace-abc-123"
    assert response.headers["X-Request-Id"] == "trace-abc-123"


def test_invalid_request_id_is_replaced(client) -> None:
    """非法 X-Request-Id（含空格/标点）被替换为服务生成的 ID。"""
    response = client.get(
        "/api/v1/version", headers={"X-Request-Id": "bad id!!<script>"}
    )

    request_id = response.json()["request_id"]
    assert request_id != "bad id!!<script>"
    assert request_id.startswith("req_")
    assert response.headers["X-Request-Id"] == request_id


# --------------------------------------------------------------------------- #
# 4. /api/v1/capabilities 与真实端点（T14 起已无占位路由）
# --------------------------------------------------------------------------- #


def test_capabilities_contract(client, settings: APISettings) -> None:
    """能力清单字段与限制值（AI 用它决定参数，5.5 节）。"""
    response = client.get("/api/v1/capabilities", headers=auth_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["api_version"] == API_VERSION
    assert data["scopes"] == [
        "read",
        "tasks:read",
        "tasks:write",
        "devices:read",
        "proxies:test",
        "config:read",
        "admin",
        # 2026-11-26 实例需求 §4.6 FR-6.2：三个新 scope 追加在末尾
        "instances:read",
        "instances:write",
        "instances:cdp",
    ]
    limits = data["limits"]
    assert limits["max_task_count"] == 20
    assert limits["max_scan_count"] == 20
    assert limits["max_target_urls"] == 10
    assert limits["max_concurrency"] == settings.max_concurrency
    assert limits["rate_limit_per_minute"] == settings.rate_limit_per_minute
    # T12 收口：feature_flags 全部为 true，且每一项都对应真实端点（不再有"声明与实现"漂移）
    flags = data["feature_flags"]
    assert flags == {
        "tasks": True,
        "events_sse": True,
        "webhook": True,
        "results": True,
        "artifacts": True,
        "resources": True,
        "mcp": True,
        "preview": True,
        "dry_run": True,
        # 2026-11-26 实例需求 §4.3 FR-3.4
        "instances": True,
        "cdp": True,
    }
    assert data["deprecations"] == []


def test_openapi_lists_real_task_and_resource_endpoints(client) -> None:
    """OpenAPI 里 tasks / resources 均为真实端点，旧的占位路由已全部拆除。"""
    openapi = client.get("/api/v1/openapi.json").json()["paths"]

    # 真实任务端点（T8）
    assert "post" in openapi["/api/v1/tasks"]
    assert "get" in openapi["/api/v1/tasks/{task_id}"]
    # 真实资源端点（T9）
    for path in (
        "/api/v1/devices/stats",
        "/api/v1/devices/preview",
        "/api/v1/proxies/test",
        "/api/v1/config",
    ):
        assert path in openapi, f"OpenAPI 缺少资源端点 {path}"
    # 内部占位路径（统一以 /api/v1/_ 开头）不应再出现在契约里
    assert [path for path in openapi if path.startswith("/api/v1/_")] == []



def test_tools_json_is_public_idempotent_and_lists_all_tools(client) -> None:
    """GET /api/v1/tools.json：免鉴权、幂等、信封包裹 20 个工具（10 任务 + 8 实例 + 2 浏览器）。"""
    first = client.get("/api/v1/tools.json")
    second = client.get("/api/v1/tools.json")

    assert first.status_code == 200, first.text
    body = first.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["err_code"] is None
    assert body["request_id"].startswith("req_")
    assert second.status_code == 200
    assert second.json()["data"] == body["data"], "tools.json 必须幂等（同一份定义）"

    payload = body["data"]
    assert set(payload) == {"tools"}
    tools = payload["tools"]
    assert [tool["name"] for tool in tools] == [
        "kunkun_server_status",
        "kunkun_preview_task",
        "kunkun_run_task",
        "kunkun_get_task",
        "kunkun_wait_task",
        "kunkun_get_results",
        "kunkun_cancel_task",
        "kunkun_list_devices",
        "kunkun_check_proxy",
        "kunkun_get_report",
        # 2026-11-26 实例需求 §5.7：8 个设备实例工具追加在任务工具之后
        "kunkun_instance_create",
        "kunkun_instance_list",
        "kunkun_instance_get",
        "kunkun_instance_cdp",
        "kunkun_instance_act",
        "kunkun_instance_screenshot",
        "kunkun_instance_actions",
        "kunkun_instance_close",
        # 2026-11-26 浏览器供给计划 §7.3：2 个浏览器工具追加在最后（18 → 20）
        "kunkun_browser_status",
        "kunkun_browser_install",
    ]
    for tool in tools:
        assert tool["title"], f"{tool['name']} 缺少 title"
        assert tool["description"], f"{tool['name']} 缺少 description"
        assert tool["inputSchema"]["type"] == "object"
        assert set(tool["annotations"]) == {
            "readOnlyHint",
            "idempotentHint",
            "openWorldHint",
            "destructiveHint",
        }
        assert all(isinstance(value, bool) for value in tool["annotations"].values())

    annotations = {tool["name"]: tool["annotations"] for tool in tools}
    assert annotations["kunkun_run_task"] == {
        "readOnlyHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
        "destructiveHint": False,
    }
    assert annotations["kunkun_get_task"]["readOnlyHint"] is True


def test_tools_json_matches_mcp_tools_list(client) -> None:
    """tools.json 与 MCP tools/list 共用同一份定义（tools.py 是唯一定义来源）。"""
    from api_service import tools as tools_module

    response = client.get("/api/v1/tools.json")

    assert response.status_code == 200
    assert response.json()["data"] == tools_module.build_tools_payload()


def test_tools_json_appears_in_openapi(client) -> None:
    """OpenAPI 里必须出现 /api/v1/tools.json，且带中文 summary/description。"""
    schema = client.get("/api/v1/openapi.json").json()

    operation = schema["paths"]["/api/v1/tools.json"]["get"]
    assert operation["summary"]
    assert any("\u4e00" <= char <= "\u9fff" for char in operation["summary"])
    assert operation["description"]
    assert operation.get("security") in (None, []), "tools.json 免鉴权，不应声明 security"


def test_openapi_lists_meta_and_all_routers(client) -> None:
    """OpenAPI 3.1 里能看到 meta / tasks / resources / admin 真实端点与中文 summary。"""
    response = client.get("/api/v1/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["openapi"].startswith("3.1")
    paths = schema["paths"]
    for expected in (
        "/healthz",
        "/api/v1/version",
        "/api/v1/capabilities",
        "/api/v1/tools.json",
        "/api/v1/tasks",
        "/api/v1/devices/stats",
        "/api/v1/admin/tokens",
    ):
        assert expected in paths, f"OpenAPI 缺少 {expected}"

    tag_names = {tag["name"] for tag in schema.get("tags", [])}
    assert {"meta", "tasks", "resources", "admin"} <= tag_names

    # 每个端点必须有中文 summary（给 AI 读的契约，5.4 节）
    for path, operations in paths.items():
        for method, operation in operations.items():
            if method in {"get", "post", "put", "delete", "patch"}:
                summary = operation.get("summary") or ""
                assert any("一" <= char <= "鿿" for char in summary), (
                    f"{method.upper()} {path} 缺少中文 summary"
                )


# --------------------------------------------------------------------------- #
# 5. 全局异常处理器
# --------------------------------------------------------------------------- #


def test_validation_error_returns_invalid_spec(settings: APISettings) -> None:
    """请求体校验失败 → 422 invalid_spec + data.fields[]（字段路径）。"""
    application = create_app(settings)

    @application.post("/api/v1/_test/echo")
    async def _echo(payload: dict[str, int]) -> dict[str, int]:
        return payload

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post("/api/v1/_test/echo", json={"count": "not-a-number"})
    storage.close_connections()

    assert response.status_code == 422
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 422
    assert body["err_code"] == "invalid_spec"
    fields = body["data"]["fields"]
    assert fields and any("count" in item["field"] for item in fields)
    assert body["request_id"].startswith("req_")


def test_unexpected_error_returns_500_internal_error(settings: APISettings) -> None:
    """未捕获异常 → 500 internal_error，request_id 必带、堆栈只进日志。"""
    application = create_app(settings)

    @application.get("/api/v1/_test/boom")
    async def _boom() -> None:
        raise RuntimeError("预期内的测试异常")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/_test/boom")
    storage.close_connections()

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == 500
    assert body["err_code"] == "internal_error"
    assert body["request_id"].startswith("req_")
    assert "Traceback" not in response.text
    assert "预期内的测试异常" not in response.text


def test_unknown_route_returns_404_envelope(client) -> None:
    """未知路径也是统一信封：404 not_found。"""
    response = client.get("/api/v1/not-exists")

    assert response.status_code == 404
    body = response.json()
    assert body["err_code"] == "not_found"
    assert body["code"] == 404
    assert body["request_id"].startswith("req_")


def test_method_not_allowed_returns_envelope(client) -> None:
    """方法不允许（405）同样落到稳定 err_code，不出现 err_code=null。"""
    response = client.delete("/healthz")

    assert response.status_code == 405
    body = response.json()
    assert body["err_code"] is not None
    assert body["code"] == 405


# --------------------------------------------------------------------------- #
# 6. storage：建表、迁移、写入、审计、db_path 注水
# --------------------------------------------------------------------------- #


def test_storage_init_creates_tables_and_meta(tmp_path: Path) -> None:
    """tmp 路径下可建表，schema_meta 记录版本，WAL + busy_timeout 生效。"""
    db_path = tmp_path / "db" / "kunkun.db"

    storage.init_db(db_path)

    conn = storage.get_connection(db_path)
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert set(storage.TABLES) <= tables
    assert storage.get_schema_version(db_path) == storage.SCHEMA_VERSION
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    storage.close_connections(db_path)


def test_storage_init_is_idempotent(tmp_path: Path) -> None:
    """重复 init_db 不报错、版本不漂移（迁移可重入）。"""
    db_path = tmp_path / "kunkun.db"

    storage.init_db(db_path)
    storage.init_db(db_path)

    assert storage.get_schema_version(db_path) == storage.SCHEMA_VERSION
    storage.close_connections(db_path)


def test_storage_write_and_queue_depth(tmp_path: Path) -> None:
    """建表后可写入，queue_depth 只统计活动态。"""
    db_path = tmp_path / "kunkun.db"
    storage.init_db(db_path)

    insert_task(db_path, "tsk_1", "queued")
    assert storage.queue_depth(db_path) == 1

    insert_task(db_path, "tsk_2", "running")
    assert storage.queue_depth(db_path) == 2
    assert storage.running_task_count(db_path) == 1

    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        conn.execute("UPDATE tasks SET status = 'succeeded' WHERE task_id = 'tsk_1'")
    assert storage.queue_depth(db_path) == 1

    row = conn.execute("SELECT status FROM tasks WHERE task_id = 'tsk_2'").fetchone()
    assert row["status"] == "running"
    storage.close_connections(db_path)


def test_storage_db_path_injection_isolates_databases(tmp_path: Path) -> None:
    """db_path 注水：不同路径互不影响（测试与打包运行目录都靠它）。"""
    db_a = tmp_path / "a" / "kunkun.db"
    db_b = tmp_path / "b" / "kunkun.db"
    storage.init_db(db_a)
    storage.init_db(db_b)

    insert_task(db_a, "tsk_a")
    insert_task(db_b, "tsk_b")

    assert storage.queue_depth(db_a) == 1
    assert storage.queue_depth(db_b) == 1
    conn_a = storage.get_connection(db_a)
    assert [row["task_id"] for row in conn_a.execute("SELECT task_id FROM tasks")] == ["tsk_a"]
    storage.close_connections(db_a)
    storage.close_connections(db_b)


def test_storage_ping_proves_writable(tmp_path: Path) -> None:
    """`ping` 写入 healthcheck_at，证明 DB 可连接且可写（7.5 节）。"""
    db_path = tmp_path / "kunkun.db"
    storage.init_db(db_path)

    ok, error = storage.ping(db_path)

    assert ok is True
    assert error is None
    assert storage.get_meta(storage.HEALTHCHECK_KEY, db_path)
    storage.close_connections(db_path)


def test_storage_audit_log_records_request_id(tmp_path: Path) -> None:
    """审计写入包含 request_id / token_id / status（T11 会扩展 JSONL 双写）。"""
    db_path = tmp_path / "kunkun.db"
    storage.init_db(db_path)

    storage.record_audit(
        method="POST",
        path="/api/v1/tasks",
        status=202,
        request_id="req_audit_1",
        token_id="tok_test",
        ip="127.0.0.1",
        spec_digest="digest",
        detail={"note": "中文不转义"},
        db_path=db_path,
    )

    entries = storage.list_audit_log(db_path=db_path)
    assert entries[0]["request_id"] == "req_audit_1"
    assert entries[0]["token_id"] == "tok_test"
    assert entries[0]["status"] == 202
    assert entries[0]["method"] == "POST"
    storage.close_connections(db_path)


def test_storage_connection_is_thread_local(tmp_path: Path) -> None:
    """thread-local 连接：同线程复用，跨线程不复用（避免 sqlite 跨线程错误）。"""
    db_path = tmp_path / "kunkun.db"
    storage.init_db(db_path)

    main_connection = storage.get_connection(db_path)
    assert storage.get_connection(db_path) is main_connection

    seen: dict[str, int] = {}

    def worker() -> None:
        try:
            seen["id"] = id(storage.get_connection(db_path))
        finally:
            storage.close_connections(db_path)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen["id"] != id(main_connection)
    storage.close_connections(db_path)


def test_storage_tokens_hide_hash_in_listing(tmp_path: Path) -> None:
    """`list_tokens` 不回显 token_hash / salt（诊断接口可安全暴露）。"""
    db_path = tmp_path / "kunkun.db"
    storage.init_db(db_path)
    storage.create_api_token(
        name="ops",
        token_hash="hash-value",
        salt="salt-value",
        token_prefix="kk_abcd1234",
        scopes=["read"],
        db_path=db_path,
    )

    tokens = storage.list_tokens(db_path)

    assert tokens[0]["name"] == "ops"
    assert tokens[0]["scopes"] == "read"
    assert "token_hash" not in tokens[0]
    assert "salt" not in tokens[0]
    storage.close_connections(db_path)

# --------------------------------------------------------------------------- #
# 7. 配置 env 与写操作审计
# --------------------------------------------------------------------------- #


def test_load_settings_reads_required_env(tmp_path: Path) -> None:
    """五个必需 env（HOST/PORT/DATA_DIR/MAX_CONCURRENCY/RATE_LIMIT）优先于默认值。"""
    from api_service.config import load_settings

    env = {
        "KUNKUN_API_HOST": "127.0.0.2",
        "KUNKUN_API_PORT": "8901",
        "KUNKUN_API_DATA_DIR": str(tmp_path / "envdata"),
        "KUNKUN_API_MAX_CONCURRENCY": "4",
        "KUNKUN_API_RATE_LIMIT": "7",
    }

    settings = load_settings(env)

    assert settings.host == "127.0.0.2"
    assert settings.port == 8901
    assert settings.max_concurrency == 4
    assert settings.rate_limit_per_minute == 7
    assert settings.data_dir == tmp_path / "envdata"
    assert settings.db_path == tmp_path / "envdata" / "kunkun.db"
    assert settings.runs_dir == tmp_path / "envdata" / "runs"
    assert settings.token_file == tmp_path / "envdata" / "api_token.txt"


def test_write_request_is_audited(settings: APISettings) -> None:
    """写操作经中间件落审计：method/path/status/request_id/token_id 齐全（7.5 节）。"""
    application = create_app(settings)

    # 模拟真实写端点：带 tasks:write 依赖，中间件才能把 token_id 记进审计
    @application.post("/api/v1/_test/write")
    async def _write(
        _context=Depends(require_scopes("tasks:write")),
    ) -> dict[str, bool]:
        return {"ok": True}

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/v1/_test/write",
            headers={
                **auth_headers(settings),
                "X-Request-Id": "req-audit-http",
            },
        )
        entries = storage.list_audit_log(limit=10, db_path=settings.db_path)
    storage.close_connections()

    assert response.status_code == 200
    assert entries, "写操作必须落审计日志"
    entry = entries[0]
    assert entry["method"] == "POST"
    assert entry["path"] == "/api/v1/_test/write"
    assert entry["status"] == 200
    assert entry["request_id"] == "req-audit-http"
    assert entry["token_id"], "审计必须记录 token_id"
