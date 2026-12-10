"""token 鉴权、scopes、admin 守卫与 SSRF 校验（计划书 7.1 / 7.4 节）。

安全约定：

- token 形如 `kk_` + 32 字节随机串；库里只存 `sha256(salt + token)`，
  比对使用 `hmac.compare_digest` 防时序侧信道；
- 支持 `Authorization: Bearer <token>` 与 `X-API-Key: <token>` 两种传递方式；
- scopes：`read / tasks:read / tasks:write / devices:read / proxies:test /
  config:read / admin`，其中 `admin` 蕴含全部、`read` 蕴含三个只读 scope；
  所有受保护路由统一用 `Depends(require_scopes(...))` 收口，缺 scope 一律
  403 `forbidden_scope`；签发/吊销 token 只能由 `admin` 执行；
- **SSRF 校验（7.4 节）**：`require_scopes` 在鉴权通过后对写请求的 JSON body
  做目标 URL / 回调 URL 校验——只允许 http/https、默认拒绝回环/私网/链路本地
  （含 `169.254.169.254`）等字面量地址，`KUNKUN_API_ALLOW_PRIVATE_TARGETS=1`
  可放行；回调地址还需命中 `KUNKUN_API_ALLOWED_CALLBACK_HOSTS` 白名单；
- 首次启动库中无 token 时生成 admin token：写 `<data_dir>/api_token.txt`（600）
  并在日志打一次提示（计划书 7.1 节）；
- 鉴权成功后记录 `last_used_at / last_used_ip`，便于排查泄漏。
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from loguru import logger

from api_service import storage
from api_service.config import APISettings, get_settings
from api_service.errors import ApiError, forbidden_scope, rate_limited, unauthorized
from api_service.models import now_rfc3339
from api_service.ratelimit import build_key
from libs.kunkun_engine.errors import ErrCode, FieldError

__all__ = [
    "ADMIN_SCOPE",
    "ALLOWED_CALLBACK_HOSTS_ENV",
    "ALLOWED_URL_SCHEMES",
    "ALLOW_PRIVATE_TARGETS_ENV",
    "API_KEY_HEADER",
    "AUTH_HEADER",
    "BOOTSTRAP_TOKEN_NAME",
    "INSTANCE_CDP_SCOPE",
    "INSTANCE_READ_SCOPE",
    "INSTANCE_WRITE_SCOPE",
    "SCOPES",
    "SCOPE_IMPLIED",
    "TOKEN_PREFIX",
    "AuthContext",
    "RouteScope",
    "allowed_callback_hosts",
    "authenticate_request",
    "authorize_instance_cdp",
    "client_ip",
    "effective_scopes",
    "enforce_callback_url",
    "enforce_request_urls",
    "enforce_target_url",
    "ensure_admin",
    "ensure_bootstrap_token",
    "generate_api_token",
    "hash_token",
    "host_matches_allowlist",
    "instance_ticket_of",
    "is_private_host",
    "issue_api_token",
    "iter_payload_urls",
    "iter_route_scopes",
    "make_salt",
    "mask_token",
    "read_token_file",
    "require_admin",
    "require_instance_cdp",
    "require_scopes",
    "resolve_allow_private",
    "revoke_api_token",
    "token_prefix_of",
    "validate_callback_url",
    "validate_target_url",
    "write_token_file",
]

#: token 前缀与随机长度（计划书 7.1 节）
TOKEN_PREFIX = "kk_"
TOKEN_BYTES = 32
#: 库里可检索的前缀长度（`kk_` + 8 位随机），够唯一且不足以反推 token
PREFIX_CHARS = 8
#: 盐长度（字节 -> hex）
SALT_BYTES = 16
#: 实例 / CDP 三个 scope（需求文档 2026-11-26 §4.6 FR-6.2）：
#: read=查询实例与截图，write=创建/释放/续命/动作，cdp=CDP 元数据与 WS 连接；
#: `read` 蕴含 `instances:read`（只读 token 无需额外授权就能看实例）；
#: `instances:cdp` 与 `instances:write` 互不蕴含——能开实例不等于能连 CDP。
INSTANCE_READ_SCOPE = "instances:read"
INSTANCE_WRITE_SCOPE = "instances:write"
INSTANCE_CDP_SCOPE = "instances:cdp"

#: 支持的 scopes（计划书 7.1 节 + 实例需求 §4.6 FR-6.2）
SCOPES: tuple[str, ...] = (
    "read",
    "tasks:read",
    "tasks:write",
    "devices:read",
    "proxies:test",
    "config:read",
    "admin",
    # 设备实例 / CDP（2026-11-26 需求 §4.6 FR-6.2）：三个新 scope 追加在末尾，
    # 既有 scope 的名称与顺序不变（/capabilities 的 scopes 列表保持向后可读）
    INSTANCE_READ_SCOPE,
    INSTANCE_WRITE_SCOPE,
    INSTANCE_CDP_SCOPE,
)
#: scope 蕴含关系：admin 蕴含全部；read 蕴含各领域只读 scope（含 instances:read）
SCOPE_IMPLIED: dict[str, frozenset[str]] = {
    "admin": frozenset(SCOPES),
    "read": frozenset(
        {"tasks:read", "devices:read", "config:read", INSTANCE_READ_SCOPE}
    ),
}
#: 请求头
AUTH_HEADER = "Authorization"
API_KEY_HEADER = "X-API-Key"
#: 首次启动引导 token 的 name
BOOTSTRAP_TOKEN_NAME = "bootstrap-admin"
#: admin scope：签发/吊销 token 的唯一入口（7.1 节）
ADMIN_SCOPE = "admin"
#: SSRF：允许访问私网/回环目标的开关（7.4 节，默认关闭 => 默认拒绝）
ALLOW_PRIVATE_TARGETS_ENV = "KUNKUN_API_ALLOW_PRIVATE_TARGETS"
#: SSRF：回调主机白名单（逗号分隔；支持 `*.example.com` 通配）
ALLOWED_CALLBACK_HOSTS_ENV = "KUNKUN_API_ALLOWED_CALLBACK_HOSTS"
#: 允许的 URL 协议（7.4 节：只允许 http/https）
ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})
#: 除 IP 字面量外还要拒绝的本机主机名
_LOOPBACK_HOSTNAMES: frozenset[str] = frozenset(
    {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
)
#: URL 长度上限（与 TaskSpec 的 2048 对齐，超长直接拒绝）
_MAX_URL_LENGTH = 2048
#: 需要做 SSRF 校验的请求方法（只有写请求带 target/callback URL）
_URL_GUARD_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH"})
#: 目标 URL 与回调 URL 在请求体里的默认字段路径
TARGET_URL_FIELD = "target.url"
CALLBACK_URL_FIELD = "output.callback_url"


def _env_flag(name: str, env: Mapping[str, str] | None = None) -> bool:
    """读取布尔型环境变量（1/true/yes/on 视为真）。"""
    source = os.environ if env is None else env
    raw = source.get(name)
    if raw is None:
        return False
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def resolve_allow_private(
    allow_private: bool | None = None, env: Mapping[str, str] | None = None
) -> bool:
    """解析「是否允许私网目标」：显式参数 > 环境变量 > 默认拒绝。"""
    if allow_private is not None:
        return bool(allow_private)
    return _env_flag(ALLOW_PRIVATE_TARGETS_ENV, env)


def allowed_callback_hosts(
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """解析回调主机白名单（逗号/分号/空白分隔，大小写不敏感）。"""
    source = os.environ if env is None else env
    raw = source.get(ALLOWED_CALLBACK_HOSTS_ENV) or ""
    parts = [item.strip().lower() for item in raw.replace(";", ",").split(",")]
    return tuple(item for item in parts if item)


def host_matches_allowlist(host: str | None, patterns: Iterable[str]) -> bool:
    """判断主机是否命中白名单：精确匹配，或 `*.example.com` 匹配子域。"""
    text = str(host or "").strip().lower().rstrip(".")
    if not text:
        return False
    for pattern in patterns:
        candidate = str(pattern or "").strip().lower().rstrip(".")
        if not candidate:
            continue
        if candidate.startswith("*."):
            suffix = candidate[1:]  # ".example.com"
            if text.endswith(suffix) and text != candidate[2:]:
                return True
            continue
        if text == candidate:
            return True
    return False


def _split_url(url: str) -> tuple[str, str | None]:
    """拆分 URL：返回 `(scheme, hostname)`（失败时 scheme 为空、host 为 None）。"""
    text = str(url or "").strip()
    if not text:
        return "", None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return "", None
    return (parsed.scheme or "").lower(), parsed.hostname


def is_private_host(host: str | None) -> bool:
    """判断主机是否为回环/私网/链路本地/保留地址（含 169.254.169.254 等元数据地址）。"""
    text = str(host or "").strip().strip("[]").lower()
    if not text:
        return True
    if text in _LOOPBACK_HOSTNAMES or text.endswith(".localhost"):
        return True
    if text.endswith(".local") or text.endswith(".internal"):
        return True

    address: ipaddress.IPv4Address | ipaddress.IPv6Address
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        # 纯十进制整数形式的 IPv4（如 2130706433 == 127.0.0.1）也要挡住
        try:
            address = ipaddress.ip_address(int(text))
        except (ValueError, TypeError):
            return False

    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return is_private_host(str(address.ipv4_mapped))
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def validate_target_url(
    url: str,
    *,
    allow_private: bool | None = None,
    env: Mapping[str, str] | None = None,
    require_http_scheme: bool = True,
) -> str | None:
    """校验目标 URL 的 SSRF 安全性；通过返回 None，否则返回中文原因。

    参数：
        allow_private：是否允许私网/回环目标；None 时读环境变量后默认拒绝。
        env：环境变量映射（测试注入用）。
        require_http_scheme：False 时把协议错误的判断留给 TaskSpec
            （保持 `invalid_spec` 契约不变，SSRF 门只拦私网/回环）。
    """
    text = str(url or "").strip()
    if not text:
        return "URL 不能为空"
    if len(text) > _MAX_URL_LENGTH:
        return f"URL 长度超过 {_MAX_URL_LENGTH} 字符"

    scheme, host = _split_url(text)
    if scheme not in ALLOWED_URL_SCHEMES:
        return "协议必须是 http/https" if require_http_scheme else None
    if not host:
        return "URL 缺少主机名"
    if not resolve_allow_private(allow_private, env) and is_private_host(host):
        return "拒绝访问回环/私网/链路本地地址（SSRF 防护）"
    return None


def validate_callback_url(
    url: str,
    *,
    allow_private: bool | None = None,
    allowed_hosts: Iterable[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """校验回调 URL：先过 SSRF 规则，再查主机白名单（7.4 节）。"""
    message = validate_target_url(url, allow_private=allow_private, env=env)
    if message:
        return f"回调地址不合法：{message}"

    patterns = (
        tuple(str(item) for item in allowed_hosts)
        if allowed_hosts is not None
        else allowed_callback_hosts(env)
    )
    if patterns:
        _scheme, host = _split_url(url)
        if not host_matches_allowlist(host, patterns):
            return "回调主机不在 KUNKUN_API_ALLOWED_CALLBACK_HOSTS 白名单内"
    return None


def _url_violation_error(field: str, message: str, *, kind: str) -> ApiError:
    """把 SSRF 校验失败转成 422 `invalid_target_url`（不回声 URL 原文）。"""
    return ApiError(
        ErrCode.INVALID_TARGET_URL,
        f"{kind} URL 未通过安全校验：{message}",
        hint=(
            "目标/回调地址只允许 http/https 公网地址；如确需访问内网，请设置 "
            "KUNKUN_API_ALLOW_PRIVATE_TARGETS=1；回调地址还需命中 "
            "KUNKUN_API_ALLOWED_CALLBACK_HOSTS 白名单"
        ),
        retriable=False,
        fields=[
            FieldError(
                field=field,
                message=message,
                hint="请改用公网地址，或按服务端安全开关放行",
            )
        ],
    )


def enforce_target_url(
    url: str, *, field: str = TARGET_URL_FIELD, allow_private: bool | None = None
) -> None:
    """强制校验目标 URL；不通过抛 `invalid_target_url`（422）。"""
    message = validate_target_url(url, allow_private=allow_private)
    if message:
        raise _url_violation_error(field, message, kind="目标")


def enforce_callback_url(
    url: str, *, field: str = CALLBACK_URL_FIELD, allow_private: bool | None = None
) -> None:
    """强制校验回调 URL（SSRF + 白名单）；不通过抛 `invalid_target_url`（422）。"""
    message = validate_callback_url(url, allow_private=allow_private)
    if message:
        raise _url_violation_error(field, message, kind="回调")


def iter_payload_urls(payload: Any) -> Iterator[tuple[str, str, str]]:
    """从请求体递归找出目标/回调 URL，产出 `(kind, field_path, url)`。

    只认 TaskSpec 的固定形状：`target.url` / `target.urls[i]` /
    `output.callback_url`（以及任意层级的 `callback_url`），避免误伤
    `target_url`、代理端点等其它字段。
    """
    if isinstance(payload, Mapping):
        target = payload.get("target")
        if isinstance(target, Mapping):
            single = target.get("url")
            if isinstance(single, str) and single.strip():
                yield ("target", "target.url", single)
            multiple = target.get("urls")
            if isinstance(multiple, (list, tuple)):
                for index, item in enumerate(multiple):
                    if isinstance(item, str) and item.strip():
                        yield ("target", f"target.urls[{index}]", item)
        top_callback = payload.get("callback_url")
        if isinstance(top_callback, str) and top_callback.strip():
            yield ("callback", "callback_url", top_callback)
        output = payload.get("output")
        if isinstance(output, Mapping):
            callback = output.get("callback_url")
            if isinstance(callback, str) and callback.strip():
                yield ("callback", "output.callback_url", callback)
        for key, value in payload.items():
            if key in {"target", "output", "callback_url"}:
                continue
            if isinstance(value, (Mapping, list, tuple)):
                yield from iter_payload_urls(value)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            yield from iter_payload_urls(item)


def _raise_body_too_large(limit: int) -> None:
    """请求体超过 1MB 上限（7.2 节）：413 + 稳定 err_code（不新增错误码）。"""
    raise ApiError(
        ErrCode.INVALID_SPEC,
        f"请求体超过 {limit} 字节上限",
        hint="请拆分请求或减少内联数据（计划书 7.2 节：请求体上限 1MB）",
        retriable=False,
        http_status=413,
    )


async def enforce_request_urls(request: Request, settings: APISettings) -> None:
    """对写请求的 JSON body 做目标/回调 URL 的 SSRF 校验（7.4 节）。

    只在 `require_scopes` 鉴权通过后执行，因此 401/403 的语义优先于 422。
    协议错误仍由 TaskSpec 负责（保持 `invalid_spec` 契约），这里只拦
    私网/回环/链路本地目标与回调白名单。
    """
    method = str(getattr(request, "method", "")).upper()
    if method not in _URL_GUARD_METHODS:
        return

    # 7.2 节：请求体上限 1MB（KUNKUN_API_MAX_REQUEST_BYTES 可调），超限直接拒绝
    limit = int(getattr(settings, "max_request_bytes", 1024 * 1024) or 1024 * 1024)
    declared = request.headers.get("content-length")
    if declared:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = 0
        if declared_size > limit:
            _raise_body_too_large(limit)

    content_type = str(request.headers.get("content-type") or "").lower()
    if "json" not in content_type:
        return
    try:
        raw = await request.body()
    except Exception:  # noqa: BLE001 - 读取失败时交由后续解析报错
        return
    if not raw:
        return
    # 快路径：绝大多数写请求（创建/取消/重试/代理测试）不含目标或回调 URL，避免多余 JSON 解析
    if b'"target"' not in raw and b"callback_url" not in raw:
        return
    if len(raw) > limit:  # 声明长度可能缺失（chunked），实际读取后再兜一层
        _raise_body_too_large(limit)
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return

    allow_private = bool(getattr(settings, "allow_private_targets", False))
    for kind, field_path, url in iter_payload_urls(payload):
        if kind == "callback":
            message = validate_callback_url(url, allow_private=allow_private)
            if message:
                raise _url_violation_error(field_path, message, kind="回调")
        else:
            message = validate_target_url(
                url, allow_private=allow_private, require_http_scheme=False
            )
            if message:
                raise _url_violation_error(field_path, message, kind="目标")


@dataclass(frozen=True, slots=True)
class AuthContext:
    """鉴权结果：调用方身份 + 生效 scopes。"""

    token_id: str
    name: str
    token_prefix: str
    scopes: frozenset[str]
    ip: str | None = None

    def has_scope(self, scope: str) -> bool:
        """判断生效 scopes 是否包含指定 scope（已展开蕴含关系）。"""
        return scope in self.scopes


def effective_scopes(raw: Iterable[str]) -> frozenset[str]:
    """展开 scope 蕴含关系，忽略未知 scope（避免库里脏数据导致 500）。"""
    granted: set[str] = set()
    for item in raw:
        scope = str(item).strip()
        if not scope:
            continue
        if scope not in SCOPES:
            logger.warning("忽略未知 scope: {}", scope)
            continue
        granted.add(scope)
        granted.update(SCOPE_IMPLIED.get(scope, ()))
    return frozenset(granted)


def generate_api_token() -> str:
    """生成对外 token：`kk_` + 32 字节随机（URL 安全字符）。"""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(TOKEN_BYTES)}"


def make_salt() -> str:
    """生成随机盐（hex）。"""
    return secrets.token_hex(SALT_BYTES)


def hash_token(token: str, salt: str) -> str:
    """计算入库摘要：`sha256(salt + token)` 的 hex。"""
    return sha256(f"{salt}{token}".encode()).hexdigest()


def token_prefix_of(token: str) -> str:
    """提取用于查库的 token 前缀（`kk_` + 8 位）。"""
    return token[: len(TOKEN_PREFIX) + PREFIX_CHARS]


def mask_token(token: str) -> str:
    """日志脱敏用的 token 掩码（首尾各留一点便于比对）。"""
    if len(token) <= 12:
        return "***"
    return f"{token[:8]}…{token[-4:]}"


def client_ip(request: Request) -> str | None:
    """取客户端 IP：默认不信任 `X-Forwarded-For`（避免伪造绕过 IP 维度限流）。"""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return str(host) if host else None


def parse_token(request: Request) -> str | None:
    """从请求头解析 token；Authorization 格式错误直接 401。"""
    authorization = request.headers.get(AUTH_HEADER)
    if authorization:
        scheme, _, credential = authorization.partition(" ")
        if scheme.strip().lower() != "bearer" or not credential.strip():
            raise unauthorized("Authorization 头格式应为 Bearer <token>")
        return credential.strip()
    api_key = request.headers.get(API_KEY_HEADER)
    if api_key and api_key.strip():
        return api_key.strip()
    return None


def get_request_settings(request: Request) -> APISettings:
    """取 app 上的配置；没有时回退到进程缓存配置。"""
    settings = getattr(getattr(request, "app", None), "state", None)
    candidate = getattr(settings, "settings", None) if settings is not None else None
    return candidate if isinstance(candidate, APISettings) else get_settings()


def authenticate_request(request: Request, settings: APISettings | None = None) -> AuthContext:
    """校验 token 并返回身份上下文；任何失败都抛 401 unauthorized。"""
    resolved = settings or get_request_settings(request)
    db_path = resolved.db_path
    token = parse_token(request)
    if not token:
        raise unauthorized("缺少 API token")
    if not token.startswith(TOKEN_PREFIX):
        raise unauthorized("token 前缀不合法")
    row = storage.find_token_by_prefix(token_prefix_of(token), db_path)
    if row is None:
        raise unauthorized("token 无效")
    if row["revoked_at"]:
        raise unauthorized("token 已被吊销")
    if not hmac.compare_digest(hash_token(token, str(row["salt"])), str(row["token_hash"])):
        raise unauthorized("token 无效")

    ip = client_ip(request)
    context = AuthContext(
        token_id=str(row["token_id"]),
        name=str(row["name"]),
        token_prefix=str(row["token_prefix"]),
        scopes=effective_scopes(str(row["scopes"]).split()),
        ip=ip,
    )
    try:
        storage.touch_token(context.token_id, ip=ip, at=now_rfc3339(), db_path=db_path)
    except Exception as exc:  # noqa: BLE001 - 记录使用时间失败不影响请求
        logger.warning("更新 token 使用记录失败: {}", exc)
    return context


def require_scopes(*required: str):
    """构造 FastAPI 依赖：要求指定 scopes + token 维度限流 + 写请求 SSRF 校验。

    这是所有受保护路由的唯一入口（7.1 节"收口"）：

    1. 401：缺 token / token 无效 / 已吊销；
    2. 403：token 有效但缺 scope，统一 `forbidden_scope` 并回传 required_scopes；
    3. 429：命中 token+IP 令牌桶，带 `Retry-After`；
    4. 422：写请求 body 里的目标/回调 URL 命中 SSRF 规则（`invalid_target_url`）。

    用法：`Depends(require_scopes("tasks:write"))`。
    """
    normalized = tuple(str(scope).strip() for scope in required if str(scope).strip())

    async def dependency(request: Request) -> AuthContext:
        settings = get_request_settings(request)
        context = authenticate_request(request, settings)
        missing = [scope for scope in normalized if scope not in context.scopes]
        if missing:
            raise forbidden_scope(missing, normalized)

        limiter = getattr(getattr(request.app, "state", None), "rate_limiter", None)
        if limiter is not None and getattr(limiter, "enabled", False):
            retry_after = limiter.check(build_key(context.token_id, context.ip))
            if retry_after is not None:
                logger.warning(
                    "触发限流: token_id={} ip={} required={}",
                    context.token_id,
                    context.ip,
                    normalized,
                )
                raise rate_limited(
                    retry_after,
                    data={
                        "limit_per_window": getattr(limiter, "limit_per_window", None),
                        "window_seconds": int(getattr(limiter, "window_seconds", 60)),
                    },
                )

        request.state.auth = context
        request.state.token_id = context.token_id
        # SSRF 门：在 401/403/429 之后、业务校验之前执行（7.4 节）
        await enforce_request_urls(request, settings)
        return context

    # 供 scope 矩阵自检（iter_route_scopes）识别依赖声明，避免"漏加 scope"
    dependency.__kunkun_scopes__ = normalized  # type: ignore[attr-defined]
    dependency.__name__ = "require_scopes_" + "_".join(normalized) if normalized else "require_scopes"
    return dependency


def instance_ticket_of(connection: Any) -> str | None:
    """从请求/WS 上取实例票据：`?ticket=` 查询参数优先，其次路径段 `/cdp/t/{ticket}`。

    WebSocket 客户端一般无法设置自定义头（浏览器 WebSocket API 不能），因此 CDP 的
    WS 与票据基址发现端点允许用票据替代 API token（需求文档 §4.2 FR-2.4）。
    """
    try:
        query = getattr(connection, "query_params", None)
        if query is not None:
            value = query.get("ticket")
            if value and str(value).strip():
                return str(value).strip()
        params = getattr(connection, "path_params", None) or {}
        value = params.get("ticket")
        if value and str(value).strip():
            return str(value).strip()
    except Exception:  # noqa: BLE001 - 解析失败按无票据处理（回落到 token 校验）
        return None
    return None


def authorize_instance_cdp(
    connection: Any, ticket: str | None = None, *, allow_token: bool = True
) -> AuthContext | None:
    """CDP 面的显式鉴权（路由在拿到连接之后自己调用）：

    1. 有实例票据：只校验「票据存在」，真实性由 `InstanceManager.verify_ticket`
       （常量时间 hash 比较）负责——路由/manager 必须随后调用它；
    2. 没有票据且 `allow_token`：走 `authenticate_request`（Bearer / X-API-Key），
       要求 `instances:cdp` 或 `admin` scope，缺 scope 回 403 `forbidden_scope`；
    3. 两者都没有：401 `unauthorized`。
    """
    resolved = ticket if ticket is not None else instance_ticket_of(connection)
    if resolved:
        return None
    if not allow_token:
        raise unauthorized("缺少实例票据（?ticket=）")
    settings = get_request_settings(connection)
    context = authenticate_request(connection, settings)
    if INSTANCE_CDP_SCOPE not in context.scopes and ADMIN_SCOPE not in context.scopes:
        raise forbidden_scope([INSTANCE_CDP_SCOPE], [INSTANCE_CDP_SCOPE])
    return context


def require_instance_cdp():
    """CDP 路由的 scope 声明依赖：只做「声明 + 契约可见」，鉴权在处理器内完成。

    为什么是空依赖：FastAPI 的依赖注入在 WebSocket 路由上只能注入 `WebSocket`
    类型参数（`Request` 类型参数在 WS 上不会被注入），而 CDP 的 HTTP 发现端点与
    WS 端点需要同一份 scope 声明。因此这里只用 `__kunkun_scopes__` 把
    `instances:cdp` 挂到路由上（scope 矩阵可自检），真正的校验由：

    - HTTP 发现端点：处理器内 `manager.verify_ticket`（票据）或
      `authorize_instance_cdp`（token）；
    - WS 端点：`InstanceManager.proxy_cdp`（票据或 token + 角色 + 租约），
      它能在握手阶段用 `send_denial_response` 回 401/409/503 的统一信封。
    """

    async def dependency() -> None:
        return None

    dependency.__kunkun_scopes__ = (INSTANCE_CDP_SCOPE,)  # type: ignore[attr-defined]
    dependency.__name__ = "require_instance_cdp"
    return dependency


@dataclass(frozen=True, slots=True)
class RouteScope:
    """一条路由的 scope 声明（scope 矩阵自检用）。"""

    path: str
    methods: tuple[str, ...]
    scopes: tuple[str, ...]


def _collect_declared_scopes(dependant: Any) -> list[str]:
    """递归收集 FastAPI 依赖树里由 `require_scopes` 声明的 scope。"""
    found: list[str] = []
    for sub_dependant in getattr(dependant, "dependencies", ()) or ():
        call = getattr(sub_dependant, "call", None)
        declared = getattr(call, "__kunkun_scopes__", None)
        if declared:
            found.extend(str(item) for item in declared)
        found.extend(_collect_declared_scopes(sub_dependant))
    return found


def iter_route_scopes(app: Any) -> Iterator[RouteScope]:
    """遍历 app 路由并产出每条路由的 `RouteScope`（scopes 为空表示公开）。"""
    for route in getattr(app, "routes", ()) or ():
        methods = tuple(
            sorted(
                str(method).upper()
                for method in (getattr(route, "methods", None) or ())
                if str(method).upper() not in {"HEAD", "OPTIONS"}
            )
        )
        if not methods:
            continue
        dependant = getattr(route, "dependant", None)
        scopes = tuple(sorted(set(_collect_declared_scopes(dependant)))) if dependant else ()
        yield RouteScope(path=str(getattr(route, "path", "")), methods=methods, scopes=scopes)


def require_admin():
    """admin 专用依赖：签发/吊销 token 等管理操作必须带 `admin` scope（7.1 节）。"""
    return require_scopes(ADMIN_SCOPE)


def ensure_admin(context: AuthContext) -> None:
    """在非 HTTP 场景（脚本/内部调用）校验 admin 身份，不通过抛 403。"""
    if not context.has_scope(ADMIN_SCOPE):
        raise forbidden_scope(
            [ADMIN_SCOPE], [ADMIN_SCOPE], message="该操作需要 admin scope"
        )


def issue_api_token(
    *,
    name: str,
    scopes: Iterable[str],
    context: AuthContext,
    db_path: str | Path | None = None,
) -> tuple[str, str]:
    """签发新 token（只有 admin 能调用），返回 `(明文 token, token_id)`。

    明文 token 只在此刻可见，库里只存 `sha256(salt+token)`（7.1 节）。
    """
    ensure_admin(context)
    requested = tuple(
        dict.fromkeys(str(scope).strip() for scope in scopes if str(scope).strip())
    )
    if not requested:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "签发 token 至少需要一个 scope",
            retriable=False,
            fields=[FieldError(field="scopes", message="不能为空")],
        )
    unknown = [scope for scope in requested if scope not in SCOPES]
    if unknown:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "存在不支持的 scope",
            retriable=False,
            fields=[
                FieldError(
                    field="scopes",
                    message="不支持的 scope: " + ", ".join(sorted(unknown)),
                    hint="可用 scope: " + ", ".join(SCOPES),
                )
            ],
        )

    token = generate_api_token()
    salt = make_salt()
    token_id = storage.create_api_token(
        name=str(name or "api-token"),
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=requested,
        db_path=db_path,
    )
    logger.info(
        "admin 签发 token: token_id={} name={} scopes={} operator_token_id={}",
        token_id,
        name,
        ",".join(requested),
        context.token_id,
    )
    return token, token_id


def revoke_api_token(
    token_id: str,
    *,
    context: AuthContext,
    db_path: str | Path | None = None,
) -> None:
    """吊销 token（只有 admin 能调用；`revoked_at` 即时生效，7.1 节）。"""
    ensure_admin(context)
    row = storage.get_token(token_id, db_path)
    if row is None:
        raise ApiError(
            ErrCode.NOT_FOUND,
            "token 不存在",
            retriable=False,
            fields=[FieldError(field="token_id", message="未找到该 token")],
        )
    storage.revoke_token(token_id, db_path=db_path)
    logger.info(
        "admin 吊销 token: token_id={} operator_token_id={}", token_id, context.token_id
    )


def write_token_file(path: str | Path, token: str) -> Path:
    """把引导 token 写入文件并收紧权限到 600（Windows 上 chmod 尽力而为）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{token.strip()}\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError as exc:  # pragma: no cover - 个别文件系统不支持 chmod
        logger.warning("无法设置 token 文件权限 600: {}（{}）", target, exc)
    return target


