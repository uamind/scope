"""Action Rules v2 分发路由测试（计划书 10.2 节 test_action_rule_dispatch.py）。

覆盖：actions 优先、handler 兼容、双空回退、引擎/处理器异常隔离、规则缺失。
"""

from __future__ import annotations

import asyncio

from libs.automation_dispatcher import (
    dispatch_automation_handler,
    dispatch_automation_rule,
)
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    AutomationRule,
)


def _v2_rule(name="v2", **overrides):
    payload = {
        "name": name,
        "schema_version": 2,
        "match": {"domain_patterns": [r"fixture\.local$"]},
        "actions": [{"action": "click", "target": "#go"}],
        "metadata": {"author": "qa", "status": "active"},
    }
    payload.update(overrides)
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def test_actions_take_priority_over_handler(monkeypatch):
    calls: list[str] = []

    async def fake_engine(context):
        calls.append("engine")
        return AutomationHandlerResult.ok("engine-done")

    async def fake_handler(context):
        calls.append("handler")
        return AutomationHandlerResult.ok("handler-done")

    monkeypatch.setattr("libs.action_rule_engine.run_action_rule", fake_engine)
    rule = _v2_rule(module="handlers.fake", function="process")

    result = asyncio.run(
        dispatch_automation_rule(
            AutomationHandlerContext(rule=rule), handler_dispatcher=fake_handler
        )
    )

    assert result.detail == "engine-done"
    assert calls == ["engine"]


def test_handler_branch_stays_compatible():
    calls: list[AutomationRule] = []

    async def fake_handler(context):
        calls.append(context.rule)
        return AutomationHandlerResult.ok("handler-done")

    rule = AutomationRule(name="legacy", domain_patterns=["a.com"], module="m", function="f")

    result = asyncio.run(
        dispatch_automation_rule(
            AutomationHandlerContext(rule=rule), handler_dispatcher=fake_handler
        )
    )

    assert result.detail == "handler-done"
    assert calls == [rule]


def test_both_empty_falls_back_no_handler():
    rule = AutomationRule(name="empty", domain_patterns=["a.com"])

    result = asyncio.run(dispatch_automation_rule(AutomationHandlerContext(rule=rule)))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "no_handler"


def test_missing_rule_falls_back():
    result = asyncio.run(dispatch_automation_rule(AutomationHandlerContext()))

    assert result.error == "no_rule"
    assert result.need_ai_fallback is True


def test_engine_exception_is_isolated(monkeypatch):
    async def boom(context):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr("libs.action_rule_engine.run_action_rule", boom)
    rule = _v2_rule()

    result = asyncio.run(dispatch_automation_rule(AutomationHandlerContext(rule=rule)))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "engine_raised"
    assert "engine exploded" in result.detail


def test_handler_dispatcher_exception_is_isolated():
    async def boom(context):
        raise RuntimeError("handler exploded")

    rule = AutomationRule(name="legacy", domain_patterns=["a.com"], module="m", function="f")

    result = asyncio.run(
        dispatch_automation_rule(
            AutomationHandlerContext(rule=rule), handler_dispatcher=boom
        )
    )

    assert result.error == "handler_raised"
    assert result.need_ai_fallback is True


def test_default_handler_branch_reports_module_import_failure():
    rule = AutomationRule(
        name="legacy",
        domain_patterns=["a.com"],
        module="handlers.does_not_exist",
        function="process",
    )

    result = asyncio.run(dispatch_automation_rule(AutomationHandlerContext(rule=rule)))

    assert result.error == "module_import_failed"
    assert result.need_ai_fallback is True


def test_dispatch_automation_handler_unchanged_for_missing_module():
    rule = AutomationRule(name="legacy", domain_patterns=["a.com"])

    result = asyncio.run(dispatch_automation_handler(AutomationHandlerContext(rule=rule)))

    assert result.error == "no_handler_module"


def test_v2_rule_without_actions_uses_handler_branch():
    called: list[str] = []

    async def fake_handler(context):
        called.append(context.rule.name)
        return AutomationHandlerResult.fallback(error="manual")

    rule = AutomationRule(
        name="v2-handler",
        schema_version=2,
        match={"domain_patterns": ["a.com"]},
        module="m",
        function="f",
    )

    result = asyncio.run(
        dispatch_automation_rule(
            AutomationHandlerContext(rule=rule), handler_dispatcher=fake_handler
        )
    )

    assert result.error == "manual"
    assert called == ["v2-handler"]
