"""版本矩阵表（browsers.lock.json）与跨进程文件锁（计划书 §3.2 / §5.5 / 附录 B.2）。

两个职责放同一个模块，是因为它们都回答「能不能动」：lock 表回答「这个版本允许
装吗」，文件锁回答「现在能不能动」。本模块只依赖 `types` 和 `resolve`
（纯函数），**不 import manifest**，因此 manifest.py 可以安全复用锁原语而不成环。

设计约束（改动前先读）：

- **lock 表是唯一允许的下载来源**（计划书 §5.1 / R10）：加载时校验 https、sha256、
  平台/架构、相对 exe 路径与重复键；运行时绝不拼接表外 URL。
- 校验失败抛 `LockError(reason=...)`，reason 复用 §7.2 的词表
  （`unsupported_platform` / `version_not_in_lock` / `lock_schema_mismatch` /
  `lock_missing`）——**不新增错误码**。
- 文件锁必须**跨进程**有效：POSIX `fcntl.flock`，Windows `msvcrt.locking`；
  两套实现都只锁 1 字节，锁文件内容不参与语义（方便人工 `cat` 排查）。
- 抢不到锁 = `LockBusy`（reason=`install_in_progress`），调用方映射
  `queue_full`(429)（§5.5 / §7.2）。
- 超时用「非阻塞尝试 + 轮询」实现，两平台语义一致；默认 `timeout=0` 即
  「立刻失败」，与「已有安装在进行」的即时反馈一致。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import resolve as resolve_mod
from . import types as bp

__all__ = [
    "ARCHES",
    "DEFAULT_LOCK_POLL_SECONDS",
    "FILE_LOCK_SUFFIX",
    "LOCK_FILE_NAME",
    "LOCK_MISSING_WARNING",
    "LOCK_ORIGIN_PACKAGED",
    "LOCK_ORIGIN_RUNTIME",
    "LOCK_ORIGIN_SOURCE",
    "LOCK_SCHEMA_VERSION",
    "PLATFORMS",
    "SOURCE_CFT",
    "SOURCE_PLAYWRIGHT",
    "REQUIRED_COMBOS",
    "FileLock",
    "LockBusy",
    "LockEntry",
    "LockError",
    "LockLocation",
    "LockTable",
    "LockTableError",
    "SOURCE_TABLE_DIR",
    "TABLE_RELATIVE_PATH",
    "load_lock",
    "load_resolved_lock",
    "lock_path",
    "parse_lock",
    "required_matrix",
    "require_lock",
    "resolve_table",
    "resolve_table_path",
    "try_load_lock",
]

#: 随包分发的版本矩阵文件名（§3.5：放在 `<runtime>/browsers/` 下）。
LOCK_FILE_NAME: str = "browsers.lock.json"

#: 打包后的表在资源目录里的相对位置：`<resource>/libs/browser_provision/browsers.lock.json`
#: （打包与开发同构：kunkun.spec 把 `libs/browser_provision/browsers.lock.json` 作为
#: data 打进 `_MEIPASS/libs/browser_provision/`）。
TABLE_RELATIVE_PATH: tuple[str, ...] = ("libs", "browser_provision", LOCK_FILE_NAME)

#: 源码树的兜底位置（未打包、也没把表拷到运行期目录时用）。
SOURCE_TABLE_DIR: Path = Path(__file__).resolve().parent

#: 三档来源名（诊断/日志用；也用于测试断言优先级）。
LOCK_ORIGIN_RUNTIME: str = "runtime"
LOCK_ORIGIN_PACKAGED: str = "packaged"
LOCK_ORIGIN_SOURCE: str = "source"

#: 三处都找不到时的提示文案（status 只看、install 会失败；见 §5.1）。
LOCK_MISSING_WARNING: str = (
    "未找到 browsers.lock.json（运行期覆盖 / 打包资源 / 源码树三处都没有）："
    "已装浏览器仍可探测与启动，但应用内安装不可用（install 会报 lock_missing）"
)

#: lock 表 schema 版本；不匹配一律按 `lock_schema_mismatch` 处理（不做静默降级）。
LOCK_SCHEMA_VERSION: int = 1

#: 允许出现在 lock 表里的平台（与 `types.normalize_platform` 的归一结果一致）。
PLATFORMS: tuple[str, ...] = ("win32", "darwin", "linux")

#: 允许出现在 lock 表里的架构（归一后）。
ARCHES: tuple[str, ...] = ("arm64", "x86_64", "x86")

#: T5 生成 lock 表时必须覆盖的平台×架构（计划书 T5 验收：win64 / mac-arm64 /
#: mac-x64 / linux64 × 两个引擎）。运行期只用 `LockTable.require()`，不强制覆盖。
REQUIRED_COMBOS: tuple[tuple[str, str], ...] = (
    ("win32", "x86_64"),
    ("darwin", "arm64"),
    ("darwin", "x86_64"),
    ("linux", "x86_64"),
)

#: 下载来源：Playwright 构建（有 lock 内 sha256）与 Chrome for Testing（TOFU）。
SOURCE_PLAYWRIGHT: str = "playwright"
SOURCE_CFT: str = "cft"
LOCK_SOURCES: tuple[str, ...] = (SOURCE_PLAYWRIGHT, SOURCE_CFT)

#: 轮询间隔（秒）：跨进程锁等待粒度，取小值让 GUI 的「已有安装在进行」足够快。
DEFAULT_LOCK_POLL_SECONDS: float = 0.02

#: 锁文件后缀（便于 `.gitignore` 与诊断时区分）。
FILE_LOCK_SUFFIX: str = ".lock"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# ================================================================ 错误


class LockError(RuntimeError):
    """锁/版本矩阵相关错误的公共基类：`reason` 直接进 API `details.reason`。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}：{detail}" if detail else reason)


