"""最小 MCP Server：JSON-RPC 2.0 over stdio（计划书 6.2 节）。

设计取舍
--------

计划书 6.2 节的依赖策略首选官方 mcp Python SDK，退路是「内置最小 JSON-RPC 实现」。
本项目不新增任何第三方依赖（不引入 mcp SDK、不改 pyproject），因此这里采用退路：
用 httpx（已是运行依赖）+ 标准库实现 MCP 的 tools 能力子集：

- 传输：stdio（默认）；Streamable HTTP（POST /mcp）留给后续任务，本文件对其它
  --transport 明确报错退出，不静默降级；
- 方法：initialize、notifications/initialized、tools/list、tools/call、ping；
- 错误码：-32700 解析失败、-32600 请求非法、-32601 方法不存在、-32602 参数非法、
  -32603 内部错误（与 JSON-RPC 2.0 / MCP 一致）；
- 业务错误不进 JSON-RPC error：工具执行失败以 tools/call 的 isError:true 返回，
  这样 AI 能读到 err_code 与字段级提示（计划书 6.3 节「错误可行动」）；
- 工具：20 个（10 任务 + 8 实例 + 2 浏览器），定义只在 api_service.tools
  （tools/list 与 GET /api/v1/tools.json 是同一份）。浏览器两个工具是
  kunkun_browser_status（只读：两引擎可用性 + 选中来源/版本，**不返回本机路径**）
  与 kunkun_browser_install（显式安装：token 需 admin scope，受理后回 job_id，
  下载在服务端子进程里跑）——计划书 §7.3。

stdout 只写 JSON-RPC 帧（每帧一行）；所有日志走 loguru 的 stderr sink，绝不污染协议流。

启动方式（计划书 6.2 节）::

    uv run python -m api_service.mcp_server --transport stdio --base-url http://127.0.0.1:8787

客户端配置示例（Claude Desktop / Cursor / DSH 等）::

    {
      "mcpServers": {
        "kunkun": {
          "command": "uv",
          "args": ["run", "python", "-m", "api_service.mcp_server", "--transport", "stdio"],
          "env": {
            "KUNKUN_API_BASE_URL": "http://127.0.0.1:8787",
            "KUNKUN_API_TOKEN": "kk_..."
          }
        }
      }
    }
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, TextIO

import httpx
from loguru import logger

from api_service import tools
from api_service.no_proxy import sanitize_no_proxy

__all__ = [
    "BASE_URL_ENV",
    "DEFAULT_BASE_URL",
    "DEFAULT_PROTOCOL_VERSION",
    "JSONRPC_VERSION",
    "SERVER_NAME",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "TOKEN_ENV",
    "TOKEN_FILE_ENV",
    "MCPServer",
    "build_argument_parser",
    "build_http_client",
    "error_response",
    "main",
    "resolve_base_url",
    "resolve_server_version",
    "resolve_token",
    "run_stdio",
]

# --------------------------------------------------------------------------- #
# 常量：JSON-RPC 错误码、协议版本、环境变量
# --------------------------------------------------------------------------- #

JSONRPC_VERSION: Final[str] = "2.0"

#: JSON-RPC 2.0 标准错误码（MCP 复用同一套）
PARSE_ERROR: Final[int] = -32700
INVALID_REQUEST: Final[int] = -32600
METHOD_NOT_FOUND: Final[int] = -32601
INVALID_PARAMS: Final[int] = -32602
INTERNAL_ERROR: Final[int] = -32603

#: MCP 服务名与协议版本协商范围
SERVER_NAME: Final[str] = "kunkun-mcp"
SUPPORTED_PROTOCOL_VERSIONS: Final[tuple[str, ...]] = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
)
DEFAULT_PROTOCOL_VERSION: Final[str] = "2025-06-18"

#: 连接本机 SCOPE API 的环境变量（计划书 6.2 节客户端配置示例）
BASE_URL_ENV: Final[str] = "KUNKUN_API_BASE_URL"
TOKEN_ENV: Final[str] = "KUNKUN_API_TOKEN"
TOKEN_FILE_ENV: Final[str] = "KUNKUN_API_TOKEN_FILE"
DEFAULT_BASE_URL: Final[str] = "http://127.0.0.1:8787"
DEFAULT_TIMEOUT_SECONDS: Final[float] = 30.0

#: initialize 返回给客户端的说明（写入 MCP 会话，AI 通常直接读到）
INSTRUCTIONS: Final[str] = (
    "SCOPE 是把「扫码任务」暴露成 HTTP 的服务。推荐顺序："
    "kunkun_server_status 确认服务就绪 → kunkun_preview_task 预演设备/代理/耗时 → "
    "kunkun_run_task 创建任务（异步，立即返回 task_id）→ kunkun_wait_task 等到终态 → "
    "kunkun_get_results 取结构化结果（要人读摘要用 kunkun_get_report）。"
    "任何长任务都能用 kunkun_cancel_task 幂等取消。"
    "浏览器内核缺失或怀疑起不来时，先用 kunkun_browser_status 看两个引擎的候选与逐条原因"
    "（不返回本机路径），确认要装再用 kunkun_browser_install 起一个异步安装任务（需 admin scope）。"
    "所有工具失败时返回 isError=true，内容里有稳定 err_code 与字段级 hint，按提示改参数即可。"
)


# --------------------------------------------------------------------------- #
# JSON-RPC 基础设施
# --------------------------------------------------------------------------- #


class JSONRPCError(Exception):
    """可映射成 JSON-RPC error 对象的异常（只在协议层使用）。"""

    def __init__(
        self, code: int, message: str, *, data: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data: dict[str, Any] | None = dict(data) if data is not None else None


def error_response(
    request_id: Any, code: int, message: str, *, data: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """构造 JSON-RPC error 响应（id 原样回显；解析失败时为 None）。"""
    error: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        error["data"] = dict(data)
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": error}


def _result_response(request_id: Any, result: Any) -> dict[str, Any]:
    """构造 JSON-RPC 成功响应。"""
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


# --------------------------------------------------------------------------- #
# MCP Server
# --------------------------------------------------------------------------- #


def resolve_server_version() -> str:
    """读取 serverInfo.version（运行时读 config/configs.py，版本同步由 T12 统一处理）。"""
    try:
        from config import configs

        return str(configs.APP_VERSION)
    except Exception:  # noqa: BLE001 - 版本读不到不应阻断 MCP 启动
        logger.debug("读取 APP_VERSION 失败，serverInfo.version 回退 0.0.0")
        return "0.0.0"


@dataclass(frozen=True, slots=True)
class MCPServer:
    """最小 MCP Server：把 JSON-RPC 方法分发到工具层。

    字段：
        http_client：已配置 base_url 与鉴权头的 HTTP 客户端（由 main 构造）。
        tool_caller：工具调用入口，默认 api_service.tools.call_tool（测试可注入）。
        server_name / server_version：initialize 返回的 serverInfo。
        instructions：initialize 返回给客户端的说明文本。
    """

    http_client: Any
    tool_caller: Callable[..., tools.ToolResult] = tools.call_tool
    server_name: str = SERVER_NAME
    server_version: str = field(default_factory=resolve_server_version)
    instructions: str = INSTRUCTIONS

    # ------------------------------ 消息入口 ------------------------------ #

    def handle(self, message: Any) -> dict[str, Any] | None:
        """处理一条 JSON-RPC 消息；通知（无 id）返回 None 表示不产生响应。"""
        if not isinstance(message, Mapping):
            return error_response(
                None, INVALID_REQUEST, "JSON-RPC 请求必须是对象（不支持批量请求）"
            )
        request_id = message.get("id")
        is_notification = "id" not in message
        method = message.get("method")
        if (
            message.get("jsonrpc") != JSONRPC_VERSION
            or not isinstance(method, str)
            or not method
        ):
            if is_notification:
                logger.debug("忽略非法通知：{}", message)
                return None
            return error_response(
                request_id,
                INVALID_REQUEST,
                "必须是 JSON-RPC 2.0 请求（jsonrpc 版本 + method）",
            )
        params = message.get("params")
        if params is None:
            params = {}
        try:
            result = self._dispatch(method, params)
        except JSONRPCError as exc:
            if is_notification:
                logger.debug("通知 {} 处理失败：{}", method, exc.message)
                return None
            return error_response(request_id, exc.code, exc.message, data=exc.data)
        except Exception as exc:  # noqa: BLE001 - 协议层兜底，绝不把栈打给客户端
            logger.exception("MCP 方法 {} 内部错误", method)
            if is_notification:
                return None
            return error_response(
                request_id,
                INTERNAL_ERROR,
                f"内部错误：{type(exc).__name__}：{exc}",
            )
        if is_notification:
            return None
        return _result_response(request_id, result)

    # ------------------------------ 方法分发 ------------------------------ #

    def _dispatch(self, method: str, params: Any) -> Any:
        """按方法名分发；未知方法抛 -32601。"""
        if method == "initialize":
            return self._initialize(params)
        if method in {"notifications/initialized", "notifications/cancelled"}:
            logger.debug("收到 MCP 通知：{}", method)
            return None
        if method == "tools/list":
            return {"tools": tools.build_tools_payload()["tools"]}
        if method == "tools/call":
            return self._tools_call(params)
        if method == "ping":
            return {}
        raise JSONRPCError(METHOD_NOT_FOUND, f"不支持的方法：{method}")

    def _initialize(self, params: Any) -> dict[str, Any]:
        """initialize：协商协议版本并声明 tools 能力。"""
        if not isinstance(params, Mapping):
            raise JSONRPCError(INVALID_PARAMS, "initialize 的 params 必须是对象")
        requested = params.get("protocolVersion")
        if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
            negotiated = requested
        else:
            negotiated = DEFAULT_PROTOCOL_VERSION
            if requested is not None:
                logger.warning(
                    "客户端请求的 MCP 协议版本 {} 不受支持，改用 {}",
                    requested,
                    negotiated,
                )
        client_info = params.get("clientInfo")
        if isinstance(client_info, Mapping):
            logger.info(
                "MCP 客户端接入：{} {}（协议 {}）",
                client_info.get("name") or "-",
                client_info.get("version") or "-",
                negotiated,
            )
        return {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.server_name, "version": self.server_version},
            "instructions": self.instructions,
        }

    def _tools_call(self, params: Any) -> dict[str, Any]:
        """tools/call：校验 params → 调工具 → 返回 content/structuredContent/isError。"""
        if not isinstance(params, Mapping):
            raise JSONRPCError(INVALID_PARAMS, "tools/call 的 params 必须是对象")
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise JSONRPCError(INVALID_PARAMS, "tools/call 缺少工具名 name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            raise JSONRPCError(INVALID_PARAMS, "tools/call 的 arguments 必须是对象")
        try:
            tool = tools.get_tool(name)
        except tools.UnknownToolError as exc:
            raise JSONRPCError(
                INVALID_PARAMS,
                str(exc),
                data={"available_tools": list(exc.available)},
            ) from exc
        missing = [
            key
            for key in (tool.input_schema.get("required") or ())
            if arguments.get(key) is None
        ]
        if missing:
            raise JSONRPCError(
                INVALID_PARAMS,
                f"缺少必填参数：{', '.join(missing)}",
                data={"tool": tool.name, "missing": missing},
            )
        result = self.tool_caller(tool.name, dict(arguments), self.http_client)
        logger.info(
            "MCP 调用 {}：ok={} status={} err_code={}",
            tool.name,
            result.ok,
            result.status_code,
            result.err_code,
        )
        return result.to_mcp_result()


# --------------------------------------------------------------------------- #
# stdio 传输
# --------------------------------------------------------------------------- #


def _write_message(stream: TextIO, message: Mapping[str, Any]) -> None:
    """写一帧 JSON-RPC 消息到 stdout（单行 + 立即 flush）。"""
    stream.write(json.dumps(dict(message), ensure_ascii=False) + "\n")
    stream.flush()


def run_stdio(
    server: MCPServer,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """逐行读 stdin 的 JSON-RPC 消息、写 stdout；EOF 正常退出。

    参数：
        server：MCP 服务实例。
        stdin / stdout：可注入的文本流（测试用 StringIO，生产用标准流）。

    返回：
        int：进程退出码（0 表示正常读到 EOF）。
    """
    input_stream = stdin if stdin is not None else sys.stdin
    output_stream = stdout if stdout is not None else sys.stdout
    logger.info("MCP Server 已启动（stdio）：{} 个工具", len(tools.TOOL_NAMES))
    for raw_line in input_stream:
        line = str(raw_line).strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            logger.warning("JSON 解析失败：{}", exc.msg)
            _write_message(
                output_stream,
                error_response(None, PARSE_ERROR, f"JSON 解析失败：{exc.msg}"),
            )
            continue
        response = server.handle(message)
        if response is not None:
            _write_message(output_stream, response)
    logger.info("MCP Server 输入结束，正常退出")
    return 0


# --------------------------------------------------------------------------- #
# 命令行入口与 HTTP 客户端
# --------------------------------------------------------------------------- #


def resolve_base_url(explicit: str | None = None) -> str:
    """解析 SCOPE API 根地址（命令行优先，其次环境变量，最后默认本机 8787）。"""
    raw = explicit or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL
    text = str(raw).strip().rstrip("/")
    if not text:
        text = DEFAULT_BASE_URL
    if not text.startswith(("http://", "https://")):
        raise ValueError(
            f"base_url 必须以 http:// 或 https:// 开头，当前为 {text!r}"
        )
    return text


def resolve_token(explicit: str | None = None) -> str | None:
    """解析 API token：命令行 → KUNKUN_API_TOKEN → KUNKUN_API_TOKEN_FILE 文件。"""
    if explicit and explicit.strip():
        return explicit.strip()
    env_token = os.environ.get(TOKEN_ENV)
    if env_token and env_token.strip():
        return env_token.strip()
    token_file = os.environ.get(TOKEN_FILE_ENV)
    if token_file and token_file.strip():
        path = Path(token_file).expanduser()
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            logger.warning(
                "读取 {} 指向的 token 文件失败：{}", TOKEN_FILE_ENV, type(exc).__name__
            )
            return None
        return value or None
    return None


def build_http_client(
    *,
    base_url: str,
    token: str | None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> httpx.Client:
    """构造访问服务的 HTTP 客户端（带鉴权头与可读 User-Agent）。

    建 client 前先做一次 NO_PROXY 归一（api_service.no_proxy.sanitize_no_proxy）：
    httpx 0.28 在 trust_env=True 时会把 NO_PROXY 的每一项解析成 URLPattern，带方括号的
    IPv6（[::1] / [2001:db8::1]）会让 httpx.Client(...) 在**建对象阶段**抛
    InvalidURL: Invalid port: ':1]'。本函数在 MCP server 的启动路径上，不归一的话这类
    环境里 MCP 直接起不来（20 个工具全不可用），而异常点看起来与「代理配置」毫无关系。

    为什么保留 trust_env=True：MCP 客户端可能指向远端 SCOPE 服务，企业出网要靠系统代理
    （HTTPS_PROXY 等）；归一只删 httpx 自己解析不了的条目，合法条目逐字保留。
    """
    # 必须在建 client 之前：见 docstring。
    sanitize_no_proxy()
    headers = {
        "Accept": "application/json",
        "User-Agent": f"kunkun-mcp/{resolve_server_version()}",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(base_url=base_url, headers=headers, timeout=timeout)


def build_argument_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（默认 stdio 传输）。"""
    parser = argparse.ArgumentParser(
        prog="python -m api_service.mcp_server",
        description="SCOPE MCP Server（JSON-RPC 2.0 over stdio）",
    )
    parser.add_argument(
        "--transport",
        default="stdio",
        help="传输方式；本版本只实现 stdio（Streamable HTTP 由后续任务接入）",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=(
            "SCOPE API 根地址（默认取环境变量 "
            f"{BASE_URL_ENV} 或 {DEFAULT_BASE_URL}）"
        ),
    )
    parser.add_argument(
        "--token",
        default=None,
        help=(
            f"API token（默认取环境变量 {TOKEN_ENV} 或 {TOKEN_FILE_ENV}）；"
            "建议用环境变量，避免 token 出现在进程列表里"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"单次 HTTP 超时秒数（默认 {DEFAULT_TIMEOUT_SECONDS}）",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="stderr 日志级别（默认 INFO）",
    )
    return parser


def _configure_logging(level: str) -> None:
    """把 loguru 输出重定向到 stderr（stdout 只留 JSON-RPC 帧）。"""
    logger.remove()
    logger.add(
        sys.stderr,
        level=str(level).upper(),
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | {message}",
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> int:
    """命令行入口：解析参数 → 建 HTTP 客户端 → 跑 stdio 循环。

    参数：
        argv：命令行参数（None 表示读 sys.argv）。
        stdin / stdout：可注入的文本流（测试用）。
        client_factory：HTTP 客户端工厂（签名同 build_http_client，测试可注入）。

    返回：
        int：退出码；0 正常退出，2 表示参数/传输方式不被支持。
    """
    parser = build_argument_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # --help 或参数错误：argparse 已把提示写到 stderr/stdout
        return int(exc.code or 0)

    _configure_logging(args.log_level)
    if args.transport != "stdio":
        logger.error(
            "不支持的传输方式：{}；本版本只实现 stdio（计划书 6.2 节的 Streamable HTTP "
            "POST /mcp 由后续任务接入）",
            args.transport,
        )
        return 2
    try:
        base_url = resolve_base_url(args.base_url)
    except ValueError as exc:
        logger.error("{}", exc)
        return 2
    token = resolve_token(args.token)
    if not token:
        logger.warning(
            "未提供 API token（{} / {}）：只有 /healthz 等免鉴权端点能调用，"
            "其余工具会返回 401 unauthorized",
            TOKEN_ENV,
            TOKEN_FILE_ENV,
        )
    factory = client_factory or build_http_client
    client = factory(base_url=base_url, token=token, timeout=float(args.timeout))
    server = MCPServer(http_client=client)
    logger.info(
        "MCP Server 连接 SCOPE API：{}（{} 个工具）", base_url, len(tools.TOOL_NAMES)
    )
    try:
        return run_stdio(server, stdin=stdin, stdout=stdout)
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响退出码
                logger.debug("关闭 HTTP 客户端失败", exc_info=True)


if __name__ == "__main__":  # pragma: no cover - 手工/客户端启动入口
    sys.exit(main())
