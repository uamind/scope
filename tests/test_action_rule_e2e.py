"""Action Rules v2 端到端测试（计划书 10.3 节）。

用 127.0.0.1 上的 http.server 提供 tests/fixtures/action_rule_pages/ 静态页，
配 fake 驱动页模拟浏览器交互：零真实网络（只用回环地址）、零真浏览器。

覆盖计划书 10.3 的 8 个场景：
1. 主文档按钮点击 -> 文本变化 -> assert 通过
2. 输入框 fill -> 提交 -> URL 变化
3. 同源 iframe 按钮点击
4. 条件弹窗：存在则关闭，不存在则跳过
5. 选择器缺失 -> fallback（AI 流程被调用一次）
6. 预算超限 -> failed（不进入 AI）
7. 坏 JSON -> last-good，规则仍可命中
8. 热加载：改文件后下一次访问使用新规则
"""

from __future__ import annotations

import asyncio
import functools
import json
import threading
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_action_rule_fakes import build_page, same_origin

from libs.action_rule_engine import TraceWriter, run_action_rule
from libs.automation_models import AutomationHandlerContext, AutomationRule
from libs.automation_rule_loader import (
    clear_rule_cache,
    load_rules,
    load_rules_with_report,
)

PAGES_DIR = Path(__file__).parent / "fixtures" / "action_rule_pages"


class _QuietHandler(SimpleHTTPRequestHandler):
    """只服务静态 fixture，不写访问日志（避免污染测试输出）。"""

    def log_message(self, *_args) -> None:
        return


class StaticSite:
    """回环地址上的静态站点（http.server），端口由系统分配。"""

    def __init__(self, directory: Path = PAGES_DIR) -> None:
        handler = functools.partial(_QuietHandler, directory=str(directory))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def url(self, path: str) -> str:
        return f"{self.base}{path}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)


def _fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.read().decode("utf-8")


@pytest.fixture()
def site():
    server = StaticSite()
    _fetch(server.url("/main.html"))  # 等服务器就绪
    yield server
    server.close()


@pytest.fixture()
def cross_site():
    server = StaticSite()
    _fetch(server.url("/frame.html"))
    yield server
    server.close()


def _page(site: StaticSite, path: str, *, cross: StaticSite | None = None):
    html = _fetch(site.url(path))
    html = html.replace("{{CROSS_BASE}}", cross.base if cross else "")
    page_url = site.url(path)

    def frame_loader(frame_url: str):
        return _fetch(frame_url), frame_url, not same_origin(page_url, frame_url)

    return build_page(html, url=page_url, frame_loader=frame_loader)


def _rule(name, actions, **overrides):
    payload = {
        "name": name,
        "schema_version": 2,
        "match": {"domain_patterns": [r"127\.0\.0\.1"], "dom_signatures": ["#x"]},
        "actions": actions,
        "trace": "off",
        "metadata": {"author": "qa", "status": "active"},
    }
    payload.update(overrides)
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def _run(rule, page, *, extra=None):
    context = AutomationHandlerContext(page=page, rule=rule, extra=dict(extra or {}))
    return asyncio.run(run_action_rule(context))


def _ai_calls(result) -> int:
    """按引擎契约：need_ai_fallback=True 表示调用方会跑一次 AI 流程。"""
    return 1 if result.need_ai_fallback else 0


def _clicked_ids(page) -> list[str]:
    return [element.id for element in page.elements if element.clicked]


# --------------------------------------------------------------------------- #
# 1 / 2：主文档点击与填写
# --------------------------------------------------------------------------- #


def test_main_document_click_then_assert(site):
    page = _page(site, "/main.html")
    rule = _rule(
        "main-click",
        [
            {
                "action": "click",
                "target": {"locator": "#submit", "fallbacks": ["text=提交"]},
            },
            {
                "action": "assert",
                "text_contains": "已提交",
                "timeout_ms": 500,
            },
        ],
    )

    result = _run(rule, page)

    assert result.handled is True
    assert result.detail == "action_rule:main-click"
    assert _clicked_ids(page) == ["submit"]
    assert len(page.clicks) == 1


