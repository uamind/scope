"""meta 路由：健康检查、版本与能力清单（计划书 5.2 / 7.5 节）。

- `GET /healthz`：**免鉴权**，存活 + 就绪分层（浏览器可解析、设备库可读、
  DB 可写）；任一检查不通过返回 503，便于负载均衡/探针摘流（10.3 节）。
- `GET /api/v1/version`：**免鉴权**，app/package/api 三版本（9.2 节第 10 项）。
- `GET /api/v1/capabilities`：需要 `read` scope，返回模式/引擎/限制/能力开关，
  让 AI 用它决定能调什么，而不是硬编码假设（5.5 节）。
- `GET /api/v1/tools.json`：**免鉴权**，返回 10 个 MCP / function-calling 工具定义
  （T10 交付的工具层，T12 收口接入服务端）：与 MCP Server 的 `tools/list`
  是同一份数据（`api_service.tools.build_tools_payload()`），幂等只读。

响应里不出现本机绝对路径、密钥或代理口令（9.2 节第 7 项"无泄密"）。
"""

from __future__ import annotations

import platform
import time
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, Request
from loguru import logger

from api_service import storage
from api_service.auth import SCOPES, AuthContext, get_request_settings, require_scopes
from api_service.config import API_PREFIX, API_VERSION, APISettings
from api_service.models import (
    BrowserStatus,
    CapabilitiesData,
    CapabilitiesLimits,
    CdpCapabilities,
    DatabaseStatus,
    DeviceLibraryStatus,
    Envelope,
    EnvelopeJSONResponse,
    FeatureFlags,
    HealthzData,
    InstanceHealthStatus,
    VersionData,
    envelope,
    now_rfc3339,
    request_id_of,
)
from libs import browser_readiness
from libs.browser_paths import resolve_chrome_path, resolve_firefox_path
from libs.device_config import load_device_config, resolve_device_config_file
from libs.kunkun_engine.spec import (
    MAX_SCAN_COUNT,
    MAX_TARGET_URLS,
    MAX_TASK_COUNT,
    MAX_TIMEOUT_SECONDS,
    MAX_VISION_CALLS,
    MIN_TIMEOUT_SECONDS,
    BrowserEngine,
    ScanMode,
    TaskState,
)

router = APIRouter(tags=["meta"])

#: 健康检查失败（未就绪）时的说明，避免把异常细节暴露给外部
_NOT_READY_MESSAGE = "degraded"


def resolve_browser_status(settings: APISettings) -> BrowserStatus:
    """检查浏览器内核是否可用（只回布尔值，不回本机路径）。

    「可用」= 可执行文件可解析；探针启用（`KUNKUN_BROWSER_PROBE=1`）时还要求
    **真能启动**——只判路径会让 `/healthz` 说谎：本机实测「路径存在 +
    `firefox --version` 能跑」时 Playwright Firefox 仍起不来（计划书 §二/§三 F1）。
    未开开关时判定与 2.8.0 逐字一致。探针失败只降级为 False 并打一条 warning，
    不新增字段（`BrowserStatus` 三字段被契约测试冻结）。
    """
    firefox_available = False
    chromium_available = False
    # 路径解析统一委托 libs.browser_provision.api（libs.browser_paths 是兼容壳，
    # 保留 2.9.0 的签名与「路径存在即可用」语义，见计划书 §4.4）。
    try:
        firefox_available = resolve_firefox_path(settings.resource_dir) is not None
    except Exception as exc:  # noqa: BLE001 - 健康检查不允许抛异常
        logger.warning("解析 Firefox 路径失败: {}", exc)
    if firefox_available:
        # 探针默认关闭：未开开关时该调用恒 True，判定零变化；开启时以真实启动为准，
        # 与引擎 R2 回退同源（libs.browser_readiness 内的同一份 TTL 缓存）。
        firefox_available = browser_readiness.firefox_launchable()
    try:
        chromium_available = resolve_chrome_path() is not None
    except Exception as exc:  # noqa: BLE001
        logger.warning("解析 Chromium 路径失败: {}", exc)
    return BrowserStatus(
        firefox_available=firefox_available,
        chromium_available=chromium_available,
        available=firefox_available or chromium_available,
    )


