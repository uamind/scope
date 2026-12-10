"""Action Rules v2 的页面原语适配层（计划书 5.3 节）。

本模块把「声明式步骤」翻译成浏览器驱动契约上的真实交互，只依赖
libs.browser_driver.contract 的 DriverPage / DriverFrame：

- 点击：mouse_move(steps=8) → 30–90 ms 抖动 → mouse_click（真实鼠标事件）；
- 输入：点击聚焦 → 全选（macOS 用 Meta+A，其它平台 Control+A）→ type_text 逐字输入；
- 按键：page.press；滚动：page.wheel 或元素 scrollIntoView（由 locator 完成）；
- 等待：page.wait / DOM 静默采样；
- 原生 select：elementFromPoint 定位到 select 元素，设置 selectedIndex 后派发
  input + change（原生 option 没有渲染盒，不能走坐标点击）；
- 命中测试与 force 降级：elementFromPoint / elementsFromPoint 的尽力实现；
- 文本/标题读取、截图落盘。

iframe 偏移：本模块所有坐标都是「目标帧视口内的 CSS 坐标」，偏移量由调用方通过
offset 参数传入；帧偏移累加属于 runtime 的后续适配点（由 iframe 任务接入），
本模块只负责把它加到鼠标坐标上，保证点击/输入/select 只有一处偏移入口。
"""

from __future__ import annotations

import contextlib
import sys
from dataclasses import dataclass
from time import monotonic
from typing import Any, Final

from libs.action_rule_locator import LocatorMatch
from libs.browser_driver.contract import DriverFrame, DriverPage

__all__ = [
    "CLICK_JITTER_MS",
    "IDLE_POLL_MS",
    "MOUSE_MOVE_STEPS",
    "ClickOutcome",
    "ExtractOutcome",
    "HitInfo",
    "SelectOutcome",
    "backend_label",
    "click_at",
    "click_match",
    "element_hit_test",
    "extract_value",
    "fill_focused",
    "fill_match",
    "focus_match",
    "force_click",
    "hover_js",
    "hover_match",
    "iframe_offset",
    "page_text",
    "page_title",
    "platform_select_all_key",
    "press_key",
    "safe_page_url",
    "screenshot_to",
    "scroll_by",
    "select_option",
    "wait_for_idle",
    "wait_ms",
]

#: 鼠标移动的插值步数（计划书 5.3 节：steps=8）。
MOUSE_MOVE_STEPS: Final = 8
#: 移动与按下之间的随机抖动区间（毫秒）。
CLICK_JITTER_MS: Final[tuple[int, int]] = (30, 90)
#: wait_idle 的采样间隔（毫秒）。
IDLE_POLL_MS: Final = 100


# --------------------------------------------------------------------------- #
# 结果对象
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class HitInfo:
    """命中测试结果：点击位置最上层元素是否属于目标。"""

    hit: bool = False
    tag: str = ""
    text: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class ClickOutcome:
    """一次点击结果（force 降级时 untrusted=True）。"""

    ok: bool = False
    x: float = 0.0
    y: float = 0.0
    untrusted: bool = False
    tag: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class SelectOutcome:
    """一次原生 select 选择结果。"""

    ok: bool = False
    value: str = ""
    text: str = ""
    index: int = -1
    options: int = 0
    error: str = ""


# --------------------------------------------------------------------------- #
# 帧与 URL 工具
# --------------------------------------------------------------------------- #


def _frame_of(page: DriverPage, frame: DriverFrame | None) -> DriverFrame:
    """返回脚本执行的目标帧：显式帧优先，否则主帧。"""
    return frame if frame is not None else page.main_frame


def safe_page_url(page: Any) -> str:
    """读取页面 URL；页面已关闭等异常按空串处理。"""
    try:
        return str(getattr(page, "url", "") or "")
    except Exception:  # noqa: BLE001 - 页面关闭时属性访问可能抛错
        return ""


def platform_select_all_key() -> str:
    """全选组合键：macOS 用 Meta+A，其它平台用 Control+A。"""
    return "Meta+A" if sys.platform == "darwin" else "Control+A"


