"""Action Rules v2 的 locator 文法解析与帧内元素定位（计划书 5.2 节）。

本模块是 DSL 里 target/locator 的唯一实现层，职责三件：

1. 解析 locator 文法（css= / text= / text*= / role=... / xpath= / id= / 裸 CSS），
   非法写法返回带错误码的 spec 而不是抛异常，静态校验器（T2）与引擎（T4）共用；
2. 生成一段在目标帧内执行的定位脚本（LOCATE_JS）：querySelectorAll 遍历 + open
   shadow root 递归 + 可见性过滤 + 文本归一化 + 可访问名匹配 + bbox/中心点；
3. 按 target 对象轮询定位：fallbacks 依次降级、frame（url_contains/index）选帧、
   nth 取第几个、require_visible 过滤、scroll_into_view 滚动后重测、超时轮询。

用法（异步）：

    spec = parse_locator("role=button[name='满']")
    assert spec.is_valid
    result = await locate_target(page, target, timeout_ms=8000)
    if result.ok and result.match is not None:
        x, y = result.match.center   # 帧内视口坐标；iframe 偏移由 runtime 负责

依赖约束（计划书 3.4 铁律）：只 import DriverPage / DriverFrame 契约与驱动统一
错误类型，不 import playwright、nodriver 或任何后端模块；纯 Python 单测可直接
import 本模块。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Final
from urllib.parse import urlsplit

from libs.action_rule_models import ActionFrame, ActionTarget, as_bool, as_int, as_str
from libs.browser_driver.contract import DriverFrame, DriverPage
from libs.browser_driver.errors import DriverError

__all__ = [
    "DEFAULT_POLL_INTERVAL_MS",
    "ERROR_CODE_LOCATOR",
    "FRAME_NOT_FOUND",
    "KIND_CSS",
    "KIND_ID",
    "KIND_ROLE",
    "KIND_TEXT",
    "KIND_TEXT_CONTAINS",
    "KIND_XPATH",
    "LOCATE_ERROR",
    "LOCATE_JS",
    "LOCATOR_INVALID",
    "LOCATOR_KINDS",
    "LOCATOR_NOT_FOUND",
    "MATCH_LIMIT",
    "ROLE_NAMES",
    "ROLE_SELECTORS",
    "WARNING_CODE_ROLE_NAME",
    "LocateResult",
    "LocatorMatch",
    "LocatorSpec",
    "build_locate_arg",
    "locate_target",
    "parse_locator",
    "resolve_frame",
    "target_label",
]

# --------------------------------------------------------------------------- #
# locator 种类
# --------------------------------------------------------------------------- #

KIND_CSS: Final = "css"
KIND_TEXT: Final = "text"
KIND_TEXT_CONTAINS: Final = "text_contains"
KIND_ROLE: Final = "role"
KIND_XPATH: Final = "xpath"
KIND_ID: Final = "id"
KIND_INVALID: Final = "invalid"

LOCATOR_KINDS: Final[frozenset[str]] = frozenset(
    {KIND_CSS, KIND_TEXT, KIND_TEXT_CONTAINS, KIND_ROLE, KIND_XPATH, KIND_ID}
)

#: 角色到 CSS 候选集合的映射（计划书 4.5 节的 11 个角色，不依赖框架 class）。
ROLE_SELECTORS: Final[dict[str, str]] = {
    "button": (
        'button, [role="button"], input[type="button"], '
        'input[type="submit"], input[type="reset"]'
    ),
    "link": 'a[href], [role="link"]',
    "textbox": (
        "input:not([type]), input[type=\"text\"], input[type=\"search\"], "
        "input[type=\"email\"], input[type=\"tel\"], input[type=\"url\"], "
        "input[type=\"password\"], input[type=\"number\"], textarea, "
        '[contenteditable=""], [contenteditable="true"], [role="textbox"]'
    ),
    "checkbox": 'input[type="checkbox"], [role="checkbox"]',
    "radio": 'input[type="radio"], [role="radio"]',
    "combobox": 'select, [role="combobox"], input[list]',
    "option": 'option, [role="option"]',
    "tab": '[role="tab"]',
    "menuitem": '[role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"]',
    "heading": "h1, h2, h3, h4, h5, h6, [role=\"heading\"]",
    "img": 'img, [role="img"], svg',
}
ROLE_NAMES: Final[frozenset[str]] = frozenset(ROLE_SELECTORS)

# --------------------------------------------------------------------------- #
# 错误码与告警码
# --------------------------------------------------------------------------- #

#: locator 文法错误的稳定码，与 skill references/rule-schema.md 第 9 节对齐（T2 复用）。
ERROR_CODE_LOCATOR: Final = "E006"
#: role 未限定 name 的告警码（校验器 W011）。
WARNING_CODE_ROLE_NAME: Final = "W011"

#: target 本身没有可用的 locator（locator 与 fallbacks 都为空）。
LOCATOR_INVALID: Final = "locator_invalid"
#: 轮询超时仍未命中（含 nth 越界）。
LOCATOR_NOT_FOUND: Final = "locator_not_found"
#: frame 选帧失败（url_contains 无匹配或 index 越界）。
FRAME_NOT_FOUND: Final = "frame_not_found"
#: 跨域帧在 nodriver 下不可求值（计划书 4.6 节降级）。
CROSS_ORIGIN_FRAME: Final = "cross_origin_frame"
#: 定位脚本执行失败（驱动异常、页面已关闭等）。
LOCATE_ERROR: Final = "locate_error"

#: 轮询间隔（计划书 5.2 节：每 100 ms 重试一次）。
DEFAULT_POLL_INTERVAL_MS: Final = 100
#: 单次查询最多带回的候选元素个数（nth 上限 50，见 action_rule_models.NTH_RANGE）。
MATCH_LIMIT: Final = 50
#: trace 里 match.text 的最大长度。
MAX_MATCH_TEXT: Final = 80

#: 禁止出现的非标准 CSS 片段（与校验器 E006 的判定一致）。
BANNED_CSS_TOKENS: Final[tuple[str, ...]] = (
    ":has-text(",
    ":visible",
    ":contains(",
    ">>",
    "javascript:",
)
#: 绝对 XPath（以单个 / 开头且紧跟标签名）禁止；// 相对路径允许。
ABSOLUTE_XPATH_RE: Final = re.compile(r"^\s*/[a-zA-Z]")
#: role 文法：role=<角色>[name='<文本>'] 或 role=<角色>[name*='<文本>']。
ROLE_RE: Final = re.compile(r'^role=([a-z]+)(?:\[name(\*)?=(["\'])(.*?)\3\])?$')


# --------------------------------------------------------------------------- #
# 解析工具
# --------------------------------------------------------------------------- #


def _as_float(value: Any, default: float = 0.0) -> float:
    """把 JSON 数值收敛为 float；bool / 非数字 / 容器返回 default。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _invalid_spec(raw: str, message: str) -> LocatorSpec:
    """构造一个携带 E006 的非法 spec。"""
    return LocatorSpec(
        kind=KIND_INVALID,
        raw=raw,
        error=message,
        error_code=ERROR_CODE_LOCATOR,
    )


