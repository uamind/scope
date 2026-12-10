"""T11 安全加固测试（计划书 7.1-7.6 / 9.2 节第 6、7 项）。

覆盖验收口径：

1. **scopes 矩阵**：遍历 app 路由确认每个 `/api/v1` 路由都声明了 scope，
   写路由的 scope 与计划书 5.2 节一致；缺 scope 统一 403 `forbidden_scope`，
   缺 token 401，签发/吊销 token 只有 admin 能做；
2. **限流**：默认 60 次/分钟/token（env 可覆盖），命中返回 429 + `Retry-After`，
   桶按 token 独立、读接口与写接口共享同一 token 配额，且与任务并发上限解耦；
3. **SSRF**：目标/回调 URL 只允许 http/https；默认拒绝回环/私网/链路本地
   （含 169.254.169.254）等字面量地址；`KUNKUN_API_ALLOW_PRIVATE_TARGETS=1`
   可放行；回调主机需命中 `KUNKUN_API_ALLOWED_CALLBACK_HOSTS` 白名单；
   `require_scopes` 会对写请求 body 生效（422 invalid_target_url + 字段路径）；
4. **审计与脱敏**：写操作一行审计（含 request_id/token_id），SQLite + JSONL 双写，
   落盘前 redact()；响应与日志全文不含 `sk-`、代理口令、`password=`、本机绝对路径。

设计：注入 FakeSupervisor（不启子进程/浏览器），DB 与数据目录都在 tmp_path；
同步用例 + FastAPI TestClient（不引入 pytest-asyncio）。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger

from api_service import audit, auth, ratelimit, storage
from api_service.auth import (
    ADMIN_SCOPE,
    AuthContext,
    allowed_callback_hosts,
    enforce_callback_url,
    enforce_target_url,
    ensure_admin,
    generate_api_token,
    hash_token,
    host_matches_allowlist,
    is_private_host,
    issue_api_token,
    iter_payload_urls,
    iter_route_scopes,
    make_salt,
    require_admin,
    revoke_api_token,
    token_prefix_of,
    validate_callback_url,
    validate_target_url,
)
from api_service.config import APISettings
from api_service.errors import ApiError
from api_service.main import create_app
from api_service.supervisor import TaskNotFoundError
from libs.kunkun_engine.errors import ErrCode

#: 统一信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}
#: 公开（免鉴权）路径：/healthz、/api/v1/version、OpenAPI 文档、tools.json（5.2 节）
PUBLIC_PATHS = {
    "/healthz",
    "/api/v1/version",
    "/api/v1/openapi.json",
    "/api/v1/tools.json",
    "/docs",
    "/mcp",
}
#: 写路由的 scope 期望（计划书 5.2 节）
EXPECTED_WRITE_SCOPES = {
    ("POST", "/api/v1/tasks"): "tasks:write",
    ("POST", "/api/v1/tasks/preview"): "tasks:read",
    ("POST", "/api/v1/tasks/{task_id}/cancel"): "tasks:write",
    ("POST", "/api/v1/tasks/{task_id}/retry"): "tasks:write",
    ("POST", "/api/v1/devices/preview"): "devices:read",
    ("POST", "/api/v1/proxies/test"): "proxies:test",
    # 浏览器供给（2026-11-26 供给计划 §7.1）：安装/验证/卸载都是 admin
    ("POST", "/api/v1/browsers/install"): "admin",
    ("POST", "/api/v1/browsers/verify"): "admin",
    ("DELETE", "/api/v1/browsers/{engine}/{version}"): "admin",
}
#: 一个合法的 TaskSpec 最小请求体（公网目标）
PUBLIC_SPEC = {
    "target": {"url": "https://example.com/landing"},
    "visits": {"task_count": 1},
}
#: Fernet key 形态（32 字节 material -> 44 字符 base64url，末尾 =），用于脱敏断言
FERNET_KEY = base64.urlsafe_b64encode(b"0123456789abcdef0123456789abcdef").decode()


# --------------------------------------------------------------------------- #
# 夹具与工具
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _isolate_audit(tmp_path: Path) -> Iterator[None]:
    """每个用例重置审计配置并关闭 SQLite 连接，避免跨用例串状态。"""
    audit.reset_audit_config()
    try:
        yield
    finally:
        audit.reset_audit_config()
        storage.close_connections()


class FakeSupervisor:
    """不启动子进程的调度器替身：安全测试只碰鉴权/限流/SSRF/审计，不真跑任务。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        storage.init_db(self.settings.db_path)
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def get_task(self, task_id: str) -> Any:
        raise TaskNotFoundError(task_id)

    async def cancel(self, task_id: str) -> None:
        raise TaskNotFoundError(task_id)

    async def retry(self, task_id: str) -> Any:
        raise TaskNotFoundError(task_id)

    async def submit(self, *args: Any, **kwargs: Any) -> str:
        raise AssertionError("安全测试不应真正创建任务")


