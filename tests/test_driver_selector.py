"""内核与后端选择规则测试（计划书 §3.2 / Task 1）。

12 组组合逐条覆盖 §3.2 的 5 条规则（R1~R5），另外验证：

- BrowserScan 仅在 auto（且未勾选外部浏览器）时强制 Firefox，显式 chromium 时
  尊重选择并跳过 R4（计划书 §4.4 冲突 1）；
- 显式 engine="firefox" 的后端只能是 Playwright，且 http(s) 代理仍触发 R5 回退；
- chrome_flag（GUI 勾选外部浏览器）在 engine="auto" 时等价于 chromium；
- 非法 engine / driver 抛 ValueError；
- select_engine 是纯函数：无 IO、无可变全局状态、相同输入相同输出。
"""

from __future__ import annotations

import inspect
import os
from typing import Any

import pytest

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

#: 12 组组合：id 前缀即计划书 §3.2 的规则编号。
SELECT_CASES = [
    # R1：auto（默认、未勾选外部浏览器）→ Firefox / Playwright
    pytest.param(
        "auto", None, False, "https://example.com", None, True,
        "firefox", "playwright", id="R1-auto-default-firefox",
    ),
    # R1：即使驱动偏好 nodriver，Firefox 可用时仍走 Firefox / Playwright
    pytest.param(
        "auto", "nodriver", False, "https://example.com", None, True,
        "firefox", "playwright", id="R1-auto-nodriver-pref-keeps-firefox",
    ),
    # R2：auto + nodriver + Firefox 不可用 → Chromium / nodriver
    pytest.param(
        "auto", "nodriver", False, "https://example.com", None, False,
        "chromium", "nodriver", id="R2-auto-nodriver-firefox-missing",
    ),
    # R2：auto + 未指定驱动 + Firefox 不可用 → Chromium / nodriver（默认驱动）
    pytest.param(
        "auto", None, False, "https://example.com", None, False,
        "chromium", "nodriver", id="R2-auto-default-firefox-missing",
    ),
    # R2：auto + playwright 偏好 + Firefox 不可用 → Chromium / playwright
    pytest.param(
        "auto", "playwright", False, "https://example.com", None, False,
        "chromium", "playwright", id="R2-auto-playwright-firefox-missing",
    ),
    # R3：engine=chromium（勾选外部浏览器）→ Chromium / nodriver（默认）
    pytest.param(
        "chromium", None, True, "https://example.com", None, True,
        "chromium", "nodriver", id="R3-chromium-default-nodriver",
    ),
    # R3：engine=chromium + KUNKUN_BROWSER_DRIVER=playwright → 回滚通道
    pytest.param(
        "chromium", "playwright", True, "https://example.com", None, True,
        "chromium", "playwright", id="R3-chromium-playwright-rollback",
    ),
    # R3：engine=chromium + 显式 nodriver
    pytest.param(
        "chromium", "nodriver", True, "https://example.com", None, True,
        "chromium", "nodriver", id="R3-chromium-explicit-nodriver",
    ),
    # R4：BrowserScan 只对 auto 生效——显式 chromium 时尊重选择，不再强制回退
    # （计划书 §4.4 冲突 1 / §7.2 硬红 1：期望由 (firefox, playwright) 改为下列值）
    pytest.param(
        "chromium", None, True, "https://www.browserscan.net/", None, True,
        "chromium", "nodriver", id="R4-browserscan-respects-explicit-chromium",
    ),
    # R4：BrowserScan 优先于 R2（Firefox 不可用也强制 Firefox）
    pytest.param(
        "auto", "nodriver", False, "https://browserscan.net/check",
        "socks5://1.2.3.4:1080", False,
        "firefox", "playwright", id="R4-browserscan-outranks-r2",
    ),
    # R5：http 代理 + Firefox 内核 → 回退 Chromium（默认 nodriver）
    pytest.param(
        "auto", None, False, "https://example.com", "http://1.2.3.4:8080", True,
        "chromium", "nodriver", id="R5-http-proxy-falls-back-chromium",
    ),
    # R5：https 代理 + playwright 偏好 → Chromium / playwright
    pytest.param(
        "auto", "playwright", False, "https://example.com",
        "https://user:pass@1.2.3.4:443", True,
        "chromium", "playwright", id="R5-https-proxy-playwright-backend",
    ),
]


@pytest.mark.parametrize(
    (
        "engine",
        "driver_pref",
        "chrome_flag",
        "target_url",
        "proxy",
        "firefox_available",
        "expected_kernel",
        "expected_backend",
    ),
    SELECT_CASES,
)
def test_select_engine_matrix(
    engine: str,
    driver_pref: str | None,
    chrome_flag: bool,
    target_url: str | None,
    proxy: str | None,
    firefox_available: bool,
    expected_kernel: str,
    expected_backend: str,
) -> None:
    """12 组组合逐条对上 §3.2 表格的 5 条规则。"""
    assert select_engine(
        engine,
        driver_pref,
        chrome_flag,
        target_url,
        proxy,
        firefox_available,
    ) == (expected_kernel, expected_backend)