def _escape_attribute(value: str) -> str:
    """转义 CSS 属性选择器里的双引号与反斜杠。"""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'[id="{escaped}"]'


@dataclass(frozen=True)
class LocatorSpec:
    """解析后的单个 locator。

    非法写法不会抛异常，而是返回 kind="invalid" 且带 error/error_code 的 spec：
    校验器据此报 E006，引擎据此把步骤判为 locator_invalid 并按 on_error 处理。
    """

    kind: str = KIND_INVALID
    value: str = ""
    name: str = ""
    name_exact: bool = True
    raw: str = ""
    error: str = ""
    error_code: str = ""
    warning: str = ""
    warning_code: str = ""

    @property
    def is_valid(self) -> bool:
        """文法是否有效（不含 E006 级错误）。"""
        return self.kind in LOCATOR_KINDS and not self.error

    @property
    def role_needs_name(self) -> bool:
        """role 是否缺 name（校验器 W011：可能命中多个元素）。"""
        return self.kind == KIND_ROLE and not self.name.strip()

    @property
    def selector(self) -> str:
        """可直接 querySelectorAll 的 CSS 选择器；text/xpath 返回空串。"""
        if self.kind == KIND_CSS:
            return self.value
        if self.kind == KIND_ID:
            return _escape_attribute(self.value)
        if self.kind == KIND_ROLE:
            return ROLE_SELECTORS.get(self.value, "")
        return ""

    @property
    def display(self) -> str:
        """trace / 日志用的原始写法。"""
        return self.raw or self.kind

    def as_dict(self) -> dict[str, Any]:
        """导出为可序列化 dict（CLI explain / trace 用）。"""
        return {
            "kind": self.kind,
            "value": self.value,
            "name": self.name,
            "name_exact": self.name_exact,
            "raw": self.raw,
            "error": self.error,
            "error_code": self.error_code,
            "warning": self.warning,
            "warning_code": self.warning_code,
        }


