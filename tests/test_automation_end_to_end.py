"""自动化热更新规则系统端到端回归测试。

覆盖四条主链路，确保任意一环改动后都能回归：

1. 命中链路：加载外部 JSON 规则 -> 采集真实页面签名（Playwright + file:// fixture）
   -> 匹配规则 -> 分发到处理器并优雅返回。
2. 未命中链路：页面缺少任何 dom_signatures 时匹配返回 None，调用方走 AI fallback。
3. 录制链路 smoke：测试访问录制模式对真实页面落盘 DOM/摘要/候选规则/截图。
4. 序列点击：多点验证码按题面顺序稳定排序。

异步测试遵循本仓库约定：同步测试函数内用 asyncio.run(...) 驱动协程
（项目未引入 pytest-asyncio）。需要真实浏览器的用例在缺少 Chrome 时自动 skip。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from libs.automation_dispatcher import dispatch_automation_handler
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationRule,
)
from libs.automation_recorder import record_page_artifacts
from libs.automation_rule_loader import load_rules
from libs.automation_rule_matcher import (
    collect_page_signature,
    match_automation_rule,
)
from libs.browser_paths import resolve_chrome_path
from libs.captcha_ordering import order_click_points
from libs.captcha_solver import Point
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "automation_rule_pages"
ECOMMERCE_HIT_HTML = FIXTURE_DIR / "ecommerce_hit.html"
NO_MATCH_HTML = FIXTURE_DIR / "no_match.html"


# --------------------------------------------------------------------------- #
# Playwright helpers（与 test_visual_html_workflows.py 保持一致的开关页方式）
# --------------------------------------------------------------------------- #


async def _open_fixture_page(html_path: Path):
    chrome_path = resolve_chrome_path()
    if not chrome_path:
        pytest.skip("未找到可用于 Playwright 的 Chrome/Chromium")
    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(
        headless=True,
        executable_path=chrome_path,
    )
    context = await browser.new_context(
        viewport={"width": 436, "height": 930},
        is_mobile=True,
        has_touch=True,
    )
    page = await context.new_page()
    await page.goto(html_path.as_uri(), wait_until="networkidle")
    return playwright, browser, context, page


async def _close_browser(playwright, browser):
    await browser.close()
    await playwright.stop()


class _PlaywrightContractPage:
    """把真实 Playwright Page 包成浏览器驱动契约 DriverPage（测试用适配器）。

    T3 的 Playwright 后端交付前，业务层已经只认 contract.py；这里用最小适配器
    把真实页面桥接到契约，e2e 用例因此仍然覆盖「真浏览器 + 契约业务代码」。
    只实现本文件用到的成员：url / frames() / main_frame / evaluate / screenshot。
    """

    def __init__(self, page):
        self._page = page

    @property
    def url(self):
        return self._page.url

    def frames(self):
        return [_PlaywrightContractFrame(frame) for frame in self._page.frames]

    @property
    def main_frame(self):
        return _PlaywrightContractFrame(self._page.main_frame)

    async def evaluate(self, js, arg=None):
        return await self._page.evaluate(js, arg)

    async def screenshot(self, path=None, type="png", quality=None, full_page=False):
        kwargs = {"type": type, "full_page": full_page, "scale": "css"}
        if path is not None:
            kwargs["path"] = path
        if type in ("jpeg", "jpg") and quality is not None:
            kwargs["quality"] = quality
        return await self._page.screenshot(**kwargs)


class _PlaywrightContractFrame:
    """契约 DriverFrame 的最小适配器（url + evaluate）。"""

    def __init__(self, frame):
        self._frame = frame

    @property
    def url(self):
        return self._frame.url

    async def evaluate(self, js, arg=None):
        return await self._frame.evaluate(js, arg)


def _ecommerce_rules() -> list[AutomationRule]:
    """命中链路使用的规则集：电商规则靠 dom_signatures 命中（file:// 无 hostname）。"""
    return [
        AutomationRule(
            name="ecommerce_e2e",
            enabled=True,
            priority=10,
            domain_patterns=[],
            dom_signatures=[".cart-button", "#checkout"],
            module="handlers.handler",
            function="ecommerce_process",
        ),
        AutomationRule(
            name="captcha_e2e",
            enabled=True,
            priority=20,
            domain_patterns=[],
            dom_signatures=[".captcha-frame", "#verify-slider"],
            module="handlers.handler",
            function="captcha_process",
        ),
    ]


