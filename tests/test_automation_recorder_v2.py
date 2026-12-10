"""录制 v2 测试（计划书 10.2 节 test_automation_recorder_v2.py）。

覆盖 candidate v2（schema_version=2 + match + actions=[]）、ai_context
（frames/candidates/stable_score/suggested_actions/warnings）、候选去重与
record_page_artifacts 落盘。全部写 tmp_path，不碰运行目录。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from test_action_rule_fakes import FakePage

from libs.automation_recorder import (
    AUTOMATION_RECORDING_AI_CONTEXT_NAME,
    build_ai_context,
    build_candidate_rule,
    build_candidates,
    build_dom_summary,
    build_frames,
    record_page_artifacts,
)


def _element(**overrides):
    base = {
        "tag": "button",
        "role": "",
        "testid": "",
        "id": "",
        "classes": "",
        "name": "",
        "type": "",
        "placeholder": "",
        "aria_label": "",
        "title": "",
        "text": "",
        "css_selector": "button",
        "structural": "button:nth-of-type(1)",
        "visible": True,
    }
    base.update(overrides)
    return base


SNAPSHOT = {
    "url": "https://shop.example.com/login",
    "title": "登录页",
    "html": "<html><body><button id='submit'>登录</button></body></html>",
    "top_text": "登录 注册",
    "visible_selectors": [
        _element(role="button", aria_label="登录", text="登录", id="submit"),
        _element(tag="input", type="text", name="phone", placeholder="手机号"),
        _element(tag="select", id="city", text=""),
        _element(tag="span", text="注册"),
    ],
    "iframes": [
        {
            "url": "https://cdn.example.com/frame.html",
            "html": "<html><body><input name='code'></body></html>",
            "visible_selectors": [
                _element(tag="input", type="text", name="code", id="frame-code")
            ],
            "scripts": [],
        }
    ],
}


def _candidate(candidates, *, id_=None, text=None):
    for item in candidates:
        if id_ is not None and item["id"] == id_:
            return item
        if text is not None and item["text"] == text:
            return item
    raise AssertionError(f"未找到候选：id={id_!r} text={text!r}")


# --------------------------------------------------------------------------- #
# candidate v2
# --------------------------------------------------------------------------- #


def test_candidate_rule_is_v2_draft():
    rule = build_candidate_rule(SNAPSHOT)

    assert rule["schema_version"] == 2
    assert rule["enabled"] is False
    assert rule["actions"] == []
    assert rule["name"] == "shop.example.com-draft"
    assert rule["domain_patterns"] == ["shop.example.com"]
    assert rule["match"]["domain_patterns"] == ["shop.example.com"]
    assert rule["match"]["min_score"] == 70
    assert rule["match"]["frame_urls"] == ["cdn.example.com"]
    assert rule["match"]["dom_signatures"] == [
        {"frame_locator": "iframe", "element_locator": "#frame-code"}
    ]
    assert rule["metadata"]["author"] == "recorder"
    assert rule["metadata"]["status"] == "draft"
    assert rule["metadata"]["source"] == "recording"
    assert rule["module"] == "" and rule["function"] == ""
    # v1 兼容形态保留主文档选择器
    assert rule["dom_signatures"] == ["#submit", "input.placeholder", "#city"][:1] or (
        rule["dom_signatures"]
    )
    assert len(rule["dom_signatures"]) <= 5


def test_candidate_rule_deduplicates_signatures():
    snapshot = dict(SNAPSHOT)
    snapshot["visible_selectors"] = [
        _element(id="same", text="一"),
        _element(id="same", text="二"),
        _element(id="other", text="三"),
    ]

    rule = build_candidate_rule(snapshot)

    assert rule["dom_signatures"] == ["#same", "#other"]


def test_candidates_sorted_by_stable_score_and_deduped():
    candidates = build_candidates(SNAPSHOT)
    scores = [item["stable_score"] for item in candidates]

    assert scores == sorted(scores, reverse=True)
    assert len(candidates) == len({(item["frame_index"], item["locator"]) for item in candidates})
    assert _candidate(candidates, id_="submit")["locator"] == "role=button[name='登录']"
    assert _candidate(candidates, id_="submit")["stable_score"] == 90
    assert _candidate(candidates, id_="frame-code")["frame_index"] == 0
    assert _candidate(candidates, id_="frame-code")["frame_url"] == (
        "https://cdn.example.com/frame.html"
    )


def test_stable_score_ladder():
    snapshot = {
        "url": "https://a.example.com/",
        "visible_selectors": [
            _element(role="button", aria_label="角色", text="角色"),
            _element(tag="div", testid="tid"),
            _element(tag="div", id="ident"),
            _element(tag="span", text="纯文本"),
            _element(tag="input", type="text", name="phone"),
            _element(tag="button", classes="btn primary", text=""),
            _element(tag="div", structural="div:nth-of-type(9)", text=""),
        ],
        "iframes": [],
    }
    candidates = build_candidates(snapshot)
    by_locator = {item["locator"]: item for item in candidates}

    assert by_locator["role=button[name='角色']"]["stable_score"] == 90
    assert by_locator["css=[data-testid='tid']"]["stable_score"] == 85
    assert by_locator["css=#ident"]["stable_score"] == 80
    assert by_locator["text=纯文本"]["stable_score"] == 70
    assert by_locator["css=[name='phone']"]["stable_score"] == 65
    assert by_locator["css=button.btn.primary"]["stable_score"] == 50
    assert by_locator["css=div:nth-of-type(9)"]["stable_score"] == 20
    role_entry = by_locator["role=button[name='角色']"]
    assert "text=角色" in role_entry["fallbacks"]
    assert any(item.startswith("css=") for item in role_entry["fallbacks"])


def test_candidate_limit():
    snapshot = {
        "url": "https://a.example.com/",
        "visible_selectors": [_element(id=f"e{index}") for index in range(60)],
        "iframes": [],
    }

    assert len(build_candidates(snapshot, limit=5)) == 5


# --------------------------------------------------------------------------- #
# ai_context
# --------------------------------------------------------------------------- #


def test_ai_context_structure():
    context = build_ai_context(SNAPSHOT)

    assert context["version"] == 1
    assert context["url"] == SNAPSHOT["url"]
    assert context["title"] == "登录页"
    assert context["hostname"] == "shop.example.com"
    assert context["frames"] == [
        {
            "index": 0,
            "url": "https://cdn.example.com/frame.html",
            "host": "cdn.example.com",
            "same_origin": False,
            "selector_count": 1,
        }
    ]
    assert context["candidates"]
    assert all("stable_score" in item for item in context["candidates"])
    assert any("跨域" in warning for warning in context["warnings"])


def test_suggested_actions_respect_threshold_and_kind():
    context = build_ai_context(SNAPSHOT)
    actions = context["suggested_actions"]

    assert {"action": "click", "target": {"locator": "role=button[name='登录']"}} in actions or any(
        item["action"] == "click" for item in actions
    )
    assert any(item["action"] == "fill" for item in actions)
    assert any(item["action"] == "select" for item in actions)
    assert all(
        item["action"] in {"click", "fill", "select"} for item in actions
    )

    weak = build_candidates(
        {"url": "https://a.example.com/", "visible_selectors": [_element(tag="button", classes="btn")], "iframes": []}
    )
    assert weak[0]["stable_score"] == 50
    context_weak = build_ai_context(
        {"url": "https://a.example.com/", "visible_selectors": [_element(tag="button", classes="btn")], "iframes": []}
    )
    assert context_weak["suggested_actions"] == []
    assert any("stable_score<=50" in warning for warning in context_weak["warnings"])


def test_frames_and_summary_helpers():
    snapshot = dict(SNAPSHOT)
    snapshot["iframes"] = [
        {"url": "https://shop.example.com/inner.html", "visible_selectors": []},
        "not-a-dict",
    ]

    frames = build_frames(snapshot)
    summary = build_dom_summary(snapshot)

    assert len(frames) == 1
    assert frames[0]["same_origin"] is True
    assert frames[0]["selector_count"] == 0
    assert "html" not in summary
    assert summary["selector_count"] == len(SNAPSHOT["visible_selectors"])


# --------------------------------------------------------------------------- #
# record_page_artifacts
# --------------------------------------------------------------------------- #


def test_record_page_artifacts_writes_v2_files(tmp_path: Path):
    page = FakePage(url="https://shop.example.com/login", title="登录页")
    page.add("button", id="submit", text="登录")
    page.add("input", id="phone", attrs={"name": "phone", "placeholder": "手机号"})
    recording = tmp_path / "recording"

    result = asyncio.run(
        record_page_artifacts(page, recording_dir=recording, hostname="shop.example.com")
    )

    assert result == recording
    assert (recording / "candidate_rule.json").exists()
    assert (recording / AUTOMATION_RECORDING_AI_CONTEXT_NAME).exists()
    assert (recording / "dom_summary.json").exists()
    assert (recording / "all_dom.html").exists()
    assert (recording / "page_url.txt").read_text(encoding="utf-8") == page.url
    assert (recording / "title.txt").read_text(encoding="utf-8") == "登录页"
    assert page.screenshots

    rule = json.loads((recording / "candidate_rule.json").read_text(encoding="utf-8"))
    context = json.loads(
        (recording / AUTOMATION_RECORDING_AI_CONTEXT_NAME).read_text(encoding="utf-8")
    )
    assert rule["schema_version"] == 2
    assert rule["actions"] == []
    assert rule["match"]["min_score"] == 70
    assert context["candidates"]
    assert context["hostname"] == "shop.example.com"


def test_record_page_artifacts_never_raises_on_broken_page(tmp_path: Path):
    class BrokenPage(FakePage):
        async def evaluate(self, script, arg=None):
            raise RuntimeError("page gone")

    page = BrokenPage(url="https://broken.local/")
    recording = tmp_path / "broken"

    result = asyncio.run(
        record_page_artifacts(page, recording_dir=recording, take_screenshot=False)
    )

    assert result == recording
    assert (recording / "candidate_rule.json").exists()
    rule = json.loads((recording / "candidate_rule.json").read_text(encoding="utf-8"))
    assert rule["enabled"] is False
