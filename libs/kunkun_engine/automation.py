"""自动化执行阶段（计划书 §2.2 C1 / §4.3）。

把 libs/KunScan.py 的 runPageAutomationAfterReady 平移为 AutomationRunner，
任务级状态全部来自 TaskContext（验证码比例、自动点击开关/比例、trace 目录、
录制开关、上一次自动化耗时与点击标记），不再读写共享 Ui_Widget 实例属性。

顺序与阈值与旧实现逐条一致：白屏等待 → 外部规则路由 → 自动验证码（比例 + 停留
阈值 + 验证码门禁）→ 自动模拟点击（同一验证码门禁 + 停留阈值）→ 收尾日志。
默认直接调用引擎实现；GUI 适配器可注入自己的协作者，保持既有 monkeypatch 语义。

页面操作只依赖浏览器驱动契约（libs/browser_driver/contract.py 的 DriverPage），
既不依赖 Playwright，也不依赖 nodriver；本模块不依赖 PySide6，也不依赖
libs.KunScan，可在无头进程安全 import。
"""

# ruff: noqa: PLE1205
# 说明：本模块沿用 loguru 的 {} 占位符风格，且 tests/test_visit_sequence.py 断言的是
# 未经格式化的消息文本（如 captcha_rate={}），因此不对 PLE1205 逐条改写。
# 页面操作的兜底 except 逐处用 inline noqa 标注（BLE001），不在此整体豁免。

from __future__ import annotations

import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from config.configs import (
    CAPTCHA_DWELL_THRESHOLD_SECONDS,
    PAGE_GOTO_TIMEOUT_MS,
    SIMULATE_CLICK_DWELL_THRESHOLD_SECONDS,
    WHITE_SCREEN_THRESHOLD,
)
from libs import trace_artifacts
from libs.automation_dispatcher import dispatch_automation_rule
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
)
from libs.automation_rule_loader import load_rules
from libs.automation_rule_matcher import collect_page_signature, match_automation_rule
from libs.browser_driver.contract import DriverPage
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.visit import async_task_sleep
from libs.simulateHuman import async_simulate_human_touch_interaction

__all__ = [
    "AutomationOutcome",
    "AutomationRunner",
    "run_automation_rule_routing",
    "wait_page_ready_for_automation",
]


async def wait_page_ready_for_automation(page: DriverPage, cancel_event=None):
    """等待页面和 iframe 尽量完整加载/正常显示，再触发验证码和自动点击。"""
    if cancel_event is not None and cancel_event.is_set():
        return False
    try:
        await page.wait_for_load_state("load", timeout_ms=PAGE_GOTO_TIMEOUT_MS)
    except Exception as e:  # noqa: BLE001 - 等待失败不阻断访问流程
        logger.info("页面 load 等待结束/超时: {}", e)
    if cancel_event is not None and cancel_event.is_set():
        return False

    try:
        # 契约用 wait_body_visible 取代 locator("body").wait_for（计划书 §4.1）。
        await page.wait_body_visible(timeout_ms=30000)
    except Exception as e:  # noqa: BLE001 - 等待失败不阻断访问流程
        logger.info("页面 body visible 等待结束/超时: {}", e)
    await async_task_sleep(2, cancel_event)

    # 白屏检测：截图像素白色占比超过阈值则等待，最长 15s（超时后仍继续处理）
    for _ in range(15):
        if cancel_event is not None and cancel_event.is_set():
            return False
        try:
            img_bytes = await page.screenshot(type="jpeg", quality=30, full_page=False)
            from io import BytesIO

            from PIL import Image

            img = Image.open(BytesIO(img_bytes)).convert("RGB")
            raw = img.tobytes()
            pixels = len(raw) // 3
            white = sum(
                1
                for i in range(0, len(raw), 3)
                if raw[i] > 240 and raw[i + 1] > 240 and raw[i + 2] > 240
            )
            ratio = white / pixels if pixels else 1.0
            if ratio < WHITE_SCREEN_THRESHOLD:
                # 白屏结束后额外等待，让 iframe/验证码有时间完成渲染
                await async_task_sleep(3, cancel_event)
                break
            logger.info("页面白屏（白色占比{:.0%}），等待中...", ratio)
        except Exception:  # noqa: BLE001 - 截图/像素统计失败按已就绪处理
            break
        await async_task_sleep(1, cancel_event)

    return not (cancel_event is not None and cancel_event.is_set())


