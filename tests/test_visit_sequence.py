import asyncio
import types

from libs import KunScan
from libs.captcha_solver import CaptchaConfig


class FakePage:
    def __init__(self, name="page"):
        self.name = name
        self.closed = 0
        self.evaluations = []
        self.screenshots = []
        self.trace_dir = None

    def __setattr__(self, name, value):
        if name == "_kunkun_trace_dir":
            object.__setattr__(self, "trace_dir", value)
        object.__setattr__(self, name, value)

    async def evaluate(self, script):
        self.evaluations.append(script)

    async def screenshot(self, path):
        self.screenshots.append(path)

    async def close(self):
        self.closed += 1


class FakeContext:
    def __init__(self):
        self.created = []

    async def new_page(self):
        page = FakePage(f"page-{len(self.created) + 2}")
        self.created.append(page)
        return page


class FakeLogger:
    def __init__(self):
        self.messages = []

    def info(self, message, *args):
        self.messages.append(str(message))


class FakeCaptchaResult:
    def __init__(self, attempted=False, solved=False, captcha_type="none", error=None):
        self.attempted = attempted
        self.solved = solved
        self.captcha_type = captcha_type
        self.error = error


def test_visit_sequence_scans_once_and_uses_configured_1_to_3_second_stay(monkeypatch):
    page = FakePage()
    context = FakeContext()
    gotos = []
    sleeps = []
    automations = []

    async def fake_goto(current_page, url, cancel_event=None):
        gotos.append((current_page.name, url))
        return True

    async def fake_sleep(seconds, cancel_event=None, step=0.25):
        sleeps.append(seconds)
        return True

    def fake_randint(low, high):
        assert (low, high) == (1, 3)
        return 2

    async def fake_automation(
        current_page,
        captcha_config,
        auto_reply_config,
        cancel_event=None,
        dwell_seconds=None,
    ):
        automations.append((current_page.name, dwell_seconds))
        return True

    app = types.SimpleNamespace(
        runPageAutomationAfterReady=fake_automation,
        _activeTraceDir="/tmp/kunkun-task-1",
    )

    monkeypatch.setattr(KunScan, "goto_page_until_stable", fake_goto)
    monkeypatch.setattr(KunScan, "async_task_sleep", fake_sleep)
    monkeypatch.setattr(KunScan.random, "randint", fake_randint)

    result = asyncio.run(
        KunScan.perform_page_visit_sequence(
            app,
            context,
            page,
            url="https://example.test",
            link_count=1,
            low_remain=1,
            high_remain=3,
            tag="tag",
            save_img="shot.png",
            captcha_config=object(),
            auto_reply_config=None,
            cancel_event=None,
        )
    )

    assert result is True
    assert gotos == [("page", "https://example.test")]
    assert sleeps == [2]
    assert automations == [("page", 2)]
    assert context.created == []
    assert page.closed == 1
    assert page.screenshots == ["shot.png"]
    assert page.trace_dir == "/tmp/kunkun-task-1"


def test_visit_sequence_subtracts_automation_threshold_wait_from_page_stay(monkeypatch):
    page = FakePage()
    context = FakeContext()
    sleeps = []

    async def fake_goto(current_page, url, cancel_event=None):
        return True

    async def fake_sleep(seconds, cancel_event=None, step=0.25):
        sleeps.append(seconds)
        return True

    async def fake_automation(
        current_page,
        captcha_config,
        auto_reply_config,
        cancel_event=None,
        dwell_seconds=None,
    ):
        app._lastAutomationElapsedSeconds = 12
        return True

    app = types.SimpleNamespace(
        runPageAutomationAfterReady=fake_automation,
        _activeTraceDir="/tmp/kunkun-task-1",
    )

    monkeypatch.setattr(KunScan, "goto_page_until_stable", fake_goto)
    monkeypatch.setattr(KunScan, "async_task_sleep", fake_sleep)
    monkeypatch.setattr(KunScan.random, "randint", lambda low, high: 15)

    result = asyncio.run(
        KunScan.perform_page_visit_sequence(
            app,
            context,
            page,
            url="https://example.test",
            link_count=1,
            low_remain=15,
            high_remain=15,
            tag="tag",
            save_img=None,
            captcha_config=object(),
            auto_reply_config=None,
            cancel_event=None,
        )
    )

    assert result is True
    assert sleeps == [3]


def test_scan_once_ratio_100_percent_generates_one_visit_per_task():
    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)

    assert widget.selectNumbersWithRatio(1.0, 1, 10, 5) == [1, 1, 1, 1, 1]


def test_page_automation_skips_auto_reply_path_when_disabled(monkeypatch):
    events = []

    async def fake_captcha(page, config):
        events.append("captcha")

    async def fake_auto_reply(page, config):
        events.append("auto-reply")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.maybeRunAutoReplyAsync = fake_auto_reply
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget, FakePage(), object(), autoReplyConfig=None, cancel_event=None
        )
    )

    assert result is True
    assert events == ["captcha"]


def test_page_automation_never_runs_auto_reply_even_when_config_enabled(monkeypatch):
    events = []
    logger = FakeLogger()

    async def fake_captcha(page, config):
        events.append("captcha")

    async def fake_auto_reply(page, config):
        events.append("auto-reply")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: True
    widget.maybeRunAutoReplyAsync = fake_auto_reply
    widget.simulateClickEnabled = False
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=types.SimpleNamespace(enabled=True),
            cancel_event=None,
            dwell_seconds=20,
        )
    )

    assert result is True
    assert events == ["captcha"]
    assert "自动回复功能已移除，跳过" in logger.messages