def test_fill_then_submit_changes_url(site):
    page = _page(site, "/form.html")
    rule = _rule(
        "form-fill",
        [
            {
                "action": "fill",
                "target": {"locator": "#phone", "fallbacks": ["css=[name='phone']"]},
                "value": "13800000000",
                "submit": True,
            },
            {"action": "click", "target": {"locator": "#send"}},
            {"action": "assert", "url_contains": "/done.html", "timeout_ms": 500},
            {"action": "assert", "text_contains": "表单已提交", "timeout_ms": 500},
        ],
    )

    result = _run(rule, page)

    assert result.handled is True
    assert page.find_by_id("phone").value == "13800000000"
    assert page.url.endswith("/done.html")
    assert page.navigations == []


# --------------------------------------------------------------------------- #
# 3：iframe（同源 / 跨域降级）
# --------------------------------------------------------------------------- #


def test_same_origin_iframe_click_uses_offset(site):
    page = _page(site, "/frame_host.html")
    frame = page.subframes[0]
    rule = _rule(
        "iframe-click",
        [
            {
                "action": "click",
                "target": {
                    "locator": "#frame-btn",
                    "frame": {"url_contains": "frame.html"},
                },
            },
            {
                "action": "assert",
                "target": {
                    "locator": "#frame-btn",
                    "frame": {"url_contains": "frame.html"},
                },
                "timeout_ms": 500,
            },
        ],
    )

    result = _run(rule, page)

    assert result.handled is True
    assert [element.id for element in frame.elements if element.clicked] == [
        "frame-btn"
    ]
    # 帧内中心 (70, 35) + iframe 偏移 (300, 120)
    assert page.clicks == [
        {"x": 370.0, "y": 155.0, "button": "left", "click_count": 1}
    ]