# --------------------------------------------------------------------------- #
# 帧内脚本：命中测试 / force 降级 / 原生 select
# --------------------------------------------------------------------------- #

_HIT_TEST_JS: Final = r"""
(arg) => {
  const norm = function (value) {
    return String(value == null ? '' : value).replace(/[\s\u00a0]+/g, ' ').trim();
  };
  const el = document.elementFromPoint(arg.x, arg.y);
  if (!el) { return { hit: false, tag: '', text: '', reason: 'no-element' }; }
  const tag = String(el.tagName || '').toLowerCase();
  const text = norm(el.textContent || '').slice(0, 80);
  const expected = String(arg.tag || '').toLowerCase();
  if (!expected) { return { hit: true, tag: tag, text: text, reason: 'no-tag' }; }
  if (tag === expected) { return { hit: true, tag: tag, text: text, reason: 'exact' }; }
  const needle = norm(arg.text || '').slice(0, 20);
  let node = el.parentElement;
  for (let i = 0; i < 6 && node; i += 1) {
    const nodeTag = String(node.tagName || '').toLowerCase();
    if (nodeTag === expected) {
      const nodeText = norm(node.textContent || '');
      if (!needle || nodeText.indexOf(needle) >= 0) {
        return { hit: true, tag: tag, text: text, reason: 'ancestor' };
      }
    }
    node = node.parentElement;
  }
  return { hit: false, tag: tag, text: text, reason: 'covered' };
}
"""

_FORCE_CLICK_JS: Final = r"""
(arg) => {
  const norm = function (value) {
    return String(value == null ? '' : value).replace(/[\s\u00a0]+/g, ' ').trim();
  };
  const nodes = document.elementsFromPoint
    ? document.elementsFromPoint(arg.x, arg.y)
    : [];
  const expected = String(arg.tag || '').toLowerCase();
  const needle = norm(arg.text || '').slice(0, 20);
  let picked = null;
  for (let i = 0; i < nodes.length; i += 1) {
    const node = nodes[i];
    if (!node || !node.tagName) { continue; }
    if (expected && String(node.tagName).toLowerCase() !== expected) { continue; }
    if (needle && norm(node.textContent || '').indexOf(needle) < 0) { continue; }
    picked = node;
  }
  if (!picked) { return { clicked: false, tag: '', text: '', reason: 'no-candidate' }; }
  const tag = String(picked.tagName || '').toLowerCase();
  const text = norm(picked.textContent || '').slice(0, 80);
  try {
    picked.click();
  } catch (err) {
    return { clicked: false, tag: tag, text: text, reason: String(err) };
  }
  return { clicked: true, tag: tag, text: text, reason: 'js-click' };
}
"""

_SELECT_JS: Final = r"""
(arg) => {
  const norm = function (value) {
    return String(value == null ? '' : value).replace(/[\s\u00a0]+/g, ' ').trim();
  };
  const el = document.elementFromPoint(arg.x, arg.y);
  if (!el) { return { ok: false, error: 'no-element' }; }
  let select = null;
  if (String(el.tagName || '').toLowerCase() === 'select') { select = el; }
  if (!select && el.closest) { select = el.closest('select'); }
  if (!select) { return { ok: false, error: 'not-select' }; }
  const options = select.options || [];
  let index = -1;
  if (arg.mode === 'index') {
    index = Number(arg.optionIndex);
  } else if (arg.mode === 'value') {
    for (let i = 0; i < options.length; i += 1) {
      if (String(options[i].value) === String(arg.optionValue)) { index = i; break; }
    }
  } else {
    for (let i = 0; i < options.length; i += 1) {
      if (norm(options[i].text) === norm(arg.optionLabel)) { index = i; break; }
    }
  }
  if (index < 0 || index >= options.length) {
    return { ok: false, error: 'option-not-found', options: options.length };
  }
  select.selectedIndex = index;
  try { select.dispatchEvent(new Event('input', { bubbles: true })); } catch (err) {}
  try { select.dispatchEvent(new Event('change', { bubbles: true })); } catch (err) {}
  return {
    ok: true,
    value: String(options[index].value),
    text: norm(options[index].text),
    index: index,
    options: options.length
  };
}
"""

