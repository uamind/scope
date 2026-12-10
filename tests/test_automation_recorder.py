"""automation_recorder 录制模式的单元测试。

覆盖目录构建、DOM 快照采集、摘要/候选规则生成以及防御式编排函数
record_page_artifacts。异步函数遵循本仓库既有约定：同步测试函数内用
asyncio.run(...) 驱动协程（项目未引入 pytest-asyncio，仅 anyio 插件）。
"""

import asyncio
import json

from config.configs import (
    AUTOMATION_RECORDING_CANDIDATE_RULE_NAME,
    AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME,
    AUTOMATION_RECORDING_DOM_SUMMARY_NAME,
    AUTOMATION_RECORDING_NOTES_NAME,
    AUTOMATION_RECORDING_PAGE_URL_NAME,
    AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME,
    AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME,
    AUTOMATION_RECORDING_TITLE_NAME,
    AUTOMATION_RECORDINGS_DIR_NAME,
)
from libs import automation_recorder
from libs.automation_recorder import (
    build_candidate_rule,
    build_dom_summary,
    build_recording_dir,
    capture_dom_snapshot,
    get_recordings_root,
    record_page_artifacts,
)

# --------------------------------------------------------------------------- #
# Fake page
# --------------------------------------------------------------------------- #


class FakePage:
    """浏览器驱动契约 DriverPage 桩，可独立控制各方法是否抛异常。

    录制模块只用契约成员：title / html / 正文全部经 evaluate（契约没有
    title() / content() / inner_text()），因此这里按脚本内容分派返回值。
    """

    def __init__(
        self,
        *,
        url="https://shop.example.com/login?x=1",
        title_value="登录页",
        content_value="<html><body>hello</body></html>",
        inner_text_value="正文文本",
        evaluate_value=None,
        title_raises=False,
        content_raises=False,
        inner_text_raises=False,
        evaluate_raises=False,
        screenshot_raises=False,
        frames=(),
    ):
        self.url = url
        self._title_value = title_value
        self._content_value = content_value
        self._inner_text_value = inner_text_value
        self._evaluate_value = (
            evaluate_value if evaluate_value is not None else _sample_selectors()
        )
        self._title_raises = title_raises
        self._content_raises = content_raises
        self._inner_text_raises = inner_text_raises
        self._evaluate_raises = evaluate_raises
        self._screenshot_raises = screenshot_raises
        self._frames = list(frames)
        self.screenshot_calls = []

    # --- DriverPage 契约成员 ---

    def frames(self):
        return list(self._frames)

    async def evaluate(self, script, arg=None):
        if script == automation_recorder._DOCUMENT_TITLE_SCRIPT:
            if self._title_raises:
                raise RuntimeError("boom title")
            return self._title_value
        if script == automation_recorder._DOCUMENT_HTML_SCRIPT:
            if self._content_raises:
                raise RuntimeError("boom content")
            return self._content_value
        if script == automation_recorder._BODY_TEXT_SCRIPT:
            if self._inner_text_raises:
                raise RuntimeError("boom inner_text")
            return self._inner_text_value
        if self._evaluate_raises:
            raise RuntimeError("boom evaluate")
        return self._evaluate_value

    async def screenshot(self, path=None, **_kwargs):
        if self._screenshot_raises:
            raise RuntimeError("boom screenshot")
        self.screenshot_calls.append(path)
        # 模拟真实截图：写出一个非空文件
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")


class FakeFrame:
    """契约 DriverFrame 桩：只有 url 与 evaluate。"""

    def __init__(self, url="https://frame.example.com/inner", html="<html>frame</html>"):
        self.url = url
        self._html = html
        self.evaluations = []

    async def evaluate(self, script, arg=None):
        self.evaluations.append((script, arg))
        if script == automation_recorder._DOCUMENT_HTML_SCRIPT:
            return self._html
        return []


class BrokenPage:
    """所有契约成员都抛异常，且 url 访问也抛异常。"""

    @property
    def url(self):
        raise RuntimeError("boom url")

    def frames(self):
        raise RuntimeError("boom frames")

    async def evaluate(self, script, arg=None):
        raise RuntimeError("boom evaluate")

    async def screenshot(self, path=None, **_kwargs):
        raise RuntimeError("boom screenshot")


