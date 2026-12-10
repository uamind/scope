"""v1 兼容回归（计划书 10.2 节 test_action_rule_compat.py）。

用仓库自带的 automation_rules/rules.json（只读）验证：
- 3 条 v1 规则零改动加载，匹配打分与历史口径一致；
- 规则仍走 handler 分支，不触发 v2 引擎；
- 旧签名（含 :has-text 与 frame dict）保持原样。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from libs.automation_dispatcher import dispatch_automation_rule
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    PageSignature,
)
from libs.automation_rule_loader import clear_rule_cache, load_rules
from libs.automation_rule_matcher import match_automation_rule, score_rule

RULES_PATH = Path("automation_rules/rules.json")


def _load():
    clear_rule_cache()
    rules = load_rules(RULES_PATH, create_if_missing=False)
    clear_rule_cache()
    return rules


def test_repo_rules_load_as_three_actionable_v1_rules():
    rules = _load()

    assert [rule.name for rule in rules] == [
        "ecommerce_example",
        "captcha_example",
        "通用三步",
    ]
    assert all(rule.is_v2 is False for rule in rules)
    assert all(rule.is_actionable for rule in rules)
    assert all(rule.has_handler for rule in rules)
    assert all(rule.has_actions is False for rule in rules)
    assert [rule.min_score for rule in rules] == [1, 1, 1]
    assert [rule.priority for rule in rules] == [10, 20, 50]


def test_repo_rules_keep_legacy_signatures_verbatim():
    rules = _load()
    captcha = next(rule for rule in rules if rule.name == "captcha_example")
    generic = next(rule for rule in rules if rule.name == "通用三步")

    assert captcha.dom_signatures == [".captcha-frame", "#verify-slider"]
    assert generic.dom_signatures == [
        {
            "frame_locator": "iframe",
            "element_locator": (
                "button.el-button.el-button--danger.el-button--medium.is-round"
                ":has-text('满')"
            ),
        },
        {
            "frame_locator": "iframe",
            "element_locator": (
                "button.el-button.el-button--danger.el-button--medium.is-round"
                ":has-text('不满')"
            ),
        },
    ]


def test_v1_scoring_matches_historical_formula():
    rules = _load()
    ecommerce = next(rule for rule in rules if rule.name == "ecommerce_example")
    signature = PageSignature(
        hostname="shop.example-shop.com",
        matched_selectors=[".cart-button", "#checkout"],
    )

    # 域名 60 + 两个签名各 10，与改造前口径一致
    assert score_rule(signature, ecommerce) == 80
    # 去掉 catch-all 的「通用三步」后，电商页命中电商规则
    assert match_automation_rule(signature, [ecommerce]) is ecommerce
    # 全量规则里「通用三步」domain=".*" 且 priority 更高，改造前就是它胜出
    assert match_automation_rule(signature, rules).name == "通用三步"


def test_v1_priority_semantics_are_preserved():
    rules = _load()
    signature = PageSignature(
        hostname="x.example-captcha.com",
        matched_selectors=[".captcha-frame", "#verify-slider"],
    )

    # 通用三步 domain=".*" 命中 60 + 2 个签名 20 = 80，但 priority=50 更高，
    # 改造前就是它胜出：v1 优先级的既有语义必须保持。
    assert score_rule(signature, rules[1]) == 80
    assert score_rule(signature, rules[2]) == 60
    assert match_automation_rule(signature, rules).name == "通用三步"


def test_v1_rule_dispatch_uses_handler_branch(monkeypatch):
    rules = _load()
    ecommerce = rules[0]
    calls: list[str] = []

    async def fake_handler(context):
        calls.append(context.rule.name)
        return AutomationHandlerResult.ok("legacy-handler")

    async def forbidden_engine(context):  # pragma: no cover - 不该被调用
        raise AssertionError("v1 规则不应进入 v2 引擎")

    monkeypatch.setattr("libs.action_rule_engine.run_action_rule", forbidden_engine)

    result = asyncio.run(
        dispatch_automation_rule(
            AutomationHandlerContext(rule=ecommerce),
            handler_dispatcher=fake_handler,
        )
    )

    assert result.detail == "legacy-handler"
    assert calls == ["ecommerce_example"]


def test_v1_rule_without_handler_module_still_falls_back():
    rule = next(iter(_load()))
    without_handler = type(rule)(
        name="no-handler",
        domain_patterns=["a.com"],
    )

    result = asyncio.run(
        dispatch_automation_rule(AutomationHandlerContext(rule=without_handler))
    )

    assert result.error == "no_handler"
