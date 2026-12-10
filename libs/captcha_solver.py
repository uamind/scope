from __future__ import annotations

import base64
import importlib
import inspect
import io
import json
import random
import re
import struct
import urllib.error
from dataclasses import dataclass
from typing import Any, Mapping, cast

import httpx
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from config.configs import (
    CAPTCHA_MAX_RETRIES,
    CAPTCHA_RECOGNITION_PROMPT,
    CAPTCHA_SYSTEM_PROMPT,
    CAPTCHA_VERIFY_PROMPT,
    VISION_API_BASE_URL,
    VISION_API_MODE,
    VISION_API_MODEL,
    VISION_KEY_COOLDOWN_SECONDS,
    VISION_KEY_POOL_RPM,
    VISION_SCREENSHOT_FORMAT,
    VISION_SCREENSHOT_QUALITY,
)
from libs import trace_artifacts
from libs.browser_driver.contract import DriverFrame, DriverPage
from libs.captcha_ordering import order_click_points
from libs.logtools import logger
from libs.vision_key_pool import VisionApiKeyPool, parse_vision_api_keys


@dataclass(frozen=True)
class CaptchaScrollTrace:
    before_y: int = 0
    after_y: int = 0
    max_y: int = 0
    page_height: int = 0
    viewport_height: int = 0
    iframe_before_y: int = 0
    iframe_after_y: int = 0
    iframe_max_y: int = 0
    iframe_height: int = 0
    iframe_viewport_height: int = 0
    iframe_src: str = ""

    @property
    def reached_bottom(self) -> bool:
        page_bottom = self.after_y >= max(0, self.max_y - 2)
        if self.iframe_src:
            return page_bottom and self.iframe_after_y >= max(0, self.iframe_max_y - 2)
        return page_bottom


try:
    openai: Any = importlib.import_module("openai")
except ImportError:  # pragma: no cover - depends on runtime environment
    openai = None


@dataclass(frozen=True)
class CaptchaConfig:
    enabled: bool = True
    max_retries: int = CAPTCHA_MAX_RETRIES
    timeout_seconds: int = 60
    min_confidence: float = 0.65
    proxy_server: str = ""
    reply_input_absorb_enabled: bool = False
    api_keys: tuple[str, ...] = ()
    key_pool_rpm: int = VISION_KEY_POOL_RPM
    key_cooldown_seconds: int = VISION_KEY_COOLDOWN_SECONDS
    api_base_url: str = VISION_API_BASE_URL
    api_model: str = VISION_API_MODEL
    api_mode: str = VISION_API_MODE

    @property
    def response_api_url(self) -> str:
        return f"{self.api_base_url.rstrip('/')}/responses"

    @property
    def chat_completions_url(self) -> str:
        return f"{self.api_base_url.rstrip('/')}/chat/completions"


CAPTCHA_FIXED_MAX_RETRIES = CAPTCHA_MAX_RETRIES
_VISION_KEY_POOL = VisionApiKeyPool()

TEXT_CAPTCHA_RECHECK_PROMPT = (
    CAPTCHA_RECOGNITION_PROMPT
    + """

IMPORTANT TEXT-CAPTCHA RECHECK:
The previous pass may have mistaken a text/image captcha input area for a click button OR may
have returned the input placeholder instead of the captcha code.
Use this isolation procedure:
1. Find the editable input field and its nearby candidate code image.
2. A candidate code image is usually a small rectangular/boxed/high-contrast/noisy/distorted text area.
3. ignore decorative background photos, avatars, product images, face/skin/hair regions, ads, instruction text,
   labels, and placeholders.
4. Read ONLY the characters inside the candidate code image, not the input placeholder and not surrounding text.
If such an input + captcha image is visible, you MUST return captcha_type "reply":
- reply.text = the digits/characters shown inside the small captcha image, NOT the placeholder text.
- INVALID reply.text examples: "数字", "暗号", "数字暗号", "验证码", "输入下方暗号".
- For distorted numeric image captchas, output only the visible digits. Usually this is 4 or 6 digits.
- reply.input_point = center of the empty editable input box, NOT the captcha image on the right.
- reply.submit_point = null if no separate submit button is visible; pressing Enter is acceptable.
- click.points must be empty.
Do NOT click the input box as a "click" captcha target.
Return raw JSON only.
"""
)

TEXT_CAPTCHA_IMAGE_ONLY_PROMPT = """
This is a cropped/enlarged image-captcha area. Read ONLY the distorted captcha code characters
inside the small captcha image. Ignore nearby UI text, labels, placeholder text, and instructions.
Return raw JSON only in this exact shape:
{
  "text": "captcha code characters only",
  "confidence": 0.0
}
Rules:
- The text is usually 4 or 6 digits/letters.
- Never return Chinese placeholder words such as "数字", "暗号", "数字暗号", "验证码".
- If you can see 3 digits in a normally 4-digit numeric captcha and one digit is uncertain, prepend 0.
"""


@dataclass(frozen=True)
class CaptchaSolveResult:
    attempted: bool
    solved: bool
    captcha_type: str
    error: str | None = None


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@dataclass(frozen=True)
class CaptchaRecognition:
    captcha_type: str
    confidence: float
    reply_text: str | None = None
    input_point: Point | None = None
    submit_point: Point | None = None
    click_points: list[Point] | None = None
    click_labels: list[str] | None = None
    click_orders: list[int | None] | None = None
    input_dom_id: str = ""
    submit_dom_id: str = ""


def _encode_png(image_bytes: bytes) -> str:
    return base64.standard_b64encode(image_bytes).decode("utf-8")


def _extract_content_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        item_mapping = (
            cast(Mapping[str, object], item) if isinstance(item, dict) else None
        )
        item_type = (
            item_mapping.get("type") if item_mapping else getattr(item, "type", None)
        )
        if item_type in {"text", "output_text"}:
            if item_mapping:
                parts.append(str(item_mapping.get("text", "")))
            else:
                parts.append(str(getattr(item, "text", "")))
    return "".join(parts).strip()


def _extract_text_blocks(message) -> str:
    output_text = getattr(message, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    choices = getattr(message, "choices", None)
    if choices:
        first_message = getattr(choices[0], "message", None)
        text = _extract_content_text(getattr(first_message, "content", ""))
        if text:
            return text

    parts = []
    for block in getattr(message, "output", []):
        text = _extract_content_text(getattr(block, "content", ""))
        if text:
            parts.append(text)
    if parts:
        return "".join(parts).strip()

    parts = []
    for block in getattr(message, "content", []):
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "".join(parts).strip()


def _call_claude_vision(
    image_bytes: bytes,
    prompt: str,
    config: CaptchaConfig,
    system_prompt: str = CAPTCHA_SYSTEM_PROMPT,
) -> str:
    api_keys = _vision_api_keys(config)
    if not api_keys:
        raise RuntimeError("视觉AI请求失败：未配置可用 API Key")
    payload = _vision_payload(
        image_bytes, prompt, system_prompt=system_prompt, config=config
    )
    if openai is None:
        return _call_vision_http(api_keys, payload, config)
    proxy_server = _normalize_proxy_server(config.proxy_server)
    last_error: Exception | None = None
    for key_attempt in range(len(api_keys)):
        lease = _VISION_KEY_POOL.acquire(
            api_keys,
            total_rpm=config.key_pool_rpm,
            cooldown_seconds=config.key_cooldown_seconds,
        )
        try:
            logger.info(
                "视觉AI请求使用Key池：key={} index={}",
                lease.redacted,
                lease.index + 1,
            )
            client = openai.OpenAI(
                api_key=lease.key,
                base_url=config.api_base_url,
                timeout=float(config.timeout_seconds),
                http_client=_openai_http_client(proxy_server),
            )
            if _vision_api_mode(config) == "chat_completions":
                message = client.chat.completions.create(
                    model=config.api_model,
                    stream=False,
                    messages=payload["messages"],
                )
            else:
                message = client.responses.create(
                    model=config.api_model,
                    stream=False,
                    input=payload["input"],
                )
            _VISION_KEY_POOL.mark_success(lease)
            return _extract_text_blocks(message)
        except Exception as exc:
            last_error = exc
            if _should_retry_next_ai_key(exc):
                _VISION_KEY_POOL.mark_failure(
                    lease,
                    cooldown_seconds=config.key_cooldown_seconds,
                    penalty_seconds=_key_failure_cooldown_seconds(exc, config),
                )
                logger.warning(
                    "视觉AI请求Key失败，切换下一个Key：key={} error={} {}",
                    lease.redacted,
                    type(exc).__name__,
                    str(exc),
                )
                continue
            raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("视觉AI请求失败：无可用 API Key")


def _vision_api_mode(config: CaptchaConfig) -> str:
    mode = str(config.api_mode or "").strip().lower().replace("-", "_")
    if mode in {"chat", "chat_completion", "chat_completions"}:
        return "chat_completions"
    if mode in {"response", "responses", "responses_api"}:
        return "responses"
    logger.warning("未知视觉AI API模式：{}，已回退 chat_completions", config.api_mode)
    return "chat_completions"


def _vision_payload(
    image_bytes: bytes,
    prompt: str,
    system_prompt: str = CAPTCHA_SYSTEM_PROMPT,
    config: CaptchaConfig | None = None,
) -> dict:
    config = config or CaptchaConfig()
    image_url = (
        f"data:{_image_mime_type(image_bytes)};base64,{_encode_png(image_bytes)}"
    )
    if _vision_api_mode(config) == "chat_completions":
        return {
            "model": config.api_model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                },
            ],
        }
    return {
        "model": config.api_model,
        "stream": False,
        "input": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": image_url},
                ],
            },
        ],
    }


def _normalize_proxy_server(proxy_server: object) -> str:
    """Normalize task proxy for AI vision HTTP clients; bare host:port is SOCKS5."""
    proxy_text = str(proxy_server or "").strip()
    if not proxy_text:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", proxy_text):
        proxy_text = f"socks5://{proxy_text}"
    return proxy_text


def _proxy_mounts(proxy_server: str | None) -> dict[str, httpx.HTTPTransport] | None:
    if not proxy_server:
        return None
    return {
        "http://": httpx.HTTPTransport(proxy=proxy_server),
        "https://": httpx.HTTPTransport(proxy=proxy_server),
    }


