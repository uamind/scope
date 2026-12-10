"""安装编排：预检 → 下载 → 校验 → 解压 → 登记 → 探针（计划书 §5.2 / §5.4 / §5.5）。

状态机（§5.2，事件里的 `state` 用同一套词表，见 `types.INSTALL_STATES`）::

    idle → precheck → downloading → verifying → extracting → registering → probing → ready
                         ↑              │            │
                         └── retrying ←─┴── failed ┴──→ failed(reason)

设计约束（改动前先读）：

- **安装互斥**：整个流程持 `<browsers>/.install.lock`（§5.5）。抢不到 → 
  `errors.InstallInProgress`（reason=`install_in_progress` → `queue_full`(429)）；
  GUI/API/CLI 三条入口共用这把锁与同一份 manifest。
- **precheck 先便宜后昂贵**：lock 表覆盖（缺表 = `lock_missing`，不新增错误码）→
  版本选择（钉版/最高）→ 镜像（默认 https，http 需显式放行）→ 离线产物存在 →
  磁盘余量（`size × 1.6 + 200MB`）。任何一条不通，都不会开始下载。
- **登记前不产生「已安装」记录**：manifest 只在解压成功且找到主可执行文件之后写；
  探针失败则登记 `status=broken` 并**保留文件**（§5.2：已下载但起不来，留证据）。
- **安装不切换当前版本**（§3.6）：`add_install` 不动 `selected`；已装同版本且
  状态 ok 时直接返回（幂等），不重复下载。
- **离线优先**：给了 `--offline-dir` 就只碰本地文件、不请求网络（内网机器的
  唯一可行路径）；文件名按 lock 表期望的 `<engine>-<version>-<platform>-<arch>.zip`。
- **失败清理只碰自己的临时产物**（§5.5）：解压临时目录由 `extract` 自己清；
  下载 `.part` 保留供续传；`cleanup_stale()` 只删超过 24h 的 `*.part`/`*.tmp-*`，
  **绝不删已登记的安装目录**。
- 一切外部依赖可注入：`transport`（httpx）、`sleep`、`prober`（真启动探针）、
  `disk_free`、`now`、`lock_table`、`environ`；测试因此不需要真网络与真浏览器。
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from loguru import logger

from . import download as download_mod
from . import errors
from . import extract as extract_mod
from . import lock as lock_mod
from . import manifest as manifest_mod
from . import types as bp

__all__ = [
    "ALLOW_INSECURE_ENV",
    "DISK_HEADROOM_BYTES",
    "DISK_OVERHEAD_FACTOR",
    "DOWNLOAD_PROXY_DEFAULT",
    "DOWNLOAD_PROXY_MODES",
    "MIRROR_ENV",
    "PROXY_HINT_TEMPLATE",
    "OFFLINE_ENV",
    "PLAYWRIGHT_HOST_ENV",
    "STALE_ARTIFACT_SECONDS",
    "InstallEvent",
    "InstallOptions",
    "InstallPlan",
    "apply_mirror",
    "cleanup_stale",
    "download_proxy_mode",
    "download_proxy_url",
    "download_trust_env",
    "forget",
    "install",
    "offline_artifact_name",
    "plan_install",
    "verify",
]

#: §5.5：磁盘预检 = 下载大小 × 1.6 + 200MB 余量。
DISK_OVERHEAD_FACTOR: float = 1.6
DISK_HEADROOM_BYTES: int = 200 * 1024 * 1024

#: §5.4 配置项（环境变量名与 setting.ini 键一一对应，见计划书 §8）。
MIRROR_ENV: str = "SCOPE_BROWSER_MIRROR"
OFFLINE_ENV: str = "SCOPE_BROWSER_OFFLINE_DIR"
PLAYWRIGHT_HOST_ENV: str = "PLAYWRIGHT_DOWNLOAD_HOST"
ALLOW_INSECURE_ENV: str = "SCOPE_ALLOW_INSECURE_BROWSER_MIRROR"

#: §5.5：清理阈值（24h）——只清 *.part 与 *.tmp-*，不动已登记安装。
STALE_ARTIFACT_SECONDS: int = 24 * 3600

#: `setting.ini: browserDownloadProxy`（§5.4 / §8.1）的三个合法取值。
DOWNLOAD_PROXY_MODES: tuple[str, ...] = ("task", "system", "none")
DOWNLOAD_PROXY_DEFAULT: str = "task"

_TRUTHY = frozenset({"1", "true", "yes", "y", "on"})

STATE_PRECHECK = "precheck"
STATE_DOWNLOADING = "downloading"
STATE_VERIFYING = "verifying"
STATE_EXTRACTING = "extracting"
STATE_REGISTERING = "registering"
STATE_PROBING = "probing"
STATE_RETRYING = "retrying"
STATE_READY = "ready"
STATE_FAILED = "failed"
STATE_IDLE = "idle"

EventSink = Callable[["InstallEvent"], None]
Prober = Callable[[str, str], "object"]
DiskFreeFn = Callable[[Path], "int | None"]
SleepFn = Callable[[float], None]


@dataclass(frozen=True, slots=True)
class InstallEvent:
    """一次状态/进度事件（GUI 转 Qt signal、WebUI/API 转 SSE、CLI 打行式进度）。"""

    state: str
    message: str = ""
    bytes_done: int = 0
    bytes_total: int | None = None
    reason: str = ""
    attempt: int = 0


@dataclass(frozen=True, slots=True)
class InstallOptions:
    """一次安装请求（CLI/API/GUI 共用；对应 §5.4 的几个开关）。

    `download_proxy`（`setting.ini: browserDownloadProxy`）：
        - `system` → 走系统/环境代理（`download_trust_env` 返回 True）；
        - `none` → 强制直连（False，忽略环境代理）；
        - `task`（默认）→ 用任务代理；安装发生在任务之前、**没有任务上下文**，
          因此等价直连（False）。非法值按 `task` 处理并打 warning，不抛异常。
    """

    engine: str
    version: str | None = None
    mirror: str | None = None
    offline_dir: str | None = None
    skip_probe: bool = False
    allow_insecure_mirror: bool = False
    force: bool = False
    dry_run: bool = False
    download_proxy: str = DOWNLOAD_PROXY_DEFAULT
    max_attempts: int = download_mod.MAX_ATTEMPTS


@dataclass(frozen=True, slots=True)
class InstallPlan:
    """precheck 的产物：dry-run 打印地址、真安装按它执行。"""

    engine: str
    version: str
    browser_version: str
    source: str
    platform: str
    arch: str
    url: str
    sha256: str
    size_bytes: int
    exe_relpath: str
    strip_top_dir: bool
    archive_path: Path
    target_dir: Path
    offline_path: Path | None
    required_free_bytes: int

    @property
    def artifact_name(self) -> str:
        return self.archive_path.name

    @property
    def mode(self) -> str:
        return "offline" if self.offline_path is not None else "network"


# ================================================================ 小工具


def _emit(sink: EventSink | None, event: InstallEvent) -> None:
    """事件用于 UI/SSE：回调抛错不能把安装带崩（只丢这一条通知）。"""
    if sink is None:
        return
    try:
        sink(event)
    except Exception:  # noqa: BLE001 - 故意吞掉 UI/HTTP 回调异常
        pass


def _truthy(value: str | None) -> bool:
    return bool(value) and value.strip().lower() in _TRUTHY


def offline_artifact_name(engine: str, version: str, platform: str, arch: str) -> str:
    """§5.4：离线包/下载缓存统一命名 `<engine>-<version>-<platform>-<arch>.zip`。"""
    return f"{engine}-{version}-{platform}-{arch}.zip"


def apply_mirror(
    url: str,
    mirror: str | None,
    *,
    allow_insecure: bool = False,
) -> str:
    """把 lock 表里的 URL 前缀换成镜像（§5.4：只换 host/前缀，路径不变）。

    镜像必须是 https；内网 http 镜像要显式 `allow_insecure=True`
    （`SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1`），否则拒绝——避免明文链路上被投毒。
    """
    if not mirror:
        return url
    base = mirror.strip().rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise errors.ProvisionError("invalid_mirror", f"镜像地址不合法：{mirror!r}")
    if parsed.scheme != "https" and not allow_insecure:
        raise errors.ProvisionError(
            "insecure_mirror",
            f"镜像必须是 https：{mirror!r}（内网 http 镜像需设 {ALLOW_INSECURE_ENV}=1）",
        )
    original = urlsplit(url)
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + original.path, original.query, "")
    )


def default_disk_free(path: str | os.PathLike[str]) -> int | None:
    """剩余磁盘（字节）；路径尚不存在时向上找最近的存在目录。失败返回 None（跳过预检）。"""
    base = Path(path)
    while not base.exists() and base != base.parent:
        base = base.parent
    try:
        return shutil.disk_usage(base).free
    except OSError:
        return None


def _required_free_bytes(size_bytes: int) -> int:
    return int(size_bytes * DISK_OVERHEAD_FACTOR) + DISK_HEADROOM_BYTES


def _resolve_mirror(options: InstallOptions, environ: Mapping[str, str]) -> str | None:
    """镜像优先级：显式参数 > `SCOPE_BROWSER_MIRROR` > `PLAYWRIGHT_DOWNLOAD_HOST`。"""
    return (
        (options.mirror or "").strip()
        or (environ.get(MIRROR_ENV) or "").strip()
        or (environ.get(PLAYWRIGHT_HOST_ENV) or "").strip()
        or None
    )


def _allow_insecure(options: InstallOptions, environ: Mapping[str, str]) -> bool:
    return options.allow_insecure_mirror or _truthy(environ.get(ALLOW_INSECURE_ENV))


def download_proxy_mode(mode: str | None) -> str:
    """把 `browserDownloadProxy` 归一成 `task` / `system` / `none`。

    非法值按 `task` 处理并打 warning（配置项写错不该让安装直接失败）。
    """
    normalized = (mode or DOWNLOAD_PROXY_DEFAULT).strip().lower()
    if normalized in DOWNLOAD_PROXY_MODES:
        return normalized
    logger.warning(
        "未知 browserDownloadProxy={!r}，按 {} 处理（合法值：{}）",
        mode,
        DOWNLOAD_PROXY_DEFAULT,
        "/".join(DOWNLOAD_PROXY_MODES),
    )
    return DOWNLOAD_PROXY_DEFAULT


#: 失败时的可行动提示（真机验证：Windows 上 system 模式读不到 IE 代理时的出口）。
PROXY_HINT_TEMPLATE: str = "检测到系统代理 {proxy}，可用 browserDownloadProxy=system 重试"


def download_proxy_url(
    mode: str | None,
    *,
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """`system` 模式下「环境变量没配、但系统（WinINET）配了」时给出的显式代理 URL。

    - 非 `system` 模式一律 `None`：`none`/`task` 的语义是直连，不给代理；
    - 环境变量已配 → `None`：交给 httpx 的 `trust_env=True` 自己读，避免重复传；
    - Windows 上读 IE/WinINET（`ProxyEnable`/`ProxyServer`），命中则返回
      `http://host:port` 并打一条 debug 日志——这是 `trust_env` 读不到的那一段。

    真机形态（Windows 11）：`ProxyEnable=1` + `ProxyServer=127.0.0.1:10808` +
    无 `HTTP(S)_PROXY` → 返回 `http://127.0.0.1:10808`。
    """
    if download_proxy_mode(mode) != "system":
        return None
    if download_mod.environment_proxy(environ) is not None:
        return None
    proxy = download_mod.detect_system_proxy(platform_name, environ)
    if proxy:
        host_port = proxy.split("://", 1)[-1]
        logger.debug("使用系统代理 {}（来源：WinINET）", host_port)
    return proxy


def _with_proxy_hint(
    exc: errors.DownloadError,
    *,
    options: InstallOptions,
    environ: Mapping[str, str],
    platform_name: str | None,
) -> errors.ProvisionError:
    """连接类失败 + 系统里其实有代理 + 本次没走 system → 追加一行可行动提示。

    真机痛点：默认 `task`（等价直连）被 `WinError 10054` 重置，而机器上其实
    配了 IE 代理；错误文案必须告诉用户「切 system 就能好」，否则无从下手。
    """
    if download_proxy_mode(options.download_proxy) == "system":
        return exc
    if not exc.extra.get("network"):
        return exc
    detected = download_mod.detect_system_proxy(platform_name, environ)
    if not detected:
        return exc
    hint = PROXY_HINT_TEMPLATE.format(proxy=detected)
    return errors.DownloadError(
        f"{exc.detail}\n{hint}",
        reason=exc.reason,
        extra=dict(exc.extra),
    )


def download_trust_env(mode: str | None) -> bool:
    """`browserDownloadProxy` → httpx `trust_env`（代理语义的唯一落点）。

    - `system`：走系统/环境代理（`HTTPS_PROXY` 等），`trust_env=True`；
    - `none`：强制直连，`trust_env=False`（忽略环境里的代理变量）；
    - `task`：用任务自己的代理；**安装发生在任务创建之前、没有任务上下文**，
      因此等价直连（`trust_env=False`）。将来接入任务代理时，改这一个函数 +
      `download.build_client` 即可，调用点不用动。
    """
    return download_proxy_mode(mode) == "system"


def _as_provision_error(exc: Exception) -> errors.ProvisionError:
    """把 manifest/lock 的异常按同一张 reason 表转成供给层错误。"""
    return errors.ProvisionError(getattr(exc, "reason", "internal_error"), str(exc))


# ================================================================ precheck


def plan_install(
    options: InstallOptions,
    *,
    browsers_root: str | os.PathLike[str],
    lock_table: lock_mod.LockTable | None = None,
    host: bp.HostInfo | None = None,
    disk_free: DiskFreeFn | None = None,
    environ: Mapping[str, str] | None = None,
) -> InstallPlan:
    """precheck + 生成安装计划（不下载、不写盘；`dry_run` 与真安装共用）。"""
    env = dict(os.environ if environ is None else environ)
    info = host or bp.host_info()
    root = Path(browsers_root)

    if options.engine not in bp.ENGINES:
        raise errors.UnsupportedPlatform(f"未知引擎：{options.engine!r}", engine=options.engine)

    table = lock_table
    if table is None:
        try:
            table = lock_mod.require_lock(root)
        except lock_mod.LockError as exc:
            raise _as_provision_error(exc) from exc

    try:
        entry = table.require(options.engine, info.platform_name, info.arch, options.version)
    except lock_mod.LockError as exc:
        raise _as_provision_error(exc) from exc

    url = apply_mirror(
        entry.url,
        _resolve_mirror(options, env),
        allow_insecure=_allow_insecure(options, env),
    )

    offline_dir = (options.offline_dir or env.get(OFFLINE_ENV) or "").strip()
    offline_path: Path | None = None
    if offline_dir:
        candidate = Path(offline_dir).expanduser() / offline_artifact_name(
            entry.engine, entry.version, entry.platform, entry.arch
        )
        if not candidate.is_file():
            raise errors.OfflineArtifactMissing(
                f"离线目录里没有 {candidate.name}（期望位置 {candidate}）",
                engine=entry.engine,
                version=entry.version,
            )
        offline_path = candidate

    required = _required_free_bytes(entry.size_bytes)
    free = (disk_free or default_disk_free)(root)
    if free is not None and free < required:
        raise errors.DiskFull(
            f"磁盘余量不足：需要 {required} 字节（含 1.6 倍与 200MB 余量），实际 {free} 字节",
            engine=entry.engine,
            version=entry.version,
        )

    archive_path = root / manifest_mod.DOWNLOADS_DIR_NAME / offline_artifact_name(
        entry.engine, entry.version, entry.platform, entry.arch
    )
    return InstallPlan(
        engine=entry.engine,
        version=entry.version,
        browser_version=entry.browser_version,
        source=entry.source,
        platform=entry.platform,
        arch=entry.arch,
        url=url,
        sha256=entry.sha256,
        size_bytes=entry.size_bytes,
        exe_relpath=entry.exe_relpath,
        strip_top_dir=entry.strip_top_dir,
        archive_path=archive_path,
        target_dir=root / entry.engine / entry.version,
        offline_path=offline_path,
        required_free_bytes=required,
    )


# ================================================================ 主流程


def _copy_offline(
    source: Path,
    dest: Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    chunk_size: int = 1024 * 1024,
) -> int:
    """离线包拷贝（同样走 `.part` → 原子改名，避免半份文件进校验）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(dest) + download_mod.PART_SUFFIX)
    total = source.stat().st_size
    written = 0
    with open(source, "rb") as reader, open(part, "wb") as writer:
        while True:
            chunk = reader.read(chunk_size)
            if not chunk:
                break
            writer.write(chunk)
            written += len(chunk)
            if on_progress is not None:
                on_progress(written, total)
    os.replace(part, dest)
    return written


