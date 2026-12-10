"""统一响应信封、请求/响应模型与时间/请求 ID 工具（计划书 5.1 节）。

信封形状（与 `main_app_control.py:343-354` 的 Nexora 既有约定对齐）::

    {"code": 0, "message": "ok", "err_code": null, "data": {...}, "request_id": "req_..."}

约定：

- 成功判定 = HTTP 2xx 且 `code == 0`；AI 调用方只判 `err_code` 字符串；
- `code` 是 `err_code` 的数字别名：成功为 0，失败为对应 HTTP 状态码；
- 时间统一 RFC3339 带时区（如 `2026-11-23T13:02:11+08:00`）；
- 时长统一整数秒，字段名以 `_seconds` 结尾。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar
from uuid import uuid4

from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

DataT = TypeVar("DataT")

#: 请求 ID 前缀，形如 `req_9f1a2b3c4d5e`
REQUEST_ID_PREFIX = "req_"
#: 允许的请求 ID 形状（客户端可用 X-Request-Id 透传自己的追踪 ID）
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
#: 浏览器版本号形状（会拼进目录名与 lock 表查找键，只允许安全字符）
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
#: 浏览器下载镜像地址长度上限（与 lock 表的 URL 长度同量级）
MAX_BROWSER_MIRROR_LENGTH: int = 512


def new_request_id() -> str:
    """生成服务端请求追踪 ID。"""
    return f"{REQUEST_ID_PREFIX}{uuid4().hex[:12]}"


def ensure_request_id(candidate: str | None) -> str:
    """复用调用方传入的合法请求 ID，否则新生成一个。"""
    if candidate:
        value = candidate.strip()
        if REQUEST_ID_PATTERN.match(value):
            return value
    return new_request_id()


def request_id_of(request: Any) -> str | None:
    """从请求对象取本次请求 ID（由请求追踪中间件写入 request.state）。"""
    state = getattr(request, "state", None)
    if state is None:
        return None
    return getattr(state, "request_id", None)


def now_rfc3339() -> str:
    """当前本地时间，RFC3339 带时区（计划书 5.1 节时间约定）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Envelope(BaseModel, Generic[DataT]):
    """统一响应信封；`data` 的具体形状由各端点声明。"""

    model_config = ConfigDict(extra="forbid")

    code: int = Field(default=0, description="数字别名：成功为 0，失败为对应 HTTP 状态码")
    message: str = Field(default="ok", description="人类可读结果说明（中文）")
    err_code: str | None = Field(default=None, description="稳定错误码；成功时为 null")
    data: DataT | None = Field(default=None, description="业务数据")
    request_id: str | None = Field(
        default=None, description="服务生成的请求追踪 ID，同时回显到响应头 X-Request-Id"
    )


def envelope(
    data: Any = None,
    *,
    message: str = "ok",
    request_id: str | None = None,
    code: int = 0,
    err_code: str | None = None,
) -> dict[str, Any]:
    """构造统一响应信封 dict（用于直接返回 JSONResponse 的场景）。"""
    return {
        "code": code,
        "message": message,
        "err_code": err_code,
        "data": data,
        "request_id": request_id,
    }


class EnvelopeJSONResponse(JSONResponse):
    """统一响应类：显式声明 `application/json; charset=utf-8`，中文不转义。

    Starlette 的 `JSONResponse` 默认 `ensure_ascii=False`（中文直出），但
    content-type 只写 `application/json`；计划书 5.1 节要求带 charset，
    因此这里覆盖 media_type，并在 app 上设为 `default_response_class`。
    """

    media_type = "application/json; charset=utf-8"


class BrowserStatus(BaseModel):
    """浏览器内核可用性（只回布尔值，不回本机绝对路径，避免路径泄漏）。"""

    model_config = ConfigDict(extra="forbid")

    firefox_available: bool = Field(description="Firefox 可解析（打包目录/Playwright 缓存/PATH）")
    chromium_available: bool = Field(description="Chrome/Chromium 可解析")
    available: bool = Field(description="至少一种内核可解析")


