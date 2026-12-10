from __future__ import annotations

import inspect
import json
import random
from dataclasses import dataclass
from enum import Enum

from config.configs import (
    AUTO_REPLY_TONE_PRESETS,
    AUTO_REPLY_VISUAL_PROMPT_TEMPLATE,
    AUTO_REPLY_VISUAL_SYSTEM_PROMPT,
)
from libs.captcha_solver import (
    CaptchaConfig,
    Point,
    _async_capture_viewport_png,
    _async_page_mouse_click,
    _call_claude_vision,
    _capture_viewport_png,
    _format_point,
    _format_points,
    _page_mouse_click,
    _scale_point,
)
from libs.logtools import logger


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


class AutoReplyStatus(str, Enum):
    SENT = "sent"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class AutoReplyConfig:
    enabled: bool = False
    keyword_replies: list[tuple[str, str]] | None = None
    default_reply: str = ""
    input_selector: str = ""
    send_selector: str = ""
    allow_fallback_detection: bool = True
    reply_rate: float = 1.0
    tone_preset: str = "default"

    def __post_init__(self):
        if self.keyword_replies is None:
            object.__setattr__(self, "keyword_replies", [])
        object.__setattr__(self, "reply_rate", _clamp_rate(self.reply_rate))
        object.__setattr__(
            self, "tone_preset", _normalize_tone_preset(self.tone_preset)
        )

    @classmethod
    def from_raw(
        cls,
        enabled="0",
        keyword_rules="",
        default_reply="",
        input_selector="",
        send_selector="",
        allow_fallback_detection="1",
        reply_rate="1",
        tone_preset="default",
    ):
        return cls(
            enabled=_to_bool(enabled),
            keyword_replies=_parse_keyword_rules(keyword_rules),
            default_reply=str(default_reply).strip(),
            input_selector=str(input_selector).strip(),
            send_selector=str(send_selector).strip(),
            allow_fallback_detection=_to_bool(allow_fallback_detection),
            reply_rate=_clamp_rate(reply_rate),
            tone_preset=_normalize_tone_preset(tone_preset),
        )


@dataclass(frozen=True)
class AutoReplyResult:
    status: AutoReplyStatus
    reason: str = ""
    reply: str = ""


@dataclass(frozen=True)
class AutoReplyVisualAction:
    action: str
    confidence: float = 0.0
    reply_text: str = ""
    input_point: Point | None = None
    submit_point: Point | None = None
    click_points: list[Point] | None = None


def _to_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "是", "开启"}


def _parse_keyword_rules(raw_rules):
    rules = []
    for line in str(raw_rules).splitlines():
        if "=" not in line:
            continue
        keyword, reply = line.split("=", 1)
        keyword = keyword.strip()
        reply = reply.strip()
        if keyword and reply:
            rules.append((keyword, reply))
    return rules


def _clamp_rate(value):
    try:
        rate = float(str(value).strip())
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, min(1.0, rate))


def _normalize_tone_preset(value):
    key = str(value or "default").strip()
    return key if key in AUTO_REPLY_TONE_PRESETS else "default"


def should_auto_reply(config, random_value=None):
    if not config.enabled:
        return False
    roll = random.random() if random_value is None else float(random_value)
    return roll <= getattr(config, "reply_rate", 1.0)


def choose_reply(page_text, config):
    text = page_text or ""
    for keyword, reply in config.keyword_replies:
        if keyword in text:
            return reply
    if config.default_reply:
        return config.default_reply
    return None


def apply_tone_preset(reply, config):
    if not reply:
        return reply
    preset = AUTO_REPLY_TONE_PRESETS.get(
        _normalize_tone_preset(getattr(config, "tone_preset", "default")),
        AUTO_REPLY_TONE_PRESETS["default"],
    )
    text = str(reply).strip()
    prefix = preset.get("prefix", "")
    suffix = preset.get("suffix", "")
    if not prefix and not suffix:
        return text
    return f"{prefix}{text}{suffix}"


