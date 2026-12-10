"""短信验证码（接码平台）处理器（骨架占位实现）。

针对需要短信验证码的页面（rule.requires_sms=True）的专用处理器。实现
「申请号码 -> 等待验证码 -> 填号/发码 -> 填码/确认」的伪代码流程：当前坐标填回
与点击为伪代码（仅日志），真实接码平台尚未接入。

处理器契约：绝不抛异常（与分发器约定一致）。决策表：
- 未配置接码平台         -> failed(error="not_configured")   终止，不回退 AI
- 接码超时/失败          -> failed(error=result.error)        终止，不回退 AI
- 成功                   -> ok(...)                           已处理
- 意外异常               -> fallback(error="sms_handler_error") 交回 AI 流程

为便于测试，可通过 context.extra["sms_provider"] 注入自定义 SmsProvider 实例覆盖默认 stub。
注意：任何日志均不输出真实验证码值（脱敏为 ***）。
"""

from __future__ import annotations

from libs.automation_models import AutomationHandlerContext, AutomationHandlerResult
from libs.logtools import logger
from libs.sms_models import SmsActionPoints, SmsCodeRequest
from libs.sms_provider import (
    SmsNotConfiguredError,
    SmsProvider,
    SmsProviderError,
    get_default_sms_provider,
)


def _resolve_provider(context: AutomationHandlerContext) -> SmsProvider:
    """解析使用的 provider：优先 context.extra 注入，否则默认 stub。"""
    injected = context.extra.get("sms_provider") if context.extra else None
    if isinstance(injected, SmsProvider):
        return injected
    return get_default_sms_provider()


def _build_request(context: AutomationHandlerContext) -> SmsCodeRequest:
    """从上下文构建 SmsCodeRequest，坏数据安全降级，绝不抛异常。"""
    rule = context.rule
    metadata = rule.metadata if rule is not None else {}
    sms_cfg = metadata.get("sms") if isinstance(metadata, dict) else None
    sms_cfg = sms_cfg if isinstance(sms_cfg, dict) else {}

    domain = ""
    if context.signature is not None:
        domain = context.signature.hostname or ""

    timeout_seconds = 120
    try:
        timeout_seconds = int(sms_cfg.get("timeout_seconds", 120))
    except (TypeError, ValueError):
        timeout_seconds = 120

    return SmsCodeRequest(
        project=str(sms_cfg.get("project", "")),
        domain=domain,
        phone_hint=str(sms_cfg.get("phone_hint", "")),
        scene=str(sms_cfg.get("scene", "")),
        timeout_seconds=timeout_seconds,
    )


async def _safe_release(provider: SmsProvider, order_id: str) -> None:
    """尽力释放号码：release 自身异常被吞掉并记录，避免影响处理器决策。"""
    if not order_id:
        return
    try:
        await provider.release_number(order_id)
    except Exception:  # noqa: BLE001 — 释放失败不应影响处理器返回的决策
        logger.warning("释放接码号码失败 order_id={}", order_id)


async def process(context: AutomationHandlerContext) -> AutomationHandlerResult:
    """短信验证码处理器：实现 request->wait->fill->submit 伪代码流程，绝不抛异常。"""
    rule = context.rule
    rule_name = rule.name if rule is not None else "<unknown>"
    order_id = ""
    provider: SmsProvider | None = None
    try:
        provider = _resolve_provider(context)
        request = _build_request(context)
        points = SmsActionPoints.from_metadata(
            rule.metadata if rule is not None else None
        )

        # 1) 申请号码
        try:
            order_id = await provider.request_number(request)
        except SmsNotConfiguredError:
            logger.warning(
                "接码平台未配置，规则 {!r} 无法完成短信验证，终止且不回退 AI", rule_name
            )
            return AutomationHandlerResult.failed(
                error="not_configured", detail="接码平台未配置"
            )
        except SmsProviderError as exc:
            logger.warning("接码平台错误，规则 {!r} 申请号码失败：{}", rule_name, exc)
            return AutomationHandlerResult.failed(
                error="sms_provider_error", detail=str(exc)
            )

        # 2) 填手机号 + 点击发送验证码（伪代码：仅日志，坐标回填留待真实集成）
        logger.info(
            "接码流程（伪代码）：order_id={} 填号坐标={} 发码坐标={}",
            order_id,
            points.phone_input_point,
            points.send_code_button_point,
        )

        # 3) 等待验证码
        result = await provider.wait_code(order_id, request.timeout_seconds)
        if not result.success:
            await _safe_release(provider, order_id)
            order_id = ""
            logger.warning("接码超时/失败 规则 {!r} error={}", rule_name, result.error)
            return AutomationHandlerResult.failed(
                error=result.error or "sms_timeout", detail=result.message
            )

        # 4) 填验证码 + 点击确认（伪代码：仅日志，验证码值脱敏）
        logger.info(
            "接码成功（伪代码）：填码坐标={} 确认坐标={} code=***",
            points.sms_code_input_point,
            points.confirm_button_point,
        )
        await _safe_release(provider, order_id)
        completed_order_id = order_id
        order_id = ""
        return AutomationHandlerResult.ok(
            detail=f"短信验证完成 order_id={completed_order_id}"
        )
    except Exception as exc:  # noqa: BLE001 — 处理器必须绝不抛异常（与分发器契约一致）
        logger.exception("sms_required_handler 处理规则 {!r} 出现意外异常", rule_name)
        # 意外异常路径同样尽力释放已申请的号码，避免号码泄漏。
        if provider is not None and order_id:
            await _safe_release(provider, order_id)
        return AutomationHandlerResult.fallback(
            error="sms_handler_error", detail=str(exc)
        )
