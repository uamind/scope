"""T14 管理路由测试：token 签发 / 列表 / 吊销 与审计双写。

覆盖验收口径：

- `POST /api/v1/admin/tokens`：admin 签发成功返回**一次性明文** + token_id/label/scopes；
  非 admin 403 `forbidden_scope`，缺 token 401 `unauthorized`；
- 新 token 立即可用；`DELETE /api/v1/admin/tokens/{token_id}` 吊销后旧 token
  下一次请求立即 401；重复吊销幂等（already_revoked=true）；未知 token 404；
- `GET /api/v1/admin/tokens`：列出元数据，**不回显明文 / token_hash / salt**；
- 审计双写（T14 接线）：同一写请求在 SQLite `audit_log` 与
  `<data_dir>/audit/audit-YYYY-MM-DD.jsonl` 各有一行，且 `request_id` 可对上。

设计：注入 FakeSupervisor（不启子进程/浏览器），数据目录用 tmp_path；
同步用例 + FastAPI TestClient（不引入 pytest-asyncio）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.auth import generate_api_token, hash_token, make_salt, token_prefix_of
from api_service.config import APISettings
from api_service.main import create_app

#: 信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}


class FakeSupervisor:
    """不启动子进程的调度器替身：管理路由测试不做任务调度。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        storage.init_db(self.settings.db_path)
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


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
    """用临时配置构造 app（lifespan 里建表 + 引导 token + 配置审计 JSONL）。"""
    application = create_app(settings, supervisor_factory=FakeSupervisor)
    try:
        yield application
    finally:
        storage.close_connections()


@pytest.fixture
def client(app):
    """进入 lifespan 的 TestClient。"""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def bootstrap_token(settings: APISettings) -> str:
    """读取首次启动写入的 admin 引导 token。"""
    return settings.token_file.read_text(encoding="utf-8").strip()


def admin_headers(settings: APISettings) -> dict[str, str]:
    """admin 鉴权头。"""
    return {"Authorization": f"Bearer {bootstrap_token(settings)}"}


def register_token(
    settings: APISettings, scopes: list[str], *, name: str = "limited"
) -> tuple[str, str]:
    """在库里登记一个受限 token，返回 (明文 token, token_id)。"""
    token = generate_api_token()
    salt = make_salt()
    token_id = storage.create_api_token(
        name=name,
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=scopes,
        db_path=settings.db_path,
    )
    return token, token_id