def make_settings(tmp_path: Path, **overrides: object) -> APISettings:
    """构造指向临时目录的配置（数据目录/运行目录都在 tmp 下）。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    return settings.with_overrides(**overrides) if overrides else settings


@contextmanager
def running_app(
    tmp_path: Path, **overrides: object
) -> Iterator[tuple[TestClient, APISettings, str]]:
    """构造 app（注入 FakeSupervisor）并进入 lifespan，产出 (client, settings, admin_token)。"""
    settings = make_settings(tmp_path, **overrides)
    application = create_app(settings, supervisor_factory=FakeSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            token = settings.token_file.read_text(encoding="utf-8").strip()
            yield client, settings, token
    finally:
        storage.close_connections()


def bearer(token: str) -> dict[str, str]:
    """Bearer 鉴权头。"""
    return {"Authorization": f"Bearer {token}"}


def register_token(
    settings: APISettings, scopes: list[str], *, name: str = "security-test"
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


def admin_context(token_id: str = "tok_operator") -> AuthContext:
    """构造 admin 身份的 AuthContext（用于非 HTTP 场景的 admin 守卫断言）。"""
    return AuthContext(
        token_id=token_id,
        name="operator",
        token_prefix="kk_operator",
        scopes=auth.effective_scopes([ADMIN_SCOPE]),
    )


def limited_context(scopes: list[str], token_id: str = "tok_limited") -> AuthContext:
    """构造受限身份的 AuthContext。"""
    return AuthContext(
        token_id=token_id,
        name="limited",
        token_prefix="kk_limited",
        scopes=auth.effective_scopes(scopes),
    )


# --------------------------------------------------------------------------- #
# 1. scopes 矩阵：每个路由都受 scope 保护
# --------------------------------------------------------------------------- #


def test_scope_matrix_covers_all_api_routes(tmp_path: Path) -> None:
    """`/api/v1` 下除公开路径外，每条路由都必须声明至少一个 scope。"""
    settings = make_settings(tmp_path)
    application = create_app(settings, supervisor_factory=FakeSupervisor)
    scoped_routes = list(iter_route_scopes(application))
    assert scoped_routes, "app.routes 里没有可检查的路由"

    unscoped = [
        (route.path, route.methods)
        for route in scoped_routes
        if route.path.startswith("/api/v1")
        and route.path not in PUBLIC_PATHS
        and not route.scopes
    ]
    assert unscoped == [], f"存在未加 scope 的 /api/v1 路由: {unscoped}"

    public_routes = {route.path: route.scopes for route in scoped_routes if route.path in PUBLIC_PATHS}
    assert public_routes["/healthz"] == ()
    assert public_routes["/api/v1/version"] == ()


def test_write_routes_have_expected_scopes(tmp_path: Path) -> None:
    """写路由（POST/PUT/PATCH/DELETE）的 scope 与计划书 5.2 节一致。"""
    settings = make_settings(tmp_path)
    application = create_app(settings, supervisor_factory=FakeSupervisor)
    actual: dict[tuple[str, str], tuple[str, ...]] = {}
    for route in iter_route_scopes(application):
        for method in route.methods:
            if method in {"POST", "PUT", "PATCH", "DELETE"} and route.path.startswith("/api/v1"):
                actual[(method, route.path)] = route.scopes

    for key, expected_scope in EXPECTED_WRITE_SCOPES.items():
        assert key in actual, f"缺少写路由 {key}"
        assert expected_scope in actual[key], (
            f"{key} 的 scope 应为 {expected_scope}，实际 {actual[key]}"
        )

    assert all(scopes for scopes in actual.values()), "存在未加 scope 的写路由"


def test_capabilities_requires_read_scope(tmp_path: Path) -> None:
    """`/api/v1/capabilities` 必须带 read scope（5.2 节）。"""
    with running_app(tmp_path) as (client, settings, _token):
        limited, _ = register_token(settings, ["tasks:read"])
        response = client.get("/api/v1/capabilities", headers=bearer(limited))
    assert response.status_code == 403
    assert response.json()["data"]["required_scopes"] == ["read"]


def test_unauthenticated_write_returns_401(tmp_path: Path) -> None:
    """无 token 的写请求优先返回 401（而不是 422 参数错误）。"""
    with running_app(tmp_path) as (client, _settings, _token):
        response = client.post("/api/v1/tasks", json=PUBLIC_SPEC)

    assert response.status_code == 401
    assert response.json()["err_code"] == "unauthorized"
    assert response.json()["data"]["retriable"] is False


def test_write_with_read_only_token_returns_403(tmp_path: Path) -> None:
    """只有 tasks:read 的 token 调写路由：403 forbidden_scope + required_scopes。"""
    with running_app(tmp_path) as (client, settings, _token):
        limited, _ = register_token(settings, ["tasks:read"])
        response = client.post("/api/v1/tasks", json=PUBLIC_SPEC, headers=bearer(limited))

    assert response.status_code == 403
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 403
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["tasks:write"]
    assert body["data"]["missing_scopes"] == ["tasks:write"]
    assert body["request_id"].startswith("req_")


def test_missing_scope_matrix_across_routes(tmp_path: Path) -> None:
    """多个写路由在缺 scope 时都统一 403 forbidden_scope（不是 422）。"""
    with running_app(tmp_path) as (client, settings, _token):
        limited, _ = register_token(settings, ["read"])  # 只有只读 scope
        cases = [
            ("/api/v1/tasks/tsk_x/cancel", "tasks:write"),
            ("/api/v1/tasks/tsk_x/retry", "tasks:write"),
            ("/api/v1/proxies/test", "proxies:test"),
        ]
        for path, required in cases:
            response = client.post(path, json={}, headers=bearer(limited))
            assert response.status_code == 403, path
            body = response.json()
            assert body["err_code"] == "forbidden_scope", path
            assert required in body["data"]["required_scopes"], path


# --------------------------------------------------------------------------- #
# 2. admin 才能签发/吊销 token
# --------------------------------------------------------------------------- #


def test_admin_required_for_token_issuance_and_revocation(tmp_path: Path) -> None:
    """非 admin 身份签发/吊销一律 403 forbidden_scope；admin 可正常操作。"""
    with running_app(tmp_path) as (_client, settings, _token):
        with pytest.raises(ApiError) as issue_info:
            issue_api_token(
                name="evil",
                scopes=["admin"],
                context=limited_context(["tasks:write"]),
                db_path=settings.db_path,
            )
        assert issue_info.value.code is ErrCode.FORBIDDEN_SCOPE
        assert issue_info.value.http_status == 403

        token, token_id = issue_api_token(
            name="ops-readonly",
            scopes=["tasks:read"],
            context=admin_context(),
            db_path=settings.db_path,
        )
        assert token.startswith("kk_")
        assert storage.find_token_by_prefix(token_prefix_of(token), settings.db_path) is not None

        with pytest.raises(ApiError) as revoke_info:
            revoke_api_token(
                token_id, context=limited_context(["read"]), db_path=settings.db_path
            )
        assert revoke_info.value.code is ErrCode.FORBIDDEN_SCOPE

        revoke_api_token(token_id, context=admin_context(), db_path=settings.db_path)
        assert storage.get_token(token_id, settings.db_path)["revoked_at"] is not None


def test_require_admin_declares_admin_scope() -> None:
    """`require_admin()` 就是一个声明 admin scope 的依赖（供管理路由直接挂）。"""
    dependency = require_admin()
    assert dependency.__kunkun_scopes__ == (ADMIN_SCOPE,)
    with pytest.raises(ApiError) as info:
        ensure_admin(limited_context(["read"]))
    assert info.value.code is ErrCode.FORBIDDEN_SCOPE
    ensure_admin(admin_context())  # 不抛


def test_issued_token_works_until_revoked(tmp_path: Path) -> None:
    """admin 签发的 token 可用；吊销后立刻 401（7.1 节 revoked_at 即时生效）。"""
    with running_app(tmp_path) as (client, settings, _token):
        token, token_id = issue_api_token(
            name="ci",
            scopes=["tasks:read"],
            context=admin_context(),
            db_path=settings.db_path,
        )
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200

        revoke_api_token(token_id, context=admin_context(), db_path=settings.db_path)
        revoked = client.get("/api/v1/tasks", headers=bearer(token))

    assert revoked.status_code == 401
    assert revoked.json()["err_code"] == "unauthorized"


def test_last_used_ip_and_at_are_recorded(tmp_path: Path) -> None:
    """鉴权成功后记录 last_used_at / last_used_ip（7.1 节排查泄漏）。"""
    with running_app(tmp_path) as (client, settings, token):
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200

    tokens = storage.list_tokens(settings.db_path)
    assert tokens[0]["last_used_at"]
    assert tokens[0]["last_used_ip"]


# --------------------------------------------------------------------------- #
# 3. 限流：60/min per token，429 + Retry-After，与并发上限解耦
# --------------------------------------------------------------------------- #


def test_rate_limit_default_policy_is_60_per_minute(tmp_path: Path) -> None:
    """默认 60 次/分钟/token（7.6 节）。"""
    limiter = ratelimit.build_limiter(make_settings(tmp_path))
    assert limiter.enabled is True
    assert limiter.limit_per_window == 60
    assert limiter.window_seconds == 60.0


def test_rate_limit_hit_returns_429_with_retry_after(tmp_path: Path) -> None:
    """命中限流：429 rate_limited + `Retry-After` 头 + 剩余量信息。"""
    with running_app(tmp_path, rate_limit_per_minute=2) as (client, _settings, token):
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200
        response = client.get("/api/v1/tasks", headers=bearer(token))

    assert response.status_code == 429
    body = response.json()
    assert body["code"] == 429
    assert body["err_code"] == "rate_limited"
    assert body["data"]["retriable"] is True
    assert body["data"]["limit_per_window"] == 2
    retry_after = response.headers.get("Retry-After")
    assert retry_after is not None and int(retry_after) >= 1
    assert body["request_id"].startswith("req_")


def test_rate_limit_bucket_is_per_token(tmp_path: Path) -> None:
    """限流桶按 token 独立：A 被限流不影响 B。"""
    with running_app(tmp_path, rate_limit_per_minute=1) as (client, settings, token):
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200
        limited = client.get("/api/v1/tasks", headers=bearer(token))
        other, _ = register_token(settings, ["tasks:read"], name="other")
        fresh = client.get("/api/v1/tasks", headers=bearer(other))

    assert limited.status_code == 429
    assert fresh.status_code == 200


def test_rate_limit_shared_between_read_and_write(tmp_path: Path) -> None:
    """读接口与写接口共享同一 token 配额（读接口不被豁免，语义一致）。"""
    with running_app(tmp_path, rate_limit_per_minute=2) as (client, _settings, token):
        # 写请求即使 422 也消耗配额（限流在参数校验之前）
        rejected = client.post("/api/v1/tasks", json={"visits": {"task_count": 99}}, headers=bearer(token))
        first_read = client.get("/api/v1/tasks", headers=bearer(token))
        second_read = client.get("/api/v1/tasks", headers=bearer(token))

    assert rejected.status_code == 422
    assert first_read.status_code == 200
    assert second_read.status_code == 429
    assert second_read.json()["err_code"] == "rate_limited"


def test_rate_limit_disabled_when_zero(tmp_path: Path) -> None:
    """`KUNKUN_API_RATE_LIMIT=0`（settings 为 0）关闭限流：连续请求都放行。"""
    with running_app(tmp_path, rate_limit_per_minute=0) as (client, _settings, token):
        limiter = client.app.state.rate_limiter
        assert limiter.enabled is False
        codes = [
            client.get("/api/v1/tasks", headers=bearer(token)).status_code for _ in range(5)
        ]

    assert codes == [200] * 5


def test_rate_limit_decoupled_from_task_concurrency(tmp_path: Path) -> None:
    """限流与任务并发是两套配额：限流器只读 rate_limit_*，不碰 supervisor 信号量。"""
    settings = make_settings(tmp_path, max_concurrency=7, token_concurrency=3, rate_limit_per_minute=3)
    limiter = ratelimit.build_limiter(settings)
    assert limiter.limit_per_window == 3
    assert settings.max_concurrency == 7 and settings.token_concurrency == 3

    source = Path(ratelimit.__file__).read_text(encoding="utf-8")
    assert "supervisor" not in source
    assert "Semaphore" not in source


def test_retry_after_headers_round_up() -> None:
    """`Retry-After` 向上取整且最小 1 秒；决策对象附带 X-RateLimit 观测头。"""
    assert ratelimit.retry_after_headers(None) == {}
    assert ratelimit.retry_after_headers(0.2) == {"Retry-After": "1"}
    assert ratelimit.retry_after_headers(65.4) == {"Retry-After": "66"}

    limiter = ratelimit.TokenBucketLimiter(limit_per_window=1)
    first = limiter.decision("t")
    second = limiter.decision("t")
    assert first.allowed is True
    assert second.allowed is False
    headers = second.headers()
    assert headers["Retry-After"] and headers["X-RateLimit-Remaining"] == "0"


# --------------------------------------------------------------------------- #
# 4. SSRF：目标 URL 默认拒绝私网/回环/链路本地
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8787/admin",
        "http://127.1.2.3/x",
        "http://localhost:8080/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/internal",
        "http://172.16.3.4/x",
        "http://192.168.1.10/x",
        "http://0.0.0.0/x",
        "http://[::1]/x",
        "http://[fc00::1]/x",
        "http://[fe80::1]/x",
        "http://2130706433/x",
        "http://metadata.google.internal/x",
    ],
)
def test_ssrf_rejects_private_targets(url: str) -> None:
    """私网/回环/链路本地/元数据地址默认拒绝（含 169.254.169.254）。"""
    message = validate_target_url(url, env={})
    assert message is not None, url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/landing",
        "http://example.com:8080/path?q=1",
        "https://1.1.1.1/",
        "https://sub.example.co.uk/a/b",
    ],
)
def test_ssrf_allows_public_targets(url: str) -> None:
    """公网 http/https 目标放行。"""
    assert validate_target_url(url, env={}) is None


@pytest.mark.parametrize(
    "url",
    ["ftp://example.com/x", "file:///etc/passwd", "javascript:alert(1)", "http://", "https:///x", ""],
)
def test_ssrf_rejects_bad_scheme_or_missing_host(url: str) -> None:
    """只允许 http/https 且必须有主机名（7.4 节）。"""
    assert validate_target_url(url, env={}) is not None


def test_ssrf_allow_private_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`KUNKUN_API_ALLOW_PRIVATE_TARGETS=1` 或显式 allow_private 才放行私网目标。"""
    assert validate_target_url("http://127.0.0.1:8787/", env={}) is not None
    assert validate_target_url("http://127.0.0.1:8787/", env={"KUNKUN_API_ALLOW_PRIVATE_TARGETS": "1"}) is None
    assert validate_target_url("http://127.0.0.1:8787/", allow_private=True) is None
    assert validate_target_url("http://127.0.0.1:8787/", allow_private=False) is not None

    monkeypatch.setenv("KUNKUN_API_ALLOW_PRIVATE_TARGETS", "1")
    assert validate_target_url("http://10.0.0.9/x") is None


