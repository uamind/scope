import asyncio
import pathlib

import pytest
from pydantic import ValidationError

from config import configs
from libs import KunScan, Ruln
from libs.browser_driver.errors import DriverError
from libs.browser_driver.preflight import KERNEL_UNAVAILABLE_HINT
from libs.browser_driver.selector import select_engine
from libs.kunkun_engine import session as engine_session
from libs.kunkun_engine import spec as engine_spec
from libs.kunkun_engine.errors import ErrCode, TaskError


ROOT = pathlib.Path(__file__).resolve().parents[1]
KUNSCAN_PATH = ROOT / "libs" / "KunScan.py"
GUI_PATH = ROOT / "ui" / "GUI.py"
SESSION_PATH = ROOT / "libs" / "kunkun_engine" / "session.py"
PLAYWRIGHT_BACKEND_PATH = ROOT / "libs" / "browser_driver" / "playwright_backend.py"

DEVICE = {
    "userAgent": (
        "Mozilla/5.0 (Linux; Android 14; SM-G991B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
    ),
    "width": 393,
    "height": 873,
    "pixelRatio": 3.0,
    "platform": "Linux aarch64",
    "renderer": "Adreno (TM) 730",
}


def _app_source():
    """聚合 GUI 入口源码。

    访问编排（visit）、自动化编排（automation）与代理预检（proxy）已平移到
    libs/kunkun_engine，这里把引擎实现文件一并读入，保持原断言文本不变；
    引擎文件不存在时跳过（兼容未拉取到引擎实现的中间状态）。
    """
    engine_dir = KUNSCAN_PATH.parent / "kunkun_engine"
    engine_sources = ""
    for engine_file in ("visit.py", "automation.py", "proxy.py"):
        engine_path = engine_dir / engine_file
        if engine_path.exists():
            engine_sources += "\n" + engine_path.read_text(encoding="utf-8")
    return (
        KUNSCAN_PATH.read_text(encoding="utf-8")
        + "\n"
        + GUI_PATH.read_text(encoding="utf-8")
        + engine_sources
    )


def _driver_source() -> str:
    """浏览器驱动实现：启动参数、代理与移动仿真已下沉到 Playwright 后端。"""
    return PLAYWRIGHT_BACKEND_PATH.read_text(encoding="utf-8")


def _session_source() -> str:
    return SESSION_PATH.read_text(encoding="utf-8")


def test_runtime_qq_mode_uses_unified_device_config_not_csv_or_xlsx_sources():
    source = _app_source()
    select_source = source[
        source.index("    def selectDevice(") : source.index("    # 从文件中获取参数")
    ]

    assert "resolve_device_config_file" in select_source
    assert "load_qq_devices" not in source
    assert "QQ_XLSX_PATH" not in source
    assert "android.csv" not in source
    assert "iphone.csv" not in source
    assert "CSV 未读取到可用 UA" not in source
    assert "load_qq_devices_from_csv" not in pathlib.Path(
        "libs/device_config.py"
    ).read_text(encoding="utf-8")


def test_qq_user_agent_uses_firefox_unless_chrome_checked():
    device = {
        "userAgent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Mobile Safari/537.36 V1_AND_SQ_9.1.35_1234_YYB_D QQ/9.1.35 NetType/WIFI",
        "forceChromium": False,
    }

    assert KunScan.is_qq_user_agent(device["userAgent"]) is True
    assert KunScan.should_use_chromium_for_device(False, device) is False
    assert KunScan.should_use_chromium_for_device(None, device) is False
    assert KunScan.should_use_chromium_for_device(True, device) is True


def test_chromium_launch_only_depends_on_external_browser_checkbox():
    source = _app_source()
    driver_source = _driver_source()

    # GUI 只把勾选框映射成 engine 意图，内核判定统一交给 select_engine。
    assert 'engine="chromium" if chrome else "auto"' in source
    assert "driver_pref=resolve_browser_driver()" in source
    assert "open_session(" in source
    assert "QQ模式检测到 QQ UA，强制使用 Chromium/WebView 内核访问" not in source
    # 移动端上下文判定下沉到驱动后端：仅 Chromium 内核 + Android UA 才启用 is_mobile。
    assert (
        'is_mobile = bool(kernel == KERNEL_CHROMIUM and "Android" in str(record["userAgent"]))'
        in driver_source
    )


