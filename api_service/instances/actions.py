"""语义动作执行器（需求文档 §5.5）：给不接 CDP 的 AI 客户端用。

九种动作：navigate / click / hover / type / press / scroll / wait_for / evaluate /
screenshot。全部落在 BrowserDriver 契约的 DriverPage 上（mouse_click / mouse_move /
type_text / wheel / press / navigate / evaluate / screenshot / wait_for_selector），
因此两个后端与任务链路走的是同一条真实输入通道（isTrusted=true）。

约定：

- 输入内容**不回显**：type 只返回 `{length}`，密码框也一样（§5.5 / §7.10）；
- evaluate 结果最大 64KB，超出截断并标记 `truncated`；
- 导航目标走与任务链路同一套 SSRF 规则（§4.6 FR-6.7）；
- 每次动作由 manager.publish_action 落 `instance_actions` 并推 `instance.action`
  （光标由观察台/relay 按这个事件绘制，本模块不写页面 DOM）。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any, Final

from api_service.auth import validate_target_url
from api_service.errors import ApiError
from libs.browser_driver.errors import DriverError, DriverErrorKind
from libs.kunkun_engine.errors import ErrCode, FieldError
from libs.kunkun_engine.spec import validate_http_url

__all__ = [
    "ACTION_NAMES",
    "MAX_EVALUATE_BYTES",
    "map_action_exception",
    "run_semantic_action",
]

#: 支持的语义动作（§5.5 表格）
ACTION_NAMES: Final[tuple[str, ...]] = (
    "navigate",
    "click",
    "hover",
    "type",
    "press",
    "scroll",
    "wait_for",
    "evaluate",
    "screenshot",
)
#: evaluate 返回值上限（超出截断）
MAX_EVALUATE_BYTES: Final[int] = 64 * 1024
#: 单个动作超时默认值（毫秒）
DEFAULT_ACTION_TIMEOUT_MS: Final[int] = 30_000

#: 取元素中心点（并先滚动到可视区）；跨域 iframe 内选择器命中不到时返回 null
_ELEMENT_POINT_JS: Final[str] = """
(() => {
  const sel = %s;
  const el = document.querySelector(sel);
  if (!el) return null;
  el.scrollIntoView({block: 'center', inline: 'center'});
  const rect = el.getBoundingClientRect();
  return {
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2,
    width: rect.width,
    height: rect.height,
    tag: (el.tagName || '').toLowerCase()
  };
})()
""".strip()

#: 聚焦元素（可选先清空）；返回是否聚焦成功
_FOCUS_JS: Final[str] = """
(() => {
  const sel = %s;
  const el = document.querySelector(sel);
  if (!el) return false;
  if (%s) {
    if ('value' in el) { el.value = ''; }
    else if (el.isContentEditable) { el.textContent = ''; }
  }
  el.focus();
  return document.activeElement === el || el.isContentEditable === true;
})()
""".strip()

#: 元素滚动到视口
_SCROLL_TO_JS: Final[str] = """
(() => {
  const el = document.querySelector(%s);
  if (!el) return false;
  el.scrollIntoView({block: 'center', inline: 'center'});
  return true;
})()
""".strip()


def _invalid(field: str, message: str, hint: str | None = None) -> ApiError:
    """422：字段级参数错误（字段路径用动作参数原名）。"""
    return ApiError(
        ErrCode.INVALID_SPEC,
        "动作参数不合法",
        hint=hint or "请按 POST /api/v1/instances/{id}/actions 的字段说明修正",
        retriable=False,
        fields=[FieldError(field=field, message=message, hint=hint)],
    )


def _require_text(payload: Mapping[str, Any], key: str) -> str:
    """取必填字符串参数；缺失/空串抛 422。"""
    value = payload.get(key)
    text = "" if value is None else str(value)
    if not text.strip():
        raise _invalid(key, "不能为空")
    return text


def _coordinate(payload: Mapping[str, Any], key: str) -> float:
    """取必填坐标参数（数字或数字字符串）；非法值抛 422。"""
    value = payload.get(key)
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise _invalid(key, f"必须是数字，实际为 {value!r}") from exc


def _opt_int(payload: Mapping[str, Any], key: str, default: int) -> int:
    """取可选整数参数（未给或非法时用默认值）。"""
    value = payload.get(key)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _js_literal(text: str) -> str:
    """把字符串安全序列化成 JS 字面量（走 json.dumps，避免引号/换行注入）。"""
    return json.dumps(str(text), ensure_ascii=False)


async def _element_point(page: Any, selector: str) -> dict[str, Any]:
    """取选择器命中元素的中心点；命中不到抛 422。"""
    point = await page.evaluate(_ELEMENT_POINT_JS % _js_literal(selector))
    if not isinstance(point, Mapping) or point.get("x") is None:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"选择器没有命中元素：{selector}",
            hint="请确认选择器与当前页面一致（跨域 iframe 内元素需要先切到对应页面）",
            retriable=True,
            fields=[FieldError(field="selector", message="未命中任何元素")],
        )
    return dict(point)


def _truncate(value: Any) -> tuple[Any, bool]:
    """把 evaluate 结果限制在 64KB 内（返回 (值, 是否截断)）。"""
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)[:MAX_EVALUATE_BYTES], True
    if len(encoded.encode("utf-8")) <= MAX_EVALUATE_BYTES:
        return value, False
    return encoded[:MAX_EVALUATE_BYTES], True


#: 驱动层错误里表示「页面正在导航 / 上下文已销毁 / 目标已关闭」的关键词
#: （nodriver 把原始 CDP 错误文本包进 DriverError(kind=evaluate)，这里按文案细分）
_NAVIGATION_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "execution context was destroyed",
    "cannot find context",
    "no frame for execution context",
    "target closed",
    "target page, context or browser has been closed",
    "frame was detached",
    "navigat",  # navigating / navigation / navigated
)


def _driver_error(exc: BaseException) -> DriverError | None:
    """取出驱动层 DriverError（含包装在 `cause` / `__cause__` 链里的那一层）。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, DriverError):
            return current
        current = getattr(current, "cause", None) or current.__cause__
    return None