def _parse_role(raw: str, text: str) -> LocatorSpec:
    """解析 role=<角色>[name='...']；文法或角色非法时返回 invalid spec。"""
    matched = ROLE_RE.match(text)
    if matched is None:
        return _invalid_spec(raw, "role 文法错误；示例 role=button[name='登录']")
    role = matched.group(1)
    if role not in ROLE_NAMES:
        allowed = ", ".join(sorted(ROLE_NAMES))
        return _invalid_spec(raw, f"未支持的角色 {role!r}；可用：{allowed}")
    name = (matched.group(4) or "").strip()
    name_exact = matched.group(2) != "*"
    spec = LocatorSpec(
        kind=KIND_ROLE,
        value=role,
        name=name,
        name_exact=name_exact,
        raw=text,
    )
    if not name:
        return LocatorSpec(
            kind=spec.kind,
            value=spec.value,
            name=spec.name,
            name_exact=spec.name_exact,
            raw=spec.raw,
            warning="role 未限定 name，可能命中多个元素",
            warning_code=WARNING_CODE_ROLE_NAME,
        )
    return spec


def _parse_css(raw: str, selector: str) -> LocatorSpec:
    """校验并构造 CSS spec（含禁止片段与 // 前缀检查）。"""
    body = selector.strip()
    if not body:
        return _invalid_spec(raw, "CSS 选择器为空")
    for token in BANNED_CSS_TOKENS:
        if token in body:
            return _invalid_spec(
                raw,
                f"含非标准 CSS 片段 {token!r}；改用 text= / role= 或标准 CSS",
            )
    if body.startswith("//"):
        return _invalid_spec(raw, "以 // 开头但不是 xpath=；XPath 请显式写 xpath=")
    return LocatorSpec(kind=KIND_CSS, value=body, raw=raw)


def parse_locator(raw: Any) -> LocatorSpec:
    """解析 locator 字符串，绝不抛异常。

    支持的写法（没有前缀按 CSS 处理）：

    ======================  =============================================
    写法                    语义
    ======================  =============================================
    css=<selector>          标准 CSS 选择器
    text=<文本>             文本完全匹配（空白归一化）
    text*=<文本>            文本包含
    role=<角色>[name=...]   角色 + 可访问名（支持 name*= 包含匹配）
    xpath=<表达式>          相对 XPath（// 开头；禁止绝对路径）
    id=<id>                 元素 id
    裸字符串                按 CSS 处理
    ======================  =============================================

    非字符串、空白串、含换行、>> 链式语法、:has-text()/:visible/:contains()/
    javascript:、绝对 XPath、未知角色等一律返回 kind="invalid" + E006 错误码。
    """
    if not isinstance(raw, str):
        return _invalid_spec("", "locator 需要非空字符串")
    text = raw.strip()
    if not text:
        return _invalid_spec(raw, "locator 需要非空字符串")
    if "\n" in raw or "\r" in raw:
        return _invalid_spec(raw, "locator 含换行")
    if text.startswith(">>") or " >> " in text:
        return _invalid_spec(raw, "使用了 >> 链式语法；改用 target.frame 指定帧")

    if text.startswith("text*="):
        value = text[len("text*=") :].strip()
        if not value:
            return _invalid_spec(raw, "text*= 缺文本")
        return LocatorSpec(kind=KIND_TEXT_CONTAINS, value=value, raw=text)
    if text.startswith("text="):
        value = text[len("text=") :].strip()
        if not value:
            return _invalid_spec(raw, "text= 缺文本")
        return LocatorSpec(kind=KIND_TEXT, value=value, raw=text)
    if text.startswith("css="):
        return _parse_css(text, text[len("css=") :])
    if text.startswith("id="):
        value = text[len("id=") :].strip()
        if not value:
            return _invalid_spec(raw, "id= 需要元素 id")
        if " " in value:
            return _invalid_spec(raw, "id= 需要单个元素 id")
        return LocatorSpec(kind=KIND_ID, value=value, raw=text)
    if text.startswith("xpath="):
        expression = text[len("xpath=") :].strip()
        if not expression:
            return _invalid_spec(raw, "xpath= 缺表达式")
        if ABSOLUTE_XPATH_RE.match(expression):
            return _invalid_spec(raw, "使用绝对 XPath；改用 // 开头的相对路径")
        if "javascript:" in expression.lower():
            return _invalid_spec(raw, "xpath 含 javascript: 协议")
        return LocatorSpec(kind=KIND_XPATH, value=expression, raw=text)
    if text.startswith("role="):
        return _parse_role(text, text)
    return _parse_css(text, text)


