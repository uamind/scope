"""接码平台（短信验证码）提供方抽象接口与 stub 实现。

本模块定义 SmsProvider 抽象基类，真实接码平台应实现该接口；当前仅提供 StubSmsProvider
作为骨架占位，便于在无真实平台时跑通流程与测试。生产默认通过 get_default_sms_provider()
返回一个「未配置」的 stub，保证安全降级（未配置即拒绝申请号码，而非崩溃）。

当前不包含任何真实平台集成、登录、余额/风控逻辑。
"""

from __future__ import annotations

import abc
from uuid import uuid4

from libs.logtools import logger
from libs.sms_models import SmsCodeRequest, SmsCodeResult


class SmsProviderError(Exception):
    """接码平台相关错误基类。"""


class SmsNotConfiguredError(SmsProviderError):
    """接码平台未配置时抛出（无凭据 / 未启用）。"""


class SmsProvider(abc.ABC):
    """接码平台抽象接口。真实平台实现该接口；当前仅提供 stub。"""

    @abc.abstractmethod
    async def request_number(self, request: SmsCodeRequest) -> str:
        """申请一个手机号，返回 provider 订单号 order_id。"""
        raise NotImplementedError

    @abc.abstractmethod
    async def wait_code(self, order_id: str, timeout_seconds: int) -> SmsCodeResult:
        """轮询等待验证码，返回结果。"""
        raise NotImplementedError

    @abc.abstractmethod
    async def release_number(self, order_id: str) -> None:
        """释放/归还号码。"""
        raise NotImplementedError


class StubSmsProvider(SmsProvider):
    """接码平台 stub 实现，用于无真实平台时跑通流程与测试。

    - configured=False（默认）：request_number 抛 SmsNotConfiguredError，模拟生产未配置。
    - simulate_timeout=True：wait_code 返回超时失败结果。
    - 其余情况返回预置的 canned 手机号 / 验证码。
    """

    def __init__(
        self,
        *,
        configured: bool = False,
        canned_phone: str = "13800000000",
        canned_code: str = "123456",
        simulate_timeout: bool = False,
    ) -> None:
        self._configured = configured
        self._canned_phone = canned_phone
        self._canned_code = canned_code
        self._simulate_timeout = simulate_timeout

    async def request_number(self, request: SmsCodeRequest) -> str:
        """申请号码：未配置则抛 SmsNotConfiguredError，否则返回合成 order_id。"""
        if not self._configured:
            logger.warning(
                "StubSmsProvider 未配置，拒绝申请号码 project={!r} scene={!r}",
                request.project,
                request.scene,
            )
            raise SmsNotConfiguredError(
                "接码平台未配置（StubSmsProvider configured=False）"
            )
        order_id = f"stub-{uuid4().hex[:8]}"
        logger.info(
            "StubSmsProvider 申请号码成功 order_id={} project={!r}",
            order_id,
            request.project,
        )
        return order_id

    async def wait_code(self, order_id: str, timeout_seconds: int) -> SmsCodeResult:
        """等待验证码：simulate_timeout 时返回超时失败，否则返回成功的 canned 结果。"""
        if self._simulate_timeout:
            logger.warning(
                "StubSmsProvider 模拟接码超时 order_id={} timeout={}s",
                order_id,
                timeout_seconds,
            )
            return SmsCodeResult.failed(
                error="sms_timeout",
                message="模拟接码超时",
                provider_order_id=order_id,
            )
        logger.info("StubSmsProvider 接码成功 order_id={} code=***", order_id)
        return SmsCodeResult.ok(
            phone_number=self._canned_phone,
            code=self._canned_code,
            provider_order_id=order_id,
        )

    async def release_number(self, order_id: str) -> None:
        """释放号码（stub 无操作）。"""
        logger.info("StubSmsProvider 释放号码（无操作）order_id={}", order_id)


def get_default_sms_provider() -> SmsProvider:
    """返回默认接码平台 provider。

    生产默认返回未配置的 StubSmsProvider，保证安全降级：未配置时申请号码会抛
    SmsNotConfiguredError，由处理器捕获并终止（不回退 AI），而非崩溃。
    """
    return StubSmsProvider(configured=False)