_IDLE_SAMPLE_JS: Final = r"""
() => {
  const body = document.body;
  return [
    String(location.href || ''),
    String(document.readyState || ''),
    body ? body.getElementsByTagName('*').length : 0,
    body ? String(body.textContent || '').length : 0,
    document.images ? document.images.length : 0
  ].join('|');
}
"""

_PAGE_TITLE_JS: Final = "() => String(document.title || '')"

_PAGE_TEXT_JS: Final = "() => (document.body ? String(document.body.innerText || '') : '')"


def _as_int(value: Any, default: int = 0) -> int:
    """把脚本返回值收敛为 int（bool / 非数字回退默认值）。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return default


def _as_str(value: Any, default: str = "") -> str:
    """把脚本返回值收敛为 str。"""
    return value if isinstance(value, str) else default


def _as_bool(value: Any, default: bool = False) -> bool:
    """把脚本返回值收敛为 bool。"""
    return value if isinstance(value, bool) else default


# --------------------------------------------------------------------------- #
# 命中测试 / force 降级
# --------------------------------------------------------------------------- #


async def element_hit_test(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
) -> HitInfo:
    """检查点击位置上最上层元素是否属于目标（尽力而为）。

    - 最上层元素 tag 与目标一致 → 命中；
    - 否则沿父链向上最多 6 层找同 tag 且文本前缀匹配的祖先 → 视为点到了目标的
      子元素（按钮里嵌 span 的常见结构）；
    - 都不满足 → 判定被遮挡（force=true 时由 force_click 降级）。

    说明：契约不暴露元素句柄，无法做到「是否为目标或其后代」的精确判定；这里的
    判定对「子元素」宽松、对「覆盖层」保守，避免把正常点击误判为遮挡。

    坐标语义：脚本在目标帧内执行，传入的必须是帧内坐标，因此这里不加 iframe 偏移。
    """
    target_frame = _frame_of(page, frame)
    payload = await target_frame.evaluate(
        _HIT_TEST_JS,
        {
            "x": match.x + match.width / 2,
            "y": match.y + match.height / 2,
            "tag": match.tag,
            "text": match.text,
        },
    )
    if not isinstance(payload, dict):
        return HitInfo(hit=False, reason="bad-payload")
    return HitInfo(
        hit=_as_bool(payload.get("hit"), False),
        tag=_as_str(payload.get("tag"), ""),
        text=_as_str(payload.get("text"), ""),
        reason=_as_str(payload.get("reason"), ""),
    )


async def force_click(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
) -> ClickOutcome:
    """被遮挡时的降级点击：在坐标命中栈里找同 tag（且文本前缀匹配）的元素做 el.click()。

    产物是 isTrusted=false 的合成事件，调用方必须在 trace 里标 untrusted=true。
    与 hit test 一样，坐标是帧内坐标（脚本在目标帧执行），不加 iframe 偏移。
    """
    target_frame = _frame_of(page, frame)
    x = match.x + match.width / 2
    y = match.y + match.height / 2
    payload = await target_frame.evaluate(
        _FORCE_CLICK_JS,
        {"x": x, "y": y, "tag": match.tag, "text": match.text},
    )
    if not isinstance(payload, dict):
        return ClickOutcome(ok=False, x=x, y=y, reason="bad-payload")
    return ClickOutcome(
        ok=_as_bool(payload.get("clicked"), False),
        x=x,
        y=y,
        untrusted=True,
        tag=_as_str(payload.get("tag"), ""),
        reason=_as_str(payload.get("reason"), ""),
    )


# --------------------------------------------------------------------------- #
# 鼠标 / 键盘原语
# --------------------------------------------------------------------------- #


async def click_at(
    page: DriverPage,
    x: float,
    y: float,
    *,
    button: str = "left",
    click_count: int = 1,
    rng: Any = None,
) -> ClickOutcome:
    """真实鼠标点击：move(steps=8) → 抖动 → click。rng 为 None 时不抖动。"""
    await page.mouse_move(x, y, steps=MOUSE_MOVE_STEPS)
    if rng is not None:
        # 抖动失败（页面关闭等）不影响点击本身
        with contextlib.suppress(Exception):
            await page.wait(rng.randint(*CLICK_JITTER_MS))
    await page.mouse_click(
        x, y, button=button, click_count=max(1, click_count), delay_ms=0
    )
    return ClickOutcome(ok=True, x=x, y=y)


async def click_match(
    page: DriverPage,
    match: LocatorMatch,
    *,
    offset: tuple[float, float] = (0.0, 0.0),
    button: str = "left",
    click_count: int = 1,
    rng: Any = None,
) -> ClickOutcome:
    """点击命中元素中心（帧内坐标 + 调用方传入的偏移）。"""
    x = match.x + match.width / 2 + offset[0]
    y = match.y + match.height / 2 + offset[1]
    return await click_at(
        page, x, y, button=button, click_count=click_count, rng=rng
    )


async def hover_match(
    page: DriverPage,
    match: LocatorMatch,
    *,
    offset: tuple[float, float] = (0.0, 0.0),
) -> ClickOutcome:
    """把鼠标移到元素中心（不点击），用于触发 hover 菜单。"""
    x = match.x + match.width / 2 + offset[0]
    y = match.y + match.height / 2 + offset[1]
    await page.mouse_move(x, y, steps=MOUSE_MOVE_STEPS)
    return ClickOutcome(ok=True, x=x, y=y)


async def fill_focused(
    page: DriverPage,
    value: str,
    *,
    clear: bool = True,
    delay_ms: int = 30,
) -> None:
    """在「当前已聚焦元素」上填写：全选 → type_text 逐字输入（真实按键事件）。

    跨域帧拿不到主文档偏移、无法用真实鼠标点击聚焦时，先由 focus_match 聚焦再调用这里。
    """
    if clear:
        await page.press(platform_select_all_key())
    await page.type_text(value, delay_ms=max(0, delay_ms))


async def fill_match(
    page: DriverPage,
    match: LocatorMatch,
    value: str,
    *,
    offset: tuple[float, float] = (0.0, 0.0),
    clear: bool = True,
    delay_ms: int = 30,
    rng: Any = None,
) -> ClickOutcome:
    """输入框填写：点击聚焦 → 全选 → type_text 逐字输入（真实按键事件）。"""
    outcome = await click_match(page, match, offset=offset, rng=rng)
    await fill_focused(page, value, clear=clear, delay_ms=delay_ms)
    return outcome


async def press_key(page: DriverPage, key: str) -> None:
    """按键或组合键（白名单由引擎按 PRESS_KEYS / PRESS_COMBO_RE 校验）。"""
    await page.press(key)


async def scroll_by(page: DriverPage, dx: float, dy: float) -> None:
    """真实滚轮滚动（不使用 window.scrollBy 纯 JS 滚动）。"""
    await page.wheel(dx, dy)


async def wait_ms(page: DriverPage, ms: int) -> None:
    """固定等待毫秒数（预算检查由引擎在调用前完成）。"""
    await page.wait(max(0, ms))


# --------------------------------------------------------------------------- #
# 原生 select
# --------------------------------------------------------------------------- #


async def select_option(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
    option_value: str | None = None,
    option_label: str | None = None,
    option_index: int | None = None,
) -> SelectOutcome:
    """在命中坐标处的原生 select 元素上选值并派发 input + change。

    原生 option 没有渲染盒，坐标点击和可见性过滤都不可用，因此这里用
    elementFromPoint 找到 select 后直接设置 selectedIndex。找不到原生 select
    （例如自定义 combobox）时返回 not-select，由调用方按错误策略处理。
    """
    if option_index is not None:
        mode = "index"
    elif option_value is not None:
        mode = "value"
    elif option_label is not None:
        mode = "label"
    else:
        return SelectOutcome(ok=False, error="no-option")

    target_frame = _frame_of(page, frame)
    payload = await target_frame.evaluate(
        _SELECT_JS,
        {
            "x": match.x + match.width / 2,
            "y": match.y + match.height / 2,
            "mode": mode,
            "optionValue": option_value if option_value is not None else "",
            "optionLabel": option_label if option_label is not None else "",
            "optionIndex": option_index if option_index is not None else -1,
        },
    )
    if not isinstance(payload, dict):
        return SelectOutcome(ok=False, error="bad-payload")
    return SelectOutcome(
        ok=_as_bool(payload.get("ok"), False),
        value=_as_str(payload.get("value"), ""),
        text=_as_str(payload.get("text"), ""),
        index=_as_int(payload.get("index"), -1),
        options=_as_int(payload.get("options"), 0),
        error=_as_str(payload.get("error"), ""),
    )


# --------------------------------------------------------------------------- #
# 等待 / 文本 / 截图
# --------------------------------------------------------------------------- #


async def wait_for_idle(
    page: DriverPage,
    *,
    frame: DriverFrame | None = None,
    quiet_ms: int = 500,
    timeout_ms: int = 5000,
    poll_ms: int = IDLE_POLL_MS,
    clock: Any = monotonic,
) -> bool:
    """等待 DOM 静默：连续 quiet_ms 内「规模 + 文本长度 + 图片数 + URL」不变。

    用采样代替 MutationObserver，避免向页面注入全局状态（减少可检测面）。
    返回 True 表示已静默；False 表示超时。
    """
    target_frame = _frame_of(page, frame)
    started = clock()
    last_signature: str | None = None
    last_change = started
    while True:
        try:
            signature = await target_frame.evaluate(_IDLE_SAMPLE_JS)
        except Exception:  # noqa: BLE001 - 帧切换/页面跳转时按静默处理
            return True
        now = clock()
        current = signature if isinstance(signature, str) else ""
        if current != last_signature:
            last_signature = current
            last_change = now
        if (now - last_change) * 1000 >= max(0, quiet_ms):
            return True
        if (now - started) * 1000 >= max(0, timeout_ms):
            return False
        await page.wait(max(1, poll_ms))


async def page_title(page: DriverPage, *, frame: DriverFrame | None = None) -> str:
    """读取文档标题；失败返回空串。"""
    target_frame = _frame_of(page, frame)
    try:
        payload = await target_frame.evaluate(_PAGE_TITLE_JS)
    except Exception:  # noqa: BLE001 - 标题读取失败不影响主流程
        return ""
    return payload if isinstance(payload, str) else ""


async def page_text(
    page: DriverPage,
    *,
    frame: DriverFrame | None = None,
    limit: int = 2000,
) -> str:
    """读取正文 innerText（默认截断 2000 字）；失败返回空串。"""
    target_frame = _frame_of(page, frame)
    try:
        payload = await target_frame.evaluate(_PAGE_TEXT_JS)
    except Exception:  # noqa: BLE001 - 正文读取失败不影响主流程
        return ""
    text = payload if isinstance(payload, str) else ""
    return text[: max(0, limit)]


async def screenshot_to(page: DriverPage, path: str) -> bool:
    """截图落盘（PNG）；失败抛驱动异常，由引擎按 screenshot_failed 处理。"""
    await page.screenshot(path=path, type="png")
    return True


# --------------------------------------------------------------------------- #
# iframe 偏移（同源 contentDocument 下钻 + 跨域按 src/url 匹配）
# --------------------------------------------------------------------------- #

_PICK_HELPER_JS: Final = r"""
  const norm = function (value) {
    return String(value == null ? '' : value).replace(/[\s\u00a0]+/g, ' ').trim();
  };
  const pick = function (target) {
    const nodes = document.elementsFromPoint
      ? document.elementsFromPoint(target.x, target.y)
      : [];
    const expected = String(target.tag || '').toLowerCase();
    const needle = norm(target.text || '').slice(0, 20);
    let picked = null;
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i];
      if (!node || !node.tagName) { continue; }
      if (expected && String(node.tagName).toLowerCase() !== expected) { continue; }
      if (needle && norm(node.textContent || '').indexOf(needle) < 0) { continue; }
      picked = node;
    }
    return picked;
  };
