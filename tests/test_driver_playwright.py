"""Playwright 后端契约与行为等价测试（计划书 §4.1 / §4.2 / Task 2）。

不启动真实浏览器：用 fake Playwright 对象断言启动参数、上下文参数与页面调用序列，
真实 Chrome / Firefox 冒烟由 Task 7 的对照脚本负责。

覆盖：

1. PlaywrightDriver / PlaywrightContext / PlaywrightPage / PlaywrightFrame 的公开方法
   集合与 contract.py 的四个 Protocol 逐项相等，并通过 runtime_checkable 校验；
2. Chromium 与 Firefox 两条 launch 分支都保留：Chromium 带上 GUI 既有 args
   （含 --disable-blink-features=AutomationControlled）与 browser_args 追加参数；
   Firefox 带上 socks prefs 与 Ruln.firefox_fingerprint_prefs 的全部 prefs；
3. 指纹 seed 公式与迁移前 KunScan / session 逐字一致；
4. 启动失败包装成 DriverError(kind=launch)，未解析内核直接拒绝；
5. new_context 参数与迁移前 new_context 一一对应（UA / scale / touch / locale /
   Accept-Language / viewport / is_mobile 仅 chromium+Android）；
6. 页面能力：navigate 超时回落、evaluate 带参、screenshot 的 type/quality/scale
   语义（png 不传 quality）、等待、帧包装、鼠标/触摸/键盘/暂停/关闭；
7. 后端文件不 import nodriver / PySide6 / libs.KunScan。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from libs import Ruln
from libs.browser_driver import playwright_backend as backend
from libs.browser_driver.contract import (
    BrowserDriver,
    DriverContext,
    DriverFrame,
    DriverPage,
    protocol_members,
)
from libs.browser_driver.errors import DriverError, DriverErrorKind
from libs.browser_driver.options import LaunchOptions, Viewport

BACKEND_PATH = Path(backend.__file__).resolve()

DEVICE_ANDROID = {
    "userAgent": (
        "Mozilla/5.0 (Linux; Android 13; SM-G991B Build/TP1A.220624.014; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 "
        "Mobile Safari/537.36 MicroMessenger/8.0.49"
    ),
    "width": 393,
    "height": 873,
    "pixelRatio": 3.0,
    "platform": "Linux aarch64",
    "renderer": "Adreno (TM) 730",
}

DEVICE_IPHONE = {
    "userAgent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
        "MicroMessenger/8.0.49(0x1800312f) NetType/WIFI Language/zh_CN"
    ),
    "width": 390,
    "height": 844,
    "pixelRatio": 3.0,
    "platform": "iPhone",
    "renderer": "Apple GPU",
}

ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"


# ---------------------------------------------------------------------------
# fake Playwright 对象（只实现后端用到的方法，记录调用参数）
# ---------------------------------------------------------------------------


class _FakeFrame:
    def __init__(self, url: str = "https://example.com/") -> None:
        self.url = url
        self.calls: list[tuple[Any, ...]] = []

    async def evaluate(self, expression: str, arg: Any = None) -> Any:
        self.calls.append((expression, arg))
        return {"expression": expression, "arg": arg}


class _FakeLocator:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def wait_for(self, *, state: str | None = None, timeout: int | None = None) -> None:
        self._page.calls.append(("locator.wait_for", state, timeout))


class _FakeMouse:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def move(self, x: float, y: float, *, steps: int | None = None) -> None:
        self._page.calls.append(("mouse.move", x, y, steps))

    async def wheel(self, delta_x: float, delta_y: float) -> None:
        self._page.calls.append(("mouse.wheel", delta_x, delta_y))

    async def click(
        self,
        x: float,
        y: float,
        *,
        delay: int | None = None,
        button: str | None = None,
        click_count: int | None = None,
    ) -> None:
        self._page.calls.append(("mouse.click", x, y, delay, button, click_count))


class _FakeTouchscreen:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def tap(self, x: float, y: float) -> None:
        self._page.calls.append(("touchscreen.tap", x, y))


class _FakeKeyboard:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def press(self, key: str, *, delay: int | None = None) -> None:
        self._page.calls.append(("keyboard.press", key, delay))

    async def type(self, text: str, *, delay: int | None = None) -> None:
        self._page.calls.append(("keyboard.type", text, delay))


class _FakePage:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.url = "https://example.com/page"
        self.main_frame = _FakeFrame("https://example.com/")
        self.frames = [self.main_frame, _FakeFrame("https://example.com/frame")]
        self.mouse = _FakeMouse(self)
        self.touchscreen = _FakeTouchscreen(self)
        self.keyboard = _FakeKeyboard(self)

    async def goto(
        self,
        url: str,
        *,
        wait_until: str | None = None,
        timeout: int | None = None,
    ) -> str:
        self.calls.append(("goto", url, wait_until, timeout))
        self.url = url
        return "response"

    async def evaluate(self, expression: str, arg: Any = None) -> Any:
        self.calls.append(("evaluate", expression, arg))
        return {"expression": expression, "arg": arg}

    async def screenshot(self, **kwargs: Any) -> bytes:
        self.calls.append(("screenshot", kwargs))
        return b"\x89PNG\r\n"

    async def wait_for_load_state(
        self, state: str | None = None, *, timeout: int | None = None
    ) -> None:
        self.calls.append(("wait_for_load_state", state, timeout))

    async def wait_for_selector(
        self,
        selector: str,
        *,
        timeout: int | None = None,
        state: str | None = None,
        strict: bool | None = None,
    ) -> str:
        self.calls.append(("wait_for_selector", selector, state, timeout))
        return "element-handle"

    async def wait_for_timeout(self, timeout: int) -> None:
        self.calls.append(("wait_for_timeout", timeout))

    def locator(self, selector: str) -> _FakeLocator:
        self.calls.append(("locator", selector))
        return _FakeLocator(self)

    async def pause(self) -> None:
        self.calls.append(("pause",))

    async def close(self) -> None:
        self.calls.append(("close",))


class _FakeBrowserContext:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.page = _FakePage()

    async def new_page(self) -> _FakePage:
        self.calls.append(("new_page",))
        return self.page

    async def add_init_script(
        self, script: str | None = None, *, path: Any = None
    ) -> None:
        self.calls.append(("add_init_script", script))

    def set_default_navigation_timeout(self, timeout: int) -> None:
        self.calls.append(("set_default_navigation_timeout", timeout))


class _FakeBrowser:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.context = _FakeBrowserContext()

    async def new_context(self, **kwargs: Any) -> _FakeBrowserContext:
        self.calls.append(("new_context", kwargs))
        return self.context

    async def close(self) -> None:
        self.calls.append(("close",))


class _FakeExitStack:
    def __init__(self) -> None:
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


def _make_page(
    page: _FakePage | None = None,
    *,
    default_navigation_timeout_ms: int = 120_000,
) -> tuple[backend.PlaywrightPage, _FakePage]:
    fake_page = page or _FakePage()
    wrapper = backend.PlaywrightPage(
        fake_page,
        kernel="chromium",
        default_navigation_timeout_ms=default_navigation_timeout_ms,
    )
    return wrapper, fake_page


def _make_context(
    context: _FakeBrowserContext | None = None,
    *,
    default_navigation_timeout_ms: int = 120_000,
) -> tuple[backend.PlaywrightContext, _FakeBrowserContext]:
    fake_context = context or _FakeBrowserContext()
    wrapper = backend.PlaywrightContext(
        fake_context,
        kernel="chromium",
        default_navigation_timeout_ms=default_navigation_timeout_ms,
    )
    return wrapper, fake_context


def _make_driver(
    *,
    kernel: str = "chromium",
    options: LaunchOptions | None = None,
    browser: _FakeBrowser | None = None,
    stack: _FakeExitStack | None = None,
) -> backend.PlaywrightDriver:
    return backend.PlaywrightDriver(
        browser=browser or _FakeBrowser(),
        options=options or LaunchOptions(engine=kernel, kernel=kernel),
        kernel=kernel,
        stack=stack or _FakeExitStack(),
    )


# ---------------------------------------------------------------------------
# 1. 契约一致性：实现类方法集合 == contract.py 协议成员集合
# ---------------------------------------------------------------------------

_PROTOCOLS = {
    "BrowserDriver": BrowserDriver,
    "DriverContext": DriverContext,
    "DriverPage": DriverPage,
    "DriverFrame": DriverFrame,
}

_IMPLEMENTATIONS = {
    "BrowserDriver": backend.PlaywrightDriver,
    "DriverContext": backend.PlaywrightContext,
    "DriverPage": backend.PlaywrightPage,
    "DriverFrame": backend.PlaywrightFrame,
}


@pytest.mark.parametrize(
    ("protocol_name", "implementation"),
    sorted(_IMPLEMENTATIONS.items()),
    ids=sorted(_IMPLEMENTATIONS),
)
def test_implementation_method_set_equals_protocol(
    protocol_name: str, implementation: type
) -> None:
    """实现类的公开成员与契约协议逐项相等（不多不少）。"""
    protocol = _PROTOCOLS[protocol_name]
    public_members = {
        name for name, _ in inspect.getmembers(implementation) if not name.startswith("_")
    }
    assert public_members == protocol_members(protocol)


def test_all_protocols_have_an_implementation() -> None:
    """四个协议都有对应的 Playwright 实现。"""
    assert set(_IMPLEMENTATIONS) == set(_PROTOCOLS)


def test_implementations_satisfy_runtime_checkable_protocols() -> None:
    """runtime_checkable isinstance 校验通过。"""
    driver = _make_driver()
    context, _ = _make_context()
    page, _ = _make_page()
    frame = backend.PlaywrightFrame(_FakeFrame())

    assert isinstance(driver, BrowserDriver)
    assert isinstance(context, DriverContext)
    assert isinstance(page, DriverPage)
    assert isinstance(frame, DriverFrame)


# ---------------------------------------------------------------------------
# 2. launch：Chromium / Firefox 两条分支
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_playwright(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """把后端模块里的 async_playwright 换成可记录参数的 fake 上下文管理器。"""
    captured: list[tuple[str, dict[str, Any], _FakeBrowser]] = []
    state = SimpleNamespace(captured=captured, exited=0)

    class _Launcher:
        def __init__(self, name: str) -> None:
            self._name = name

        async def launch(self, **kwargs: Any) -> _FakeBrowser:
            browser = _FakeBrowser()
            captured.append((self._name, kwargs, browser))
            return browser

    class _FakePlaywright:
        def __init__(self) -> None:
            self.chromium = _Launcher("chromium")
            self.firefox = _Launcher("firefox")

    class _FakeContextManager:
        async def __aenter__(self) -> _FakePlaywright:
            return _FakePlaywright()

        async def __aexit__(self, *args: object) -> None:
            state.exited += 1

    monkeypatch.setattr(backend, "async_playwright", lambda: _FakeContextManager())
    return state


def test_launch_chromium_keeps_gui_args(fake_playwright: SimpleNamespace) -> None:
    """Chromium 分支保留 GUI 既有 args，并把 browser_args 追加到末尾。"""
    options = LaunchOptions(
        engine="chromium",
        kernel="chromium",
        headless=True,
        browser_args=("--window-position=12,34",),
    )

    driver = asyncio.run(backend.PlaywrightDriver.launch(options))

    name, kwargs, _browser = fake_playwright.captured[-1]
    assert name == "chromium"
    assert kwargs["headless"] is True
    args = kwargs["args"]
    for flag in (
        "--keep-alive-for-test",
        "--disable-hardware-acceleration",
        "--ignore-certificate-errors",
        "--disable-application-cache",
        "--disk-cache-size=0",
        "--media-cache-size=0",
        "--disable-gpu-shader-disk-cache",
        "--disable-blink-features=AutomationControlled",
        *Ruln.chromium_webrtc_args(),
        "--disable-geolocation",
        "--no-sandbox",
        "--disable-web-security",
        "--allow-running-insecure-content",
        "--disable-infobars",
    ):
        assert flag in args, flag
    assert args[-1] == "--window-position=12,34"
    assert "proxy" not in kwargs
    assert "firefox_user_prefs" not in kwargs
    assert isinstance(driver, BrowserDriver)
    assert fake_playwright.exited == 0


def test_launch_chromium_passes_proxy_server(fake_playwright: SimpleNamespace) -> None:
    """Chromium 代理走 Playwright proxy 参数（与迁移前 launch_kwargs 一致）。"""
    options = LaunchOptions(
        engine="chromium",
        kernel="chromium",
        proxy="socks5://1.2.3.4:1080",
    )

    asyncio.run(backend.PlaywrightDriver.launch(options))

    _name, kwargs, _browser = fake_playwright.captured[-1]
    assert kwargs["proxy"] == {"server": "socks5://1.2.3.4:1080"}


def test_launch_uses_resolved_executable_paths(
    fake_playwright: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """可执行文件路径复用 browser_paths.resolve_* + launch_kwargs。"""
    chrome = tmp_path / "chrome"
    chrome.write_text("", encoding="utf-8")
    firefox = tmp_path / "firefox"
    firefox.write_text("", encoding="utf-8")
    monkeypatch.setattr(backend.browser_paths, "resolve_chrome_path", lambda: str(chrome))
    monkeypatch.setattr(
        backend.browser_paths,
        "resolve_firefox_path",
        lambda base_path, platform_name=None: str(firefox),
    )

    asyncio.run(
        backend.PlaywrightDriver.launch(
            LaunchOptions(engine="chromium", kernel="chromium")
        )
    )
    assert fake_playwright.captured[-1][1]["executable_path"] == str(chrome)

    asyncio.run(
        backend.PlaywrightDriver.launch(LaunchOptions(engine="firefox", kernel="firefox"))
    )
    assert fake_playwright.captured[-1][1]["executable_path"] == str(firefox)


def test_launch_firefox_keeps_all_fingerprint_prefs(
    fake_playwright: SimpleNamespace,
) -> None:
    """Firefox 分支带上 firefox_fingerprint_prefs 的全部 prefs + socks prefs。"""
    options = LaunchOptions(
        engine="firefox",
        kernel="firefox",
        headless=False,
        device_record=DEVICE_ANDROID,
        proxy="socks5://1.2.3.4:1080",
    )

    asyncio.run(backend.PlaywrightDriver.launch(options))

    name, kwargs, _browser = fake_playwright.captured[-1]
    assert name == "firefox"
    assert kwargs["headless"] is False
    assert kwargs["args"] == ["--disable-gpu", "--disable-software-rasterizer"]

    record = backend._prepare_device_record(options)
    seed = backend._fingerprint_seed(record, options.proxy)
    expected_prefs = Ruln.firefox_fingerprint_prefs(
        record, Ruln.build_fingerprint_profile(record, seed)
    )
    prefs = kwargs["firefox_user_prefs"]
    for key, value in expected_prefs.items():
        assert prefs[key] == value, key

    assert prefs["network.proxy.socks"] == "1.2.3.4"
    assert prefs["network.proxy.socks_port"] == 1080
    assert prefs["network.proxy.socks_version"] == 5
    assert prefs["network.proxy.type"] == 1
    assert prefs["network.proxy.no_proxies_on"] == ""


@pytest.mark.parametrize(
    ("proxy", "expect_socks"),
    [
        (None, False),
        ("socks5://1.2.3.4:1080", True),
        ("socks://1.2.3.4:1080", True),
        ("http://1.2.3.4:8080", False),
    ],
)
def test_firefox_proxy_prefs_only_for_socks(
    fake_playwright: SimpleNamespace, proxy: str | None, expect_socks: bool
) -> None:
    """只有 socks 代理写 Firefox prefs（对齐 session._firefox_launch_kwargs）。"""
    options = LaunchOptions(
        engine="firefox",
        kernel="firefox",
        device_record=DEVICE_ANDROID,
        proxy=proxy,
    )

    asyncio.run(backend.PlaywrightDriver.launch(options))

    prefs = fake_playwright.captured[-1][1]["firefox_user_prefs"]
    assert ("network.proxy.socks" in prefs) is expect_socks
    if expect_socks:
        assert prefs["network.proxy.socks"] == "1.2.3.4"


def test_fingerprint_seed_matches_pre_migration_formula() -> None:
    """指纹 seed 与迁移前 KunScan / session 逐字一致。"""
    record = dict(DEVICE_ANDROID)

    assert backend._fingerprint_seed(record, None) == (
        f"{record['userAgent']}|393x873|3.0|Adreno (TM) 730|no-proxy"
    )
    assert backend._fingerprint_seed(record, "socks5://1.2.3.4:1080") == (
        f"{record['userAgent']}|393x873|3.0|Adreno (TM) 730|socks5://1.2.3.4:1080"
    )


# ---------------------------------------------------------------------------
# 3. launch 失败语义
# ---------------------------------------------------------------------------


def test_launch_rejects_unresolved_kernel(fake_playwright: SimpleNamespace) -> None:
    """kernel 未解析（auto）时直接拒绝，不尝试启动。"""
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(backend.PlaywrightDriver.launch(LaunchOptions()))

    error = excinfo.value
    assert error.kind is DriverErrorKind.LAUNCH
    assert "kernel" in str(error)
    assert fake_playwright.captured == []


def test_launch_rejects_non_options() -> None:
    """options 类型不对时抛 TypeError。"""
    with pytest.raises(TypeError, match="LaunchOptions"):
        asyncio.run(backend.PlaywrightDriver.launch({"kernel": "chromium"}))  # type: ignore[arg-type]


def test_launch_wraps_failure_into_driver_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """启动异常收敛成 DriverError(kind=launch)，保留 cause，并关闭 Playwright。"""
    state = SimpleNamespace(exited=0)

    class _BoomLauncher:
        async def launch(self, **kwargs: Any) -> Any:
            raise RuntimeError("firefox 不存在")

    class _FakePlaywright:
        chromium = _BoomLauncher()
        firefox = _BoomLauncher()

    class _FakeContextManager:
        async def __aenter__(self) -> _FakePlaywright:
            return _FakePlaywright()

        async def __aexit__(self, *args: object) -> None:
            state.exited += 1

    monkeypatch.setattr(backend, "async_playwright", lambda: _FakeContextManager())

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(
            backend.PlaywrightDriver.launch(
                LaunchOptions(engine="firefox", kernel="firefox")
            )
        )

    error = excinfo.value
    assert error.kind is DriverErrorKind.LAUNCH
    assert "firefox 不存在" in str(error)
    assert error.backend == "playwright"
    assert isinstance(error.cause, RuntimeError)
    assert error.to_engine_error().code.value == "browser_launch_failed"
    assert state.exited == 1


# ---------------------------------------------------------------------------
# 4. new_context：参数与迁移前一致
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kernel", "device", "expected_mobile"),
    [
        ("chromium", DEVICE_ANDROID, True),
        ("firefox", DEVICE_ANDROID, False),
        ("chromium", DEVICE_IPHONE, False),
    ],
)
def test_new_context_matches_pre_migration_arguments(
    kernel: str, device: dict[str, Any], expected_mobile: bool
) -> None:
    """new_context 参数与迁移前 KunScan / session 的 new_context 一一对应。"""
    browser = _FakeBrowser()
    options = LaunchOptions(engine=kernel, kernel=kernel, device_record=device)
    driver = _make_driver(kernel=kernel, options=options, browser=browser)

    context = asyncio.run(driver.new_context())

    assert isinstance(context, DriverContext)
    name, kwargs = browser.calls[-1]
    assert name == "new_context"
    assert kwargs == {
        "user_agent": device["userAgent"],
        "device_scale_factor": 3.0,
        "has_touch": True,
        "ignore_https_errors": True,
        "locale": "zh-CN",
        "extra_http_headers": {"Accept-Language": ACCEPT_LANGUAGE},
        "viewport": {"width": device["width"], "height": device["height"]},
        "is_mobile": expected_mobile,
    }


def test_new_context_honours_explicit_viewport() -> None:
    """显式 viewport 优先于设备记录（移动仿真参数可整体覆盖）。"""
    browser = _FakeBrowser()
    options = LaunchOptions(
        engine="chromium",
        kernel="chromium",
        device_record=DEVICE_ANDROID,
        viewport=Viewport(
            width=412,
            height=915,
            device_scale_factor=2.625,
            is_mobile=False,
            has_touch=False,
        ),
    )
    driver = _make_driver(options=options, browser=browser)

    asyncio.run(driver.new_context())

    _name, kwargs = browser.calls[-1]
    assert kwargs["viewport"] == {"width": 412, "height": 915}
    assert kwargs["device_scale_factor"] == 2.625
    assert kwargs["is_mobile"] is False
    assert kwargs["has_touch"] is False


def test_new_context_supports_explicit_options() -> None:
    """new_context(options) 用传入 options 而不是启动时的 options。"""
    browser = _FakeBrowser()
    driver = _make_driver(
        options=LaunchOptions(engine="chromium", kernel="chromium"),
        browser=browser,
    )
    other = LaunchOptions(
        engine="firefox",
        kernel="firefox",
        device_record=DEVICE_IPHONE,
    )

    asyncio.run(driver.new_context(other))

    _name, kwargs = browser.calls[-1]
    assert kwargs["user_agent"] == DEVICE_IPHONE["userAgent"]
    assert kwargs["is_mobile"] is False


# ---------------------------------------------------------------------------
# 5. 上下文能力
# ---------------------------------------------------------------------------


def test_context_new_page_inherits_navigation_timeout() -> None:
    """new_page 继承上下文默认导航超时，navigate 未显式给超时时兜底。"""
    context, fake_context = _make_context(default_navigation_timeout_ms=45_000)

    page = asyncio.run(context.new_page())
    asyncio.run(page.navigate("https://example.com/a"))

    assert isinstance(page, DriverPage)
    assert fake_context.page.calls[-1] == (
        "goto",
        "https://example.com/a",
        "domcontentloaded",
        45_000,
    )


def test_context_add_init_script_forwards_to_playwright() -> None:
    """add_init_script 直接转发 context.add_init_script（先注入后开页）。"""
    context, fake_context = _make_context()

    asyncio.run(context.add_init_script("window.__injected = 1;"))

    assert fake_context.calls[-1] == (
        "add_init_script",
        "window.__injected = 1;",
    )


def test_context_set_default_navigation_timeout_updates_local_default() -> None:
    """set_default_navigation_timeout 同步到 Playwright，并影响后续页面。"""
    context, fake_context = _make_context(default_navigation_timeout_ms=120_000)

    context.set_default_navigation_timeout(9_000)
    page = asyncio.run(context.new_page())
    asyncio.run(page.navigate("https://example.com/b"))

    assert fake_context.calls[0] == ("set_default_navigation_timeout", 9_000)
    assert fake_context.page.calls[-1][-1] == 9_000


# ---------------------------------------------------------------------------
# 6. 页面能力
# ---------------------------------------------------------------------------


def test_page_navigate_uses_default_and_explicit_timeout() -> None:
    """navigate 默认用上下文导航超时，显式 timeout_ms 优先。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.navigate("https://example.com/a"))
    assert fake_page.calls[-1] == (
        "goto",
        "https://example.com/a",
        "domcontentloaded",
        120_000,
    )

    asyncio.run(page.navigate("https://example.com/b", wait_until="load", timeout_ms=5_000))
    assert fake_page.calls[-1] == ("goto", "https://example.com/b", "load", 5_000)
    assert page.url == "https://example.com/b"