class DeviceLibraryStatus(BaseModel):
    """设备库可读性（计划书 7.5 节 `ready` 的第二项检查）。"""

    model_config = ConfigDict(extra="forbid")

    available: bool = Field(description="设备库文件存在且可解析")
    file_name: str = Field(default="", description="命中的设备库文件名（不含目录）")
    device_count: int = Field(default=0, description="设备总数（各模式合计）")
    mode_counts: dict[str, int] = Field(default_factory=dict, description="各模式设备数")
    error: str | None = Field(default=None, description="不可用原因（已脱敏，不含路径）")


class DatabaseStatus(BaseModel):
    """SQLite 可写性（`ready` 的第三项检查）。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(description="数据库可连接且可写入")
    schema_version: int | None = Field(default=None, description="schema_meta 记录的版本")
    error: str | None = Field(default=None, description="不可用原因（已脱敏）")


class InstanceHealthStatus(BaseModel):
    """`/healthz.instances`：设备实例总览（需求文档 §4.1 FR-1.13）。"""

    model_config = ConfigDict(extra="forbid")

    active: int = Field(description="活动实例数（preparing + ready）")
    total: int = Field(description="进程内登记过的实例数")
    max_instances: int = Field(description="全局实例上限")
    by_status: dict[str, int] = Field(default_factory=dict, description="各状态实例数")
    relay_available: bool = Field(default=False, description="CDP relay 是否就绪")


class HealthzData(BaseModel):
    """`GET /healthz` 的 data：存活 + 就绪分层（计划书 7.5 节）。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"] = Field(description="ok=全部就绪，degraded=有检查未通过")
    alive: bool = Field(description="进程存活（返回 body 即已证明）")
    ready: bool = Field(description="浏览器可解析 + 设备库可读 + DB 可写")
    queue_depth: int | None = Field(default=None, description="排队或运行中的任务数")
    running_tasks: int | None = Field(default=None, description="运行中的任务数")
    instances: InstanceHealthStatus | None = Field(
        default=None, description="设备实例总览（活跃数/上限/relay 状态）"
    )
    browser: BrowserStatus = Field(description="浏览器可用性")
    device_library: DeviceLibraryStatus = Field(description="设备库可用性")
    database: DatabaseStatus = Field(description="数据库可用性")
    api_version: str = Field(description="API 版本")
    app_version: str = Field(description="应用版本")
    uptime_seconds: int = Field(description="服务已运行秒数")
    checked_at: str = Field(description="检查时间（RFC3339 带时区）")


class VersionData(BaseModel):
    """`GET /api/v1/version` 的 data：app/package/api 三版本（计划书 9.2 节第 10 项）。"""

    model_config = ConfigDict(extra="forbid")

    app_name: str = Field(description="应用名")
    app_version: str = Field(description="应用版本，与 config/configs.py 的 APP_VERSION 一致")
    package_version: str = Field(
        description="包版本，与 config/configs.py 的 PYPROJECT_PACKAGE_VERSION 一致"
    )
    api_version: str = Field(description="API 版本（路径 /api/v1）")
    api_prefix: str = Field(description="API 路径前缀")
    openapi_url: str = Field(description="OpenAPI 3.1 文档地址")
    python_version: str = Field(description="运行时 Python 版本")


class CapabilitiesLimits(BaseModel):
    """`/capabilities.limits`：AI 用来决定参数取值的硬限制。"""

    model_config = ConfigDict(extra="forbid")

    max_task_count: int = Field(description="单任务 visits.task_count 上限")
    max_scan_count: int = Field(description="扫码次数区间上限")
    max_target_urls: int = Field(description="单请求 target.urls 条数上限")
    min_timeout_seconds: int = Field(description="limits.timeout_seconds 下限")
    max_timeout_seconds: int = Field(description="limits.timeout_seconds 上限")
    max_vision_calls: int = Field(description="单任务视觉调用预算上限")
    max_concurrency: int = Field(description="服务级并发任务上限")
    token_concurrency: int = Field(description="单 token 并发任务上限")
    queue_size: int = Field(description="队列长度上限，超出返回 429 queue_full")
    rate_limit_per_minute: int = Field(description="控制面请求限流（每分钟每 token）")
    max_instances: int = Field(default=2, description="设备实例全局上限")
    instance_token_limit: int = Field(default=1, description="单 token 实例上限")
    instance_ttl_seconds: int = Field(default=900, description="实例默认 TTL（秒）")
    instance_idle_seconds: int = Field(default=300, description="实例空闲回收阈值（秒，0=关闭）")
    instance_max_connections: int = Field(default=4, description="单实例 CDP 连接上限")


