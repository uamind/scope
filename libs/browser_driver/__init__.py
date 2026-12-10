"""KunKun 浏览器驱动抽象层（libs/browser_driver，计划书 §3.1 / §3.3）。

对外只暴露 open_session() / select_engine() / LaunchOptions / DriverError 与四个
协议（BrowserDriver / DriverContext / DriverPage / DriverFrame）。

铁律（计划书 §3.4，会被测试断言）：

- 本包绝不 import PySide6，也绝不 import libs.KunScan；
- 本包不在模块顶层 import playwright 或 nodriver：两个后端模块只在
  open_session() 内部按需延迟导入；
- 因此 Playwright 后端（T2）与 nodriver 后端（T4）尚未交付时，import 本包依然
  成功，只有真正调用 open_session() 且对应后端缺失时才抛 DriverError（而不是
  ImportError）。

后端约定（T2 / T4 必须遵守）：

- 模块与类名见 BACKEND_TARGETS：playwright_backend.PlaywrightDriver、
  nodriver_backend.NodriverDriver；
- 后端类提供 classmethod launch(options: LaunchOptions) -> BrowserDriver；
- 传入后端的 options 已由 select_engine 解析：engine / kernel 是实际内核
  （chromium 或 firefox），driver 是实际后端（nodriver 或 playwright）。
"""

from __future__ import annotations

import importlib
from typing import Any, Final

from libs.browser_driver.contract import (
    CONTRACT_METHOD_NAMES,
    CONTRACT_PROTOCOLS,
    BrowserDriver,
    DriverContext,
    DriverFrame,
    DriverPage,
    protocol_members,
)
from libs.browser_driver.errors import (
    DEFAULT_ENGINE_ERR_CODE,
    ENGINE_ERR_CODE_BY_KIND,
    DriverError,
    DriverErrorKind,
    engine_err_code_name,
)
from libs.browser_driver.options import (
    ALLOWED_PROXY_SCHEMES,
    DEFAULT_DRIVER,
    DEFAULT_NAVIGATION_TIMEOUT_MS,
    DRIVER_ENV_VAR,
    MAX_TIMEOUT_MS,
    MAX_VIEWPORT_DIMENSION,
    LaunchOptions,
    Viewport,
    default_driver,
)
from libs.browser_driver.preflight import (
    engine_mismatch_warnings,
    require_kernel_available,
)
from libs.browser_driver.selector import (
    ALLOWED_DRIVERS,
    ALLOWED_ENGINES,
    BACKEND_NODRIVER,
    BACKEND_PLAYWRIGHT,
    BROWSERSCAN_HOST,
    DRIVER_AUTO,
    ENGINE_AUTO,
    HTTP_PROXY_SCHEMES,
    KERNEL_CHROMIUM,
    KERNEL_FIREFOX,
    is_browserscan_url,
    normalize_driver,
    normalize_engine,
    proxy_is_http,
    resolve_backend,
    select_engine,
)

__all__ = [
    "ALLOWED_DRIVERS",
    "ALLOWED_ENGINES",
    "ALLOWED_PROXY_SCHEMES",
    "BACKEND_NODRIVER",
    "BACKEND_PLAYWRIGHT",
    "BACKEND_TARGETS",
    "BROWSERSCAN_HOST",
    "CONTRACT_METHOD_NAMES",
    "CONTRACT_PROTOCOLS",
    "DEFAULT_DRIVER",
    "DEFAULT_ENGINE_ERR_CODE",
    "DEFAULT_NAVIGATION_TIMEOUT_MS",
    "DRIVER_AUTO",
    "DRIVER_ENV_VAR",
    "ENGINE_AUTO",
    "ENGINE_ERR_CODE_BY_KIND",
    "HTTP_PROXY_SCHEMES",
    "KERNEL_CHROMIUM",
    "KERNEL_FIREFOX",
    "MAX_TIMEOUT_MS",
    "MAX_VIEWPORT_DIMENSION",
    "BrowserDriver",
    "DriverContext",
    "DriverError",
    "DriverErrorKind",
    "DriverFrame",
    "DriverPage",
    "LaunchOptions",
    "Viewport",
    "default_driver",
    "engine_err_code_name",
    "engine_mismatch_warnings",
    "is_browserscan_url",
    "normalize_driver",
    "normalize_engine",
    "open_session",
    "protocol_members",
    "proxy_is_http",
    "require_kernel_available",
    "resolve_backend",
    "select_engine",
]

