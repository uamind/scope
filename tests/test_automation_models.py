"""automation_models 数据模型单元测试。

覆盖 AutomationRule / PageSignature / AutomationHandlerContext /
AutomationHandlerResult / OrderedClickPoint / ClickSequence /
RecordedDomainArtifact 的构造、防御式解析与便捷方法。
"""

from __future__ import annotations

from typing import Any

from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    AutomationRule,
    ClickSequence,
    OrderedClickPoint,
    PageSignature,
    RecordedDomainArtifact,
)


# ---------------------------------------------------------------------------
# AutomationRule.from_dict
# ---------------------------------------------------------------------------


def test_from_dict_valid_full():
    data = {
        "name": "shop",
        "enabled": True,
        "priority": 5,
        "domain_patterns": [r"shop\.example\.com$"],
        "dom_signatures": ["#checkout"],
        "module": "handlers.ecommerce_handler",
        "function": "process",
        "requires_sms": True,
        "metadata": {"author": "kk"},
    }
    rule = AutomationRule.from_dict(data)
    assert rule is not None
    assert rule.name == "shop"
    assert rule.enabled is True
    assert rule.priority == 5
    assert rule.domain_patterns == [r"shop\.example\.com$"]
    assert rule.dom_signatures == ["#checkout"]
    assert rule.module == "handlers.ecommerce_handler"
    assert rule.function == "process"
    assert rule.requires_sms is True
    assert rule.metadata == {"author": "kk"}


def test_from_dict_missing_name_returns_none():
    assert AutomationRule.from_dict({"priority": 1}) is None


def test_from_dict_blank_name_returns_none():
    assert AutomationRule.from_dict({"name": "   "}) is None


def test_from_dict_non_dict_returns_none():
    assert AutomationRule.from_dict(None) is None
    assert AutomationRule.from_dict([1, 2, 3]) is None
    assert AutomationRule.from_dict("name") is None
    assert AutomationRule.from_dict(42) is None


def test_from_dict_filters_non_string_pattern_entries():
    data = {
        "name": "mixed",
        "domain_patterns": ["a.com", 123, None, "b.com", {"x": 1}],
        "dom_signatures": ["#ok", 0, ["nested"], "#also"],
    }
    rule = AutomationRule.from_dict(data)
    assert rule is not None
    assert rule.domain_patterns == ["a.com", "b.com"]
    assert rule.dom_signatures == ["#ok", "#also"]


def test_from_dict_patterns_not_list_become_empty():
    rule = AutomationRule.from_dict(
        {"name": "weird", "domain_patterns": "a.com", "dom_signatures": 5}
    )
    assert rule is not None
    assert rule.domain_patterns == []
    assert rule.dom_signatures == []


def test_from_dict_defaults():
    rule = AutomationRule.from_dict({"name": "bare"})
    assert rule is not None
    assert rule.enabled is True
    assert rule.priority == 0
    assert rule.domain_patterns == []
    assert rule.dom_signatures == []
    assert rule.module == ""
    assert rule.function == ""
    assert rule.requires_sms is False
    assert rule.metadata == {}


def test_from_dict_coerces_types():
    rule = AutomationRule.from_dict(
        {
            "name": "coerce",
            "enabled": 0,
            "priority": "7",
            "requires_sms": 1,
            "module": 123,
        }
    )
    assert rule is not None
    assert rule.enabled is False
    assert rule.priority == 7
    assert rule.requires_sms is True
    assert rule.module == "123"


def test_from_dict_bad_priority_falls_back_to_zero():
    rule = AutomationRule.from_dict({"name": "x", "priority": "not-a-number"})
    assert rule is not None
    assert rule.priority == 0


def test_from_dict_bad_metadata_becomes_empty():
    rule = AutomationRule.from_dict({"name": "x", "metadata": "oops"})
    assert rule is not None
    assert rule.metadata == {}


def test_from_dict_metadata_is_copied_not_referenced():
    """传入的 metadata 被复制，外部后续 mutate 不应穿透 frozen 不可变值对象。"""
    src: dict[str, Any] = {"k": "v"}
    rule = AutomationRule.from_dict({"name": "x", "metadata": src})
    assert rule is not None
    src["k"] = "changed"
    src["extra"] = 1
    assert rule.metadata == {"k": "v"}


# ---------------------------------------------------------------------------
# AutomationRule.is_actionable
# ---------------------------------------------------------------------------


def test_is_actionable_with_domain_pattern():
    rule = AutomationRule(name="a", domain_patterns=["x.com"])
    assert rule.is_actionable is True


def test_is_actionable_with_dom_signature_only():
    rule = AutomationRule(name="a", dom_signatures=["#sig"])
    assert rule.is_actionable is True


def test_is_actionable_false_when_disabled():
    rule = AutomationRule(name="a", enabled=False, domain_patterns=["x.com"])
    assert rule.is_actionable is False


def test_is_actionable_false_when_no_patterns_or_signatures():
    rule = AutomationRule(name="a")
    assert rule.is_actionable is False


