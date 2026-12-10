import asyncio
import io
import struct
import types

from libs import captcha_solver
from libs.captcha_ordering import order_click_points
from libs.captcha_solver import (
    CAPTCHA_SYSTEM_PROMPT,
    CaptchaConfig,
    CaptchaRecognition,
    Point,
    _VISION_KEY_POOL,
    _act_on_recognition,
    _async_act_on_recognition,
    _async_capture_viewport_png,
    _async_resolve_click_point,
    _async_scroll_to_bottom_before_screenshot,
    _call_claude_vision,
    _call_vision_http,
    _capture_viewport_png,
    _extract_text_blocks,
    _looks_like_invalid_text_captcha_reply,
    _looks_like_text_captcha_click_misclassification,
    _mask_text_captcha_context_region,
    _normalize_recognition,
    _scale_point,
    _scroll_to_bottom_before_screenshot,
    load_config,
    parse_recognition_json,
    solve_if_present,
)
from libs.vision_key_pool import VisionApiKeyPool, parse_vision_api_keys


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


class DummyPage:
    viewport_size = {"width": 100, "height": 100}

    def screenshot(self, **kwargs):
        raise AssertionError("screenshot should not run when solver is disabled")


def test_load_config_uses_defaults_for_missing_values():
    config = load_config({})

    assert config.enabled is True
    assert config.max_retries == 6
    assert config.timeout_seconds == 60
    assert config.min_confidence == 0.65


def test_load_config_parses_ini_style_strings(monkeypatch):
    monkeypatch.setattr("libs.captcha_solver.VISION_API_MODEL", "gpt-5.4")
    monkeypatch.setattr("config.configs.VISION_API_KEYS", "key-a,key-b")
    config = load_config(
        {
            "captchaEnabled": "0",
            "captchaMaxRetries": "3",
            "captchaTimeout": "12",
            "captchaMinConfidence": "0.8",
            "captchaReplyInputAbsorbEnabled": "1",
            "proxyServer": "127.0.0.1:1080",
            "visionApiKeys": "ignored-ini-key",
            "visionApiBaseUrl": "https://ignored.example/v1",
            "visionApiModel": "ignored-model",
            "visionApiMode": "responses",
            "visionKeyPoolRpm": "1200",
            "visionKeyCooldownSeconds": "30",
        }
    )

    assert config.enabled is False
    assert config.max_retries == 6
    assert config.timeout_seconds == 12
    assert config.min_confidence == 0.8
    assert config.reply_input_absorb_enabled is True
    assert config.proxy_server == "socks5://127.0.0.1:1080"
    assert config.api_keys == ("key-a", "key-b")
    assert config.api_base_url == "https://api.zhongzhuan.chat/v1"
    assert config.api_model == "gpt-5.4"
    assert config.api_mode == "chat_completions"
    assert config.key_pool_rpm == 1200
    assert config.key_cooldown_seconds == 30


def test_parse_vision_api_keys_accepts_configurable_pool(monkeypatch):
    monkeypatch.setattr("config.configs.VISION_API_KEYS", "")
    monkeypatch.setenv("YXAI_API_KEYS", "env-a,env-b")

    assert parse_vision_api_keys("key-a, key-b\nkey-a;key-c") == (
        "key-a",
        "key-b",
        "key-c",
    )
    assert parse_vision_api_keys() == ("env-a", "env-b")


def test_vision_key_pool_distributes_evenly_and_respects_cooldown():
    now = 0.0
    pool = VisionApiKeyPool(clock=lambda: now)
    keys = ("key-a", "key-b", "key-c")

    leases = [pool.acquire(keys, total_rpm=300).key for _ in range(9)]

    assert leases == [
        "key-a",
        "key-b",
        "key-c",
        "key-a",
        "key-b",
        "key-c",
        "key-a",
        "key-b",
        "key-c",
    ]
    lease = pool.acquire(keys, total_rpm=300)
    pool.mark_failure(lease, cooldown_seconds=60)
    assert pool.acquire(keys, total_rpm=300).key != lease.key


def test_solve_if_present_skips_when_disabled(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    result = solve_if_present(DummyPage(), CaptchaConfig(enabled=False))

    assert result.attempted is False
    assert result.solved is False
    assert result.captcha_type == "none"
    assert result.error == "captcha solver disabled"


def test_solve_if_present_can_run_with_config_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("YXAI_API_KEY", raising=False)
    monkeypatch.delenv("YXAI_API_KEYS", raising=False)
    monkeypatch.delenv("VISION_API_KEYS", raising=False)

    result = solve_if_present(
        DummyPage(), CaptchaConfig(enabled=True, api_keys=("config-key",))
    )

    assert result.attempted is True
    assert result.solved is False
    assert result.captcha_type == "none"
    assert "AssertionError" in result.error


def test_parse_reply_recognition_json():
    raw = """
    {
      "captcha_type": "reply",
      "confidence": 0.91,
      "reply": {
        "text": "2976",
        "input_point": {"x": 120, "y": 80},
        "submit_point": {"x": 240, "y": 80}
      },
      "click": {"points": []},
      "captcha_region": {"x": 10, "y": 20, "width": 300, "height": 120}
    }
    """

    result = parse_recognition_json(raw)

    assert result.captcha_type == "reply"
    assert result.confidence == 0.91
    assert result.reply_text == "2976"
    assert result.input_point == Point(120, 80)
    assert result.submit_point == Point(240, 80)
    assert result.click_points == []


def test_parse_click_recognition_json():
    raw = """
    {
      "captcha_type": "click",
      "confidence": 0.88,
      "reply": null,
      "click": {
        "points": [
          {"x": 91, "y": 112, "label": "悠"},
          {"x": 178, "y": 143, "label": "刻"}
        ]
      },
      "captcha_region": {"x": 0, "y": 0, "width": 300, "height": 200}
    }
    """

    result = parse_recognition_json(raw)

    assert result.captcha_type == "click"
    assert result.reply_text is None
    assert result.click_points == [Point(91, 112), Point(178, 143)]


def test_parse_click_recognition_json_accepts_submit_point():
    raw = """
    {
      "captcha_type": "click",
      "confidence": 0.88,
      "reply": null,
      "click": {
        "points": [{"x": 91, "y": 112, "label": "悠"}],
        "submit_point": {"x": 210, "y": 180}
      }
    }
    """

    result = parse_recognition_json(raw)

    assert result.captcha_type == "click"
    assert result.click_points == [Point(91, 112)]
    assert result.submit_point == Point(210, 180)


def test_parse_invalid_json_returns_none_recognition():
    result = parse_recognition_json("not-json")

    assert result.captcha_type == "none"
    assert result.confidence == 0.0


def test_scale_point_maps_screenshot_to_viewport_and_clamps():
    point = _scale_point(
        Point(1200, 900),
        screenshot_size=(1200, 900),
        viewport_size=(400, 300),
    )

    assert point == Point(399, 299)


def test_call_vision_http_uses_task_proxy(monkeypatch):
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            captured["raised"] = True

        def json(self):
            return {"output_text": "{}"}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, **kwargs):
            captured["post"] = {"url": url, **kwargs}
            return FakeResponse()

    monkeypatch.setattr(captcha_solver.httpx, "Client", FakeClient)

    result = _call_vision_http(
        ("test-key",),
        {"input": []},
        CaptchaConfig(proxy_server="127.0.0.1:1080", api_keys=("test-key",)),
    )

    assert result == "{}"
    assert captured["client_kwargs"]["trust_env"] is False
    assert set(captured["client_kwargs"]["mounts"].keys()) == {"http://", "https://"}
    assert captured["post"]["url"] == "https://api.zhongzhuan.chat/v1/chat/completions"
    assert captured["post"]["headers"]["Authorization"] == "Bearer test-key"