def test_focus_mode_uses_headless_when_enabled_and_headed_when_disabled():
    source = _app_source()

    assert not hasattr(KunScan, "should_launch_headless")
    assert "def should_launch_headless" not in source
    assert "headless=gameMode" in source
    assert "专注模式已启用：按配置使用 headless=True" in source


def test_firefox_launch_uses_fingerprint_prefs_for_headless_spoofing():
    driver_source = _driver_source()

    assert '"firefox_user_prefs": prefs' in driver_source
    assert "Ruln.firefox_fingerprint_prefs" in driver_source
    assert "dom.webdriver.enabled" in Ruln.firefox_fingerprint_prefs(
        {"userAgent": "Mozilla/5.0", "platform": "Linux armv8l"}
    )


def test_scan_mode_combo_replaces_legacy_browser_checkbox():
    source = _app_source()

    assert '"scanModeComboBox"' in source
    assert 'addItem("微信模式", "wechat")' in source
    assert 'addItem("浏览器模式", "browser")' in source
    assert 'addItem("QQ模式", "qq")' in source
    assert 'self.scanMode = "wechat"' in source
    assert '"normalCheckBox"' not in source
    assert '"非微信浏览器模式"' not in source


def test_scan_mode_change_maps_browser_mode_to_existing_bs_flag():
    source = _app_source()

    assert "def setScanMode" in source
    assert 'self.bs = self.scanMode == "browser"' in source
    assert 'self.setScanMode("wechat")' in source
    assert "浏览器模式保持设备配置原始 User-Agent，不做运行时改写" in source
    # 旧版 context_options["is_mobile"] = True 逻辑下沉到驱动后端（仅 Chromium + Android）。
    assert 'is_mobile = bool(kernel == KERNEL_CHROMIUM and "Android"' in _driver_source()


def test_browser_mode_preserves_configured_user_agent_without_runtime_rewrite():
    source = _app_source()

    assert 'redata = device["userAgent"].split(";")[1:-1]' not in source
    assert 're.sub("; wv", " K", device["userAgent"])' not in source
    assert 're.sub(redata[1], "", device["userAgent"])' not in source
    assert "Version/{device['version']} Mobile/15E148 Safari/604.1" not in source
    assert "Chrome/130.0.0.0 Mobile Safari/537.36" not in source


def test_add_task_create_get_passes_saved_scan_mode_to_select_device():
    source = _app_source()

    assert 'scanMode = params.get("scanMode", self.scanMode)' in source
    assert (
        "noEditWechatVer,\n                scanMode," in source
        or "noEditWechatVer,\n            scanMode," in source
    )


def test_select_device_uses_three_mode_config_with_current_dir_priority():
    source = _app_source()
    select_source = source[
        source.index("    def selectDevice(") : source.index("    # 从文件中获取参数")
    ]

    assert "DEVICE_CONFIG_DATA_FILE" in select_source
    assert "resolve_device_config_file" in select_source
    assert "fallback_device_config_file" not in select_source
    assert "ANDROID_DEVICE_DATA_FILE" not in select_source
    assert "IPHONE_DEVICE_DATA_FILE" not in select_source


def test_no_proxy_mode_does_not_use_system_proxy_for_browser_launch():
    source = _app_source()

    assert "def system_proxy_launch_option" not in source
    assert "no_proxy_launch_proxy" not in source
    assert "无代理模式使用系统代理" not in source


def test_browserscan_auto_forces_firefox_explicit_chrome_respected():
    source = _app_source()

    assert KunScan.is_browserscan_url("https://www.browserscan.net/") is True
    assert KunScan.is_browserscan_url("https://browserscan.net/") is True
    assert KunScan.is_browserscan_url("https://example.com/") is False
    driver_source = _driver_source()
    assert "target_is_browserscan = is_browserscan_url(url)" in source
    # 两种语义各一条文案：auto 强制 Firefox / 显式选择按用户执行（计划书 §4.4 冲突 1）。
    assert "BrowserScan 检测页：自动模式强制使用 Firefox" in source
    assert "BrowserScan 检测页：已按显式选择执行 Chrome" in source
    # 强制 Firefox 的判定收敛到 select_engine（R4），GUI 只负责把 target_url 传下去。
    assert "select_engine(" in source
    assert "target_url=url," in source
    assert "BrowserScan 检测页强制使用 Chromium" not in source
    assert '"user_agent": str(record["userAgent"])' in driver_source
    assert '"Accept-Language": _ACCEPT_LANGUAGE' in driver_source
    assert '"zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"' in driver_source
    assert "BrowserScan 检测页对齐 Chromium 内核版本 UA" not in source
    assert "context_user_agent" not in source
    assert "browserscan_minimal_init_js(device)" not in source
    assert "wechatRulnAsync" in source


