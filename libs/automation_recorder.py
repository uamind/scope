"""热更新自动化规则录制模式。

在测试访问路径下捕获页面 DOM/截图/候选规则草稿，便于人工补充自动化规则。

设计约束（务必遵守）：
- 录制是纯旁路逻辑，绝不能向调用方（测试访问流程）抛异常。所有 IO/页面交互
  均以 try/except 包裹，失败仅 logger.warning，不影响访问主流程。
- 第一版仅采集白屏结束后的页面：DOM、可见交互元素选择器、截图与候选规则草稿。
  不调用 page.pause()（会阻塞 headless 运行/测试），人工可自行打开 inspector。
- 页面操作只依赖浏览器驱动契约（libs/browser_driver/contract.py 的 DriverPage /
  DriverFrame）。契约里没有 title() / content() / inner_text()，统一改用 evaluate：
  DOM 序列化用 XMLSerializer（保留 doctype，与迁移前 content() 的产物可比）。
- 输出目录：{RUNNING_PATH}/automation_recordings/{域名}/{时间戳}/，同域多次录制
  各自落入独立时间戳子目录。
"""

# ruff: noqa: S110
# 说明：录制是纯旁路逻辑，任何采集失败都按「忽略并继续」处理（模块设计约束），
# 因此不把 try/except/pass 逐条改成日志或 nosemgrep 形式。

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from config.configs import (
    AUTOMATION_RECORDING_ALL_DOM_NAME,
    AUTOMATION_RECORDING_CANDIDATE_RULE_NAME,
    AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME,
    AUTOMATION_RECORDING_DOM_SUMMARY_NAME,
    AUTOMATION_RECORDING_NOTES_NAME,
    AUTOMATION_RECORDING_PAGE_URL_NAME,
    AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME,
    AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME,
    AUTOMATION_RECORDING_TITLE_NAME,
    AUTOMATION_RECORDINGS_DIR_NAME,
)
from libs.browser_driver.contract import DriverPage
from libs.logtools import RUNNING_PATH, logger

#: 契约没有 content()：用 XMLSerializer 序列化整篇文档（保留 doctype，与
#: Playwright content() 的输出对齐，避免录制产物在迁移前后不可比）。
_DOCUMENT_HTML_SCRIPT = "() => new XMLSerializer().serializeToString(document)"
_DOCUMENT_TITLE_SCRIPT = "() => document.title"
_BODY_TEXT_SCRIPT = "() => (document.body ? document.body.innerText : '')"

# 采集可见交互元素选择器的 JS：返回至多 50 条候选元素。
# 字段与 stable_score 对应（计划书 7.2 节）：tag/role/testid/id/classes/name/type/
# placeholder/aria_label/text/css_selector/structural/visible。role 取显式 role 属性，
# 缺省由 tag+type 推导（Python 侧 _implicit_role）。
_VISIBLE_SELECTORS_JS = r"""
() => {
  const out = [];
  const nodes = document.querySelectorAll(
    'input,button,a,textarea,select,[role],h1,h2,h3,h4,h5,h6,img'
  );
  for (const el of nodes) {
    if (out.length >= 50) break;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    const visible =
      rect.width > 0 &&
      rect.height > 0 &&
      style.visibility !== 'hidden' &&
      style.display !== 'none';
    if (!visible) continue;
    const tag = (el.tagName || '').toLowerCase();
    const id = el.id || '';
    const classes = (el.className && typeof el.className === 'string')
      ? el.className.trim()
      : '';
    let css = tag;
    if (id) {
      css = '#' + id;
    } else if (classes) {
      const chain = classes.split(/\s+/).filter(Boolean).map(c => '.' + c).join('');
      css = tag + chain;
    }
    let text = (el.innerText || el.textContent || '').trim();
    if (text.length > 60) text = text.slice(0, 60);
    const parent = el.parentElement;
    let structural = tag;
    if (parent) {
      const idx = Array.prototype.indexOf.call(parent.children, el) + 1;
      structural = tag + ':nth-of-type(' + idx + ')';
    }
    out.push({
      tag: tag,
      role: el.getAttribute('role') || '',
      testid: el.getAttribute('data-testid') || '',
      id: id,
      classes: classes,
      name: el.getAttribute('name') || '',
      type: el.getAttribute('type') || '',
      placeholder: el.getAttribute('placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '',
      title: el.getAttribute('title') || '',
      text: text,
      css_selector: css,
      structural: structural,
      visible: visible,
    });
  }
  return out;
}
"""