def _looks_like_navigation(exc: BaseException, driver: DriverError | None) -> bool:
    """异常文本是否像「页面正在导航 / 上下文已销毁 / target 已关闭」。"""
    parts = [str(exc)]
    if driver is not None:
        parts.append(driver.message)
        if driver.hint:
            parts.append(driver.hint)
    text = " ".join(parts).lower()
    return any(marker in text for marker in _NAVIGATION_ERROR_MARKERS)


def map_action_exception(exc: BaseException, *, action: str) -> ApiError:
    """把驱动/浏览器异常收口成稳定 err_code 的 ApiError（不新增第 22 个错误码）。

    映射口径（需求文档 §5.5 / §5.8；语义动作与 REST 截图共用）：

    - **wait_for 超时**（`TimeoutError` 或 `DriverError(kind=wait)`）→ 409
      `instance_not_ready`，hint 指向「元素未出现，可加大 timeout_ms 重试或改用
      evaluate 判存在」，retriable=true；
    - **导航中 evaluate / target closed / execution context destroyed**
      （`DriverError(kind=navigate|closed)`，或 `kind=evaluate` 且文案命中导航关键词）
      → 409 `instance_not_ready`，hint「页面正在导航，等 load 后重试」；
    - **脚本自身抛错**（`kind=evaluate` 且不像导航）→ 422 `invalid_spec`（改脚本即可）；
    - **截图/启动失败**（`kind=screenshot|launch`）→ 502 `browser_launch_failed`（可重试）；
    - **后端不支持**（`kind=unsupported`）→ 422 `invalid_spec`；
    - **其它异常** → 500 `internal_error` + 可行动 hint（request_id 由全局处理器补）。
    """
    driver = _driver_error(exc)
    kind = driver.kind if driver is not None else None
    detail = (
        driver.message
        if driver is not None
        else f"{type(exc).__name__}: {exc}".strip()
    )
    driver_hint = driver.hint if driver is not None else None
    kind_value = kind.value if kind is not None else "timeout"

    if kind is DriverErrorKind.WAIT or isinstance(exc, TimeoutError):
        return ApiError(
            ErrCode.INSTANCE_NOT_READY,
            f"等待元素超时：{detail}",
            hint=(
                "元素在 timeout_ms 内未出现：可加大 timeout_ms 重试，"
                "或改用 action=evaluate 判断元素是否存在"
            ),
            retriable=True,
            data={"action": action, "driver_kind": kind_value},
        )
    if (
        kind in {DriverErrorKind.NAVIGATE, DriverErrorKind.CLOSED}
        or _looks_like_navigation(exc, driver)
    ):
        return ApiError(
            ErrCode.INSTANCE_NOT_READY,
            f"页面正在导航或上下文已重建：{detail}",
            hint="页面正在导航：等 load 完成（或 navigate 返回）后重试，间隔 200-500ms 即可",
            retriable=True,
            data={"action": action, "driver_kind": kind_value},
        )
    if kind is DriverErrorKind.EVALUATE:
        return ApiError(
            ErrCode.INVALID_SPEC,
            f"脚本执行失败：{detail}",
            hint=driver_hint
            or "检查 expression 本身是否抛错（可先用 action=evaluate 跑 document.title 自检）",
            retriable=False,
            fields=[FieldError(field="expression", message=detail)],
        )
    if kind in {DriverErrorKind.SCREENSHOT, DriverErrorKind.LAUNCH}:
        return ApiError(
            ErrCode.BROWSER_LAUNCH_FAILED,
            f"页面操作失败（{kind_value}）：{detail}",
            hint="可能是渲染进程异常或页面不可见：先重试一次，仍失败请关闭实例后重建",
            retriable=True,
            data={"action": action, "driver_kind": kind_value},
        )
    if kind is DriverErrorKind.UNSUPPORTED:
        return ApiError(
            ErrCode.INVALID_SPEC,
            f"当前驱动不支持该动作：{detail}",
            hint=driver_hint or "请改用受支持的动作（navigate/click/type/scroll/wait_for/...）",
            retriable=False,
            data={"action": action, "driver_kind": kind_value},
        )
    return ApiError(
        ErrCode.INTERNAL_ERROR,
        f"动作执行失败：{detail}",
        hint="可重试一次；若持续失败请带 request_id 反馈，并考虑关闭实例后重建",
        retriable=True,
        data={"action": action},
    )


