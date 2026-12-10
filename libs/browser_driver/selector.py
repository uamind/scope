"""内核（Gecko / Blink）与后端（Playwright / nodriver）选择规则（计划书 §3.2）。

本模块只有一个纯函数 select_engine：不读环境变量、不访问磁盘、不缓存任何状态，
所有输入显式传入。libs/KunScan.py 与 libs/kunkun_engine/session.py 都调用它，
消除两份复制粘贴的内核判定。

规则与 §3.2 表格逐行对应（优先级从高到低）：

============  ==================================================  =====================
规则          条件                                                结果
============  ==================================================  =====================
R4            auto 且目标站命中 is_browserscan_url                 Firefox / Playwright
R3a           engine="firefox"（显式指定内核）                     Firefox / Playwright
R3b           engine="chromium" 或勾选外部浏览器                   Chromium / 驱动偏好
R2            engine="auto" 且 Firefox 不可用                     Chromium / 驱动偏好
R1            engine="auto"（默认，未勾选外部浏览器）              Firefox / Playwright
R5            内核为 Firefox 且代理是 http(s)://                  Chromium / 驱动偏好
============  ==================================================  =====================

「驱动偏好」即 driver_pref：nodriver（默认）/ playwright；auto、None 或空串等价于
默认值。Firefox 内核只能由 Playwright 驱动（计划书 §2.2 C1：nodriver 只支持
Chromium 系浏览器），因此内核为 Firefox 时后端一律 Playwright。

优先级说明（与现有行为逐条对齐）：

- R4 只对默认意图生效：仅当 engine="auto" 且未 chrome_flag 时，BrowserScan 页强制
  Firefox（与 libs/kunkun_engine/session.py:313-317 的「先按代理回退、再按 BrowserScan
  强制回滚 Firefox」顺序等价：BrowserScan 页即使代理是 http(s) 也保持 Firefox，不被
  R5 覆盖）；用户显式选择 chromium（或勾选外部浏览器）时跳过 R4、按 R3b 执行——显式
  选择必须被尊重（计划书 §4.4 冲突 1）；
- R3b 的 chrome_flag 是 GUI「是否勾选外部浏览器」的布尔开关，仅在 engine="auto" 时
  参与判定；engine 显式指定时以 engine 为准；
- R5 只在确定后的目标内核为 Firefox 时触发（显式 engine="firefox" 同样适用，
  与 libs/kunkun_engine/session.py:313-315 的既有回退顺序一致）；回退后的后端仍按
  驱动偏好选择；
- R4 是唯一会跳过 R5 的分支：auto 模式下 BrowserScan 页保持 Firefox，与既有强制规则一致。
"""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

__all__ = [
    "ALLOWED_DRIVERS",
    "ALLOWED_ENGINES",
    "BACKEND_NODRIVER",
    "BACKEND_PLAYWRIGHT",
    "BROWSERSCAN_HOST",
    "DRIVER_AUTO",
    "ENGINE_AUTO",
    "HTTP_PROXY_SCHEMES",
    "KERNEL_CHROMIUM",
    "KERNEL_FIREFOX",
    "is_browserscan_url",
    "normalize_driver",
    "normalize_engine",
    "proxy_is_http",
    "resolve_backend",
    "select_engine",
]

#: 内核取值：auto 表示「按驱动偏好与可用性自动判定」。
ENGINE_AUTO: Final = "auto"
KERNEL_CHROMIUM: Final = "chromium"
KERNEL_FIREFOX: Final = "firefox"
ALLOWED_ENGINES: Final[tuple[str, ...]] = (
    ENGINE_AUTO,
    KERNEL_CHROMIUM,
    KERNEL_FIREFOX,
)

#: 驱动取值：auto 表示跟随默认（nodriver）。
DRIVER_AUTO: Final = "auto"
BACKEND_NODRIVER: Final = "nodriver"
BACKEND_PLAYWRIGHT: Final = "playwright"
ALLOWED_DRIVERS: Final[tuple[str, ...]] = (
    DRIVER_AUTO,
    BACKEND_NODRIVER,
    BACKEND_PLAYWRIGHT,
)

#: BrowserScan 指纹检测站根域名：auto 模式下该站强制 Firefox（计划书 §4.4 冲突 1）。
BROWSERSCAN_HOST: Final = "browserscan.net"

#: 只有 http/https 代理会触发「Firefox → Chromium」回退（Firefox 的 prefs 只能配 socks）。
HTTP_PROXY_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})


def normalize_engine(engine: str | None) -> str:
    """归一化内核取值；None / 空串取默认 auto，非法值抛 ValueError。"""
    value = str(engine or "").strip().lower() or ENGINE_AUTO
    if value not in ALLOWED_ENGINES:
        raise ValueError(
            f"engine 取值不合法: {engine!r}，可选值: {', '.join(ALLOWED_ENGINES)}"
        )
    return value