def test_callback_allowlist_env_and_wildcard(monkeypatch: pytest.MonkeyPatch) -> None:
    """回调主机必须在 `KUNKUN_API_ALLOWED_CALLBACK_HOSTS` 白名单内（支持 *.domain）。"""
    env = {"KUNKUN_API_ALLOWED_CALLBACK_HOSTS": "hooks.example.com,*.trusted.example"}
    assert allowed_callback_hosts(env) == ("hooks.example.com", "*.trusted.example")
    assert validate_callback_url("https://hooks.example.com/h", env=env) is None
    assert validate_callback_url("https://api.trusted.example/h", env=env) is None
    assert validate_callback_url("https://evil.example/h", env=env) is not None
    assert validate_callback_url("https://trusted.example.evil.com/h", env=env) is not None

    monkeypatch.setenv("KUNKUN_API_ALLOWED_CALLBACK_HOSTS", "hooks.example.com")
    assert validate_callback_url("https://hooks.example.com/h") is None
    assert validate_callback_url("https://other.example.com/h") is not None


def test_callback_private_hosts_rejected_even_if_allowlisted() -> None:
    """私网回调即使写进白名单，默认仍被 SSRF 规则拒绝；显式 allow_private 才放行。"""
    allowlist = ("127.0.0.1", "localhost")
    assert validate_callback_url("http://127.0.0.1:8787/h", allowed_hosts=allowlist, env={}) is not None
    assert (
        validate_callback_url(
            "http://127.0.0.1:8787/h", allowed_hosts=allowlist, allow_private=True, env={}
        )
        is None
    )