def test_cross_origin_iframe_degrades_to_in_frame_js_click(site, cross_site, tmp_path: Path):
    page = _page(site, "/cross_frame_host.html", cross=cross_site)
    frame = page.subframes[0]
    trace = TraceWriter(rule="cross", mode="full", host="127.0.0.1", base_dir=tmp_path)
    rule = _rule(
        "cross-click",
        [
            {
                "action": "click",
                "target": {
                    "locator": "#frame-btn",
                    "frame": {"url_contains": "frame.html"},
                },
            }
        ],
    )

    result = _run(rule, page, extra={"trace": trace})

    assert result.handled is True
    assert [element.id for element in frame.elements if element.clicked] == [
        "frame-btn"
    ]
    assert page.clicks == []  # 偏移不可用：没有真实鼠标点击
    trace.close()
    rows = [
        json.loads(line)
        for line in trace.path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    step = next(row for row in rows if row["event"] == "step")
    assert step["untrusted"] is True
    assert step["data"]["degraded"] == "in_frame_js_click"


def test_cross_origin_frame_unreadable_falls_back(site, cross_site):
    """nodriver 式 OOPIF：帧内 evaluate 抛 DriverError -> cross_origin_frame -> 回退。"""
    page = _page(site, "/cross_frame_host.html", cross=cross_site)
    frame = page.subframes[0]
    frame.evaluate_raises = True
    rule = _rule(
        "cross-unreadable",
        [
            {
                "action": "click",
                "target": {
                    "locator": "#frame-btn",
                    "frame": {"url_contains": "frame.html"},
                },
            }
        ],
    )

    result = _run(rule, page)

    assert result.handled is False
    assert result.error == "cross_origin_frame"
    assert _ai_calls(result) == 1
    assert page.clicks == []


# --------------------------------------------------------------------------- #
# 4：条件弹窗
# --------------------------------------------------------------------------- #


def _popup_rule():
    return _rule(
        "popup-close",
        [
            {
                "action": "if",
                "condition": {
                    "target": {"locator": "#popup", "timeout_ms": 300}
                },
                "then": [
                    {"action": "click", "target": {"locator": "#popup-close"}},
                    {
                        "action": "wait_for",
                        "target": {"locator": "#popup"},
                        "state": "hidden",
                        "timeout_ms": 300,
                    },
                ],
                "else": [{"action": "wait_ms", "ms": 1}],
            }
        ],
    )


def test_conditional_popup_present_is_closed(site):
    page = _page(site, "/popup_present.html")
    rule = _popup_rule()

    result = _run(rule, page)

    assert result.handled is True
    popup = page.find_by_id("popup")
    assert popup is None  # remove 效果把它从可见元素表移除
    assert "popup-close" in _clicked_ids(page)


def test_conditional_popup_absent_is_skipped(site):
    page = _page(site, "/popup_absent.html")
    rule = _popup_rule()

    result = _run(rule, page)

    assert result.handled is True
    assert page.clicks == []
    assert _clicked_ids(page) == []


# --------------------------------------------------------------------------- #
# 5 / 6：fallback 与预算
# --------------------------------------------------------------------------- #


def test_missing_selector_uses_fallback(site):
    page = _page(site, "/fallback.html")
    rule = _rule(
        "fallback",
        [
            {
                "action": "click",
                "target": {
                    "locator": "#submit-v2",
                    "fallbacks": ["#legacy-submit"],
                    "timeout_ms": 300,
                },
            }
        ],
    )

    result = _run(rule, page)

    assert result.handled is True
    assert _clicked_ids(page) == ["legacy-submit"]


def test_missing_everything_falls_back_to_ai_once(site):
    page = _page(site, "/missing.html")
    rule = _rule(
        "fallback-miss",
        [
            {
                "action": "click",
                "target": {
                    "locator": "#submit-v2",
                    "fallbacks": ["#legacy-submit"],
                    "timeout_ms": 300,
                },
            }
        ],
    )

    result = _run(rule, page)

    assert result.handled is False
    assert result.error == "locator_not_found"
    assert _ai_calls(result) == 1
    assert page.clicks == []


def test_budget_exceeded_fails_without_ai(site):
    page = _page(site, "/budget.html")
    rule = _rule(
        "budget",
        [
            {"action": "click", "target": {"locator": "#a"}},
            {"action": "click", "target": {"locator": "#b"}},
        ],
        limits={"max_clicks": 1},
    )

    result = _run(rule, page)

    assert result.handled is False
    assert result.error == "budget_exceeded"
    assert _ai_calls(result) == 0
    assert len(page.clicks) == 1


# --------------------------------------------------------------------------- #
# 7 / 8：last-good 与热加载
# --------------------------------------------------------------------------- #


def _file_rule(name, selector, effect_text):
    return {
        "name": name,
        "enabled": True,
        "schema_version": 2,
        "match": {"domain_patterns": [r"127\.0\.0\.1"], "dom_signatures": [selector]},
        "actions": [{"action": "click", "target": {"locator": selector}}],
        # trace 必须关掉：e2e 不能往仓库的 automation_rules/traces 写文件
        "trace": "off",
        "metadata": {"author": "qa", "status": "active"},
    }


def test_bad_json_keeps_last_good_rules(site, tmp_path: Path):
    clear_rule_cache()
    path = tmp_path / "rules.json"
    path.write_text(
        json.dumps({"schema_version": 2, "rules": [_file_rule("good", "#submit", "已提交")]}),
        encoding="utf-8",
    )
    rules = load_rules(path)
    assert [rule.name for rule in rules] == ["good"]

    path.write_text("{ broken json", encoding="utf-8")
    fallback_rules, report = load_rules_with_report(path)

    assert report.last_good is True
    assert [rule.name for rule in fallback_rules] == ["good"]

    page = _page(site, "/main.html")
    result = _run(fallback_rules[0], page)
    assert result.handled is True
    assert _clicked_ids(page) == ["submit"]
    clear_rule_cache()


def test_hot_reload_uses_new_rule_without_restart(site, tmp_path: Path):
    clear_rule_cache()
    path = tmp_path / "rules.json"
    path.write_text(
        json.dumps(
            {"schema_version": 2, "rules": [_file_rule("click-old", "#old", "旧规则命中")]}
        ),
        encoding="utf-8",
    )
    old_rules = load_rules(path)
    old_page = _page(site, "/hot_reload.html")
    assert _run(old_rules[0], old_page).handled is True
    assert _clicked_ids(old_page) == ["old"]

    # 改文件后下一次访问即生效（load_rules 每次都重新读盘）
    path.write_text(
        json.dumps(
            {"schema_version": 2, "rules": [_file_rule("click-new", "#new", "新规则命中")]}
        ),
        encoding="utf-8",
    )
    new_rules = load_rules(path)
    assert [rule.name for rule in new_rules] == ["click-new"]

    new_page = _page(site, "/hot_reload.html")
    assert _run(new_rules[0], new_page).handled is True
    assert _clicked_ids(new_page) == ["new"]
    assert [element.id for element in old_page.elements if element.clicked] == ["old"]
    clear_rule_cache()
