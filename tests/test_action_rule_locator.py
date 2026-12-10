"""Action Rules v2 locator 文法与定位测试（计划书 10.1 节）。

覆盖：parse_locator 文法表、角色映射、非法伪类/xpath 限制、build_locate_arg、
LocatorMatch 几何、resolve_frame 选帧、locate_target 的 fallback/nth/超时/
滚动重测/跨域降级。全部用 fake page，零真浏览器。
"""

from __future__ import annotations

import asyncio

import pytest
from test_action_rule_fakes import FakeClock, FakeFrame, FakePage

from libs.action_rule_locator import (
    CROSS_ORIGIN_FRAME,
    FRAME_NOT_FOUND,
    LOCATOR_INVALID,
    LOCATOR_NOT_FOUND,
    ROLE_NAMES,
    ROLE_SELECTORS,
    LocatorMatch,
    LocatorSpec,
    build_locate_arg,
    locate_target,
    parse_locator,
    resolve_frame,
    target_label,
)
from libs.action_rule_models import ActionFrame, ActionTarget


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# parse_locator：合法写法
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "kind", "value"),
    [
        ("css=button.submit", "css", "button.submit"),
        ("text=满", "text", "满"),
        ("text*=验证码", "text_contains", "验证码"),
        ("role=button[name='登录']", "role", "button"),
        ("role=button[name*='登录']", "role", "button"),
        ("xpath=//button[@type='submit']", "xpath", "//button[@type='submit']"),
        ("id=login-btn", "id", "login-btn"),
        ("button.submit", "css", "button.submit"),
        ("  #main  ", "css", "#main"),
    ],
)
def test_parse_locator_valid_forms(raw, kind, value):
    spec = parse_locator(raw)

    assert spec.kind == kind
    assert spec.value == value
    assert spec.is_valid is True
    assert spec.error == ""


def test_parse_locator_role_name_semantics():
    exact = parse_locator("role=button[name='登录']")
    contains = parse_locator("role=button[name*='登']")

    assert exact.name == "登录" and exact.name_exact is True
    assert contains.name == "登" and contains.name_exact is False
    assert exact.role_needs_name is False


def test_parse_locator_role_without_name_warns_but_is_valid():
    spec = parse_locator("role=button")

    assert spec.kind == "role"
    assert spec.is_valid is True
    assert spec.role_needs_name is True
    assert spec.warning_code == "W011"


def test_parse_locator_selector_mapping():
    assert parse_locator("css=#a .b").selector == "#a .b"
    assert parse_locator("id=login-btn").selector == '[id="login-btn"]'
    assert parse_locator('id=a"b').selector == '[id="a\\"b"]'
    assert parse_locator("role=button").selector == ROLE_SELECTORS["button"]
    assert parse_locator("text=满").selector == ""
    assert parse_locator("xpath=//div").selector == ""


def test_role_table_covers_eleven_roles():
    assert ROLE_NAMES == frozenset(
        {
            "button",
            "link",
            "textbox",
            "checkbox",
            "radio",
            "combobox",
            "option",
            "tab",
            "menuitem",
            "heading",
            "img",
        }
    )
    assert "input[type=\"submit\"]" in ROLE_SELECTORS["button"]


# --------------------------------------------------------------------------- #
# parse_locator：非法写法（一律 invalid + E006，绝不抛异常）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw",
    [
        None,
        42,
        [],
        "",
        "   ",
        "text=",
        "text*=",
        "css=",
        "xpath=",
        "id=",
        "id=a b",
        "xpath=/html/body",
        "role=div",
        "role=button[name=登录]",
        "role=BUTTON",
        "role=button[name='登录']extra",
        "css=button:has-text('满')",
        "li:visible",
        "div:contains('x')",
        "css=javascript:alert(1)",
        "form >> input",
        "css=//div[@id='a']",
        "css=#a\n#b",
    ],
)
def test_parse_locator_invalid_forms(raw):
    spec = parse_locator(raw)

    assert isinstance(spec, LocatorSpec)
    assert spec.kind == "invalid"
    assert spec.is_valid is False
    assert spec.error
    assert spec.error_code == "E006"


# --------------------------------------------------------------------------- #
# build_locate_arg / LocatorMatch
# --------------------------------------------------------------------------- #


