"""Action Rules v2 静态校验器测试（计划书 10.1 节）。

覆盖 E001–E010、W001–W007、W009–W011、strict 模式、JSON 报告与文件入口。
所有用例只在内存或 tmp_path 上跑，不启动浏览器、不碰运行目录。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.action_rule_validator import (
    ValidationReport,
    rule_file_items,
    rule_file_schema_version,
    validate_file,
    validate_payload,
    validate_rule,
    validate_text,
)


def _valid_rule(**overrides):
    rule = {
        "name": "demo",
        "enabled": True,
        "schema_version": 2,
        "match": {
            "domain_patterns": [r"demo\.example\.com$"],
            "dom_signatures": ["#login"],
        },
        "actions": [
            {
                "action": "click",
                "target": {"locator": "#login", "fallbacks": ["text=登录"]},
            },
            {
                "action": "wait_for",
                "target": {"locator": "#done", "fallbacks": ["text=完成"]},
            },
        ],
        "limits": {"max_steps": 30, "max_clicks": 50},
        "on_error": "fallback",
        "trace": "summary",
        "metadata": {"author": "qa", "status": "active"},
    }
    rule.update(overrides)
    return rule


def _codes(report: ValidationReport) -> set[str]:
    return {issue.code for issue in report.issues}


def _report(rule, **kwargs) -> ValidationReport:
    return validate_rule(rule, **kwargs)


# --------------------------------------------------------------------------- #
# 基线
# --------------------------------------------------------------------------- #


def test_valid_v2_rule_has_no_issue():
    report = _report(_valid_rule())

    assert report.ok is True
    assert report.issues == []
    assert report.rules_total == 1
    assert report.rules_v2 == 1


def test_valid_payload_counts_versions():
    payload = {
        "schema_version": 2,
        "rules": [
            _valid_rule(),
            {
                "name": "legacy",
                "domain_patterns": [r"a\.com$"],
                "module": "m",
                "function": "f",
            },
        ],
    }
    report = validate_payload(payload)

    assert report.ok is True
    assert report.rules_total == 2
    # 文件级 schema_version=2 时，未显式声明版本的条目也按 v2 校验
    assert (report.rules_v1, report.rules_v2) == (0, 2)

    listed = validate_payload([_valid_rule(), payload["rules"][1]])
    assert (listed.rules_v1, listed.rules_v2) == (1, 1)


# --------------------------------------------------------------------------- #
# E001 / E002：文件与规则结构
# --------------------------------------------------------------------------- #


def test_e001_invalid_json_and_toplevel():
    assert "E001" in _codes(validate_text("{bad json"))
    assert "E001" in _codes(validate_payload(42))
    assert "E001" in _codes(validate_payload({"rules": "nope"}))
    assert "E001" in _codes(validate_payload({"not_rules": []}))


def test_e001_invalid_utf8_file(tmp_path: Path):
    path = tmp_path / "rules.json"
    path.write_bytes(b"\xff\xfe\x00not-utf8")

    report = validate_file(path)

    assert report.path == str(path)
    assert report.error_codes == ["E001"]


@pytest.mark.xfail(
    reason=(
        "已知实现边界：validate_text(bytes) 未兜底 UnicodeDecodeError；"
        "文件入口 validate_file 已安全返回 E001（不在 T8 写入范围内修复）"
    ),
    raises=UnicodeDecodeError,
)
def test_validate_text_invalid_utf8_bytes_is_contained():
    report = validate_text(b"\xff\xff\xff")

    assert "E001" in report.error_codes


def test_e002_rule_shape_and_duplicate_names():
    payload = {
        "rules": [
            "not-an-object",
            {"priority": 1},
            {"name": "dup", "domain_patterns": [r"a\.com$"], "actions": []},
            {"name": "dup", "domain_patterns": [r"b\.com$"], "actions": []},
        ]
    }
    report = validate_payload(payload)
    messages = [issue.message for issue in report.errors if issue.code == "E002"]

    assert len(messages) == 3
    assert any("不是对象" in text for text in messages)
    assert any("缺少非空 name" in text for text in messages)
    assert any("规则名重复" in text for text in messages)


# --------------------------------------------------------------------------- #
# E003–E006
# --------------------------------------------------------------------------- #


def test_e003_bad_regex():
    rule = _valid_rule(
        match={"domain_patterns": ["(unclosed["], "dom_signatures": ["#a"]}
    )

    assert "E003" in _report(rule).error_codes


def test_e004_unknown_action():
    rule = _valid_rule(actions=[{"action": "teleport", "target": "#a"}])

    assert "E004" in _report(rule).error_codes


@pytest.mark.parametrize(
    "step",
    [
        {"action": "click"},
        {"action": "click", "target": "#a", "point": [1, 2]},
        {"action": "click", "target": "#a", "button": "thumb"},
        {"action": "click", "target": "#a", "retry": 9},
        {"action": "click", "target": "#a", "timeout_ms": 10},
        {"action": "click", "target": "#a", "on_error": "explode"},
        {"action": "fill", "target": "#a", "value": 3},
        {"action": "type", "value": ""},
        {"action": "press", "key": "F5"},
        {"action": "select", "target": "#a"},
        {"action": "wait_for", "target": "#a", "state": "gone"},
        {"action": "wait_ms", "ms": 99999},
        {"action": "wait_idle", "quiet_ms": 1},
        {"action": "scroll"},
        {"action": "navigate", "url": "javascript:alert(1)"},
        {"action": "navigate", "url": "https://a.com", "wait_until": "commit"},
        {"action": "assert"},
        {"action": "screenshot", "name": "bad name!"},
        {"action": "extract", "target": "#a", "save_as": "1bad"},
        {"action": "extract", "target": "#a", "save_as": "ok", "attr": "style"},
        {"action": "sms", "purpose": ""},
        {"action": "handler", "module": "", "function": "go"},
        {"action": "if", "condition": {"text_contains": "x"}},
        {
            "action": "repeat",
            "times": 0,
            "steps": [{"action": "wait_ms", "ms": 1}],
        },
        {"action": "click", "target": {"locator": ""}},
        {"action": "click", "target": {"locator": "#a", "nth": 99}},
        {"action": "click", "target": {"locator": "#a", "frame": {}}},
        {"action": "click", "target": {"locator": "#a", "frame": {"index": -1}}},
        {"action": "click", "target": {"locator": "#a", "timeout_ms": 5}},
    ],
)
def test_e005_step_field_errors(step):
    rule = _valid_rule(actions=[step])

    assert "E005" in _report(rule).error_codes


def test_e005_rule_level_field_errors():
    assert "E005" in _report(_valid_rule(schema_version=3)).error_codes
    assert "E005" in _report(_valid_rule(actions="nope")).error_codes
    assert "E005" in _report(_valid_rule(match=[1])).error_codes
    assert "E005" in _report(_valid_rule(on_error="explode")).error_codes
    assert "E005" in _report(_valid_rule(trace="verbose")).error_codes
    assert "E005" in _report(_valid_rule(metadata=[])).error_codes
    assert "E005" in _report(_valid_rule(variables=[])).error_codes
    assert "E005" in _report(_valid_rule(limits=[])).error_codes
    assert "E005" in _report(_valid_rule(enabled="yes")).error_codes
    assert "E005" in _report(_valid_rule(priority="high")).error_codes
    assert "E005" in _report(_valid_rule(module="handler")).error_codes
    assert "E005" in _report(
        _valid_rule(match={"min_score": 999})
    ).error_codes
    assert "E005" in _report(
        _valid_rule(match={"domain_patterns": "a.com", "dom_signatures": ["#a"]})
    ).error_codes
    assert "E005" in _report(
        _valid_rule(match={"text_any": [""], "dom_signatures": ["#a"]})
    ).error_codes
    assert "E005" in _report(
        _valid_rule(match={"dom_signatures": [{"frame_locator": "iframe"}]})
    ).error_codes


@pytest.mark.parametrize(
    "locator",
    [
        "css=button:has-text('满')",
        "role=div",
        "role=button[name=noquote]",
        "xpath=/html/body",
        "xpath=javascript:alert(1)",
        "id=a b",
        "text=",
        "form >> input",
        "css=#a\n#b",
        "//div[@id='x']",
    ],
)
def test_e006_locator_grammar(locator):
    rule = _valid_rule(
        actions=[
            {
                "action": "click",
                "target": {"locator": locator, "fallbacks": ["#always"]},
            }
        ]
    )

    assert "E006" in _report(rule).error_codes


# --------------------------------------------------------------------------- #
# E007：预算 / 嵌套 / repeat 内 navigate
# --------------------------------------------------------------------------- #


def test_e007_limit_ranges():
    rule = _valid_rule(limits={"max_steps": 0, "max_clicks": 999})

    assert "E007" in _report(rule).error_codes


def test_e007_flat_steps_and_clicks_exceed_limits():
    actions = [
        {"action": "click", "target": {"locator": "#a", "fallbacks": ["#b"]}}
        for _ in range(3)
    ]
    rule = _valid_rule(actions=actions, limits={"max_steps": 2, "max_clicks": 1})

    assert "E007" in _report(rule).error_codes


def test_e007_repeat_total_exceeds():
    rule = _valid_rule(
        actions=[
            {
                "action": "repeat",
                "times": 5,
                "steps": [{"action": "wait_ms", "ms": 1}],
            }
        ],
        limits={"max_repeat_total": 2},
    )

    assert "E007" in _report(rule).error_codes


def test_e007_nesting_too_deep():
    deep = {
        "action": "if",
        "condition": {"text_contains": "x"},
        "then": [
            {
                "action": "if",
                "condition": {"text_contains": "y"},
                "then": [
                    {
                        "action": "click",
                        "target": {"locator": "#a", "fallbacks": ["#b"]},
                    }
                ],
            }
        ],
    }
    rule = _valid_rule(actions=[deep])

    assert "E007" in _report(rule).error_codes


def test_e007_navigate_inside_repeat():
    rule = _valid_rule(
        actions=[
            {
                "action": "repeat",
                "times": 2,
                "steps": [{"action": "navigate", "url": "https://a.com/next"}],
            }
        ]
    )

    assert "E007" in _report(rule).error_codes


def test_e007_sms_budget_floor():
    rule = _valid_rule(
        actions=[{"action": "sms", "purpose": "login", "timeout_s": 120}],
        limits={"max_duration_ms": 90_000},
    )
    ok = _valid_rule(
        actions=[
            {"action": "sms", "purpose": "login", "timeout_s": 120},
            {"action": "assert", "text_contains": "完成"},
        ],
        limits={"max_duration_ms": 200_000},
    )

    assert "E007" in _report(rule).error_codes
    assert "E007" not in _report(ok).error_codes


# --------------------------------------------------------------------------- #
# E008 / E009 / E010
# --------------------------------------------------------------------------- #


def test_e008_dangerous_click_and_missing_reason():
    blocked = _valid_rule(
        actions=[
            {
                "action": "click",
                "target": {"locator": "text=删除", "fallbacks": ["#b"]},
            }
        ]
    )
    no_reason = _valid_rule(
        metadata={"author": "qa", "status": "active", "allow_dangerous": True},
        actions=[
            {
                "action": "click",
                "target": {"locator": "text=删除", "fallbacks": ["#b"]},
            }
        ],
    )
    allowed = _valid_rule(
        metadata={
            "author": "qa",
            "status": "active",
            "allow_dangerous": True,
            "reason": "业务确需删除草稿",
        },
        actions=[
            {
                "action": "click",
                "target": {"locator": "text=删除", "fallbacks": ["#b"]},
            }
        ],
    )

    assert "E008" in _report(blocked).error_codes
    assert "E008" in _report(no_reason).error_codes
    assert "E008" not in _report(allowed).error_codes


def test_e009_coordinates_handler_and_env():
    point = _valid_rule(
        actions=[{"action": "click", "point": [10, 20]}],
        metadata={"author": "qa", "status": "active"},
    )
    coords_ok = _valid_rule(
        actions=[{"action": "click", "point": [10, 20]}],
        metadata={
            "author": "qa",
            "status": "active",
            "allow_coordinates": True,
            "coordinate_source": "recording:auto_recordings/x",
        },
    )
    handler = _valid_rule(
        actions=[{"action": "handler", "module": "handler", "function": "go"}]
    )
    env = _valid_rule(
        actions=[
            {
                "action": "fill",
                "target": {"locator": "#a"},
                "value": "${env.HOME}",
            }
        ]
    )

    assert "E009" in _report(point).error_codes
    assert "E009" not in _report(coords_ok).error_codes
    assert "E009" in _report(handler).error_codes
    assert "E009" in _report(env).error_codes


def test_e009_env_prefix_whitelisted():
    rule = _valid_rule(
        actions=[
            {
                "action": "fill",
                "target": {"locator": "#a"},
                "value": "${env.KUNKUN_RULE_ACCOUNT}",
            }
        ]
    )

    assert "E009" not in _report(rule).error_codes


def test_e010_enabled_without_actions_or_handler():
    rule = _valid_rule(actions=[], module="", function="")

    report = _report(rule)

    assert "E010" in report.error_codes
    assert report.ok is False


# --------------------------------------------------------------------------- #
# W001–W007 / W009–W011
# --------------------------------------------------------------------------- #


def test_w001_wide_domain_pattern():
    rule = _valid_rule(match={"domain_patterns": [".*"], "dom_signatures": ["#a"]})

    assert "W001" in _codes(_report(rule))


def test_w002_target_without_fallback():
    rule = _valid_rule(actions=[{"action": "click", "target": "#only"}])

    assert "W002" in _codes(_report(rule))


def test_w003_v1_legacy_signature_nonstandard_css():
    report = validate_rule(
        {
            "name": "v1",
            "domain_patterns": [r"a\.com$"],
            "dom_signatures": ["button:has-text('满')"],
            "module": "handler",
            "function": "go",
        },
        file_version=1,
    )

    assert "W003" in _codes(report)
    assert report.ok is True


def test_w004_click_without_wait_or_assert():
    rule = _valid_rule(
        actions=[
            {"action": "click", "target": {"locator": "#a", "fallbacks": ["#b"]}}
        ]
    )

    assert "W004" in _codes(_report(rule))


def test_w005_missing_author():
    rule = _valid_rule(metadata={"status": "active"})

    assert "W005" in _codes(_report(rule))


def test_w006_duplicate_signature_and_step_id():
    rule = _valid_rule(
        match={"domain_patterns": [r"a\.com$"], "dom_signatures": ["#a", "#a"]},
        actions=[
            {
                "action": "click",
                "id": "same",
                "target": {"locator": "#a", "fallbacks": ["#b"]},
            },
            {"action": "wait_ms", "id": "same", "ms": 10},
        ],
    )

    assert "W006" in _codes(_report(rule))


def test_w007_draft_but_enabled():
    rule = _valid_rule(metadata={"author": "qa", "status": "draft"})

    assert "W007" in _codes(_report(rule))


def test_w009_no_match_conditions():
    rule = {
        "name": "no-match",
        "enabled": False,
        "module": "handler",
        "function": "go",
    }

    assert "W009" in _codes(_report(rule))


def test_w010_unknown_fields():
    rule = _valid_rule(foo="bar")
    rule["actions"][0]["bar"] = 1
    rule["actions"][0]["target"]["baz"] = 1
    rule["limits"]["unknown_limit"] = 1

    report = _report(rule)
    messages = [issue.message for issue in report.warnings if issue.code == "W010"]

    assert len(messages) >= 4


def test_w011_role_without_name():
    rule = _valid_rule(
        actions=[
            {
                "action": "click",
                "target": {"locator": "role=button", "fallbacks": ["#b"]},
            }
        ]
    )

    assert "W011" in _codes(_report(rule))


# --------------------------------------------------------------------------- #
# strict / 报告输出 / 入口
# --------------------------------------------------------------------------- #


def test_strict_mode_treats_warning_as_failure(tmp_path: Path):
    path = tmp_path / "rules.json"
    path.write_text(
        json.dumps({"rules": [_valid_rule(metadata={"status": "active"})]}),
        encoding="utf-8",
    )
    report = validate_file(path)

    assert report.ok is True
    assert report.warnings
    assert report.should_fail() is False
    assert report.should_fail(strict=True) is True
    assert "strict" in report.render(strict=True)


def test_report_json_shape_and_render():
    report = _report(_valid_rule(metadata={}))
    payload = report.as_dict()

    assert set(payload) == {
        "file",
        "rules_total",
        "rules_v1",
        "rules_v2",
        "ok",
        "errors",
        "warnings",
        "issues",
    }
    assert payload["warnings"] >= 1
    assert payload["issues"][0]["code"].startswith("W")
    assert report.render(quiet=True).endswith("warning(s)")
    assert "file:" in report.render()


def test_rule_entry_helpers():
    assert rule_file_items({"rules": [1]}) == [1]
    assert rule_file_items([1]) == [1]
    assert rule_file_items({"rules": None}) is None
    assert rule_file_schema_version({"schema_version": 2}) == 2
    assert rule_file_schema_version({"schema_version": 9}) == 1
    assert rule_file_schema_version([]) == 1


def test_repo_rules_file_is_v1_compatible():
    """仓库自带 rules.json 保持 0 error（v1 回归基线）。"""
    report = validate_file(Path("automation_rules/rules.json"))

    assert report.ok is True
    assert report.rules_v1 == 3
    assert report.rules_v2 == 0
    assert len(report.warnings) == 3
