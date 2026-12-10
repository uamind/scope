"""浏览器供给路由（计划书 §7.1 / §7.2 / §7.3，T9）。

六个端点（前缀 /api/v1/browsers）：

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| GET | /browsers | read | 两引擎候选全表 + 选中结论 + 托管安装（路径按 config:read 脱敏） |
| POST | /browsers/install | admin | 受理安装 → 202 {job_id}；下载在子进程里做 |
| GET | /browsers/install/{job_id} | read | 安装任务状态（state/progress/reason/bytes） |
| GET | /browsers/install/{job_id}/events | read | SSE 进度（browser.install.*） |
| POST | /browsers/verify | admin | 真启动探针并回写 manifest 状态 |
| DELETE | /browsers/{engine}/{version} | admin | 卸载（有租约 → 409 lease_held） |

设计约束（改动前先读）：

1. **错误语义零新增码**：所有失败都映射到既有的 21 个 err_code，细分一律走
   details.reason（browser_not_installed / browser_broken / unsupported_platform /
   install_in_progress / download_failed / checksum_mismatch / disk_full /
   offline_artifact_missing / lease_held）。映射表是
   libs.browser_provision.errors.ERROR_CODES —— 本模块不复制第二份。
2. **不在请求线程里下载**：POST /install 只做「便宜的 precheck + 落任务行 + 起子进程」，
   真正的下载/校验/解压/登记/探针在 multiprocessing('spawn') 子进程里执行，
   子进程把自己写进 browser_installs（schema v3，独立落库，不复用 tasks 表）。
3. **/healthz 形状不变**：BrowserStatus 三字段（firefox_available /
   chromium_available / available）语义与形状都不动，细分信息只在本路由返回。
4. **路径脱敏**：没有 config:read scope 时 path 一律回 <redacted-path>，detail 回 null，
   explanation / message 过 api_service.audit.redact（与审计、资源和日志同一套规则）。
   注意 scope 表里 read 蕴含 config:read，因此当前能调 /browsers 的 token 都能看到
   绝对路径；脱敏分支在「只授 tasks:read 这类窄 scope」时才生效（权限表变更即生效，
   单测直接覆盖分支）。
5. **selected 为 null 必须带 explanation**：逐条列出「为什么没有」——
   no_candidate（一个候选都没枚举到）或 all_rejected（全部被闸门拦下，逐条 reason）。
6. **子进程可注入**：测试通过 create_app(browser_install_spawn=...,
   browser_prober=...) 注入替身，不依赖真实网络与真实浏览器。
7. **探针唯一入口 = browser_readiness.kernel_ready**（计划书 §4.3 闸门⑧ / §7.3 verify）：
   本模块不再自己拼 Playwright 启动、也不引用 browser_readiness 的任何私有名。
   t25 给 kernel_ready 加了关键字-only 的 executable= / timeout=（默认行为不变，
   缓存键为 (kernel, realpath(executable))），CLI（browser_provision.cli）与 API
   因此走同一份实现——双层实现迟早会漂移，而私有名随时会被改掉。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import StreamingResponse
from loguru import logger

from api_service import storage
from api_service.audit import REDACTED_PATH, redact_text
from api_service.auth import ADMIN_SCOPE, AuthContext, get_request_settings, require_scopes
from api_service.config import API_PREFIX, APISettings
from api_service.errors import ApiError
from api_service.events import SSE_CONTENT_TYPE, SSE_HEADERS
from api_service.models import (
    BrowserCandidateView,
    BrowserEngineChoice,
    BrowserEngineStatusData,
    BrowserForgetData,
    BrowserHostView,
    BrowserInstallAccepted,
    BrowserInstallJobData,
    BrowserInstallRecordView,
    BrowserInstallRequest,
    BrowserLockView,
    BrowserManifestView,
    BrowsersStatusData,
    BrowserVerifyData,
    BrowserVerifyEngineResult,
    BrowserVerifyRequest,
    Envelope,
    VERSION_PATTERN,
    envelope,
    now_rfc3339,
    request_id_of,
)
from libs.browser_provision import api as provision_api
from libs.browser_provision import errors as provision_errors
from libs.browser_provision import install as provision_install
from libs.browser_provision import lock as provision_lock
from libs.browser_provision import manifest as provision_manifest
from libs.browser_provision import types as provision_types
from libs.browser_provision import validate as provision_validate
from libs.kunkun_engine.errors import ErrCode, FieldError

__all__ = [
    "BROWSERS_PATH",
    "BrowserInstallManager",
    "DEFAULT_PROBE_TIMEOUT_SECONDS",
    "InstallSpawnSpec",
    "ProbeOutcome",
    "build_status",
    "default_prober",
    "install_worker_main",
    "paths_masked_for",
    "router",
]

#: 路由前缀（与 API_PREFIX 拼在一起，OpenAPI 上的 path 是 /api/v1/browsers/...）
router = APIRouter(prefix=f"{API_PREFIX}/browsers", tags=["browsers"])
#: 状态端点的完整前缀（拼 poll_url / events_url 用）
BROWSERS_PATH: Final[str] = f"{API_PREFIX}/browsers"

#: 回绝对路径所需的 scope（计划书 §7.1「路径按 scope 脱敏」）
PATH_SCOPE: Final[str] = "config:read"
#: 只读 scope：状态/任务/事件三个端点
READ_SCOPE: Final[str] = "read"

#: SSE 轮询与心跳（状态行变化才发帧，心跳避免中间代理断流）
STREAM_POLL_SECONDS: Final[float] = 0.2
STREAM_HEARTBEAT_SECONDS: Final[float] = 15.0
#: 真启动探针默认硬超时（与 libs.browser_readiness 的默认值一致）
DEFAULT_PROBE_TIMEOUT_SECONDS: Final[float] = 8.0
#: 探针说明长度上限（只进 detail，不进行为契约）
_MAX_DETAIL_LENGTH: Final[int] = 300

#: 下载阶段进度区间：5% 起步、下载占 75%（按字节比例推进），之后按状态跳变
_DOWNLOAD_START: Final[float] = 0.05
_DOWNLOAD_SPAN: Final[float] = 0.75
_STATE_PROGRESS: Final[dict[str, float]] = {
    "idle": 1.0,
    "precheck": 0.02,
    "downloading": _DOWNLOAD_START,
    "retrying": _DOWNLOAD_START,
    "verifying": 0.85,
    "extracting": 0.90,
    "registering": 0.95,
    "probing": 0.97,
    "ready": 1.0,
}
#: 安装失败时的细分 reason 缺失兜底（映射到 internal_error 500）
DEFAULT_FAILURE_REASON: Final[str] = "internal_error"

#: SSE 事件命名空间（计划书 §7.1：browser.install.*）
SSE_EVENT_PROGRESS: Final[str] = "browser.install.progress"
SSE_EVENT_SUCCEEDED: Final[str] = "browser.install.succeeded"
SSE_EVENT_FAILED: Final[str] = "browser.install.failed"


# --------------------------------------------------------------------------- #
# 脱敏
# --------------------------------------------------------------------------- #


def paths_masked_for(context: AuthContext) -> bool:
    """调用方是否需要路径脱敏（只有带 config:read 的 token 才回绝对路径）。"""
    return PATH_SCOPE not in context.scopes


def _masked_path(path: str | None, masked: bool) -> str | None:
    """路径字段脱敏：None 原样；masked 时统一替换成 <redacted-path>。"""
    if path is None:
        return None
    return REDACTED_PATH if masked else path


def _masked_text(text: str | None, masked: bool) -> str | None:
    """文本字段脱敏（explanation/message/detail）：masked 时抹掉绝对路径与凭据。"""
    if text is None:
        return None
    return redact_text(text) if masked else text


def _detail_of(text: str | None) -> str | None:
    """探针/安装说明压成单行并限长（只进 detail，不进机读契约）。"""
    if not text:
        return None
    line = " ".join(str(text).split())
    return line[:_MAX_DETAIL_LENGTH] if line else None


# --------------------------------------------------------------------------- #
# 错误映射（零新增码：reason → 既有 err_code + HTTP 状态）
# --------------------------------------------------------------------------- #


def _provision_error(
    reason: str,
    message: str,
    *,
    hint: str | None = None,
    data: dict[str, Any] | None = None,
) -> ApiError:
    """按 libs.browser_provision.errors 的映射表构造 ApiError（不新增错误码）。"""
    code = ErrCode(provision_errors.error_code_for(reason))
    status = provision_errors.http_status_for(reason)
    details: dict[str, Any] = {"reason": reason}
    for key, value in (data or {}).items():
        if value is not None:
            details[key] = value
    retriable = code in {ErrCode.QUEUE_FULL, ErrCode.RATE_LIMITED, ErrCode.INTERNAL_ERROR}
    return ApiError(
        code,
        message,
        hint=hint,
        retriable=retriable,
        data=details,
        http_status=status,
    )


def _from_provision_exc(exc: provision_errors.ProvisionError) -> ApiError:
    """供给层异常 → ApiError（reason 原样进 details，错误码由映射表决定）。"""
    details = dict(exc.to_details())
    reason = str(details.pop("reason", exc.reason))
    return _provision_error(reason, exc.detail or f"{reason}", data=details)


def _from_lock_error(exc: provision_lock.LockError) -> ApiError:
    """lock 表异常（lock_missing / lock_schema_mismatch / LockBusy）→ ApiError。"""
    reason = str(getattr(exc, "reason", "internal_error"))
    if isinstance(exc, provision_lock.LockBusy):
        reason = "install_in_progress"
    return _provision_error(reason, str(exc) or reason)


def _from_manifest_error(exc: provision_manifest.ManifestError) -> ApiError:
    """manifest 异常 → ApiError（browser_not_installed / browser_broken / ...）。"""
    reason = str(getattr(exc, "reason", "internal_error"))
    return _provision_error(reason, str(exc) or reason)


# --------------------------------------------------------------------------- #
# 真启动探针
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    """一次真启动探针的结果（install/validate 只读 .ok，detail 供 UI）。"""

    ok: bool
    detail: str = ""
    elapsed_ms: int = 0


def default_prober(engine: str, path: str) -> ProbeOutcome:
    """默认探针：真启动一次浏览器并立即关闭（硬超时，失败不抛异常）。

    **探针唯一入口 = libs.browser_readiness.kernel_ready**（见模块 docstring 第 7 条）。
    kernel_ready 已经处理了「启动线程 join 上限 + 超时按不可用 + Playwright 延迟
    import + 结果缓存」；本函数只做两件事：

    1. 把候选路径通过关键字-only 的 executable= 传进去（t25 新增的公开口径），
       超时沿用 KUNKUN_BROWSER_PROBE_TIMEOUT（非法值由 kernel_ready 回落默认）；
    2. 把 ReadinessResult(ok, detail) 映射成 API 既有的 ProbeOutcome，并用
       time.monotonic() 在外面包一层 elapsed_ms（不改 kernel_ready 的签名）。

    注意：kernel_ready 对 (kernel, realpath(executable)) 做了 600s 进程内缓存，
    短时间内重复 verify 可能拿到 cached=True 的结果——这是「一次进程只真启动一次」
    的既有取舍（与 CLI --browser-verify 一致），需要重新拉起时重启服务即可。
    """
    try:
        from libs import browser_readiness
    except Exception as exc:  # noqa: BLE001 - 探针模块不可用时按「起不来」处理
        return ProbeOutcome(ok=False, detail=f"探针模块不可用：{type(exc).__name__}")

    timeout_seconds = DEFAULT_PROBE_TIMEOUT_SECONDS
    try:
        timeout_seconds = float(browser_readiness.probe_timeout_seconds())
    except Exception:  # noqa: BLE001 - 环境变量非法时回落默认
        pass
    started = time.monotonic()
    try:
        result = browser_readiness.kernel_ready(
            engine, executable=path, timeout=timeout_seconds
        )
        ok = bool(result.ok)
        detail = str(result.detail or "")
    except Exception as exc:  # noqa: BLE001 - 探针不允许把异常抛给路由
        ok, detail = False, f"探针异常：{type(exc).__name__}: {exc}"
    return ProbeOutcome(
        ok=ok,
        detail=_detail_of(detail) or "",
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )


# --------------------------------------------------------------------------- #
# 安装任务：子进程规格、worker 入口、管理器
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class InstallSpawnSpec:
    """传给子进程的一次安装规格（全部是基本类型，可被 spawn 序列化）。"""

    job_id: str
    db_path: str
    browsers_root: str
    engine: str
    version: str
    mirror: str | None = None
    offline_dir: str | None = None
    force: bool = False
    skip_probe: bool = False


class InstallProcess(Protocol):
    """子进程替身的最小协议（multiprocessing.Process 与测试假对象都满足）。"""

    pid: int | None

    def join(self, timeout: float | None = None) -> None: ...

    def is_alive(self) -> bool: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


#: 子进程工厂：默认 multiprocessing('spawn')；测试注入假进程
SpawnFn = Callable[[InstallSpawnSpec], InstallProcess]


def _default_spawn(spec: InstallSpawnSpec) -> InstallProcess:
    """默认子进程：multiprocessing 的 spawn 上下文（与 TaskSupervisor 同一套取舍）。

    为什么用 spawn 而不是 subprocess 加 -m：打包成 PyInstaller 单文件后
    sys.executable 是应用自身，-m api_service... 不存在；spawn 走的是
    「冻结入口 + 序列化 target」，打包与源码态都能跑。
    """
    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=install_worker_main,
        args=(spec,),
        name=f"browser-install-{spec.job_id}",
        daemon=True,
    )
    process.start()
    return process  # type: ignore[return-value]


def _progress_for(
    state: str, bytes_done: int = 0, bytes_total: int | None = None
) -> float:
    """状态 + 字节数 → 0-1 进度（下载阶段按字节比例推进，其余按状态跳变）。"""
    if state == "downloading" and bytes_total:
        ratio = min(1.0, max(0.0, float(bytes_done) / float(bytes_total)))
        return min(1.0, _DOWNLOAD_START + _DOWNLOAD_SPAN * ratio)
    return _STATE_PROGRESS.get(state, 0.0)


def _event_to_row(spec: InstallSpawnSpec, event: provision_install.InstallEvent) -> None:
    """把一条 InstallEvent 写进 browser_installs（子进程侧，失败只告警）。"""
    state = event.state
    reason = event.reason or None
    failed = state in {"failed", "cancelled"}
    try:
        storage.update_browser_install(
            spec.job_id,
            db_path=spec.db_path,
            state=state,
            progress=_progress_for(state, event.bytes_done, event.bytes_total),
            bytes_done=event.bytes_done or None,
            bytes_total=event.bytes_total,
            message=event.message or None,
            reason=reason if failed else None,
            err_code=provision_errors.error_code_for(reason) if failed and reason else None,
        )
    except Exception as exc:  # noqa: BLE001 - 进度写失败不能把安装带崩
        logger.warning("写入浏览器安装进度失败 job={} state={}: {}", spec.job_id, state, exc)


def install_worker_main(spec: InstallSpawnSpec) -> int:
    """子进程入口：执行一次安装，把进度/结果写回 browser_installs。

    返回退出码：0 成功（state=ready）、1 失败（state=failed + reason）。
    install() 抛 ProvisionError 之前已经发过 state=failed 事件；这里再补一条
    带 message 的终态，保证父进程/SSE 一定能读到原因。
    """
    logger.info(
        "浏览器安装子进程启动: job={} engine={} version={}",
        spec.job_id,
        spec.engine,
        spec.version,
    )

    def events(event: provision_install.InstallEvent) -> None:
        _event_to_row(spec, event)

    options = provision_install.InstallOptions(
        engine=spec.engine,
        version=spec.version,
        mirror=spec.mirror,
        offline_dir=spec.offline_dir,
        skip_probe=spec.skip_probe,
        force=spec.force,
    )
    prober = None if spec.skip_probe else default_prober
    try:
        result = provision_install.install(
            options,
            browsers_root=spec.browsers_root,
            events=events,
            prober=prober,
        )
    except provision_errors.ProvisionError as exc:
        storage.update_browser_install(
            spec.job_id,
            db_path=spec.db_path,
            state="failed",
            reason=exc.reason,
            err_code=exc.err_code,
            message=exc.detail or f"{exc.reason}",
        )
        logger.warning(
            "浏览器安装失败: job={} reason={} detail={}",
            spec.job_id,
            exc.reason,
            exc.detail,
        )
        return 1
    except BaseException as exc:  # noqa: BLE001 - 子进程不能把异常留成僵尸行
        storage.update_browser_install(
            spec.job_id,
            db_path=spec.db_path,
            state="failed",
            reason=DEFAULT_FAILURE_REASON,
            err_code="internal_error",
            message=f"安装异常：{type(exc).__name__}: {exc}",
        )
        logger.opt(exception=exc).error("浏览器安装异常: job={}", spec.job_id)
        return 1

    storage.update_browser_install(
        spec.job_id,
        db_path=spec.db_path,
        state="ready",
        progress=1.0,
        version=result.version,
        path=result.path,
        message=result.detail or None,
        reason="",
    )
    logger.info(
        "浏览器安装完成: job={} engine={} version={}",
        spec.job_id,
        result.engine,
        result.version,
    )
    return 0


class BrowserInstallManager:
    """安装任务的父进程侧：单飞、起子进程、看护、状态读取。

    生命周期：start()（把上次残留的活动态标 cancelled）→ 多次 submit() →
    stop()（终止未完成的子进程）。
    """

    def __init__(
        self,
        settings: APISettings,
        *,
        spawn: SpawnFn | None = None,
        prober: Callable[[str, str], Any] | None = None,
        poll_interval: float = STREAM_POLL_SECONDS,
    ) -> None:
        self.settings = settings
        self.db_path = str(settings.db_path)
        self.browsers_root = provision_manifest.browsers_dir(settings.runtime_dir)
        self.prober = prober if prober is not None else default_prober
        self.poll_interval = max(0.05, float(poll_interval))
        self._spawn: SpawnFn = spawn or _default_spawn
        self._guard = threading.Lock()
        self._live: dict[str, InstallProcess] = {}
        self._monitors: dict[str, threading.Thread] = {}

    # ---------------------------------------------------------------- 生命周期

    def start(self) -> int:
        """启动：恢复上次残留的安装任务（父进程已死 → state=cancelled）。"""
        recovered = storage.recover_unfinished_browser_installs(self.db_path)
        if recovered:
            logger.warning("启动清理残留浏览器安装任务 {} 条（标记 cancelled）", recovered)
        return recovered

    def stop(self) -> None:
        """停止：终止仍在跑的子进程，并把它们的任务行标 cancelled。"""
        for job_id, process in list(self._live.items()):
            try:
                if process.is_alive():
                    process.terminate()
            except Exception as exc:  # noqa: BLE001 - 关闭阶段兜底
                logger.warning("终止浏览器安装子进程失败 job={}: {}", job_id, exc)
            try:
                storage.update_browser_install(
                    job_id,
                    db_path=self.db_path,
                    state="cancelled",
                    reason="cancelled",
                    err_code="internal_error",
                    message="服务停止，安装任务已中断；重启后请重新发起安装",
                )
            except Exception as exc:  # noqa: BLE001 - 关闭阶段兜底
                logger.warning("标记安装任务 cancelled 失败 job={}: {}", job_id, exc)
        self._live.clear()

    # ---------------------------------------------------------------- 查询

    @property
    def spawn(self) -> SpawnFn:
        """当前使用的子进程工厂（默认 multiprocessing spawn；测试可断言接线）。"""
        return self._spawn

    def job(self, job_id: str) -> dict[str, Any] | None:
        """读一个安装任务行（不存在返回 None）。"""
        return storage.get_browser_install(job_id, self.db_path)

    def live_jobs(self) -> tuple[str, ...]:
        """当前仍在父进程登记表里的 job（测试断言无残留子进程用）。"""
        return tuple(self._live)

    # ---------------------------------------------------------------- 受理

    def submit(
        self,
        payload: BrowserInstallRequest,
        *,
        token_id: str | None = None,
        client_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """受理一次安装：precheck（同步、便宜）→ 落任务行 → 起子进程。

        抛：
            ApiError：precheck 失败（unsupported_platform / offline_artifact_missing /
                disk_full / lock_missing / insecure_mirror 等）或已有安装在进行
                （queue_full + reason=install_in_progress）。
        """
        with self._guard:
            active = storage.active_browser_install(self.db_path)
            if active is not None:
                raise _provision_error(
                    "install_in_progress",
                    "已有安装任务在进行，请等它结束后再试",
                    hint=(
                        f"可轮询 {BROWSERS_PATH}/install/{active['job_id']}"
                        " 或订阅同一路径的 /events"
                    ),
                    data={
                        "job_id": active["job_id"],
                        "engine": active["engine"],
                        "state": active["state"],
                    },
                )
            self._ensure_no_foreign_install()
            plan = self._plan(payload)
            job_id = storage.create_browser_install(
                engine=plan.engine,
                source=payload.source,
                version=plan.version,
                mirror=payload.mirror,
                offline_dir=payload.offline_dir,
                state="precheck",
                message="已受理，等待安装子进程",
                token_id=token_id,
                client_ip=client_ip,
                request_id=request_id,
                db_path=self.db_path,
            )
            spec = InstallSpawnSpec(
                job_id=job_id,
                db_path=self.db_path,
                browsers_root=str(self.browsers_root),
                engine=plan.engine,
                version=plan.version,
                mirror=payload.mirror,
                offline_dir=payload.offline_dir,
                force=payload.force,
                skip_probe=payload.skip_probe,
            )
            try:
                process = self._spawn(spec)
            except Exception as exc:  # noqa: BLE001 - 起子进程失败要落终态
                storage.update_browser_install(
                    job_id,
                    db_path=self.db_path,
                    state="failed",
                    reason=DEFAULT_FAILURE_REASON,
                    err_code="internal_error",
                    message=f"无法启动安装子进程：{type(exc).__name__}",
                )
                logger.opt(exception=exc).error("启动浏览器安装子进程失败 job={}", job_id)
                raise _provision_error(
                    DEFAULT_FAILURE_REASON, "无法启动安装子进程，请查看服务日志"
                ) from exc

            self._live[job_id] = process
            storage.update_browser_install(
                job_id,
                db_path=self.db_path,
                pid=getattr(process, "pid", None),
                started_at=now_rfc3339(),
            )
            monitor = threading.Thread(
                target=self._monitor,
                args=(job_id, process),
                name=f"browser-install-monitor-{job_id}",
                daemon=True,
            )
            monitor.start()
            self._monitors[job_id] = monitor
            logger.info(
                "已受理浏览器安装: job={} engine={} version={} pid={}",
                job_id,
                plan.engine,
                plan.version,
                getattr(process, "pid", None),
            )
            row = storage.get_browser_install(job_id, self.db_path)
            assert row is not None  # 刚写入，不可能读不到
            return row

    # ---------------------------------------------------------------- 内部

    def _plan(self, payload: BrowserInstallRequest) -> provision_install.InstallPlan:
        """同步 precheck：lock 表覆盖 / 镜像 / 离线包 / 磁盘余量（零网络、零下载）。"""
        options = provision_install.InstallOptions(
            engine=payload.engine,
            version=payload.version,
            mirror=payload.mirror,
            offline_dir=payload.offline_dir,
            skip_probe=payload.skip_probe,
            force=payload.force,
        )
        try:
            return provision_install.plan_install(
                options, browsers_root=self.browsers_root
            )
        except provision_errors.ProvisionError as exc:
            raise _from_provision_exc(exc) from exc
        except provision_lock.LockError as exc:
            raise _from_lock_error(exc) from exc

    def _ensure_no_foreign_install(self) -> None:
        """探测 CLI/GUI 是否正持有 .install.lock（它们不走本表，先给 429 更诚实）。

        这里只做「探测后立刻释放」：真正的互斥由子进程里的 install() 自己持锁，
        本检查只是把常见冲突提前成同步的 429，避免用户拿到一个注定失败的任务。
        """
        guard = provision_manifest.install_lock(self.browsers_root, timeout=0)
        acquired = False
        try:
            try:
                acquired = bool(guard.acquire())
            except Exception as exc:  # noqa: BLE001 - 探测失败按「不阻塞」处理
                logger.debug("探测安装锁失败（忽略）: {}", exc)
                return
            if not acquired:
                raise _provision_error(
                    "install_in_progress",
                    "另一个安装（CLI/GUI）正在持有 .install.lock，请等它结束",
                )
        finally:
            if acquired:
                guard.release()

    def _monitor(self, job_id: str, process: InstallProcess) -> None:
        """看护子进程：join → 补写终态（异常退出不留永不结束的进度条）→ 清缓存。"""
        exit_code: int | None = None
        try:
            process.join()
            exit_code = getattr(process, "exitcode", None)
        except Exception as exc:  # noqa: BLE001 - 看护线程不允许抛
            logger.warning("等待浏览器安装子进程失败 job={}: {}", job_id, exc)
        try:
            row = storage.get_browser_install(job_id, self.db_path)
            if row is None:
                return
            terminal = str(row["state"]) in storage.BROWSER_INSTALL_TERMINAL_STATES
            code = exit_code if isinstance(exit_code, int) else None
            if not terminal:
                storage.update_browser_install(
                    job_id,
                    db_path=self.db_path,
                    state="failed",
                    reason=DEFAULT_FAILURE_REASON,
                    err_code="internal_error",
                    message=(
                        "安装子进程提前退出"
                        f"（exit={exit_code}），请查看服务日志后重试"
                    ),
                    exit_code=code,
                )
            else:
                storage.update_browser_install(
                    job_id, db_path=self.db_path, exit_code=code
                )
        except Exception as exc:  # noqa: BLE001 - 看护线程在服务关闭后可能已无库可写
            logger.warning("补写浏览器安装终态失败 job={}: {}", job_id, exc)
        finally:
            provision_api.invalidate()
            self._live.pop(job_id, None)
            self._monitors.pop(job_id, None)


def _manager_of(request: Request) -> BrowserInstallManager:
    """取 app 上的安装管理器；未进 lifespan（脚本/单测）时惰性建一个兜底实例。"""
    settings = get_request_settings(request)
    state = getattr(getattr(request, "app", None), "state", None)
    manager = getattr(state, "browser_install_manager", None) if state is not None else None
    if isinstance(manager, BrowserInstallManager):
        return manager
    manager = BrowserInstallManager(settings)
    if state is not None:
        state.browser_install_manager = manager
    return manager


# --------------------------------------------------------------------------- #
# 状态视图
# --------------------------------------------------------------------------- #


def _load_manifest(browsers_root: Path) -> tuple[provision_manifest.Manifest, bool]:
    """读 manifest；损坏按空清单降级（只丢元数据，不删二进制、不 500）。"""
    try:
        return provision_manifest.load(browsers_root), False
    except provision_manifest.ManifestError as exc:
        logger.warning("浏览器 manifest 不可用（按空清单降级）: {}", exc)
        return provision_manifest.empty(), True


def _candidate_warnings(
    candidate: provision_types.BrowserCandidate, platform_name: str
) -> list[str]:
    """候选的结构化告警：闸门⑥ macOS 隔离位（能用但首次启动需右键打开一次）。

    BrowserCandidate 只带人读 detail，告警在这里重新取一次闸门⑥结论：
    非 macOS 时该函数不落盘不 fork（直接返回「仅 macOS 有隔离位」），代价可忽略。
    """
    try:
        result = provision_validate.check_quarantine(candidate.path, platform_name)
    except Exception as exc:  # noqa: BLE001 - 告警探测失败不影响状态返回
        logger.debug("读取隔离位失败 path={} err={}", candidate.path, exc)
        return []
    return list(result.warnings)


def _candidate_view(
    candidate: provision_types.BrowserCandidate,
    *,
    masked: bool,
    platform_name: str,
    warning_cache: dict[str, list[str]] | None = None,
) -> BrowserCandidateView:
    """候选 → API 视图（路径/detail 按 scope 脱敏，warnings 一定带）。"""
    if warning_cache is not None and candidate.path in warning_cache:
        warnings = warning_cache[candidate.path]
    else:
        warnings = _candidate_warnings(candidate, platform_name)
        if warning_cache is not None:
            warning_cache[candidate.path] = warnings
    return BrowserCandidateView(
        engine=candidate.engine,
        source=candidate.source,
        path=_masked_path(candidate.path, masked) or REDACTED_PATH,
        channel=candidate.channel,
        version=candidate.version,
        arch=candidate.arch,
        ok=bool(candidate.ok),
        reason=candidate.reason,
        warnings=list(warnings),
        detail=None if masked else (candidate.detail or None),
    )


def _install_record_view(
    record: provision_types.BrowserRecord,
    browsers_root: Path,
    *,
    masked: bool,
) -> BrowserInstallRecordView:
    """manifest 记录 → API 视图（相对路径拼绝对路径后再脱敏）。"""
    absolute = browsers_root / record.path
    return BrowserInstallRecordView(
        version=record.version,
        status=record.status,
        browser_version=record.browser_version,
        size_bytes=int(record.size_bytes or 0),
        installed_at=record.installed_at or None,
        verified_at=record.verified_at or None,
        leases=len(record.leases),
        path=_masked_path(str(absolute), masked),
    )


def _lock_view(
    browsers_root: Path,
    host: provision_types.HostInfo,
    *,
    masked: bool,
) -> BrowserLockView:
    """lock 表定位 + 当前平台可安装版本（表缺失时降级为「可探测不可装」）。"""
    location = provision_lock.resolve_table(browsers_root)
    table: provision_lock.LockTable | None = None
    note: str | None = None
    if location.exists:
        try:
            table = provision_lock.load_lock(location.path)
        except provision_lock.LockError as exc:
            note = f"版本矩阵表不可用：{exc}"
            logger.warning("读取浏览器版本矩阵失败: {}", exc)
    else:
        note = (
            "缺少版本矩阵表 browsers.lock.json：当前只能探测与使用已装浏览器，"
            "应用内安装不可用"
        )

    versions: dict[str, list[str]] = {}
    if table is not None:
        for engine in provision_types.ENGINES:
            versions[engine] = list(table.versions(engine, host.platform_name, host.arch))
    return BrowserLockView(
        found=bool(location.exists),
        path=_masked_path(str(location.path), masked) or REDACTED_PATH,
        origin=str(location.origin),
        platform=host.platform_name,
        arch=host.arch,
        versions=versions,
        note=_masked_text(note, masked),
    )


def build_status(settings: APISettings, *, masked: bool) -> BrowsersStatusData:
    """组装 GET /api/v1/browsers 的 data（不缓存、不发网络请求、不 fork 浏览器）。

    参数：
        settings：服务配置（runtime_dir 决定 <runtime>/browsers 的位置）。
        masked：是否脱敏路径（False = 调用方带 config:read）。
    """
    browsers_root = provision_manifest.browsers_dir(settings.runtime_dir)
    report = provision_api.status()
    host = provision_types.host_info()
    manifest, corrupt = _load_manifest(browsers_root)
    lock = _lock_view(browsers_root, host, masked=masked)

    warnings: list[str] = []
    if lock.note:
        warnings.append(lock.note)
    if corrupt:
        warnings.append(
            "manifest.json 损坏：已按空清单降级（旧文件留档为 manifest.corrupt-*.json）"
        )

    warning_cache: dict[str, list[str]] = {}
    engines: list[BrowserEngineStatusData] = []
    selected: dict[str, BrowserEngineChoice] = {}
    for engine in provision_types.ENGINES:
        selection = report.for_engine(engine)
        candidates: list[provision_types.BrowserCandidate] = []
        if selection is not None:
            candidates = [*selection.ranked, *selection.rejected]
        engine_status = provision_manifest.engine_status(manifest, engine)
        installs = [
            _install_record_view(record, browsers_root, masked=masked)
            for record in engine_status.installs
        ]
        views = [
            _candidate_view(
                candidate,
                masked=masked,
                platform_name=host.platform_name,
                warning_cache=warning_cache,
            )
            for candidate in candidates
        ]
        chosen = selection.selected if selection is not None else None
        explanation = (
            _masked_text(selection.explanation if selection is not None else "", masked)
            or ""
        )
        engine_warnings: list[str] = []
        for view in views:
            for warning in view.warnings:
                if warning not in engine_warnings:
                    engine_warnings.append(warning)
        has_legacy = any(
            view.source == provision_types.SOURCE_LEGACY_BUNDLED for view in views
        )
        if has_legacy:
            engine_warnings.append("legacy_bundled")
            warnings.append(
                f"{engine} 检测到随包遗留内核（legacy_bundled）：建议改用托管安装并删除旧目录"
            )
        if "quarantined" in engine_warnings:
            warnings.append(
                f"{engine} 有候选中带 macOS 隔离位：首次启动需右键打开一次"
                "（或 xattr -d com.apple.quarantine <path>）"
            )

        chosen_view = (
            _candidate_view(
                chosen,
                masked=masked,
                platform_name=host.platform_name,
                warning_cache=warning_cache,
            )
            if chosen is not None
            else None
        )
        engines.append(
            BrowserEngineStatusData(
                engine=engine,
                available=chosen is not None,
                selected=chosen_view,
                reason=(selection.reason if selection is not None else ""),
                explanation=explanation,
                candidates=views,
                installs=installs,
                lock_versions=lock.versions.get(engine, []),
                warnings=engine_warnings,
            )
        )
        selected[engine] = BrowserEngineChoice(
            engine=engine,
            available=chosen is not None,
            candidate=chosen_view,
            explanation=explanation,
        )

    return BrowsersStatusData(
        checked_at=now_rfc3339(),
        host=BrowserHostView(platform=host.platform_name, arch=host.arch),
        paths_masked=masked,
        available=bool(report.ready),
        selected=selected,
        engines=engines,
        lock=lock,
        manifest=BrowserManifestView(
            schema_version=int(manifest.schema_version),
            updated_at=manifest.updated_at or None,
            installs=sum(
                len(manifest.installs(engine)) for engine in provision_types.ENGINES
            ),
            corrupt=corrupt,
        ),
        warnings=warnings,
    )


# --------------------------------------------------------------------------- #
# 任务视图
# --------------------------------------------------------------------------- #


def _job_urls(job_id: str) -> tuple[str, str]:
    """任务的两条 URL（轮询 + SSE）。"""
    base = f"{BROWSERS_PATH}/install/{job_id}"
    return base, f"{base}/events"


def _job_view(row: dict[str, Any], *, masked: bool) -> BrowserInstallJobData:
    """browser_installs 行 → API 视图（message/path 按 scope 脱敏）。"""
    job_id = str(row["job_id"])
    poll_url, events_url = _job_urls(job_id)
    state = str(row["state"])
    terminal = state in storage.BROWSER_INSTALL_TERMINAL_STATES
    return BrowserInstallJobData(
        job_id=job_id,
        engine=str(row["engine"]),
        source=str(row["source"]),
        version=row.get("version"),
        state=state,
        terminal=terminal,
        ok=terminal and state == "ready",
        progress=float(row.get("progress") or 0.0),
        bytes_done=int(row.get("bytes_done") or 0),
        bytes_total=(
            int(row["bytes_total"]) if row.get("bytes_total") is not None else None
        ),
        message=_masked_text(row.get("message"), masked),
        reason=str(row.get("reason") or ""),
        err_code=row.get("err_code"),
        path=_masked_path(row.get("path"), masked),
        pid=row.get("pid"),
        exit_code=row.get("exit_code"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        poll_url=poll_url,
        events_url=events_url,
    )


def _job_accepted(row: dict[str, Any]) -> BrowserInstallAccepted:
    """受理响应（202）：只给 job_id 与两条 URL，进度走轮询/SSE。"""
    job_id = str(row["job_id"])
    poll_url, events_url = _job_urls(job_id)
    return BrowserInstallAccepted(
        job_id=job_id,
        engine=str(row["engine"]),
        source=str(row["source"]),
        version=row.get("version"),
        state=str(row["state"]),
        poll_url=poll_url,
        events_url=events_url,
        created_at=str(row["created_at"]),
    )


def _require_job(job_id: str, settings: APISettings) -> dict[str, Any]:
    """读任务行；不存在 → 404 not_found（既有错误码，细节走 details.reason）。"""
    row = storage.get_browser_install(job_id, settings.db_path)
    if row is None:
        raise ApiError(
            ErrCode.NOT_FOUND,
            "安装任务不存在",
            hint="job_id 由 POST /api/v1/browsers/install 返回（bjob_ 前缀）",
            retriable=False,
            data={"reason": "job_not_found", "job_id": job_id},
        )
    return row


# --------------------------------------------------------------------------- #
# 1. GET /api/v1/browsers
# --------------------------------------------------------------------------- #


@router.get(
    "",
    response_model=Envelope[BrowsersStatusData],
    summary="浏览器供给状态（两引擎候选全表 + 选中结论）",
    description=(
        "返回两个引擎的可用性、选中的来源/通道/版本、全部候选（含被闸门淘汰的）与"
        "manifest 里的托管安装。每个候选都带 warnings[]（隔离位等「能用但要说一声」"
        "的告警）；selected 为 null 时 explanation 逐条说明「为什么没有」。"
        "路径默认脱敏：只有带 config:read scope 的 token 才回绝对路径。"
        "本端点不做网络请求、不启动浏览器。"
    ),
)
def browsers_status(
    request: Request,
    context: AuthContext = Depends(require_scopes(READ_SCOPE)),
) -> Any:
    """只读：候选全表 + 选中结论 + 安装记录（计划书 §7.1）。"""
    settings = get_request_settings(request)
    data = build_status(settings, masked=paths_masked_for(context))
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 2. POST /api/v1/browsers/install
# --------------------------------------------------------------------------- #


@router.post(
    "/install",
    response_model=Envelope[BrowserInstallAccepted],
    status_code=202,
    summary="受理浏览器安装任务（异步，下载在子进程）",
    description=(
        "受理一次托管浏览器安装：同步做便宜的 precheck（lock 表覆盖 / 镜像协议 /"
        " 离线包存在 / 磁盘余量），通过后落 browser_installs 任务行并起独立子进程，"
        "立刻返回 202 {job_id}。进度用 GET /browsers/install/{job_id} 轮询，"
        "或用 /events 订阅 browser.install.* 事件流。"
        "已有安装在进行 → 429 queue_full，details.reason=install_in_progress；"
        "平台/架构不在 lock 表 → 400 invalid_spec，reason=unsupported_platform。"
    ),
    responses={
        202: {"description": "已受理（任务进入 precheck → downloading）"},
        400: {"description": "平台/架构不在版本矩阵内（details.reason=unsupported_platform）"},
        429: {"description": "已有安装在进行（details.reason=install_in_progress）"},
    },
)
def browsers_install(
    payload: BrowserInstallRequest,
    request: Request,
    context: AuthContext = Depends(require_scopes(ADMIN_SCOPE)),
) -> Any:
    """触发安装：只做受理，不在请求线程里下载（计划书 §7.1 约束）。"""
    settings = get_request_settings(request)
    manager = _manager_of(request)
    row = manager.submit(
        payload,
        token_id=context.token_id,
        client_ip=context.ip,
        request_id=request_id_of(request),
    )
    return envelope(
        _job_accepted(row).model_dump(mode="json"),
        message="安装任务已受理",
        request_id=request_id_of(request),
    )


# --------------------------------------------------------------------------- #
# 3. GET /api/v1/browsers/install/{job_id}
# --------------------------------------------------------------------------- #


@router.get(
    "/install/{job_id}",
    response_model=Envelope[BrowserInstallJobData],
    summary="浏览器安装任务状态",
    description=(
        "返回安装任务的状态机快照：state / progress / bytes_done / bytes_total /"
        " reason / err_code，终态后 terminal=true、ok 表示是否装好。"
        "state 词表：precheck/downloading/verifying/extracting/registering/probing/"
        "retrying/ready/failed/cancelled。任务不存在 → 404 not_found。"
    ),
    responses={404: {"description": "安装任务不存在"}},
)
def browser_install_job(
    request: Request,
    job_id: str = PathParam(
        min_length=1, max_length=64, description="安装任务 ID（bjob_ 前缀）"
    ),
    context: AuthContext = Depends(require_scopes(READ_SCOPE)),
) -> Any:
    """只读：安装任务当前状态。"""
    settings = get_request_settings(request)
    row = _require_job(job_id, settings)
    data = _job_view(row, masked=paths_masked_for(context))
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 4. GET /api/v1/browsers/install/{job_id}/events（SSE）
# --------------------------------------------------------------------------- #


def _sse_frame(row: dict[str, Any], *, masked: bool) -> tuple[str, str]:
    """一行任务状态 → (event 名, SSE 帧文本)。"""
    state = str(row["state"])
    if state == "ready":
        event = SSE_EVENT_SUCCEEDED
    elif state in {"failed", "cancelled"}:
        event = SSE_EVENT_FAILED
    else:
        event = SSE_EVENT_PROGRESS
    payload = _job_view(row, masked=masked).model_dump(mode="json")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return event, f"event: {event}\ndata: {data}\n\n"


def _snapshot(row: dict[str, Any]) -> tuple[Any, ...]:
    """状态指纹：任一会变字段变化就发一帧（避免同一状态每 0.2s 刷屏）。"""
    return (
        row.get("state"),
        round(float(row.get("progress") or 0.0), 4),
        row.get("bytes_done"),
        row.get("bytes_total"),
        row.get("reason"),
        row.get("message"),
        row.get("path"),
        row.get("exit_code"),
        row.get("updated_at"),
    )


async def _install_event_stream(
    job_id: str,
    settings: APISettings,
    *,
    masked: bool,
) -> AsyncIterator[str]:
    """SSE 生成器：状态变化即发帧，终态发完最后一帧即结束（含 15s 心跳）。"""
    last_snapshot: tuple[Any, ...] | None = None
    last_output = time.monotonic()
    while True:
        row = storage.get_browser_install(job_id, settings.db_path)
        if row is None:
            return
        snapshot = _snapshot(row)
        if snapshot != last_snapshot:
            last_snapshot = snapshot
            last_output = time.monotonic()
            _event, frame = _sse_frame(row, masked=masked)
            yield frame
            if str(row["state"]) in storage.BROWSER_INSTALL_TERMINAL_STATES:
                return
        elif time.monotonic() - last_output >= STREAM_HEARTBEAT_SECONDS:
            last_output = time.monotonic()
            payload = json.dumps(
                {"at": now_rfc3339()}, ensure_ascii=False, separators=(",", ":")
            )
            yield f"event: heartbeat\ndata: {payload}\n\n"
        await asyncio.sleep(STREAM_POLL_SECONDS)


@router.get(
    "/install/{job_id}/events",
    response_model=None,
    summary="浏览器安装进度事件流（SSE，browser.install.*）",
    description=(
        "SSE 进度流：state 变化时发 browser.install.progress，成功发"
        " browser.install.succeeded，失败/取消发 browser.install.failed，"
        "空闲时 15s 心跳；终态帧发完即结束。data 与 GET /browsers/install/{job_id}"
        " 的 data 同形。任务不存在 → 404 not_found。"
    ),
    responses={
        200: {
            "description": "SSE 事件流（text/event-stream）",
            "content": {"text/event-stream": {}},
        },
        404: {"description": "安装任务不存在"},
    },
)
async def browser_install_events(
    request: Request,
    job_id: str = PathParam(
        min_length=1, max_length=64, description="安装任务 ID（bjob_ 前缀）"
    ),
    context: AuthContext = Depends(require_scopes(READ_SCOPE)),
) -> Any:
    """订阅安装进度（只发状态快照，不做事件重放：状态行本身是权威来源）。"""
    settings = get_request_settings(request)
    _require_job(job_id, settings)
    stream = _install_event_stream(job_id, settings, masked=paths_masked_for(context))
    return StreamingResponse(
        stream, media_type=SSE_CONTENT_TYPE, headers=dict(SSE_HEADERS)
    )


# --------------------------------------------------------------------------- #
# 5. POST /api/v1/browsers/verify
# --------------------------------------------------------------------------- #


def _verify_one(
    engine: str,
    version: str,
    settings: APISettings,
    prober: Callable[[str, str], Any],
) -> BrowserVerifyEngineResult:
    """对一个已装版本跑真启动探针并回写 manifest 状态。"""
    started = time.monotonic()
    detail = ""
    ok = False
    # install.verify 只回 ok/state（它负责回写 manifest），探针的人读说明要在
    # 这一层捕获：包一层 prober 把 detail 留下来，同时不改变它「只跑一次」的语义。
    captured: dict[str, str] = {}

    def _probe_with_detail(engine_name: str, path: str) -> Any:
        outcome = prober(engine_name, path)
        captured["detail"] = str(getattr(outcome, "detail", "") or "")
        return outcome

    try:
        result = provision_install.verify(
            engine,
            version,
            browsers_root=provision_manifest.browsers_dir(settings.runtime_dir),
            prober=_probe_with_detail,
        )
        ok = bool(result.ok)
        detail = _detail_of(captured.get("detail") or result.detail) or (
            "启动成功" if ok else result.reason
        )
    except provision_errors.ProvisionError as exc:
        ok = False
        detail = _detail_of(exc.detail) or exc.reason
        logger.warning(
            "浏览器验证失败 engine={} version={} reason={}", engine, version, exc.reason
        )
    finally:
        provision_api.invalidate(engine)
    return BrowserVerifyEngineResult(
        engine=engine,
        version=version,
        ok=ok,
        detail=detail,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        checked_at=now_rfc3339(),
    )


@router.post(
    "/verify",
    response_model=Envelope[BrowserVerifyData],
    summary="真启动探针验证托管浏览器",
    description=(
        "对已安装的托管版本真启动一次浏览器并立即关闭（默认 8s 硬超时），"
        "结果回写 manifest 的 status（ok/broken）。返回 {engine: {ok, detail,"
        " elapsed_ms}} 形状的结果集。引擎没有任何可用安装 → 502"
        " browser_launch_failed，details.reason=browser_not_installed。"
    ),
    responses={
        200: {"description": "探针结果（ok=false 表示起不来，本身不是错误）"},
        502: {"description": "引擎没有可用安装（details.reason=browser_not_installed）"},
    },
)
def browsers_verify(
    request: Request,
    payload: BrowserVerifyRequest | None = None,
    _context: AuthContext = Depends(require_scopes(ADMIN_SCOPE)),
) -> Any:
    """管理员动作：真启动探针（可能耗时数秒）。"""
    settings = get_request_settings(request)
    manager = _manager_of(request)
    body = payload or BrowserVerifyRequest()
    engines: Sequence[str] = (
        provision_types.ENGINES if body.engine == "all" else (str(body.engine),)
    )
    browsers_root = provision_manifest.browsers_dir(settings.runtime_dir)
    manifest, _corrupt = _load_manifest(browsers_root)

    results: list[BrowserVerifyEngineResult] = []
    for engine in engines:
        try:
            version = provision_manifest.resolve_version(manifest, engine, body.version)
        except provision_manifest.ManifestError as exc:
            raise _from_manifest_error(exc) from exc
        results.append(_verify_one(engine, version, settings, manager.prober))

    data = BrowserVerifyData(
        ok=all(item.ok for item in results),
        results=results,
        checked_at=now_rfc3339(),
    )
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 6. DELETE /api/v1/browsers/{engine}/{version}
# --------------------------------------------------------------------------- #


@router.delete(
    "/{engine}/{version}",
    response_model=Envelope[BrowserForgetData],
    summary="卸载一个托管浏览器版本",
    description=(
        "从 manifest 里移除记录并删除 <runtime>/browsers/<engine>/<version> 目录。"
        "该版本仍被实例/任务租用时返回 409 instance_conflict，"
        "details.reason=lease_held（先等租约释放，或用 force=true）。"
        "版本不在 manifest → 404 not_found（details.reason=version_not_installed）。"
    ),
    responses={
        200: {"description": "已卸载"},
        404: {"description": "该版本不在 manifest"},
        409: {"description": "版本仍有租约（details.reason=lease_held）"},
    },
)
def browsers_forget(
    request: Request,
    engine: Literal["chromium", "firefox"] = PathParam(
        description="引擎：chromium / firefox"
    ),
    version: str = PathParam(description="要卸载的版本号"),
    force: bool = Query(default=False, description="true=忽略租约强制删除"),
    _context: AuthContext = Depends(require_scopes(ADMIN_SCOPE)),
) -> Any:
    """管理员动作：卸载一个版本（有租约 409，不存在 404）。"""
    settings = get_request_settings(request)
    if not VERSION_PATTERN.match(str(version)):
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "版本号格式不合法",
            hint="版本号只允许字母、数字、点、下划线与短横线（1-64 字符）",
            retriable=False,
            fields=[
                FieldError(
                    field="version",
                    message=f"非法版本号：{version!r}",
                    hint="例如 145.0.7632.46 或 1509",
                )
            ],
        )
    browsers_root = provision_manifest.browsers_dir(settings.runtime_dir)
    try:
        result = provision_install.forget(
            engine, version, browsers_root=browsers_root, force=force
        )
    except provision_errors.LeaseHeld as exc:
        raise _from_provision_exc(exc) from exc
    except provision_errors.VersionNotInstalled as exc:
        raise ApiError(
            ErrCode.NOT_FOUND,
            f"{engine} {version} 不在 manifest 里",
            hint="先 GET /api/v1/browsers 看 installs[] 里有哪些版本",
            retriable=False,
            data={"reason": exc.reason, "engine": engine, "version": version},
        ) from exc
    except provision_errors.ProvisionError as exc:
        raise _from_provision_exc(exc) from exc
    finally:
        provision_api.invalidate(engine)

    data = BrowserForgetData(
        engine=engine,
        version=version,
        removed=True,
        message=result.detail or "已卸载",
    )
    return envelope(data.model_dump(mode="json"), request_id=request_id_of(request))
