"""BrowserDriver 契约冻结测试（计划书 §4.1 / §3.4 / Task 1）。

覆盖：

1. libs/browser_driver 五个模块齐备，且在「没有 nodriver / playwright」的解释器里
   也能 import（-S 不加载 site-packages + meta_path 拦截双保险）；
2. 四个 Protocol 的成员集合与 §4.1 表格 + T9 追加的 type_text/wheel 逐项一致
   （去重后 23 个成员名），并锁定
   每个成员的形态（async / 同步 / property）；
3. 最小 fake 后端满足协议，缺成员则不满足；
4. 包内 5 个文件没有任何 playwright / nodriver / PySide6 / libs.KunScan import，
   后端模块只允许在 open_session() 内部延迟导入；
5. LaunchOptions 默认值（含环境变量驱动默认值）与逐字段合法性校验；
6. DriverError 的 kind 语义、字符串形态与 to_engine_error() 映射；
7. open_session 按 select_engine 分派、传解析后的 options，后端缺失时抛
   DriverError 而非 ImportError。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import os
import subprocess
import sys
import textwrap
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import libs.browser_driver as bd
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
    DEFAULT_DRIVER,
    DEFAULT_NAVIGATION_TIMEOUT_MS,
    DRIVER_ENV_VAR,
    LaunchOptions,
    Viewport,
)
from libs.browser_driver.preflight import (
    BROWSERSCAN_MISMATCH_WARNING,
    IOS_MISMATCH_WARNING,
    KERNEL_UNAVAILABLE_HINT,
    engine_mismatch_warnings,
    require_kernel_available,
)
from libs.browser_driver.selector import select_engine
from libs.kunkun_engine.errors import RETRIABLE_ERR_CODES, ErrCode

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = REPO_ROOT / "libs" / "browser_driver"
PACKAGE_FILES = (
    "__init__.py",
    "contract.py",
    "options.py",
    "errors.py",
    "preflight.py",
    "selector.py",
)
BACKEND_MODULES = (
    "libs.browser_driver.playwright_backend",
    "libs.browser_driver.nodriver_backend",
)
FORBIDDEN_PREFIXES = ("playwright", "nodriver", "PySide6", "libs.KunScan")
SYNC_MEMBERS = frozenset({"frames", "set_default_navigation_timeout"})
PROPERTY_MEMBERS = frozenset({"url", "main_frame"})

#: 计划书 §4.1 表格逐行提取的成员名 + T9 追加的 type_text / wheel
#: （表格 23 行去重后 21 个，close 出现两次；T9 再加 2 个 → 23 个）。
PLAN_TABLE_MEMBERS = frozenset(
    {
        "launch",
        "new_context",
        "new_page",
        "close",
        "add_init_script",
        "set_default_navigation_timeout",
        "navigate",
        "evaluate",
        "screenshot",
        "wait_for_load_state",
        "wait_for_selector",
        "wait",
        "wait_body_visible",
        "frames",
        "main_frame",
        "mouse_move",
        "mouse_click",
        "touch_tap",
        "press",
        "type_text",
        "wheel",
        "url",
        "pause",
    }
)

#: 每个协议应承担的成员（与 §4.1 表格的语义列一致）。
EXPECTED_PROTOCOL_MEMBERS = {
    "BrowserDriver": frozenset({"launch", "new_context", "close"}),
    "DriverContext": frozenset(
        {"new_page", "add_init_script", "set_default_navigation_timeout"}
    ),
    "DriverPage": frozenset(
        {
            "navigate",
            "evaluate",
            "screenshot",
            "wait_for_load_state",
            "wait_for_selector",
            "wait",
            "wait_body_visible",
            "frames",
            "main_frame",
            "mouse_move",
            "mouse_click",
            "touch_tap",
            "press",
            "type_text",
            "wheel",
            "url",
            "pause",
            "close",
        }
    ),
    "DriverFrame": frozenset({"evaluate", "url"}),
}


# ---------------------------------------------------------------------------
# 1. 文件齐备 + 无第三方依赖也能 import
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("filename", PACKAGE_FILES)
def test_package_files_exist(filename: str) -> None:
    """五个交付文件齐备。"""
    assert (PACKAGE_DIR / filename).is_file(), f"缺少 libs/browser_driver/{filename}"


def _run_isolated(code: str, *, no_site: bool = False) -> subprocess.CompletedProcess[str]:
    """在全新解释器中执行代码；no_site=True 时用 -S 完全跳过 site-packages。"""
    command = [sys.executable]
    if no_site:
        command.append("-S")
    command += ["-c", textwrap.dedent(code)]
    env = os.environ.copy()
    env.pop(DRIVER_ENV_VAR, None)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        command,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_package_imports_without_site_packages() -> None:
    """-S 不加载 site-packages（等价于未安装 nodriver / playwright）仍能 import 本包。"""
    result = _run_isolated(
        """
        import sys

        import libs.browser_driver as bd

        for name in ("nodriver", "playwright", "PySide6", "pydantic", "libs.KunScan"):
            assert name not in sys.modules, name
        assert bd.CONTRACT_METHOD_NAMES
        assert bd.LaunchOptions().driver == "nodriver"
        print("OK")
        """,
        no_site=True,
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_package_import_never_attempts_backend_sdk_imports() -> None:
    """即使后端 SDK 已安装，import 本包也不应触发任何一次 playwright / nodriver 导入。"""
    result = _run_isolated(
        """
        import importlib.abc
        import sys

        BLOCKED = ("nodriver", "playwright", "PySide6")

        class _Blocker(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                root = fullname.split(".")[0]
                if root in BLOCKED:
                    raise AssertionError("import 期不应尝试导入 " + fullname)
                return None

        sys.meta_path.insert(0, _Blocker())

        import libs.browser_driver as bd

        assert bd.LaunchOptions().engine == "auto"
        # 后端注册表只有字符串，不触发 import
        assert set(bd.BACKEND_TARGETS) == {"nodriver", "playwright"}
        print("OK")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


# ---------------------------------------------------------------------------
# 2. 协议成员集合与 §4.1 表格逐项一致
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("protocol_name", "expected"),
    sorted(EXPECTED_PROTOCOL_MEMBERS.items()),
)
def test_protocol_members_match_plan_table(
    protocol_name: str, expected: frozenset[str]
) -> None:
    """每个协议的成员与 §4.1 表格语义列一致，且协议在 CONTRACT_PROTOCOLS 中导出。"""
    protocol = getattr(bd, protocol_name)
    assert protocol in CONTRACT_PROTOCOLS
    assert protocol_members(protocol) == expected


