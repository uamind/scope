from libs import simulateHuman
from libs.captcha_solver import CaptchaSolveResult


class FakeKeyboard:
    def __init__(self):
        self.pressed = []

    def press(self, key):
        self.pressed.append(key)


class FakeMouse:
    def __init__(self):
        self.clicks = []
        self.wheels = []
        self.moves = []

    def click(self, x, y):
        self.clicks.append((x, y))

    def down(self):
        self.clicks.append(("down",))

    def up(self):
        self.clicks.append(("up",))

    def wheel(self, delta_x, delta_y):
        self.wheels.append((delta_x, delta_y))

    def move(self, x, y, steps=1):
        self.moves.append((x, y, steps))


class FakePage:
    """浏览器驱动契约 DriverPage 桩（同步，供同步被测路径使用）。"""

    def __init__(self):
        self.keyboard = FakeKeyboard()
        self.mouse = FakeMouse()
        self.clicks = []          # 契约 touch_tap 记录
        self.inserted = []        # 契约 evaluate 文本写入记录
        self.viewport_size = {"width": 400, "height": 800}
        self.waits = []
        self.locator_calls = []
        self.screenshot_calls = 0
        self.scrolls = 0          # 契约 evaluate（window.scrollBy）兜底次数
        self.wheels = []          # 契约 wheel(0, SCROLL_STEP_PX) 主路径记录
        self._evaluate_result = []
        self._frames = []

    # --- DriverPage 契约成员 ---
    def touch_tap(self, x, y):
        self.clicks.append((x, y))

    def mouse_move(self, x, y, steps=1):
        self.mouse.moves.append((x, y, steps))

    def mouse_click(self, x, y, **_kwargs):
        self.mouse.clicks.append((x, y))

    def press(self, key):
        self.keyboard.pressed.append(key)

    def type_text(self, text, delay_ms=0):
        self.keyboard.pressed.append(("type", text, delay_ms))

    def wheel(self, delta_x, delta_y):
        self.wheels.append((delta_x, delta_y))

    def wait(self, milliseconds):
        self.waits.append(("timeout", milliseconds))

    def wait_for_load_state(self, state, timeout_ms=0):
        self.waits.append((state, timeout_ms))

    def frames(self):
        return self._frames

    def screenshot(self, full_page=False):
        self.screenshot_calls += 1
        return b"fake-png"

    def evaluate(self, script, arg=None):
        if "window.scrollBy" in str(script):
            self.scrolls += 1
            return None
        return self._evaluate_result

    def locator(self, selector):
        self.locator_calls.append(selector)
        raise AssertionError("自动点击不能使用 DOM locator")


class AsyncFakeKeyboard:
    def __init__(self):
        self.pressed = []

    async def press(self, key):
        self.pressed.append(key)


class AsyncFakeMouse:
    def __init__(self):
        self.clicks = []
        self.wheels = []
        self.moves = []

    async def click(self, x, y):
        self.clicks.append((x, y))

    async def down(self):
        self.clicks.append(("down",))

    async def up(self):
        self.clicks.append(("up",))

    async def wheel(self, delta_x, delta_y):
        self.wheels.append((delta_x, delta_y))

    async def move(self, x, y, steps=1):
        self.moves.append((x, y, steps))


