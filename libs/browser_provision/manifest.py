"""`browsers/manifest.json`：权威清单的读写、原子提交、损坏重建与租约。

计划书出处：§3.5（目录布局与写规则）、§3.6（钉版/租约/清理）、附录 B.1（schema）。

设计约束（改动前先读）：

- **只有 install / verify / forget 三个动作写 manifest**（§3.5）：
  对应 `add_install` / `mark_verified` / `remove_install`（以及它们同族的
  `set_selected` / 租约 / `record_tofu` / `repair`），且都要经 `mutate()` 落盘；
  读路径（`load` / `engine_status` / `resolve_version` / `highest_install` /
  `has_lease` …）**绝不写盘**——单测用「文件字节 + mtime + 目录项」三重不变锁定；
- **原子提交**：`manifest.json.tmp-<pid>` → `fsync` → `os.replace` → 目录 fsync；
  任何异常都删掉临时文件（§3.5：先原子写再谈并发）；
- **损坏即备份重建**：`manifest.corrupt-<ts>.json` 留档后重建空清单，
  **绝不删二进制目录**（只丢元数据，§3.5）。备份发生在写动作里：`load`
  自己是只读的，遇到坏文件抛 `ManifestCorrupt`，由 `load_or_rebuild` 处理——这样
  「读路径绝不写」和「损坏自动重建」两条都不破；
- **写-读-写必须串行**：`mutate()` 在 `manifest.lock` 文件锁内完成
  「重新读 → 改 → 原子写」，多进程并发登记不会互相覆盖（§5.5：GUI/API/CLI
  共用同一把锁与同一份 manifest）；`write()` 是低层原语，外部一律走 `mutate()`；
- **安装互斥**：`install_lock()` 对应 `browsers/.install.lock`（§5.5），默认
  `timeout=0`——抢不到立刻抛 `lock.LockBusy`（reason=`install_in_progress`），
  调用方映射 `queue_full`(429)；
- **租约（§3.6）**：任务启动时给目标版本加 `Lease(task_id/instance_id + 时间)`，
  结束释放；删除版本前必须查租约，有租约 → reason=`lease_held`；
- **安装不切换当前版本**：`add_install` 不动 `selected`，切换只能走
  `set_selected` 或 `browserPinnedVersion`；
- manifest 的 `path` 是**相对 `browsers/` 的路径**，解析时做逃逸检查
  （绝对路径 / `..` 视为损坏），与解压侧的 zip-slip 防护同口径。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import lock as lock_mod
from . import resolve as resolve_mod
from . import types as bp

__all__ = [
    "BROWSERS_DIR_NAME",
    "CORRUPT_PREFIX",
    "DEFAULT_WRITE_LOCK_TIMEOUT",
    "DOWNLOADS_DIR_NAME",
    "INSTALL_LOCK_FILE",
    "MANIFEST_FILE",
    "MANIFEST_LOCK_FILE",
    "SCHEMA_VERSION",
    "STATUS_BROKEN",
    "STATUS_OK",
    "EngineManifest",
    "InstallRecord",
    "Lease",
    "LeaseError",
    "Manifest",
    "ManifestCorrupt",
    "ManifestError",
    "ManifestSchemaError",
    "TofuMismatch",
    "acquire_lease",
    "add_install",
    "backup_corrupt",
    "browsers_dir",
    "browser_records",
    "corrupt_backup_path",
    "downloads_dir",
    "empty",
    "engine_status",
    "find_install",
    "has_lease",
    "highest_install",
    "host_block",
    "install_lock",
    "install_lock_path",
    "leases_for",
    "load",
    "load_from_file",
    "load_or_rebuild",
    "manifest_path",
    "mark_verified",
    "mutate",
    "now_iso",
    "parse",
    "record_tofu",
    "release_lease",
    "remove_install",
    "repair",
    "resolve_version",
    "runtime_root",
    "set_selected",
    "tofu_digest",
    "write",
    "write_lock",
    "write_lock_path",
]

#: manifest schema 版本（附录 B.1）；不匹配按损坏处理（备份重建，不静默降级）。
SCHEMA_VERSION: int = 1

#: 运行期目录下的浏览器根目录名（§3.5）。
BROWSERS_DIR_NAME: str = "browsers"
MANIFEST_FILE: str = "manifest.json"
MANIFEST_LOCK_FILE: str = "manifest.lock"
INSTALL_LOCK_FILE: str = ".install.lock"
DOWNLOADS_DIR_NAME: str = "downloads"

#: 临时文件模板：同目录 + 带 pid，`os.replace` 才能保持同盘原子（§3.5）。
TMP_TEMPLATE: str = "manifest.json.tmp-{pid}"
#: 损坏备份前缀：`manifest.corrupt-<ts>.json`（§3.5）。
CORRUPT_PREFIX: str = "manifest.corrupt-"

#: 安装记录状态（§5.2：`probing` 失败 → broken，但保留文件供排查）。
STATUS_OK: str = "ok"
STATUS_BROKEN: str = "broken"
STATUSES: tuple[str, ...] = (STATUS_OK, STATUS_BROKEN)

#: manifest 写锁默认等待（秒）：安装流程已经持有 `.install.lock`，这里只需
#: 挡住「另一个进程正在写清单」，5s 足够而不至于把 GUI 卡死。
DEFAULT_WRITE_LOCK_TIMEOUT: float = 5.0

#: 时间戳格式：与附录 B.1 一致（本地时区带偏移，秒级）。
_TS_FORMAT: str = "%Y%m%d-%H%M%S"

#: 摘要格式（sha256 小写十六进制）：非空时必须合法，避免把垃圾写进清单。
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# ================================================================ 错误


class ManifestError(RuntimeError):
    """manifest 相关错误的公共基类：`reason` 直接进 API `details.reason`。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}：{detail}" if detail else reason)


