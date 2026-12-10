#!/usr/bin/env python3
"""SCOPE 统一启动入口：GUI（默认）、OAuth 登录（--oauth-launch）、API 服务（--api-serve）
与浏览器供给 CLI（--browser-status / --browser-setup / --browser-verify / --browser-forget）。

CLI 分派只有一份实现（dispatch_cli）：源码入口 main.py 与打包入口 mainbo.py 共用它，
避免出现"源码能起 API、发行版只能起 GUI"的分叉（T15）。两个入口只在默认行为上不同：
main.py 默认 KunScan.main(1)，mainbo.py（PyInstaller 入口）默认 KunScan.main(2)。

浏览器四条命令的实现全部在 libs/browser_provision/cli.py（计划书 §6.4）；本文件只按
开关分派，并在命中前不加载 Qt / ASGI 栈。
"""

from __future__ import annotations

import os
import sys

#: 浏览器 CLI 开关（与 libs/browser_provision/cli.py 的常量同字面量）。
#: 必须用字面量而不是 import：下面的判定要在 import libs.logtools **之前**执行，
#: 决定 loguru 是否使用 enqueue sink（t29：frozen CLI 打印完不退出，卡在
#: Py_FinalizeEx → waitpid 一个没被 freeze_support() 接管的 resource_tracker）。
def _ensure_console_encoding() -> None:
    """Windows 控制台默认 cp1252/cp936：打印中文/制表符会 UnicodeEncodeError 直接起不来。

    打包产物实测（desktop-release 的 Windows 冒烟）：`--api-serve` 打完启动横幅就
    `'charmap' codec can't encode characters in position 7-8`，进程 exit 1、端口根本没监听。
    这跟 CI 无关——任何非 UTF-8 代码页的 Windows 控制台都会这样。

    只把不可编码字符换成 `?`（errors="replace"），**不改编码、不改语义**；
    reconfigure 不可用（重定向/测试替身）就跳过。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        for kwargs in ({"errors": "replace"}, {"encoding": "utf-8", "errors": "replace"}):
            try:
                reconfigure(**kwargs)
                break
            except (OSError, ValueError, AttributeError):
                continue


# 必须在 libs.logtools 配置 loguru sink 之前跑：sink 会握住 sys.stderr 对象，
# 先 reconfigure 才能保证之后所有日志写入都不再抛 UnicodeEncodeError。
_ensure_console_encoding()

_BROWSER_CLI_FLAGS: tuple[str, ...] = (
    "--browser-status",
    "--browser-setup",
    "--browser-verify",
    "--browser-forget",
)
#: 与 libs/logtools.LOG_SYNC_ENV 同名（此处不能 import 它，原因同上）。
SYNC_LOG_ENV: str = "SCOPE_LOG_SYNC"


def _browser_cli_requested(argv: Sequence[str] | None = None) -> bool:
    """命令行（默认 sys.argv[1:]）里是否带 browser CLI 开关。"""
    args = list(sys.argv[1:] if argv is None else argv)
    return any(flag in args for flag in _BROWSER_CLI_FLAGS)


def _enable_sync_logging_for_cli() -> None:
    """CLI 场景切 loguru 同步 sink：不创建 multiprocessing.Queue / resource tracker。

    只允许**真实入口的 import 期**调用（见 _should_auto_sync_logging）；幂等。
    """
    os.environ.setdefault(SYNC_LOG_ENV, "1")


def _should_auto_sync_logging() -> bool:
    """import 期自动切同步日志只在真实入口生效（t33）。

    - 源码入口 `python main.py`：本模块 `__name__ == "__main__"`；
    - 打包入口：bootloader 先把 `sys.frozen` 置 True，mainbo 再 import 本模块；
    - 被测试 / 其它模块 import 时两者都不成立 → **绝不写进程环境**。

    为什么必须这么严：`SCOPE_LOG_SYNC=1` 一旦写进进程环境，之后 spawn 的任务子进程
    会继承它并关掉自己的 enqueue sink，与 `KUNKUN_TASK_CHILD` 的既有语义冲突；
    测试进程内也会污染同一进程的后续用例（t33 的 5 条 api_service 失败）。
    """
    return __name__ == "__main__" or bool(getattr(sys, "frozen", False))


if _should_auto_sync_logging() and _browser_cli_requested():
    _enable_sync_logging_for_cli()

import asyncio
import multiprocessing
from collections.abc import Sequence

from config.configs import API_SERVE_FLAG, OAUTH_LAUNCH_FLAG, OAUTH_STATUS_FAILED
from libs.logtools import CWD_PATH, PROGRAM_PATH, RESOURCE_PATH, WRITABLE_PATH, logger

__all__ = [
    "dispatch_browser_cli",
    "dispatch_cli",
    "log_runtime_paths_once",
    "main",
]


def log_runtime_paths_once() -> None:
    """只在主进程打印一次路径，避免 macOS 打包 multiprocessing 子进程重复刷屏。"""
    process_name = multiprocessing.current_process().name
    if process_name != "MainProcess":
        return
    logger.info("CWD_PATH: {}", CWD_PATH)
    logger.info("PROGRAM_PATH: {}", PROGRAM_PATH)
    logger.info("RESOURCE_PATH: {}", RESOURCE_PATH)
    logger.info("WRITABLE_PATH: {}", WRITABLE_PATH)


def dispatch_browser_cli(flag: str, argv: Sequence[str]) -> int:
    """浏览器子命令：实现全在 libs/browser_provision/cli.py（延迟 import）。

    延迟 import 的理由与 --oauth-launch / --api-serve 一致：命中浏览器命令时不该
    付出 Qt / ASGI 的加载成本（cli 自身只 import 标准库与 types）。
    """
    from libs.browser_provision.cli import dispatch

    return dispatch(flag, argv)


def dispatch_cli(argv: Sequence[str] | None = None) -> int | None:
    """按命令行标志分派到浏览器供给 / OAuth 登录 / API 服务。

    参数：
        argv：命令行参数（不含程序名）；None 时取 sys.argv[1:]。

    返回：
        int：命中 --browser-* / --oauth-launch / --api-serve 时的进程退出码；
        None：上述标志都不在，调用方继续自己的默认行为（GUI）。

    约定（与既有 --oauth-launch 范式一致）：
    - 既有标志常量集中在 config/configs.py；浏览器四个开关的常量在
      libs/browser_provision/cli.py（与实现同放，CLI 与 API/GUI 共用同一份退出码）；
    - 延迟 import 具体实现，命中前不加载 Qt / ASGI 栈；
    - 任何异常都转成失败退出码 1，不把堆栈抛给最终用户。
    """
    args = list(sys.argv[1:] if argv is None else argv)

    from libs.browser_provision.cli import BROWSER_CLI_FLAGS

    for browser_flag in BROWSER_CLI_FLAGS:
        if browser_flag in args:
            # 注意（t33）：这里**不再**写 SCOPE_LOG_SYNC。dispatch 发生在 import
            # libs.logtools 之后，改环境无法影响已建好的 sink，纯副作用；写进去
            # 还会泄漏给后续 spawn 的任务子进程（与 KUNKUN_TASK_CHILD 冲突）。
            # 同步日志只由真实入口的 import 期判定负责（_should_auto_sync_logging）。
            return dispatch_browser_cli(browser_flag, args)

    if OAUTH_LAUNCH_FLAG in args:
        from libs.oauth_login import (
            emit_oauth_status,
            parse_oauth_args,
            run_oauth_launch,
            write_error_summary,
        )

        try:
            oauth_args = parse_oauth_args(args)
            return int(asyncio.run(run_oauth_launch(oauth_args)))
        except Exception as exc:  # noqa: BLE001 - 契约要求任何异常都输出 failed
            emit_oauth_status(OAUTH_STATUS_FAILED)
            write_error_summary("OAuth 登录失败", exc)
            return 1

    if API_SERVE_FLAG in args:
        from api_service.run import main as run_api_service

        try:
            return int(run_api_service(args))
        except Exception as exc:  # noqa: BLE001 - 契约要求任何异常都转成失败退出码
            logger.error("API 服务启动失败: {}", exc)
            return 1

    return None


def main(argv: Sequence[str] | None = None) -> int:
    """源码入口：先分派 OAuth/API，未命中则进入 GUI 内核（保持既有行为）。"""
    multiprocessing.freeze_support()
    log_runtime_paths_once()

    handled = dispatch_cli(argv)
    if handled is not None:
        return handled

    from libs import KunScan

    KunScan.main(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