class FakeKeyboard:
    """按键记录器：契约 press(key)（文本写入已改走 evaluate）。"""

    def __init__(self):
        self.pressed = []

    def press(self, key):
        self.pressed.append(key)


class FakeMouse:
    """鼠标记录器：契约 mouse_move / mouse_click。"""

    def __init__(self):
        self.clicks = []
        self.moves = []

    def move(self, x, y, steps=1):
        self.moves.append((x, y, steps))

    def click(self, x, y):
        self.clicks.append((x, y))


class FakeTouchscreen:
    """触摸记录器：契约 touch_tap，点击同时记进 mouse.clicks 以复用旧断言。"""

    def __init__(self, mouse=None):
        self.mouse = mouse
        self.taps = []

    def tap(self, x, y):
        self.taps.append((x, y))
        if self.mouse is not None:
            self.mouse.clicks.append((x, y))


class FakeActionPage:
    """浏览器驱动契约 DriverPage 桩（同步桩，同时服务同步/异步两条被测路径）。

    实现契约成员：touch_tap / mouse_move / mouse_click / press / type_text /
    wheel / wait / frames / main_frame / evaluate / screenshot。点击转发到
    FakeTouchscreen（与真实移动页一致：优先 touch），按键转发到 FakeKeyboard，
    逐字输入记录在 typed，滚轮记录在 wheels；evaluate 的插入脚本分支记录的是
    type_text 失败后的 JS 兜底路径（inserted）。
    """

    #: 与 captcha_solver._INSERT_TEXT_SCRIPT 里的标记保持一致。
    INSERT_MARKER = "kunkun:insert-text"

    def __init__(self):
        self.keyboard = FakeKeyboard()
        self.mouse = FakeMouse()
        self.touchscreen = FakeTouchscreen(self.mouse)
        self.evaluations = []
        self.inserted = []
        self.typed = []
        self.wheels = []
        self.waits = []
        self.scrolls = 0
        self.viewport_size = {"width": 400, "height": 800}

    # --- DriverPage 契约成员 ---
    def touch_tap(self, x, y):
        self.touchscreen.tap(x, y)

    def mouse_move(self, x, y, steps=1):
        self.mouse.move(x, y, steps)

    def mouse_click(self, x, y, **_kwargs):
        self.mouse.click(x, y)

    def press(self, key):
        self.keyboard.press(key)

    def type_text(self, text, delay_ms=0):
        # 与真实契约一致：逐字输入由后端内部处理 delay，不调用 page.wait。
        self.typed.append((str(text), int(delay_ms)))

    def wheel(self, delta_x, delta_y):
        self.wheels.append((delta_x, delta_y))

    @property
    def typed_texts(self):
        return [text for text, _delay in self.typed]

    def wait(self, milliseconds):
        self.waits.append(milliseconds)

    def frames(self):
        return [self]

    @property
    def main_frame(self):
        return self

    def evaluate(self, script, arg=None):
        self.evaluations.append((script, arg))
        return self._dispatch(str(script), arg)

    def _dispatch(self, script, arg):
        if self.INSERT_MARKER in script:
            self.inserted.append(str((arg or {}).get("text", "")))
            return True
        if "window.scrollBy" in script:
            self.scrolls += 1
            return None
        if "scrollState" in script and "querySelectorAll('iframe')" in script:
            return {
                "page": {
                    "beforeY": 0,
                    "afterY": 500,
                    "maxY": 500,
                    "scrollHeight": 1373,
                    "clientHeight": 873,
                },
                "iframe": None,
            }
        return self._extra(script, arg)

    def _extra(self, script, arg):
        """子类在这里补自己的脚本返回值；默认不处理。"""
        return None


class FakeNonEditableFocusPage(FakeActionPage):
    def _extra(self, script, arg):
        return {"tag": "body", "type": "", "editable": False}


class FakeEditableCorrectionPage(FakeActionPage):
    def _extra(self, script, arg):
        if isinstance(arg, dict) and "x" in arg and "y" in arg:
            self.last_evaluate_arg = arg
            return {"x": 171, "y": 451, "reason": "nearest-editable"}
        return None


class FakeIframeFrame:
    def __init__(self, url="https://ppcds.4fx2e.com/captcha.html"):
        self.url = url
        self.evaluations = []

    def evaluate(self, script, arg=None):
        self.evaluations.append((script, arg))
        if "querySelectorAll('input, textarea" in script:
            assert arg == {"x": 113, "y": 304}
            return {"x": 113, "y": 304, "reason": "hit-editable"}
        if "document.elementFromPoint" in script:
            return {"tag": "INPUT", "id": "captcha", "cls": "el-input__inner"}
        return None


class FakeIframeReplyPage(FakeActionPage):
    def __init__(self):
        super().__init__()
        self.iframe = FakeIframeFrame()

    def frames(self):
        return [self, self.iframe]

    def _extra(self, script, arg):
        if "querySelectorAll('iframe')" in script and "getBoundingClientRect" in script:
            return [{"left": 0, "top": 48, "width": 390, "height": 796}]
        return None


def test_async_act_on_reply_converts_outer_page_point_for_iframe_input(monkeypatch):
    page = FakeIframeReplyPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.98,
        reply_text="8527",
        input_point=Point(113, 352),
        submit_point=None,
        click_points=[],
    )

    monkeypatch.setattr(captcha_solver.random, "randint", lambda _start, _end: 650)

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(390, 844),
            viewport_size=(390, 844),
            reply_input_absorb_enabled=True,
        )
    )

    assert acted is True
    assert page.mouse.clicks == [(113, 352)]
    assert page.typed_texts == ["8527"]
    assert page.waits == []
    assert page.keyboard.pressed == ["Enter"]
    assert page.iframe.evaluations[0][1] == {"x": 113, "y": 304}


