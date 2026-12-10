"""automation_rule_matcher 的单元测试。

覆盖纯函数 score_rule / match_automation_rule 以及异步 collect_page_signature。
异步测试遵循本仓库既有约定：同步测试函数内用 asyncio.run(...) 驱动协程
（项目未引入 pytest-asyncio）。
"""

import asyncio

from libs import automation_rule_matcher
from libs.automation_models import AutomationRule, PageSignature
from libs.automation_rule_matcher import (
    collect_page_signature,
    match_automation_rule,
    score_rule,
)

# --------------------------------------------------------------------------- #
# score_rule
# --------------------------------------------------------------------------- #


def test_score_rule_domain_only_hit_is_60():
    sig = PageSignature(hostname="shop.example.com")
    rule = AutomationRule(
        name="r",
        domain_patterns=[r"example\.com$"],
        dom_signatures=[],
    )
    assert score_rule(sig, rule) == 60


def test_score_rule_domain_plus_two_matched_signatures_is_80():
    sig = PageSignature(
        hostname="shop.example.com",
        matched_selectors=["#login", ".cart"],
    )
    rule = AutomationRule(
        name="r",
        domain_patterns=[r"example\.com$"],
        dom_signatures=["#login", ".cart"],
    )
    assert score_rule(sig, rule) == 80


def test_score_rule_dom_signature_only_one_matched_is_10():
    sig = PageSignature(
        hostname="whatever.com",
        matched_selectors=["#captcha"],
    )
    rule = AutomationRule(
        name="r",
        domain_patterns=[],
        dom_signatures=["#captcha", ".missing"],
    )
    assert score_rule(sig, rule) == 10


def test_score_rule_no_hit_is_0():
    sig = PageSignature(hostname="other.com", matched_selectors=[])
    rule = AutomationRule(
        name="r",
        domain_patterns=[r"example\.com$"],
        dom_signatures=["#login"],
    )
    assert score_rule(sig, rule) == 0


def test_score_rule_bad_regex_does_not_raise_and_contributes_0():
    sig = PageSignature(hostname="example.com")
    rule = AutomationRule(
        name="r",
        domain_patterns=["(unclosed["],  # 非法正则
        dom_signatures=[],
    )
    assert score_rule(sig, rule) == 0


# --------------------------------------------------------------------------- #
# match_automation_rule
# --------------------------------------------------------------------------- #


def test_match_no_rule_hits_returns_none():
    sig = PageSignature(hostname="nomatch.com", matched_selectors=[])
    rules = [
        AutomationRule(name="a", domain_patterns=[r"example\.com$"]),
        AutomationRule(name="b", dom_signatures=["#login"]),
    ]
    assert match_automation_rule(sig, rules) is None


def test_match_single_hitting_rule_returned():
    sig = PageSignature(hostname="shop.example.com")
    rule = AutomationRule(name="a", domain_patterns=[r"example\.com$"])
    assert match_automation_rule(sig, [rule]) is rule


def test_match_higher_priority_wins_even_with_fewer_signatures():
    sig = PageSignature(
        hostname="shop.example.com",
        matched_selectors=["#a", "#b", "#c"],
    )
    high = AutomationRule(
        name="high",
        priority=10,
        domain_patterns=[r"example\.com$"],
        dom_signatures=[],  # 仅 domain 命中 = 60
    )
    low = AutomationRule(
        name="low",
        priority=1,
        domain_patterns=[r"example\.com$"],
        dom_signatures=["#a", "#b", "#c"],  # 60 + 30 = 90，分更高但 priority 更低
    )
    result = match_automation_rule(sig, [low, high])
    assert result is high


def test_match_priority_tie_higher_score_wins():
    sig = PageSignature(
        hostname="shop.example.com",
        matched_selectors=["#a", "#b"],
    )
    more = AutomationRule(
        name="more",
        priority=5,
        domain_patterns=[r"example\.com$"],
        dom_signatures=["#a", "#b"],  # 60 + 20 = 80
    )
    less = AutomationRule(
        name="less",
        priority=5,
        domain_patterns=[r"example\.com$"],
        dom_signatures=[],  # 60
    )
    result = match_automation_rule(sig, [less, more])
    assert result is more


def test_match_ignores_non_actionable_rules():
    sig = PageSignature(hostname="shop.example.com")
    disabled = AutomationRule(
        name="disabled",
        enabled=False,
        priority=99,
        domain_patterns=[r"example\.com$"],
    )
    active = AutomationRule(
        name="active",
        priority=1,
        domain_patterns=[r"example\.com$"],
    )
    result = match_automation_rule(sig, [disabled, active])
    assert result is active


# --------------------------------------------------------------------------- #
# collect_page_signature (async, driven via asyncio.run)
# --------------------------------------------------------------------------- #


class _FakeFrame:
    def __init__(self, url="", name=""):
        self.url = url
        self.name = name