def test_page_evaluate_passes_arg_only_when_given() -> None:
    """evaluate 只有带参时才把 arg 传给 Playwright（无参脚本保持表达式形态）。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    assert asyncio.run(page.evaluate("1 + 1")) == {"expression": "1 + 1", "arg": None}
    assert fake_page.calls[-1] == ("evaluate", "1 + 1", None)

    result = asyncio.run(page.evaluate("(arg) => arg.x", {"x": 1}))
    assert result == {"expression": "(arg) => arg.x", "arg": {"x": 1}}
    assert fake_page.calls[-1] == ("evaluate", "(arg) => arg.x", {"x": 1})


def test_page_screenshot_default_kwargs_and_bytes() -> None:
    """默认截图：type=png、full_page=False，不传 path/quality/scale，返回 bytes。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    data = asyncio.run(page.screenshot())

    assert data == b"\x89PNG\r\n"
    assert fake_page.calls[-1] == (
        "screenshot",
        {"type": "png", "full_page": False},
    )


def test_page_screenshot_jpeg_forwards_quality_and_scale() -> None:
    """jpeg 截图保留 quality 与 scale（验证码 / 自动点击的坐标纠偏参数）。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(
        page.screenshot(
            path="/tmp/out.jpeg",
            type="jpeg",
            quality=80,
            full_page=False,
            scale="css",
        )
    )

    assert fake_page.calls[-1] == (
        "screenshot",
        {
            "type": "jpeg",
            "full_page": False,
            "path": "/tmp/out.jpeg",
            "scale": "css",
            "quality": 80,
        },
    )


def test_page_screenshot_png_drops_quality() -> None:
    """png 不传 quality（Playwright 对 png 带 quality 会报错）。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.screenshot(type="png", quality=80))

    _name, kwargs = fake_page.calls[-1]
    assert "quality" not in kwargs