def test_contract_method_union_matches_plan_table() -> None:
    """四个协议并集等于 §4.1 表格 + T9 追加成员集合（23 个），不多不少。"""
    assert CONTRACT_METHOD_NAMES == PLAN_TABLE_MEMBERS
    assert len(CONTRACT_METHOD_NAMES) == 23
    assert bd.CONTRACT_METHOD_NAMES == CONTRACT_METHOD_NAMES


@pytest.mark.parametrize("protocol", CONTRACT_PROTOCOLS, ids=lambda item: item.__name__)
def test_contract_member_kinds_are_frozen(protocol: type) -> None:
    """锁定成员形态：异步方法 / 同步方法 / property 三类，后端不得擅自改成别的形态。"""
    for name in protocol_members(protocol):
        raw = inspect.getattr_static(protocol, name)
        if name in PROPERTY_MEMBERS:
            assert isinstance(raw, property), f"{protocol.__name__}.{name} 应为 property"
            continue
        if name in SYNC_MEMBERS:
            assert inspect.isfunction(raw), f"{protocol.__name__}.{name} 应为同步方法"
            continue
        target = raw.__func__ if isinstance(raw, classmethod) else raw
        assert inspect.iscoroutinefunction(target), (
            f"{protocol.__name__}.{name} 应为 async def"
        )


def test_new_page_belongs_to_context_not_browser() -> None:
    """new_page 在 DriverContext（对应 context.new_page / Browser.get(new_tab=True)）。"""
    assert "new_page" in protocol_members(DriverContext)
    assert "new_page" not in protocol_members(BrowserDriver)


def test_launch_is_classmethod_on_browser_driver() -> None:
    """launch 是 BrowserDriver 的 classmethod，open_session 以类方法调用后端。"""
    raw = inspect.getattr_static(BrowserDriver, "launch")
    assert isinstance(raw, classmethod)
    assert inspect.iscoroutinefunction(raw.__func__)


# ---------------------------------------------------------------------------
# 3. 最小 fake 后端满足契约；缺成员不满足
# ---------------------------------------------------------------------------


class _FakeFrame:
    """满足 DriverFrame 的最小实现。"""

    url = "https://example.com/frame"

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        return {"js": js, "arg": arg}