def normalize_driver(driver_pref: str | None) -> str:
    """归一化驱动偏好；None / 空串取默认 auto，非法值抛 ValueError。"""
    value = str(driver_pref or "").strip().lower() or DRIVER_AUTO
    if value not in ALLOWED_DRIVERS:
        raise ValueError(
            f"driver 取值不合法: {driver_pref!r}，可选值: {', '.join(ALLOWED_DRIVERS)}"
        )
    return value


def resolve_backend(driver_pref: str | None) -> str:
    """把驱动偏好解析成具体后端：auto / 空值 → nodriver。"""
    return (
        BACKEND_PLAYWRIGHT
        if normalize_driver(driver_pref) == BACKEND_PLAYWRIGHT
        else BACKEND_NODRIVER
    )


def is_browserscan_url(url: str | None) -> bool:
    """判断目标 URL 是否命中 BrowserScan 指纹检测站（与 libs/KunScan.py 同语义）。"""
    text = str(url or "").strip()
    if not text:
        return False
    try:
        host = urlsplit(text).hostname or ""
    except ValueError:
        return False
    host = host.lower().strip(".")
    return host == BROWSERSCAN_HOST or host.endswith("." + BROWSERSCAN_HOST)


def proxy_is_http(proxy: str | None) -> bool:
    """代理是否为 http(s)://；无协议的 ip:port 按项目默认 socks5 处理（False）。"""
    text = str(proxy or "").strip()
    if "://" not in text:
        return False
    scheme = text.split("://", 1)[0].strip().lower()
    return scheme in HTTP_PROXY_SCHEMES


def select_engine(
    engine: str = ENGINE_AUTO,
    driver_pref: str | None = None,
    chrome_flag: bool | None = None,
    target_url: str | None = None,
    proxy: str | None = None,
    firefox_available: bool = True,
) -> tuple[str, str]:
    """按计划书 §3.2 选择内核与后端，返回 (kernel, backend)。

    参数：
        engine：内核意图，auto / chromium / firefox。
        driver_pref：驱动偏好，auto / nodriver / playwright；None 或空串取默认
            nodriver。
        chrome_flag：GUI「是否勾选外部浏览器」的布尔开关；仅 engine="auto" 时
            生效，True 等价于 engine="chromium"。
        target_url：目标地址，用于 BrowserScan 强制 Firefox 判定（仅 engine="auto"
            且未 chrome_flag 时生效；显式 chromium 不再被强制回退）。
        proxy：代理地址，用于 http(s):// + Firefox 的内核回退判定。
        firefox_available：Firefox 是否可用（由调用方解析浏览器路径后传入）。

    返回：
        (kernel, backend)，其中 kernel 属于 {chromium, firefox}，
        backend 属于 {nodriver, playwright}。

    非法 engine / driver_pref 抛 ValueError，不做任何 IO。
    """
    kernel_engine = normalize_engine(engine)
    requested_backend = resolve_backend(driver_pref)
    # 用户是否显式要 Chromium：engine="chromium"，或 auto 下勾选了外部浏览器
    # （chrome_flag=True 等价于显式 chromium，见计划书 §3.3）。
    wants_chromium = kernel_engine == KERNEL_CHROMIUM or (
        kernel_engine == ENGINE_AUTO and bool(chrome_flag)
    )

    # R4：BrowserScan 检测站强制 Firefox——仅对 auto（且未勾选外部浏览器）生效。
    # 显式选择 Chromium 时跳过 R4，尊重用户选择（计划书 §4.4 冲突 1）。
    if is_browserscan_url(target_url) and not wants_chromium:
        return KERNEL_FIREFOX, BACKEND_PLAYWRIGHT

    # R3a / R3b / R1 / R2：先确定目标内核。
    if wants_chromium:
        # R3b：显式指定 Chromium，或 auto 时勾选了外部浏览器。
        kernel = KERNEL_CHROMIUM
    elif kernel_engine == KERNEL_FIREFOX:
        # R3a：显式指定 Firefox 内核（nodriver 无法驱动 Firefox，后端强制 Playwright）。
        kernel = KERNEL_FIREFOX
    else:
        # R1 / R2：auto 且未勾选外部浏览器——Firefox 可用则沿用 Firefox。
        kernel = KERNEL_FIREFOX if bool(firefox_available) else KERNEL_CHROMIUM

    # R5：http(s) 代理无法用 Firefox prefs 配置，内核回退 Chromium（后端按驱动偏好）。
    if kernel == KERNEL_FIREFOX and proxy_is_http(proxy):
        kernel = KERNEL_CHROMIUM

    if kernel == KERNEL_FIREFOX:
        return KERNEL_FIREFOX, BACKEND_PLAYWRIGHT
    return KERNEL_CHROMIUM, requested_backend