class _FakePage:
    """轻量浏览器驱动契约 DriverPage 桩，按需可让某字段抛异常。

    title 与选择器探测在契约里都没有对应成员，业务侧统一改用 evaluate；
    这个桩按脚本内容分派返回值，保持各字段「独立失败」的可测性。
    """

    def __init__(
        self,
        url="https://Shop.Example.COM/path",
        title_value="Demo Title",
        inner_text: object = "hello world body text",
        present_selectors=None,
        frames=None,
        title_raises=False,
        evaluate_raises=False,
        query_selector_raises=False,
    ):
        self.url = url
        self._title_value = title_value
        self._inner_text = inner_text
        self._present = set(present_selectors or [])
        self._frames = frames if frames is not None else []
        self._title_raises = title_raises
        self._evaluate_raises = evaluate_raises
        self._query_selector_raises = query_selector_raises

    # --- DriverPage 契约成员 ---
    def frames(self):
        return self._frames

    async def evaluate(self, script, arg=None):
        text = str(script)
        if text == automation_rule_matcher._DOCUMENT_TITLE_SCRIPT:
            if self._title_raises:
                raise RuntimeError("boom title")
            return self._title_value
        if "querySelectorAll(arg.selector)" in text:
            if self._query_selector_raises:
                raise RuntimeError("boom query_selector")
            selector = (arg or {}).get("selector")
            return 1 if selector in self._present else 0
        if "contentDocument" in text:
            return 0
        if self._evaluate_raises:
            raise RuntimeError("boom evaluate")
        return self._inner_text


def test_collect_happy_path():
    page = _FakePage(
        url="https://Shop.Example.COM/path",
        title_value="Demo Title",
        inner_text="x" * 1000,
        present_selectors=["#login", ".cart"],
        frames=[_FakeFrame("https://f1", "frame-1")],
    )
    rules = [
        AutomationRule(
            name="r",
            domain_patterns=[r"example\.com$"],
            dom_signatures=["#login", ".cart", ".missing"],
        )
    ]
    sig = asyncio.run(collect_page_signature(page, rules, top_text_limit=100))

    assert sig.hostname == "shop.example.com"
    assert sig.title == "Demo Title"
    assert len(sig.top_text) == 100
    assert set(sig.matched_selectors) == {"#login", ".cart"}
    assert sig.iframe_info == [{"url": "https://f1", "name": "frame-1"}]
    assert sig.url == "https://Shop.Example.COM/path"


def test_collect_field_failure_does_not_abort():
    page = _FakePage(
        url="https://shop.example.com/p",
        title_raises=True,
        present_selectors=["#login"],
    )
    rules = [AutomationRule(name="r", dom_signatures=["#login"])]
    sig = asyncio.run(collect_page_signature(page, rules))

    # title 采集失败 -> 默认空串，但其它字段照常采集
    assert sig.title == ""
    assert sig.hostname == "shop.example.com"
    assert sig.matched_selectors == ["#login"]


def test_collect_rules_none_yields_empty_matched_selectors():
    page = _FakePage(present_selectors=["#login"])
    sig = asyncio.run(collect_page_signature(page, None))
    assert sig.matched_selectors == []
    assert sig.hostname == "shop.example.com"


def test_collect_query_selector_raises_does_not_abort():
    """query_selector 抛异常时不应中断整体采集，命中集合为空。"""
    page = _FakePage(
        url="https://shop.example.com/p",
        present_selectors=["#login"],
        query_selector_raises=True,
    )
    rules = [AutomationRule(name="r", dom_signatures=["#login"])]
    sig = asyncio.run(collect_page_signature(page, rules))

    assert sig.matched_selectors == []
    assert sig.hostname == "shop.example.com"
    assert sig.title == "Demo Title"


def test_collect_evaluate_raises_yields_empty_top_text():
    """evaluate(top_text 采集) 抛异常时 top_text 回退空串，其余字段照常。"""
    page = _FakePage(
        url="https://shop.example.com/p",
        present_selectors=["#login"],
        evaluate_raises=True,
    )
    rules = [AutomationRule(name="r", dom_signatures=["#login"])]
    sig = asyncio.run(collect_page_signature(page, rules))

    assert sig.top_text == ""
    assert sig.matched_selectors == ["#login"]
    assert sig.hostname == "shop.example.com"


def test_collect_non_str_inner_text_does_not_crash():
    """evaluate 返回非字符串时不应抛异常，top_text 安全回退空串。"""
    page = _FakePage(
        url="https://shop.example.com/p",
        inner_text=12345,  # 非 str
        present_selectors=["#login"],
    )
    rules = [AutomationRule(name="r", dom_signatures=["#login"])]
    sig = asyncio.run(collect_page_signature(page, rules))

    assert isinstance(sig.top_text, str)
    assert sig.matched_selectors == ["#login"]


def test_score_rule_duplicate_dom_signatures_counted_once():
    """规则中重复列出同一选择器不应重复加分。"""
    sig = PageSignature(
        hostname="other.com",
        matched_selectors=["#captcha"],
    )
    rule = AutomationRule(
        name="r",
        domain_patterns=[],
        dom_signatures=["#captcha", "#captcha", "#captcha"],
    )
    assert score_rule(sig, rule) == 10