def test_browserscan_respects_explicit_chromium() -> None:
    """R4 收窄后的四组对照：只对 auto 生效，显式 chromium 尊重选择（计划书 §7.3 #5）。

    - auto + BrowserScan → Firefox / Playwright（默认行为零变化）；
    - 显式 chromium + BrowserScan → Chromium / nodriver（跳过 R4，不再强制回退）；
    - auto + 普通站 → Firefox / Playwright（R1 未改）；
    - 显式 chromium + 普通站 → Chromium / nodriver（R3b 未改）。
    """
    browserscan = "https://www.browserscan.net/"
    normal_site = "https://example.com/"

    # auto + BrowserScan：与改动前完全一致（本任务的守门断言）。
    assert select_engine(
        ENGINE_AUTO, None, False, browserscan, None, True
    ) == (KERNEL_FIREFOX, BACKEND_PLAYWRIGHT)
    # 显式 chromium + BrowserScan：跳过 R4，按用户选择执行。
    assert select_engine(
        KERNEL_CHROMIUM, None, None, browserscan, None, True
    ) == (KERNEL_CHROMIUM, BACKEND_NODRIVER)
    # auto 下勾选外部浏览器等价于显式 chromium：同样跳过 R4。
    assert select_engine(
        ENGINE_AUTO, None, True, browserscan, None, True
    ) == (KERNEL_CHROMIUM, BACKEND_NODRIVER)
    # auto + 普通站：R1 未改，默认仍是 Firefox。
    assert select_engine(
        ENGINE_AUTO, None, False, normal_site, None, True
    ) == (KERNEL_FIREFOX, BACKEND_PLAYWRIGHT)
    # 显式 chromium + 普通站：R3b 未改。
    assert select_engine(
        KERNEL_CHROMIUM, None, None, normal_site, None, True
    ) == (KERNEL_CHROMIUM, BACKEND_NODRIVER)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # 显式 firefox 内核：后端只能是 Playwright（nodriver 不支持 Firefox）
        ({"engine": "firefox"}, ("firefox", "playwright")),
        ({"engine": "firefox", "driver_pref": "nodriver"}, ("firefox", "playwright")),
        (
            {"engine": "firefox", "chrome_flag": True},
            ("firefox", "playwright"),
        ),
        # R5 对显式 firefox 同样生效（与 session.py 既有回退顺序一致）
        (
            {"engine": "firefox", "proxy": "http://1.2.3.4:8080"},
            ("chromium", "nodriver"),
        ),
        (
            {
                "engine": "firefox",
                "driver_pref": "playwright",
                "proxy": "https://1.2.3.4:443",
            },
            ("chromium", "playwright"),
        ),
        # chrome_flag 在 auto 下等价于 engine=chromium
        ({"chrome_flag": True}, ("chromium", "nodriver")),
        (
            {"chrome_flag": True, "driver_pref": "playwright"},
            ("chromium", "playwright"),
        ),
        # chrome_flag=False 不改变 R1/R2 判定
        (
            {"chrome_flag": False, "firefox_available": False},
            ("chromium", "nodriver"),
        ),
        # socks 代理不触发 R5
        (
            {"proxy": "socks5://1.2.3.4:1080"},
            ("firefox", "playwright"),
        ),
        # 无协议的 ip:port 按项目默认 socks5 处理，不触发 R5
        (
            {"proxy": "1.2.3.4:1080"},
            ("firefox", "playwright"),
        ),
        # BrowserScan 不会被 R5 覆盖（auto 下强制规则优先；engine 与 chrome_flag 均为默认）
        (
            {
                "target_url": "https://browserscan.net/",
                "proxy": "http://1.2.3.4:8080",
                "firefox_available": False,
            },
            ("firefox", "playwright"),
        ),
        # 显式 chromium 时 socks 代理同样不影响
        (
            {"engine": "chromium", "proxy": "socks5://1.2.3.4:1080"},
            ("chromium", "nodriver"),
        ),
    ],
)
def test_select_engine_priority_edges(
    kwargs: dict[str, Any], expected: tuple[str, str]
) -> None:
    """规则优先级边界：显式 firefox、chrome_flag、socks 代理与 BrowserScan 覆盖。"""
    assert select_engine(**kwargs) == expected


@pytest.mark.parametrize(
    ("engine", "driver_pref", "expected"),
    [
        (" CHROMIUM ", None, ("chromium", "nodriver")),
        ("AUTO", " PlayWright ", ("firefox", "playwright")),
        ("auto", "", ("firefox", "playwright")),
        (ENGINE_AUTO, DRIVER_AUTO, ("firefox", "playwright")),
    ],
)
def test_select_engine_normalizes_text_inputs(
    engine: str, driver_pref: str | None, expected: tuple[str, str]
) -> None:
    """engine / driver 取值大小写与空白被归一化。"""
    assert select_engine(engine=engine, driver_pref=driver_pref) == expected


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"engine": "webkit"}, "engine 取值不合法"),
        ({"engine": "gecko"}, "engine 取值不合法"),
        ({"driver_pref": "selenium"}, "driver 取值不合法"),
        ({"driver_pref": "chrome"}, "driver 取值不合法"),
    ],
)
def test_select_engine_rejects_invalid_values(
    kwargs: dict[str, Any], match: str
) -> None:
    """非法 engine / driver 抛 ValueError，不静默回退。"""
    with pytest.raises(ValueError, match=match):
        select_engine(**kwargs)


