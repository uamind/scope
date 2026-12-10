"""管理路由：API token 签发 / 列表 / 吊销（计划书 7.1 节）。

只有带 `admin` scope 的 token 能调用本模块（`require_admin()` 依赖）：

- `POST /api/v1/admin/tokens`：签发新 token，**明文只在本次响应出现一次**，
  库里只存 `sha256(salt+token)`；可指定 label 与 scopes（必须是已知 scope）；
- `GET /api/v1/admin/tokens`：列出 token 元数据（token_id/label/prefix/scopes/
  时间戳/吊销状态），**绝不回显 token_hash / salt / 明文**；
- `DELETE /api/v1/admin/tokens/{token_id}`：吊销 token（幂等），`revoked_at`
  即时生效——旧 token 下一次请求即 401（7.1 节"轮换"）。

错误语义与其他路由一致：401 缺/错 token、403 缺 admin scope、404 token 不存在、
422 参数非法（如未知 scope），全部走统一信封 `{code,message,err_code,data,request_id}`。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from api_service import storage
from api_service.auth import (
    SCOPES,
    AuthContext,
    get_request_settings,
    issue_api_token,
    require_admin,
    revoke_api_token,
)
from api_service.config import API_PREFIX
from api_service.errors import ApiError
from api_service.models import Envelope, envelope, now_rfc3339, request_id_of
from libs.kunkun_engine.errors import ErrCode, FieldError

router = APIRouter(prefix=f"{API_PREFIX}/admin", tags=["admin"])


class CreateTokenRequest(BaseModel):
    """`POST /api/v1/admin/tokens` 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(
        default="api-token",
        min_length=1,
        max_length=64,
        description="token 标签，用于在列表里识别用途（如 ai-runner / ci）",
    )
    scopes: list[str] = Field(
        min_length=1,
        description=(
            "申请的 scopes；必须是已知 scope："
            + " / ".join(SCOPES)
        ),
    )


class TokenCreatedData(BaseModel):
    """签发结果：明文 token 只在这一次响应里出现。"""

    model_config = ConfigDict(extra="forbid")

    token_id: str = Field(description="token 唯一 ID（后续吊销用它）")
    token: str = Field(description="一次性明文 token，服务端不再保存明文")
    label: str = Field(description="token 标签")
    scopes: list[str] = Field(description="生效 scopes（含蕴含展开前的申请值）")
    created_at: str = Field(description="签发时间（RFC3339 带时区）")
    note: str = Field(description="安全提示：请立即保存，之后无法再次查看明文")


class TokenInfo(BaseModel):
    """token 元数据（列表项，不含明文/摘要/盐）。"""

    model_config = ConfigDict(extra="forbid")

    token_id: str = Field(description="token 唯一 ID")
    label: str = Field(description="token 标签")
    token_prefix: str = Field(description="token 前缀，便于与日志比对")
    scopes: list[str] = Field(description="token 生效 scopes")
    created_at: str = Field(description="签发时间")
    revoked_at: str | None = Field(default=None, description="吊销时间；null 表示有效")
    revoked: bool = Field(description="是否已吊销")
    last_used_at: str | None = Field(default=None, description="最近使用时间")
    last_used_ip: str | None = Field(default=None, description="最近使用来源 IP")


class TokenListData(BaseModel):
    """`GET /api/v1/admin/tokens` 的 data。"""

    model_config = ConfigDict(extra="forbid")

    tokens: list[TokenInfo] = Field(description="token 元数据列表（按签发时间升序）")
    count: int = Field(description="token 总数（含已吊销）")


class TokenRevokedData(BaseModel):
    """吊销结果（幂等：重复吊销同样 200）。"""

    model_config = ConfigDict(extra="forbid")

    token_id: str = Field(description="被吊销的 token ID")
    revoked_at: str = Field(description="首次吊销时间；重复调用值不变")
    already_revoked: bool = Field(description="本次调用前是否已处于吊销状态")
    note: str = Field(description="吊销即时生效，旧 token 下一次请求返回 401")