class _FakePage:
    """满足 DriverPage 的最小实现（仅用于契约自检）。"""

    url = "https://example.com/"

    async def navigate(
        self,
        url: str,
        wait_until: str = "domcontentloaded",
        timeout_ms: int | None = None,
    ) -> None:
        self.url = url

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        return None

    async def screenshot(
        self,
        path: str | None = None,
        type: str = "png",
        quality: int | None = None,
        full_page: bool = False,
        scale: str = "device",
    ) -> bytes:
        return b""

    async def wait_for_load_state(
        self, state: str = "load", timeout_ms: int | None = None
    ) -> None:
        return None

    async def wait_for_selector(
        self, selector: str, state: str = "visible", timeout_ms: int | None = None
    ) -> Any | None:
        return None

    async def wait(self, ms: int) -> None:
        return None

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        return None

    def frames(self) -> list[DriverFrame]:
        return [_FakeFrame()]

    @property
    def main_frame(self) -> DriverFrame:
        return _FakeFrame()

    async def mouse_move(self, x: float, y: float, steps: int = 1) -> None:
        return None

    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: int = 0,
    ) -> None:
        return None

    async def touch_tap(self, x: float, y: float) -> None:
        return None

    async def press(self, key: str) -> None:
        return None

    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        return None

    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        return None

    async def pause(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _FakeContext:
    """满足 DriverContext 的最小实现。"""

    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.navigation_timeout_ms = 0

    async def new_page(self) -> DriverPage:
        return _FakePage()

    async def add_init_script(self, js: str) -> None:
        self.scripts.append(js)

    def set_default_navigation_timeout(self, ms: int) -> None:
        self.navigation_timeout_ms = ms


class _FakeDriver:
    """满足 BrowserDriver 的最小实现。"""

    def __init__(self) -> None:
        self.launch_options: LaunchOptions | None = None
        self.closed = False

    @classmethod
    async def launch(cls, options: LaunchOptions) -> BrowserDriver:
        driver = cls()
        driver.launch_options = options
        return driver

    async def new_context(self, options: LaunchOptions | None = None) -> DriverContext:
        return _FakeContext()

    async def close(self) -> None:
        self.closed = True


def test_minimal_fake_backend_satisfies_all_protocols() -> None:
    """按契约实现的最小后端通过 runtime_checkable 校验（两个真实后端照此实现）。"""
    assert isinstance(_FakeDriver(), BrowserDriver)
    assert isinstance(_FakeContext(), DriverContext)
    assert isinstance(_FakePage(), DriverPage)
    assert isinstance(_FakeFrame(), DriverFrame)


def _instance_without(protocol: type, base: type, member: str) -> object:
    """按协议成员表造一个「恰好缺某个成员」的实例（runtime_checkable 只看成员存在性）。"""
    attrs = {
        name: inspect.getattr_static(base, name)
        for name in protocol_members(protocol)
        if name != member
    }
    return type(f"_Missing_{member}", (), attrs)()


def test_contract_rejects_missing_member() -> None:
    """缺任何一个成员都不满足契约（isinstance 会失败）。"""
    assert not isinstance(_instance_without(DriverPage, _FakePage, "navigate"), DriverPage)
    assert not isinstance(_instance_without(DriverPage, _FakePage, "url"), DriverPage)
    assert not isinstance(
        _instance_without(DriverContext, _FakeContext, "add_init_script"),
        DriverContext,
    )
    assert not isinstance(
        _instance_without(BrowserDriver, _FakeDriver, "new_context"),
        BrowserDriver,
    )
    assert not isinstance(_instance_without(DriverFrame, _FakeFrame, "evaluate"), DriverFrame)


# ---------------------------------------------------------------------------
# 4. 依赖方向铁律：无 playwright / nodriver / PySide6 / libs.KunScan import
# ---------------------------------------------------------------------------


def _imported_modules(path: Path) -> Iterator[tuple[int, str]]:
    """产出文件里 import 的绝对模块名（相对 import 跳过）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            yield node.lineno, node.module or ""


def _matches_prefix(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(prefix + ".") for prefix in prefixes)


@pytest.mark.parametrize("filename", PACKAGE_FILES)
def test_package_has_no_forbidden_sdk_imports(filename: str) -> None:
    """五个交付文件（任意层级）都不 import playwright / nodriver / PySide6 / KunScan。"""
    offenders = [
        (line, module)
        for line, module in _imported_modules(PACKAGE_DIR / filename)
        if _matches_prefix(module, FORBIDDEN_PREFIXES)
    ]
    assert offenders == [], f"libs/browser_driver/{filename} 违规 import: {offenders}"


@pytest.mark.parametrize("filename", PACKAGE_FILES)
def test_backend_modules_are_not_statically_imported(filename: str) -> None:
    """后端模块只能通过 importlib 在函数内延迟导入，不能出现在 import 语句里。"""
    for line, module in _imported_modules(PACKAGE_DIR / filename):
        assert module not in BACKEND_MODULES, (
            f"libs/browser_driver/{filename}:{line} 静态 import 了 {module}"
        )


def test_init_uses_lazy_importlib_for_backends() -> None:
    """__init__.py 用 importlib.import_module 延迟加载后端，且注册表只存字符串。"""
    source = (PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8")
    assert "importlib.import_module" in source
    assert set(bd.BACKEND_TARGETS) == {"nodriver", "playwright"}
    for module_name, class_name in bd.BACKEND_TARGETS.values():
        assert isinstance(module_name, str) and isinstance(class_name, str)


# ---------------------------------------------------------------------------
# 5. LaunchOptions：默认值 + 合法性校验
# ---------------------------------------------------------------------------


def test_launch_options_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认值：engine/kernel=auto、driver 读环境变量缺省 nodriver、超时 120 秒。"""
    monkeypatch.delenv(DRIVER_ENV_VAR, raising=False)
    options = LaunchOptions()

    assert options.engine == "auto"
    assert options.driver == DEFAULT_DRIVER == "nodriver"
    assert options.kernel == "auto"
    assert options.headless is True
    assert options.proxy is None
    assert options.browser_args == ()
    assert options.viewport is None
    assert options.user_agent is None
    assert options.locale == "zh-CN"
    assert options.device_record is None
    assert options.user_data_dir is None
    assert options.timeout_ms == DEFAULT_NAVIGATION_TIMEOUT_MS == 120_000
    assert options.target_url is None


def test_launch_options_driver_default_comes_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """driver 默认值取 KUNKUN_BROWSER_DRIVER（去空白、小写），缺省 nodriver。"""
    monkeypatch.setenv(DRIVER_ENV_VAR, "playwright")
    assert LaunchOptions().driver == "playwright"

    monkeypatch.setenv(DRIVER_ENV_VAR, "  NODRIVER ")
    assert LaunchOptions().driver == "nodriver"

    monkeypatch.setenv(DRIVER_ENV_VAR, "   ")
    assert LaunchOptions().driver == DEFAULT_DRIVER


def test_launch_options_rejects_invalid_driver_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """环境变量取值非法时直接抛 ValueError，不静默降级。"""
    monkeypatch.setenv(DRIVER_ENV_VAR, "gecko")
    with pytest.raises(ValueError, match="driver 取值不合法"):
        LaunchOptions()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"engine": "webkit"}, "engine 取值不合法"),
        ({"driver": "selenium"}, "driver 取值不合法"),
        ({"kernel": "gecko"}, "kernel 取值不合法"),
        ({"headless": "yes"}, "headless 必须是布尔值"),
        ({"proxy": "1.2.3.4"}, "proxy 缺少端口"),
        ({"proxy": "ftp://1.2.3.4:21"}, "proxy 协议不支持"),
        ({"proxy": "socks5://1.2.3.4"}, "proxy 缺少端口"),
        ({"browser_args": [""]}, "browser_args 不能包含空参数"),
        ({"locale": "   "}, "locale 不能为空"),
        ({"device_record": ["x"]}, "device_record 必须是映射"),
        ({"timeout_ms": 0}, "timeout_ms 必须在"),
        ({"timeout_ms": True}, "timeout_ms 必须是整数"),
        ({"timeout_ms": "abc"}, "timeout_ms 必须是整数"),
        ({"viewport": {"width": 0, "height": 800}}, "viewport.width 必须在"),
        ({"viewport": {"height": 800}}, "viewport 映射必须包含 width"),
        ({"viewport": (1, 2, 3)}, "viewport 序列必须是"),
        ({"viewport": 42}, "viewport 必须是"),
    ],
)
def test_launch_options_rejects_invalid_values(
    kwargs: dict[str, Any], match: str
) -> None:
    """每个字段的非法取值都要被 __post_init__ 拒绝，并带字段名提示。"""
    with pytest.raises(ValueError, match=match):
        LaunchOptions(**kwargs)


