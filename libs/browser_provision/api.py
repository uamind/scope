"""接线层（计划书 §3.1 ⑤ / §4.4 / §8.2）：启动链路唯一的浏览器解析入口。

分层位置：`candidates`（探测）→ `validate`（闸门）→ `resolve`（排序）之后，
本模块把三者串成两个对外函数：

- `current_executable(engine)`：**新入口**（T2 的落点）。每次调用都枚举 + 过闸门 +
  选一个，结果做 5s 进程内缓存；安装/迁移完成后调用 `invalidate()` 立刻生效——
  这是「装完不重启即可用」（§4.4 / AC-9 / 缺口 P7）的实现。
- `legacy_executable(engine, base_path=...)`：**兼容壳**。给
  `libs.browser_paths.resolve_chrome_path` / `resolve_firefox_path` 用，保留 2.9.0 的
  「文件存在即返回」语义与解析顺序（既有 `tests/test_browser_paths.py` 依赖它：
  0 字节假文件也算命中），同时把候选来源扩到注册表 / Cask / snap / flatpak /
  托管安装 / ini 自定义路径。

为什么两个函数不合并（改动前先读 §4.4）：

- 兼容壳必须「路径存在即返回」，否则 2.9.0 的三个调用点（`/healthz`、引擎 R2 回退、
  OAuth）会从「没有内核」变成「有内核但报错」，属于可观察的行为变化；
- 新入口必须过闸门（§4.3 / 缺口 P6：0 字节 / 错架构 / 无执行位都不算可用）。
两者共用**同一份候选枚举**，差别只在「是否过闸门」与「排序口径」。

与清单层（T3/T4）的接缝：

- 托管安装的绝对路径由 manifest 层提供。本模块只暴露一个注入点
  `MANAGED_PATH_PROVIDER`（`engine -> [(version, path), ...]`），T4 的 `install()`
  在登记完成后调 `invalidate()` 即可让新装的浏览器立刻被选中；
- `install()` / `verify()` / `forget()` 属于 T4，本模块**不提供**同名空壳：
  假接口比没有接口更危险（调用点会以为已经接好了）。

import 期零 IO：所有枚举、闸门、外部查询都发生在函数调用里，因此本模块可以被
启动链路顶层 import（`libs/browser_paths` 与 `libs/KunScan.py` 都这么做）。
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from loguru import logger

from . import candidates, resolve, types as bp, validate

__all__ = [
    "CACHE_TTL_SECONDS",
    "ENGINE_CHROMIUM",
    "ENGINE_FIREFOX",
    "LEGACY_SOURCE_ORDER",
    "MANAGED_PATH_PROVIDER",
    "Collected",
    "collect",
    "current_executable",
    "invalidate",
    "legacy_executable",
    "status",
]

# ---------------------------------------------------------------- 常量与注入点

#: 引擎名（与 `browser_provision.types` 同一字面量；调用点不必再 import types）。
ENGINE_CHROMIUM: str = bp.ENGINE_CHROMIUM
ENGINE_FIREFOX: str = bp.ENGINE_FIREFOX

#: `current_executable()` 的进程内缓存 TTL（秒）。计划书 §4.4 规定 5s：
#: 浏览器可执行文件在一个进程生命周期内基本不变，但「刚装好」必须立刻可见——
#: 所以安装完成后由 T4 显式调用 `invalidate()`，而不是靠等 TTL。
CACHE_TTL_SECONDS: float = 5.0

#: 托管安装路径的注入点：`engine -> ((version, path), ...)`。
#: 清单层（T3/T4）落地后在这里接上；未接时按「没有托管安装」处理。
MANAGED_PATH_PROVIDER: Callable[[str], Sequence[tuple[str | None, str]]] | None = None

#: 兼容壳的解析顺序 = 2.9.0 的优先级，新来源插在「显式指定」之后、「系统」之前：
#:
#: - chromium：环境变量 → ini → 托管 → 系统（which/注册表/Cask/snap/flatpak）→ Playwright 缓存；
#: - firefox：环境变量 → ini → 托管 → 随包遗留 → Playwright 缓存。
#:   2.9.0 最后的 `which("firefox")` 兜底被**有意去掉**（§3.4：系统 Firefox 不是
#:   Playwright 构建，驱动不了；扫它只会把一个必然失败的候选排到最前）。
LEGACY_SOURCE_ORDER: dict[str, tuple[str, ...]] = {
    bp.ENGINE_CHROMIUM: (
        bp.SOURCE_CUSTOM_ENV,
        bp.SOURCE_CUSTOM_INI,
        bp.SOURCE_MANAGED,
        bp.SOURCE_SYSTEM,
        bp.SOURCE_PLAYWRIGHT_CACHE,
    ),
    bp.ENGINE_FIREFOX: (
        bp.SOURCE_CUSTOM_ENV,
        bp.SOURCE_CUSTOM_INI,
        bp.SOURCE_MANAGED,
        bp.SOURCE_LEGACY_BUNDLED,
        bp.SOURCE_PLAYWRIGHT_CACHE,
    ),
}

# ---------------------------------------------------------------- 进程内缓存

#: 缓存键：`(engine, platform, host_arch, base_path, source, pinned)`。
#: source/pinned 必须进键：同一台机器「用我的 Chrome」与「用托管浏览器」解析结果不同，
#: 共用一个键会让后一次调用拿到上一次的答案（开关点了没反应）。
_CacheKey = tuple[str, str, str, str, str, str]
#: manifest 指纹：`(st_mtime_ns, st_size)`；清单一变就让缓存失效（装完即可用）。
_ManifestStamp = tuple[int, int]

_lock = threading.Lock()
_cache: dict[_CacheKey, tuple[float, _ManifestStamp | None, str | None]] = {}

#: 缓存未命中哨兵（缓存的 None 也是有效结果，不能和「没查到」混淆）。
_MISSING = object()


def invalidate(engine: str | None = None) -> None:
    """清空进程内解析缓存；安装/迁移/卸载完成后调用。

    参数：
        engine：只清某个引擎；None（默认）清全部。
    """
    with _lock:
        if engine is None:
            _cache.clear()
            return
        for key in [key for key in _cache if key[0] == engine]:
            _cache.pop(key, None)


def _manifest_stamp() -> _ManifestStamp | None:
    """manifest 文件指纹（一次 stat）；清单层未落地或文件不存在时 None。

    只做 stat、不读内容：T4 的 `install()` 写完 manifest 后，下一次解析就能看见
    新装的浏览器——即使它忘了调 `invalidate()`（显式调用仍然更省一次探测）。
    """
    try:
        from . import manifest as manifest_module

        target = manifest_module.manifest_path(manifest_module.browsers_dir())
        info = target.stat()
    except Exception:  # noqa: BLE001 - 没有清单是正常状态（首次启动）
        return None
    return (info.st_mtime_ns, info.st_size)


def _cache_get(key: _CacheKey, stamp: _ManifestStamp | None) -> object:
    with _lock:
        hit = _cache.get(key)
    if hit is None:
        return _MISSING
    written_at, cached_stamp, path = hit
    if time.monotonic() - written_at >= CACHE_TTL_SECONDS:
        return _MISSING
    if cached_stamp != stamp:
        return _MISSING
    return path


def _cache_put(key: _CacheKey, stamp: _ManifestStamp | None, path: str | None) -> None:
    with _lock:
        _cache[key] = (time.monotonic(), stamp, path)


def _cache_key(
    engine: str,
    host: bp.HostInfo,
    base_path: str | os.PathLike[str] | None,
    source: str = resolve.SOURCE_MODE_AUTO,
    pinned: str | None = None,
) -> _CacheKey:
    return (
        engine,
        host.platform_name,
        host.arch,
        "" if base_path is None else str(base_path),
        (source or resolve.SOURCE_MODE_AUTO).strip().lower(),
        pinned or "",
    )


# ---------------------------------------------------------------- 候选收集


@dataclass(frozen=True, slots=True)
class Collected:
    """一个引擎的候选全表 + 闸门结果（`status()` / GUI / CLI 共用）。

    `raw` 是探测层原样产物（`ok=False, reason="unvalidated"`），`validated` 是过闸门
    之后的版本（通过 = `ok=True`，被淘汰的仍保留原 `reason` 供 UI 展示）。
    """

    engine: str
    host: bp.HostInfo
    env: candidates.ProbeEnv
    raw: tuple[bp.BrowserCandidate, ...]
    validated: tuple[bp.BrowserCandidate, ...]

    @property
    def selected(self) -> bp.BrowserCandidate | None:
        """按 §3.3 排序选中的候选（没有通过闸门的候选时 None）。"""
        return resolve.select(self.validated, host_arch=self.host.arch)


def _manifest_managed_paths(engine: str) -> tuple[tuple[str | None, str], ...]:
    """默认来源：T3 manifest 里 `status=ok` 的托管安装。

    读路径**绝不写盘**（`manifest.load` 缺失时返回空清单）；任何损坏/权限问题都
    降级为「没有托管安装」，不让启动链路因为清单文件而崩。
    """
    try:
        from . import manifest as manifest_module
    except Exception:  # noqa: BLE001 - 清单层未落地（T3）时按「没有」处理
        return ()
    try:
        browsers_root = manifest_module.browsers_dir()
        data = manifest_module.load(browsers_root)
        installs = data.installs(engine)
    except Exception as exc:  # noqa: BLE001 - 清单损坏只影响「用托管版本」，不该阻断启动
        logger.debug("托管安装清单不可用（按空处理）engine={} err={}", engine, exc)
        return ()

    found: list[tuple[str | None, str]] = []
    for record in installs:
        if not record.ok:
            continue
        try:
            absolute = record.abs_path(browsers_root)
        except Exception:  # noqa: BLE001 - 逃逸路径按损坏记录跳过
            continue
        found.append((record.version, str(absolute)))
    return tuple(found)


#: 托管路径注入的两种形状：直接给一组（两引擎共用）或按引擎给一张表（测试/CLI 用）。
ManagedPathsInjection = (
    Sequence[tuple[str | None, str]] | Mapping[str, Sequence[tuple[str | None, str]]] | None
)


def _managed_for(
    managed_paths: ManagedPathsInjection,
    engine: str,
) -> Sequence[tuple[str | None, str]] | None:
    """把注入的托管路径按引擎取出来；`None` 表示走默认（provider / manifest）。

    按引擎给表是必要的：`candidates.enumerate_candidates` 不猜路径属于哪个引擎，
    两个引擎共用一个列表会把 Firefox 的二进制也算进 Chromium 的候选里。
    """
    if managed_paths is None:
        return None
    if isinstance(managed_paths, Mapping):
        return tuple(managed_paths.get(engine, ()))
    return tuple(managed_paths)


def _managed_paths(engine: str) -> tuple[tuple[str | None, str], ...]:
    """托管安装路径：显式注入点优先，其次读 manifest（T3），都没有则为空。"""
    provider = MANAGED_PATH_PROVIDER
    if provider is not None:
        try:
            return tuple(provider(engine))
        except Exception as exc:  # noqa: BLE001 - 清单损坏不应让启动链路直接崩
            logger.debug("托管安装路径读取失败（按空处理）engine={} err={}", engine, exc)
            return ()
    return _manifest_managed_paths(engine)


def collect(
    engine: str,
    *,
    platform_name: str | None = None,
    base_path: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    which: candidates.WhichFn | None = None,
    managed_paths: Sequence[tuple[str | None, str]] | None = None,
    env: candidates.ProbeEnv | None = None,
    include_version: bool = False,
    prober: validate.Prober | None = None,
) -> Collected:
    """枚举 + 过闸门（默认 ①-⑥，⑦⑧ 按参数），不排序、不选择。

    参数：
        engine：`chromium` / `firefox`，其它值 `ValueError`。
        platform_name / base_path / environ / which：平台事实注入；测试用它们跑三平台
            分支，不必真的换机器（与 `tests/test_browser_paths.py` 的做法一致）。
        managed_paths：托管安装的 `(version, 绝对路径)`；缺省走 `MANAGED_PATH_PROVIDER`。
        env：直接注入 `ProbeEnv`（最高优先，测试用假目录树时走这条）。
        include_version：是否跑闸门⑦（会 fork 浏览器，默认不跑，§4.3）。
        prober：闸门⑧真启动探针；None = 不跑。

    异常：
        ValueError：engine 不是受支持的引擎名。
    """
    if engine not in bp.ENGINES:
        raise ValueError(f"未知引擎：{engine!r}（可选 {bp.ENGINES}）")

    probe_env = env
    if probe_env is None:
        probe_env = candidates.make_env(
            platform_name,
            resource_dir=None if base_path is None else str(base_path),
            which=which or shutil.which,
            environ=environ if environ is not None else os.environ,
        )
    host = bp.host_info(probe_env.platform_name, probe_env.arch or None)

    resolved_managed = (
        tuple(_managed_paths(engine)) if managed_paths is None else tuple(managed_paths)
    )
    raw = candidates.enumerate_candidates(
        engine, probe_env, managed_paths=resolved_managed
    )
    validated = validate.validate_candidates(
        raw, host, include_version=include_version, prober=prober
    )
    return Collected(
        engine=engine, host=host, env=probe_env, raw=raw, validated=validated
    )


# ---------------------------------------------------------------- 设置项执行期语义
#
# `browserSource` / `browserPinnedVersion` 在 §8.1 只是 ini 键；本模块负责让它们
# **真的生效**（t19：设置项不能「只存不生」）：
#
# - `browserSource` → `resolve.allowed_sources_for()` 收窄来源（被过滤的候选进
#   `rejected`，原因 `source_not_allowed`，不是错误码）；
# - `browserPinnedVersion` → 只采纳该版本；版本不符的候选改写成 `version_not_installed`
#   （与 `manifest.resolve_version` 同一套词表），未装则 selected=None + 说明。


def _pin_candidates(
    candidates: Sequence[bp.BrowserCandidate],
    pinned: str | None,
) -> tuple[list[bp.BrowserCandidate], list[bp.BrowserCandidate]]:
    """按钉版拆分：`(版本相符, 版本不符)`；不符的改写成 rejected 候选。

    只改写**本来可用**（ok=True）的候选：闸门/来源已经判死的候选保留自己的原因，
    否则会把「错架构」说成「版本不符」，UI 上的诊断就失真了。
    """
    if not pinned:
        return list(candidates), []
    eligible: list[bp.BrowserCandidate] = []
    rejected: list[bp.BrowserCandidate] = []
    for candidate in candidates:
        if candidate.version == pinned:
            eligible.append(candidate)
        elif candidate.ok:
            rejected.append(
                replace(
                    candidate,
                    ok=False,
                    reason=bp.REASON_VERSION_NOT_INSTALLED,
                    detail=f"已钉版 {pinned}，候选版本 {candidate.version or '未知'} 不采纳",
                )
            )
        else:
            rejected.append(candidate)
    return eligible, rejected


def _pinned_missing_explanation(
    engine: str,
    pinned: str,
    versions: Sequence[str],
) -> str:
    """钉版未安装的展示文案（与 `manifest.resolve_version` 的口径一致）。"""
    available = "、".join(dict.fromkeys(version for version in versions if version)) or "无"
    return (
        f"已钉版 {pinned}，但 {engine} 没有该版本的可用候选（现有：{available}）；"
        "请安装该版本或清空 browserPinnedVersion"
    )


def _apply_pinned(
    report: resolve.ProvisionReport,
    pinned: str | None,
) -> resolve.ProvisionReport:
    """把钉版语义套到选择结果上（只读、纯函数）。"""
    if not pinned:
        return report
    selections: list[resolve.EngineSelection] = []
    for selection in report.selections:
        eligible, dropped = _pin_candidates(selection.ranked, pinned)
        rejected = tuple(
            sorted(
                [*selection.rejected, *dropped],
                key=lambda item: resolve.sort_key(item, report.host_arch),
            )
        )
        if eligible:
            selections.append(
                replace(
                    selection,
                    selected=eligible[0],
                    ranked=tuple(eligible),
                    rejected=rejected,
                    reason="",
                    explanation="",
                )
            )
            continue
        versions = [candidate.version or "" for candidate in selection.ranked]
        selections.append(
            replace(
                selection,
                selected=None,
                ranked=(),
                rejected=rejected,
                reason=(
                    bp.SELECTION_ALL_REJECTED
                    if rejected
                    else bp.SELECTION_NO_CANDIDATE
                ),
                explanation=_pinned_missing_explanation(selection.engine, pinned, versions),
            )
        )
    return resolve.ProvisionReport(selections=tuple(selections), host_arch=report.host_arch)


# ---------------------------------------------------------------- 新入口


def current_executable(
    engine: str,
    *,
    platform_name: str | None = None,
    base_path: str | os.PathLike[str] | None = None,
    refresh: bool = False,
    environ: Mapping[str, str] | None = None,
    which: candidates.WhichFn | None = None,
    managed_paths: ManagedPathsInjection = None,
    env: candidates.ProbeEnv | None = None,
    source: str = resolve.SOURCE_MODE_AUTO,
    pinned: str | None = None,
) -> str | None:
    """启动链路用的**唯一新入口**：返回能用的可执行文件路径，没有则 None。

    - 过闸门 ①-⑥（存在 / 可执行 / 魔数 / 架构 / 目录权限 / 隔离位），所以 0 字节、
      错架构、无执行位的二进制**不会**被返回（§4.3 / 缺口 P6）；
    - 结果缓存 `CACHE_TTL_SECONDS`（默认 5s）：安装完成后由 T4 调 `invalidate()`
      或调用方传 `refresh=True` 立即生效，不需要重启进程（AC-9）；
    - ⑦ 版本 / ⑧ 真启动**不在这里跑**（会 fork）：安装完成与「用户点测试」时才跑。

    设置项（默认值 = 改动前行为）：
        source：`browserSource`（auto/managed/system/custom），见
            `resolve.allowed_sources_for`；auto 不过滤。
        pinned：`browserPinnedVersion`；非空时只接受该版本，未装返回 None
            （与 `manifest.resolve_version` 的 `version_not_installed` 同语义）。
        env：直接注入 `ProbeEnv`（测试/CLI 用假目录树时走这条，优先级最高）。
    """
    if engine not in bp.ENGINES:
        raise ValueError(f"未知引擎：{engine!r}（可选 {bp.ENGINES}）")

    key = _cache_key(engine, bp.host_info(platform_name), base_path, source, pinned)
    stamp = _manifest_stamp()
    if not refresh:
        cached = _cache_get(key, stamp)
        if cached is not _MISSING:
            return cached  # type: ignore[return-value]

    collected = collect(
        engine,
        platform_name=platform_name,
        base_path=base_path,
        environ=environ,
        which=which,
        managed_paths=_managed_for(managed_paths, engine),
        env=env,
    )
    allowed = resolve.allowed_sources_for(source)
    candidates = collected.validated
    if pinned:
        candidates = _pin_candidates(candidates, pinned)[0]
    selected = resolve.select(
        candidates, host_arch=collected.host.arch, allowed_sources=allowed
    )
    path = selected.path if selected is not None else None
    _cache_put(key, stamp, path)
    return path


def legacy_executable(
    engine: str,
    *,
    base_path: str | os.PathLike[str] | None = None,
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    which: candidates.WhichFn | None = None,
    exists: Callable[[str], bool] | None = None,
    managed_paths: Sequence[tuple[str | None, str]] | None = None,
    env: candidates.ProbeEnv | None = None,
) -> str | None:
    """兼容壳：保留 2.9.0 的「文件存在即返回」语义（不跑闸门、不排序打分）。

    `exists` / `which` 必须由调用方传入当前模块属性（`libs.browser_paths` 的两个
    既有打桩点：`tests/test_browser_paths.py` 用 `monkeypatch.setattr` 换掉它们），
    否则测试与本机行为会分叉。
    """
    if engine not in bp.ENGINES:
        raise ValueError(f"未知引擎：{engine!r}（可选 {bp.ENGINES}）")

    collected = collect(
        engine,
        platform_name=platform_name,
        base_path=base_path,
        environ=environ,
        which=which,
        managed_paths=managed_paths,
        env=env,
    )
    exists_fn = exists or os.path.exists
    for source in LEGACY_SOURCE_ORDER[engine]:
        group = [
            candidate
            for candidate in collected.raw
            if candidate.source == source and exists_fn(candidate.path)
        ]
        if not group:
            continue
        group.sort(key=lambda item: resolve.sort_key(item, collected.host.arch))
        return group[0].path
    return None


# ---------------------------------------------------------------- 诊断

def status(
    *,
    platform_name: str | None = None,
    base_path: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    which: candidates.WhichFn | None = None,
    prober: validate.Prober | None = None,
    managed_paths: ManagedPathsInjection = None,
    env: candidates.ProbeEnv | None = None,
    source: str = resolve.SOURCE_MODE_AUTO,
    pinned: str | None = None,
) -> resolve.ProvisionReport:
    """两引擎候选全表 + 选择结果（`--browser-status` / `GET /api/v1/browsers` 的数据源）。

    与 `current_executable()` 的区别：**不缓存**、返回被淘汰候选与「为什么没有」明细。

    设置项（默认值 = 改动前行为，逐字不变）：
        source：`browserSource`；被过滤的候选进 `rejected`，原因 `source_not_allowed`。
        pinned：`browserPinnedVersion`；不符版本的候选进 `rejected`，
            未装则 selected=None + explanation 指明钉版未安装。
        env / managed_paths：注入点（测试与 CLI 用假目录树时无需改全局环境）。
    """
    collected = [
        collect(
            engine,
            platform_name=platform_name,
            base_path=base_path,
            environ=environ,
            which=which,
            managed_paths=_managed_for(managed_paths, engine),
            env=env,
            prober=prober,
        )
        for engine in bp.ENGINES
    ]
    host_arch = collected[0].host.arch if collected else bp.host_info(platform_name).arch
    all_candidates = tuple(
        candidate for item in collected for candidate in item.validated
    )
    report = resolve.resolve_all(
        all_candidates,
        host_arch=host_arch,
        allowed_sources=resolve.allowed_sources_for(source),
    )
    return _apply_pinned(report, pinned)