class LockTableError(LockError):
    """lock 表缺失/损坏/不满足约束。"""


class LockBusy(LockError):
    """抢不到文件锁（已有安装在进行）。"""

    def __init__(self, path: str | os.PathLike[str], detail: str = "") -> None:
        super().__init__(
            "install_in_progress",
            detail or f"{os.fspath(path)} 已被其它进程持有",
        )


# ================================================================ 文件锁


def _msvcrt_module():
    """延迟 import：非 Windows 平台这个模块根本不存在。"""
    import msvcrt

    return msvcrt


class FileLock:
    """跨进程互斥锁（POSIX `flock` / Windows `msvcrt.locking`）。

    用法：`with FileLock(path, timeout=0.5): ...` 或 `acquire()/release()`。
    同一实例重复 `acquire()` 是幂等的（返回 True，不重复加锁）；不同实例
    （含同进程内的不同 fd）会互相阻塞——这正是测试能断言「互斥」的原因。

    `flavor` 只用于测试注入 `posix`/`windows` 分支，生产代码不要传。
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        timeout: float = 0.0,
        poll: float = DEFAULT_LOCK_POLL_SECONDS,
        flavor: str | None = None,
    ) -> None:
        self.path = Path(path)
        self.timeout = max(float(timeout), 0.0)
        self.poll = max(float(poll), 0.0)
        self._flavor = flavor
        self._handle = None

    # -------------------------------------------------- 内部

    def _resolved_flavor(self) -> str:
        if self._flavor in {"posix", "windows"}:
            return self._flavor
        return "windows" if os.name == "nt" else "posix"

    def _lock(self, handle) -> None:
        """尝试加锁；抢不到时抛 `OSError`（由 `acquire` 决定重试还是放弃）。"""
        if self._resolved_flavor() == "windows":
            msvcrt = _msvcrt_module()
            if os.fstat(handle.fileno()).st_size == 0:
                # msvcrt.locking 只能锁已存在的字节区间，先补 1 字节。
                handle.write(b"\x00")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return

        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self, handle) -> None:
        if self._resolved_flavor() == "windows":
            msvcrt = _msvcrt_module()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return

        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # -------------------------------------------------- 对外

    @property
    def held(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """尝试加锁：成功 True；超时 False（不抛异常）。"""
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")  # noqa: SIM115 - 生命周期由 release/__exit__ 管
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._lock(handle)
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    return False
                if self.poll:
                    time.sleep(self.poll)
                continue
            self._handle = handle
            return True

    def release(self) -> None:
        """释放并关闭；未持有时是 no-op（可重复调用）。"""
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            self._unlock(handle)
        except OSError:
            # 已经释放/进程退出时内核自动解锁：这里不再放大错误。
            pass
        finally:
            handle.close()

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            raise LockBusy(self.path)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    def __repr__(self) -> str:  # pragma: no cover - 仅诊断
        state = "held" if self.held else "free"
        return f"FileLock({self.path!s}, {state}, timeout={self.timeout})"


# ================================================================ 版本矩阵


@dataclass(frozen=True, slots=True)
class LockEntry:
    """lock 表里的一条「允许下载的构建」（附录 B.2）。"""

    engine: str
    source: str
    version: str
    platform: str
    arch: str
    url: str
    browser_version: str = ""
    size_bytes: int = 0
    sha256: str = ""
    exe_relpath: str = ""
    strip_top_dir: bool = True

    @property
    def key(self) -> tuple[str, str, str, str]:
        """唯一键：engine + platform + arch + version（重复即数据损坏）。"""
        return (self.engine, self.platform, self.arch, self.version)

    @property
    def needs_digest(self) -> bool:
        """是否需要 lock 内摘要：Playwright 构建必须有，CfT 走 TOFU（§5.1）。"""
        return self.source != SOURCE_CFT

    def to_dict(self) -> dict[str, object]:
        """严格按附录 B.2 的字段顺序输出（便于人工 diff 与 contract 快照）。"""
        return {
            "engine": self.engine,
            "source": self.source,
            "version": self.version,
            "browser_version": self.browser_version,
            "platform": self.platform,
            "arch": self.arch,
            "url": self.url,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "exe_relpath": self.exe_relpath,
            "strip_top_dir": self.strip_top_dir,
        }


@dataclass(frozen=True, slots=True)
class LockTable:
    """browsers.lock.json 的内存形态（只读真相，运行期不改）。"""

    schema_version: int = LOCK_SCHEMA_VERSION
    generated_at: str = ""
    generator: str = ""
    entries: tuple[LockEntry, ...] = field(default_factory=tuple)

    # -------------------------------------------------- 查询

    def find(
        self,
        engine: str | None = None,
        platform: str | None = None,
        arch: str | None = None,
        version: str | None = None,
    ) -> tuple[LockEntry, ...]:
        """按条件过滤；未给的条件视为「不限」。新版本排在前。"""
        wanted_engine = engine
        wanted_platform = bp.normalize_platform(platform) if platform else None
        wanted_arch = bp.normalize_arch(arch) if arch else None
        matches = [
            entry
            for entry in self.entries
            if (wanted_engine is None or entry.engine == wanted_engine)
            and (wanted_platform is None or entry.platform == wanted_platform)
            and (wanted_arch is None or entry.arch == wanted_arch)
            and (version is None or entry.version == version)
        ]
        return tuple(sorted(matches, key=lambda entry: resolve_mod.version_key(entry.version)))

    def versions(self, engine: str, platform: str, arch: str) -> tuple[str, ...]:
        """该平台可装版本（新→旧）；T4 用它告诉用户「能装哪个」。"""
        return tuple(
            entry.version for entry in self.find(engine, platform, arch)
        )

    def supports(self, engine: str, platform: str, arch: str) -> bool:
        return bool(self.find(engine, platform, arch))

    def require(
        self,
        engine: str,
        platform: str,
        arch: str,
        version: str | None = None,
    ) -> LockEntry:
        """取唯一条目，取不到就按 §7.2 的词表给出 reason。

        - 平台/架构没有条目 → `unsupported_platform`
        - 平台有、指定版本没有 → `version_not_in_lock`
        """
        matches = self.find(engine, platform, arch, version)
        if matches:
            return matches[0]
        if version is not None and self.find(engine, platform, arch):
            raise LockTableError(
                "version_not_in_lock",
                f"{engine} {version} 不在 {platform}/{arch} 的允许矩阵内",
            )
        raise LockTableError(
            "unsupported_platform",
            f"{engine} 不支持 {platform}/{arch}",
        )

    def coverage(self) -> dict[str, tuple[tuple[str, str], ...]]:
        """每个引擎已覆盖的 (platform, arch) 组合（稳定排序，便于人眼核对）。"""
        found: dict[str, set[tuple[str, str]]] = {}
        for entry in self.entries:
            found.setdefault(entry.engine, set()).add((entry.platform, entry.arch))
        return {engine: tuple(sorted(combos)) for engine, combos in found.items()}

    def missing(
        self,
        required: Sequence[tuple[str, str, str]] = (),
    ) -> tuple[tuple[str, str, str], ...]:
        """对照「必须有」的 (engine, platform, arch) 清单，列出缺哪些。

        T5 的生成期门槛用它：`table.missing(required_matrix()) == ()`。
        """
        present = {(entry.engine, entry.platform, entry.arch) for entry in self.entries}
        return tuple(item for item in required if item not in present)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "generator": self.generator,
            "entries": [entry.to_dict() for entry in self.entries],
        }


# ================================================================ 解析与校验


def _schema_error(detail: str) -> LockTableError:
    return LockTableError("lock_schema_mismatch", detail)


def _require_text(raw: Mapping[str, object], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _schema_error(f"{where}.{key} 必须是非空字符串")
    return value.strip()


def _parse_entry(raw: object, index: int) -> LockEntry:
    where = f"entries[{index}]"
    if not isinstance(raw, Mapping):
        raise _schema_error(f"{where} 必须是对象")

    engine = _require_text(raw, "engine", where)
    if engine not in bp.ENGINES:
        raise _schema_error(f"{where}.engine 非法：{engine!r}")

    source = _require_text(raw, "source", where)
    if source not in LOCK_SOURCES:
        raise _schema_error(f"{where}.source 非法：{source!r}（可选 {LOCK_SOURCES}）")

    version = _require_text(raw, "version", where)

    platform = bp.normalize_platform(_require_text(raw, "platform", where))
    if platform not in PLATFORMS:
        raise _schema_error(f"{where}.platform 非法：{platform!r}")

    arch = bp.normalize_arch(_require_text(raw, "arch", where))
    if arch not in ARCHES:
        raise _schema_error(f"{where}.arch 非法：{arch!r}")

    url = _require_text(raw, "url", where)
    if not url.startswith("https://"):
        # §5.1/R10：表内 URL 是唯一允许的下载来源，必须 https（镜像另由 mirror 前缀替换）。
        raise _schema_error(f"{where}.url 必须是 https（{url!r}）")

    size_bytes = raw.get("size_bytes", 0)
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes <= 0:
        raise _schema_error(f"{where}.size_bytes 必须是正整数")

    sha256 = raw.get("sha256") or ""
    if not isinstance(sha256, str):
        raise _schema_error(f"{where}.sha256 必须是字符串")
    sha256 = sha256.strip().lower()
    if source == SOURCE_CFT:
        # CfT 官方不提供 zip 摘要 → TOFU：允许留空，非空时仍必须是合法摘要。
        if sha256 and not _SHA256_RE.match(sha256):
            raise _schema_error(f"{where}.sha256 不是合法 sha256")
    elif not _SHA256_RE.match(sha256):
        raise _schema_error(f"{where}.sha256 必须是 64 位十六进制")

    exe_relpath = _require_text(raw, "exe_relpath", where)
    relpath = Path(exe_relpath)
    if relpath.is_absolute() or ".." in relpath.parts:
        raise _schema_error(f"{where}.exe_relpath 必须是包内相对路径（{exe_relpath!r}）")

    browser_version = raw.get("browser_version") or ""
    if not isinstance(browser_version, str):
        raise _schema_error(f"{where}.browser_version 必须是字符串")

    strip_top_dir = raw.get("strip_top_dir", True)
    if not isinstance(strip_top_dir, bool):
        raise _schema_error(f"{where}.strip_top_dir 必须是布尔")

    return LockEntry(
        engine=engine,
        source=source,
        version=version,
        platform=platform,
        arch=arch,
        url=url,
        browser_version=browser_version.strip(),
        size_bytes=size_bytes,
        sha256=sha256,
        exe_relpath=exe_relpath,
        strip_top_dir=strip_top_dir,
    )


def parse_lock(data: object) -> LockTable:
    """把解析好的 JSON 校验成 `LockTable`；任何不合规都抛 `lock_schema_mismatch`。"""
    if not isinstance(data, Mapping):
        raise _schema_error("lock 表根节点必须是对象")

    schema_version = data.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != LOCK_SCHEMA_VERSION
    ):
        raise _schema_error(
            f"schema_version 必须是 {LOCK_SCHEMA_VERSION}（读到 {schema_version!r}）"
        )

    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise _schema_error("entries 必须是数组")

    entries: list[LockEntry] = []
    seen: set[tuple[str, str, str, str]] = set()
    for index, raw in enumerate(raw_entries):
        entry = _parse_entry(raw, index)
        if entry.key in seen:
            raise _schema_error(f"重复条目：{entry.key}")
        seen.add(entry.key)
        entries.append(entry)

    generated_at = data.get("generated_at") or ""
    generator = data.get("generator") or ""
    if not isinstance(generated_at, str) or not isinstance(generator, str):
        raise _schema_error("generated_at/generator 必须是字符串")

    return LockTable(
        schema_version=LOCK_SCHEMA_VERSION,
        generated_at=generated_at,
        generator=generator,
        entries=tuple(entries),
    )


def required_matrix(
    engines: Sequence[str] = bp.ENGINES,
) -> tuple[tuple[str, str, str], ...]:
    """T5 生成期的「必须覆盖」清单：(engine, platform, arch) × `REQUIRED_COMBOS`。"""
    return tuple(
        (engine, platform, arch)
        for engine in engines
        for platform, arch in REQUIRED_COMBOS
    )


@dataclass(frozen=True, slots=True)
class LockLocation:
    """lock 表实际命中的位置（`exists=False` 表示三处都没有，需降级）。"""

    path: Path
    origin: str
    exists: bool

    @property
    def available(self) -> bool:
        return self.exists


def _runtime_browsers_dir(root: str | os.PathLike[str] | None) -> Path:
    if root is not None:
        return Path(root)
    # 延迟 import：manifest 顶层 import 了本模块，这里反向 import 会成环，
    # 放在函数里就只剩「调用期依赖」，不会在 import 期炸。
    from . import manifest as manifest_mod

    return manifest_mod.browsers_dir()


def _resource_table_path() -> Path:
    """打包资源里的表：`<resource>/libs/browser_provision/browsers.lock.json`。"""
    from libs import logtools

    return Path(logtools.RESOURCE_PATH).joinpath(*TABLE_RELATIVE_PATH)


def resolve_table(root: str | os.PathLike[str] | None = None) -> LockLocation:
    """按 ①运行期覆盖 → ②打包资源 → ③源码树 定位 lock 表。

    `root` 是 `<runtime>/browsers` 目录（与 manifest 的 IO 口径一致）；传 None
    时用 `manifest.browsers_dir()` 的默认运行期目录。返回值带 `exists`，
    调用方据此区分「可探测但不可装」（status）与「直接失败」（install）。
    """
    candidates = (
        (LOCK_ORIGIN_RUNTIME, _runtime_browsers_dir(root) / LOCK_FILE_NAME),
        (LOCK_ORIGIN_PACKAGED, _resource_table_path()),
        (LOCK_ORIGIN_SOURCE, SOURCE_TABLE_DIR / LOCK_FILE_NAME),
    )
    for origin, path in candidates:
        if path.is_file():
            return LockLocation(path=path, origin=origin, exists=True)
    origin, path = candidates[-1]
    return LockLocation(path=path, origin=origin, exists=False)


def resolve_table_path(root: str | os.PathLike[str] | None = None) -> Path:
    """`resolve_table()` 的路径便捷版（缺失时给出源码树兜底位置）。"""
    return resolve_table(root).path


def _warn_lock_missing(message: str) -> None:
    from loguru import logger

    logger.warning(message)


def load_resolved_lock(
    root: str | os.PathLike[str] | None = None,
    *,
    warn: Callable[[str], None] | None = None,
) -> LockTable | None:
    """**只读入口**（status / `--browser-status`）：缺失不抛，返回 None + 一条 warning。

    降级语义（captain 复核要求）：已装浏览器仍可探测与启动——candidates/resolve
    都不依赖 lock 表；只是「应用内安装」不可用，状态页据此把安装按钮置灰。
    """
    location = resolve_table(root)
    if not location.exists:
        (warn or _warn_lock_missing)(f"{LOCK_MISSING_WARNING}（期望位置：{location.path}）")
        return None
    return load_lock(location.path)


def require_lock(root: str | os.PathLike[str] | None = None) -> LockTable:
    """**安装入口**（precheck）：缺失即 `lock_missing`（映射 internal_error，不新增码）。"""
    location = resolve_table(root)
    if not location.exists:
        raise LockTableError(
            "lock_missing",
            f"{location.path} 不存在（运行期覆盖 / 打包资源 / 源码树三处都没有）",
        )
    return load_lock(location.path)


def lock_path(target: str | os.PathLike[str]) -> Path:
    """`browsers/` 目录或直接给文件路径都能解析到 `browsers.lock.json`。"""
    path = Path(target)
    if path.name == LOCK_FILE_NAME:
        return path
    return path / LOCK_FILE_NAME


def try_load_lock(target: str | os.PathLike[str]) -> LockTable | None:
    """读 lock 表；**文件不存在返回 None**（开发树尚未生成 lock 表是正常状态）。"""
    path = lock_path(target)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _schema_error(f"{path} 无法解析：{exc}") from exc
    return parse_lock(data)


def load_lock(target: str | os.PathLike[str]) -> LockTable:
    """读 lock 表；缺失即 `lock_missing`（安装前的 precheck 要用这一条）。"""
    table = try_load_lock(target)
    if table is None:
        raise LockTableError("lock_missing", f"{lock_path(target)} 不存在")
    return table
