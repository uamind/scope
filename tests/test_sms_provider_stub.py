"""接码平台 stub 与 sms_required_handler 的单元测试。

覆盖计划要求的三类场景（not_configured / timeout / success），以及 provider 层、
坐标解析、处理器绝不抛异常等边界。

异步测试遵循本仓库既有约定：同步测试函数内用 asyncio.run(...) 驱动协程
（项目未引入 pytest-asyncio）。处理器通过 context.extra["sms_provider"] 注入 stub。
"""

import asyncio

import pytest

from libs.automation_models import (
    AutomationHandlerContext,
    AutomationRule,
)
from libs.sms_models import SmsActionPoints, SmsCodeRequest, SmsCodeResult
from libs.sms_provider import (
    SmsNotConfiguredError,
    SmsProviderError,
    StubSmsProvider,
    get_default_sms_provider,
)
from handlers.handler import sms_required_process as process


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _rule(*, metadata: dict | None = None) -> AutomationRule:
    return AutomationRule(
        name="sms_rule",
        requires_sms=True,
        metadata=metadata
        or {
            "sms_action_points": {
                "phone_input_point": [10, 20],
                "send_code_button_point": [30, 40],
                "sms_code_input_point": [50, 60],
                "confirm_button_point": [70, 80],
            }
        },
    )


def _context(provider, *, metadata: dict | None = None) -> AutomationHandlerContext:
    return AutomationHandlerContext(
        rule=_rule(metadata=metadata),
        extra={"sms_provider": provider},
    )


# --------------------------------------------------------------------------- #
# provider 层：not_configured
# --------------------------------------------------------------------------- #


def test_provider_not_configured_raises():
    provider = StubSmsProvider(configured=False)
    with pytest.raises(SmsNotConfiguredError):
        asyncio.run(provider.request_number(SmsCodeRequest(project="p")))


def test_default_provider_is_not_configured():
    provider = get_default_sms_provider()
    assert isinstance(provider, StubSmsProvider)
    with pytest.raises(SmsNotConfiguredError):
        asyncio.run(provider.request_number(SmsCodeRequest()))


def test_handler_not_configured_returns_failed_no_ai():
    provider = StubSmsProvider(configured=False)
    result = asyncio.run(process(_context(provider)))
    assert result.handled is False
    assert result.need_ai_fallback is False
    assert result.error == "not_configured"


# --------------------------------------------------------------------------- #
# provider 层 + handler：timeout
# --------------------------------------------------------------------------- #


def test_provider_timeout_returns_failed_result():
    provider = StubSmsProvider(configured=True, simulate_timeout=True)
    order_id = asyncio.run(provider.request_number(SmsCodeRequest()))
    assert isinstance(order_id, str) and order_id
    result = asyncio.run(provider.wait_code(order_id, 30))
    assert result.success is False
    assert result.error == "sms_timeout"


def test_handler_timeout_returns_failed_no_ai():
    provider = StubSmsProvider(configured=True, simulate_timeout=True)
    result = asyncio.run(process(_context(provider)))
    assert result.handled is False
    assert result.need_ai_fallback is False
    assert result.error == "sms_timeout"


# --------------------------------------------------------------------------- #
# provider 层 + handler：success
# --------------------------------------------------------------------------- #


def test_provider_success_returns_canned_values():
    provider = StubSmsProvider(
        configured=True, canned_phone="13912345678", canned_code="654321"
    )
    order_id = asyncio.run(provider.request_number(SmsCodeRequest(project="p")))
    assert isinstance(order_id, str) and order_id.startswith("stub-")
    result = asyncio.run(provider.wait_code(order_id, 60))
    assert result.success is True
    assert result.phone_number == "13912345678"
    assert result.code == "654321"
    assert result.provider_order_id == order_id


def test_handler_success_returns_ok():
    provider = StubSmsProvider(configured=True)
    result = asyncio.run(process(_context(provider)))
    assert result.handled is True
    assert result.need_ai_fallback is False
    assert result.error is None
    assert "短信验证完成" in result.detail


# --------------------------------------------------------------------------- #
# release_number 无操作不抛异常
# --------------------------------------------------------------------------- #


def test_release_number_is_noop():
    provider = StubSmsProvider(configured=True)
    # 不抛异常即通过
    assert asyncio.run(provider.release_number("stub-deadbeef")) is None


# --------------------------------------------------------------------------- #
# SmsActionPoints.from_metadata 解析与降级
# --------------------------------------------------------------------------- #