def _probe_ok(prober: Prober, engine: str, path: str) -> bool:
    try:
        result = prober(engine, path)
    except Exception:  # noqa: BLE001 - 探针任何异常都等价于「起不来」
        return False
    ok = getattr(result, "ok", None)
    return bool(ok) if ok is not None else bool(result)


def _locate_executable(target_dir: Path, exe_relpath: str) -> str | None:
    """在解压结果里定位主可执行文件，返回**相对 target_dir** 的路径。

    容忍一层顶层目录差异（lock 表的 `strip_top_dir` 与官方 zip 布局不一致时，
    宁可多试一层也不要让用户卡在「已下载但找不到 exe」）。
    """
    direct = target_dir / exe_relpath
    if direct.is_file():
        return exe_relpath
    try:
        children = sorted(item for item in target_dir.iterdir() if item.is_dir())
    except OSError:
        return None
    for child in children:
        nested = child / exe_relpath
        if nested.is_file():
            return str(nested.relative_to(target_dir))
    return None


def _relative_install_path(engine: str, version: str, relative_exe: str) -> str:
    return str(Path(engine) / version / relative_exe)


def install(
    options: InstallOptions,
    *,
    browsers_root: str | os.PathLike[str],
    lock_table: lock_mod.LockTable | None = None,
    events: EventSink | None = None,
    transport: httpx.BaseTransport | None = None,
    prober: Prober | None = None,
    sleep: SleepFn | None = None,
    disk_free: DiskFreeFn | None = None,
    environ: Mapping[str, str] | None = None,
    host: bp.HostInfo | None = None,
    now: str | None = None,
) -> bp.InstallResult:
    """执行一次安装；成功返回 `state=ready`，失败抛 `errors.ProvisionError`。

    失败时一定会先发一条 `state=failed`（带 reason）再抛出，UI 不必自己拼文案。
    """
    root = Path(browsers_root)
    stamp = now or manifest_mod.now_iso()

    try:
        guard = manifest_mod.install_lock(root, timeout=0)
        if not guard.acquire():
            raise errors.InstallInProgress("已有安装在进行（.install.lock 被占用）")
    except errors.ProvisionError as exc:
        _emit(events, InstallEvent(state=STATE_FAILED, reason=exc.reason, message=exc.detail))
        raise

    try:
        with guard:
            return _install_locked(
                options,
                root=root,
                lock_table=lock_table,
                events=events,
                transport=transport,
                prober=prober,
                sleep=sleep,
                disk_free=disk_free,
                environ=environ,
                host=host,
                now=stamp,
            )
    except errors.ProvisionError as exc:
        _emit(events, InstallEvent(state=STATE_FAILED, reason=exc.reason, message=exc.detail))
        raise


