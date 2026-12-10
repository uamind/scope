"""MCP / function-calling 工具层：把 /api/v1 薄映射成 20 个 AI 可直接调用的工具。

20 个工具 = 10 个任务工具（创建/查询/等待/结果/取消/预览/设备/代理/报告/状态）
+ 8 个设备实例工具（kunkun_instance_create / _list / _get / _cdp / _act /
_screenshot / _actions / _close，需求文档 2026-11-26 §4.3 FR-3.2 / §5.7）
+ 2 个浏览器供给工具（kunkun_browser_status / kunkun_browser_install，
浏览器供给计划 2026-11-26 §7.3）：前者只回「两个引擎是否可用 + 选中来源/版本」
并**剥掉路径**（删 path/detail 键 + 对 explanation/message 里的绝对路径再做一次
脱敏，即使调用方 token 带 config:read 也不把本机路径交给模型），后者返回安装任务
job_id（真安装，需 admin scope；没有 dry_run，precheck 失败会在本次调用同步报错）。

对应计划书 §6.2（MCP Server 设计）、§6.3（AI 友好的 7 条契约）与 §6.4（提示词与
skill 文档）。本模块是 AI 直连层的唯一定义来源：MCP 的 tools/list、
GET /api/v1/tools.json 以及任何 function-calling 框架都从 build_tools_payload()
取定义，避免多份 schema 漂移。

设计要点
--------

1. **单一来源**：十八个工具的定义集中在 TOOL_DEFINITIONS，顺序即对外展示顺序。
2. **薄映射**：每个工具只负责「参数 → HTTP 方法 / 路径 / 请求体」的映射，业务规则
   全部留在 /api/v1。唯二的例外是 kunkun_wait_task（轮询到终态）与
   kunkun_get_report（把详情 + 结果渲染成人读摘要），两者都只组合既有只读端点。
3. **schema 由契约生成**：kunkun_run_task 的 inputSchema 直接来自
   libs.kunkun_engine.spec.TaskSpec.model_json_schema()，并把 $defs 递归内联成
   自包含 schema（客户端不必解析 $ref，也保留每个字段的 default）；其余 9 个
   工具手写 JSON Schema。
4. **annotations 诚实**：readOnlyHint / idempotentHint / openWorldHint /
   destructiveHint 按计划书 §6.2 表格逐工具声明，客户端可据此决定是否需要人工确认。
5. **错误不抛给协议层**：业务失败一律返回 ToolResult(ok=False)，err_code 与 API
   的 14 个稳定错误码一致（只有本模块独有的传输失败用 transport_error）；
   只有「工具名不存在」抛 UnknownToolError，由 MCP 层映射成 JSON-RPC -32602。

安全约定（计划书 §6.5）
----------------------

- 参数先过本地预检（kunkun_run_task / kunkun_preview_task 用 TaskSpec 校验），
  因此 AI 传错字段不会产生副作用，也不会在服务端留下失败请求；
- 不在本地复制业务规则（设备池、代理、配额、幂等、限流全部由 /api/v1 判定）；
- 不读取、不打印、不持久化 token：鉴权头由调用方传入的 HTTP 客户端携带。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

import httpx
from loguru import logger
from pydantic import ValidationError

from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.spec import TERMINAL_TASK_STATES, ScanMode, TaskSpec

__all__ = [
    "API_PREFIX",
    "DEFAULT_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_WAIT_TASK_SECONDS",
    "HEALTHZ_PATH",
    "INSTANCE_ACTIONS",
    "INSTANCE_OVERLAYS",
    "INSTANCE_PROFILES",
    "INSTANCE_TOOL_NAMES",
    "MAX_INSTANCE_WAIT_SECONDS",
    "BROWSER_TOOL_NAMES",
    "MAX_PAGE_LIMIT",
    "MAX_WAIT_TASK_SECONDS",
    "RUN_TASK_INPUT_SCHEMA",
    "TOOL_ALIASES",
    "TOOL_DEFINITIONS",
    "TOOL_NAMES",
    "TRANSPORT_ERR_CODE",
    "ToolDefinition",
    "ToolResult",
    "UnknownToolError",
    "build_task_spec_schema",
    "build_tools_payload",
    "call_tool",
    "copy_schema",
    "get_tool",
]

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

#: API 路径前缀。这里本地重复定义（而不是 import api_service.config）是为了让
#: MCP 工具层只依赖 pydantic/httpx，不拖入 FastAPI 全家桶；测试里有等价性断言防漂移。
API_PREFIX: Final[str] = "/api/v1"
#: 健康检查端点：计划书 5.1 节明确 /healthz 是 /api/v1 之外唯一的例外
HEALTHZ_PATH: Final[str] = "/healthz"

#: MCP 层独有的传输失败错误码（不属于 API 的 14 个稳定错误码，只表示「没拿到信封」）
TRANSPORT_ERR_CODE: Final[str] = "transport_error"

#: kunkun_wait_task 的最长等待秒数（计划书 6.2 节「最长 300s」）
MAX_WAIT_TASK_SECONDS: Final[int] = 300
#: kunkun_wait_task 的默认等待秒数：覆盖默认 3 轮任务的量级
DEFAULT_WAIT_TASK_SECONDS: Final[int] = 120
#: 轮询间隔（秒）：默认 2s，避免把 /tasks/{id} 打成高频轮询
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 2.0
MIN_POLL_INTERVAL_SECONDS: Final[float] = 0.2
#: 单页结果条数上限（与 api_service.routers.tasks.MAX_PAGE_LIMIT 对齐）
MAX_PAGE_LIMIT: Final[int] = 200
#: task_id 等标识的长度上限（防超长参数打到服务端）
MAX_ID_LENGTH: Final[int] = 64
#: 单次工具调用的默认 HTTP 超时（秒）；wait_task 靠多次短请求，不依赖长超时
DEFAULT_HTTP_TIMEOUT_SECONDS: Final[float] = 30.0

#: 终态状态集合（值形式，供 wait_task 判断，与计划书 4.2 节一致）
TERMINAL_STATUS_VALUES: Final[frozenset[str]] = frozenset(
    state.value for state in TERMINAL_TASK_STATES
)
#: 扫码模式枚举值（与 TaskSpec 的 ScanMode 一致）
SCAN_MODES: Final[tuple[str, ...]] = tuple(mode.value for mode in ScanMode)

#: 非信封响应（例如反向代理返回 HTML）按 HTTP 状态兜底映射的稳定错误码。
#: 口径与 api_service.errors.HTTP_STATUS_ERR_CODE 一致，没列出的状态按
#: 「5xx → internal_error，其余 → invalid_spec」兜底。
_STATUS_ERR_CODE_FALLBACK: Final[dict[int, str]] = {
    401: ErrCode.UNAUTHORIZED.value,
    403: ErrCode.FORBIDDEN_SCOPE.value,
    404: ErrCode.NOT_FOUND.value,
    405: ErrCode.NOT_FOUND.value,
    429: ErrCode.RATE_LIMITED.value,
    502: ErrCode.BROWSER_LAUNCH_FAILED.value,
    504: ErrCode.TASK_TIMEOUT.value,
}

_UNSET: Final[Any] = object()

#: 日志/报告里截断 UA 等长文本用的最大长度
_PREVIEW_LIMIT: Final[int] = 160

#: task_id 允许的字符集（服务端生成 tsk_ + 12 位 hex；这里收紧到安全子集，
#: 从源头避免 AI 传 ../ 之类的内容拼出别的路由）
_TASK_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# --------------------------------------------------------------------------- #
# 设备实例（kunkun_instance_*，需求文档 2026-11-26 §4.3 / §5.7）
# --------------------------------------------------------------------------- #

#: 实例语义动作枚举（§5.5，与 POST /instances/{id}/actions 的 action 取值一致）
INSTANCE_ACTIONS: Final[tuple[str, ...]] = (
    "navigate",
    "click",
    "hover",
    "type",
    "press",
    "scroll",
    "wait_for",
    "evaluate",
    "screenshot",
)
#: 实例光标呈现模式（§7.5：viewer 观察台合成 / page 页内注入 / off 不绘制）
INSTANCE_OVERLAYS: Final[tuple[str, ...]] = ("viewer", "page", "off")
#: 实例资料目录模式（§4.1 FR-1.9：ephemeral 关闭即删 / persist 按设备键持久化）
INSTANCE_PROFILES: Final[tuple[str, ...]] = ("ephemeral", "persist")
#: 实例状态枚举（与 InstanceState 一致；只用于 status 过滤参数的提示文案）
INSTANCE_STATUSES: Final[tuple[str, ...]] = (
    "preparing",
    "ready",
    "closing",
    "closed",
    "failed",
    "expired",
)
#: 8 个实例工具名（顺序即 tools/list 顺序，供工具层自检与文档生成）
INSTANCE_TOOL_NAMES: Final[tuple[str, ...]] = (
    "kunkun_instance_create",
    "kunkun_instance_list",
    "kunkun_instance_get",
    "kunkun_instance_cdp",
    "kunkun_instance_act",
    "kunkun_instance_screenshot",
    "kunkun_instance_actions",
    "kunkun_instance_close",
)
#: 2 个浏览器供给工具名（浏览器供给计划 2026-11-26 §7.3，追加在实例工具之后）
BROWSER_TOOL_NAMES: Final[tuple[str, ...]] = (
    "kunkun_browser_status",
    "kunkun_browser_install",
)
#: 实例 create 的同步等待上限（秒）：与 REST 的 ?wait=0-30 对齐
MAX_INSTANCE_WAIT_SECONDS: Final[int] = 30
#: 实例列表/动作历史的默认与上限条数
DEFAULT_INSTANCE_LIST_LIMIT: Final[int] = 20
MAX_INSTANCE_LIST_LIMIT: Final[int] = 100
DEFAULT_INSTANCE_ACTION_LIMIT: Final[int] = 50
MAX_INSTANCE_ACTION_LIMIT: Final[int] = 200
#: instance_id 允许的字符集（服务端生成 ins_ + 10 位 hex；同样收紧到安全子集）
_INSTANCE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# --------------------------------------------------------------------------- #
# 异常与结果类型
# --------------------------------------------------------------------------- #


class UnknownToolError(ValueError):
    """工具名不存在（MCP 层映射成 JSON-RPC -32602）。"""

    def __init__(self, name: str, available: Sequence[str]) -> None:
        self.name = str(name)
        self.available = tuple(available)
        super().__init__(
            f"未知工具：{self.name}；可用工具：{', '.join(self.available)}"
        )


class _ArgumentError(ValueError):
    """工具参数不合法：在本地就拒绝，不发起任何 HTTP 请求。"""

    def __init__(self, field_name: str, message: str, *, hint: str | None = None) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = str(field_name)
        self.message = str(message)
        self.hint = hint


@dataclass(frozen=True, slots=True)
class ToolResult:
    """一次工具调用的归一化结果（成功与失败同形，AI 只判 ok / err_code）。

    字段：
        tool：规范化后的工具名（kunkun_ 前缀）。
        ok：是否成功（HTTP 2xx 且信封 code == 0）。
        message：人类可读结果说明（中文）。
        data：业务数据（成功时是信封 data；失败时是 data 或字段级错误）。
        status_code：本次 HTTP 状态码（传输失败时为 None）。
        err_code：稳定错误码；成功时为 None。
        request_id：服务端请求追踪 ID（便于对日志）。
        calls：本次实际发出的 HTTP 调用（形如 GET /api/v1/tasks/tsk_x），
            顺序即调用顺序，供测试断言与排障。
    """

    tool: str
    ok: bool
    message: str
    data: Any = None
    status_code: int | None = None
    err_code: str | None = None
    request_id: str | None = None
    calls: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, Any]:
        """返回给 AI 读的扁平 payload（JSON 可序列化）。"""
        return {
            "ok": self.ok,
            "tool": self.tool,
            "status_code": self.status_code,
            "err_code": self.err_code,
            "message": self.message,
            "request_id": self.request_id,
            "data": self.data,
            "calls": list(self.calls),
        }

    def to_mcp_result(self) -> dict[str, Any]:
        """转成 MCP tools/call 的 result（content + structuredContent + isError）。"""
        payload = self.to_payload()
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        payload, ensure_ascii=False, separators=(",", ":")
                    ),
                }
            ],
            "structuredContent": payload,
            "isError": not self.ok,
        }


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """一个工具的完整定义（name/title/description/inputSchema/annotations + 处理器）。"""

    name: str
    title: str
    description: str
    input_schema: Mapping[str, Any]
    annotations: Mapping[str, bool]
    handler: Callable[[Any], ToolResult]

    def to_payload(self) -> dict[str, Any]:
        """转成 MCP tools/list 的一项（深拷贝 schema，防止调用方改坏定义）。"""
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": copy_schema(self.input_schema),
            "annotations": dict(self.annotations),
        }


def copy_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """深拷贝 JSON Schema（只用于对外返回，避免共享可变结构被改坏）。"""
    return json.loads(json.dumps(dict(schema), ensure_ascii=False))


# --------------------------------------------------------------------------- #
# JSON Schema 工具：把 TaskSpec 的 $defs 内联成自包含 schema
# --------------------------------------------------------------------------- #


def _inline_schema_refs(
    node: Any, defs: Mapping[str, Any], stack: tuple[str, ...] = ()
) -> Any:
    """把 JSON Schema 里的 $ref 递归内联（客户端无需解析 $defs）。

    参数：
        node：待处理的 schema 片段（dict / list / 标量）。
        defs：原始 $defs 映射（名称 → 子 schema）。
        stack：当前递归路径上的定义名，用于检测循环引用。

    说明：
        - $ref 的兄弟键（如 default、description）会覆盖被引用 schema 的同名键；
        - 遇到循环引用时只保留兄弟键（TaskSpec 当前无递归结构，这里仅作兜底）。
    """
    if isinstance(node, Mapping):
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            target = defs.get(name)
            siblings = {
                key: _inline_schema_refs(value, defs, stack)
                for key, value in node.items()
                if key != "$ref"
            }
            if target is None or name in stack:
                return siblings
            resolved = _inline_schema_refs(target, defs, stack + (name,))
            if isinstance(resolved, dict):
                merged = dict(resolved)
                merged.update(siblings)
                return merged
            return siblings or resolved
        return {
            key: _inline_schema_refs(value, defs, stack)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_inline_schema_refs(item, defs, stack) for item in node]
    return node


def build_task_spec_schema() -> dict[str, Any]:
    """由 TaskSpec 的 Pydantic schema 生成 kunkun_run_task 的 inputSchema。

    处理步骤（计划书 6.2 节「inputSchema 由 TaskSpec 的 Pydantic schema 自动生成
    （$defs 合并，禁止字段省略隐式默认）」）：

    1. 取 TaskSpec.model_json_schema()（含每个字段的 default 与
       additionalProperties: false）；
    2. 把 $defs 里的子模型递归内联，输出无 $ref 的自包含 schema；
    3. 在顶层 description 上补一句给 AI 的使用提示。

    返回：
        dict：可直接作为 JSON Schema 下发给 MCP 客户端 / function calling 的 schema。
    """
    raw = TaskSpec.model_json_schema(mode="validation")
    defs = dict(raw.get("$defs") or {})
    inlined = _inline_schema_refs(
        {key: value for key, value in raw.items() if key != "$defs"}, defs
    )
    if not isinstance(inlined, dict):  # pragma: no cover - pydantic 不会产出非对象
        raise TypeError("TaskSpec 的 JSON Schema 必须是对象")
    description = str(inlined.get("description") or "").strip()
    extra = (
        "target 必填（url 与 urls 二选一）；其余分组可省略并使用各字段 default。"
        "未知字段会被拒绝（additionalProperties=false）。"
        "只想确认配置是否可用时请改用 kunkun_preview_task。"
    )
    inlined["description"] = f"{description} {extra}".strip()
    inlined["title"] = "TaskSpec"
    return inlined


def _object_schema(
    properties: Mapping[str, Any],
    *,
    required: Sequence[str] = (),
    description: str | None = None,
) -> dict[str, Any]:
    """构造手写的对象型 JSON Schema（统一 additionalProperties=false）。"""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": dict(properties),
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    if description:
        schema["description"] = description
    return schema


# --------------------------------------------------------------------------- #
# 工具描述（写作规范见计划书 6.2 节：何时用 / 前置 / 副作用 / 耗时量级 / 何时不要用）
# --------------------------------------------------------------------------- #

_STATUS_DESCRIPTION = """\
查看 SCOPE API 服务是否就绪：存活、队列深度、浏览器内核可解析性、设备库可读性、SQLite 可写性。
何时用：任何任务动作之前先调一次；调用失败时用来自查「是服务没起，还是参数写错了」。
前置：无（/healthz 免鉴权，但服务本身要已启动）。
副作用：无（只读探测，不启动浏览器、不消耗代理）。
耗时：<100ms 量级；ready=false 时 data 里有具体未通过的检查项。
何时不要用：想确认设备/代理是否可用时用 kunkun_list_devices / kunkun_check_proxy。"""

_PREVIEW_DESCRIPTION = """\
预演一次任务计划：返回将选中的设备、代理、目标 URL、预计耗时与告警，不创建任务。
何时用：正式创建任务前先看后跑（计划书 6.3 节「可预览」），尤其是不确定设备池/代理是否可用时。
前置：服务已启动；url 必须是 http/https。
副作用：无（不创建任务、不启动浏览器、不消耗代理流量，也不消耗随机序列）。
耗时：<300ms 量级（读设备库 + 生成计划）。
何时不要用：已经确认过配置、要真的跑任务时用 kunkun_run_task；批量多 URL 的预览请改用
kunkun_run_task 的 dry_run=true（本工具只接受单个 url）。"""

_RUN_DESCRIPTION = """\
在 SCOPE 中创建一次扫码访问任务（异步执行，立即返回 task_id）。
何时用：需要真实启动指纹浏览器访问目标地址、产出扫码/访问/出口 IP/设备结果时。
前置：先用 kunkun_server_status 确认 ready=true，再用 kunkun_preview_task 确认设备与代理；
参数结构见 inputSchema（即 TaskSpec 契约，含每个字段的默认值）。
副作用：会真实打开指纹浏览器访问外网目标，按轮次消耗代理流量；开启 automation 时消耗
视觉识别调用（受 limits.max_vision_calls 约束）。任务在服务端子进程执行，可随时用
kunkun_cancel_task 取消。
耗时：调用本身立即返回（<1s，返回 status=queued）；实际执行量级为
visits.task_count × (dwell.max_seconds + interval.max_seconds) 秒（默认约 3×(20+15)=105 秒）。
何时不要用：只想确认配置是否可用时用 kunkun_preview_task（或本工具 dry_run=true）；
不要为了试错反复创建任务，失败请先看 err_code。"""

_GET_TASK_DESCRIPTION = """\
查询任务状态与进度（只读、幂等）。
何时用：拿到 task_id 后看当前状态/阶段/已完成轮数；等待过程中当作轮询入口。
前置：已有 task_id（tsk_ 前缀）。
副作用：无（纯数据库读）。
耗时：<50ms 量级。
何时不要用：需要等到结束再用结果时用 kunkun_wait_task；需要每轮明细用 kunkun_get_results。"""

_WAIT_TASK_DESCRIPTION = """\
等待任务到达终态（succeeded/failed/cancelled/timed_out/interrupted），最长 300 秒。
何时用：创建任务后想知道结果时用本工具，避免自己写轮询循环（计划书 6.3 节「可等待」）。
前置：已有 task_id；任务通常是 queued/running。
副作用：无（内部只重复调用 kunkun_get_task 的同一只读端点）。
耗时：最长 timeout_seconds 秒；到点未结束会返回 timed_out=true + 当前状态（不是错误）。
何时不要用：不想阻塞时用 kunkun_get_task 自行轮询；只想取已完成任务的结果用 kunkun_get_results。"""

_GET_RESULTS_DESCRIPTION = """\
取任务的每轮结果最小集（4.5 节字段：target_url/landing_url、outbound_ip、visited_at、
dwell_seconds、scan_count、clicked、captcha_solved、device、user_agent、artifacts）。
何时用：任务结束（或已产生部分轮次）后取结构化结果；分页用 next_cursor。
前置：已有 task_id；结果按 visit_index 升序返回。
副作用：无（纯数据库读）。
耗时：<100ms 量级。
何时不要用：任务还在跑且想等全部结果时先用 kunkun_wait_task；要人读摘要用 kunkun_get_report。"""

_CANCEL_TASK_DESCRIPTION = """\
取消任务（幂等）：排队中的立即取消，运行中的先登记取消位再走三级取消。
何时用：任务不符合预期（参数写错、目标地址错）时尽快止损。
前置：已有 task_id。
副作用：会终止任务后续轮次并可能留下部分结果；对终态任务重复调用只会返回原状态
（already_terminal=true），不会报错。
耗时：<200ms 量级（wait=false）；wait=true 最多等取消宽限期 + 2s。
何时不要用：任务已结束（用 kunkun_get_task 看状态即可）；只是想重跑时用 HTTP 的 retry 端点。"""

_LIST_DEVICES_DESCRIPTION = """\
查看设备池统计（各模式数量、Android/iPhone 比例、平台与微信版本分布），可选返回 UA 明细。
何时用：创建任务前确认该扫码模式有多少设备、比例是否符合预期。
前置：设备库文件存在且可读。
副作用：无（只读设备库，不启动浏览器、不写文件）。
耗时：<100ms 量级；include_ua=true 时按 limit 截断（默认 50、上限 200）。
何时不要用：想看「这次任务会选中哪台设备」时用 kunkun_preview_task（它走真实分配逻辑）。"""

_CHECK_PROXY_DESCRIPTION = """\
测试代理连通性并返回出口 IP（ip:port / scheme://ip:port / http(s) 代理 API URL 三种形态）。
何时用：正式跑任务前确认代理可用、出口 IP 是否符合预期。
前置：endpoint 非空；可选 target_url 验证代理能否连到目标站点。
副作用：会向代理与目标站点发起真实网络请求（消耗少量代理流量），但不启动浏览器。
耗时：1-15s 量级（取决于代理质量与目标站点）。
何时不要用：代理连不上是业务失败（409 proxy_unreachable，data 里带结构化测试结果），
不要用本工具做高频探测（受服务端限流约束）。"""

_GET_REPORT_DESCRIPTION = """\
生成任务的人读报告摘要（文本或 JSON），组合任务详情与每轮结果，便于直接讲给用户听。
何时用：用户问「跑得怎么样」时一次拿到可直接复述的摘要（状态、轮数、出口 IP、每轮明细）。
前置：已有 task_id；format=text 返回排版好的文本，format=json 返回结构化报告。
副作用：无（内部只调用任务详情与结果两个只读端点）。
耗时：<200ms 量级。
何时不要用：需要二次加工/统计原始字段时用 kunkun_get_results（字段固定、英文键）。"""



_INSTANCE_CREATE_DESCRIPTION = """\
创建设备实例：为设备库里的某一台设备起一个独立浏览器进程 + 独立资料目录 + 独立代理，
并返回实例级 CDP 地址（需求文档 §4.1）。这是「可操控的浏览器」而不是「跑一次任务」。
何时用：AI 需要自己规划、自己点击页面（连接 CDP 或调用 kunkun_instance_act）时；
一次创建可持续操作，直到 close / TTL 到期 / 空闲回收。
前置：服务 ready=true；配额未满（全局 KUNKUN_API_MAX_INSTANCES、单 token 上限、同设备并发 1）。
副作用：真实启动 Chrome（约 1-8s），按 profile=persist 时写盘；dry_run=true 只返回启动计划。
耗时：调用来回 <1s 返回 preparing；wait_seconds=5 会同步等到 ready（上限 30s）。
何时不要用：只想跑一次扫码任务时用 kunkun_run_task（任务不占用实例配额）。"""

_INSTANCE_LIST_DESCRIPTION = """\
列出设备实例（按创建时间倒序，含已关闭的历史实例），支持状态过滤与游标分页。
何时用：不知道 instance_id 时先看有哪些实例、各自状态；或确认没有泄漏的活动实例。
前置：无（只读数据库）。
副作用：无（不启动浏览器、不消耗代理；票据不会出现在列表里）。
耗时：<100ms 量级。
何时不要用：要单实例的完整字段（设备/统计/失败原因）时用 kunkun_instance_get。"""

_INSTANCE_GET_DESCRIPTION = """\
查询单个实例的详情：状态、设备摘要、资料目录、代理摘要、CDP 元数据、统计与失败原因。
何时用：创建后轮询到 ready；或排查 failed/expired 的原因（failure.err_code / close_reason）。
前置：已有 instance_id（ins_ 前缀）。
副作用：无（只读；票据默认脱敏，只有 ticket_available）。
耗时：<50ms 量级。
何时不要用：需要可直接连的 ws 地址时用 kunkun_instance_cdp（它会带票据）。"""

_INSTANCE_CDP_DESCRIPTION = """\
取实例的 CDP 连接地址：ws_url（Playwright connect_over_cdp / Puppeteer connect 直接可用）、
http_url 与 discovery_url（只吃 baseURL 的客户端用），以及票据过期时间。
何时用：实例 ready 后需要 AI 自己通过 CDP 操作浏览器时（本工具是唯一取票据的正确入口）。
前置：实例 status=ready；token 需要 instances:cdp scope。
副作用：会签发/复用实例短时票据（默认 10 分钟）；rotate=true 立刻轮换，旧票据立即失效。
耗时：<50ms 量级。
何时不要用：不想接 CDP、只想点一下页面时用 kunkun_instance_act；票据不要写进日志或提交到仓库。"""

_INSTANCE_ACT_DESCRIPTION = """\
在实例页面上执行一次语义动作（不接 CDP 也能操作）：navigate / click / hover / type /
press / scroll / wait_for / evaluate / screenshot。
何时用：AI 只需要「打开页面、点一下、输入、滚动、取一段 DOM」时，比自建 CDP 客户端简单。
前置：实例 ready；click/hover 给 selector 或 x+y；type 给 selector+text；press 给 key；
 scroll 给 selector 或 delta_x/delta_y；wait_for 给 selector；evaluate 给 expression。
