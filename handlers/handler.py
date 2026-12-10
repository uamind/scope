"""外置热更新处理器。

PyInstaller 打包后此文件位于发行目录 handlers/handler.py，可热替换。
每个规则对应一个函数，命名规则：{规则标识}_process。

分发器通过 module="handler" + function="{name}_process" 调用此文件中的函数。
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

# --------------------------------------------------------------------------- #
# ecommerce
# --------------------------------------------------------------------------- #


async def ecommerce_process(
    context: AutomationHandlerContext,
) -> AutomationHandlerResult:
    """电商处理器占位实现，回退 AI 流程。"""
    rule_name = context.rule.name if context.rule is not None else "<unknown>"
    logger.info(f"ecommerce_process 处理规则 {rule_name!r}（占位实现，回退 AI 流程）。")
    return AutomationHandlerResult.fallback(
        detail="ecommerce_process 占位实现，回退 AI 流程"
    )


# --------------------------------------------------------------------------- #
# captcha
# --------------------------------------------------------------------------- #


async def captcha_process(context: AutomationHandlerContext) -> AutomationHandlerResult:
    """验证码处理器占位实现，回退 AI 流程。"""
    rule_name = context.rule.name if context.rule is not None else "<unknown>"
    logger.info(f"captcha_process 处理规则 {rule_name!r}（占位实现，回退 AI 流程）。")
    return AutomationHandlerResult.fallback(
        detail="captcha_process 占位实现，回退 AI 流程"
    )


# --------------------------------------------------------------------------- #
# sms_required
# --------------------------------------------------------------------------- #


def _resolve_provider(context: AutomationHandlerContext) -> SmsProvider:
    injected = context.extra.get("sms_provider") if context.extra else None
    if isinstance(injected, SmsProvider):
        return injected
    return get_default_sms_provider()


def _build_sms_request(context: AutomationHandlerContext) -> SmsCodeRequest:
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
    if not order_id:
        return
    try:
        await provider.release_number(order_id)
    except Exception:  # noqa: BLE001
        logger.warning("释放接码号码失败 order_id={}", order_id)


async def sms_required_process(
    context: AutomationHandlerContext,
) -> AutomationHandlerResult:
    """短信验证码处理器。"""
    rule = context.rule
    rule_name = rule.name if rule is not None else "<unknown>"
    order_id = ""
    provider: SmsProvider | None = None
    try:
        provider = _resolve_provider(context)
        request = _build_sms_request(context)
        points = SmsActionPoints.from_metadata(
            rule.metadata if rule is not None else None
        )
        try:
            order_id = await provider.request_number(request)
        except SmsNotConfiguredError:
            logger.warning("接码平台未配置，规则 {!r} 无法完成短信验证", rule_name)
            return AutomationHandlerResult.failed(
                error="not_configured", detail="接码平台未配置"
            )
        except SmsProviderError as exc:
            logger.warning("接码平台错误，规则 {!r} 申请号码失败：{}", rule_name, exc)
            return AutomationHandlerResult.failed(
                error="sms_provider_error", detail=str(exc)
            )
        logger.info(
            "接码流程（伪代码）：order_id={} 填号坐标={} 发码坐标={}",
            order_id,
            points.phone_input_point,
            points.send_code_button_point,
        )
        result = await provider.wait_code(order_id, request.timeout_seconds)
        if not result.success:
            await _safe_release(provider, order_id)
            order_id = ""
            logger.warning("接码超时/失败 规则 {!r} error={}", rule_name, result.error)
            return AutomationHandlerResult.failed(
                error=result.error or "sms_timeout", detail=result.message
            )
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
    except Exception as exc:  # noqa: BLE001
        logger.exception("sms_required_process 处理规则 {!r} 出现意外异常", rule_name)
        if provider is not None and order_id:
            await _safe_release(provider, order_id)
        return AutomationHandlerResult.fallback(
            error="sms_handler_error", detail=str(exc)
        )


# --------------------------------------------------------------------------- #
# orrt3ftk
# --------------------------------------------------------------------------- #


async def tree_process(
    context: AutomationHandlerContext,
) -> AutomationHandlerResult:
    """通用三步问答 站点：iframe 内依次点击「满」「是」「能」。"""
    page = context.page
    if page is None:
        return AutomationHandlerResult.fallback(error="no_page")
    try:
        frame = page.locator("iframe").content_frame
        await frame.get_by_role("button", name="满", exact=True).click()
        await frame.get_by_role("button", name="是").click()
        await frame.get_by_role("button", name="能", exact=True).click()
        logger.info("orrt3ftk_process: 三步点击完成")
        return AutomationHandlerResult.ok(detail="iframe 三步点击完成")
    except Exception as exc:  # noqa: BLE001
        logger.warning("orrt3ftk_process 失败，回退 AI 流程 error={}", exc)
        return AutomationHandlerResult.fallback(error="click_failed", detail=str(exc))

    # await (
    #     page.locator("iframe")
    #     .content_frame.get_by_role("button", name="满", exact=True)
    #     .click()
    # )
    # await page.locator("iframe").content_frame.get_by_role("button", name="是").click()
    # await (
    #     page.locator("iframe")
    #     .content_frame.get_by_role("button", name="能", exact=True)
    #     .click()
    # )