# --------------------------------------------------------------------------- #
# 定位脚本（在目标帧内执行，返回纯 JSON 可序列化结构）
# --------------------------------------------------------------------------- #

#: 帧内定位脚本：入参见 build_locate_arg，返回 {total, scrolled, matches:[...]}。
#: 结果全部是纯数据（不含 DOM 节点），可直接经 evaluate(returnByValue) 回传。
LOCATE_JS: Final = r"""
(arg) => {
  const normalize = function (value) {
    return String(value == null ? '' : value).replace(/[\s\u00a0]+/g, ' ').trim();
  };
  const roots = [];
  const allNodes = [];
  const known = new Set();
  const remember = function (node) {
    if (!node || known.has(node)) { return; }
    known.add(node);
    allNodes.push(node);
  };
  const walk = function (root) {
    if (!root) { return; }
    roots.push(root);
    let nodes;
    try { nodes = root.querySelectorAll('*'); } catch (err) { return; }
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i];
      remember(node);
      if (node && node.shadowRoot) { walk(node.shadowRoot); }
    }
  };
  walk(document);

  const isVisible = function (el) {
    if (!el || el.isConnected === false) { return false; }
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) { return false; }
    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (!style) { return true; }
    if (style.display === 'none') { return false; }
    if (style.visibility === 'hidden' || style.visibility === 'collapse') { return false; }
    if (style.opacity !== '' && parseFloat(style.opacity) === 0) { return false; }
    return true;
  };

  const accessibleName = function (el) {
    let label = '';
    if (el.getAttribute) {
      const aria = el.getAttribute('aria-label');
      if (aria) { label = aria; }
      if (!label) {
        const labelledBy = el.getAttribute('aria-labelledby');
        if (labelledBy) {
          const ids = String(labelledBy).split(/\s+/);
          const doc = el.ownerDocument || document;
          for (let i = 0; i < ids.length; i += 1) {
            const ref = ids[i] ? doc.getElementById(ids[i]) : null;
            if (ref) { label += ' ' + (ref.innerText || ref.textContent || ''); }
          }
        }
      }
    }
    if (!label) {
      try { label = el.innerText || ''; } catch (err) { label = ''; }
    }
    if (!label) { label = el.textContent || ''; }
    if (!label) { label = el.value || el.placeholder || el.title || el.alt || ''; }
    return normalize(label);
  };

  const ownText = function (el) {
    let text = '';
    const nodes = el.childNodes || [];
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i];
      if (node.nodeType === 3) { text += node.nodeValue || ''; }
    }
    return text ? normalize(text) : '';
  };

  const candidates = [];
  if (arg.kind === 'xpath') {
    for (let r = 0; r < roots.length; r += 1) {
      const root = roots[r];
      const doc = root.ownerDocument || document;
      try {
        const result = doc.evaluate(
          arg.value, root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
        );
        for (let i = 0; i < result.snapshotLength; i += 1) {
          const node = result.snapshotItem(i);
          if (node && node.nodeType === 1) { candidates.push(node); }
        }
      } catch (err) { /* 该根不可求值时跳过 */ }
    }
  } else if (arg.kind === 'text' || arg.kind === 'text_contains') {
    for (let i = 0; i < allNodes.length; i += 1) {
      const el = allNodes[i];
      const text = ownText(el);
      if (!text) { continue; }
      const hit = arg.kind === 'text' ? text === arg.value : text.indexOf(arg.value) >= 0;
      if (hit) { candidates.push(el); }
    }
  } else {
    for (let r = 0; r < roots.length; r += 1) {
      const root = roots[r];
      try {
        const nodes = root.querySelectorAll(arg.selector);
        for (let i = 0; i < nodes.length; i += 1) { candidates.push(nodes[i]); }
      } catch (err) { /* 畸形选择器本轮跳过 */ }
    }
  }

  const picked = [];
  const dedup = new Set();
  let total = 0;
  for (let i = 0; i < candidates.length; i += 1) {
    const el = candidates[i];
    if (!el || el.isConnected === false || dedup.has(el)) { continue; }
    dedup.add(el);
    if (arg.nameFilter) {
      const name = accessibleName(el);
      if (arg.nameExact ? name !== arg.name : name.indexOf(arg.name) < 0) { continue; }
    }
    const visible = isVisible(el);
    if (arg.requireVisible && !visible) { continue; }
    total += 1;
    if (picked.length < arg.limit) { picked.push({ el: el, visible: visible }); }
  }

  let scrolled = false;
  const scrollIndex = Number(arg.scrollIndex);
  if (arg.scroll && scrollIndex >= 0 && scrollIndex < picked.length) {
    try {
      picked[scrollIndex].el.scrollIntoView({ block: 'center', inline: 'center' });
      scrolled = true;
    } catch (err) { scrolled = false; }
  }

  const matches = [];
  const viewWidth = window.innerWidth || 0;
  const viewHeight = window.innerHeight || 0;
  for (let i = 0; i < picked.length; i += 1) {
    const el = picked[i].el;
    const rect = el.getBoundingClientRect();
    const left = rect ? rect.left : 0;
    const top = rect ? rect.top : 0;
    const width = rect ? rect.width : 0;
    const height = rect ? rect.height : 0;
    const centerX = left + width / 2;
    const centerY = top + height / 2;
    matches.push({
      index: i,
      x: left,
      y: top,
      w: width,
      h: height,
      text: normalize(el.textContent || '').slice(0, 80),
      tag: String(el.tagName || '').toLowerCase(),
      matchedBy: arg.kind,
      visible: picked[i].visible,
      inViewport: (
        centerX >= 0 && centerY >= 0 &&
        centerX <= viewWidth && centerY <= viewHeight
      )
    });
  }
  return { total: total, scrolled: scrolled, matches: matches };
}
"""