#: 录制产物：AI 编写规则的上下文（frames / candidates / suggested_actions / warnings）。
#: config.configs 暂无对应常量，先在本模块定义；录制与 CLI draft 共用同一份结构。
AUTOMATION_RECORDING_AI_CONTEXT_NAME = "ai_context.json"

# stable_score（计划书 7.2 节）：role+name 90 / data-testid 85 / id 80 /
# text 70 / name 属性 65 / class 50 / 结构路径 20。
STABLE_SCORE_ROLE_NAME = 90
STABLE_SCORE_TESTID = 85
STABLE_SCORE_ID = 80
STABLE_SCORE_TEXT = 70
STABLE_SCORE_NAME_ATTR = 65
STABLE_SCORE_CLASS = 50
STABLE_SCORE_STRUCTURAL = 20
#: AI 只选 stable_score >= 该值的元素作为首选（计划书 7.2 节）。
STABLE_SCORE_PRIMARY_THRESHOLD = 65

_IMPLICIT_ROLES = {
    "button": "button",
    "a": "link",
    "select": "combobox",
    "textarea": "textbox",
    "h1": "heading",
    "h2": "heading",
    "h3": "heading",
    "h4": "heading",
    "h5": "heading",
    "h6": "heading",
    "img": "img",
}
_INPUT_ROLES = {
    "text": "textbox",
    "search": "textbox",
    "tel": "textbox",
    "email": "textbox",
    "url": "textbox",
    "password": "textbox",
    "number": "textbox",
    "checkbox": "checkbox",
    "radio": "radio",
    "submit": "button",
    "button": "button",
    "reset": "button",
}
_NOTES_TEMPLATE = """# 自动化规则录制草稿

本目录由「测试访问 + 录制规则」自动生成，用于人工补充自动化规则。

## 采集内容
- `{page_url}`：页面 URL
- `{title}`：页面标题
- `{dom_snapshot}`：完整 DOM 快照（含 html、可见交互元素选择器）
- `{dom_summary}`：精简摘要（不含原始 html）
- `{candidate_rule}`：Action Rules v2 候选规则草稿（enabled=false、actions=[]，需 AI/人工补全）
- `{ai_context}`：AI 编写上下文（frames / candidates / stable_score / suggested_actions / warnings）
- `{screenshot_before}` / `{screenshot_after}`：截图

## 人工待办
1. 在 `{candidate_rule}` 中填写：
   - `module`：处理器模块路径，例如 `handlers.ecommerce_handler`
   - `function`：处理器函数名，例如 `process`
   - 校对 `dom_signatures`（CSS 选择器），保留最具辨识度的几条
   - 确认 `domain_patterns`（匹配 hostname 的正则）
2. 将 `enabled` 改为 `true` 并把规则并入 `automation_rules/rules.json`
3. 如需交互式录制，可在本机手动用 Playwright Inspector（`page.pause()`）。
"""


def get_recordings_root() -> Path:
    """录制根目录：{RUNNING_PATH}/automation_recordings。"""
    return Path(RUNNING_PATH) / AUTOMATION_RECORDINGS_DIR_NAME


def _sanitize_hostname(hostname: str | None) -> str:
    """清洗 hostname 为安全的目录名，保留字母数字/._-/CJK，空值回退 unknown。"""
    raw = str(hostname or "").strip()
    if not raw:
        return "unknown"
    safe = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "_", raw)
    safe = safe.strip("_")
    return safe or "unknown"


