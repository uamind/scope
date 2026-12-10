"""Action Rules v2 模型层测试（计划书 10.1 节 test_action_rule_models.py）。

覆盖：v1/v2 解析、默认值、非法类型、冻结不可变、嵌套截断、序列化往返、
AutomationRule 的 v1 归一化与能力开关。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from libs.action_rule_models import (
    ACTION_CLICK,
    ACTION_IF,
    DEFAULT_MIN_SCORE_V1,
    DEFAULT_MIN_SCORE_V2,
    DEFAULT_SMS_SAVE_AS,
    LIMIT_DEFAULTS,
    MAX_STEP_DEPTH,
    SCHEMA_VERSION_V1,
    SCHEMA_VERSION_V2,
    STEP_STATUS_OK,
    ActionCondition,
    ActionFrame,
    ActionStep,
    ActionTarget,
    RuleLimits,
    RuleMatch,
    StepResult,
    as_bool,
    as_int,
    parse_int,
    signature_key,
)
from libs.automation_models import AutomationRule

# --------------------------------------------------------------------------- #
# AutomationRule：v1 解析与归一化
# --------------------------------------------------------------------------- #


def test_v1_rule_parses_with_defaults_and_min_score_one():
    rule = AutomationRule.from_dict(
        {
            "name": "legacy",
            "domain_patterns": ["example\\.com$"],
            "dom_signatures": ["#login"],
            "module": "handler",
            "function": "go",
        }
    )

    assert rule is not None
    assert rule.name == "legacy"
    assert rule.schema_version == SCHEMA_VERSION_V1
    assert rule.is_v2 is False
    assert rule.is_actionable is True
    assert rule.min_score == DEFAULT_MIN_SCORE_V1
    assert rule.match.domain_patterns == ["example\\.com$"]
    assert rule.match.dom_signatures == ["#login"]
    assert rule.domain_patterns == ["example\\.com$"]
    assert rule.dom_signatures == ["#login"]
    assert rule.has_handler is True
    assert rule.has_actions is False


def test_v1_legacy_fields_merge_into_match_preserving_order():
    rule = AutomationRule.from_dict(
        {
            "name": "merged",
            "domain_patterns": ["a.com", "a.com"],
            "dom_signatures": [
                "#one",
                "#one",
                {"frame_locator": "iframe", "element_locator": "#two"},
            ],
            "match": {
                "domain_patterns": ["b.com"],
                "dom_signatures": ["#three"],
            },
        }
    )

    assert rule is not None
    assert rule.match.domain_patterns == ["b.com", "a.com"]
    assert rule.match.dom_signatures == [
        "#three",
        "#one",
        {"frame_locator": "iframe", "element_locator": "#two"},
    ]
    assert rule.domain_patterns == rule.match.domain_patterns
    assert rule.dom_signatures == rule.match.dom_signatures


def test_actions_without_schema_version_force_v2():
    rule = AutomationRule.from_dict(
        {
            "name": "acts",
            "domain_patterns": ["a.com"],
            "actions": [{"action": "click", "target": "#go"}],
        }
    )

    assert rule is not None
    assert rule.schema_version == SCHEMA_VERSION_V2
    assert rule.is_v2 is True
    assert len(rule.actions) == 1
    assert rule.actions[0].action == ACTION_CLICK
    assert rule.actions[0].target is not None
    assert rule.actions[0].target.locator == "#go"
    assert rule.min_score == DEFAULT_MIN_SCORE_V2


def test_file_level_schema_version_applies_when_rule_omits_it():
    rule = AutomationRule.from_dict(
        {"name": "file-v2", "match": {"domain_patterns": ["a.com"]}, "actions": []},
        default_schema_version=SCHEMA_VERSION_V2,
    )

    assert rule is not None
    assert rule.schema_version == SCHEMA_VERSION_V2
    assert rule.match.min_score == DEFAULT_MIN_SCORE_V2
    # 文件级 v2 但既无 actions 也无 handler：仍可解析，交给校验器 E010
    assert rule.has_actions is False


def test_invalid_schema_version_falls_back_to_actions_derivation():
    without_actions = AutomationRule.from_dict(
        {"name": "bad-version", "domain_patterns": ["a.com"], "schema_version": 9}
    )
    with_actions = AutomationRule.from_dict(
        {
            "name": "bad-version-2",
            "domain_patterns": ["a.com"],
            "schema_version": "nope",
            "actions": [{"action": "click", "target": "#a"}],
        }
    )

    assert without_actions is not None
    assert without_actions.schema_version == SCHEMA_VERSION_V1
    assert with_actions is not None
    assert with_actions.schema_version == SCHEMA_VERSION_V2


def test_actions_accept_dict_items_and_drop_invalid():
    rule = AutomationRule(
        name="dirty",
        actions=[
            {"action": "click", "target": "#a"},
            "not-a-dict",
            {"target": "#missing-action"},
            {"action": "  "},
            None,
        ],
    )

    assert rule.schema_version == SCHEMA_VERSION_V2
    assert [step.action for step in rule.actions] == ["click"]


def test_deeply_nested_steps_are_truncated_at_max_depth():
    deepest: dict = {"action": "click", "target": "#leaf"}
    for _ in range(8):
        deepest = {
            "action": "if",
            "condition": {"text_contains": "x"},
            "then": [deepest],
        }

    step = ActionStep.from_dict(deepest)

    assert step is not None
    assert step.action == ACTION_IF
    assert len(step.flat_steps()) == MAX_STEP_DEPTH


def test_limits_are_clamped_into_declared_ranges():
    rule = AutomationRule.from_dict(
        {
            "name": "limits",
            "domain_patterns": ["a.com"],
            "actions": [{"action": "click", "target": "#a"}],
            "limits": {"max_steps": 0, "max_clicks": 10_000, "max_navigations": 99},
        }
    )

    assert rule is not None
    assert rule.limits.max_steps == 1
    assert rule.limits.max_clicks == 200
    assert rule.limits.max_navigations == 5
    assert rule.limits.max_duration_ms == LIMIT_DEFAULTS["max_duration_ms"]


def test_invalid_on_error_and_trace_fall_back_to_defaults():
    rule = AutomationRule.from_dict(
        {
            "name": "policies",
            "domain_patterns": ["a.com"],
            "actions": [{"action": "click", "target": "#a"}],
            "on_error": "explode",
            "trace": "verbose",
        }
    )

    assert rule is not None
    assert rule.on_error == "fallback"
    assert rule.trace == "summary"


def test_variables_keep_only_scalars():
    rule = AutomationRule.from_dict(
        {
            "name": "vars",
            "domain_patterns": ["a.com"],
            "actions": [{"action": "click", "target": "#a"}],
            "variables": {
                "phone": 139,
                "flag": True,
                "bad": {"x": 1},
                "list": [1],
                "": "x",
            },
        }
    )

    assert rule is not None
    assert rule.variables == {"phone": 139, "flag": True}


def test_min_score_is_clamped_and_threshold_effective():
    low = RuleMatch.from_dict({"min_score": -5}, schema_version=SCHEMA_VERSION_V2)
    high = RuleMatch.from_dict({"min_score": 999}, schema_version=SCHEMA_VERSION_V2)
    missing = RuleMatch.from_dict({}, schema_version=SCHEMA_VERSION_V2)
    missing_v1 = RuleMatch.from_dict({}, schema_version=SCHEMA_VERSION_V1)

    assert low.min_score == 0
    assert high.min_score == 200
    assert missing.min_score == DEFAULT_MIN_SCORE_V2
    assert missing_v1.min_score == DEFAULT_MIN_SCORE_V1
    assert missing.effective_min_score(SCHEMA_VERSION_V1) == DEFAULT_MIN_SCORE_V2


def test_rule_is_frozen():
    rule = AutomationRule(name="frozen", domain_patterns=["a.com"])

    with pytest.raises(FrozenInstanceError):
        rule.name = "changed"  # type: ignore[misc]

    assert rule.is_v2 is False


def test_from_dict_rejects_non_dict_and_blank_name():
    assert AutomationRule.from_dict(None) is None
    assert AutomationRule.from_dict(["name"]) is None
    assert AutomationRule.from_dict({"name": "   "}) is None
    assert AutomationRule.from_dict({"name": 42}) is None


def test_is_actionable_requires_enabled_name_and_condition():
    disabled = AutomationRule(name="off", enabled=False, domain_patterns=["a.com"])
    no_condition = AutomationRule(name="empty")
    only_frame = AutomationRule(name="frame", match=RuleMatch(frame_urls=["frame.html"]))

    assert disabled.is_actionable is False
    assert no_condition.is_actionable is False
    assert only_frame.is_actionable is True


def test_context_properties_allow_flags_and_flat_steps():
    rule = AutomationRule.from_dict(
        {
            "name": "ctx",
            "domain_patterns": ["a.com"],
            "metadata": {
                "allow_dangerous": True,
                "allow_coordinates": True,
                "allow_handler": True,
                "author": "qa",
                "status": "active",
            },
            "actions": [
                {
                    "action": "if",
                    "condition": {"text_contains": "x"},
                    "then": [{"action": "click", "target": "#a"}],
                },
                {"action": "click", "target": "#b"},
            ],
        }
    )

    assert rule.allow_dangerous is True
    assert rule.allow_coordinates is True
    assert rule.allow_handler is True
    assert rule.author == "qa"
    assert rule.status == "active"
    assert [step.action for step in rule.flat_steps()] == ["if", "click", "click"]


# --------------------------------------------------------------------------- #
# ActionFrame / ActionTarget
# --------------------------------------------------------------------------- #


def test_frame_url_and_index_parsing():
    by_url = ActionFrame.from_dict({"url_contains": " frame.html "})
    by_index = ActionFrame.from_dict({"index": 2})
    invalid_index = ActionFrame.from_dict({"index": -1})

    assert by_url is not None and by_url.has_url and by_url.label == "frame.html"
    assert by_index is not None and by_index.has_index and by_index.label == "index:2"
    assert invalid_index is None
    assert ActionFrame.from_dict({}) is None
    assert ActionFrame.from_dict("iframe") is None
    assert by_url.as_dict() == {"url_contains": "frame.html"}


def test_target_string_shorthand():
    target = ActionTarget.from_dict("  #submit  ")

    assert target is not None
    assert target.locator == "#submit"
    assert target.locators == ["#submit"]
    assert ActionTarget.from_dict("   ") is None
    assert ActionTarget.from_dict(42) is None


def test_target_dict_parsing_and_clamping():
    target = ActionTarget.from_dict(
        {
            "locator": "#primary",
            "fallbacks": ["#alt", "  ", 7],
            "frame": {"url_contains": "frame.html"},
            "nth": 99,
            "timeout_ms": 50,
            "require_visible": "false",
            "scroll_into_view": 0,
        }
    )

    assert target is not None
    assert target.locator == "#primary"
    assert target.fallbacks == ["#alt"]
    assert target.locators == ["#primary", "#alt"]
    assert target.nth == 50
    assert target.timeout_ms == 100
    assert target.require_visible is False
    assert target.scroll_into_view is False
    assert target.frame is not None
    assert target.frame_label == "frame.html"
    assert target.timeout_with_default() == 100
    assert target.has_fallback is True


def test_target_defaults_roundtrip():
    target = ActionTarget.from_dict({"locator": "#a"})
    empty = ActionTarget.from_dict({"locator": ""})

    assert target is not None
    assert target.timeout_ms is None
    assert target.timeout_with_default(1234) == 1234
    assert target.as_dict() == {"locator": "#a"}
    assert empty is not None and empty.is_empty is True


# --------------------------------------------------------------------------- #
# ActionStep
# --------------------------------------------------------------------------- #


def test_step_requires_action_string():
    assert ActionStep.from_dict(None) is None
    assert ActionStep.from_dict({"target": "#a"}) is None
    assert ActionStep.from_dict({"action": 3}) is None
    assert ActionStep.from_dict({"action": "  "}) is None


def test_step_modal_fields_fall_back():
    step = ActionStep.from_dict(
        {
            "action": "click",
            "target": "#a",
            "on_error": "explode",
            "state": "gone",
            "wait_until": "commit2",
            "attr": "outer",
            "button": "thumb",
            "retry": 99,
            "timeout_ms": 1,
            "click_count": 0,
            "delay_ms": 999,
        }
    )

    assert step is not None
    assert step.on_error == ""
    assert step.state == "visible"
    assert step.wait_until == "domcontentloaded"
    assert step.attr == "text"
    assert step.button == "left"
    assert step.retry == 3
    assert step.timeout_ms == 100
    assert step.click_count == 1
    assert step.delay_ms == 200


def test_step_unknown_action_is_preserved():
    step = ActionStep.from_dict({"action": "teleport"})

    assert step is not None
    assert step.action == "teleport"
    assert step.is_known_action is False


def test_step_container_roundtrip():
    payload = {
        "action": "if",
        "id": "branch",
        "condition": {"text_contains": "成功", "negate": True},
        "then": [{"action": "click", "target": "#ok"}],
        "else": [{"action": "wait_ms", "ms": 10}],
    }
    step = ActionStep.from_dict(payload)

    assert step is not None
    assert step.is_container is True
    assert step.condition is not None and step.condition.negate is True
    assert [child.action for child in step.then_steps] == ["click"]
    assert [child.action for child in step.else_steps] == ["wait_ms"]
    assert step.as_dict() == {
        "action": "if",
        "id": "branch",
        "condition": {"text_contains": "成功", "negate": True},
        "then": [{"action": "click", "target": {"locator": "#ok"}}],
        "else": [{"action": "wait_ms", "ms": 10}],
    }


def test_step_repeat_steps_and_times():
    step = ActionStep.from_dict(
        {"action": "repeat", "times": 99, "steps": [{"action": "wait_ms", "ms": 5}]}
    )

    assert step is not None
    assert step.times == 20
    assert [child.action for child in step.repeat_steps] == ["wait_ms"]
    assert [child.action for child in step.child_steps] == ["wait_ms"]


def test_step_point_parsing():
    step_list = ActionStep.from_dict({"action": "click", "point": [10, "20"]})
    step_map = ActionStep.from_dict({"action": "click", "point": {"x": 1.5, "y": 2.5}})
    step_bad = ActionStep.from_dict({"action": "click", "point": ["a", "b"]})

    assert step_list is not None and step_list.point == (10.0, 20.0)
    assert step_map is not None and step_map.point == (1.5, 2.5)
    assert step_bad is not None and step_bad.point is None


def test_step_resolved_save_as_and_effective_timeout():
    sms = ActionStep.from_dict({"action": "sms", "purpose": "login"})
    extract = ActionStep.from_dict({"action": "extract", "target": "#name"})
    with_target_timeout = ActionStep.from_dict(
        {
            "action": "click",
            "target": {"locator": "#a", "timeout_ms": 700},
            "timeout_ms": 1500,
        }
    )

    assert sms is not None and sms.resolved_save_as == DEFAULT_SMS_SAVE_AS
    assert extract is not None and extract.resolved_save_as == ""
    assert with_target_timeout is not None
    assert with_target_timeout.effective_timeout_ms() == 700


# --------------------------------------------------------------------------- #
# ActionCondition
# --------------------------------------------------------------------------- #


def test_condition_kinds():
    text = ActionCondition.from_dict({"text_contains": "x"})
    url = ActionCondition.from_dict({"url_contains": "/done"})
    title = ActionCondition.from_dict({"title_contains": "后台"})
    target = ActionCondition.from_dict({"target": "#popup"})

    assert text is not None and text.kind == "text_contains" and text.text_value == "x"
    assert url is not None and url.kind == "url_contains"
    assert title is not None and title.kind == "title_contains"
    assert target is not None and target.kind == "target"
    assert target is not None and target.text_value == ""


def test_condition_invalid_returns_none_or_empty():
    assert ActionCondition.from_dict(None) is None
    assert ActionCondition.from_dict({"negate": True}) is None
    # 模型层容忍空 target（校验器报 E005 target.locator 必填，引擎按未命中处理）
    empty_target = ActionCondition.from_dict({"target": {}})
    assert empty_target is not None and empty_target.target is not None
    assert empty_target.target.is_empty is True

    condition = ActionCondition.from_dict({"url_contains": "/x", "negate": "yes"})
    assert condition is not None and condition.negate is True
    assert condition.as_dict() == {"url_contains": "/x", "negate": True}


# --------------------------------------------------------------------------- #
# RuleLimits / StepResult
# --------------------------------------------------------------------------- #


def test_limits_defaults_and_clamp():
    defaults = RuleLimits.from_dict(None)
    clamped = RuleLimits.from_dict({"max_duration_ms": 10, "max_repeat_total": 999})

    assert defaults.as_dict() == LIMIT_DEFAULTS
    assert clamped.max_duration_ms == 1_000
    assert clamped.max_repeat_total == 50


def test_limits_sms_budget():
    limits = RuleLimits(max_duration_ms=150_000)

    assert limits.satisfies_sms_budget(120) is True
    assert limits.satisfies_sms_budget(300) is False
    assert RuleLimits.duration_floor_for_sms(0) == 30_000


def test_step_result_builders_and_trace_dict():
    step = ActionStep.from_dict({"action": "click", "id": "go", "target": "#a"})

    assert step is not None
    ok = StepResult.success(step, duration_ms=12, matched_by="css", bbox=(1, 2, 3, 4))
    failed = StepResult.failure(step, "locator_not_found", "未命中", attempts=2)
    skipped = StepResult.skip(step, "optional")

    assert ok.is_ok and ok.status == STEP_STATUS_OK
    assert ok.to_trace_dict() == {
        "event": "step",
        "id": "go",
        "action": "click",
        "result": "ok",
        "duration_ms": 12,
        "locator": "#a",
        "matched_by": "css",
        "bbox": [1, 2, 3, 4],
    }
    assert failed.is_failed and failed.attempts == 2
    assert failed.to_trace_dict()["error"] == "locator_not_found"
    assert skipped.is_skipped is True


def test_step_result_from_dict_and_unknown_overrides():
    payload = {
        "step_id": "go",
        "action": "click",
        "status": "failed",
        "duration_ms": "9",
        "bbox": ["1", 2, 3, 4],
        "untrusted": "true",
        "data": {"degraded": "in_frame_js_click"},
    }
    result = StepResult.from_dict(payload)
    step = ActionStep.from_dict({"action": "click", "id": "go"})

    assert result is not None
    assert result.duration_ms == 9
    assert result.bbox == (1, 2, 3, 4)
    assert result.untrusted is True
    assert result.as_dict()["data"] == {"degraded": "in_frame_js_click"}
    assert StepResult.from_dict(None) is None

    assert step is not None
    decorated = StepResult.for_step(step, unknown_field="ignored", status="ok")
    assert decorated.status == "ok"


# --------------------------------------------------------------------------- #
# 解析工具
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(True, None), (3, 3), (3.9, 3), (" 7 ", 7), ("x", None), (float("inf"), None)],
)
def test_parse_int(raw, expected):
    assert parse_int(raw) == expected


def test_as_int_clamps_and_as_bool_strings():
    assert as_int(999, 0, maximum=10) == 10
    assert as_int(-1, 0, minimum=0) == 0
    assert as_int("bad", 5) == 5
    assert as_bool("YES") is True
    assert as_bool("off") is False
    assert as_bool(None, True) is True


def test_signature_key_and_sig_list():
    assert signature_key("#a") == "#a"
    assert (
        signature_key({"frame_locator": "iframe", "element_locator": "#a"})
        == "iframe>>>#a"
    )
    assert signature_key({"frame_locator": "iframe"}) == ""
    assert signature_key(3) == ""