def test_async_act_on_reply_does_not_absorb_input_point_by_default(monkeypatch):
    page = FakeEditableCorrectionPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.99,
        reply_text="5063",
        input_point=Point(339, 1182),
        submit_point=None,
        click_points=[],
    )

    monkeypatch.setattr(captcha_solver.random, "randint", lambda _start, _end: 804)

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(1125, 2436),
            viewport_size=(375, 812),
        )
    )

    assert acted is True
    assert not hasattr(page, "last_evaluate_arg")
    assert page.mouse.clicks == [(113, 394)]
    assert page.typed_texts == ["5063"]
    assert page.waits == []
    assert page.keyboard.pressed == ["Enter"]


def test_act_on_reply_recognition_clicks_types_and_submits():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.9,
        reply_text="2976",
        input_point=Point(50, 60),
        submit_point=Point(150, 60),
        click_points=[],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.mouse.clicks[0] == (50, 60)
    assert page.typed_texts == ["2976"]
    assert page.waits == []
    assert page.mouse.clicks[-1] == (150, 60)


def test_act_on_reply_uses_ai_coordinate_even_when_dom_focus_summary_is_body():
    page = FakeNonEditableFocusPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.9,
        reply_text="2976",
        input_point=Point(50, 60),
        submit_point=None,
        click_points=[],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.mouse.clicks == [(50, 60)]
    assert page.typed_texts == ["2976"]
    assert page.waits == []
    assert page.keyboard.pressed == ["Enter"]


def test_scale_point_converts_high_dpr_screenshot_coordinates_to_viewport():
    # Regression for runtime logs where AI returned screenshot pixels from a
    # 1080x2378 mobile screenshot while Playwright mouse needed 399x878 CSS px.
    assert _scale_point(
        Point(302, 883), screenshot_size=(1080, 2378), viewport_size=(399, 878)
    ) == Point(112, 326)


def test_async_act_on_reply_scales_high_dpr_screenshot_coordinates(monkeypatch):
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.99,
        reply_text="8212",
        input_point=Point(302, 883),
        submit_point=None,
        click_points=[],
    )

    def fake_human_delay(start, end):
        assert (start, end) == (600, 890)
        return 731

    monkeypatch.setattr(captcha_solver.random, "randint", fake_human_delay)

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(1080, 2378),
            viewport_size=(399, 878),
        )
    )

    assert acted is True
    assert page.mouse.clicks == [(112, 326)]
    assert page.typed_texts == ["8212"]
    assert page.waits == []
    assert page.keyboard.pressed == ["Enter"]


def test_async_act_on_reply_corrects_scaled_point_to_nearest_editable_input(
    monkeypatch,
):
    page = FakeEditableCorrectionPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.99,
        reply_text="5063",
        input_point=Point(339, 1182),
        submit_point=None,
        click_points=[],
    )

    def fake_human_delay(start, end):
        assert (start, end) == (600, 890)
        return 804

    monkeypatch.setattr(captcha_solver.random, "randint", fake_human_delay)

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(1125, 2436),
            viewport_size=(375, 812),
            reply_input_absorb_enabled=True,
        )
    )

    assert acted is True
    assert page.last_evaluate_arg == {"x": 113, "y": 394}
    assert page.mouse.clicks == [(171, 451)]
    assert page.typed_texts == ["5063"]
    assert page.waits == []
    assert page.keyboard.pressed == ["Enter"]


def test_act_on_reply_without_submit_presses_enter():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.9,
        reply_text="2976",
        input_point=Point(50, 60),
        submit_point=None,
        click_points=[],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.keyboard.pressed == ["Enter"]


def test_act_on_click_recognition_clicks_points_in_order():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        click_points=[Point(30, 40), Point(90, 120)],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.mouse.clicks == [(30, 40), (90, 120)]


def test_act_on_click_recognition_scales_high_dpr_screenshot_coordinates():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        click_points=[Point(302, 883)],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(1080, 2378),
        viewport_size=(399, 878),
    )

    assert acted is True
    assert page.mouse.clicks == [(112, 326)]


def test_async_act_on_click_recognition_scales_high_dpr_screenshot_coordinates():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        click_points=[Point(302, 883)],
    )

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(1080, 2378),
            viewport_size=(399, 878),
        )
    )

    assert acted is True
    assert page.mouse.clicks == [(112, 326)]


def test_act_on_click_recognition_clicks_submit_point_after_points():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        submit_point=Point(120, 160),
        click_points=[Point(30, 40), Point(90, 120)],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.mouse.clicks == [(30, 40), (90, 120), (120, 160)]


def test_act_on_reply_logs_recognized_points_and_clicks(monkeypatch):
    page = FakeActionPage()
    logger = FakeLogger()
    monkeypatch.setattr(captcha_solver, "logger", logger)
    recognition = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.9,
        reply_text="2976",
        input_point=Point(50, 60),
        submit_point=Point(150, 60),
        click_points=[],
    )

    acted = _act_on_recognition(
        page, recognition, screenshot_size=(300, 200), viewport_size=(150, 100)
    )

    assert acted is True
    messages = [record[1] for record in logger.records]
    assert (
        "验证码视觉识别详情：type={} confidence={} answer={} input_point={} submit_point={} click_points={} screenshot_size={} viewport_size={}"
        in messages
    )
    assert "验证码输入框点击：识别坐标={} 实际点击坐标={} answer={}" in messages
    assert "验证码输入内容：{}" in messages
    assert "验证码提交点击：识别坐标={} 实际点击坐标={}" in messages
    input_click = next(
        record
        for record in logger.records
        if record[1] == "验证码输入框点击：识别坐标={} 实际点击坐标={} answer={}"
    )
    assert input_click[2] == ("(50,60)", "(25,30)", "2976")


def test_act_on_low_confidence_does_not_click():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.1,
        click_points=[Point(30, 40)],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
        min_confidence=0.65,
    )

    assert acted is False
    assert page.mouse.clicks == []


class TextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class ThinkingBlock:
    type = "thinking"
    thinking = "not result"


class FakeMessage:
    def __init__(self):
        self.content = [
            ThinkingBlock(),
            TextBlock('{"captcha_type":"none","confidence":0}'),
        ]


class FakeOpenAIMessage:
    content = '{"captcha_type":"none","confidence":0}'


class FakeOpenAIChoice:
    message = FakeOpenAIMessage()


class FakeOpenAIChatResponse:
    choices = [FakeOpenAIChoice()]


class FakeOpenAIOutputText:
    type = "output_text"
    text = '{"captcha_type":"none","confidence":0}'


class FakeOpenAIOutputMessage:
    content = [FakeOpenAIOutputText()]


class FakeOpenAIResponse:
    output = [FakeOpenAIOutputMessage()]


def test_extract_text_blocks_joins_only_text_blocks():
    assert (
        _extract_text_blocks(FakeMessage()) == '{"captcha_type":"none","confidence":0}'
    )


def test_extract_text_blocks_reads_openai_chat_completion_content():
    assert (
        _extract_text_blocks(FakeOpenAIChatResponse())
        == '{"captcha_type":"none","confidence":0}'
    )


