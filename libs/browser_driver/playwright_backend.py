"""Playwright 后端（计划书 §4.1 / §4.2 / Task 2）。

把 libs/KunScan.py 的 openBrowserAsync / noProxyOpenBrowserAsync 与
libs/kunkun_engine/session.py 的启动块原样下沉，行为零变化：

- 浏览器启动：
  * Chromium 分支沿用 GUI 的防代理检测/WebRTC 伪装 args（含
    --disable-blink-features=AutomationControlled），入口专有参数（例如 GUI 的
    --window-position）由调用方通过 LaunchOptions.browser_args 追加到列表末尾；
  * Firefox 分支沿用 socks prefs 与 Ruln.firefox_fingerprint_prefs 的全量 prefs；
  * 可执行文件路径统一走 libs/browser_paths 的 resolve_chrome_path /
    resolve_firefox_path + launch_kwargs；
- 上下文：UA / device_scale_factor / has_touch=True / ignore_https_errors /
  locale=zh-CN / Accept-Language 头 / viewport / is_mobile（仅 chromium + Android），
  与迁移前的 new_context 参数一一对应；
- 注入：add_init_script 直接转发 context.add_init_script（保持「先注入后开页」）；
- 截图：保留 type / quality / scale 三参语义，返回 bytes；只有 jpeg/jpg 才把
  quality 传给 Playwright（png 带 quality 会报错，与迁移前调用点一致）；
- 帧：frames() / main_frame 把 Playwright Frame 包装成 DriverFrame，evaluate 直通。

错误语义：只有 launch 失败包装成 DriverError(kind=launch)；其余操作保持
Playwright 原生异常，保证迁移前业务层的 except 语义（例如 TimeoutError 计入成功、
locator 超时被吞掉）不变。

铁律：本文件是 libs/browser_driver 里唯一允许 import playwright 的模块；
不 import nodriver，不 import PySide6，不 import libs.KunScan。
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any, Final
from urllib.parse import urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Frame,
    Page,
    Playwright,
    async_playwright,
)

from libs import Ruln, browser_paths
from libs.browser_driver.contract import DriverContext, DriverFrame, DriverPage
from libs.browser_driver.errors import DriverError
from libs.browser_driver.options import LaunchOptions
from libs.browser_driver.selector import KERNEL_CHROMIUM, KERNEL_FIREFOX
from libs.logtools import BASE_PATH

__all__ = [
    "PlaywrightContext",
    "PlaywrightDriver",
    "PlaywrightFrame",
    "PlaywrightPage",
]

#: 设备记录缺字段时的补齐值（对齐 session._device_launch_record）。
_DEFAULT_DEVICE_WIDTH: Final = 393
_DEFAULT_DEVICE_HEIGHT: Final = 873
_DEFAULT_PIXEL_RATIO: Final = 3.0
_FALLBACK_PLATFORM_IOS: Final = "iPhone"
_FALLBACK_PLATFORM_ANDROID: Final = "Linux aarch64"

#: 上下文固定参数（迁移前 KunScan / session 的 new_context 原值）。
_DEFAULT_LOCALE: Final = "zh-CN"
_ACCEPT_LANGUAGE: Final = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"

#: body 可见等待的默认超时（对齐 kunkun_engine.automation 的 30000ms）。
_BODY_VISIBLE_TIMEOUT_MS: Final = 30_000

#: 裸 ip:port 代理的默认协议（对齐 config.configs.DEFAULT_PROXY_SCHEME=socks5）。
_DEFAULT_PROXY_SCHEME: Final = "socks5"
_SOCKS_SCHEMES: Final = frozenset({"socks5", "socks"})
_JPEG_TYPES: Final = frozenset({"jpeg", "jpg"})

#: Chromium 启动参数：沿用 GUI 的防代理检测与 WebRTC 伪装参数。
_CHROMIUM_BASE_ARGS: Final[tuple[str, ...]] = (
    "--keep-alive-for-test",
    "--disable-hardware-acceleration",
    "--ignore-certificate-errors",
    "--disable-application-cache",
    "--disk-cache-size=0",
    "--media-cache-size=0",
    "--disable-gpu-shader-disk-cache",
    "--disable-blink-features=AutomationControlled",
)

#: Firefox 启动参数：与迁移前一致（GUI 与引擎两个启动点相同）。
_FIREFOX_BASE_ARGS: Final[tuple[str, ...]] = (
    "--disable-gpu",
    "--disable-software-rasterizer",
)


def _prepare_device_record(options: LaunchOptions) -> dict[str, Any]:
    """补齐启动所需的最小设备字段（对齐 session._device_launch_record）。"""
    record = dict(options.device_record or {})
    if options.user_agent:
        record["userAgent"] = options.user_agent
    record.setdefault("width", _DEFAULT_DEVICE_WIDTH)
    record.setdefault("height", _DEFAULT_DEVICE_HEIGHT)
    record.setdefault("pixelRatio", _DEFAULT_PIXEL_RATIO)
    if not record.get("userAgent"):
        record["userAgent"] = ""
    if not record.get("platform"):
        record["platform"] = (
            _FALLBACK_PLATFORM_IOS
            if _FALLBACK_PLATFORM_IOS in str(record["userAgent"])
            else _FALLBACK_PLATFORM_ANDROID
        )
    return record


def _fingerprint_seed(record: dict[str, Any], proxy: str | None) -> str:
    """指纹 seed 公式，与迁移前 KunScan / session 逐字一致。"""
    return (
        f"{record.get('userAgent', '')}|"
        f"{record.get('width')}x{record.get('height')}|"
        f"{record.get('pixelRatio')}|"
        f"{record.get('renderer', '')}|{proxy or 'no-proxy'}"
    )


def _proxy_parts(proxy: str | None) -> tuple[str, str, int, str]:
    """解析代理为 (scheme, host, port, 归一化文本)。

    裸 ip:port 按项目默认 socks5 处理，与 kunkun_engine.proxy.parse_proxy_server
    的语义一致；这里不 import 引擎包，保持驱动层不反向依赖业务层。
    """
    text = str(proxy or "").strip()
    if not text:
        return "", "", 0, ""
    if "://" not in text:
        text = f"{_DEFAULT_PROXY_SCHEME}://{text}"
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    host = parts.hostname or ""
    port = int(parts.port or 0)
    return scheme, host, port, text


def _proxy_server(proxy: str | None) -> str:
    """返回 Playwright launch proxy.server 需要的归一化文本（空代理返回空串）。"""
    return _proxy_parts(proxy)[3]


def _chromium_launch_kwargs(options: LaunchOptions) -> dict[str, Any]:
    """Chromium launch 参数：GUI 既有 args + 入口追加参数 + 可选代理。"""
    kwargs: dict[str, Any] = {
        "headless": options.headless,
        "args": [
            *_CHROMIUM_BASE_ARGS,
            *Ruln.chromium_webrtc_args(),
            "--disable-geolocation",
            "--no-sandbox",
            "--disable-web-security",
            "--allow-running-insecure-content",
            "--disable-infobars",
            *options.browser_args,
        ],
    }
    proxy_server = _proxy_server(options.proxy)
    if proxy_server:
        kwargs["proxy"] = {"server": proxy_server}
    return kwargs


def _firefox_launch_kwargs(
    options: LaunchOptions, record: dict[str, Any]
) -> dict[str, Any]:
    """Firefox launch 参数：socks prefs + 指纹全量 prefs + 入口追加参数。"""
    prefs: dict[str, Any] = {}
    scheme, proxy_host, proxy_port, _ = _proxy_parts(options.proxy)
    if scheme in _SOCKS_SCHEMES:
        prefs.update(
            {
                "network.proxy.socks": proxy_host,
                "network.proxy.socks_port": int(proxy_port),
                "network.proxy.socks_version": 5,
                "network.proxy.socks_remote_dns": True,
                "network.proxy.type": 1,
                "network.proxy.no_proxies_on": "",
                "network.stricttransportsecurity.preloadlist": True,
            }
        )
    profile = Ruln.build_fingerprint_profile(record, _fingerprint_seed(record, options.proxy))
    prefs.update(Ruln.firefox_fingerprint_prefs(record, profile))
    return {
        "headless": options.headless,
        "args": [*_FIREFOX_BASE_ARGS, *options.browser_args],
        "firefox_user_prefs": prefs,
    }


def _context_kwargs(
    record: dict[str, Any], kernel: str, options: LaunchOptions
) -> dict[str, Any]:
    """new_context 参数：迁移前 KunScan / session 的取值规则。"""
    viewport = options.viewport
    if viewport is not None:
        width = int(viewport.width)
        height = int(viewport.height)
        scale = float(viewport.device_scale_factor)
        is_mobile = bool(viewport.is_mobile)
        has_touch = bool(viewport.has_touch)
    else:
        width = int(record["width"])
        height = int(record["height"])
        scale = float(record["pixelRatio"])
        is_mobile = bool(kernel == KERNEL_CHROMIUM and "Android" in str(record["userAgent"]))
        has_touch = True
    return {
        "user_agent": str(record["userAgent"]),
        "device_scale_factor": scale,
        "has_touch": has_touch,
        "ignore_https_errors": True,
        "locale": _DEFAULT_LOCALE,
        "extra_http_headers": {"Accept-Language": _ACCEPT_LANGUAGE},
        "viewport": {"width": width, "height": height},
        "is_mobile": is_mobile,
    }


class PlaywrightFrame:
    """DriverFrame 的 Playwright 实现：直接包一层 Frame。"""

    def __init__(self, frame: Frame) -> None:
        self._frame = frame

    @property
    def url(self) -> str:
        return self._frame.url

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        if arg is None:
            return await self._frame.evaluate(js)
        return await self._frame.evaluate(js, arg)


class PlaywrightPage:
    """DriverPage 的 Playwright 实现：逐方法直通 page / mouse / touchscreen / keyboard。"""

    def __init__(
        self,
        page: Page,
        *,
        kernel: str,
        default_navigation_timeout_ms: int,
    ) -> None:
        self._page = page
        self._kernel = kernel
        self._default_navigation_timeout_ms = int(default_navigation_timeout_ms)

    @property
    def url(self) -> str:
        return self._page.url

    def _resolve_timeout(self, timeout_ms: int | None) -> int:
        """未显式给超时时回落到上下文默认导航超时（迁移前 set_default_navigation_timeout 语义）。"""
        if timeout_ms is None:
            return self._default_navigation_timeout_ms
        return int(timeout_ms)

    async def navigate(
        self,
        url: str,
        wait_until: str = "domcontentloaded",
        timeout_ms: int | None = None,
    ) -> None:
        await self._page.goto(
            url,
            wait_until=wait_until,
            timeout=self._resolve_timeout(timeout_ms),
        )

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        if arg is None:
            return await self._page.evaluate(js)
        return await self._page.evaluate(js, arg)

    async def screenshot(
        self,
        path: str | None = None,
        type: str = "png",
        quality: int | None = None,
        full_page: bool = False,
        *,
        scale: str | None = None,
    ) -> bytes:
        """截图并返回 bytes；scale 为 Playwright 专有位图缩放参数（css/device）。

        说明：契约 §4.1 的 screenshot 只有 path/type/quality/full_page 四个参数；
        scale 是迁移前 captcha_solver / simulateHuman 已在使用的坐标纠偏参数
        （scale="css" 让截图像素与 CSS 视口一致），因此这里作为可选关键字保留，
        调用方不传时行为与迁移前 page.screenshot(...) 完全一致。

        扩展名判定仍留在调用侧：迁移前 visit.py 只在目标为 .jpg/.jpeg 时显式传
        type="jpeg" + quality=80，其余情况不传 type/quality；契约把 type 默认值
        固定为 png，因此调用方对 jpeg 目标需显式传 type="jpeg"。
        """
        shot_type = str(type or "png").lower()
        kwargs: dict[str, Any] = {
            "type": shot_type,
            "full_page": full_page,
        }
        if path is not None:
            kwargs["path"] = path
        if scale is not None:
            kwargs["scale"] = scale
        if quality is not None and shot_type in _JPEG_TYPES:
            kwargs["quality"] = int(quality)
        return await self._page.screenshot(**kwargs)

    async def wait_for_load_state(
        self,
        state: str = "load",
        timeout_ms: int | None = None,
    ) -> None:
        await self._page.wait_for_load_state(
            state,
            timeout=self._resolve_timeout(timeout_ms),
        )

    async def wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout_ms: int | None = None,
    ) -> Any | None:
        return await self._page.wait_for_selector(
            selector,
            state=state,
            timeout=self._resolve_timeout(timeout_ms),
        )

    async def wait(self, ms: int) -> None:
        await self._page.wait_for_timeout(ms)

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        timeout = _BODY_VISIBLE_TIMEOUT_MS if timeout_ms is None else int(timeout_ms)
        await self._page.locator("body").wait_for(state="visible", timeout=timeout)

    def frames(self) -> list[DriverFrame]:
        return [PlaywrightFrame(frame) for frame in self._page.frames]

    @property
    def main_frame(self) -> DriverFrame:
        return PlaywrightFrame(self._page.main_frame)

    async def mouse_move(self, x: float, y: float, steps: int = 1) -> None:
        await self._page.mouse.move(x, y, steps=steps)

    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: int = 0,
    ) -> None:
        await self._page.mouse.click(
            x,
            y,
            button=button,
            click_count=click_count,
            delay=delay_ms,
        )

    async def touch_tap(self, x: float, y: float) -> None:
        await self._page.touchscreen.tap(x, y)

    async def press(self, key: str) -> None:
        await self._page.keyboard.press(key)

    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        """逐字输入：直通 page.keyboard.type（CDP 真实按键事件，isTrusted=true）。"""
        await self._page.keyboard.type(text, delay=int(delay_ms or 0))

    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        """真实滚轮事件：直通 page.mouse.wheel(delta_x, delta_y)。"""
        await self._page.mouse.wheel(dx, dy)

    async def pause(self) -> None:
        await self._page.pause()

    async def close(self) -> None:
        await self._page.close()


class PlaywrightContext:
    """DriverContext 的 Playwright 实现。"""

    def __init__(
        self,
        context: BrowserContext,
        *,
        kernel: str,
        default_navigation_timeout_ms: int,
    ) -> None:
        self._context = context
        self._kernel = kernel
        self._default_navigation_timeout_ms = int(default_navigation_timeout_ms)

    async def new_page(self) -> DriverPage:
        page = await self._context.new_page()
        return PlaywrightPage(
            page,
            kernel=self._kernel,
            default_navigation_timeout_ms=self._default_navigation_timeout_ms,
        )

    async def add_init_script(self, js: str) -> None:
        await self._context.add_init_script(js)

    def set_default_navigation_timeout(self, ms: int) -> None:
        self._context.set_default_navigation_timeout(ms)
        self._default_navigation_timeout_ms = int(ms)


class PlaywrightDriver:
    """BrowserDriver 的 Playwright 实现：Firefox 主力 + Chromium 回滚通道。"""

    def __init__(
        self,
        *,
        browser: Browser,
        options: LaunchOptions,
        kernel: str,
        stack: AsyncExitStack,
    ) -> None:
        self._browser = browser
        self._options = options
        self._kernel = kernel
        self._stack: AsyncExitStack | None = stack

    @classmethod
    async def launch(cls, options: LaunchOptions) -> PlaywrightDriver:
        """按已解析的 kernel 启动 Playwright 浏览器；失败统一抛 DriverError(launch)。"""
        if not isinstance(options, LaunchOptions):
            raise TypeError(
                f"options 必须是 LaunchOptions，实际为 {type(options).__name__}"
            )
        kernel = options.kernel
        if kernel not in (KERNEL_CHROMIUM, KERNEL_FIREFOX):
            raise DriverError.launch(
                f"Playwright 后端需要已解析的内核，实际 kernel={kernel!r}",
                "先用 select_engine / open_session 解析内核与后端再启动",
                backend="playwright",
            )
        record = _prepare_device_record(options)
        stack = AsyncExitStack()
        try:
            playwright: Playwright = await stack.enter_async_context(async_playwright())
            if kernel == KERNEL_CHROMIUM:
                browser = await playwright.chromium.launch(
                    **browser_paths.launch_kwargs(
                        browser_paths.resolve_chrome_path(),
                        **_chromium_launch_kwargs(options),
                    )
                )
            else:
                browser = await playwright.firefox.launch(
                    **browser_paths.launch_kwargs(
                        browser_paths.resolve_firefox_path(BASE_PATH),
                        **_firefox_launch_kwargs(options, record),
                    )
                )
            stack.push_async_callback(browser.close)
        except DriverError:
            await _close_quietly(stack)
            raise
        except Exception as exc:  # 启动失败统一收敛为 DriverError
            await _close_quietly(stack)
            raise DriverError.launch(
                f"Playwright {kernel} 启动失败: {type(exc).__name__}: {exc}",
                "检查浏览器可执行文件、代理与 user_data_dir 配置",
                backend="playwright",
                cause=exc,
            ) from exc
        return cls(browser=browser, options=options, kernel=kernel, stack=stack)

    async def new_context(
        self,
        options: LaunchOptions | None = None,
    ) -> DriverContext:
        context_options = options or self._options
        kernel = context_options.kernel
        if kernel not in (KERNEL_CHROMIUM, KERNEL_FIREFOX):
            kernel = self._kernel
        record = _prepare_device_record(context_options)
        context = await self._browser.new_context(
            **_context_kwargs(record, kernel, context_options)
        )
        return PlaywrightContext(
            context,
            kernel=kernel,
            default_navigation_timeout_ms=context_options.timeout_ms,
        )

    async def close(self) -> None:
        stack = self._stack
        self._stack = None
        if stack is not None:
            await stack.aclose()


async def _close_quietly(stack: AsyncExitStack) -> None:
    """启动失败清理：关闭已创建的资源，清理异常不覆盖原始启动错误。"""
    try:
        await stack.aclose()
    except Exception:  # noqa: BLE001 - 清理失败只影响诊断信息
        return
