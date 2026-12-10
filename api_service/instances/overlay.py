"""操作可视化（合成光标）：动作 -> 视觉事件 + 页内注入脚本（需求文档 §4.5 / §7）。

对齐参考实现 dsh-builtin-browser/lib/browser-electron/virtual-cursor.js（附录 B）：

1. 光标是**页内 DOM**（不是系统指针），position:fixed，按视口 CSS 像素定位；
2. 所有样式**内联**，涟漪用 Web Animations API：避免 style-src CSP 把 style 标签拦掉；
3. **单节点幂等**：固定 id，重复调用只移动 / 脉冲，不重复插入；
4. **位置去重**：同坐标同动作不重绘，避免连续工具调用造成抖动；
5. **点击先画后按**：relay 在转发 mousePressed / keyDown / navigate 之前先 await 绘制；
6. **导航后重置**：旧文档连同光标一起销毁，relay 调 reset() 清空去重缓存；
7. **best-effort**：绘制失败（跨域 / 导航中 / 页面阻断执行）静默吞掉，绝不影响操作；
8. 气泡是「动作叙述」：淡入 - 保持 - 淡出，最大宽 280px，超出省略。

SCOPE 的差异：注入 id 每实例随机；标签带来源前缀（[AI] / [手动] / [脚本]）；
输入默认不回显明文（只显示字数）；提供 page / viewer / off 三模式与清除动作。

本模块只依赖标准库与 loguru；页面对象按 DriverPage.evaluate 鸭子类型使用。
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any, Final

from loguru import logger

__all__ = [
    "ACTION_VISUAL_KINDS",
    "BUBBLE_MAX_WIDTH_PX",
    "BUBBLE_MS",
    "CURSOR_EASING",
    "CURSOR_MOVE_MS",
    "CURSOR_NODE_PREFIX",
    "CURSOR_SIZE_PX",
    "CURSOR_Z_INDEX",
    "DEDUPE_WINDOW_MS",
    "OVERLAY_MODES",
    "PAINT_RATE_LIMIT_PER_SECOND",
    "RIPPLE_MS",
    "RIPPLE_SIZE_PX",
    "SOURCE_PREFIX",
    "CursorPainter",
    "action_to_visual",
    "build_clear_script",
    "build_paint_script",
    "cursor_node_id",
    "dedupe_key",
    "format_label",
    "source_prefix",
]

# --------------------------------------------------------------------------- #
# §7.2 / §7.3 规范常量（测试直接断言这些值）
# --------------------------------------------------------------------------- #

#: 箭头尺寸（CSS px）与描边宽度
CURSOR_SIZE_PX: Final[int] = 22
CURSOR_STROKE_PX: Final[float] = 1.4
#: 光标移动：190ms cubic-bezier(.22,.85,.24,1)
CURSOR_MOVE_MS: Final[int] = 190
CURSOR_EASING: Final[str] = "cubic-bezier(.22,.85,.24,1)"
#: 点击涟漪：550ms，scale .25 -> 1.6，opacity .95 -> 0
RIPPLE_SIZE_PX: Final[int] = 34
RIPPLE_MS: Final[int] = 550
RIPPLE_SCALE_FROM: Final[float] = 0.25
RIPPLE_SCALE_TO: Final[float] = 1.6
RIPPLE_OPACITY_FROM: Final[float] = 0.95
#: 动作气泡：2.2s 淡入保持淡出，最大宽 280px
BUBBLE_MS: Final[int] = 2200
BUBBLE_MAX_WIDTH_PX: Final[int] = 280
BUBBLE_LEFT_PX: Final[int] = 18
BUBBLE_TOP_PX: Final[int] = 16
BUBBLE_RADIUS_PX: Final[int] = 5
#: 层级与内存/性能约束（§7.2 / §7.9）
CURSOR_Z_INDEX: Final[int] = 2147483647
PAINT_RATE_LIMIT_PER_SECOND: Final[int] = 20
DEDUPE_WINDOW_MS: Final[int] = 40
PAINT_TIMEOUT_SECONDS: Final[float] = 0.35
MAX_LABEL_CHARS: Final[int] = 80
#: 注入节点 id 前缀（后缀每实例随机，降低固定特征）
CURSOR_NODE_PREFIX: Final[str] = "__kunkun_cursor_"
#: 呈现模式（§7.5）：viewer=观察台合成（默认）/ page=页内注入 / off=不绘制
OVERLAY_MODES: Final[tuple[str, ...]] = ("viewer", "page", "off")
#: 动作来源前缀（§7.4 / FR-5.8）
SOURCE_PREFIX: Final[Mapping[str, str]] = {
    "ai": "[AI]",
    "manual": "[手动]",
    "script": "[脚本]",
}
#: 会产生涟漪的动作类型
RIPPLE_KINDS: Final[frozenset[str]] = frozenset(
    {"click", "touch", "press", "drag", "evaluate"}
)
#: 全部视觉类型（§7.4 表格 + 拒绝/切换这两种辅助类型）
ACTION_VISUAL_KINDS: Final[tuple[str, ...]] = (
    "move",
    "click",
    "touch",
    "press",
    "drag",
    "scroll",
    "key",
    "type",
    "navigate",
    "evaluate",
    "switch",
    "denied",
)
#: 颜色（design/tokens.json：accent.on / bg.base / status.info / bg.elevated / text.primary）
CURSOR_COLORS: Final[Mapping[str, str]] = {
    "fill": "#ffffff",
    "stroke": "#111111",
    "ripple": "#5aa2ff",
    "bubbleBg": "rgba(17,17,17,.92)",
    "bubbleText": "#d7dce6",
}

# --------------------------------------------------------------------------- #
# 页内注入脚本（内联样式 + WAAPI；不含 style 标签，严格 CSP 下仍可见）
# --------------------------------------------------------------------------- #

_PAINT_JS: Final[str] = """(() => {
  try {
    var ID = '__NODE_ID__';
    var P = __PAYLOAD__;
    var doc = document;
    if (!doc || !doc.documentElement) { return false; }
    var reduce = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    var root = doc.getElementById(ID);
    if (!root) {
      root = doc.createElement('div');
      root.id = ID;
      root.setAttribute('aria-hidden', 'true');
      root.setAttribute('data-kunkun-cursor', '1');
      root.style.cssText = 'position:fixed;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none;overflow:visible;contain:layout style;opacity:0;';
      root.style.transition = 'transform 190ms cubic-bezier(.22,.85,.24,1)';
      root.style.willChange = 'transform';
      var arrow = doc.createElementNS('http://www.w3.org/2000/svg', 'svg');
      arrow.setAttribute('width', '22');
      arrow.setAttribute('height', '22');
      arrow.setAttribute('viewBox', '0 0 22 22');
      arrow.style.cssText = 'position:absolute;left:0;top:0;overflow:visible;filter:drop-shadow(0 1px 2px rgba(0,0,0,.45));';
      var path = doc.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', 'M1.6 1.4 L1.6 16.9 L5.9 13 L8.8 19.6 L11.7 18.3 L8.7 11.8 L14.1 11.3 Z');
      path.setAttribute('fill', P.colors.fill);
      path.setAttribute('stroke', P.colors.stroke);
      path.setAttribute('stroke-width', '1.4');
      path.setAttribute('stroke-linejoin', 'round');
      path.setAttribute('stroke-linecap', 'round');
      arrow.appendChild(path);
      root.appendChild(arrow);
      doc.documentElement.appendChild(root);
    }
    if (reduce) { root.style.transition = 'none'; }
    var x = (P.x === null || P.x === undefined) ? (window.innerWidth / 2) : P.x;
    var y = (P.y === null || P.y === undefined) ? (window.innerHeight / 2) : P.y;
    var key = P.kind + ':' + x + ',' + y;
    root.setAttribute('data-kk-last', key);
    root.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)';
    root.style.opacity = P.hidden ? '0' : '1';
    if (P.ripple) {
      var ring = doc.createElement('div');
      ring.setAttribute('data-kk-ripple', '1');
      ring.style.cssText = 'position:absolute;left:-17px;top:-17px;width:34px;height:34px;border:2px solid ' + P.colors.ripple + ';border-radius:50%;box-sizing:border-box;opacity:0;pointer-events:none;';
      root.appendChild(ring);
      if (reduce) {
        ring.style.opacity = '0.9';
        setTimeout(function () { try { ring.remove(); } catch (e) {} }, 220);
      } else if (ring.animate) {
        var anim = ring.animate(
          [{ transform: 'scale(.25)', opacity: .95 }, { transform: 'scale(1.6)', opacity: 0 }],
          { duration: 550, easing: 'ease-out', fill: 'forwards' }
        );
        anim.onfinish = function () { try { ring.remove(); } catch (e) {} };
      }
    }
    if (P.label) {
      var bubble = root.querySelector('[data-kk-bubble]');
      if (!bubble) {
        bubble = doc.createElement('div');
        bubble.setAttribute('data-kk-bubble', '1');
        bubble.setAttribute('aria-hidden', 'true');
        bubble.style.cssText = 'position:absolute;left:18px;top:16px;max-width:280px;padding:3px 8px;border-radius:5px;background:' + P.colors.bubbleBg + ';color:' + P.colors.bubbleText + ';font:12px/16px -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;opacity:0;pointer-events:none;';
        root.appendChild(bubble);
      }
      bubble.textContent = P.label;
      if (bubble.getAnimations) {
        var olds = bubble.getAnimations();
        for (var i = 0; i < olds.length; i += 1) { try { olds[i].cancel(); } catch (e) {} }
      }
      if (reduce) {
        bubble.style.opacity = '1';
      } else if (bubble.animate) {
        bubble.animate(
          [{ opacity: 0 }, { opacity: 1, offset: .15 }, { opacity: 1, offset: .6 }, { opacity: 0 }],
          { duration: 2200, easing: 'ease-out', fill: 'forwards' }
        );
      }
    }
    if (P.arrow) {
      var badge = doc.createElement('div');
      badge.setAttribute('data-kk-badge', '1');
      badge.style.cssText = 'position:absolute;left:26px;top:-6px;font:600 16px/18px -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:' + P.colors.ripple + ';opacity:0;pointer-events:none;';
      badge.textContent = P.arrow;
      root.appendChild(badge);
      if (badge.animate) {
        var banim = badge.animate(
          [{ opacity: 0 }, { opacity: 1, offset: .3 }, { opacity: 0 }],
          { duration: 600, easing: 'ease-out' }
        );
        banim.onfinish = function () { try { badge.remove(); } catch (e) {} };
      }
    }
    return true;
  } catch (err) {
    return false;
  }
})()"""

_CLEAR_JS: Final[str] = """(() => {
  try {
    var node = document.getElementById('__NODE_ID__');
    if (node && node.parentNode) { node.parentNode.removeChild(node); }
    return true;
  } catch (err) {
    return false;
  }
})()"""


# --------------------------------------------------------------------------- #
# 动作 -> 视觉
# --------------------------------------------------------------------------- #


def cursor_node_id(instance_id: str = "") -> str:
    """生成页内光标节点 id（每实例随机；instance_id 只用于日志可读性）。"""
    del instance_id
    return CURSOR_NODE_PREFIX + secrets.token_hex(8) + "__"


def source_prefix(source: str | None) -> str:
    """动作来源前缀：ai -> [AI]，manual -> [手动]，script -> [脚本]。"""
    return SOURCE_PREFIX.get(str(source or "ai").strip().lower(), SOURCE_PREFIX["ai"])


def format_label(source: str | None, label: str | None) -> str:
    """拼气泡文案：无 label 时只回前缀；超长截断（省略号由 CSS 负责）。"""
    text = str(label or "").strip()
    prefix = source_prefix(source)
    if not text:
        return prefix
    return prefix + " " + text


def _coord(value: Any) -> float | None:
    """坐标归一化：None / 非数字 -> None（evaluate 这类无坐标动作）。"""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2)


def _arrow_of(action: Mapping[str, Any]) -> str:
    """滚动方向箭头（§7.4：方向箭头 + 距离标签）。"""
    delta_x = _coord(action.get("delta_x")) or 0.0
    delta_y = _coord(action.get("delta_y")) or 0.0
    if delta_y > 0:
        return "↓"
    if delta_y < 0:
        return "↑"
    if delta_x < 0:
        return "←"
    if delta_x > 0:
        return "→"
    return ""


def action_to_visual(
    action: Mapping[str, Any],
    *,
    viewport: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把一条 instance.action 映射成页内绘制参数（§7.4 表格）。"""
    del viewport  # 坐标即视口 CSS 像素，不随 DPR / 滚动换算（§7.8）
    kind = str(action.get("kind") or "unknown").strip().lower()
    label = format_label(action.get("source"), action.get("label"))
    x = _coord(action.get("x"))
    y = _coord(action.get("y"))
    visual: dict[str, Any] = {
        "kind": kind,
        "x": x,
        "y": y,
        "label": label[:MAX_LABEL_CHARS],
        "ripple": kind in RIPPLE_KINDS,
        "hidden": False,
        "arrow": _arrow_of(action) if kind == "scroll" else "",
    }
    if kind == "navigate":
        # FR-5.7：导航后光标回到左上待命，不残留上一页坐标
        visual["x"] = 0.0
        visual["y"] = 0.0
    elif kind == "evaluate" or x is None or y is None:
        # Q3：无坐标动作显示中心脉冲
        visual["x"] = None
        visual["y"] = None
        visual["ripple"] = True
    return visual