def build_locate_arg(
    spec: LocatorSpec,
    *,
    require_visible: bool = True,
    limit: int = MATCH_LIMIT,
    scroll_index: int = -1,
) -> dict[str, Any]:
    """构造 LOCATE_JS 的入参（纯函数，便于无浏览器单测）。"""
    return {
        "kind": spec.kind,
        "selector": spec.selector,
        "value": spec.value,
        "name": spec.name,
        "nameExact": bool(spec.name_exact),
        "nameFilter": spec.kind == KIND_ROLE and bool(spec.name),
        "requireVisible": bool(require_visible),
        "limit": max(1, as_int(limit, MATCH_LIMIT, minimum=1, maximum=MATCH_LIMIT)),
        "scroll": scroll_index >= 0,
        "scrollIndex": max(-1, as_int(scroll_index, -1, minimum=-1)),
    }


# --------------------------------------------------------------------------- #
# 定位结果
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LocatorMatch:
    """单个命中元素：帧内视口坐标 + bbox + 文本摘要。"""

    index: int = 0
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0
    text: str = ""
    tag: str = ""
    matched_by: str = ""
    visible: bool = True
    in_viewport: bool = False

    @property
    def center(self) -> tuple[float, float]:
        """元素中心点（帧内视口 CSS 坐标，可直接给 mouse_move/mouse_click）。"""
        return (self.x + self.width / 2, self.y + self.height / 2)

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        """计划书 9.2 节 trace 用的 [x, y, w, h]（四舍五入为整数）。"""
        return (
            round(self.x),
            round(self.y),
            round(self.width),
            round(self.height),
        )

    def as_dict(self) -> dict[str, Any]:
        """导出为可序列化 dict（trace / CLI explain 用）。"""
        return {
            "index": self.index,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "text": self.text,
            "tag": self.tag,
            "matched_by": self.matched_by,
            "visible": self.visible,
            "in_viewport": self.in_viewport,
        }

    @classmethod
    def from_payload(cls, payload: Any) -> LocatorMatch | None:
        """从 LOCATE_JS 返回的单项还原；非 dict 返回 None。"""
        if not isinstance(payload, dict):
            return None
        return cls(
            index=as_int(payload.get("index"), 0, minimum=0),
            x=_as_float(payload.get("x")),
            y=_as_float(payload.get("y")),
            width=_as_float(payload.get("w")),
            height=_as_float(payload.get("h")),
            text=as_str(payload.get("text"), "")[:MAX_MATCH_TEXT],
            tag=as_str(payload.get("tag"), ""),
            matched_by=as_str(payload.get("matchedBy"), ""),
            visible=as_bool(payload.get("visible"), True),
            in_viewport=as_bool(payload.get("inViewport"), False),
        )