class AsyncFakePage:
    """浏览器驱动契约 DriverPage 桩（异步，供 async 被测路径使用）。"""

    def __init__(self, heights=None):
        self.keyboard = AsyncFakeKeyboard()
        self.mouse = AsyncFakeMouse()
        self.clicks = []          # 契约 touch_tap 记录
        self.viewport_size = {"width": 400, "height": 800}
        self.waits = []
        self.screenshot_calls = 0
        self.scrolls = 0          # 契约 evaluate（window.scrollBy）兜底次数
        self.wheels = []          # 契约 wheel(0, SCROLL_STEP_PX) 主路径记录
        self.evaluate_scripts = []
        self._frames = []
        self._height_reads = list(heights or [1000, 1800, 1800])

    # --- DriverPage 契约成员 ---
    async def touch_tap(self, x, y):
        self.clicks.append((x, y))

    async def mouse_move(self, x, y, steps=1):
        self.mouse.moves.append((x, y, steps))

    async def mouse_click(self, x, y, **_kwargs):
        self.mouse.clicks.append((x, y))

    async def press(self, key):
        self.keyboard.pressed.append(key)

    async def type_text(self, text, delay_ms=0):
        self.keyboard.pressed.append(("type", text, delay_ms))

    async def wheel(self, delta_x, delta_y):
        self.wheels.append((delta_x, delta_y))

    async def wait(self, milliseconds):
        self.waits.append(("timeout", milliseconds))

    def frames(self):
        return self._frames

    async def screenshot(self, **kwargs):
        self.screenshot_calls += 1
        return b"fake-png"

    async def evaluate(self, script, arg=None):
        self.evaluate_scripts.append(script)
        if "window.scrollBy" in str(script):
            self.scrolls += 1
            return None
        if script == "document.body.scrollHeight":
            if self._height_reads:
                return self._height_reads.pop(0)
            return 1800
        if "window.scrollTo" in str(script) and "document.body.scrollHeight" in str(
            script
        ):
            return None
        if "page:" in str(script):
            return {
                "page": {
                    "beforeY": 0,
                    "afterY": 1000,
                    "maxY": 1000,
                    "scrollHeight": 1800,
                    "clientHeight": 800,
                },
                "iframe": None,
            }
        return []

    async def wait_for_load_state(self, state, timeout_ms=0):
        self.waits.append((state, timeout_ms))


def test_simulate_human_calls_captcha_solver_without_extra_interactions(monkeypatch):
    events = []

    def fake_solver(page, config=None):
        events.append("solver")
        return CaptchaSolveResult(False, False, "none")

    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(page)

    assert events == ["solver"]
    assert page.scrolls == 0
    assert page.clicks == []
    assert page.mouse.moves == []


def test_simulate_human_forwards_captcha_config(monkeypatch):
    calls = []

    def fake_solver(page, config=None):
        calls.append((page, config))
        return CaptchaSolveResult(False, False, "none")

    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    page = FakePage()
    config = object()

    simulateHuman.simulate_human_touch_interaction(page, config)

    assert calls == [(page, config)]


def test_simulate_human_does_not_repeat_captcha_check_before_quick_click(monkeypatch):
    calls = []

    def fake_solver(page, config=None):
        calls.append("captcha")
        return CaptchaSolveResult(False, False, "none")

    recognitions = [
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (400, 800), (400, 800)),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert calls == ["captcha"]
    assert page.keyboard.pressed == ["End"]


def test_simulate_human_quick_click_runs_when_enabled(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (800, 1600), (400, 800)),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(page, simulate_click_enabled=True)

    assert page.keyboard.pressed == ["End", "End"]
    # 每轮 scroll 产生 8 次 window.scrollBy，2 轮共 16 次
    assert page.wheels == [(0, 1000)] * 16
    assert page.scrolls == 0
    assert page.clicks == [(100, 300)]
    assert page.waits == [
        ("timeout", 500),
        ("domcontentloaded", 1500),
        ("networkidle", 1500),
    ]


def test_simulate_human_skips_quick_click_when_captcha_attempt_fails(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(True, False, "click", "captcha verification failed")

    calls = []
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: calls.append("vision"),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert calls == []
    assert page.scrolls == 0
    assert page.clicks == []


def test_simulate_human_runs_quick_click_after_captcha_solved(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(True, True, "click")

    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (800, 1600), (400, 800)),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert page.clicks == [(100, 300)]


def test_async_simulate_human_skips_quick_click_when_captcha_attempt_fails(monkeypatch):
    import asyncio

    async def fake_solver(page, config=None):
        return CaptchaSolveResult(True, False, "click", "captcha verification failed")

    calls = []

    async def fake_recognize(page, config=None):
        calls.append("vision")
        return await _fake_async_recognize(page, config)

    monkeypatch.setattr(
        simulateHuman.captcha_solver, "async_solve_if_present", fake_solver
    )
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "async_recognize_simulate_click_visual_action",
        fake_recognize,
    )
    page = FakePage()

    asyncio.run(
        simulateHuman.async_simulate_human_touch_interaction(
            page, simulate_click_enabled=True, simulate_click_rate=1.0
        )
    )

    assert calls == []
    assert page.scrolls == 0
    assert page.clicks == []