# --------------------------------------------------------------------------- #
# 1. 命中链路：load -> collect -> match -> dispatch
# --------------------------------------------------------------------------- #


def test_end_to_end_rule_hit_routes_to_handler():
    async def scenario():
        playwright, browser, _context, page = await _open_fixture_page(
            ECOMMERCE_HIT_HTML
        )
        try:
            rules = _ecommerce_rules()
            signature = await collect_page_signature(
                _PlaywrightContractPage(page), rules
            )

            # 电商特征选择器应被命中，验证码选择器不应命中
            assert ".cart-button" in signature.matched_selectors
            assert "#checkout" in signature.matched_selectors
            assert "#verify-slider" not in signature.matched_selectors

            matched = match_automation_rule(signature, rules)
            assert matched is not None
            # 电商规则两选择器命中(score=20)优于验证码规则(0)，priority 不参与（仅命中者排序）
            assert matched.name == "ecommerce_e2e"

            context = AutomationHandlerContext(
                page=page,
                rule=matched,
                signature=signature,
            )
            result = await dispatch_automation_handler(context)
            # 骨架处理器优雅回退（不抛异常、不阻断），证明分发链路打通
            assert result.need_ai_fallback is True
            assert result.handled is False
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_end_to_end_priority_wins_when_both_match():
    """当两条规则都命中时，priority 高者胜出。"""

    async def scenario():
        playwright, browser, _context, page = await _open_fixture_page(
            ECOMMERCE_HIT_HTML
        )
        try:
            # 让验证码规则也用电商页面的选择器，使两者同时命中
            rules = [
                AutomationRule(
                    name="low_priority",
                    enabled=True,
                    priority=10,
                    dom_signatures=[".cart-button"],
                    module="handlers.handler",
                    function="ecommerce_process",
                ),
                AutomationRule(
                    name="high_priority",
                    enabled=True,
                    priority=99,
                    dom_signatures=[".cart-button"],
                    module="handlers.handler",
                    function="ecommerce_process",
                ),
            ]
            signature = await collect_page_signature(
                _PlaywrightContractPage(page), rules
            )
            matched = match_automation_rule(signature, rules)
            assert matched is not None
            assert matched.name == "high_priority"
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 2. 未命中链路：match -> None -> AI fallback
# --------------------------------------------------------------------------- #


def test_end_to_end_no_match_falls_back_to_ai():
    async def scenario():
        playwright, browser, _context, page = await _open_fixture_page(NO_MATCH_HTML)
        try:
            rules = _ecommerce_rules()
            signature = await collect_page_signature(
                _PlaywrightContractPage(page), rules
            )
            # 普通页面不含任何规则特征选择器
            assert signature.matched_selectors == []

            matched = match_automation_rule(signature, rules)
            assert matched is None  # 调用方据此走传统 AI 流程
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# 3. 录制链路 smoke：真实页面落盘产物
# --------------------------------------------------------------------------- #