#: 后端注册表：backend -> (模块名, 驱动类名)。
#: 这里只保存字符串，真正的 import 发生在 _load_backend() 内部，保证后端模块
#: 尚未交付时 import libs.browser_driver 不会 ImportError。
BACKEND_TARGETS: Final[dict[str, tuple[str, str]]] = {
    BACKEND_NODRIVER: ("libs.browser_driver.nodriver_backend", "NodriverDriver"),
    BACKEND_PLAYWRIGHT: (
        "libs.browser_driver.playwright_backend",
        "PlaywrightDriver",
    ),
}

_BACKEND_INSTALL_HINTS: Final[dict[str, str]] = {
    BACKEND_NODRIVER: "确认已执行 uv sync（nodriver>=0.50,<0.51）且 libs/browser_driver/nodriver_backend.py 已交付",
    BACKEND_PLAYWRIGHT: "确认已执行 uv sync（playwright）且 libs/browser_driver/playwright_backend.py 已交付",
}


def _load_backend(backend: str) -> Any:
    """延迟导入后端模块并返回驱动类；缺失时抛 DriverError 而不是 ImportError。"""
    target = BACKEND_TARGETS.get(backend)
    if target is None:
        raise DriverError.unsupported(
            f"未知浏览器后端: {backend!r}",
            f"可选后端: {', '.join(sorted(BACKEND_TARGETS))}",
            backend=backend,
        )
    module_name, class_name = target
    hint = _BACKEND_INSTALL_HINTS.get(backend, "确认后端模块已交付")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise DriverError.launch(
            f"{backend} 后端未就绪：无法导入 {module_name}（{exc}）",
            hint,
            backend=backend,
            cause=exc,
        ) from exc
    driver_cls = getattr(module, class_name, None)
    if driver_cls is None or not callable(getattr(driver_cls, "launch", None)):
        raise DriverError.launch(
            f"{backend} 后端未就绪：{module_name} 缺少 classmethod launch 的 {class_name}",
            hint,
            backend=backend,
        )
    return driver_cls


async def open_session(
    options: LaunchOptions | None = None,
    *,
    target_url: str | None = None,
    chrome_flag: bool | None = None,
    firefox_available: bool = True,
) -> BrowserDriver:
    """按计划书 §3.2 选择内核与后端，延迟导入后端模块并启动浏览器。

    参数：
        options：启动参数；None 时使用默认值（driver 读取环境变量
            KUNKUN_BROWSER_DRIVER，缺省 nodriver）。
        target_url：目标地址，用于 BrowserScan 强制 Firefox 判定；缺省取
            options.target_url。
        chrome_flag：GUI「是否勾选外部浏览器」开关；仅在 engine="auto" 时生效，
            True 等价于 engine="chromium"。
        firefox_available：Firefox 是否可用；调用方用 libs/browser_paths 解析后传入。

    返回：
        已启动且满足 BrowserDriver 契约的驱动实例。

    异常：
        DriverError：后端未交付 / 启动失败 / 返回对象不满足契约；
        TypeError：options 不是 LaunchOptions。
    """
    if options is None:
        options = LaunchOptions()
    if not isinstance(options, LaunchOptions):
        raise TypeError(
            f"options 必须是 LaunchOptions，实际为 {type(options).__name__}"
        )
    resolved_target = target_url if target_url is not None else options.target_url
    kernel, backend = select_engine(
        engine=options.engine,
        driver_pref=options.driver,
        chrome_flag=chrome_flag,
        target_url=resolved_target,
        proxy=options.proxy,
        firefox_available=firefox_available,
    )
    resolved_options = options.with_resolution(kernel, backend)
    driver_cls = _load_backend(backend)
    try:
        driver = await driver_cls.launch(resolved_options)
    except DriverError:
        raise
    except Exception as exc:  # 后端异常统一收敛成 DriverError
        raise DriverError.launch(
            f"{backend} 后端启动失败: {exc}",
            "检查浏览器可执行文件、代理与 user_data_dir 配置",
            backend=backend,
            cause=exc,
        ) from exc
    try:
        satisfies_contract = isinstance(driver, BrowserDriver)
    except Exception:  # noqa: BLE001 - 契约探测本身失败也按不满足处理
        satisfies_contract = False
    if not satisfies_contract:
        raise DriverError.launch(
            f"{backend} 后端返回对象不满足 BrowserDriver 契约",
            "后端类必须实现 contract.py 声明的全部成员",
            backend=backend,
        )
    return driver