@dataclass(frozen=True)
class LocateResult:
    """一次定位的结果：成功时带 match，失败时带稳定错误码与说明。"""

    ok: bool = False
    error_code: str = ""
    detail: str = ""
    match: LocatorMatch | None = None
    matches: list[LocatorMatch] = field(default_factory=list)
    spec: LocatorSpec | None = None
    spec_index: int = 0
    frame: DriverFrame | None = None
    frame_label: str = ""
    attempts: int = 0
    elapsed_ms: int = 0

    @property
    def center(self) -> tuple[float, float] | None:
        """命中元素的中心点；未命中返回 None。"""
        return self.match.center if self.match is not None else None

    def as_dict(self) -> dict[str, Any]:
        """导出为可序列化 dict（trace / CLI explain 用）。"""
        return {
            "ok": self.ok,
            "error_code": self.error_code,
            "detail": self.detail,
            "spec": self.spec.as_dict() if self.spec is not None else None,
            "spec_index": self.spec_index,
            "frame": self.frame_label,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
            "match": self.match.as_dict() if self.match is not None else None,
            "matches": [item.as_dict() for item in self.matches],
        }


@dataclass(frozen=True)
class FrameResolution:
    """target.frame 的解析结果：成功时带 DriverFrame。"""

    ok: bool = True
    frame: DriverFrame | None = None
    label: str = ""
    index: int = -1
    error_code: str = ""
    detail: str = ""


@dataclass(frozen=True)
class _FrameQuery:
    """帧内一次查询的原始结果。"""

    matches: list[LocatorMatch] = field(default_factory=list)
    total: int = 0
    scrolled: bool = False


# --------------------------------------------------------------------------- #
# 帧解析
# --------------------------------------------------------------------------- #


def _frame_url(frame: Any) -> str:
    """读取帧 URL；任何异常都按空串处理。"""
    try:
        return str(getattr(frame, "url", "") or "")
    except Exception:  # noqa: BLE001 - 帧已销毁时属性访问可能抛错
        return ""


def _short(text: str, limit: int = 120) -> str:
    """截断长文本，用于错误说明。"""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def resolve_frame(
    page: DriverPage,
    frame: ActionFrame | None = None,
) -> FrameResolution:
    """按 target.frame 选帧，绝不抛异常。

    - frame 为 None 或没有有效条件 → 主帧；
    - url_contains → 在子帧（等价 page.frames()[1:]，计划书 4.5 节）里找首个
      URL 含该子串的帧，大小写不敏感；
    - index → 子帧列表的 0 基下标，越界即 frame_not_found；
    - 两者同时给出时 url_contains 优先（更抗页面结构变化）。
    """
    try:
        main_frame = page.main_frame
    except Exception as exc:  # noqa: BLE001 - 后端未就绪时统一降级
        return FrameResolution(
            ok=False,
            error_code=FRAME_NOT_FOUND,
            detail=f"读取主帧失败：{exc}",
        )

    if frame is None or frame.is_empty:
        return FrameResolution(ok=True, frame=main_frame, label="", index=-1)

    try:
        frames = list(page.frames() or [])
    except Exception as exc:  # noqa: BLE001 - 帧缓存异常统一降级
        return FrameResolution(
            ok=False,
            error_code=FRAME_NOT_FOUND,
            detail=f"读取帧列表失败：{exc}",
        )
    subframes = frames[1:] if len(frames) > 1 else []

    if frame.has_url:
        needle = frame.url_contains.strip().lower()
        for offset, candidate in enumerate(subframes):
            url = _frame_url(candidate)
            if needle and needle in url.lower():
                return FrameResolution(
                    ok=True, frame=candidate, label=url, index=offset
                )
        available = ", ".join(_short(_frame_url(item)) for item in subframes)
        return FrameResolution(
            ok=False,
            error_code=FRAME_NOT_FOUND,
            detail=(
                f"未找到 URL 含 {frame.url_contains!r} 的子帧；"
                f"当前子帧：{available or '（无）'}"
            ),
        )

    if frame.index is not None:
        if 0 <= frame.index < len(subframes):
            candidate = subframes[frame.index]
            return FrameResolution(
                ok=True,
                frame=candidate,
                label=_frame_url(candidate),
                index=frame.index,
            )
        return FrameResolution(
            ok=False,
            error_code=FRAME_NOT_FOUND,
            detail=f"子帧下标 {frame.index} 越界；当前共 {len(subframes)} 个子帧",
        )

    return FrameResolution(ok=True, frame=main_frame, label="", index=-1)


