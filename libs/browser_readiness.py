"""浏览器内核「能否真启动」探针（计划书 §三 F1 / PLAN-20261124-LEFTOVER）。

背景：`/healthz` 与引擎 R2 回退此前都只判「可执行文件存在」
（`libs.browser_paths.resolve_firefox_path(...) is not None`）。而本机实测证明
「路径存在 + `firefox --version` 能跑」与「Playwright 能启动它」是两件事
（计划书 §二：headless 启动 Juggler 永不握手，35–75s 后被 SIGKILL）。只判路径的
后果是：`auto` 按 R1 选 Firefox 必挂、R2 回退不触发、`/healthz` 仍报
`ready=true`——健康检查因此「说谎」。

本模块把「路径存在」升级为「路径存在 **且**（探针启用时）能启动」：真启动一次
浏览器、立即关闭，结果做进程内 TTL 缓存。

设计约束（会被测试断言，改动前先读计划书 §三 F1）：

- **默认关闭**：只有 `KUNKUN_BROWSER_PROBE=1` 才启用探针。不设开关时
  `firefox_launchable()` 恒 True，两处调用点（`api_service/routers/meta.py` 与
  `libs/kunkun_engine/session.py`）的判定与 2.8.0 **逐字一致**，零副作用。
- **独立模块**：`libs/browser_driver/` 只允许 `playwright_backend` import
  playwright（白名单测试），所以需要真启动浏览器的代码放在这里；playwright 仍在
  函数内延迟 import，不探测的进程不为它付 import 成本。
- **硬超时**：单次默认 8s（`KUNKUN_BROWSER_PROBE_TIMEOUT` 可覆盖，单位秒），
  超时一律按「不可用」。本机实测挂起 >35s，没有硬上限就会拖死 `/healthz`。
  两层保护：Playwright 自己的 `launch(timeout=)` + 探针线程的 join 上限
  （超时 + `_JOIN_GRACE_SECONDS`，防驱动进程整体卡死）。
- **进程内 TTL 缓存**：默认 600s，一次进程只真启动一次；结果里的 `cached=True`
  表示本次返回的是缓存。
- **失败只降级不阻断**：探针失败只返回 False（调用方据此让 `auto` 回退
  Chromium），本模块不抛异常、不打堆栈；失败时打**一条** warning 留证据。
- **不给 Chromium 接线**（计划书 §八 #4）：`chromium_launchable()` 已备好，
  但当前没有调用点——Chrome 走 nodriver/CDP，实测启动稳定，先解决已知缺陷。

用法（两处接线必须走同一个函数，否则会出现「healthz 说不健康、任务却说可用」）::

    from libs import browser_readiness

    if path_is_not_none and not browser_readiness.firefox_launchable():
        # 探针启用且启动不了 → 视为不可用
        ...
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, replace
from typing import Final

from loguru import logger

from libs import browser_paths, logtools

__all__ = [
    "CACHE_TTL_SECONDS",
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_PROBE_TIMEOUT_SECONDS",
    "PROBE_ENV",
    "PROBE_TIMEOUT_ENV",
    "ReadinessResult",
    "chromium_launchable",
    "clear_cache",
    "firefox_launchable",
    "kernel_launchable",
    "kernel_ready",
    "probe_enabled",
    "probe_timeout_seconds",
]

#: 探针开关：只有 `KUNKUN_BROWSER_PROBE=1`（含 true/yes/on 等真值写法）才启用。
PROBE_ENV: Final = "KUNKUN_BROWSER_PROBE"

#: 单次探针的硬超时（秒）：默认 8s，可用该环境变量覆盖；非法/非正值回落默认。
PROBE_TIMEOUT_ENV: Final = "KUNKUN_BROWSER_PROBE_TIMEOUT"

#: 单次探针默认硬超时（秒）。本机实测挂起 >35s，8s 足够判出「起不来」。
DEFAULT_PROBE_TIMEOUT_SECONDS: Final = 8.0

#: 进程内缓存默认存活时间（秒）：浏览器可用性在一个进程生命周期内基本不变。
DEFAULT_CACHE_TTL_SECONDS: Final = 600.0

#: 运行期实际生效的缓存 TTL（秒）；测试可临时改小以验证过期重探。
CACHE_TTL_SECONDS: float = DEFAULT_CACHE_TTL_SECONDS

#: 探针线程 join 在硬超时之外多等的宽限（秒）：留给 Playwright 抛超时后收尾。
_JOIN_GRACE_SECONDS: Final[float] = 2.0

#: 真值环境变量取值（与 `libs.logtools` 的 `_TRUTHY_ENV_VALUES` 同语义）。
_TRUTHY_ENV_VALUES: Final = frozenset({"1", "true", "yes", "y", "on"})

#: 内核名（与 `libs.browser_driver.selector` 的常量同字面量；此处自带一份，
#: 保持本模块不依赖驱动层）。
KERNEL_CHROMIUM: Final = "chromium"
KERNEL_FIREFOX: Final = "firefox"

#: 支持探针的内核（顺序固定，便于日志与测试断言）。
SUPPORTED_KERNELS: Final = (KERNEL_FIREFOX, KERNEL_CHROMIUM)

#: 内核中文名，只用于 detail 文本。
_KERNEL_LABELS: Final = {KERNEL_FIREFOX: "Firefox", KERNEL_CHROMIUM: "Chrome/Chromium"}


@dataclass(frozen=True, slots=True)
class ReadinessResult:
    """一次内核可用性判定的结果。

    字段：
        kernel：被探测的内核名（firefox / chromium）。
        ok：是否通过（能真实启动 + 立即关闭）。
        detail：人类可读的原因（只进日志与内部调用方，**不进 API 响应**——
            `BrowserStatus` 三字段已被 `api_service/tests/test_api_meta.py` 冻结）。
        cached：本次结果是否来自进程内缓存（True 表示没有触发真实启动）。
    """

    kernel: str
    ok: bool
    detail: str
    cached: bool = False


#: 单次探针期间持有，保证同一进程只真启动一次（缓存未命中时）。
_lock = threading.Lock()

#: 缓存键 `(kernel, 显式 executable 的 realpath 或 "")` -> (写入时刻 monotonic, 结果)；
#: `cached` 字段在缓存里恒为 False，命中缓存时由 `kernel_ready` 用
#: `replace(..., cached=True)` 返回。显式传入 executable 时单独成键：同一个进程里
#: 「用本机解析到的路径」与「验证某个指定安装」是两次独立探测，不能互相污染缓存。
_CacheKey = tuple[str, str]
_cache: dict[_CacheKey, tuple[float, ReadinessResult]] = {}


def _cache_key(kernel: str, executable: str | None) -> _CacheKey:
    if not executable:
        return (kernel, "")
    try:
        return (kernel, os.path.realpath(executable))
    except OSError:
        return (kernel, executable)


def probe_enabled() -> bool:
    """探针是否启用（默认关；只有真值环境变量才开）。"""
    return os.environ.get(PROBE_ENV, "").strip().lower() in _TRUTHY_ENV_VALUES


def probe_timeout_seconds() -> float:
    """单次探针的硬超时（秒）：`KUNKUN_BROWSER_PROBE_TIMEOUT` 覆盖，非法值回落默认。"""
    raw = os.environ.get(PROBE_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_PROBE_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "{}={!r} 不是数字，回落默认 {}s",
            PROBE_TIMEOUT_ENV,
            raw,
            DEFAULT_PROBE_TIMEOUT_SECONDS,
        )
        return DEFAULT_PROBE_TIMEOUT_SECONDS
    if value <= 0:
        logger.warning(
            "{}={!r} 非正数，回落默认 {}s",
            PROBE_TIMEOUT_ENV,
            raw,
            DEFAULT_PROBE_TIMEOUT_SECONDS,
        )
        return DEFAULT_PROBE_TIMEOUT_SECONDS
    return value


def clear_cache() -> None:
    """清空进程内缓存（测试用；手工重探也可调）。"""
    with _lock:
        _cache.clear()


def kernel_ready(
    kernel: str,
    *,
    executable: str | None = None,
    timeout: float | None = None,
) -> ReadinessResult:
    """探该内核能否真启动（缓存优先，一次进程只真启动一次）。

    参数：
        kernel：`firefox` 或 `chromium`。
        executable：**可选**显式可执行文件路径（计划书 §4.3 闸门⑧）。
            - None（默认）：行为与 2.9.0 逐字不变——解析路径 → 硬超时内启动；
            - 传入时：直接探测该文件（`--browser-verify` / 安装完成后的探针走这条），
              缓存按 `(kernel, realpath(executable))` 单独成键，不污染默认路径的结果。
        timeout：**可选**硬超时（秒）。None（默认）时读 `KUNKUN_BROWSER_PROBE_TIMEOUT`；
            非正数/非法值回落默认并打一条 warning，不抛。

    返回：
        ReadinessResult：`ok` 为能否启动，`detail` 为原因，`cached` 表示命中缓存。

    异常：
        ValueError：kernel 不是受支持的内核名（调用方传错）。
    """
    normalized = _normalize_kernel(kernel)
    key = _cache_key(normalized, executable)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < CACHE_TTL_SECONDS:
            return replace(hit[1], cached=True)
        result = _probe(normalized, executable=executable, timeout=timeout)
        _cache[key] = (time.monotonic(), result)
    if not result.ok:
        # 失败只打一条（缓存命中不再重复），留证据但不阻断调用方。
        logger.warning(
            "浏览器内核探针失败 kernel={} detail={}（按不可用处理，最多 {}s 后重探）",
            normalized,
            result.detail,
            CACHE_TTL_SECONDS,
        )
    return result


def firefox_launchable() -> bool:
    """Firefox 是否可用：探针启用时要求「真能启动」，未启用时恒 True（默认关）。

    `/healthz` 与引擎 R2 回退**必须**都走这里——同源才能避免
    「healthz 说不健康、任务却说可用」。
    """
    return _launchable(KERNEL_FIREFOX)


def chromium_launchable() -> bool:
    """Chrome/Chromium 是否可用（与 `firefox_launchable` 同语义）。

    当前**没有接线**：计划书 §八 #4 决定本轮不给 Chrome 加探针（Chrome 走
    nodriver/CDP，实测启动稳定）。保留同一份实现，将来接线只需改调用点。
    """
    return _launchable(KERNEL_CHROMIUM)


def kernel_launchable(kernel: str) -> bool:
    """按内核名判定可用性（`firefox_launchable` / `chromium_launchable` 的通用入口）。"""
    return _launchable(kernel)


def _launchable(kernel: str) -> bool:
    """探针关闭时顺延 2.8.0 语义（不探、恒 True），开启时要求真能启动。"""
    if not probe_enabled():
        return True
    return kernel_ready(kernel).ok


def _normalize_kernel(kernel: str) -> str:
    normalized = str(kernel or "").strip().lower()
    if normalized not in SUPPORTED_KERNELS:
        raise ValueError(
            f"kernel 取值不合法: {kernel!r}，可选值: {', '.join(SUPPORTED_KERNELS)}"
        )
    return normalized


def _resolve_executable(kernel: str) -> str | None:
    """内核可执行文件路径（与调用点用同一个解析器；None 表示本机没装）。"""
    if kernel == KERNEL_FIREFOX:
        return browser_paths.resolve_firefox_path(logtools.BASE_PATH)
    return browser_paths.resolve_chrome_path()


def _effective_timeout(timeout: float | None) -> float:
    """单次探测的硬超时：显式 timeout 优先（非正数/非法回落 env/默认并告警）。"""
    if timeout is None:
        return probe_timeout_seconds()
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        value = -1.0
    if value <= 0:
        fallback = probe_timeout_seconds()
        logger.warning(
            "kernel_ready(timeout={!r}) 不是正数，回落 {}s",
            timeout,
            fallback,
        )
        return fallback
    return value


def _probe(
    kernel: str,
    *,
    executable: str | None = None,
    timeout: float | None = None,
) -> ReadinessResult:
    """真探一次：解析（或使用显式）可执行文件 → 硬超时内启动并立即关闭。不抛异常。"""
    if executable is None:
        try:
            executable = _resolve_executable(kernel)
        except Exception as exc:  # noqa: BLE001 - 探针不允许把异常抛给健康检查
            return ReadinessResult(kernel, False, f"解析可执行文件失败: {_short_exc(exc)}")
    if not executable:
        return ReadinessResult(
            kernel, False, f"未找到 {_KERNEL_LABELS.get(kernel, kernel)} 可执行文件"
        )
    timeout_seconds = _effective_timeout(timeout)
    timeout_ms = max(1, int(timeout_seconds * 1000))
    ok, detail = _run_with_hard_timeout(kernel, executable, timeout_seconds, timeout_ms)
    return ReadinessResult(kernel, ok, detail)


def _run_with_hard_timeout(
    kernel: str,
    executable: str,
    timeout_seconds: float,
    timeout_ms: int,
) -> tuple[bool, str]:
    """在独立线程里跑一次真实启动，join 上限 = 硬超时 + 宽限；超时按不可用。"""
    outcome: dict[str, tuple[bool, str]] = {}

    def _worker() -> None:
        try:
            outcome["result"] = _launch_and_close(kernel, executable, timeout_ms)
        except BaseException as exc:  # noqa: BLE001 - 探针线程不得把异常抛给调用方
            outcome["result"] = (False, _short_exc(exc))

    thread = threading.Thread(
        target=_worker, name=f"kunkun-probe-{kernel}", daemon=True
    )
    thread.start()
    thread.join(timeout_seconds + _JOIN_GRACE_SECONDS)
    if thread.is_alive():
        # 线程设为 daemon：卡住的驱动进程不会阻止进程退出；本次按不可用处理。
        return False, f"探针超时（超过 {timeout_seconds:g}s 未返回，按不可用处理）"
    return outcome.get("result", (False, "探针线程没有返回结果"))


def _launch_and_close(kernel: str, executable: str, timeout_ms: int) -> tuple[bool, str]:
    """真启动一次 Playwright 浏览器并立即关闭（阻塞，仅供探针线程调用）。

    被测/被 mock 的边界：测试用 `monkeypatch.setattr(browser_readiness,
    "_launch_and_close", ...)` 替换即可，永不真的拉起浏览器。

    Playwright 在函数内延迟 import：不探测的进程（默认）不付出 import 成本，
    也不影响 `libs/browser_driver` 的白名单规则（本文件不在那个包里）。
    """
    import asyncio

    from playwright.async_api import async_playwright

    async def _run() -> tuple[bool, str]:
        started = time.monotonic()
        async with async_playwright() as playwright:
            launcher = (
                playwright.chromium
                if kernel == KERNEL_CHROMIUM
                else playwright.firefox
            )
            browser = await launcher.launch(
                **browser_paths.launch_kwargs(executable, headless=True),
                timeout=timeout_ms,
            )
            try:
                elapsed = time.monotonic() - started
                return (
                    True,
                    f"启动成功（{kernel}, headless, {elapsed:.2f}s）",
                )
            finally:
                await browser.close()

    return asyncio.run(_run())


def _short_exc(exc: BaseException) -> str:
    """异常压成一行短文本（只进日志与 detail）：类型 + 首行原因，限长 300。"""
    text = f"{type(exc).__name__}: {exc}".strip()
    first_line = text.splitlines()[0] if text else type(exc).__name__
    return first_line[:300]