def run_auto_reply(page, config, random_value=None):
    if not config.enabled:
        logger.info("自动回复跳过：未启用")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "disabled")
    if not should_auto_reply(config, random_value=random_value):
        logger.info(
            "自动回复跳过：命中回复比例限制 reply_rate={}",
            getattr(config, "reply_rate", 1.0),
        )
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "rate_limited")

    logger.info("自动回复开始：使用AI视觉识别截图")
    try:
        action, screenshot_size, viewport_size = recognize_auto_reply_visual_action(
            page, config
        )
    except Exception as exc:
        logger.exception("自动回复视觉识别失败：{}", type(exc).__name__)
        return AutoReplyResult(
            AutoReplyStatus.FAILED, f"vision_failed: {type(exc).__name__}"
        )

    logger.info(
        "自动回复视觉识别结果：action={} confidence={}",
        action.action,
        action.confidence,
    )
    logger.info(
        "自动回复视觉识别详情：action={} confidence={} input_point={} submit_point={} click_points={} text={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        _format_point(action.input_point),
        _format_point(action.submit_point),
        _format_points(action.click_points),
        action.reply_text,
        screenshot_size,
        viewport_size,
    )
    if action.action == "none":
        logger.info("自动回复结束：未识别到可处理的视觉动作")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "no_visual_action")
    if action.action == "captcha_reply":
        logger.info("自动回复跳过：识别到验证码动作，交给自动验证码模块处理")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "captcha_action_ignored")

    reply_text = (
        apply_tone_preset(action.reply_text, config)
        if action.action == "reply"
        else action.reply_text
    )
    if action.action == "reply" and reply_text != action.reply_text:
        action = AutoReplyVisualAction(
            action=action.action,
            confidence=action.confidence,
            reply_text=reply_text,
            input_point=action.input_point,
            submit_point=action.submit_point,
            click_points=action.click_points,
        )

    try:
        acted = act_on_visual_action(page, action, screenshot_size, viewport_size)
    except Exception as exc:
        logger.exception(
            "自动回复视觉动作执行失败：action={} error={}", action.action, exc
        )
        return AutoReplyResult(
            AutoReplyStatus.FAILED, f"visual_action_failed: {exc}", reply_text
        )
    if not acted:
        logger.warning(
            "自动回复视觉动作跳过：action={} confidence={}",
            action.action,
            action.confidence,
        )
        return AutoReplyResult(
            AutoReplyStatus.FAILED, "visual_action_skipped", reply_text
        )
    logger.info(
        "自动回复完成：action={} reply_length={}", action.action, len(reply_text or "")
    )
    return AutoReplyResult(AutoReplyStatus.SENT, reply=reply_text)


