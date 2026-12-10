"""短信验证码（接码平台）相关的共享数据模型。

本模块定义 SMS 验证码申请请求 / 结果，以及坐标回填接口（SmsActionPoints）。所有模型均为
不可变值对象 (@dataclass(frozen=True))，并对外部输入（如 rule.metadata）保持防御式解析，
任何缺失/非法值都降级为默认值，绝不抛异常。

当前仅作为接口契约与 stub 使用，尚未接入真实接码平台。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SmsCodeRequest:
    """向接码平台申请验证码的请求参数。"""

    project: str = ""
    domain: str = ""
    phone_hint: str = ""
    scene: str = ""
    timeout_seconds: int = 120


@dataclass(frozen=True)
class SmsCodeResult:
    """接码平台返回的验证码结果。"""

    success: bool = False
    phone_number: str = ""
    code: str = ""
    message: str = ""
    provider_order_id: str = ""
    error: str | None = None

    @classmethod
    def ok(
        cls,
        *,
        phone_number: str,
        code: str,
        provider_order_id: str,
        message: str = "",
    ) -> SmsCodeResult:
        """构建成功结果。"""
        return cls(
            success=True,
            phone_number=phone_number,
            code=code,
            message=message,
            provider_order_id=provider_order_id,
            error=None,
        )

    @classmethod
    def failed(
        cls,
        *,
        error: str,
        message: str = "",
        provider_order_id: str = "",
    ) -> SmsCodeResult:
        """构建失败结果（success=False）。"""
        return cls(
            success=False,
            phone_number="",
            code="",
            message=message,
            provider_order_id=provider_order_id,
            error=error,
        )


def _parse_point(value: Any) -> tuple[int, int] | None:
    """把任意输入安全解析为 (x, y) 整数坐标元组；非法/缺失返回 None，永不抛异常。"""
    if not isinstance(value, (list, tuple)):
        return None
    if len(value) != 2:
        return None
    try:
        x = int(value[0])
        y = int(value[1])
    except (TypeError, ValueError):
        return None
    return (x, y)


@dataclass(frozen=True)
class SmsActionPoints:
    """短信验证码流程中四个坐标回填接口。

    为未来接入真实站点保持坐标配置的稳定契约。任何坐标缺失/非法时降级为 None。
    """

    phone_input_point: tuple[int, int] | None = None
    send_code_button_point: tuple[int, int] | None = None
    sms_code_input_point: tuple[int, int] | None = None
    confirm_button_point: tuple[int, int] | None = None

    @classmethod
    def from_metadata(cls, metadata: dict[str, Any] | None) -> SmsActionPoints:
        """从 rule.metadata 中解析坐标配置；任何缺失/非法值都降级为 None，永不抛异常。

        读取 metadata["sms_action_points"] 嵌套字典，其中每个坐标为 [x, y] 列表/元组。
        """
        if not isinstance(metadata, dict):
            return cls()
        points = metadata.get("sms_action_points")
        if not isinstance(points, dict):
            return cls()
        return cls(
            phone_input_point=_parse_point(points.get("phone_input_point")),
            send_code_button_point=_parse_point(points.get("send_code_button_point")),
            sms_code_input_point=_parse_point(points.get("sms_code_input_point")),
            confirm_button_point=_parse_point(points.get("confirm_button_point")),
        )