def test_ssrf_helpers_misc() -> None:
    """辅助判定：主机白名单匹配、私网判定、enforce_* 抛 422 invalid_target_url。"""
    assert host_matches_allowlist("a.example.com", ("*.example.com",)) is True
    assert host_matches_allowlist("example.com", ("*.example.com",)) is False
    assert host_matches_allowlist("Example.COM", ("example.com",)) is True
    assert is_private_host("169.254.169.254") is True
    assert is_private_host("example.com") is False
    assert is_private_host(None) is True

    with pytest.raises(ApiError) as target_info:
        enforce_target_url("http://169.254.169.254/latest", field="target.url")
    target_error = target_info.value
    assert target_error.code is ErrCode.INVALID_TARGET_URL
    assert target_error.http_status == 422
    assert target_error.fields[0].field == "target.url"
    assert "169.254.169.254" not in target_error.message  # 不回显地址

    with pytest.raises(ApiError) as callback_info:
        enforce_callback_url("http://127.0.0.1:8787/h", field="output.callback_url")
    assert callback_info.value.code is ErrCode.INVALID_TARGET_URL
    assert callback_info.value.fields[0].field == "output.callback_url"


def test_iter_payload_urls_matches_spec_shape_only() -> None:
    """只认 TaskSpec 的 target.url / target.urls[i] / output.callback_url，不误伤 target_url。"""
    payload = {
        "target": {"url": "https://example.com/a", "urls": ["https://b.example/1"]},
        "output": {"callback_url": "https://hooks.example/h"},
        "callback_url": "https://top.example/h",
        "target_url": "https://probe.example/",
        "proxy": {"endpoint": "1.2.3.4:1080"},
    }
    found = {(kind, field) for kind, field, _url in iter_payload_urls(payload)}
    assert ("target", "target.url") in found
    assert ("target", "target.urls[0]") in found
    assert ("callback", "output.callback_url") in found
    assert ("callback", "callback_url") in found
    assert all("target_url" not in field for _kind, field in found)