def test_page_waiting_and_body_visible() -> None:
    """wait / wait_for_load_state / wait_for_selector / wait_body_visible 语义。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.wait(250))
    asyncio.run(page.wait_for_load_state())
    asyncio.run(page.wait_for_selector("#target", state="attached", timeout_ms=3_000))
    asyncio.run(page.wait_body_visible())
    asyncio.run(page.wait_body_visible(timeout_ms=1_000))

    assert ("wait_for_timeout", 250) in fake_page.calls
    assert ("wait_for_load_state", "load", 120_000) in fake_page.calls
    assert ("wait_for_selector", "#target", "attached", 3_000) in fake_page.calls
    assert ("locator", "body") in fake_page.calls
    assert ("locator.wait_for", "visible", 30_000) in fake_page.calls
    assert ("locator.wait_for", "visible", 1_000) in fake_page.calls


def test_page_frames_and_main_frame_are_wrapped() -> None:
    """frames() / main_frame 把 Playwright Frame 包装成 DriverFrame。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    frames = page.frames()
    main = page.main_frame

    assert len(frames) == len(fake_page.frames)
    assert all(isinstance(item, DriverFrame) for item in frames)
    assert isinstance(main, DriverFrame)
    assert main.url == "https://example.com/"
    assert [item.url for item in frames] == [
        "https://example.com/",
        "https://example.com/frame",
    ]