def _key_failure_cooldown_seconds(exc: Exception, config: CaptchaConfig) -> int:
    status_code = _exception_status_code(exc)
    if status_code == 429:
        return max(config.key_cooldown_seconds, 60)
    if status_code in {401, 403}:
        return max(config.key_cooldown_seconds, 600)
    return config.key_cooldown_seconds


def _exception_status_code(exc: Exception) -> int | None:
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    response = getattr(exc, "response", None)
    response_status = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None


def _should_retry_next_ai_key(exc: Exception) -> bool:
    status_code = _exception_status_code(exc)
    if status_code in {401, 403, 429}:
        return True
    message = str(exc).lower()
    return any(
        token in message
        for token in (
            "rate limit",
            "too many requests",
            "quota",
            "permissiondenied",
            "permission denied",
            "invalid api key",
        )
    )


def _openai_http_client(proxy_server: str) -> httpx.Client | None:
    mounts = _proxy_mounts(proxy_server)
    if mounts:
        logger.info("视觉AI请求使用当前任务代理：{}", proxy_server)
        return httpx.Client(mounts=mounts, trust_env=False)
    return None


def _call_vision_http(
    api_keys: tuple[str, ...], payload: dict, config: CaptchaConfig
) -> str:
    timeout = httpx.Timeout(float(config.timeout_seconds))
    proxy_server = _normalize_proxy_server(config.proxy_server)
    mounts = _proxy_mounts(proxy_server)
    if mounts:
        logger.info("视觉AI请求使用当前任务代理：{}", proxy_server)
    last_error: Exception | None = None
    for key_attempt in range(len(api_keys)):
        lease = _VISION_KEY_POOL.acquire(
            api_keys,
            total_rpm=config.key_pool_rpm,
            cooldown_seconds=config.key_cooldown_seconds,
        )
        headers = {
            "Authorization": f"Bearer {lease.key}",
            "Content-Type": "application/json",
        }
        try:
            logger.info(
                "视觉AI请求使用Key池：key={} index={} attempt={}/{}",
                lease.redacted,
                lease.index + 1,
                key_attempt + 1,
                len(api_keys),
            )
            with httpx.Client(
                timeout=timeout, mounts=mounts, trust_env=False
            ) as client:
                response = client.post(
                    config.chat_completions_url
                    if _vision_api_mode(config) == "chat_completions"
                    else config.response_api_url,
                    content=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                )
                response.raise_for_status()
                data = response.json()
            _VISION_KEY_POOL.mark_success(lease)
            return _extract_text_blocks(_dict_to_object(data))
        except Exception as exc:
            last_error = exc
            if _should_retry_next_ai_key(exc):
                _VISION_KEY_POOL.mark_failure(
                    lease,
                    cooldown_seconds=config.key_cooldown_seconds,
                    penalty_seconds=_key_failure_cooldown_seconds(exc, config),
                )
                logger.warning(
                    "视觉AI请求Key失败，切换下一个Key：key={} error={} {}",
                    lease.redacted,
                    type(exc).__name__,
                    str(exc),
                )
                continue
            raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("视觉AI请求失败：无可用 API Key")


def _dict_to_object(value):
    if isinstance(value, dict):
        return type("Obj", (), {k: _dict_to_object(v) for k, v in value.items()})()
    if isinstance(value, list):
        return [_dict_to_object(item) for item in value]
    return value


def _vision_api_keys(config: CaptchaConfig | None = None) -> tuple[str, ...]:
    if config is not None and config.api_keys:
        return config.api_keys
    return parse_vision_api_keys()


def _vision_api_key() -> str | None:
    keys = _vision_api_keys()
    return keys[0] if keys else None


def _parse_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: object, default: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0 else default


def _parse_float(value: object, default: float) -> float:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0 else default


def load_config(values: Mapping[str, object] | None = None) -> CaptchaConfig:
    values = values or {}
    return CaptchaConfig(
        enabled=_parse_bool(values.get("captchaEnabled"), True),
        max_retries=CAPTCHA_FIXED_MAX_RETRIES,
        timeout_seconds=_parse_int(values.get("captchaTimeout"), 60),
        min_confidence=_parse_float(values.get("captchaMinConfidence"), 0.65),
        proxy_server=_normalize_proxy_server(values.get("proxyServer")),
        reply_input_absorb_enabled=_parse_bool(
            values.get("captchaReplyInputAbsorbEnabled"),
            CaptchaConfig.reply_input_absorb_enabled,
        ),
        api_keys=parse_vision_api_keys(),
        key_pool_rpm=_parse_int(values.get("visionKeyPoolRpm"), VISION_KEY_POOL_RPM),
        key_cooldown_seconds=_parse_int(
            values.get("visionKeyCooldownSeconds"), VISION_KEY_COOLDOWN_SECONDS
        ),
        api_base_url=VISION_API_BASE_URL,
        api_model=VISION_API_MODEL,
        api_mode=VISION_API_MODE,
    )


def _fixed_captcha_max_retries(config: CaptchaConfig) -> int:
    """Return the product-required fixed captcha attempt count."""
    return CAPTCHA_FIXED_MAX_RETRIES


def _point_from_mapping(value: object) -> Point | None:
    if not isinstance(value, dict):
        return None
    point = cast(Mapping[str, object], value)
    try:
        return Point(int(str(point["x"])), int(str(point["y"])))
    except (KeyError, TypeError, ValueError):
        return None


def parse_recognition_json(raw_text: str) -> CaptchaRecognition:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return CaptchaRecognition("none", 0.0, click_points=[])

    if not isinstance(data, dict):
        return CaptchaRecognition("none", 0.0, click_points=[])

    captcha_type = str(data.get("captcha_type", "none")).strip().lower()
    if captcha_type not in {"reply", "click", "none"}:
        captcha_type = "none"

    confidence = _parse_float(data.get("confidence"), 0.0)
    reply = data.get("reply") if isinstance(data.get("reply"), dict) else {}
    click = data.get("click") if isinstance(data.get("click"), dict) else {}

    reply_text = None
    if isinstance(reply, dict) and reply.get("text") is not None:
        reply_text = str(reply.get("text", "")).strip()

    click_points = []
    click_labels = []
    click_orders: list[int | None] = []
    raw_points = click.get("points", []) if isinstance(click, dict) else []
    if isinstance(raw_points, list):
        for item in raw_points:
            point = _point_from_mapping(item)
            if point is not None:
                click_points.append(point)
                label = ""
                if isinstance(item, dict) and item.get("label") is not None:
                    label = str(item.get("label") or "").strip()
                click_labels.append(label)
                order_value: int | None = None
                if isinstance(item, dict) and item.get("order") is not None:
                    try:
                        order_value = int(str(item.get("order")).strip())
                    except (TypeError, ValueError):
                        order_value = None
                click_orders.append(order_value)

    return CaptchaRecognition(
        captcha_type=captcha_type,
        confidence=confidence,
        reply_text=reply_text,
        input_point=_point_from_mapping(reply.get("input_point"))
        if isinstance(reply, dict)
        else None,
        submit_point=(
            _point_from_mapping(reply.get("submit_point"))
            if captcha_type == "reply" and isinstance(reply, dict)
            else _point_from_mapping(click.get("submit_point"))
            if captcha_type == "click" and isinstance(click, dict)
            else None
        ),
        click_points=click_points,
        click_labels=click_labels,
        click_orders=click_orders,
        input_dom_id=str(reply.get("input_dom_id") or "").strip()
        if isinstance(reply, dict)
        else "",
        submit_dom_id=(
            str(reply.get("submit_dom_id") or "").strip()
            if captcha_type == "reply" and isinstance(reply, dict)
            else str(click.get("submit_dom_id") or "").strip()
            if captcha_type == "click" and isinstance(click, dict)
            else ""
        ),
    )


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


#: 契约（计划书 §4.1 + T9）已提供 wheel(dx, dy) 与 type_text(text, delay_ms)：
#: 分段滚动优先走真实滚轮事件，验证码答案优先走逐字可信键盘输入。下面的 JS 脚本
#: （window.scrollBy / 原生 setter + input/change）只在契约实现失败、或目标不是
#: 标准 input/textarea/contenteditable 时兜底，避免 isTrusted=false 成为主路径。
SCROLL_STEP_PX = 1000
SCROLL_STEP_COUNT = 8

_SCROLL_BY_STEP_SCRIPT = f"() => {{ window.scrollBy(0, {SCROLL_STEP_PX}); }}"

_INSERT_TEXT_SCRIPT = r"""
/* kunkun:insert-text */
(arg) => {
  const text = String((arg && arg.text) || '');
  const blocked = ['button', 'checkbox', 'color', 'file', 'hidden', 'image',
    'radio', 'range', 'reset', 'submit'];
  const editable = (el) => {
    if (!el) return null;
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'textarea') return (el.disabled || el.readOnly) ? null : el;
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (blocked.includes(type)) return null;
      return (el.disabled || el.readOnly) ? null : el;
    }
    return el.isContentEditable ? el : null;
  };
  const fallbackSelector = 'input:not([type=hidden]):not([type=submit])' +
    ':not([type=button]), textarea, [contenteditable="true"]';
  const target = editable(document.activeElement) ||
    ((arg && arg.fallback) ? editable(document.querySelector(fallbackSelector)) : null);
  if (!target) return false;
  if (!text) return true;
  if (target.isContentEditable) {
    try { target.focus(); } catch (e) {}
    try { document.execCommand('insertText', false, text); return true; } catch (e) { return false; }
  }
  try {
    const tag = (target.tagName || '').toLowerCase();
    const proto = tag === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
    const next = (target.value || '') + text;
    if (descriptor && descriptor.set) { descriptor.set.call(target, next); }
    else { target.value = next; }
  } catch (e) { return false; }
  target.dispatchEvent(new Event('input', {bubbles: true}));
  target.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
}
"""


def _page_frames(page: DriverPage) -> list[DriverFrame]:
    """返回契约 frames() 的帧列表；实现异常时退化为空列表。"""
    try:
        frames = page.frames()
    except Exception:  # noqa: BLE001 - 帧枚举失败按无帧处理，不阻断业务
        return []
    return list(frames or [])


