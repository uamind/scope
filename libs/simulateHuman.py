import asyncio
import inspect
import json
import random
from dataclasses import dataclass

from config.configs import (
    SIMULATE_CLICK_VISUAL_PROMPT,
    SIMULATE_CLICK_VISUAL_SYSTEM_PROMPT,
)
from libs import captcha_solver, trace_artifacts
from libs.captcha_solver import (
    CaptchaConfig,
    Point,
    _async_capture_viewport_png,
    _call_claude_vision,
    _capture_viewport_png,
    _format_point,
    _format_points,
    _page_frames,
    _scale_point,
    _scroll_to_bottom_before_screenshot,
    _async_scroll_to_bottom_before_screenshot,
)
from libs.logtools import logger


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


FORBIDDEN_SIMULATE_CLICK_TEXTS = ("苹果点击", "华为点击", "小米点击")
SIMULATE_CLICK_MAX_RECOGNITION_ROUNDS = 2
SIMULATE_CLICK_AFTER_CLICK_WAIT_MS = 500
SIMULATE_CLICK_IFRAME_EDGE_TOLERANCE = 2


@dataclass(frozen=True)
class SimulateClickVisualAction:
    action: str
    confidence: float = 0.0
    click_points: list[Point] | None = None
    text: str = ""
    reason: str = ""


def _clamp_rate(value) -> float:
    try:
        rate = float(str(value).strip())
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, min(1.0, rate))