def build_recording_dir(hostname: str | None, *, now: datetime | None = None) -> Path:
    """构建并创建录制目录 {root}/{safe_hostname}/{timestamp}/。

    timestamp 使用 %Y%m%d_%H%M%S_%f；now 参数仅用于测试确定性。
    """
    safe_host = _sanitize_hostname(hostname)
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S_%f")
    rec_dir = get_recordings_root() / safe_host / ts
    rec_dir.mkdir(parents=True, exist_ok=True)
    return rec_dir


async def capture_dom_snapshot(page: DriverPage) -> dict[str, Any]:
    """防御式采集页面快照，任一字段失败回退默认值，不丢失其它字段。"""
    url = ""
    try:
        url = getattr(page, "url", "") or ""
    except Exception as exc:  # noqa: BLE001 - 录制旁路，忽略采集失败
        logger.warning("录制采集 url 失败 error={}", exc)
        url = ""

    title = ""
    try:
        title = str(await page.evaluate(_DOCUMENT_TITLE_SCRIPT) or "")
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集 title 失败 error={}", exc)
        title = ""

    html = ""
    try:
        html = str(await page.evaluate(_DOCUMENT_HTML_SCRIPT) or "")
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集 html 失败 error={}", exc)
        html = ""

    visible_selectors: list[dict[str, Any]] = []
    try:
        result = await page.evaluate(_VISIBLE_SELECTORS_JS)
        if isinstance(result, list):
            visible_selectors = result
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集 visible_selectors 失败 error={}", exc)
        visible_selectors = []

    top_text = ""
    try:
        body_text = str(await page.evaluate(_BODY_TEXT_SCRIPT) or "")
        top_text = body_text[:500]
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集 top_text 失败 error={}", exc)
        top_text = ""

    iframes: list[dict] = []
    try:
        frames = page.frames() or []
        for frame in frames[1:]:  # skip main frame
            fd: dict = {"url": "", "html": "", "visible_selectors": [], "scripts": []}
            try:
                fd["url"] = getattr(frame, "url", "") or ""
            except Exception:  # noqa: BLE001
                pass
            try:
                fd["html"] = str(await frame.evaluate(_DOCUMENT_HTML_SCRIPT) or "")
            except Exception:  # noqa: BLE001
                pass
            # 跨域 iframe 的 evaluate 会静默返回空——另开标签页抓真实落地页 DOM
            if not fd["html"] or len(fd["html"]) < 100:
                iframe_url = fd["url"]
                # 若 frame.url 也为空，从主页面 html 提取第一个 iframe src
                if not iframe_url and html:
                    import re as _re

                    m = _re.search(
                        r'<iframe[^>]+src=["\']([^"\']+)["\']',
                        html,
                        _re.IGNORECASE,
                    )
                    if m:
                        iframe_url = m.group(1)
                if iframe_url and iframe_url.startswith("http"):
                    try:
                        # 契约（§4.1）没有 DriverPage.context，这里沿用原有防御式
                        # getattr + if 守卫：拿不到 context 时直接跳过「另开标签页
                        # 抓跨域 iframe 落地页」，不做任何签名改动。nodriver 下录制
                        # 本就是实验性降级（§4.6，pause() 不支持）；需要录制跨域
                        # iframe 请用 KUNKUN_BROWSER_DRIVER=playwright 跑一次。
                        ctx = getattr(page, "context", None)
                        if ctx:
                            tmp_page = await ctx.new_page()
                            try:
                                await tmp_page.navigate(
                                    iframe_url,
                                    wait_until="domcontentloaded",
                                    timeout_ms=15000,
                                )
                                fd["url"] = iframe_url
                                fd["html"] = str(
                                    await tmp_page.evaluate(_DOCUMENT_HTML_SCRIPT) or ""
                                )
                                try:
                                    res2 = await tmp_page.evaluate(
                                        _VISIBLE_SELECTORS_JS
                                    )
                                    if isinstance(res2, list):
                                        fd["visible_selectors"] = res2
                                except Exception:  # noqa: BLE001
                                    pass
                            finally:
                                await tmp_page.close()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "录制跨域 iframe 另开标签页抓取失败 url={} error={}",
                            iframe_url,
                            exc,
                        )
            else:
                try:
                    res = await frame.evaluate(_VISIBLE_SELECTORS_JS)
                    if isinstance(res, list):
                        fd["visible_selectors"] = res
                except Exception:  # noqa: BLE001
                    pass
                try:
                    srcs = await frame.evaluate(
                        "() => Array.from(document.querySelectorAll('script[src]'))"
                        ".map(s=>s.src).slice(0,20)"
                    )
                    if isinstance(srcs, list):
                        fd["scripts"] = srcs
                except Exception:  # noqa: BLE001
                    pass
            iframes.append(fd)
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集 iframes 失败 error={}", exc)

    return {
        "url": url,
        "title": title,
        "html": html,
        "visible_selectors": visible_selectors,
        "top_text": top_text,
        "iframes": iframes,
    }