def test_end_to_end_recording_writes_artifacts(tmp_path):
    async def scenario():
        playwright, browser, _context, page = await _open_fixture_page(
            ECOMMERCE_HIT_HTML
        )
        try:
            rec_dir = await record_page_artifacts(
                _PlaywrightContractPage(page),
                hostname="ecommerce-e2e",
                phase="before",
                recording_dir=tmp_path / "rec",
                take_screenshot=True,
            )
            assert rec_dir is not None
            assert rec_dir.exists()

            # 关键产物齐备
            dom_snapshot = rec_dir / "dom_snapshot.json"
            dom_summary = rec_dir / "dom_summary.json"
            candidate_rule = rec_dir / "candidate_rule.json"
            assert dom_snapshot.exists()
            assert dom_summary.exists()
            assert candidate_rule.exists()
            assert (rec_dir / "page_url.txt").exists()
            assert (rec_dir / "title.txt").exists()
            assert (rec_dir / "notes.md").exists()
            assert (rec_dir / "screenshot_before_pause.png").exists()

            # 候选规则草稿默认禁用、且采集到可见交互元素
            draft = json.loads(candidate_rule.read_text(encoding="utf-8"))
            assert draft["enabled"] is False
            assert draft["module"] == ""
            assert draft["function"] == ""
            assert isinstance(draft["dom_signatures"], list)
            assert draft["metadata"]["source"] == "recording"

            # DOM 摘要采集到电商页的可见交互元素
            summary = json.loads(dom_summary.read_text(encoding="utf-8"))
            assert summary["selector_count"] >= 1
        finally:
            await _close_browser(playwright, browser)

    asyncio.run(scenario())


def test_recording_never_raises_on_broken_page(tmp_path):
    """录制是纯旁路逻辑：即便页面对象损坏也绝不抛异常。"""

    class _BrokenPage:
        """所有契约成员都抛异常：录制必须降级而不是向外抛。"""

        url = "https://broken.example.com/p"

        def frames(self):
            raise RuntimeError("boom frames")

        async def evaluate(self, _script, arg=None):
            raise RuntimeError("boom evaluate")

        async def screenshot(self, **_kwargs):
            raise RuntimeError("boom screenshot")

    rec_dir = asyncio.run(
        record_page_artifacts(
            _BrokenPage(),
            hostname="broken.example.com",
            recording_dir=tmp_path / "broken",
            take_screenshot=True,
        )
    )
    # 即使所有页面交互失败，目录与基础产物仍应落盘，且不抛异常
    assert rec_dir is not None
    assert rec_dir.exists()
    assert (rec_dir / "dom_snapshot.json").exists()
    assert (rec_dir / "candidate_rule.json").exists()


# --------------------------------------------------------------------------- #
# 4. 序列点击：多点验证码按题面顺序稳定排序
# --------------------------------------------------------------------------- #


def test_ordered_clicks_sort_by_question_order():
    points = [
        Point(x=10, y=10),  # 题面顺序 3
        Point(x=20, y=20),  # 题面顺序 1
        Point(x=30, y=30),  # 题面顺序 2
    ]
    ordered = order_click_points(
        points,
        labels=["丙", "甲", "乙"],
        orders=[3, 1, 2],
    )
    assert [c.point for c in ordered] == [
        Point(x=20, y=20),
        Point(x=30, y=30),
        Point(x=10, y=10),
    ]
    assert [c.label for c in ordered] == ["甲", "乙", "丙"]


def test_ordered_clicks_fallback_to_recognition_order_when_partial():
    """顺序信息不完整时保留识别原始顺序，避免点击错乱。"""
    points = [Point(x=1, y=1), Point(x=2, y=2), Point(x=3, y=3)]
    ordered = order_click_points(points, orders=[2, None, 1])
    # 非全部有效 order -> 原始顺序
    assert [c.point for c in ordered] == points


# --------------------------------------------------------------------------- #
# 5. 外部 JSON 规则加载（命中/损坏容错）
# --------------------------------------------------------------------------- #


def test_load_rules_from_external_json(tmp_path):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "name": "shop",
                        "enabled": True,
                        "priority": 5,
                        "dom_signatures": [".cart-button"],
                        "module": "handlers.handler",
                        "function": "ecommerce_process",
                    },
                    {
                        # 无 name -> 跳过
                        "enabled": True,
                        "dom_signatures": [".x"],
                    },
                    {
                        # 不可用（无匹配条件）-> 跳过
                        "name": "empty",
                        "enabled": True,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rules = load_rules(rules_file, create_if_missing=False)
    assert [r.name for r in rules] == ["shop"]


def test_load_rules_broken_json_returns_empty(tmp_path):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text("{ not valid json ", encoding="utf-8")
    # 损坏文件不抛异常、返回空列表，调用方据此全部走 AI fallback
    assert load_rules(rules_file, create_if_missing=False) == []