def test_add_task_snapshots_no_proxy_and_scan_mode_config():
    source = _app_source()

    assert '"noProxy"' in source
    assert "ui.noProxyCheckBox" in source or "self.noProxyCheckBox" in source
    assert 'noProxy = parse_bool(params.get("noProxy", noProxy), noProxy)' in source
    assert 'bs = scanMode == "browser"' in source
    assert '"任务配置: scanMode={}, noProxy={}' in source
    assert "noProxyTask" in source


def test_default_ip_port_proxy_is_socks5():
    scheme, host, port, server = KunScan.parse_proxy_server("1.2.3.4:8080")

    assert scheme == "socks5"
    assert host == "1.2.3.4"
    assert port == 8080
    assert server == "socks5://1.2.3.4:8080"
    assert KunScan.proxy_uses_http("1.2.3.4:8080") is False
    assert KunScan.proxy_uses_http("http://1.2.3.4:8080") is True


def test_firefox_socks5_proxy_config_and_page_ready_automation_order():
    source = _app_source()

    driver_source = _driver_source()
    assert 'kwargs["proxy"] = {"server": proxy_server}' in driver_source
    assert '"network.proxy.socks": proxy_host' in driver_source
    assert '"network.proxy.socks_version": 5' in driver_source
    assert '"network.proxy.socks_remote_dns": True' in driver_source
    assert "proxy_launch_server" not in source
    # 业务层已改走浏览器驱动契约：wait_for_load_state 的超时关键字是 timeout_ms。
    assert (
        'await page.wait_for_load_state("load", timeout_ms=PAGE_GOTO_TIMEOUT_MS)'
        in source
    )
    assert 'await page.wait_for_load_state("load", timeout=PAGE_GOTO_TIMEOUT_MS)' not in (
        source
    )
    assert "页面已完整加载，开始自动验证码处理" in source
    assert "自动回复功能已移除，跳过" in source


def test_navigation_uses_networkidle_and_ready_wait_is_not_early():
    source = _app_source()

    assert "async def goto_page_until_stable" in source
    # 全局使用 domcontentloaded 替代 networkidle 避免长连接阻塞；
    # 迁移到浏览器驱动契约后导航走 navigate(url, wait_until=, timeout_ms=)。
    assert 'wait_until="domcontentloaded", timeout_ms=PAGE_GOTO_TIMEOUT_MS' in source
    assert 'await page.navigate(' in source
    assert ".goto(" not in source
    assert "页面导航等待完成" in source
    assert "await async_task_sleep(2, cancel_event)" in source
    assert "await goto_page_until_stable(" in source
    assert "_is_iframe_wrapper_url" in source
    # networkidle 不再用于主导航和 ready 等待
    assert 'wait_until="networkidle", timeout=PAGE_GOTO_TIMEOUT_MS' not in source
    assert (
        'await page.wait_for_load_state("networkidle", timeout=PAGE_GOTO_TIMEOUT_MS)'
        not in source
    )


def test_playwright_backend_handles_chromium_and_socks_proxy():
    driver_source = _driver_source()

    assert 'kwargs["proxy"] = {"server": proxy_server}' in driver_source
    assert '"network.proxy.no_proxies_on": ""' in driver_source
    assert '"network.proxy.socks_remote_dns": True' in driver_source
    assert '"network.proxy.type": 1' in driver_source


def test_auto_reply_prompt_requires_context_text_and_prefilled_inputs():
    source = pathlib.Path("libs/auto_reply.py").read_text(encoding="utf-8")
    config_source = pathlib.Path("config/configs.py").read_text(encoding="utf-8")

    assert "页面上下文文字" in config_source
    assert "已经有文字的输入框" in config_source
    assert "async_collect_page_context" in source
    assert "_build_visual_prompt(config, age, page_context)" in source


def test_proxy_target_preflight_helpers_exist_and_are_used_before_browser_launch():
    source = _app_source()

    assert "def proxy_can_connect_target_url" in source
    assert "def _socks5_can_connect" in source
    assert "SOCKS5无法连接目标" in source
    assert "代理无法访问目标域名，丢弃并重新获取" in source
    assert "代理无法访问目标URL，跳过浏览器启动" in source