副作用：真实操作页面（会导航/点击/输入，可能触发外网请求）；每个动作都会记一条
 instance.action 事件并驱动观察台光标；type 不回显明文，evaluate 结果上限 64KB。
耗时：<300ms 量级（wait_for / navigate 取决于页面，受 timeout_ms 约束）。
何时不要用：需要批量或复杂协议级操作时用 kunkun_instance_cdp + CDP 客户端；
 只想截图时用 kunkun_instance_screenshot。"""

_INSTANCE_SCREENSHOT_DESCRIPTION = """\
对实例当前页面截图，返回 base64 图片 + 像素尺寸 + 设备视口（393x873 @2.75 这类）。
何时用：需要「看一眼页面现在长什么样」时（视觉判断、给用户展示、验证动作结果）。
前置：实例 ready。
副作用：会产生一条 instance.action（观察台时间线可见），不改变页面状态。
耗时：150-600ms 量级（取决于页面复杂度与 full_page）。
何时不要用：想拿整页 DOM 时用 kunkun_instance_act 的 evaluate；实例未就绪会返回
 instance_not_ready（先 kunkun_instance_get 确认）。"""

_INSTANCE_ACTIONS_DESCRIPTION = """\
取实例的动作时间线（最近 N 条，seq 升序）：谁在什么时间点了哪里、输入了多少字符、打开了哪个域名。
何时用：复盘 AI 做过什么；或验证刚发的动作是否真的执行（配合 seq 对齐 SSE 事件）。
前置：已有 instance_id；动作落库保留 7 天。
副作用：无（只读 instance_actions）。
耗时：<50ms 量级。
何时不要用：要看实时画面/光标请订阅 GET /api/v1/instances/{id}/events（SSE）。"""

_INSTANCE_CLOSE_DESCRIPTION = """\
释放实例：关闭浏览器、断开 CDP、吊销票据，ephemeral 资料目录整块删除（persist 保留）。
何时用：AI 操作完成后立刻释放，别让实例空占到 TTL/空闲回收（否则配额一直占着）。
前置：已有 instance_id。
副作用：该实例的 CDP 连接立即断开且不可复活；force=true 会打断正在启动的实例。
耗时：<1s 量级（优雅关闭会等进程退出，最多数秒）。
何时不要用：只是想重置页面时用 kunkun_instance_act 的 navigate（不要反复建/关实例）。"""


_BROWSER_STATUS_DESCRIPTION = """\
查看浏览器内核供给状态：两个引擎（chromium / firefox）是否可用、各自选中了哪个来源/通道/版本、
manifest 里有哪些托管安装，以及每个候选被闸门拦下的原因与告警（例如 macOS 隔离位）。
何时用：任何需要启动浏览器的动作（任务/实例）之前，确认「内核从哪来、能不能用」；
或用户问「为什么启动不了浏览器」时，一次拿到逐条原因。
前置：服务已启动；只读端点，需要 read scope（MCP 侧由调用方的 token 决定）。
副作用：无（不下载、不启动浏览器、不修改 manifest；只读候选与清单）。
耗时：<300ms 量级（本机路径枚举 + 一次 manifest 读）。
何时不要用：要真正装一个内核时用 kunkun_browser_install；要看扫码结果时用 kunkun_get_report。
本工具**不返回本机绝对路径**（与 REST 的 config:read 脱敏口径一致）。"""


_BROWSER_INSTALL_DESCRIPTION = """\
在本机初始化一个托管浏览器内核（kunkun_browser_install）：受理后立刻返回 job_id，
下载/校验/解压/登记在独立子进程里执行，不阻塞本次调用。
何时用：kunkun_browser_status 显示两个引擎都不可用，或用户明确要求「装一个浏览器」时。
前置：服务已启动；需要 admin scope；平台/架构必须在随包版本矩阵（browsers.lock.json）内。
副作用：会下载约 90–180MB 的压缩包并写入 <运行期目录>/browsers/，占用磁盘与带宽；
镜像只允许 https（内网 http 镜像须服务端显式放行）。
耗时：调用本身立即返回（<1s）；真实安装量级 1–2 分钟（百兆带宽），
用 GET /api/v1/browsers/install/{job_id} 轮询，或 subscribe /events 看进度。
何时不要用：只想看看现有内核可用性时用 kunkun_browser_status（本工具会产生实际下载）；
不要为了试错反复调用（已有安装在进行会返回 429 install_in_progress）。"""


#: MCP 层路径脱敏的占位符（与 api_service.audit 的 REDACTED_PATH 同一字形）
REDACTED_PATH: Final[str] = "<redacted-path>"

#: 本机绝对路径：POSIX 常见根 + Windows 盘符。MCP 层再做一次防御性脱敏——
#: 调用方的 token 可能带 config:read（届时 REST 会回绝对路径），但「交给模型的内容
#: 不含本机路径」是 §7.3 的硬约束，不能只靠调用方选对 token。
#: 规则刻意与 api_service.audit._ABS_PATH_RE 同口径（路径到空白为止），避免
#: 「/opt/a 是浏览器」这类说明文本被整行吞掉；本模块不 import api_service，
#: 因此这里保留一份最小副本（同一字形、同一边界）。
_ABSOLUTE_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<posix>(?:/Users|/home|/private|/var|/tmp|/opt|/usr|/srv|/root|/Applications|/Library)"
    r"/[^\s'\"<>)\],;]*)"
    r"|(?P<win>[A-Za-z]:\\[^\s'\"<>)\],;]*)"
)


#: 中文标点：路径正则的边界是空白，而机读 reason 常紧贴中文冒号
#: （例如 ".../firefox：not_playwright_build"），不先在这里切段会把 reason 一起吞掉。
_PATH_STOP_PUNCT: Final[frozenset[str]] = frozenset("：（）「」【】、，。；！？")


def _redact_paths(text: str) -> str:
    """把字符串里的本机绝对路径替换成 <redacted-path>（其余内容原样保留）。

    先按中文标点切段再替换：路径本身几乎不会含中文标点，但紧跟在路径后的
    reason / 说明常以「：」「（」开头；不切段就会把「not_playwright_build」
    这类机读值一起吞掉，AI 反而看不懂「为什么没有」。
    """
    if not text:
        return text
    parts = re.split(r"([：（）「」【】、，。；！？])", text)
    return "".join(
        part if part in _PATH_STOP_PUNCT else _ABSOLUTE_PATH_RE.sub(REDACTED_PATH, part)
        for part in parts
    )


def _strip_browser_paths(data: Any) -> Any:
    """递归剥掉浏览器状态里的本机路径与人读 detail（MCP 客户端不需要，也不该拿到）。

    两层处理：
    1. 结构层：删掉 path / detail 键（候选、install、lock 都有）；
    2. 文本层：对剩下的字符串做绝对路径替换 —— explanation / message 这类人读文本
       里可能内嵌路径（例如「候选全部被闸门拦下：system stable … /opt/browser/chrome」），
       只删键挡不住。
    """
    if isinstance(data, Mapping):
        return {
            str(key): _strip_browser_paths(value)
            for key, value in data.items()
            if key not in {"path", "detail"}
        }
    if isinstance(data, (list, tuple)):
        return [_strip_browser_paths(item) for item in data]
    if isinstance(data, str):
        return _redact_paths(data)
    return data


# --------------------------------------------------------------------------- #
# 一次工具调用的上下文：参数读取 + HTTP 映射
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _Failure:
    """一次 HTTP 调用的失败描述（由 _CallContext.call 转成 ToolResult）。"""

    err_code: str
    message: str
    hint: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)
    status_code: int | None = None
    request_id: str | None = None

    @classmethod
    def from_envelope(cls, envelope: Mapping[str, Any], status: int) -> _Failure:
        """把错误信封转成 _Failure（保留 API 的字段级 data）。"""
        raw_data = envelope.get("data")
        return cls(
            err_code=str(envelope.get("err_code") or _fallback_err_code(status)),
            message=str(envelope.get("message") or f"HTTP {status}"),
            data=dict(raw_data) if isinstance(raw_data, Mapping) else {},
            status_code=status,
            request_id=_optional_str(envelope.get("request_id")),
        )


@dataclass(frozen=True, slots=True)
class _Outcome:
    """一次 HTTP 调用的结果视图：成功带信封，失败带已归一化的 ToolResult。"""

    envelope: dict[str, Any] | None = None
    result: ToolResult | None = None
    status_code: int | None = None

    @property
    def failed(self) -> bool:
        """是否失败（失败时 result 即最终返回值）。"""
        return self.result is not None

    @property
    def payload(self) -> dict[str, Any]:
        """返回信封（失败时为调用方不会用到的空 dict）。"""
        return self.envelope or {}


@dataclass(slots=True)
class _CallContext:
    """一次工具调用的上下文：参数 + HTTP 客户端 + 可注入时钟。"""

    tool: ToolDefinition
    arguments: Mapping[str, Any]
    client: Any
    timeout: float | None
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]
    calls: list[str] = field(default_factory=list)

    # ------------------------------ 参数读取 ------------------------------ #

    def arg_str(
        self,
        key: str,
        *,
        required: bool = False,
        default: str | None = None,
        max_length: int | None = None,
    ) -> str | None:
        """读取字符串参数（数字标量按字符串接受，空白视为未传）。"""
        raw = self.arguments.get(key)
        if raw is None:
            if required:
                raise _ArgumentError(key, "该参数必填")
            return default
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            raise _ArgumentError(key, "必须是字符串")
        text = str(raw).strip()
        if not text:
            if required:
                raise _ArgumentError(key, "不能为空字符串")
            return default
        if max_length is not None and len(text) > max_length:
            raise _ArgumentError(key, f"长度不能超过 {max_length} 个字符")
        return text

    def arg_task_id(self, key: str = "task_id") -> str:
        """读取并校验任务 ID（只允许字母/数字/下划线/短横线，避免拼出别的路径）。"""
        value = self.arg_str(key, required=True, max_length=MAX_ID_LENGTH)
        assert value is not None
        if not _TASK_ID_PATTERN.match(value):
            raise _ArgumentError(
                key,
                "任务 ID 只允许字母、数字、下划线与短横线",
                hint="task_id 形如 tsk_01jb8q2m4x",
            )
        return value

    def arg_instance_id(self, key: str = "instance_id") -> str:
        """读取并校验实例 ID（只允许字母/数字/下划线/短横线，避免拼出别的路径）。"""
        value = self.arg_str(key, required=True, max_length=MAX_ID_LENGTH)
        assert value is not None
        if not _INSTANCE_ID_PATTERN.match(value):
            raise _ArgumentError(
                key,
                "实例 ID 只允许字母、数字、下划线与短横线",
                hint="instance_id 形如 ins_01jg8xk2（由 kunkun_instance_create 返回）",
            )
        return value

    def arg_int(
        self,
        key: str,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
        default: int | None = None,
    ) -> int | None:
        """读取整数参数（接受 "25" 这类数字字符串，拒绝 2.5 这类带小数的取值）。"""
        raw = self.arguments.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return default
        if isinstance(raw, bool):
            raise _ArgumentError(key, "必须是整数")
        if isinstance(raw, int):
            value = raw
        elif isinstance(raw, float):
            if raw != int(raw):
                raise _ArgumentError(key, "必须是整数")
            value = int(raw)
        else:
            try:
                value = int(str(raw).strip())
            except (TypeError, ValueError):
                raise _ArgumentError(key, "必须是整数") from None
        _check_range(key, value, minimum, maximum)
        return value

    def arg_float(
        self,
        key: str,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
        default: float | None = None,
    ) -> float | None:
        """读取数字参数（接受 "2.5" 这类数字字符串）。"""
        raw = self.arguments.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return default
        if isinstance(raw, bool):
            raise _ArgumentError(key, "必须是数字")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise _ArgumentError(key, "必须是数字") from None
        _check_range(key, value, minimum, maximum)
        return value

    def arg_bool(self, key: str, *, default: bool = False) -> bool:
        """读取布尔参数（接受 true/false/1/0/yes/no 等常见写法）。"""
        raw = self.arguments.get(key)
        if raw is None:
            return default
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)) and raw in (0, 1):
            return bool(raw)
        if isinstance(raw, str):
            text = raw.strip().lower()
            if text in {"true", "1", "yes", "y", "on"}:
                return True
            if text in {"false", "0", "no", "n", "off", ""}:
                return False
        raise _ArgumentError(key, "必须是布尔值（true/false）")

    def arg_choice(
        self, key: str, choices: Sequence[str], *, default: str | None = None
    ) -> str | None:
        """读取枚举参数（大小写与首尾空白不敏感）。"""
        raw = self.arguments.get(key)
        if raw is None:
            return default
        if not isinstance(raw, str):
            raise _ArgumentError(key, "必须是字符串")
        text = raw.strip().lower()
        if not text:
            return default
        if text not in choices:
            raise _ArgumentError(
                key,
                f"取值必须是 {'/'.join(choices)} 之一",
                hint=f"可用取值：{', '.join(choices)}",
            )
        return text

    # ------------------------------ HTTP 映射 ------------------------------ #

    def call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> _Outcome:
        """发起一次请求；返回 _Outcome（失败时 result 已是可返回的 ToolResult）。"""
        entry = f"{method} {path}"
        self.calls.append(entry)
        request_kwargs: dict[str, Any] = {}
        if params:
            request_kwargs["params"] = dict(params)
        if body is not None:
            request_kwargs["json"] = dict(body)
        if self.timeout is not None:
            request_kwargs["timeout"] = self.timeout
        try:
            response = self.client.request(method, path, **request_kwargs)
        except httpx.HTTPError as exc:
            logger.warning(
                "MCP 工具 {} 请求失败: {} -> {}: {}",
                self.tool.name,
                entry,
                type(exc).__name__,
                exc,
            )
            return _Outcome(
                result=self.failure_result(
                    _Failure(
                        err_code=TRANSPORT_ERR_CODE,
                        message=(
                            f"无法连接 SCOPE API 服务：{type(exc).__name__}：{exc}"
                        ),
                        hint=(
                            "请先启动服务（uv run python -m api_service.run）"
                            "并确认 base_url 指向 http://127.0.0.1:8787"
                        ),
                    )
                )
            )
        except Exception as exc:  # noqa: BLE001 - HTTP 客户端自身异常也要变成可读结果
            logger.exception("MCP 工具 {} 调用异常: {}", self.tool.name, entry)
            return _Outcome(
                result=self.failure_result(
                    _Failure(
                        err_code=ErrCode.INTERNAL_ERROR.value,
                        message=f"工具执行异常：{type(exc).__name__}：{exc}",
                        hint="请查看 MCP 服务端 stderr 日志；如持续失败请重启服务",
                    )
                )
            )

        status = int(getattr(response, "status_code", 0) or 0)
        envelope = _parse_envelope(response)
        if envelope is None:
            preview = _response_text_preview(response)
            suffix = f"：{preview}" if preview else ""
            return _Outcome(
                result=self.failure_result(
                    _Failure(
                        err_code=_fallback_err_code(status),
                        message=f"服务返回了非 JSON 信封（HTTP {status}）{suffix}",
                        hint=(
                            "请确认 base_url 指向 SCOPE API 服务根地址"
                            "（例如 http://127.0.0.1:8787），且中间没有反向代理改写响应"
                        ),
                        status_code=status,
                    )
                ),
                status_code=status,
            )
        if 200 <= status < 300 and envelope.get("code") == 0:
            return _Outcome(envelope=envelope, status_code=status)
        return _Outcome(
            result=self.failure_result(_Failure.from_envelope(envelope, status)),
            status_code=status,
        )

    def success(
        self,
        outcome: _Outcome,
        *,
        data: Any = _UNSET,
        message: str | None = None,
    ) -> ToolResult:
        """用成功的 _Outcome 构造 ToolResult（可覆盖 data / message）。"""
        envelope = outcome.payload
        return ToolResult(
            tool=self.tool.name,
            ok=True,
            message=str(message or envelope.get("message") or "ok"),
            data=envelope.get("data") if data is _UNSET else data,
            status_code=outcome.status_code,
            err_code=None,
            request_id=_optional_str(envelope.get("request_id")),
            calls=tuple(self.calls),
        )

    def failure_result(self, failure: _Failure) -> ToolResult:
        """把失败描述转成 ToolResult（把 hint / http_status 补进 data）。"""
        data = dict(failure.data)
        if failure.hint is not None:
            data.setdefault("hint", failure.hint)
        if failure.status_code is not None:
            data.setdefault("http_status", failure.status_code)
        return ToolResult(
            tool=self.tool.name,
            ok=False,
            message=failure.message,
            data=data,
            status_code=failure.status_code,
            err_code=failure.err_code,
            request_id=failure.request_id,
            calls=tuple(self.calls),
        )

    def invalid_spec(self, error: TaskError) -> ToolResult:
        """把本地预检失败（pydantic ValidationError）转成 invalid_spec 结果。"""
        return ToolResult(
            tool=self.tool.name,
            ok=False,
            message=error.message,
            data=error.to_data(),
            status_code=None,
            err_code=error.code.value,
            calls=tuple(self.calls),
        )


def _check_range(
    key: str, value: float, minimum: float | None, maximum: float | None
) -> None:
    """校验数值范围，越界时抛 _ArgumentError（带可执行的修正提示）。"""
    if minimum is not None and value < minimum:
        raise _ArgumentError(
            key, f"必须 >= {minimum}", hint=f"{key} 的最小值是 {minimum}"
        )
    if maximum is not None and value > maximum:
        raise _ArgumentError(
            key, f"必须 <= {maximum}", hint=f"{key} 的最大值是 {maximum}"
        )


def _optional_str(value: Any) -> str | None:
    """把任意值转成可选字符串（None/空 → None）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_envelope(response: Any) -> dict[str, Any] | None:
    """解析响应体里的统一信封；非 JSON / 非信封形状返回 None。"""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应按「非信封」处理
        return None
    if isinstance(body, Mapping) and "code" in body and "err_code" in body:
        return dict(body)
    return None