"""


def _picker_script(body: str) -> str:
    """把共享的元素拾取逻辑拼进一段帧内脚本（按坐标命中栈 + tag/text 过滤）。"""
    return "(arg) => {" + _PICK_HELPER_JS + body + "}\n"


_IFRAME_OFFSET_JS: Final = r"""
(arg) => {
  const norm = function (value) {
    return String(value == null ? '' : value).toLowerCase();
  };
  const results = [];
  const walk = function (root, baseX, baseY, depth) {
    let frames;
    try { frames = root.querySelectorAll('iframe, frame'); } catch (err) { return; }
    for (let i = 0; i < frames.length; i += 1) {
      const el = frames[i];
      const rect = el.getBoundingClientRect();
      const x = baseX + rect.left;
      const y = baseY + rect.top;
      let url = '';
      try {
        if (el.contentWindow && el.contentWindow.location) {
          url = String(el.contentWindow.location.href || '');
        }
      } catch (err) { url = ''; }
      const rawSrc = String(el.getAttribute('src') || '');
      let absSrc = rawSrc;
      try { absSrc = new URL(rawSrc, location.href).href; } catch (err) { absSrc = rawSrc; }
      results.push({
        x: x, y: y, w: rect.width, h: rect.height,
        url: url, src: absSrc, depth: depth
      });
      if (depth < 3) {
        let inner = null;
        try { inner = el.contentDocument; } catch (err) { inner = null; }
        if (inner) { walk(inner, x, y, depth + 1); }
      }
    }
  };
  walk(document, 0, 0, 0);
  const needle = norm(arg.urlContains);
  let matched = null;
  if (needle) {
    for (let i = 0; i < results.length; i += 1) {
      const item = results[i];
      const url = norm(item.url);
      const src = norm(item.src);
      if (
        (url && url.indexOf(needle) >= 0) ||
        (src && src.indexOf(needle) >= 0) ||
        (src && needle.indexOf(src) >= 0)
      ) { matched = item; break; }
    }
  }
  if (!matched && arg.index >= 0) {
    const top = [];
    for (let i = 0; i < results.length; i += 1) {
      if (results[i].depth === 0) { top.push(results[i]); }
    }
    if (arg.index < top.length) { matched = top[arg.index]; }
  }
  if (!matched) { return { ok: false }; }
  return {
    ok: true, x: matched.x, y: matched.y, w: matched.w, h: matched.h,
    url: matched.url, src: matched.src
  };
}
"""

_FOCUS_JS: Final = _picker_script(r"""
  const el = pick(arg);
  if (!el) { return { ok: false, error: 'element-not-found' }; }
  const focusable = function (node) {
    if (!node || !node.tagName) { return false; }
    const tag = String(node.tagName).toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') { return true; }
    if (node.isContentEditable) { return true; }
    const tabindex = node.getAttribute ? node.getAttribute('tabindex') : null;
    return tabindex !== null && tabindex !== undefined && tabindex !== '';
  };
  let node = el;
  let target = null;
  for (let i = 0; i < 6 && node; i += 1) {
    if (focusable(node)) { target = node; break; }
    node = node.parentElement;
  }
  if (!target) { target = el; }
  try { target.focus(); } catch (err) {
    return { ok: false, error: String(err) };
  }
  return {
    ok: true,
    tag: String(target.tagName || '').toLowerCase(),
    focused: document.activeElement === target
  };