def test_extract_text_blocks_reads_openai_responses_output_content():
    assert (
        _extract_text_blocks(FakeOpenAIResponse())
        == '{"captcha_type":"none","confidence":0}'
    )


def test_image_size_supports_jpeg_header_dimensions():
    jpeg_bytes = (
        b"\xff\xd8"
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0\x00\x11\x08\x01\x2c\x02\x58\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        b"\xff\xd9"
    )

    assert captcha_solver._image_size(jpeg_bytes) == (600, 300)


def test_call_claude_vision_uses_yunwu_chat_completions_format(monkeypatch):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return FakeOpenAIChatResponse()

    class FakeChat:
        def __init__(self):
            self.completions = FakeCompletions()

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})
            self.chat = FakeChat()

    monkeypatch.setattr(
        "libs.captcha_solver.openai", types.SimpleNamespace(OpenAI=FakeClient)
    )
    result = _call_claude_vision(
        b"fake-png",
        "识别验证码",
        CaptchaConfig(
            timeout_seconds=7,
            api_keys=("key-a", "key-b"),
            api_model="gpt-5.4",
        ),
    )
    assert result == '{"captcha_type":"none","confidence":0}'
    assert calls[0]["client"]["api_key"] == "key-a"
    assert calls[0]["client"]["base_url"] == "https://api.zhongzhuan.chat/v1"
    assert calls[0]["client"]["timeout"] == 7.0
    assert calls[1]["model"] == "gpt-5.4"
    assert calls[1]["stream"] is False
    assert "input" not in calls[1]
    assert calls[1]["messages"][0] == {
        "role": "system",
        "content": CAPTCHA_SYSTEM_PROMPT,
    }
    user_message = calls[1]["messages"][1]
    assert user_message["role"] == "user"
    assert user_message["content"][0] == {"type": "text", "text": "识别验证码"}
    assert user_message["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,ZmFrZS1wbmc="},
    }


def test_call_claude_vision_can_use_responses_format(monkeypatch):
    calls = []

    class FakeResponses:
        def create(self, **kwargs):
            calls.append(kwargs)
            return FakeOpenAIResponse()

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})
            self.responses = FakeResponses()

    monkeypatch.setattr(
        "libs.captcha_solver.openai", types.SimpleNamespace(OpenAI=FakeClient)
    )
    result = _call_claude_vision(
        b"fake-png",
        "识别验证码",
        CaptchaConfig(
            timeout_seconds=7,
            api_keys=("key-a",),
            api_base_url="https://yxai.chat/v1",
            api_model="gpt-5.5",
            api_mode="responses",
        ),
    )

    assert result == '{"captcha_type":"none","confidence":0}'
    assert calls[0]["client"]["base_url"] == "https://yxai.chat/v1"
    assert calls[1]["model"] == "gpt-5.5"
    assert calls[1]["stream"] is False
    assert "messages" not in calls[1]
    assert calls[1]["input"][0] == {"role": "system", "content": CAPTCHA_SYSTEM_PROMPT}
    user_message = calls[1]["input"][1]
    assert user_message["role"] == "user"
    assert user_message["content"][0] == {"type": "input_text", "text": "识别验证码"}
    assert user_message["content"][1] == {
        "type": "input_image",
        "image_url": "data:image/png;base64,ZmFrZS1wbmc=",
    }


def test_call_claude_vision_switches_key_on_rate_limit(monkeypatch):
    calls = []

    class FakeRateLimitError(Exception):
        status_code = 429

    class FakeCompletions:
        create_calls = 0

        def create(self, **kwargs):
            calls.append(kwargs)
            FakeCompletions.create_calls += 1
            if FakeCompletions.create_calls == 2:
                return FakeOpenAIChatResponse()
            raise FakeRateLimitError("rate limit")

    class FakeChat:
        def __init__(self):
            self.completions = FakeCompletions()

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})
            self.chat = FakeChat()

    monkeypatch.setattr(
        "libs.captcha_solver.openai", types.SimpleNamespace(OpenAI=FakeClient)
    )
    _VISION_KEY_POOL.reset()

    result = _call_claude_vision(
        b"fake-png",
        "识别验证码",
        CaptchaConfig(
            timeout_seconds=7,
            api_keys=("key-a", "key-b"),
            key_pool_rpm=120,
            key_cooldown_seconds=30,
        ),
    )

    assert result == '{"captcha_type":"none","confidence":0}'
    client_calls = [call["client"] for call in calls if "client" in call]
    assert [call["api_key"] for call in client_calls] == ["key-a", "key-b"]


def _png_bytes(width: int, height: int) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00" * 8
        + struct.pack(">II", width, height)
        + b"\x00" * 8
    )


class FakeViewportPage(FakeActionPage):
    def __init__(self):
        super().__init__()
        self.viewport_size = {"width": 393, "height": 873}
        self.screenshots = 0

    def screenshot(self, **kwargs):
        self.screenshots += 1
        assert kwargs == {
            "type": "jpeg",
            "full_page": False,
            "scale": "css",
            "quality": 80,
        }
        return _png_bytes(393, 873)


class FakeCssScalePage(FakeActionPage):
    def __init__(self):
        super().__init__()
        self.viewport_size = {"width": 300, "height": 200}
        self.screenshots = 0

    def screenshot(self, **kwargs):
        self.screenshots += 1
        assert kwargs == {
            "type": "jpeg",
            "full_page": False,
            "scale": "css",
            "quality": 80,
        }
        return b"fake-png"


class FakeScreenshotScalePage(FakeActionPage):
    viewport_size = {"width": 300, "height": 200}

    def __init__(self):
        super().__init__()
        self.screenshot_kwargs = []

    def screenshot(self, **kwargs):
        self.screenshot_kwargs.append(kwargs)
        return b"fake-png"


def test_capture_viewport_png_uses_jpeg_with_css_scale():
    page = FakeScreenshotScalePage()

    _capture_viewport_png(page)

    assert page.screenshot_kwargs == [
        {"type": "jpeg", "full_page": False, "scale": "css", "quality": 80}
    ]
    assert page.evaluations == []
    assert page.mouse.clicks == []
    assert page.mouse.moves == []


def test_async_capture_viewport_png_uses_jpeg_with_css_scale():
    page = FakeScreenshotScalePage()

    asyncio.run(_async_capture_viewport_png(page))

    assert page.screenshot_kwargs == [
        {"type": "jpeg", "full_page": False, "scale": "css", "quality": 80}
    ]
    assert page.evaluations == []
    assert page.mouse.clicks == []
    assert page.mouse.moves == []