def test_launch_options_normalizes_valid_inputs() -> None:
    """合法输入被归一化：代理去空白、参数转元组、设备记录拷贝、视口转 Viewport。"""
    record = {"userAgent": "UA", "width": 393, "height": 873}
    options = LaunchOptions(
        proxy=" socks5://user:pass@1.2.3.4:1080 ",
        browser_args=[" --foo ", "--bar"],
        viewport=(390, 844),
        device_record=record,
        user_data_dir=None,
        user_agent="  UA/1.0  ",
    )

    assert options.proxy == "socks5://user:pass@1.2.3.4:1080"
    assert options.browser_args == ("--foo", "--bar")
    assert options.viewport == Viewport(width=390, height=844)
    assert options.device_record == record
    assert options.device_record is not record
    assert options.user_agent == "UA/1.0"

    assert LaunchOptions(proxy="").proxy is None
    assert LaunchOptions(browser_args="--single").browser_args == ("--single",)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # 裸 ip:port：项目既有格式，按 socks5 校验接受，原文保留给后端解析与指纹 seed。
        ("1.2.3.4:8080", "1.2.3.4:8080"),
        ("  socks5://1.2.3.4:1080  ", "socks5://1.2.3.4:1080"),
        (
            "http://user:p%40ss@proxy.example:8080",
            "http://user:p%40ss@proxy.example:8080",
        ),
        ("socks4://1.2.3.4:1080", "socks4://1.2.3.4:1080"),
    ],
)
def test_proxy_accepts_bare_host_port_and_keeps_raw_text(
    raw: str, expected: str
) -> None:
    """代理三种形态都接受且不改写原文（归一化交给后端，seed 需要原文）。"""
    assert LaunchOptions(proxy=raw).proxy == expected