""")

_EXTRACT_JS: Final = _picker_script(r"""
  const el = pick(arg);
  if (!el) { return { ok: false, error: 'element-not-found' }; }
  let value = '';
  try {
    if (arg.attr === 'value') {
      value = String(el.value == null ? '' : el.value);
    } else if (arg.attr === 'href') {
      value = String(el.href || el.getAttribute('href') || '');
    } else if (arg.attr === 'src') {
      value = String(el.src || el.getAttribute('src') || '');
    } else if (arg.attr === 'html') {
      value = String(el.outerHTML || '');
    } else if (arg.attr === 'text') {
      const raw = el.innerText == null ? (el.textContent || '') : el.innerText;
      value = norm(raw);
    } else {
      value = String(el.textContent || '');
    }
  } catch (err) {
    return { ok: false, error: String(err) };
  }
  return {
    ok: true,
    value: value.slice(0, arg.limit),
    tag: String(el.tagName || '').toLowerCase()
  };
""")

_HOVER_JS: Final = _picker_script(r"""
  const el = pick(arg);
  if (!el) { return { ok: false, error: 'element-not-found' }; }
  const names = ['mouseover', 'mouseenter', 'mousemove'];
  for (let i = 0; i < names.length; i += 1) {
    try {
      el.dispatchEvent(new MouseEvent(names[i], {
        bubbles: true, cancelable: true, view: window
      }));
    } catch (err) { /* 单个事件失败不影响其余 */ }
  }
  return { ok: true, tag: String(el.tagName || '').toLowerCase() };