def resolve_device_library_status(settings: APISettings) -> DeviceLibraryStatus:
    """检查设备库是否可读，并统计各模式设备数（失败原因已脱敏）。"""
    try:
        config_file = resolve_device_config_file(settings.runtime_dir, settings.resource_dir)
        config = load_device_config(config_file)
    except Exception as exc:  # noqa: BLE001 - 缺失/解密失败都算未就绪
        logger.warning("设备库不可用: {}", exc)
        return DeviceLibraryStatus(
            available=False,
            file_name="",
            device_count=0,
            mode_counts={},
            error=f"设备库不可用（{type(exc).__name__}）",
        )

    modes = config.get("modes") or {}
    mode_counts: dict[str, int] = {}
    for mode, pool in modes.items():
        if not isinstance(pool, dict):
            continue
        mode_counts[str(mode)] = len(pool.get("android") or []) + len(pool.get("iphone") or [])
    device_count = sum(mode_counts.values())
    return DeviceLibraryStatus(
        available=device_count > 0,
        file_name=config_file.name,
        device_count=device_count,
        mode_counts=mode_counts,
        error=None if device_count > 0 else "设备库为空",
    )


def resolve_instance_status(request: Request) -> InstanceHealthStatus | None:
    """实例总览：管理器未就绪（例如未跑 lifespan）时返回 None，不影响就绪判定。

    需求文档 §4.1 FR-1.13：`/healthz` 的活跃实例数在服务重启后必须为 0，
    因此这里只读管理器的进程内状态（不查 DB，也不启动任何东西）。
    """
    state = getattr(getattr(request, "app", None), "state", None)
    manager = getattr(state, "instance_manager", None) if state is not None else None
    if manager is None:
        return None
    try:
        summary = manager.summary()
    except Exception as exc:  # noqa: BLE001 - 健康检查不允许抛异常
        logger.warning("读取实例总览失败: {}", type(exc).__name__)
        return None
    return InstanceHealthStatus(
        active=int(summary.get("active") or 0),
        total=int(summary.get("total") or 0),
        max_instances=int(summary.get("max_instances") or 0),
        by_status={str(k): int(v) for k, v in (summary.get("by_status") or {}).items()},
        relay_available=bool(summary.get("relay_available")),
    )


def resolve_database_status(settings: APISettings) -> DatabaseStatus:
    """检查 SQLite 可写并读取 schema 版本。"""
    ok, error = storage.ping(settings.db_path)
    schema_version = storage.get_schema_version(settings.db_path) if ok else None
    return DatabaseStatus(ok=ok, schema_version=schema_version, error=error)


@router.get(
    "/healthz",
    response_model=Envelope[HealthzData],
    summary="健康检查：存活 + 就绪（免鉴权）",
    description=(
        "用于负载均衡/容器探针与调用方自检。ready=true 需要同时满足：浏览器内核可解析、"
        "设备库可读、SQLite 可写。ready=false 时 HTTP 状态码为 503，body 仍是统一信封。"
        "本端点为只读探测，不启动浏览器、不消耗代理，单次耗时 <100ms。"
    ),
    responses={503: {"description": "服务未就绪（ready=false），body 仍为统一信封"}},
)
async def healthz(request: Request) -> EnvelopeJSONResponse:
    """返回存活状态、就绪状态与队列深度。"""
    settings = get_request_settings(request)
    started_at = float(getattr(request.app.state, "started_at", time.monotonic()))
    browser = resolve_browser_status(settings)
    device_library = resolve_device_library_status(settings)
    database = resolve_database_status(settings)
    ready = bool(browser.available and device_library.available and database.ok)
    data = HealthzData(
        status="ok" if ready else "degraded",
        alive=True,
        ready=ready,
        queue_depth=storage.queue_depth(settings.db_path),
        running_tasks=storage.running_task_count(settings.db_path),
        instances=resolve_instance_status(request),
        browser=browser,
        device_library=device_library,
        database=database,
        api_version=API_VERSION,
        app_version=_app_version(),
        uptime_seconds=int(max(0.0, time.monotonic() - started_at)),
        checked_at=now_rfc3339(),
    )
    body = envelope(
        data.model_dump(),
        message="ok" if ready else _NOT_READY_MESSAGE,
        request_id=request_id_of(request),
        code=0 if ready else 503,
    )
    return EnvelopeJSONResponse(status_code=200 if ready else 503, content=body)


def _app_version() -> str:
    """读取应用版本（运行时读取，版本同步由 T12 统一处理）。"""
    from config import configs

    return str(configs.APP_VERSION)