def _insert_text_in_frames(page: DriverPage, text: str) -> bool:
    """把文本写入焦点可编辑元素：先按 frames() 顺序尝试，再回退首个可见输入框。"""
    for fallback in (False, True):
        for frame in _page_frames(page):
            try:
                if frame.evaluate(
                    _INSERT_TEXT_SCRIPT, arg={"text": text, "fallback": fallback}
                ):
                    return True
            except Exception:  # noqa: BLE001, S112 - 该帧不可写就换下一帧
                continue
    return False


def _insert_text(page: DriverPage, text: str, delay_ms: int = 0) -> bool:
    """同步兼容路径的文本写入（真浏览器请用 _async_insert_text）。"""
    if not text:
        return True
    if delay_ms and delay_ms > 0:
        page.wait(delay_ms)
    return _insert_text_in_frames(page, text)


async def _async_insert_text(
    page: DriverPage, text: str, delay_ms: int = 0
) -> bool:
    """JS 兜底写文本：契约 type_text 失败、或目标不是标准 input 时使用。

    先等 delay_ms，再把整段文本写入焦点元素并派发 input/change 事件；焦点不在
    可编辑元素时按 frames() 顺序在各帧内重试（验证码输入框常在 iframe 内），最后
    回退到当前帧首个可见输入框。这条路径产生的是 isTrusted=false 的合成事件，
    因此只能作为 type_text 的兜底。
    """
    if not text:
        return True
    if delay_ms and delay_ms > 0:
        await _maybe_await(page.wait(delay_ms))
    for fallback in (False, True):
        for frame in _page_frames(page):
            try:
                done = await _maybe_await(
                    frame.evaluate(
                        _INSERT_TEXT_SCRIPT,
                        arg={"text": text, "fallback": fallback},
                    )
                )
            except Exception:  # noqa: BLE001, S112 - 该帧不可写就换下一帧
                continue
            if done:
                return True
    return False


def _type_text(page: DriverPage, text: str, delay_ms: int = 0) -> bool:
    """优先用 page.type_text 逐字输入（可信按键事件），失败时退回 JS 写值兜底。"""
    if not text:
        return True
    type_text = getattr(page, "type_text", None)
    if callable(type_text) and not inspect.iscoroutinefunction(type_text):
        try:
            type_text(text, delay_ms=delay_ms)
            return True
        except Exception as exc:  # noqa: BLE001 - 退回 JS 写值兜底
            logger.info("逐字输入失败，回退 JS 写值：{}", type(exc).__name__)
    return _insert_text(page, text, delay_ms)


async def _async_type_text(page: DriverPage, text: str, delay_ms: int = 0) -> bool:
    """优先用 page.type_text 逐字输入（可信按键事件），失败时退回 JS 写值兜底。"""
    if not text:
        return True
    type_text = getattr(page, "type_text", None)
    if callable(type_text):
        try:
            await _maybe_await(type_text(text, delay_ms=delay_ms))
            return True
        except Exception as exc:  # noqa: BLE001 - 退回 JS 写值兜底
            logger.info("逐字输入失败，回退 JS 写值：{}", type(exc).__name__)
    return await _async_insert_text(page, text, delay_ms)


def _scale_point(
    point: Point,
    screenshot_size: tuple[int, int],
    viewport_size: tuple[int, int],
) -> Point:
    screenshot_width, screenshot_height = screenshot_size
    viewport_width, viewport_height = viewport_size
    if screenshot_width <= 0 or screenshot_height <= 0:
        return Point(0, 0)

    x = round(point.x * viewport_width / screenshot_width)
    y = round(point.y * viewport_height / screenshot_height)
    x = max(0, min(viewport_width - 1, x))
    y = max(0, min(viewport_height - 1, y))
    return Point(x, y)


def _format_point(point: Point | None) -> str:
    if point is None:
        return "none"
    return f"({point.x},{point.y})"


def _format_points(points: list[Point] | None) -> str:
    return "[" + ",".join(_format_point(point) for point in (points or [])) + "]"


def _active_element_summary(page) -> str:
    if not hasattr(page, "evaluate"):
        return "unavailable"
    try:
        data = page.evaluate(
            r"""() => {
                const el = document.activeElement;
                if (!el) return {tag: '', editable: false};
                const tag = (el.tagName || '').toLowerCase();
                const type = (el.getAttribute('type') || '').toLowerCase();
                const id = el.id || '';
                const name = el.getAttribute('name') || '';
                const placeholder = el.getAttribute('placeholder') || '';
                const aria = el.getAttribute('aria-label') || '';
                const editable = tag === 'textarea' ||
                    (tag === 'input' && !['button','checkbox','color','file','hidden','image','radio','range','reset','submit'].includes(type || 'text')) ||
                    Boolean(el.isContentEditable || el.closest('[contenteditable="true"]'));
                return {tag, type, id, name, placeholder, aria, editable};
            }"""
        )
    except Exception as exc:
        return f"evaluate_failed:{type(exc).__name__}"
    if not isinstance(data, dict):
        return str(data)[:160]
    return (
        f"tag={data.get('tag', '')} type={data.get('type', '')} "
        f"id={data.get('id', '')} name={data.get('name', '')} "
        f"placeholder={data.get('placeholder', '')} aria={data.get('aria', '')} "
        f"editable={data.get('editable', False)}"
    )


async def _async_active_element_summary(page) -> str:
    if not hasattr(page, "evaluate"):
        return "unavailable"
    try:
        data = await _maybe_await(
            page.evaluate(
                r"""() => {
                const el = document.activeElement;
                if (!el) return {tag: '', editable: false};
                const tag = (el.tagName || '').toLowerCase();
                const type = (el.getAttribute('type') || '').toLowerCase();
                const id = el.id || '';
                const name = el.getAttribute('name') || '';
                const placeholder = el.getAttribute('placeholder') || '';
                const aria = el.getAttribute('aria-label') || '';
                const editable = tag === 'textarea' ||
                    (tag === 'input' && !['button','checkbox','color','file','hidden','image','radio','range','reset','submit'].includes(type || 'text')) ||
                    Boolean(el.isContentEditable || el.closest('[contenteditable="true"]'));
                return {tag, type, id, name, placeholder, aria, editable};
            }"""
            )
        )
    except Exception as exc:
        return f"evaluate_failed:{type(exc).__name__}"
    if not isinstance(data, dict):
        return str(data)[:160]
    return (
        f"tag={data.get('tag', '')} type={data.get('type', '')} "
        f"id={data.get('id', '')} name={data.get('name', '')} "
        f"placeholder={data.get('placeholder', '')} aria={data.get('aria', '')} "
        f"editable={data.get('editable', False)}"
    )


EDITABLE_POINT_SCRIPT = r"""
({x, y}) => {
    const isEditable = (el) => {
        if (!el) return false;
        const target = el.closest ? el.closest('input, textarea, [contenteditable="true"]') : el;
        if (!target) return false;
        const tag = (target.tagName || '').toLowerCase();
        const type = (target.getAttribute('type') || 'text').toLowerCase();
        if (tag === 'textarea') return !target.disabled && !target.readOnly;
        if (tag === 'input') {
            return !target.disabled && !target.readOnly &&
                !['button','checkbox','color','file','hidden','image','radio','range','reset','submit'].includes(type);
        }
        return Boolean(target.isContentEditable);
    };
    const visibleCenter = (el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') {
            return null;
        }
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;
        if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return null;
        return {x: Math.round(cx), y: Math.round(cy), rect};
    };

    const hit = document.elementFromPoint(x, y);
    if (isEditable(hit)) return {x, y, reason: 'hit-editable'};

    const candidates = Array.from(document.querySelectorAll('input, textarea, [contenteditable="true"]'))
        .filter(isEditable)
        .map((el) => ({el, center: visibleCenter(el)}))
        .filter((item) => item.center)
        .map(({center}) => {
            const dx = center.x - x;
            const dy = center.y - y;
            const distance = Math.sqrt(dx * dx + dy * dy);
            const abovePenalty = center.y < y ? 80 : 0;
            return {x: center.x, y: center.y, reason: 'nearest-editable', score: distance + abovePenalty};
        })
        .sort((a, b) => a.score - b.score);
    const best = candidates[0];
    if (!best) return null;
    const maxDistance = Math.max(180, Math.min(window.innerWidth, window.innerHeight) * 0.45);
    const distance = Math.sqrt((best.x - x) ** 2 + (best.y - y) ** 2);
    if (distance > maxDistance) return null;
    return {x: best.x, y: best.y, reason: best.reason};
}
"""


def _sync_press_end_to_bottom(page) -> None:
    """按 End 键滚到底部（契约 press）。"""
    press = getattr(page, "press", None)
    if not callable(press):
        return
    try:
        press("End")
    except Exception:
        pass


def _wheel_center(viewport_size: tuple[int, int]) -> tuple[float, float]:
    """滚轮落点：视口中心（迁移前先把鼠标移到视口中心再滚轮）。"""
    width, height = viewport_size
    return width / 2, height / 2


def _sync_scroll_steps_to_bottom(page) -> None:
    """分段滚到底部：优先真实滚轮事件（page.wheel），失败退回 JS scrollBy。

    分段而不是一次 scrollTo 到底，是为了让滚动过程逐步触发目标页的懒加载；
    滚轮事件是 isTrusted=true 的真实输入，检测面比 window.scrollBy 小。
    """
    wheel = getattr(page, "wheel", None)
    if callable(wheel) and not inspect.iscoroutinefunction(wheel):
        try:
            mouse_move = getattr(page, "mouse_move", None)
            if callable(mouse_move) and not inspect.iscoroutinefunction(mouse_move):
                mouse_move(*_wheel_center(_viewport_size(page)))
            for _ in range(SCROLL_STEP_COUNT):
                wheel(0, SCROLL_STEP_PX)
            return
        except Exception as exc:  # noqa: BLE001 - 滚轮失败退回 JS
            logger.info("滚轮分段滚动失败，回退 JS scrollBy：{}", type(exc).__name__)
    try:
        for _ in range(SCROLL_STEP_COUNT):
            page.evaluate(_SCROLL_BY_STEP_SCRIPT)
    except Exception:
        pass


def _scroll_to_bottom_before_screenshot(page) -> CaptchaScrollTrace:
    _sync_press_end_to_bottom(page)
    _sync_scroll_steps_to_bottom(page)
    return CaptchaScrollTrace()