def _parse_visual_click_json(raw_text: str) -> SimulateClickVisualAction:
    try:
        data = json.loads(str(raw_text or ""))
    except json.JSONDecodeError:
        return SimulateClickVisualAction("none", 0.0, click_points=[])
    if not isinstance(data, dict):
        return SimulateClickVisualAction("none", 0.0, click_points=[])
    action = str(data.get("action", "none")).strip().lower()
    if action not in {"click", "none"}:
        action = "none"
    try:
        confidence = float(data.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    points = []
    for item in data.get("click_points") or []:
        if not isinstance(item, dict):
            continue
        try:
            points.append(Point(int(item["x"]), int(item["y"])))
        except (KeyError, TypeError, ValueError):
            continue
    return SimulateClickVisualAction(
        action=action,
        confidence=confidence,
        click_points=points,
        text=str(data.get("text") or data.get("input_text") or "").strip(),
        reason=str(data.get("reason") or "").strip(),
    )


def _visual_click_screenshot_path(prefix: str):
    return trace_artifacts.artifact_path(prefix)


def _write_visual_click_screenshot_bytes(image_bytes, prefix: str, page=None) -> str:
    try:
        return trace_artifacts.write_artifact_bytes(image_bytes, prefix, page)
    except Exception as exc:
        logger.info("自动点击截图保存失败：{}", exc)
        return ""


def _write_visual_click_trace_summary(prefix: str, summary: dict, page=None) -> str:
    try:
        return trace_artifacts.write_artifact_text(
            json.dumps(summary, ensure_ascii=False, indent=2), f"{prefix}_trace", page
        )
    except Exception as exc:
        logger.info("自动点击追踪保存失败：{}", exc)
        return ""


def _capture_visual_click_debug_artifacts(page, prefix: str) -> str:
    """Return output artifact path, kept for old tests/helpers."""
    try:
        path = trace_artifacts.artifact_path(prefix, page=page)
        if hasattr(page, "screenshot"):
            try:
                result = page.screenshot(type="png", full_page=False, scale="css")
            except TypeError:
                result = page.screenshot(full_page=False)
            if isinstance(result, (bytes, bytearray)):
                path.write_bytes(result)
            elif not path.exists():
                path.write_bytes(b"")
        return str(path)
    except Exception as exc:
        logger.info("自动点击截图保存失败：{}", exc)
        return ""


def _sync_mouse_click_at_visual_point(page, point: Point) -> None:
    """Click a visual point, routing through a full-viewport iframe when needed."""
    if not _click_same_origin_full_viewport_iframe(page, point):
        # 跨域多层 iframe 场景：直接用契约 touch_tap，不做 JS dispatch（坐标会偏移）
        tap = getattr(page, "touch_tap", None)
        if callable(tap):
            tap(point.x, point.y)
        else:
            page.mouse_move(point.x, point.y, steps=3)
            page.mouse_click(point.x, point.y)


async def _async_capture_visual_click_debug_artifacts(page, prefix: str) -> str:
    """Async save current viewport screenshot into the page task folder."""
    try:
        path = trace_artifacts.artifact_path(prefix, page=page)
        if hasattr(page, "screenshot"):
            try:
                result = await _maybe_await(
                    page.screenshot(type="png", full_page=False, scale="css")
                )
            except TypeError:
                result = await _maybe_await(page.screenshot(full_page=False))
            if isinstance(result, (bytes, bytearray)):
                path.write_bytes(result)
            elif not path.exists():
                path.write_bytes(b"")
        return str(path)
    except Exception as exc:
        logger.info("自动点击截图保存失败：{}", exc)
        return ""


async def _async_mouse_click_at_visual_point(page, point: Point) -> None:
    """Async click a visual point, routing through a full-viewport iframe when needed."""
    if not await _async_click_same_origin_full_viewport_iframe(page, point):
        # 跨域多层 iframe 场景：直接用契约 touch_tap，不做 JS dispatch（坐标会偏移）
        tap = getattr(page, "touch_tap", None)
        if callable(tap):
            await _maybe_await(tap(point.x, point.y))
        else:
            await _maybe_await(page.mouse_move(point.x, point.y, steps=3))
            await _maybe_await(page.mouse_click(point.x, point.y))


def _rect_covers_viewport(rect, viewport_size) -> bool:
    if not isinstance(rect, dict):
        return False
    viewport_width, viewport_height = viewport_size
    try:
        left = float(rect.get("left", rect.get("x", 0)) or 0)
        top = float(rect.get("top", rect.get("y", 0)) or 0)
        width = float(rect.get("width", 0) or 0)
        height = float(rect.get("height", 0) or 0)
    except (TypeError, ValueError):
        return False
    tolerance = SIMULATE_CLICK_IFRAME_EDGE_TOLERANCE
    return (
        abs(left) <= tolerance
        and abs(top) <= tolerance
        and width >= viewport_width - tolerance
        and height >= viewport_height - tolerance
    )


def _point_inside_rect(point: Point, rect, tolerance: int = 0) -> bool:
    if not isinstance(rect, dict):
        return False
    try:
        left = float(rect.get("left", rect.get("x", 0)) or 0)
        top = float(rect.get("top", rect.get("y", 0)) or 0)
        width = float(rect.get("width", 0) or 0)
        height = float(rect.get("height", 0) or 0)
    except (TypeError, ValueError):
        return False
    return (
        left - tolerance <= point.x <= left + width + tolerance
        and top - tolerance <= point.y <= top + height + tolerance
    )


def _iframe_click_script(x: int, y: int) -> str:
    return f"""
(() => {{
  const x = {int(x)};
  const y = {int(y)};
  const element = document.elementFromPoint(x, y);
  if (!element) return false;
  const opts = {{bubbles: true, cancelable: true, view: window, clientX: x, clientY: y}};
  try {{
    const touch = new Touch({{identifier: Date.now(), target: element, clientX: x, clientY: y, pageX: x, pageY: y}});
    element.dispatchEvent(new TouchEvent('touchstart', {{touches: [touch], targetTouches: [touch], changedTouches: [touch], bubbles: true, cancelable: true}}));
    element.dispatchEvent(new TouchEvent('touchend', {{touches: [], targetTouches: [], changedTouches: [touch], bubbles: true, cancelable: true}}));
  }} catch (e) {{}}
  try {{ element.dispatchEvent(new PointerEvent('pointerdown', opts)); }} catch (e) {{}}
  try {{ element.dispatchEvent(new MouseEvent('mousedown', opts)); }} catch (e) {{}}
  try {{ element.dispatchEvent(new PointerEvent('pointerup', opts)); }} catch (e) {{}}
  try {{ element.dispatchEvent(new MouseEvent('mouseup', opts)); }} catch (e) {{}}
  try {{ element.dispatchEvent(new MouseEvent('click', opts)); }} catch (e) {{}}
  return true;
}})()
"""


def _click_same_origin_full_viewport_iframe(page, point: Point) -> bool:
    try:
        iframe_info = page.evaluate(
            """
(() => {
  const frames = Array.from(document.querySelectorAll('iframe'));
  return frames.map((iframe, index) => {
    const rect = iframe.getBoundingClientRect();
    let sameOrigin = false;
    try { sameOrigin = !!iframe.contentWindow && !!iframe.contentDocument; } catch (e) {}
    return {
      index,
      sameOrigin,
      src: iframe.src || '',
      rect: {left: rect.left, top: rect.top, width: rect.width, height: rect.height},
      scroll: sameOrigin ? (() => {
        try {
          const root = iframe.contentDocument.scrollingElement || iframe.contentDocument.documentElement || iframe.contentDocument.body;
          return {
            x: Math.round(iframe.contentWindow.scrollX || 0),
            y: Math.round(iframe.contentWindow.scrollY || 0),
            maxY: Math.max(0, Math.round((root ? root.scrollHeight : 0) - (root ? root.clientHeight : iframe.contentWindow.innerHeight || 0))),
          };
        } catch (e) { return null; }
      })() : null,
    };
  });
})()
"""
        )
    except Exception:
        return False
    viewport_size = _viewport_size(page)
    for iframe in iframe_info or []:
        if not iframe.get("sameOrigin"):
            continue
        rect = iframe.get("rect") or {}
        tolerance = SIMULATE_CLICK_IFRAME_EDGE_TOLERANCE
        if not _rect_covers_viewport(rect, viewport_size) and not _point_inside_rect(
            point, rect, tolerance
        ):
            continue
        try:
            frame = _page_frames(page)[int(iframe.get("index", 0)) + 1]
            rect = iframe.get("rect") or {}
            iframe_point = Point(
                point.x - int(round(float(rect.get("left", 0) or 0))),
                point.y - int(round(float(rect.get("top", 0) or 0))),
            )
            frame.evaluate(_iframe_click_script(iframe_point.x, iframe_point.y))
            logger.info(
                "自动点击已转发到同源 iframe：src={} 页面坐标={} iframe坐标={} rect={} scroll={}",
                iframe.get("src"),
                _format_point(point),
                _format_point(iframe_point),
                rect,
                iframe.get("scroll"),
            )
            return True
        except Exception:
            continue
    return False


async def _async_click_same_origin_full_viewport_iframe(page, point: Point) -> bool:
    try:
        iframe_info = await _maybe_await(
            page.evaluate(
                """
(() => {
  const frames = Array.from(document.querySelectorAll('iframe'));
  return frames.map((iframe, index) => {
    const rect = iframe.getBoundingClientRect();
    let sameOrigin = false;
    try { sameOrigin = !!iframe.contentWindow && !!iframe.contentDocument; } catch (e) {}
    return {
      index,
      sameOrigin,
      src: iframe.src || '',
      rect: {left: rect.left, top: rect.top, width: rect.width, height: rect.height},
      scroll: sameOrigin ? (() => {
        try {
          const root = iframe.contentDocument.scrollingElement || iframe.contentDocument.documentElement || iframe.contentDocument.body;
          return {
            x: Math.round(iframe.contentWindow.scrollX || 0),
            y: Math.round(iframe.contentWindow.scrollY || 0),
            maxY: Math.max(0, Math.round((root ? root.scrollHeight : 0) - (root ? root.clientHeight : iframe.contentWindow.innerHeight || 0))),
          };
        } catch (e) { return null; }
      })() : null,
    };
  });
})()
"""
            )
        )
    except Exception:
        return False
    viewport_size = _viewport_size(page)
    for iframe in iframe_info or []:
        if not iframe.get("sameOrigin"):
            continue
        rect = iframe.get("rect") or {}
        tolerance = SIMULATE_CLICK_IFRAME_EDGE_TOLERANCE
        if not _rect_covers_viewport(rect, viewport_size) and not _point_inside_rect(
            point, rect, tolerance
        ):
            continue
        try:
            frame = _page_frames(page)[int(iframe.get("index", 0)) + 1]
            rect = iframe.get("rect") or {}
            iframe_point = Point(
                point.x - int(round(float(rect.get("left", 0) or 0))),
                point.y - int(round(float(rect.get("top", 0) or 0))),
            )
            await _maybe_await(
                frame.evaluate(_iframe_click_script(iframe_point.x, iframe_point.y))
            )
            logger.info(
                "自动点击已转发到同源 iframe：src={} 页面坐标={} iframe坐标={} rect={} scroll={}",
                iframe.get("src"),
                _format_point(point),
                _format_point(iframe_point),
                rect,
                iframe.get("scroll"),
            )
            return True
        except Exception:
            continue
    return False


def _should_skip_visual_click(
    action: SimulateClickVisualAction, min_confidence=0.65
) -> bool:
    if action.action != "click" or action.confidence < min_confidence:
        return True
    text = str(action.text or "")
    return any(forbidden in text for forbidden in FORBIDDEN_SIMULATE_CLICK_TEXTS)


def recognize_simulate_click_visual_action(
    page, config=None, trace_prefix: str = "sync"
):
    config = config or CaptchaConfig()
    image_bytes, screenshot_size, viewport_size = _capture_viewport_png(page)
    screenshot_path = _write_visual_click_screenshot_bytes(
        image_bytes, f"{trace_prefix}_ai_input", page
    )
    if screenshot_path:
        logger.info("自动点击AI识别截图已保存：{}", screenshot_path)
    raw = _call_claude_vision(
        image_bytes,
        SIMULATE_CLICK_VISUAL_PROMPT,
        config,
        system_prompt=SIMULATE_CLICK_VISUAL_SYSTEM_PROMPT,
    )
    logger.info("自动点击AI原始识别结果：{}", str(raw)[:2000])
    return _parse_visual_click_json(raw), screenshot_size, viewport_size


async def async_recognize_simulate_click_visual_action(
    page, config=None, trace_prefix: str = "async"
):
    config = config or CaptchaConfig()
    image_bytes, screenshot_size, viewport_size = await _async_capture_viewport_png(
        page
    )
    screenshot_path = _write_visual_click_screenshot_bytes(
        image_bytes, f"{trace_prefix}_ai_input", page
    )
    if screenshot_path:
        logger.info("自动点击AI识别截图已保存：{}", screenshot_path)
    raw = _call_claude_vision(
        image_bytes,
        SIMULATE_CLICK_VISUAL_PROMPT,
        config,
        system_prompt=SIMULATE_CLICK_VISUAL_SYSTEM_PROMPT,
    )
    logger.info("自动点击AI原始识别结果：{}", str(raw)[:2000])
    return _parse_visual_click_json(raw), screenshot_size, viewport_size


def act_on_simulate_click_visual_action(
    page, action, screenshot_size, viewport_size
) -> bool:
    logger.info(
        "自动点击视觉动作计划：action={} confidence={} text={} click_points={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        action.text,
        _format_points(action.click_points),
        screenshot_size,
        viewport_size,
    )
    if _should_skip_visual_click(action):
        logger.info(
            "自动点击视觉动作跳过：action={} confidence={} text={}",
            action.action,
            action.confidence,
            action.text,
        )
        return False
    for point in action.click_points or []:
        click_point = _scale_point(point, screenshot_size, viewport_size)
        logger.info(
            "自动点击坐标：识别坐标={} 实际点击坐标={} text={}",
            _format_point(point),
            _format_point(click_point),
            action.text,
        )
        debug_path = _capture_visual_click_debug_artifacts(page, "sync_before_click")
        if debug_path:
            logger.info("自动点击点击前截图已保存：{}", debug_path)
            logger.info("自动点击点击前截图文件名：sync_before_click")
        _sync_mouse_click_at_visual_point(page, click_point)
        after_path = _capture_visual_click_debug_artifacts(page, "sync_after_click")
        if after_path:
            logger.info("自动点击点击后截图已保存：{}", after_path)
    summary_path = _write_visual_click_trace_summary(
        "sync",
        {
            "action": action.action,
            "confidence": action.confidence,
            "text": action.text,
            "click_points": [
                {"x": point.x, "y": point.y} for point in (action.click_points or [])
            ],
            "screenshot_size": list(screenshot_size),
            "viewport_size": list(viewport_size),
        },
        page,
    )
    if summary_path:
        logger.info("自动点击追踪摘要已保存：{}", summary_path)
    return bool(action.click_points)


async def async_act_on_simulate_click_visual_action(
    page, action, screenshot_size, viewport_size
) -> bool:
    logger.info(
        "自动点击视觉动作计划：action={} confidence={} text={} click_points={} screenshot_size={} viewport_size={}",
        action.action,
        action.confidence,
        action.text,
        _format_points(action.click_points),
        screenshot_size,
        viewport_size,
    )
    if _should_skip_visual_click(action):
        logger.info(
            "自动点击视觉动作跳过：action={} confidence={} text={}",
            action.action,
            action.confidence,
            action.text,
        )
        return False
    for point in action.click_points or []:
        click_point = _scale_point(point, screenshot_size, viewport_size)
        logger.info(
            "自动点击坐标：识别坐标={} 实际点击坐标={} text={}",
            _format_point(point),
            _format_point(click_point),
            action.text,
        )
        debug_path = await _async_capture_visual_click_debug_artifacts(
            page, "async_before_click"
        )
        if debug_path:
            logger.info("自动点击点击前截图已保存：{}", debug_path)
        await _async_mouse_click_at_visual_point(page, click_point)
        after_path = await _async_capture_visual_click_debug_artifacts(
            page, "async_after_click"
        )
        if after_path:
            logger.info("自动点击点击后截图已保存：{}", after_path)
    summary_path = _write_visual_click_trace_summary(
        "async",
        {
            "action": action.action,
            "confidence": action.confidence,
            "text": action.text,
            "click_points": [
                {"x": point.x, "y": point.y} for point in (action.click_points or [])
            ],
            "screenshot_size": list(screenshot_size),
            "viewport_size": list(viewport_size),
        },
        page,
    )
    if summary_path:
        logger.info("自动点击追踪摘要已保存：{}", summary_path)
    return bool(action.click_points)


def _wait_after_simulate_click(page) -> None:
    wait = getattr(page, "wait", None)
    if callable(wait):
        wait(SIMULATE_CLICK_AFTER_CLICK_WAIT_MS)
    if hasattr(page, "wait_for_load_state"):
        try:
            page.wait_for_load_state("domcontentloaded", timeout_ms=1500)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout_ms=1500)
        except Exception:
            pass


