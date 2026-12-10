"""nodriver 后端单测（计划书 §4.2 / §4.3 / §4.6 / Task 4）。

全部用 fake CDP 传输：FakeCdpSession 记录每条 (method, params) 命令序列，并按方法返回
可控结果、按 Chrome 的真实时序派发 Runtime.executionContextCreated /
Runtime.executionContextsCleared / Page.lifecycleEvent 事件；不依赖真实 Chrome
（真机冒烟在 T7 的 tests/test_driver_parity.py）。

重点覆盖四件事：注入时序（首帧业务脚本前生效）、evaluate 参数字面量序列化、
iframe 帧绑定（executionContextId / 跨域跳过 / 导航后重绑）、截图 base64 解码
与 scale=css 尺寸。
"""

from __future__ import annotations

import ast
import asyncio
import base64
import collections
import io
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from nodriver import cdp

from libs import browser_driver
from libs.browser_driver import nodriver_backend
from libs.browser_driver.contract import (
    BrowserDriver,
    DriverContext,
    DriverFrame,
    DriverPage,
    protocol_members,
)
from libs.browser_driver.errors import DriverError, DriverErrorKind
from libs.browser_driver.nodriver_backend import (
    NodriverDriver,
    build_evaluate_expression,
    serialize_evaluate_arg,
)
from libs.browser_driver.options import LaunchOptions, Viewport

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_PATH = REPO_ROOT / "libs" / "browser_driver" / "nodriver_backend.py"

#: 帧树里的主帧（保持在导航前后稳定，和真实 Chrome 的 frameId 行为一致）。
MAIN_FRAME_ID = "F-main"


# ---------------------------------------------------------------------------
# fake CDP 传输：记录命令序列 + 可控结果 + 事件派发
# ---------------------------------------------------------------------------


def make_frame(frame_id: str, url: str, origin: str) -> dict[str, Any]:
    """构造 Page.getFrameTree 里的一个 Frame JSON。"""
    return {
        "id": frame_id,
        "loaderId": "loader-" + frame_id,
        "url": url,
        "domainAndRegistry": "example.com",
        "securityOrigin": origin,
        "mimeType": "text/html",
        "secureContextType": "Secure",
        "crossOriginIsolatedContextType": "NotIsolated",
        "gatedAPIFeatures": [],
    }


def make_frame_tree(
    *,
    main: tuple[str, str, str] = (MAIN_FRAME_ID, "https://example.com/", "https://example.com"),
    children: tuple[tuple[str, str, str], ...] = (),
) -> dict[str, Any]:
    """构造 FrameTree JSON；children 为 (frame_id, url, origin)。"""
    tree: dict[str, Any] = {"frame": make_frame(*main)}
    if children:
        tree["childFrames"] = [{"frame": make_frame(*child)} for child in children]
    return tree


def _frame_ids(tree: dict[str, Any]) -> list[str]:
    """递归取出一棵 FrameTree 里的全部 frameId（含跨域帧）。"""
    ids = [str(tree["frame"]["id"])]
    for child in tree.get("childFrames", []) or []:
        ids.extend(_frame_ids(child))
    return ids


class FakeTarget:
    """最小 TargetInfo：只暴露后端用到的 url 与 type。"""

    type_ = "page"

    def __init__(self, url: str = "about:blank") -> None:
        self.url = url


class FakeTab:
    """fake nodriver Tab：send 转发给 FakeCdpSession，事件用 handlers 派发。"""

    def __init__(self, session: FakeCdpSession, url: str = "about:blank") -> None:
        self.session = session
        self.target = FakeTarget(url)
        self.handlers: dict[type, list[Any]] = collections.defaultdict(list)
        self.closed = False
        self.wait_for_timeout = False
        self.wait_for_calls: list[dict[str, Any]] = []
        self.wait_for_result = object()

    def add_handler(self, event_type: type, callback: Any) -> None:
        if callback not in self.handlers[event_type]:
            self.handlers[event_type].append(callback)

    async def send(self, cdp_obj: Any) -> Any:
        return await self.session.send(self, cdp_obj)

    async def wait_for(
        self, selector: str = "", text: str = "", timeout: float = 10
    ) -> Any:
        self.wait_for_calls.append(
            {"selector": selector, "text": text, "timeout": timeout}
        )
        if self.wait_for_timeout:
            raise TimeoutError("fake wait_for timeout")
        return self.wait_for_result

    async def close(self) -> None:
        self.closed = True


class FakeBrowser:
    """fake nodriver Browser：new_tab 时记录 Target.createTarget 并返回 FakeTab。"""

    def __init__(
        self, session: FakeCdpSession, initial_urls: tuple[str, ...] = ()
    ) -> None:
        self.session = session
        self.tabs: list[FakeTab] = [
            FakeTab(session, url) for url in initial_urls
        ]
        self.session.tabs.extend(self.tabs)
        self.stopped = False

    async def get(
        self, url: str = "chrome://welcome", new_tab: bool = False, new_window: bool = False
    ) -> FakeTab:
        # T25：真实 Chrome 在零 tab 时会退出；fake 也复现该失败，让锚点回归可测。
        if self.tabs and all(tab.closed for tab in self.tabs):
            raise RuntimeError("Failed to open new tab - no browser is open")
        self.session.record("Target.createTarget", {"url": url, "newTab": new_tab})
        tab = FakeTab(self.session, url)
        self.session.tabs.append(tab)
        self.tabs.append(tab)
        return tab

    def stop(self) -> None:
        self.stopped = True
        self.session.stopped = True