def _resolve_dispatch_rule(
    dispatch_rule: Callable[
        [AutomationHandlerContext], Awaitable[AutomationHandlerResult]
    ]
    | None,
    handler_dispatcher: Callable[
        [AutomationHandlerContext], Awaitable[AutomationHandlerResult]
    ]
    | None,
) -> Callable[[AutomationHandlerContext], Awaitable[AutomationHandlerResult]]:
    """确定本次路由使用的分发器。

    优先级：显式 dispatch_rule > 注入的 handler 分发器（包装进新分发器）>
    默认 dispatch_automation_rule。

    handler 注入仍走新分发器的 handler 分支，因此既有 monkeypatch
    （KunScan 模块级 dispatch_automation_handler）语义保持不变，同时
    v2 规则照样进入声明式引擎。
    """
    if dispatch_rule is not None:
        return dispatch_rule
    if handler_dispatcher is None:
        return dispatch_automation_rule

    async def _dispatch_with_handler(
        context: AutomationHandlerContext,
    ) -> AutomationHandlerResult:
        return await dispatch_automation_rule(
            context, handler_dispatcher=handler_dispatcher
        )

    return _dispatch_with_handler


async def run_automation_rule_routing(
    page: DriverPage,
    captcha_config,
    cancel_event=None,
    *,
    load_rules=load_rules,
    collect_page_signature=collect_page_signature,
    match_automation_rule=match_automation_rule,
    dispatch_rule: Callable[
        [AutomationHandlerContext], Awaitable[AutomationHandlerResult]
    ]
    | None = None,
    dispatch_automation_handler: Callable[
        [AutomationHandlerContext], Awaitable[AutomationHandlerResult]
    ]
    | None = None,
    handler_context_factory=AutomationHandlerContext,
    logger=logger,
):
    """白屏完成后的外部规则识别 + 规则分发阶段。

    分发由 libs.automation_dispatcher.dispatch_automation_rule 完成：
    actions 非空走声明式引擎，否则走 Python handler，双空回退 AI 流程。

    返回 True 表示页面已被规则完整处理（或终止且不应再用 AI 重试），
    调用方应跳过传统 AI 验证码/点击流程；返回 False 表示调用方应继续
    走传统 AI 回退流程。

    注入：
    - dispatch_rule：整体替换分发器（测试/自定义路由用）；
    - dispatch_automation_handler：只替换 handler 分支（保留既有 monkeypatch
      语义，v2 规则仍进入引擎）。

    本方法对核心访问流程做强隔离：任何意外异常都会被捕获并降级为
    未处理 -> 继续 AI 回退，绝不抛出、绝不阻断访问主流程。
    """
    try:
        if cancel_event is not None and cancel_event.is_set():
            return False
        dispatcher = _resolve_dispatch_rule(dispatch_rule, dispatch_automation_handler)
        rules = load_rules()
        if not rules:
            logger.debug("无外部自动化规则，跳过规则识别")
            return False

        signature = await collect_page_signature(page, rules)
        matched = match_automation_rule(signature, rules)
        if matched is None:
            logger.info("未命中自动化规则，回退 AI 流程 hostname={}", signature.hostname)
            return False

        logger.info(
            "命中自动化规则 rule={} hostname={} matched_selectors={}",
            matched.name,
            signature.hostname,
            signature.matched_selectors,
        )
        context = handler_context_factory(
            page=page,
            rule=matched,
            signature=signature,
            captcha_config=captcha_config,
            cancel_event=cancel_event,
        )
        result = await dispatcher(context)

        if result.handled and not result.need_ai_fallback:
            logger.info("规则 {} 已完整处理页面，跳过 AI 流程", matched.name)
            return True
        if result.need_ai_fallback:
            logger.info(
                "规则 {} 需要 AI 回退 error={} detail={}",
                matched.name,
                result.error,
                result.detail,
            )
            return False
        # handled=False 且 need_ai_fallback=False：终止失败，不再浪费 AI 重试
        logger.warning("规则 {} 终止且不回退 AI error={}", matched.name, result.error)
        return True
    except Exception as exc:  # noqa: BLE001 - 规则路由失败不得阻断核心访问流程
        logger.warning("自动化规则路由异常，回退 AI 流程 error={}", exc)
        return False