def test_scroll_to_bottom_before_captcha_screenshot_uses_end_key_and_wheel_scroll():
    page = FakeScreenshotScalePage()

    trace = _scroll_to_bottom_before_screenshot(page)

    assert trace == captcha_solver.CaptchaScrollTrace()
    assert page.keyboard.pressed == ["End"]
    # 主路径改为真实滚轮事件：8 次 page.wheel(0, 1000)，不再走 JS scrollBy。
    assert page.wheels == [(0, 1000)] * 8
    assert page.mouse.moves == [(200.0, 400.0, 1)]
    assert page.scrolls == 0
    assert page.evaluations == []


def test_async_scroll_to_bottom_before_captcha_screenshot_uses_end_key_and_wheel_scroll():
    page = FakeScreenshotScalePage()

    trace = asyncio.run(_async_scroll_to_bottom_before_screenshot(page))

    assert trace == captcha_solver.CaptchaScrollTrace()
    assert page.keyboard.pressed == ["End"]
    # 主路径改为真实滚轮事件：8 次 page.wheel(0, 1000)，不再走 JS scrollBy。
    assert page.wheels == [(0, 1000)] * 8
    assert page.mouse.moves == [(200.0, 400.0, 1)]
    assert page.scrolls == 0
    assert page.evaluations == []


def test_solve_if_present_handles_reply_and_verifies(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"2976","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"none","confidence":0}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=2))

    assert result.attempted is True
    assert result.solved is True
    assert result.captcha_type == "reply"
    assert page.typed_texts == ["2976"]
    # 逐字输入的 delay 在 type_text 内部生效（不再调用 page.wait）。
    assert page.typed == [("2976", 40)]
    # 3 screenshots: attempt_1 recognition + attempt_1 after_action + attempt_2 recognition (returns none)
    assert page.screenshots == 3


def test_solve_if_present_writes_logtools_records(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    logger = FakeLogger()
    responses = [
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"2976","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"none","confidence":0}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr(captcha_solver, "logger", logger)
    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=2))

    assert result.solved is True
    messages = [record[1] for record in logger.records]
    assert "验证码处理开始：max_retries={} min_confidence={}" in messages
    assert "验证码视觉识别结果：attempt={} type={} confidence={}" in messages
    assert "验证码处理结束：未发现验证码" in messages


def test_solve_if_present_retries_age_gate_click_until_verification_is_none(
    monkeypatch,
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"click","confidence":0.99,"reply":null,"click":{"points":[{"x":102,"y":125,"label":"是"}]},"captcha_region":{"x":42,"y":38,"width":193,"height":113}}',
        '{"captcha_type":"click","confidence":0.99,"reply":null,"click":{"points":[{"x":103,"y":295,"label":"是"}]},"captcha_region":{"x":42,"y":210,"width":193,"height":140}}',
        '{"captcha_type":"none","confidence":0}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=3))

    assert result.attempted is True
    assert result.solved is True
    assert result.captcha_type == "click"
    assert page.mouse.clicks == [(102, 125), (103, 295)]
    assert responses == []


def test_solve_if_present_returns_unsolved_when_verification_still_sees_captcha(
    monkeypatch,
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    responses = [
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":30,"y":40}]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":31,"y":40}]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":32,"y":40}]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":33,"y":40}]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":34,"y":40}]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":35,"y":40}]}}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=1))

    assert result.attempted is True
    assert result.solved is False
    assert result.captcha_type == "click"
    assert result.error == "captcha verification failed"


def test_async_solve_if_present_retries_low_confidence_visible_reply(monkeypatch):
    """低置信度但仍识别到可见 reply 验证码时，不应直接判失败。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"reply","confidence":0.64,"reply":{"text":"数学","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.91,"reply":{"text":"6251","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"none","confidence":0}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = asyncio.run(
        captcha_solver.async_solve_if_present(
            page, CaptchaConfig(enabled=True, max_retries=3, min_confidence=0.65)
        )
    )

    assert result.attempted is True
    assert result.solved is True
    assert result.captcha_type == "reply"
    assert page.typed_texts == ["6251"]
    # 拟人节奏：type_text 的逐字 delay 在 600~890ms 之间。
    assert 600 <= page.typed[-1][1] <= 890
    assert responses == []


def test_solve_if_present_retries_low_confidence_visible_reply(monkeypatch):
    """同步路径同样不能因 0.64/0.65 的临界低置信度直接退出。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"reply","confidence":0.64,"reply":{"text":"数学","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.91,"reply":{"text":"6251","input_point":{"x":50,"y":60},"submit_point":{"x":150,"y":60}},"click":{"points":[]}}',
        '{"captcha_type":"none","confidence":0}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(
        page, CaptchaConfig(enabled=True, max_retries=3, min_confidence=0.65)
    )

    assert result.attempted is True
    assert result.solved is True
    assert result.captcha_type == "reply"
    assert page.typed_texts == ["6251"]
    assert page.typed[-1][1] == 40
    assert responses == []


def test_text_captcha_click_misclassification_is_rechecked(monkeypatch):
    """把“数字暗号”输入框误识别成click时，应二次识别为reply。"""
    first = CaptchaRecognition(
        captcha_type="click",
        confidence=0.93,
        click_points=[Point(104, 832)],
        click_labels=["左侧按钮/选项（可见中文“数...”的灰色按钮，疑似确认/继续）"],
    )
    assert _looks_like_text_captcha_click_misclassification(first) is True

    calls = []

    def fake_call(image_bytes, prompt, config):
        calls.append(prompt)
        return (
            '{"captcha_type":"reply","confidence":0.92,'
            '"reply":{"text":"0137","input_point":{"x":390,"y":1235},'
            '"submit_point":null},"click":{"points":[]}}'
        )

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)

    result = _normalize_recognition(
        first, image_bytes=b"image", config=CaptchaConfig(enabled=True)
    )

    assert result.captcha_type == "reply"
    assert result.reply_text == "0137"
    assert result.input_point == Point(390, 1235)
    assert result.click_points == []
    assert len(calls) == 1


def test_captcha_prompts_explicitly_ignore_visual_interference():
    """提示词必须要求模型先隔离验证码小图，忽略背景图/占位符/说明文字干扰。"""
    prompt = captcha_solver.CAPTCHA_RECOGNITION_PROMPT
    recheck_prompt = captcha_solver.TEXT_CAPTCHA_RECHECK_PROMPT

    assert "ignore background photos" in prompt
    assert "placeholder" in prompt
    assert "candidate code image" in prompt
    assert "not the input placeholder" in recheck_prompt
    assert "ignore decorative background" in recheck_prompt


