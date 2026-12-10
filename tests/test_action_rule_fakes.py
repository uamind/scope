"""Action Rules v2 测试用的浏览器驱动双桩（driver doubles）。

本模块只服务测试，不承载任何业务逻辑：

- MiniElement / MiniDocument：用最简单的元素表模拟「一个文档」，
  evaluate 按脚本形态分派（locate / 命中测试 / force 点击 / select /
  iframe 偏移 / 标题 / 正文 / 静默采样），不做真实 DOM 解析之外的推理；
- parse_html：把 http.server 提供的静态页解析成元素表（id/class/文本/
  data-onclick 效果），让 e2e 用例「页面驱动」而不是「测试驱动」；
- FakePage / FakeFrame：实现 DriverPage / DriverFrame 契约里 Action Rules
  用到的成员（鼠标、键盘、滚轮、等待、导航、截图、帧列表）。

设计约束：零真实网络（http.server 只在 127.0.0.1 上跑）、零真浏览器。
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import pytest

from libs.browser_driver.errors import DriverError

# --------------------------------------------------------------------------- #
# 元素与文档
# --------------------------------------------------------------------------- #

#: 解析 HTML 时忽略的结构性标签（不生成元素）。
_SKIP_TAGS = frozenset(
    {"html", "head", "body", "script", "style", "title", "meta", "link"}
)
#: 空元素（没有结束标签）。
_VOID_TAGS = frozenset({"input", "img", "br", "hr", "meta", "link", "source"})


@dataclass
class MiniElement:
    """元素表里的一项：足够 locator / 命中测试 / 取值使用。"""

    tag: str
    id: str = ""
    classes: tuple[str, ...] = ()
    attrs: dict[str, str] = field(default_factory=dict)
    text: str = ""
    value: str = ""
    visible: bool = True
    removed: bool = False
    x: float = 0.0
    y: float = 0.0
    width: float = 120.0
    height: float = 30.0
    effect: str = ""
    options: tuple[tuple[str, str], ...] = ()
    clicked: int = 0

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)

    def matches(self, selector: str) -> bool:
        """单个复合选择器匹配：tag / #id / .class / [attr=value] / [attr]。"""
        text = selector.strip()
        if not text or text == "*":
            return not text or text == "*"
        remainder = text
        tag_match = re.match(r"^[A-Za-z][\w-]*", remainder)
        if tag_match:
            if tag_match.group(0).lower() != self.tag:
                return False
            remainder = remainder[tag_match.end() :]
        while remainder:
            if remainder.startswith("#"):
                ident = re.match(r"#([\w-]+)", remainder)
                if not ident or ident.group(1) != self.id:
                    return False
                remainder = remainder[ident.end() :]
            elif remainder.startswith("."):
                cls = re.match(r"\.([\w-]+)", remainder)
                if not cls or cls.group(1) not in self.classes:
                    return False
                remainder = remainder[cls.end() :]
            elif remainder.startswith("["):
                attr = re.match(r"\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]", remainder)
                if not attr:
                    return False
                name, expected = attr.group(1), attr.group(2)
                actual = self.attrs.get(name, "")
                if name == "id":
                    actual = self.id
                elif name == "class":
                    actual = " ".join(self.classes)
                if expected is None:
                    if name not in self.attrs and name not in {"id", "class"}:
                        return False
                elif actual != expected:
                    return False
                remainder = remainder[attr.end() :]
            else:
                return False
        return True