# --------------------------------------------------------------------------- #
# 5. SSRF 在写路由上真实生效（require_scopes 统一门）
# --------------------------------------------------------------------------- #


def test_gate_blocks_private_target_on_write_route(tmp_path: Path) -> None:
    """POST /tasks 指向 169.254.169.254：422 invalid_target_url + target.url 字段。"""
    with running_app(tmp_path) as (client, _settings, token):
        payload = {
            "target": {"url": "http://169.254.169.254/latest/meta-data"},
            "visits": {"task_count": 1},
        }
        response = client.post("/api/v1/tasks", json=payload, headers=bearer(token))

    assert response.status_code == 422
    body = response.json()
    assert body["err_code"] == "invalid_target_url"
    assert body["data"]["fields"][0]["field"] == "target.url"
    assert "169.254.169.254" not in response.text  # 不回显内网地址


def test_gate_blocks_private_url_in_urls_list(tmp_path: Path) -> None:
    """target.urls[] 中任一条私网地址都被拦，字段路径带下标。"""
    with running_app(tmp_path) as (client, _settings, token):
        payload = {
            "target": {
                "url": None,
                "urls": ["https://example.com/a", "http://192.168.1.5/b"],
            },
            "visits": {"task_count": 1},
        }
        response = client.post("/api/v1/tasks", json=payload, headers=bearer(token))

    assert response.status_code == 422
    body = response.json()
    assert body["err_code"] == "invalid_target_url"
    assert body["data"]["fields"][0]["field"] == "target.urls[1]"