def _install_locked(
    options: InstallOptions,
    *,
    root: Path,
    lock_table: lock_mod.LockTable | None,
    events: EventSink | None,
    transport: httpx.BaseTransport | None,
    prober: Prober | None,
    sleep: SleepFn | None,
    disk_free: DiskFreeFn | None,
    environ: Mapping[str, str] | None,
    host: bp.HostInfo | None,
    now: str,
) -> bp.InstallResult:
    _emit(events, InstallEvent(state=STATE_PRECHECK))
    plan = plan_install(
        options,
        browsers_root=root,
        lock_table=lock_table,
        host=host,
        disk_free=disk_free,
        environ=environ,
    )

    if options.dry_run:
        _emit(events, InstallEvent(state=STATE_IDLE, message=f"dry-run：{plan.url}"))
        return bp.InstallResult(
            engine=plan.engine,
            state=STATE_IDLE,
            ok=True,
            version=plan.version,
            path=None,
            detail=f"dry-run：{plan.url}",
        )

    if not options.force:
        existing = manifest_mod.find_install(manifest_mod.load(root), plan.engine, plan.version)
        if existing is not None and existing.ok and existing.abs_path(root).is_file():
            _emit(events, InstallEvent(state=STATE_READY, message="已安装，跳过"))
            return bp.InstallResult(
                engine=plan.engine,
                state=STATE_READY,
                ok=True,
                version=plan.version,
                path=str(existing.abs_path(root)),
                detail="已安装，跳过",
            )

    if plan.offline_path is not None:
        _emit(
            events,
            InstallEvent(state=STATE_DOWNLOADING, message=f"离线包：{plan.offline_path}"),
        )
        _copy_offline(
            plan.offline_path,
            plan.archive_path,
            on_progress=lambda done, total: _emit(
                events,
                InstallEvent(
                    state=STATE_DOWNLOADING, bytes_done=done, bytes_total=total
                ),
            ),
        )
    else:
        _emit(events, InstallEvent(state=STATE_DOWNLOADING, message=plan.url))
        env_map = dict(os.environ if environ is None else environ)
        host_platform = (host or bp.host_info()).platform_name
        proxy_url = download_proxy_url(
            options.download_proxy,
            platform_name=host_platform,
            environ=env_map,
        )
        try:
            download_mod.download(
                plan.url,
                plan.archive_path,
                expected_size=plan.size_bytes,
                transport=transport,
                on_progress=lambda progress: _emit(
                    events,
                    InstallEvent(
                        state=STATE_DOWNLOADING,
                        bytes_done=progress.downloaded,
                        bytes_total=progress.total,
                        attempt=progress.attempt,
                    ),
                ),
                on_retry=lambda attempt, message: _emit(
                    events,
                    InstallEvent(state=STATE_RETRYING, attempt=attempt, message=message),
                ),
                sleep=sleep,
                max_attempts=options.max_attempts,
                # browserDownloadProxy 的执行点：trust_env 决定读不读环境变量；
                # proxy 是 Windows 的补充（trust_env 读不到 IE/WinINET 里的系统代理）。
                trust_env=download_trust_env(options.download_proxy),
                proxy=proxy_url,
            )
        except errors.DownloadError as exc:
            raise _with_proxy_hint(
                exc,
                options=options,
                environ=env_map,
                platform_name=host_platform,
            ) from exc

    _emit(events, InstallEvent(state=STATE_VERIFYING))
    artifact = download_mod.verify_artifact(
        plan.archive_path,
        expected_size=plan.size_bytes,
        expected_sha256=plan.sha256,
    )

    _emit(events, InstallEvent(state=STATE_EXTRACTING))
    try:
        extract_mod.extract(
            plan.archive_path,
            plan.target_dir,
            within=root,
            strip_top_dir=plan.strip_top_dir,
            executables=(plan.exe_relpath,),
        )
    except errors.ProvisionError:
        raise
    except Exception as exc:  # noqa: BLE001 - 解压模块未覆盖的异常也要归类
        raise errors.ExtractError(f"解压失败：{exc}") from exc

    relative_exe = _locate_executable(plan.target_dir, plan.exe_relpath)
    if relative_exe is None:
        shutil.rmtree(plan.target_dir, ignore_errors=True)
        raise errors.InvalidArtifact(
            f"解压后找不到可执行文件 {plan.exe_relpath}（目录 {plan.target_dir}）"
        )
    executable = plan.target_dir / relative_exe

    _emit(events, InstallEvent(state=STATE_REGISTERING))
    record = manifest_mod.InstallRecord(
        version=plan.version,
        path=_relative_install_path(plan.engine, plan.version, relative_exe),
        browser_version=plan.browser_version or None,
        source=bp.SOURCE_MANAGED,
        sha256=artifact.sha256,
        size_bytes=artifact.size_bytes,
        installed_at=now,
        verified_at=now,
        status=manifest_mod.STATUS_OK,
    )
    manifest_mod.mutate(
        root,
        lambda man: manifest_mod.add_install(man, plan.engine, record),
        timeout=manifest_mod.DEFAULT_WRITE_LOCK_TIMEOUT,
    )

    if prober is not None and not options.skip_probe:
        _emit(events, InstallEvent(state=STATE_PROBING))
        if not _probe_ok(prober, plan.engine, str(executable)):
            manifest_mod.mutate(
                root,
                lambda man: manifest_mod.mark_verified(
                    man, plan.engine, plan.version, status=manifest_mod.STATUS_BROKEN
                ),
            )
            raise errors.ProbeFailed(
                f"{plan.engine} {plan.version} 已下载但启动失败；文件保留在 {plan.target_dir}",
                engine=plan.engine,
                version=plan.version,
            )

    _emit(events, InstallEvent(state=STATE_READY, message=f"{plan.engine} {plan.version} 就绪"))
    return bp.InstallResult(
        engine=plan.engine,
        state=STATE_READY,
        ok=True,
        version=plan.version,
        path=str(executable),
        detail=f"{plan.browser_version}（{plan.source}）" if plan.browser_version else plan.source,
    )