class FeatureFlags(BaseModel):
    """`/capabilities.feature_flags`：当前版本已实现的能力开关。

    T12 收口后全部为 true：每个开关都对应真实端点（见 `/api/v1/openapi.json`），
    不再存在"声明已实现但没有端点"或"有端点但开关为 false"的漂移。
    """

    model_config = ConfigDict(extra="forbid")

    tasks: bool = Field(
        default=True, description="任务创建/列表/详情/取消/重试（T6/T8 已实现）"
    )
    events_sse: bool = Field(
        default=True, description="SSE 事件流与 JSON 增量（T7/T8 已实现）"
    )
    webhook: bool = Field(
        default=True,
        description=(
            "终态 webhook 自动投递（T7 实现 events.deliver_webhook，"
            "T12 接入 supervisor：任务落终态且 spec.output.callback_url 存在时投递一次）"
        ),
    )
    results: bool = Field(default=True, description="结果查询（T8 已实现）")
    artifacts: bool = Field(default=True, description="产物下载（T8 已实现）")
    resources: bool = Field(
        default=True, description="设备/代理/配置只读接口（T9 已实现）"
    )
    mcp: bool = Field(
        default=True,
        description=(
            "MCP 直连：stdio MCP Server（api_service.mcp_server）"
            "与免鉴权工具定义 /api/v1/tools.json（T10 实现，T12 接入服务端）"
        ),
    )
    instances: bool = Field(
        default=True,
        description=(
            "设备实例：创建/查询/释放/续命、CDP 元数据与 WS 中转、截图、语义动作、"
            "SSE 观察台（2026-11-26 实例需求 P0）"
        ),
    )
    cdp: bool = Field(
        default=True, description="实例级 CDP 端点（ws + Chrome 形状发现端点 + 票据）"
    )
    preview: bool = Field(default=True, description="任务预演（T8 已实现，不启浏览器）")
    dry_run: bool = Field(
        default=True,
        description="创建任务时支持 dry_run（T8/T13 实现：落任务行、子进程只生成计划）",
    )


class CdpCapabilities(BaseModel):
    """`/capabilities.cdp`：实例 CDP 面的协议与端点形状（需求文档 §4.3 FR-3.4）。"""

    model_config = ConfigDict(extra="forbid")

    protocol: str = Field(default="1.3", description="CDP 协议版本")
    transports: list[str] = Field(
        default_factory=lambda: ["relay"], description="支持的传输模式（relay/direct）"
    )
    roles: list[str] = Field(
        default_factory=lambda: ["controller", "observer"], description="连接角色"
    )
    ws_path: str = Field(
        default="/api/v1/instances/{instance_id}/cdp/ws",
        description="CDP ws 路径模板（?ticket=&role=）",
    )
    discovery_path: str = Field(
        default="/api/v1/instances/{instance_id}/cdp/json/version",
        description="Chrome 形状发现端点路径模板",
    )


class CapabilitiesData(BaseModel):
    """`GET /api/v1/capabilities` 的 data（计划书 5.2 节）。"""

    model_config = ConfigDict(extra="forbid")

    api_version: str = Field(description="API 版本")
    app_name: str = Field(description="应用名")
    app_version: str = Field(description="应用版本")
    package_version: str = Field(description="包版本")
    scopes: list[str] = Field(description="服务支持的 token scopes")
    scan_modes: list[str] = Field(description="可用扫码模式")
    browser_engines: list[str] = Field(description="可用浏览器内核")
    task_states: list[str] = Field(description="任务状态机全部状态")
    limits: CapabilitiesLimits = Field(description="参数与配额硬限制")
    feature_flags: FeatureFlags = Field(description="已实现能力开关")
    cdp: CdpCapabilities = Field(
        default_factory=CdpCapabilities, description="实例 CDP 面的协议与端点形状"
    )
    deprecations: list[str] = Field(default_factory=list, description="已弃用能力声明（5.5 节）")