def _token_info(row: Any) -> TokenInfo:
    """把 `storage.list_tokens` 的行转成对外模型（丢弃 hash/salt）。"""
    revoked_at = row.get("revoked_at")
    scopes = [item for item in str(row.get("scopes") or "").split() if item]
    return TokenInfo(
        token_id=str(row["token_id"]),
        label=str(row["name"]),
        token_prefix=str(row["token_prefix"]),
        scopes=scopes,
        created_at=str(row["created_at"]),
        revoked_at=str(revoked_at) if revoked_at else None,
        revoked=bool(revoked_at),
        last_used_at=str(row["last_used_at"]) if row.get("last_used_at") else None,
        last_used_ip=str(row["last_used_ip"]) if row.get("last_used_ip") else None,
    )


@router.post(
    "/tokens",
    response_model=Envelope[TokenCreatedData],
    status_code=201,
    summary="签发 API token（需要 admin scope）",
    description=(
        "为调用方签发一个带指定 scopes 的 token。**明文 token 只在本次响应返回一次**，"
        "服务端只保存 sha256(salt+token)，丢失只能重新签发。签发/吊销都会写入审计日志。"
        "参数非法（空 scopes / 未知 scope）返回 422 invalid_spec + data.fields[]。"
    ),
)
async def create_token(
    request: Request,
    payload: CreateTokenRequest,
    _context: AuthContext = Depends(require_admin()),
) -> dict[str, Any]:
    """签发 token 并一次性返回明文。"""
    settings = get_request_settings(request)
    token, token_id = issue_api_token(
        name=payload.label,
        scopes=payload.scopes,
        context=_context,
        db_path=settings.db_path,
    )
    row = storage.get_token(token_id, settings.db_path)
    created_at = str(row["created_at"]) if row is not None else now_rfc3339()
    data = TokenCreatedData(
        token_id=token_id,
        token=token,
        label=payload.label,
        scopes=list(dict.fromkeys(payload.scopes)),
        created_at=created_at,
        note="请立即保存明文 token；服务端不再提供再次查看",
    )
    return envelope(data.model_dump(), message="created", request_id=request_id_of(request))


@router.get(
    "/tokens",
    response_model=Envelope[TokenListData],
    summary="列出 API token（需要 admin scope，不含明文）",
    description=(
        "返回全部 token 的元数据（token_id/label/prefix/scopes/时间戳/吊销状态）。"
        "响应里**不包含**明文 token、token_hash 或 salt，可安全用于运维排查。只读、幂等。"
    ),
)
async def list_tokens(
    request: Request,
    _context: AuthContext = Depends(require_admin()),
) -> dict[str, Any]:
    """列出 token 元数据。"""
    settings = get_request_settings(request)
    rows = storage.list_tokens(settings.db_path)
    items = [_token_info(row) for row in rows]
    data = TokenListData(tokens=items, count=len(items))
    return envelope(data.model_dump(), request_id=request_id_of(request))


@router.delete(
    "/tokens/{token_id}",
    response_model=Envelope[TokenRevokedData],
    summary="吊销 API token（需要 admin scope，幂等）",
    description=(
        "吊销指定 token：写入 revoked_at 后旧 token 下一次请求立即 401。重复吊销返回 200 "
        "且 already_revoked=true（revoked_at 保持首次时间）。token_id 不存在返回 404 not_found。"
    ),
)
async def delete_token(
    request: Request,
    token_id: str,
    _context: AuthContext = Depends(require_admin()),
) -> dict[str, Any]:
    """吊销 token（幂等）。"""
    settings = get_request_settings(request)
    row = storage.get_token(token_id, settings.db_path)
    if row is None:
        raise ApiError(
            ErrCode.NOT_FOUND,
            "token 不存在",
            hint="请先 GET /api/v1/admin/tokens 确认 token_id",
            retriable=False,
            fields=[FieldError(field="token_id", message="未找到该 token")],
        )

    already_revoked = bool(row["revoked_at"])
    if not already_revoked:
        revoke_api_token(token_id, context=_context, db_path=settings.db_path)
        row = storage.get_token(token_id, settings.db_path)
    revoked_at = str(row["revoked_at"]) if row is not None and row["revoked_at"] else now_rfc3339()
    data = TokenRevokedData(
        token_id=token_id,
        revoked_at=revoked_at,
        already_revoked=already_revoked,
        note="吊销即时生效，旧 token 下一次请求返回 401",
    )
    return envelope(data.model_dump(), request_id=request_id_of(request))