# ================================================================ verify / forget


def verify(
    engine: str,
    version: str,
    *,
    browsers_root: str | os.PathLike[str],
    prober: Prober | None,
    events: EventSink | None = None,
    now: str | None = None,
) -> bp.InstallResult:
    """真启动探针并回写状态（§3.2 的 verify 动作；必须给真实探针）。"""
    root = Path(browsers_root)
    stamp = now or manifest_mod.now_iso()
    if prober is None:
        raise errors.ProbeFailed("verify 需要真启动探针（prober），否则无从判断")

    record = manifest_mod.find_install(manifest_mod.load(root), engine, version)
    if record is None:
        raise errors.VersionNotInstalled(
            f"{engine} {version} 不在 manifest 里", engine=engine, version=version
        )

    executable = record.abs_path(root)
    _emit(events, InstallEvent(state=STATE_PROBING))
    ok = _probe_ok(prober, engine, str(executable))
    status = manifest_mod.STATUS_OK if ok else manifest_mod.STATUS_BROKEN
    manifest_mod.mutate(
        root,
        lambda man: manifest_mod.mark_verified(man, engine, version, status=status, now=stamp),
    )
    if not ok:
        _emit(events, InstallEvent(state=STATE_FAILED, reason="probe_failed"))
        return bp.InstallResult(
            engine=engine,
            state=STATE_FAILED,
            ok=False,
            version=version,
            path=str(executable),
            reason="probe_failed",
        )
    _emit(events, InstallEvent(state=STATE_READY))
    return bp.InstallResult(
        engine=engine,
        state=STATE_READY,
        ok=True,
        version=version,
        path=str(executable),
    )