class FakeCdpSession:
    """fake CDP 传输：命令序列 + 结果 + 事件。"""

    def __init__(
        self,
        *,
        frame_tree: dict[str, Any] | None = None,
        next_frame_trees: tuple[dict[str, Any], ...] = (),
        screenshot_size: tuple[int, int] = (1179, 2556),
        device_pixel_ratio: float = 3.0,
        ready_state: str = "complete",
        emit_navigate_lifecycle: bool = True,
        emit_reload_lifecycle: bool = True,
        navigate_error_text: str | None = None,
        evaluate_values: dict[str, Any] | None = None,
        evaluate_default: Any = None,
        raise_exception_for: tuple[str, ...] = (),
        emit_contexts: bool = True,
        update_target_url: bool = True,
        screenshot_b64: str | None = None,
    ) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.tabs: list[FakeTab] = []
        self.stopped = False
        self.frame_tree = frame_tree or make_frame_tree()
        self.pending_frame_trees = list(next_frame_trees)
        self.screenshot_size = screenshot_size
        self.device_pixel_ratio = device_pixel_ratio
        self.ready_state = ready_state
        self.emit_navigate_lifecycle = emit_navigate_lifecycle
        self.emit_reload_lifecycle = emit_reload_lifecycle
        self.navigate_error_text = navigate_error_text
        self.evaluate_values = dict(evaluate_values or {})
        self.evaluate_default = evaluate_default
        self.raise_exception_for = raise_exception_for
        self.emit_contexts = emit_contexts
        self.update_target_url = update_target_url
        self.screenshot_b64 = screenshot_b64
        self.contexts: dict[str, int] = {}
        # T17：OOPIF target 注册表（模拟 Chrome 的 Target.getTargets 当前结果）+ DOM 覆盖
        self.oopif_targets: dict[str, dict[str, Any]] = {}
        self.dom_iframes: list[dict[str, Any]] | None = None
        self._generation = 0
        self._context_seq = 0
        self._script_seq = 0

    # -- 命令序列访问器 -----------------------------------------------------

    def record(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.commands.append((method, dict(params or {})))

    def methods(self) -> list[str]:
        return [method for method, _ in self.commands]

    def count(self, method: str) -> int:
        return self.methods().count(method)

    def indices(self, method: str) -> list[int]:
        return [
            index
            for index, (name, _) in enumerate(self.commands)
            if name == method
        ]

    def params_for(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params in self.commands if name == method]

    # -- CDP 发送 -----------------------------------------------------------

    async def send(self, tab: FakeTab, cdp_obj: Any) -> Any:
        message = next(cdp_obj)
        method = str(message["method"])
        params = dict(message.get("params") or {})
        self.record(method, params)
        result = self._result(method, params)
        try:
            cdp_obj.send(result)
        except StopIteration as stop:
            value = stop.value
        else:  # pragma: no cover - CDP 生成器都应正常结束
            value = None
        self._dispatch_events(tab, method, params)
        return value

    def _result(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Page.getFrameTree":
            return {"frameTree": self.frame_tree}
        if method == "Target.getTargets":
            return {"targetInfos": list(self.oopif_targets.values())}
        if method == "Page.addScriptToEvaluateOnNewDocument":
            self._script_seq += 1
            return {"identifier": f"script-{self._script_seq}"}
        if method == "Page.navigate":
            if self.pending_frame_trees:
                self.frame_tree = self.pending_frame_trees.pop(0)
            result: dict[str, Any] = {
                "frameId": self.frame_tree["frame"]["id"],
                "loaderId": "loader-nav",
                "isDownload": False,
            }
            if self.navigate_error_text:
                result["errorText"] = self.navigate_error_text
            return result
        if method == "Runtime.evaluate":
            return self._evaluate_result(str(params.get("expression", "")))
        if method == "Page.captureScreenshot":
            return {"data": self._screenshot_payload(params)}
        return {}

    def _evaluate_result(self, expression: str) -> dict[str, Any]:
        if "querySelectorAll('iframe')" in expression:
            if self.dom_iframes is not None:
                return {"result": {"type": "object", "value": self.dom_iframes}}
            entries = [
                {
                    "index": index,
                    "src": str(info.get("url") or ""),
                    "sameOrigin": False,
                }
                for index, info in enumerate(self.oopif_targets.values())
                if not str(info.get("url") or "").startswith(
                    ("chrome://", "chrome-untrusted://", "devtools://")
                )
            ]
            return {"result": {"type": "object", "value": entries}}
        if any(needle in expression for needle in self.raise_exception_for):
            return {
                "result": {"type": "string", "value": ""},
                "exceptionDetails": {
                    "exceptionId": 1,
                    "text": "Uncaught",
                    "lineNumber": 0,
                    "columnNumber": 0,
                    "exception": {
                        "type": "object",
                        "subtype": "error",
                        "description": "Error: boom",
                    },
                },
            }
        if "getBoundingClientRect" in expression:
            return {"result": {"type": "boolean", "value": True}}
        if "document.readyState" in expression:
            return {"result": {"type": "string", "value": self.ready_state}}
        if "window.devicePixelRatio" in expression:
            return {"result": {"type": "number", "value": self.device_pixel_ratio}}
        for needle, value in self.evaluate_values.items():
            if needle in expression:
                return {"result": {"type": "object", "value": value}}
        return {"result": {"type": "object", "value": self.evaluate_default}}

    def _screenshot_payload(self, params: dict[str, Any]) -> str:
        if self.screenshot_b64 is not None:
            return self.screenshot_b64
        from PIL import Image

        image = Image.new("RGB", self.screenshot_size, (10, 20, 30))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG" if params.get("format") == "jpeg" else "PNG")
        return base64.b64encode(buffer.getvalue()).decode()

    # -- 事件派发 -----------------------------------------------------------

    def _dispatch_events(
        self, tab: FakeTab, method: str, params: dict[str, Any]
    ) -> None:
        if method == "Runtime.enable":
            if self.emit_contexts:
                self._emit_contexts(tab)
        elif method == "Page.navigate":
            if self.update_target_url:
                tab.target.url = str(params.get("url", tab.target.url))
            self._new_generation(tab, emit_lifecycle=self.emit_navigate_lifecycle)
        elif method == "Page.reload":
            self._new_generation(tab, emit_lifecycle=self.emit_reload_lifecycle)

    def _new_generation(self, tab: FakeTab, *, emit_lifecycle: bool) -> None:
        self._generation += 1
        self.contexts.clear()
        self._emit(tab, cdp.runtime.ExecutionContextsCleared())
        if emit_lifecycle:
            frame_id = str(self.frame_tree["frame"]["id"])
            for name in ("DOMContentLoaded", "load"):
                self._emit(
                    tab,
                    cdp.page.LifecycleEvent(
                        frame_id=cdp.page.FrameId(frame_id),
                        loader_id=cdp.network.LoaderId("loader-" + frame_id),
                        name=name,
                        timestamp=cdp.network.MonotonicTime(0.0),
                    ),
                )
        if self.emit_contexts:
            self._emit_contexts(tab)

    def _emit_contexts(self, tab: FakeTab) -> None:
        for frame_id in _frame_ids(self.frame_tree):
            self._context_seq += 1
            context_id = self._generation * 100 + self._context_seq
            self.contexts[frame_id] = context_id
            self._emit(
                tab,
                cdp.runtime.ExecutionContextCreated(
                    context=cdp.runtime.ExecutionContextDescription(
                        id_=cdp.runtime.ExecutionContextId(context_id),
                        origin="https://example.com",
                        name="",
                        unique_id=f"ctx-{context_id}",
                        aux_data={
                            "frameId": frame_id,
                            "isDefault": True,
                            "type": "default",
                        },
                    )
                ),
            )

    def _emit(self, tab: FakeTab, event: Any) -> None:
        for callback in list(tab.handlers.get(type(event), ())):
            try:
                callback(event, tab)
            except TypeError:  # 兼容只接收 event 的 handler
                callback(event)

    # -- T15/B1：OOPIF / 帧事件注入（fake CDP 的局限：真实 OOPIF 不在 frame tree 里，
    #    这里用 Chrome 同款 Target 事件模拟；真机行为由 t15 的 127.0.0.1+localhost
    #    探针覆盖） ----------------------------------------------------------

    def emit_frame_attached(
        self, tab: FakeTab, frame_id: str, parent_frame_id: str
    ) -> None:
        self._emit(
            tab,
            cdp.page.FrameAttached(
                frame_id=cdp.page.FrameId(frame_id),
                parent_frame_id=cdp.page.FrameId(parent_frame_id),
                stack=None,
            ),
        )

    def emit_frame_detached(
        self, tab: FakeTab, frame_id: str, reason: str = "remove"
    ) -> None:
        self._emit(
            tab,
            cdp.page.FrameDetached(
                frame_id=cdp.page.FrameId(frame_id), reason=reason
            ),
        )

    def _target_info(
        self, frame_id: str, url: str, parent_frame_id: str | None
    ) -> Any:
        json_info: dict[str, Any] = {
            "targetId": frame_id,
            "type": "iframe",
            "title": "",
            "url": url,
            "attached": True,
            "canAccessOpener": False,
        }
        if parent_frame_id:
            json_info["parentFrameId"] = parent_frame_id
        return cdp.target.TargetInfo.from_json(json_info)

    def emit_target_created(
        self, tab: FakeTab, frame_id: str, url: str, parent_frame_id: str | None
    ) -> None:
        info = self._target_info(frame_id, url, parent_frame_id)
        self.oopif_targets[frame_id] = info.to_json()
        self._emit(tab, cdp.target.TargetCreated(target_info=info))

    def emit_target_info_changed(
        self, tab: FakeTab, frame_id: str, url: str, parent_frame_id: str | None
    ) -> None:
        info = self._target_info(frame_id, url, parent_frame_id)
        self.oopif_targets[frame_id] = info.to_json()
        self._emit(tab, cdp.target.TargetInfoChanged(target_info=info))

    def emit_target_destroyed(self, tab: FakeTab, frame_id: str) -> None:
        self.oopif_targets.pop(frame_id, None)
        self._emit(tab, cdp.target.TargetDestroyed(target_id=frame_id))

    def emit_frame_navigated(
        self,
        tab: FakeTab,
        *,
        frame_id: str = MAIN_FRAME_ID,
        parent_id: str | None = None,
        url: str = "https://example.com/",
        loader_id: str = "loader-nav",
    ) -> None:
        json_frame: dict[str, Any] = {
            "id": frame_id,
            "loaderId": loader_id,
            "url": url,
            "domainAndRegistry": "example.com",
            "securityOrigin": "https://example.com",
            "mimeType": "text/html",
            "secureContextType": "Secure",
            "crossOriginIsolatedContextType": "NotIsolated",
            "gatedAPIFeatures": [],
        }
        if parent_id:
            json_frame["parentId"] = parent_id
        self._emit(
            tab,
            cdp.page.FrameNavigated(
                frame=cdp.page.Frame.from_json(json_frame), type_="Page"
            ),
        )


# ---------------------------------------------------------------------------
# 测试脚手架
# ---------------------------------------------------------------------------


def options_with(**overrides: Any) -> LaunchOptions:
    """构造已解析内核的 LaunchOptions（chromium / 默认 nodriver）。"""
    base: dict[str, Any] = {"engine": "chromium", "kernel": "chromium", "headless": True}
    base.update(overrides)
    return LaunchOptions(**base)


def install_fake_transport(monkeypatch: pytest.MonkeyPatch, session: FakeCdpSession) -> None:
    """把 _start_browser / 可执行文件解析替换成 fake，绝不启动真实 Chrome。"""

    async def _start(_config: Any) -> FakeBrowser:
        return FakeBrowser(session)

    monkeypatch.setattr(nodriver_backend, "_start_browser", _start)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )


async def launch_fake(
    session: FakeCdpSession,
    *,
    options: LaunchOptions | None = None,
    init_scripts: tuple[str, ...] = (),
) -> tuple[NodriverDriver, Any, Any]:
    """按真实调用顺序启动 fake 浏览器并创建首个页面。"""
    driver = await NodriverDriver.launch(options or options_with())
    context = await driver.new_context()
    for script in init_scripts:
        await context.add_init_script(script)
    page = await context.new_page()
    return driver, context, page


def run_launch(
    monkeypatch: pytest.MonkeyPatch,
    session: FakeCdpSession,
    *,
    options: LaunchOptions | None = None,
    init_scripts: tuple[str, ...] = (),
) -> tuple[NodriverDriver, Any, Any]:
    install_fake_transport(monkeypatch, session)
    return asyncio.run(launch_fake(session, options=options, init_scripts=init_scripts))


def image_size(data: bytes) -> tuple[int, int]:
    """用 Pillow 读图片像素宽高（scale=css 尺寸断言的判据）。"""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        return image.size


# ---------------------------------------------------------------------------
# 1. 模块边界与契约一致性
# ---------------------------------------------------------------------------


def test_backend_has_no_playwright_import() -> None:
    """铁律：nodriver_backend.py 内不出现 playwright import，且确实 import 了 nodriver。"""
    tree = ast.parse(BACKEND_PATH.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            imported.append(node.module or "")
    offenders = [
        name for name in imported if name == "playwright" or name.startswith("playwright.")
    ]
    assert offenders == []
    assert any(name == "nodriver" or name.startswith("nodriver.") for name in imported)


def test_open_session_boots_nodriver_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实入口 open_session(engine=chromium) 经 BACKEND_TARGETS 落到本后端并返回契约实例。"""
    monkeypatch.delenv(browser_driver.DRIVER_ENV_VAR, raising=False)
    session = FakeCdpSession()
    install_fake_transport(monkeypatch, session)

    driver = asyncio.run(
        browser_driver.open_session(LaunchOptions(engine="chromium", driver="nodriver"))
    )

    assert isinstance(driver, BrowserDriver)
    assert isinstance(driver, NodriverDriver)
    assert (driver._options.kernel, driver._options.driver) == ("chromium", "nodriver")
    asyncio.run(driver.close())


def test_backend_instances_satisfy_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """driver / context / page / frame 都满足契约，且 23 个成员一个不少。"""
    session = FakeCdpSession()
    driver, context, page = run_launch(monkeypatch, session)
    frame = page.frames()[0]

    assert isinstance(driver, BrowserDriver)
    assert isinstance(context, DriverContext)
    assert isinstance(page, DriverPage)
    assert isinstance(frame, DriverFrame)

    pairs = (
        (BrowserDriver, driver),
        (DriverContext, context),
        (DriverPage, page),
        (DriverFrame, frame),
    )
    for protocol, instance in pairs:
        for member in protocol_members(protocol):
            assert hasattr(instance, member), (
                f"{type(instance).__name__} 缺少契约成员 {member}"
            )


# ---------------------------------------------------------------------------
# 2. 启动：LaunchOptions -> nodriver Config / 代理 / 失败语义
# ---------------------------------------------------------------------------


def test_launch_maps_options_to_nodriver_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """headless / lang / user_data_dir / browser_args / 代理 / 可执行文件都进 Config。"""
    captured: dict[str, Any] = {}

    async def _start(config: Any) -> FakeBrowser:
        captured["config"] = config
        return FakeBrowser(FakeCdpSession())

    monkeypatch.setattr(nodriver_backend, "_start_browser", _start)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )
    profile = tmp_path / "chrome-profile"
    options = options_with(
        headless=False,
        proxy="socks5://1.2.3.4:1080",
        browser_args=("--window-position=10,20",),
        user_data_dir=str(profile),
    )
    driver = asyncio.run(NodriverDriver.launch(options))
    asyncio.run(driver.close())

    config = captured["config"]
    assert config.headless is False
    assert config.lang == "zh-CN"
    assert config.user_data_dir == str(profile)
    assert config.browser_executable_path == "/fake/Google Chrome"
    browser_args = list(config.browser_args)
    assert "--window-position=10,20" in browser_args
    assert "--proxy-server=socks5://1.2.3.4:1080" in browser_args


def test_chromium_launch_args_match_playwright_backend() -> None:
    """T13/B1：两后端关键 args 一致；T21 额外参数只允许 nodriver 专属白名单。"""
    from libs.browser_driver import playwright_backend

    options = options_with(browser_args=("--window-position=10,20",))
    nodriver_args = nodriver_backend._chromium_launch_args(options)
    playwright_args = list(playwright_backend._chromium_launch_kwargs(options)["args"])
    nodriver_only = [
        arg for arg in nodriver_args if arg not in playwright_args
    ]
    assert nodriver_only == list(nodriver_backend._NODRIVER_ONLY_ARGS)
    assert [
        arg for arg in nodriver_args if arg not in nodriver_only
    ] == playwright_args
    # t12 真机 ps 抓到的关键 flag 必须在列表里
    for flag in (
        "--ignore-certificate-errors",
        "--disable-blink-features=AutomationControlled",
        "--disable-web-security",
        "--no-sandbox",
        "--allow-running-insecure-content",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    ):
        assert flag in nodriver_args


def test_proxy_argument_accepts_bare_ip_port_without_credentials() -> None:
    """无认证代理：裸 ip:port 补 socks5，scheme://host:port 原样（凭据场景见 B2）。"""
    assert nodriver_backend._proxy_server_argument("1.2.3.4:1080") == "socks5://1.2.3.4:1080"
    assert (
        nodriver_backend._proxy_server_argument("socks5://1.2.3.4:1080")
        == "socks5://1.2.3.4:1080"
    )


def test_proxy_credentials_decode_special_characters_idempotently() -> None:
    """T15/B2：凭据解码成明文；p@ss / p%40ss / p%2540ss 三种输入都得到 p@ss。"""
    cases = [
        ("http://u:p@ss@1.2.3.4:8080", "u", "p@ss"),
        ("http://u:p%40ss@1.2.3.4:8080", "u", "p@ss"),
        ("http://u:p%2540ss@1.2.3.4:8080", "u", "p@ss"),
        (
            "http://u%40x:p%20s%3As%2Fs%25s@1.2.3.4:8080",
            "u@x",
            "p s:s/s%s",
        ),
    ]
    for proxy, expected_user, expected_password in cases:
        scheme, host, port, username, password = nodriver_backend._proxy_credentials(
            proxy
        )
        assert (scheme, host, port) == ("http", "1.2.3.4", 8080)
        assert (username, password) == (expected_user, expected_password), proxy


def test_proxy_with_credentials_encodes_plaintext_exactly_once() -> None:
    """T15/B2：拼转发器 URL 时从明文开始只编码一次。"""
    assert (
        nodriver_backend._proxy_with_credentials("http", "1.2.3.4", 8080, "u", "p@ss")
        == "http://u:p%40ss@1.2.3.4:8080"
    )
    assert (
        nodriver_backend._proxy_with_credentials(
            "socks5", "1.2.3.4", 1080, "u@x", "p s"
        )
        == "socks5://u%40x:p%20s@1.2.3.4:1080"
    )


def test_forwarder_receives_decoded_credentials() -> None:
    """T15/B2：ProxyForwarder 的 username/password 必须是明文（它自己不做 unquote）。"""

    async def _run() -> None:
        forwarder, local = await nodriver_backend._start_proxy_forwarder(
            "http://u:p%40ss@127.0.0.1:9"
        )
        try:
            assert (forwarder.username, forwarder.password) == ("u", "p@ss")
            assert local.startswith("http://127.0.0.1:")
        finally:
            await nodriver_backend._stop_proxy_forwarder(forwarder)

    asyncio.run(_run())


def test_proxy_server_argument_refuses_credentials() -> None:
    """T13/B2：--proxy-server 不接受内联凭据，绝不允许静默剥离后直连。"""
    with pytest.raises(DriverError) as excinfo:
        nodriver_backend._proxy_server_argument("http://user:pass@1.2.3.4:8080")
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "带认证" in str(excinfo.value)


class _FakeForwarderServer:
    """fake ProxyForwarder.server：记录 close。"""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class _FakeForwarder:
    """fake ProxyForwarder：本地地址固定，记录是否被 close。"""

    def __init__(self) -> None:
        self.proxy_server = "http://127.0.0.1:59321"
        self.server = _FakeForwarderServer()

    @property
    def closed(self) -> bool:
        return self.server.closed


def test_authenticated_proxy_uses_local_forwarder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T13/B2：带认证代理起本地转发器，--proxy-server 只拿本地地址（无明文凭据）。"""
    captured: dict[str, Any] = {}
    forwarder = _FakeForwarder()

    async def _start(config: Any) -> FakeBrowser:
        captured["config"] = config
        return FakeBrowser(FakeCdpSession())

    async def _start_forwarder(proxy: str) -> tuple[Any, str]:
        captured["proxy"] = proxy
        return forwarder, forwarder.proxy_server

    monkeypatch.setattr(nodriver_backend, "_start_browser", _start)
    monkeypatch.setattr(nodriver_backend, "_start_proxy_forwarder", _start_forwarder)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )
    options = options_with(
        proxy="http://user:pass@1.2.3.4:8080",
        user_data_dir=str(tmp_path / "profile-auth"),
    )
    driver = asyncio.run(NodriverDriver.launch(options))

    assert captured["proxy"] == "http://user:pass@1.2.3.4:8080"
    args = list(captured["config"].browser_args)
    assert "--proxy-server=http://127.0.0.1:59321" in args
    assert not any("user:pass" in item for item in args)

    asyncio.run(driver.close())
    assert forwarder.closed is True


def test_authenticated_proxy_rejects_http_target_at_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B2：带认证代理 + http:// target_url 必须在启动前显式 DriverError。"""

    async def _boom(_config: Any) -> FakeBrowser:  # pragma: no cover - 不应被调用
        raise AssertionError("带认证代理的 http 目标不应启动浏览器")

    monkeypatch.setattr(nodriver_backend, "_start_browser", _boom)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(
            NodriverDriver.launch(
                options_with(
                    proxy="http://u:p%40ss@1.2.3.4:8080",
                    target_url="http://example.com/page",
                )
            )
        )
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "HTTPS" in (excinfo.value.hint or "")


def test_authenticated_proxy_rejects_http_navigate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B2：带认证代理时 navigate http:// 抛 DriverError(navigate)，https 正常。"""
    session = FakeCdpSession()
    forwarder = _FakeForwarder()
    install_fake_transport(monkeypatch, session)

    async def _start_forwarder(_proxy: str) -> tuple[Any, str]:
        return forwarder, forwarder.proxy_server

    monkeypatch.setattr(nodriver_backend, "_start_proxy_forwarder", _start_forwarder)

    async def _flow() -> None:
        driver = await NodriverDriver.launch(
            options_with(proxy="http://u:p@1.2.3.4:8080")
        )
        try:
            context = await driver.new_context()
            page = await context.new_page()
            with pytest.raises(DriverError) as excinfo:
                await page.navigate("http://example.com/page")
            assert excinfo.value.kind is DriverErrorKind.NAVIGATE
            assert "HTTPS" in (excinfo.value.hint or "")
            # https 目标不受影响
            await page.navigate("https://example.com/page")
        finally:
            await driver.close()

    asyncio.run(_flow())


def test_authenticated_proxy_unsupported_scheme_is_rejected() -> None:
    """T13/B2：技术上不支持的认证代理协议组合显式拒绝，不静默降级。"""
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(
            nodriver_backend._start_proxy_forwarder(
                "socks4://user:pass@1.2.3.4:1080"
            )
        )
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "socks4" in str(excinfo.value)


def test_launch_rejects_firefox_kernel(monkeypatch: pytest.MonkeyPatch) -> None:
    """nodriver 只接 Chromium：误传 Firefox 直接抛 DriverError(launch)。"""

    async def _start(_config: Any) -> FakeBrowser:  # pragma: no cover - 不应被调用
        raise AssertionError("不应该启动浏览器")

    monkeypatch.setattr(nodriver_backend, "_start_browser", _start)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(
            NodriverDriver.launch(
                options_with(engine="firefox", kernel="firefox", driver="nodriver")
            )
        )
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "firefox" in str(excinfo.value)
    assert excinfo.value.to_engine_error().code.value == "browser_launch_failed"


def test_proxy_argument_rejects_invalid_proxy() -> None:
    """代理解析失败按 DriverError(launch) 报错，不把 ValueError 泄漏出去。"""
    with pytest.raises(DriverError) as excinfo:
        nodriver_backend._proxy_server_argument("bad-proxy")
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "代理地址" in str(excinfo.value)


def test_launch_rejects_empty_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """nodriver.start 返回空对象时按 DriverError(launch) 报错（不把 None 带进业务层）。"""

    async def _none(_config: Any) -> None:
        return None

    monkeypatch.setattr(nodriver_backend, "_start_browser", _none)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(NodriverDriver.launch(options_with()))
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert "空浏览器" in str(excinfo.value)


def test_launch_accepts_unresolved_auto_kernel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """直接调用 launch()（未经 select_engine）时 auto 内核按 chromium 处理。"""
    session = FakeCdpSession()
    install_fake_transport(monkeypatch, session)
    options = LaunchOptions(engine="auto", driver="nodriver")
    driver = asyncio.run(NodriverDriver.launch(options))
    assert isinstance(driver, NodriverDriver)
    asyncio.run(driver.close())


def test_launch_wraps_start_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """nodriver.start 抛任意异常都收敛成 DriverError(launch)，保留 cause。"""

    async def _boom(_config: Any) -> FakeBrowser:
        raise RuntimeError("chrome 不存在")

    monkeypatch.setattr(nodriver_backend, "_start_browser", _boom)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(NodriverDriver.launch(options_with()))
    assert excinfo.value.kind is DriverErrorKind.LAUNCH
    assert isinstance(excinfo.value.cause, RuntimeError)
    assert "chrome 不存在" in str(excinfo.value)


def test_close_stops_browser_and_cleans_owned_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """close() 关闭页面、停止浏览器，并清理后端自建的临时 profile 目录。"""
    session = FakeCdpSession()
    profile = tmp_path / "temp-profile"
    profile.mkdir()
    monkeypatch.setattr(
        nodriver_backend, "_resolve_profile_dir", lambda _dir: (str(profile), True)
    )
    driver, _context, page = run_launch(monkeypatch, session)
    assert profile.exists()

    asyncio.run(driver.close())

    assert session.stopped is True
    assert session.tabs[0].closed is True
    assert page._closed is True
    assert profile.exists() is False
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(driver.new_context())
    assert excinfo.value.kind is DriverErrorKind.CLOSED


# ---------------------------------------------------------------------------
# 3. 注入时序（C4 硬要求）
# ---------------------------------------------------------------------------


def test_init_scripts_injected_before_first_navigate_and_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """addScriptToEvaluateOnNewDocument 必须先于首个 navigate / reload 下发。"""
    session = FakeCdpSession()
    driver, _context, page = run_launch(
        monkeypatch, session, init_scripts=("window.__kunkun_init = 1;",)
    )

    add_indices = session.indices("Page.addScriptToEvaluateOnNewDocument")
    reload_indices = session.indices("Page.reload")
    assert len(add_indices) == 1
    assert len(reload_indices) == 1
    assert add_indices[0] < reload_indices[0]
    assert session.indices("Page.navigate") == []
    # 目标标签页创建之后才可能注入（顺序：createTarget -> ... -> addScript -> reload）
    assert session.methods()[0] == "Target.createTarget"
    assert session.params_for("Page.addScriptToEvaluateOnNewDocument")[0]["source"] == (
        "window.__kunkun_init = 1;"
    )

    # 首个业务 navigate 也晚于注入
    asyncio.run(page.navigate("https://example.com/next"))
    first_navigate = session.indices("Page.navigate")[0]
    assert add_indices[0] < first_navigate
    assert reload_indices[0] < first_navigate
    asyncio.run(driver.close())


def test_add_init_script_after_page_creation_defers_to_next_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """页面创建后 add_init_script 只影响下一次文档，不额外 reload（对齐 Playwright）。"""
    session = FakeCdpSession()
    _driver, context, _page = run_launch(monkeypatch, session)
    assert session.count("Page.addScriptToEvaluateOnNewDocument") == 0
    assert session.count("Page.reload") == 1

    asyncio.run(context.add_init_script("window.__late = 1;"))

    added = session.params_for("Page.addScriptToEvaluateOnNewDocument")
    assert [item["source"] for item in added] == ["window.__late = 1;"]
    assert session.count("Page.reload") == 1


def test_injection_precedes_reload_without_prior_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """注入和仿真的相对顺序：addScript 早于 reload，且 reload 只发生一次。"""
    session = FakeCdpSession()
    run_launch(monkeypatch, session, init_scripts=("window.__init = 1;",))
    methods = session.methods()
    assert methods.count("Page.reload") == 1
    assert methods.count("Page.addScriptToEvaluateOnNewDocument") == 1
    reload_index = methods.index("Page.reload")
    assert methods.index("Page.addScriptToEvaluateOnNewDocument") < 0 + reload_index
    # reload 之前不能有任何导航
    assert "Page.navigate" not in methods[:reload_index]


# ---------------------------------------------------------------------------
# 4. 视口 / 触摸 / UA / 语言仿真
# ---------------------------------------------------------------------------


def test_new_page_applies_viewport_touch_and_language_emulation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """viewport / has_touch / user_agent / locale 映射成 Emulation.* + Network 头。"""
    session = FakeCdpSession()
    options = options_with(
        viewport=Viewport(393, 852, 3.0, True, True),
        user_agent="Mozilla/5.0 (iPhone) KunKun/1.0",
        locale="zh-CN",
    )
    run_launch(monkeypatch, session, options=options)

    metrics = session.params_for("Emulation.setDeviceMetricsOverride")
    assert metrics == [
        {
            "width": 393,
            "height": 852,
            "deviceScaleFactor": 3.0,
            "mobile": True,
            "screenWidth": 393,
            "screenHeight": 852,
            "screenOrientation": {"type": "portraitPrimary", "angle": 0},
        }
    ]
    assert session.params_for("Emulation.setTouchEmulationEnabled") == [
        {"enabled": True, "maxTouchPoints": 5}
    ]
    assert session.params_for("Emulation.setUserAgentOverride") == [
        {
            "userAgent": "Mozilla/5.0 (iPhone) KunKun/1.0",
            "acceptLanguage": "zh-CN,zh,en-US,en",
        }
    ]
    assert session.params_for("Network.setExtraHTTPHeaders") == [
        {"headers": {"Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"}}
    ]


#: 三处产品入口（KunScan / engine.session / oauth_login）只传的设备记录形态。
DEVICE_RECORD_ANDROID: dict[str, Any] = {
    "userAgent": (
        "Mozilla/5.0 (Linux; Android 16; PLS120 Build/BP2A.250605.015; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
        "Mobile Safari/537.36 MicroMessenger/8.0.72"
    ),
    "width": 393,
    "height": 873,
    "pixelRatio": 2.75,
}


def test_device_record_drives_emulation(monkeypatch: pytest.MonkeyPatch) -> None:
    """T10/F1：只传 device_record（无 viewport / user_agent）时仿真必须全部生效。

    这是 t7 真机对照里 HTTP UA 与 innerWidth 0% 一致的根因：旧实现只读
    options.viewport / options.user_agent，产品入口只传 device_record。
    """
    session = FakeCdpSession()
    run_launch(
        monkeypatch, session, options=options_with(device_record=DEVICE_RECORD_ANDROID)
    )

    metrics = session.params_for("Emulation.setDeviceMetricsOverride")
    assert len(metrics) == 1
    assert metrics[0]["width"] == 393
    assert metrics[0]["height"] == 873
    assert metrics[0]["deviceScaleFactor"] == 2.75
    assert metrics[0]["mobile"] is True
    assert metrics[0]["screenWidth"] == 393
    assert metrics[0]["screenHeight"] == 873
    assert metrics[0]["screenOrientation"] == {"type": "portraitPrimary", "angle": 0}
    assert session.params_for("Emulation.setTouchEmulationEnabled") == [
        {"enabled": True, "maxTouchPoints": 5}
    ]
    ua_override = session.params_for("Emulation.setUserAgentOverride")[-1]
    assert ua_override["userAgent"] == DEVICE_RECORD_ANDROID["userAgent"]
    # T13/H2（真机口径）：acceptLanguage 传去掉 q 的语言列表，Chrome 规范后即长列表头；
    # extra header 同时带长列表（Chrome 对 Accept-Language 会忽略它，但保留声明意图）。
    assert ua_override["acceptLanguage"] == "zh-CN,zh,en-US,en"
    assert session.params_for("Network.setExtraHTTPHeaders")[-1]["headers"] == {
        "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
    }
    # T13/H1：UA-CH metadata（sec-ch-ua* 三个头的来源）
    metadata = ua_override["userAgentMetadata"]
    assert metadata["platform"] == "Android"
    assert metadata["platformVersion"] == "16.0.0"
    assert metadata["mobile"] is True
    assert metadata["model"] == "PLS120"
    assert {"brand": "Chromium", "version": "146"} in metadata["brands"]
    assert {"brand": "Google Chrome", "version": "146"} in metadata["brands"]
    assert all(
        item["version"] == "146.0.7680.178" for item in metadata["fullVersionList"]
    )


def test_ua_metadata_model_skips_huawei_os_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺陷 B：华为/荣耀 UA 的 HarmonyOS 段不是机型，model 必须取真实机型 V2148A。"""
    device = {
        "userAgent": (
            "Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; "
            "HMSCore 6.15.4.341; GMSCore 0.3.9.250932) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/138.0.7204.180 "
            "HuaweiBrowser/16.0.5.311 Mobile Safari/537.36"
        ),
        "width": 393,
        "height": 873,
        "pixelRatio": 2.75,
    }
    session = FakeCdpSession()
    run_launch(monkeypatch, session, options=options_with(device_record=device))

    metadata = session.params_for("Emulation.setUserAgentOverride")[-1][
        "userAgentMetadata"
    ]
    assert metadata["model"] == "V2148A"
    assert metadata["platform"] == "Android"
    assert metadata["platformVersion"] == "13.0.0"


@pytest.mark.parametrize(
    ("user_agent", "model"),
    [
        (
            (
                "Mozilla/5.0 (Linux; Android 16; PLS120 Build/BP2A.250705.008; wv) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 "
                "Mobile Safari/537.36"
            ),
            "PLS120",
        ),
        (
            (
                "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 "
                "Mobile Safari/537.36"
            ),
            "Pixel 7",
        ),
        (
            (
                "Mozilla/5.0 (Linux; Android 12; HarmonyOS; 22011211C; "
                "HMSCore 6.13.0.339) AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/134.0.0.0 Mobile Safari/537.36"
            ),
            "22011211C",
        ),
        (
            (
                "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
            ),
            "K",
        ),
        (
            (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
                "MicroMessenger/8.0.73"
            ),
            "",
        ),
    ],
)
def test_ua_client_hint_model_skips_os_and_wv_tokens(
    user_agent: str, model: str
) -> None:
    """缺陷 B：分号段里的 OS 名 / wv 标记不是机型，非 Android UA 不给机型。"""
    assert nodriver_backend._ua_client_hint_model(user_agent) == model


def test_screen_orientation_follows_viewport_aspect_not_mobile_flag() -> None:
    """缺陷 C：方向只看宽高，竖屏恒 portraitPrimary、横屏恒 landscapePrimary。"""
    portrait_desktop = nodriver_backend._screen_orientation(mobile=False, landscape=False)
    portrait_mobile = nodriver_backend._screen_orientation(mobile=True, landscape=False)
    landscape_mobile = nodriver_backend._screen_orientation(mobile=True, landscape=True)
    landscape_desktop = nodriver_backend._screen_orientation(mobile=False, landscape=True)

    assert (portrait_desktop.type_, portrait_desktop.angle) == ("portraitPrimary", 0)
    assert (portrait_mobile.type_, portrait_mobile.angle) == ("portraitPrimary", 0)
    assert (landscape_mobile.type_, landscape_mobile.angle) == ("landscapePrimary", 90)
    assert landscape_desktop.type_ == "landscapePrimary"


def test_iphone_device_record_keeps_desktop_mobile_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """is_mobile 与 Playwright 一致：只有 Chromium + Android UA 才算移动端。"""
    session = FakeCdpSession()
    device = {
        "userAgent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73"
        ),
        "width": 390,
        "height": 844,
        "pixelRatio": 3.0,
    }
    run_launch(monkeypatch, session, options=options_with(device_record=device))

    metrics = session.params_for("Emulation.setDeviceMetricsOverride")[-1]
    assert metrics["mobile"] is False
    assert metrics["width"] == 390
    # 缺陷 C：竖屏（390x844）就是 portraitPrimary，旧实现把非移动端一律写成
    # landscapePrimary，与 JS 侧 screen.orientation 的 portrait 判定矛盾。
    assert metrics["screenOrientation"] == {"type": "portraitPrimary", "angle": 0}
    assert session.params_for("Emulation.setTouchEmulationEnabled") == [
        {"enabled": True, "maxTouchPoints": 5}
    ]


def test_explicit_viewport_and_user_agent_override_device_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式 viewport / user_agent 优先于 device_record。"""
    session = FakeCdpSession()
    options = options_with(
        device_record=DEVICE_RECORD_ANDROID,
        viewport=Viewport(360, 780, 2.0, False, False),
        user_agent="explicit-UA",
    )
    run_launch(monkeypatch, session, options=options)

    metrics = session.params_for("Emulation.setDeviceMetricsOverride")[-1]
    assert metrics["width"] == 360
    assert metrics["height"] == 780
    assert metrics["deviceScaleFactor"] == 2.0
    assert metrics["mobile"] is False
    # has_touch=False 的显式视口不打开触摸仿真
    assert session.params_for("Emulation.setTouchEmulationEnabled") == []
    assert session.params_for("Emulation.setUserAgentOverride") == [
        {"userAgent": "explicit-UA", "acceptLanguage": "zh-CN,zh,en-US,en"}
    ]


def test_device_record_missing_dimensions_uses_playwright_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """device_record 缺 width/height/pixelRatio 时回落到 393x873@3.0（同 Playwright）。"""
    session = FakeCdpSession()
    run_launch(
        monkeypatch,
        session,
        options=options_with(device_record={"userAgent": "KunKun/1.0"}),
    )
    metrics = session.params_for("Emulation.setDeviceMetricsOverride")[-1]
    assert (metrics["width"], metrics["height"]) == (393, 873)
    assert metrics["deviceScaleFactor"] == 3.0
    assert metrics["mobile"] is False  # UA 不是 Android


def test_no_device_record_skips_layout_emulation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有 device_record / viewport / UA 时保持旧行为：只下发语言头。"""
    session = FakeCdpSession()
    run_launch(monkeypatch, session, options=options_with())

    assert session.params_for("Emulation.setDeviceMetricsOverride") == []
    assert session.params_for("Emulation.setTouchEmulationEnabled") == []
    assert session.params_for("Emulation.setUserAgentOverride") == []
    assert session.params_for("Network.setExtraHTTPHeaders") == [
        {"headers": {"Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"}}
    ]


def test_accept_language_dispatched_through_ua_override_without_q(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13/H2 真机口径：acceptLanguage 必须传去掉 q 的列表，Chrome 才规范成长列表。

    这条锁的是真实下发路径（只断言常量相等会漏掉）：
    - 传带 q 的整段长列表 → Chrome 二次追加 q，生成畸形头（t13 attempt 1 的缺陷）；
    - 不传 acceptLanguage、只靠 extra header → Chrome 忽略，回落宿主默认（实测）；
    - 传 "zh-CN,zh,en-US,en" → 规范成 "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"。
    """
    from libs.browser_driver import playwright_backend

    assert nodriver_backend._ACCEPT_LANGUAGE == playwright_backend._ACCEPT_LANGUAGE
    assert nodriver_backend._accept_language_override("zh-CN") == "zh-CN,zh,en-US,en"
    assert nodriver_backend._accept_language_override("en-US") == "en-US,en"
    session = FakeCdpSession()
    run_launch(
        monkeypatch, session, options=options_with(device_record=DEVICE_RECORD_ANDROID)
    )
    ua_override = session.params_for("Emulation.setUserAgentOverride")[-1]
    assert ua_override["acceptLanguage"] == "zh-CN,zh,en-US,en"
    assert "q=" not in ua_override["acceptLanguage"]
    header = session.params_for("Network.setExtraHTTPHeaders")[-1]["headers"][
        "Accept-Language"
    ]
    assert header == playwright_backend._ACCEPT_LANGUAGE
    assert header == "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"


def test_ua_metadata_uses_kernel_hints_without_chrome_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13/H1：iPhone 微信 UA 无 Chrome 版本时，用真实内核 UA-CH 兜底 brands。"""
    kernel_hints = {
        "brands": [
            {"brand": "Chromium", "version": "158"},
            {"brand": "Google Chrome", "version": "158"},
        ],
        "fullVersionList": [
            {"brand": "Chromium", "version": "158.0.0.0"},
            {"brand": "Google Chrome", "version": "158.0.0.0"},
        ],
        "platform": "macOS",
        "platformVersion": "15.0.0",
        "architecture": "arm",
        "bitness": "64",
        "model": "",
        "mobile": False,
    }
    session = FakeCdpSession(evaluate_values={"getHighEntropyValues": kernel_hints})
    device = {
        "userAgent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73"
        ),
        "width": 390,
        "height": 844,
        "pixelRatio": 3.0,
    }
    run_launch(monkeypatch, session, options=options_with(device_record=device))

    metadata = session.params_for("Emulation.setUserAgentOverride")[-1][
        "userAgentMetadata"
    ]
    assert metadata["platform"] == "iOS"
    assert metadata["platformVersion"] == "18.7.0"
    assert metadata["brands"][0] == {"brand": "Chromium", "version": "158"}
    assert metadata["mobile"] is False


# ---------------------------------------------------------------------------
# 5. 导航与加载状态
# ---------------------------------------------------------------------------


def test_navigate_updates_url_waits_lifecycle_and_refreshes_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """navigate 后 url / frames 都是新页面的数据（帧缓存在导航后重建）。"""
    next_tree = make_frame_tree(
        children=(("F-child-next", "https://example.com/child-next", "https://example.com"),)
    )
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-child", "https://example.com/child", "https://example.com"),)
        ),
        next_frame_trees=(next_tree,),
    )
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.navigate("https://example.com/next"))

    assert page.url == "https://example.com/next"
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "https://example.com/child-next",
    ]
    navigate_params = session.params_for("Page.navigate")
    assert navigate_params[0]["url"] == "https://example.com/next"


def test_url_falls_back_to_frame_tree_when_target_url_not_updated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """target.url 未被更新（auto_attach 未开启）时，page.url 用帧树主帧的最终 URL。"""
    final_tree = make_frame_tree(
        main=(MAIN_FRAME_ID, "https://example.com/final", "https://example.com")
    )
    session = FakeCdpSession(
        next_frame_trees=(final_tree,), update_target_url=False
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    assert page.url == "https://example.com/"  # 帧树快照

    asyncio.run(page.navigate("https://example.com/start"))

    assert session.tabs[0].target.url == "about:blank"
    assert page.url == "https://example.com/final"


def test_navigate_reports_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Page.navigate 返回 errorText 时抛 DriverError(navigate)。"""
    session = FakeCdpSession(navigate_error_text="net::ERR_NAME_NOT_RESOLVED")
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.navigate("https://bad.invalid/"))
    assert excinfo.value.kind is DriverErrorKind.NAVIGATE
    assert "net::ERR_NAME_NOT_RESOLVED" in str(excinfo.value)


def test_navigate_times_out_when_lifecycle_never_fires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LifecycleEvent 不来且 readyState 未完成时按导航超时抛 DriverError(navigate)。"""
    session = FakeCdpSession(emit_navigate_lifecycle=False, ready_state="loading")
    _driver, _context, page = run_launch(monkeypatch, session)
    started = time.monotonic()
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.navigate("https://example.com/slow", timeout_ms=50))
    assert excinfo.value.kind is DriverErrorKind.NAVIGATE
    assert "超时" in str(excinfo.value)
    assert time.monotonic() - started < 5.0


def test_wait_for_load_state_uses_lifecycle_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """readyState 未完成时，wait_for_load_state 消费 Page.lifecycleEvent 里的 load。"""
    session = FakeCdpSession(ready_state="loading")
    _driver, _context, page = run_launch(monkeypatch, session)
    asyncio.run(page.navigate("https://example.com/next", timeout_ms=1000))
    asyncio.run(page.wait_for_load_state("load", timeout_ms=500))
    assert page.url == "https://example.com/next"


def test_wait_for_load_state_rejects_unknown_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """state 只接受 load / domcontentloaded / networkidle。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.wait_for_load_state("commit"))
    assert excinfo.value.kind is DriverErrorKind.WAIT
    assert "不支持的加载状态" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 6. evaluate 参数字面量序列化（§4.3）