# --------------------------------------------------------------------------- #
# 帧内查询与轮询
# --------------------------------------------------------------------------- #


def _parse_query_payload(payload: Any) -> _FrameQuery:
    """把 LOCATE_JS 的返回值收敛为 _FrameQuery（坏数据返回空结果）。"""
    if not isinstance(payload, dict):
        return _FrameQuery()
    matched: list[LocatorMatch] = []
    raw_matches = payload.get("matches")
    if isinstance(raw_matches, list):
        for item in raw_matches:
            match = LocatorMatch.from_payload(item)
            if match is not None:
                matched.append(match)
    return _FrameQuery(
        matches=matched,
        total=as_int(payload.get("total"), len(matched), minimum=0),
        scrolled=as_bool(payload.get("scrolled"), False),
    )


async def _query_frame(
    frame: DriverFrame,
    spec: LocatorSpec,
    *,
    require_visible: bool,
    limit: int = MATCH_LIMIT,
    scroll_index: int = -1,
) -> _FrameQuery:
    """在指定帧内执行一次定位脚本。"""
    arg = build_locate_arg(
        spec,
        require_visible=require_visible,
        limit=limit,
        scroll_index=scroll_index,
    )
    payload = await frame.evaluate(LOCATE_JS, arg)
    return _parse_query_payload(payload)


def _origin(url: str) -> tuple[str, str, int | None]:
    """把 URL 归一成 (scheme, host, port)；解析失败返回空元组形态。"""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        # 端口非法（例如 http://a.com:abc/）时 hostname/port 会抛 ValueError
        return ("", "", None)
    if port is None and scheme in {"http", "https"}:
        port = 80 if scheme == "http" else 443
    return (scheme, host, port)


def _safe_page_url(page: Any) -> str:
    """读取页面 URL；页面已关闭等异常按空串处理。"""
    try:
        return str(getattr(page, "url", "") or "")
    except Exception:  # noqa: BLE001 - 页面关闭时属性访问可能抛错
        return ""


def _is_cross_origin(page_url: str, frame_url: str) -> bool:
    """帧与页面是否跨源（仅 http/https 帧参与判定）。"""
    page_origin = _origin(page_url)
    frame_origin = _origin(frame_url)
    if frame_origin[0] not in {"http", "https"} or not frame_origin[1]:
        return False
    return page_origin != frame_origin


async def _remeasure_after_scroll(
    frame: DriverFrame,
    spec: LocatorSpec,
    *,
    require_visible: bool,
    nth: int,
) -> LocatorMatch | None:
    """滚动到第 nth 个命中元素后重新测量；失败返回 None（不改变定位结论）。"""
    try:
        query = await _query_frame(
            frame,
            spec,
            require_visible=require_visible,
            scroll_index=nth,
        )
    except Exception:  # noqa: BLE001 - 滚动失败不应影响定位结果
        return None
    if len(query.matches) > nth:
        return query.matches[nth]
    return None


def target_label(target: ActionTarget | None) -> str:
    """给日志/trace 用的 target 摘要：首选 locator + 帧标识。"""
    if target is None:
        return "<no target>"
    locators = target.locators
    label = locators[0] if locators else ""
    if target.frame is not None and not target.frame.is_empty:
        label = f"{label} @frame[{target.frame.label}]"
    return label or "<empty target>"