""")


@dataclass(frozen=True, slots=True)
class ExtractOutcome:
    """帧内元素取值结果。"""

    ok: bool = False
    value: str = ""
    tag: str = ""
    error: str = ""


def backend_label(page: Any) -> str:
    """尽力识别后端名称（playwright / nodriver / unknown），仅用于 trace 能力矩阵。"""
    try:
        name = f"{type(page).__module__}.{type(page).__name__}".lower()
    except Exception:  # noqa: BLE001 - 类型信息不可用时按 unknown 处理
        return "unknown"
    if "nodriver" in name:
        return "nodriver"
    if "playwright" in name:
        return "playwright"
    return "unknown"


async def iframe_offset(
    page: DriverPage,
    frame_label: str,
    *,
    index: int = -1,
) -> tuple[float, float] | None:
    """计算目标 iframe 内容视口在主文档视口里的偏移。

    - 同源帧：在主文档 JS 里递归 iframe.contentDocument 下钻，累加每层
      getBoundingClientRect()（最多 3 层）；
    - 跨域帧：读不到 contentWindow.location，改用 iframe 的 src 绝对化后匹配；
    - 都匹配不到返回 None，由调用方降级为帧内 JS 点击/聚焦（trace untrusted）。
    """
    try:
        payload = await page.main_frame.evaluate(
            _IFRAME_OFFSET_JS,
            {"urlContains": frame_label or "", "index": int(index)},
        )
    except Exception:  # noqa: BLE001 - 偏移探测失败按未知处理，交给降级路径
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        return None
    try:
        return (float(payload.get("x", 0.0)), float(payload.get("y", 0.0)))
    except (TypeError, ValueError):
        return None


async def focus_match(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
) -> bool:
    """在目标帧内把焦点放到命中元素（或最近的可聚焦祖先），返回是否聚焦成功。

    跨域帧拿不到主文档偏移、无法用真实鼠标聚焦时使用；后续 type_text 仍走真实
    键盘事件（焦点是文档级的，键盘事件会进入当前聚焦元素）。
    """
    target_frame = _frame_of(page, frame)
    payload = await target_frame.evaluate(
        _FOCUS_JS,
        {
            "x": match.x + match.width / 2,
            "y": match.y + match.height / 2,
            "tag": match.tag,
            "text": match.text,
        },
    )
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("ok")) and bool(payload.get("focused"))


async def extract_value(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
    attr: str = "text",
    limit: int = 500,
) -> ExtractOutcome:
    """读取命中元素的 text/value/href/src/html（只读，不点击）。"""
    target_frame = _frame_of(page, frame)
    payload = await target_frame.evaluate(
        _EXTRACT_JS,
        {
            "x": match.x + match.width / 2,
            "y": match.y + match.height / 2,
            "tag": match.tag,
            "text": match.text,
            "attr": attr,
            "limit": max(1, int(limit)),
        },
    )
    if not isinstance(payload, dict):
        return ExtractOutcome(ok=False, error="bad-payload")
    return ExtractOutcome(
        ok=_as_bool(payload.get("ok"), False),
        value=_as_str(payload.get("value"), ""),
        tag=_as_str(payload.get("tag"), ""),
        error=_as_str(payload.get("error"), ""),
    )


async def hover_js(
    page: DriverPage,
    match: LocatorMatch,
    *,
    frame: DriverFrame | None = None,
) -> bool:
    """帧内派发 mouseover/mouseenter/mousemove（无偏移时的 hover 降级）。"""
    target_frame = _frame_of(page, frame)
    payload = await target_frame.evaluate(
        _HOVER_JS,
        {
            "x": match.x + match.width / 2,
            "y": match.y + match.height / 2,
            "tag": match.tag,
            "text": match.text,
        },
    )
    return isinstance(payload, dict) and bool(payload.get("ok"))