# ---------------------------------------------------------------------------


def test_statement_form_wraps_arg_in_iife() -> None:
    """语句形态：包 IIFE 并挂 __arg。"""
    expression = build_evaluate_expression("return __arg.text;", {"text": "中文"})
    assert expression == '(() => { const __arg = {"text":"中文"}; return __arg.text; })()'


def test_function_form_calls_script_with_literal_arg() -> None:
    """函数 / 箭头 / async 形态：直接 (js)(literal) 调用。"""
    assert (
        build_evaluate_expression("({x, y}) => x + y", {"x": 1, "y": 2})
        == '(({x, y}) => x + y)({"x":1,"y":2})'
    )
    assert build_evaluate_expression("async () => 1", {}) == "(async () => 1)({})"
    assert (
        build_evaluate_expression("function (value) { return value; }", {"value": "v"})
        == '(function (value) { return value; })({"value":"v"})'
    )


def test_function_form_without_arg_is_invoked() -> None:
    """T10/F2：arg 为 None 时函数 / 箭头形态必须包成立即调用，否则只得到函数对象。"""
    assert build_evaluate_expression("() => 40 + 2") == "(() => 40 + 2)()"
    assert build_evaluate_expression("() => { window.__x = 1 }") == (
        "(() => { window.__x = 1 })()"
    )
    assert build_evaluate_expression("async () => 1") == "(async () => 1)()"
    assert build_evaluate_expression("function () { return 1; }") == (
        "(function () { return 1; })()"
    )
    assert build_evaluate_expression("x => x + 1") == "(x => x + 1)()"


