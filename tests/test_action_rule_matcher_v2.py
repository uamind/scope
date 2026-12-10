"""Action Rules v2 匹配器测试（计划书 10.2 节 test_action_rule_matcher_v2.py）。

覆盖六维计分、min_score 门槛、require_all_signatures、frame_urls、正文关键字、
优先级排序与 collect_page_signature。
"""

from __future__ import annotations

import asyncio

from test_action_rule_fakes import FakeFrame, FakePage

from libs.automation_models import AutomationRule, PageSignature
from libs.automation_rule_matcher import (
    RuleScore,
    collect_page_signature,
    match_automation_rule,
    score_rule,
    score_rule_detail,
    score_rule_v2,
)


def _rule(name="r", *, version=2, match=None, **overrides):
    payload = {
        "name": name,
        "schema_version": version,
        "match": match or {},
        "metadata": {"author": "qa", "status": "active"},
    }
    payload.update(overrides)
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def _signature(**overrides) -> PageSignature:
    data = {
        "url": "https://shop.example.com/login?from=ad",
        "hostname": "shop.example.com",
        "title": "登录 - 示例商城",
        "matched_selectors": ["#login", ".cart"],
        "top_text": "欢迎登录 示例商城 客服",
        "iframe_info": [{"url": "https://cdn.example.com/verify.html", "name": "v"}],
    }
    data.update(overrides)
    return PageSignature(**data)


# --------------------------------------------------------------------------- #
# 六维计分
# --------------------------------------------------------------------------- #


def test_v2_six_dimensions_score():
    rule = _rule(
        match={
            "domain_patterns": [r"example\.com$"],
            "url_patterns": [r"/login"],
            "title_patterns": ["登录"],
            "frame_urls": ["verify.html"],
            "dom_signatures": ["#login", ".cart"],
            "text_any": ["客服", "不存在的词"],
            "min_score": 60,
        }
    )

    detail = score_rule_detail(_signature(), rule)

    assert isinstance(detail, RuleScore)
    assert (detail.domain, detail.url, detail.title, detail.frame) == (60, 20, 10, 15)
    assert detail.dom == 20
    assert detail.text == 5
    assert detail.total == 130
    assert detail.matched_signatures == ("#login", ".cart")
    assert detail.matched_text_any == ("客服",)
    assert score_rule(_signature(), rule) == 130
    assert score_rule_v2(_signature(), rule) == 130


def test_v1_rule_ignores_v2_dimensions():
    rule = _rule(
        version=1,
        match={
            "domain_patterns": [r"example\.com$"],
            "url_patterns": [r"/login"],
            "title_patterns": ["登录"],
            "frame_urls": ["verify.html"],
            "dom_signatures": ["#login"],
            "text_any": ["客服"],
        },
    )

    detail = score_rule_detail(_signature(), rule)

    assert (detail.domain, detail.dom) == (60, 10)
    assert (detail.url, detail.title, detail.frame, detail.text) == (0, 0, 0, 0)
    assert detail.total == 70
    # 强制 v2 口径才会算上其它维度（60+20+10+15+10+5）
    assert score_rule_v2(_signature(), rule) == 120


def test_bad_regex_scores_zero_without_raising():
    rule = _rule(match={"domain_patterns": ["(unclosed["], "url_patterns": ["["]})

    detail = score_rule_detail(_signature(), rule)

    assert detail.total == 0
    assert detail.rejected == ""


# --------------------------------------------------------------------------- #
# min_score / require_all_signatures
# --------------------------------------------------------------------------- #


def test_min_score_gates_frame_only_rule():
    frame_only = _rule(
        "frame-only", match={"frame_urls": ["verify.html"], "min_score": 60}
    )
    lowered = _rule(
        "frame-low", match={"frame_urls": ["verify.html"], "min_score": 10}
    )
    signals = _signature(matched_selectors=[])

    assert score_rule(signals, frame_only) == 15
    assert match_automation_rule(signals, [frame_only]) is None
    assert match_automation_rule(signals, [lowered]) is lowered


