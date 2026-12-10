"""引擎访问编排与自动化编排单元测试（计划书 §8 Task 3）。

覆盖：
- 低停留=0 的测试模式分支（固定 TEST_MODE_SLEEP_SECONDS 节奏，取消后退出）；
- 多轮访问：首轮复用 page、后续新建 page、逐轮写报告、停留扣除自动化耗时；
- 取消：开始前取消、访问中取消、自动化失败三种路径；
- report 落盘结构与 trace 目录注入；
- TaskContext 不可变；
- 引擎三个模块 import 后 sys.modules 无 PySide6，也不 import libs.KunScan。
"""

import asyncio
import json
import subprocess
import sys
import textwrap
import types
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

import libs.kunkun_engine.automation as engine_automation
import libs.kunkun_engine.visit as engine_visit
from libs.kunkun_engine.automation import (
    AutomationRunner,
    wait_page_ready_for_automation,
)
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.visit import (
    VisitDeps,
    goto_page_until_stable,
    perform_page_visit_sequence,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class FakePage:
    """最小浏览器驱动契约 DriverPage 桩，只实现访问编排用到的成员。"""

    def __init__(self, name: str = "page", *, screenshot_error: bool = False) -> None:
        self.name = name
        self.closed = 0
        self.evaluations: list[str] = []
        self.screenshots: list[str] = []
        self.navigations: list[dict[str, object]] = []
        self.selectors: list[tuple[str, str, int | None]] = []
        self.load_states: list[tuple[str, int | None]] = []
        self.body_visible_timeouts: list[int | None] = []
        self.waits: list[int] = []
        self._screenshot_error = screenshot_error
        self.trace_dir: str | None = None

    def __setattr__(self, name: str, value: object) -> None:
        if name == "_kunkun_trace_dir":
            object.__setattr__(self, "trace_dir", value)
        object.__setattr__(self, name, value)

    # --- DriverPage 契约成员 ---
    @property
    def url(self) -> str:
        return str(self.navigations[-1]["url"]) if self.navigations else ""

    async def navigate(
        self, url: str, wait_until: str = "domcontentloaded", timeout_ms: int | None = None
    ) -> None:
        self.navigations.append(
            {"url": url, "wait_until": wait_until, "timeout_ms": timeout_ms}
        )

    async def wait_for_selector(
        self, selector: str, state: str = "visible", timeout_ms: int | None = None
    ) -> None:
        self.selectors.append((selector, state, timeout_ms))

    async def wait_for_load_state(
        self, state: str = "load", timeout_ms: int | None = None
    ) -> None:
        self.load_states.append((state, timeout_ms))

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        self.body_visible_timeouts.append(timeout_ms)

    async def wait(self, milliseconds: int) -> None:
        self.waits.append(milliseconds)

    def frames(self) -> list["FakePage"]:
        return [self]

    @property
    def main_frame(self) -> "FakePage":
        return self

    async def evaluate(self, script: str, arg: object = None) -> None:
        self.evaluations.append(script)

    async def screenshot(self, path: str | None = None, **_kwargs: object) -> None:
        if self._screenshot_error:
            raise RuntimeError("boom screenshot")
        if path is not None:
            self.screenshots.append(path)

    async def close(self) -> None:
        self.closed += 1


class FakeContext:
    """最小 BrowserContext 桩：只为后续访问轮次提供 new_page。"""

    def __init__(self) -> None:
        self.created: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage(f"page-{len(self.created) + 2}")
        self.created.append(page)
        return page


class FakeCancelEvent:
    """与 threading.Event 同构的最小取消事件桩。"""

    def __init__(self, set_now: bool = False) -> None:
        self._set = set_now

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


class FakeLogger:
    """收集日志文本，避免测试依赖真实 loguru sink。"""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, message: str, *args: object, **kwargs: object) -> None:
        self.messages.append(str(message))

    def warning(self, message: str, *args: object, **kwargs: object) -> None:
        self.messages.append(str(message))

    def debug(self, message: str, *args: object, **kwargs: object) -> None:
        self.messages.append(str(message))