def test_screenshot_declares_scale_parameter() -> None:
    """契约 screenshot 声明 scale，默认 device；css 表示返回图像素等于 CSS 视口。"""
    signature = inspect.signature(DriverPage.screenshot)
    scale = signature.parameters["scale"]
    assert scale.default == "device"
    doc = DriverPage.screenshot.__doc__ or ""
    assert "CSS 视口" in doc


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            {
                "width": 393,
                "height": 873,
                "deviceScaleFactor": 3,
                "isMobile": True,
                "hasTouch": True,
            },
            Viewport(393, 873, 3.0, True, True),
        ),
        (
            {
                "viewport_width": "393",
                "viewport_height": "873",
                "device_scale_factor": 2,
                "is_mobile": "false",
                "has_touch": 1,
            },
            Viewport(393, 873, 2.0, False, True),
        ),
        ((360, 780), Viewport(360, 780)),
    ],
)
def test_viewport_accepts_mapping_and_sequence(raw: Any, expected: Viewport) -> None:
    """视口兼容 camelCase / snake_case 映射与 (width, height) 序列。"""
    assert Viewport.from_any(raw) == expected
    assert LaunchOptions(viewport=raw).viewport == expected


def test_with_resolution_returns_resolved_copy() -> None:
    """with_resolution 返回副本：engine/kernel=实际内核、driver=实际后端，原对象不变。"""
    options = LaunchOptions(engine="auto")
    resolved = options.with_resolution("chromium", "nodriver")

    assert (resolved.engine, resolved.kernel, resolved.driver) == (
        "chromium",
        "chromium",
        "nodriver",
    )
    assert (options.engine, options.kernel, options.driver) == (
        "auto",
        "auto",
        "nodriver",
    )
    with pytest.raises(ValueError, match="kernel 必须解析为具体值"):
        options.with_resolution("auto", "nodriver")
    with pytest.raises(ValueError, match="backend 必须解析为具体值"):
        options.with_resolution("chromium", "auto")