async def async_run_auto_reply(page, config, random_value=None):
    if not config.enabled:
        logger.info("自动回复跳过：未启用")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "disabled")
    if not should_auto_reply(config, random_value=random_value):
        logger.info(
            "自动回复跳过：命中回复比例限制 reply_rate={}",
            getattr(config, "reply_rate", 1.0),
        )
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "rate_limited")

    logger.info("自动回复开始：使用AI视觉识别截图")
    try:
        (
            action,
            screenshot_size,
            viewport_size,
        ) = await async_recognize_auto_reply_visual_action(page, config)
    except Exception as exc:
        logger.exception("自动回复视觉识别失败：{}", type(exc).__name__)
        return AutoReplyResult(
            AutoReplyStatus.FAILED, f"vision_failed: {type(exc).__name__}"
        )

    logger.info(
        "自动回复视觉识别结果：action={} confidence={}",
        action.action,
        action.confidence,
    )
    logger.info(
        "自动回复视觉识别详情：action={} confidence={} input_point={} submit_point={} click_points={} text={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        _format_point(action.input_point),
        _format_point(action.submit_point),
        _format_points(action.click_points),
        action.reply_text,
        screenshot_size,
        viewport_size,
    )
    if action.action == "none":
        logger.info("自动回复结束：未识别到可处理的视觉动作")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "no_visual_action")
    if action.action == "captcha_reply":
        logger.info("自动回复跳过：识别到验证码动作，交给自动验证码模块处理")
        return AutoReplyResult(AutoReplyStatus.SKIPPED, "captcha_action_ignored")

    reply_text = (
        apply_tone_preset(action.reply_text, config)
        if action.action == "reply"
        else action.reply_text
    )
    if action.action == "reply" and reply_text != action.reply_text:
        action = AutoReplyVisualAction(
            action=action.action,
            confidence=action.confidence,
            reply_text=reply_text,
            input_point=action.input_point,
            submit_point=action.submit_point,
            click_points=action.click_points,
        )

    try:
        acted = await async_act_on_visual_action(
            page, action, screenshot_size, viewport_size
        )
    except Exception as exc:
        logger.exception(
            "自动回复视觉动作执行失败：action={} error={}", action.action, exc
        )
        return AutoReplyResult(
            AutoReplyStatus.FAILED, f"visual_action_failed: {exc}", reply_text
        )
    if not acted:
        logger.warning(
            "自动回复视觉动作跳过：action={} confidence={}",
            action.action,
            action.confidence,
        )
        return AutoReplyResult(
            AutoReplyStatus.FAILED, "visual_action_skipped", reply_text
        )
    logger.info(
        "自动回复完成：action={} reply_length={}", action.action, len(reply_text or "")
    )
    return AutoReplyResult(AutoReplyStatus.SENT, reply=reply_text)


def parse_visual_action_json(raw_text):
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end >= start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return AutoReplyVisualAction("none", 0.0, click_points=[])
    if not isinstance(data, dict):
        return AutoReplyVisualAction("none", 0.0, click_points=[])
    action = str(data.get("action", "none")).strip().lower()
    if action not in {"reply", "captcha_reply", "click", "input_age", "none"}:
        action = "none"
    click_points = []
    for item in (
        data.get("click_points", [])
        if isinstance(data.get("click_points"), list)
        else []
    ):
        point = _point_from_mapping(item)
        if point is not None:
            click_points.append(point)
    reply_text = str(data.get("reply_text") or "").strip()
    return AutoReplyVisualAction(
        action=action,
        confidence=_safe_float(data.get("confidence"), 0.0),
        reply_text=reply_text,
        input_point=_point_from_mapping(data.get("input_point")),
        submit_point=_point_from_mapping(data.get("submit_point")),
        click_points=click_points,
    )


def recognize_auto_reply_visual_action(page, config, age=None):
    age = age or random.randint(25, 30)
    image_bytes, screenshot_size, viewport_size = _capture_viewport_png(page)
    page_context = collect_page_context(page)
    prompt = _build_visual_prompt(config, age, page_context)
    raw = _call_claude_vision(
        image_bytes,
        prompt,
        _vision_config(config),
        system_prompt=AUTO_REPLY_VISUAL_SYSTEM_PROMPT,
    )
    logger.info("自动回复AI原始识别结果：{}", str(raw)[:2000])
    return parse_visual_action_json(raw), screenshot_size, viewport_size


async def async_recognize_auto_reply_visual_action(page, config, age=None):
    age = age or random.randint(25, 30)
    image_bytes, screenshot_size, viewport_size = await _async_capture_viewport_png(
        page
    )
    page_context = await async_collect_page_context(page)
    prompt = _build_visual_prompt(config, age, page_context)
    raw = _call_claude_vision(
        image_bytes,
        prompt,
        _vision_config(config),
        system_prompt=AUTO_REPLY_VISUAL_SYSTEM_PROMPT,
    )
    logger.info("自动回复AI原始识别结果：{}", str(raw)[:2000])
    return parse_visual_action_json(raw), screenshot_size, viewport_size