class FakeHost:
    """最小 VisitHost：只提供 runPageAutomationAfterReady 与三个任务属性。"""

    def __init__(
        self,
        trace_dir: str | None = None,
        elapsed: int = 0,
        results: list[bool] | None = None,
        on_automation: object = None,
    ) -> None:
        self.calls: list[tuple[str, int | None]] = []
        if trace_dir is not None:
            self._activeTraceDir = trace_dir
        self._lastAutomationElapsedSeconds = elapsed
        self._lastSimulateClickAttempted = False
        self._results = results or []
        self._on_automation = on_automation

    async def runPageAutomationAfterReady(
        self,
        page: FakePage,
        captcha_config: object,
        auto_reply_config: object = None,
        cancel_event: object = None,
        dwell_seconds: int | None = None,
    ) -> bool:
        self.calls.append((page.name, dwell_seconds))
        self._lastSimulateClickAttempted = True
        if callable(self._on_automation):
            self._on_automation(self, page, dwell_seconds)
        if self._results:
            return self._results.pop(0)
        return True


def _fake_deps(gotos: list[tuple[str, str]], sleeps: list[float]) -> VisitDeps:
    """构造记录调用的导航/睡眠依赖，避免真实 Playwright 与真实等待。"""

    async def _goto(page: FakePage, url: str, cancel_event=None) -> None:
        gotos.append((page.name, url))

    async def _sleep(seconds: float, cancel_event=None) -> bool:
        sleeps.append(seconds)
        return True

    return VisitDeps(goto_page=_goto, sleep=_sleep)


def test_test_mode_branch_uses_fixed_sleep_until_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """低停留=0：打测试标题、跑一次自动化，然后固定节奏 sleep 直到取消。"""
    page = FakePage()
    context = FakeContext()
    host = FakeHost()
    cancel = FakeCancelEvent()
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    async def fake_sleep(seconds: float, cancel_event=None, step=None) -> bool:
        sleeps.append(float(seconds))
        if len(sleeps) >= 3:
            cancel.set()
            return False
        return True

    monkeypatch.setattr(engine_visit, "async_task_sleep", fake_sleep)

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            1,
            0,
            0,
            "tag",
            None,
            types.SimpleNamespace(enabled=False),
            cancel_event=cancel,
            deps=_fake_deps(gotos, []),
        )
    )

    assert result is False
    assert gotos == [("page", "https://example.test")]
    assert host.calls == [("page", None)]
    assert page.evaluations == ['document.title = "测试";']
    assert context.created == []
    assert page.closed == 0
    assert len(sleeps) == 3
    assert all(seconds == engine_visit.TEST_MODE_SLEEP_SECONDS for seconds in sleeps)


def test_multi_visit_rotates_pages_and_writes_report_per_visit(tmp_path: Path) -> None:
    """多轮访问：首轮复用 page，后续新建 page，逐轮落盘报告并扣除自动化耗时。"""
    page = FakePage()
    context = FakeContext()
    host = FakeHost(trace_dir=str(tmp_path / "task-1"), elapsed=2)
    report_path = tmp_path / "report.json"
    shot_path = str(tmp_path / "shot.png")
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            3,
            5,
            5,
            "窗口A",
            shot_path,
            types.SimpleNamespace(enabled=True),
            scan_mode="qq",
            device={"userAgent": "UA-TEST"},
            outbound_ip="1.2.3.4",
            report_path=str(report_path),
            deps=_fake_deps(gotos, sleeps),
        )
    )

    assert result is True
    assert [name for name, _url in gotos] == ["page", "page-2", "page-3"]
    assert [dwell for _name, dwell in host.calls] == [5, 5, 5]
    assert context.created != [] and len(context.created) == 2
    assert page.closed == 1
    assert all(created.closed == 1 for created in context.created)
    assert page.screenshots == [shot_path]
    assert all(created.screenshots == [] for created in context.created)
    assert page.trace_dir == str(tmp_path / "task-1")

    records = json.loads(report_path.read_text(encoding="utf-8"))
    assert len(records) == 3
    assert [record["扫码次数"] for record in records] == [1, 2, 3]
    for record in records:
        assert record["窗口标识"] == "窗口A"
        assert record["访问地址"] == "https://example.test"
        assert record["访问模式"] == "QQ"
        assert record["停留时间"] == 5
        assert record["UA"] == "UA-TEST"
        assert record["出口地址"] == "1.2.3.4"
        assert record["自动验证码"] is True
    assert sleeps == [3, 0.1, 3, 0.1, 3]