# ---------------------------------------------------------------------------
# 6. DriverError：kind 语义与引擎错误码映射
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (DriverError.launch("浏览器启动失败"), ErrCode.BROWSER_LAUNCH_FAILED),
        (DriverError.navigate("页面导航失败"), ErrCode.INTERNAL_ERROR),
        (DriverError.evaluate("脚本执行失败"), ErrCode.INTERNAL_ERROR),
        (DriverError.screenshot("截图失败"), ErrCode.INTERNAL_ERROR),
        (DriverError.unsupported("nodriver 不支持 pause"), ErrCode.INTERNAL_ERROR),
        (DriverError("wait", "等待超时"), ErrCode.INTERNAL_ERROR),
        (DriverError(DriverErrorKind.CLOSED, "页面已关闭"), ErrCode.INTERNAL_ERROR),
    ],
)
def test_driver_error_to_engine_error(
    error: DriverError, expected_code: ErrCode
) -> None:
    """launch 映射 BROWSER_LAUNCH_FAILED，其余类别映射 INTERNAL_ERROR。"""
    task_error = error.to_engine_error()

    assert task_error.code is expected_code
    assert task_error.message == error.message
    assert task_error.retriable is (expected_code in RETRIABLE_ERR_CODES)
    assert task_error.hint == error.hint


def test_driver_error_preserves_hint_backend_and_text() -> None:
    """hint / backend 在异常对象与映射结果里都保留，便于日志定位。"""
    error = DriverError.launch("浏览器启动失败", "检查 Chrome 路径", backend="nodriver")

    assert error.kind is DriverErrorKind.LAUNCH
    assert error.backend == "nodriver"
    assert isinstance(error, Exception)
    assert str(error).startswith("[launch] 浏览器启动失败")
    assert "nodriver" in str(error)
    assert "检查 Chrome 路径" in str(error)
    assert error.to_engine_error().hint == "检查 Chrome 路径"


def test_driver_error_rejects_unknown_kind() -> None:
    """未知错误类别直接拒绝，避免悄悄映射到错误码。"""
    with pytest.raises(ValueError):
        DriverError("extract", "未知类别")
    with pytest.raises(ValueError):
        engine_err_code_name("extract")


def test_engine_err_code_name_mapping() -> None:
    """错误类别 → ErrCode 字符串值的映射与默认值。"""
    assert engine_err_code_name("launch") == "browser_launch_failed"
    assert engine_err_code_name(DriverErrorKind.LAUNCH) == "browser_launch_failed"
    assert engine_err_code_name(DriverErrorKind.SCREENSHOT) == "internal_error"
    assert ENGINE_ERR_CODE_BY_KIND[DriverErrorKind.LAUNCH] == "browser_launch_failed"
    assert DEFAULT_ENGINE_ERR_CODE == "internal_error"
    assert ErrCode(engine_err_code_name("launch")) is ErrCode.BROWSER_LAUNCH_FAILED


# ---------------------------------------------------------------------------
# 7. open_session：延迟导入、分派、错误语义
# ---------------------------------------------------------------------------


def _register_fake_backend(
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    module_name: str,
    class_name: str,
    driver_cls: type,
) -> None:
    """把 fake 后端模块注册进 sys.modules 与 BACKEND_TARGETS，隔离真实后端。"""
    module = types.ModuleType(module_name)
    setattr(module, class_name, driver_cls)
    monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.setitem(bd.BACKEND_TARGETS, backend, (module_name, class_name))


def test_open_session_is_async_entry_and_exported() -> None:
    """open_session 是异步入口，且与 select_engine 一起出现在 __all__。"""
    assert asyncio.iscoroutinefunction(bd.open_session)
    assert bd.open_session is not None
    assert bd.select_engine is select_engine
    for name in (
        "open_session",
        "select_engine",
        "LaunchOptions",
        "DriverError",
        "BrowserDriver",
        "DriverContext",
        "DriverPage",
        "DriverFrame",
    ):
        assert name in bd.__all__
        assert hasattr(bd, name)


def test_open_session_requires_launch_options() -> None:
    """options 类型不对时抛 TypeError，而不是带着错误参数继续启动。"""
    with pytest.raises(TypeError, match="LaunchOptions"):
        asyncio.run(bd.open_session({"engine": "chromium"}))  # type: ignore[arg-type]


