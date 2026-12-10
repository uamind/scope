from libs import auto_reply

from libs.auto_reply import (
    AUTO_REPLY_TONE_PRESETS,
    AutoReplyConfig,
    AutoReplyStatus,
    AutoReplyVisualAction,
    apply_tone_preset,
    act_on_visual_action,
    handle_auto_reply_prompts,
    choose_reply,
    parse_visual_action_json,
    run_auto_reply,
    should_auto_reply,
)
from libs.captcha_solver import Point


class FakeLocator:
    def __init__(self, selector, visible=True, fail_fill=False, fail_click=False):
        self.selector = selector
        self.visible = visible
        self.fail_fill = fail_fill
        self.fail_click = fail_click
        self.filled = []
        self.clicks = 0
        self.presses = []

    def count(self):
        return 1

    def first(self):
        return self

    def is_visible(self, timeout=0):
        return self.visible

    def fill(self, text):
        if self.fail_fill:
            raise RuntimeError("fill failed")
        self.filled.append(text)

    def click(self):
        if self.fail_click:
            raise RuntimeError("click failed")
        self.clicks += 1

    def press(self, key):
        self.presses.append(key)


class EmptyLocator:
    def __init__(self, selector):
        self.selector = selector

    def count(self):
        return 0

    def first(self):
        raise AssertionError("empty locator has no first element")


class FakeMouse:
    def __init__(self):
        self.clicks = []
        self.moves = []

    def move(self, x, y, steps=1):
        self.moves.append((x, y, steps))

    def click(self, x, y):
        self.clicks.append((x, y))


class FakeKeyboard:
    def __init__(self):
        self.typed = []
        self.pressed = []

    def type(self, text, delay=0):
        self.typed.append((text, delay))

    def press(self, key):
        self.pressed.append(key)


class FakeLogger:
    def __init__(self):
        self.records = []

    def info(self, message, *args):
        self.records.append(("info", message, args))

    def warning(self, message, *args):
        self.records.append(("warning", message, args))

    def error(self, message, *args):
        self.records.append(("error", message, args))

    def exception(self, message, *args):
        self.records.append(("exception", message, args))


class FakePage:
    def __init__(self, text="", locators=None):
        self.text = text
        self.locators = locators or {}
        self.locator_calls = []
        self.waits = []
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()
        self.viewport_size = {"width": 300, "height": 200}

    # --- 浏览器驱动契约成员（captcha_solver 共享的点击 helper 已改走契约）---
    def touch_tap(self, x, y):
        self.mouse.clicks.append((x, y))

    def mouse_move(self, x, y, steps=1):
        self.mouse.moves.append((x, y, steps))

    def mouse_click(self, x, y):
        self.mouse.clicks.append((x, y))

    def locator(self, selector):
        self.locator_calls.append(selector)
        return self.locators.get(selector, EmptyLocator(selector))

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)

    def screenshot(self, **kwargs):
        return (
            b"\x89PNG\r\n\x1a\n"
            + b"\x00" * 8
            + (300).to_bytes(4, "big")
            + (200).to_bytes(4, "big")
            + b"\x00" * 8
        )


class FakePageWithoutFocusedInput(FakePage):
    def evaluate(self, script):
        return False