# ---------------------------------------------------------------------------
# 浏览器驱动灰度开关（计划书 §3.2 / §5.1 / §5.2）
# ---------------------------------------------------------------------------


def test_entry_points_no_longer_use_async_playwright() -> None:
    """GUI 与引擎启动点都走 libs.browser_driver，源码里不再出现 async_playwright。"""
    for path in (KUNSCAN_PATH, SESSION_PATH):
        source = path.read_text(encoding="utf-8")
        assert "async_playwright" not in source, path.name
        assert "playwright" not in source, path.name


def test_kunscan_wiring_uses_driver_layer_and_keeps_navigation_timeout() -> None:
    source = KUNSCAN_PATH.read_text(encoding="utf-8")

    assert "open_browser_driver(" in source
    assert "open_session(" in source
    assert "LaunchOptions(" in source
    # 迁移前的显式调用顺序：new_context() 之后单独设置默认导航超时。
    assert "context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)" in source
    # 代理归一化在驱动后端完成，GUI 不再自己解析 scheme。
    assert "proxy_launch_server" not in source
    # 两处启动点都在 finally 里关闭驱动。
    assert source.count("await driver.close()") >= 2


def test_session_wiring_uses_driver_layer_and_raw_proxy_seed() -> None:
    source = _session_source()

    assert "open_session(" in source
    assert "LaunchOptions(" in source
    assert "select_engine(" in source
    assert "spec.browser.driver" in source
    assert "context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)" in source
    # 指纹 seed 继续用调用方原始 proxy 字符串，不得改用归一化后的值。
    assert "|{proxy or 'no-proxy'}" in source
    assert "parse_proxy_server" not in source


def test_configs_browser_driver_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(configs.BROWSER_DRIVER_ENV, raising=False)
    assert configs.BROWSER_DRIVER == "nodriver"
    assert configs.BROWSER_DRIVER_ALLOWED == ("nodriver", "playwright")
    assert configs.resolve_browser_driver() == "nodriver"

    monkeypatch.setenv(configs.BROWSER_DRIVER_ENV, "playwright")
    assert configs.resolve_browser_driver() == "playwright"
    assert configs.resolve_browser_driver("nodriver") == "nodriver"  # 显式值优先

    monkeypatch.setenv(configs.BROWSER_DRIVER_ENV, "  PLAYWRIGHT ")
    assert configs.resolve_browser_driver() == "playwright"

    monkeypatch.setenv(configs.BROWSER_DRIVER_ENV, "gecko")
    assert configs.resolve_browser_driver() == "nodriver"  # 非法值回退默认


@pytest.mark.parametrize("value", ["auto", "nodriver", "playwright"])
def test_spec_browser_driver_accepts_three_values(value: str) -> None:
    spec = engine_spec.TaskSpec.model_validate(
        {"target": {"url": "https://example.com/"}, "browser": {"driver": value}}
    )
    assert spec.browser.driver is engine_spec.BrowserDriverKind(value)


def test_spec_browser_driver_defaults_to_auto() -> None:
    spec = engine_spec.TaskSpec.model_validate(
        {"target": {"url": "https://example.com/"}}
    )
    assert spec.browser.driver is engine_spec.BrowserDriverKind.AUTO


def test_spec_browser_driver_invalid_value_is_invalid_spec() -> None:
    with pytest.raises(ValidationError) as excinfo:
        engine_spec.TaskSpec.model_validate(
            {
                "target": {"url": "https://example.com/"},
                "browser": {"driver": "selenium"},
            }
        )
    error = TaskError.from_validation_error(excinfo.value)
    assert error.code is ErrCode.INVALID_SPEC
    assert [item.field for item in error.fields] == ["browser.driver"]