def test_no_arg_passes_expression_through_unchanged() -> None:
    """arg 为 None 且不是函数形态时原样下发（IIFE / 表达式 / 语句块零改动）。"""
    assert build_evaluate_expression("document.readyState") == "document.readyState"
    assert build_evaluate_expression("(() => 1)()") == "(() => 1)()"
    assert build_evaluate_expression("window.scrollBy(0, 500)") == (
        "window.scrollBy(0, 500)"
    )
    assert build_evaluate_expression("1; 2") == "1; 2"
    assert build_evaluate_expression("document.title = 'x';") == (
        "document.title = 'x';"
    )
    assert build_evaluate_expression("") == ""


def test_parenthesized_function_expression_uses_typeof_guard() -> None:
    """括号包裹的完整表达式用 typeof 守卫，避免把 (1 + 2) 误当函数调用。"""
    function_expression = build_evaluate_expression("(function () { return 7; })")
    assert function_expression.startswith("(() => { const __value = ((function")
    assert 'typeof __value === "function"' in function_expression
    assert function_expression.endswith(": __value; })()")

    plain_expression = build_evaluate_expression("(1 + 2)")
    assert 'typeof __value === "function"' in plain_expression
    # IIFE（配对括号后还有调用）不会被二次包装
    assert build_evaluate_expression("((x) => x)(1)") == "((x) => x)(1)"