@router.get(
    f"{API_PREFIX}/version",
    response_model=Envelope[VersionData],
    summary="版本信息：app / package / api（免鉴权）",
    description=(
        "返回应用版本、包版本与 API 版本，用于调用方判断兼容性。三处版本分别对应 "
        "config/configs.py 的 APP_VERSION、PYPROJECT_PACKAGE_VERSION 与路径 /api/v1。"
        "只读、幂等、无副作用。"
    ),
)
async def get_version(request: Request) -> dict[str, Any]:
    """返回三版本与 OpenAPI 地址。"""
    from config import configs

    settings = get_request_settings(request)
    data = VersionData(
        app_name=str(configs.APP_NAME),
        app_version=str(configs.APP_VERSION),
        package_version=str(configs.PYPROJECT_PACKAGE_VERSION),
        api_version=API_VERSION,
        api_prefix=API_PREFIX,
        openapi_url=settings.openapi_url,
        python_version=platform.python_version(),
    )
    return envelope(data.model_dump(), request_id=request_id_of(request))


@router.get(
    f"{API_PREFIX}/capabilities",
    response_model=Envelope[CapabilitiesData],
    summary="能力清单：模式/引擎/限制/能力开关（需要 read scope）",
    description=(
        "AI 调用方应先读本接口再决定怎么调：limits 给出参数硬限制，feature_flags "
        "说明当前版本哪些端点已经实现（false 表示尚未启用，调用会失败）。只读、幂等、无副作用。"
    ),
)
async def get_capabilities(
    request: Request,
    _context: AuthContext = Depends(require_scopes("read")),
) -> dict[str, Any]:
    """返回模式、引擎、任务状态、配额与能力开关。"""
    settings = get_request_settings(request)
    data = CapabilitiesData(
        api_version=API_VERSION,
        app_name=str(_app_name()),
        app_version=_app_version(),
        package_version=_package_version(),
        scopes=list(SCOPES),
        scan_modes=[mode.value for mode in ScanMode],
        browser_engines=[engine.value for engine in BrowserEngine],
        task_states=[state.value for state in TaskState],
        limits=CapabilitiesLimits(
            max_task_count=MAX_TASK_COUNT,
            max_scan_count=MAX_SCAN_COUNT,
            max_target_urls=MAX_TARGET_URLS,
            min_timeout_seconds=MIN_TIMEOUT_SECONDS,
            max_timeout_seconds=MAX_TIMEOUT_SECONDS,
            max_vision_calls=MAX_VISION_CALLS,
            max_concurrency=settings.max_concurrency,
            token_concurrency=settings.token_concurrency,
            queue_size=settings.queue_size,
            rate_limit_per_minute=settings.rate_limit_per_minute,
            max_instances=settings.max_instances,
            instance_token_limit=settings.instance_token_limit,
            instance_ttl_seconds=settings.instance_ttl_seconds,
            instance_idle_seconds=settings.instance_idle_seconds,
            instance_max_connections=settings.instance_max_connections,
        ),
        feature_flags=FeatureFlags(),  # T6 起按实现进度逐个置 True
        cdp=CdpCapabilities(protocol="1.3", transports=["relay", "direct"]),
        deprecations=[],
    )
    return envelope(data.model_dump(), request_id=request_id_of(request))


@lru_cache(maxsize=1)
def tools_payload() -> dict[str, Any]:
    """返回工具定义（缓存：tools 是静态定义，进程内只需构造一次）。

    延迟 import `api_service.tools`，避免服务启动即在 meta 路由上引入 httpx 与
    引擎契约模块；同一份 payload 与 MCP Server 的 tools/list 完全一致。
    """
    from api_service.tools import build_tools_payload

    return build_tools_payload()


@router.get(
    f"{API_PREFIX}/tools.json",
    response_model=Envelope[dict[str, Any]],
    summary="MCP / function-calling 工具定义（免鉴权）",
    description=(
        "返回 10 个可直接交给 LLM 的工具定义（name/title/description/inputSchema/"
        "annotations），与 MCP Server 的 tools/list 是同一份数据，可被 OpenAI "
        "function-calling、Coze、Dify 等直接消费。免鉴权、幂等、只读，不启动浏览器、"
        "不消耗代理；AI 客户端应先读 /capabilities 与本接口再决定调用哪个端点。"
    ),
)
async def get_tools(request: Request) -> dict[str, Any]:
    """返回信封包裹的 `{"tools": [...]}`（10 个工具，顺序固定）。"""
    return envelope(tools_payload(), request_id=request_id_of(request))


def _app_name() -> str:
    """读取应用名（运行时读取，便于测试 monkeypatch 常量）。"""
    from config import configs

    return str(configs.APP_NAME)


def _package_version() -> str:
    """读取包版本（运行时读取）。"""
    from config import configs

    return str(configs.PYPROJECT_PACKAGE_VERSION)