def test_run_auto_reply_skips_when_disabled():
    page = FakePage(text="价格")
    config = AutoReplyConfig.from_raw(enabled="0", keyword_rules="价格=价格回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SKIPPED
    assert result.reason == "disabled"
    assert page.locator_calls == []


def test_run_auto_reply_skips_when_rate_roll_misses():
    page = FakePage(text="价格")
    config = AutoReplyConfig.from_raw(
        enabled="1",
        keyword_rules="价格=价格回复",
        reply_rate="0.25",
    )

    result = run_auto_reply(page, config, random_value=0.5)

    assert result.status == AutoReplyStatus.SKIPPED
    assert result.reason == "rate_limited"
    assert page.locator_calls == []


def test_should_auto_reply_respects_boundaries():
    assert should_auto_reply(
        AutoReplyConfig.from_raw(enabled="1", reply_rate="1"), 0.999
    )
    assert should_auto_reply(
        AutoReplyConfig.from_raw(enabled="1", reply_rate="0.5"), 0.5
    )
    assert not should_auto_reply(
        AutoReplyConfig.from_raw(enabled="1", reply_rate="0.5"), 0.51
    )


def test_parse_visual_reply_action_json():
    action = parse_visual_action_json(
        '{"action":"reply","confidence":0.9,"reply_text":"你好","input_point":{"x":30,"y":40},"submit_point":{"x":80,"y":40}}'
    )

    assert action.action == "reply"
    assert action.reply_text == "你好"
    assert action.input_point == Point(30, 40)
    assert action.submit_point == Point(80, 40)


def test_act_on_visual_reply_uses_mouse_and_keyboard_only():
    page = FakePage()
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.9,
        reply_text="视觉回复",
        input_point=Point(30, 40),
        submit_point=Point(90, 40),
    )

    acted = act_on_visual_action(page, action, (300, 200), (300, 200))

    assert acted is True
    assert page.mouse.clicks == [(30, 40), (90, 40)]
    assert page.keyboard.typed == [("视觉回复", 35)]
    assert page.locator_calls == []


def test_act_on_visual_reply_uses_ai_coordinate_without_dom_focus_gate():
    page = FakePageWithoutFocusedInput()
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.9,
        reply_text="视觉回复",
        input_point=Point(30, 40),
        submit_point=Point(90, 40),
    )

    acted = act_on_visual_action(page, action, (300, 200), (300, 200))

    assert acted is True
    assert page.mouse.clicks == [(30, 40), (90, 40)]
    assert page.keyboard.typed == [("视觉回复", 35)]
    assert page.keyboard.pressed == []


def test_act_on_visual_reply_logs_points_text_and_clicks(monkeypatch):
    page = FakePage()
    logger = FakeLogger()
    monkeypatch.setattr(auto_reply, "logger", logger)
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.9,
        reply_text="视觉回复",
        input_point=Point(60, 80),
        submit_point=Point(180, 80),
    )

    acted = act_on_visual_action(page, action, (300, 200), (150, 100))

    assert acted is True
    messages = [record[1] for record in logger.records]
    assert (
        "自动回复视觉动作计划：action={} confidence={} input_point={} submit_point={} click_points={} text={} screenshot_size={} viewport_size={}"
        in messages
    )
    assert "自动回复输入框点击：识别坐标={} 实际点击坐标={} text={}" in messages
    assert "自动回复输入内容：{}" in messages
    assert "自动回复提交点击：识别坐标={} 实际点击坐标={}" in messages
    input_click = next(
        record
        for record in logger.records
        if record[1] == "自动回复输入框点击：识别坐标={} 实际点击坐标={} text={}"
    )
    assert input_click[2] == ("(60,80)", "(30,40)", "视觉回复")