def dedupe_key(visual: Mapping[str, Any]) -> str:
    """去重键：同坐标同动作（无坐标动作用 center）。"""
    x = visual.get("x")
    y = visual.get("y")
    if x is None or y is None:
        return str(visual.get("kind")) + ":center"
    return str(visual.get("kind")) + ":" + str(x) + "," + str(y)


def build_paint_script(
    node_id: str,
    visual: Mapping[str, Any],
    *,
    colors: Mapping[str, str] | None = None,
) -> str:
    """生成一次绘制脚本（单次 Runtime.evaluate；内联样式 + WAAPI，绕 CSP）。"""
    payload = {
        "kind": str(visual.get("kind") or "unknown"),
        "x": visual.get("x"),
        "y": visual.get("y"),
        "label": str(visual.get("label") or "")[:MAX_LABEL_CHARS],
        "ripple": bool(visual.get("ripple")),
        "hidden": bool(visual.get("hidden")),
        "arrow": str(visual.get("arrow") or ""),
        "colors": dict(colors or CURSOR_COLORS),
    }
    return (
        _PAINT_JS.replace("__NODE_ID__", str(node_id))
        .replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False))
    )


def build_clear_script(node_id: str) -> str:
    """生成清除脚本（实例关闭 / 清除光标按钮 / 页面卸载兜底）。"""
    return _CLEAR_JS.replace("__NODE_ID__", str(node_id))