class FakeLogger:
    def __init__(self):
        self.records = []

    def info(self, message, *args):
        self.records.append(("info", message, args))


async def _fake_async_solver(page, config=None):
    return CaptchaSolveResult(False, False, "none")


def test_async_simulate_human_logs_captcha_check_even_when_not_attempted(monkeypatch):
    import asyncio

    logger = FakeLogger()
    monkeypatch.setattr(simulateHuman, "logger", logger)
    monkeypatch.setattr(
        simulateHuman.captcha_solver, "async_solve_if_present", _fake_async_solver
    )
    page = FakePage()

    asyncio.run(simulateHuman.async_simulate_human_touch_interaction(page))

    messages = [record[1] for record in logger.records]
    assert "验证码检查开始" in messages
    assert "验证码检查完成: attempted={} type={} solved={} error={}" in messages
    assert page.scrolls == 0
    assert page.clicks == []


def test_simulate_human_visual_click_scrolls_to_bottom_once_and_clicks_ai_point(
    monkeypatch,
):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (800, 1600), (400, 800)),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert page.keyboard.pressed == ["End", "End"]
    assert page.wheels == [(0, 1000)] * 16
    assert page.scrolls == 0
    assert page.clicks == [(100, 300)]
    assert page.locator_calls == []


def test_simulate_human_visual_click_repeats_recognition_until_no_click(
    monkeypatch,
):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        simulateHuman.SimulateClickVisualAction(
            action="none",
            confidence=0.0,
            click_points=[],
            text="",
        ),
    ]
    calls = []

    def fake_recognize(page, config=None):
        calls.append("vision")
        return recognitions.pop(0), (800, 1600), (400, 800)

    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        fake_recognize,
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert calls == ["vision", "vision"]
    assert page.keyboard.pressed == ["End", "End"]
    assert page.wheels == [(0, 1000)] * 16
    assert page.scrolls == 0
    assert page.clicks == [(100, 300)]
    assert page.waits == [
        ("timeout", 500),
        ("domcontentloaded", 1500),
        ("networkidle", 1500),
    ]


async def _fake_async_recognize(page, config=None):
    return (
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        (800, 1600),
        (400, 800),
    )


def test_async_simulate_quick_click_single_clicks_and_repeats_until_no_click(
    monkeypatch,
):
    import asyncio

    calls = []

    async def fake_recognize(page, config=None):
        calls.append("vision")
        if len(calls) == 1:
            return await _fake_async_recognize(page, config)
        return (
            simulateHuman.SimulateClickVisualAction(
                action="none", confidence=0.0, click_points=[]
            ),
            (800, 1600),
            (400, 800),
        )

    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "async_recognize_simulate_click_visual_action",
        fake_recognize,
    )
    page = FakePage()

    acted = asyncio.run(simulateHuman.async_simulate_quick_click(page, 1.0))

    assert acted is True
    assert calls == ["vision", "vision"]
    assert page.keyboard.pressed == ["End", "End"]
    assert page.wheels == [(0, 1000)] * 16
    assert page.scrolls == 0
    assert page.clicks == [(100, 300)]
    assert page.waits.count(("timeout", 250)) == 0
    assert ("timeout", 500) in page.waits
    assert ("domcontentloaded", 1500) in page.waits
    assert ("networkidle", 1500) in page.waits


def test_simulate_human_visual_click_routes_fullscreen_same_origin_iframe(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    class FakeFrame:
        def __init__(self):
            self.scripts = []

        def evaluate(self, script):
            self.scripts.append(script)
            return True

    frame = FakeFrame()
    page = FakePage()
    page._evaluate_result = [
        {
            "index": 0,
            "sameOrigin": True,
            "src": "https://live.example/work/demo/",
            "rect": {"left": 0, "top": 0, "width": 400, "height": 800},
        }
    ]
    page._frames = [object(), frame]
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(102, 357)],
            text="是否满24岁？ 是 否",
        ),
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (400, 800), (400, 800)),
    )

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert page.clicks == []
    assert len(frame.scripts) == 1
    assert "elementFromPoint(x, y)" in frame.scripts[0]
    assert "const x = 102;" in frame.scripts[0]
    assert "const y = 357;" in frame.scripts[0]