def act_on_visual_action(
    page, action, screenshot_size, viewport_size, min_confidence=0.65
):
    logger.info(
        "自动回复视觉动作计划：action={} confidence={} input_point={} submit_point={} click_points={} text={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        _format_point(action.input_point),
        _format_point(action.submit_point),
        _format_points(action.click_points),
        action.reply_text,
        screenshot_size,
        viewport_size,
    )
    if action.confidence < min_confidence:
        logger.warning(
            "自动回复视觉动作跳过：置信度过低 confidence={} min_confidence={}",
            action.confidence,
            min_confidence,
        )
        return False
    if action.action in {"reply", "captcha_reply", "input_age"}:
        if not action.reply_text or action.input_point is None:
            logger.warning(
                "自动回复视觉动作跳过：缺少输入文本或输入框坐标 text_present={} input_point={}",
                bool(action.reply_text),
                _format_point(action.input_point),
            )
            return False
        input_point = _scale_point(action.input_point, screenshot_size, viewport_size)
        logger.info(
            "自动回复输入框点击：识别坐标={} 实际点击坐标={} text={}",
            _format_point(action.input_point),
            _format_point(input_point),
            action.reply_text,
        )
        _page_mouse_click(page, input_point)
        logger.info("自动回复输入内容：{}", action.reply_text)
        page.keyboard.type(action.reply_text, delay=35)
        if action.submit_point is not None:
            submit_point = _scale_point(
                action.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "自动回复提交点击：识别坐标={} 实际点击坐标={}",
                _format_point(action.submit_point),
                _format_point(submit_point),
            )
            _page_mouse_click(page, submit_point)
        else:
            logger.info("自动回复提交动作：未识别提交按钮坐标，按 Enter")
            page.keyboard.press("Enter")
        return True
    if action.action == "click":
        points = action.click_points or []
        if not points:
            logger.warning("自动回复点击动作跳过：未识别到需要点击的坐标")
            return False
        for index, point in enumerate(points, 1):
            scaled = _scale_point(point, screenshot_size, viewport_size)
            logger.info(
                "自动回复页面点击：index={} 识别坐标={} 实际点击坐标={}",
                index,
                _format_point(point),
                _format_point(scaled),
            )
            _page_mouse_click(page, scaled)
            page.wait_for_timeout(180)
        return True
    return False


async def async_act_on_visual_action(
    page, action, screenshot_size, viewport_size, min_confidence=0.65
):
    logger.info(
        "自动回复视觉动作计划：action={} confidence={} input_point={} submit_point={} click_points={} text={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        _format_point(action.input_point),
        _format_point(action.submit_point),
        _format_points(action.click_points),
        action.reply_text,
        screenshot_size,
        viewport_size,
    )
    if action.confidence < min_confidence:
        logger.warning(
            "自动回复视觉动作跳过：置信度过低 confidence={} min_confidence={}",
            action.confidence,
            min_confidence,
        )
        return False
    if action.action in {"reply", "captcha_reply", "input_age"}:
        if not action.reply_text or action.input_point is None:
            logger.warning(
                "自动回复视觉动作跳过：缺少输入文本或输入框坐标 text_present={} input_point={}",
                bool(action.reply_text),
                _format_point(action.input_point),
            )
            return False
        input_point = _scale_point(action.input_point, screenshot_size, viewport_size)
        logger.info(
            "自动回复输入框点击：识别坐标={} 实际点击坐标={} text={}",
            _format_point(action.input_point),
            _format_point(input_point),
            action.reply_text,
        )
        await _async_page_mouse_click(page, input_point)
        logger.info("自动回复输入内容：{}", action.reply_text)
        await _maybe_await(page.keyboard.type(action.reply_text, delay=35))
        if action.submit_point is not None:
            submit_point = _scale_point(
                action.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "自动回复提交点击：识别坐标={} 实际点击坐标={}",
                _format_point(action.submit_point),
                _format_point(submit_point),
            )
            await _async_page_mouse_click(page, submit_point)
        else:
            logger.info("自动回复提交动作：未识别提交按钮坐标，按 Enter")
            await _maybe_await(page.keyboard.press("Enter"))
        return True
    if action.action == "click":
        points = action.click_points or []
        if not points:
            logger.warning("自动回复点击动作跳过：未识别到需要点击的坐标")
            return False
        for index, point in enumerate(points, 1):
            scaled = _scale_point(point, screenshot_size, viewport_size)
            logger.info(
                "自动回复页面点击：index={} 识别坐标={} 实际点击坐标={}",
                index,
                _format_point(point),
                _format_point(scaled),
            )
            await _async_page_mouse_click(page, scaled)
            await _maybe_await(page.wait_for_timeout(180))
        return True
    return False


