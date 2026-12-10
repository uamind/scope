"""KunKun 引擎与 API 层共用的稳定错误码契约（计划书 5.1 节）。

设计要点：

- err_code 是稳定字符串，AI 只判 err_code；code 是其数字别名（这里取对应的
  HTTP 状态码，同一状态下的多个 err_code 由 err_code 区分）；
- TaskError 可以序列化成统一响应信封的片段：
  {"code": 422, "message": "...", "err_code": "invalid_spec",
   "data": {"hint": "...", "retriable": false, "fields": [...]},
   "request_id": "req_..."}；
- TaskError.from_validation_error 把 pydantic.ValidationError 转成带字段路径的
  invalid_spec，供 API 层直接回填 data.fields[]；
- 本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

__all__ = [
    "ERR_CODE_HTTP_STATUS",
    "RETRIABLE_ERR_CODES",
    "ErrCode",
    "FieldError",
    "TaskError",
    "http_status_for",
]


class ErrCode(str, Enum):
    """稳定错误码（计划书 5.1 节错误码表 14 项 + 实例/CDP 扩展 7 项）。

    实例与 CDP 相关的 7 个错误码（instance_limit_reached / instance_conflict /
    instance_not_ready / instance_gone / instance_lease_held / cdp_policy_denied /
    cdp_unauthorized）来自
    docs/plans/2026-11-26-kunkun-ai-instance-cdp-requirements.md §5.8；
    它们**追加在既有 14 项之后**，既有错误码的名称、顺序与 HTTP 状态一律不变
    （任务链路的错误码契约保持原样）。
    """

    UNAUTHORIZED = "unauthorized"
    FORBIDDEN_SCOPE = "forbidden_scope"
    RATE_LIMITED = "rate_limited"
    QUEUE_FULL = "queue_full"
    INVALID_SPEC = "invalid_spec"
    INVALID_TARGET_URL = "invalid_target_url"
    DEVICE_POOL_EMPTY = "device_pool_empty"
    PROXY_UNREACHABLE = "proxy_unreachable"
    BROWSER_LAUNCH_FAILED = "browser_launch_failed"
    VISION_BUDGET_EXCEEDED = "vision_budget_exceeded"
    TASK_TIMEOUT = "task_timeout"
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"
    INTERNAL_ERROR = "internal_error"
    # --- 实例 / CDP 扩展（需求文档 §5.8，追加在既有 14 项之后，不改既有顺序） ---
    INSTANCE_LIMIT_REACHED = "instance_limit_reached"
    INSTANCE_CONFLICT = "instance_conflict"
    INSTANCE_NOT_READY = "instance_not_ready"
    INSTANCE_GONE = "instance_gone"
    INSTANCE_LEASE_HELD = "instance_lease_held"
    CDP_POLICY_DENIED = "cdp_policy_denied"
    CDP_UNAUTHORIZED = "cdp_unauthorized"

    @property
    def http_status(self) -> int:
        """返回该错误码对应的 HTTP 状态码（同时也是信封 code 的数字别名）。"""
        return ERR_CODE_HTTP_STATUS[self]


#: err_code -> HTTP 状态码（5.1 节错误码表）
ERR_CODE_HTTP_STATUS: Final[dict[ErrCode, int]] = {
    ErrCode.UNAUTHORIZED: 401,
    ErrCode.FORBIDDEN_SCOPE: 403,
    ErrCode.RATE_LIMITED: 429,
    ErrCode.QUEUE_FULL: 429,
    ErrCode.INVALID_SPEC: 422,
    ErrCode.INVALID_TARGET_URL: 422,
    ErrCode.DEVICE_POOL_EMPTY: 409,
    ErrCode.PROXY_UNREACHABLE: 409,
    ErrCode.BROWSER_LAUNCH_FAILED: 502,
    ErrCode.VISION_BUDGET_EXCEEDED: 409,
    ErrCode.TASK_TIMEOUT: 504,
    ErrCode.CANCELLED: 409,
    ErrCode.NOT_FOUND: 404,
    ErrCode.INTERNAL_ERROR: 500,
    # 实例 / CDP（需求文档 §5.8 的表；cdp_policy_denied 在 CDP error 帧里返回，
    # HTTP 侧保留 200 以便信封 code 与需求文档一致）
    ErrCode.INSTANCE_LIMIT_REACHED: 429,
    ErrCode.INSTANCE_CONFLICT: 409,
    ErrCode.INSTANCE_NOT_READY: 409,
    ErrCode.INSTANCE_GONE: 410,
    ErrCode.INSTANCE_LEASE_HELD: 409,
    ErrCode.CDP_POLICY_DENIED: 200,
    ErrCode.CDP_UNAUTHORIZED: 401,
}

#: 默认可重试的错误码（调用方可用 TaskError.retriable 覆盖）
RETRIABLE_ERR_CODES: Final[frozenset[ErrCode]] = frozenset(
    {
        ErrCode.RATE_LIMITED,
        ErrCode.QUEUE_FULL,
        ErrCode.PROXY_UNREACHABLE,
        ErrCode.BROWSER_LAUNCH_FAILED,
        ErrCode.INTERNAL_ERROR,
        # 实例：配额满 / 未就绪 / 租约被占都可原样重试（§5.8 的 retriable=true）
        ErrCode.INSTANCE_LIMIT_REACHED,
        ErrCode.INSTANCE_NOT_READY,
        ErrCode.INSTANCE_LEASE_HELD,
    }
)

#: pydantic 常见校验错误类型 -> 给 AI 的中文修正提示
_FIELD_ERROR_HINTS: Final[dict[str, str]] = {
    "missing": "该字段必填",
    "extra_forbidden": "该字段不被支持，请删除",
    "greater_than_equal": "取值低于允许下限",
    "less_than_equal": "取值超出允许上限",
    "greater_than": "取值必须大于下限",
    "less_than": "取值必须小于上限",
    "string_too_short": "字符串长度不足",
    "string_too_long": "字符串长度超限",
    "string_pattern_mismatch": "字符串格式不合法",
    "enum": "枚举取值不合法",
    "bool_type": "必须是布尔值",
    "int_type": "必须是整数",
    "float_type": "必须是数字",
    "string_type": "必须是字符串",
    "list_type": "必须是数组",
    "dict_type": "必须是对象",
    "value_error": "取值不合法",
}


def http_status_for(code: ErrCode) -> int:
    """返回错误码对应的 HTTP 状态码。"""
    return code.http_status


class FieldError(BaseModel):
    """字段级校验错误（对应 5.1 节 data.fields[] 的一项）。"""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="字段路径，例如 visits.task_count")
    message: str = Field(description="错误原因（来自校验器）")
    hint: str | None = Field(default=None, description="给调用方的修正提示")


class TaskError(BaseModel):
    """任务/请求错误对象：可序列化为统一响应信封的错误片段。"""

    model_config = ConfigDict(extra="forbid")

    code: ErrCode = Field(description="稳定错误码")
    message: str = Field(description="人类可读的错误信息")
    hint: str | None = Field(default=None, description="建议的下一步动作")
    retriable: bool = Field(default=False, description="调用方是否可原样重试")
    fields: list[FieldError] = Field(
        default_factory=list, description="字段级错误列表（invalid_spec 使用）"
    )

    @property
    def http_status(self) -> int:
        """返回该错误对应的 HTTP 状态码。"""
        return self.code.http_status

    def to_data(self) -> dict[str, Any]:
        """返回信封 data 片段：hint / retriable / fields。"""
        return {
            "hint": self.hint,
            "retriable": self.retriable,
            "fields": [item.model_dump(exclude_none=True) for item in self.fields],
        }

    def to_envelope(
        self,
        request_id: str | None = None,
        *,
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """返回统一响应信封的错误片段（5.1 节）。

        参数：
            request_id：服务层生成的请求追踪 ID，原样回显。
            data：额外错误上下文（例如已脱敏的 proxy），会合并进 data。
        """
        payload = self.to_data()
        if data:
            payload.update(dict(data))
        return {
            "code": self.http_status,
            "message": self.message,
            "err_code": self.code.value,
            "data": payload,
            "request_id": request_id,
        }

    @classmethod
    def from_code(
        cls,
        code: ErrCode,
        message: str,
        *,
        hint: str | None = None,
        retriable: bool | None = None,
        fields: list[FieldError] | None = None,
    ) -> TaskError:
        """按错误码构造 TaskError；retriable 缺省时使用 RETRIABLE_ERR_CODES。"""
        if retriable is None:
            retriable = code in RETRIABLE_ERR_CODES
        return cls(
            code=code,
            message=message,
            hint=hint,
            retriable=retriable,
            fields=list(fields or []),
        )

    @classmethod
    def from_validation_error(
        cls, exc: ValidationError, *, message: str = "任务参数校验失败"
    ) -> TaskError:
        """把 pydantic 校验错误转成 invalid_spec，并保留每个字段的路径。"""
        fields: list[FieldError] = []
        for item in exc.errors():
            location = item.get("loc") or ()
            field = ".".join(
                str(part) for part in location if part != "__root__"
            ) or "$"
            error_type = str(item.get("type") or "")
            fields.append(
                FieldError(
                    field=field,
                    message=str(item.get("msg") or "参数不合法"),
                    hint=_FIELD_ERROR_HINTS.get(error_type),
                )
            )
        return cls(
            code=ErrCode.INVALID_SPEC,
            message=message,
            hint="请按 data.fields[] 修正对应字段后重试",
            retriable=False,
            fields=fields,
        )