# 说明：T5 的 SkeletonData（空壳路由占位响应）在 T14 拆除占位端点后已无调用方，
# T12 收口时删除，避免死代码让调用方误以为仍有占位端点。


# --------------------------------------------------------------------------- #
# 浏览器供给（计划书 §7.1 / §7.2，T9）
#
# 与 /healthz 的 BrowserStatus 严格分工：三字段布尔形状**冻结**（不新增
# managed/system），细分信息（候选全表、来源、版本、告警、安装记录）只出现在
# /api/v1/browsers。所有 path 字段在调用方没有 config:read scope 时是
# <redacted-path>（与 api_service.audit.redact 同一套规则）。
# --------------------------------------------------------------------------- #


class BrowserCandidateView(BaseModel):
    """一个候选浏览器（探测 + 闸门之后的状态）。

    warnings 是「能用但要说一声」的结构化告警（例如 macOS 隔离位
    quarantined）：WebUI 必须能把它们显示出来，否则用户会在「已可用但启动被拦」
    的状态里打转。
    """

    model_config = ConfigDict(extra="forbid")

    engine: str = Field(description="候选所属引擎：chromium / firefox")
    source: str = Field(
        description=(
            "来源：custom_env/custom_ini/managed/playwright_cache/system/legacy_bundled"
        )
    )
    path: str = Field(
        description="可执行文件路径；无 config:read scope 时脱敏为 <redacted-path>"
    )
    channel: str = Field(description="通道：stable/unknown/edge/beta/dev/legacy")
    version: str | None = Field(default=None, description="版本号（未探测到时为 null）")
    arch: str | None = Field(default=None, description="二进制架构（arm64 / x86_64 / x86）")
    ok: bool = Field(description="是否通过全部硬闸门")
    reason: str = Field(description="通过为 ok，否则是 §4.2 的失败原因枚举")
    warnings: list[str] = Field(
        default_factory=list, description="结构化告警（如 quarantined），可用但需提示"
    )
    detail: str | None = Field(
        default=None, description="人读补充说明（已脱敏；无 config:read 时为 null）"
    )


class BrowserInstallRecordView(BaseModel):
    """manifest 里的一条托管安装记录。"""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(description="版本号（manifest 键）")
    status: str = Field(description="ok / broken")
    browser_version: str | None = Field(default=None, description="浏览器自报版本")
    size_bytes: int = Field(default=0, description="解压后占用字节数")
    installed_at: str | None = Field(default=None, description="安装时间（RFC3339）")
    verified_at: str | None = Field(default=None, description="最近一次探针通过时间")
    leases: int = Field(default=0, description="仍持有租约的实例数（>0 时不可卸载）")
    path: str | None = Field(
        default=None, description="可执行文件路径（无 config:read 时脱敏）"
    )


class BrowserEngineChoice(BaseModel):
    """「这个引擎用哪一个」的结论；选不出来时 explanation 必填。"""

    model_config = ConfigDict(extra="forbid")

    engine: str = Field(description="引擎名")
    available: bool = Field(description="是否有可用候选")
    candidate: BrowserCandidateView | None = Field(default=None, description="选中的候选")
    explanation: str = Field(
        default="", description="selected 为 null 时的逐条原因（为什么没有可用候选）"
    )


class BrowserEngineStatusData(BaseModel):
    """单个引擎的完整状态（候选全表 + 已选结论 + 托管安装）。"""

    model_config = ConfigDict(extra="forbid")

    engine: str = Field(description="引擎名")
    available: bool = Field(description="该引擎当前是否可用")
    selected: BrowserCandidateView | None = Field(default=None, description="选中的候选")
    reason: str = Field(default="", description="选择层原因：no_candidate / all_rejected")
    explanation: str = Field(default="", description="selected 为 null 时的逐条原因")
    candidates: list[BrowserCandidateView] = Field(
        default_factory=list, description="该引擎的全部候选（含被闸门淘汰的）"
    )
    installs: list[BrowserInstallRecordView] = Field(
        default_factory=list, description="manifest 里的托管安装记录"
    )
    lock_versions: list[str] = Field(
        default_factory=list, description="lock 表中该平台可安装的版本（新→旧）"
    )
    warnings: list[str] = Field(default_factory=list, description="引擎级告警")


