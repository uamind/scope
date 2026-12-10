"""电商站点处理器（占位实现）。

针对电商（ecommerce / 电商）类页面的专用处理器。当前为骨架占位实现，尚未接入
真实站点逻辑，统一回退到传统 AI 流程。
"""

from __future__ import annotations

from libs.automation_models import AutomationHandlerContext, AutomationHandlerResult
from libs.logtools import logger


async def process(context: AutomationHandlerContext) -> AutomationHandlerResult:
    """电商处理器占位实现，回退 AI 流程。"""
    rule_name = context.rule.name if context.rule is not None else "<unknown>"
    logger.info(
        f"ecommerce_handler 处理规则 {rule_name!r}（电商占位实现，回退 AI 流程）。"
    )
    return AutomationHandlerResult.fallback(
        detail="ecommerce_handler 电商占位实现，回退 AI 流程"
    )