def test_frame_evaluate_passes_arg_only_when_given() -> None:
    """帧 evaluate 直通 Playwright Frame.evaluate。"""
    fake_frame = _FakeFrame("https://example.com/frame")
    frame = backend.PlaywrightFrame(fake_frame)

    assert asyncio.run(frame.evaluate("document.title")) == {
        "expression": "document.title",
        "arg": None,
    }
    assert asyncio.run(frame.evaluate("(arg) => arg", {"a": 1})) == {
        "expression": "(arg) => arg",
        "arg": {"a": 1},
    }
    assert fake_frame.calls == [
        ("document.title", None),
        ("(arg) => arg", {"a": 1}),
    ]


def test_page_input_and_lifecycle_operations() -> None:
    """鼠标 / 触摸 / 键盘 / 暂停 / 关闭逐项直通。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.mouse_move(10, 20, steps=3))
    asyncio.run(page.mouse_click(11, 21))
    asyncio.run(page.mouse_click(12, 22, button="right", click_count=2, delay_ms=15))
    asyncio.run(page.touch_tap(13, 23))
    asyncio.run(page.press("Enter"))
    asyncio.run(page.pause())
    asyncio.run(page.close())

    assert ("mouse.move", 10, 20, 3) in fake_page.calls
    assert ("mouse.click", 11, 21, 0, "left", 1) in fake_page.calls
    assert ("mouse.click", 12, 22, 15, "right", 2) in fake_page.calls
    assert ("touchscreen.tap", 13, 23) in fake_page.calls
    assert ("keyboard.press", "Enter", None) in fake_page.calls
    assert ("pause",) in fake_page.calls
    assert ("close",) in fake_page.calls


def test_page_type_text_uses_keyboard_type_with_delay() -> None:
    """type_text 直通 keyboard.type（CDP 可信按键事件）并透传 delay。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.type_text("验证码8527", delay_ms=40))

    assert fake_page.calls == [("keyboard.type", "验证码8527", 40)]