def collect_page_context(page, limit=1800):
    try:
        context = page.evaluate(
            r"""() => {
                const visible = (el) => {
                    const style = window.getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    return style && style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
                };
                const inputs = Array.from(document.querySelectorAll('input, textarea, [contenteditable=\"true\"]'))
                    .filter(visible)
                    .slice(0, 12)
                    .map((el) => {
                        const value = el.value || el.innerText || el.textContent || '';
                        const placeholder = el.getAttribute('placeholder') || '';
                        const label = el.getAttribute('aria-label') || el.getAttribute('title') || '';
                        return [label, placeholder, value].filter(Boolean).join(' / ');
                    })
                    .filter(Boolean);
                const bodyText = (document.body && document.body.innerText || '').replace(/\s+/g, ' ').trim();
                return JSON.stringify({title: document.title || '', url: location.href, inputs, bodyText: bodyText.slice(0, 1400)});
            }"""
        )
    except Exception as exc:
        logger.info("自动回复页面上下文提取失败：{}", type(exc).__name__)
        return ""
    return str(context or "")[:limit]


async def async_collect_page_context(page, limit=1800):
    try:
        context = await _maybe_await(
            page.evaluate(
                r"""() => {
                const visible = (el) => {
                    const style = window.getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    return style && style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
                };
                const inputs = Array.from(document.querySelectorAll('input, textarea, [contenteditable=\"true\"]'))
                    .filter(visible)
                    .slice(0, 12)
                    .map((el) => {
                        const value = el.value || el.innerText || el.textContent || '';
                        const placeholder = el.getAttribute('placeholder') || '';
                        const label = el.getAttribute('aria-label') || el.getAttribute('title') || '';
                        return [label, placeholder, value].filter(Boolean).join(' / ');
                    })
                    .filter(Boolean);
                const bodyText = (document.body && document.body.innerText || '').replace(/\s+/g, ' ').trim();
                return JSON.stringify({title: document.title || '', url: location.href, inputs, bodyText: bodyText.slice(0, 1400)});
            }"""
            )
        )
    except Exception as exc:
        logger.info("自动回复页面上下文提取失败：{}", type(exc).__name__)
        return ""
    return str(context or "")[:limit]


def _build_visual_prompt(config, age, page_context=""):
    rules = []
    for keyword, reply in config.keyword_replies:
        rules.append(f"- 如果截图文字/语义匹配“{keyword}”，reply_text 返回：{reply}")
    reply_rules = "\n".join(rules) if rules else "无"
    toned_default_reply = (
        apply_tone_preset(config.default_reply, config) if config.default_reply else ""
    )
    return AUTO_REPLY_VISUAL_PROMPT_TEMPLATE.format(
        age=age,
        reply_rules=reply_rules,
        default_reply=config.default_reply or "无",
        toned_default_reply=toned_default_reply or "无",
        page_context=page_context or "无",
    )


def _vision_config(config):
    return CaptchaConfig(timeout_seconds=20)


def _point_from_mapping(value):
    if not isinstance(value, dict):
        return None
    try:
        return Point(int(value["x"]), int(value["y"]))
    except (KeyError, TypeError, ValueError):
        return None


def _safe_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def extract_page_text(page):
    try:
        return page.locator("body").inner_text(timeout=3000)
    except Exception:
        return ""