def test_require_all_signatures_rejects_partial_match():
    rule = _rule(
        match={
            "domain_patterns": [r"example\.com$"],
            "dom_signatures": ["#login", ".missing"],
            "require_all_signatures": True,
        }
    )

    detail = score_rule_detail(_signature(), rule)

    assert detail.rejected == ".missing"
    assert detail.rejected_by_require_all is True
    assert match_automation_rule(_signature(), [rule]) is None


def test_require_all_signatures_passes_when_all_hit():
    rule = _rule(
        match={
            "domain_patterns": [r"example\.com$"],
            "dom_signatures": ["#login", ".cart"],
            "require_all_signatures": True,
        }
    )

    assert match_automation_rule(_signature(), [rule]) is rule


def test_signature_dict_form_is_scored():
    signature = _signature(
        matched_selectors=["iframe>>>button:has-text('满')", "#x"]
    )
    rule = _rule(
        match={
            "dom_signatures": [
                {"frame_locator": "iframe", "element_locator": "button:has-text('满')"}
            ],
            "min_score": 1,
        }
    )

    assert score_rule(signature, rule) == 10


# --------------------------------------------------------------------------- #
# 排序
# --------------------------------------------------------------------------- #


def test_priority_then_score_then_order():
    low_priority = _rule("low", priority=1, match={"domain_patterns": ["example.com"]})
    high_priority = _rule("high", priority=9, match={"domain_patterns": ["example.com"]})
    higher_score = _rule(
        "high-score",
        priority=9,
        match={"domain_patterns": ["example.com"], "dom_signatures": ["#login"]},
    )
    same = _rule("same", priority=9, match={"domain_patterns": ["example.com"]})
    signals = _signature()

    assert match_automation_rule(signals, [low_priority, high_priority]) is high_priority
    assert (
        match_automation_rule(signals, [high_priority, higher_score]) is higher_score
    )
    assert match_automation_rule(signals, [high_priority, same]) is high_priority


def test_no_candidates_returns_none():
    disabled = _rule("off", enabled=False, match={"domain_patterns": ["example.com"]})
    no_condition = _rule("empty")

    assert match_automation_rule(_signature(), []) is None
    assert match_automation_rule(_signature(), [disabled]) is None
    assert match_automation_rule(_signature(), [no_condition]) is None


# --------------------------------------------------------------------------- #
# collect_page_signature
# --------------------------------------------------------------------------- #


def test_collect_page_signature_reads_page_state():
    page = FakePage(
        url="https://shop.example.com/login", title="登录页", text="欢迎登录"
    )
    page.add("form", id="login")
    frame = page.add_frame(FakeFrame(url="https://cdn.example.com/verify.html", name="v"))
    rules = [
        _rule(
            "probe",
            match={
                "dom_signatures": [
                    "#login",
                    ".missing",
                    {"frame_locator": "iframe", "element_locator": "#x"},
                ]
            },
        )
    ]

    signature = asyncio.run(collect_page_signature(page, rules, top_text_limit=10))

    assert signature.url == "https://shop.example.com/login"
    assert signature.hostname == "shop.example.com"
    assert signature.title == "登录页"
    assert signature.top_text == "欢迎登录"
    assert signature.matched_selectors == ["#login"]
    # frames() 含主帧 + 子帧；这里只断言子帧被采到
    assert {"url": frame.url, "name": "v"} in signature.iframe_info


def test_collect_page_signature_survives_broken_page():
    class BrokenPage(FakePage):
        async def evaluate(self, script, arg=None):
            raise RuntimeError("page closed")

    page = BrokenPage(url="https://broken.local/x")
    page.add_frame(FakeFrame(url="https://broken.local/frame"))

    signature = asyncio.run(collect_page_signature(page, []))

    assert signature.url == "https://broken.local/x"
    assert signature.hostname == "broken.local"
    assert signature.title == ""
    assert signature.top_text == ""
    assert signature.matched_selectors == []