def test_gate_blocks_callback_outside_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回调主机不在白名单：422 invalid_target_url + output.callback_url 字段。"""
    monkeypatch.setenv("KUNKUN_API_ALLOWED_CALLBACK_HOSTS", "hooks.example.com")
    with running_app(tmp_path) as (client, _settings, token):
        payload = {
            "target": {"url": "https://example.com/landing"},
            "visits": {"task_count": 1},
            "output": {"callback_url": "https://evil.example/hook"},
        }
        response = client.post("/api/v1/tasks", json=payload, headers=bearer(token))

    assert response.status_code == 422
    assert response.json()["err_code"] == "invalid_target_url"
    assert response.json()["data"]["fields"][0]["field"] == "output.callback_url"


def test_gate_allows_public_target_then_spec_validation_runs(tmp_path: Path) -> None:
    """公网目标通过 SSRF 门，后续参数校验仍返回 invalid_spec（契约不变）。"""
    with running_app(tmp_path) as (client, _settings, token):
        payload = {
            "target": {"url": "https://example.com/landing"},
            "visits": {"task_count": 99},
        }
        response = client.post("/api/v1/tasks", json=payload, headers=bearer(token))

    assert response.status_code == 422
    assert response.json()["err_code"] == "invalid_spec"


def test_request_body_over_limit_is_rejected(tmp_path: Path) -> None:
    """请求体超过 1MB 上限（7.2 节）直接 413，不进入业务解析。"""
    with running_app(tmp_path, max_request_bytes=1024) as (client, _settings, token):
        response = client.post(
            "/api/v1/tasks",
            json={"target": {"url": "https://example.com/x"}, "pad": "x" * 2048},
            headers=bearer(token),
        )

    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413
    assert body["err_code"] == "invalid_spec"
    assert body["request_id"].startswith("req_")


def test_gate_allows_private_target_when_switched_on(tmp_path: Path) -> None:
    """`allow_private_targets=True`（env 开关）时私网目标通过 SSRF 门。"""
    with running_app(tmp_path, allow_private_targets=True) as (client, _settings, token):
        payload = {
            "target": {"url": "http://127.0.0.1:9000/landing"},
            "visits": {"task_count": 99},
        }
        response = client.post("/api/v1/tasks", json=payload, headers=bearer(token))

    assert response.status_code == 422
    assert response.json()["err_code"] == "invalid_spec"  # 说明已通过 SSRF 门


# --------------------------------------------------------------------------- #
# 6. 审计：写操作一行 + request_id；SQLite 与 JSONL 双写
# --------------------------------------------------------------------------- #


def test_write_request_is_audited_with_request_id(tmp_path: Path) -> None:
    """写请求（即使 422）也落一条审计，含 request_id / token_id / status。"""
    with running_app(tmp_path) as (client, settings, token):
        response = client.post(
            "/api/v1/tasks",
            json={"visits": {"task_count": 99}},
            headers={**bearer(token), "X-Request-Id": "req-audit-sec-1"},
        )
        entries = storage.list_audit_log(limit=10, db_path=settings.db_path)

    assert response.status_code == 422
    assert len(entries) == 1
    entry = entries[0]
    assert entry["method"] == "POST"
    assert entry["path"] == "/api/v1/tasks"
    assert entry["status"] == 422
    assert entry["request_id"] == "req-audit-sec-1"
    assert entry["token_id"], "审计必须记录 token_id"


def test_read_requests_are_not_audited(tmp_path: Path) -> None:
    """读请求不写审计（审计只覆盖写操作，7.5 节）。"""
    with running_app(tmp_path) as (client, settings, token):
        assert client.get("/api/v1/tasks", headers=bearer(token)).status_code == 200
        entries = storage.list_audit_log(limit=10, db_path=settings.db_path)

    assert entries == []


def test_audit_dual_write_redacts_secrets(tmp_path: Path) -> None:
    """`record_audit`：SQLite + JSONL 双写，落盘前 redact() 掉凭据与绝对路径。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    audit.configure_audit(settings)

    entry = audit.record_audit(
        method="POST",
        path="/api/v1/tasks",
        status=202,
        request_id="req-audit-dual",
        token_id="tok_dual",
        ip="127.0.0.1",
        spec_digest="digest-1",
        detail={
            "vision_key": "sk-abcdef1234567890",
            "proxy": "socks5://alice:p@ssw0rd@10.1.2.3:1080",
            "headers": "Authorization: Bearer abcdefghijklmnop",
            "client_token": generate_api_token(),
            "fernet": FERNET_KEY,
            "setting_path": "/Users/crymang/Works/SCOPE/setting.ini",
            "kv": "password=hunter2&api_key=k-123",
            "nested": {"items": ["sk-zzzzzzzzzzzz"]},
        },
        db_path=settings.db_path,
    )

    # JSONL：<data_dir>/audit/audit-YYYY-MM-DD.jsonl，一行一条
    jsonl_path = audit.audit_jsonl_path(entry.at)
    assert jsonl_path is not None and jsonl_path.is_file()
    lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    written = json.loads(lines[0])
    assert written["request_id"] == "req-audit-dual"
    assert written["token_id"] == "tok_dual"
    assert written["status"] == 202
    assert written["spec_digest"] == "digest-1"

    line_text = lines[0]
    for secret in ("sk-abcdef1234567890", "p@ssw0rd", "abcdefghijklmnop", FERNET_KEY, "/Users/crymang"):
        assert secret not in line_text, f"JSONL 未脱敏: {secret}"
    assert "kk_" + "***" in line_text
    assert "<redacted-path>" in line_text
    assert "***" in line_text

    # SQLite 同一份 detail 也必须脱敏
    rows = storage.list_audit_log(limit=5, db_path=settings.db_path)
    assert len(rows) == 1
    assert rows[0]["request_id"] == "req-audit-dual"
    detail_text = rows[0]["detail"]
    for secret in ("sk-abcdef1234567890", "p@ssw0rd", FERNET_KEY, "/Users/crymang", "hunter2"):
        assert secret not in detail_text