class MiniDocument:
    """一个文档：元素表 + 标题 + 正文 + URL，evaluate 覆盖契约脚本。"""

    def __init__(
        self,
        *,
        url: str = "",
        title: str = "",
        elements: list[MiniElement] | None = None,
        text: str = "",
        html: str = "",
    ) -> None:
        self.url = url
        self.title = title
        self.elements: list[MiniElement] = list(elements or [])
        self.text = text
        self.html = html
        self.active: MiniElement | None = None
        self.evaluated_scripts: list[str] = []

    # -- 元素操作 ---------------------------------------------------------- #

    def add(
        self,
        tag: str,
        *,
        id: str = "",
        classes: tuple[str, ...] = (),
        text: str = "",
        value: str = "",
        effect: str = "",
        visible: bool = True,
        attrs: dict[str, str] | None = None,
        width: float = 120.0,
        height: float = 30.0,
    ) -> MiniElement:
        index = len(self.elements)
        element = MiniElement(
            tag=tag,
            id=id,
            classes=classes,
            attrs=dict(attrs or {}),
            text=text,
            value=value,
            visible=visible,
            x=10.0,
            y=20.0 + index * 40.0,
            width=width,
            height=height,
            effect=effect,
        )
        self.elements.append(element)
        return element

    def find_by_id(self, ident: str) -> MiniElement | None:
        for element in self.elements:
            if element.id == ident and not element.removed:
                return element
        return None

    def select(self, selector: str) -> list[MiniElement]:
        """逗号分隔的候选集合（role 映射就是多候选 CSS）。"""
        result: list[MiniElement] = []
        for part in selector.split(","):
            part = part.strip()
            if not part:
                continue
            for element in self.elements:
                if element.removed:
                    continue
                if element.matches(part) and element not in result:
                    result.append(element)
        return result

    def visible_text(self) -> str:
        """主文档正文：页面级 text + 所有可见元素文本（断言用）。"""
        parts = [self.text] if self.text else []
        for element in self.elements:
            if element.visible and not element.removed and element.text:
                parts.append(element.text)
        return "\n".join(parts)

    def element_at(self, x: float, y: float) -> MiniElement | None:
        """坐标命中的最上层可见元素（后加入的在上层）。"""
        hit: MiniElement | None = None
        for element in self.elements:
            if element.removed or not element.visible:
                continue
            if (
                element.x <= x <= element.x + element.width
                and element.y <= y <= element.y + element.height
            ):
                hit = element
        return hit

    def apply_effect(self, element: MiniElement) -> None:
        """执行 data-onclick 效果：text= / url= / remove= / value=（分号分隔）。"""
        element.clicked += 1
        for item in element.effect.split(";"):
            item = item.strip()
            if not item or "=" not in item:
                continue
            name, _, value = item.partition("=")
            name = name.strip()
            if name == "text":
                self.text = value
            elif name == "url":
                self.url = urljoin(self.url, value)
            elif name == "remove":
                target = self.find_by_id(value.lstrip("#"))
                if target is not None:
                    target.removed = True
                    target.visible = False
            elif name == "value":
                element.value = value

    # -- 脚本分派 ---------------------------------------------------------- #

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        """契约入口：同步实现包一层协程，保持脚本分派的单点。"""
        return self.dispatch(script, arg)

    def dispatch(self, script: str, arg: Any = None) -> Any:
        """按脚本形态分派；未知脚本一律断言失败（避免测试静默通过）。"""
        self.evaluated_scripts.append(script)
        payload = arg if isinstance(arg, dict) else {}
        if "XMLSerializer" in script:
            return self.html or f"<html><body>{self.visible_text()}</body></html>"
        if "input,button,a,textarea,select" in script:
            return [
                self._selector_payload(element)
                for element in self.elements
                if element.visible and not element.removed
            ][:50]
        if "script[src]" in script:
            return []
        if "document.querySelectorAll(arg.selector).length" in script:
            return len(self.select(str(payload.get("selector") or "")))
        if "arg.element_locator" in script:
            return 0
        if "matchedBy: arg.kind" in script:
            return self._locate(payload)
        if "select.selectedIndex" in script:
            return self._select_option(payload)
        if "'no-element'" in script:
            return self._hit_test(payload)
        if "js-click" in script:
            return self._force_click(payload)
        if "querySelectorAll('iframe, frame')" in script:
            return self._iframe_offset(payload)
        if "document.activeElement" in script:
            return self._focus(payload)
        if "arg.attr === 'value'" in script:
            return self._extract(payload)
        if "'mouseover'" in script:
            return self._hover(payload)
        if "document.readyState" in script:
            return "url|complete|1|1|0"
        if "document.title" in script:
            return self.title
        if "document.body.innerText" in script:
            return self.visible_text()
        raise AssertionError(f"未识别的脚本：{script[:60]!r}")

    # -- 脚本实现 ---------------------------------------------------------- #

    def _selector_payload(self, element: MiniElement) -> dict[str, Any]:
        """录制脚本（_VISIBLE_SELECTORS_JS）的行结构。"""
        if element.id:
            css = f"#{element.id}"
        elif element.classes:
            css = element.tag + "".join(f".{name}" for name in element.classes)
        else:
            index = self.elements.index(element) + 1
            css = f"{element.tag}:nth-of-type({index})"
        return {
            "tag": element.tag,
            "role": element.attrs.get("role", ""),
            "testid": element.attrs.get("data-testid", ""),
            "id": element.id,
            "classes": " ".join(element.classes),
            "name": element.attrs.get("name", ""),
            "type": element.attrs.get("type", ""),
            "placeholder": element.attrs.get("placeholder", ""),
            "aria_label": element.attrs.get("aria-label", ""),
            "title": element.attrs.get("title", ""),
            "text": element.text,
            "css_selector": css,
            "structural": f"{element.tag}:nth-of-type({self.elements.index(element) + 1})",
            "visible": element.visible,
        }

    def _locate(self, arg: dict[str, Any]) -> dict[str, Any]:
        kind = arg.get("kind", "")
        limit = int(arg.get("limit") or 10)
        require_visible = bool(arg.get("requireVisible", True))
        candidates: list[MiniElement] = []
        if kind in {"css", "id", "role"}:
            candidates = self.select(str(arg.get("selector") or ""))
        elif kind in {"text", "text_contains"}:
            needle = str(arg.get("value") or "")
            for element in self.elements:
                if element.removed or not element.text:
                    continue
                if kind == "text" and element.text == needle or kind == "text_contains" and needle in element.text:
                    candidates.append(element)
        if arg.get("nameFilter"):
            name = str(arg.get("name") or "")
            exact = bool(arg.get("nameExact", True))
            candidates = [
                item
                for item in candidates
                if (item.text == name if exact else name in item.text)
            ]
        picked: list[MiniElement] = []
        for element in candidates:
            if require_visible and not element.visible:
                continue
            picked.append(element)
        total = len(picked)
        scroll_index = int(arg.get("scrollIndex", -1))
        scrolled = False
        if arg.get("scroll") and 0 <= scroll_index < len(picked):
            picked[scroll_index].y = 200.0
            scrolled = True
        matches = []
        for index, element in enumerate(picked[:limit]):
            cx, cy = element.center
            matches.append(
                {
                    "index": index,
                    "x": element.x,
                    "y": element.y,
                    "w": element.width,
                    "h": element.height,
                    "text": element.text[:80],
                    "tag": element.tag,
                    "matchedBy": kind,
                    "visible": element.visible,
                    "inViewport": 0 <= cx <= 1280 and 0 <= cy <= 800,
                }
            )
        return {"total": total, "scrolled": scrolled, "matches": matches}

    def _hit_test(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        if element is None:
            return {"hit": False, "tag": "", "text": "", "reason": "no-element"}
        expected = str(arg.get("tag") or "").lower()
        hit = not expected or element.tag == expected
        return {
            "hit": hit,
            "tag": element.tag,
            "text": element.text,
            "reason": "exact" if hit else "covered",
        }

    def _force_click(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        expected = str(arg.get("tag") or "").lower()
        if element is None or (expected and element.tag != expected):
            return {"clicked": False, "tag": "", "text": "", "reason": "no-candidate"}
        self.apply_effect(element)
        return {
            "clicked": True,
            "tag": element.tag,
            "text": element.text,
            "reason": "js-click",
        }

    def _select_option(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        if element is None:
            return {"ok": False, "error": "no-element"}
        if element.tag != "select":
            return {"ok": False, "error": "not-select"}
        options = list(element.options)
        mode = arg.get("mode")
        index = -1
        if mode == "index":
            index = int(arg.get("optionIndex", -1))
        elif mode == "value":
            for position, (value, _text) in enumerate(options):
                if value == str(arg.get("optionValue")):
                    index = position
                    break
        else:
            for position, (_value, text) in enumerate(options):
                if text == str(arg.get("optionLabel")):
                    index = position
                    break
        if index < 0 or index >= len(options):
            return {"ok": False, "error": "option-not-found", "options": len(options)}
        element.value = options[index][0]
        return {
            "ok": True,
            "value": options[index][0],
            "text": options[index][1],
            "index": index,
            "options": len(options),
        }

    def _focus(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        if element is None:
            return {"ok": False, "error": "element-not-found"}
        self.active = element
        return {"ok": True, "tag": element.tag, "focused": True}

    def _extract(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        if element is None:
            return {"ok": False, "error": "element-not-found"}
        attr = arg.get("attr", "text")
        if attr == "value":
            value = element.value
        elif attr in {"href", "src"}:
            value = element.attrs.get(attr, "")
        elif attr == "html":
            value = f"<{element.tag}>{element.text}</{element.tag}>"
        else:
            value = element.text
        limit = int(arg.get("limit") or 500)
        return {"ok": True, "value": value[:limit], "tag": element.tag}

    def _hover(self, arg: dict[str, Any]) -> dict[str, Any]:
        element = self.element_at(float(arg.get("x", 0)), float(arg.get("y", 0)))
        if element is None:
            return {"ok": False, "error": "element-not-found"}
        return {"ok": True, "tag": element.tag}

    def _iframe_offset(self, arg: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False}


class FakeFrame(MiniDocument):
    """子帧：独立文档 + 自己的 URL；跨域帧 evaluate 抛 DriverError。"""

    def __init__(
        self,
        *,
        url: str = "",
        title: str = "",
        elements: list[MiniElement] | None = None,
        text: str = "",
        cross_origin: bool = False,
        evaluate_raises: bool = False,
        offset: tuple[float, float] = (0.0, 0.0),
        size: tuple[float, float] = (400.0, 300.0),
        name: str = "",
    ) -> None:
        super().__init__(url=url, title=title, elements=elements, text=text)
        self.name = name
        #: 与主文档跨源（iframe 偏移不可用，但 Playwright 仍可在帧内求值）
        self.cross_origin = cross_origin
        #: nodriver 式 OOPIF：帧内 evaluate 直接抛 DriverError
        self.evaluate_raises = evaluate_raises
        self.offset = offset
        self.size = size
        self.clicks: list[tuple[float, float]] = []

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if self.evaluate_raises:
            raise DriverError(
                "evaluate",
                f"跨域帧不可求值：{self.url}",
                backend="fake",
            )
        return super().dispatch(script, arg)

    def click_local(self, x: float, y: float) -> MiniElement | None:
        element = self.element_at(x, y)
        if element is not None:
            self.clicks.append((x, y))
            self.apply_effect(element)
        return element


class FakePage(MiniDocument):
    """DriverPage 桩：主文档 + 子帧 + 真实的鼠标/键盘/等待记录。"""

    def __init__(
        self,
        *,
        url: str = "https://fixture.local/index.html",
        title: str = "",
        elements: list[MiniElement] | None = None,
        text: str = "",
    ) -> None:
        super().__init__(url=url, title=title, elements=elements, text=text)
        self.subframes: list[FakeFrame] = []
        self.mouse_moves: list[tuple[float, float]] = []
        self.clicks: list[dict[str, Any]] = []
        self.typed: list[str] = []
        self.keys: list[str] = []
        self.wheels: list[tuple[float, float]] = []
        self.waits: list[int] = []
        self.navigations: list[dict[str, Any]] = []
        self.screenshots: list[str] = []
        self.locate_misses = 0
        self.clock: Any = None

    # -- 帧 ---------------------------------------------------------------- #

    @property
    def main_frame(self) -> FakePage:
        return self

    def frames(self) -> list[Any]:
        return [self, *self.subframes]

    def add_frame(self, frame: FakeFrame) -> FakeFrame:
        self.subframes.append(frame)
        return frame

    def _iframe_offset(self, arg: dict[str, Any]) -> dict[str, Any]:
        needle = str(arg.get("urlContains") or "").lower()
        index = int(arg.get("index", -1))
        for position, frame in enumerate(self.subframes):
            matched = bool(needle) and needle in frame.url.lower()
            if not matched and index >= 0 and index == position:
                matched = True
            if not matched:
                continue
            if frame.cross_origin:
                return {"ok": False}
            return {
                "ok": True,
                "x": frame.offset[0],
                "y": frame.offset[1],
                "w": frame.size[0],
                "h": frame.size[1],
                "url": frame.url,
                "src": frame.url,
            }
        return {"ok": False}

    # -- 页面动作 ---------------------------------------------------------- #

    async def navigate(
        self, url: str, wait_until: str = "domcontentloaded", timeout_ms: int | None = None
    ) -> None:
        self.url = url
        self.navigations.append({"url": url, "wait_until": wait_until})

    async def mouse_move(self, x: float, y: float, steps: int = 1) -> None:
        self.mouse_moves.append((x, y))

    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: int = 0,
    ) -> None:
        self.clicks.append(
            {"x": x, "y": y, "button": button, "click_count": click_count}
        )
        for frame in self.subframes:
            left, top = frame.offset
            if left <= x <= left + frame.size[0] and top <= y <= top + frame.size[1]:
                frame.click_local(x - left, y - top)
                return
        element = self.element_at(x, y)
        if element is not None:
            # 真实点击会聚焦输入框：后续 type_text 落到这个元素上
            self.active = element
            self.apply_effect(element)

    async def press(self, key: str) -> None:
        self.keys.append(key)
        if key in {"Meta+A", "Control+A"} and self.active is not None:
            self.active.value = ""

    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        self.typed.append(text)
        if self.active is not None:
            self.active.value += text

    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        self.wheels.append((dx, dy))

    async def wait(self, ms: int) -> None:
        self.waits.append(ms)
        if self.clock is not None:
            self.clock.advance(ms)

    async def screenshot(
        self, path: str | None = None, **_kwargs: Any
    ) -> bytes:
        self.screenshots.append(str(path))
        if path:
            Path(path).write_bytes(b"\x89PNG\r\n\x1a\n")
        return b""

    def _locate(self, arg: dict[str, Any]) -> dict[str, Any]:
        if self.locate_misses > 0:
            self.locate_misses -= 1
            return {"total": 0, "scrolled": False, "matches": []}
        return super()._locate(arg)


class FakeClock:
    """可注入时钟：millis 单调递增，测试用 advance 精确控制预算。"""

    def __init__(self, start: float = 0.0) -> None:
        self._value = float(start)

    def __call__(self) -> float:
        return self._value

    def advance(self, ms: int) -> None:
        self._value += max(0, ms) / 1000.0


class CancelEvent:
    """取消事件桩：is_set() 返回设定值。"""

    def __init__(self, cancelled: bool = False) -> None:
        self.cancelled = cancelled

    def is_set(self) -> bool:
        return self.cancelled


# --------------------------------------------------------------------------- #
# HTML → 元素表
# --------------------------------------------------------------------------- #


class _ElementParser(HTMLParser):
    """把静态页解析成元素表（只覆盖 fixture 用到的结构）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[MiniElement] = []
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.iframes: list[dict[str, str]] = []
        self._stack: list[MiniElement] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {name: (value or "") for name, value in attrs}
        if tag == "title":
            self._in_title = True
            return
        if tag == "iframe":
            self.iframes.append(data)
        if tag in _SKIP_TAGS:
            return
        element = _element_from_attrs(tag, data, len(self.elements))
        self.elements.append(element)
        if tag not in _VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "iframe":
            self.iframes.append({name: (value or "") for name, value in attrs})
        if tag in _SKIP_TAGS or tag in _VOID_TAGS:
            self.handle_starttag(tag, attrs)
            return
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            return
        if tag in _VOID_TAGS or tag in _SKIP_TAGS:
            return
        while self._stack:
            element = self._stack.pop()
            if element.tag == tag:
                break

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title_parts.append(text)
            return
        self.text_parts.append(text)
        if self._stack:
            current = self._stack[-1]
            current.text = f"{current.text} {text}".strip()


def _element_from_attrs(tag: str, data: dict[str, str], index: int) -> MiniElement:
    """由标签属性构造元素：布局、可见性、onclick 效果都来自 fixture。"""
    classes = tuple(part for part in data.get("class", "").split() if part)
    style = data.get("style", "").replace(" ", "").lower()
    visible = "display:none" not in style and "visibility:hidden" not in style
    if data.get("data-visible") == "0":
        visible = False
    width = float(data.get("data-w", "120") or 120)
    height = float(data.get("data-h", "30") or 30)
    x = float(data.get("data-x", "10") or 10)
    y = float(data.get("data-y", str(20 + index * 40)) or (20 + index * 40))
    options: tuple[tuple[str, str], ...] = ()
    raw_options = data.get("data-options", "")
    if raw_options:
        parsed = []
        for item in raw_options.split(","):
            value, _, label = item.partition("=")
            parsed.append((value.strip(), (label or value).strip()))
        options = tuple(parsed)
    element = MiniElement(
        tag=tag,
        id=data.get("id", ""),
        classes=classes,
        attrs=data,
        text=data.get("data-text", ""),
        value=data.get("value", ""),
        visible=visible,
        x=x,
        y=y,
        width=width,
        height=height,
        effect=data.get("data-onclick", ""),
        options=options,
    )
    return element


def parse_html(html: str) -> tuple[list[MiniElement], str, list[dict[str, str]]]:
    """解析静态页：返回 (元素表, 标题, iframe 属性表)。"""
    parser = _ElementParser()
    parser.feed(html)
    parser.close()
    title = " ".join(parser.title_parts).strip()
    text = " ".join(parser.text_parts).strip()
    for element in parser.elements:
        if not element.text and element.tag not in {"input", "select", "iframe"}:
            element.text = text[:0]
    return parser.elements, title, parser.iframes


def build_page(
    html: str,
    *,
    url: str,
    title: str = "",
    frame_loader: Any = None,
) -> FakePage:
    """由静态页 HTML 构造 FakePage；frame_loader(url) 返回 (html, url, cross)。"""
    elements, parsed_title, iframes = parse_html(html)
    page = FakePage(url=url, title=title or parsed_title, elements=elements)
    body_text = " ".join(item.text for item in elements if item.text)
    page.text = body_text
    if frame_loader is not None:
        for attrs in iframes:
            src = attrs.get("src", "")
            if not src:
                continue
            frame_html, frame_url, cross = frame_loader(urljoin(url, src))
            frame_elements, frame_title, _nested = parse_html(frame_html)
            frame = FakeFrame(
                url=frame_url,
                title=frame_title,
                elements=frame_elements,
                text=" ".join(item.text for item in frame_elements if item.text),
                cross_origin=cross,
                offset=(
                    float(attrs.get("data-offset-x", "300") or 300),
                    float(attrs.get("data-offset-y", "120") or 120),
                ),
                size=(
                    float(attrs.get("data-w", "400") or 400),
                    float(attrs.get("data-h", "300") or 300),
                ),
            )
            page.add_frame(frame)
    return page


def same_origin(first: str, second: str) -> bool:
    """两个 URL 是否同源（http 默认端口归一）。"""
    left, right = urlsplit(first), urlsplit(second)
    return (left.scheme, left.hostname, left.port) == (
        right.scheme,
        right.hostname,
        right.port,
    )

# --------------------------------------------------------------------------- #
# 双桩自检：保证 harness 本身不漂移（这些用例同时让本文件不是「零测试模块」）
# --------------------------------------------------------------------------- #


def test_parse_html_extracts_elements_and_effects() -> None:
    elements, title, iframes = parse_html(
        '<html><head><title>标题</title></head><body>'
        '<button id="go" data-onclick="text=完成">提交</button>'
        '<iframe src="/inner.html"></iframe></body></html>'
    )

    assert title == "标题"
    assert [item.tag for item in elements] == ["button", "iframe"]
    assert elements[0].id == "go"
    assert elements[0].effect == "text=完成"
    assert iframes[0]["src"] == "/inner.html"


def test_fake_page_click_applies_effect_and_focuses() -> None:
    page = FakePage(url="https://fake.local/")
    page.add("button", id="go", text="提交", effect="text=已提交")
    page.add("input", id="field")

    asyncio.run(page.mouse_click(70.0, 35.0))

    assert page.text == "已提交"
    assert page.clicks == [
        {"x": 70.0, "y": 35.0, "button": "left", "click_count": 1}
    ]
    assert page.active is page.find_by_id("go")


def test_fake_page_click_inside_frame_delegates_to_frame() -> None:
    page = FakePage(url="https://fake.local/host.html")
    frame = page.add_frame(
        FakeFrame(url="https://fake.local/inner.html", offset=(300.0, 120.0))
    )
    frame.add("button", id="inner", text="帧内")

    asyncio.run(page.mouse_click(370.0, 155.0))

    assert page.clicks  # 页面层仍记录真实鼠标点击
    assert frame.clicks == [(70.0, 35.0)]
    assert [item.id for item in frame.elements if item.clicked] == ["inner"]


def test_fake_frame_cross_origin_modes() -> None:
    blocking = FakeFrame(url="https://other.local/f.html", evaluate_raises=True)
    readable = FakeFrame(url="https://other.local/f.html", cross_origin=True)

    with pytest.raises(DriverError):
        asyncio.run(blocking.evaluate("() => document.title"))
    # 跨域但 Playwright 式可求值：定位/帧内 JS 仍可用，只有偏移拿不到
    assert asyncio.run(readable.evaluate("() => document.title")) == ""


def test_same_origin_helper() -> None:
    assert same_origin("http://127.0.0.1:8000/a", "http://127.0.0.1:8000/b") is True
    assert same_origin("http://127.0.0.1:8000/a", "http://127.0.0.1:8001/b") is False