async def _async_press_end_to_bottom(page) -> None:
    press = getattr(page, "press", None)
    if not callable(press):
        return
    try:
        await _maybe_await(press("End"))
    except Exception:
        pass


async def _async_scroll_to_bottom_before_screenshot(page) -> CaptchaScrollTrace:
    await _async_press_end_to_bottom(page)
    await _async_scroll_steps_to_bottom(page)
    return CaptchaScrollTrace()


async def _async_scroll_steps_to_bottom(page) -> None:
    """分段滚到底部：优先真实滚轮事件（page.wheel），失败退回 JS scrollBy（同同步版）。"""
    wheel = getattr(page, "wheel", None)
    if callable(wheel):
        try:
            mouse_move = getattr(page, "mouse_move", None)
            if callable(mouse_move):
                center = _wheel_center(await _async_viewport_size(page))
                await _maybe_await(mouse_move(*center))
            for _ in range(SCROLL_STEP_COUNT):
                await _maybe_await(wheel(0, SCROLL_STEP_PX))
            return
        except Exception as exc:  # noqa: BLE001 - 滚轮失败退回 JS
            logger.info("滚轮分段滚动失败，回退 JS scrollBy：{}", type(exc).__name__)
    try:
        for _ in range(SCROLL_STEP_COUNT):
            await _maybe_await(page.evaluate(_SCROLL_BY_STEP_SCRIPT))
    except Exception:
        pass


CLICKABLE_POINT_SCRIPT = r"""
({x, y, label}) => {
    const visibleCenter = (el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') {
            return null;
        }
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;
        if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return null;
        return {x: Math.round(cx), y: Math.round(cy)};
    };
    const isClickable = (el) => {
        if (!el) return false;
        const tag = (el.tagName || '').toLowerCase();
        if (['button', 'a'].includes(tag)) return true;
        const style = window.getComputedStyle(el);
        if (style.cursor === 'pointer') return true;
        if (el.onclick || el.getAttribute('onclick')) return true;
        if (el.getAttribute('role') === 'button') return true;
        return false;
    };

    // First try (highest priority): match by label text.
    // AI 给的 label（如 "能"/"是"）比像素坐标更可靠——坐标可能偏到紧挨的相反按钮上
    // （例如 "否" 和 "能" 上下相邻时 AI 的 Y 坐标偏几十像素就会跨到错误按钮）。
    // 因此只要 label 能精确匹配到某个可点击按钮，就以该按钮为准，忽略 AI 坐标命中的元素。
    if (label) {
        const wanted = String(label).trim().replace(/\s+/g, '');
        const allClickable = Array.from(document.querySelectorAll('button, a, [role="button"], [onclick], *'))
            .filter(el => {
                if (!isClickable(el)) return false;
                const text = (el.textContent || '').trim().replace(/\s+/g, '');
                if (!wanted || !text) return false;
                if (text === wanted) return true;
                // 单字正向答案不能用 includes 模糊匹配："不能" 包含 "能"，会把负向按钮当正向按钮。
                if (wanted.length <= 1) return false;
                return text.includes(wanted);
            });
        if (allClickable.length > 0) {
            // Pick the one closest to the AI coordinate among label-matched buttons.
            let best = null;
            let bestDist = Infinity;
            for (const el of allClickable) {
                const center = visibleCenter(el);
                if (!center) continue;
                const dist = Math.sqrt((center.x - x) ** 2 + (center.y - y) ** 2);
                if (dist < bestDist) {
                    bestDist = dist;
                    best = center;
                }
            }
            if (best) return {...best, reason: 'label-match'};
        }
    }

    // Second try: check if the AI coordinate directly hits a clickable element
    // （仅在无 label 或 label 匹配失败时回退到坐标命中）
    const hit = document.elementFromPoint(x, y);
    if (hit && isClickable(hit)) return {x, y, reason: 'hit-clickable'};
    // Check parent chain of hit element
    if (hit) {
        let parent = hit.parentElement;
        for (let i = 0; i < 5 && parent; i++) {
            if (isClickable(parent)) {
                const center = visibleCenter(parent);
                if (center) return {...center, reason: 'hit-parent-clickable'};
            }
            parent = parent.parentElement;
        }
    }

    // Third try: find nearest clickable element to the AI coordinate
    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], [onclick]'))
        .map(el => ({el, center: visibleCenter(el)}))
        .filter(item => item.center)
        .map(({el, center}) => {
            const dist = Math.sqrt((center.x - x) ** 2 + (center.y - y) ** 2);
            return {...center, reason: 'nearest-clickable', score: dist, text: (el.textContent || '').trim().slice(0, 20)};
        })
        .sort((a, b) => a.score - b.score);
    const best = candidates[0];
    if (!best) return null;
    // Only correct if within reasonable distance
    const maxDistance = Math.max(120, Math.min(window.innerWidth, window.innerHeight) * 0.35);
    if (best.score > maxDistance) return null;
    return {x: best.x, y: best.y, reason: best.reason, text: best.text};
}
"""


def _coerce_point_mapping(data) -> Point | None:
    if not isinstance(data, Mapping):
        return None
    try:
        return Point(int(data["x"]), int(data["y"]))
    except (KeyError, TypeError, ValueError):
        return None


IFRAME_RECT_SCRIPT = r"""
() => Array.from(document.querySelectorAll('iframe')).map((frame) => {
    const rect = frame.getBoundingClientRect();
    return {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
        src: frame.src || '',
    };
}).filter((rect) => rect.width > 0 && rect.height > 0)
"""


def _coerce_iframe_rects(data: object) -> list[dict[str, int]]:
    if not isinstance(data, list):
        return []
    rects: list[dict[str, int]] = []
    for item in data:
        if not isinstance(item, Mapping):
            continue
        try:
            rects.append(
                {
                    "left": int(item.get("left", 0) or 0),
                    "top": int(item.get("top", 0) or 0),
                    "width": int(item.get("width", 0) or 0),
                    "height": int(item.get("height", 0) or 0),
                }
            )
        except (TypeError, ValueError):
            continue
    return rects


def _point_inside_rect(point: Point, rect: Mapping[str, int]) -> bool:
    left = int(rect.get("left", 0))
    top = int(rect.get("top", 0))
    width = int(rect.get("width", 0))
    height = int(rect.get("height", 0))
    return left <= point.x <= left + width and top <= point.y <= top + height


def _to_iframe_point(point: Point, rect: Mapping[str, int]) -> Point:
    return Point(point.x - int(rect.get("left", 0)), point.y - int(rect.get("top", 0)))


def _to_page_point(point: Point, rect: Mapping[str, int]) -> Point:
    return Point(point.x + int(rect.get("left", 0)), point.y + int(rect.get("top", 0)))


def _iframe_rects(page) -> list[dict[str, int]]:
    if not hasattr(page, "evaluate"):
        return []
    try:
        return _coerce_iframe_rects(page.evaluate(IFRAME_RECT_SCRIPT))
    except Exception:
        return []


async def _async_iframe_rects(page) -> list[dict[str, int]]:
    if not hasattr(page, "evaluate"):
        return []
    try:
        return _coerce_iframe_rects(
            await _maybe_await(page.evaluate(IFRAME_RECT_SCRIPT))
        )
    except Exception:
        return []


def _non_main_frames(page: DriverPage) -> list[DriverFrame]:
    """契约 frames() 去掉主帧后的子帧列表（验证码 iframe 定位用）。"""
    main_frame = getattr(page, "main_frame", None)
    return [
        frame
        for frame in _page_frames(page)
        if main_frame is None or (frame is not main_frame and frame != main_frame)
    ]


def _resolve_reply_input_point(page, point: Point) -> Point:
    if not hasattr(page, "evaluate"):
        return point
    try:
        corrected = _coerce_point_mapping(
            page.evaluate(EDITABLE_POINT_SCRIPT, {"x": point.x, "y": point.y})
        )
    except Exception as exc:
        logger.info("验证码输入框坐标纠偏跳过：{}", type(exc).__name__)
    else:
        if corrected is not None:
            if corrected != point:
                logger.info(
                    "验证码输入框坐标纠偏：原始点击坐标={} 纠偏点击坐标={}",
                    _format_point(point),
                    _format_point(corrected),
                )
            return corrected

    rects = _iframe_rects(page)
    for frame, rect in zip(_non_main_frames(page), rects, strict=False):
        if not _point_inside_rect(point, rect):
            continue
        iframe_point = _to_iframe_point(point, rect)
        try:
            corrected = _coerce_point_mapping(
                frame.evaluate(
                    EDITABLE_POINT_SCRIPT, {"x": iframe_point.x, "y": iframe_point.y}
                )
            )
        except Exception:
            continue
        if corrected is None:
            continue
        page_point = _to_page_point(corrected, rect)
        if page_point != point:
            logger.info(
                "验证码输入框坐标纠偏(iframe)：原始点击坐标={} iframe坐标={} 纠偏点击坐标={}",
                _format_point(point),
                _format_point(iframe_point),
                _format_point(page_point),
            )
        return page_point
    return point


async def _async_resolve_reply_input_point(page, point: Point) -> Point:
    if not hasattr(page, "evaluate"):
        return point
    try:
        corrected = _coerce_point_mapping(
            await _maybe_await(
                page.evaluate(EDITABLE_POINT_SCRIPT, {"x": point.x, "y": point.y})
            )
        )
    except Exception as exc:
        logger.info("验证码输入框坐标纠偏跳过：{}", type(exc).__name__)
    else:
        if corrected is not None:
            if corrected != point:
                logger.info(
                    "验证码输入框坐标纠偏：原始点击坐标={} 纠偏点击坐标={}",
                    _format_point(point),
                    _format_point(corrected),
                )
            return corrected

    rects = await _async_iframe_rects(page)
    for frame, rect in zip(_non_main_frames(page), rects, strict=False):
        if not _point_inside_rect(point, rect):
            continue
        iframe_point = _to_iframe_point(point, rect)
        try:
            corrected = _coerce_point_mapping(
                await _maybe_await(
                    frame.evaluate(
                        EDITABLE_POINT_SCRIPT,
                        {"x": iframe_point.x, "y": iframe_point.y},
                    )
                )
            )
        except Exception:
            continue
        if corrected is None:
            continue
        page_point = _to_page_point(corrected, rect)
        if page_point != point:
            logger.info(
                "验证码输入框坐标纠偏(iframe)：原始点击坐标={} iframe坐标={} 纠偏点击坐标={}",
                _format_point(point),
                _format_point(iframe_point),
                _format_point(page_point),
            )
        return page_point
    return point