def handle_auto_reply_prompts(page, random_age=None, page_text=None):
    actions = []
    page_text = extract_page_text(page) if page_text is None else page_text
    random_age = random_age or (lambda: random.randint(25, 30))

    if _mentions_over_24(page_text):
        if _click_first_visible(page, _yes_button_selectors()):
            actions.append("clicked_yes_over_24")

    if _mentions_age(page_text):
        age = str(max(25, min(30, int(random_age()))))
        if _fill_first_visible(page, _age_input_selectors(), age):
            actions.append("filled_age")

    if _mentions_click_prompt(page_text):
        if _click_first_visible(page, _generic_click_button_selectors()):
            actions.append("clicked_prompt_button")

    return actions


def _mentions_over_24(text):
    return any(
        marker in str(text)
        for marker in ["满24", "满 24", "年满24", "24岁", "24 周岁", "24周岁"]
    )


def _mentions_age(text):
    lowered = str(text).lower()
    return any(marker in lowered for marker in ["年纪", "年龄", "age"])


def _mentions_click_prompt(text):
    return "点击" in str(text)


def _yes_button_selectors():
    return [
        "button:has-text('是')",
        "button:has-text('已满')",
        "button:has-text('确认')",
        "button:has-text('确定')",
        "[role='button']:has-text('是')",
        "text=是",
        "text=已满",
    ]


def _generic_click_button_selectors():
    return [
        "button:has-text('点击')",
        "button:has-text('继续')",
        "button:has-text('开始')",
        "button:has-text('确定')",
        "button:has-text('确认')",
        "[role='button']:has-text('点击')",
        "[role='button']:has-text('继续')",
        "text=点击",
        "text=继续",
    ]


def _age_input_selectors():
    return [
        "input[name*='age' i]",
        "input[id*='age' i]",
        "input[placeholder*='年龄']",
        "input[placeholder*='年纪']",
        "input[type='number']",
        "input[type='text']",
    ]


def find_input_locator(page, config):
    selectors = []
    if config.input_selector:
        selectors.append(config.input_selector)
    if config.allow_fallback_detection:
        selectors.extend(
            [
                "textarea",
                "input[type='text']",
                "input[type='search']",
                "input[type='tel']",
                "input[type='email']",
                "input:not([type])",
                "[contenteditable='true']",
                "[contenteditable='']",
                "[role='textbox']",
                ".reply-input",
                ".chat-input",
                ".comment-input",
            ]
        )
    return _first_visible_locator(page, selectors)


def find_send_locator(page, config):
    selectors = []
    if config.send_selector:
        selectors.append(config.send_selector)
    if config.allow_fallback_detection:
        selectors.extend(
            [
                "button:has-text('发送')",
                "button:has-text('提交')",
                "button:has-text('回复')",
                "button:has-text('确定')",
                "text=发送",
                "text=提交",
                "text=回复",
                "text=确定",
                "[role='button']:has-text('发送')",
                "[role='button']:has-text('提交')",
            ]
        )
    return _first_visible_locator(page, selectors)


def _first_visible_locator(page, selectors):
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            first = locator.first()
            if first.is_visible(timeout=500):
                return first
        except Exception:
            continue
    return None


def _click_first_visible(page, selectors):
    locator = _first_visible_locator(page, selectors)
    if locator is None:
        return False
    try:
        locator.click()
        return True
    except Exception:
        return False


def _fill_first_visible(page, selectors, value):
    locator = _first_visible_locator(page, selectors)
    if locator is None:
        return False
    try:
        _fill_or_type(locator, value)
        return True
    except Exception:
        return False


def _fill_or_type(locator, text):
    try:
        locator.fill(text)
        return
    except Exception:
        pass
    locator.click()
    try:
        locator.press("Meta+A")
    except Exception:
        try:
            locator.press("Control+A")
        except Exception:
            pass
    try:
        locator.type(text, delay=35)
    except Exception:
        locator.press(text)
