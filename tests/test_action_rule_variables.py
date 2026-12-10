"""Action Rules v2 变量作用域测试（计划书 10.1 节 test_action_rule_variables.py）。

覆盖内置变量（url/hostname/title/now/run_id）、环境变量前缀白名单、规则变量、
步骤产出、字面量转义、缺失变量与脱敏。
"""

from __future__ import annotations

import asyncio

import pytest
from test_action_rule_fakes import FakePage

from libs.action_rule_engine import (
    ActionRuleExecutor,
    VariableMissing,
    VariableScope,
    interpolate,
    redact_variables,
)
from libs.action_rule_models import SCHEMA_VERSION_V2
from libs.automation_models import AutomationHandlerContext, AutomationRule


def _rule(actions, *, variables=None, name="vars"):
    payload = {
        "name": name,
        "schema_version": SCHEMA_VERSION_V2,
        "match": {"domain_patterns": [r"fixture\.local$"], "dom_signatures": ["#x"]},
        "actions": actions,
        "variables": variables or {},
        "trace": "off",
        "metadata": {"author": "qa", "status": "active"},
    }
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def _page() -> FakePage:
    page = FakePage(url="https://fixture.local/form", title="表单页")
    page.add("input", id="field")
    return page


def _run(rule, page, extra=None):
    return asyncio.run(
        ActionRuleExecutor(
            rule,
            page,
            AutomationHandlerContext(page=page, rule=rule, extra=dict(extra or {})),
        ).run()
    )


# --------------------------------------------------------------------------- #
# VariableScope 基础语义
# --------------------------------------------------------------------------- #


def test_scope_set_resolve_and_stringify():
    scope = VariableScope()

    scope.set("name", "张三")
    scope.set("count", 3)
    scope.set("flag", True)

    assert scope.resolve("name") == "张三"
    assert scope.resolve("count") == "3"
    assert scope.resolve("flag") == "True"
    assert scope.resolve("missing") is None


def test_interpolate_multiple_and_functional_entry():
    scope = VariableScope({"a": "1", "b": "2"})

    assert scope.interpolate("x=${a},y=${b}") == "x=1,y=2"
    assert interpolate("${a}${a}", scope) == "11"
    assert scope.interpolate("no variables") == "no variables"


def test_interpolate_literal_escape():
    scope = VariableScope({"a": "1"})

    assert scope.interpolate("$${a}") == "${a}"
    assert scope.interpolate("$${unknown}") == "${unknown}"
    assert scope.interpolate("${a}") == "1"


def test_interpolate_missing_variable_raises():
    scope = VariableScope()

    with pytest.raises(VariableMissing) as excinfo:
        scope.interpolate("${nope}")

    assert excinfo.value.name == "nope"


def test_env_prefix_is_whitelisted(monkeypatch):
    monkeypatch.setenv("KUNKUN_RULE_ACCOUNT", "acct-9")
    monkeypatch.setenv("PATH", "/usr/bin")
    scope = VariableScope()

    assert scope.resolve("env.KUNKUN_RULE_ACCOUNT") == "acct-9"
    assert scope.resolve("env.PATH") is None
    assert scope.resolve("env.KUNKUN_RULE_UNSET_XYZ") is None
    assert scope.resolve("KUNKUN_RULE_ACCOUNT") is None


def test_redact_variables_masks_sensitive_keys():
    payload = {
        "phone": "13800000000",
        "mobile_number": "139",
        "sms_code": "1234",
        "token": "t",
        "password": "p",
        "secret": "s",
        "cookie": "c",
        "hostname": "fixture.local",
        "count": 3,
    }

    redacted = redact_variables(payload)

    for key in (
        "phone",
        "mobile_number",
        "sms_code",
        "token",
        "password",
        "secret",
        "cookie",
    ):
        assert redacted[key] == "***"
    assert redacted["hostname"] == "fixture.local"
    assert redacted["count"] == 3
    assert VariableScope(payload).snapshot()["phone"] == "***"


# --------------------------------------------------------------------------- #
# 引擎侧：内置变量 / 规则变量 / 环境变量 / 步骤产出
# --------------------------------------------------------------------------- #


def test_builtin_variables_are_available():
    page = _page()
    rule = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "${hostname}|${title}|${url}",
            }
        ]
    )

    result = _run(rule, page)

    assert result.handled is True
    assert page.find_by_id("field").value == (
        "fixture.local|表单页|https://fixture.local/form"
    )


def test_rule_variables_are_interpolated_in_order():
    page = _page()
    rule = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "${greeting}",
            }
        ],
        variables={"greeting": "${title}-欢迎"},
    )

    assert _run(rule, page).handled is True
    assert page.find_by_id("field").value == "表单页-欢迎"


def test_run_id_and_now_are_injected():
    page = _page()
    rule = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "${run_id},${now}",
            }
        ]
    )

    assert _run(rule, page, extra={"run_id": "run-abc"}).handled is True
    value = page.find_by_id("field").value
    run_id, stamp = value.split(",")
    assert run_id == "run-abc"
    assert "T" in stamp


def test_env_variable_only_when_prefix_allowed(monkeypatch):
    monkeypatch.setenv("KUNKUN_RULE_ACCOUNT", "acct-9")
    page = _page()
    allowed = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "${env.KUNKUN_RULE_ACCOUNT}",
            }
        ]
    )
    blocked = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "${env.PATH}",
            }
        ]
    )

    assert _run(allowed, page).handled is True
    assert page.find_by_id("field").value == "acct-9"

    blocked_result = _run(blocked, page)
    assert blocked_result.error == "variable_missing"
    assert "PATH" in blocked_result.detail


def test_literal_escape_in_step_value():
    page = _page()
    rule = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "$${literal}",
            }
        ]
    )

    assert _run(rule, page).handled is True
    assert page.find_by_id("field").value == "${literal}"


def test_extract_output_is_reusable():
    page = _page()
    page.add("span", id="price", text="￥199")
    rule = _rule(
        [
            {"action": "extract", "target": {"locator": "#price"}, "save_as": "price"},
            {
                "action": "fill",
                "target": {"locator": "#field"},
                "value": "价格=${price}",
            },
        ]
    )

    assert _run(rule, page).handled is True
    assert page.find_by_id("field").value == "价格=￥199"


def test_rule_variable_with_undefined_reference_fails():
    page = _page()
    rule = _rule(
        [{"action": "wait_ms", "ms": 1}],
        variables={"bad": "${undefined_name}"},
    )

    result = _run(rule, page)

    assert result.error == "variable_missing"
    assert "undefined_name" in result.detail
