"""automation_dispatcher 的单元测试。

覆盖动态处理器分发器 dispatch_automation_handler 的全部分支，以及对真实占位
处理器（handlers.captcha_handler / handlers.ecommerce_handler）的导入与回退行为。

异步测试遵循本仓库既有约定：同步测试函数内用 asyncio.run(...) 驱动协程
（项目未引入 pytest-asyncio）。
"""

import asyncio
import types

from libs.automation_dispatcher import dispatch_automation_handler
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    AutomationRule,
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _make_fake_module(name: str, **attrs) -> types.ModuleType:
    """构建一个内存假模块并注入属性，供 monkeypatch import_module 返回。"""
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def _context(module: str = "handlers.fake", function: str = "process"):
    rule = AutomationRule(name="test_rule", module=module, function=function)
    return AutomationHandlerContext(rule=rule)


# --------------------------------------------------------------------------- #
# success path
# --------------------------------------------------------------------------- #


def test_dispatch_success_returns_handler_result():
    async def process(context):
        return AutomationHandlerResult.ok("done")

    fake = _make_fake_module("handlers.fake", process=process)

    def fake_import(name):
        assert name == "handlers.fake"
        return fake

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = fake_import
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is True
    assert result.need_ai_fallback is False
    assert result.detail == "done"
    assert result.error is None


# --------------------------------------------------------------------------- #
# module not found
# --------------------------------------------------------------------------- #


def test_dispatch_module_not_found_falls_back():
    ctx = _context(module="handlers.does_not_exist", function="process")
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "module_import_failed"


# --------------------------------------------------------------------------- #
# function missing
# --------------------------------------------------------------------------- #


def test_dispatch_function_missing_falls_back():
    fake = _make_fake_module("handlers.fake")  # 无 process

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = lambda _name: fake
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "handler_function_missing"


# --------------------------------------------------------------------------- #
# handler not async
# --------------------------------------------------------------------------- #


def test_dispatch_handler_not_async_falls_back():
    def process(context):  # 同步函数，非协程
        return AutomationHandlerResult.ok("nope")

    fake = _make_fake_module("handlers.fake", process=process)

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = lambda _name: fake
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "handler_not_async"


# --------------------------------------------------------------------------- #
# handler raises
# --------------------------------------------------------------------------- #


def test_dispatch_handler_raises_is_caught():
    async def process(context):
        raise RuntimeError("boom inside handler")

    fake = _make_fake_module("handlers.fake", process=process)

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = lambda _name: fake
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "handler_raised"
    assert "boom inside handler" in result.detail


# --------------------------------------------------------------------------- #
# handler bad return
# --------------------------------------------------------------------------- #


def test_dispatch_handler_bad_return_falls_back():
    async def process(context):
        return {"not": "a result"}

    fake = _make_fake_module("handlers.fake", process=process)

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = lambda _name: fake
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "handler_bad_return"


def test_dispatch_handler_returns_none_falls_back():
    async def process(context):
        return None

    fake = _make_fake_module("handlers.fake", process=process)

    import libs.automation_dispatcher as dispatcher_mod

    original = dispatcher_mod.importlib.import_module
    dispatcher_mod.importlib.import_module = lambda _name: fake
    try:
        result = asyncio.run(dispatch_automation_handler(_context()))
    finally:
        dispatcher_mod.importlib.import_module = original

    assert result.handled is False
    assert result.error == "handler_bad_return"


# --------------------------------------------------------------------------- #
# no rule / empty module / empty function
# --------------------------------------------------------------------------- #


def test_dispatch_no_rule_falls_back():
    ctx = AutomationHandlerContext(rule=None)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "no_rule"


def test_dispatch_empty_module_falls_back():
    rule = AutomationRule(name="r", module="", function="process")
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "no_handler_module"


def test_dispatch_blank_module_falls_back():
    rule = AutomationRule(name="r", module="   ", function="process")
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.error == "no_handler_module"


def test_dispatch_empty_function_falls_back():
    rule = AutomationRule(name="r", module="handlers.fake", function="")
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "no_handler_function"


def test_dispatch_blank_function_falls_back():
    rule = AutomationRule(name="r", module="handlers.fake", function="   ")
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.error == "no_handler_function"


def test_dispatch_non_str_module_does_not_raise():
    """绕过 from_dict 直接构造的规则，module 为非字符串时仍须优雅降级不抛异常。"""
    rule = AutomationRule(name="r", module=123, function="process")  # type: ignore[arg-type]
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    # 123 -> "123" 非空，会尝试导入不存在的模块名，最终落到 module_import_failed
    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "module_import_failed"


def test_dispatch_non_str_function_does_not_raise():
    """function 为非字符串时同样不得抛异常。"""
    rule = AutomationRule(name="r", module="handlers.fake", function=123)  # type: ignore[arg-type]
    ctx = AutomationHandlerContext(rule=rule)
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert result.handled is False
    assert result.need_ai_fallback is True
    # "123" 非空 -> 进入导入流程，handlers.fake 不存在 -> module_import_failed
    assert result.error == "module_import_failed"


# --------------------------------------------------------------------------- #
# real demo handlers
# --------------------------------------------------------------------------- #


def test_real_captcha_handler_is_async_and_falls_back():
    from handlers.handler import captcha_process

    ctx = AutomationHandlerContext(rule=AutomationRule(name="x"))
    result = asyncio.run(captcha_process(ctx))

    assert isinstance(result, AutomationHandlerResult)
    assert result.need_ai_fallback is True
    assert result.handled is False


def test_real_ecommerce_handler_is_async_and_falls_back():
    from handlers.handler import ecommerce_process

    ctx = AutomationHandlerContext(rule=AutomationRule(name="x"))
    result = asyncio.run(ecommerce_process(ctx))

    assert isinstance(result, AutomationHandlerResult)
    assert result.need_ai_fallback is True
    assert result.handled is False


def test_dispatch_through_real_ecommerce_handler():
    """端到端：通过真实模块路径走分发器，应得到占位回退结果。"""
    ctx = _context(module="handlers.handler", function="ecommerce_process")
    result = asyncio.run(dispatch_automation_handler(ctx))

    assert isinstance(result, AutomationHandlerResult)
    assert result.handled is False
    assert result.need_ai_fallback is True