def test_simulate_human_visual_click_skips_forbidden_vendor_text(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (
            simulateHuman.SimulateClickVisualAction(
                action="click",
                confidence=0.96,
                click_points=[simulateHuman.Point(200, 600)],
                text="苹果点击",
            ),
            (800, 1600),
            (400, 800),
        ),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert page.keyboard.pressed == ["End"]
    assert page.wheels == [(0, 1000)] * 8
    assert page.scrolls == 0
    assert page.clicks == []


def test_simulate_human_visual_click_respects_rate(monkeypatch):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    calls = []
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.91)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: calls.append("vision"),
    )
    page = FakePage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=0.5
    )

    assert calls == []
    assert page.scrolls == 0
    assert page.clicks == []


def test_async_simulate_quick_click_accepts_async_playwright_page(monkeypatch):
    import asyncio

    calls = []

    async def fake_recognize(page, config=None):
        calls.append("vision")
        if len(calls) > 1:
            return (
                simulateHuman.SimulateClickVisualAction(
                    action="none", confidence=0.0, click_points=[]
                ),
                (800, 1600),
                (400, 800),
            )
        return (
            simulateHuman.SimulateClickVisualAction(
                action="click",
                confidence=0.92,
                click_points=[simulateHuman.Point(200, 600)],
                text="普通点击",
            ),
            (800, 1600),
            (400, 800),
        )

    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "async_recognize_simulate_click_visual_action",
        fake_recognize,
    )
    page = AsyncFakePage()

    acted = asyncio.run(simulateHuman.async_simulate_quick_click(page, 1.0))

    assert acted is True
    assert calls == ["vision", "vision"]
    assert page.clicks == [(100, 300)]
    assert ("timeout", 500) in page.waits


# ---------------------------------------------------------------------------
# T9：分段滚动主路径是真实滚轮事件，JS scrollBy 只做兜底
# ---------------------------------------------------------------------------


class WheelFailingPage(FakePage):
    """滚轮失败的同步桩：证明 JS scrollBy 只是兜底路径。"""

    def wheel(self, delta_x, delta_y):
        raise RuntimeError("wheel unsupported")


class AsyncWheelFailingPage(AsyncFakePage):
    """滚轮失败的异步桩：证明 JS scrollBy 只是兜底路径。"""

    async def wheel(self, delta_x, delta_y):
        raise RuntimeError("wheel unsupported")


def test_simulate_human_quick_click_falls_back_to_js_scroll_when_wheel_fails(
    monkeypatch,
):
    def fake_solver(page, config=None):
        return CaptchaSolveResult(False, False, "none")

    recognitions = [
        simulateHuman.SimulateClickVisualAction(
            action="click",
            confidence=0.92,
            click_points=[simulateHuman.Point(200, 600)],
            text="普通点击",
        ),
        simulateHuman.SimulateClickVisualAction("none", 0.0, click_points=[]),
    ]
    monkeypatch.setattr(simulateHuman.captcha_solver, "solve_if_present", fake_solver)
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)
    monkeypatch.setattr(
        simulateHuman,
        "recognize_simulate_click_visual_action",
        lambda page, config=None: (recognitions.pop(0), (800, 1600), (400, 800)),
    )
    page = WheelFailingPage()

    simulateHuman.simulate_human_touch_interaction(
        page, simulate_click_enabled=True, simulate_click_rate=1.0
    )

    assert page.wheels == []
    assert page.scrolls == 16


def test_async_simulate_quick_click_falls_back_to_js_scroll_when_wheel_fails(
    monkeypatch,
):
    import asyncio

    calls = []
    monkeypatch.setattr(simulateHuman.random, "random", lambda: 0.1)

    async def fake_recognize(page, config=None):
        calls.append("vision")
        if len(calls) == 1:
            return await _fake_async_recognize(page, config)
        return (
            simulateHuman.SimulateClickVisualAction(
                action="none", confidence=0.0, click_points=[]
            ),
            (800, 1600),
            (400, 800),
        )

    monkeypatch.setattr(
        simulateHuman,
        "async_recognize_simulate_click_visual_action",
        fake_recognize,
    )
    page = AsyncWheelFailingPage()

    acted = asyncio.run(simulateHuman.async_simulate_quick_click(page, 1.0))

    assert acted is True
    assert page.wheels == []
    assert page.scrolls == 16