def forget(
    engine: str,
    version: str,
    *,
    browsers_root: str | os.PathLike[str],
    force: bool = False,
    events: EventSink | None = None,
) -> bp.InstallResult:
    """卸载一个版本：先改 manifest（有租约 → `lease_held`），再删目录。"""
    root = Path(browsers_root)
    record = manifest_mod.find_install(manifest_mod.load(root), engine, version)
    if record is None:
        raise errors.VersionNotInstalled(
            f"{engine} {version} 不在 manifest 里", engine=engine, version=version
        )

    try:
        manifest_mod.mutate(
            root,
            lambda man: manifest_mod.remove_install(man, engine, version, force=force),
        )
    except manifest_mod.LeaseError as exc:
        raise errors.LeaseHeld(exc.detail, engine=engine, version=version) from exc
    except manifest_mod.ManifestError as exc:
        raise _as_provision_error(exc) from exc

    shutil.rmtree(root / engine / version, ignore_errors=True)
    _emit(events, InstallEvent(state=STATE_IDLE, message=f"已卸载 {engine} {version}"))
    return bp.InstallResult(
        engine=engine,
        state=STATE_IDLE,
        ok=True,
        version=version,
        path=None,
        detail="已卸载",
    )


# ================================================================ 清理（§5.5）


def cleanup_stale(
    browsers_root: str | os.PathLike[str],
    *,
    max_age_seconds: int = STALE_ARTIFACT_SECONDS,
    now: float | None = None,
) -> tuple[Path, ...]:
    """删超过 `max_age_seconds` 的 `*.part` 与 `*.tmp-*`（§5.5）。

    只碰这两类名字：**已登记的安装目录一律不动**（即使某个版本看起来很旧）。
    """
    root = Path(browsers_root)
    if not root.is_dir():
        return ()
    cutoff = (time.time() if now is None else now) - max(0, max_age_seconds)
    removed: list[Path] = []
    patterns = ("*.part", "*.tmp-*")
    for pattern in patterns:
        for item in sorted(root.rglob(pattern)):
            try:
                if item.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            try:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            except OSError:
                continue
            removed.append(item)
    return tuple(removed)