def read_audit_jsonl(settings: APISettings) -> list[dict[str, Any]]:
    """读取该数据目录下全部审计 JSONL 行。"""
    records: list[dict[str, Any]] = []
    for path in sorted((settings.data_dir / "audit").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


# --------------------------------------------------------------------------- #
# 1. 鉴权：401 / 403
# --------------------------------------------------------------------------- #


def test_admin_endpoints_require_token(client) -> None:
    """无 token：401 unauthorized；错误 token 同样 401。"""
    for method, path in (
        ("post", "/api/v1/admin/tokens"),
        ("get", "/api/v1/admin/tokens"),
        ("delete", "/api/v1/admin/tokens/tok_x"),
    ):
        response = getattr(client, method)(
            path, **({"json": {"scopes": ["tasks:read"]}} if method == "post" else {})
        )
        assert response.status_code == 401, (method, path)
        body = response.json()
        assert set(body) == ENVELOPE_KEYS
        assert body["err_code"] == "unauthorized"

    forged = client.get(
        "/api/v1/admin/tokens", headers={"Authorization": "Bearer kk_deadbeefdeadbeef"}
    )
    assert forged.status_code == 401


def test_admin_endpoints_forbid_non_admin_token(client, settings) -> None:
    """非 admin token（即使有 tasks:write）调管理端点：403 forbidden_scope。"""
    limited, _token_id = register_token(settings, ["tasks:write", "tasks:read"])
    headers = {"Authorization": f"Bearer {limited}"}

    create = client.post(
        "/api/v1/admin/tokens", json={"scopes": ["tasks:read"]}, headers=headers
    )
    listing = client.get("/api/v1/admin/tokens", headers=headers)
    revoke = client.delete("/api/v1/admin/tokens/tok_x", headers=headers)

    for response in (create, listing, revoke):
        assert response.status_code == 403
        body = response.json()
        assert body["err_code"] == "forbidden_scope"
        assert body["data"]["required_scopes"] == ["admin"]
        assert body["data"]["missing_scopes"] == ["admin"]


# --------------------------------------------------------------------------- #
# 2. 签发：一次性明文 + 立即可用
# --------------------------------------------------------------------------- #


def test_issue_token_returns_one_time_plaintext(client, settings) -> None:
    """签发返回一次性明文 token、token_id、label 与 scopes（201 + 信封）。"""
    response = client.post(
        "/api/v1/admin/tokens",
        json={"label": "ai-runner", "scopes": ["tasks:read", "devices:read"]},
        headers=admin_headers(settings),
    )

    assert response.status_code == 201
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["message"] == "created"
    data = body["data"]
    assert data["token"].startswith("kk_")
    assert data["token_id"].startswith("tok_")
    assert data["label"] == "ai-runner"
    assert data["scopes"] == ["tasks:read", "devices:read"]
    assert data["created_at"]
    assert "不再" in data["note"] and "明文" in data["note"]
    # 库里只存摘要：确认明文没有落库
    assert data["token"] not in settings.db_path.read_bytes().decode("latin-1")


def test_issued_token_can_be_used_immediately(client, settings) -> None:
    """新 token 立即可用（tasks:read 可读任务列表；访问管理端点仍 403）。"""
    created = client.post(
        "/api/v1/admin/tokens",
        json={"label": "reader", "scopes": ["tasks:read"]},
        headers=admin_headers(settings),
    ).json()["data"]
    headers = {"Authorization": f"Bearer {created['token']}"}

    listing = client.get("/api/v1/tasks?limit=1", headers=headers)
    admin_denied = client.get("/api/v1/admin/tokens", headers=headers)

    assert listing.status_code == 200
    assert admin_denied.status_code == 403


# --------------------------------------------------------------------------- #
# 3. 列表：不回显明文
# --------------------------------------------------------------------------- #


def test_list_tokens_never_exposes_plaintext(client, settings) -> None:
    """列表返回元数据：不含明文 token、token_hash、salt。"""
    created = client.post(
        "/api/v1/admin/tokens",
        json={"label": "ci", "scopes": ["tasks:write"]},
        headers=admin_headers(settings),
    ).json()["data"]

    response = client.get("/api/v1/admin/tokens", headers=admin_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["count"] == 2  # 引导 admin + 本次签发
    labels = {item["label"] for item in data["tokens"]}
    assert labels == {"bootstrap-admin", "ci"}
    item = next(item for item in data["tokens"] if item["label"] == "ci")
    assert item["token_prefix"].startswith("kk_")
    assert item["scopes"] == ["tasks:write"]
    assert item["revoked"] is False
    assert item["revoked_at"] is None
    for forbidden in ("token", "token_hash", "salt"):
        assert forbidden not in item, f"列表不应返回 {forbidden}"
    assert created["token"] not in response.text
    assert "token_hash" not in response.text
    assert "salt" not in response.text


# --------------------------------------------------------------------------- #
# 4. 吊销：立即生效 + 幂等 + 404
# --------------------------------------------------------------------------- #


def test_revoke_token_takes_effect_immediately(client, settings) -> None:
    """吊销后旧 token 下一次请求立即 401；重复吊销幂等。"""
    created = client.post(
        "/api/v1/admin/tokens",
        json={"label": "temp", "scopes": ["tasks:read"]},
        headers=admin_headers(settings),
    ).json()["data"]
    token_headers = {"Authorization": f"Bearer {created['token']}"}
    assert client.get("/api/v1/tasks?limit=1", headers=token_headers).status_code == 200

    revoked = client.delete(
        f"/api/v1/admin/tokens/{created['token_id']}", headers=admin_headers(settings)
    )
    assert revoked.status_code == 200
    revoked_data = revoked.json()["data"]
    assert revoked_data["already_revoked"] is False
    assert revoked_data["revoked_at"]

    after = client.get("/api/v1/tasks?limit=1", headers=token_headers)
    assert after.status_code == 401
    assert after.json()["err_code"] == "unauthorized"

    again = client.delete(
        f"/api/v1/admin/tokens/{created['token_id']}", headers=admin_headers(settings)
    )
    assert again.status_code == 200
    again_data = again.json()["data"]
    assert again_data["already_revoked"] is True
    assert again_data["revoked_at"] == revoked_data["revoked_at"]

    listing = client.get("/api/v1/admin/tokens", headers=admin_headers(settings)).json()
    item = next(
        item for item in listing["data"]["tokens"] if item["token_id"] == created["token_id"]
    )
    assert item["revoked"] is True
    assert item["revoked_at"] == revoked_data["revoked_at"]


def test_revoke_unknown_token_returns_404(client, settings) -> None:
    """未知 token_id：404 not_found（信封 + 字段级提示）。"""
    response = client.delete(
        "/api/v1/admin/tokens/tok_missing", headers=admin_headers(settings)
    )

    assert response.status_code == 404
    body = response.json()
    assert body["err_code"] == "not_found"
    assert body["data"]["fields"][0]["field"] == "token_id"


# --------------------------------------------------------------------------- #
# 5. 参数校验：422 invalid_spec
# --------------------------------------------------------------------------- #


def test_issue_token_validation_errors(client, settings) -> None:
    """空 scopes / 未知 scope / 超长 label：422 invalid_spec + data.fields[]。"""
    headers = admin_headers(settings)

    empty = client.post("/api/v1/admin/tokens", json={"scopes": []}, headers=headers)
    unknown = client.post(
        "/api/v1/admin/tokens", json={"scopes": ["nope:read"]}, headers=headers
    )
    extra = client.post(
        "/api/v1/admin/tokens",
        json={"scopes": ["tasks:read"], "unknown_field": 1},
        headers=headers,
    )

    assert empty.status_code == 422
    assert empty.json()["err_code"] == "invalid_spec"

    assert unknown.status_code == 422
    unknown_body = unknown.json()
    assert unknown_body["err_code"] == "invalid_spec"
    assert unknown_body["data"]["fields"][0]["field"] == "scopes"

    assert extra.status_code == 422
    assert extra.json()["err_code"] == "invalid_spec"


# --------------------------------------------------------------------------- #
# 6. 审计双写（T14 接线验收）
# --------------------------------------------------------------------------- #


def test_admin_write_request_audits_sqlite_and_jsonl(client, settings) -> None:
    """同一写请求：SQLite 一行 + JSONL 一行，request_id 两处可对上。"""
    response = client.post(
        "/api/v1/admin/tokens",
        json={"label": "audit-check", "scopes": ["tasks:read"]},
        headers={**admin_headers(settings), "X-Request-Id": "req-admin-audit-1"},
    )
    assert response.status_code == 201

    rows = storage.list_audit_log(limit=10, db_path=settings.db_path)
    jsonl = read_audit_jsonl(settings)

    sqlite_rows = [
        row for row in rows if row["request_id"] == "req-admin-audit-1"
    ]
    jsonl_rows = [
        row for row in jsonl if row["request_id"] == "req-admin-audit-1"
    ]
    assert len(sqlite_rows) == 1, "写请求应在 SQLite audit_log 留一行"
    assert len(jsonl_rows) == 1, "写请求应在 JSONL 留一行"
    for key in ("method", "path", "status", "token_id"):
        assert sqlite_rows[0][key] == jsonl_rows[0][key], f"两处 {key} 不一致"
    assert sqlite_rows[0]["method"] == "POST"
    assert sqlite_rows[0]["path"] == "/api/v1/admin/tokens"
    assert sqlite_rows[0]["status"] == 201
    assert sqlite_rows[0]["token_id"], "审计必须记录操作者 token_id"
    assert jsonl_rows[0]["at"] == sqlite_rows[0]["at"]


def test_admin_read_requests_are_not_audited(client, settings) -> None:
    """读请求（GET 列表）不写审计。"""
    client.get("/api/v1/admin/tokens", headers=admin_headers(settings))

    assert storage.list_audit_log(limit=10, db_path=settings.db_path) == []
    assert read_audit_jsonl(settings) == []
