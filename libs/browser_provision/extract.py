"""zip 安全解压（计划书 §5.3）。

解压是最容易被忽视的攻击面：一个「浏览器安装包」如果是可被替换的镜像产物，
恶意 zip 用 zip-slip 就能写出 `<runtime>/browsers` 甚至家目录。本模块把 §5.3
的四条硬规则逐条实现，且**先校验后落盘**（`inspect_zip` 可在 precheck 阶段跑）：

1. 拒绝绝对路径、盘符、`..`（zip-slip）——名字先归一再判断；
2. 拒绝符号链接/硬链接/设备文件等非普通条目（`external_attr` 的高 16 位是模式）；
3. 条目数上限（默认 200,000）与解压后总大小上限（默认 1.5GB，防 zip bomb），
   `inspect` 与解压过程各查一次（防止头里的 size 撒谎）；
4. 可执行位：POSIX 按 zip 的 `external_attr` 还原；缺省再对主可执行文件补 `0o755`
   （Playwright 的 zip 在部分构建里不带权限位）。

另外两条工程约束：

- **原子替换目录**：先解到 `<target>.tmp-<pid>`，成功后 `os.replace`（同盘 rename）；
  失败一律 `rmtree` 临时目录，不留半成品；
- **目标必须在允许的根内**：`within=<runtime>/browsers` 时用 `is_relative_to` 断言
  （§5.3 最后一条），防止上游拼错路径把包解到别处。
"""

from __future__ import annotations

import os
import shutil
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import errors

__all__ = [
    "DEFAULT_EXECUTABLE_MODE",
    "MAX_ENTRIES",
    "MAX_TOTAL_BYTES",
    "ExtractResult",
    "ZipSummary",
    "extract",
    "inspect_zip",
]

#: 条目数上限（§5.3）：Chromium 完整构建也只有几万条。
MAX_ENTRIES: int = 200_000

#: 解压后总大小上限（§5.3）：默认 1.5GB（单引擎解压后 ≤ 1.2GB，留余量）。
MAX_TOTAL_BYTES: int = 1_500 * 1024 * 1024

#: 主可执行文件缺省权限（§5.3：zip 没带权限位时补 0o755）。
DEFAULT_EXECUTABLE_MODE: int = 0o755

#: 普通文件缺省权限：至少保证属主可读写（解压出来的东西用户要能删）。
DEFAULT_FILE_MODE: int = 0o600

#: 拷贝块大小（解压时按块累计，及时触发大小上限）。
_CHUNK_SIZE: int = 1024 * 1024

_REGULAR_MODES = (stat.S_IFREG,)


@dataclass(frozen=True, slots=True)
class ZipSummary:
    """`inspect_zip` 的结果（precheck 用：先知道要付多少磁盘与条目）。"""

    entries: int
    total_bytes: int
    top_level: str | None


@dataclass(frozen=True, slots=True)
class ExtractResult:
    """解压完成；`root` 是最终目录（临时目录已 rename 掉）。"""

    root: Path
    entries: int
    total_bytes: int
    top_level: str | None


def _fail(reason: str, detail: str) -> errors.ExtractError:
    return errors.ExtractError(detail, reason=reason)


def member_parts(name: str) -> tuple[str, ...]:
    """zip 条目名 → 安全相对路径分段；非法（绝对/盘符/..）抛 `zip_slip`。"""
    raw = name.replace("\\", "/").strip()
    if not raw:
        return ()
    if raw.startswith("/"):
        raise _fail("zip_slip", f"条目是绝对路径：{name!r}")
    if len(raw) >= 2 and raw[1] == ":":
        raise _fail("zip_slip", f"条目带盘符：{name!r}")
    parts = tuple(part for part in raw.split("/") if part not in {"", "."})
    if any(part == ".." for part in parts):
        raise _fail("zip_slip", f"条目包含 ..：{name!r}")
    return parts


def _entry_mode(info: zipfile.ZipInfo) -> int:
    """`external_attr` 高 16 位是 Unix 模式；Windows 打的包这里是 0。"""
    return (info.external_attr >> 16) & 0xFFFF


def _check_entry_type(info: zipfile.ZipInfo, where: str) -> None:
    mode = _entry_mode(info)
    if mode == 0:
        return  # Windows 打包：没有类型位，按普通文件处理
    file_type = stat.S_IFMT(mode)
    if file_type == stat.S_IFDIR or file_type in _REGULAR_MODES:
        return
    kind = "符号链接" if file_type == stat.S_IFLNK else f"特殊条目（mode={mode:o}）"
    raise _fail("unsafe_entry", f"{where} 是{kind}，拒绝解压")