async def run_semantic_action(
    page: Any,
    payload: Mapping[str, Any],
    *,
    viewport: Mapping[str, Any] | None = None,
    overlay_label: str = "AI",
    allow_private_targets: bool = False,
) -> dict[str, Any]:
    """在实例主页面上执行一个语义动作，返回 §5.5 规定的扁平结果。

    参数：
        page：DriverPage 契约对象（实例主页面）。
        payload：动作请求体（action + 该动作的参数）。
        viewport：设备视口（用于结果里的坐标说明，不参与点击换算）。
        overlay_label：动作来源标签（仅用于 `_label` 提示，不影响执行）。
        allow_private_targets：是否允许导航到私网/回环（与 SSRF 开关同源）。

    抛出：
        ApiError：参数/选择器错 422 invalid_spec、私网目标 422 invalid_target_url；
            驱动层异常由 `map_action_exception` 收口成 409 instance_not_ready /
            422 invalid_spec / 502 browser_launch_failed（不新增错误码），
            未知异常才是 500 internal_error（带可行动 hint）。
    """
    del viewport, overlay_label  # 坐标即视口 CSS 像素，来源标签由观察台负责
    action = str(payload.get("action") or "").strip().lower()
    if action not in ACTION_NAMES:
        raise _invalid(
            "action",
            f"不支持的动作 {action!r}",
            "可选：" + ", ".join(ACTION_NAMES),
        )
    try:
        return await _dispatch_action(
            page, action, payload, allow_private_targets=allow_private_targets
        )
    except ApiError:
        raise
    except Exception as exc:  # 驱动/浏览器异常统一收口成稳定 err_code
        raise map_action_exception(exc, action=action) from exc


async def _dispatch_action(
    page: Any,
    action: str,
    payload: Mapping[str, Any],
    *,
    allow_private_targets: bool,
) -> dict[str, Any]:
    """按动作名分发到具体实现（异常由 run_semantic_action 统一映射）。"""
    if action == "navigate":
        return await _navigate(page, payload, allow_private_targets=allow_private_targets)
    if action == "click":
        return await _click(page, payload)
    if action == "hover":
        return await _hover(page, payload)
    if action == "type":
        return await _type(page, payload)
    if action == "press":
        return await _press(page, payload)
    if action == "scroll":
        return await _scroll(page, payload)
    if action == "wait_for":
        return await _wait_for(page, payload)
    if action == "evaluate":
        return await _evaluate(page, payload)
    return await _screenshot(page, payload)