def _resolve_click_point(page, point: Point, label: str = "") -> Point:
    """同步纠偏 click 类型坐标：按 AI label 优先精确匹配按钮，避免“能”落到“不能”。"""
    if not hasattr(page, "evaluate"):
        return point
    try:
        corrected = _coerce_point_mapping(
            page.evaluate(
                CLICKABLE_POINT_SCRIPT, {"x": point.x, "y": point.y, "label": label}
            )
        )
    except Exception as exc:
        logger.info("验证码点击坐标纠偏跳过：{}", type(exc).__name__)
        return point
    if corrected is None:
        return point
    if corrected != point:
        logger.info(
            "验证码点击坐标纠偏：label={} 原始={} 纠偏={}",
            label or "none",
            _format_point(point),
            _format_point(corrected),
        )
    return corrected


async def _async_resolve_click_point(page, point: Point, label: str = "") -> Point:
    """纠偏 click 类型坐标：在主页面和 iframe 中查找最近的可点击元素。"""
    if not hasattr(page, "evaluate"):
        return point

    async def _try_frame(frame) -> Point | None:
        try:
            result = _coerce_point_mapping(
                await _maybe_await(
                    frame.evaluate(
                        CLICKABLE_POINT_SCRIPT,
                        {"x": point.x, "y": point.y, "label": label},
                    )
                )
            )
            return result
        except Exception:
            return None

    # Try main page first
    corrected = await _try_frame(page)
    if corrected is not None and corrected != point:
        logger.info(
            "验证码点击坐标纠偏(主页面)：原始={} 纠偏={}",
            _format_point(point),
            _format_point(corrected),
        )
        return corrected

    # Try iframes (for pages where captcha is inside an iframe)
    frames = _page_frames(page)
    if frames:
        for frame in frames:
            if frame is page.main_frame or frame == page.main_frame:
                continue
            corrected = await _try_frame(frame)
            if corrected is not None and corrected != point:
                logger.info(
                    "验证码点击坐标纠偏(iframe)：原始={} 纠偏={}",
                    _format_point(point),
                    _format_point(corrected),
                )
                return corrected

    return point


_JS_DISPATCH_ENTER = """() => {
    const kOpts = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true};
    const targets = [document.activeElement, document.querySelector('input'), document.querySelector('form')];
    for (const el of targets) {
        if (!el) continue;
        el.dispatchEvent(new KeyboardEvent('keydown', kOpts));
        el.dispatchEvent(new KeyboardEvent('keypress', kOpts));
        el.dispatchEvent(new KeyboardEvent('keyup', kOpts));
        if (el.tagName === 'FORM') { try { el.submit(); } catch(e) {} }
        return el.tagName;
    }
    return null;
}"""

_JS_DISPATCH_TOUCH = """(coords) => {
    const el = document.elementFromPoint(coords.x, coords.y);
    if (!el) return null;
    const touch = new Touch({
        identifier: Date.now(),
        target: el,
        clientX: coords.x,
        clientY: coords.y,
        pageX: coords.x,
        pageY: coords.y,
    });
    el.dispatchEvent(new TouchEvent("touchstart", {
        touches: [touch], targetTouches: [touch], changedTouches: [touch],
        bubbles: true, cancelable: true,
    }));
    el.dispatchEvent(new TouchEvent("touchend", {
        touches: [], targetTouches: [], changedTouches: [touch],
        bubbles: true, cancelable: true,
    }));
    el.dispatchEvent(new MouseEvent("click", {
        clientX: coords.x, clientY: coords.y, bubbles: true, cancelable: true,
    }));
    return {tag: el.tagName, id: el.id || "", cls: el.className || ""};
}"""


def _page_mouse_click(page: DriverPage, point: Point) -> None:
    """在 (x, y) 点击：优先契约 touch_tap（移动端页面只监听 touch 事件）。"""
    tap = getattr(page, "touch_tap", None)
    if callable(tap):
        logger.info("验证码点击方式：touch_tap({}, {})", point.x, point.y)
        tap(point.x, point.y)
        return
    page.mouse_move(point.x, point.y, steps=3)
    page.mouse_click(point.x, point.y)


def _js_dispatch_touch_all_frames(page, point: Point) -> None:
    """在主页面和所有 iframe 中通过 JS dispatch touch+click 事件到坐标处的元素。"""
    frames = _page_frames(page)
    if not frames:
        return
    rects = _iframe_rects(page)
    rect_by_frame = dict(zip(_non_main_frames(page), rects, strict=False))
    for frame in frames:
        dispatch_point = point
        rect = rect_by_frame.get(frame)
        if rect is not None:
            if not _point_inside_rect(point, rect):
                continue
            dispatch_point = _to_iframe_point(point, rect)
        try:
            result = frame.evaluate(
                _JS_DISPATCH_TOUCH, {"x": dispatch_point.x, "y": dispatch_point.y}
            )
            if result:
                logger.info(
                    "验证码JS触摸派发：frame={} point={} target=<{} id={} class={}>",
                    getattr(frame, "url", "")[:60],
                    _format_point(dispatch_point),
                    result.get("tag", ""),
                    result.get("id", ""),
                    result.get("cls", "")[:30],
                )
        except Exception:
            pass


async def _async_page_mouse_click(page: DriverPage, point: Point) -> None:
    """在 (x, y) 点击：优先契约 touch_tap（移动端页面只监听 touch 事件）。"""
    tap = getattr(page, "touch_tap", None)
    if callable(tap):
        logger.info("验证码点击方式：touch_tap({}, {})", point.x, point.y)
        await _maybe_await(tap(point.x, point.y))
        return
    await _maybe_await(page.mouse_move(point.x, point.y, steps=3))
    await _maybe_await(page.mouse_click(point.x, point.y))


async def _async_js_dispatch_touch_all_frames(page, point: Point) -> None:
    """异步版：在主页面和所有 iframe 中通过 JS dispatch touch+click 事件。"""
    frames = _page_frames(page)
    if not frames:
        return
    rects = await _async_iframe_rects(page)
    rect_by_frame = dict(zip(_non_main_frames(page), rects, strict=False))
    for frame in frames:
        dispatch_point = point
        rect = rect_by_frame.get(frame)
        if rect is not None:
            if not _point_inside_rect(point, rect):
                continue
            dispatch_point = _to_iframe_point(point, rect)
        try:
            result = await _maybe_await(
                frame.evaluate(
                    _JS_DISPATCH_TOUCH,
                    {"x": dispatch_point.x, "y": dispatch_point.y},
                )
            )
            if result:
                logger.info(
                    "验证码JS触摸派发：frame={} point={} target=<{} id={} class={}>",
                    getattr(frame, "url", "")[:60],
                    _format_point(dispatch_point),
                    result.get("tag", ""),
                    result.get("id", ""),
                    result.get("cls", "")[:30],
                )
        except Exception:
            pass


async def _async_js_focus_input_all_frames(page) -> None:
    """在主页面和所有 iframe 中 JS focus 第一个可见 input，确保文本写入落到输入框。"""
    _JS = "() => { const el = document.querySelector('input:not([type=hidden]):not([type=submit]):not([type=button]),textarea'); if (el) { el.focus(); return el.tagName; } return null; }"
    frames = _page_frames(page)
    if not frames:
        return
    for frame in frames:
        try:
            result = await _maybe_await(frame.evaluate(_JS))
            if result:
                logger.info(
                    "验证码输入框JS聚焦：frame={} target={}",
                    getattr(frame, "url", "")[:60],
                    result,
                )
        except Exception:
            pass


async def _async_js_dispatch_enter_all_frames(page) -> None:
    """在主页面和所有 iframe 中通过 JS dispatch Enter 键盘事件（用于无提交按钮时）。"""
    frames = _page_frames(page)
    if not frames:
        return
    for frame in frames:
        try:
            result = await _maybe_await(frame.evaluate(_JS_DISPATCH_ENTER))
            if result:
                logger.info(
                    "验证码JS回车派发：frame={} target={}",
                    getattr(frame, "url", "")[:60],
                    result,
                )
        except Exception:
            pass


def _act_on_recognition(
    page,
    recognition: CaptchaRecognition,
    screenshot_size: tuple[int, int],
    viewport_size: tuple[int, int],
    min_confidence: float = 0.65,
    reply_input_absorb_enabled: bool = False,
) -> bool:
    logger.info(
        "验证码视觉识别详情：type={} confidence={} answer={} input_point={} submit_point={} click_points={} screenshot_size={} viewport_size={}",
        recognition.captcha_type,
        recognition.confidence,
        recognition.reply_text or "",
        _format_point(recognition.input_point),
        _format_point(recognition.submit_point),
        _format_points(recognition.click_points),
        screenshot_size,
        viewport_size,
    )
    if recognition.captcha_type == "none":
        return False
    if recognition.confidence < min_confidence:
        logger.warning(
            "验证码视觉动作跳过：置信度过低 confidence={} min_confidence={}",
            recognition.confidence,
            min_confidence,
        )
        return False

    if recognition.captcha_type == "reply":
        if not recognition.reply_text or recognition.input_point is None:
            logger.warning(
                "验证码视觉动作跳过：缺少验证码答案或输入框坐标 answer_present={} input_point={}",
                bool(recognition.reply_text),
                _format_point(recognition.input_point),
            )
            return False
        input_point = _scale_point(
            recognition.input_point, screenshot_size, viewport_size
        )
        if reply_input_absorb_enabled:
            input_point = _resolve_reply_input_point(page, input_point)
        logger.info(
            "验证码输入框点击：识别坐标={} 实际点击坐标={} answer={}",
            _format_point(recognition.input_point),
            _format_point(input_point),
            recognition.reply_text,
        )
        _page_mouse_click(page, input_point)
        logger.info("验证码输入内容：{}", recognition.reply_text)
        _type_text(page, recognition.reply_text, 40)
        if recognition.submit_point is not None:
            submit_point = _scale_point(
                recognition.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "验证码提交点击：识别坐标={} 实际点击坐标={}",
                _format_point(recognition.submit_point),
                _format_point(submit_point),
            )
            _page_mouse_click(page, submit_point)
        else:
            logger.info("验证码提交动作：未识别提交按钮坐标，按 Enter")
            page.press("Enter")
        return True

    if recognition.captcha_type == "click":
        points = recognition.click_points or []
        if not points:
            logger.warning("验证码点选动作跳过：未识别到需要点击的坐标")
            return False
        ordered = order_click_points(
            points, recognition.click_labels, recognition.click_orders
        )
        for index, item in enumerate(ordered, 1):
            point = cast(Point, item.point)
            label = item.label
            scaled = _scale_point(point, screenshot_size, viewport_size)
            # 通过 DOM 纠偏：大模型给出的坐标只是大致位置，按 label 文本
            # 吸附到最近的可点击元素中心，避免落到相邻的相反按钮上。
            corrected = _resolve_click_point(page, scaled, label=label)
            logger.info(
                "验证码点选点击：index={} order={} label={} 识别坐标={} 缩放坐标={} 纠偏坐标={}",
                index,
                item.order if item.order is not None else "none",
                label or "none",
                _format_point(point),
                _format_point(scaled),
                _format_point(corrected),
            )
            _page_mouse_click(page, corrected)
            page.wait(180)
        if recognition.submit_point is not None:
            submit_point = _scale_point(
                recognition.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "验证码确认点击：识别坐标={} 实际点击坐标={}",
                _format_point(recognition.submit_point),
                _format_point(submit_point),
            )
            _page_mouse_click(page, submit_point)
        return True

    return False