def _sample_selectors():
    return [
        {
            "tag": "input",
            "id": "username",
            "classes": "form-control",
            "name": "username",
            "type": "text",
            "placeholder": "用户名",
            "text": "",
            "css_selector": "#username",
        },
        {
            "tag": "button",
            "id": "",
            "classes": "btn submit",
            "name": "",
            "type": "submit",
            "placeholder": "",
            "text": "登录",
            "css_selector": "button.btn.submit",
        },
        {
            "tag": "a",
            "id": "",
            "classes": "link",
            "name": "",
            "type": "",
            "placeholder": "",
            "text": "忘记密码",
            "css_selector": "a.link",
        },
        {
            "tag": "input",
            "id": "pw",
            "classes": "",
            "name": "password",
            "type": "password",
            "placeholder": "",
            "text": "",
            "css_selector": "#pw",
        },
        {
            "tag": "select",
            "id": "country",
            "classes": "",
            "name": "country",
            "type": "",
            "placeholder": "",
            "text": "",
            "css_selector": "#country",
        },
        {
            "tag": "textarea",
            "id": "comment",
            "classes": "",
            "name": "comment",
            "type": "",
            "placeholder": "",
            "text": "",
            "css_selector": "#comment",
        },
    ]


# --------------------------------------------------------------------------- #
# build_recording_dir / get_recordings_root
# --------------------------------------------------------------------------- #