def build_dom_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    """生成精简摘要（不含原始 html）。"""
    url = str(snapshot.get("url", "") or "")
    hostname = ""
    try:
        hostname = urlparse(url).hostname or ""
    except Exception:  # noqa: BLE001
        hostname = ""
    selectors = snapshot.get("visible_selectors") or []
    if not isinstance(selectors, list):
        selectors = []
    iframes = snapshot.get("iframes") or []
    return {
        "url": url,
        "title": snapshot.get("title", ""),
        "hostname": hostname,
        "top_text": snapshot.get("top_text", ""),
        "selector_count": len(selectors),
        "visible_selectors": selectors,
        "iframes": iframes,
    }


# --------------------------------------------------------------------------- #
# 候选元素与 ai_context（计划书 7.2 节）
# --------------------------------------------------------------------------- #


def _text(value: Any) -> str:
    """把任意值收敛为字符串（录制数据可能来自旧版本产物）。"""
    return value if isinstance(value, str) else ""


def _item_role(item: dict[str, Any]) -> str:
    """元素角色：显式 role 属性优先，缺省按 tag/type 推导。"""
    explicit = _text(item.get("role")).strip().lower()
    if explicit:
        return explicit
    tag = _text(item.get("tag")).strip().lower()
    if tag == "input":
        return _INPUT_ROLES.get(_text(item.get("type")).strip().lower(), "textbox")
    return _IMPLICIT_ROLES.get(tag, "")


def _accessible_name(item: dict[str, Any]) -> str:
    """可访问名：aria-label > 可见文本 > placeholder > title（与定位器口径一致）。"""
    for key in ("aria_label", "text", "placeholder", "title"):
        value = _text(item.get(key)).strip()
        if value:
            return value
    return ""


def _escape_attr(value: str) -> str:
    """转义 role 定位器里的属性值（反斜杠与单引号）。"""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _css_signature(item: dict[str, Any]) -> str:
    """页面标识用的 CSS 签名：data-testid > id > tag.class(最多两个) > 结构路径。"""
    testid = _text(item.get("testid")).strip()
    if testid:
        return f"[data-testid='{_escape_attr(testid)}']"
    ident = _text(item.get("id")).strip()
    if ident:
        return f"#{ident}"
    tag = _text(item.get("tag")).strip().lower() or "*"
    classes = [name for name in _text(item.get("classes")).split() if name][:2]
    if classes:
        return tag + "".join(f".{name}" for name in classes)
    structural = _text(item.get("structural")).strip()
    return structural or tag