def _viewport_size(page) -> tuple[int, int]:
    viewport = getattr(page, "viewport_size", None) or {}
    width = int(viewport.get("width", 0) or 0)
    height = int(viewport.get("height", 0) or 0)
    if width > 0 and height > 0:
        return width, height
    size = page.evaluate(
        "() => ({ width: window.innerWidth, height: window.innerHeight })"
    )
    return int(size["width"]), int(size["height"])


async def _async_act_on_recognition(
    page,
    recognition: CaptchaRecognition,
    screenshot_size: tuple[int, int],
    viewport_size: tuple[int, int],
    min_confidence: float = 0.65,
    reply_input_absorb_enabled: bool = False,
) -> bool:
    logger.info(
        "验证码视觉识别详情：type={} confidence={} answer={} input_point={} submit_point={} click_points={} screenshot_size={} viewport_size={}",
        recognition.captcha_type,
        recognition.confidence,
        recognition.reply_text or "",
        _format_point(recognition.input_point),
        _format_point(recognition.submit_point),
        _format_points(recognition.click_points),
        screenshot_size,
        viewport_size,
    )
    if recognition.captcha_type == "none":
        return False
    if recognition.confidence < min_confidence:
        logger.warning(
            "验证码视觉动作跳过：置信度过低 confidence={} min_confidence={}",
            recognition.confidence,
            min_confidence,
        )
        return False

    if recognition.captcha_type == "reply":
        if not recognition.reply_text or recognition.input_point is None:
            logger.warning(
                "验证码视觉动作跳过：缺少验证码答案或输入框坐标 answer_present={} input_point={}",
                bool(recognition.reply_text),
                _format_point(recognition.input_point),
            )
            return False
        input_point = _scale_point(
            recognition.input_point, screenshot_size, viewport_size
        )
        if reply_input_absorb_enabled:
            input_point = await _async_resolve_reply_input_point(page, input_point)
        logger.info(
            "验证码输入框点击：识别坐标={} 实际点击坐标={} answer={}",
            _format_point(recognition.input_point),
            _format_point(input_point),
            recognition.reply_text,
        )
        await _async_page_mouse_click(page, input_point)
        if reply_input_absorb_enabled:
            await _async_js_focus_input_all_frames(page)
        logger.info("验证码输入内容：{}", recognition.reply_text)
        await _async_type_text(
            page, recognition.reply_text, delay_ms=random.randint(600, 890)
        )
        if recognition.submit_point is not None:
            submit_point = _scale_point(
                recognition.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "验证码提交点击：识别坐标={} 实际点击坐标={}",
                _format_point(recognition.submit_point),
                _format_point(submit_point),
            )
            await _async_page_mouse_click(page, submit_point)
        else:
            logger.info("验证码提交动作：未识别提交按钮坐标，JS派发Enter并按 Enter")
            # await _async_js_dispatch_enter_all_frames(page)
            await _maybe_await(page.press("Enter"))
        return True

    if recognition.captcha_type == "click":
        points = recognition.click_points or []
        if not points:
            logger.warning("验证码点选动作跳过：未识别到需要点击的坐标")
            return False
        ordered = order_click_points(
            points, recognition.click_labels, recognition.click_orders
        )
        for index, item in enumerate(ordered, 1):
            point = cast(Point, item.point)
            label = item.label
            scaled = _scale_point(point, screenshot_size, viewport_size)
            # 通过 DOM 纠偏（含 iframe）：大模型给出的坐标只是大致位置，按 label
            # 文本吸附到最近的可点击元素中心，避免落到相邻的相反按钮上。
            corrected = await _async_resolve_click_point(page, scaled, label=label)
            logger.info(
                "验证码点选点击：index={} order={} label={} 识别坐标={} 缩放坐标={} 纠偏坐标={}",
                index,
                item.order if item.order is not None else "none",
                label or "none",
                _format_point(point),
                _format_point(scaled),
                _format_point(corrected),
            )
            await _async_page_mouse_click(page, corrected)
            await _maybe_await(page.wait(180))
        if recognition.submit_point is not None:
            submit_point = _scale_point(
                recognition.submit_point, screenshot_size, viewport_size
            )
            logger.info(
                "验证码确认点击：识别坐标={} 实际点击坐标={}",
                _format_point(recognition.submit_point),
                _format_point(submit_point),
            )
            await _async_page_mouse_click(page, submit_point)
        return True

    return False


async def _async_viewport_size(page) -> tuple[int, int]:
    viewport = getattr(page, "viewport_size", None) or {}
    width = int(viewport.get("width", 0) or 0)
    height = int(viewport.get("height", 0) or 0)
    if width > 0 and height > 0:
        return width, height
    size = await _maybe_await(
        page.evaluate(
            "() => ({ width: window.innerWidth, height: window.innerHeight })"
        )
    )
    return int(size["width"]), int(size["height"])


def _ensure_png_bytes(image_bytes: bytes) -> bytes:
    """把 JPEG 截图转为 PNG，保证视觉识别输入与 trace 资产是无损 PNG。"""
    if image_bytes[:2] != b"\xff\xd8":
        return image_bytes
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
        return buffer.getvalue()
    except Exception as exc:
        logger.info("验证码截图 PNG 转换失败：{}", type(exc).__name__)
        return image_bytes


def _capture_viewport_png(page) -> tuple[bytes, tuple[int, int], tuple[int, int]]:
    viewport_size = _viewport_size(page)
    image_bytes = _ensure_png_bytes(page.screenshot(**_screenshot_kwargs()))
    screenshot_size = _image_size(image_bytes) or viewport_size
    return image_bytes, screenshot_size, viewport_size


async def _async_capture_viewport_png(
    page,
) -> tuple[bytes, tuple[int, int], tuple[int, int]]:
    viewport_size = await _async_viewport_size(page)
    image_bytes = _ensure_png_bytes(
        await _maybe_await(page.screenshot(**_screenshot_kwargs()))
    )
    screenshot_size = _image_size(image_bytes) or viewport_size
    return image_bytes, screenshot_size, viewport_size


def _wait_for_captcha_transition(page: DriverPage) -> None:
    """验证码动作后给页面 AJAX/跳转留出时间，避免刚消失就截图导致不自动进入目标页。"""
    try:
        page.wait(1200)
    except Exception:
        return
    for state in ("domcontentloaded", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout_ms=3000)
        except Exception:
            pass


async def _async_wait_for_captcha_transition(page: DriverPage) -> None:
    """异步版验证码动作后等待页面完成后续跳转。"""
    try:
        await _maybe_await(page.wait(2500))
    except Exception:
        return
    for state in ("domcontentloaded", "networkidle"):
        try:
            await _maybe_await(page.wait_for_load_state(state, timeout_ms=3000))
        except Exception:
            pass


def _png_size(image_bytes: bytes) -> tuple[int, int] | None:
    if len(image_bytes) < 24 or image_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    try:
        width, height = struct.unpack(">II", image_bytes[16:24])
    except struct.error:
        return None
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def _jpeg_size(image_bytes: bytes) -> tuple[int, int] | None:
    if len(image_bytes) < 4 or image_bytes[:2] != b"\xff\xd8":
        return None
    index = 2
    length = len(image_bytes)
    while index + 8 < length:
        if image_bytes[index] != 0xFF:
            index += 1
            continue
        marker = image_bytes[index + 1]
        index += 2
        while marker == 0xFF and index < length:
            marker = image_bytes[index]
            index += 1
        if marker in {0xD8, 0xD9}:
            continue
        if index + 1 >= length:
            return None
        segment_length = int.from_bytes(image_bytes[index : index + 2], "big")
        if segment_length < 2 or index + segment_length > length:
            return None
        if marker in {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }:
            if segment_length < 7:
                return None
            height = int.from_bytes(image_bytes[index + 3 : index + 5], "big")
            width = int.from_bytes(image_bytes[index + 5 : index + 7], "big")
            if width > 0 and height > 0:
                return width, height
            return None
        index += segment_length
    return None


def _image_size(image_bytes: bytes) -> tuple[int, int] | None:
    return _png_size(image_bytes) or _jpeg_size(image_bytes)


def _jpeg_bytes_from_image(image: Image.Image, quality: int = 92) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def _mask_text_captcha_context_region(
    image_bytes: bytes, band_ratio: float = 0.2
) -> bytes | None:
    """Fallback: whiten top/bottom 40%, keeping only the middle 20% of the screenshot.

    Used as a last-resort pass after two prior recognition attempts have failed.
    The captcha dialog sits roughly in the vertical center; stripping the outer
    80% aggressively removes background photo noise while preserving coordinates.
    """
    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return None
    width, height = image.size
    if width <= 0 or height <= 0:
        return None
    # Fallback masking: whiten top 40% and bottom 40%, keeping only the middle 20%.
    # The captcha dialog sits roughly in the vertical center; this aggressively
    # removes background photo noise as a last-resort pass.
    keep_top = int(height * 0.40)
    keep_bottom = int(height * 0.60)
    white = (255, 255, 255)
    if keep_top > 0:
        image.paste(white, (0, 0, width, keep_top))
    if keep_bottom < height:
        image.paste(white, (0, keep_bottom, width, height))
    return _jpeg_bytes_from_image(image, quality=95)


