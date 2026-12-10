"""访问编排（计划书 §2.2 C1 / §2.3 资产表 / §4.3 VisitHost）。

perform_page_visit_sequence 从 libs/KunScan.py 平移而来，只依赖：

- 浏览器驱动契约 libs/browser_driver/contract.py 的 DriverContext / DriverPage
  （既不依赖 Playwright，也不依赖 nodriver，也不依赖 PySide6）；
- host.runPageAutomationAfterReady(...) 与 host._activeTraceDir /
  host._lastSimulateClickAttempted / host._lastAutomationElapsedSeconds
  三个属性（全部用 getattr 兜底，便于服务层用轻量 Host 实现）；
- 显式传入的任务参数（scan_mode / device / outbound_ip / report_path）。

为了让 GUI 侧既有 monkeypatch 测试（tests/test_visit_sequence.py）继续生效，
导航与可取消 sleep 收进可注入的 VisitDeps：KunScan 适配器在调用时把当前模块
命名空间的实现注入进来，服务层使用本模块的默认实现。

本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from config.configs import (
    DEFAULT_ASYNC_SLEEP_STEP_SECONDS,
    MIN_ASYNC_SLEEP_STEP_SECONDS,
    PAGE_GOTO_TIMEOUT_MS,
    TEST_MODE_SLEEP_SECONDS,
)
from libs import trace_artifacts
from libs.browser_driver.contract import DriverContext, DriverPage
from libs.task_report import append_task_report_record, make_task_report_record

__all__ = [
    "VisitDeps",
    "async_task_sleep",
    "goto_page_until_stable",
    "normalize_target_url",
    "perform_page_visit_sequence",
]


async def async_task_sleep(
    seconds,
    cancel_event=None,
    step=DEFAULT_ASYNC_SLEEP_STEP_SECONDS,
):
    """异步可取消 sleep，避免关闭程序时任务还卡在长时间等待里。

    这是引擎级通用实现（原 KunScan.async_task_sleep 下沉而来）：按 step 切片等待，
    每片开始前检查取消事件；被取消返回 False，正常等待结束返回 True。
    """
    remaining = max(0.0, float(seconds or 0))
    step = max(
        MIN_ASYNC_SLEEP_STEP_SECONDS, float(step or DEFAULT_ASYNC_SLEEP_STEP_SECONDS)
    )
    while remaining > 0:
        if cancel_event is not None and cancel_event.is_set():
            return False
        delay = min(step, remaining)
        await asyncio.sleep(delay)
        remaining -= delay
    return cancel_event is None or not cancel_event.is_set()


def normalize_target_url(value, *, for_input: bool = False):
    """从用户粘贴的混合文本中提取第一个 http/https 链接。

    for_input=True 时用于输入框实时变更：只处理 None: 前缀/重复粘贴等明确污染，
    不裁剪末尾英文 . 和 ,，避免用户正在输入域名、路径或查询参数时字符被立即删掉。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"https?://[^\s\"'<>，。；、]+", text, re.IGNORECASE)
    if not match:
        return text
    url = match.group(0)
    next_match = re.search(r"https?://", url[1:], re.IGNORECASE)
    if next_match:
        url = url[: next_match.start() + 1]
    if not for_input:
        url = url.rstrip(".,;，。；、")
    return url


def _is_iframe_wrapper_url(url: str) -> bool:
    """检测是否为 visit.*.cn 客服系统的外层包装页（带 ?d= 参数的伪装新闻页）。

    这类页面特征：随机域名 + ?d=<base62编码路径>，外层 JS 延迟 ~1.2s 创建 iframe
    指向 visit.*.cn 客服系统。iframe 内 WebSocket 长连接会阻止 networkidle 到达，
    因此需要用 domcontentloaded 替代 networkidle 作为导航完成条件。
    """
    try:
        parsed = urlsplit(url)
        query = parsed.query
        d_value = ""
        for part in query.split("&"):
            key, _, value = part.partition("=")
            if key == "d":
                d_value = value
                break
        if not d_value:
            return False
        # 包装页 d 参数特征：base62 字符 + 下划线(域名分隔) + 斜杠(路径分隔)
        if len(d_value) < 10 or "_" not in d_value or "/" not in d_value:
            return False
        # 排除常见非包装页的 d 参数（纯数字、UUID 等）
        if re.fullmatch(r"[0-9a-fA-F\-]+", d_value):
            return False
        return True
    except Exception:
        return False


async def goto_page_until_stable(page: DriverPage, url, cancel_event=None):
    """用 domcontentloaded 作为主导航完成条件。

    之前使用 networkidle 会被 WebSocket/长轮询/SSE 等长连接阻塞（最长 120s 超时），
    改为 domcontentloaded 保证 HTML 解析完成即可继续，后续由
    wait_page_ready_for_automation 确保 body 可见和基本资源加载。

    返回值保持与迁移前一致（契约 navigate() 无响应对象，始终返回 None）；
    导航失败由后端抛 DriverError，沿用调用方的既有异常处理。
    """
    if cancel_event is not None and cancel_event.is_set():
        return

    cleaned_url = normalize_target_url(url)
    is_wrapper = _is_iframe_wrapper_url(cleaned_url)

    logger.info("页面开始跳转，等待 domcontentloaded: {}", cleaned_url)
    await page.navigate(
        cleaned_url, wait_until="domcontentloaded", timeout_ms=PAGE_GOTO_TIMEOUT_MS
    )

    if is_wrapper:
        # 外层 JS 延迟 ~1.2s 创建 iframe，等待包装页 iframe 出现
        try:
            await page.wait_for_selector(
                "#pf, #chatFrame, #frm iframe", state="attached", timeout_ms=10000
            )
            logger.info("客服包装页 iframe 已出现")
        except Exception:
            logger.info("客服包装页 iframe 等待超时，继续执行")
        await async_task_sleep(3, cancel_event)

    logger.info("页面导航等待完成: {}", page.url)


