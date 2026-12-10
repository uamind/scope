"""KunScan._runAutomationRuleRouting 的单元测试。

覆盖白屏完成后的外部规则识别 + 处理器分发阶段的路由决策。

异步测试遵循本仓库既有约定：同步测试函数内用 asyncio.run(...) 驱动协程
（项目未引入 pytest-asyncio）。

通过 KunScan 模块对象 monkeypatch 模块级名称 load_rules /
collect_page_signature / match_automation_rule / dispatch_automation_handler，
并在 finally 中恢复，避免污染其它测试。被测实例用 __new__ 绕过 __init__，
因为 _runAutomationRuleRouting 不读取任何实例属性。
"""

import asyncio
import threading

import libs.KunScan as ks
from libs.automation_models import (
    AutomationHandlerResult,
    AutomationRule,
    PageSignature,
)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


class _FakePage:
    """最小假 Playwright Page；多数测试会 monkeypatch collect_page_signature，
    因此本对象只需提供 .url 占位即可。"""

    def __init__(self, url="https://shop.example.com/p"):
        self.url = url


def _make_instance():
    """不触发 __init__，构造一个仅用于方法分发的轻量实例。"""
    return ks.Ui_Widget.__new__(ks.Ui_Widget)


def _run_routing(instance, page=None, captcha_config=None, cancel_event=None):
    page = page if page is not None else _FakePage()
    return asyncio.run(
        instance._runAutomationRuleRouting(page, captcha_config, cancel_event)
    )


class _Patcher:
    """上下文管理器：在 KunScan 模块对象上临时替换路由依赖名称并恢复。"""

    _NAMES = (
        "load_rules",
        "collect_page_signature",
        "match_automation_rule",
        "dispatch_automation_handler",
    )

    def __init__(self, **overrides):
        self._overrides = overrides
        self._originals = {}

    def __enter__(self):
        for name in self._NAMES:
            self._originals[name] = getattr(ks, name)
        for name, value in self._overrides.items():
            setattr(ks, name, value)
        return self

    def __exit__(self, *_exc):
        for name, value in self._originals.items():
            setattr(ks, name, value)
        return False


def _sig(hostname="shop.example.com", matched_selectors=None):
    return PageSignature(
        hostname=hostname,
        matched_selectors=matched_selectors or ["#login"],
    )


def _rule():
    return AutomationRule(
        name="r",
        domain_patterns=["shop"],
        module="handlers.ecommerce_handler",
        function="process",
    )


def _async_return(value):
    async def _fn(*_args, **_kwargs):
        return value

    return _fn


# --------------------------------------------------------------------------- #
# 1. 无规则 -> 继续 AI 回退
# --------------------------------------------------------------------------- #


def test_no_rules_returns_false():
    called = {"collect": False, "match": False}

    async def _collect(*_a, **_k):
        called["collect"] = True
        return _sig()

    def _match(*_a, **_k):
        called["match"] = True
        return _rule()

    with _Patcher(
        load_rules=lambda *a, **k: [],
        collect_page_signature=_collect,
        match_automation_rule=_match,
    ):
        result = _run_routing(_make_instance())

    assert result is False
    assert called["collect"] is False
    assert called["match"] is False


# --------------------------------------------------------------------------- #
# 2. 有规则但未命中 -> 继续 AI 回退
# --------------------------------------------------------------------------- #


def test_no_match_returns_false():
    with _Patcher(
        load_rules=lambda *a, **k: [_rule()],
        collect_page_signature=_async_return(_sig()),
        match_automation_rule=lambda *a, **k: None,
    ):
        result = _run_routing(_make_instance())

    assert result is False


# --------------------------------------------------------------------------- #
# 3. 命中 + dispatch.ok -> 跳过 AI（返回 True）
# --------------------------------------------------------------------------- #


def test_match_handled_ok_returns_true():
    with _Patcher(
        load_rules=lambda *a, **k: [_rule()],
        collect_page_signature=_async_return(_sig()),
        match_automation_rule=lambda *a, **k: _rule(),
        dispatch_automation_handler=_async_return(AutomationHandlerResult.ok("done")),
    ):
        result = _run_routing(_make_instance())

    assert result is True


# --------------------------------------------------------------------------- #
# 4. 命中 + dispatch.fallback -> 继续 AI（返回 False）
# --------------------------------------------------------------------------- #


def test_match_fallback_returns_false():
    with _Patcher(
        load_rules=lambda *a, **k: [_rule()],
        collect_page_signature=_async_return(_sig()),
        match_automation_rule=lambda *a, **k: _rule(),
        dispatch_automation_handler=_async_return(
            AutomationHandlerResult.fallback(error="x", detail="need ai")
        ),
    ):
        result = _run_routing(_make_instance())

    assert result is False


# --------------------------------------------------------------------------- #
# 5. 命中 + dispatch.failed -> 终止且不回退 AI（返回 True）
# --------------------------------------------------------------------------- #


def test_match_failed_terminal_returns_true():
    with _Patcher(
        load_rules=lambda *a, **k: [_rule()],
        collect_page_signature=_async_return(_sig()),
        match_automation_rule=lambda *a, **k: _rule(),
        dispatch_automation_handler=_async_return(
            AutomationHandlerResult.failed("sms_not_configured")
        ),
    ):
        result = _run_routing(_make_instance())

    assert result is True


# --------------------------------------------------------------------------- #
# 6. 入口处 cancel_event 已置位 -> 直接返回 False，不调用 load_rules
# --------------------------------------------------------------------------- #


def test_cancel_event_set_returns_false_without_loading():
    called = {"load": False}

    def _load(*_a, **_k):
        called["load"] = True
        return [_rule()]

    cancel_event = threading.Event()
    cancel_event.set()

    with _Patcher(load_rules=_load):
        result = _run_routing(_make_instance(), cancel_event=cancel_event)

    assert result is False
    assert called["load"] is False


# --------------------------------------------------------------------------- #
# 7. load_rules 抛异常 -> 被捕获，返回 False（不传播）
# --------------------------------------------------------------------------- #


def test_load_rules_raises_is_caught():
    def _boom(*_a, **_k):
        raise RuntimeError("boom load_rules")

    with _Patcher(load_rules=_boom):
        result = _run_routing(_make_instance())

    assert result is False


# --------------------------------------------------------------------------- #
# 8. dispatch_automation_handler 抛异常 -> 被捕获，返回 False
# --------------------------------------------------------------------------- #


def test_dispatch_raises_is_caught():
    async def _boom(*_a, **_k):
        raise RuntimeError("boom dispatch")

    with _Patcher(
        load_rules=lambda *a, **k: [_rule()],
        collect_page_signature=_async_return(_sig()),
        match_automation_rule=lambda *a, **k: _rule(),
        dispatch_automation_handler=_boom,
    ):
        result = _run_routing(_make_instance())

    assert result is False
