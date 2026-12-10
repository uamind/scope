"""SCOPE 对外 API 服务：FastAPI app 工厂、请求追踪中间件与全局异常处理器（计划书 5.1 / 3.3 节）。

职责：

1. 组装 app：lifespan 里建表 + 首次启动引导 token + 拉起 TaskSupervisor
   （启动把残留活动态标 interrupted，关闭时停调度器回收子进程），
   并挂 meta / tasks / artifacts / resources 路由；
2. 统一信封：成功走 `Envelope`，失败由异常处理器产出
   `{code,message,err_code,data,request_id}`；
3. 请求追踪：为每个请求生成 `request_id`，回显到响应头 `X-Request-Id` 与 body，
   并在写操作上落审计（`api_service.audit.record_audit`：SQLite + JSONL 双写）；
4. 全局异常：`ApiError` / pydantic 校验错误 / Starlette HTTPException /
   未捕获异常，全部落到稳定 `err_code`（计划书 5.1 节错误码表）；
5. 调度器：app.state.supervisor 供任务路由依赖；测试可用 supervisor_factory
   注入不启动子进程的替身（见 api_service/tests/test_api_tasks.py）。

单 worker 是硬约束（计划书 3.2 节）：队列与并发信号量在进程内，启动器不暴露
`--workers`。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from loguru import logger
from starlette.exceptions import HTTPException as StarletteHTTPException

from api_service import artifacts as artifacts_module
from api_service import audit as audit_module
from api_service import storage
from api_service.auth import ensure_bootstrap_token
from api_service.config import (
    API_PREFIX,
    API_VERSION,
    API_VERSION_HEADER,
    REQUEST_ID_HEADER,
    APISettings,
    ensure_directories,
    get_settings,
)
from api_service.errors import ApiError, from_http_exception, internal_error
from api_service.instances.manager import InstanceManager
from api_service.models import EnvelopeJSONResponse, ensure_request_id, request_id_of
from api_service.ratelimit import TokenBucketLimiter
from api_service.routers import admin as admin_router_module
from api_service.routers import browsers as browsers_router_module
from api_service.routers import instances as instances_router_module
from api_service.routers import meta as meta_router_module
from api_service.routers import resources as resources_router_module
from api_service.routers import tasks as tasks_router_module
from api_service.supervisor import TaskSupervisor
from libs.kunkun_engine.errors import TaskError
from libs.logtools import RESOURCE_PATH

#: 调度器工厂签名：默认 TaskSupervisor(settings)；测试可注入不启子进程的替身
SupervisorFactory = Callable[[APISettings], Any]
#: 实例管理器工厂签名：默认 InstanceManager(settings, ...)；测试可注入假 launcher 的实例
InstanceManagerFactory = Callable[[APISettings], Any]
#: 浏览器安装管理器工厂签名：默认 BrowserInstallManager(settings, ...)；
#: 测试注入假子进程/假探针，不依赖真实网络与真实浏览器
BrowserInstallManagerFactory = Callable[[APISettings], Any]


def instance_token_principal(websocket: Any) -> dict[str, Any]:
    """WS 侧 API token 鉴权：把 Bearer/X-API-Key 解析成 principal（scopes 已展开）。

    CDP 的 WS 客户端通常无法设置自定义头，主流做法是用实例票据（`?ticket=`）；
    这个解析器是给"能设头"的客户端（脚本、MCP）用的第二条路——票据优先，
    没有票据才回落到 API token + `instances:cdp` scope 校验。
    """
    from api_service.auth import authenticate_request, get_request_settings

    settings = get_request_settings(websocket)
    context = authenticate_request(websocket, settings)
    return {
        "kind": "token",
        "token_id": context.token_id,
        "name": context.name,
        "scopes": context.scopes,
    }

#: WebUI 挂载路径（计划书 6.1 / 6.3 节）：与 /api/v1、/healthz 完全并列，互不遮蔽
UI_MOUNT_PATH: Final[str] = "/ui"
#: WebUI 静态资源目录名（随源码与 PyInstaller datas 一起分发）
UI_WEB_DIR_NAME: Final[str] = "ui_web"
#: WebUI 同源约束：零外链、零内联脚本/样式（计划书 6.4 节）
UI_CONTENT_SECURITY_POLICY: Final[str] = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def resolve_ui_web_dir() -> Path:
    """解析 WebUI 静态资源目录（打包后仍可用）。

    顺序：
        1. 只读资源目录 RESOURCE_PATH/ui_web：PyInstaller onefile 的 sys._MEIPASS、
           onedir 的 _internal、macOS .app/Contents/Resources；
        2. 源码根目录 ui_web：开发态与 pytest 直接跑源码时命中。

    判定用 index.html 是否存在（空目录不算命中），两处都没有时返回首选路径，
    由 create_app 决定是否挂载——缺资源只告警，不影响 API/桌面入口启动。
    """
    candidates = (
        Path(RESOURCE_PATH) / UI_WEB_DIR_NAME,
        Path(__file__).resolve().parents[1] / UI_WEB_DIR_NAME,
    )
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return candidates[0]


#: WebUI 静态资源目录（进程级解析一次；缺失时 /ui 不挂载并打告警）
UI_WEB_DIR: Final[Path] = resolve_ui_web_dir()

#: OpenAPI 顶层说明：给 AI 客户端读的接口总览
API_DESCRIPTION = """\
SCOPE（巡界）对外 API：把「扫码任务」变成可被脚本与 AI 直接调用的 HTTP 能力。