def test_action_points_parses_valid_and_degrades_bad():
    metadata = {
        "sms_action_points": {
            "phone_input_point": [10, 20],
            "send_code_button_point": "bad",
        }
    }
    points = SmsActionPoints.from_metadata(metadata)
    assert points.phone_input_point == (10, 20)
    assert points.send_code_button_point is None
    assert points.sms_code_input_point is None
    assert points.confirm_button_point is None


def test_action_points_handles_none_and_non_dict():
    assert SmsActionPoints.from_metadata(None) == SmsActionPoints()
    assert SmsActionPoints.from_metadata({}) == SmsActionPoints()
    assert (
        SmsActionPoints.from_metadata({"sms_action_points": "nope"})
        == SmsActionPoints()
    )


def test_action_points_rejects_wrong_length_and_nonint():
    metadata = {
        "sms_action_points": {
            "phone_input_point": [1, 2, 3],
            "send_code_button_point": ["x", "y"],
            "sms_code_input_point": [1.5, 2.5],
            "confirm_button_point": (100, 200),
        }
    }
    points = SmsActionPoints.from_metadata(metadata)
    assert points.phone_input_point is None
    assert points.send_code_button_point is None
    assert points.sms_code_input_point == (1, 2)  # float -> int 截断
    assert points.confirm_button_point == (100, 200)


# --------------------------------------------------------------------------- #
# 处理器绝不抛异常
# --------------------------------------------------------------------------- #


def test_handler_never_raises_on_provider_error():
    class _BoomProvider(StubSmsProvider):
        async def request_number(self, request):
            raise RuntimeError("boom")

    provider = _BoomProvider(configured=True)
    result = asyncio.run(process(_context(provider)))
    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "sms_handler_error"


def test_handler_provider_error_returns_failed_no_ai():
    """request_number 抛 SmsProviderError（非未配置）-> failed(sms_provider_error)，不回退 AI。"""

    class _ProviderErrProvider(StubSmsProvider):
        async def request_number(self, request):
            raise SmsProviderError("平台繁忙")

    provider = _ProviderErrProvider(configured=True)
    result = asyncio.run(process(_context(provider)))
    assert result.handled is False
    assert result.need_ai_fallback is False
    assert result.error == "sms_provider_error"
    assert "平台繁忙" in (result.detail or "")


def test_handler_releases_number_on_success_and_timeout():
    """成功与超时路径都应调用 release_number，避免号码泄漏。"""

    class _SpyProvider(StubSmsProvider):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.released: list[str] = []

        async def release_number(self, order_id):
            self.released.append(order_id)

    ok_provider = _SpyProvider(configured=True)
    asyncio.run(process(_context(ok_provider)))
    assert len(ok_provider.released) == 1

    timeout_provider = _SpyProvider(configured=True, simulate_timeout=True)
    asyncio.run(process(_context(timeout_provider)))
    assert len(timeout_provider.released) == 1


def test_handler_release_failure_does_not_flip_decision():
    """release_number 自身抛异常时，成功/超时决策不应被翻转为 AI 回退。"""

    class _BadReleaseProvider(StubSmsProvider):
        async def release_number(self, order_id):
            raise RuntimeError("release boom")

    # 成功路径：release 失败不影响 ok
    ok_provider = _BadReleaseProvider(configured=True)
    ok_result = asyncio.run(process(_context(ok_provider)))
    assert ok_result.handled is True
    assert ok_result.need_ai_fallback is False
    assert ok_result.error is None

    # 超时路径：release 失败不影响 failed(no AI)
    timeout_provider = _BadReleaseProvider(configured=True, simulate_timeout=True)
    timeout_result = asyncio.run(process(_context(timeout_provider)))
    assert timeout_result.handled is False
    assert timeout_result.need_ai_fallback is False
    assert timeout_result.error == "sms_timeout"


# --------------------------------------------------------------------------- #
# SmsCodeResult 工厂方法
# --------------------------------------------------------------------------- #


def test_sms_code_result_factories():
    ok = SmsCodeResult.ok(
        phone_number="13800000000", code="111111", provider_order_id="o1"
    )
    assert ok.success is True
    assert ok.error is None
    assert ok.code == "111111"

    failed = SmsCodeResult.failed(error="sms_timeout", provider_order_id="o2")
    assert failed.success is False
    assert failed.error == "sms_timeout"
    assert failed.code == ""