async def _async_wait_after_simulate_click(page) -> None:
    wait = getattr(page, "wait", None)
    if callable(wait):
        await _maybe_await(wait(SIMULATE_CLICK_AFTER_CLICK_WAIT_MS))
    if hasattr(page, "wait_for_load_state"):
        try:
            await _maybe_await(
                page.wait_for_load_state("domcontentloaded", timeout_ms=1500)
            )
        except Exception:
            pass
        try:
            await _maybe_await(page.wait_for_load_state("networkidle", timeout_ms=1500))
        except Exception:
            pass


def _page_url(page) -> str:
    return str(getattr(page, "url", "") or "")


def _is_probable_chat_page(page, before_url: str) -> bool:
    current_url = _page_url(page)
    if before_url and current_url and current_url != before_url:
        return True
    return any(
        token in current_url.lower() for token in ("chat", "im", "kefu", "service")
    )


def _viewport_size(page):
    viewport = getattr(page, "viewport_size", None) or {}
    return int(viewport.get("width") or 390), int(viewport.get("height") or 800)


def _quick_click_point(page):
    width, height = _viewport_size(page)
    min_x = max(1, int(width * 0.2))
    max_x = max(min_x, int(width * 0.8))
    min_y = max(1, int(height * 0.25))
    max_y = max(min_y, int(height * 0.75))
    return random.randint(min_x, max_x), random.randint(min_y, max_y)