def test_is_actionable_false_when_name_blank():
    rule = AutomationRule(name="", domain_patterns=["x.com"])
    assert rule.is_actionable is False


# ---------------------------------------------------------------------------
# AutomationHandlerResult convenience constructors
# ---------------------------------------------------------------------------


def test_result_ok():
    r = AutomationHandlerResult.ok("done")
    assert r.handled is True
    assert r.need_ai_fallback is False
    assert r.error is None
    assert r.detail == "done"


def test_result_fallback():
    r = AutomationHandlerResult.fallback(error="not matched", detail="skip")
    assert r.handled is False
    assert r.need_ai_fallback is True
    assert r.error == "not matched"
    assert r.detail == "skip"


def test_result_fallback_defaults():
    r = AutomationHandlerResult.fallback()
    assert r.handled is False
    assert r.need_ai_fallback is True
    assert r.error is None
    assert r.detail == ""


def test_result_failed():
    r = AutomationHandlerResult.failed("sms not configured", detail="abort")
    assert r.handled is False
    assert r.need_ai_fallback is False
    assert r.error == "sms not configured"
    assert r.detail == "abort"


def test_result_default_construction():
    r = AutomationHandlerResult()
    assert r.handled is False
    assert r.need_ai_fallback is True
    assert r.error is None
    assert r.detail == ""


# ---------------------------------------------------------------------------
# ClickSequence.ordered_points
# ---------------------------------------------------------------------------


def test_ordered_points_all_ordered_sorts_ascending():
    seq = ClickSequence(
        points=[
            OrderedClickPoint(x=1, y=1, label="c", order=3),
            OrderedClickPoint(x=2, y=2, label="a", order=1),
            OrderedClickPoint(x=3, y=3, label="b", order=2),
        ]
    )
    labels = [p.label for p in seq.ordered_points]
    assert labels == ["a", "b", "c"]


def test_ordered_points_missing_order_keeps_original_order():
    p1 = OrderedClickPoint(x=1, y=1, label="first", order=2)
    p2 = OrderedClickPoint(x=2, y=2, label="second", order=None)
    p3 = OrderedClickPoint(x=3, y=3, label="third", order=1)
    seq = ClickSequence(points=[p1, p2, p3])
    labels = [p.label for p in seq.ordered_points]
    assert labels == ["first", "second", "third"]


def test_ordered_points_empty_returns_empty():
    seq = ClickSequence()
    assert seq.ordered_points == []


def test_ordered_points_mixed_type_order_keeps_original_order():
    """order 混入非整数类型时不排序、不抛异常，保持原始顺序。"""
    p1 = OrderedClickPoint(x=1, y=1, label="first", order=2)
    p2 = OrderedClickPoint(x=2, y=2, label="second", order="oops")  # type: ignore[arg-type]
    seq = ClickSequence(points=[p1, p2])
    labels = [p.label for p in seq.ordered_points]
    assert labels == ["first", "second"]


def test_click_sequence_defaults():
    seq = ClickSequence()
    assert seq.points == []
    assert seq.instruction == ""
    assert seq.sequence_certain is False


def test_ordered_click_point_defaults():
    p = OrderedClickPoint(x=10, y=20)
    assert p.x == 10
    assert p.y == 20
    assert p.label == ""
    assert p.order is None


# ---------------------------------------------------------------------------
# PageSignature / AutomationHandlerContext / RecordedDomainArtifact defaults
# ---------------------------------------------------------------------------


def test_page_signature_defaults():
    sig = PageSignature()
    assert sig.url == ""
    assert sig.hostname == ""
    assert sig.title == ""
    assert sig.matched_selectors == []
    assert sig.top_text == ""
    assert sig.iframe_info == []


def test_automation_handler_context_defaults():
    ctx = AutomationHandlerContext()
    assert ctx.page is None
    assert ctx.rule is None
    assert ctx.signature is None
    assert ctx.captcha_config is None
    assert ctx.cancel_event is None
    assert ctx.extra == {}


def test_automation_handler_context_holds_rule_and_signature():
    rule = AutomationRule(name="r", domain_patterns=["x.com"])
    sig = PageSignature(url="https://x.com", hostname="x.com")
    ctx = AutomationHandlerContext(rule=rule, signature=sig, extra={"k": "v"})
    assert ctx.rule is rule
    assert ctx.signature is sig
    assert ctx.extra == {"k": "v"}


def test_recorded_domain_artifact_defaults():
    art = RecordedDomainArtifact()
    assert art.domain == ""
    assert art.timestamp == ""
    assert art.directory == ""
    assert art.url == ""
    assert art.title == ""
    assert art.files == []


def test_recorded_domain_artifact_construction():
    art = RecordedDomainArtifact(
        domain="x.com",
        timestamp="2026-06-19_10:00",
        directory="/tmp/x.com/2026-06-19_10:00",
        url="https://x.com/page",
        title="Page",
        files=["index.html", "page.png"],
    )
    assert art.domain == "x.com"
    assert art.files == ["index.html", "page.png"]
