"""浏览器会话执行器（计划书 §4.3 SessionRunner）。

把 libs/KunScan.py 的 openBrowserAsync（有代理）与 noProxyOpenBrowserAsync
（无代理）两份 95% 重复的实现合并为一个 async run_session：

- 引擎选择沿用 should_use_chromium_for_device 的旧语义（auto/未勾选 Chrome
  时用 Firefox，显式 chromium 时用系统 Chrome），BrowserScan 检测页强制 Firefox；
- headless 直接取 spec.browser.headless；
- 代理走 Playwright proxy / Firefox socks prefs，并做任务前连通性预检；
- 访问编排复用 libs.kunkun_engine.visit.perform_page_visit_sequence，
  自动化复用 libs.kunkun_engine.automation.AutomationRunner（SessionHost）；
- 异常统一映射为 engine.errors.TaskError，不向调用方抛业务异常。

本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any

from loguru import logger

from config.configs import PAGE_GOTO_TIMEOUT_MS, resolve_browser_driver
from libs import Ruln, browser_paths, browser_readiness
from libs.browser_driver import LaunchOptions, is_browserscan_url, open_session
from libs.browser_driver.preflight import (
    engine_mismatch_warnings,
    require_kernel_available,
)
from libs.browser_driver.selector import select_engine
from libs.captcha_solver import load_config as load_captcha_config
from libs.kunkun_engine.automation import AutomationRunner
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.hooks import CancelToken, TaskHooks
from libs.kunkun_engine.proxy import (
    proxy_can_connect_target_url,
    query_outbound_ip,
)
from libs.kunkun_engine.spec import BrowserEngine, PlannedVisit, TaskSpec
from libs.kunkun_engine.visit import perform_page_visit_sequence
from libs.logtools import BASE_PATH

__all__ = ["SessionHost", "SessionResult", "run_session"]

#: 访问编排需要的可取消事件适配（CancelToken -> is_set 风格）


@dataclass(slots=True)
class SessionResult:
    """一次浏览器会话的结果：供 runner 组装 VisitResult。

    kernel / backend / engine_mismatch 是本轮「实际用了哪个内核、哪个驱动后端、
    选择是否与设备或站点冲突」的审计值（计划书 §4.6）：runner 原样透传到
    VisitResult，失败轮同样要带，否则显式选 Chrome 后的静默回退查不出来。
    kernel/backend 为 None 表示本轮还没走到内核选择（例如开始前已取消、
    代理不可达），此时不做任何猜测。
    """

    ok: bool
    outbound_ip: str | None = None
    landing_url: str | None = None
    clicked: bool = False
    captcha_solved: bool = False
    dwell_seconds: int = 0
    error: TaskError | None = None
    kernel: str | None = None
    backend: str | None = None
    engine_mismatch: bool = False


class _CancelEvent:
    """把 CancelToken 适配成 threading.Event 风格的 is_set()。

    visit 编排与 async_task_sleep 只依赖 is_set()，这里做一个最小桥接，
    避免引擎为取消语义重复实现两套 API。
    """

    __slots__ = ("_token",)

    def __init__(self, token: CancelToken | None) -> None:
        self._token = token

    def is_set(self) -> bool:
        return bool(self._token is not None and self._token.cancelled)


class SessionHost:
    """轻量 VisitHost：实现访问编排要求的 runPageAutomationAfterReady 与三个属性。

    任务级状态来自 TaskContext（不再挂在共享 Ui_Widget 上），自动化流程委托
    AutomationRunner；同时记录落地页 URL、是否执行过模拟点击、是否处理过验证码。
    """

    def __init__(
        self,
        context: TaskContext,
        *,
        captcha_config: Any = None,
        logger: Any = logger,
    ) -> None:
        self.context = context
        self._activeTraceDir = context.trace_dir
        self._lastAutomationElapsedSeconds = 0
        self._lastSimulateClickAttempted = False
        self._landing_url: str | None = None
        self._captcha_solved = False
        self._captcha_config = captcha_config
        self._logger = logger

    async def runPageAutomationAfterReady(
        self,
        page,
        captchaConfig=None,
        autoReplyConfig=None,
        cancel_event=None,
        dwell_seconds=None,
    ) -> bool:
        """访问编排回调：执行引擎自动化并更新任务级状态。"""
        if self._captcha_config is None:
            config = captchaConfig
        else:
            config = self._captcha_config
        try:
            self._landing_url = getattr(page, "url", None) or self._landing_url
        except Exception:
            pass
        runner = AutomationRunner(
            self.context,
            captcha_config=config,
            auto_reply_config=autoReplyConfig,
            logger=self._logger,
            captcha_interaction=self._captcha_interaction,
        )
        outcome = await runner.run(
            page, cancel_event=cancel_event, dwell_seconds=dwell_seconds
        )
        self._lastAutomationElapsedSeconds = outcome.elapsed_seconds
        self._lastSimulateClickAttempted = outcome.click_attempted
        return outcome.ok

    async def _captcha_interaction(self, page, captcha_config) -> Any:
        """包装验证码交互，记录本轮是否真正处理过验证码（solved）。"""
        from libs.simulateHuman import async_simulate_human_touch_interaction

        result = await async_simulate_human_touch_interaction(page, captcha_config)
        if getattr(result, "solved", False):
            self._captcha_solved = True
        return result


def _driver_preference(spec: TaskSpec) -> str:
    """spec.browser.driver 的具体驱动：auto 跟随 configs.BROWSER_DRIVER（环境变量优先）。"""
    value = str(getattr(spec.browser.driver, "value", spec.browser.driver) or "").strip()
    if not value or value == "auto":
        return resolve_browser_driver()
    return resolve_browser_driver(value)


def _firefox_available() -> bool:
    """Firefox 是否可用；不可用时 auto 内核回退 Chromium（计划书 §3.2 R2）。

    「可用」= 可执行文件可解析；探针启用（`KUNKUN_BROWSER_PROBE=1`）时还要求
    **真能启动**——只判路径会让 auto 的 R1 选到起不来的 Firefox，R2 回退不触发
    （计划书 §三 F1）。未开开关时与 2.8.0 逐字一致；与 `/healthz` 的判定同源
    （同走 `libs.browser_readiness` 的探针缓存），避免「healthz 说不健康、
    任务却说可用」。
    """
    # 解析入口统一为 libs.browser_paths（内部委托 browser_provision.api）：保留这个名字
    # 是为了既有打桩点不变（tests/test_browser_readiness.py 替换 resolve_firefox_path）。
    if browser_paths.resolve_firefox_path(BASE_PATH) is None:
        return False
    return browser_readiness.firefox_launchable()


def _chrome_available() -> bool:
    """本机是否存在可用的 Chrome/Chromium（启动前可用性检查，计划书 §4.4 冲突 3）。"""
    return browser_paths.resolve_chrome_path() is not None


def _captcha_config_from_spec(spec: TaskSpec, proxy: str | None) -> Any:
    """把 spec.automation.captcha 转成 captcha_solver.CaptchaConfig。"""
    captcha = spec.automation.captcha
    return load_captcha_config(
        {
            "captchaEnabled": captcha.enabled,
            "captchaTimeout": captcha.timeout_seconds,
            "proxyServer": proxy or "",
        }
    )


def _device_launch_record(device: dict, planned_user_agent: str | None) -> dict:
    """补齐启动所需的最小设备字段；计划里的 UA（含网络类型/版本改写）为准。"""
    record = dict(device or {})
    if planned_user_agent:
        record["userAgent"] = planned_user_agent
    record.setdefault("width", 393)
    record.setdefault("height", 873)
    record.setdefault("pixelRatio", 3.0)
    if not record.get("userAgent"):
        record["userAgent"] = ""
    platform = record.get("platform")
    if not platform:
        platform = (
            "iPhone" if "iPhone" in str(record["userAgent"]) else "Linux aarch64"
        )
        record["platform"] = platform
    return record


async def run_session(
    spec: TaskSpec,
    device: dict,
    proxy: str | None,
    ctx: TaskContext,
    hooks: TaskHooks | None = None,
    cancel_token: CancelToken | None = None,
    *,
    visit: PlannedVisit | None = None,
) -> SessionResult:
    """启动一次浏览器会话并完成一轮访问。

    参数：
        spec：任务 spec（决定 headless/tag/验证码/自动点击/输出等）；
        device：完整设备记录（planner 的设备池记录 + 计划 UA）；
        proxy：本轮代理端点（ip:port 或带协议），None 表示直连；
        ctx：任务级上下文（trace_dir/report_path/比例开关等）；
        hooks：任务级 sink；cancel_token：取消令牌；
        visit：本轮计划（目标/扫码次数/停留）；None 时按 spec 单轮默认值。
    """
    hooks = hooks or TaskHooks.empty()
    cancel_event = _CancelEvent(cancel_token)
    total = visit.scan_count if visit is not None else 1
    target_url = visit.target_url if visit is not None else spec.target.all_urls()[0]
    dwell_seconds = visit.dwell_seconds if visit is not None else spec.dwell.max_seconds
    planned_user_agent = visit.device.user_agent if visit is not None else None
    run_device = _device_launch_record(device, planned_user_agent)
    # 内核审计值（计划书 §4.6）：只有 select_engine 之后才有真实值；在它之前
    # 提前返回（已取消 / 非法 spec / 代理不可达）时保持 None，表示「没走到内核
    # 选择」，不猜测也不伪造。
    kernel: str | None = None
    backend: str | None = None
    engine_mismatch = False

    if cancel_event.is_set():
        return SessionResult(
            ok=False,
            error=TaskError.from_code(ErrCode.CANCELLED, "会话开始前任务已取消"),
        )
    if dwell_seconds == 0 and not spec.limits.allow_test_mode:
        # spec 校验已经拦截该组合；这里防御非法手工构造的 spec
        return SessionResult(
            ok=False,
            error=TaskError.from_code(
                ErrCode.INVALID_SPEC,
                "dwell.min_seconds=0 的测试模式需要 limits.allow_test_mode=true",
            ),
        )
    if proxy and spec.proxy.test_connectivity:
        ok, reason = await asyncio.to_thread(
            proxy_can_connect_target_url, proxy, target_url
        )
        if not ok:
            hooks.emit_log("warning", "代理无法访问目标 URL", {"reason": reason})
            return SessionResult(
                ok=False,
                error=TaskError.from_code(
                    ErrCode.PROXY_UNREACHABLE,
                    f"代理无法访问目标 URL: {reason}",
                    hint="检查代理是否可用或目标是否可达",
                ),
            )

    captcha_config = _captcha_config_from_spec(spec, proxy)
    save_img = None
    if spec.output.screenshots and ctx.trace_dir:
        visit_index = visit.visit_index if visit is not None else 1
        save_img = os.path.join(
            ctx.trace_dir, f"{spec.browser.tag}_{visit_index}.jpeg"
        )

    host = SessionHost(ctx, captcha_config=captcha_config, logger=logger)
    phase = "launch"
    driver = None
    try:
        driver_pref = _driver_preference(spec)
        firefox_available = _firefox_available()
        kernel, backend = select_engine(
            engine=spec.device.engine.value,
            driver_pref=driver_pref,
            chrome_flag=spec.device.engine is BrowserEngine.CHROMIUM,
            target_url=target_url,
            proxy=proxy,
            firefox_available=firefox_available,
        )
        # 显式选择撞上 BrowserScan 站 / iOS 设备的冲突提示（计划书 §4.4 冲突 1/2）：
        # auto 路径恒为空，因此默认行为不产生任何新日志。先在启动前算出冲突标记，
        # 这样即使下面因内核缺失而启动失败，失败结果里也带着 engine_mismatch。
        mismatches = engine_mismatch_warnings(
            kernel,
            explicit_chromium=spec.device.engine is BrowserEngine.CHROMIUM,
            target_is_browserscan=is_browserscan_url(target_url),
            user_agent=str(run_device.get("userAgent") or ""),
        )
        engine_mismatch = bool(mismatches)
        # 启动前可用性检查：缺哪个内核就报哪个，不静默降级成另一个内核（计划书 §4.4 冲突 3）。
        require_kernel_available(kernel, _chrome_available(), firefox_available)
        for warning in mismatches:
            logger.warning("内核冲突: {}", warning)
            hooks.emit_log("warning", warning)
        logger.info(
            "会话启动: kernel={} backend={} headless={} proxy={} target={}",
            kernel,
            backend,
            spec.browser.headless,
            bool(proxy),
            target_url,
        )
        # 指纹 seed 必须继续用调用方传入的原始 proxy 字符串（不得换成归一化值），
        # 否则 build_fingerprint_profile 的产出会与迁移前不同（计划书 §4.4）。
        fingerprint_seed = (
            f"{run_device.get('userAgent', '')}|"
            f"{run_device.get('width')}x{run_device.get('height')}|"
            f"{run_device.get('pixelRatio')}|"
            f"{run_device.get('renderer', '')}|{proxy or 'no-proxy'}"
        )
        driver = await open_session(
            LaunchOptions(
                engine=kernel,
                kernel=kernel,
                driver=backend,
                headless=spec.browser.headless,
                proxy=proxy,
                device_record=run_device,
                timeout_ms=PAGE_GOTO_TIMEOUT_MS,
                target_url=target_url,
            ),
            target_url=target_url,
            firefox_available=firefox_available,
        )
        context = await driver.new_context()
        # 迁移前在 new_context 之后单独设置默认导航超时，保持同一调用顺序。
        context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)
        await Ruln.wechatRulnAsync(
            context, run_device, str(BASE_PATH), fingerprint_seed=fingerprint_seed
        )
        page = await context.new_page()

        phase = "visit"
        hooks.emit_log(
            "info",
            "开始访问",
            {"visit_index": visit.visit_index if visit else 1},
        )
        visit_ok = await perform_page_visit_sequence(
            host,
            context,
            page,
            target_url,
            total,
            dwell_seconds,
            dwell_seconds,
            spec.browser.tag,
            save_img,
            captcha_config,
            None,
            cancel_event,
            scan_mode=spec.scan_mode.value,
            device=run_device,
            outbound_ip=proxy or "",
            report_path=ctx.report_path,
        )
        if cancel_event.is_set():
            return SessionResult(
                ok=False,
                dwell_seconds=dwell_seconds,
                error=TaskError.from_code(ErrCode.CANCELLED, "访问过程中任务被取消"),
                kernel=kernel,
                backend=backend,
                engine_mismatch=engine_mismatch,
            )
        outbound_ip = None
        if proxy:
            outbound_ip = await asyncio.to_thread(lambda: query_outbound_ip(proxy)[0])
        return SessionResult(
            ok=bool(visit_ok),
            outbound_ip=outbound_ip,
            landing_url=host._landing_url,
            clicked=host._lastSimulateClickAttempted,
            captcha_solved=host._captcha_solved,
            dwell_seconds=dwell_seconds,
            kernel=kernel,
            backend=backend,
            engine_mismatch=engine_mismatch,
            error=None
            if visit_ok
            else TaskError.from_code(
                ErrCode.INTERNAL_ERROR, "访问编排未完成（页面关闭/自动化失败）"
            ),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一映射为 TaskError 返回给 runner
        logger.info("会话执行失败 phase={} error={}", phase, exc)
        code = (
            ErrCode.BROWSER_LAUNCH_FAILED
            if phase == "launch"
            else ErrCode.INTERNAL_ERROR
        )
        message = (
            f"浏览器启动失败: {type(exc).__name__}: {exc}"
            if phase == "launch"
            else f"访问过程异常: {type(exc).__name__}: {exc}"
        )
        # 驱动层错误自带可执行提示（例如内核缺失的三段 hint），必须透传给调用方，
        # 否则 "browser_launch_failed(502)" 只剩一句无动作的错误（计划书 §4.4 冲突 3）。
        hint = getattr(exc, "hint", None) if phase == "launch" else None
        return SessionResult(
            ok=False,
            error=TaskError.from_code(code, message, hint=hint),
            dwell_seconds=dwell_seconds,
            # 启动失败也要留下实际内核：否则「显式选 Chrome 却跑成别的」没有痕迹。
            kernel=kernel,
            backend=backend,
            engine_mismatch=engine_mismatch,
        )
    finally:
        if driver is not None:
            try:
                await driver.close()
            except Exception as close_exc:  # noqa: BLE001 - 关闭失败不影响结论
                logger.info("浏览器关闭失败 error={}", close_exc)