def test_comment_prefixed_function_form_is_called() -> None:
    """函数形态前面带注释（captcha_solver 的 /* kunkun:insert-text */）也要被调用。"""
    script = "/* kunkun:insert-text */" + chr(10) + "(arg) => arg.text"
    expression = build_evaluate_expression(script, {"text": "中文"})
    assert expression == "(/* kunkun:insert-text */" + chr(10) + '(arg) => arg.text)({"text":"中文"})'


def test_arg_with_non_function_script_still_uses_arg_iife() -> None:
    """带参但脚本不是函数形态时，仍走 const __arg 的 IIFE（语句块语义不变）。"""
    expression = build_evaluate_expression("return __arg.value;", {"value": 7})
    assert expression == '(() => { const __arg = {"value":7}; return __arg.value; })()'


def test_arg_literal_roundtrips_chinese_quotes_and_backslashes() -> None:
    """中文 / 双引号 / 单引号 / 反斜杠 / 换行 / U+2028 都生成合法且等值的 JS 字面量。"""
    backslash = chr(92)
    arg = {
        "文本": "中文 " + chr(34) + "双引号" + chr(34) + " 与 " + chr(39) + "单引号" + chr(39),
        "反斜杠": "C:" + backslash + "temp" + backslash + "x",
        "换行": "line1" + chr(10) + "line2",
        "段分隔": "a" + chr(0x2028) + "b",
        "嵌套": {"列表": [1, None, True], "空": {}},
    }
    literal = serialize_evaluate_arg(arg)
    assert json.loads(literal) == arg
    assert "中文" in literal  # ensure_ascii=False：中文保持可读
    assert chr(0x2028) not in literal

    expression = build_evaluate_expression("({文本, 反斜杠}) => ({文本, 反斜杠})", arg)
    assert expression.startswith("(({文本, 反斜杠}) => ({文本, 反斜杠}))(")


@pytest.mark.skipif(shutil.which("node") is None, reason="需要本机 node 执行 JS")
def test_arg_literal_returns_correct_value_in_real_js_engine() -> None:
    """用真实 JS 引擎验证「同参数 -> 同返回值」：中文 / 引号 / 反斜杠都不失真。"""
    backslash = chr(92)
    arg = {
        "文本": "中文 " + chr(34) + "引号" + chr(34) + " 反斜杠" + backslash,
        "nested": {"列表": [1, 2, 3]},
    }
    expression = build_evaluate_expression(
        "({文本, nested}) => ({文本, size: nested.列表.length})", arg
    )
    script = "console.log(JSON.stringify(" + expression + "));"
    completed = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"文本": arg["文本"], "size": 3}


def test_arg_with_unserializable_value_raises_driver_error() -> None:
    """不可 JSON 序列化的参数按 DriverError(evaluate) 报错，不泄漏 TypeError。"""
    with pytest.raises(DriverError) as excinfo:
        build_evaluate_expression("return 1;", {"bad": object()})
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    assert "无法序列化" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 7. evaluate 执行语义与帧绑定
# ---------------------------------------------------------------------------


def test_page_evaluate_returns_value_with_return_by_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """页面级 evaluate 用 returnByValue、显式 contextId，且不传 serializationOptions。"""
    session = FakeCdpSession(evaluate_values={"document.title": "KunKun 标题"})
    _driver, _context, page = run_launch(monkeypatch, session)

    value = asyncio.run(page.evaluate("document.title"))

    assert value == "KunKun 标题"
    params = session.params_for("Runtime.evaluate")[-1]
    assert params["returnByValue"] is True
    assert params["awaitPromise"] is True
    assert "serializationOptions" not in params
    assert params["contextId"] == session.contexts[MAIN_FRAME_ID]


def test_page_evaluate_invokes_function_form_without_arg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T10/F2：evaluate('() => 40 + 2') 实际下发 (js)()，返回函数调用结果。"""
    session = FakeCdpSession(evaluate_values={"() => 40 + 2": 42})
    _driver, _context, page = run_launch(monkeypatch, session)

    value = asyncio.run(page.evaluate("() => 40 + 2"))

    assert value == 42
    assert session.params_for("Runtime.evaluate")[-1]["expression"] == "(() => 40 + 2)()"


def test_page_evaluate_function_side_effect_expression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """副作用脚本（滚动）在 arg=None 下也会被执行：下发表达式已经带调用。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.evaluate("() => { window.scrollBy(0, 500); }"))

    expression = session.params_for("Runtime.evaluate")[-1]["expression"]
    assert expression == "(() => { window.scrollBy(0, 500); })()"


def test_evaluate_raises_on_exception_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runtime.evaluate 返回 exceptionDetails 时抛 DriverError(evaluate)。"""
    session = FakeCdpSession(raise_exception_for=("throw new Error",))
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.evaluate("throw new Error('boom')"))
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    assert "boom" in str(excinfo.value)


def test_frames_keep_cross_origin_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13/B3：跨域帧保留占位（url 可读、索引与 DOM/Playwright 对齐），evaluate 降级。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(
                ("F-child", "https://example.com/child", "https://example.com"),
                ("F-cross", "https://evil.example/frame", "https://evil.example"),
            )
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)

    frames = page.frames()
    assert [frame.url for frame in frames] == [
        "https://example.com/",
        "https://example.com/child",
        "https://evil.example/frame",
    ]
    assert page.main_frame.url == "https://example.com/"
    assert page.main_frame is frames[0]
    assert frames[0].cross_origin is False
    assert frames[1].cross_origin is False
    assert frames[2].cross_origin is True
    # 跨域帧的 evaluate 抛 DriverError（§4.6 降级），不从列表删除
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(frames[2].evaluate("1 + 1"))
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    assert "跨域帧" in str(excinfo.value)
    # frames() 返回副本，业务层改列表不影响缓存
    frames.append(object())
    assert len(page.frames()) == 3


def test_frames_keep_srcdoc_and_about_blank_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T10/F3：about:srcdoc / about:blank（securityOrigin 为 '://' / 'null'）是
    继承主帧的同源帧，必须保留且能求值；真正的异源帧保留占位（T13/B3）。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(
                ("F-child", "https://example.com/child", "https://example.com"),
                ("F-srcdoc", "about:srcdoc", "://"),
                ("F-blank", "about:blank", "://"),
                ("F-null", "about:srcdoc", "null"),
                ("F-cross", "https://evil.example/frame", "https://evil.example"),
            )
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)

    urls = [frame.url for frame in page.frames()]
    assert urls == [
        "https://example.com/",
        "https://example.com/child",
        "about:srcdoc",
        "about:blank",
        "about:srcdoc",
        "https://evil.example/frame",
    ]
    srcdoc = next(frame for frame in page.frames() if frame.url == "about:srcdoc")
    asyncio.run(srcdoc.evaluate("1 + 1"))
    assert session.params_for("Runtime.evaluate")[-1]["contextId"] == (
        session.contexts["F-srcdoc"]
    )


def test_oopif_target_is_kept_as_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B1：跨站 OOPIF（独立 iframe target，不在 frame tree 里）保留为占位帧。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-srcdoc", "about:srcdoc", "://"),)
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "about:srcdoc",
    ]
    session.emit_target_created(
        session.tabs[0],
        "F-oopif",
        "http://localhost:9999/cross.html",
        MAIN_FRAME_ID,
    )
    asyncio.run(page.wait(1))

    frames = page.frames()
    assert [frame.url for frame in frames] == [
        "https://example.com/",
        "http://localhost:9999/cross.html",
        "about:srcdoc",
    ]
    oopif = frames[1]
    assert oopif.cross_origin is True
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(oopif.evaluate("1 + 1"))
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    # 同源帧不受 OOPIF 占位影响，仍可求值
    srcdoc = next(frame for frame in frames if frame.url == "about:srcdoc")
    asyncio.run(srcdoc.evaluate("1 + 1"))
    assert session.params_for("Runtime.evaluate")[-1]["contextId"] == (
        session.contexts["F-srcdoc"]
    )


def test_oopif_order_follows_frame_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B1：帧顺序按创建事件合并（跨站帧在后 → 同源 srcdoc 在前）。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-local", "about:srcdoc", "://"),)
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_frame_attached(tab, "F-local", MAIN_FRAME_ID)
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/cross.html", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))

    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "about:srcdoc",
        "http://localhost:9999/cross.html",
    ]


def test_oopif_before_local_frame_preserves_dom_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B1：跨站帧在前 → OOPIF 占位排在同源 srcdoc 之前（t12 场景 B）。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-local", "about:srcdoc", "://"),)
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/cross.html", MAIN_FRAME_ID
    )
    session.emit_frame_attached(tab, "F-local", MAIN_FRAME_ID)
    asyncio.run(page.wait(1))

    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "http://localhost:9999/cross.html",
        "about:srcdoc",
    ]


def test_oopif_url_update_and_destroy(monkeypatch: pytest.MonkeyPatch) -> None:
    """T15/B1：targetInfoChanged 更新 OOPIF url；targetDestroyed 移除占位。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(tab, "F-oopif", "", MAIN_FRAME_ID)
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == ["https://example.com/", ""]

    session.emit_target_info_changed(
        tab, "F-oopif", "http://localhost:9999/cross.html", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "http://localhost:9999/cross.html",
    ]

    session.emit_target_destroyed(tab, "F-oopif")
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]


def test_foreign_or_internal_iframe_targets_are_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B1：不属于本页面的 iframe target（浏览器 UI / 其它页面）不得进 frames()。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    # 父帧不在本页面帧集合里 → 其它页面的 target
    session.emit_target_created(
        tab, "F-foreign", "http://localhost:9999/other.html", "F-other-page"
    )
    # 浏览器 UI 的 chrome-untrusted 帧
    session.emit_target_created(
        tab,
        "F-ui",
        "chrome-untrusted://new-tab-page/one-google-bar",
        MAIN_FRAME_ID,
    )
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]

    # 已跟踪的 target 后续变成内部 URL 时也要移除
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/cross.html", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert len(page.frames()) == 2
    session.emit_target_info_changed(
        tab, "F-oopif", "chrome-untrusted://new-tab-page/x", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]


def test_frame_detached_swap_keeps_oopif_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T15/B1：跨站 iframe 迁移（frameDetached reason=swap）不能删除占位。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/cross.html", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    session.emit_frame_detached(tab, "F-oopif", "swap")
    asyncio.run(page.wait(1))

    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "http://localhost:9999/cross.html",
    ]


def _cross_page_tree() -> dict[str, Any]:
    """T17 真机场景的 fake 版：主帧 + 同源 srcdoc（OOPIF 由 target 注册表提供）。"""
    return make_frame_tree(children=(("F-local", "about:srcdoc", "://"),))


def test_main_frame_navigation_drops_ghost_oopif(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T17：JS location.href 导航后，旧 OOPIF 即使没有 targetDestroyed 也必须消失。"""
    session = FakeCdpSession(frame_tree=_cross_page_tree())
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "http://localhost:9999/child",
        "about:srcdoc",
    ]

    # 模拟 JS 导航：target 已不在 getTargets 但 targetDestroyed 没到（t16 现象）
    session.oopif_targets.pop("F-oopif")
    session.dom_iframes = []
    session.frame_tree = make_frame_tree()
    session.emit_frame_navigated(tab, url="https://example.com/plain")
    asyncio.run(page.wait(1))

    assert [frame.url for frame in page.frames()] == ["https://example.com/"]
    assert session.count("Target.getTargets") >= 1


def test_navigate_drops_ghost_oopif(monkeypatch: pytest.MonkeyPatch) -> None:
    """T17：page.navigate 到新页面后旧 OOPIF 占位被清空。"""
    session = FakeCdpSession(
        frame_tree=_cross_page_tree(),
        next_frame_trees=(make_frame_tree(),),
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert len(page.frames()) == 3

    session.oopif_targets.pop("F-oopif")
    asyncio.run(page.navigate("https://example.com/plain"))

    assert [frame.url for frame in page.frames()] == ["https://example.com/"]


def test_reload_keeps_oopif(monkeypatch: pytest.MonkeyPatch) -> None:
    """T17：reload 同页不能过度清理——主帧 navigated 后 OOPIF 仍在，索引不变。"""
    session = FakeCdpSession(frame_tree=_cross_page_tree())
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))

    # reload：主帧 navigated 触发清空，但当前文档的 target 仍在 getTargets 里
    session.emit_frame_navigated(tab, url="https://example.com/")
    asyncio.run(page.wait(1))

    urls = [frame.url for frame in page.frames()]
    assert urls == [
        "https://example.com/",
        "http://localhost:9999/child",
        "about:srcdoc",
    ]
    assert urls.index("about:srcdoc") == 2


def test_reverse_navigation_adds_oopif(monkeypatch: pytest.MonkeyPatch) -> None:
    """T17：/plain → /cross 反向导航后 OOPIF 正常出现（事件 + target 列表都能补）。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]

    session.frame_tree = _cross_page_tree()
    session.emit_target_created(
        tab, "F-oopif", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    session.emit_frame_navigated(tab, url="https://example.com/cross")
    asyncio.run(page.wait(1))

    urls = [frame.url for frame in page.frames()]
    assert urls == [
        "https://example.com/",
        "http://localhost:9999/child",
        "about:srcdoc",
    ]


def test_consecutive_cross_navigations_are_stable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T17：/cross → /plain → /cross 连续导航帧数与索引稳定，旧 OOPIF 不复活。"""
    session = FakeCdpSession(frame_tree=_cross_page_tree())
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.emit_target_created(
        tab, "F-oopif-1", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert len(page.frames()) == 3

    # → /plain
    session.oopif_targets.clear()
    session.dom_iframes = []
    session.frame_tree = make_frame_tree()
    session.emit_frame_navigated(tab, url="https://example.com/plain")
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]

    # → /cross（新 target id）
    session.dom_iframes = None
    session.frame_tree = _cross_page_tree()
    session.emit_target_created(
        tab, "F-oopif-2", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    session.emit_frame_navigated(tab, url="https://example.com/cross")
    asyncio.run(page.wait(1))
    urls = [frame.url for frame in page.frames()]
    assert urls == [
        "https://example.com/",
        "http://localhost:9999/child",
        "about:srcdoc",
    ]
    assert urls.index("about:srcdoc") == 2
    assert "F-oopif-1" not in page._frame_urls


def test_oopif_url_filled_from_dom_when_target_url_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T17：target url 暂时为空时用 DOM iframe src 兜底，frames() 不出现空串。"""
    session = FakeCdpSession(frame_tree=_cross_page_tree())
    _driver, _context, page = run_launch(monkeypatch, session)
    tab = session.tabs[0]
    session.dom_iframes = [
        {
            "index": 0,
            "src": "http://localhost:9999/child",
            "sameOrigin": False,
        }
    ]
    session.emit_target_created(tab, "F-oopif", "", MAIN_FRAME_ID)
    asyncio.run(page.wait(1))

    urls = [frame.url for frame in page.frames()]
    assert urls == [
        "https://example.com/",
        "http://localhost:9999/child",
        "about:srcdoc",
    ]
    assert "" not in urls


@pytest.mark.parametrize(
    "invoke",
    [
        lambda page: page.evaluate("1 + 1"),
        lambda page: page.screenshot(),
        lambda page: page.wait(1),
        lambda page: page.wait_for_load_state("load"),
        lambda page: page.wait_for_selector("body"),
        lambda page: page.mouse_move(1, 1),
        lambda page: page.mouse_click(1, 1),
        lambda page: page.touch_tap(1, 1),
        lambda page: page.press("Enter"),
        lambda page: page.type_text("a"),
        lambda page: page.wheel(0, 1),
    ],
    ids=[
        "evaluate",
        "screenshot",
        "wait",
        "wait_for_load_state",
        "wait_for_selector",
        "mouse_move",
        "mouse_click",
        "touch_tap",
        "press",
        "type_text",
        "wheel",
    ],
)
def test_async_primitives_refresh_dynamic_frames(
    monkeypatch: pytest.MonkeyPatch, invoke: Any
) -> None:
    """T13/B3：页面 load 后由页面自身 JS 动态插入的 iframe，原语返回后即可见。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    # 模拟「页面 load 之后」动态插入 iframe：帧树在两次调用之间变化
    session.frame_tree = make_frame_tree(
        children=(("F-dyn", "about:srcdoc", "://"),)
    )
    # T21 起帧缓存按需刷新：动态插入必须伴随 frameAttached 事件（真机由 Chrome 发出）
    session.emit_frame_attached(session.tabs[0], "F-dyn", MAIN_FRAME_ID)
    assert [frame.url for frame in page.frames()] == ["https://example.com/"]

    asyncio.run(invoke(page))

    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "about:srcdoc",
    ]


def test_repeated_evaluates_skip_frame_tree_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T21：帧没有变化时，100 次 evaluate 不发 Page.getFrameTree（按需刷新）。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    start = session.count("Page.getFrameTree")

    for _ in range(100):
        asyncio.run(page.evaluate("1 + 1"))

    assert session.count("Page.getFrameTree") - start == 0
    assert len(page.frames()) == 1


def test_local_empty_frame_yields_to_oopif_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T23：本地帧树里的空 url 占位必须让位给同 id OOPIF target（URL/cross 正确）。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(children=(("F-x", "", "://"),))
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    session.emit_target_created(
        session.tabs[0], "F-x", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))

    frames = page.frames()
    assert [frame.url for frame in frames] == [
        "https://example.com/",
        "http://localhost:9999/child",
    ]
    assert frames[1].cross_origin is True


def test_stale_empty_placeholder_self_heals_on_next_primitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T23：缓存里残留空 url + 同 id OOPIF target 时，下一次原语强制刷新自愈。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(children=(("F-x", "", "://"),))
    )
    _driver, _context, page = run_launch(monkeypatch, session)

    page._frames = [
        nodriver_backend.NodriverFrame(page, MAIN_FRAME_ID, "https://example.com/"),
        nodriver_backend.NodriverFrame(page, "F-x", ""),
    ]
    page._frame_urls = {MAIN_FRAME_ID: "https://example.com/", "F-x": ""}
    page._frames_dirty = False
    page._oopif_info = {
        "F-x": {"url": "http://localhost:9999/child", "parent": MAIN_FRAME_ID}
    }
    session.oopif_targets["F-x"] = session._target_info(
        "F-x", "http://localhost:9999/child", MAIN_FRAME_ID
    ).to_json()
    start = session.count("Page.getFrameTree")

    asyncio.run(page.wait(1))

    assert session.count("Page.getFrameTree") - start >= 1
    frames = page.frames()
    assert [frame.url for frame in frames] == [
        "https://example.com/",
        "http://localhost:9999/child",
    ]
    assert frames[1].cross_origin is True


def test_oopif_state_keeps_evaluate_frame_refresh_at_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T23 反向保护：OOPIF 元数据已对齐后，50 次 evaluate 仍不拉帧树。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    session.emit_target_created(
        session.tabs[0], "F-x", "http://localhost:9999/child", MAIN_FRAME_ID
    )
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "http://localhost:9999/child",
    ]

    start = session.count("Page.getFrameTree")
    for _ in range(50):
        asyncio.run(page.evaluate("1 + 1"))
    assert session.count("Page.getFrameTree") - start == 0
    assert page.frames()[1].cross_origin is True


def test_frame_event_triggers_single_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T21：帧事件置脏后，下一次原语刷新一次帧树并清脏。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    start = session.count("Page.getFrameTree")

    session.frame_tree = make_frame_tree(
        children=(("F-dyn", "about:srcdoc", "://"),)
    )
    session.emit_frame_attached(session.tabs[0], "F-dyn", MAIN_FRAME_ID)
    asyncio.run(page.wait(1))
    assert [frame.url for frame in page.frames()] == [
        "https://example.com/",
        "about:srcdoc",
    ]
    assert session.count("Page.getFrameTree") - start == 1

    # 脏标记已清：再调用原语不会再拉帧树
    consumed = session.count("Page.getFrameTree")
    asyncio.run(page.wait(1))
    assert session.count("Page.getFrameTree") == consumed


def test_initial_blank_tab_is_closed_after_first_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T21：创建业务页后关闭 Chrome 自带空白 newtab；会话恢复的真实页面不动。"""
    session = FakeCdpSession()
    blank = FakeTab(session, "chrome://newtab/")
    restored = FakeTab(session, "https://restored.example/")
    browser = FakeBrowser(session)
    browser.tabs = [blank, restored]
    session.tabs = [blank, restored]

    async def _start(_config: Any) -> FakeBrowser:
        return browser

    monkeypatch.setattr(nodriver_backend, "_start_browser", _start)
    monkeypatch.setattr(
        nodriver_backend, "_resolve_browser_executable", lambda: "/fake/Google Chrome"
    )

    async def _flow() -> Any:
        driver = await NodriverDriver.launch(options_with())
        context = await driver.new_context()
        page = await context.new_page()
        assert blank.closed is True
        assert restored.closed is False
        return page

    page = asyncio.run(_flow())
    assert page.url.startswith("about:blank") or page.url.startswith("https://")


def test_new_page_after_closing_last_page_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T25：about:blank 锚点保证业务页 close 后浏览器不退出，下一轮 new_page 可用。"""
    session = FakeCdpSession()
    _driver, context, page = run_launch(monkeypatch, session)
    anchor = getattr(context, "_anchor_tab", None)
    assert anchor is not None
    assert anchor.target.url == "about:blank"

    asyncio.run(page.close())
    next_page = asyncio.run(context.new_page())

    assert next_page is not None
    assert context._anchor_tab is anchor


def test_engine_scan_count_two_completes_both_visits() -> None:
    """T25 引擎层真机：TaskSpec/PlannedVisit scan_count=2 走 run_session 两轮都完成。"""
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from libs import browser_paths
    from libs.kunkun_engine.context import TaskContext
    from libs.kunkun_engine.hooks import TaskHooks
    from libs.kunkun_engine.session import run_session
    from libs.kunkun_engine.spec import PlannedDevice, PlannedVisit, TaskSpec
    from scripts.fingerprint_driver_compare import load_devices

    if browser_paths.resolve_chrome_path() is None:
        pytest.skip("需要真实 Chrome/Chromium 才能验证 scan_count=2 引擎路径")

    entry = load_devices(1)[0]
    device = dict(entry["device"])
    user_agent = str(device.get("userAgent") or "")
    hits: list[str] = []
    html = (
        "<!doctype html><html><head><title>t25-engine</title></head>"
        "<body style='background:#336699;color:#fff;height:600px'>engine</body></html>"
    )

    class _Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802 - http.server 约定
            hits.append(self.path)
            body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    url = "http://127.0.0.1:" + str(server.server_address[1]) + "/index.html"
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        spec = TaskSpec(
            target={"urls": [url]},
            scan_mode="wechat",
            visits={"task_count": 1, "scan_count": {"min": 2, "max": 2}},
            dwell={"min_seconds": 1, "max_seconds": 1},
            interval={"min_seconds": 0, "max_seconds": 0},
            device={"android_ratio": 1.0, "engine": "chromium", "random_device": False},
            browser={"headless": True, "tag": "t25"},
            output={"report": False, "screenshots": False},
            automation={
                "captcha": {"enabled": False},
                "simulate_click": {"enabled": False},
                "auto_reply": {"enabled": False},
            },
        )
        visit = PlannedVisit(
            visit_index=1,
            target_url=url,
            device=PlannedDevice(
                id="t25-dev",
                platform=str(device.get("platform") or ""),
                user_agent=user_agent,
                engine="chromium",
            ),
            scan_count=2,
            dwell_seconds=1,
            interval_seconds=0,
        )
        result = asyncio.run(
            run_session(
                spec,
                device,
                None,
                TaskContext(report_path=None, trace_dir=None),
                hooks=TaskHooks.empty(),
                visit=visit,
            )
        )
    finally:
        server.shutdown()

    assert result.ok is True
    assert result.error is None
    assert len([path for path in hits if path.startswith("/index")]) >= 2


def test_frame_evaluate_uses_matching_execution_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """指定 frame 的 evaluate 用该帧的 executionContextId（主帧与同源 iframe 各自绑定）。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-child", "https://example.com/child", "https://example.com"),)
        )
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    child = next(frame for frame in page.frames() if frame is not page.main_frame)

    asyncio.run(child.evaluate("1 + 1"))

    params = session.params_for("Runtime.evaluate")[-1]
    assert params["contextId"] == session.contexts["F-child"]
    assert params["contextId"] != session.contexts[MAIN_FRAME_ID]

    session.commands.clear()
    asyncio.run(page.evaluate("1 + 1"))
    assert session.params_for("Runtime.evaluate")[-1]["contextId"] == (
        session.contexts[MAIN_FRAME_ID]
    )


def test_navigation_rebinds_execution_contexts(monkeypatch: pytest.MonkeyPatch) -> None:
    """导航后旧 frame 对象重绑到新的 executionContextId，绝不复用旧 context。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    old_context_id = session.contexts[MAIN_FRAME_ID]
    old_main_frame = page.main_frame

    asyncio.run(page.navigate("https://example.com/next"))

    new_context_id = session.contexts[MAIN_FRAME_ID]
    assert new_context_id != old_context_id

    session.commands.clear()
    asyncio.run(old_main_frame.evaluate("1 + 1"))
    used_context_id = session.params_for("Runtime.evaluate")[-1]["contextId"]
    assert used_context_id == new_context_id
    assert used_context_id != old_context_id


def test_navigation_detaches_removed_child_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """导航后消失的 iframe：新帧集合不含旧 child，旧 frame 对象 evaluate 抛 DriverError。"""
    session = FakeCdpSession(
        frame_tree=make_frame_tree(
            children=(("F-child", "https://example.com/child", "https://example.com"),)
        ),
        next_frame_trees=(make_frame_tree(),),
    )
    _driver, _context, page = run_launch(monkeypatch, session)
    old_main_frame = page.main_frame
    old_child = next(frame for frame in page.frames() if frame is not page.main_frame)

    asyncio.run(page.navigate("https://example.com/next"))

    assert [frame.url for frame in page.frames()] == ["https://example.com/"]
    assert page.main_frame is not old_main_frame
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(old_child.evaluate("1 + 1"))
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    assert "帧已失效" in str(excinfo.value)


def test_evaluate_without_bound_context_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """帧没有可用 executionContext（跨域 / 已销毁）时按 evaluate 错误报出来。"""
    session = FakeCdpSession(emit_contexts=False)
    _driver, _context, page = run_launch(monkeypatch, session)
    monkeypatch.setattr(
        nodriver_backend, "_CONTEXT_BIND_TIMEOUT_S", 0.05
    )  # 缩短等待，避免真等 2s

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.evaluate("1 + 1"))
    assert excinfo.value.kind is DriverErrorKind.EVALUATE
    assert "执行上下文" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 8. 截图
# ---------------------------------------------------------------------------


def test_screenshot_returns_jpeg_bytes_and_writes_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """captureScreenshot 的 base64 解码成 bytes：JPEG 魔数 0xFFD8 且按 path 落盘。"""
    session = FakeCdpSession(screenshot_size=(800, 600))
    _driver, _context, page = run_launch(monkeypatch, session)
    target = tmp_path / "shots" / "captcha.jpg"

    data = asyncio.run(page.screenshot(path=str(target), type="jpeg", quality=70))

    assert isinstance(data, bytes)
    assert data[:2] == bytes([0xFF, 0xD8])
    assert target.read_bytes() == data
    params = session.params_for("Page.captureScreenshot")[-1]
    assert params["format"] == "jpeg"
    assert params["quality"] == 70
    assert params["captureBeyondViewport"] is False


def test_screenshot_decodes_known_base64_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fake 传输喂一段已知 base64：返回值必须与 base64 解码结果逐字节一致。"""
    known_bytes = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"kunkun-fake-jpeg"
    known_b64 = base64.b64encode(known_bytes).decode()
    session = FakeCdpSession(screenshot_b64=known_b64)
    _driver, _context, page = run_launch(monkeypatch, session)

    data = asyncio.run(page.screenshot(type="jpeg"))

    assert data == known_bytes
    assert data[:2] == bytes([0xFF, 0xD8])
    assert session.params_for("Page.captureScreenshot")[-1]["format"] == "jpeg"


def test_screenshot_png_ignores_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    """PNG 不传 quality（CDP 只支持 jpeg quality）；fullPage 映射 captureBeyondViewport。"""
    session = FakeCdpSession(screenshot_size=(393, 852))
    _driver, _context, page = run_launch(monkeypatch, session)

    data = asyncio.run(page.screenshot(type="png", quality=90, full_page=True))

    assert data[:4] == bytes([0x89]) + b"PNG"
    params = session.params_for("Page.captureScreenshot")[-1]
    assert params["format"] == "png"
    assert "quality" not in params
    assert params["captureBeyondViewport"] is True