async def _navigate(
    page: Any, payload: Mapping[str, Any], *, allow_private_targets: bool
) -> dict[str, Any]:
    """导航（默认等到 domcontentloaded），返回 url + title。"""
    raw = _require_text(payload, "url")
    try:
        url = validate_http_url(raw, field="url")
    except ValueError as exc:
        raise _invalid("url", str(exc), "只支持 http/https 且包含主机名") from exc
    violation = validate_target_url(url, allow_private=allow_private_targets)
    if violation:
        raise ApiError(
            ErrCode.INVALID_TARGET_URL,
            f"目标 URL 未通过安全校验：{violation}",
            hint="实例导航与任务链路共用 SSRF 规则；如确需访问内网，请设置 "
            "KUNKUN_API_ALLOW_PRIVATE_TARGETS=1",
            retriable=False,
            fields=[FieldError(field="url", message=violation)],
        )
    wait_until = str(payload.get("wait_until") or "domcontentloaded").strip().lower()
    if wait_until not in {"domcontentloaded", "load", "networkidle"}:
        raise _invalid("wait_until", "只支持 domcontentloaded / load / networkidle")
    timeout_ms = _opt_int(payload, "timeout_ms", DEFAULT_ACTION_TIMEOUT_MS)
    await page.navigate(url, wait_until=wait_until, timeout_ms=timeout_ms)
    title = ""
    try:
        title = str(await page.evaluate("document.title") or "")
    except Exception:  # noqa: BLE001
        title = ""
    return {
        "url": str(getattr(page, "url", "") or url),
        "title": title,
        "_label": f"打开 {_host_of(url)}",
        "_method": "Page.navigate",
    }