def test_invalid_text_captcha_reply_placeholder_is_rechecked(monkeypatch):
    """AI 把“数字暗号”占位符当答案时，应二次识别图片验证码字符。"""
    first = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.77,
        reply_text="数字",
        input_point=Point(705, 790),
        submit_point=None,
        click_points=[],
    )
    assert _looks_like_invalid_text_captcha_reply(first) is True

    calls = []

    def fake_call(image_bytes, prompt, config):
        calls.append(prompt)
        return (
            '{"captcha_type":"reply","confidence":0.93,'
            '"reply":{"text":"3293","input_point":{"x":165,"y":790},'
            '"submit_point":null},"click":{"points":[]}}'
        )

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)

    result = _normalize_recognition(
        first, image_bytes=b"image", config=CaptchaConfig(enabled=True)
    )

    assert result.captcha_type == "reply"
    assert result.reply_text == "3293"
    assert result.input_point == Point(165, 790)
    assert result.click_points == []
    assert len(calls) == 1


def test_empty_text_captcha_reply_with_high_confidence_is_rechecked(monkeypatch):
    """AI 高置信识别 reply 但答案为空时，不能直接跳过，要二次识别图片验证码。"""
    first = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.91,
        reply_text="",
        input_point=Point(395, 810),
        submit_point=None,
        click_points=[],
    )
    assert _looks_like_invalid_text_captcha_reply(first) is True

    calls = []

    def fake_call(image_bytes, prompt, config):
        calls.append(prompt)
        return (
            '{"captcha_type":"reply","confidence":0.94,'
            '"reply":{"text":"3293","input_point":{"x":165,"y":790},'
            '"submit_point":null},"click":{"points":[]}}'
        )

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)

    result = _normalize_recognition(
        first, image_bytes=b"image", config=CaptchaConfig(enabled=True)
    )

    assert result.captcha_type == "reply"
    assert result.reply_text == "3293"
    assert result.input_point == Point(165, 790)
    assert len(calls) == 1


def test_mask_text_captcha_context_region_keeps_full_size_and_whitens_outer_bands():
    from PIL import Image

    source = Image.new("RGB", (100, 100), "black")
    buffer = io.BytesIO()
    source.save(buffer, format="JPEG", quality=95)

    masked = Image.open(
        io.BytesIO(_mask_text_captcha_context_region(buffer.getvalue()))
    )

    assert masked.size == (100, 100)
    assert masked.getpixel((50, 10)) == (255, 255, 255)
    assert masked.getpixel((50, 90)) == (255, 255, 255)
    assert masked.getpixel((50, 50)) != (255, 255, 255)


def test_invalid_text_captcha_reply_uses_masked_full_image_fallback(monkeypatch):
    """全图二次识别仍空时，应涂白上下干扰区域后保留原图坐标再识别。"""
    first = CaptchaRecognition(
        captcha_type="reply",
        confidence=0.91,
        reply_text="",
        input_point=Point(395, 810),
        submit_point=None,
        click_points=[],
    )
    calls = []

    def fake_call(image_bytes, prompt, config):
        calls.append((image_bytes, prompt))
        if len(calls) == 1:
            return (
                '{"captcha_type":"reply","confidence":0.94,'
                '"reply":{"text":"","input_point":{"x":165,"y":790},'
                '"submit_point":null},"click":{"points":[]}}'
            )
        return (
            '{"captcha_type":"reply","confidence":0.88,'
            '"reply":{"text":"3293","input_point":{"x":165,"y":790},'
            '"submit_point":null},"click":{"points":[]}}'
        )

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    monkeypatch.setattr(
        "libs.captcha_solver._mask_text_captcha_context_region",
        lambda image_bytes: b"masked-full-image",
    )

    result = _normalize_recognition(
        first, image_bytes=b"full-image", config=CaptchaConfig(enabled=True)
    )

    assert result.captcha_type == "reply"
    assert result.reply_text == "3293"
    assert result.input_point == Point(165, 790)
    assert result.confidence == 0.88
    assert calls[1][0] == b"masked-full-image"
    assert len(calls) == 2


def test_load_config_accepts_runtime_values_written_by_kunscan_ini(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("YXAI_API_KEY", raising=False)
    monkeypatch.delenv("YXAI_API_KEYS", raising=False)
    monkeypatch.delenv("VISION_API_KEYS", raising=False)
    monkeypatch.setattr("libs.captcha_solver.VISION_API_MODEL", "gpt-5.4")
    monkeypatch.setattr("config.configs.VISION_API_KEYS", "key-a,key-b")

    config = load_config(
        {
            "captchaEnabled": "1",
            "captchaMaxRetries": "5",
            "captchaTimeout": "20",
            "captchaMinConfidence": "0.65",
            "visionApiKeys": "ignored-ini-key",
            "visionApiBaseUrl": "https://ignored.example/v1",
            "visionApiModel": "ignored-model",
            "visionApiMode": "responses",
        }
    )

    assert config == CaptchaConfig(
        enabled=True,
        max_retries=6,
        timeout_seconds=20,
        min_confidence=0.65,
        api_keys=("key-a", "key-b"),
        api_base_url="https://api.zhongzhuan.chat/v1",
        api_model="gpt-5.4",
        api_mode="chat_completions",
    )


def test_load_config_ignores_legacy_captcha_retry_value_and_uses_fixed_six():
    config = load_config(
        {
            "captchaEnabled": "1",
            "captchaMaxRetries": "9",
            "captchaTimeout": "20",
            "captchaMinConfidence": "0.65",
        }
    )

    assert config.max_retries == 6


def test_solve_if_present_uses_fixed_six_captcha_attempts(monkeypatch):
    """验证码处理固定最多六轮，不再被传入配置缩小或扩大次数。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"reply","confidence":0.95,"reply":{"text":"北京","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.94,"reply":{"text":"上海","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.93,"reply":{"text":"广州","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.92,"reply":{"text":"深圳","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.91,"reply":{"text":"杭州","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.90,"reply":{"text":"成都","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.89,"reply":{"text":"武汉","input_point":{"x":197,"y":520},"submit_point":{"x":197,"y":600}},"click":{"points":[]}}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=2))

    assert result.attempted is True
    assert result.solved is False
    assert result.captcha_type == "reply"
    assert result.error == "captcha verification failed"
    assert page.typed_texts == ["北京", "上海", "广州", "深圳", "杭州", "成都"]
    assert [delay for _text, delay in page.typed] == [40] * 6
    assert len(page.mouse.clicks) == 12
    # 固定六轮动作后会额外做一次最终检测，不继续执行第七段动作。
    assert len(responses) == 0


def test_solve_if_present_detects_stuck_loop(monkeypatch):
    """死循环检测：连续3次识别到相同类型时退出。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    call_count = [0]

    def fake_call(image_bytes, prompt, config):
        call_count[0] += 1
        # 每次都返回相同的验证码（模拟点击无效的死循环）
        return '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"1234","input_point":{"x":100,"y":200},"submit_point":{"x":200,"y":200}},"click":{"points":[]}}'

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=5))

    assert result.attempted is True
    assert result.solved is False
    assert result.error == "captcha stuck in loop"
    # 固定五轮上限前，相同答案连续 3 次仍会触发死循环保护。
    assert call_count[0] == 3


