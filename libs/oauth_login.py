"""OAuth 登录入口（`main.py --oauth-launch`）。

外部程序（CLIProxyAPI）以子进程方式拉起本模块，用指定代理、独立
``user-data-dir`` 和指定设备指纹打开 OAuth 授权页，用户手动完成登录后按
冻结契约向 stdout 输出 ``OAUTH_STATUS:<status>`` 状态行并退出。

浏览器驱动分派（BROWSER_DRIVER 灰度，计划书 §4.6 / Task 5）：

- 设备是 Chromium 家族且 ``KUNKUN_BROWSER_DRIVER=nodriver``（默认）时，走
  ``libs.browser_driver.open_session``：nodriver 的 ``Config.user_data_dir`` 直接就是
  Chromium profile 目录，``--user-data-dir`` 的持久登录语义由驱动层保持；
- 设备是 Firefox / Safari 家族（内核只能由 Playwright 驱动，计划书 §1.4），或
  ``KUNKUN_BROWSER_DRIVER=playwright``（完整回滚）时，保留迁移前的
  ``launch_persistent_context`` 路径。

之所以不是「一律 open_session」：冻结的 ``BrowserDriver`` 契约当前没有 persistent
context 与页面事件（``context.on`` / ``page.on`` / ``is_closed``）能力，把 Firefox 与
回滚路径也切到契约会丢掉 ``--user-data-dir`` 持久登录与关闭/导航监听，属于净损失；
给 ``playwright_backend`` 增加 persistent context 支持是可选后续，不在本次迁移范围。

本模块不实例化 ``KunScan`` 的扫码任务类，也不修改既有 GUI/任务链路，只复用
设备配置读取、内核判定、``browser_paths`` 启动参数和 ``Ruln`` 指纹注入能力。
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.async_api import BrowserContext, Frame, Page, async_playwright
from playwright.async_api import Error as PlaywrightError

from config.configs import (
    DEFAULT_PROXY_SCHEME,
    DEVICE_CONFIG_DATA_FILE,
    OAUTH_ACCEPT_LANGUAGE,
    OAUTH_BROWSER_LAUNCH_TIMEOUT_MS,
    OAUTH_COMPLETED_GRACE_SECONDS,
    OAUTH_DEFAULT_DEVICE_MODE,
    OAUTH_DEVICE_MODES,
    OAUTH_LAUNCH_FLAG,
    OAUTH_LAUNCH_TIMEOUT_SECONDS,
    OAUTH_NO_PROXY_SENTINEL,
    OAUTH_PROXY_SCHEMES,
    OAUTH_STATUS_CLOSED,
    OAUTH_STATUS_COMPLETED,
    OAUTH_STATUS_FAILED,
    OAUTH_STATUS_PREFIX,
    PAGE_GOTO_TIMEOUT_MS,
    resolve_browser_driver,
)
from libs import Ruln, browser_paths, device_config
from libs.browser_driver import LaunchOptions, open_session
from libs.browser_driver.contract import BrowserDriver, DriverPage
from libs.browser_driver.selector import BACKEND_NODRIVER
from libs.logtools import RESOURCE_PATH, RUNNING_PATH

_FIREFOX_UA_MARKERS = ("Firefox/", "FxiOS/")
_CHROMIUM_UA_MARKERS = (
    "Chrome/",
    "CriOS/",
    "Chromium/",
    "Edg/",
    "EdgA/",
    "OPR/",
    "SamsungBrowser/",
    "HuaweiBrowser/",
    "UCBrowser/",
)
_CHROMIUM_BROWSER_NAMES = {"chrome", "chromium", "edge"}
_DEVICE_SORT_FIELDS = (
    "userAgent",
    "platform",
    "width",
    "height",
    "pixelRatio",
    "renderer",
    "browser",
    "version",
)
_HTTP_PROXY_SCHEMES = {"http", "https"}
_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_SECRET_QUERY_PATTERN = re.compile(
    r"(?i)\b(code|access_token|refresh_token|id_token|token)=([^&\s]+)"
)
_POLL_INTERVAL_SECONDS = 0.25


class OAuthArgsError(ValueError):
    """OAuth CLI 参数不合法。"""


class OAuthLaunchError(RuntimeError):
    """OAuth 浏览器启动或运行失败。"""


class _OAuthArgumentParser(argparse.ArgumentParser):
    """把 argparse 的退出式报错转换成可捕获异常，保证能输出 failed 状态。"""

    def error(self, message: str) -> NoReturn:
        raise OAuthArgsError(message)


@dataclass(frozen=True, slots=True)
class ProxyConfig:
    """已校验的代理参数。"""

    url: str
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    @property
    def engine_scheme(self) -> str:
        """Playwright 内核接受的代理协议；socks5h 按 socks5 处理。"""
        return "socks5" if self.scheme == "socks5h" else self.scheme

    @property
    def engine_server(self) -> str:
        """去掉 userinfo 的代理服务器地址，凭据单独传给 Playwright。"""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.engine_scheme}://{host}:{self.port}"


@dataclass(frozen=True, slots=True)
class OAuthLaunchArgs:
    """`--oauth-launch` 的解析结果。"""

    url: str
    proxy: str | None
    profile_id: str
    device_mode: str
    user_data_dir: Path
    headless: bool = False
    callback_prefix: str | None = None
    redirect_host: str | None = None


def parse_oauth_args(argv: Sequence[str]) -> OAuthLaunchArgs:
    """解析并校验 `--oauth-launch` 参数。"""
    parser = _OAuthArgumentParser(prog="main.py --oauth-launch")
    parser.add_argument(OAUTH_LAUNCH_FLAG, action="store_true", dest="oauth_launch")
    parser.add_argument("--url", required=True, help="OAuth 授权 URL")
    parser.add_argument(
        "--proxy", required=True, help=f"代理 URL；{OAUTH_NO_PROXY_SENTINEL} 表示无代理"
    )
    parser.add_argument("--profile-id", required=True, help="账号 profile id")
    parser.add_argument(
        "--device-mode",
        choices=OAUTH_DEVICE_MODES,
        default=OAUTH_DEFAULT_DEVICE_MODE,
        help="设备配置模式",
    )
    parser.add_argument("--user-data-dir", required=True, help="浏览器用户数据目录")
    parser.add_argument("--headless", action="store_true", help="无头模式")
    parser.add_argument("--callback-prefix", default=None, help="登录完成回调 URL 前缀")

    namespace = parser.parse_args(list(argv))

    url = _validate_http_url(namespace.url, "url")
    proxy = normalize_proxy(namespace.proxy)
    profile_id = str(namespace.profile_id or "").strip()
    if not profile_id:
        raise OAuthArgsError("profile-id 不能为空")
    user_data_dir = _prepare_user_data_dir(namespace.user_data_dir)
    callback_prefix = None
    if namespace.callback_prefix is not None:
        callback_prefix = _validate_http_url(
            namespace.callback_prefix, "callback-prefix"
        )

    return OAuthLaunchArgs(
        url=url,
        proxy=proxy,
        profile_id=profile_id,
        device_mode=namespace.device_mode,
        user_data_dir=user_data_dir,
        headless=bool(namespace.headless),
        callback_prefix=callback_prefix,
        redirect_host=extract_redirect_host(url),
    )


def _validate_http_url(value: str, label: str) -> str:
    text = str(value or "").strip()
    parts = urlsplit(text)
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.netloc
        or not parts.hostname
    ):
        raise OAuthArgsError(f"{label} 必须是合法的 http/https URL")
    return text


def _prepare_user_data_dir(value: str) -> Path:
    text = str(value or "").strip()
    if not text:
        raise OAuthArgsError("user-data-dir 不能为空")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OAuthArgsError(
            f"user-data-dir 创建失败: {exc.strerror or 'unknown error'}"
        ) from exc
    if not path.is_dir():
        raise OAuthArgsError("user-data-dir 不是目录")
    return path


def normalize_proxy(value: str) -> str | None:
    """把 `-` 归一为无代理；裸 ip:port 按项目约定补 socks5。"""
    text = str(value or "").strip()
    if not text:
        raise OAuthArgsError(
            f"proxy 不能为空；无代理请传 {OAUTH_NO_PROXY_SENTINEL}"
        )
    if text == OAUTH_NO_PROXY_SENTINEL:
        return None
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        text = f"{DEFAULT_PROXY_SCHEME}://{text}"
    return parse_proxy_config(text).url


def parse_proxy_config(proxy_url: str) -> ProxyConfig:
    """校验代理 URL 并拆出内核需要的字段。"""
    parts = urlsplit(proxy_url)
    scheme = parts.scheme.lower()
    if scheme not in OAUTH_PROXY_SCHEMES:
        raise OAuthArgsError(
            "proxy 协议不受支持（支持 http/https/socks5/socks5h/socks4）"
        )
    if not parts.hostname:
        raise OAuthArgsError("proxy 必须包含主机")
    try:
        port = parts.port
    except ValueError as exc:
        raise OAuthArgsError("proxy 端口非法") from exc
    if port is None or not 1 <= port <= 65535:
        raise OAuthArgsError("proxy 必须包含有效端口")
    return ProxyConfig(
        url=proxy_url,
        scheme=scheme,
        host=parts.hostname,
        port=port,
        username=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
    )


def extract_redirect_host(auth_url: str) -> str | None:
    """从授权 URL 的 redirect_uri 查询参数中提取回调 host。"""
    query = parse_qs(urlsplit(auth_url).query)
    redirect_uri = (query.get("redirect_uri") or [""])[0]
    if not redirect_uri:
        return None
    host = urlsplit(redirect_uri).hostname
    return host.lower() if host else None


def url_matches_completion(url: str, args: OAuthLaunchArgs) -> bool:
    """判断当前页面 URL 是否代表登录流程完成。

    优先使用 ``--callback-prefix`` 前缀匹配；未提供时退化为“离开授权页且
    落到 redirect_uri 同 host”，这是无回调前缀时的尽力而为策略。
    """
    if not url:
        return False
    if args.callback_prefix:
        return url.startswith(args.callback_prefix)
    if args.redirect_host:
        host = (urlsplit(url).hostname or "").lower()
        return url != args.url and host == args.redirect_host
    return False


def select_device_by_profile_id(devices: Sequence[dict], profile_id: str) -> dict:
    """按 profile-id 的稳定哈希从设备池中确定性选取一套设备配置。"""
    usable = [item for item in devices if str(item.get("userAgent") or "").strip()]
    if not usable:
        raise OAuthLaunchError("设备配置池为空，无法启动 OAuth 浏览器")
    ordered = sorted(usable, key=_device_sort_key)
    digest = hashlib.sha256(profile_id.encode("utf-8")).digest()
    index = int.from_bytes(digest[:8], "big") % len(ordered)
    return copy.deepcopy(ordered[index])


def _device_sort_key(device: dict) -> tuple[str, ...]:
    return tuple(str(device.get(field) or "") for field in _DEVICE_SORT_FIELDS)


def load_oauth_device(args: OAuthLaunchArgs) -> dict:
    """读取指定模式的设备池并按 profile-id 选取设备。"""
    config_file = device_config.resolve_device_config_file(
        RUNNING_PATH, RESOURCE_PATH, DEVICE_CONFIG_DATA_FILE
    )
    config = device_config.load_device_config(config_file)
    modes = config.get("modes") if isinstance(config, dict) else None
    mode_pool = (modes or {}).get(args.device_mode) or {}
    devices = [
        device_config.normalize_device_record(item, mode=args.device_mode)
        for group in ("android", "iphone")
        for item in mode_pool.get(group, [])
    ]
    return select_device_by_profile_id(devices, args.profile_id)


def device_kernel_family(device: dict) -> str:
    """按设备 UA 判定应使用的内核家族。

    Chrome/Chromium 系 UA 固定走 Chromium；Firefox 系走 Firefox；Safari/移动
    应用 WebView UA 沿用项目既有默认分支走 Firefox（Playwright 没有 Safari
    内核，且项目没有 WebKit 指纹注入链路），避免出现 Safari UA + Chromium。
    """
    user_agent = str(device.get("userAgent") or "")
    if any(marker in user_agent for marker in _FIREFOX_UA_MARKERS):
        return "firefox"
    if any(marker in user_agent for marker in _CHROMIUM_UA_MARKERS):
        return "chromium"
    browser_name = str(device.get("browser") or "").strip().lower()
    if browser_name in _CHROMIUM_BROWSER_NAMES:
        return "chromium"
    return "firefox"


def should_launch_chromium(device: dict) -> bool:
    """复用 KunScan 的内核分支逻辑决定是否启动 Chromium。"""
    from libs.KunScan import should_use_chromium_for_device

    chrome_flag = device_kernel_family(device) == "chromium"
    return bool(should_use_chromium_for_device(chrome_flag, device))


def build_fingerprint_seed(device: dict, proxy_url: str | None) -> str:
    """与 KunScan 保持一致的指纹 seed 形态（代理只取 host，避免凭据进入 seed）。"""
    proxy_component = ""
    if proxy_url:
        proxy_component = parse_proxy_config(proxy_url).engine_server
    return (
        f"{device.get('userAgent', '')}|"
        f"{device.get('width')}x{device.get('height')}|"
        f"{device.get('pixelRatio')}|"
        f"{device.get('renderer', '')}|"
        f"{proxy_component}"
    )


def status_for_window_close(args: OAuthLaunchArgs) -> str:
    """无 callback-prefix 时窗口关闭视为完成，否则视为用户提前关闭。

    未提供 ``--callback-prefix`` 时没有可靠的成功信号，只能把“用户关闭窗口”
    当作登录流程结束（尽力而为）；提供前缀时关闭即代表未命中回调。
    """
    if args.callback_prefix is None:
        return OAUTH_STATUS_COMPLETED
    return OAUTH_STATUS_CLOSED


def summarize_exception(exc: BaseException) -> str:
    """生成不含完整 URL/凭据的 stderr 摘要。"""
    text = f"{type(exc).__name__}: {exc}".strip()
    text = _URL_PATTERN.sub("<url>", text)
    text = _SECRET_QUERY_PATTERN.sub(r"\1=<redacted>", text)
    return text[:500]


def emit_oauth_status(status: str) -> None:
    """向 stdout 输出唯一的状态行并立即 flush。"""
    print(f"{OAUTH_STATUS_PREFIX}{status}", flush=True)


def write_error_summary(context: str, exc: BaseException) -> None:
    """把脱敏后的错误摘要写到 stderr。"""
    print(
        f"OAUTH_ERROR: {context}: {summarize_exception(exc)}",
        file=sys.stderr,
        flush=True,
    )


def _emit_failed(exc: BaseException) -> None:
    emit_oauth_status(OAUTH_STATUS_FAILED)
    write_error_summary("OAuth 登录失败", exc)


def _resolve_executable(use_chromium: bool) -> str | None:
    """OAuth 启动用的可执行文件路径（统一委托 browser_provision 的兼容壳）。

    `libs.browser_paths` 从 3.0.0 起只是壳：候选来源（注册表 / Cask / snap /
    flatpak / 托管安装）都在 `browser_provision.api` 里，签名与语义保持 2.9.0 不变。
    """
    if use_chromium:
        return browser_paths.resolve_chrome_path()
    return browser_paths.resolve_firefox_path(str(RESOURCE_PATH))


def _chromium_launch_args() -> list[str]:
    return [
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
    ]


def _firefox_launch_args() -> list[str]:
    return ["--disable-gpu", "--disable-software-rasterizer"]


def _chromium_proxy_option(proxy: ProxyConfig) -> dict[str, str]:
    option = {"server": proxy.engine_server}
    # Playwright 仅支持 HTTP(S) 代理认证；SOCKS4/5 带凭据会直接报错。
    if proxy.engine_scheme in _HTTP_PROXY_SCHEMES:
        if proxy.username:
            option["username"] = proxy.username
        if proxy.password:
            option["password"] = proxy.password
    return option


def _firefox_proxy_prefs(proxy: ProxyConfig) -> dict[str, object]:
    if proxy.engine_scheme in _HTTP_PROXY_SCHEMES:
        return {
            "network.proxy.type": 1,
            "network.proxy.http": proxy.host,
            "network.proxy.http_port": proxy.port,
            "network.proxy.ssl": proxy.host,
            "network.proxy.ssl_port": proxy.port,
            "network.proxy.no_proxies_on": "",
        }
    return {
        "network.proxy.type": 1,
        "network.proxy.socks": proxy.host,
        "network.proxy.socks_port": proxy.port,
        "network.proxy.socks_version": 4 if proxy.engine_scheme == "socks4" else 5,
        "network.proxy.socks_remote_dns": True,
        "network.proxy.no_proxies_on": "",
        "network.stricttransportsecurity.preloadlist": True,
    }


def _build_launch_options(
    args: OAuthLaunchArgs,
    device: dict,
    use_chromium: bool,
    fingerprint_profile: dict,
) -> dict[str, object]:
    """按 KunScan 既有参数形态构造 launch_persistent_context 参数。"""
    user_agent = str(device.get("userAgent") or "")
    width = int(device.get("width") or 1280)
    height = int(device.get("height") or 720)
    pixel_ratio = float(device.get("pixelRatio") or 1.0)
    proxy = parse_proxy_config(args.proxy) if args.proxy else None
    if (
        proxy is not None
        and proxy.engine_scheme not in _HTTP_PROXY_SCHEMES
        and (proxy.username or proxy.password)
    ):
        raise OAuthLaunchError("当前浏览器内核不支持带凭据的 SOCKS 代理")
    options: dict[str, object] = {
        "headless": args.headless,
        "timeout": OAUTH_BROWSER_LAUNCH_TIMEOUT_MS,
        "user_agent": user_agent,
        "device_scale_factor": pixel_ratio,
        "has_touch": True,
        "ignore_https_errors": True,
        "locale": "zh-CN",
        "extra_http_headers": {"Accept-Language": OAUTH_ACCEPT_LANGUAGE},
        "viewport": {"width": width, "height": height},
        "is_mobile": bool(use_chromium and "Android" in user_agent),
    }
    if use_chromium:
        options["args"] = _chromium_launch_args()
        if proxy is not None:
            options["proxy"] = _chromium_proxy_option(proxy)
    else:
        firefox_prefs: dict[str, object] = {
            **Ruln.firefox_fingerprint_prefs(device, fingerprint_profile)
        }
        if proxy is not None:
            firefox_prefs.update(_firefox_proxy_prefs(proxy))
        options["args"] = _firefox_launch_args()
        options["firefox_user_prefs"] = firefox_prefs
    return browser_paths.launch_kwargs(_resolve_executable(use_chromium), **options)


class _OAuthCompletionWatcher:
    """监听主页面导航与浏览器关闭，输出完成/关闭结果。"""

    def __init__(
        self, args: OAuthLaunchArgs, context: BrowserContext, page: Page
    ) -> None:
        self._args = args
        self._context = context
        self._page = page
        self._completed = asyncio.Event()
        self._closed = asyncio.Event()

    def attach(self) -> None:
        self._wire_page(self._page)
        self._context.on("close", self._mark_closed)
        self._context.on("page", self._wire_page)

    def _wire_page(self, page: Page) -> None:
        page.on("close", self._mark_closed)
        page.on("framenavigated", self._on_frame)

    def _mark_closed(self, *_args: object) -> None:
        self._closed.set()

    def _on_frame(self, frame: Frame) -> None:
        if self._closed.is_set():
            return
        try:
            if frame != frame.page.main_frame:
                return
            if url_matches_completion(frame.url, self._args):
                self._completed.set()
        except PlaywrightError as exc:
            write_error_summary("OAuth 导航事件处理失败", exc)

    def is_closed(self) -> bool:
        return self._closed.is_set()

    def matches(self, url: str) -> bool:
        return url_matches_completion(url, self._args)

    @staticmethod
    def _page_url(page: Page) -> str:
        try:
            return str(page.url)
        except PlaywrightError:
            return ""

    def _current_urls(self) -> list[str]:
        pages = [self._page, *getattr(self._context, "pages", [])]
        return [url for url in (self._page_url(page) for page in pages) if url]

    async def wait_for_outcome(self, deadline: float) -> str:
        while True:
            if self._completed.is_set():
                return await self._completed_outcome()
            if self.is_closed() or self._page.is_closed():
                return status_for_window_close(self._args)
            if any(self.matches(url) for url in self._current_urls()):
                return await self._completed_outcome()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OAuthLaunchError("等待用户完成登录超时")
            await asyncio.sleep(min(_POLL_INTERVAL_SECONDS, remaining))

    @staticmethod
    async def _completed_outcome() -> str:
        # 命中回调后留一点时间让本地回调服务读完请求/返回响应。
        await asyncio.sleep(OAUTH_COMPLETED_GRACE_SECONDS)
        return OAUTH_STATUS_COMPLETED


async def _close_quietly(context: BrowserContext) -> None:
    try:
        await context.close()
    except PlaywrightError as exc:
        write_error_summary("OAuth 浏览器关闭时出现错误", exc)


def _remaining_ms(deadline: float) -> int:
    return max(0, int((deadline - time.monotonic()) * 1000))


async def _launch_and_wait(args: OAuthLaunchArgs) -> str:
    """OAuth 入口启动分派：Chromium 走驱动层，Firefox / 回滚通道保留 Playwright。

    - KUNKUN_BROWSER_DRIVER=nodriver（默认）且设备是 Chromium 家族：使用
      libs.browser_driver.open_session；nodriver 的 Config.user_data_dir 直接就是
      Chromium profile 目录，--user-data-dir 的持久登录语义保持不变；
    - Firefox 设备（内核只能由 Playwright 驱动，计划书 §1.4）或
      KUNKUN_BROWSER_DRIVER=playwright（完整回滚）：继续使用迁移前的
      launch_persistent_context 路径。契约当前没有 persistent context 与页面事件
      能力，强行切驱动会丢失 user_data_dir 持久化与关闭/导航事件监听。
    """
    device = load_oauth_device(args)
    use_chromium = should_launch_chromium(device)
    if use_chromium and resolve_browser_driver() == BACKEND_NODRIVER:
        return await _launch_and_wait_nodriver(args, device)
    return await _launch_and_wait_playwright(args, device, use_chromium)


async def _launch_and_wait_playwright(
    args: OAuthLaunchArgs, device: dict, use_chromium: bool
) -> str:
    """迁移前的 Playwright 路径：持久化上下文 + 导航事件监听（Firefox / 回滚）。"""
    fingerprint_seed = build_fingerprint_seed(device, args.proxy)
    fingerprint_profile = Ruln.build_fingerprint_profile(device, fingerprint_seed)
    deadline = time.monotonic() + OAUTH_LAUNCH_TIMEOUT_SECONDS

    launch_options = _build_launch_options(
        args, device, use_chromium, fingerprint_profile
    )
    async with async_playwright() as playwright:
        browser_type = playwright.chromium if use_chromium else playwright.firefox
        context = await browser_type.launch_persistent_context(
            str(args.user_data_dir), **launch_options
        )
        try:
            await context.add_init_script(
                Ruln.fingerprint_spoof_js(device, fingerprint_seed)
            )
            page = context.pages[0] if context.pages else await context.new_page()
            watcher = _OAuthCompletionWatcher(args, context, page)
            watcher.attach()

            remaining_ms = _remaining_ms(deadline)
            if remaining_ms <= 0:
                raise OAuthLaunchError("等待用户完成登录超时")
            try:
                await page.goto(
                    args.url,
                    wait_until="domcontentloaded",
                    timeout=min(PAGE_GOTO_TIMEOUT_MS, remaining_ms),
                )
            except Exception:
                if watcher.is_closed() or page.is_closed():
                    return status_for_window_close(args)
                raise
            if watcher.matches(page.url):
                await asyncio.sleep(OAUTH_COMPLETED_GRACE_SECONDS)
                return OAUTH_STATUS_COMPLETED
            return await watcher.wait_for_outcome(deadline)
        finally:
            await _close_quietly(context)


async def _launch_and_wait_nodriver(
    args: OAuthLaunchArgs, device: dict
) -> str:
    """驱动层路径（nodriver / Chromium）：契约 API + user_data_dir 持久 profile。"""
    fingerprint_seed = build_fingerprint_seed(device, args.proxy)
    deadline = time.monotonic() + OAUTH_LAUNCH_TIMEOUT_SECONDS
    driver = await open_session(
        LaunchOptions(
            engine="chromium",
            kernel="chromium",
            driver=BACKEND_NODRIVER,
            headless=args.headless,
            proxy=args.proxy,
            device_record=device,
            user_data_dir=str(args.user_data_dir),
            timeout_ms=PAGE_GOTO_TIMEOUT_MS,
            target_url=args.url,
        ),
        target_url=args.url,
        firefox_available=bool(_resolve_executable(False)),
    )
    try:
        context = await driver.new_context()
        context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)
        await context.add_init_script(
            Ruln.fingerprint_spoof_js(device, fingerprint_seed)
        )
        page = await context.new_page()

        remaining_ms = _remaining_ms(deadline)
        if remaining_ms <= 0:
            raise OAuthLaunchError("等待用户完成登录超时")
        try:
            await page.navigate(
                args.url,
                wait_until="domcontentloaded",
                timeout_ms=min(PAGE_GOTO_TIMEOUT_MS, remaining_ms),
            )
        except Exception:  # 导航失败要区分“窗口被关闭”与真错误
            if _page_url(page) is None:
                return status_for_window_close(args)
            raise
        if url_matches_completion(page.url, args):
            await asyncio.sleep(OAUTH_COMPLETED_GRACE_SECONDS)
            return OAUTH_STATUS_COMPLETED
        return await _wait_for_outcome_nodriver(page, args, deadline)
    finally:
        await _close_driver_quietly(driver)


def _page_url(page: DriverPage) -> str | None:
    """读取当前 URL；页面/浏览器已被关闭时返回 None（契约没有 is_closed 接口）。"""
    try:
        return str(page.url or "")
    except Exception:  # noqa: BLE001 - 各后端在关闭后抛出的异常类型不同
        return None


async def _wait_for_outcome_nodriver(
    page: DriverPage, args: OAuthLaunchArgs, deadline: float
) -> str:
    """轮询页面 URL 等待登录完成；命中回调前缀或在窗口关闭时返回状态。"""
    while True:
        url = _page_url(page)
        if url is not None and url_matches_completion(url, args):
            await asyncio.sleep(OAUTH_COMPLETED_GRACE_SECONDS)
            return OAUTH_STATUS_COMPLETED
        if url is None:
            return status_for_window_close(args)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OAuthLaunchError("等待用户完成登录超时")
        await asyncio.sleep(min(_POLL_INTERVAL_SECONDS, remaining))


async def _close_driver_quietly(driver: BrowserDriver) -> None:
    try:
        await driver.close()
    except Exception as exc:  # noqa: BLE001 - 关闭失败不影响已确定的登录状态
        write_error_summary("OAuth 浏览器关闭时出现错误", exc)


async def run_oauth_launch(args: OAuthLaunchArgs) -> int:
    """执行 OAuth 登录并返回进程退出码（completed=0，其余=1）。"""
    try:
        status = await _launch_and_wait(args)
    except Exception as exc:  # noqa: BLE001 - 契约要求任何运行期异常都转成 failed
        _emit_failed(exc)
        return 1
    emit_oauth_status(status)
    return 0 if status == OAUTH_STATUS_COMPLETED else 1