def _quick_click_delay_ms():
    return random.randint(80, 160)


async def _async_simulate_quick_click_once(page, config=None):
    logger.info("自动点击开始：按 End 滑动到底部后使用AI视觉识别截图")
    await _async_scroll_to_bottom_before_screenshot(page)
    await asyncio.sleep(0.3)
    (
        action,
        screenshot_size,
        viewport_size,
    ) = await async_recognize_simulate_click_visual_action(page, config)
    return await async_act_on_simulate_click_visual_action(
        page, action, screenshot_size, viewport_size
    )


async def async_simulate_quick_click(page, click_rate=1.0, config=None):
    """循环视觉识别并单击，直到页面跳转/进入聊天页或 AI 不再要求点击。"""
    click_rate = _clamp_rate(click_rate)
    if random.random() > click_rate:
        logger.info("自动点击跳过：命中点击比例限制 click_rate={}", click_rate)
        return False
    acted = False
    for round_index in range(SIMULATE_CLICK_MAX_RECOGNITION_ROUNDS):
        before_url = _page_url(page)
        round_acted = await _async_simulate_quick_click_once(page, config)
        if not round_acted:
            break
        acted = True
        await _async_wait_after_simulate_click(page)
        if _is_probable_chat_page(page, before_url):
            logger.info("自动点击停止：页面已跳转或疑似进入聊天页")
            break
        logger.info(
            "自动点击第{}轮完成：继续截图识别是否还需要点击",
            round_index + 1,
        )
    logger.info("自动点击完成：acted={}", acted)
    return acted


