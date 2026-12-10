"""API 错误对象与错误码映射（计划书 5.1 / 7.1 节）。

错误码本身由 `libs.kunkun_engine.errors` 冻结（T1 契约），本模块只负责把它
包装成可抛出的异常、补上 HTTP 头与文件字段级信息，并给全局异常处理器提供
统一的错误码映射：

- `ApiError`：业务异常，携带 `ErrCode` + 中文 message + hint + 字段错误；
- `forbidden_scope` 携带 `required_scopes` / `missing_scopes`，方便 AI 换 token；
- `rate_limited` 携带 `Retry-After` 头（计划书 5.1 节）；
- `http_status_to_err_code`：FastAPI/Starlette 自身抛出的 HTTPException 也
  必须落到稳定 err_code 上，避免信封里出现 null。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from fastapi import HTTPException

from libs.kunkun_engine.errors import (
    ERR_CODE_HTTP_STATUS,
    ErrCode,
    FieldError,
    TaskError,
)

__all__ = [
    "HTTP_STATUS_ERR_CODE",
    "ApiError",
    "cdp_policy_denied",
    "cdp_unauthorized",
    "error_response_headers",
    "forbidden_scope",
    "from_http_exception",
    "http_status_to_err_code",
    "instance_conflict",
    "instance_gone",
    "instance_lease_held",
    "instance_limit_reached",
    "instance_not_ready",
    "internal_error",
    "invalid_spec",
    "not_found",
    "rate_limited",
    "unauthorized",
]

#: Starlette/FastAPI 自身异常（路由不存在、方法不允许等）到稳定错误码的兜底映射
HTTP_STATUS_ERR_CODE: Final[dict[int, ErrCode]] = {
    400: ErrCode.INVALID_SPEC,
    401: ErrCode.UNAUTHORIZED,
    403: ErrCode.FORBIDDEN_SCOPE,
    404: ErrCode.NOT_FOUND,
    405: ErrCode.NOT_FOUND,
    409: ErrCode.CANCELLED,
    410: ErrCode.INSTANCE_GONE,
    413: ErrCode.INVALID_SPEC,
    415: ErrCode.INVALID_SPEC,
    422: ErrCode.INVALID_SPEC,
    429: ErrCode.RATE_LIMITED,
    500: ErrCode.INTERNAL_ERROR,
    502: ErrCode.BROWSER_LAUNCH_FAILED,
    503: ErrCode.INTERNAL_ERROR,
    504: ErrCode.TASK_TIMEOUT,
}


def http_status_to_err_code(status: int) -> ErrCode:
    """把任意 HTTP 状态码映射到稳定错误码（未知状态按 5xx / 4xx 兜底）。"""
    mapped = HTTP_STATUS_ERR_CODE.get(int(status))
    if mapped is not None:
        return mapped
    return ErrCode.INTERNAL_ERROR if int(status) >= 500 else ErrCode.INVALID_SPEC


def error_response_headers(retry_after: float | None = None) -> dict[str, str]:
    """构造错误响应头：429 带 `Retry-After`（计划书 5.1 节）。"""
    headers: dict[str, str] = {}
    if retry_after is not None:
        headers["Retry-After"] = str(max(1, int(round(retry_after))))
    return headers


class ApiError(Exception):
    """可抛出的 API 业务异常；由全局处理器转成统一错误信封。"""

    def __init__(
        self,
        code: ErrCode,
        message: str,
        *,
        hint: str | None = None,
        retriable: bool | None = None,
        fields: Sequence[FieldError] | None = None,
        data: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.retriable = retriable
        self.fields: list[FieldError] = list(fields or [])
        self.data: dict[str, Any] = dict(data or {})
        self.headers: dict[str, str] = dict(headers or {})
        self._http_status = http_status

    @property
    def http_status(self) -> int:
        """HTTP 状态码（缺省取错误码表映射）。"""
        if self._http_status is not None:
            return self._http_status
        return ERR_CODE_HTTP_STATUS[self.code]

    def to_task_error(self) -> TaskError:
        """转成契约层 `TaskError`（复用其信封序列化逻辑）。"""
        return TaskError(
            code=self.code,
            message=self.message,
            hint=self.hint,
            retriable=(
                self.code in {ErrCode.RATE_LIMITED, ErrCode.QUEUE_FULL}
                if self.retriable is None
                else self.retriable
            ),
            fields=self.fields,
        )

    def to_envelope(self, request_id: str | None = None) -> dict[str, Any]:
        """序列化为统一错误信封。

        信封里的 `code` 取**实际返回的 HTTP 状态码**（计划书 5.1 节"数字别名"），
        这样 405 这类契约表外状态也不会出现 `code` 与 HTTP 不一致的情况；
        `err_code` 仍是稳定字符串，AI 只判它。
        """
        payload = self.to_task_error().to_data()
        payload.update(self.data)
        return {
            "code": self.http_status,
            "message": self.message,
            "err_code": self.code.value,
            "data": payload,
            "request_id": request_id,
        }

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        return f"{self.code.value}: {self.message}"


def unauthorized(
    message: str = "缺少或无效的 API token",
    *,
    hint: str = "请在 Authorization: Bearer <token> 或 X-API-Key 头中提供有效 token",
) -> ApiError:
    """401：缺 token / token 无效 / token 已吊销。"""
    return ApiError(
        ErrCode.UNAUTHORIZED,
        message,
        hint=hint,
        retriable=False,
        headers={"WWW-Authenticate": "Bearer"},
    )


def forbidden_scope(
    missing: Sequence[str],
    required: Sequence[str],
    *,
    message: str = "token 缺少访问该接口所需的 scope",
) -> ApiError:
    """403：token 有效但 scope 不足（提示所需 scope，便于调用方换 token）。"""
    return ApiError(
        ErrCode.FORBIDDEN_SCOPE,
        message,
        hint="请改用具备 required_scopes 的 token，或让管理员签发新 token",
        retriable=False,
        data={
            "required_scopes": list(required),
            "missing_scopes": list(missing),
        },
    )


def not_found(message: str = "资源不存在") -> ApiError:
    """404：资源或路径不存在。"""
    return ApiError(ErrCode.NOT_FOUND, message, hint="请确认路径与资源 ID 是否正确")


def rate_limited(
    retry_after: float,
    *,
    message: str = "请求过于频繁，已被限流",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """429：触发限流；带 `Retry-After` 头（计划书 5.1 / 7.6 节）。"""
    return ApiError(
        ErrCode.RATE_LIMITED,
        message,
        hint="请按 Retry-After 秒数后重试",
        retriable=True,
        data=dict(data or {}),
        headers=error_response_headers(retry_after),
    )


def invalid_spec(
    fields: Sequence[FieldError] | None = None,
    *,
    message: str = "请求参数校验失败",
) -> ApiError:
    """422：请求体/参数不合法，字段级错误放在 `data.fields[]`。"""
    return ApiError(
        ErrCode.INVALID_SPEC,
        message,
        hint="请按 data.fields[] 修正对应字段后重试",
        retriable=False,
        fields=fields,
    )


def internal_error(message: str = "服务内部错误，请携带 request_id 反馈") -> ApiError:
    """500：未分类异常（全局处理器兜底使用）。"""
    return ApiError(ErrCode.INTERNAL_ERROR, message, retriable=True)


# --------------------------------------------------------------------------- #
# 实例 / CDP 错误（需求文档 2026-11-26 §5.8）
# --------------------------------------------------------------------------- #


def instance_limit_reached(
    *,
    message: str = "实例配额已满",
    retry_after: float = 1.0,
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """429：全局 / 单 token / 同设备并发超限；带 `Retry-After`（§4.1 FR-1.14）。"""
    return ApiError(
        ErrCode.INSTANCE_LIMIT_REACHED,
        message,
        hint="请稍后重试或先释放空闲实例（DELETE /api/v1/instances/{id}）",
        retriable=True,
        data=dict(data or {}),
        headers=error_response_headers(retry_after),
    )


def instance_conflict(
    *,
    message: str = "该设备已被其他实例占用",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """409：persist 资料目录 / 同设备并发冲突（§4.1 FR-1.9 / FR-1.14）。"""
    return ApiError(
        ErrCode.INSTANCE_CONFLICT,
        message,
        hint="同一设备同一时刻只能有一个实例；请先释放占用该设备的实例",
        retriable=False,
        data=dict(data or {}),
    )


def instance_not_ready(
    *,
    message: str = "实例尚未就绪",
    hint: str | None = None,
    data: Mapping[str, Any] | None = None,
    http_status: int | None = None,
) -> ApiError:
    """409/503：实例仍在 preparing、relay 未就绪，或 direct 端点不可用（§5.8）。"""
    return ApiError(
        ErrCode.INSTANCE_NOT_READY,
        message,
        hint=hint
        or "请轮询 GET /api/v1/instances/{id} 直到 status=ready 后重试",
        retriable=True,
        data=dict(data or {}),
        http_status=http_status,
    )


def instance_gone(
    *,
    message: str = "实例已关闭或已过期",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """410：实例已是终态（closed / failed / expired），CDP 与截图都不再可用。"""
    return ApiError(
        ErrCode.INSTANCE_GONE,
        message,
        hint="实例不可复活，请重新 POST /api/v1/instances 创建",
        retriable=False,
        data=dict(data or {}),
    )


def instance_lease_held(
    *,
    message: str = "该实例已有 controller 连接",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """409：同一实例同时只允许一个 controller（§4.2 FR-2.6）。"""
    return ApiError(
        ErrCode.INSTANCE_LEASE_HELD,
        message,
        hint="请改用 role=observer 旁观，或等待租约过期（默认 60s）后再连",
        retriable=True,
        data=dict(data or {}),
    )


def cdp_policy_denied(
    *,
    message: str = "该 CDP 方法被实例策略拦截",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """CDP error：被策略表拦截的方法（§5.8 表里对应 HTTP 200 的 CDP error 帧）。"""
    return ApiError(
        ErrCode.CDP_POLICY_DENIED,
        message,
        hint="实例的 UA / 视口 / 时区等指纹类 CDP 方法默认拦截，请改用设备默认指纹",
        retriable=False,
        data=dict(data or {}),
    )


def cdp_unauthorized(
    *,
    message: str = "实例票据或角色不合法",
    data: Mapping[str, Any] | None = None,
) -> ApiError:
    """401：CDP 票据过期 / 角色非法 / 未带凭证（§4.2 FR-2.4）。"""
    return ApiError(
        ErrCode.CDP_UNAUTHORIZED,
        message,
        hint="请重新 GET /api/v1/instances/{id}/cdp 获取新票据后连接",
        retriable=False,
        headers={"WWW-Authenticate": "Bearer"},
        data=dict(data or {}),
    )


def from_http_exception(exc: HTTPException) -> ApiError:
    """把 FastAPI/Starlette 的 HTTPException 转成 API 业务异常。"""
    detail = exc.detail if isinstance(exc.detail, str) else "请求无法完成"
    code = http_status_to_err_code(exc.status_code)
    headers = {str(k): str(v) for k, v in (exc.headers or {}).items()}
    return ApiError(
        code,
        detail,
        retriable=code in {ErrCode.INTERNAL_ERROR},
        headers=headers,
        http_status=int(exc.status_code),
    )