def _response_text_preview(response: Any) -> str:
    """截取非信封响应正文（单行、去空白、限长），便于 AI 判断打到了什么地址。"""
    try:
        text = str(getattr(response, "text", "") or "")
    except Exception:  # noqa: BLE001 - 读取正文失败不影响错误分类
        return ""
    return " ".join(text.split())[:_PREVIEW_LIMIT]


def _fallback_err_code(status: int | None) -> str:
    """把 HTTP 状态码兜底映射成稳定错误码（仅用于「没拿到信封」的场景）。"""
    if not status:
        return TRANSPORT_ERR_CODE
    code = int(status)
    mapped = _STATUS_ERR_CODE_FALLBACK.get(code)
    if mapped:
        return mapped
    return ErrCode.INTERNAL_ERROR.value if code >= 500 else ErrCode.INVALID_SPEC.value


def _quote_segment(value: str) -> str:
    """URL 编码一个路径段（防注入斜杠/点号拼出别的路径）。"""
    return quote(value, safe="")


# --------------------------------------------------------------------------- #
# TaskSpec 本地预检
# --------------------------------------------------------------------------- #


def _validate_spec(
    ctx: _CallContext, payload: Mapping[str, Any]
) -> tuple[TaskSpec | None, ToolResult | None]:
    """用 TaskSpec 做本地预检；失败返回 invalid_spec 结果（不发任何请求）。"""
    try:
        spec = TaskSpec.model_validate(dict(payload))
    except ValidationError as exc:
        error = TaskError.from_validation_error(
            exc, message="任务参数校验失败（本地预检，未发起 HTTP 请求）"
        )
        logger.info(
            "MCP 工具 {} 本地预检失败: fields={}",
            ctx.tool.name,
            [item.field for item in error.fields],
        )
        return None, ctx.invalid_spec(error)
    return spec, None


