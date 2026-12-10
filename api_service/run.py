"""API 服务启动器：`python main.py --api-serve --port 8787`。

与 `--oauth-launch` 入口完全对称（计划书附录"与既有约定的衔接"）：

- 入口标志常量放 `config/configs.py`（`API_SERVE_FLAG`）；
- 函数内延迟 import，异常统一转成 `sys.exit(1)`（由根 `main.py` 兜底）；
- 单 worker 硬约束：不暴露 `--workers`，uvicorn 固定 1 个 worker
  （队列与并发信号量在进程内，多 worker 会导致任务被重复领取）。

用法::

    python main.py --api-serve --port 8787
    python main.py --api-serve --host 0.0.0.0 --allow-remote   # 显式双开关才允许对外
    python -m api_service.run --reload --port 8788             # 开发期热重载
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from loguru import logger

from api_service.config import (
    API_PREFIX,
    APISettings,
    ensure_directories,
    get_settings,
    is_loopback_host,
    setup_api_logging,
    validate_bind,
)

#: 热重载模式必须用 import 字符串（uvicorn 会在子进程重新 import）
APP_IMPORT_STRING = "api_service.main:app"
#: 缺省日志级别
DEFAULT_LOG_LEVEL = "info"
#: uvicorn 运行期按配置字符串动态导入的服务端实现（uvicorn.config.import_from_string）；
#: 仅供文档与排查参考——真正让打包工具收集它们的是 preload_uvicorn_servers() 里的字面量 import。
UVICORN_DYNAMIC_MODULES: Final[tuple[str, ...]] = (
    "uvicorn.lifespan.off",
    "uvicorn.lifespan.on",
    "uvicorn.loops.asyncio",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
)


def preload_uvicorn_servers() -> None:
    """预先导入 uvicorn 的动态子模块，保证打包产物也能启动服务（T15）。

    uvicorn.config 用 `import_from_string` 按字符串加载 loops / protocols /
    lifespan，PyInstaller 的静态分析看不到这些依赖；下面这些**字面量 import**
    （看似未使用）就是给打包工具看的，会被收进包，避免发行版启动时报
    "ImportError: Could not import module uvicorn.loops.auto"。
    与 kunkun.spec 的 hiddenimports 互为双保险：spec 打包与 build.ps1 的纯 CLI
    打包路径都能覆盖。

    开发环境调用是幂等的（模块已在 sys.modules 里）；导入失败时只告警不中断，
    真正的失败仍由 uvicorn 启动阶段统一报错。
    """
    try:
        # 这些 import 只用于让 PyInstaller 静态收集，运行期由 uvicorn 自己加载。
        import uvicorn.lifespan.off
        import uvicorn.lifespan.on
        import uvicorn.loops.asyncio
        import uvicorn.loops.auto
        import uvicorn.protocols.http.auto
        import uvicorn.protocols.http.h11_impl
        import uvicorn.protocols.websockets.auto  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - 缺可选依赖时仍允许启动
        logger.debug("uvicorn 子模块预加载失败（运行期仍会按需加载）: {}", exc)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（默认值留空，以便区分"未指定"与"指定为默认值"）。"""
    parser = argparse.ArgumentParser(
        prog="scope --api-serve",
        description="启动 SCOPE 对外 API 服务（FastAPI + uvicorn，单 worker）",
    )
    parser.add_argument("--api-serve", action="store_true", help="入口标志（由根 main.py 分派）")
    parser.add_argument("--host", default=None, help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=None, help="监听端口，默认 8787")
    parser.add_argument("--data-dir", default=None, help="数据目录（SQLite / runs / token 文件）")
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="显式允许绑定非回环地址（与 --host 双开关，计划书 7.2 节）",
    )
    parser.add_argument(
        "--reload", action="store_true", help="开发期热重载（需要 import 字符串入口）"
    )
    parser.add_argument("--log-level", default=DEFAULT_LOG_LEVEL, help="uvicorn 日志级别")
    return parser


def parse_settings(
    argv: Sequence[str] | None = None, *, base: APISettings | None = None
) -> tuple[APISettings, bool, str]:
    """解析命令行并合并到环境变量配置。

    返回：`(settings, reload, log_level)`；非法组合抛 `ValueError`。
    """
    base_settings = base or get_settings()
    args = build_parser().parse_args(list(argv) if argv is not None else [])

    changes: dict[str, object] = {}
    if args.host:
        changes["host"] = str(args.host)
    if args.port is not None:
        changes["port"] = int(args.port)
    if args.data_dir:
        changes["data_dir"] = Path(args.data_dir).expanduser()
    if args.allow_remote:
        changes["allow_remote"] = True

    settings = base_settings.with_overrides(**changes) if changes else base_settings
    validate_bind(settings)
    return settings, bool(args.reload), str(args.log_level)


def export_settings_env(settings: APISettings) -> None:
    """把最终配置写回环境变量，热重载子进程才能拿到同一份配置。"""
    os.environ["KUNKUN_API_HOST"] = settings.host
    os.environ["KUNKUN_API_PORT"] = str(settings.port)
    os.environ["KUNKUN_API_DATA_DIR"] = str(settings.data_dir)
    os.environ["KUNKUN_API_ALLOW_REMOTE"] = "1" if settings.allow_remote else "0"


def print_banner(settings: APISettings) -> None:
    """打印启动横幅（中文），对外暴露时给出醒目警告。"""
    loopback = is_loopback_host(settings.host)
    print("=" * 68)
    print(" SCOPE 对外 API 服务（单 worker）")
    print("=" * 68)
    print(f"  监听地址   : http://{settings.host}:{settings.port}")
    print(f"  API 前缀   : {API_PREFIX}    健康检查: /healthz")
    print(f"  OpenAPI    : http://{settings.host}:{settings.port}{settings.openapi_url}")
    print(f"  交互文档   : http://{settings.host}:{settings.port}/docs")
    print(f"  数据目录   : {settings.data_dir}")
    print(f"  并发 / 队列: {settings.max_concurrency} / {settings.queue_size}")
    print(f"  限流       : {settings.rate_limit_per_minute} 次/分钟/token")
    if not loopback:
        print("-" * 68)
        print("  ⚠️  警告：服务已绑定非回环地址，请自行确认网络暴露面、TLS 与 IP 白名单！")
    print("=" * 68)
    # 后台/管道运行时 stdout 是块缓冲的，这里主动 flush，保证横幅先于 uvicorn 日志出现
    sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """启动服务并阻塞到退出；返回进程退出码。"""
    settings, reload, log_level = parse_settings(argv)
    ensure_directories(settings)
    setup_api_logging(settings)
    export_settings_env(settings)
    print_banner(settings)
    logger.info(
        "启动 SCOPE API 服务: {}:{}（reload={}）", settings.host, settings.port, reload
    )

    # 延迟 import uvicorn：--help 与配置校验失败时不必加载 ASGI 栈
    import uvicorn

    # 显式导入运行期才会被字符串加载的服务端实现（打包产物必需，见函数 docstring）
    preload_uvicorn_servers()

    if reload:
        # 热重载模式：uvicorn 在子进程重新 import，用环境变量传配置
        uvicorn.run(
            APP_IMPORT_STRING,
            host=settings.host,
            port=settings.port,
            reload=True,
            log_level=log_level,
        )
    else:
        from api_service.main import create_app

        uvicorn.run(
            create_app(settings),
            host=settings.host,
            port=settings.port,
            log_level=log_level,
        )
    return 0


if __name__ == "__main__":  # pragma: no cover - 命令行入口
    sys.exit(main())