def test_get_recordings_root_uses_running_path(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    root = get_recordings_root()
    assert root == tmp_path / AUTOMATION_RECORDINGS_DIR_NAME


def test_build_recording_dir_creates_host_timestamp(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    rec = build_recording_dir("shop.example.com")
    assert rec.exists()
    assert rec.is_dir()
    # {root}/{host}/{timestamp}/
    assert rec.parent.name == "shop.example.com"
    assert rec.parent.parent == tmp_path / AUTOMATION_RECORDINGS_DIR_NAME


def test_build_recording_dir_sanitizes_weird_hostname(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    rec = build_recording_dir("ho st/../好:*?<>|.com")
    # 危险字符被替换，但 CJK / 字母 / 点 / 短横线被保留
    host = rec.parent.name
    assert "/" not in host
    assert ":" not in host
    assert "好" in host
    assert "com" in host


def test_build_recording_dir_fallback_unknown_for_none(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    rec = build_recording_dir(None)
    assert rec.parent.name == "unknown"


def test_build_recording_dir_fallback_unknown_for_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    rec = build_recording_dir("   ")
    assert rec.parent.name == "unknown"


# --------------------------------------------------------------------------- #
# capture_dom_snapshot
# --------------------------------------------------------------------------- #


def test_capture_dom_snapshot_returns_all_keys():
    page = FakePage()
    snap = asyncio.run(capture_dom_snapshot(page))
    assert set(snap.keys()) == {
        "url",
        "title",
        "html",
        "visible_selectors",
        "top_text",
        "iframes",
    }
    assert snap["url"] == "https://shop.example.com/login?x=1"
    assert snap["title"] == "登录页"
    assert snap["html"] == "<html><body>hello</body></html>"
    assert isinstance(snap["visible_selectors"], list)
    assert len(snap["visible_selectors"]) == 6
    assert snap["top_text"] == "正文文本"


def test_capture_dom_snapshot_reads_iframes_through_contract_frames():
    """iframe 的 html 走契约 frames() + DriverFrame.evaluate（不再用 frame.content()）。"""
    main_frame = FakeFrame(url="https://shop.example.com/login?x=1")
    iframe = FakeFrame()
    page = FakePage(frames=[main_frame, iframe])

    snap = asyncio.run(capture_dom_snapshot(page))

    assert [item["url"] for item in snap["iframes"]] == [
        "https://frame.example.com/inner"
    ]
    assert snap["iframes"][0]["html"] == "<html>frame</html>"
    assert iframe.evaluations[0][0] == automation_recorder._DOCUMENT_HTML_SCRIPT
    assert main_frame.evaluations == []


def test_capture_dom_snapshot_tolerates_evaluate_raises():
    page = FakePage(evaluate_raises=True)
    snap = asyncio.run(capture_dom_snapshot(page))
    assert snap["visible_selectors"] == []
    # 其它字段照常采集
    assert snap["title"] == "登录页"
    assert snap["html"] == "<html><body>hello</body></html>"


def test_capture_dom_snapshot_independent_failures():
    page = FakePage(title_raises=True, content_raises=True)
    snap = asyncio.run(capture_dom_snapshot(page))
    # title / html 失败回退默认值，但 selectors / top_text 仍采集
    assert snap["title"] == ""
    assert snap["html"] == ""
    assert len(snap["visible_selectors"]) == 6
    assert snap["top_text"] == "正文文本"


def test_capture_dom_snapshot_truncates_top_text_to_500():
    page = FakePage(inner_text_value="x" * 1000)
    snap = asyncio.run(capture_dom_snapshot(page))
    assert len(snap["top_text"]) == 500


# --------------------------------------------------------------------------- #
# build_dom_summary
# --------------------------------------------------------------------------- #


def test_build_dom_summary_excludes_html_and_counts():
    page = FakePage()
    snap = asyncio.run(capture_dom_snapshot(page))
    summary = build_dom_summary(snap)
    assert "html" not in summary
    assert summary["selector_count"] == 6
    assert summary["hostname"] == "shop.example.com"
    assert summary["url"] == "https://shop.example.com/login?x=1"
    assert summary["title"] == "登录页"
    assert summary["visible_selectors"] == snap["visible_selectors"]


# --------------------------------------------------------------------------- #
# build_candidate_rule
# --------------------------------------------------------------------------- #


def test_build_candidate_rule_draft_fields():
    page = FakePage()
    snap = asyncio.run(capture_dom_snapshot(page))
    rule = build_candidate_rule(snap)
    assert rule["enabled"] is False
    assert rule["module"] == ""
    assert rule["function"] == ""
    assert rule["requires_sms"] is False
    assert rule["priority"] == 0
    assert rule["domain_patterns"] == ["shop.example.com"]
    assert rule["name"] == "shop.example.com-draft"
    # dom_signatures 至多 5 条
    assert len(rule["dom_signatures"]) <= 5
    assert all(isinstance(s, str) for s in rule["dom_signatures"])
    assert rule["metadata"]["source"] == "recording"
    assert rule["metadata"]["recorded_url"] == "https://shop.example.com/login?x=1"


def test_build_candidate_rule_empty_hostname():
    snap = {
        "url": "",
        "title": "",
        "html": "",
        "visible_selectors": [],
        "top_text": "",
    }
    rule = build_candidate_rule(snap)
    assert rule["domain_patterns"] == []
    assert rule["dom_signatures"] == []
    assert rule["enabled"] is False


# --------------------------------------------------------------------------- #
# record_page_artifacts
# --------------------------------------------------------------------------- #


def test_record_page_artifacts_writes_all_files(tmp_path):
    page = FakePage()
    rec_dir = tmp_path / "host" / "ts"
    result = asyncio.run(
        record_page_artifacts(page, hostname="shop.example.com", recording_dir=rec_dir)
    )
    assert result == rec_dir
    expected = [
        AUTOMATION_RECORDING_PAGE_URL_NAME,
        AUTOMATION_RECORDING_TITLE_NAME,
        AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME,
        AUTOMATION_RECORDING_DOM_SUMMARY_NAME,
        AUTOMATION_RECORDING_CANDIDATE_RULE_NAME,
        AUTOMATION_RECORDING_NOTES_NAME,
        AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME,
    ]
    for name in expected:
        assert (rec_dir / name).exists(), f"missing {name}"
    # dom_snapshot.json 是合法 JSON 且含 html
    snap = json.loads(
        (rec_dir / AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME).read_text(encoding="utf-8")
    )
    assert "html" in snap
    # candidate_rule.json 是合法 JSON 且为草稿
    rule = json.loads(
        (rec_dir / AUTOMATION_RECORDING_CANDIDATE_RULE_NAME).read_text(encoding="utf-8")
    )
    assert rule["enabled"] is False


def test_record_page_artifacts_phase_after_screenshot_name(tmp_path):
    page = FakePage()
    rec_dir = tmp_path / "host" / "ts"
    asyncio.run(record_page_artifacts(page, phase="after", recording_dir=rec_dir))
    assert (rec_dir / AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME).exists()
    assert not (rec_dir / AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME).exists()


def test_record_page_artifacts_screenshot_raises_still_returns_dir(tmp_path):
    page = FakePage(screenshot_raises=True)
    rec_dir = tmp_path / "host" / "ts"
    result = asyncio.run(record_page_artifacts(page, recording_dir=rec_dir))
    # 截图失败不应阻断，目录照常返回，其它文件照常写入
    assert result == rec_dir
    assert (rec_dir / AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME).exists()
    assert not (rec_dir / AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME).exists()


def test_record_page_artifacts_broken_page_never_raises(tmp_path):
    page = BrokenPage()
    rec_dir = tmp_path / "host" / "ts"
    # 整个 page 全部抛异常，函数绝不传播异常
    result = asyncio.run(record_page_artifacts(page, recording_dir=rec_dir))
    # 返回 Path 或 None，但不抛
    assert result is None or hasattr(result, "exists")


def test_record_page_artifacts_builds_dir_when_none(monkeypatch, tmp_path):
    monkeypatch.setattr(automation_recorder, "RUNNING_PATH", str(tmp_path))
    page = FakePage()
    result = asyncio.run(record_page_artifacts(page, hostname="shop.example.com"))
    assert result is not None
    assert result.exists()
    assert (result / AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME).exists()
    # 落在 recordings root 下
    assert (tmp_path / AUTOMATION_RECORDINGS_DIR_NAME) in result.parents