def test_engine_auto_still_resolves_to_firefox_playwright(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(configs.BROWSER_DRIVER_ENV, raising=False)
    kind, backend = select_engine(
        engine="auto",
        driver_pref=configs.resolve_browser_driver(),
        chrome_flag=False,
        target_url="https://example.com/",
        proxy=None,
        firefox_available=True,
    )
    assert (kind, backend) == ("firefox", "playwright")


def test_browser_driver_playwright_rolls_back_chromium_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KUNKUN_BROWSER_DRIVER=playwright 时 Chromium 链路回到 Playwright 后端。"""
    monkeypatch.setenv(configs.BROWSER_DRIVER_ENV, "playwright")
    spec = engine_spec.TaskSpec.model_validate(
        {"target": {"url": "https://example.com/"}}
    )

    assert engine_session._driver_preference(spec) == "playwright"
    assert select_engine(
        engine="chromium",
        driver_pref=engine_session._driver_preference(spec),
        chrome_flag=True,
        target_url="https://example.com/",
        proxy=None,
        firefox_available=True,
    ) == ("chromium", "playwright")

    spec_nodriver = engine_spec.TaskSpec.model_validate(
        {"target": {"url": "https://example.com/"}, "browser": {"driver": "nodriver"}}
    )
    assert engine_session._driver_preference(spec_nodriver) == "nodriver"


def _capture_open_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    firefox_available: bool,
    chrome_available: bool = True,
) -> dict:
    """把 KunScan.open_browser_driver 的启动入口替换成参数捕获。"""
    captured: dict = {}
    monkeypatch.setattr(
        KunScan, "BROWSER_PATH", "/fake/firefox" if firefox_available else None
    )
    # 启动前可用性检查读模块级 CHROME_PATH：默认给假路径，测试不依赖宿主机装没装
    # Chrome；「缺 Chrome」的场景用 chrome_available=False 显式构造。
    monkeypatch.setattr(
        KunScan, "CHROME_PATH", "/fake/chrome" if chrome_available else None
    )

    async def fake_open_session(options, **kwargs):
        captured["options"] = options
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(KunScan, "open_session", fake_open_session)
    return captured


def test_kunscan_open_browser_driver_passes_raw_proxy_and_window_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(configs.BROWSER_DRIVER_ENV, raising=False)
    captured = _capture_open_session(monkeypatch, firefox_available=True)

    asyncio.run(
        KunScan.open_browser_driver(
            url="https://example.com/",
            proxy="1.2.3.4:1080",
            device=DEVICE,
            chrome=True,
            headless=False,
            window_position=(12, 34),
        )
    )

    options = captured["options"]
    assert isinstance(options, KunScan.LaunchOptions)
    assert options.engine == options.kernel == "chromium"
    assert options.driver == "nodriver"
    assert options.headless is False
    assert options.proxy == "1.2.3.4:1080"  # 原始串透传，不在调用点归一化
    assert options.browser_args == ("--window-position=12,34",)
    assert options.device_record == DEVICE
    assert captured["kwargs"]["firefox_available"] is True


def test_kunscan_open_browser_driver_browserscan_respects_explicit_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式勾选 Chrome 撞上 BrowserScan：尊重选择，并打出「已按显式选择执行」文案。

    plan §4.4 冲突 1；auto 路径的强制语义见下一条用例。
    """
    captured = _capture_open_session(monkeypatch, firefox_available=False)
    messages: list[str] = []
    sink_id = KunScan.logger.add(
        lambda message: messages.append(str(message)), level="INFO"
    )
    try:
        asyncio.run(
            KunScan.open_browser_driver(
                url="https://www.browserscan.net/",
                proxy=None,
                device=DEVICE,
                chrome=True,
                headless=True,
                window_position=(1, 2),
            )
        )
    finally:
        KunScan.logger.remove(sink_id)

    options = captured["options"]
    assert (options.kernel, options.driver) == ("chromium", "nodriver")
    assert options.browser_args == ()
    joined = "\n".join(messages)
    assert "已按显式选择执行 Chrome" in joined
    assert "自动模式会强制 Firefox" in joined  # mismatch warning 同时可见


def test_kunscan_open_browser_driver_browserscan_auto_still_forces_firefox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """auto（未勾选）+ BrowserScan：仍强制 Firefox（默认行为零变化）。"""
    captured = _capture_open_session(monkeypatch, firefox_available=True)
    messages: list[str] = []
    sink_id = KunScan.logger.add(
        lambda message: messages.append(str(message)), level="INFO"
    )
    try:
        asyncio.run(
            KunScan.open_browser_driver(
                url="https://browserscan.net/check",
                proxy=None,
                device=DEVICE,
                chrome=False,
                headless=True,
            )
        )
    finally:
        KunScan.logger.remove(sink_id)

    options = captured["options"]
    assert (options.kernel, options.driver) == ("firefox", "playwright")
    assert "自动模式强制使用 Firefox" in "\n".join(messages)


def test_kunscan_open_browser_driver_without_chrome_fails_with_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式勾选 Chrome 但本机没有 Chrome：DriverError(launch) + 三段 hint，不回退 Firefox。"""
    _capture_open_session(monkeypatch, firefox_available=True, chrome_available=False)

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(
            KunScan.open_browser_driver(
                url="https://example.com/",
                proxy=None,
                device=DEVICE,
                chrome=True,
                headless=True,
            )
        )

    error = excinfo.value
    hint = error.hint or ""
    assert error.kind.value == "launch"
    assert "安装 Chrome" in hint
    assert "KUNKUN_CHROME_PATH" in hint
    assert "另一个内核" in hint
    assert "firefox" not in error.message.lower(), "显式选择失败时不得回退 Firefox"


@pytest.mark.parametrize(
    ("engine_value", "chrome_available", "firefox_available"),
    [
        pytest.param("chromium", False, True, id="explicit-chromium-no-chrome"),
        pytest.param("auto", False, False, id="auto-both-kernels-missing"),
    ],
)
def test_engine_session_preflight_shares_gui_exit(
    monkeypatch: pytest.MonkeyPatch,
    engine_value: str,
    chrome_available: bool,
    firefox_available: bool,
) -> None:
    """引擎调用点与 GUI 调用点同一条出口、同一段 hint（计划书 §4.4「覆盖面」）。

    显式 chromium 无 Chrome 与 auto 双缺都走 require_kernel_available 的同一次抛出：
    browser_launch_failed + KERNEL_UNAVAILABLE_HINT，且完全不启动浏览器。
    """
    monkeypatch.setattr(engine_session, "_chrome_available", lambda: chrome_available)
    monkeypatch.setattr(
        engine_session, "_firefox_available", lambda: firefox_available
    )
    launched: list[object] = []

    async def fake_open_session(options, **kwargs):
        launched.append(options)
        raise AssertionError("preflight 失败时不得进入启动阶段")

    monkeypatch.setattr(engine_session, "open_session", fake_open_session)

    spec = engine_spec.TaskSpec(
        target={"urls": ["https://example.com/landing"]},
        scan_mode="wechat",
        visits={"task_count": 1, "scan_count": {"min": 1, "max": 1}},
        dwell={"min_seconds": 1, "max_seconds": 1},
        interval={"min_seconds": 0, "max_seconds": 0},
        device={"engine": engine_value, "random_device": False},
        browser={"headless": True},
        output={"report": False, "screenshots": False},
        automation={
            "captcha": {"enabled": False},
            "simulate_click": {"enabled": False},
            "auto_reply": {"enabled": False},
        },
    )
    device = {
        "userAgent": (
            "Mozilla/5.0 (Linux; Android 14; SM-G991B) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
        "platform": "Linux aarch64",
        "width": 393,
        "height": 873,
        "pixelRatio": 3.0,
        "renderer": "Adreno (TM) 730",
    }

    result = asyncio.run(
        engine_session.run_session(
            spec, device, None, engine_session.TaskContext()
        )
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code is ErrCode.BROWSER_LAUNCH_FAILED
    assert result.error.hint == KERNEL_UNAVAILABLE_HINT
    for segment in ("安装 Chrome", "KUNKUN_CHROME_PATH", "另一个内核"):
        assert segment in (result.error.hint or "")
    assert launched == [], "内核缺失必须在启动前拦下，不回退另一个内核"


def test_kunscan_open_browser_driver_uses_env_playwright(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(configs.BROWSER_DRIVER_ENV, "playwright")
    captured = _capture_open_session(monkeypatch, firefox_available=False)

    asyncio.run(
        KunScan.open_browser_driver(
            url="https://example.com/",
            proxy=None,
            device=DEVICE,
            chrome=True,
            headless=True,
        )
    )

    assert captured["options"].driver == "playwright"


def test_kunscan_open_browser_driver_auto_prefers_firefox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(configs.BROWSER_DRIVER_ENV, raising=False)
    captured = _capture_open_session(monkeypatch, firefox_available=True)

    asyncio.run(
        KunScan.open_browser_driver(
            url="https://example.com/",
            proxy="socks5://1.2.3.4:1080",
            device=DEVICE,
            chrome=False,
            headless=True,
        )
    )

    options = captured["options"]
    assert (options.kernel, options.driver) == ("firefox", "playwright")
    assert options.browser_args == ()
