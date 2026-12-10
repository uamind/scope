"""页面签名采集与自动化规则匹配（v1 兼容 + Action Rules v2 六维计分）。

白屏检测通过后：先采集页面签名（域名 / URL / 标题 / DOM 特征 / 帧 URL / 正文），
再按 priority + score 选出唯一最佳匹配的自动化规则。

计分口径（计划书 4.3 节）：

| 维度 | 分值 | 规则字段 |
|---|---|---|
| 域名命中 | +60 | match.domain_patterns（v1 顶层字段已由 T1 归一化进 match） |
| URL 命中 | +20 | match.url_patterns（仅 v2） |
| 标题命中 | +10 | match.title_patterns（仅 v2） |
| 帧 URL 命中 | +15 | match.frame_urls（仅 v2，子串、大小写不敏感） |
| 每个 DOM 签名命中 | +10 | match.dom_signatures（v1/v2 相同） |
| 每个正文关键字命中 | +5 | match.text_any（仅 v2） |

设计约束：

- v1 规则只按「域名 + DOM 签名」计分，保持既有行为零漂移；v2 规则才计入
  url / title / frame_urls / text_any 四个维度（计划书 4.9：现有 3 条 v1 规则
  零改动可加载）。
- match_automation_rule 只考虑 is_actionable、未被 require_all_signatures 淘汰、
  score > 0 且 score 达到 rule.min_score 的规则（v1 缺省门槛 1，v2 缺省 60）。
- collect_page_signature 对每个字段单独防御，单字段失败不影响整体采集，函数整体
  绝不抛异常；score_rule / score_rule_detail / score_rule_v2 / match_automation_rule
  为纯同步函数，同样绝不抛异常（非法正则按未命中处理）。
- 最终排序：priority 为主键（DESC），score 为次键（DESC），再以原始顺序稳定
  （完全相同则首个胜出）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from libs.automation_models import AutomationRule, PageSignature
from libs.browser_driver.contract import DriverPage
from libs.logtools import logger

# 计分表（计划书 4.3 节）
_DOMAIN_SCORE = 60
_URL_SCORE = 20
_TITLE_SCORE = 10
_FRAME_URL_SCORE = 15
_DOM_SIGNATURE_SCORE = 10
_TEXT_ANY_SCORE = 5

# 契约没有 title() / query_selector() / frame_locator()：统一改走 evaluate。
# 参数按计划书 §4.3 以单个对象传入（evaluate(js, arg=...)），脚本用函数形态。
_DOCUMENT_TITLE_SCRIPT = "() => document.title"
_SELECTOR_COUNT_SCRIPT = "(arg) => document.querySelectorAll(arg.selector).length"
_FRAME_SELECTOR_COUNT_SCRIPT = r"""
(arg) => {
  let count = 0;
  const frames = Array.from(document.querySelectorAll(arg.frame_locator));
  for (const frame of frames) {
    try {
      const doc = frame.contentDocument;
      if (doc && doc.querySelectorAll(arg.element_locator).length > 0) count += 1;
    } catch (e) {}
  }
  return count;
}
"""


def _sig_key(sig: str | dict) -> str:
    """把签名转为用于去重和匹配的字符串 key。

    字符串直接返回；frame_locator dict 拼接为 "frame_locator>>element_locator"。
    """
    if isinstance(sig, str):
        return sig
    if isinstance(sig, dict):
        return f"{sig.get('frame_locator', '')}>>>{sig.get('element_locator', '')}"
    return ""


def _match_list(rule: AutomationRule, name: str) -> list[Any]:
    """读取规则的某个匹配维度（优先 match，回退顶层 v1 字段）。"""
    match = getattr(rule, "match", None)
    value = getattr(match, name, None) if match is not None else None
    if isinstance(value, list):
        return value
    legacy = getattr(rule, name, None)
    if isinstance(legacy, list):
        return legacy
    return []


def _frame_urls(signature: PageSignature) -> list[str]:
    """收集当前页面的子帧 URL（含跨域占位帧），用于 frame_urls 计分。

    PageSignature.iframe_info 由 collect_page_signature 从 page.frames() 采集；
    未来若模型新增 frame_urls 字段，这里自动兼容。
    """
    urls: list[str] = []
    for item in getattr(signature, "iframe_info", None) or []:
        if isinstance(item, dict):
            url = item.get("url")
            if isinstance(url, str) and url:
                urls.append(url)
    extra = getattr(signature, "frame_urls", None)
    if isinstance(extra, list):
        urls.extend(url for url in extra if isinstance(url, str) and url)
    return urls


def _any_regex(patterns: list[Any], value: str) -> bool:
    """任一正则以 re.search（大小写不敏感）命中 value；非法正则按未命中处理。"""
    if not value:
        return False
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern:
            continue
        try:
            if re.search(pattern, value, re.IGNORECASE):
                return True
        except re.error as exc:
            logger.debug(f"正则 {pattern!r} 非法，按未命中处理：{exc}")
        except Exception as exc:  # noqa: BLE001 - 兜底防御
            logger.debug(f"正则 {pattern!r} 匹配异常，按未命中处理：{exc}")
    return False


@dataclass(frozen=True)
class RuleScore:
    """一条规则对页面签名的计分明细（explain / trace / 排障共用）。"""

    domain: int = 0
    url: int = 0
    title: int = 0
    frame: int = 0
    dom: int = 0
    text: int = 0
    total: int = 0
    # require_all_signatures=true 时缺失的第一个签名；非空表示该规则被淘汰
    rejected: str = ""
    matched_signatures: tuple[str, ...] = ()
    matched_text_any: tuple[str, ...] = ()

    @property
    def rejected_by_require_all(self) -> bool:
        return bool(self.rejected)

    def as_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "url": self.url,
            "title": self.title,
            "frame": self.frame,
            "dom": self.dom,
            "text": self.text,
            "total": self.total,
            "rejected": self.rejected,
            "matched_signatures": list(self.matched_signatures),
            "matched_text_any": list(self.matched_text_any),
        }


def _score_components(
    signature: PageSignature,
    rule: AutomationRule,
    *,
    include_v2: bool,
) -> RuleScore:
    """计算六维计分明细；include_v2=False 时只计域名与 DOM（v1 口径）。"""
    hostname = signature.hostname or ""
    dom_patterns = _match_list(rule, "domain_patterns")
    domain = _DOMAIN_SCORE if _any_regex(dom_patterns, hostname) else 0

    matched: set[str] = {
        key
        for key in (
            _sig_key(sig) for sig in (signature.matched_selectors or [])
        )
        if key
    }
    rule_sigs: list[str] = []
    for sig in _match_list(rule, "dom_signatures"):
        key = _sig_key(sig)
        if key and key not in rule_sigs:
            rule_sigs.append(key)
    matched_sigs = tuple(key for key in rule_sigs if key in matched)
    dom = _DOM_SIGNATURE_SCORE * len(matched_sigs)

    rejected = ""
    match = getattr(rule, "match", None)
    if getattr(match, "require_all_signatures", False):
        missing = [key for key in rule_sigs if key not in matched]
        # 只声明了签名却没有一个命中，同样视为不满足全签名门槛
        if missing:
            rejected = missing[0]

    url = title = frame = text = 0
    matched_text: tuple[str, ...] = ()
    if include_v2:
        if _any_regex(_match_list(rule, "url_patterns"), signature.url or ""):
            url = _URL_SCORE
        if _any_regex(_match_list(rule, "title_patterns"), signature.title or ""):
            title = _TITLE_SCORE
        frame_urls = _frame_urls(signature)
        for needle in _match_list(rule, "frame_urls"):
            if not isinstance(needle, str) or not needle:
                continue
            if any(needle.lower() in url_item.lower() for url_item in frame_urls):
                frame = _FRAME_URL_SCORE
                break
        body = signature.top_text or ""
        hits: list[str] = []
        seen: set[str] = set()
        for needle in _match_list(rule, "text_any"):
            if not isinstance(needle, str) or not needle or needle in seen:
                continue
            seen.add(needle)
            if body and needle in body:
                hits.append(needle)
        matched_text = tuple(hits)
        text = _TEXT_ANY_SCORE * len(matched_text)

    return RuleScore(
        domain=domain,
        url=url,
        title=title,
        frame=frame,
        dom=dom,
        text=text,
        total=domain + url + title + frame + dom + text,
        rejected=rejected,
        matched_signatures=matched_sigs,
        matched_text_any=matched_text,
    )


def _is_v2(rule: AutomationRule) -> bool:
    """规则是否按 v2 口径计分（schema_version >= 2 或声明了 actions）。"""
    try:
        return bool(rule.is_v2)
    except Exception:  # noqa: BLE001 - 防御：属性缺失时按 v1 处理
        return False


def score_rule_detail(signature: PageSignature, rule: AutomationRule) -> RuleScore:
    """返回该规则的计分明细；v1 规则只含域名与 DOM 两维。绝不抛异常。"""
    try:
        return _score_components(signature, rule, include_v2=_is_v2(rule))
    except Exception as exc:  # noqa: BLE001 - 计分不得抛异常
        logger.debug(f"规则 {getattr(rule, 'name', '?')!r} 计分异常，按 0 处理：{exc}")
        return RuleScore()


def score_rule_v2(signature: PageSignature, rule: AutomationRule) -> int:
    """强制按 v2 六维口径计分（忽略规则版本，供 explain / 测试使用）。"""
    try:
        return _score_components(signature, rule, include_v2=True).total
    except Exception as exc:  # noqa: BLE001 - 计分不得抛异常
        logger.debug(f"规则 {getattr(rule, 'name', '?')!r} v2 计分异常：{exc}")
        return 0


def score_rule(signature: PageSignature, rule: AutomationRule) -> int:
    """计算单条规则对页面签名的匹配得分（v1 口径见模块 docstring）。

    - v1：域名命中 +60，每个命中的 dom_signatures +10；
    - v2：v1 两维之外再加 url +20 / title +10 / frame_urls +15 / text_any 每命中 +5。

    绝不抛异常。
    """
    return score_rule_detail(signature, rule).total


def _min_score(rule: AutomationRule) -> int:
    """规则生效门槛；v1 缺省 1、v2 缺省 60（T1 已在模型中落默认值）。"""
    try:
        return int(rule.min_score)
    except Exception:  # noqa: BLE001 - 防御：异常时按 v1 门槛
        return 1


async def collect_page_signature(
    page: DriverPage,
    rules: list[AutomationRule] | None = None,
    *,
    top_text_limit: int = 500,
) -> PageSignature:
    """采集页面签名（域名 / URL / 标题 / DOM 特征 / 帧 URL / 正文）。

    参数：
        page: 浏览器驱动契约的 DriverPage（只调用 contract.py 声明的方法）。
        rules: 候选规则；用于决定需要探测哪些 DOM 选择器。None 时不探测，
            matched_selectors 为空列表。
        top_text_limit: 可见正文截断长度（text_any 计分只看这段正文）。

    返回：
        PageSignature。任何灾难性失败都会回退为尽量填充的签名，绝不抛异常。
    """
    url = ""
    hostname = ""
    title = ""
    top_text = ""
    matched_selectors: list[str] = []
    iframe_info: list[dict[str, Any]] = []

    try:
        # url —— 属性/特性，非协程，但仍防御
        try:
            url = page.url or ""
        except Exception as exc:  # noqa: BLE001 - 单字段防御
            logger.debug(f"采集 url 失败：{exc}")
            url = ""

        # hostname —— 从 url 解析并小写
        try:
            hostname = (urlparse(url).hostname or "").lower()
        except Exception as exc:  # noqa: BLE001 - 单字段防御
            logger.debug(f"解析 hostname 失败：{exc}")
            hostname = ""

        # title —— 契约无 title()，用 evaluate 读 document.title
        try:
            title = await page.evaluate(_DOCUMENT_TITLE_SCRIPT)
            if not isinstance(title, str):
                title = ""
        except Exception as exc:  # noqa: BLE001 - 单字段防御
            logger.debug(f"采集 title 失败：{exc}")
            title = ""

        # top_text —— 可见正文截断
        try:
            raw_text = await page.evaluate(
                "() => document.body ? document.body.innerText : ''"
            )
            if isinstance(raw_text, str):
                top_text = raw_text[:top_text_limit]
            else:
                top_text = ""
        except Exception as exc:  # noqa: BLE001 - 单字段防御
            logger.debug(f"采集 top_text 失败：{exc}")
            top_text = ""

        # matched_selectors —— 探测所有可执行规则 dom_signatures 的并集
        if rules:
            seen: set[str] = set()
            sig_queue: list[str | dict] = []
            for rule in rules:
                if not rule.is_actionable:
                    continue
                for sig in rule.dom_signatures:
                    key = _sig_key(sig)
                    if key and key not in seen:
                        seen.add(key)
                        sig_queue.append(sig)
            for sig in sig_queue:
                try:
                    if isinstance(sig, dict):
                        count = await page.evaluate(
                            _FRAME_SELECTOR_COUNT_SCRIPT,
                            arg={
                                "frame_locator": str(sig.get("frame_locator", "")),
                                "element_locator": str(sig.get("element_locator", "")),
                            },
                        )
                    else:
                        count = await page.evaluate(
                            _SELECTOR_COUNT_SCRIPT, arg={"selector": sig}
                        )
                    if int(count or 0) > 0:
                        matched_selectors.append(_sig_key(sig))
                except Exception as exc:  # noqa: BLE001 - 单选择器防御
                    logger.debug(f"探测签名 {_sig_key(sig)!r} 失败：{exc}")

        # iframe_info —— best-effort（契约 frames() 是同步方法）
        try:
            frames = page.frames() or []
            for frame in frames:
                try:
                    iframe_info.append(
                        {
                            "url": getattr(frame, "url", "") or "",
                            "name": getattr(frame, "name", "") or "",
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - 单帧防御
                    logger.debug(f"采集 iframe 信息失败：{exc}")
        except Exception as exc:  # noqa: BLE001 - frames 整体防御
            logger.debug(f"枚举 frames 失败：{exc}")
            iframe_info = []
    except Exception as exc:  # noqa: BLE001 - 灾难性兜底
        logger.warning(f"采集页面签名发生未预期异常，返回已采集内容：{exc}")

    return PageSignature(
        url=url,
        hostname=hostname,
        title=title,
        matched_selectors=matched_selectors,
        top_text=top_text,
        iframe_info=iframe_info,
    )


def match_automation_rule(
    signature: PageSignature,
    rules: list[AutomationRule],
) -> AutomationRule | None:
    """从规则集中选出唯一最佳匹配规则。

    候选条件：is_actionable、未被 require_all_signatures 淘汰、score > 0 且
    score >= rule.min_score（v1 缺省 1、v2 缺省 60）。

    最终排序：priority DESC -> score DESC -> 原始顺序（稳定，首个胜出）。

    返回最佳规则；无候选则返回 None。绝不抛异常。
    """
    candidates: list[tuple[int, AutomationRule, RuleScore]] = []
    for index, rule in enumerate(rules or []):
        try:
            if not rule.is_actionable:
                continue
            detail = score_rule_detail(signature, rule)
            if detail.rejected_by_require_all:
                logger.debug(
                    f"规则 {rule.name!r} 被 require_all_signatures 淘汰："
                    f"缺少签名 {detail.rejected!r}"
                )
                continue
            threshold = _min_score(rule)
            if detail.total <= 0 or detail.total < threshold:
                logger.debug(
                    f"规则 {rule.name!r} 得分 {detail.total} 未达门槛 "
                    f"{threshold}，跳过"
                )
                continue
            candidates.append((index, rule, detail))
        except Exception as exc:  # noqa: BLE001 - 单规则防御
            logger.debug(f"评估规则 {getattr(rule, 'name', '?')!r} 异常，跳过：{exc}")

    if not candidates:
        logger.debug("无规则命中页面签名。")
        return None

    # priority DESC, score DESC, 原始顺序 ASC（稳定）
    scored = sorted(candidates, key=lambda item: (-item[1].priority, -item[2].total, item[0]))

    best_rule = scored[0][1]
    best = scored[0][2]
    logger.info(
        f"命中自动化规则 {best_rule.name!r}"
        f"(priority={best_rule.priority}, score={best.total}, "
        f"min_score={_min_score(best_rule)}, domain={best.domain}, url={best.url}, "
        f"title={best.title}, frame={best.frame}, dom={best.dom}, text={best.text})"
    )
    if len(scored) > 1:
        runner_up = scored[1]
        logger.debug(
            f"次优规则 {runner_up[1].name!r}"
            f"(priority={runner_up[1].priority}, score={runner_up[2].total})"
        )

    return best_rule