def test_cancel_before_start_does_not_touch_page_or_host() -> None:
    """开始前已取消：直接返回 False，不导航、不自动化、不关页面。"""
    page = FakePage()
    context = FakeContext()
    host = FakeHost()
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            1,
            5,
            5,
            "tag",
            None,
            types.SimpleNamespace(enabled=False),
            cancel_event=FakeCancelEvent(set_now=True),
            deps=_fake_deps(gotos, sleeps),
        )
    )

    assert result is False
    assert gotos == []
    assert host.calls == []
    assert sleeps == []
    assert page.closed == 0


def test_cancel_during_automation_closes_page_and_stops(tmp_path: Path) -> None:
    """自动化期间取消：写完本轮报告后关闭 page 并返回 False（不再进入下一轮）。"""
    page = FakePage()
    context = FakeContext()
    cancel = FakeCancelEvent()
    report_path = tmp_path / "report.json"

    def _cancel_on_automation(
        host: FakeHost, page: FakePage, dwell: int | None
    ) -> None:
        cancel.set()
        host._lastAutomationElapsedSeconds = 5

    host = FakeHost(on_automation=_cancel_on_automation)
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            1,
            5,
            5,
            "tag",
            None,
            types.SimpleNamespace(enabled=True),
            cancel_event=cancel,
            report_path=str(report_path),
            deps=_fake_deps(gotos, sleeps),
        )
    )

    assert result is False
    assert page.closed == 1
    assert sleeps == []
    records = json.loads(report_path.read_text(encoding="utf-8"))
    assert len(records) == 1


def test_automation_failure_closes_page_without_report(tmp_path: Path) -> None:
    """自动化返回失败：关闭 page 并放弃本轮报告与后续访问。"""
    page = FakePage()
    context = FakeContext()
    host = FakeHost(results=[False])
    report_path = tmp_path / "report.json"
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            2,
            5,
            5,
            "tag",
            None,
            types.SimpleNamespace(enabled=False),
            report_path=str(report_path),
            deps=_fake_deps(gotos, sleeps),
        )
    )

    assert result is False
    assert page.closed == 1
    assert context.created == []
    assert not report_path.exists()


def test_goto_page_until_stable_uses_contract_navigate() -> None:
    """导航走契约 navigate(url, wait_until=, timeout_ms=)，不再调用 page.goto。"""
    page = FakePage()

    asyncio.run(goto_page_until_stable(page, "  https://example.test/a?b=1  "))

    assert page.navigations == [
        {
            "url": "https://example.test/a?b=1",
            "wait_until": "domcontentloaded",
            "timeout_ms": engine_visit.PAGE_GOTO_TIMEOUT_MS,
        }
    ]


def test_wait_page_ready_uses_contract_load_state_and_body_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """白屏等待走契约 wait_for_load_state(timeout_ms=) 与 wait_body_visible。"""

    async def _fast_sleep(seconds: float, cancel_event=None, step=None) -> bool:
        return True

    monkeypatch.setattr(engine_automation, "async_task_sleep", _fast_sleep)
    page = FakePage(screenshot_error=True)

    ok = asyncio.run(wait_page_ready_for_automation(page))

    assert ok is True
    assert page.load_states == [("load", engine_visit.PAGE_GOTO_TIMEOUT_MS)]
    assert page.body_visible_timeouts == [30000]
    assert not hasattr(page, "locator"), "业务层不应再依赖 locator 链"