def test_audit_jsonl_failure_never_raises(tmp_path: Path) -> None:
    """JSONL 写入失败（父路径是文件）只告警，不抛异常、不影响返回。"""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    entry = audit.AuditEntry(method="POST", path="/api/v1/tasks", status=200)

    assert audit.append_audit_jsonl(entry, path=blocker / "audit.jsonl") is None


def test_audit_entry_fields_and_multi_line(tmp_path: Path) -> None:
    """审计条目字段齐全；连续两次写操作 → JSONL 两行。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    audit.configure_audit(settings)

    first = audit.record_audit(
        method="post",
        path="/api/v1/tasks",
        status=202,
        request_id="req-1",
        token_id="tok-1",
        ip="127.0.0.1",
        spec_digest="d1",
        db_path=settings.db_path,
    )
    second = audit.record_audit(
        method="DELETE",
        path="/api/v1/tasks/tsk_1",
        status=204,
        request_id="req-2",
        db_path=settings.db_path,
    )

    payload = first.to_dict()
    assert set(payload) == {
        "at",
        "token_id",
        "ip",
        "method",
        "path",
        "status",
        "request_id",
        "spec_digest",
        "detail",
    }
    assert payload["method"] == "POST"  # 方法统一大写
    assert second.to_dict()["method"] == "DELETE"

    jsonl_path = audit.audit_jsonl_path(first.at)
    assert jsonl_path is not None
    lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["request_id"] for line in lines] == ["req-1", "req-2"]


def test_audit_middleware_records_write_and_echoes_request_id(tmp_path: Path) -> None:
    """`AuditMiddleware`：回显 X-Request-Id + 写操作 SQLite/JSONL 双写（供 main.py 接线）。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    audit.configure_audit(settings)

    application = FastAPI()
    application.add_middleware(audit.AuditMiddleware, settings=settings)

    @application.post("/api/v1/_sec/write")
    async def _write() -> dict[str, bool]:
        return {"ok": True}

    @application.get("/api/v1/_sec/read")
    async def _read() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/v1/_sec/write", headers={"X-Request-Id": "req-mw-1"}
        )
        assert client.get("/api/v1/_sec/read").status_code == 200
        entries = storage.list_audit_log(limit=10, db_path=settings.db_path)

    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == "req-mw-1"
    assert len(entries) == 1
    assert entries[0]["method"] == "POST"
    assert entries[0]["request_id"] == "req-mw-1"
    jsonl_path = audit.audit_jsonl_path()
    assert jsonl_path is not None and jsonl_path.is_file()


