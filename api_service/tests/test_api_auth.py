"""api_service 鉴权与限流单元测试（计划书 7.1 / 7.6 / 9.2 节第 6 项）。

覆盖验收口径：

- 无 token → 401 `unauthorized`；正确 token → 200；
- 缺 scope → 403 `forbidden_scope`（带 required_scopes / missing_scopes）；
- 已吊销 token → 401；
- 触发限流 → 429 `rate_limited` + `Retry-After` 头；
- 首次启动引导 token 落盘（600）且幂等。
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.auth import (
    SCOPES,
    effective_scopes,
    ensure_bootstrap_token,
    generate_api_token,
    hash_token,
    make_salt,
    mask_token,
    token_prefix_of,
)
from api_service.config import APISettings
from api_service.main import create_app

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
    """进入 lifespan 的 TestClient（启动即初始化数据库与引导 token）。"""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def bootstrap_token(settings: APISettings) -> str:
    """读取首次启动写入的 admin token。"""
    value = settings.token_file.read_text(encoding="utf-8").strip()
    assert value.startswith("kk_"), "引导 token 必须以 kk_ 开头"
    return value


def register_token(
    settings: APISettings, scopes: list[str], *, name: str = "test-token"
) -> tuple[str, str]:
    """直接在库里登记一个受限 token，返回 `(明文 token, token_id)`。"""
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


# --------------------------------------------------------------------------- #
# 1. 无 token / 错 token → 401 unauthorized
# --------------------------------------------------------------------------- #


def test_missing_token_returns_401_unauthorized(client) -> None:
    """不带 token 访问受保护端点：401 + 统一信封 + WWW-Authenticate。"""
    response = client.get("/api/v1/capabilities")

    assert response.status_code == 401
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 401
    assert body["err_code"] == "unauthorized"
    assert body["message"]
    assert body["request_id"].startswith("req_")
    assert body["data"]["retriable"] is False
    assert response.headers["WWW-Authenticate"] == "Bearer"
    # 中文不转义、charset 显式声明（计划书 5.1 节编码约定）
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert "缺少 API token" in response.text


def test_invalid_token_returns_401(client) -> None:
    """伪造 token / 错误 scheme 都是 401，且不泄漏内部细节。"""
    forged = client.get(
        "/api/v1/capabilities", headers={"Authorization": "Bearer kk_deadbeefdeadbeef"}
    )
    assert forged.status_code == 401
    assert forged.json()["err_code"] == "unauthorized"

    wrong_scheme = client.get(
        "/api/v1/capabilities", headers={"Authorization": "Basic abcdef"}
    )
    assert wrong_scheme.status_code == 401
    assert wrong_scheme.json()["err_code"] == "unauthorized"
    assert "Bearer" in wrong_scheme.json()["data"]["hint"]


def test_revoked_token_returns_401(client, settings) -> None:
    """已吊销 token 立刻失效（计划书 7.1 节）。"""
    token, token_id = register_token(settings, ["tasks:read"])
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/tasks?limit=1", headers=headers).status_code == 200

    storage.revoke_token(token_id, db_path=settings.db_path)

    revoked = client.get("/api/v1/tasks?limit=1", headers=headers)
    assert revoked.status_code == 401
    assert revoked.json()["err_code"] == "unauthorized"


# --------------------------------------------------------------------------- #
# 2. 正确 token → 200；X-API-Key 同样可用
# --------------------------------------------------------------------------- #


def test_correct_token_returns_200(client, settings) -> None:
    """引导 admin token 访问 /capabilities：200 且 code == 0。"""
    response = client.get(
        "/api/v1/capabilities",
        headers={"Authorization": f"Bearer {bootstrap_token(settings)}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["err_code"] is None
    assert body["message"] == "ok"
    assert body["data"]["scopes"] == list(SCOPES)


def test_x_api_key_header_is_accepted(client, settings) -> None:
    """`X-API-Key` 与 Bearer 等价（计划书 7.1 节）。"""
    response = client.get(
        "/api/v1/capabilities", headers={"X-API-Key": bootstrap_token(settings)}
    )

    assert response.status_code == 200
    assert response.json()["code"] == 0


def test_token_usage_is_recorded(client, settings) -> None:
    """鉴权成功后记录 last_used_at / last_used_ip（便于排查泄漏）。"""
    response = client.get(
        "/api/v1/capabilities",
        headers={"Authorization": f"Bearer {bootstrap_token(settings)}"},
    )
    assert response.status_code == 200

    tokens = storage.list_tokens(settings.db_path)
    assert len(tokens) == 1
    assert tokens[0]["last_used_at"]
    assert tokens[0]["last_used_ip"]


# --------------------------------------------------------------------------- #
# 3. 缺 scope → 403 forbidden_scope
# --------------------------------------------------------------------------- #


def test_missing_scope_returns_403_forbidden_scope(client, settings) -> None:
    """只有 tasks:read 的 token 访问需要 read 的 /capabilities：403 + 所需 scope。"""
    token, _token_id = register_token(settings, ["tasks:read"])

    response = client.get(
        "/api/v1/capabilities", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == 403
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["read"]
    assert body["data"]["missing_scopes"] == ["read"]
    assert body["data"]["retriable"] is False
    assert body["request_id"].startswith("req_")


def test_scope_matrix_on_tasks_list(client, settings) -> None:
    """任务列表要求 tasks:read；只有 devices:read 的 token 被拒（T14 改真实端点）。"""
    token, _token_id = register_token(settings, ["devices:read"])

    forbidden = client.get(
        "/api/v1/tasks?limit=1", headers={"Authorization": f"Bearer {token}"}
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["data"]["required_scopes"] == ["tasks:read"]

    allowed = client.get(
        "/api/v1/tasks?limit=1",
        headers={"Authorization": f"Bearer {bootstrap_token(settings)}"},
    )
    assert allowed.status_code == 200


# --------------------------------------------------------------------------- #
# 4. 限流：429 rate_limited + Retry-After
# --------------------------------------------------------------------------- #


def test_rate_limit_returns_429_with_retry_after(tmp_path: Path) -> None:
    """每分钟 1 次的限流配置下，第二次请求 429 并带 Retry-After。"""
    settings = make_settings(tmp_path, rate_limit_per_minute=1)
    application = create_app(settings)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            headers = {"Authorization": f"Bearer {bootstrap_token(settings)}"}
            first = client.get("/api/v1/capabilities", headers=headers)
            second = client.get("/api/v1/capabilities", headers=headers)
    finally:
        storage.close_connections()

    assert first.status_code == 200

    assert second.status_code == 429
    body = second.json()
    assert body["code"] == 429
    assert body["err_code"] == "rate_limited"
    assert body["data"]["retriable"] is True
    assert body["data"]["limit_per_window"] == 1
    retry_after = second.headers.get("Retry-After")
    assert retry_after is not None
    assert int(retry_after) >= 1


# --------------------------------------------------------------------------- #
# 5. 首次启动引导：600 权限 + 幂等
# --------------------------------------------------------------------------- #


def test_bootstrap_token_file_is_private_and_idempotent(client, settings) -> None:
    """引导 token 落盘为 600，且重复启动不再生成新 token。"""
    token = bootstrap_token(settings)
    assert len(token) > len("kk_") + 20

    mode = stat.S_IMODE(settings.token_file.stat().st_mode)
    assert mode == 0o600, f"token 文件权限应为 600，实际 {oct(mode)}"

    # 重复引导：库里已有 token 时返回 None，不覆盖文件
    assert ensure_bootstrap_token(settings) is None
    assert settings.token_file.read_text(encoding="utf-8").strip() == token
    assert storage.count_tokens(settings.db_path) == 1


# --------------------------------------------------------------------------- #
# 6. scope 展开与 token 掩码
# --------------------------------------------------------------------------- #


def test_effective_scopes_expands_hierarchy() -> None:
    """admin 蕴含全部；read 蕴含三个只读 scope；未知 scope 被忽略。"""
    assert effective_scopes(["admin"]) == frozenset(SCOPES)
    read_scopes = effective_scopes(["read"])
    assert {"read", "tasks:read", "devices:read", "config:read"} <= read_scopes
    assert "tasks:write" not in read_scopes
    assert effective_scopes(["unknown:scope"]) == frozenset()


def test_mask_token_hides_secret() -> None:
    """日志掩码不包含完整明文 token。"""
    token = generate_api_token()
    masked = mask_token(token)
    assert token not in masked
    assert masked.startswith("kk_")
