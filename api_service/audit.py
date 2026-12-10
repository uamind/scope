"""写操作审计与脱敏（计划书 7.3 / 7.5 节）。

设计要点：

1. **双写**：每条写操作同时落 SQLite `audit_log`（`storage.record_audit`）与
   JSONL 文件 `<data_dir>/audit/audit-YYYY-MM-DD.jsonl`，一行一条，便于 `grep`
   与离线分析；JSONL 追加失败只告警，绝不阻塞主请求；
2. **字段**：`at / token_id / ip / method / path / status / request_id / spec_digest / detail`，
   与计划书 7.5 节一致；`request_id` 由请求追踪中间件生成并回显 `X-Request-Id`；
3. **redact()**：落盘前统一脱敏 `sk-*`、`password=`/`token=`/`api_key=` 等 kv、
   代理 userinfo、`Bearer` 凭据、`kk_` token、Fernet key 与本机绝对路径（7.3 节），
   响应与日志同理（响应侧的脱敏由各路由 / 本模块共用同一套规则）；
4. **AuditMiddleware**：中间件把「生成 request_id + 回显响应头 + 写操作审计双写」
   打包在一起，供 `main.py` 一行安装（见下方接线说明）。

接线说明：`main.py` 属 T5/T8 文件、不在 T11 的 inScope 内，本任务不擅自修改。
当前 `main.py` 的请求追踪中间件已用 `storage.record_audit` 写 SQLite（含
`request_id`/`token_id`），SQLite 侧审计已生效；若要让 HTTP 路径同时落 JSONL，
只需把该调用换成 `api_service.audit.record_audit(...)`（参数同名），或在 lifespan
里 `audit.configure_audit(settings)` 后 `app.add_middleware(audit.AuditMiddleware)`
统一接管。两种接法见 `docs` 与任务 output。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from loguru import logger

from api_service import storage
from api_service.models import ensure_request_id, now_rfc3339, request_id_of

__all__ = [
    "AUDIT_DIR_NAME",
    "AUDIT_METHODS",
    "REDACTED",
    "REDACTED_PATH",
    "AuditEntry",
    "AuditMiddleware",
    "append_audit_jsonl",
    "audit_dir",
    "audit_jsonl_path",
    "configure_audit",
    "record_audit",
    "record_write_request",
    "redact",
    "redact_text",
    "reset_audit_config",
]

#: 需要审计的写方法（GET/HEAD/OPTIONS 不审计）
AUDIT_METHODS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: JSONL 目录名（相对 data_dir）与文件名前缀（7.5 节 JSONL 双写）
AUDIT_DIR_NAME: Final[str] = "audit"
AUDIT_FILE_PREFIX: Final[str] = "audit-"
#: 脱敏占位符
REDACTED: Final[str] = "***"
REDACTED_PATH: Final[str] = "<redacted-path>"

# --------------------------------------------------------------------------- #
# 脱敏规则（7.3 节：sk-*、password=、代理 userinfo、Fernet key、本机绝对路径）
# --------------------------------------------------------------------------- #

#: `sk-` 开头的视觉 AI Key（保留前缀便于排查是哪个 Key 泄漏）
_SK_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}")
#: `password=` / `token=` / `api_key=` / `key=` / `sign=` 形式的 kv 凭据
#: （T14 起并入原 resources.redact 的覆盖范围，保证统一实现不弱于旧实现）
_KV_SECRET_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|key|sign)=(?!sk-)([^&\s'\"]+)"
#: 说明：负向断言 (?!sk-) 让 sk-* 交给 _SK_KEY_RE 输出更精确的 sk-*** 标记
)
#: 代理/URL userinfo：scheme://user:pass@host
_URL_USERINFO_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*://)(?P<user>[^/\s:@]+):(?P<password>[^/\s@]+)@"
)
#: HTTP 凭据头
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{8,}")
#: 服务自身 API token（kk_ + 随机串）
_KK_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\bkk_[A-Za-z0-9_\-]{16,}")
#: Fernet key：44 字符 base64url 且以 = 结尾（libs/jsonToEn.py 的硬编码形态）
_FERNET_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{43}=(?![A-Za-z0-9_\-=])"
)
#: 本机绝对路径（macOS/Linux 常见根 + Windows 盘符）；不匹配普通 URL 路径段
_ABS_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<path>(?:/Users|/home|/private|/var|/tmp|/opt|/srv|/root|/Applications|/Library)"
    r"/[^\s'\"<>)\],;]*)"
    r"|(?P<win>[A-Za-z]:\\[^\s'\"<>)\],;]*)"
)


def redact_text(text: str) -> str:
    """对单个字符串执行全部脱敏规则（顺序：先凭据，再路径）。"""
    if not text:
        return text
    value = _SK_KEY_RE.sub("sk-***", text)
    value = _KV_SECRET_RE.sub(lambda match: f"{match.group(1)}={REDACTED}", value)
    value = _URL_USERINFO_RE.sub(
        lambda match: f"{match.group('scheme')}{REDACTED}:{REDACTED}@", value
    )
    value = _BEARER_RE.sub(lambda match: f"{match.group(1)} {REDACTED}", value)
    value = _KK_TOKEN_RE.sub("kk_***", value)
    value = _FERNET_KEY_RE.sub("<redacted-key>", value)
    value = _ABS_PATH_RE.sub(REDACTED_PATH, value)
    return value


def redact(value: Any) -> Any:
    """递归脱敏任意 JSON 友好结构（dict/list/str），其它类型原样返回。"""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(key): redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    return value


# --------------------------------------------------------------------------- #
# 审计条目与双写
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """一条审计记录（字段对齐计划书 7.5 节）。"""

    method: str
    path: str
    status: int
    at: str = field(default_factory=now_rfc3339)
    token_id: str | None = None
    ip: str | None = None
    request_id: str | None = None
    spec_digest: str | None = None
    detail: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """转 dict，`detail` 已脱敏（供 SQLite/JSONL 共用）。"""
        return {
            "at": self.at,
            "token_id": self.token_id,
            "ip": self.ip,
            "method": self.method,
            "path": self.path,
            "status": int(self.status),
            "request_id": self.request_id,
            "spec_digest": self.spec_digest,
            "detail": None if self.detail is None else redact(dict(self.detail)),
        }

    def to_jsonl_line(self) -> str:
        """紧凑 JSON 行（`ensure_ascii=False`，中文不转义）。"""
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


#: 模块级 audit 配置（data_dir / jsonl 路径 / 是否启用）；None 表示按需从 settings 推导
_AUDIT_CONFIG: dict[str, Any] = {"data_dir": None, "jsonl_path": None, "enabled": True}


def configure_audit(
    settings: Any = None,
    *,
    data_dir: str | Path | None = None,
    jsonl_path: str | Path | None = None,
    enabled: bool = True,
) -> Path | None:
    """配置审计 JSONL 落盘位置（幂等；由服务入口/lifespan 调用一次即可）。

    参数：
        settings：`APISettings`；提供时取 `settings.data_dir`。
        data_dir：显式数据目录（优先于 settings）。
        jsonl_path：显式 JSONL 文件路径（最高优先，含文件名）。
        enabled：False 时只写 SQLite，不写 JSONL。
    返回：
        当天 JSONL 路径（enabled=False 时为 None）。
    """
    resolved_data_dir = data_dir
    if resolved_data_dir is None and settings is not None:
        resolved_data_dir = getattr(settings, "data_dir", None)
    _AUDIT_CONFIG["data_dir"] = Path(resolved_data_dir) if resolved_data_dir else None
    _AUDIT_CONFIG["jsonl_path"] = Path(jsonl_path) if jsonl_path else None
    _AUDIT_CONFIG["enabled"] = bool(enabled)
    if not enabled:
        return None
    return audit_jsonl_path()


def reset_audit_config() -> None:
    """清空审计配置（测试使用）。"""
    _AUDIT_CONFIG.update({"data_dir": None, "jsonl_path": None, "enabled": True})


def audit_dir(data_dir: str | Path | None = None) -> Path:
    """审计目录：`<data_dir>/audit`（data_dir 缺省取模块配置 / 进程配置）。"""
    resolved = data_dir or _AUDIT_CONFIG.get("data_dir")
    if resolved is None:
        from api_service.config import get_settings

        resolved = get_settings().data_dir
    return Path(resolved) / AUDIT_DIR_NAME


def audit_jsonl_path(at: str | None = None) -> Path | None:
    """当天 JSONL 路径：显式配置 > `<audit_dir>/audit-YYYY-MM-DD.jsonl`。"""
    if not _AUDIT_CONFIG.get("enabled", True):
        return None
    explicit = _AUDIT_CONFIG.get("jsonl_path")
    if explicit is not None:
        return Path(explicit)
    timestamp = at or now_rfc3339()
    try:
        day = datetime.fromisoformat(timestamp).strftime("%Y-%m-%d")
    except ValueError:  # pragma: no cover - 非法时间串时退化为当天
        day = datetime.now().strftime("%Y-%m-%d")
    return audit_dir() / f"{AUDIT_FILE_PREFIX}{day}.jsonl"


def append_audit_jsonl(entry: AuditEntry, *, path: str | Path | None = None) -> Path | None:
    """追加一行 JSONL；失败只告警并返回 None（审计不能影响主流程）。"""
    target = Path(path) if path is not None else audit_jsonl_path(entry.at)
    if target is None:
        return None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(entry.to_jsonl_line() + "\n")
        return target
    except OSError as exc:  # pragma: no cover - 磁盘满/权限问题
        logger.warning("写入审计 JSONL 失败: {}（{}）", target, exc)
        return None


def record_audit(
    *,
    method: str,
    path: str,
    status: int,
    request_id: str | None = None,
    token_id: str | None = None,
    ip: str | None = None,
    spec_digest: str | None = None,
    detail: Mapping[str, Any] | None = None,
    at: str | None = None,
    db_path: str | Path | None = None,
    settings: Any = None,
    jsonl_path: str | Path | None = None,
) -> AuditEntry:
    """写一条审计：SQLite + JSONL 双写，detail 已脱敏，永不抛异常。

    参数与 `storage.record_audit` 同名（`settings`/`jsonl_path` 为附加项），
    因此 `main.py` 中间件可把 `storage.record_audit` 直接替换成本函数。
    """
    entry = AuditEntry(
        method=str(method).upper(),
        path=str(path),
        status=int(status),
        at=at or now_rfc3339(),
        token_id=token_id,
        ip=ip,
        request_id=request_id,
        spec_digest=spec_digest,
        detail=None if detail is None else dict(detail),
    )
    redacted_detail = entry.to_dict()["detail"]
    try:
        storage.record_audit(
            method=entry.method,
            path=entry.path,
            status=entry.status,
            request_id=entry.request_id,
            token_id=entry.token_id,
            ip=entry.ip,
            spec_digest=entry.spec_digest,
            detail=redacted_detail,
            at=entry.at,
            db_path=db_path,
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不得影响主请求
        logger.warning("写入审计 SQLite 失败: {}（{}）", entry.path, exc)
    append_audit_jsonl(entry, path=jsonl_path)
    return entry


def record_write_request(
    request: Any,
    response: Any = None,
    *,
    settings: Any = None,
    db_path: str | Path | None = None,
    token_id: str | None = None,
) -> AuditEntry | None:
    """审计一次写请求（`/api/v1` 下的非 GET/HEAD/OPTIONS）；非写请求返回 None。"""
    method = str(getattr(request, "method", "") or "").upper()
    if method not in AUDIT_METHODS:
        return None
    url = getattr(request, "url", None)
    path = str(getattr(url, "path", "") or "")
    if not path.startswith("/api/v1"):
        return None
    if settings is not None:
        resolved_db = Path(settings.db_path)
        configured_dir = _AUDIT_CONFIG.get("data_dir")
        if configured_dir is None or Path(configured_dir) != Path(settings.data_dir):
            configure_audit(settings)
    else:
        resolved_db = db_path
    state = getattr(request, "state", None)
    resolved_token = token_id or getattr(state, "token_id", None)
    client = getattr(request, "client", None)
    ip = (str(getattr(client, "host", "")) or None) if client is not None else None
    return record_audit(
        method=method,
        path=path,
        status=int(getattr(response, "status_code", 200) or 200),
        request_id=request_id_of(request),
        token_id=resolved_token,
        ip=ip,
        db_path=resolved_db,
    )


class AuditMiddleware:
    """ASGI 中间件：生成/回显 `X-Request-Id` + 写操作审计双写（计划书 5.1 / 7.5 节）。

    用法（`main.py` 一行安装，本任务不擅自改 `main.py`）::

        from api_service import audit
        app.add_middleware(audit.AuditMiddleware, settings=settings)

    说明：装本中间件时应同时删掉 `main.py` 里现有的 `storage.record_audit`
    调用块，避免同一请求写两条审计。
    """

    def __init__(self, app: Any, *, settings: Any = None) -> None:
        self.app = app
        self.settings = settings
        if settings is not None:
            configure_audit(settings)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id")
        request_id = ensure_request_id(
            incoming.decode("latin-1") if incoming is not None else None
        )
        state["request_id"] = request_id
        state.setdefault("token_id", None)
        status_holder: dict[str, int] = {"status": 200}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 200))
                raw_headers = list(message.get("headers") or [])
                names = {name.lower() for name, _value in raw_headers}
                if b"x-request-id" not in names:
                    raw_headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": raw_headers}
            await send(message)

        # 未捕获异常也要留审计痕迹（status 记 500 后原样抛出，交给外层 500 处理器）
        failure: Exception | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:  # noqa: BLE001 - 审计后原样抛出
            failure = exc
        if failure is not None:
            status_holder["status"] = 500

        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "").upper()
        client = scope.get("client")
        ip = str(client[0]) if client else None
        if method in AUDIT_METHODS and path.startswith("/api/v1"):
            record_audit(
                method=method,
                path=path,
                status=status_holder["status"],
                request_id=request_id,
                token_id=state.get("token_id"),
                ip=ip,
                db_path=getattr(self.settings, "db_path", None),
            )

        if failure is not None:
            raise failure