def test_open_session_raises_driver_error_when_backend_module_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后端模块未交付时抛 DriverError(kind=launch)，而不是 ImportError。"""
    monkeypatch.setitem(
        bd.BACKEND_TARGETS,
        "nodriver",
        ("libs.browser_driver._not_delivered_backend", "NodriverDriver"),
    )

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(bd.open_session(LaunchOptions(engine="chromium")))

    error = excinfo.value
    assert error.kind is DriverErrorKind.LAUNCH
    assert "未就绪" in str(error)
    assert error.backend == "nodriver"
    assert error.hint is not None and "nodriver" in error.hint
    assert error.to_engine_error().code is ErrCode.BROWSER_LAUNCH_FAILED


def test_open_session_dispatches_to_selected_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """按 select_engine 的结果分派后端，并把解析后的 options 传给后端。"""
    calls: list[tuple[str, LaunchOptions]] = []

    def _make_driver(backend: str) -> type:
        class _Driver:
            @classmethod
            async def launch(cls, options: LaunchOptions) -> Any:
                calls.append((backend, options))
                return cls()

            async def new_context(
                self, options: LaunchOptions | None = None
            ) -> Any:
                return _FakeContext()

            async def close(self) -> None:
                return None

        return _Driver

    _register_fake_backend(
        monkeypatch,
        "nodriver",
        "kunkun_fake_nodriver_backend",
        "NodriverDriver",
        _make_driver("nodriver"),
    )
    _register_fake_backend(
        monkeypatch,
        "playwright",
        "kunkun_fake_playwright_backend",
        "PlaywrightDriver",
        _make_driver("playwright"),
    )

    driver = asyncio.run(bd.open_session(LaunchOptions(engine="chromium")))
    assert isinstance(driver, BrowserDriver)
    assert calls[-1][0] == "nodriver"
    assert (
        calls[-1][1].engine,
        calls[-1][1].kernel,
        calls[-1][1].driver,
    ) == ("chromium", "chromium", "nodriver")

    asyncio.run(bd.open_session(LaunchOptions(engine="chromium", driver="playwright")))
    assert calls[-1][0] == "playwright"
    assert calls[-1][1].driver == "playwright"

    # auto + Firefox 可用 → Firefox / Playwright（R1）
    asyncio.run(bd.open_session(LaunchOptions()))
    assert calls[-1][0] == "playwright"
    assert calls[-1][1].kernel == "firefox"

    # auto + Firefox 不可用 → Chromium / nodriver（R2）
    asyncio.run(bd.open_session(LaunchOptions(), firefox_available=False))
    assert calls[-1][0] == "nodriver"
    assert calls[-1][1].kernel == "chromium"

    # R4 只对 auto 生效：BrowserScan + 显式 chromium → 尊重用户选择（计划书 §4.4 冲突 1）
    asyncio.run(
        bd.open_session(
            LaunchOptions(engine="chromium", target_url="https://example.com"),
            target_url="https://www.browserscan.net/",
        )
    )
    assert calls[-1][0] == "nodriver"
    assert calls[-1][1].kernel == "chromium"

    # auto 下 R4 仍强制 Firefox，且 target_url 关键字优先于 options.target_url：
    # options 指向普通站、关键字命中 BrowserScan，firefox_available=False 让两种
    # 取值的判定结果可区分（普通站走 R2 → chromium，BrowserScan 走 R4 → firefox）。
    asyncio.run(
        bd.open_session(
            LaunchOptions(engine="auto", target_url="https://example.com"),
            target_url="https://www.browserscan.net/",
            firefox_available=False,
        )
    )
    assert calls[-1][0] == "playwright"
    assert calls[-1][1].kernel == "firefox"


@pytest.mark.parametrize(
    ("kernel", "chrome_available", "firefox_available"),
    [
        pytest.param("chromium", False, True, id="explicit-chromium-no-chrome"),
        pytest.param("chromium", False, False, id="auto-both-kernels-missing"),
        pytest.param("firefox", True, False, id="explicit-firefox-no-firefox"),
    ],
)
def test_kernel_unavailable_fails_with_shared_three_part_hint(
    kernel: str, chrome_available: bool, firefox_available: bool
) -> None:
    """§7.3 #7：三种内核缺失出口共用同一条三段 hint，且不静默换内核。

    1) 显式 chromium 但本机没有 Chrome；2) auto 且 Chrome / Firefox 都不可用
    （R2 把内核选成 Chromium，能不能跑由 preflight 判）；3) 显式 firefox 但本机
    没有 Firefox。三者必须是同一条出口、同一句 hint（计划书 §4.4「覆盖面」）。
    """
    with pytest.raises(DriverError) as excinfo:
        require_kernel_available(kernel, chrome_available, firefox_available)

    error = excinfo.value
    assert error.kind is DriverErrorKind.LAUNCH
    assert error.hint == KERNEL_UNAVAILABLE_HINT
    for segment in ("安装 Chrome", "KUNKUN_CHROME_PATH", "另一个内核"):
        assert segment in (error.hint or ""), segment
    # 502 语义：launch 直接映射到引擎既有错误码，不新增错误码。
    assert error.to_engine_error().code is ErrCode.BROWSER_LAUNCH_FAILED


def test_kernel_unavailable_hint_is_identical_across_all_three_exits() -> None:
    """三条失败出口的 hint 必须逐字符相同——共用同一个出口是计划书 §4.4 的裁定。"""
    hints = []
    for kernel, chrome_available, firefox_available in (
        ("chromium", False, True),
        ("chromium", False, False),
        ("firefox", True, False),
    ):
        with pytest.raises(DriverError) as excinfo:
            require_kernel_available(kernel, chrome_available, firefox_available)
        hints.append(excinfo.value.hint)

    assert len(set(hints)) == 1, hints
    assert hints[0] == KERNEL_UNAVAILABLE_HINT


def test_kernel_available_passes_through_when_executable_exists() -> None:
    """内核可用时不抛异常；非法内核名抛 ValueError（调用方传错）。"""
    require_kernel_available("chromium", True, False)
    require_kernel_available("chromium", True, True)
    require_kernel_available("firefox", False, True)
    with pytest.raises(ValueError, match="kernel 取值不合法"):
        require_kernel_available("webkit", True, True)


def test_engine_mismatch_warnings_only_for_explicit_chromium() -> None:
    """mismatch 只在显式 chromium 时出现：auto 恒为空，普通站 + Android 也恒为空。"""
    browserscan = "https://www.browserscan.net/"
    iphone_ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
    )
    android_ua = "Mozilla/5.0 (Linux; Android 14; SM-G991B) Chrome/120.0.0.0 Mobile"

    assert bd.is_browserscan_url(browserscan) is True
    # auto 路径不产生 mismatch（默认行为零变化）
    assert (
        engine_mismatch_warnings(
            "firefox",
            explicit_chromium=False,
            target_is_browserscan=True,
            user_agent=iphone_ua,
        )
        == ()
    )
    # 显式 chromium × BrowserScan
    assert engine_mismatch_warnings(
        "chromium",
        explicit_chromium=True,
        target_is_browserscan=True,
        user_agent=android_ua,
    ) == (BROWSERSCAN_MISMATCH_WARNING,)
    # 显式 chromium × iPhone
    assert engine_mismatch_warnings(
        "chromium",
        explicit_chromium=True,
        user_agent=iphone_ua,
    ) == (IOS_MISMATCH_WARNING,)
    # 显式 chromium × 普通站 × Android：正常路径不打标
    assert (
        engine_mismatch_warnings(
            "chromium", explicit_chromium=True, user_agent=android_ua
        )
        == ()
    )


def test_open_session_wraps_backend_launch_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后端启动抛出的任意异常收敛成 DriverError(kind=launch)，保留 cause。"""

    class _BoomDriver:
        @classmethod
        async def launch(cls, options: LaunchOptions) -> Any:
            raise RuntimeError("chrome 不存在")

        async def new_context(self, options: LaunchOptions | None = None) -> Any:
            return _FakeContext()

        async def close(self) -> None:
            return None

    _register_fake_backend(
        monkeypatch,
        "nodriver",
        "kunkun_fake_boom_backend",
        "NodriverDriver",
        _BoomDriver,
    )

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(bd.open_session(LaunchOptions(engine="chromium")))

    error = excinfo.value
    assert error.kind is DriverErrorKind.LAUNCH
    assert "chrome 不存在" in str(error)
    assert isinstance(error.cause, RuntimeError)


def test_open_session_rejects_backend_violating_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后端返回对象缺契约成员时抛 DriverError，避免坏对象流入业务层。"""

    class _OnlyLaunchDriver:
        @classmethod
        async def launch(cls, options: LaunchOptions) -> Any:
            return cls()

    _register_fake_backend(
        monkeypatch,
        "nodriver",
        "kunkun_fake_partial_backend",
        "NodriverDriver",
        _OnlyLaunchDriver,
    )

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(bd.open_session(LaunchOptions(engine="chromium")))

    assert "不满足 BrowserDriver 契约" in str(excinfo.value)


def test_load_backend_rejects_unknown_backend() -> None:
    """未知后端名按 unsupported 处理（不会静默回退到 nodriver）。"""
    with pytest.raises(DriverError) as excinfo:
        bd._load_backend("selenium")

    error = excinfo.value
    assert error.kind is DriverErrorKind.UNSUPPORTED
    assert error.to_engine_error().code is ErrCode.INTERNAL_ERROR