# --------------------------------------------------------------------------- #
# 工具处理器
# --------------------------------------------------------------------------- #


def _tool_server_status(ctx: _CallContext) -> ToolResult:
    """kunkun_server_status：GET /healthz。"""
    outcome = ctx.call("GET", HEALTHZ_PATH)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_preview_task(ctx: _CallContext) -> ToolResult:
    """kunkun_preview_task：扁平参数 → TaskSpec → POST /tasks/preview。"""
    url = ctx.arg_str("url", required=True, max_length=2048)
    scan_mode = ctx.arg_choice("scan_mode", SCAN_MODES, default="wechat")
    task_count = ctx.arg_int("task_count", minimum=1, maximum=20, default=1)
    android_ratio = ctx.arg_float(
        "android_ratio", minimum=0.0, maximum=1.0, default=0.5
    )
    proxy = ctx.arg_str("proxy", max_length=256)
    no_proxy = ctx.arg_bool("no_proxy", default=False)

    payload: dict[str, Any] = {
        "target": {"url": url},
        "scan_mode": scan_mode,
        "visits": {"task_count": task_count},
        "device": {"android_ratio": android_ratio},
    }
    if proxy:
        payload["proxy"] = {"normal": proxy, "no_proxy": bool(no_proxy)}
    elif no_proxy:
        payload["proxy"] = {"no_proxy": True}

    spec, error = _validate_spec(ctx, payload)
    if error is not None:
        return error
    assert spec is not None
    outcome = ctx.call(
        "POST", f"{API_PREFIX}/tasks/preview", body=spec.model_dump(mode="json")
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_run_task(ctx: _CallContext) -> ToolResult:
    """kunkun_run_task：arguments 即 TaskSpec → POST /tasks。"""
    spec, error = _validate_spec(ctx, ctx.arguments)
    if error is not None:
        return error
    assert spec is not None
    outcome = ctx.call(
        "POST", f"{API_PREFIX}/tasks", body=spec.model_dump(mode="json")
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_get_task(ctx: _CallContext) -> ToolResult:
    """kunkun_get_task：GET /tasks/{task_id}。"""
    task_id = ctx.arg_task_id()
    outcome = ctx.call("GET", f"{API_PREFIX}/tasks/{_quote_segment(task_id)}")
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_wait_task(ctx: _CallContext) -> ToolResult:
    """kunkun_wait_task：轮询 GET /tasks/{task_id} 直到终态或超时。"""
    task_id = ctx.arg_task_id()
    timeout_seconds = ctx.arg_int(
        "timeout_seconds",
        minimum=1,
        maximum=MAX_WAIT_TASK_SECONDS,
        default=DEFAULT_WAIT_TASK_SECONDS,
    )
    interval = ctx.arg_float(
        "poll_interval_seconds",
        minimum=MIN_POLL_INTERVAL_SECONDS,
        maximum=30.0,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
    )
    assert timeout_seconds is not None and interval is not None
    path = f"{API_PREFIX}/tasks/{_quote_segment(task_id)}"
    started = ctx.monotonic()
    polls = 0
    while True:
        outcome = ctx.call("GET", path)
        if outcome.failed:
            return outcome.result  # type: ignore[return-value]
        detail = outcome.payload.get("data") or {}
        polls += 1
        status = str(detail.get("status") or "")
        elapsed = max(0.0, ctx.monotonic() - started)
        if status in TERMINAL_STATUS_VALUES:
            return ctx.success(
                outcome,
                data={
                    "task": detail,
                    "task_id": str(detail.get("task_id") or task_id),
                    "status": status,
                    "terminal": True,
                    "timed_out": False,
                    "polls": polls,
                    "waited_seconds": int(round(elapsed)),
                },
                message=f"任务已到终态：{status}",
            )
        if elapsed >= timeout_seconds:
            return ctx.success(
                outcome,
                data={
                    "task": detail,
                    "task_id": str(detail.get("task_id") or task_id),
                    "status": status,
                    "terminal": False,
                    "timed_out": True,
                    "polls": polls,
                    "waited_seconds": int(round(elapsed)),
                },
                message=(
                    f"等待 {timeout_seconds}s 仍未到终态（当前 {status}）；"
                    "可继续用 kunkun_wait_task 或 kunkun_get_task 轮询"
                ),
            )
        ctx.sleep(min(interval, max(0.0, timeout_seconds - elapsed)))


def _tool_get_results(ctx: _CallContext) -> ToolResult:
    """kunkun_get_results：GET /tasks/{task_id}/results。"""
    task_id = ctx.arg_task_id()
    limit = ctx.arg_int("limit", minimum=1, maximum=MAX_PAGE_LIMIT, default=50)
    cursor = ctx.arg_int("cursor", minimum=0, default=0)
    params: dict[str, Any] = {"limit": limit}
    if cursor:
        params["cursor"] = cursor
    outcome = ctx.call(
        "GET",
        f"{API_PREFIX}/tasks/{_quote_segment(task_id)}/results",
        params=params,
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_cancel_task(ctx: _CallContext) -> ToolResult:
    """kunkun_cancel_task：POST /tasks/{task_id}/cancel（幂等）。"""
    task_id = ctx.arg_task_id()
    wait = ctx.arg_bool("wait", default=False)
    outcome = ctx.call(
        "POST",
        f"{API_PREFIX}/tasks/{_quote_segment(task_id)}/cancel",
        params={"wait": "true" if wait else "false"},
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_list_devices(ctx: _CallContext) -> ToolResult:
    """kunkun_list_devices：GET /devices/stats（可选 UA 明细）。"""
    scan_mode = ctx.arg_choice("scan_mode", SCAN_MODES, default=None)
    include_ua = ctx.arg_bool("include_ua", default=False)
    limit = ctx.arg_int("limit", minimum=1, maximum=MAX_PAGE_LIMIT, default=None)
    params: dict[str, Any] = {}
    if scan_mode:
        params["mode"] = scan_mode
    if include_ua:
        params["include"] = "ua"
    if limit is not None:
        params["limit"] = limit
    outcome = ctx.call("GET", f"{API_PREFIX}/devices/stats", params=params)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_check_proxy(ctx: _CallContext) -> ToolResult:
    """kunkun_check_proxy：POST /proxies/test。"""
    endpoint = ctx.arg_str("endpoint", required=True, max_length=256)
    target_url = ctx.arg_str("target_url", max_length=2048)
    assert endpoint is not None
    body: dict[str, Any] = {"endpoint": endpoint}
    if target_url:
        body["target_url"] = target_url
    outcome = ctx.call("POST", f"{API_PREFIX}/proxies/test", body=body)
    if outcome.failed:
        # 409 proxy_unreachable 是结构化失败：data 里带 outbound_ip/latency_ms，原样返回
        return outcome.result  # type: ignore[return-value]
    return ctx.success(outcome)


def _tool_get_report(ctx: _CallContext) -> ToolResult:
    """kunkun_get_report：组合任务详情 + 结果，渲染人读摘要（text / json）。"""
    task_id = ctx.arg_task_id()
    report_format = ctx.arg_choice("format", ("text", "json"), default="text")
    path = f"{API_PREFIX}/tasks/{_quote_segment(task_id)}"

    detail_outcome = ctx.call("GET", path)
    if detail_outcome.failed:
        return detail_outcome.result  # type: ignore[return-value]
    detail = detail_outcome.payload.get("data") or {}

    results_outcome = ctx.call(
        "GET", f"{path}/results", params={"limit": MAX_PAGE_LIMIT}
    )
    if results_outcome.failed:
        return results_outcome.result  # type: ignore[return-value]
    results_payload = results_outcome.payload.get("data") or {}
    results = [
        item
        for item in (results_payload.get("results") or [])
        if isinstance(item, Mapping)
    ]
    total = int(results_payload.get("total") or len(results))

    if report_format == "json":
        return ctx.success(
            results_outcome,
            data={
                "format": "json",
                "task_id": str(detail.get("task_id") or task_id),
                "status": str(detail.get("status") or ""),
                "results_returned": len(results),
                "results_total": total,
                "report": {"task": detail, "results": results},
            },
            message="报告摘要（JSON）",
        )
    text = _render_report_text(detail, results)
    return ctx.success(
        results_outcome,
        data={
            "format": "text",
            "task_id": str(detail.get("task_id") or task_id),
            "status": str(detail.get("status") or ""),
            "results_returned": len(results),
            "results_total": total,
            "text": text,
        },
        message="报告摘要（文本）",
    )


# --------------------------------------------------------------------------- #
# 设备实例工具（8 个）：薄映射到 /api/v1/instances*（需求文档 2026-11-26 §5.7）
#
# 铁律：本层不直连 InstanceManager、不复刻业务规则（配额/设备锁/TTL/票据/租约
# 全部由 /api/v1 判定），只做「扁平参数 -> REST 请求 -> 最小集结果」的映射。
# --------------------------------------------------------------------------- #

#: 实例视图里对外暴露的最小集字段（links / stats / clients 留给 REST 详情页）
_INSTANCE_VIEW_KEYS: Final[tuple[str, ...]] = (
    "instance_id",
    "status",
    "engine",
    "driver",
    "headless",
    "mode",
    "device",
    "profile",
    "proxy",
    "cdp",
    "overlay",
    "created_at",
    "ready_at",
    "last_active_at",
    "expires_at",
    "closed_at",
    "close_reason",
    "failure",
    "tags",
)

#: 语义动作的扁平参数白名单（与 POST /instances/{id}/actions 的字段一一对应）
_ACTION_STR_KEYS: Final[tuple[str, ...]] = (
    "url",
    "selector",
    "text",
    "key",
    "expression",
    "label",
    "wait_until",
    "state",
)
#: 语义动作的数值参数
_ACTION_FLOAT_KEYS: Final[tuple[str, ...]] = ("x", "y", "delta_x", "delta_y")
#: 语义动作的布尔参数
_ACTION_BOOL_KEYS: Final[tuple[str, ...]] = ("clear", "await_promise", "full_page")
#: 每个动作的必填参数（本地预检，避免白跑一次 HTTP；字段名与 REST 完全一致）
_ACTION_REQUIRED: Final[dict[str, tuple[str, ...]]] = {
    "navigate": ("url",),
    "type": ("selector", "text"),
    "press": ("key",),
    "wait_for": ("selector",),
    "evaluate": ("expression",),
}


def _instance_path(instance_id: str, suffix: str = "") -> str:
    """实例相关路径：instance_id 已过安全字符集校验，再统一做 URL 编码。"""
    return f"{API_PREFIX}/instances/{_quote_segment(instance_id)}{suffix}"


def _instance_view(data: Mapping[str, Any]) -> dict[str, Any]:
    """从 REST 实例对象里取最小集（保留 raw 结构，缺字段不补 null）。"""
    return {key: data[key] for key in _INSTANCE_VIEW_KEYS if key in data}


def _instance_list_item(data: Mapping[str, Any]) -> dict[str, Any]:
    """列表项最小集：AI 用来挑实例；完整信息用 kunkun_instance_get。"""
    item: dict[str, Any] = {
        key: data[key]
        for key in ("instance_id", "status", "created_at", "expires_at", "last_active_at", "close_reason")
        if key in data
    }
    device = data.get("device")
    if isinstance(device, Mapping):
        item["device"] = {
            key: device[key]
            for key in ("device_id", "model", "platform", "group")
            if key in device
        }
    item["mode"] = data.get("mode")
    cdp = data.get("cdp")
    if isinstance(cdp, Mapping) and cdp.get("mode"):
        item["cdp_mode"] = cdp.get("mode")
    return item


def _action_body(ctx: _CallContext) -> dict[str, Any]:
    """把扁平的 act 入参整理成 REST 请求体，并按动作做本地必填校验。"""
    action = ctx.arg_choice("action", INSTANCE_ACTIONS, default=None)
    if action is None:
        raise _ArgumentError(
            "action",
            "该参数必填",
            hint="可用取值：" + ", ".join(INSTANCE_ACTIONS),
        )
    body: dict[str, Any] = {"action": action}
    for key in _ACTION_STR_KEYS:
        value = ctx.arg_str(key, max_length=2048)
        if value is not None:
            body[key] = value
    for key in _ACTION_FLOAT_KEYS:
        number = ctx.arg_float(key)
        if number is not None:
            body[key] = number
    for key in _ACTION_BOOL_KEYS:
        if key in ctx.arguments:
            body[key] = ctx.arg_bool(key)
    timeout_ms = ctx.arg_int("timeout_ms", minimum=1, maximum=600_000)
    if timeout_ms is not None:
        body["timeout_ms"] = timeout_ms
    quality = ctx.arg_int("quality", minimum=1, maximum=100)
    if quality is not None:
        body["quality"] = quality
    image_format = ctx.arg_choice("format", ("png", "jpeg"), default=None)
    if image_format is not None:
        body["format"] = image_format

    missing = [key for key in _ACTION_REQUIRED.get(action, ()) if not body.get(key)]
    if missing:
        raise _ArgumentError(
            missing[0],
            f"动作 {action} 需要该参数",
            hint="该动作必填：" + "、".join(_ACTION_REQUIRED[action]),
        )
    if action in {"click", "hover"} and not (
        body.get("selector") or ("x" in body and "y" in body)
    ):
        raise _ArgumentError(
            "selector",
            "click/hover 需要 selector 或 x+y",
            hint="给 selector（元素中心点）或同时给 x 与 y（视口 CSS 像素）",
        )
    if action == "scroll" and not (
        body.get("selector") or body.get("delta_x") or body.get("delta_y")
    ):
        raise _ArgumentError(
            "delta_y",
            "scroll 需要 selector 或 delta_x/delta_y",
            hint="滚到元素给 selector；滚轮给 delta_x/delta_y（CSS 像素）",
        )
    return body


def _tool_instance_create(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_create：扁平参数 → POST /instances（?wait= 同步等就绪）。"""
    mode = ctx.arg_choice("mode", SCAN_MODES, default="wechat")
    device_id = ctx.arg_str("device_id", max_length=MAX_ID_LENGTH)
    proxy = ctx.arg_str("proxy", max_length=256)
    headless = ctx.arg_bool("headless", default=True)
    profile = ctx.arg_choice("profile", INSTANCE_PROFILES, default="ephemeral")
    overlay = ctx.arg_choice("overlay", INSTANCE_OVERLAYS, default="viewer")
    ttl_seconds = ctx.arg_int("ttl_seconds", minimum=30, maximum=7200, default=900)
    dry_run = ctx.arg_bool("dry_run", default=False)
    wait_seconds = ctx.arg_float(
        "wait_seconds", minimum=0.0, maximum=MAX_INSTANCE_WAIT_SECONDS, default=0.0
    )

    device: dict[str, Any] = {"mode": mode}
    if device_id:
        device["id"] = device_id
    body: dict[str, Any] = {
        "device": device,
        "browser": {"headless": headless, "profile": profile},
        "overlay": {"mode": overlay},
        "ttl_seconds": ttl_seconds,
        "dry_run": dry_run,
    }
    if proxy:
        body["proxy"] = {"endpoint": proxy}
    params: dict[str, Any] | None = None
    if wait_seconds:
        params = {"wait": wait_seconds}
    outcome = ctx.call("POST", f"{API_PREFIX}/instances", params=params, body=body)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    if not isinstance(data, Mapping):
        data = {}
    if bool(data.get("dry_run")):
        return ctx.success(
            outcome,
            data={
                "dry_run": True,
                "device": data.get("device"),
                "plan": data.get("plan"),
                "cdp": data.get("cdp"),
            },
            message="启动计划（dry_run：未启动浏览器、未占配额）",
        )
    view = _instance_view(data)
    if view.get("status") != "ready" and wait_seconds:
        message = f"实例仍在 {view.get('status')}，可继续用 kunkun_instance_get 轮询"
    elif view.get("status") == "ready":
        message = "实例已就绪，可用 kunkun_instance_cdp 取 ws 地址"
    else:
        message = f"实例已创建（status={view.get('status')}）"
    return ctx.success(outcome, data=view, message=message)


def _tool_instance_list(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_list：GET /instances（status 过滤 + 游标分页）。"""
    status = ctx.arg_str("status", max_length=128)
    limit = ctx.arg_int(
        "limit",
        minimum=1,
        maximum=MAX_INSTANCE_LIST_LIMIT,
        default=DEFAULT_INSTANCE_LIST_LIMIT,
    )
    cursor = ctx.arg_str("cursor", max_length=64)
    params: dict[str, Any] = {"limit": limit}
    if status:
        params["status"] = status
    if cursor:
        params["cursor"] = cursor
    outcome = ctx.call("GET", f"{API_PREFIX}/instances", params=params)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    payload = outcome.payload.get("data") or {}
    raw_items = payload.get("items") if isinstance(payload, Mapping) else None
    items = [
        _instance_list_item(item)
        for item in (raw_items or [])
        if isinstance(item, Mapping)
    ]
    return ctx.success(
        outcome,
        data={
            "items": items,
            "count": len(items),
            "next_cursor": payload.get("next_cursor") if isinstance(payload, Mapping) else None,
        },
        message=f"{len(items)} 个实例",
    )


def _tool_instance_get(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_get：GET /instances/{id}（票据默认脱敏）。"""
    instance_id = ctx.arg_instance_id()
    outcome = ctx.call("GET", _instance_path(instance_id))
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    view = _instance_view(data if isinstance(data, Mapping) else {})
    return ctx.success(outcome, data=view, message=str(view.get("status") or "ok"))


def _tool_instance_cdp(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_cdp：GET /instances/{id}/cdp（可 rotate 轮换票据）。"""
    instance_id = ctx.arg_instance_id()
    rotate = ctx.arg_bool("rotate", default=False)
    params: dict[str, Any] | None = {"rotate": "true"} if rotate else None
    outcome = ctx.call("GET", _instance_path(instance_id, "/cdp"), params=params)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    cdp = data.get("cdp") if isinstance(data, Mapping) else None
    block = dict(cdp) if isinstance(cdp, Mapping) else {}
    return ctx.success(
        outcome,
        data={
            "instance_id": instance_id,
            "status": data.get("status") if isinstance(data, Mapping) else None,
            "cdp": block,
        },
        message=(
            "CDP 地址已返回：直接用 ws_url 连接（Playwright connect_over_cdp / "
            "Puppeteer connect）；票据短时有效，实例关闭即失效"
        ),
    )


def _tool_instance_act(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_act：POST /instances/{id}/actions（9 种语义动作）。"""
    instance_id = ctx.arg_instance_id()
    body = _action_body(ctx)
    outcome = ctx.call(
        "POST", _instance_path(instance_id, "/actions"), body=body
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    result = dict(data) if isinstance(data, Mapping) else {}
    result.setdefault("instance_id", instance_id)
    result.setdefault("action", body["action"])
    return ctx.success(
        outcome, data=result, message=f"动作 {body['action']} 已执行"
    )


def _tool_instance_screenshot(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_screenshot：POST /instances/{id}/screenshot。"""
    instance_id = ctx.arg_instance_id()
    image_format = ctx.arg_choice("format", ("png", "jpeg"), default="png")
    quality = ctx.arg_int("quality", minimum=1, maximum=100)
    full_page = ctx.arg_bool("full_page", default=False)
    body: dict[str, Any] = {"format": image_format, "full_page": full_page}
    if quality is not None:
        body["quality"] = quality
    outcome = ctx.call(
        "POST", _instance_path(instance_id, "/screenshot"), body=body
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    result = dict(data) if isinstance(data, Mapping) else {}
    width = result.get("width")
    height = result.get("height")
    return ctx.success(
        outcome,
        data=result,
        message=f"截图完成（{width}x{height} {image_format}）",
    )


def _tool_instance_actions(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_actions：GET /instances/{id}/actions（动作时间线）。"""
    instance_id = ctx.arg_instance_id()
    limit = ctx.arg_int(
        "limit",
        minimum=1,
        maximum=MAX_INSTANCE_ACTION_LIMIT,
        default=DEFAULT_INSTANCE_ACTION_LIMIT,
    )
    outcome = ctx.call(
        "GET", _instance_path(instance_id, "/actions"), params={"limit": limit}
    )
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    raw_items = data.get("items") if isinstance(data, Mapping) else None
    items = []
    for item in raw_items or []:
        if not isinstance(item, Mapping):
            continue
        items.append(
            {
                key: item[key]
                for key in ("seq", "at", "source", "kind", "x", "y", "label", "method")
                if key in item
            }
        )
    return ctx.success(
        outcome,
        data={"instance_id": instance_id, "items": items, "count": len(items)},
        message=f"{len(items)} 条动作",
    )


def _tool_instance_close(ctx: _CallContext) -> ToolResult:
    """kunkun_instance_close：DELETE /instances/{id}（?force=true 强杀）。"""
    instance_id = ctx.arg_instance_id()
    force = ctx.arg_bool("force", default=False)
    params: dict[str, Any] | None = {"force": "true"} if force else None
    outcome = ctx.call("DELETE", _instance_path(instance_id), params=params)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    view = _instance_view(data if isinstance(data, Mapping) else {})
    return ctx.success(
        outcome,
        data={
            "instance_id": instance_id,
            "status": view.get("status"),
            "close_reason": view.get("close_reason"),
            "closed_at": view.get("closed_at"),
        },
        message=f"实例已释放（{view.get('status')}）",
    )


def _tool_browser_status(ctx: _CallContext) -> ToolResult:
    """kunkun_browser_status：GET /browsers（剥掉本机路径与 detail）。"""
    outcome = ctx.call("GET", f"{API_PREFIX}/browsers")
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    payload = outcome.payload.get("data")
    data = _strip_browser_paths(payload) if isinstance(payload, Mapping) else payload
    engines = []
    if isinstance(data, Mapping):
        engines = [
            {
                "engine": item.get("engine"),
                "available": item.get("available"),
                "selected": item.get("selected"),
                "reason": item.get("reason"),
                "explanation": item.get("explanation"),
                "warnings": item.get("warnings"),
                "installs": item.get("installs"),
            }
            for item in (data.get("engines") or [])
            if isinstance(item, Mapping)
        ]
    return ctx.success(
        outcome,
        data=data,
        message=(
            "浏览器内核状态："
            + "、".join(
                f"{item['engine']}={'可用' if item.get('available') else '不可用'}"
                for item in engines
            )
            if engines
            else "浏览器内核状态"
        ),
    )


def _tool_browser_install(ctx: _CallContext) -> ToolResult:
    """kunkun_browser_install：POST /browsers/install（返回 job_id，异步安装）。"""
    engine = ctx.arg_choice("engine", ("chromium", "firefox"), default="chromium")
    source = ctx.arg_choice("source", ("managed",), default="managed")
    version = ctx.arg_str("version", max_length=64)
    mirror = ctx.arg_str("mirror", max_length=512)
    offline_dir = ctx.arg_str("offline_dir", max_length=1024)
    body: dict[str, Any] = {"engine": engine, "source": source}
    if version:
        body["version"] = version
    if mirror:
        body["mirror"] = mirror
    if offline_dir:
        body["offline_dir"] = offline_dir
    outcome = ctx.call("POST", f"{API_PREFIX}/browsers/install", body=body)
    if outcome.failed:
        return outcome.result  # type: ignore[return-value]
    data = outcome.payload.get("data") or {}
    job_id = data.get("job_id") if isinstance(data, Mapping) else None
    return ctx.success(
        outcome,
        message=(
            f"安装任务已受理：{job_id}（用 GET /api/v1/browsers/install/{job_id} 轮询）"
            if job_id
            else "安装任务已受理"
        ),
    )


# --------------------------------------------------------------------------- #
# 人读报告渲染（只做格式化，不做业务计算）
# --------------------------------------------------------------------------- #


def _int_or(value: Any, default: int = 0) -> int:
    """尽力把任意值转成整数，失败返回默认值。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool_text(value: Any) -> str:
    """把布尔值渲染成中文是/否。"""
    return "是" if bool(value) else "否"


def _render_report_text(
    detail: Mapping[str, Any], results: Sequence[Mapping[str, Any]]
) -> str:
    """把任务详情 + 每轮结果渲染成人读文本报告（行序固定，便于测试与复述）。"""
    task_id = str(detail.get("task_id") or "")
    status = str(detail.get("status") or "unknown")
    progress = detail.get("progress") or {}
    summary = detail.get("summary") or {}
    planned = _int_or(progress.get("planned_visits"))
    completed = _int_or(progress.get("completed_visits"))
    succeeded = _int_or(progress.get("succeeded"))
    failed = _int_or(progress.get("failed"))

    lines: list[str] = [
        f"任务 {task_id}：{status}"
        f"（计划 {planned} 轮 / 完成 {completed} 轮 / 成功 {succeeded} / 失败 {failed}）",
        "标签：{}；创建：{}；结束：{}".format(
            detail.get("tag") or "-",
            detail.get("created_at") or "-",
            detail.get("finished_at") or "-",
        ),
    ]
    outbound = [str(item) for item in (summary.get("outbound_ips") or []) if item]
    lines.append("出口 IP：" + ("、".join(outbound) if outbound else "（暂无）"))
    if summary:
        lines.append(
            "摘要：点击 {} 轮，验证码 {} 轮".format(
                _int_or(summary.get("clicked")), _int_or(summary.get("captcha_solved"))
            )
        )
    error = detail.get("error")
    if isinstance(error, Mapping):
        lines.append(
            "失败原因：{}：{}".format(
                error.get("err_code") or "-", error.get("message") or "-"
            )
        )
    if not results:
        lines.append("（暂无访问结果：任务尚未产生记录，或全部轮次尚未结束）")
        return "\n".join(lines)

    for item in results:
        lines.append(f"--- 第 {_int_or(item.get('visit_index'))} 轮 ---")
        lines.append(f"目标：{item.get('target_url') or '-'}")
        landing = item.get("landing_url")
        if landing and landing != item.get("target_url"):
            lines.append(f"落地：{landing}")
        lines.append(
            "状态：{}；访问时间：{}；停留 {} 秒；扫码 {} 次；点击 {}；验证码 {}".format(
                item.get("status") or "-",
                item.get("visited_at") or "-",
                _int_or(item.get("dwell_seconds")),
                _int_or(item.get("scan_count")),
                _bool_text(item.get("clicked")),
                _bool_text(item.get("captcha_solved")),
            )
        )
        device = item.get("device")
        if isinstance(device, Mapping) and device:
            lines.append(
                "设备：{} {}x{} @{}".format(
                    device.get("platform") or "-",
                    _int_or(device.get("width")),
                    _int_or(device.get("height")),
                    device.get("pixel_ratio"),
                )
            )
        user_agent = item.get("user_agent")
        if isinstance(user_agent, str) and user_agent:
            suffix = "…" if len(user_agent) > _PREVIEW_LIMIT else ""
            lines.append(f"UA：{user_agent[:_PREVIEW_LIMIT]}{suffix}")
        proxy = item.get("proxy")
        if isinstance(proxy, Mapping) and proxy:
            lines.append(
                "出口 IP：{}；代理：{} {}".format(
                    item.get("outbound_ip") or "-",
                    proxy.get("kind") or "-",
                    proxy.get("endpoint") or "-",
                )
            )
        else:
            lines.append(f"出口 IP：{item.get('outbound_ip') or '-'}；代理：直连")
        artifacts = [str(art) for art in (item.get("artifacts") or []) if art]
        if artifacts:
            lines.append("产物：" + "、".join(artifacts))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 工具定义表（20 个 = 10 个任务工具 + 8 个实例工具 + 2 个浏览器工具，顺序即 tools/list 顺序）
# --------------------------------------------------------------------------- #

#: kunkun_run_task 的 inputSchema：由 TaskSpec 的 Pydantic schema 生成（$defs 已内联）
RUN_TASK_INPUT_SCHEMA: Final[dict[str, Any]] = build_task_spec_schema()

TOOL_DEFINITIONS: Final[tuple[ToolDefinition, ...]] = (
    ToolDefinition(
        name="kunkun_server_status",
        title="服务状态",
        description=_STATUS_DESCRIPTION,
        input_schema=_object_schema({}, description="无参数"),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_server_status,
    ),
    ToolDefinition(
        name="kunkun_preview_task",
        title="预演任务",
        description=_PREVIEW_DESCRIPTION,
        input_schema=_object_schema(
            {
                "url": {
                    "type": "string",
                    "format": "uri",
                    "description": "目标 URL（必须 http/https），例如 https://example.com/landing",
                },
                "scan_mode": {
                    "type": "string",
                    "enum": list(SCAN_MODES),
                    "default": "wechat",
                    "description": "扫码模式：wechat/browser/qq/soul",
                },
                "task_count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 1,
                    "description": "访问轮数（visits.task_count）",
                },
                "android_ratio": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "default": 0.5,
                    "description": "Android 设备占比（device.android_ratio）",
                },
                "proxy": {
                    "type": "string",
                    "description": "普通代理端点 ip:port 或 scheme://ip:port；不传则按 no_proxy 决定",
                },
                "no_proxy": {
                    "type": "boolean",
                    "default": False,
                    "description": "true 表示直连（忽略 proxy）",
                },
            },
            required=["url"],
            description="预演参数：只需给关键字段，其余按 TaskSpec 默认值补齐",
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_preview_task,
    ),
    ToolDefinition(
        name="kunkun_run_task",
        title="创建扫码任务",
        description=_RUN_DESCRIPTION,
        input_schema=RUN_TASK_INPUT_SCHEMA,
        annotations={
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
            "destructiveHint": False,
        },
        handler=_tool_run_task,
    ),
    ToolDefinition(
        name="kunkun_get_task",
        title="查询任务",
        description=_GET_TASK_DESCRIPTION,
        input_schema=_object_schema(
            {
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（tsk_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                }
            },
            required=["task_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_get_task,
    ),
    ToolDefinition(
        name="kunkun_wait_task",
        title="等待任务完成",
        description=_WAIT_TASK_DESCRIPTION,
        input_schema=_object_schema(
            {
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（tsk_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_WAIT_TASK_SECONDS,
                    "default": DEFAULT_WAIT_TASK_SECONDS,
                    "description": f"最长等待秒数（1-{MAX_WAIT_TASK_SECONDS}）",
                },
                "poll_interval_seconds": {
                    "type": "number",
                    "minimum": MIN_POLL_INTERVAL_SECONDS,
                    "maximum": 30,
                    "default": DEFAULT_POLL_INTERVAL_SECONDS,
                    "description": "轮询间隔秒数",
                },
            },
            required=["task_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_wait_task,
    ),
    ToolDefinition(
        name="kunkun_get_results",
        title="取任务结果",
        description=_GET_RESULTS_DESCRIPTION,
        input_schema=_object_schema(
            {
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（tsk_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_PAGE_LIMIT,
                    "default": 50,
                    "description": f"每页条数（1-{MAX_PAGE_LIMIT}）",
                },
                "cursor": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "上一页 next_cursor（visit_index），0 表示第一页",
                },
            },
            required=["task_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_get_results,
    ),
    ToolDefinition(
        name="kunkun_cancel_task",
        title="取消任务",
        description=_CANCEL_TASK_DESCRIPTION,
        input_schema=_object_schema(
            {
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（tsk_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "wait": {
                    "type": "boolean",
                    "default": False,
                    "description": "true 表示等待取消落地（宽限期 + 2s）",
                },
            },
            required=["task_id"],
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_cancel_task,
    ),
    ToolDefinition(
        name="kunkun_list_devices",
        title="设备池统计",
        description=_LIST_DEVICES_DESCRIPTION,
        input_schema=_object_schema(
            {
                "scan_mode": {
                    "type": "string",
                    "enum": list(SCAN_MODES),
                    "description": "只统计某个扫码模式；省略表示全部模式",
                },
                "include_ua": {
                    "type": "boolean",
                    "default": False,
                    "description": "true 时额外返回设备 UA 明细（需 devices:read）",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_PAGE_LIMIT,
                    "default": 50,
                    "description": "UA 明细条数上限（1-200）",
                },
            },
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_list_devices,
    ),
    ToolDefinition(
        name="kunkun_check_proxy",
        title="代理连通测试",
        description=_CHECK_PROXY_DESCRIPTION,
        input_schema=_object_schema(
            {
                "endpoint": {
                    "type": "string",
                    "description": "代理端点：ip:port、scheme://ip:port，或 http(s) 代理 API URL",
                    "minLength": 1,
                    "maxLength": 256,
                },
                "target_url": {
                    "type": "string",
                    "format": "uri",
                    "description": "可选：验证代理能否连到该目标 URL（http/https）",
                },
            },
            required=["endpoint"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
        },
        handler=_tool_check_proxy,
    ),
    ToolDefinition(
        name="kunkun_get_report",
        title="任务报告摘要",
        description=_GET_REPORT_DESCRIPTION,
        input_schema=_object_schema(
            {
                "task_id": {
                    "type": "string",
                    "description": "任务 ID（tsk_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json"],
                    "default": "text",
                    "description": "text=人读文本；json=结构化报告",
                },
            },
            required=["task_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_get_report,
    ),
    ToolDefinition(
        name="kunkun_instance_create",
        title="创建设备实例",
        description=_INSTANCE_CREATE_DESCRIPTION,
        input_schema=_object_schema(
            {
                "mode": {
                    "type": "string",
                    "enum": list(SCAN_MODES),
                    "default": "wechat",
                    "description": "扫码模式（决定用哪个设备池）：wechat/browser/qq/soul",
                },
                "device_id": {
                    "type": "string",
                    "description": "设备 id（dev_<模式>_<分组>_<序号>）；省略表示从该模式池随机取样",
                },
                "proxy": {
                    "type": "string",
                    "description": "实例独占代理 ip:port 或 scheme://host:port；不传表示直连（不继承系统代理）",
                },
                "headless": {
                    "type": "boolean",
                    "default": True,
                    "description": "true=无头；false=有头可见窗口",
                },
                "profile": {
                    "type": "string",
                    "enum": list(INSTANCE_PROFILES),
                    "default": "ephemeral",
                    "description": "ephemeral=临时资料目录（关闭即删）；persist=按设备键持久化（同设备互斥）",
                },
                "overlay": {
                    "type": "string",
                    "enum": list(INSTANCE_OVERLAYS),
                    "default": "viewer",
                    "description": "光标呈现：viewer=观察台合成（默认）/ page=页内注入 / off=不绘制",
                },
                "ttl_seconds": {
                    "type": "integer",
                    "minimum": 30,
                    "maximum": 7200,
                    "default": 900,
                    "description": "实例硬存活上限（秒，30-7200）；到期自动 expired",
                },
                "wait_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": MAX_INSTANCE_WAIT_SECONDS,
                    "default": 0,
                    "description": (
                        "同步等就绪的秒数（映射 REST 的 ?wait=，0-30）；"
                        "0 表示立即返回 preparing，之后用 kunkun_instance_get 轮询"
                    ),
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "true=只返回设备与启动计划，不启动浏览器、不占配额",
                },
            },
            description="创建实例参数：只给关心的字段，其余按服务端默认值补齐",
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_create,
    ),
    ToolDefinition(
        name="kunkun_instance_list",
        title="实例列表",
        description=_INSTANCE_LIST_DESCRIPTION,
        input_schema=_object_schema(
            {
                "status": {
                    "type": "string",
                    # 不设 enum：REST 支持逗号分隔的多状态过滤（例如 ready,failed）
                    "description": (
                        "状态过滤，逗号分隔（preparing/ready/closing/closed/failed/expired）；"
                        "省略表示全部"
                    ),
                    "examples": ["ready", "ready,failed"],
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_INSTANCE_LIST_LIMIT,
                    "default": DEFAULT_INSTANCE_LIST_LIMIT,
                    "description": f"每页条数（1-{MAX_INSTANCE_LIST_LIMIT}）",
                },
                "cursor": {
                    "type": "string",
                    "description": "上一页返回的 next_cursor；省略表示第一页",
                },
            },
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_list,
    ),
    ToolDefinition(
        name="kunkun_instance_get",
        title="实例详情",
        description=_INSTANCE_GET_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                }
            },
            required=["instance_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_get,
    ),
    ToolDefinition(
        name="kunkun_instance_cdp",
        title="取实例 CDP 地址",
        description=_INSTANCE_CDP_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "rotate": {
                    "type": "boolean",
                    "default": False,
                    "description": "true=立刻轮换票据（旧票据立即失效）",
                },
            },
            required=["instance_id"],
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_cdp,
    ),
    ToolDefinition(
        name="kunkun_instance_act",
        title="实例语义动作",
        description=_INSTANCE_ACT_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "action": {
                    "type": "string",
                    "enum": list(INSTANCE_ACTIONS),
                    "description": (
                        "动作：navigate/click/hover/type/press/scroll/wait_for/evaluate/screenshot"
                    ),
                },
                "url": {"type": "string", "format": "uri", "description": "navigate 的目标 URL（http/https）"},
                "selector": {"type": "string", "description": "click/hover/type/scroll/wait_for 的 CSS 选择器"},
                "x": {"type": "number", "description": "click/hover 的视口 X（CSS 像素）"},
                "y": {"type": "number", "description": "click/hover 的视口 Y（CSS 像素）"},
                "text": {"type": "string", "description": "type 要输入的文本（结果不回显）"},
                "clear": {"type": "boolean", "description": "type 前是否清空输入框（默认 true）"},
                "key": {"type": "string", "description": "press 的按键名（Enter / Escape / Meta+A）"},
                "delta_x": {"type": "number", "description": "scroll 的水平位移（CSS 像素）"},
                "delta_y": {"type": "number", "description": "scroll 的垂直位移（正数向下）"},
                "expression": {"type": "string", "description": "evaluate 的 JS 表达式（结果上限 64KB）"},
                "await_promise": {"type": "boolean", "description": "evaluate 是否等待 Promise"},
                "wait_until": {
                    "type": "string",
                    "enum": ["domcontentloaded", "load", "networkidle"],
                    "description": "navigate 的等待条件（默认 domcontentloaded）",
                },
                "state": {
                    "type": "string",
                    "enum": ["attached", "visible", "hidden", "detached"],
                    "description": "wait_for 的等待状态（默认 visible）",
                },
                "timeout_ms": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 600000,
                    "description": "动作超时（毫秒，默认 30000）",
                },
                "format": {"type": "string", "enum": ["png", "jpeg"], "description": "action=screenshot 的图片格式"},
                "quality": {"type": "integer", "minimum": 1, "maximum": 100, "description": "action=screenshot 的 JPEG 质量"},
                "full_page": {"type": "boolean", "description": "action=screenshot 是否整页"},
                "label": {"type": "string", "description": "动作标签（观察台时间线展示，最多 120 字）"},
            },
            required=["instance_id", "action"],
            description="动作参数：按 action 给对应字段（click 给 selector 或 x+y；type 给 selector+text）",
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
            "destructiveHint": False,
        },
        handler=_tool_instance_act,
    ),
    ToolDefinition(
        name="kunkun_instance_screenshot",
        title="实例截图",
        description=_INSTANCE_SCREENSHOT_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "format": {
                    "type": "string",
                    "enum": ["png", "jpeg"],
                    "default": "png",
                    "description": "图片格式（jpeg 更小，png 无损）",
                },
                "quality": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "JPEG 质量（1-100，仅 format=jpeg 生效）",
                },
                "full_page": {
                    "type": "boolean",
                    "default": False,
                    "description": "true=整页截图（含滚动部分）",
                },
            },
            required=["instance_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_screenshot,
    ),
    ToolDefinition(
        name="kunkun_instance_actions",
        title="实例动作时间线",
        description=_INSTANCE_ACTIONS_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_INSTANCE_ACTION_LIMIT,
                    "default": DEFAULT_INSTANCE_ACTION_LIMIT,
                    "description": f"返回条数（1-{MAX_INSTANCE_ACTION_LIMIT}，取最近 N 条）",
                },
            },
            required=["instance_id"],
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_instance_actions,
    ),
    ToolDefinition(
        name="kunkun_instance_close",
        title="释放实例",
        description=_INSTANCE_CLOSE_DESCRIPTION,
        input_schema=_object_schema(
            {
                "instance_id": {
                    "type": "string",
                    "description": "实例 ID（ins_ 前缀）",
                    "minLength": 1,
                    "maxLength": MAX_ID_LENGTH,
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "true=强杀（打断启动中的实例，不等优雅关闭）",
                },
            },
            required=["instance_id"],
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": True,
        },
        handler=_tool_instance_close,
    ),
    ToolDefinition(
        name="kunkun_browser_status",
        title="浏览器内核状态",
        description=_BROWSER_STATUS_DESCRIPTION,
        input_schema=_object_schema(
            {},
            description="无参数：返回两个引擎的可用性、选中来源/版本与逐条原因（不含路径）",
        ),
        annotations={
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "destructiveHint": False,
        },
        handler=_tool_browser_status,
    ),
    ToolDefinition(
        name="kunkun_browser_install",
        title="安装浏览器内核",
        description=_BROWSER_INSTALL_DESCRIPTION,
        input_schema=_object_schema(
            {
                "engine": {
                    "type": "string",
                    "enum": ["chromium", "firefox"],
                    "description": "要安装的引擎（firefox 只认托管的 Playwright 构建）",
                },
                "source": {
                    "type": "string",
                    "enum": ["managed"],
                    "default": "managed",
                    "description": "安装来源：当前只支持 managed（应用托管目录）",
                },
                "version": {
                    "type": "string",
                    "description": "要安装的版本（如 145.0.7632.6 / 1509）；不传=版本矩阵里最新",
                    "maxLength": 64,
                },
                "mirror": {
                    "type": "string",
                    "description": "下载镜像 base（必须 https；内网 http 镜像需服务端放行）",
                    "maxLength": 512,
                },
                "offline_dir": {
                    "type": "string",
                    "description": "离线 zip 所在目录（内网机器用；文件名按 <engine>-<version>-<platform>-<arch>.zip）",
                    "maxLength": 1024,
                },
            },
            required=["engine"],
            description="安装参数：只给引擎即可，其余按版本矩阵默认",
        ),
        annotations={
            "readOnlyHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
            "destructiveHint": False,
        },
        handler=_tool_browser_install,
    ),
)

#: 全部工具名（保持定义顺序）
TOOL_NAMES: Final[tuple[str, ...]] = tuple(tool.name for tool in TOOL_DEFINITIONS)
_TOOL_INDEX: Final[dict[str, ToolDefinition]] = {
    tool.name: tool for tool in TOOL_DEFINITIONS
}
#: 省略 kunkun_ 前缀的别名（计划书 6.2 节表格用 kunkun_ 前缀，任务书里用短名）
TOOL_ALIASES: Final[dict[str, str]] = {
    name.removeprefix("kunkun_"): name for name in TOOL_NAMES
}


def get_tool(name: str) -> ToolDefinition:
    """按名称取工具定义；容忍省略前缀、- 与 _ 差异与大小写。

    异常：
        UnknownToolError：名称不存在（由 MCP 层映射成 -32602）。
    """
    text = str(name or "").strip().lower().replace("-", "_")
    canonical = TOOL_ALIASES.get(text, text)
    if canonical not in _TOOL_INDEX and not canonical.startswith("kunkun_"):
        canonical = f"kunkun_{canonical}"
    tool = _TOOL_INDEX.get(canonical)
    if tool is None:
        raise UnknownToolError(name, TOOL_NAMES)
    return tool


def build_tools_payload() -> dict[str, Any]:
    """返回 MCP tools/list 与 GET /api/v1/tools.json 共用的工具定义。

    返回：
        {"tools": [...]}：每项含 name / title / description / inputSchema /
        annotations。结构同时兼容 OpenAI tools 列表（直接取 payload["tools"]）。
    """
    return {"tools": [tool.to_payload() for tool in TOOL_DEFINITIONS]}


# --------------------------------------------------------------------------- #
# 对外入口：执行一次工具调用
# --------------------------------------------------------------------------- #


def _argument_failure(
    tool: ToolDefinition,
    message: str,
    *,
    field_name: str | None = None,
    hint: str | None = None,
    calls: Sequence[str] = (),
) -> ToolResult:
    """构造参数级别的 invalid_spec 结果（结构同 API 的 data.fields[]）。"""
    fields = (
        [{"field": field_name, "message": message, "hint": hint}]
        if field_name
        else []
    )
    return ToolResult(
        tool=tool.name,
        ok=False,
        message=message,
        data={
            "tool": tool.name,
            "hint": hint or "请按工具的 inputSchema 修正参数后重试",
            "retriable": False,
            "fields": fields,
        },
        status_code=None,
        err_code=ErrCode.INVALID_SPEC.value,
        calls=tuple(calls),
    )


def call_tool(
    name: str,
    arguments: Mapping[str, Any] | None,
    http_client: Any,
    *,
    timeout: float | None = DEFAULT_HTTP_TIMEOUT_SECONDS,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
) -> ToolResult:
    """执行一次工具调用：参数预检 → 映射到 /api/v1 → 归一化结果。

    参数：
        name：工具名（kunkun_ 前缀可省略，支持 - 与 _ 及大小写差异）。
        arguments：工具参数（JSON 对象）；None 视为空对象。
        http_client：已配置 base_url 与鉴权头的 HTTP 客户端（httpx.Client 或同形对象，
            只需实现 request(method, path, params=..., json=..., timeout=...)）。
        timeout：单次 HTTP 超时秒数；None 表示用客户端默认值。
        sleep / monotonic：可注入的时钟（生产用 time.sleep / time.monotonic，
            测试注入假时钟可把 wait_task 变成即时断言）。

    返回：
        ToolResult：业务失败也是返回值（ok=False、err_code 稳定），不抛业务异常。

    异常：
        UnknownToolError：工具名不存在（MCP 层映射 -32602）。
    """
    tool = get_tool(name)
    if arguments is None:
        args: dict[str, Any] = {}
    elif isinstance(arguments, Mapping):
        args = dict(arguments)
    else:
        return _argument_failure(
            tool, "arguments 必须是 JSON 对象", field_name="arguments"
        )

    allowed = tool.input_schema.get("properties") or {}
    unexpected = sorted(key for key in args if key not in allowed)
    if unexpected:
        return _argument_failure(
            tool,
            f"不支持的参数：{', '.join(unexpected)}",
            field_name=unexpected[0],
            hint=f"可用参数：{', '.join(allowed) or '（无）'}",
        )
    required = list(tool.input_schema.get("required") or ())
    missing = [key for key in required if args.get(key) is None]
    if missing:
        return _argument_failure(
            tool,
            f"缺少必填参数：{', '.join(missing)}",
            field_name=missing[0],
            hint="必填参数见工具的 inputSchema.required",
        )

    ctx = _CallContext(
        tool=tool,
        arguments=args,
        client=http_client,
        timeout=timeout,
        sleep=sleep or time.sleep,
        monotonic=monotonic or time.monotonic,
    )
    try:
        return tool.handler(ctx)
    except _ArgumentError as exc:
        logger.info("MCP 工具 {} 参数不合法: {}（未发起请求）", tool.name, exc)
        return _argument_failure(
            tool,
            exc.message,
            field_name=exc.field,
            hint=exc.hint,
            calls=tuple(ctx.calls),
        )