def test_audit_middleware_records_uncaught_500(tmp_path: Path) -> None:
    """中间件对未捕获异常也留审计（status=500），异常继续向上抛。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    audit.configure_audit(settings)

    application = FastAPI()
    application.add_middleware(audit.AuditMiddleware, settings=settings)

    @application.post("/api/v1/_sec/boom")
    async def _boom() -> None:
        raise RuntimeError("boom")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post("/api/v1/_sec/boom")
        entries = storage.list_audit_log(limit=10, db_path=settings.db_path)

    assert response.status_code == 500
    assert len(entries) == 1
    assert entries[0]["status"] == 500


def test_record_write_request_helper(tmp_path: Path) -> None:
    """`record_write_request` 只审计 `/api/v1` 下的写方法，读请求返回 None。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    audit.configure_audit(settings)

    from starlette.requests import Request

    def build_request(method: str, path: str) -> Request:
        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [(b"x-request-id", b"req-helper")],
            "client": ("127.0.0.1", 12345),
            "state": {"request_id": "req-helper", "token_id": "tok-helper"},
            "app": None,
        }
        return Request(scope)

    assert audit.record_write_request(build_request("GET", "/api/v1/tasks"), settings=settings) is None
    entry = audit.record_write_request(build_request("POST", "/api/v1/tasks"), settings=settings)
    assert entry is not None
    assert entry.request_id == "req-helper"
    assert entry.token_id == "tok-helper"
    assert storage.list_audit_log(limit=5, db_path=settings.db_path)[0]["request_id"] == "req-helper"


# --------------------------------------------------------------------------- #
# 7. redact()：sk-*、password=、代理 userinfo、Fernet key、本机绝对路径
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "secret", "marker"),
    [
        ("key=sk-abcdef1234567890", "sk-abcdef1234567890", "sk-***"),
        ("url?password=hunter2&x=1", "hunter2", "password=***"),
        ("api_key=k-123456", "k-123456", "api_key=***"),
        ("socks5://alice:p@ssw0rd@10.1.2.3:1080", "p@ssw0rd", "***:***@"),
        ("Authorization: Bearer abcdefghijkl", "abcdefghijkl", "Bearer ***"),
        ("token kk_abcdefghijklmnopqrstuvwx", "kk_abcdefghijklmnopqrstuvwx", "kk_***"),
        (FERNET_KEY, FERNET_KEY, "<redacted-key>"),
        ("/Users/crymang/Works/SCOPE/setting.ini", "/Users/crymang", "<redacted-path>"),
        ("/private/var/folders/x/y.log", "/private/var", "<redacted-path>"),
    ],
)
def test_redact_removes_known_secret_patterns(raw: str, secret: str, marker: str) -> None:
    """redact_text 对 7.3 节列出的敏感串全部脱敏。"""
    cleaned = audit.redact_text(raw)
    assert secret not in cleaned, f"{raw!r} 未脱敏"
    assert marker in cleaned, f"{raw!r} 缺少脱敏标记 {marker}"


def test_redact_preserves_structure_and_non_strings() -> None:
    """redact 递归处理 dict/list，保留键名与非字符串类型。"""
    raw = {
        "api_key": "sk-abcdef1234567890",
        "count": 3,
        "ok": True,
        "none": None,
        "nested": [{"path": "/Users/crymang/Works/SCOPE/x"}],
    }
    cleaned = audit.redact(raw)
    assert cleaned["count"] == 3
    assert cleaned["ok"] is True
    assert cleaned["none"] is None
    dumped = json.dumps(cleaned, ensure_ascii=False)
    assert "sk-abcdef" not in dumped
    assert "sk-***" in dumped
    assert "<redacted-path>" in dumped
    assert set(cleaned) == set(raw)


def test_responses_and_logs_have_no_sensitive_strings(tmp_path: Path) -> None:
    """响应与请求处理日志全文 grep：无 sk-、password=、代理 userinfo、本机绝对路径。"""
    captured: list[str] = []
    sink_id = logger.add(
        lambda message: captured.append(str(message)), level="DEBUG", format="{message}"
    )
    try:
        with running_app(tmp_path) as (client, _settings, token):
            responses = [
                client.get("/healthz"),
                client.get("/api/v1/capabilities", headers=bearer(token)),
                client.get("/api/v1/config", headers=bearer(token)),
                client.post(
                    "/api/v1/tasks",
                    json={"visits": {"task_count": 99}},
                    headers={**bearer(token), "X-Request-Id": "req-log-scan"},
                ),
            ]
    finally:
        logger.remove(sink_id)

    forbidden = ("sk-", "password=", "p@ssw0rd@", "/Users/", "/private/var/")
    for response in responses:
        for needle in forbidden:
            assert needle not in response.text, (
                f"{response.request.url.path} 响应出现敏感串 {needle}"
            )
    log_text = "\n".join(captured)
    for needle in ("sk-", "password=", "p@ssw0rd@"):
        assert needle not in log_text, f"日志出现敏感串 {needle}"