def _locator_choices(item: dict[str, Any]) -> list[tuple[int, str, list[str]]]:
    """按 stable_score 从高到低给出该元素的候选 locator（含打分原因）。

    role+name 90 / data-testid 85 / id 80 / text 70 / name 属性 65 / class 50 /
    结构路径 20（计划书 7.2 节）。重复的 locator 只保留第一次出现。
    """
    role = _item_role(item)
    name = _accessible_name(item)
    text = _text(item.get("text")).strip()
    testid = _text(item.get("testid")).strip()
    ident = _text(item.get("id")).strip()
    name_attr = _text(item.get("name")).strip()
    classes = [value for value in _text(item.get("classes")).split() if value]
    structural = _text(item.get("structural")).strip()

    choices: list[tuple[int, str, list[str]]] = []
    if role and name:
        choices.append(
            (
                STABLE_SCORE_ROLE_NAME,
                f"role={role}[name='{_escape_attr(name)}']",
                ["role", "accessible_name"],
            )
        )
    if testid:
        choices.append(
            (
                STABLE_SCORE_TESTID,
                f"css=[data-testid='{_escape_attr(testid)}']",
                ["data-testid"],
            )
        )
    if ident:
        choices.append((STABLE_SCORE_ID, f"css=#{ident}", ["id"]))
    if text:
        choices.append((STABLE_SCORE_TEXT, f"text={text}", ["text"]))
    if name_attr:
        choices.append(
            (
                STABLE_SCORE_NAME_ATTR,
                f"css=[name='{_escape_attr(name_attr)}']",
                ["name_attr"],
            )
        )
    if classes:
        choices.append((STABLE_SCORE_CLASS, f"css={_css_signature(item)}", ["class"]))
    if structural:
        choices.append(
            (STABLE_SCORE_STRUCTURAL, f"css={structural}", ["structural"])
        )

    unique: list[tuple[int, str, list[str]]] = []
    seen: set[str] = set()
    for choice in choices:
        if choice[1] in seen:
            continue
        seen.add(choice[1])
        unique.append(choice)
    return unique


def _stable_score(item: dict[str, Any]) -> int:
    """元素的首选 stable_score；没有任何可用定位信息时为 0。"""
    choices = _locator_choices(item)
    return choices[0][0] if choices else 0


def _frame_host(url: str) -> str:
    """取 URL 的 host；解析失败返回空串。"""
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001 - 录制旁路，忽略解析失败
        return ""


def _same_origin(page_url: str, frame_url: str) -> bool | None:
    """主文档与帧是否同源；任一侧缺 URL 时返回 None（未知）。"""
    try:
        left, right = urlparse(page_url), urlparse(frame_url)
    except Exception:  # noqa: BLE001
        return None
    if not left.hostname or not right.hostname:
        return None
    return (left.scheme, left.hostname, left.port) == (
        right.scheme,
        right.hostname,
        right.port,
    )