def test_build_locate_arg_contract():
    spec = parse_locator("role=button[name*='登录']")
    arg = build_locate_arg(spec, require_visible=False, limit=999, scroll_index=2)

    assert arg["kind"] == "role"
    assert arg["selector"] == ROLE_SELECTORS["button"]
    assert arg["name"] == "登录"
    assert arg["nameExact"] is False
    assert arg["nameFilter"] is True
    assert arg["requireVisible"] is False
    assert arg["limit"] == 50
    assert arg["scroll"] is True and arg["scrollIndex"] == 2
    assert build_locate_arg(spec)["scroll"] is False


def test_locator_match_geometry_and_payload():
    match = LocatorMatch.from_payload(
        {
            "index": 1,
            "x": "10.5",
            "y": 20,
            "w": "100",
            "h": 30,
            "text": "提交",
            "tag": "button",
            "matchedBy": "css",
            "visible": "true",
            "inViewport": 1,
        }
    )

    assert match is not None
    assert match.center == (60.5, 35.0)
    assert match.bbox == (10, 20, 100, 30)
    assert match.visible is True and match.in_viewport is True
    assert match.as_dict()["matched_by"] == "css"
    assert LocatorMatch.from_payload("nope") is None


def test_target_label():
    target = ActionTarget.from_dict(
        {"locator": "#a", "frame": {"url_contains": "frame.html"}}
    )

    assert target_label(None) == "<no target>"
    assert target_label(ActionTarget()) == "<empty target>"
    assert target_label(target) == "#a @frame[frame.html]"


# --------------------------------------------------------------------------- #
# resolve_frame
# --------------------------------------------------------------------------- #


def _page_with_frames() -> FakePage:
    page = FakePage(url="https://app.local/main.html")
    page.add_frame(FakeFrame(url="https://app.local/frame-one.html"))
    page.add_frame(FakeFrame(url="https://cdn.other.local/frame-two.html"))
    return page


def test_resolve_frame_defaults_to_main():
    page = _page_with_frames()

    resolution = resolve_frame(page, None)
    empty = resolve_frame(page, ActionFrame())

    assert resolution.ok is True
    assert resolution.frame is page
    assert resolution.label == ""
    assert empty.ok is True


def test_resolve_frame_by_url_is_case_insensitive():
    page = _page_with_frames()
    resolution = resolve_frame(page, ActionFrame.from_dict({"url_contains": "FRAME-TWO"}))

    assert resolution.ok is True
    assert resolution.frame is not None
    assert resolution.frame.url == "https://cdn.other.local/frame-two.html"
    assert resolution.index == 1
    assert resolution.label == "https://cdn.other.local/frame-two.html"


def test_resolve_frame_by_index_and_out_of_range():
    page = _page_with_frames()
    ok = resolve_frame(page, ActionFrame.from_dict({"index": 0}))
    missing = resolve_frame(page, ActionFrame.from_dict({"index": 5}))
    no_frame = resolve_frame(page, ActionFrame.from_dict({"url_contains": "absent"}))

    assert ok.ok is True and ok.frame is page.subframes[0]
    assert missing.ok is False and missing.error_code == FRAME_NOT_FOUND
    assert no_frame.ok is False and no_frame.error_code == FRAME_NOT_FOUND
    assert "absent" in no_frame.detail


def test_resolve_frame_survives_broken_page():
    class BrokenPage:
        @property
        def main_frame(self):
            raise RuntimeError("closed")

    resolution = resolve_frame(BrokenPage(), None)

    assert resolution.ok is False
    assert resolution.error_code == FRAME_NOT_FOUND


# --------------------------------------------------------------------------- #
# locate_target
# --------------------------------------------------------------------------- #


def test_locate_success_and_nth():
    page = FakePage(url="https://app.local/")
    page.add("button", id="go", classes=("btn",), text="提交")
    page.add("button", id="go2", classes=("btn",), text="再提交")
    target = ActionTarget.from_dict({"locator": ".btn", "nth": 1})

    result = _run(locate_target(page, target, timeout_ms=50))

    assert result.ok is True
    assert result.match is not None
    assert result.match.index == 1
    assert result.match.text == "再提交"
    assert result.match.matched_by == "css"
    assert result.spec is not None and result.spec.kind == "css"
    assert result.attempts == 1


def test_locate_nth_out_of_range_fails():
    page = FakePage(url="https://app.local/")
    page.add("button", id="go", text="提交")
    clock = FakeClock()
    page.clock = clock
    target = ActionTarget.from_dict({"locator": "#go", "nth": 4})

    result = _run(
        locate_target(page, target, timeout_ms=20, poll_interval_ms=10, now=clock)
    )

    assert result.ok is False
    assert result.error_code == LOCATOR_NOT_FOUND
    assert "nth=4" in result.detail
    assert result.attempts >= 2