def _crop_text_captcha_image_region(image_bytes: bytes) -> bytes | None:
    """Crop likely right-side small image captcha region for a second OCR pass."""
    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return None
    width, height = image.size
    if width <= 0 or height <= 0:
        return None

    # 当前暗号弹层出现在截图中部（约 40%–55% 高度区间）：左侧输入框，右侧白底黑字小图。
    # 截掉左侧占位文字"数字暗号"，只保留右侧验证码图，避免模型读成 placeholder。
    left = int(width * 0.62)
    top = int(height * 0.45)
    right = int(width * 0.94)
    bottom = int(height * 0.53)
    if right - left < 40 or bottom - top < 25:
        return None
    crop = image.crop((left, top, right, bottom))
    crop = ImageOps.grayscale(crop)
    crop = ImageOps.autocontrast(crop)
    crop = ImageEnhance.Contrast(crop).enhance(2.4)
    crop = ImageEnhance.Sharpness(crop).enhance(2.0)
    crop = crop.filter(ImageFilter.SHARPEN)
    scale = 3
    crop = crop.resize(
        (crop.width * scale, crop.height * scale), Image.Resampling.LANCZOS
    )
    return _jpeg_bytes_from_image(crop, quality=95)


def _extract_image_only_captcha_text(raw_text: str) -> str:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(data, dict):
        return ""
    text = str(data.get("text") or "").strip()
    return _sanitize_text_captcha_answer(text)


def _sanitize_text_captcha_answer(text: str | None) -> str:
    if text is None:
        return ""
    normalized = str(text).strip()
    if not normalized:
        return ""
    invalid_answers = {
        "数字",
        "暗号",
        "数字暗号",
        "验证码",
        "图形验证码",
        "输入下方暗号",
        "下方暗号",
    }
    compact = re.sub(r"\s+", "", normalized)
    if compact in invalid_answers:
        return ""
    allowed = "".join(re.findall(r"[A-Za-z0-9]", compact))
    return allowed or compact


def _looks_like_invalid_text_captcha_reply(recognition: CaptchaRecognition) -> bool:
    if recognition.captcha_type != "reply":
        return False
    if recognition.input_point is None:
        return False
    return _sanitize_text_captcha_answer(recognition.reply_text) == ""


def _image_mime_type(image_bytes: bytes) -> str:
    if image_bytes[:2] == b"\xff\xd8":
        return "image/jpeg"
    return "image/png"


def _screenshot_kwargs() -> dict[str, object]:
    # 关键：使用 scale="css" 让截图像素与 CSS 视口像素一致（与 6f4f7b8 版本一致）。
    # 这样大模型识别返回的点击坐标可直接落点，无需做设备像素→CSS 的缩放纠偏，
    # 避免高 DPR 设备上因像素空间不一致导致的“识别正确但点击偏移”问题。
    # 注：scale 是契约 screenshot() 的当前缺口（§4.1 未声明），按队长 2026-11-23
    # 口径保留传参不删（t6 会给契约补上 scale: str = "device"，由后端真正实现
    # 「css 空间出图」）；在补齐前，Playwright 后端可透传给 page.screenshot。
    screenshot_format = str(VISION_SCREENSHOT_FORMAT or "jpeg").strip().lower()
    if screenshot_format == "jpeg":
        return {
            "type": "jpeg",
            "full_page": False,
            "scale": "css",
            "quality": int(VISION_SCREENSHOT_QUALITY),
        }
    return {"type": "png", "full_page": False, "scale": "css"}


def _recognize(image_bytes: bytes, config: CaptchaConfig) -> CaptchaRecognition:
    raw = _call_claude_vision(image_bytes, CAPTCHA_RECOGNITION_PROMPT, config)
    logger.info("验证码AI原始识别结果：{}", str(raw)[:2000])
    return _normalize_recognition(
        parse_recognition_json(raw), image_bytes=image_bytes, config=config
    )


def _looks_like_text_captcha_click_misclassification(
    recognition: CaptchaRecognition,
) -> bool:
    """判断 AI 是否把“数字暗号/验证码输入框”误判成 click。"""
    if recognition.captcha_type != "click":
        return False
    if recognition.reply_text:
        return False
    labels = " ".join(label.lower() for label in (recognition.click_labels or []))
    if not labels:
        return False
    text_hints = (
        "数字暗号",
        "暗号",
        "验证码",
        "captcha",
        "code",
        "input",
        "输入",
        "数...",
        "中文“数",
        '中文"数',
    )
    false_button_hints = (
        "button",
        "按钮",
        "选项",
        "confirm",
        "continue",
        "affirmative",
        "affimative",
        "age-gate",
    )
    partial_hints = ("partial", "partially", "疑似", "可见中文", "灰色按钮")
    has_false_button_hint = any(hint in labels for hint in false_button_hints)
    if not has_false_button_hint:
        return False
    if any(hint in labels for hint in text_hints):
        return True
    return any(hint in labels for hint in partial_hints)


def _normalize_recognition(
    recognition: CaptchaRecognition,
    *,
    image_bytes: bytes,
    config: CaptchaConfig,
) -> CaptchaRecognition:
    """对明显的视觉误分类做二次校验，避免把输入型验证码当按钮/占位符处理。"""
    should_recheck_click = _looks_like_text_captcha_click_misclassification(recognition)
    should_recheck_reply = _looks_like_invalid_text_captcha_reply(recognition)
    if not should_recheck_click and not should_recheck_reply:
        return recognition

    if should_recheck_click:
        logger.warning(
            "验证码疑似将输入型暗号误判为click，触发文本验证码二次识别 labels={}",
            recognition.click_labels or [],
        )
    else:
        logger.warning(
            "验证码reply答案疑似无效或读取到占位符，触发文本验证码二次识别 answer={}",
            recognition.reply_text or "",
        )

    raw = _call_claude_vision(image_bytes, TEXT_CAPTCHA_RECHECK_PROMPT, config)
    logger.info("验证码AI文本验证码二次识别结果：{}", str(raw)[:2000])
    rechecked = parse_recognition_json(raw)
    sanitized = _sanitize_text_captcha_answer(rechecked.reply_text)
    if rechecked.captcha_type == "reply" and sanitized:
        return CaptchaRecognition(
            captcha_type="reply",
            confidence=rechecked.confidence,
            reply_text=sanitized,
            input_point=rechecked.input_point or recognition.input_point,
            submit_point=rechecked.submit_point,
            click_points=[],
            click_labels=[],
            input_dom_id=rechecked.input_dom_id,
            submit_dom_id=rechecked.submit_dom_id,
        )

    masked = _mask_text_captcha_context_region(image_bytes)
    if masked is not None:
        raw_masked = _call_claude_vision(masked, TEXT_CAPTCHA_RECHECK_PROMPT, config)
        logger.info("验证码AI涂抹干扰区域二次识别结果：{}", str(raw_masked)[:2000])
        masked_recognition = parse_recognition_json(raw_masked)
        masked_answer = _sanitize_text_captcha_answer(masked_recognition.reply_text)
        if masked_recognition.captcha_type == "reply" and masked_answer:
            return CaptchaRecognition(
                captcha_type="reply",
                confidence=masked_recognition.confidence,
                reply_text=masked_answer,
                input_point=masked_recognition.input_point
                or rechecked.input_point
                or recognition.input_point,
                submit_point=masked_recognition.submit_point
                or rechecked.submit_point
                or recognition.submit_point,
                click_points=[],
                click_labels=[],
                input_dom_id=masked_recognition.input_dom_id
                or rechecked.input_dom_id
                or recognition.input_dom_id,
                submit_dom_id=masked_recognition.submit_dom_id
                or rechecked.submit_dom_id
                or recognition.submit_dom_id,
            )

    logger.warning(
        "验证码文本二次识别未得到可输入答案，沿用原始识别 type={} confidence={}",
        recognition.captcha_type,
        recognition.confidence,
    )
    return recognition


def _verify(image_bytes: bytes, config: CaptchaConfig) -> CaptchaRecognition:
    raw = _call_claude_vision(image_bytes, CAPTCHA_VERIFY_PROMPT, config)
    return parse_recognition_json(raw)


