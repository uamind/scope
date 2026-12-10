#!/usr/bin/env python3
"""PyInstaller 打包入口（kunkun.spec / build.ps1 的 mainbo.py）。

T15 起与源码入口 main.py 共用同一份 CLI 分派（main.dispatch_cli）：
- 带 --api-serve / --oauth-launch 时，打包产物与源码行为一致（也能起 API 服务）；
- 不带参数时保持原行为：进入 GUI 内核 KunScan.main(2)。

入口文件名被 kunkun.spec 与 build.ps1 契约锁定（tests/test_packaging_datas.py），
因此这里只复用分派函数，不复制分派逻辑。
"""

import os
import multiprocessing
import sys
from collections.abc import Sequence

# PyInstaller onefile + multiprocessing 的硬性要求：**在任何项目 import 之前**接管子进程。
#
# multiprocessing 的 resource_tracker（loguru 的 enqueue 队列、supervisor 的同步原语都会建）
# 是用 `sys.executable -B -S -I -c "from multiprocessing.resource_tracker import main;main(fd)"`
# 起的子进程；frozen 产物里 sys.executable 就是本程序，于是子进程会把 mainbo.py 再跑一遍。
# PyInstaller 的 pyi_rth_multiprocessing 把 multiprocessing.freeze_support 换成了
# 「认出这类 argv 就地 exec 掉」的实现，但只有**调用它时**才生效。
#
# 这里原先把它放在 main() 里（见下方），中间隔着 `from main import ...` 与
# `from libs.logtools import ...`——后者 import 期就建 loguru 的 enqueue 队列，于是子进程
# 还没走到 freeze_support() 就先给自己建了个 tracker，再递归出一个更深的子进程：
# 实测 8 秒滚出 37 个 scope 进程（ps 里一条 resource_tracker 链，每层都是整个 app 重跑）。
# 这些迟到子进程还会在父进程退出后因为 onefile 的 _MEI 解压目录被删而报
# `ModuleNotFoundError: No module named '_contextvars'`（或 _socket）与 [PYI-...]。
#
# 结论：必须在项目 import 之前调用。stdlib 与 frozen 两种情况下都是幂等 no-op。
multiprocessing.freeze_support()

# import 顺序是契约（t29）：**先 main 再 libs.logtools**。
# main.py 顶部会在 import 阶段按 sys.argv 给 browser CLI 置 SCOPE_LOG_SYNC=1；
# 若先 import libs.logtools，loguru 的 enqueue sink（multiprocessing.Queue +
# resource_tracker）就已经建好，frozen 产物仍会卡在 Py_FinalizeEx → waitpid。
from main import (
    _browser_cli_requested,
    _enable_sync_logging_for_cli,
    dispatch_cli,
)

# 只在真实入口 import 期置位（t33）：被测试/其它模块 import mainbo 时不得改进程环境。
# frozen 产物由 sys.frozen 保证；源码直跑 mainbo 时由 __name__ == "__main__" 保证。
if (__name__ == "__main__" or bool(getattr(sys, "frozen", False))) and _browser_cli_requested(
    sys.argv[1:]
):
    _enable_sync_logging_for_cli()

from libs.logtools import (  # noqa: E402 - 必须在 main 的同步日志判定之后
    CWD_PATH,
    PROGRAM_PATH,
    RESOURCE_PATH,
    WRITABLE_PATH,
    logger,
)

__all__ = ["exit_after_cli", "log_runtime_paths_once", "main"]


def log_runtime_paths_once() -> None:
    """只在主进程打印一次路径，避免 macOS 打包 multiprocessing 子进程重复刷屏。"""
    process_name = multiprocessing.current_process().name
    if process_name != "MainProcess":
        return
    logger.info("CWD_PATH: {}", CWD_PATH)
    logger.info("PROGRAM_PATH: {}", PROGRAM_PATH)
    logger.info("RESOURCE_PATH: {}", RESOURCE_PATH)
    logger.info("WRITABLE_PATH: {}", WRITABLE_PATH)


def exit_after_cli(code: int) -> None:
    """frozen browser CLI 的兜底退出：flush → logger.complete() → os._exit(code)。

    只在 frozen 且命中 browser CLI 开关时调用（GUI、--api-serve、--oauth-launch 不走）：
    先刷新 stdout/stderr 与 loguru 队列，再直接结束进程，避免任何残留线程 / 未被
    freeze_support() 接管的 resource_tracker 把 Py_FinalizeEx 卡在 waitpid（t29）。
    开发环境（非 frozen）什么都不做，退出仍由调用方正常返回。
    """
    if not getattr(sys, "frozen", False):
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - --noconsole 下 stream 可能不可写
            pass
    try:
        from loguru import logger as _logger

        _logger.complete()
    except Exception:  # noqa: BLE001 - 日志收尾失败不能阻断退出
        pass
    os._exit(int(code))


def main(argv: Sequence[str] | None = None) -> int:
    """打包入口：CLI 分派命中则返回其退出码，否则启动 GUI 内核。"""
    multiprocessing.freeze_support()
    log_runtime_paths_once()

    handled = dispatch_cli(argv)
    if handled is not None:
        if _browser_cli_requested(argv):
            # 仅 browser CLI 分支：API 服务 / OAuth 正常返回退出码，不受 os._exit 影响。
            exit_after_cli(handled)
        return handled

    from libs import KunScan

    KunScan.main(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