def test_host_attributes_fall_back_to_getattr_defaults() -> None:
    """host 缺少 _activeTraceDir 等属性时按 getattr 兜底，不抛异常。"""
    page = FakePage()
    context = FakeContext()
    host = types.SimpleNamespace(runPageAutomationAfterReady=_return_true)
    gotos: list[tuple[str, str]] = []
    sleeps: list[float] = []

    result = asyncio.run(
        perform_page_visit_sequence(
            host,
            context,
            page,
            "https://example.test",
            1,
            3,
            3,
            "tag",
            None,
            types.SimpleNamespace(enabled=False),
            deps=_fake_deps(gotos, sleeps),
        )
    )

    assert result is True
    assert page.trace_dir is None
    assert sleeps == [3]


def test_task_context_is_immutable_and_supports_updated() -> None:
    """TaskContext 不可变；updated() 返回替换字段后的新对象。"""
    context = TaskContext()
    assert context.scan_mode == "wechat"
    assert context.captcha_rate == 1.0
    assert context.simulate_click_rate == 1.0
    assert context.report_path is None
    assert context.trace_dir is None
    assert context.last_automation_elapsed_seconds == 0
    assert context.last_click_attempted is False
    assert context.simulate_click_enabled is False
    assert context.record_automation is False

    with pytest.raises(FrozenInstanceError):
        context.scan_mode = "qq"

    updated = context.updated(scan_mode="qq", captcha_rate=0.3)
    assert updated is not context
    assert updated.scan_mode == "qq"
    assert updated.captcha_rate == 0.3
    assert context.scan_mode == "wechat"
    assert context.captcha_rate == 1.0


def test_automation_runner_is_usable_headless_without_gui() -> None:
    """AutomationRunner 只依赖 TaskContext/注入协作者，可脱离 GUI 运行。"""
    logger = FakeLogger()

    async def _wait_ready(page: object, cancel_event=None) -> bool:
        return True

    async def _route_rules(
        page: object, captcha_config: object = None, cancel_event=None
    ) -> bool:
        return False

    runner = AutomationRunner(
        TaskContext(captcha_rate=0.0, simulate_click_enabled=False),
        captcha_config=types.SimpleNamespace(enabled=False),
        logger=logger,
        wait_ready=_wait_ready,
        rule_router=_route_rules,
    )

    outcome = asyncio.run(runner.run(FakePage(), cancel_event=None, dwell_seconds=None))

    assert outcome.ok is True
    assert outcome.click_attempted is False
    assert outcome.elapsed_seconds >= 0
    assert "自动验证码未启用，跳过" in logger.messages
    assert "自动模拟点击未启用，跳过" in logger.messages
    assert "自动回复功能已移除，跳过" in logger.messages


async def _return_true(*_args: object, **_kwargs: object) -> bool:
    return True


def test_engine_modules_import_without_pyside6_or_kunscan() -> None:
    """引擎三个新模块 import 后 sys.modules 无 PySide6，也不 import libs.KunScan。"""
    code = textwrap.dedent(
        """
        import sys

        from libs.kunkun_engine.automation import AutomationRunner
        from libs.kunkun_engine.context import TaskContext
        from libs.kunkun_engine.visit import perform_page_visit_sequence

        pyside = sorted(name for name in sys.modules if name.startswith("PySide6"))
        assert pyside == [], f"engine 不应 import PySide6: {pyside[:5]}"
        assert "libs.KunScan" not in sys.modules, "engine 不应 import libs.KunScan"
        assert TaskContext().scan_mode == "wechat"
        assert callable(perform_page_visit_sequence)
        assert AutomationRunner is not None
        print("OK")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout
