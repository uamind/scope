import asyncio
import importlib.util
import pathlib
import sys
import time
import types

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "libs" / "openWrtSetting.py"


def _load_openwrt_setting():
    fake_requests = types.ModuleType("requests")
    fake_requests.get = lambda *args, **kwargs: None
    fake_chardet = types.ModuleType("chardet")
    fake_chardet.detect = lambda *_args, **_kwargs: {"encoding": "utf-8"}
    sys.modules.setdefault("requests", fake_requests)
    sys.modules.setdefault("chardet", fake_chardet)

    spec = importlib.util.spec_from_file_location("openWrtSetting", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


openWrtSetting = _load_openwrt_setting()


@pytest.fixture(autouse=True)
def restore_global_time_sleep():
    """openWrtSetting.time 就是全局 time 模块：helpers 会把 time.sleep 换成 no-op。

    不恢复会污染同一进程的后续用例（例如 API 轮询变成忙等、瞬间耗尽限流令牌，
    t33 合并门禁的 4 条失败就是这么来的）；这里按用例恢复原实现。
    """
    original = time.sleep
    yield
    time.sleep = original


class DummyLocator:
    def __init__(self, name, calls):
        self.name = name
        self.calls = calls

    async def click(self):
        self.calls.append(("click", self.name))

    async def fill(self, value):
        self.calls.append(("fill", self.name, value))

    async def press(self, key):
        self.calls.append(("press", self.name, key))

    async def uncheck(self):
        self.calls.append(("uncheck", self.name))

    async def check(self):
        self.calls.append(("check", self.name))

    @property
    def first(self):
        return self


class DummyRow:
    def __init__(self, name, calls):
        self.name = name
        self.calls = calls

    def get_by_label(self, label):
        self.calls.append(("get_by_label", self.name, label))
        return DummyLocator(f"row:{self.name}:{label}", self.calls)


class DummyPage:
    def __init__(self, calls):
        self.calls = calls

    async def goto(self, url):
        self.calls.append(("goto", url))

    def locator(self, selector):
        self.calls.append(("locator", selector))
        return DummyLocator(selector, self.calls)

    def get_by_role(self, role, name=None, exact=False):
        self.calls.append(("get_by_role", role, name, exact))
        if role == "row":
            return DummyRow(name, self.calls)
        return DummyLocator(f"{role}:{name}", self.calls)

    async def close(self):
        self.calls.append(("page.close",))


class DummyContext:
    def __init__(self, calls):
        self.calls = calls

    async def new_page(self):
        self.calls.append(("new_page",))
        return DummyPage(self.calls)

    async def close(self):
        self.calls.append(("context.close",))


class DummyBrowser:
    def __init__(self, calls):
        self.calls = calls

    async def new_context(self):
        self.calls.append(("new_context",))
        return DummyContext(self.calls)

    async def close(self):
        self.calls.append(("browser.close",))


class DummyChromium:
    def __init__(self, calls):
        self.calls = calls

    async def launch(self, **kwargs):
        self.calls.append(("launch", kwargs))
        return DummyBrowser(self.calls)


class DummyPlaywright:
    def __init__(self, calls):
        self.chromium = DummyChromium(calls)


async def _run_change_settings():
    calls = []
    dummy = DummyPlaywright(calls)
    openWrtSetting.getProxyIP = lambda url: ("1.2.3.4", "1234")
    openWrtSetting.time.sleep = lambda *_args, **_kwargs: None

    result = await openWrtSetting.changeSettingsAsync(
        "/fake/chrome",
        "http://proxy-source",
        "remark",
        "42",
        dummy,
        "192.168.1.1",
    )

    return calls, result


async def _run_un_settings():
    calls = []
    dummy = DummyPlaywright(calls)
    openWrtSetting.time.sleep = lambda *_args, **_kwargs: None

    result = await openWrtSetting.unSettingsAsync(
        "/fake/chrome",
        "remark",
        dummy,
        "192.168.1.1",
    )

    return calls, result


def test_change_settings_async_uses_awaitable_playwright_calls():
    calls, result = asyncio.run(_run_change_settings())

    assert result == ("192.168.1.1", "1234")
    assert calls[0][0] == "launch"
    assert any(item[0] == "goto" for item in calls)
    assert ("browser.close",) in calls


def test_un_settings_async_uses_awaitable_playwright_calls():
    calls, result = asyncio.run(_run_un_settings())

    assert result is None
    assert calls[0][0] == "launch"
    assert any(item[0] == "goto" for item in calls)
    assert ("browser.close",) in calls