def _simulate_quick_click_once(page, config=None):
    logger.info("自动点击开始：按 End 滑动到底部后使用AI视觉识别截图")
    _scroll_to_bottom_before_screenshot(page)
    action, screenshot_size, viewport_size = recognize_simulate_click_visual_action(
        page, config
    )
    return act_on_simulate_click_visual_action(
        page, action, screenshot_size, viewport_size
    )


def simulate_quick_click(page, click_rate=1.0, config=None):
    """同步版自动点击：循环视觉识别并单击，直到跳转/聊天页或无需点击。"""
    click_rate = _clamp_rate(click_rate)
    if random.random() > click_rate:
        logger.info("自动点击跳过：命中点击比例限制 click_rate={}", click_rate)
        return False
    acted = False
    for round_index in range(SIMULATE_CLICK_MAX_RECOGNITION_ROUNDS):
        before_url = _page_url(page)
        round_acted = _simulate_quick_click_once(page, config)
        if not round_acted:
            break
        acted = True
        _wait_after_simulate_click(page)
        if _is_probable_chat_page(page, before_url):
            logger.info("自动点击停止：页面已跳转或疑似进入聊天页")
            break
        logger.info(
            "自动点击第{}轮完成：继续截图识别是否还需要点击",
            round_index + 1,
        )
    logger.info("自动点击完成：acted={}", acted)
    return acted