def test_screenshot_scale_css_matches_css_viewport_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scale=css：高 DPR（393x852 @3x）下输出图片尺寸必须等于 CSS 视口 393x852。"""
    session = FakeCdpSession(
        screenshot_size=(393 * 3, 852 * 3), device_pixel_ratio=3.0
    )
    options = options_with(viewport=Viewport(393, 852, 3.0, True, True))
    _driver, _context, page = run_launch(monkeypatch, session, options=options)

    device_pixels = asyncio.run(page.screenshot(type="png"))
    css_pixels = asyncio.run(page.screenshot(type="png", scale="css"))

    assert image_size(device_pixels) == (1179, 2556)
    assert image_size(css_pixels) == (393, 852)


def test_screenshot_rejects_unknown_scale(monkeypatch: pytest.MonkeyPatch) -> None:
    """scale 只接受 device / css。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.screenshot(scale="viewport"))
    assert excinfo.value.kind is DriverErrorKind.SCREENSHOT


# ---------------------------------------------------------------------------
# 9. 鼠标 / 触摸 / 键盘
# ---------------------------------------------------------------------------


def test_mouse_touch_and_keyboard_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """mouse_move / mouse_click / touch_tap / press 下发预期的 Input.* 命令序列。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.mouse_move(30, 40, steps=3))
    moves = session.params_for("Input.dispatchMouseEvent")
    assert [item["type"] for item in moves] == ["mouseMoved", "mouseMoved", "mouseMoved"]
    assert (moves[-1]["x"], moves[-1]["y"]) == (30.0, 40.0)
    assert all("buttons" in item for item in moves)

    session.commands.clear()
    asyncio.run(page.mouse_click(100, 200))
    events = session.params_for("Input.dispatchMouseEvent")
    assert [item["type"] for item in events] == [
        "mouseMoved",
        "mousePressed",
        "mouseReleased",
    ]
    pressed = events[1]
    assert pressed["button"] == "left"
    assert pressed["buttons"] == 1
    assert pressed["clickCount"] == 1
    assert events[2]["buttons"] == 0

    session.commands.clear()
    asyncio.run(page.touch_tap(11, 22))
    touches = session.params_for("Input.dispatchTouchEvent")
    assert [item["type"] for item in touches] == ["touchStart", "touchEnd"]
    assert touches[0]["touchPoints"][0]["x"] == 11.0
    assert touches[0]["touchPoints"][0]["y"] == 22.0
    assert touches[1]["touchPoints"] == []

    session.commands.clear()
    asyncio.run(page.press("Enter"))
    keys = session.params_for("Input.dispatchKeyEvent")
    assert [item["type"] for item in keys] == ["keyDown", "keyUp"]
    assert keys[0]["key"] == "Enter"
    assert keys[0]["windowsVirtualKeyCode"] == 13
    assert keys[0]["text"] == chr(13)
    assert "text" not in keys[1]


def test_type_text_dispatches_keydown_char_keyup_per_character(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """逐字输入：每字符 keyDown(无 text) + char(带 text) + keyUp，不是 insertText。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.type_text("a中"))

    keys = session.params_for("Input.dispatchKeyEvent")
    assert [item["type"] for item in keys] == [
        "keyDown",
        "char",
        "keyUp",
        "keyDown",
        "char",
        "keyUp",
    ]
    # ASCII：keyDown 不携带 text（避免与 char 重复插入），char 才插入字符。
    assert "text" not in keys[0]
    assert keys[1]["text"] == "a"
    assert "text" not in keys[2]
    # 中文没有物理键码：char 事件带 text 插入，keyDown/keyUp 仍完整成对。
    assert keys[3]["key"] == "中"
    assert keys[4]["text"] == "中"
    assert "text" not in keys[5]
    # 全程不走 Input.insertText（那是无按键语义的纯插入）。
    assert session.params_for("Input.insertText") == []


def test_wheel_dispatches_mouse_wheel_event_at_last_mouse_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wheel 在最近一次鼠标位置下发 Input.dispatchMouseEvent(mouseWheel)。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.mouse_move(120, 240))
    session.commands.clear()
    asyncio.run(page.wheel(0, 1000))

    events = session.params_for("Input.dispatchMouseEvent")
    assert [item["type"] for item in events] == ["mouseWheel"]
    assert (events[0]["x"], events[0]["y"]) == (120.0, 240.0)
    assert events[0]["deltaX"] == 0.0
    assert events[0]["deltaY"] == 1000.0


def test_press_supports_modifier_combinations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13：press 支持 Meta+A / Control+Shift+Enter 组合键（CDP modifiers 位掩码）。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.press("Meta+A"))
    keys = session.params_for("Input.dispatchKeyEvent")
    assert [item["type"] for item in keys] == ["keyDown", "keyUp"]
    assert keys[0]["modifiers"] == 4  # Meta
    assert keys[0]["key"] == "A"
    assert "text" not in keys[0]  # 组合键不插入字符

    session.commands.clear()
    asyncio.run(page.press("Control+Shift+Enter"))
    keys = session.params_for("Input.dispatchKeyEvent")
    assert keys[0]["modifiers"] == 10  # Control=2 + Shift=8
    assert keys[0]["key"] == "Enter"


def test_press_rejects_unknown_multichar_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """未知多字符键按 unsupported 报错，不静默下发错误按键。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.press("F13"))
    assert excinfo.value.kind is DriverErrorKind.UNSUPPORTED


# ---------------------------------------------------------------------------
# 10. 等待元素 / pause / 关闭
# ---------------------------------------------------------------------------


def test_wait_for_selector_visible_checks_bounding_rect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """visible 先等元素出现（Tab.wait_for），再用 getBoundingClientRect 判定可见。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.wait_for_selector("#captcha", state="visible", timeout_ms=500))

    assert session.tabs[0].wait_for_calls[-1]["selector"] == "#captcha"
    expressions = [item["expression"] for item in session.params_for("Runtime.evaluate")]
    assert any("getBoundingClientRect" in expression for expression in expressions)


def test_wait_for_selector_timeout_raises_wait_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tab.wait_for 超时收敛成 DriverError(wait)。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    session.tabs[0].wait_for_timeout = True
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.wait_for_selector("#missing", timeout_ms=50))
    assert excinfo.value.kind is DriverErrorKind.WAIT
    assert "等待元素出现超时" in str(excinfo.value)


def test_wait_body_visible_uses_body_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    """wait_body_visible 等价于等 body 可见（取代 locator(body).wait_for）。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    asyncio.run(page.wait_body_visible(timeout_ms=300))
    assert session.tabs[0].wait_for_calls[-1]["selector"] == "body"


def test_pause_raises_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    """nodriver 不支持 page.pause：抛 DriverError(unsupported)，业务层捕获后降级 dwell。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.pause())
    assert excinfo.value.kind is DriverErrorKind.UNSUPPORTED
    assert "pause" in str(excinfo.value)


def test_add_init_script_skips_closed_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """页面关闭后 add_init_script 跳过它，新页面仍然拿到全部脚本。"""
    session = FakeCdpSession()
    _driver, context, page = run_launch(monkeypatch, session)
    asyncio.run(page.close())
    session.commands.clear()

    asyncio.run(context.add_init_script("window.__after_close = 1;"))
    assert session.params_for("Page.addScriptToEvaluateOnNewDocument") == []

    asyncio.run(context.new_page())
    added = session.params_for("Page.addScriptToEvaluateOnNewDocument")
    assert [item["source"] for item in added] == ["window.__after_close = 1;"]


def test_page_close_is_idempotent_and_blocks_further_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """close() 关闭 Tab；再次 close 幂等；之后的操作抛 DriverError(closed)。"""
    session = FakeCdpSession()
    _driver, _context, page = run_launch(monkeypatch, session)

    asyncio.run(page.close())
    asyncio.run(page.close())
    assert session.tabs[0].closed is True

    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.evaluate("1 + 1"))
    assert excinfo.value.kind is DriverErrorKind.CLOSED


# ---------------------------------------------------------------------------
# 11. 上下文：默认导航超时 / 复用
# ---------------------------------------------------------------------------


def test_context_navigation_timeout_applies_to_navigate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """set_default_navigation_timeout 会传给已创建的页面并作用于后续 navigate。"""
    session = FakeCdpSession(emit_navigate_lifecycle=False, ready_state="loading")
    _driver, context, page = run_launch(monkeypatch, session)

    context.set_default_navigation_timeout(50)
    started = time.monotonic()
    with pytest.raises(DriverError) as excinfo:
        asyncio.run(page.navigate("https://example.com/slow"))
    assert excinfo.value.kind is DriverErrorKind.NAVIGATE
    assert time.monotonic() - started < 5.0


def test_context_reuses_single_context_for_oauth_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OAuth 持久化上下文：new_context 复用同一上下文（user_data_dir 在启动时注入）。"""
    session = FakeCdpSession()
    driver, context, _page = run_launch(monkeypatch, session)
    same_context = asyncio.run(driver.new_context(options_with()))
    assert same_context is context


def test_new_page_keeps_one_reload_per_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """每新建一个页面只做一次注入后 reload（注入时序在每个页面独立成立）。"""
    session = FakeCdpSession()
    _driver, context, _page = run_launch(monkeypatch, session, init_scripts=("window.a = 1;",))
    asyncio.run(context.new_page())
    assert session.count("Page.reload") == 2
    assert session.count("Page.addScriptToEvaluateOnNewDocument") == 2
    add_indices = session.indices("Page.addScriptToEvaluateOnNewDocument")
    reload_indices = session.indices("Page.reload")
    assert add_indices[0] < reload_indices[0] < add_indices[1] < reload_indices[1]


def test_invalid_navigation_timeout_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """set_default_navigation_timeout 拒绝非正数。"""
    session = FakeCdpSession()
    _driver, context, _page = run_launch(monkeypatch, session)
    with pytest.raises(DriverError) as excinfo:
        context.set_default_navigation_timeout(0)
    assert excinfo.value.kind is DriverErrorKind.WAIT


# ---------------------------------------------------------------------------
# 12. 回滚边界（T13：http 代理 / Firefox 缺失 / close 抛错）
# ---------------------------------------------------------------------------


def test_open_session_http_proxy_falls_back_to_chromium(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回滚边界：http(s) 代理 + 未勾选外部浏览器时仍选 Chromium（不下沉到 Firefox）。"""
    monkeypatch.delenv(browser_driver.DRIVER_ENV_VAR, raising=False)
    session = FakeCdpSession()
    install_fake_transport(monkeypatch, session)
    driver = asyncio.run(
        browser_driver.open_session(
            LaunchOptions(engine="auto", proxy="http://1.2.3.4:8080", driver="nodriver"),
            firefox_available=True,
        )
    )
    assert driver._options.kernel == "chromium"
    assert driver._options.driver == "nodriver"
    asyncio.run(driver.close())


def test_open_session_without_firefox_uses_chromium_nodriver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回滚边界：Firefox 不可用时 auto 走 Chromium + nodriver。"""
    monkeypatch.delenv(browser_driver.DRIVER_ENV_VAR, raising=False)
    session = FakeCdpSession()
    install_fake_transport(monkeypatch, session)
    driver = asyncio.run(
        browser_driver.open_session(
            LaunchOptions(engine="auto", driver="nodriver"),
            firefox_available=False,
        )
    )
    assert (driver._options.kernel, driver._options.driver) == (
        "chromium",
        "nodriver",
    )
    asyncio.run(driver.close())


def test_close_survives_browser_stop_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """回滚边界：Browser.stop() 抛错不应让 driver.close() 失败。"""
    session = FakeCdpSession()
    driver, _context, _page = run_launch(monkeypatch, session)

    def _boom() -> None:
        raise RuntimeError("stop failed")

    driver._browser.stop = _boom
    asyncio.run(driver.close())
    assert driver._closed is True