def test_run_auto_reply_uses_ai_visual_action_not_dom_locators(monkeypatch):
    page = FakePage(text="页面文字不可依赖")
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.95,
        reply_text="AI视觉回复",
        input_point=Point(30, 40),
        submit_point=Point(80, 40),
    )
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(enabled="1", keyword_rules="价格=价格回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SENT
    assert result.reply == "AI视觉回复"
    assert page.mouse.clicks == [(30, 40), (80, 40)]
    assert page.locator_calls == []


def test_run_auto_reply_writes_logtools_records(monkeypatch):
    page = FakePage(text="页面文字不可依赖")
    logger = FakeLogger()
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.95,
        reply_text="AI视觉回复",
        input_point=Point(30, 40),
        submit_point=Point(80, 40),
    )
    monkeypatch.setattr(auto_reply, "logger", logger)
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(enabled="1", default_reply="默认回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SENT
    messages = [record[1] for record in logger.records]
    assert "自动回复开始：使用AI视觉识别截图" in messages
    assert "自动回复视觉识别结果：action={} confidence={}" in messages
    assert "自动回复完成：action={} reply_length={}" in messages


def test_run_auto_reply_skips_captcha_reply_action(monkeypatch):
    page = FakePage(text="验证码")
    action = AutoReplyVisualAction(
        action="captcha_reply",
        confidence=0.95,
        reply_text="2976",
        input_point=Point(30, 40),
        submit_point=Point(80, 40),
    )
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(
        enabled="1", default_reply="默认回复", tone_preset="professional"
    )

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SKIPPED
    assert result.reason == "captcha_action_ignored"
    assert page.keyboard.typed == []
    assert page.mouse.clicks == []


def test_run_auto_reply_applies_selected_tone_prompt_suite(monkeypatch):
    page = FakePage(text="价格")
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.9,
        reply_text="价格回复",
        input_point=Point(30, 40),
    )
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(
        enabled="1",
        keyword_rules="价格=价格回复",
        tone_preset="professional",
    )

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SENT
    assert result.reply == "您好，价格回复。如需更多信息，我可以继续为您说明。"
    assert page.keyboard.typed == [(result.reply, 35)]
    assert page.locator_calls == []


def test_handle_auto_reply_prompts_clicks_yes_when_page_asks_over_24():
    yes_button = FakeLocator("button:has-text('是')")
    page = FakePage(
        text="请确认是否已满24岁",
        locators={
            "body": FakeLocator("body"),
            "button:has-text('是')": yes_button,
        },
    )
    page.locators["body"].inner_text = lambda timeout=0: page.text

    actions = handle_auto_reply_prompts(page, random_age=lambda: 27)

    assert "clicked_yes_over_24" in actions
    assert yes_button.clicks == 1


def test_handle_auto_reply_prompts_fills_age_between_25_and_30():
    age_input = FakeLocator("input[name*='age' i]")
    page = FakePage(
        text="请填写具体年纪",
        locators={
            "body": FakeLocator("body"),
            "input[name*='age' i]": age_input,
        },
    )
    page.locators["body"].inner_text = lambda timeout=0: page.text

    actions = handle_auto_reply_prompts(page, random_age=lambda: 29)

    assert "filled_age" in actions
    assert age_input.filled == ["29"]


def test_handle_auto_reply_prompts_clicks_generic_click_button():
    click_button = FakeLocator("button:has-text('点击')")
    page = FakePage(
        text="请点击按钮继续",
        locators={
            "body": FakeLocator("body"),
            "button:has-text('点击')": click_button,
        },
    )
    page.locators["body"].inner_text = lambda timeout=0: page.text

    actions = handle_auto_reply_prompts(page, random_age=lambda: 25)

    assert "clicked_prompt_button" in actions
    assert click_button.clicks == 1