async def _click(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """点击：selector 优先，其次 x/y（视口 CSS 像素）。"""
    selector = str(payload.get("selector") or "").strip()
    if selector:
        point = await _element_point(page, selector)
        x, y = float(point["x"]), float(point["y"])
    else:
        x, y = _coordinate(payload, "x"), _coordinate(payload, "y")
    await page.mouse_click(x, y)
    return {
        "clicked": True,
        "x": round(x, 2),
        "y": round(y, 2),
        "_label": _label_of(payload, f"点击 ({int(x)}, {int(y)})"),
        "_method": "Input.dispatchMouseEvent",
    }


async def _hover(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """悬停：selector 优先，其次 x/y。"""
    selector = str(payload.get("selector") or "").strip()
    if selector:
        point = await _element_point(page, selector)
        x, y = float(point["x"]), float(point["y"])
    else:
        x, y = _coordinate(payload, "x"), _coordinate(payload, "y")
    await page.mouse_move(x, y)
    return {
        "hovered": True,
        "x": round(x, 2),
        "y": round(y, 2),
        "_label": _label_of(payload, f"悬停 ({int(x)}, {int(y)})"),
        "_method": "Input.dispatchMouseEvent",
    }


async def _type(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """输入文本：聚焦（可选清空）后逐字真实按键；只回长度，不回显明文。"""
    selector = _require_text(payload, "selector")
    text = str(payload.get("text") or "")
    if not text:
        raise _invalid("text", "不能为空")
    clear = bool(payload.get("clear", True))
    focused = await page.evaluate(_FOCUS_JS % (_js_literal(selector), "true" if clear else "false"))
    if not focused:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            f"选择器没有命中可聚焦元素：{selector}",
            hint="请确认选择器与当前页面一致",
            retriable=True,
            fields=[FieldError(field="selector", message="未命中可聚焦元素")],
        )
    await page.type_text(text)
    return {
        "length": len(text),
        "_label": _label_of(payload, f"输入 {len(text)} 个字符"),
        "_method": "Input.insertText",
    }


async def _press(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """按键（支持 Enter / Escape / Meta+A 这类组合键）。"""
    key = _require_text(payload, "key")
    await page.press(key)
    return {
        "pressed": True,
        "key": key,
        "_label": _label_of(payload, f"按键 {key}"),
        "_method": "Input.dispatchKeyEvent",
    }


async def _scroll(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """滚动：selector（滚到该元素）或 delta_x/delta_y（真实滚轮）。"""
    selector = str(payload.get("selector") or "").strip()
    if selector:
        found = await page.evaluate(_SCROLL_TO_JS % _js_literal(selector))
        if not found:
            raise ApiError(
                ErrCode.INVALID_SPEC,
                f"选择器没有命中元素：{selector}",
                retriable=True,
                fields=[FieldError(field="selector", message="未命中任何元素")],
            )
        return {
            "scrolled": True,
            "selector": selector,
            "_label": _label_of(payload, "滚动到指定元素"),
            "_method": "Runtime.evaluate",
        }
    delta_x = float(payload.get("delta_x") or 0)
    delta_y = float(payload.get("delta_y") or 0)
    if delta_x == 0 and delta_y == 0:
        raise _invalid("delta_y", "delta_x 与 delta_y 不能同时为 0")
    await page.wheel(delta_x, delta_y)
    direction = "下" if delta_y > 0 else "上" if delta_y < 0 else "左" if delta_x < 0 else "右"
    distance = int(abs(delta_y) if delta_y else abs(delta_x))
    return {
        "scrolled": True,
        "delta_x": delta_x,
        "delta_y": delta_y,
        "_label": _label_of(payload, f"{direction}滚动 {distance}"),
        "_method": "Input.dispatchMouseEvent",
    }


async def _wait_for(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """等待选择器满足状态（默认 visible）。"""
    selector = _require_text(payload, "selector")
    state = str(payload.get("state") or "visible").strip().lower()
    if state not in {"attached", "visible", "hidden", "detached"}:
        raise _invalid("state", "只支持 attached / visible / hidden / detached")
    timeout_ms = _opt_int(payload, "timeout_ms", DEFAULT_ACTION_TIMEOUT_MS)
    await page.wait_for_selector(selector, state=state, timeout_ms=timeout_ms)
    return {
        "found": True,
        "selector": selector,
        "_label": _label_of(payload, "等待元素出现"),
        "_method": "Runtime.evaluate",
    }


async def _evaluate(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """执行脚本（结果最大 64KB，超出截断）。"""
    expression = _require_text(payload, "expression")
    value = await page.evaluate(expression)
    if bool(payload.get("await_promise", False)):
        value = await page.evaluate(f"(async () => {{ return ({expression}); }})()")
    truncated_value, truncated = _truncate(value)
    return {
        "value": truncated_value,
        "truncated": truncated,
        "_label": _label_of(payload, "执行脚本"),
        "_method": "Runtime.evaluate",
    }


async def _screenshot(page: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """截图（与 POST /screenshot 同一实现口径，便于动作链里一次调用）。"""
    from api_service.instances.manager import image_size_of

    resolved_format = str(payload.get("format") or "png").strip().lower()
    if resolved_format not in {"png", "jpeg"}:
        raise _invalid("format", "只支持 png / jpeg")
    quality = payload.get("quality")
    image = bytes(
        await page.screenshot(
            type=resolved_format,
            quality=int(quality) if quality is not None and resolved_format == "jpeg" else None,
            full_page=bool(payload.get("full_page", False)),
        )
    )
    width, height = image_size_of(image)
    return {
        "image_base64": base64.b64encode(image).decode("ascii"),
        "format": resolved_format,
        "width": width,
        "height": height,
        "bytes": len(image),
        "_label": _label_of(payload, f"截图 {width}x{height}"),
        "_method": "Page.captureScreenshot",
    }


def _label_of(payload: Mapping[str, Any], default: str) -> str:
    """动作标签：调用方给了 label 就用它（截断 120 字符），否则用默认文案。"""
    raw = payload.get("label")
    text = "" if raw is None else str(raw).strip()
    return (text or default)[:120]


def _host_of(url: str) -> str:
    """从 URL 取主机名（导航标签用，不含路径与凭据）。"""
    from urllib.parse import urlsplit

    try:
        return urlsplit(str(url)).hostname or str(url)
    except ValueError:  # pragma: no cover
        return str(url)