def build_frames(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """ai_context.frames：每层 iframe 的 URL、同源判定与选择器数量。"""
    page_url = _text(snapshot.get("url"))
    frames: list[dict[str, Any]] = []
    for index, iframe in enumerate(snapshot.get("iframes") or []):
        if not isinstance(iframe, dict):
            continue
        frame_url = _text(iframe.get("url"))
        selectors = iframe.get("visible_selectors") or []
        frames.append(
            {
                "index": index,
                "url": frame_url,
                "host": _frame_host(frame_url),
                "same_origin": _same_origin(page_url, frame_url),
                "selector_count": len(selectors) if isinstance(selectors, list) else 0,
            }
        )
    return frames


def build_candidates(
    snapshot: dict[str, Any],
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """把主文档 + iframe 的可见元素收敛成去重后的候选清单。

    每项含 tag/text/role/id/classes/placeholder/css_selector/stable_score/reasons
    以及首选 locator 与 fallbacks（计划书 7.2 节）。
    """
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(item: Any, frame_index: int | None, frame_url: str) -> None:
        if len(candidates) >= limit or not isinstance(item, dict):
            return
        choices = _locator_choices(item)
        if not choices:
            return
        score, locator, reasons = choices[0]
        key = f"{frame_index}|{locator}"
        if key in seen:
            return
        seen.add(key)
        candidates.append(
            {
                "frame_index": frame_index,
                "frame_url": frame_url,
                "tag": _text(item.get("tag")),
                "role": _item_role(item),
                "testid": _text(item.get("testid")),
                "id": _text(item.get("id")),
                "classes": _text(item.get("classes")),
                "name": _text(item.get("name")),
                "type": _text(item.get("type")),
                "placeholder": _text(item.get("placeholder")),
                "text": _text(item.get("text")),
                "css_selector": _css_signature(item),
                "locator": locator,
                "fallbacks": [choice[1] for choice in choices[1:]],
                "stable_score": score,
                "reasons": reasons,
                "visible": bool(item.get("visible", True)),
            }
        )

    for item in snapshot.get("visible_selectors") or []:
        add(item, None, "")
    for index, iframe in enumerate(snapshot.get("iframes") or []):
        if not isinstance(iframe, dict):
            continue
        frame_url = _text(iframe.get("url"))
        for item in iframe.get("visible_selectors") or []:
            add(item, index, frame_url)

    candidates.sort(key=lambda entry: (-entry["stable_score"], entry["frame_index"] or -1))
    return candidates


def _suggested_action(candidate: dict[str, Any]) -> dict[str, Any] | None:
    """按元素类型给出一条动作草稿（button/input → click/fill，select → select）。"""
    tag = candidate.get("tag", "")
    role = candidate.get("role", "")
    if role in {"button", "link", "menuitem", "tab", "option"} or tag in {
        "button",
        "a",
    }:
        action = "click"
    elif role == "combobox" or tag == "select":
        action = "select"
    elif role in {"textbox"} or tag in {"input", "textarea"}:
        action = "fill"
    else:
        return None

    target: dict[str, Any] = {"locator": candidate["locator"]}
    if candidate.get("fallbacks"):
        target["fallbacks"] = list(candidate["fallbacks"])
    host = _frame_host(candidate.get("frame_url", ""))
    if host:
        target["frame"] = {"url_contains": host}
    step: dict[str, Any] = {"action": action, "target": target}
    if action == "fill":
        step["value"] = ""
    if action == "select":
        step["option_label"] = ""
    return step


def build_suggested_actions(
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 stable_score 门槛给出动作草稿（低于 65 的只保留在 candidates 里）。"""
    actions: list[dict[str, Any]] = []
    for candidate in candidates:
        if candidate.get("stable_score", 0) < STABLE_SCORE_PRIMARY_THRESHOLD:
            continue
        action = _suggested_action(candidate)
        if action is not None:
            actions.append(action)
    return actions


def _context_warnings(
    snapshot: dict[str, Any],
    candidates: list[dict[str, Any]],
    frames: list[dict[str, Any]],
) -> list[str]:
    """ai_context.warnings：录制质量提示，帮助 AI 判断草稿可信度。"""
    warnings: list[str] = []
    main_count = sum(1 for item in candidates if item.get("frame_index") is None)
    if main_count == 0 and frames:
        warnings.append("主文档没有可见交互元素，候选全部来自 iframe")
    if not candidates:
        warnings.append("没有采集到可见交互元素，草稿只保留域名条件，请人工补 DOM 签名")
    for frame in frames:
        if frame.get("same_origin") is False:
            warnings.append(
                f"iframe {frame.get('host') or frame.get('url')} 跨域，"
                "nodriver 后端下定位/点击会降级为 cross_origin_frame"
            )
    weak = [
        item
        for item in candidates
        if item.get("stable_score", 0) <= STABLE_SCORE_CLASS
    ]
    if weak:
        warnings.append(
            f"{len(weak)} 个候选只有 class/结构路径可选（stable_score<=50），"
            "建议补 data-testid 或 role+name"
        )
    return warnings


def build_ai_context(snapshot: dict[str, Any]) -> dict[str, Any]:
    """生成 ai_context.json 内容（frames / candidates / suggested_actions / warnings）。"""
    page_url = _text(snapshot.get("url"))
    title = _text(snapshot.get("title"))
    frames = build_frames(snapshot)
    candidates = build_candidates(snapshot)
    return {
        "version": 1,
        "url": page_url,
        "title": title,
        "hostname": _frame_host(page_url),
        "frames": frames,
        "candidates": candidates,
        "suggested_actions": build_suggested_actions(candidates),
        "warnings": _context_warnings(snapshot, candidates, frames),
    }


def build_candidate_rule(snapshot: dict[str, Any]) -> dict[str, Any]:
    """生成 Action Rules v2 草稿 dict（默认禁用，schema_version=2）。

    结构（计划书 7.2 节）：

    - 顶层 domain_patterns / dom_signatures 继续输出 v1 兼容形态（主文档字符串
      选择器，最多 5 条），旧工具仍可读；
    - match 给出 v2 匹配条件：域名、iframe 帧 URL、帧内 DOM 签名（dict 形态）；
    - actions 为空数组，等待 AI 依据 ai_context.suggested_actions 补全；
    - metadata.author=recorder、status=draft、source=recording。

    所有选择器来自录制产物并去重；主文档与帧内选择器按 stable_score 取前 5。
    """
    url = str(snapshot.get("url", "") or "")
    hostname = _frame_host(url)
    candidates = build_candidates(snapshot)

    main_signatures: list[str] = []
    frame_signatures: list[dict[str, str]] = []
    seen_main: set[str] = set()
    seen_frame: set[str] = set()
    for candidate in candidates:
        css = candidate.get("css_selector", "")
        if not css:
            continue
        if candidate.get("frame_index") is None:
            if len(main_signatures) >= 5 or css in seen_main:
                continue
            seen_main.add(css)
            main_signatures.append(css)
        else:
            if len(frame_signatures) >= 5 or css in seen_frame:
                continue
            seen_frame.add(css)
            frame_signatures.append(
                {"frame_locator": "iframe", "element_locator": css}
            )

    frame_urls: list[str] = []
    for frame in build_frames(snapshot):
        host = frame.get("host") or frame.get("url") or ""
        if host and host not in frame_urls:
            frame_urls.append(host)

    name = f"{hostname}-draft" if hostname else "unknown-draft"
    return {
        "name": name,
        "enabled": False,
        "priority": 0,
        "schema_version": 2,
        # v1 兼容形态（主文档选择器），保留给旧工具与旧加载路径
        "domain_patterns": [hostname] if hostname else [],
        "dom_signatures": main_signatures,
        "match": {
            "domain_patterns": [hostname] if hostname else [],
            "frame_urls": frame_urls,
            "dom_signatures": frame_signatures,
            "min_score": 70,
        },
        "actions": [],
        "on_error": "fallback",
        "module": "",
        "function": "",
        "requires_sms": False,
        "metadata": {
            "author": "recorder",
            "status": "draft",
            "source": "recording",
            "recorded_url": url,
            "version": 1,
        },
    }


def _build_all_dom_html(snapshot: dict[str, Any]) -> str:
    """拼合主页面 + 所有 iframe html，生成 all_dom.html 供人工检索选择器。"""
    parts: list[str] = []
    main_html = str(snapshot.get("html", "") or "")
    if main_html:
        parts.append(
            f"<!-- === MAIN PAGE: {snapshot.get('url', '')} === -->\n{main_html}"
        )
    for i, iframe in enumerate(snapshot.get("iframes") or []):
        iframe_url = iframe.get("url", "")
        iframe_html = str(iframe.get("html", "") or "")
        if iframe_html:
            parts.append(f"<!-- === IFRAME[{i}]: {iframe_url} === -->\n{iframe_html}")
    return "\n\n".join(parts)


def _write_text_safe(path: Path, text: str) -> None:
    """防御式写文本文件。"""
    try:
        path.write_text(text, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制写文件失败 path={} error={}", path, exc)


def _write_json_safe(path: Path, data: Any) -> None:
    """防御式写 JSON 文件。"""
    try:
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制写 JSON 失败 path={} error={}", path, exc)


async def record_page_artifacts(
    page: DriverPage,
    *,
    hostname: str | None = None,
    phase: str = "before",
    recording_dir: Path | None = None,
    take_screenshot: bool = True,
) -> Path | None:
    """录制编排：采集快照并落盘 DOM/摘要/候选规则/截图。绝不抛异常。

    - recording_dir 为 None 时按 hostname 自动构建。
    - phase=="before" 使用 pause 前截图名，否则使用 resume 后截图名。
    - 返回录制目录；完全失败时返回 None。
    """
    try:
        rec_dir = recording_dir
        if rec_dir is None:
            rec_dir = build_recording_dir(hostname)
        else:
            try:
                rec_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                logger.warning("录制创建目录失败 dir={} error={}", rec_dir, exc)
    except Exception as exc:  # noqa: BLE001 - 目录都建不出来则放弃
        logger.warning("录制初始化目录失败 error={}", exc)
        return None

    try:
        snapshot = await capture_dom_snapshot(page)
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制采集快照失败 error={}", exc)
        snapshot = {
            "url": "",
            "title": "",
            "html": "",
            "visible_selectors": [],
            "top_text": "",
        }

    try:
        _write_text_safe(
            rec_dir / AUTOMATION_RECORDING_PAGE_URL_NAME,
            str(snapshot.get("url", "") or ""),
        )
        _write_text_safe(
            rec_dir / AUTOMATION_RECORDING_TITLE_NAME,
            str(snapshot.get("title", "") or ""),
        )
        _write_json_safe(rec_dir / AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME, snapshot)
        _write_json_safe(
            rec_dir / AUTOMATION_RECORDING_DOM_SUMMARY_NAME,
            build_dom_summary(snapshot),
        )
        _write_json_safe(
            rec_dir / AUTOMATION_RECORDING_CANDIDATE_RULE_NAME,
            build_candidate_rule(snapshot),
        )
        _write_json_safe(
            rec_dir / AUTOMATION_RECORDING_AI_CONTEXT_NAME,
            build_ai_context(snapshot),
        )
        # all_dom.html：主页面 + 所有 iframe html 拼合，方便人工检索选择器
        _write_text_safe(
            rec_dir / AUTOMATION_RECORDING_ALL_DOM_NAME,
            _build_all_dom_html(snapshot),
        )
        _write_text_safe(
            rec_dir / AUTOMATION_RECORDING_NOTES_NAME,
            _NOTES_TEMPLATE.format(
                page_url=AUTOMATION_RECORDING_PAGE_URL_NAME,
                title=AUTOMATION_RECORDING_TITLE_NAME,
                dom_snapshot=AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME,
                dom_summary=AUTOMATION_RECORDING_DOM_SUMMARY_NAME,
                candidate_rule=AUTOMATION_RECORDING_CANDIDATE_RULE_NAME,
                ai_context=AUTOMATION_RECORDING_AI_CONTEXT_NAME,
                screenshot_before=AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME,
                screenshot_after=AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("录制写产物失败 error={}", exc)

    if take_screenshot:
        screenshot_name = (
            AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME
            if phase == "before"
            else AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME
        )
        try:
            await page.screenshot(path=str(rec_dir / screenshot_name))
        except Exception as exc:  # noqa: BLE001 - 截图失败不阻断
            logger.warning("录制截图失败 error={}", exc)

    try:
        logger.info("自动化录制已保存 dir={} hostname={}", rec_dir, hostname)
    except Exception:  # noqa: BLE001
        pass

    return rec_dir