async def locate_target(
    page: DriverPage,
    target: ActionTarget | None,
    *,
    timeout_ms: int | None = None,
    poll_interval_ms: int = DEFAULT_POLL_INTERVAL_MS,
    now: Callable[[], float] = monotonic,
) -> LocateResult:
    """按 target 轮询定位元素，绝不抛异常。

    行为与计划书 5.2 节一致：

    - 首选 locator 失败后依次尝试 fallbacks；
    - 每次尝试前重新解析帧（动态插入的 iframe 也能被选中）；
    - require_visible 过滤在 JS 侧完成（原生 option 没有渲染盒，因此恒被过滤；
      选中原生下拉项请用 select 动作的 option_value/label/index），nth 作用于
      过滤后的列表，越界即失败；
    - scroll_into_view 且元素中心不在视口内时，滚动到中心后重新测量 bbox；
    - 每 poll_interval_ms 重试一次，直到 timeout_ms（默认取 target.timeout_ms，
      再退回 5000 ms）。

    返回 LocateResult：成功时 match 非空；失败时 error_code 属于
    {locator_invalid, locator_not_found, frame_not_found, cross_origin_frame,
    locate_error}。
    """
    if target is None:
        return LocateResult(
            ok=False,
            error_code=LOCATOR_INVALID,
            detail="target 为空：没有 locator 也没有 fallbacks",
        )
    raw_locators = target.locators
    if not raw_locators:
        return LocateResult(
            ok=False,
            error_code=LOCATOR_INVALID,
            detail="target 为空：没有 locator 也没有 fallbacks",
        )

    specs = [parse_locator(raw) for raw in raw_locators]
    budget_ms = (
        as_int(timeout_ms, 0, minimum=1)
        if timeout_ms is not None
        else target.timeout_with_default()
    )
    budget_ms = max(1, budget_ms)
    interval_ms = max(1, as_int(poll_interval_ms, DEFAULT_POLL_INTERVAL_MS, minimum=1))

    start = now()
    deadline = start + budget_ms / 1000.0
    attempts = 0
    last_error = LOCATOR_NOT_FOUND
    last_detail = ""
    last_frame: DriverFrame | None = None
    last_label = ""

    while True:
        attempts += 1
        resolution = resolve_frame(page, target.frame)
        if not resolution.ok or resolution.frame is None:
            last_error = resolution.error_code or FRAME_NOT_FOUND
            last_detail = resolution.detail
        else:
            frame = resolution.frame
            last_frame = frame
            last_label = resolution.label
            for spec_index, spec in enumerate(specs):
                if not spec.is_valid:
                    last_error = LOCATOR_INVALID
                    last_detail = f"定位式无效：{spec.raw!r}（{spec.error}）"
                    continue
                try:
                    query = await _query_frame(
                        frame, spec, require_visible=target.require_visible
                    )
                except DriverError as exc:
                    if resolution.index >= 0 and _is_cross_origin(
                        _safe_page_url(page), _frame_url(frame)
                    ):
                        return LocateResult(
                            ok=False,
                            error_code=CROSS_ORIGIN_FRAME,
                            detail=(
                                "跨域帧不可求值（计划书 4.6 节）："
                                f"{_short(_frame_url(frame))}；{exc}"
                            ),
                            spec=spec,
                            spec_index=spec_index,
                            frame=frame,
                            frame_label=last_label,
                            attempts=attempts,
                            elapsed_ms=int((now() - start) * 1000),
                        )
                    last_error = LOCATE_ERROR
                    last_detail = f"定位脚本执行失败：{exc}"
                    continue
                except Exception as exc:  # noqa: BLE001 - 驱动异常统一降级
                    last_error = LOCATE_ERROR
                    last_detail = f"定位脚本执行失败：{exc}"
                    continue

                if not query.matches:
                    last_error = LOCATOR_NOT_FOUND
                    last_detail = f"{spec.raw!r} 未命中元素（共 {query.total} 个候选）"
                    continue
                if len(query.matches) <= target.nth:
                    last_error = LOCATOR_NOT_FOUND
                    last_detail = (
                        f"{spec.raw!r} 命中 {query.total} 个元素，"
                        f"nth={target.nth} 越界"
                    )
                    continue

                match = query.matches[target.nth]
                if target.scroll_into_view and not match.in_viewport:
                    remeasured = await _remeasure_after_scroll(
                        frame,
                        spec,
                        require_visible=target.require_visible,
                        nth=target.nth,
                    )
                    if remeasured is not None:
                        match = remeasured
                return LocateResult(
                    ok=True,
                    match=match,
                    matches=list(query.matches),
                    spec=spec,
                    spec_index=spec_index,
                    frame=frame,
                    frame_label=last_label,
                    attempts=attempts,
                    elapsed_ms=int((now() - start) * 1000),
                )

        remaining = deadline - now()
        if remaining <= 0:
            break
        try:
            await page.wait(int(min(interval_ms, max(1, remaining * 1000))))
        except Exception:  # noqa: BLE001 - 页面关闭时停止轮询
            break

    return LocateResult(
        ok=False,
        error_code=last_error,
        detail=last_detail or "定位超时",
        frame=last_frame,
        frame_label=last_label,
        attempts=attempts,
        elapsed_ms=int((now() - start) * 1000),
    )