# --------------------------------------------------------------------------- #
# 绘制器
# --------------------------------------------------------------------------- #


class CursorPainter:
    """把动作画到页面上的绘制器（每实例一个；viewer / off 模式下不写页面）。

    - page 模式：每次动作最多 1 次 Runtime.evaluate，失败静默（best-effort）；
    - 去重：同坐标同动作在 DEDUPE_WINDOW_MS 内跳过（点击强制重绘，附录 B）；
    - 节流：<= PAINT_RATE_LIMIT_PER_SECOND 次/秒；
    - 导航后调用 reset() 清空缓存，否则新文档里同坐标不再绘制。
    """

    __slots__ = (
        "_clock",
        "_last_key",
        "_last_ts",
        "_tasks",
        "_token_ts",
        "_tokens",
        "colors",
        "failed",
        "label",
        "mode",
        "node_id",
        "painted",
        "skipped",
    )

    def __init__(
        self,
        *,
        mode: str = "viewer",
        label: str = "AI",
        node_id: str | None = None,
        colors: Mapping[str, str] | None = None,
        clock: Callable[[], float] | None = None,
        rate_per_second: int = PAINT_RATE_LIMIT_PER_SECOND,
    ) -> None:
        self.mode = str(mode or "viewer").strip().lower()
        if self.mode not in OVERLAY_MODES:
            self.mode = "viewer"
        self.label = str(label or "AI")
        self.node_id = node_id or cursor_node_id()
        self.colors = dict(colors or CURSOR_COLORS)
        self._clock = clock or time.monotonic
        self._last_key = ""
        self._last_ts = 0.0
        self._tokens = float(max(1, int(rate_per_second)))
        self._token_ts = self._clock()
        self._tasks: set[asyncio.Task] = set()
        self.painted = 0
        self.skipped = 0
        self.failed = 0

    # ------------------------------------------------------------------ 状态
    @property
    def active(self) -> bool:
        """是否需要在页面里绘制（只有 page 模式写 DOM）。"""
        return self.mode == "page"

    @property
    def cursor_visible(self) -> bool:
        """观察台 / 页内是否会看到光标（viewer 由 UI 合成，也算可见）。"""
        return self.mode in {"page", "viewer"}

    def reset(self) -> None:
        """导航后重置去重缓存与令牌桶（旧文档已销毁）。"""
        self._last_key = ""
        self._last_ts = 0.0
        self._tokens = float(PAINT_RATE_LIMIT_PER_SECOND)
        self._token_ts = self._clock()

    # ------------------------------------------------------------------ 判定
    def should_paint(self, visual: Mapping[str, Any]) -> bool:
        """是否真的需要绘制一次（去重 + 节流）。"""
        if not self.active:
            return False
        kind = str(visual.get("kind") or "")
        key = dedupe_key(visual)
        now = self._clock()
        if (
            kind == "move"
            and key == self._last_key
            and (now - self._last_ts) * 1000.0 < DEDUPE_WINDOW_MS
        ):
            self.skipped += 1
            return False
        elapsed = max(0.0, now - self._token_ts)
        self._token_ts = now
        self._tokens = min(
            float(PAINT_RATE_LIMIT_PER_SECOND),
            self._tokens + elapsed * PAINT_RATE_LIMIT_PER_SECOND,
        )
        if self._tokens < 1.0:
            self.skipped += 1
            return False
        self._tokens -= 1.0
        self._last_key = key
        self._last_ts = now
        return True

    # ------------------------------------------------------------------ 绘制
    async def paint(self, page: Any, action: Mapping[str, Any]) -> bool:
        """同步等一次绘制（点击 / 按键 / 导航在转发前调用，先画后按）。"""
        visual = action_to_visual(action)
        if str(visual.get("kind")) == "navigate":
            self.reset()
        if not self.should_paint(visual):
            return False
        script = build_paint_script(self.node_id, visual, colors=self.colors)
        try:
            result = await asyncio.wait_for(
                _evaluate(page, script), timeout=PAINT_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - best-effort：绘制失败不影响操作
            self.failed += 1
            logger.debug("光标绘制失败（忽略）: {}: {}", type(exc).__name__, exc)
            return False
        if result is False:
            self.failed += 1
            return False
        self.painted += 1
        return True

    def schedule(self, page: Any, action: Mapping[str, Any]) -> None:
        """后台绘制（移动 / 滚动这类高频动作，不阻塞 CDP 转发）。"""
        if not self.active:
            return
        try:
            task = asyncio.create_task(self.paint(page, action), name="instance-cursor")
        except RuntimeError:  # pragma: no cover - 无事件循环时静默
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def clear(self, page: Any) -> bool:
        """清除页内光标节点（实例关闭 / 清除光标按钮）。"""
        if self.mode != "page":
            return False
        try:
            result = await asyncio.wait_for(
                _evaluate(page, build_clear_script(self.node_id)),
                timeout=PAINT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - 清理同样 best-effort
            logger.debug("光标清除失败（忽略）: {}: {}", type(exc).__name__, exc)
            return False
        return bool(result)

    async def drain(self) -> None:
        """等待后台绘制任务收尾（测试用）。"""
        for task in list(self._tasks):
            try:
                await task
            except Exception as exc:  # noqa: BLE001 - 绘制任务内部已吞异常
                logger.debug("光标绘制任务收尾: {}", type(exc).__name__)
                continue

    def stats(self) -> dict[str, Any]:
        """绘制统计（观察台 / 诊断用）。"""
        return {
            "mode": self.mode,
            "node_id": self.node_id,
            "painted": self.painted,
            "skipped": self.skipped,
            "failed": self.failed,
        }


async def _evaluate(page: Any, script: str) -> Any:
    """在 DriverPage 上执行一次脚本（缺 evaluate 时视为绘制失败）。"""
    evaluate = getattr(page, "evaluate", None)
    if evaluate is None:
        return False
    return await evaluate(script)