async def async_simulate_human_touch_interaction(
    page, captcha_config=None, simulate_click_enabled=False, simulate_click_rate=1.0
):
    """处理验证码，并按开关执行一次短耗时模拟点击。"""
    try:
        logger.info("验证码检查开始")
        captcha_result = await captcha_solver.async_solve_if_present(
            page, captcha_config
        )
        logger.info(
            "验证码检查完成: attempted={} type={} solved={} error={}",
            captcha_result.attempted,
            captcha_result.captcha_type,
            captcha_result.solved,
            captcha_result.error,
        )
        if captcha_result.attempted:
            logger.info(
                f"验证码处理结果: type={captcha_result.captcha_type}, solved={captcha_result.solved}, error={captcha_result.error}"
            )
        if captcha_result.attempted and not captcha_result.solved:
            logger.info(
                "自动点击跳过：验证码处理未通过，等待验证码流程先完成 error={}",
                captcha_result.error,
            )
            return captcha_result
        if simulate_click_enabled:
            await async_simulate_quick_click(page, simulate_click_rate, captcha_config)
        return captcha_result
    except Exception as e:
        logger.info(f"发生错误: {str(e)}")
        return None


def simulate_human_touch_interaction(
    page, captcha_config=None, simulate_click_enabled=False, simulate_click_rate=1.0
):
    """处理验证码，并按开关执行一次短耗时模拟点击。"""
    try:
        logger.info("验证码检查开始")
        captcha_result = captcha_solver.solve_if_present(page, captcha_config)
        logger.info(
            "验证码检查完成: attempted={} type={} solved={} error={}",
            captcha_result.attempted,
            captcha_result.captcha_type,
            captcha_result.solved,
            captcha_result.error,
        )
        if captcha_result.attempted:
            logger.info(
                f"验证码处理结果: type={captcha_result.captcha_type}, solved={captcha_result.solved}, error={captcha_result.error}"
            )
        if captcha_result.attempted and not captcha_result.solved:
            logger.info(
                "自动点击跳过：验证码处理未通过，等待验证码流程先完成 error={}",
                captcha_result.error,
            )
            return captcha_result
        if simulate_click_enabled:
            simulate_quick_click(page, simulate_click_rate, captcha_config)
        return captcha_result
    except Exception as e:
        logger.info(f"发生错误: {str(e)}")
        return None