def read_token_file(path: str | Path) -> str | None:
    """读取引导 token 文件；不存在或为空返回 None。"""
    target = Path(path)
    try:
        value = target.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def ensure_bootstrap_token(
    settings: APISettings, *, db_path: str | Path | None = None
) -> str | None:
    """首次启动引导：库中无 token 时生成 admin token 并落盘。

    返回：
        str：本次新生成的明文 token（仅此一次可见，之后只有 hash）；
        None：库里已有 token（幂等，不重复生成）。
    """
    resolved_db = Path(db_path) if db_path is not None else settings.db_path
    if storage.count_tokens(resolved_db) > 0:
        if not settings.token_file.exists():
            logger.info(
                "token 库已有记录但未找到引导文件 {}；如需新 token 请用 admin scope 签发",
                settings.token_file,
            )
        return None

    token = generate_api_token()
    salt = make_salt()
    token_id = storage.create_api_token(
        name=BOOTSTRAP_TOKEN_NAME,
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=SCOPES,
        db_path=resolved_db,
    )
    write_token_file(settings.token_file, token)
    logger.warning(
        "首次启动已生成 admin token（token_id={}, scopes={}）：{}；"
        "明文已写入 {}（权限 600），请妥善保管并尽快轮换",
        token_id,
        ",".join(SCOPES),
        token,
        settings.token_file,
    )
    return token


def revoke_token_by_id(
    token_id: str, *, db_path: str | Path | None = None, at: str | None = None
) -> None:
    """吊销 token（`revoked_at` 即时生效，供 admin 接口与运维脚本使用）。"""
    storage.revoke_token(token_id, at=at, db_path=db_path)
    logger.info("token 已吊销: {}", token_id)