def test_solve_if_present_mixed_type_still_stops_after_fixed_five(monkeypatch):
    """不同类型交替出现也只处理固定五轮。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    responses = [
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"abc","input_point":{"x":100,"y":200},"submit_point":{"x":200,"y":200}},"click":{"points":[]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":50,"y":50}]}}',
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"def","input_point":{"x":100,"y":200},"submit_point":{"x":200,"y":200}},"click":{"points":[]}}',
        '{"captcha_type":"click","confidence":0.9,"reply":null,"click":{"points":[{"x":60,"y":60}]}}',
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"ghi","input_point":{"x":100,"y":200},"submit_point":{"x":200,"y":200}},"click":{"points":[]}}',
        '{"captcha_type":"reply","confidence":0.9,"reply":{"text":"jkl","input_point":{"x":100,"y":200},"submit_point":{"x":200,"y":200}},"click":{"points":[]}}',
    ]

    def fake_call(image_bytes, prompt, config):
        return responses.pop(0)

    monkeypatch.setattr("libs.captcha_solver._call_claude_vision", fake_call)
    page = FakeViewportPage()

    result = solve_if_present(page, CaptchaConfig(enabled=True, max_retries=2))

    assert result.attempted is True
    assert result.solved is False
    assert result.error == "captcha verification failed"
    assert len(responses) == 0


class FakeBinaryGateFrame:
    """复刻真实 CLICKABLE_POINT_SCRIPT 的语义：

    布局——"否" 按钮中心 (219,364)，"能" 按钮中心 (217,411)，上下紧邻。
    脚本逻辑：label 文本匹配优先于坐标命中。给了 label="能" 时，
    即使 AI 坐标 (222,376) 落在 "否" 按钮区域内，也应返回真正的 "能" 按钮坐标。
    """

    BUTTONS = {"否": Point(219, 364), "能": Point(217, 411)}

    def __init__(self):
        self.evaluations = []

    @property
    def main_frame(self):
        return self

    def frames(self):
        return [self]

    def _which_button_at(self, x, y):
        # 模拟 elementFromPoint：y 落在 [349,379) 命中"否"，[396,426) 命中"能"。
        if 349 <= y < 379:
            return "否"
        if 396 <= y < 426:
            return "能"
        return None

    def evaluate(self, script, arg=None):
        self.evaluations.append((script, arg))
        if arg is not None and (
            "CLICKABLE" in script
            or "isClickable" in script
            or "elementFromPoint" in script
        ):
            x, y, label = arg["x"], arg["y"], arg.get("label", "")
            label = (label or "").strip()
            # First try: label 精确匹配优先（单字精确，"不能"≠"能"）。
            if label and label in self.BUTTONS:
                pt = self.BUTTONS[label]
                return {"x": pt.x, "y": pt.y, "reason": "label-match"}
            # 回退：坐标命中。
            hit = self._which_button_at(x, y)
            if hit is not None:
                return {"x": x, "y": y, "reason": "hit-clickable"}
            return None
        return None


def test_resolve_click_point_label_priority_over_hit():
    """AI 坐标偏到相邻的相反按钮上时，label 文本匹配必须优先纠偏回正确按钮。

    复现线上 bug：问题"能否接受..."，AI 报 label="能" 但坐标 (222,376)
    实际落在紧邻的"否"按钮上。旧逻辑 hit-clickable 短路会点到"否"导致验证失败；
    新逻辑应按 label 纠偏到"能"(217,411)。
    """
    frame = FakeBinaryGateFrame()
    corrected = asyncio.run(
        _async_resolve_click_point(frame, Point(222, 376), label="能")
    )
    # 必须纠偏到真正的"能"按钮，而不是停留在命中的"否"按钮坐标。
    assert corrected == Point(217, 411)


def test_resolve_click_point_no_label_falls_back_to_hit():
    """无 label 时回退到坐标命中，保持原有行为。"""
    frame = FakeBinaryGateFrame()
    corrected = asyncio.run(
        _async_resolve_click_point(frame, Point(222, 364), label="")
    )
    # 命中"否"区域，无 label 不纠偏，保留原坐标。
    assert corrected == Point(222, 364)


# --- Task 6: 验证码点选顺序识别与排序 ---


def test_parse_click_recognition_json_reads_point_orders():
    raw = """
    {
      "captcha_type": "click",
      "confidence": 0.88,
      "click": {
        "points": [
          {"x": 91, "y": 112, "label": "悠", "order": 2},
          {"x": 178, "y": 143, "label": "刻", "order": 1}
        ]
      }
    }
    """

    result = parse_recognition_json(raw)

    assert result.captcha_type == "click"
    assert result.click_points == [Point(91, 112), Point(178, 143)]
    assert result.click_labels == ["悠", "刻"]
    assert result.click_orders == [2, 1]


def test_parse_click_recognition_json_missing_order_is_none():
    raw = """
    {
      "captcha_type": "click",
      "confidence": 0.88,
      "click": {
        "points": [
          {"x": 91, "y": 112, "label": "悠"},
          {"x": 178, "y": 143, "label": "刻"}
        ]
      }
    }
    """

    result = parse_recognition_json(raw)

    assert result.click_points == [Point(91, 112), Point(178, 143)]
    assert result.click_orders == [None, None]
    assert len(result.click_orders) == len(result.click_points)


def test_parse_click_recognition_json_non_int_order_is_none():
    raw = """
    {
      "captcha_type": "click",
      "confidence": 0.88,
      "click": {
        "points": [
          {"x": 91, "y": 112, "label": "悠", "order": "abc"},
          {"x": 178, "y": 143, "label": "刻", "order": 3}
        ]
      }
    }
    """

    result = parse_recognition_json(raw)

    assert result.click_orders == [None, 3]


def test_order_click_points_single_point_keeps_order():
    points = [Point(10, 20)]

    ordered = order_click_points(points, ["A"], [1])

    assert len(ordered) == 1
    assert ordered[0].point == Point(10, 20)
    assert ordered[0].label == "A"
    assert ordered[0].order == 1
    assert ordered[0].original_index == 0


def test_order_click_points_multi_point_sorts_ascending_by_order():
    points = [Point(1, 1), Point(2, 2), Point(3, 3)]
    labels = ["a", "b", "c"]
    orders = [3, 1, 2]

    ordered = order_click_points(points, labels, orders)

    assert [item.point for item in ordered] == [
        Point(2, 2),
        Point(3, 3),
        Point(1, 1),
    ]
    assert [item.order for item in ordered] == [1, 2, 3]
    # original_index 作为稳定排序的次序保留。
    assert [item.original_index for item in ordered] == [1, 2, 0]


def test_order_click_points_partial_orders_fallback_to_original():
    points = [Point(1, 1), Point(2, 2), Point(3, 3)]
    orders = [1, None, 2]

    ordered = order_click_points(points, None, orders)

    # 存在缺失 order 时整体回退到识别原始顺序，不做部分排序。
    assert [item.point for item in ordered] == [
        Point(1, 1),
        Point(2, 2),
        Point(3, 3),
    ]
    assert [item.original_index for item in ordered] == [0, 1, 2]


def test_order_click_points_orders_none_keeps_original():
    points = [Point(5, 5), Point(6, 6)]

    ordered = order_click_points(points, None, None)

    assert [item.point for item in ordered] == [Point(5, 5), Point(6, 6)]
    assert all(item.order is None for item in ordered)


def test_order_click_points_empty_returns_empty():
    assert order_click_points([]) == []
    assert order_click_points(None) == []


def test_order_click_points_short_labels_and_orders_are_padded():
    points = [Point(1, 1), Point(2, 2), Point(3, 3)]
    labels = ["only-first"]
    orders = [9]

    ordered = order_click_points(points, labels, orders)

    assert len(ordered) == 3
    assert ordered[0].label == "only-first"
    assert ordered[1].label == ""
    assert ordered[2].label == ""
    # orders 长度不足导致存在 None，整体回退到原始顺序。
    assert [item.point for item in ordered] == [
        Point(1, 1),
        Point(2, 2),
        Point(3, 3),
    ]


def test_order_click_points_bool_order_is_invalid_and_falls_back():
    # bool 是 int 的子类，但不应被当作有效 order；存在无效项 -> 整体回退原始顺序。
    points = [Point(1, 1), Point(2, 2)]
    orders = [True, 2]

    ordered = order_click_points(points, None, orders)

    assert [item.order for item in ordered] == [None, 2]
    assert [item.point for item in ordered] == [Point(1, 1), Point(2, 2)]


def test_order_click_points_duplicate_orders_keep_stable_tiebreak():
    points = [Point(10, 10), Point(20, 20), Point(30, 30)]
    orders = [1, 1, 2]

    ordered = order_click_points(points, None, orders)

    # 相同 order 按 original_index 稳定排序：原索引 0、1 保持先后，再到 order=2。
    assert [item.original_index for item in ordered] == [0, 1, 2]
    assert [item.point for item in ordered] == [
        Point(10, 10),
        Point(20, 20),
        Point(30, 30),
    ]


def test_order_click_points_never_raises_on_bad_points():
    class _Boom:
        def __iter__(self):
            raise RuntimeError("无法迭代的 points")

    # 传入会在迭代时抛异常的对象，函数必须吞掉异常并返回空列表，绝不抛出。
    assert order_click_points(_Boom()) == []  # type: ignore[arg-type]


def test_act_on_click_recognition_clicks_in_specified_order():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        click_points=[Point(30, 40), Point(90, 120)],
        click_orders=[2, 1],
    )

    acted = _act_on_recognition(
        page,
        recognition,
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    # order=[2,1] 表示先点第二个再点第一个。
    assert page.mouse.clicks == [(90, 120), (30, 40)]


def test_async_act_on_click_recognition_clicks_in_specified_order():
    page = FakeActionPage()
    recognition = CaptchaRecognition(
        captcha_type="click",
        confidence=0.9,
        click_points=[Point(30, 40), Point(90, 120)],
        click_orders=[2, 1],
    )

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            recognition,
            screenshot_size=(300, 200),
            viewport_size=(300, 200),
        )
    )

    assert acted is True
    assert page.mouse.clicks == [(90, 120), (30, 40)]


# ---------------------------------------------------------------------------
# T9：答案输入 / 分段滚动必须走可信事件，JS 只做兜底
# ---------------------------------------------------------------------------


class FakeTypeTextFailingPage(FakeActionPage):
    """type_text 失败的桩：用于证明 JS setter 只是兜底路径。"""

    def type_text(self, text, delay_ms=0):
        raise RuntimeError("type_text unsupported")


class FakeWheelFailingPage(FakeActionPage):
    """滚轮失败的桩：用于证明 JS scrollBy 只是兜底路径。"""

    def wheel(self, delta_x, delta_y):
        raise RuntimeError("wheel unsupported")


def _reply_recognition(text="2976"):
    return CaptchaRecognition(
        captcha_type="reply",
        confidence=0.9,
        reply_text=text,
        input_point=Point(50, 60),
        submit_point=None,
        click_points=[],
    )


def test_reply_answer_prefers_type_text_over_js_setter():
    """答案输入主路径是 type_text（可信按键事件），不产生 JS setter 赋值。"""
    page = FakeActionPage()

    acted = _act_on_recognition(
        page,
        _reply_recognition(),
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.typed == [("2976", 40)]
    assert page.inserted == []


def test_reply_answer_falls_back_to_js_setter_when_type_text_fails():
    """type_text 失败时 JS 兜底仍能写入（目标非标准 input 的兼容路径）。"""
    page = FakeTypeTextFailingPage()

    acted = _act_on_recognition(
        page,
        _reply_recognition(),
        screenshot_size=(300, 200),
        viewport_size=(300, 200),
    )

    assert acted is True
    assert page.typed == []
    assert page.inserted == ["2976"]


def test_async_reply_answer_prefers_type_text_over_js_setter(monkeypatch):
    """异步主路径同样走 type_text，delay 由 type_text 内部处理。"""
    monkeypatch.setattr(captcha_solver.random, "randint", lambda _start, _end: 700)
    page = FakeActionPage()

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            _reply_recognition(),
            screenshot_size=(300, 200),
            viewport_size=(300, 200),
        )
    )

    assert acted is True
    assert page.typed == [("2976", 700)]
    assert page.inserted == []


def test_async_reply_answer_falls_back_to_js_when_type_text_fails(monkeypatch):
    """异步 type_text 失败时同样退回 JS 兜底。"""
    monkeypatch.setattr(captcha_solver.random, "randint", lambda _start, _end: 700)
    page = FakeTypeTextFailingPage()

    acted = asyncio.run(
        _async_act_on_recognition(
            page,
            _reply_recognition(),
            screenshot_size=(300, 200),
            viewport_size=(300, 200),
        )
    )

    assert acted is True
    assert page.typed == []
    assert page.inserted == ["2976"]


def test_scroll_to_bottom_falls_back_to_js_when_wheel_fails():
    """滚轮不可用时 JS scrollBy 兜底：同步路径仍能滚 8 段。"""
    page = FakeWheelFailingPage()

    _scroll_to_bottom_before_screenshot(page)

    assert page.wheels == []
    assert page.scrolls == 8
    assert len(page.evaluations) == 8


def test_async_scroll_to_bottom_falls_back_to_js_when_wheel_fails():
    """滚轮不可用时 JS scrollBy 兜底：异步路径仍能滚 8 段。"""
    page = FakeWheelFailingPage()

    asyncio.run(_async_scroll_to_bottom_before_screenshot(page))

    assert page.wheels == []
    assert page.scrolls == 8
    assert len(page.evaluations) == 8