async def async_solve_if_present(
    page, config: CaptchaConfig | None = None
) -> CaptchaSolveResult:
    config = config or load_config()
    if not config.enabled:
        logger.info("验证码处理跳过：未启用")
        return CaptchaSolveResult(False, False, "none", "captcha solver disabled")
    if not _vision_api_keys(config):
        logger.warning("验证码处理跳过：缺少视觉API Key")
        return CaptchaSolveResult(False, False, "none", "missing vision api key")

    max_retries = _fixed_captcha_max_retries(config)
    logger.info(
        "验证码处理开始：max_retries={} min_confidence={}",
        max_retries,
        config.min_confidence,
    )
    last_type = "none"
    # 死循环检测：连续 N 次识别到相同 captcha_type+相同答案时退出
    consecutive_same_answer = 0
    prev_answer_signature = ""
    await _async_scroll_to_bottom_before_screenshot(page)
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            # 每轮都重新截图+识别，确保坐标与当前页面状态匹配
            (
                image_bytes,
                screenshot_size,
                viewport_size,
            ) = await _async_capture_viewport_png(page)
            try:
                path = trace_artifacts.write_artifact_bytes(
                    image_bytes, f"captcha_attempt_{attempt}_ai_input", page
                )
                logger.info("验证码AI识别截图已保存：{}", path)
            except Exception as exc:
                logger.info("验证码截图保存失败：{}", exc)
            recognition = _recognize(image_bytes, config)
            if recognition.captcha_type != "none":
                last_type = recognition.captcha_type
            logger.info(
                "验证码视觉识别结果：attempt={} type={} confidence={}",
                attempt,
                recognition.captcha_type,
                recognition.confidence,
            )
            if recognition.captcha_type == "none":
                if attempt > 1:
                    logger.info("验证码处理结束：上一轮动作后未发现验证码")
                    return CaptchaSolveResult(True, True, last_type, None)
                if (
                    recognition.confidence < config.min_confidence
                    and attempt < max_retries
                ):
                    logger.info(
                        "验证码识别为none但置信度低({})，等待页面加载后重试 attempt={}",
                        recognition.confidence,
                        attempt,
                    )
                    await _maybe_await(page.wait(4000))
                    continue
                logger.info("验证码处理结束：未发现验证码")
                return CaptchaSolveResult(False, False, "none", None)

            # 死循环检测：相同类型+相同答案/坐标连续出现3次才判定为死循环
            answer_signature = f"{recognition.captcha_type}:{recognition.reply_text}:{_format_point(recognition.input_point)}:{_format_points(recognition.click_points)}"
            if answer_signature == prev_answer_signature:
                consecutive_same_answer += 1
            else:
                consecutive_same_answer = 1
                prev_answer_signature = answer_signature
            if consecutive_same_answer >= 3:
                logger.warning(
                    "验证码死循环检测：连续{}次识别到相同结果={} 退出",
                    consecutive_same_answer,
                    answer_signature,
                )
                return CaptchaSolveResult(
                    True, False, last_type, "captcha stuck in loop"
                )

            acted = await _async_act_on_recognition(
                page,
                recognition,
                screenshot_size=screenshot_size,
                viewport_size=viewport_size,
                min_confidence=config.min_confidence,
                reply_input_absorb_enabled=config.reply_input_absorb_enabled,
            )
            if not acted:
                logger.warning(
                    "验证码动作跳过：type={} confidence={}，重新截图重试",
                    recognition.captcha_type,
                    recognition.confidence,
                )
                if attempt < max_retries:
                    await _maybe_await(page.wait(2000))
                    continue
                return CaptchaSolveResult(
                    True, False, recognition.captcha_type, "captcha action skipped"
                )
            logger.info("验证码动作已执行：type={}", recognition.captcha_type)
            await _async_wait_for_captcha_transition(page)

            # 动作后截图保存（仅用于调试追踪，不再用于 verify+act）
            try:
                after_bytes, _, _ = await _async_capture_viewport_png(page)
                path = trace_artifacts.write_artifact_bytes(
                    after_bytes, f"captcha_attempt_{attempt}_after_action", page
                )
                logger.info("验证码动作后截图已保存：{}", path)
            except Exception as exc:
                logger.info("验证码动作后截图保存失败：{}", exc)

            # 不再在此处 verify+act，直接进入下一轮循环重新截图识别
            # 这样每一段问题都会获得正确的坐标
            logger.info(
                "验证码多段式处理：attempt={} 已完成当前段，进入下一轮检测",
                attempt,
            )
        except urllib.error.HTTPError as error:
            logger.exception("验证码视觉请求HTTP失败：code={}", error.code)
            return CaptchaSolveResult(
                False, False, "none", f"vision http error: {error.code}"
            )
        except TimeoutError:
            logger.exception("验证码视觉请求超时")
            return CaptchaSolveResult(False, False, "none", "vision request timed out")
        except Exception as error:
            error_name = type(error).__name__
            logger.exception(
                "验证码处理异常：type={} last_captcha_type={}", error_name, last_type
            )
            if error_name == "AuthenticationError":
                return CaptchaSolveResult(
                    False, False, "none", "openai authentication failed"
                )
            if error_name == "RateLimitError":
                return CaptchaSolveResult(False, False, "none", "openai rate limited")
            if error_name == "APITimeoutError":
                return CaptchaSolveResult(
                    False, False, "none", "openai request timed out"
                )
            if error_name == "APIError":
                return CaptchaSolveResult(
                    False, False, "none", f"openai api error: {error_name}"
                )
            return CaptchaSolveResult(
                True, False, last_type, f"captcha solver error: {error_name}"
            )

    try:
        image_bytes, _, _ = await _async_capture_viewport_png(page)
        final_recognition = _recognize(image_bytes, config)
        if final_recognition.captcha_type == "none":
            logger.info("验证码处理结束：固定{}轮动作后验证码已消失", max_retries)
            return CaptchaSolveResult(True, True, last_type, None)
        if final_recognition.captcha_type != "none":
            last_type = final_recognition.captcha_type
    except Exception as exc:
        logger.info("验证码固定轮数后最终检测失败：{}", type(exc).__name__)

    logger.warning("验证码处理失败：type={} solved=False", last_type)
    return CaptchaSolveResult(True, False, last_type, "captcha verification failed")


def solve_if_present(page, config: CaptchaConfig | None = None) -> CaptchaSolveResult:
    config = config or load_config()
    if not config.enabled:
        logger.info("验证码处理跳过：未启用")
        return CaptchaSolveResult(False, False, "none", "captcha solver disabled")
    if not _vision_api_keys(config):
        logger.warning("验证码处理跳过：缺少视觉API Key")
        return CaptchaSolveResult(False, False, "none", "missing vision api key")

    max_retries = _fixed_captcha_max_retries(config)
    logger.info(
        "验证码处理开始：max_retries={} min_confidence={}",
        max_retries,
        config.min_confidence,
    )
    last_type = "none"
    # 死循环检测：连续 N 次识别到相同 captcha_type+相同答案时退出
    consecutive_same_answer = 0
    prev_answer_signature = ""
    _scroll_to_bottom_before_screenshot(page)
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            # 每轮都重新截图+识别，确保坐标与当前页面状态匹配
            image_bytes, screenshot_size, viewport_size = _capture_viewport_png(page)
            try:
                path = trace_artifacts.write_artifact_bytes(
                    image_bytes, f"captcha_attempt_{attempt}_ai_input", page
                )
                logger.info("验证码AI识别截图已保存：{}", path)
            except Exception as exc:
                logger.info("验证码截图保存失败：{}", exc)
            recognition = _recognize(image_bytes, config)
            if recognition.captcha_type != "none":
                last_type = recognition.captcha_type
            logger.info(
                "验证码视觉识别结果：attempt={} type={} confidence={}",
                attempt,
                recognition.captcha_type,
                recognition.confidence,
            )
            if recognition.captcha_type == "none":
                logger.info("验证码处理结束：未发现验证码")
                return CaptchaSolveResult(
                    attempt > 1, attempt > 1, last_type if attempt > 1 else "none", None
                )

            # 死循环检测：相同类型+相同答案/坐标连续出现3次才判定为死循环
            answer_signature = f"{recognition.captcha_type}:{recognition.reply_text}:{_format_point(recognition.input_point)}:{_format_points(recognition.click_points)}"
            if answer_signature == prev_answer_signature:
                consecutive_same_answer += 1
            else:
                consecutive_same_answer = 1
                prev_answer_signature = answer_signature
            if consecutive_same_answer >= 3:
                logger.warning(
                    "验证码死循环检测：连续{}次识别到相同结果={} 退出",
                    consecutive_same_answer,
                    answer_signature,
                )
                return CaptchaSolveResult(
                    True, False, last_type, "captcha stuck in loop"
                )

            acted = _act_on_recognition(
                page,
                recognition,
                screenshot_size=screenshot_size,
                viewport_size=viewport_size,
                min_confidence=config.min_confidence,
                reply_input_absorb_enabled=config.reply_input_absorb_enabled,
            )
            if not acted:
                logger.warning(
                    "验证码动作跳过：type={} confidence={}，重新截图重试",
                    recognition.captcha_type,
                    recognition.confidence,
                )
                if attempt < max_retries:
                    page.wait(2000)
                    continue
                return CaptchaSolveResult(
                    True, False, recognition.captcha_type, "captcha action skipped"
                )
            logger.info("验证码动作已执行：type={}", recognition.captcha_type)
            _wait_for_captcha_transition(page)

            # 动作后截图保存（仅用于调试追踪，不再用于 verify+act）
            try:
                after_bytes, _, _ = _capture_viewport_png(page)
                path = trace_artifacts.write_artifact_bytes(
                    after_bytes, f"captcha_attempt_{attempt}_after_action", page
                )
                logger.info("验证码动作后截图已保存：{}", path)
            except Exception as exc:
                logger.info("验证码动作后截图保存失败：{}", exc)

            # 不再在此处 verify+act，直接进入下一轮循环重新截图识别
            logger.info(
                "验证码多段式处理：attempt={} 已完成当前段，进入下一轮检测",
                attempt,
            )
        except urllib.error.HTTPError as error:
            logger.exception("验证码视觉请求HTTP失败：code={}", error.code)
            return CaptchaSolveResult(
                False, False, "none", f"vision http error: {error.code}"
            )
        except TimeoutError:
            logger.exception("验证码视觉请求超时")
            return CaptchaSolveResult(False, False, "none", "vision request timed out")
        except Exception as error:
            error_name = type(error).__name__
            logger.exception(
                "验证码处理异常：type={} last_captcha_type={}", error_name, last_type
            )
            if error_name == "AuthenticationError":
                return CaptchaSolveResult(
                    False, False, "none", "openai authentication failed"
                )
            if error_name == "RateLimitError":
                return CaptchaSolveResult(False, False, "none", "openai rate limited")
            if error_name == "APITimeoutError":
                return CaptchaSolveResult(
                    False, False, "none", "openai request timed out"
                )
            if error_name == "APIError":
                return CaptchaSolveResult(
                    False, False, "none", f"openai api error: {error_name}"
                )
            return CaptchaSolveResult(
                True, False, last_type, f"captcha solver error: {error_name}"
            )

    try:
        image_bytes, _, _ = _capture_viewport_png(page)
        final_recognition = _recognize(image_bytes, config)
        if final_recognition.captcha_type == "none":
            logger.info("验证码处理结束：固定{}轮动作后验证码已消失", max_retries)
            return CaptchaSolveResult(True, True, last_type, None)
        if final_recognition.captcha_type != "none":
            last_type = final_recognition.captcha_type
    except Exception as exc:
        logger.info("验证码固定轮数后最终检测失败：{}", type(exc).__name__)

    logger.warning("验证码处理失败：type={} solved=False", last_type)
    return CaptchaSolveResult(True, False, last_type, "captcha verification failed")