class ManifestCorrupt(ManifestError):
    """文件存在但读不出 JSON（备份重建的触发条件之一）。"""

    def __init__(self, detail: str = "") -> None:
        super().__init__("manifest_corrupt", detail)


class ManifestSchemaError(ManifestError):
    """JSON 可解析但结构不合附录 B.1（同样触发备份重建）。"""

    def __init__(self, detail: str = "") -> None:
        super().__init__("manifest_schema_mismatch", detail)


class LeaseError(ManifestError):
    """租约相关：`lease_held` / 目标版本不可用。"""


class TofuMismatch(ManifestError):
    """CfT 走 TOFU（§5.1）：同版本摘要变了 = 供应链风险，必须硬失败。"""

    def __init__(self, key: str, detail: str = "") -> None:
        super().__init__("tofu_mismatch", detail or f"{key} 的摘要与首次记录不一致")


# ================================================================ 时间


def now_iso() -> str:
    """本地时区的 ISO 时间戳（与附录 B.1 的 `2026-11-26T18:02:11+08:00` 同形）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ================================================================ 数据模型


@dataclass(frozen=True, slots=True)
class Lease:
    """一次任务对某个已安装版本的占用（§3.6）。

    至少要有 `task_id` 或 `instance_id` 之一；`acquired_at` 只用于诊断与
    「陈旧租约」排查（本版不做自动过期：任务结束时必须显式释放）。
    """

    task_id: str = ""
    instance_id: str = ""
    acquired_at: str = ""

    @property
    def id(self) -> str:
        """对外可见的租约标识（`types.BrowserRecord.leases` 用它）。"""
        if self.task_id:
            return f"task:{self.task_id}"
        return f"instance:{self.instance_id}" if self.instance_id else "unknown"

    def to_dict(self) -> dict[str, str]:
        return {
            "task_id": self.task_id,
            "instance_id": self.instance_id,
            "acquired_at": self.acquired_at,
        }

    @classmethod
    def from_dict(cls, raw: object, where: str = "lease") -> "Lease":
        if not isinstance(raw, Mapping):
            raise ManifestSchemaError(f"{where} 必须是对象")
        task_id = _text(raw.get("task_id"), f"{where}.task_id", allow_empty=True)
        instance_id = _text(raw.get("instance_id"), f"{where}.instance_id", allow_empty=True)
        if not task_id and not instance_id:
            raise ManifestSchemaError(f"{where} 必须至少含 task_id 或 instance_id")
        acquired_at = _text(raw.get("acquired_at"), f"{where}.acquired_at", allow_empty=True)
        return cls(task_id=task_id, instance_id=instance_id, acquired_at=acquired_at)


@dataclass(frozen=True, slots=True)
class InstallRecord:
    """manifest `installs[]` 的一条（附录 B.1）。

    `path` 是**相对 `browsers/` 的路径**；`leases` 用 `Lease` 对象而不是字符串，
    便于「按 task 释放」和 API 展示。
    """

    version: str
    path: str
    browser_version: str | None = None
    source: str = bp.SOURCE_MANAGED
    sha256: str = ""
    size_bytes: int = 0
    installed_at: str = ""
    verified_at: str = ""
    status: str = STATUS_OK
    leases: tuple[Lease, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK

    def to_dict(self) -> dict[str, object]:
        """严格按附录 B.1 的字段顺序输出。"""
        return {
            "version": self.version,
            "browser_version": self.browser_version,
            "source": self.source,
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "installed_at": self.installed_at,
            "verified_at": self.verified_at,
            "status": self.status,
            "leases": [lease.to_dict() for lease in self.leases],
        }

    def abs_path(self, browsers_root: str | os.PathLike[str]) -> Path:
        """相对路径 → 绝对路径；逃逸（绝对路径 / `..`）直接判损坏。"""
        relative = Path(self.path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ManifestSchemaError(f"安装路径必须是 browsers/ 下的相对路径：{self.path!r}")
        return Path(browsers_root) / relative

    def to_browser_record(self) -> bp.BrowserRecord:
        """转成对外契约（API/status 用；租约降维成标识串）。"""
        return bp.BrowserRecord(
            version=self.version,
            path=self.path,
            browser_version=self.browser_version,
            source=self.source,
            sha256=self.sha256,
            size_bytes=self.size_bytes,
            installed_at=self.installed_at,
            verified_at=self.verified_at,
            status=self.status,
            leases=tuple(lease.id for lease in self.leases),
        )

    @classmethod
    def from_dict(cls, raw: object, where: str = "install") -> "InstallRecord":
        if not isinstance(raw, Mapping):
            raise ManifestSchemaError(f"{where} 必须是对象")

        version = _text(raw.get("version"), f"{where}.version")
        path = _text(raw.get("path"), f"{where}.path")
        relative = Path(path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ManifestSchemaError(f"{where}.path 必须是包内相对路径：{path!r}")

        source = _text(raw.get("source"), f"{where}.source")
        if source not in bp.SOURCES:
            raise ManifestSchemaError(f"{where}.source 非法：{source!r}")

        status = _text(raw.get("status", STATUS_OK), f"{where}.status")
        if status not in STATUSES:
            raise ManifestSchemaError(f"{where}.status 非法：{status!r}")

        browser_version = raw.get("browser_version")
        if browser_version is not None and not isinstance(browser_version, str):
            raise ManifestSchemaError(f"{where}.browser_version 必须是字符串或 null")

        sha256 = _text(raw.get("sha256", ""), f"{where}.sha256", allow_empty=True)
        if sha256 and not _SHA256_RE.match(sha256.lower()):
            raise ManifestSchemaError(f"{where}.sha256 不是合法摘要：{sha256!r}")
        sha256 = sha256.lower()
        size_bytes = raw.get("size_bytes", 0)
        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0:
            raise ManifestSchemaError(f"{where}.size_bytes 必须是非负整数")

        installed_at = _text(raw.get("installed_at", ""), f"{where}.installed_at", allow_empty=True)
        verified_at = _text(raw.get("verified_at", ""), f"{where}.verified_at", allow_empty=True)

        raw_leases = raw.get("leases", [])
        if not isinstance(raw_leases, list):
            raise ManifestSchemaError(f"{where}.leases 必须是数组")
        leases = tuple(
            Lease.from_dict(item, f"{where}.leases[{index}]")
            for index, item in enumerate(raw_leases)
        )

        return cls(
            version=version,
            path=path,
            browser_version=browser_version,
            source=source,
            sha256=sha256,
            size_bytes=size_bytes,
            installed_at=installed_at,
            verified_at=verified_at,
            status=status,
            leases=leases,
        )


@dataclass(frozen=True, slots=True)
class EngineManifest:
    """一个引擎的清单小节（mutable-ish：所有改动都返回新对象）。"""

    engine: str
    selected: str | None = None
    installs: tuple[InstallRecord, ...] = ()

    def find(self, version: str) -> InstallRecord | None:
        for record in self.installs:
            if record.version == version:
                return record
        return None

    def highest(self) -> InstallRecord | None:
        """已装的最高版本（§3.6：pinned 为空且未「设为当前」时用它）。"""
        usable = [record for record in self.installs if record.ok]
        if not usable:
            return None
        return sorted(usable, key=lambda record: resolve_mod.version_key(record.version))[0]

    def to_dict(self) -> dict[str, object]:
        return {
            "selected": self.selected,
            "installs": [record.to_dict() for record in self.installs],
        }

    @classmethod
    def from_dict(cls, engine: str, raw: object, where: str = "engine") -> "EngineManifest":
        if not isinstance(raw, Mapping):
            raise ManifestSchemaError(f"{where} 必须是对象")

        selected = raw.get("selected")
        if selected is not None and not isinstance(selected, str):
            raise ManifestSchemaError(f"{where}.selected 必须是字符串或 null")

        raw_installs = raw.get("installs", [])
        if not isinstance(raw_installs, list):
            raise ManifestSchemaError(f"{where}.installs 必须是数组")

        installs: list[InstallRecord] = []
        seen: set[str] = set()
        for index, item in enumerate(raw_installs):
            record = InstallRecord.from_dict(item, f"{where}.installs[{index}]")
            if record.version in seen:
                raise ManifestSchemaError(f"{where} 出现重复版本：{record.version}")
            seen.add(record.version)
            installs.append(record)

        # selected 指向不存在的版本时按「未选中」处理：不因为一条陈旧指针
        # 把整份清单判死（元数据比二进制轻，但也没必要整份丢）。
        if selected is not None and selected not in seen:
            selected = None

        return cls(engine=engine, selected=selected, installs=tuple(installs))


@dataclass(frozen=True, slots=True)
class Manifest:
    """`browsers/manifest.json` 的内存形态（只由写动作替换，不原地改）。"""

    schema_version: int = SCHEMA_VERSION
    host: Mapping[str, str] = field(default_factory=dict)
    engines: Mapping[str, EngineManifest] = field(default_factory=dict)
    tofu_digests: Mapping[str, str] = field(default_factory=dict)
    updated_at: str = ""

    # -------------------------------------------------- 便捷访问

    def engine(self, engine: str) -> EngineManifest:
        """取引擎小节；不存在时返回空小节（读路径不写盘）。"""
        found = self.engines.get(engine)
        return found if found is not None else EngineManifest(engine=engine)

    def installs(self, engine: str) -> tuple[InstallRecord, ...]:
        return self.engine(engine).installs

    def to_dict(self) -> dict[str, object]:
        """严格按附录 B.1 的形状输出（engines 顺序固定，便于 diff）。"""
        engines: dict[str, object] = {}
        for name in bp.ENGINES:
            section = self.engines.get(name)
            engines[name] = (
                section.to_dict() if section is not None else {"selected": None, "installs": []}
            )
        for name, section in self.engines.items():
            if name not in engines:
                engines[name] = section.to_dict()
        return {
            "schema_version": self.schema_version,
            "host": dict(self.host),
            "engines": engines,
            "tofu_digests": dict(self.tofu_digests),
            "updated_at": self.updated_at,
        }


# ================================================================ 解析


def _text(
    value: object,
    where: str,
    *,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ManifestSchemaError(f"{where} 必须是字符串")
    if not allow_empty and not value.strip():
        raise ManifestSchemaError(f"{where} 不能为空")
    return value


def host_block(host: bp.HostInfo | None = None) -> dict[str, str]:
    """附录 B.1 的 `host` 小节（platform / arch / python）。"""
    info = host or bp.host_info()
    return {"platform": info.platform_name, "arch": info.arch, "python": info.python}


def empty(host: bp.HostInfo | None = None) -> Manifest:
    """空清单（首次启动/重建时用；不含任何时间戳，由写动作落 `updated_at`）。"""
    return Manifest(host=host_block(host))


def parse(data: object) -> Manifest:
    """把解析好的 JSON 校验成 `Manifest`；结构不合附录 B.1 抛 schema 错误。"""
    if not isinstance(data, Mapping):
        raise ManifestSchemaError("manifest 根节点必须是对象")

    schema_version = data.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != SCHEMA_VERSION
    ):
        raise ManifestSchemaError(
            f"schema_version 必须是 {SCHEMA_VERSION}（读到 {schema_version!r}）"
        )

    raw_host = data.get("host", {})
    if not isinstance(raw_host, Mapping):
        raise ManifestSchemaError("host 必须是对象")
    host: dict[str, str] = {}
    for key, value in raw_host.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ManifestSchemaError("host 的键值必须都是字符串")
        host[key] = value

    raw_engines = data.get("engines", {})
    if not isinstance(raw_engines, Mapping):
        raise ManifestSchemaError("engines 必须是对象")
    engines: dict[str, EngineManifest] = {}
    for name, raw_section in raw_engines.items():
        if name not in bp.ENGINES:
            raise ManifestSchemaError(f"engines 出现未知引擎：{name!r}")
        engines[name] = EngineManifest.from_dict(name, raw_section, f"engines.{name}")

    raw_tofu = data.get("tofu_digests", {})
    if not isinstance(raw_tofu, Mapping):
        raise ManifestSchemaError("tofu_digests 必须是对象")
    tofu: dict[str, str] = {}
    for key, value in raw_tofu.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ManifestSchemaError("tofu_digests 的键值必须都是字符串")
        tofu[key] = value

    updated_at = data.get("updated_at", "")
    if not isinstance(updated_at, str):
        raise ManifestSchemaError("updated_at 必须是字符串")

    return Manifest(
        schema_version=SCHEMA_VERSION,
        host=host,
        engines=engines,
        tofu_digests=tofu,
        updated_at=updated_at,
    )


# ================================================================ 路径


def runtime_root(root: str | os.PathLike[str] | None = None) -> Path:
    """运行期根目录：显式 `root` 优先，否则 `libs.logtools.RUNNING_PATH`（C5）。"""
    if root is not None:
        return Path(root)
    from libs import logtools

    return Path(logtools.RUNNING_PATH)


def browsers_dir(root: str | os.PathLike[str] | None = None) -> Path:
    """`<运行期目录>/browsers`（§3.5）。"""
    base = Path(root) if root is not None else runtime_root()
    if base.name == BROWSERS_DIR_NAME:
        return base
    return base / BROWSERS_DIR_NAME


def manifest_path(browsers_root: str | os.PathLike[str]) -> Path:
    """`<runtime>/browsers` → `manifest.json`。

    本模块所有 IO 入口的参数都是**`browsers/` 目录本身**（不是运行期根）：
    从运行期根换算是 `browsers_dir()` 的职责，混用两个口径最容易出现
    `browsers/browsers/manifest.json` 这种路径。
    """
    path = Path(browsers_root)
    if path.name == MANIFEST_FILE:
        return path
    return path / MANIFEST_FILE


def downloads_dir(browsers_root: str | os.PathLike[str]) -> Path:
    return Path(browsers_root) / DOWNLOADS_DIR_NAME


def install_lock_path(browsers_root: str | os.PathLike[str]) -> Path:
    """安装互斥锁文件（§3.5 / §5.5）。"""
    return Path(browsers_root) / INSTALL_LOCK_FILE


def write_lock_path(browsers_root: str | os.PathLike[str]) -> Path:
    """manifest 写锁文件：把「读-改-写」串行化（多进程并发登记不丢记录）。"""
    return Path(browsers_root) / MANIFEST_LOCK_FILE


def install_lock(
    target: str | os.PathLike[str],
    *,
    timeout: float = 0.0,
) -> lock_mod.FileLock:
    """安装互斥锁：默认 `timeout=0`（抢不到立刻抛 `LockBusy` → `queue_full`）。"""
    return lock_mod.FileLock(install_lock_path(target), timeout=timeout)


def write_lock(
    target: str | os.PathLike[str],
    *,
    timeout: float = DEFAULT_WRITE_LOCK_TIMEOUT,
) -> lock_mod.FileLock:
    return lock_mod.FileLock(write_lock_path(target), timeout=timeout)


# ================================================================ 读


def load_from_file(path: str | os.PathLike[str]) -> Manifest:
    """读一个具体文件；**只读，不写盘**。缺失返回空清单。"""
    target = Path(path)
    if not target.is_file():
        return empty()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestCorrupt(f"{target} 无法解析：{exc}") from exc
    return parse(raw)


def load(target: str | os.PathLike[str]) -> Manifest:
    """读 `browsers/manifest.json`（读路径：不创建目录、不写文件）。

    缺失 → 空清单（首次启动的正常状态）；坏文件 → `ManifestCorrupt`；
    结构不合 schema → `ManifestSchemaError`。两者都交给写动作去备份重建。
    """
    return load_from_file(manifest_path(target))


# ================================================================ 写（原子）


def _fsync_dir(directory: Path) -> None:
    """目录 fsync：让 `os.replace` 的结果落盘（POSIX 语义，Windows 跳过）。"""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write(manifest: Manifest, target: str | os.PathLike[str]) -> Path:
    """原子写：`tmp-<pid>` → `fsync` → `os.replace` → 目录 fsync（§3.5）。

    失败时删掉临时文件并原样抛出：**目标文件保持旧版本**（不会出现半份清单）。
    """
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / MANIFEST_FILE
    tmp = directory / TMP_TEMPLATE.format(pid=os.getpid())
    payload = json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, final)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(directory)
    return final


def corrupt_backup_path(
    target: str | os.PathLike[str],
    *,
    now: datetime | None = None,
) -> Path:
    """算一个不冲突的 `manifest.corrupt-<ts>.json` 路径（同一秒多次损坏加序号）。"""
    directory = Path(target)
    stamp = (now or datetime.now()).astimezone().strftime(_TS_FORMAT)
    candidate = directory / f"{CORRUPT_PREFIX}{stamp}.json"
    index = 1
    while candidate.exists():
        candidate = directory / f"{CORRUPT_PREFIX}{stamp}-{index}.json"
        index += 1
    return candidate


def backup_corrupt(
    target: str | os.PathLike[str],
    *,
    now: datetime | None = None,
) -> Path | None:
    """把损坏的 manifest 改名留档（`os.replace`，原子）；没有文件时返回 None。

    只搬元数据文件，**不动任何二进制目录**（§3.5）。
    """
    source = manifest_path(target)
    if not source.is_file():
        return None
    backup = corrupt_backup_path(target, now=now)
    backup.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, backup)
    _fsync_dir(backup.parent)
    return backup


def load_or_rebuild(target: str | os.PathLike[str]) -> Manifest:
    """**写动作专用**：坏清单留档后返回空清单；正常清单原样返回。

    注意：本函数可能在坏文件时写盘（改名备份），因此**不允许**出现在启动/
    状态读取路径上——那些路径只能调 `load()`（§3.5「读路径绝不写」）。
    重建后的空清单由调用方的 `write()` / `mutate()` 落盘。
    """
    try:
        return load(target)
    except ManifestError as exc:
        target_path = manifest_path(target)
        if not target_path.exists():
            # 竞态：读到坏内容后文件被删/改名，按空清单处理即可。
            return empty()
        backup_corrupt(target)
        manifest = empty()
        # 记一条可诊断的 updated_at；真正落盘由调用方完成。
        return replace(manifest, updated_at=now_iso())


def repair(
    target: str | os.PathLike[str],
    *,
    host: bp.HostInfo | None = None,
    now: datetime | None = None,
) -> Path:
    """显式修复：备份损坏文件 + 写一份空清单（CLI `--browser-verify` 的兜底）。"""
    backup_corrupt(target, now=now)
    fresh = replace(empty(host), updated_at=now_iso())
    return write(fresh, target)


def mutate(
    target: str | os.PathLike[str],
    mutator: Callable[[Manifest], Manifest],
    *,
    timeout: float = DEFAULT_WRITE_LOCK_TIMEOUT,
) -> Manifest:
    """在 `manifest.lock` 内完成「重新读 → 改 → 原子写」，返回落盘后的清单。

    并发语义：多进程各自 mutate 时串行执行，后写的能看到先写的（不会丢记录）。
    抢不到写锁抛 `lock.LockBusy`（reason=`install_in_progress`）。
    """
    with write_lock(target, timeout=timeout):
        current = load_or_rebuild(target)
        updated = mutator(current)
        if not isinstance(updated, Manifest):
            raise TypeError(f"mutator 必须返回 Manifest，实际 {type(updated)!r}")
        stamped = replace(updated, updated_at=now_iso())
        write(stamped, target)
        return stamped


# ================================================================ 查询


def find_install(manifest: Manifest, engine: str, version: str) -> InstallRecord | None:
    return manifest.engine(engine).find(version)


def highest_install(manifest: Manifest, engine: str) -> InstallRecord | None:
    return manifest.engine(engine).highest()


def resolve_version(
    manifest: Manifest,
    engine: str,
    pinned: str | None = None,
) -> str:
    """按 §3.6 决定「这次用哪个版本」：钉版 > 已设为当前 > 已装最高版本。

    失败 reason 复用 §7.2 词表：`version_not_installed` / `browser_not_installed`
    / `browser_broken`。本函数是**只读**的。
    """
    section = manifest.engine(engine)

    if pinned:
        record = section.find(pinned)
        if record is None:
            raise ManifestError(
                "version_not_installed",
                f"{engine} 已钉版 {pinned} 但未安装；请安装该版本或清空 browserPinnedVersion",
            )
        if not record.ok:
            raise ManifestError("browser_broken", f"{engine} {pinned} 状态为 {record.status}")
        return pinned

    if section.selected:
        record = section.find(section.selected)
        if record is not None and record.ok:
            return section.selected

    record = section.highest()
    if record is None:
        raise ManifestError("browser_not_installed", f"{engine} 没有任何可用安装")
    return record.version


def has_lease(manifest: Manifest, engine: str, version: str) -> bool:
    record = find_install(manifest, engine, version)
    return bool(record and record.leases)


def leases_for(manifest: Manifest, engine: str, version: str) -> tuple[Lease, ...]:
    record = find_install(manifest, engine, version)
    return record.leases if record is not None else ()


def tofu_digest(manifest: Manifest, key: str) -> str | None:
    return manifest.tofu_digests.get(key)


def browser_records(manifest: Manifest, engine: str) -> tuple[bp.BrowserRecord, ...]:
    """对外契约视图（API/status 用）。"""
    return tuple(record.to_browser_record() for record in manifest.installs(engine))


def engine_status(manifest: Manifest, engine: str) -> bp.EngineStatus:
    """一个引擎的清单视图（`status()` / `GET /api/v1/browsers` 的数据源）。"""
    section = manifest.engine(engine)
    return bp.EngineStatus(
        engine=engine,
        selected=section.selected,
        installs=browser_records(manifest, engine),
    )


# ================================================================ 变更（纯函数）


def _with_engine(manifest: Manifest, section: EngineManifest) -> Manifest:
    engines = dict(manifest.engines)
    engines[section.engine] = section
    return replace(manifest, engines=engines)


def _require_record(manifest: Manifest, engine: str, version: str) -> InstallRecord:
    record = find_install(manifest, engine, version)
    if record is None:
        raise ManifestError("version_not_installed", f"{engine} {version} 不在清单里")
    return record


def _replace_record(section: EngineManifest, record: InstallRecord) -> EngineManifest:
    installs = tuple(
        record if existing.version == record.version else existing
        for existing in section.installs
    )
    return replace(section, installs=installs)


def add_install(
    manifest: Manifest,
    engine: str,
    record: InstallRecord,
    *,
    now: str | None = None,
) -> Manifest:
    """登记一条安装（同版本按覆盖处理）；**不切换 `selected`**（§3.6）。

    同版本覆盖 = 以传入记录为准（租约是否保留由调用方决定：重装时通常传
    `leases=()`，但若旧记录仍有租约，调用方应先查 `has_lease` 再决定）。
    """
    section = manifest.engine(engine)
    if section.find(record.version) is not None:
        updated = _replace_record(section, record)
    else:
        updated = replace(section, installs=(*section.installs, record))
    return replace(_with_engine(manifest, updated), updated_at=now or now_iso())


def mark_verified(
    manifest: Manifest,
    engine: str,
    version: str,
    *,
    status: str = STATUS_OK,
    now: str | None = None,
) -> Manifest:
    """verify 动作：更新 `status` 与 `verified_at`（§5.2 的 probing 结果）。"""
    if status not in STATUSES:
        raise ManifestError("internal_error", f"未知状态：{status!r}")
    section = manifest.engine(engine)
    record = _require_record(manifest, engine, version)
    stamped = now or now_iso()
    updated = _replace_record(
        section, replace(record, status=status, verified_at=stamped)
    )
    return replace(_with_engine(manifest, updated), updated_at=stamped)


def remove_install(
    manifest: Manifest,
    engine: str,
    version: str,
    *,
    force: bool = False,
    now: str | None = None,
) -> Manifest:
    """forget 动作：只删清单记录；有租约时拒绝（`lease_held`）。

    **不删任何文件**：二进制目录的清理由调用方（install.forget）在清单提交后做，
    且必须遵循「无 lease 且非当前」的规则（§3.6）。
    """
    section = manifest.engine(engine)
    record = _require_record(manifest, engine, version)
    if record.leases and not force:
        holders = ", ".join(lease.id for lease in record.leases)
        raise LeaseError(
            "lease_held",
            f"{engine} {version} 仍有 {len(record.leases)} 条租约：{holders}",
        )
    installs = tuple(item for item in section.installs if item.version != version)
    selected = section.selected if section.selected != version else None
    updated = replace(section, installs=installs, selected=selected)
    return replace(_with_engine(manifest, updated), updated_at=now or now_iso())


def set_selected(
    manifest: Manifest,
    engine: str,
    version: str | None,
    *,
    now: str | None = None,
) -> Manifest:
    """「设为当前」按钮：只接受清单里 `status=ok` 的版本（§3.6）。"""
    section = manifest.engine(engine)
    if version is not None:
        record = _require_record(manifest, engine, version)
        if not record.ok:
            raise ManifestError("browser_broken", f"{engine} {version} 状态为 {record.status}")
    return replace(
        _with_engine(manifest, replace(section, selected=version)),
        updated_at=now or now_iso(),
    )


def acquire_lease(
    manifest: Manifest,
    engine: str,
    version: str,
    *,
    task_id: str = "",
    instance_id: str = "",
    now: str | None = None,
) -> Manifest:
    """任务启动时加租约（§3.6）；同一任务重复加租约是幂等的。"""
    if not task_id and not instance_id:
        raise LeaseError("internal_error", "租约必须带 task_id 或 instance_id")
    record = _require_record(manifest, engine, version)
    if not record.ok:
        raise ManifestError("browser_broken", f"{engine} {version} 状态为 {record.status}")

    existing = {(lease.task_id, lease.instance_id) for lease in record.leases}
    if (task_id, instance_id) in existing:
        return manifest

    lease = Lease(task_id=task_id, instance_id=instance_id, acquired_at=now or now_iso())
    section = manifest.engine(engine)
    updated = _replace_record(
        section, replace(record, leases=(*record.leases, lease))
    )
    return replace(_with_engine(manifest, updated), updated_at=now or now_iso())


def release_lease(
    manifest: Manifest,
    engine: str,
    version: str,
    *,
    task_id: str | None = None,
    instance_id: str | None = None,
    all_leases: bool = False,
    now: str | None = None,
) -> Manifest:
    """任务结束时释放租约；没匹配到也返回原清单（幂等，不报错）。

    默认必须给出 `task_id` 或 `instance_id`（避免「参数漏传 = 清空所有租约」
    把别人正在跑的任务锁删掉）；确实要清空时显式传 `all_leases=True`。
    """
    if task_id is None and instance_id is None and not all_leases:
        raise LeaseError("internal_error", "释放租约必须指定 task_id / instance_id 或 all_leases=True")

    record = find_install(manifest, engine, version)
    if record is None or not record.leases:
        return manifest

    def matched(lease: Lease) -> bool:
        if task_id is not None and lease.task_id != task_id:
            return False
        if instance_id is not None and lease.instance_id != instance_id:
            return False
        return True

    remaining = tuple(lease for lease in record.leases if not matched(lease))
    if len(remaining) == len(record.leases):
        return manifest
    section = manifest.engine(engine)
    updated = _replace_record(section, replace(record, leases=remaining))
    return replace(_with_engine(manifest, updated), updated_at=now or now_iso())


def record_tofu(
    manifest: Manifest,
    key: str,
    digest: str,
    *,
    now: str | None = None,
) -> Manifest:
    """CfT TOFU（§5.1）：首次写摘要；同 key 摘要变了必须硬失败。"""
    if not key.strip() or not digest.strip():
        raise ManifestError("internal_error", "TOFU 的 key/digest 不能为空")
    current = manifest.tofu_digests.get(key)
    if current is not None:
        if current != digest:
            raise TofuMismatch(key, f"{key}: 首次 {current} ≠ 本次 {digest}")
        return manifest
    digests = dict(manifest.tofu_digests)
    digests[key] = digest
    return replace(manifest, tofu_digests=digests, updated_at=now or now_iso())