def test_page_automation_skips_captcha_path_when_captcha_disabled(monkeypatch):
    events = []

    async def fake_captcha(page, config):
        events.append("captcha")

    logger = FakeLogger()
    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=False),
            autoReplyConfig=None,
            cancel_event=None,
        )
    )

    assert result is True
    assert events == []
    assert "自动验证码未启用，跳过" in logger.messages
    assert "页面已完整加载，开始自动验证码处理" not in logger.messages
    assert "自动验证码处理完成，自动回复未启用，跳过" not in logger.messages


def test_page_automation_skips_captcha_when_dwell_time_less_than_6_seconds(monkeypatch):
    events = []
    logger = FakeLogger()

    async def fake_captcha(page, config):
        events.append("captcha")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=5,
        )
    )

    assert result is True
    assert events == []
    assert "自动验证码跳过：停留时间小于6秒 dwell_seconds={}" in logger.messages


def test_page_automation_runs_captcha_when_dwell_time_reaches_6_seconds(monkeypatch):
    events = []

    async def fake_captcha(page, config):
        events.append("captcha")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(
        KunScan,
        "async_task_sleep",
        lambda seconds, cancel_event=None, step=0.25: _record_async(
            events, f"wait-{seconds}"
        ),
    )

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=6,
        )
    )

    assert result is True
    assert events == ["wait-6", "captcha"]


def test_page_automation_skips_captcha_when_rate_not_hit(monkeypatch):
    events = []
    logger = FakeLogger()

    async def fake_captcha(page, config):
        events.append("captcha")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.captchaRate = 0.25
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan.random, "random", lambda: 0.26)
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=6,
        )
    )

    assert result is True
    assert events == []
    assert "自动验证码跳过：命中验证码比例限制 captcha_rate={}" in logger.messages


def test_page_automation_runs_captcha_when_rate_is_hit(monkeypatch):
    events = []

    async def fake_captcha(page, config):
        events.append("captcha")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.captchaRate = 0.25
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan.random, "random", lambda: 0.25)
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=6,
        )
    )

    assert result is True
    assert events == ["captcha"]


def test_page_automation_skips_simulate_click_when_captcha_attempt_fails(monkeypatch):
    events = []
    logger = FakeLogger()

    async def fake_captcha(page, config):
        events.append("captcha")
        return FakeCaptchaResult(True, False, "click", "captcha verification failed")

    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.captchaRate = 1.0
    widget.simulateClickEnabled = True
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan.random, "random", lambda: 0.0)
    monkeypatch.setattr(KunScan, "logger", logger)
    monkeypatch.setattr(KunScan, "async_simulate_human_touch_interaction", fake_captcha)
    monkeypatch.setattr(
        KunScan,
        "async_task_sleep",
        lambda seconds, cancel_event=None, step=0.25: _record_async(
            events, f"wait-{seconds}"
        ),
    )

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=True),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=7,
        )
    )

    assert result is True
    assert events == ["wait-6", "captcha"]
    assert (
        "自动点击跳过：验证码处理未通过，等待验证码流程先完成 error={}"
        in logger.messages
    )


def test_page_automation_skips_simulate_click_when_dwell_time_less_than_7_seconds(
    monkeypatch,
):
    events = []
    logger = FakeLogger()
    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.simulateClickEnabled = True
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=False),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=6,
        )
    )

    assert result is True
    assert events == []
    assert "自动模拟点击跳过：停留时间小于7秒 dwell_seconds={}" in logger.messages


def test_page_automation_runs_simulate_click_when_dwell_reaches_7_seconds(monkeypatch):
    events = []
    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.simulateClickEnabled = True
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(
        KunScan,
        "async_task_sleep",
        lambda seconds, cancel_event=None, step=0.25: _record_async(
            events, f"wait-{seconds}"
        ),
    )
    monkeypatch.setattr(
        KunScan,
        "async_simulate_human_touch_interaction",
        lambda *args, **kwargs: _record_async(events, "simulate-click"),
    )

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=False),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=7,
        )
    )

    assert result is True
    assert events == ["wait-7", "simulate-click"]


def test_page_automation_does_not_wait_when_features_disabled(monkeypatch):
    events = []
    logger = FakeLogger()
    widget = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    widget.isAutoReplyEnabled = lambda config=None: False
    widget.simulateClickEnabled = False
    monkeypatch.setattr(
        KunScan,
        "wait_page_ready_for_automation",
        lambda page, cancel_event=None: _return_async(True),
    )
    monkeypatch.setattr(KunScan, "logger", logger)
    monkeypatch.setattr(
        KunScan,
        "async_task_sleep",
        lambda seconds, cancel_event=None, step=0.25: _record_async(
            events, f"wait-{seconds}"
        ),
    )

    result = asyncio.run(
        KunScan.Ui_Widget.runPageAutomationAfterReady(
            widget,
            FakePage(),
            CaptchaConfig(enabled=False),
            autoReplyConfig=None,
            cancel_event=None,
            dwell_seconds=15,
        )
    )

    assert result is True
    assert events == []
    assert "自动验证码未启用，跳过" in logger.messages
    assert "自动模拟点击未启用，跳过" in logger.messages
    assert "自动回复功能已移除，跳过" in logger.messages


async def _record_async(events, value):
    events.append(value)
    return True


async def _return_async(value):
    return value