def test_run_auto_reply_visual_reply_presses_enter_without_submit(monkeypatch):
    page = FakePage(text="你好")
    action = AutoReplyVisualAction(
        action="reply",
        confidence=0.9,
        reply_text="默认回复",
        input_point=Point(30, 40),
        submit_point=None,
    )
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(enabled="1", default_reply="默认回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SENT
    assert page.keyboard.typed == [("默认回复", 35)]
    assert page.keyboard.pressed == ["Enter"]
    assert page.locator_calls == []


def test_run_auto_reply_returns_failed_when_visual_input_not_found(monkeypatch):
    page = FakePage(text="你好")
    action = AutoReplyVisualAction(
        action="reply", confidence=0.9, reply_text="默认回复", input_point=None
    )
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(enabled="1", default_reply="默认回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.FAILED
    assert result.reason == "visual_action_skipped"


def test_run_auto_reply_skips_when_ai_finds_no_visual_action(monkeypatch):
    page = FakePage(text="你好")
    action = AutoReplyVisualAction(action="none", confidence=0.0)
    monkeypatch.setattr(
        "libs.auto_reply.recognize_auto_reply_visual_action",
        lambda page, config, age=None: (action, (300, 200), (300, 200)),
    )
    config = AutoReplyConfig.from_raw(enabled="1", keyword_rules="价格=价格回复")

    result = run_auto_reply(page, config)

    assert result.status == AutoReplyStatus.SKIPPED
    assert result.reason == "no_visual_action"


def test_from_raw_builds_disabled_config_by_default():
    config = AutoReplyConfig.from_raw(enabled="0")

    assert config.enabled is False
    assert config.keyword_replies == []
    assert config.default_reply == ""
    assert config.input_selector == ""
    assert config.send_selector == ""
    assert config.allow_fallback_detection is True


def test_from_raw_parses_keyword_reply_lines():
    config = AutoReplyConfig.from_raw(
        enabled="1",
        keyword_rules="价格=您好，价格可以看页面介绍\n库存 = 目前有货",
        default_reply="您好，我们稍后联系您",
        input_selector="textarea.reply",
        send_selector="button.send",
        allow_fallback_detection="0",
        reply_rate="0.35",
        tone_preset="friendly",
    )

    assert config.enabled is True
    assert config.keyword_replies == [
        ("价格", "您好，价格可以看页面介绍"),
        ("库存", "目前有货"),
    ]
    assert config.default_reply == "您好，我们稍后联系您"
    assert config.input_selector == "textarea.reply"
    assert config.send_selector == "button.send"
    assert config.allow_fallback_detection is False
    assert config.reply_rate == 0.35
    assert config.tone_preset == "friendly"


def test_apply_tone_preset_keeps_default_reply_unchanged():
    config = AutoReplyConfig.from_raw(enabled="1", tone_preset="default")

    assert apply_tone_preset("价格回复", config) == "价格回复"


def test_unknown_tone_preset_falls_back_to_default():
    config = AutoReplyConfig.from_raw(enabled="1", tone_preset="missing")

    assert config.tone_preset == "default"
    assert AUTO_REPLY_TONE_PRESETS["default"]["label"] == "默认"


def test_choose_reply_uses_first_matching_keyword():
    config = AutoReplyConfig.from_raw(
        enabled="1",
        keyword_rules="价格=价格回复\n优惠=优惠回复",
        default_reply="默认回复",
    )

    assert choose_reply("想问一下价格和优惠", config) == "价格回复"


def test_choose_reply_uses_default_when_no_keyword_matches():
    config = AutoReplyConfig.from_raw(
        enabled="1",
        keyword_rules="价格=价格回复",
        default_reply="默认回复",
    )

    assert choose_reply("你好", config) == "默认回复"


def test_choose_reply_skips_when_no_reply_available():
    config = AutoReplyConfig.from_raw(
        enabled="1", keyword_rules="价格=", default_reply=""
    )

    assert choose_reply("你好", config) is None


def _import_kunscan_with_captcha_stub(monkeypatch):
    import importlib
    import sys
    import types

    from libs.captcha_solver import (
        CaptchaConfig,
        Point,
        _async_capture_viewport_png,
        _async_page_mouse_click,
        _call_claude_vision,
        _capture_viewport_png,
        _format_point,
        _format_points,
        _async_scroll_to_bottom_before_screenshot,
        _page_mouse_click,
        _scale_point,
        _scroll_to_bottom_before_screenshot,
        load_config,
    )

    captcha_solver_stub = types.ModuleType("libs.captcha_solver")
    captcha_solver_stub.CaptchaConfig = CaptchaConfig
    captcha_solver_stub.Point = Point
    captcha_solver_stub.load_config = load_config
    captcha_solver_stub.solve_if_present = lambda page, config=None: None
    captcha_solver_stub._async_capture_viewport_png = _async_capture_viewport_png
    captcha_solver_stub._async_page_mouse_click = _async_page_mouse_click
    captcha_solver_stub._async_scroll_to_bottom_before_screenshot = (
        _async_scroll_to_bottom_before_screenshot
    )
    captcha_solver_stub._call_claude_vision = _call_claude_vision
    captcha_solver_stub._capture_viewport_png = _capture_viewport_png
    captcha_solver_stub._format_point = _format_point
    captcha_solver_stub._format_points = _format_points
    captcha_solver_stub._page_mouse_click = _page_mouse_click
    captcha_solver_stub._scale_point = _scale_point
    captcha_solver_stub._scroll_to_bottom_before_screenshot = (
        _scroll_to_bottom_before_screenshot
    )
    monkeypatch.setitem(sys.modules, "libs.captcha_solver", captcha_solver_stub)
    return importlib.import_module("libs.KunScan")


def test_build_captcha_config_uses_gui_values(monkeypatch):
    KunScan = _import_kunscan_with_captcha_stub(monkeypatch)
    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.captchaEnabled = 0
    ui.captchaMaxRetries = 3
    ui.captchaTimeout = 9
    ui.captchaMinConfidence = 0.8

    config = ui.buildCaptchaConfig("127.0.0.1:1080")

    assert config.enabled is False
    assert config.max_retries == 6
    assert config.timeout_seconds == 9
    assert config.min_confidence == 0.8
    assert config.proxy_server == "socks5://127.0.0.1:1080"


class FakeCheckBox:
    def __init__(self, checked):
        self.checked = checked

    def isChecked(self):
        return self.checked


class FakeLabel:
    def __init__(self):
        self.text = ""

    def setText(self, text):
        self.text = text


class FakeComboBox:
    def __init__(self, data):
        self.data = data

    def currentData(self):
        return self.data


def test_captcha_change_persists_checkbox_state(monkeypatch):
    KunScan = _import_kunscan_with_captcha_stub(monkeypatch)
    saves = []
    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.captchaCheckBox = FakeCheckBox(False)

    monkeypatch.setattr(ui, "saveIni", lambda path: saves.append(path))

    ui.captchaChange()

    assert ui.captchaEnabled == 0
    assert saves == [KunScan.cPath]


def test_simulate_click_rate_slider_updates_value_and_persists(monkeypatch):
    KunScan = _import_kunscan_with_captcha_stub(monkeypatch)
    saves = []
    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.simulateClickRateLabel = FakeLabel()

    monkeypatch.setattr(ui, "saveIni", lambda path: saves.append(path))

    ui.onSimulateClickRateChanged(37)

    assert ui.simulateClickRate == 0.37
    assert ui.autoReplyRate == 0.37
    assert ui.simulateClickRateLabel.text == "37%"
    assert saves == [KunScan.cPath]


def test_maybe_run_auto_reply_is_removed_noop(monkeypatch):
    KunScan = _import_kunscan_with_captcha_stub(monkeypatch)
    logger = FakeLogger()
    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.autoReplyEnabled = True

    monkeypatch.setattr(KunScan, "logger", logger)

    result = ui.maybeRunAutoReply(object())

    assert result is None
    messages = [record[1] for record in logger.records]
    assert "自动回复功能已移除，跳过" in messages


def test_maybe_run_auto_reply_async_is_removed_noop(monkeypatch):
    import asyncio

    KunScan = _import_kunscan_with_captcha_stub(monkeypatch)
    logger = FakeLogger()
    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.autoReplyEnabled = True

    monkeypatch.setattr(KunScan, "logger", logger)

    result = asyncio.run(ui.maybeRunAutoReplyAsync(object()))

    assert result is None
    messages = [record[1] for record in logger.records]
    assert "自动回复功能已移除，跳过" in messages