@dataclass(frozen=True, slots=True)
class VisitDeps:
    """访问编排的外部协作者；None 表示使用本模块默认实现。

    GUI 适配器会注入 KunScan 模块命名空间里的 goto_page_until_stable /
    async_task_sleep，保证既有 monkeypatch 注入点继续生效；服务层不传即为
    引擎默认实现（同样 Qt 无关）。
    """

    goto_page: Callable[..., Awaitable[Any]] | None = None
    sleep: Callable[..., Awaitable[bool]] | None = None


DEFAULT_VISIT_DEPS = VisitDeps()


async def _goto_page(deps: VisitDeps, page: DriverPage, url, cancel_event=None):
    """按注入的依赖选择导航实现：GUI 传自己的 goto，服务层走引擎默认实现。"""
    if deps.goto_page is not None:
        return await deps.goto_page(page, url, cancel_event)
    return await goto_page_until_stable(page, url, cancel_event)


async def _sleep(deps: VisitDeps, seconds, cancel_event=None) -> bool:
    """按注入的依赖选择可取消 sleep：GUI 传自己的实现，服务层走引擎默认实现。"""
    if deps.sleep is not None:
        return await deps.sleep(seconds, cancel_event)
    return await async_task_sleep(seconds, cancel_event)


async def perform_page_visit_sequence(
    host,
    context: DriverContext,
    page: DriverPage,
    url,
    link_count,
    low_remain,
    high_remain,
    tag,
    save_img,
    captcha_config,
    auto_reply_config=None,
    cancel_event=None,
    scan_mode="wechat",
    device=None,
    outbound_ip="",
    report_path=None,
    *,
    deps: VisitDeps | None = None,
):
    """按配置执行访问次数和停留时间，确保扫码 1 次时只打开/访问 1 次。

    函数保持与 libs/KunScan.py 旧实现完全一致的入参顺序与语义；任务级状态
    通过 host 的 getattr 兜底读取，报告与 trace 目录仍按显式入参落盘。
    """
    active_deps = deps or DEFAULT_VISIT_DEPS
    if cancel_event is not None and cancel_event.is_set():
        return False
    visit_count = max(1, int(link_count or 1))
    low_remain = int(low_remain or 0)
    high_remain = int(high_remain or low_remain)
    if low_remain > high_remain:
        low_remain, high_remain = high_remain, low_remain

    if low_remain == 0:
        trace_artifacts.set_page_trace_dir(page, getattr(host, "_activeTraceDir", None))
        await _goto_page(active_deps, page, url, cancel_event)
        await page.evaluate('document.title = "测试";')
        await host.runPageAutomationAfterReady(
            page, captcha_config, auto_reply_config, cancel_event, dwell_seconds=None
        )
        while not (cancel_event is not None and cancel_event.is_set()):
            if not await async_task_sleep(TEST_MODE_SLEEP_SECONDS, cancel_event):
                break
        return not (cancel_event is not None and cancel_event.is_set())

    for visit_index in range(visit_count):
        current_page = page if visit_index == 0 else await context.new_page()
        trace_artifacts.set_page_trace_dir(
            current_page, getattr(host, "_activeTraceDir", None)
        )
        count_link = visit_index + 1
        logger.info(f"---------当前扫码次数:{count_link}---------")
        stay_seconds = random.randint(low_remain, high_remain)
        logger.info(f"####本次停留时间:{stay_seconds}秒######")
        await _goto_page(active_deps, current_page, url, cancel_event)
        if tag:
            await current_page.evaluate(f'document.title = "{tag}";')
        automation_ok = await host.runPageAutomationAfterReady(
            current_page,
            captcha_config,
            auto_reply_config,
            cancel_event,
            dwell_seconds=stay_seconds,
        )
        if not automation_ok:
            await current_page.close()
            return False
        if save_img and visit_index == 0:
            if str(save_img).lower().endswith((".jpg", ".jpeg")):
                await current_page.screenshot(path=save_img, type="jpeg", quality=80)
            else:
                await current_page.screenshot(path=save_img)
        if report_path:
            append_task_report_record(
                report_path,
                make_task_report_record(
                    tag=tag,
                    url=url,
                    scan_mode=scan_mode,
                    dwell_seconds=stay_seconds,
                    clicked=bool(getattr(host, "_lastSimulateClickAttempted", False)),
                    auto_clicked=bool(
                        getattr(host, "_lastSimulateClickAttempted", False)
                    ),
                    user_agent=(device or {}).get("userAgent", ""),
                    scan_count=count_link,
                    outbound_ip=outbound_ip,
                    auto_captcha=bool(getattr(captcha_config, "enabled", False)),
                ),
            )
        automation_elapsed = getattr(host, "_lastAutomationElapsedSeconds", 0) or 0
        remaining_stay_seconds = max(0, stay_seconds - int(automation_elapsed))
        if remaining_stay_seconds and not await _sleep(
            active_deps, remaining_stay_seconds, cancel_event
        ):
            await current_page.close()
            return False
        if cancel_event is not None and cancel_event.is_set():
            await current_page.close()
            return False
        await current_page.close()
        if visit_index < visit_count - 1:
            logger.info("刷新成功")
            if not await _sleep(active_deps, 0.1, cancel_event):
                return False
    return True