@dataclass(frozen=True, slots=True)
class AutomationOutcome:
    """一轮自动化执行结果：是否成功、实际耗时（秒）、是否执行过模拟点击。"""

    ok: bool
    elapsed_seconds: int = 0
    click_attempted: bool = False


class AutomationRunner:
    """把 runPageAutomationAfterReady 的编排从 Ui_Widget 上剥离出来。

    构造参数来自 TaskContext + 验证码/自动点击配置。默认协作者都是引擎实现；
    GUI 适配器会注入 KunScan 模块命名空间里的 wait/sleep/验证码交互/规则路由，
    这样既有 monkeypatch 测试与 GUI 行为保持不变。
    """

    def __init__(
        self,
        context: TaskContext,
        *,
        captcha_config: Any = None,
        auto_reply_config: Any = None,
        logger: Any = logger,
        wait_ready: Callable[..., Awaitable[bool]] | None = None,
        sleep: Callable[..., Awaitable[bool]] | None = None,
        rule_router: Callable[..., Awaitable[bool]] | None = None,
        captcha_interaction: Callable[..., Awaitable[Any]] | None = None,
        simulate_click_interaction: Callable[..., Awaitable[Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._context = context
        self._captcha_config = captcha_config
        self._auto_reply_config = auto_reply_config
        self._logger = logger
        self._wait_ready = wait_ready
        self._sleep = sleep
        self._rule_router = rule_router
        self._captcha_interaction = captcha_interaction
        self._simulate_click_interaction = simulate_click_interaction
        self._clock = clock

    @property
    def context(self) -> TaskContext:
        """当前任务级上下文（不可变）。"""
        return self._context

    @property
    def simulateClickRate(self) -> float:
        """兼容 GUI 既有字段名：自动点击比例来自 TaskContext。"""
        return self._context.simulate_click_rate

    async def _wait_page_ready(self, page, cancel_event) -> bool:
        """等待页面就绪：GUI 注入自己的实现，服务层走引擎默认实现。"""
        if self._wait_ready is None:
            return await wait_page_ready_for_automation(page, cancel_event)
        return await self._wait_ready(page, cancel_event)

    async def _route_rules(self, page, cancel_event) -> bool:
        """规则路由：GUI 注入自己的方法，服务层走引擎默认实现。"""
        if self._rule_router is None:
            return await run_automation_rule_routing(
                page, self._captcha_config, cancel_event, logger=self._logger
            )
        return await self._rule_router(page, self._captcha_config, cancel_event)

    async def _sleep_for(self, seconds, cancel_event) -> bool:
        """可取消等待：GUI 注入自己的 async_task_sleep，服务层走引擎默认实现。"""
        if self._sleep is None:
            return await async_task_sleep(seconds, cancel_event)
        return await self._sleep(seconds, cancel_event)

    async def run_page_automation_after_ready(
        self,
        page,
        captcha_config=None,
        auto_reply_config=None,
        cancel_event=None,
        dwell_seconds=None,
    ) -> AutomationOutcome:
        """执行白屏等待 -> 规则路由 -> 自动验证码 -> 自动模拟点击的完整编排。"""
        start = self._clock()
        elapsed_seconds = 0
        click_attempted = False
        active_captcha_config = (
            captcha_config if captcha_config is not None else self._captcha_config
        )

        if not await self._wait_page_ready(page, cancel_event):
            return AutomationOutcome(False, 0, False)

        if dwell_seconds is None and self._context.record_automation:
            try:
                from urllib.parse import urlparse

                from libs.automation_recorder import record_page_artifacts

                _rec_host = ""
                try:
                    _rec_host = urlparse(getattr(page, "url", "") or "").hostname or ""
                except Exception:  # noqa: BLE001 - 仅取录制 host，失败可忽略
                    _rec_host = ""
                await record_page_artifacts(page, hostname=_rec_host, phase="before")
                try:
                    await page.pause()
                except Exception as pause_exc:  # noqa: BLE001
                    self._logger.warning("page.pause() 结束或失败 error={}", pause_exc)
            except Exception as rec_exc:  # noqa: BLE001 - 录制不得阻断访问流程
                self._logger.warning("自动化录制失败，忽略 error={}", rec_exc)

        if await self._route_rules(page, cancel_event):
            actual_elapsed = int(self._clock() - start)
            return AutomationOutcome(True, max(elapsed_seconds, actual_elapsed), False)

        async def wait_until_threshold(threshold_seconds: int) -> bool:
            nonlocal elapsed_seconds
            if dwell_seconds is None:
                return True
            wait_seconds = threshold_seconds - elapsed_seconds
            if wait_seconds <= 0:
                return True
            if not await self._sleep_for(wait_seconds, cancel_event):
                return False
            elapsed_seconds = threshold_seconds
            return True

        captcha_enabled = bool(getattr(active_captcha_config, "enabled", True))
        captcha_rate = max(0.0, min(1.0, float(self._context.captcha_rate)))
        should_run_captcha = captcha_enabled and (
            dwell_seconds is None
            or int(dwell_seconds) >= CAPTCHA_DWELL_THRESHOLD_SECONDS
        )
        if should_run_captcha:
            trace_artifacts.set_page_trace_dir(page, self._context.trace_dir)
            if random.random() > captcha_rate:
                self._logger.info("自动验证码跳过：命中验证码比例限制 captcha_rate={}", captcha_rate)
            else:
                if not await wait_until_threshold(CAPTCHA_DWELL_THRESHOLD_SECONDS):
                    return AutomationOutcome(False, elapsed_seconds, click_attempted)
                self._logger.info("页面已完整加载，开始自动验证码处理")
                if self._captcha_interaction is None:
                    captcha_result = await async_simulate_human_touch_interaction(
                        page, active_captcha_config
                    )
                else:
                    captcha_result = await self._captcha_interaction(
                        page, active_captcha_config
                    )
                if getattr(captcha_result, "attempted", False) and not getattr(
                    captcha_result, "solved", False
                ):
                    self._logger.info(
                        "自动点击跳过：验证码处理未通过，等待验证码流程先完成 error={}",
                        getattr(captcha_result, "error", None),
                    )
                    self._logger.info("自动回复功能已移除，跳过")
                    actual_elapsed = int(self._clock() - start)
                    return AutomationOutcome(
                        True, max(elapsed_seconds, actual_elapsed), click_attempted
                    )
        elif captcha_enabled:
            self._logger.info(
                f"自动验证码跳过：停留时间小于{CAPTCHA_DWELL_THRESHOLD_SECONDS}秒 dwell_seconds={{}}",
                dwell_seconds,
            )
        else:
            self._logger.info("自动验证码未启用，跳过")

        simulate_click_enabled = bool(self._context.simulate_click_enabled)
        should_run_simulate_click = simulate_click_enabled and (
            dwell_seconds is None
            or int(dwell_seconds) >= SIMULATE_CLICK_DWELL_THRESHOLD_SECONDS
        )
        if should_run_simulate_click:
            trace_artifacts.set_page_trace_dir(page, self._context.trace_dir)
            if not await wait_until_threshold(SIMULATE_CLICK_DWELL_THRESHOLD_SECONDS):
                return AutomationOutcome(False, elapsed_seconds, click_attempted)
            self._logger.info("页面已完整加载，开始自动点击")
            click_attempted = True
            if self._simulate_click_interaction is None:
                await async_simulate_human_touch_interaction(
                    page,
                    active_captcha_config,
                    simulate_click_enabled=True,
                    simulate_click_rate=getattr(self, "simulateClickRate", 1.0),
                )
            else:
                await self._simulate_click_interaction(
                    page,
                    active_captcha_config,
                    simulate_click_enabled=True,
                    simulate_click_rate=getattr(self, "simulateClickRate", 1.0),
                )
        elif simulate_click_enabled:
            self._logger.info(
                f"自动模拟点击跳过：停留时间小于{SIMULATE_CLICK_DWELL_THRESHOLD_SECONDS}秒"
                " dwell_seconds={}",
                dwell_seconds,
            )
        else:
            self._logger.info("自动模拟点击未启用，跳过")

        self._logger.info("自动回复功能已移除，跳过")
        # 使用实际耗时（包含验证码+自动点击+AI识别等全部时间）
        actual_elapsed = int(self._clock() - start)
        return AutomationOutcome(
            True, max(elapsed_seconds, actual_elapsed), click_attempted
        )

    # 语义化别名：调用方可用 runner.run(...) 走同一实现
    run = run_page_automation_after_ready