约定：
- 除 /healthz、/api/v1/version、/api/v1/openapi.json 外，所有端点都需要 token；
- 统一信封 {code, message, err_code, data, request_id}：成功判定为 HTTP 2xx 且 code == 0，
  AI 只需判断 err_code 字符串；
- 时间 RFC3339 带时区，时长字段以 _seconds 结尾（整数秒）；
- 本服务默认只监听 127.0.0.1:8787，单 worker，任务在子进程中执行。
"""

#: OpenAPI 顶层 tags：全部端点均为真实实现（T5 的占位路由已在 T14 全部拆除）
OPENAPI_TAGS: list[dict[str, Any]] = [
    {
        "name": "meta",
        "description": "健康检查、版本与能力清单：免鉴权探测 + 能力协商。",
    },
    {
        "name": "tasks",
        "description": (
            "任务生命周期：创建（支持 Idempotency-Key / dry_run / ?wait=N）、列表、详情、"
            "事件流（SSE / JSON 增量）、结果（4.5 节最小集）、取消、重试、预览。"
            "任务在子进程中执行，产物通过 /api/v1/artifacts/{id} 下载。"
        ),
    },
    {
        "name": "instances",
        "description": (
            "设备实例（2026-11-26 实例需求 P0）：创建/查询/释放/续命、全局与单 token 配额、"
            "设备锁与 TTL 回收、实例级 CDP 元数据与 WS 中转（带票据与策略）、截图、"
            "语义动作、SSE 观察台事件流（status/frame/action/closed）。"
        ),
    },
    {
        "name": "resources",
        "description": "设备池、代理连通性与脱敏配置的只读能力（T9 实现）。",
    },
    {
        "name": "admin",
        "description": "API token 签发/列表/吊销（T14 收口，需 admin scope）。",
    },
    {
        "name": "browsers",
        "description": (
            "浏览器供给（2026-11-26 供给计划 §7.1）：状态（候选全表 + 选中结论 + 托管安装）、"
            "应用内安装（异步子进程 + SSE 进度）、真启动验证、卸载。"
            "下载不在请求线程执行；失败细分一律走 details.reason，错误码仍为既有 21 个。"
        ),
    },
]


def _common_headers(request_id: str) -> dict[str, str]:
    """错误响应也要带的公共头：请求追踪 ID 与 API 版本。"""
    return {REQUEST_ID_HEADER: request_id, API_VERSION_HEADER: API_VERSION}


def _is_ui_path(path: str) -> bool:
    """判断请求是否落在 WebUI 挂载点下（/ui 与 /ui/... 都算）。"""
    return path == UI_MOUNT_PATH or path.startswith(UI_MOUNT_PATH + "/")


def _error_response(request: Request, exc: ApiError) -> EnvelopeJSONResponse:
    """把 `ApiError` 渲染成统一错误信封 + 公共响应头。"""
    request_id = request_id_of(request) or ensure_request_id(None)
    headers = dict(exc.headers)
    headers.update(_common_headers(request_id))
    return EnvelopeJSONResponse(
        status_code=exc.http_status,
        content=exc.to_envelope(request_id),
        headers=headers,
    )


def create_app(
    settings: APISettings | None = None,
    *,
    supervisor_factory: SupervisorFactory | None = None,
    instance_launcher: Any | None = None,
    instance_manager_factory: InstanceManagerFactory | None = None,
    browser_install_manager_factory: BrowserInstallManagerFactory | None = None,
    browser_install_spawn: Any | None = None,
    browser_prober: Any | None = None,
) -> FastAPI:
    """构造 FastAPI app（测试可传入指向临时目录的配置与调度器/实例/浏览器替身）。

    参数：
        settings：服务配置；None 时用进程级缓存配置。
        supervisor_factory：任务调度器工厂（默认 TaskSupervisor(settings)）。
            测试注入替身即可在不启动子进程的前提下跑通任务路由全流程。
        instance_launcher：实例启动器（默认 InstanceLauncher(settings)）。
            测试注入假 launcher 即可在不启动真 Chrome 的前提下跑通实例生命周期。
        instance_manager_factory：实例管理器工厂（默认按 settings + launcher 构造）；
            需要完全接管管理器（例如已有外部持有者）时使用。
        browser_install_manager_factory：浏览器安装管理器工厂（默认
            BrowserInstallManager(settings, spawn=..., prober=...)）。
        browser_install_spawn：浏览器安装的子进程工厂；测试注入假进程即可断言
            「受理 → 看护 → 终态」全流程，不需要真实下载。
        browser_prober：真启动探针（engine, path）-> 带 .ok 的对象；测试注入替身
            即可让 verify 不真的拉起浏览器。
    """
    resolved = settings or get_settings()
    factory: SupervisorFactory = supervisor_factory or TaskSupervisor
    storage.configure_db_path(resolved.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """启动：建目录/建表/引导 token + 拉起调度器；关闭：停调度器 + 关连接。"""
        ensure_directories(resolved)
        storage.init_db(resolved.db_path)
        ensure_bootstrap_token(resolved, db_path=resolved.db_path)
        # 审计双写：JSONL 落到 <data_dir>/audit/audit-YYYY-MM-DD.jsonl（T14 接线）
        audit_jsonl = audit_module.configure_audit(resolved)
        # 任务路由的附加 schema（幂等映射表）与过期产物清理
        tasks_router_module.ensure_aux_schema(str(resolved.db_path))
        try:
            removed = artifacts_module.cleanup_expired_artifacts(db_path=resolved.db_path)
            if removed:
                logger.info("启动清理过期产物 {} 个", len(removed))
        except Exception as exc:  # noqa: BLE001 - 清理失败不应阻断服务启动
            logger.warning("启动清理过期产物失败: {}（{}）", type(exc).__name__, exc)

        # 实例管理器：start() 会把残留活动态实例标 closed（service_restart），
        # 并起 TTL/空闲回收协程、尝试加载 CDP relay（api_service.instances.cdp_relay）
        if instance_manager_factory is not None:
            manager = instance_manager_factory(resolved)
        else:
            manager = InstanceManager(
                resolved,
                launcher=instance_launcher,
                token_principal_resolver=instance_token_principal,
            )
        await manager.start()
        app.state.instance_manager = manager
        # 调度器：start() 会把上次残留的活动态任务标 interrupted（4.2 节重启恢复）
        supervisor = factory(resolved)
        await supervisor.start()
        app.state.supervisor = supervisor
        # 浏览器供给（T9）：安装任务独立落库（browser_installs），父进程只负责
        # 「受理 + 起子进程 + 看护」；start() 会把上次残留的活动态任务标 cancelled
        # （父进程已死，其子进程也不该还在下载）
        if browser_install_manager_factory is not None:
            browser_manager = browser_install_manager_factory(resolved)
        else:
            browser_manager = browsers_router_module.BrowserInstallManager(
                resolved,
                spawn=browser_install_spawn,
                prober=browser_prober,
            )
        browser_manager.start()
        app.state.browser_install_manager = browser_manager
        app.state.started_at = time.monotonic()
        logger.info(
            "SCOPE API 服务就绪: http://{}:{}{}（并发={}，限流={}/min，数据目录={}，审计 JSONL={}）",
            resolved.host,
            resolved.port,
            API_PREFIX,
            resolved.max_concurrency,
            resolved.rate_limit_per_minute,
            resolved.data_dir,
            audit_jsonl,
        )
        try:
            yield
        finally:
            try:
                browser_manager.stop()
            except Exception as exc:  # noqa: BLE001 - 关闭阶段兜底
                logger.warning(
                    "停止浏览器安装管理器失败: {}（{}）", type(exc).__name__, exc
                )
            try:
                await manager.stop()
            except Exception as exc:  # noqa: BLE001 - 关闭阶段兜底
                logger.warning("停止实例管理器失败: {}（{}）", type(exc).__name__, exc)
            try:
                await supervisor.stop()
            except Exception as exc:  # noqa: BLE001 - 关闭阶段兜底，避免连接泄漏
                logger.warning("停止任务调度器失败: {}（{}）", type(exc).__name__, exc)
            storage.close_connections()
            logger.info("SCOPE API 服务已停止")

    app = FastAPI(
        title="SCOPE 对外 API",
        description=API_DESCRIPTION,
        version=API_VERSION,
        openapi_url=resolved.openapi_url,
        docs_url="/docs",
        redoc_url=None,
        openapi_tags=OPENAPI_TAGS,
        default_response_class=EnvelopeJSONResponse,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.started_at = time.monotonic()
    # 实例管理器在 lifespan 里创建；未进入 lifespan 时保持 None（/healthz 会跳过该块）
    app.state.instance_manager = None
    # 浏览器安装管理器同上：未进 lifespan 时路由会惰性建一个兜底实例
    app.state.browser_install_manager = None
    # 内存限流器：token+IP 维度，429 带 Retry-After（计划书 7.6 节）
    app.state.rate_limiter = TokenBucketLimiter(
        limit_per_window=resolved.rate_limit_per_minute,
        window_seconds=resolved.rate_limit_window_seconds,
    )

    if resolved.cors_origins:
        # CORS 默认关闭；只有显式配置白名单才开启（计划书 7.2 节）
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        """生成/透传 request_id，回显公共响应头，并给写操作落审计（SQLite + JSONL）。"""
        request.state.request_id = ensure_request_id(request.headers.get(REQUEST_ID_HEADER))
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000.0
        response.headers.update(_common_headers(request.state.request_id))
        if _is_ui_path(request.url.path):
            # WebUI 只允许同源资源：CSP 拦外链/内联，nosniff 防类型嗅探，
            # no-cache 保证升级后不会继续跑浏览器缓存里的旧骨架
            response.headers.setdefault("Content-Security-Policy", UI_CONTENT_SECURITY_POLICY)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault("Cache-Control", "no-cache")
        logger.debug(
            "{} {} -> {} ({:.1f}ms, request_id={})",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request.state.request_id,
        )
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path.startswith(
            API_PREFIX
        ):
            # T14：绕统一审计入口，SQLite 行与 JSONL 行共用同一 request_id
            audit_module.record_audit(
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                request_id=request.state.request_id,
                token_id=getattr(request.state, "token_id", None),
                ip=getattr(getattr(request, "client", None), "host", None),
                db_path=resolved.db_path,
            )
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> EnvelopeJSONResponse:
        """业务异常：`code` 取 HTTP 状态码别名，`err_code` 为稳定字符串。"""
        if exc.http_status >= 500:
            logger.error("API 业务异常 {} {}: {}", request.method, request.url.path, exc)
        return _error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> EnvelopeJSONResponse:
        """请求校验错误统一转 `invalid_spec`（422），字段路径放进 `data.fields[]`。"""
        # RequestValidationError 与 pydantic.ValidationError 都有 errors()，
        # from_validation_error 只依赖该协议，可直接复用。
        task_error = TaskError.from_validation_error(exc)  # type: ignore[arg-type]
        api_error = ApiError(
            task_error.code,
            task_error.message,
            hint=task_error.hint,
            retriable=False,
            fields=task_error.fields,
        )
        return _error_response(request, api_error)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> EnvelopeJSONResponse:
        """路由不存在/方法不允许等 FastAPI 自身异常也落到稳定信封。"""
        return _error_response(request, from_http_exception(exc))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> EnvelopeJSONResponse:
        """兜底：未捕获异常返回 500 internal_error，request_id 必带、细节只进日志。"""
        request_id = request_id_of(request) or ensure_request_id(None)
        logger.opt(exception=exc).error(
            "未捕获异常 {} {}（request_id={}）", request.method, request.url.path, request_id
        )
        return _error_response(request, internal_error())

    # 路由挂载：meta 自带完整路径；tasks/resources/admin 各自带 prefix；
    # artifacts 是任务产物的附属资源（/api/v1/artifacts/{id}），单独挂载
    app.include_router(meta_router_module.router)
    app.include_router(tasks_router_module.router)
    app.include_router(tasks_router_module.artifacts_router)
    app.include_router(instances_router_module.router)
    app.include_router(browsers_router_module.router)
    app.include_router(resources_router_module.router)
    app.include_router(admin_router_module.router)

    # WebUI 静态托管：/ui 下是纯静态资源，与 /api/v1、/healthz 各走各的路由，
    # StaticFiles 的 html=True 让 /ui/ 直接返回 index.html（计划书 6.1 节）。
    # 目录缺失时只告警，避免打包漏资源把整个 API 服务拖死。
    if (UI_WEB_DIR / "index.html").is_file():
        app.mount(UI_MOUNT_PATH, StaticFiles(directory=UI_WEB_DIR, html=True), name="ui")
    else:
        logger.warning(
            "未找到 WebUI 静态目录 {}：/ui 不可用，请确认打包产物包含 {}/",
            UI_WEB_DIR,
            UI_WEB_DIR_NAME,
        )

    return app


#: uvicorn 字符串入口（uvicorn api_service.main:app）与打包后的默认实例
app = create_app()