class BrowserHostView(BaseModel):
    """宿主平台事实（前端据此显示「你这台机器能装什么」）。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(description="归一后的平台：win32 / darwin / linux")
    arch: str = Field(description="归一后的架构：arm64 / x86_64 / x86")


class BrowserLockView(BaseModel):
    """随包版本矩阵（browsers.lock.json）的定位结果。"""

    model_config = ConfigDict(extra="forbid")

    found: bool = Field(description="是否找到 lock 表")
    path: str = Field(description="命中（或兜底）路径；无 config:read 时脱敏")
    origin: str = Field(description="命中位置：runtime / packaged / source")
    platform: str = Field(description="当前平台")
    arch: str = Field(description="当前架构")
    versions: dict[str, list[str]] = Field(
        default_factory=dict, description="各引擎在当前平台可安装的版本（新→旧）"
    )
    note: str | None = Field(default=None, description="缺失时的降级说明（可探测不可装）")


class BrowserManifestView(BaseModel):
    """manifest 的只读摘要。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: int | None = Field(default=None, description="manifest schema 版本")
    updated_at: str | None = Field(default=None, description="最近一次写入时间")
    installs: int = Field(default=0, description="托管安装记录总数")
    corrupt: bool = Field(default=False, description="清单损坏（已按空清单降级）")


class BrowsersStatusData(BaseModel):
    """GET /api/v1/browsers 的 data：两引擎全量候选 + 选中结论 + 安装记录。"""

    model_config = ConfigDict(extra="forbid")

    checked_at: str = Field(description="检查时间（RFC3339 带时区）")
    host: BrowserHostView = Field(description="宿主平台事实")
    paths_masked: bool = Field(description="路径是否已脱敏（false 表示 token 带 config:read）")
    available: bool = Field(description="至少一个引擎可用（与 /healthz ready 同语义）")
    selected: dict[str, BrowserEngineChoice] = Field(
        default_factory=dict,
        description="引擎 -> 选中结论（含 selected 为 null 时的 explanation）",
    )
    engines: list[BrowserEngineStatusData] = Field(
        default_factory=list, description="逐引擎状态（顺序固定为 ENGINES）"
    )
    lock: BrowserLockView = Field(description="随包版本矩阵定位结果")
    manifest: BrowserManifestView = Field(description="manifest 摘要")
    warnings: list[str] = Field(default_factory=list, description="全局告警（降级/迁移提示）")


class BrowserInstallRequest(BaseModel):
    """POST /api/v1/browsers/install 的请求体（计划书 §7.1）。"""

    model_config = ConfigDict(extra="forbid")

    engine: Literal["chromium", "firefox"] = Field(description="要安装的引擎")
    source: Literal["managed"] = Field(
        default="managed", description="安装来源：当前只支持 managed（应用托管目录）"
    )
    version: str | None = Field(
        default=None, description="要安装的版本；null 表示 lock 表里当前平台的最新版"
    )
    mirror: str | None = Field(
        default=None, description="下载镜像 base（默认 https；内网 http 需显式放行）"
    )
    offline_dir: str | None = Field(default=None, description="离线 zip 目录（内网机器用）")
    force: bool = Field(default=False, description="true=已装同版本也重新下载覆盖")
    skip_probe: bool = Field(default=False, description="true=安装后不跑真启动探针")

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str | None) -> str | None:
        """版本号只允许安全字符（会拼进目录名与 lock 表查找键）。"""
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if not VERSION_PATTERN.match(text):
            raise ValueError("版本号只允许字母、数字、点、下划线与短横线（1-64 字符）")
        return text

    @field_validator("mirror")
    @classmethod
    def _check_mirror(cls, value: str | None) -> str | None:
        """镜像必须是 http(s) 绝对地址（http 是否放行由路由按环境变量判定）。"""
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if not text.lower().startswith(("http://", "https://")):
            raise ValueError("镜像必须是 http:// 或 https:// 开头的绝对地址")
        if len(text) > MAX_BROWSER_MIRROR_LENGTH:
            raise ValueError(f"镜像地址长度不能超过 {MAX_BROWSER_MIRROR_LENGTH}")
        return text