def test_page_wheel_uses_mouse_wheel() -> None:
    """wheel 直通 mouse.wheel(delta_x, delta_y)，不是 JS scrollBy。"""
    page, fake_page = _make_page(default_navigation_timeout_ms=120_000)

    asyncio.run(page.wheel(0, 1000))

    assert fake_page.calls == [("mouse.wheel", 0, 1000)]


# ---------------------------------------------------------------------------
# 7. driver.close 与静态铁律
# ---------------------------------------------------------------------------


def test_driver_close_closes_browser_and_playwright(
    fake_playwright: SimpleNamespace,
) -> None:
    """close 关闭浏览器并退出 Playwright 上下文，重复调用幂等。"""
    driver = asyncio.run(
        backend.PlaywrightDriver.launch(
            LaunchOptions(engine="chromium", kernel="chromium")
        )
    )
    browser = fake_playwright.captured[-1][2]

    asyncio.run(driver.close())
    asyncio.run(driver.close())

    assert ("close",) in browser.calls
    assert fake_playwright.exited == 1


def test_backend_does_not_import_nodriver_or_gui_modules() -> None:
    """后端文件不 import nodriver / PySide6 / libs.KunScan，且确实 import playwright。"""
    tree = ast.parse(BACKEND_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            imported.add(node.module or "")

    forbidden = ("nodriver", "PySide6", "libs.KunScan")
    for module in imported:
        for prefix in forbidden:
            assert not (module == prefix or module.startswith(prefix + ".")), module

    assert "playwright.async_api" in imported