def test_locate_falls_back_in_order():
    page = FakePage(url="https://app.local/")
    page.add("button", id="legacy", text="提交")
    target = ActionTarget.from_dict(
        {"locator": "#missing", "fallbacks": ["#also-missing", "#legacy"]}
    )

    result = _run(locate_target(page, target, timeout_ms=50))

    assert result.ok is True
    assert result.spec_index == 2
    assert result.match is not None and result.match.tag == "button"


def test_locate_invalid_locator_reports_locator_invalid():
    page = FakePage(url="https://app.local/")
    clock = FakeClock()
    page.clock = clock
    target = ActionTarget.from_dict({"locator": "css=button:has-text('满')"})

    result = _run(
        locate_target(page, target, timeout_ms=20, poll_interval_ms=10, now=clock)
    )

    assert result.ok is False
    assert result.error_code == LOCATOR_INVALID
    assert "E006" not in result.detail  # 说明里给的是原始写法和人类可读原因


def test_locate_empty_target_is_invalid():
    page = FakePage(url="https://app.local/")

    result = _run(locate_target(page, None))

    assert result.ok is False
    assert result.error_code == LOCATOR_INVALID
    assert "target 为空" in result.detail


def test_locate_timeout_reports_attempts():
    page = FakePage(url="https://app.local/")
    clock = FakeClock()
    page.clock = clock
    target = ActionTarget.from_dict({"locator": "#absent"})

    result = _run(
        locate_target(page, target, timeout_ms=30, poll_interval_ms=10, now=clock)
    )

    assert result.ok is False
    assert result.error_code == LOCATOR_NOT_FOUND
    assert result.attempts >= 3
    assert result.elapsed_ms >= 20


def test_locate_scrolls_into_view_and_remeasures():
    page = FakePage(url="https://app.local/")
    element = page.add("button", id="far", text="远处按钮")
    element.y = 2000.0
    target = ActionTarget.from_dict({"locator": "#far", "timeout_ms": 100})

    result = _run(locate_target(page, target, timeout_ms=50))

    assert result.ok is True
    assert result.match is not None
    assert result.match.y == pytest.approx(200.0)
    assert result.match.in_viewport is True


def test_locate_cross_origin_frame_returns_cross_origin_frame():
    page = FakePage(url="https://app.local/main.html")
    page.add_frame(
        FakeFrame(
            url="https://cdn.other.local/frame.html",
            cross_origin=True,
            evaluate_raises=True,
        )
    )
    target = ActionTarget.from_dict(
        {"locator": "#inside", "frame": {"url_contains": "other.local"}}
    )

    result = _run(locate_target(page, target, timeout_ms=50))

    assert result.ok is False
    assert result.error_code == CROSS_ORIGIN_FRAME
    assert result.frame_label == "https://cdn.other.local/frame.html"


def test_locate_inside_same_origin_frame():
    page = FakePage(url="https://app.local/main.html")
    frame = page.add_frame(FakeFrame(url="https://app.local/frame.html"))
    frame.add("button", id="inside", text="帧内按钮")
    target = ActionTarget.from_dict(
        {"locator": "#inside", "frame": {"url_contains": "frame.html"}}
    )

    result = _run(locate_target(page, target, timeout_ms=50))

    assert result.ok is True
    assert result.frame is frame
    assert result.frame_label == "https://app.local/frame.html"
    assert result.match is not None and result.match.tag == "button"


def test_locate_frame_not_found():
    page = FakePage(url="https://app.local/main.html")
    clock = FakeClock()
    page.clock = clock
    target = ActionTarget.from_dict(
        {"locator": "#inside", "frame": {"url_contains": "missing.html"}}
    )

    result = _run(
        locate_target(page, target, timeout_ms=20, poll_interval_ms=10, now=clock)
    )

    assert result.ok is False
    assert result.error_code == FRAME_NOT_FOUND


def test_locate_visible_filter_and_text_exact():
    page = FakePage(url="https://app.local/")
    page.add("button", id="hidden", text="提交", visible=False)
    page.add("span", id="label", text="提交")
    text_target = ActionTarget.from_dict({"locator": "text=提交"})
    css_target = ActionTarget.from_dict({"locator": "#hidden"})

    text_result = _run(locate_target(page, text_target, timeout_ms=30))
    css_result = _run(locate_target(page, css_target, timeout_ms=30))

    assert text_result.ok is True
    assert text_result.match is not None and text_result.match.tag == "span"
    assert css_result.ok is False
    assert css_result.error_code == LOCATOR_NOT_FOUND