def inspect_zip(
    zip_path: str | os.PathLike[str],
    *,
    max_entries: int = MAX_ENTRIES,
    max_total_bytes: int = MAX_TOTAL_BYTES,
) -> ZipSummary:
    """只读检查：条目名合法性、条目数、解压后总大小、唯一顶层目录。"""
    path = Path(zip_path)
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except FileNotFoundError as exc:
        raise errors.ExtractError(f"压缩包不存在：{path}", reason="artifact_missing") from exc
    except (zipfile.BadZipFile, OSError) as exc:
        raise errors.ExtractError(f"不是合法 zip：{exc}") from exc

    if len(infos) > max_entries:
        raise _fail(
            "limit_exceeded",
            f"条目数 {len(infos)} 超过上限 {max_entries}",
        )

    total = 0
    tops: set[str] = set()
    for index, info in enumerate(infos):
        parts = member_parts(info.filename)
        _check_entry_type(info, f"entries[{index}] {info.filename!r}")
        if not parts:
            continue
        tops.add(parts[0])
        if not info.is_dir():
            total += max(info.file_size, 0)
    if total > max_total_bytes:
        raise _fail(
            "limit_exceeded",
            f"解压后 {total} 字节超过上限 {max_total_bytes}",
        )
    return ZipSummary(
        entries=len(infos),
        total_bytes=total,
        top_level=next(iter(tops)) if len(tops) == 1 else None,
    )


def _check_within(target: Path, within: Path | None) -> None:
    if within is None:
        return
    root = Path(within).resolve()
    resolved = target.resolve()
    if not resolved.is_relative_to(root):
        raise _fail("unsafe_target", f"解压目标 {resolved} 不在允许的根 {root} 内")


def _apply_mode(destination: Path, info: zipfile.ZipInfo) -> None:
    if os.name == "nt":
        return  # Windows 上没有 POSIX 权限位可言
    mode = _entry_mode(info) & 0o777
    if mode:
        os.chmod(destination, mode | DEFAULT_FILE_MODE)
    else:
        os.chmod(destination, 0o644)


def _ensure_executable(root: Path, relative: str) -> None:
    """主可执行文件兜底补执行位（§5.3：zip 缺省权限位时）。"""
    if not relative:
        return
    candidate = root / relative
    if not candidate.is_file() or os.name == "nt":
        return
    if not os.access(candidate, os.X_OK):
        os.chmod(candidate, DEFAULT_EXECUTABLE_MODE)


def extract(
    zip_path: str | os.PathLike[str],
    target: str | os.PathLike[str],
    *,
    within: str | os.PathLike[str] | None = None,
    strip_top_dir: bool = False,
    executables: tuple[str, ...] = (),
    max_entries: int = MAX_ENTRIES,
    max_total_bytes: int = MAX_TOTAL_BYTES,
    replace: bool = False,
) -> ExtractResult:
    """安全解压到 `target`（先 tmp 再原子替换）。

    参数：
        within：允许的根目录（生产传 `<runtime>/browsers`）。
        strip_top_dir：压缩包只有一个顶层目录时是否剥掉（Playwright/CfT 官方包
            的顶层目录属于 `exe_relpath` 的一部分，生成 lock 表时应写 false）。
        executables：需要保证可执行的相对路径（解压后的路径）。
        replace：目标已存在时是否覆盖（默认拒绝，避免误删已登记安装）。

    异常：
        `errors.ExtractError`：reason ∈ {zip_slip, unsafe_entry, limit_exceeded,
        unsafe_target, target_exists, extract_failed}。
    """
    archive_path = Path(zip_path)
    target_path = Path(target)
    _check_within(target_path, Path(within) if within is not None else None)
    summary = inspect_zip(
        archive_path,
        max_entries=max_entries,
        max_total_bytes=max_total_bytes,
    )

    if target_path.exists():
        if not replace:
            raise _fail("target_exists", f"目标目录已存在：{target_path}")
        if target_path.is_dir():
            shutil.rmtree(target_path)
        else:
            target_path.unlink()

    tmp = Path(str(target_path) + f".tmp-{os.getpid()}")
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    strip = summary.top_level if strip_top_dir else None
    entries = 0
    written = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                parts = member_parts(info.filename)
                if strip is not None and parts and parts[0] == strip:
                    parts = parts[1:]
                if not parts:
                    continue
                destination = tmp.joinpath(*parts)
                if info.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                _check_entry_type(info, info.filename)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(destination, "wb") as sink:
                    while True:
                        chunk = source.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > max_total_bytes:
                            raise _fail(
                                "limit_exceeded",
                                f"解压后超过上限 {max_total_bytes} 字节（疑似 zip bomb）",
                            )
                        sink.write(chunk)
                _apply_mode(destination, info)
                entries += 1
        for relative in executables:
            _ensure_executable(tmp, relative)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, target_path)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise

    return ExtractResult(
        root=target_path,
        entries=entries,
        total_bytes=written,
        top_level=strip,
    )