class BrowserInstallAccepted(BaseModel):
    """POST /api/v1/browsers/install 的 202 data（只回 job_id 与两条 URL）。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(description="安装任务 ID（bjob_ 前缀）")
    engine: str = Field(description="引擎")
    source: str = Field(description="安装来源")
    version: str | None = Field(default=None, description="请求的版本（null=lock 表最新）")
    state: str = Field(description="受理时的任务状态（precheck）")
    poll_url: str = Field(description="任务状态轮询地址")
    events_url: str = Field(description="SSE 进度地址")
    created_at: str = Field(description="受理时间（RFC3339）")


class BrowserInstallJobData(BaseModel):
    """GET /api/v1/browsers/install/{job_id} 的 data：任务态即状态机快照。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(description="安装任务 ID")
    engine: str = Field(description="引擎")
    source: str = Field(description="安装来源")
    version: str | None = Field(default=None, description="目标版本")
    state: str = Field(
        description="状态机状态：precheck/downloading/verifying/.../failed"
    )
    terminal: bool = Field(description="是否已到终态（ready/failed/cancelled）")
    ok: bool = Field(description="终态且 state=ready 为 true")
    progress: float = Field(description="0-1 进度（下载按字节比例推进）")
    bytes_done: int = Field(default=0, description="已下载字节")
    bytes_total: int | None = Field(default=None, description="总字节（未知时 null）")
    message: str | None = Field(default=None, description="当前步骤说明（已脱敏）")
    reason: str = Field(default="", description="细分原因（§7.2 词表；成功后为空）")
    err_code: str | None = Field(default=None, description="reason 映射到的既有错误码")
    path: str | None = Field(
        default=None, description="装好的可执行文件路径（无 config:read 时脱敏）"
    )
    pid: int | None = Field(default=None, description="子进程 PID（排障用）")
    exit_code: int | None = Field(default=None, description="子进程退出码（终态后有值）")
    created_at: str = Field(description="受理时间")
    updated_at: str = Field(description="最近更新时间")
    started_at: str | None = Field(default=None, description="子进程开始时间")
    finished_at: str | None = Field(default=None, description="终态时间")
    poll_url: str = Field(description="轮询地址")
    events_url: str = Field(description="SSE 地址")


class BrowserVerifyRequest(BaseModel):
    """POST /api/v1/browsers/verify 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    engine: Literal["chromium", "firefox", "all"] = Field(
        default="all", description="要验证的引擎；all=两个都验"
    )
    version: str | None = Field(
        default=None, description="指定版本；null 表示按「钉版>当前>最高」解析"
    )

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str | None) -> str | None:
        """与安装请求同一套版本号字符集。"""
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if not VERSION_PATTERN.match(text):
            raise ValueError("版本号只允许字母、数字、点、下划线与短横线（1-64 字符）")
        return text


class BrowserVerifyEngineResult(BaseModel):
    """单个引擎的真启动探针结果。"""

    model_config = ConfigDict(extra="forbid")

    engine: str = Field(description="引擎")
    version: str = Field(description="被验证的托管版本")
    ok: bool = Field(description="真启动探针是否通过")
    detail: str = Field(default="", description="探针说明（单行，最多 300 字符）")
    elapsed_ms: int = Field(description="探针耗时（毫秒）")
    checked_at: str = Field(description="验证时间（RFC3339）")


class BrowserVerifyData(BaseModel):
    """POST /api/v1/browsers/verify 的 data。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(description="全部被验证的引擎都通过")
    results: list[BrowserVerifyEngineResult] = Field(
        default_factory=list, description="逐引擎结果"
    )
    checked_at: str = Field(description="验证时间（RFC3339）")


class BrowserForgetData(BaseModel):
    """DELETE /api/v1/browsers/{engine}/{version} 的 data。"""

    model_config = ConfigDict(extra="forbid")

    engine: str = Field(description="引擎")
    version: str = Field(description="被卸载的版本")
    removed: bool = Field(description="是否真的删除了文件")
    message: str = Field(default="已卸载", description="人读结果说明")