def test_select_engine_returns_two_strings() -> None:
    """返回值是 (kernel, backend) 二元组，两个元素都是字符串。"""
    result = select_engine()
    assert isinstance(result, tuple)
    assert len(result) == 2
    assert result == (KERNEL_FIREFOX, BACKEND_PLAYWRIGHT)
    assert all(isinstance(item, str) for item in result)


def test_selector_constants() -> None:
    """常量与计划书 §3.2 / §5.1 一致。"""
    assert ALLOWED_ENGINES == ("auto", "chromium", "firefox")
    assert ALLOWED_DRIVERS == ("auto", "nodriver", "playwright")
    assert {KERNEL_CHROMIUM, KERNEL_FIREFOX} == {"chromium", "firefox"}
    assert {BACKEND_NODRIVER, BACKEND_PLAYWRIGHT} == {"nodriver", "playwright"}
    assert BROWSERSCAN_HOST == "browserscan.net"
    assert HTTP_PROXY_SCHEMES == frozenset({"http", "https"})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://browserscan.net/", True),
        ("https://www.browserscan.net/check", True),
        ("  HTTPS://WWW.BrowserScan.NET/path?x=1  ", True),
        ("https://browserscan.net:8443/", True),
        ("https://notbrowserscan.net/", False),
        ("https://browserscan.net.evil.com/", False),
        ("https://example.com/browserscan.net", False),
        ("not a url", False),
        ("http://[::1", False),
        ("", False),
        (None, False),
    ],
)
def test_is_browserscan_url(raw: str | None, expected: bool) -> None:
    """BrowserScan 判定只认 browserscan.net 及其子域（与 KunScan 同语义）。"""
    assert is_browserscan_url(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://1.2.3.4:8080", True),
        ("https://user:pass@1.2.3.4:443", True),
        ("HTTP://1.2.3.4:80", True),
        ("socks5://1.2.3.4:1080", False),
        ("socks4://1.2.3.4:1080", False),
        ("1.2.3.4:8080", False),
        ("ftp://1.2.3.4:21", False),
        ("", False),
        (None, False),
    ],
)
def test_proxy_is_http(raw: str | None, expected: bool) -> None:
    """只有 http(s):// 代理触发 Firefox → Chromium 回退。"""
    assert proxy_is_http(raw) is expected


def test_normalize_helpers_and_resolve_backend() -> None:
    """归一化与后端解析辅助函数行为固定。"""
    assert normalize_engine(None) == ENGINE_AUTO
    assert normalize_engine(" Firefox ") == KERNEL_FIREFOX
    assert normalize_driver(None) == DRIVER_AUTO
    assert normalize_driver(" NODRIVER ") == BACKEND_NODRIVER
    assert resolve_backend(None) == BACKEND_NODRIVER
    assert resolve_backend("auto") == BACKEND_NODRIVER
    assert resolve_backend("playwright") == BACKEND_PLAYWRIGHT
    assert resolve_backend("nodriver") == BACKEND_NODRIVER
    with pytest.raises(ValueError, match="engine 取值不合法"):
        normalize_engine("qqt")
    with pytest.raises(ValueError, match="driver 取值不合法"):
        normalize_driver("puppeteer")


def test_select_engine_is_pure() -> None:
    """纯函数：相同输入相同输出，且不改环境变量 / 不改工作目录。"""
    before_env = dict(os.environ)
    before_cwd = os.getcwd()

    first = select_engine(
        "auto", "nodriver", False, "https://example.com", "http://1.2.3.4:8080", True
    )
    second = select_engine(
        "auto", "nodriver", False, "https://example.com", "http://1.2.3.4:8080", True
    )

    assert first == second == (KERNEL_CHROMIUM, BACKEND_NODRIVER)
    assert dict(os.environ) == before_env
    assert os.getcwd() == before_cwd


def test_select_engine_source_has_no_io_tokens() -> None:
    """静态检查 select_engine 源码里没有 IO / 环境变量 / 网络调用。"""
    source = inspect.getsource(select_engine)
    for token in ("open(", "os.environ", "getenv", "socket", "httpx", "await "):
        assert token not in source, f"select_engine 不应出现 {token!r}"


def test_selector_module_has_no_mutable_globals() -> None:
    """选择模块不缓存可变全局状态（避免两次调用结果不同）。"""
    import libs.browser_driver.selector as selector_module

    for name, value in vars(selector_module).items():
        if name.startswith("_") or inspect.ismodule(value) or inspect.isfunction(value):
            continue
        assert not isinstance(value, (list, dict, set, bytearray)), (
            f"selector 不应缓存可变全局 {name}"
        )
