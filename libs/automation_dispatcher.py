"""自动化规则分发器（v1 Python handler + Action Rules v2 声明式引擎）。

两种规则共用同一条分发入口 dispatch_automation_rule：

- rule.actions 非空 -> v2 声明式引擎（libs.action_rule_engine.run_action_rule），
  handler 不执行（计划书 6.3：避免双重副作用，trace 由引擎记录）；
- 否则 module + function 非空 -> 原有 Python handler 动态导入链路
  （dispatch_automation_handler，行为与改造前完全一致）；
- 两者都空 -> AutomationHandlerResult.fallback("no_handler")。

核心契约：两个分发函数都绝不抛异常。规则缺失、模块导入失败、处理器函数缺失、
处理器非协程、处理器自身抛异常、引擎异常或返回非法类型——所有异常情况都会被
捕获、记录日志，并以 AutomationHandlerResult.fallback(...) 优雅降级，让调用方
继续走传统 AI 验证码/点击流程，绝不阻断核心访问流程。

兼容性：dispatch_automation_handler 原函数保留，调用方（含 KunScan 的
monkeypatch 注入点）可以继续直接调用或注入；dispatch_automation_rule 额外接受
handler_dispatcher 注入，供路由层把「handler 分支」换成被 monkeypatch 的实现。
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from libs.automation_models import AutomationHandlerContext, AutomationHandlerResult
from libs.logtools import RUNNING_PATH, logger

__all__ = [
    "HandlerDispatcher",
    "dispatch_automation_handler",
    "dispatch_automation_rule",
]

# 分发器签名：接收上下文、返回结果（协程函数）。
HandlerDispatcher = Callable[[AutomationHandlerContext], Awaitable[AutomationHandlerResult]]

# 热更新 handler.py 所在目录（PyInstaller 发行包外置目录）
_HANDLERS_DIR = Path(RUNNING_PATH) / "handlers"


def _load_external_handler(module_name: str):
    """尝试从 RUNNING_PATH/handlers/{module_name}.py 加载外置热更新模块。

    返回模块对象；文件不存在返回 None。
    """
    handler_path = _HANDLERS_DIR / f"{module_name}.py"
    if not handler_path.exists():
        return None
    cache_key = f"_kunkun_handlers_{module_name}"
    if cache_key in sys.modules:
        return sys.modules[cache_key]
    try:
        spec = importlib.util.spec_from_file_location(cache_key, handler_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[cache_key] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod
    except Exception as exc:  # noqa: BLE001
        logger.warning("热更新模块加载失败 path={} error={}", handler_path, exc)
        return None


async def dispatch_automation_handler(
    context: AutomationHandlerContext,
) -> AutomationHandlerResult:
    """根据 context.rule 动态分发到对应站点处理器并返回结果。

    任何失败都记录日志并返回 AutomationHandlerResult.fallback(...)，绝不抛异常。
    """
    rule = context.rule

    if rule is None:
        logger.warning("分发器收到空规则（context.rule is None），回退 AI 流程。")
        return AutomationHandlerResult.fallback(
            error="no_rule", detail="未提供自动化规则。"
        )

    # module / function 字段类型契约为 str，但 AutomationRule 可被直接构造而不经
    # from_dict 的强转，这里再做一次防御性 str() 以坚守“绝不抛异常”的契约。
    module_name = str(rule.module or "").strip()
    if not module_name:
        logger.warning(f"规则 {rule.name!r} 未配置 module，回退 AI 流程。")
        return AutomationHandlerResult.fallback(
            error="no_handler_module", detail=f"规则 {rule.name!r} 未配置处理器模块。"
        )

    function_name = str(rule.function or "").strip()
    if not function_name:
        logger.warning(f"规则 {rule.name!r} 未配置 function，回退 AI 流程。")
        return AutomationHandlerResult.fallback(
            error="no_handler_function",
            detail=f"规则 {rule.name!r} 未配置处理器函数。",
        )

    # 动态导入模块：优先从外置热更新目录加载，再回落内置包
    # module_name 可为 "handler"（外置单文件）或 "handlers.ecommerce_handler"（内置包）
    # 外置加载：取最后一段作为文件名，例如 "handlers.ecommerce_handler" -> "ecommerce_handler"
    bare_name = module_name.rsplit(".", 1)[-1]
    module = _load_external_handler(bare_name)
    if module is None:
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - 导入失败统一降级 AI 回退
            logger.warning(
                f"规则 {rule.name!r} 导入处理器模块 {module_name!r} 失败，回退 AI 流程：{exc}"
            )
            return AutomationHandlerResult.fallback(
                error="module_import_failed",
                detail=f"导入模块 {module_name!r} 失败：{exc}",
            )

    # 解析处理器函数
    func = getattr(module, function_name, None)
    if func is None or not callable(func):
        logger.warning(
            f"规则 {rule.name!r} 在模块 {module_name!r} 中找不到可调用的 "
            f"{function_name!r}，回退 AI 流程。"
        )
        return AutomationHandlerResult.fallback(
            error="handler_function_missing",
            detail=f"模块 {module_name!r} 缺少处理器函数 {function_name!r}。",
        )

    # 必须是异步可调用
    if not inspect.iscoroutinefunction(func):
        logger.warning(
            f"规则 {rule.name!r} 的处理器 {module_name}.{function_name} "
            f"不是异步函数，回退 AI 流程。"
        )
        return AutomationHandlerResult.fallback(
            error="handler_not_async",
            detail=f"处理器 {module_name}.{function_name} 不是 async 函数。",
        )

    # 调用处理器
    try:
        result = await func(context)
    except Exception as exc:  # noqa: BLE001 - 处理器异常不得外泄，统一降级 AI 回退
        logger.exception(
            f"规则 {rule.name!r} 的处理器 {module_name}.{function_name} "
            f"执行抛出异常，回退 AI 流程：{exc}"
        )
        return AutomationHandlerResult.fallback(error="handler_raised", detail=str(exc))

    # 校验返回类型
    if not isinstance(result, AutomationHandlerResult):
        logger.warning(
            f"规则 {rule.name!r} 的处理器 {module_name}.{function_name} "
            f"返回了非 AutomationHandlerResult 类型 {type(result).__name__}，回退 AI 流程。"
        )
        return AutomationHandlerResult.fallback(
            error="handler_bad_return",
            detail=(
                f"处理器返回类型为 {type(result).__name__}，"
                f"应为 AutomationHandlerResult。"
            ),
        )

    logger.info(
        f"规则 {rule.name!r} 由处理器 {module_name}.{function_name} 处理完成"
        f"（handled={result.handled}, need_ai_fallback={result.need_ai_fallback}）。"
    )
    return result


def _has_actions(rule) -> bool:
    """规则是否声明了 v2 动作序列（容忍直接构造的旧对象）。"""
    try:
        return bool(rule.has_actions)
    except Exception:  # noqa: BLE001 - 防御：属性缺失按无 actions 处理
        return bool(getattr(rule, "actions", None) or [])


def _has_handler(rule) -> bool:
    """规则是否配置了 module + function（与 dispatch_automation_handler 同口径）。"""
    try:
        return bool(rule.has_handler)
    except Exception:  # noqa: BLE001 - 防御
        module = str(getattr(rule, "module", "") or "").strip()
        function = str(getattr(rule, "function", "") or "").strip()
        return bool(module and function)


def _engine_entry() -> HandlerDispatcher:
    """延迟导入 v2 引擎入口。

    libs.action_rule_engine 反向依赖本模块的 dispatch_automation_handler
    （handler 动作逃生舱），模块级导入会形成循环，因此放到调用时解析；
    这样测试也可以 patch libs.action_rule_engine.run_action_rule 生效。
    """
    from libs.action_rule_engine import run_action_rule

    return run_action_rule


async def dispatch_automation_rule(
    context: AutomationHandlerContext,
    *,
    handler_dispatcher: HandlerDispatcher | None = None,
) -> AutomationHandlerResult:
    """按规则类型分发：actions 优先引擎，其次 handler，双空回退。

    - handler_dispatcher：handler 分支的可注入实现（默认 dispatch_automation_handler）。
      路由层用它保留 KunScan 既有的 monkeypatch 语义。
    - actions 与 module/function 同时存在时引擎优先，handler 不执行（计划书 6.3）。
    - 任何异常都被捕获并降级为 fallback，绝不向外抛。
    """
    rule = context.rule
    if rule is None:
        logger.warning("规则分发器收到空规则（context.rule is None），回退 AI 流程。")
        return AutomationHandlerResult.fallback(
            error="no_rule", detail="未提供自动化规则。"
        )

    if _has_actions(rule):
        if _has_handler(rule):
            logger.info(
                f"规则 {rule.name!r} 同时配置 actions 与 handler，"
                f"按 actions 执行，handler 跳过。"
            )
        try:
            return await _engine_entry()(context)
        except Exception as exc:  # noqa: BLE001 - 引擎异常不得外泄
            logger.exception(
                f"规则 {rule.name!r} 的声明式引擎抛出异常，回退 AI 流程：{exc}"
            )
            return AutomationHandlerResult.fallback(
                error="engine_raised", detail=str(exc)
            )

    if _has_handler(rule):
        dispatcher = handler_dispatcher
        if dispatcher is None or not callable(dispatcher):
            dispatcher = dispatch_automation_handler
        try:
            return await dispatcher(context)
        except Exception as exc:  # noqa: BLE001 - 注入的 handler 分发器异常不得外泄
            logger.exception(
                f"规则 {rule.name!r} 的 handler 分发器抛出异常，回退 AI 流程：{exc}"
            )
            return AutomationHandlerResult.fallback(
                error="handler_raised", detail=str(exc)
            )

    logger.warning(
        f"规则 {rule.name!r} 既无 actions 也无 module/function，回退 AI 流程。"
    )
    return AutomationHandlerResult.fallback(
        error="no_handler",
        detail=f"规则 {rule.name!r} 既无 actions 也无 handler。",
    )
