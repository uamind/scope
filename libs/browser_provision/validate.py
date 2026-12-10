"""八道闸门（计划书 §4.3）：把「路径存在」升级成「真的能用」。

顺序固定、先便宜后昂贵（读 4 字节 < stat < 读头 < fork）：

| # | 闸门 | 判定 | 淘汰？ |
|---|---|---|---|
| ① | 存在且是普通文件 | 解析真实路径后 `is_file` | 是（`not_found`） |
| ② | 可执行 | POSIX x-bit；Windows `.exe` | 是（`not_executable`） |
| ③ | 魔数 | Mach-O / PE / ELF 与宿主平台一致 | 是（`bad_magic`） |
| ④ | 架构 | 解析头里的 CPU 与宿主归一比较 | **否**（降权；只剩真跑不了的组合淘汰） |
| ⑤ | 目录权限 | 所在目录不得 world-writable；/tmp 一律拒绝 | 是（`world_writable`） |
| ⑥ | 隔离位（macOS） | `com.apple.quarantine` 有值 | 否（告警；`strict=True` 才淘汰） |
| ⑦ | 版本可读 | win32 先读 PE 元数据，回落 `--version` 5s 超时 + 正则解析 | 是（`version_unparsable`） |
| ⑧ | 真启动（可选） | 注入探针（T2 接 `browser_readiness`） | 是（`probe_failed`） |

设计口径（计划书 §4.3 原文 + 本实现的取舍）：

- ①②③⑤ 纯本地、不启进程，**默认全跑**；④ 只读文件头，同样算本地；
- ⑦ 只在「候选被选中」时跑（一台机器装 5 个浏览器不该 fork 5 次）：
  `validate_candidates` 默认 `include_version=False`，选中后再调 `validate_version`；
- ⑧ 默认在「安装完成后」与「用户点测试」时跑：本模块只给接口与注入点，
  `prober=None` 时就是 no-op（`check_probe` 返回 ok + 「预留」说明）；
- **④ 的淘汰边界**：计划书的「`arch_mismatch` 降权不淘汰」指的是 Rosetta 这类
  「能跑但慢」的组合；`arm64` 二进制丢到 `x86_64` 宿主上是真跑不了，必须淘汰，
  否则会把一个必然失败的候选选成当前内核；
- **③ 接受 `#!` 脚本**：Linux 的 `/usr/bin/google-chrome`、snap/flatpak 导出都是
  shell 包装器（真正的 ELF 在 `/opt/google/chrome/chrome`）。把包装器判成
  `bad_magic` 会让最常见的安装方式全部误杀。Windows 上不接受脚本；
- **⑥ 默认不淘汰**：官方签名/公证过的 Chrome 带隔离位仍能启动，直接淘汰会让
  「使用我的 Chrome」在真机上永远失败（计划书 R8 也只要求「提示」）；需要严格
  语义的调用方（例如校验手工下载的构建）传 `strict_quarantine=True`；
- 判定函数都**接受注入的外部查询**（`runner` / `reader` / `prober`），否则
  ⑦⑧ 在单测里只能真的 fork 浏览器，而 ⑥ 只能依赖真实 xattr；
- **Windows 上版本号优先读 PE 元数据**（真机事实）：Chrome 有单例机制，浏览器
  已经开着时 `chrome.exe --version` 只回一句「正在现有的浏览器会话中打开。」
  （exit=0，但没有版本号），闸门⑦会把一个完全正常的浏览器判成
  `version_unparsable`——Windows 用户几乎总是开着 Chrome，所以这不是偶发路径。
  因此 win32 上先读 `VS_FIXEDFILEINFO`（`read_windows_file_version`：ctypes 调
  `version.dll`，纯本地、零 spawn），读不到才回落 `--version` 子进程；
  其它平台的行为逐字不变。
"""

from __future__ import annotations

import os
import re
import stat
import struct
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from . import types as bp

__all__ = [
    "DEFAULT_GATES",
    "DEFAULT_VERSION_TIMEOUT",
    "GATE_ARCH",
    "GATE_DIR_PERMS",
    "GATE_EXECUTABLE",
    "GATE_EXISTS",
    "GATE_MAGIC",
    "GATE_ORDER",
    "GATE_PROBE",
    "GATE_QUARANTINE",
    "GATE_VERSION",
    "REFUSED_TEMP_DIRS",
    "FileVersionReader",
    "GateResult",
    "Prober",
    "QuarantineReader",
    "VersionRunner",
    "read_windows_file_version",
    "check_arch",
    "check_dir_perms",
    "check_executable",
    "check_exists",
    "check_magic",
    "check_probe",
    "check_quarantine",
    "check_version",
    "validate_candidate",
    "validate_candidates",
    "validate_probe",
    "validate_version",
]

#: 闸门名（写进 detail/日志，便于对计划书 §4.3 表格逐条排查）。
GATE_EXISTS: str = "exists"
GATE_EXECUTABLE: str = "executable"
GATE_MAGIC: str = "magic"
GATE_ARCH: str = "arch"
GATE_DIR_PERMS: str = "dir_perms"
GATE_QUARANTINE: str = "quarantine"
GATE_VERSION: str = "version"
GATE_PROBE: str = "probe"

#: 固定顺序（§4.3）。改顺序等于改语义：便宜的闸门必须先跑。
GATE_ORDER: tuple[str, ...] = (
    GATE_EXISTS,
    GATE_EXECUTABLE,
    GATE_MAGIC,
    GATE_ARCH,
    GATE_DIR_PERMS,
    GATE_QUARANTINE,
    GATE_VERSION,
    GATE_PROBE,
)

#: 默认全跑的闸门（不含 ⑦ 版本与 ⑧ 真启动：一个要 fork，一个要注入）。
DEFAULT_GATES: tuple[str, ...] = (
    GATE_EXISTS,
    GATE_EXECUTABLE,
    GATE_MAGIC,
    GATE_ARCH,
    GATE_DIR_PERMS,
    GATE_QUARANTINE,
)

#: 版本探测签名：`path -> (returncode, stdout, stderr)`。
VersionRunner = Callable[[str], "tuple[int, str, str]"]
#: 隔离位读取签名：`path -> 属性值或 None`。
QuarantineReader = Callable[[str], "str | None"]
#: 真启动探针签名：`(engine, path) -> bool 或带 .ok 的结果对象`。
Prober = Callable[[str, str], "object"]

#: 版本号正则：Chrome `145.0.7632.46`、Firefox `146.0.1` 都在首个匹配里。
_VERSION_RE = re.compile(r"(\d+\.\d+(?:\.\d+){0,2})")

#: 版本探测硬超时（秒），§4.3 规定 5s。
DEFAULT_VERSION_TIMEOUT: float = 5.0

#: 拒绝的可执行位置（§2.3 C6：不下载可执行到临时目录）。
REFUSED_TEMP_DIRS: tuple[str, ...] = ("/tmp", "/private/tmp", "/var/tmp")

#: Mach-O 魔数（文件头前 4 字节，含大小端与 fat/64 位变体）。
_MACHO_MAGICS: frozenset[bytes] = frozenset(
    {
        b"\xcf\xfa\xed\xfe",  # 64-bit little endian
        b"\xfe\xed\xfa\xcf",  # 64-bit big endian
        b"\xce\xfa\xed\xfe",  # 32-bit little endian
        b"\xfe\xed\xfa\xce",  # 32-bit big endian
        b"\xca\xfe\xba\xbe",  # fat（universal）
        b"\xbe\xba\xfe\xca",  # fat（小端字节序）
        b"\xca\xfe\xba\xbf",  # fat64
    }
)

_PE_MAGIC: bytes = b"MZ"
_ELF_MAGIC: bytes = b"\x7fELF"
_SCRIPT_MAGIC: bytes = b"#!"

#: 平台 → 期望的二进制种类；不在表里的平台只要求「认得出来」。
_PLATFORM_BINARY: dict[str, str] = {"win32": "pe", "darwin": "macho", "linux": "elf"}
_BINARY_LABEL: dict[str, str] = {"pe": "Windows PE", "macho": "Mach-O", "elf": "ELF"}

#: ELF e_machine → 归一架构。
_ELF_MACHINES: dict[int, str] = {0x03: "x86", 0x3E: "x86_64", 0x28: "arm", 0xB7: "arm64"}
#: PE IMAGE_FILE_HEADER.Machine → 归一架构。
_PE_MACHINES: dict[int, str] = {
    0x014C: "x86",
    0x8664: "x86_64",
    0x01C0: "arm",
    0x01C4: "arm",
    0xAA64: "arm64",
}
#: Mach-O cputype → 归一架构。
_MACHO_CPUS: dict[int, str] = {
    0x00000007: "x86",
    0x01000007: "x86_64",
    0x0000000C: "arm",
    0x0100000C: "arm64",
}

#: 32 位构建在 64 位宿主上「能跑但降权」的宿主集合（WoW64 / multilib）。
_LEGACY_HOST_ARCHS: frozenset[str] = frozenset({"x86_64", "arm64"})


@dataclass(frozen=True, slots=True)
class GateResult:
    """单道闸门的结论。

    `ok=False` 表示**淘汰**；`downgraded=True` 表示「能用但排序靠后」；
    `warnings` 是「能用但要说一声」（例如 macOS 隔离位）。
    """

    ok: bool
    gate: str
    reason: str = bp.REASON_OK
    detail: str = ""
    version: str | None = None
    arch: str | None = None
    downgraded: bool = False
    warnings: tuple[str, ...] = ()


def _ok(
    gate: str,
    detail: str = "",
    *,
    version: str | None = None,
    arch: str | None = None,
    downgraded: bool = False,
    warnings: tuple[str, ...] = (),
) -> GateResult:
    """通过时的便捷构造（显式参数而不是 `**kwargs`：拼错字段要能被类型检查抓到）。"""
    return GateResult(
        ok=True,
        gate=gate,
        reason=bp.REASON_OK,
        detail=detail,
        version=version,
        arch=arch,
        downgraded=downgraded,
        warnings=warnings,
    )


def _fail(gate: str, reason: str, detail: str = "") -> GateResult:
    return GateResult(ok=False, gate=gate, reason=reason, detail=detail)


# ---------------------------------------------------------------- ① 存在


def check_exists(path: str) -> GateResult:
    """① 存在且是普通文件：先解析真实路径再判（符号链接允许指向普通文件）。"""
    try:
        real = os.path.realpath(path)
    except OSError as exc:  # 极端路径（超长/权限）按不存在处理
        return _fail(GATE_EXISTS, bp.REASON_NOT_FOUND, f"路径不可解析：{exc}")

    if not os.path.exists(real):
        return _fail(GATE_EXISTS, bp.REASON_NOT_FOUND, "文件不存在")
    if not os.path.isfile(real):
        return _fail(GATE_EXISTS, bp.REASON_NOT_FOUND, "不是普通文件（目录/设备/管道）")

    detail = ""
    if os.path.islink(path):
        detail = f"符号链接 -> {real}"
    return _ok(GATE_EXISTS, detail)


# ---------------------------------------------------------------- ② 可执行


def check_executable(path: str, platform_name: str) -> GateResult:
    """② 可执行：POSIX 看 x-bit，Windows 看 `.exe` 后缀。"""
    real = os.path.realpath(path)
    if platform_name == "win32":
        if real.lower().endswith(".exe"):
            return _ok(GATE_EXECUTABLE, "")
        return _fail(GATE_EXECUTABLE, bp.REASON_NOT_EXECUTABLE, "Windows 可执行文件必须是 .exe")

    if os.access(real, os.X_OK):
        return _ok(GATE_EXECUTABLE, "")
    return _fail(GATE_EXECUTABLE, bp.REASON_NOT_EXECUTABLE, "缺少执行权限（chmod +x）")


# ---------------------------------------------------------------- ③ 魔数


def _read_head(path: str, size: int = 4) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


def _binary_kind(head: bytes) -> str | None:
    """前 4 字节 → `pe` / `macho` / `elf` / `script`；认不出返回 None。"""
    if head.startswith(_PE_MAGIC):
        return "pe"
    if head.startswith(_ELF_MAGIC):
        return "elf"
    if head[:4] in _MACHO_MAGICS:
        return "macho"
    if head.startswith(_SCRIPT_MAGIC):
        return "script"
    return None


def check_magic(path: str, platform_name: str) -> GateResult:
    """③ 魔数与宿主平台一致（0 字节 → `bad_magic`；POSIX 接受 `#!` 包装器）。"""
    real = os.path.realpath(path)
    try:
        size = os.path.getsize(real)
    except OSError as exc:
        return _fail(GATE_MAGIC, bp.REASON_BAD_MAGIC, f"无法读取大小：{exc}")
    if size == 0:
        return _fail(GATE_MAGIC, bp.REASON_BAD_MAGIC, "空文件（0 字节）")

    head = _read_head(real)
    kind = _binary_kind(head)
    if kind is None:
        return _fail(
            GATE_MAGIC,
            bp.REASON_BAD_MAGIC,
            f"无法识别的文件头 {head.hex()}（既不是 PE/Mach-O/ELF 也不是脚本）",
        )
    if kind == "script":
        if platform_name == "win32":
            return _fail(GATE_MAGIC, bp.REASON_BAD_MAGIC, "Windows 上不能直接把脚本当浏览器")
        return _ok(GATE_MAGIC, "脚本包装器（真正的内核由它 exec）")

    expected = _PLATFORM_BINARY.get(platform_name)
    if expected is None:
        return _ok(GATE_MAGIC, f"{_BINARY_LABEL[kind]} 二进制（未登记平台，只判可识别）")
    if kind == expected:
        return _ok(GATE_MAGIC, "")
    return _fail(
        GATE_MAGIC,
        bp.REASON_BAD_MAGIC,
        f"{_BINARY_LABEL[kind]} 二进制在 {platform_name} 上无法运行",
    )


# ---------------------------------------------------------------- ④ 架构


def _elf_arch(path: str) -> str | None:
    with open(path, "rb") as handle:
        header = handle.read(20)
    if len(header) < 20 or not header.startswith(_ELF_MAGIC):
        return None
    endian = "<" if header[5] == 1 else ">"
    (machine,) = struct.unpack(f"{endian}H", header[18:20])
    return _ELF_MACHINES.get(machine)


def _pe_arch(path: str) -> str | None:
    with open(path, "rb") as handle:
        data = handle.read(0x40)
        if len(data) < 0x40 or not data.startswith(_PE_MAGIC):
            return None
        (offset,) = struct.unpack("<I", data[0x3C:0x40])
        handle.seek(offset)
        header = handle.read(6)
    if len(header) < 6 or header[:4] != b"PE\x00\x00":
        return None
    (machine,) = struct.unpack("<H", header[4:6])
    return _PE_MACHINES.get(machine)


def _macho_arch(path: str, host_arch: str = "") -> str | None:
    with open(path, "rb") as handle:
        head = handle.read(8)
        if len(head) < 8:
            return None
        magic = head[:4]
        if magic in {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}:
            # fat：nfat_arch 之后是 20 字节一组的 (cputype, cpusubtype, offset, size, align)
            (count,) = struct.unpack(">I", head[4:8])
            entries = handle.read(20 * max(count, 0))
        else:
            byte_order = ">" if magic in {b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"} else "<"
            (cputype,) = struct.unpack(f"{byte_order}I", head[4:8])
            return _MACHO_CPUS.get(cputype)

    archs: list[str] = []
    for index in range(len(entries) // 20):
        (cputype,) = struct.unpack(">I", entries[index * 20 : index * 20 + 4])
        arch = _MACHO_CPUS.get(cputype)
        if arch and arch not in archs:
            archs.append(arch)
    if not archs:
        return None
    if host_arch and host_arch in archs:  # universal 二进制优先报宿主架构
        return host_arch
    return archs[0]


def _binary_arch(path: str, host_arch: str = "") -> str | None:
    real = os.path.realpath(path)
    kind = _binary_kind(_read_head(real))
    try:
        if kind == "elf":
            return _elf_arch(real)
        if kind == "pe":
            return _pe_arch(real)
        if kind == "macho":
            return _macho_arch(real, host_arch)
    except (OSError, struct.error):
        return None
    return None


def check_arch(path: str, platform_name: str, host_arch: str) -> GateResult:
    """④ 架构与宿主归一比较：能跑但慢的降权，真跑不了的淘汰（见模块 docstring）。"""
    host = bp.normalize_arch(host_arch)
    arch = _binary_arch(path, host)
    if not host:
        return _ok(GATE_ARCH, "宿主架构未知，跳过架构判定", arch=arch)
    if arch is None:
        return _ok(GATE_ARCH, "架构无法解析（不淘汰，交由启动探针判定）", arch=None)
    if arch == host:
        return _ok(GATE_ARCH, "", arch=arch)

    if arch == "x86" and host in _LEGACY_HOST_ARCHS:
        return GateResult(
            ok=True,
            gate=GATE_ARCH,
            reason=bp.REASON_ARCH_MISMATCH,
            detail="32 位构建在 64 位宿主上（兼容层可跑，降权）",
            arch=arch,
            downgraded=True,
        )
    if platform_name == "darwin" and host == "arm64" and arch == "x86_64":
        return GateResult(
            ok=True,
            gate=GATE_ARCH,
            reason=bp.REASON_ARCH_MISMATCH,
            detail="x86_64 构建在 arm64 上走 Rosetta（降权保留）",
            arch=arch,
            downgraded=True,
        )
    return GateResult(
        ok=False,
        gate=GATE_ARCH,
        reason=bp.REASON_ARCH_MISMATCH,
        detail=f"{arch} 二进制无法在 {host} 宿主上运行",
        arch=arch,
    )


# ---------------------------------------------------------------- ⑤ 目录权限


def check_dir_perms(path: str, platform_name: str) -> GateResult:
    """⑤ 可执行文件所在目录不得 world-writable；临时目录一律拒绝（§2.3 C6）。"""
    if platform_name == "win32":
        return _ok(GATE_DIR_PERMS, "Windows 不检查目录权限")

    real = os.path.realpath(path)
    for prefix in REFUSED_TEMP_DIRS:
        if real == prefix or real.startswith(prefix + os.sep):
            return _fail(
                GATE_DIR_PERMS,
                bp.REASON_WORLD_WRITABLE,
                f"临时目录 {prefix} 下的可执行文件一律拒绝",
            )

    parent = os.path.dirname(real) or os.sep
    try:
        mode = os.stat(parent).st_mode
    except OSError as exc:
        return _ok(GATE_DIR_PERMS, f"目录权限不可读，跳过：{exc}")
    if mode & stat.S_IWOTH:
        return _fail(
            GATE_DIR_PERMS,
            bp.REASON_WORLD_WRITABLE,
            f"目录 {parent} 对所有人可写",
        )
    return _ok(GATE_DIR_PERMS, "")


# ---------------------------------------------------------------- ⑥ 隔离位


def _default_quarantine_reader(path: str) -> str | None:
    """`xattr -p com.apple.quarantine`（只在 macOS 上调用）；失败按「没有」处理。"""
    try:
        proc = subprocess.run(
            ["xattr", "-p", "com.apple.quarantine", path],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = (proc.stdout or "").strip()
    return value or None


def check_quarantine(
    path: str,
    platform_name: str,
    *,
    reader: QuarantineReader | None = None,
    strict: bool = False,
) -> GateResult:
    """⑥ macOS 隔离位：默认只告警（R8「右键打开一次」），`strict` 才淘汰。"""
    if platform_name != "darwin":
        return _ok(GATE_QUARANTINE, "仅 macOS 有隔离位")
    real = os.path.realpath(path)
    value = (reader or _default_quarantine_reader)(real)
    if not value:
        return _ok(GATE_QUARANTINE, "")
    if strict:
        return _fail(
            GATE_QUARANTINE,
            bp.REASON_QUARANTINED,
            "带 com.apple.quarantine 隔离位（右键打开一次可解除）",
        )
    return GateResult(
        ok=True,
        gate=GATE_QUARANTINE,
        reason=bp.REASON_OK,
        detail="带隔离位：首次启动需右键打开一次",
        warnings=("quarantined",),
    )


# ---------------------------------------------------------------- ⑦ 版本


def _default_version_runner(platform_name: str, timeout: float) -> VersionRunner:
    """构造默认 `--version` 执行器（Windows 上不弹黑窗）。"""

    def run(path: str) -> tuple[int, str, str]:
        kwargs: dict[str, object] = {
            "capture_output": True,
            "text": True,
            "timeout": timeout,
        }
        if platform_name == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run([path, "--version"], **kwargs)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    return run


#: 文件版本读取签名：`path -> "a.b.c.d" 或 None`（测试注入，避免依赖真 PE）。
FileVersionReader = Callable[[str], "str | None"]

#: `VS_FIXEDFILEINFO` 里的四段版本号只允许这种形状（"145.0.7632.6"）。
_FILE_VERSION_RE = re.compile(r"^\d{1,6}(?:\.\d{1,6}){1,3}$")

#: `VS_FFI_SIGNATURE`：VS_FIXEDFILEINFO.dwSignature 的固定值。
_VS_FFI_SIGNATURE: int = 0xFEEF04BD


def _format_fixed_file_version(ms: int, ls: int) -> str:
    """`dwFileVersionMS/LS` → `"a.b.c.d"`（各取高低 16 位）。"""
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


def read_windows_file_version(path: str | os.PathLike[str]) -> str | None:
    """读 Windows PE 的 `VS_FIXEDFILEINFO` 版本号（`"a.b.c.d"`），**纯本地零 spawn**。

    为什么需要它（真机验证）：Chrome 的单例机制会让 `chrome.exe --version` 在
    浏览器已运行时只输出「正在现有的浏览器会话中打开。」，exit=0 但没有版本号；
    而 PE 资源里的 ProductVersion 对 CfT / 系统 Chrome / Playwright Firefox 都精确。

    非 Windows（没有 `version.dll`）、文件不是 PE、没有版本资源、API 调用失败：
    一律返回 `None`（闸门⑦随后回落到 `--version`），**不抛异常**。

    实现要点：
        - `GetFileVersionInfoSizeW` 先要长度，`GetFileVersionInfoW` 填缓冲，
          `VerQueryValueW(buffer, "\\", ...)` 取根块（返回指向 VS_FIXEDFILEINFO 的指针）；
        - `dwSignature` 必须是 0xFEEF04BD，否则说明拿到的不是固定信息块；
        - 结构布局：dwSignature(0) / dwStrucVersion(1) / dwFileVersionMS(2) / LS(3)；
        - 只用 ctypes（不 import winreg、不 spawn 子进程），失败全部吞掉。
    """
    if os.name != "nt":  # 非 Windows 直接短路：不 import ctypes.wintypes，也不碰 version.dll
        return None
    try:
        import ctypes
        from ctypes import wintypes

        target = str(path)
        version = ctypes.WinDLL("version.dll")
        version.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        version.GetFileVersionInfoW.restype = wintypes.BOOL
        version.VerQueryValueW.argtypes = [
            wintypes.LPCVOID,
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.UINT),
        ]
        version.VerQueryValueW.restype = wintypes.BOOL

        ignored = wintypes.DWORD(0)
        size = version.GetFileVersionInfoSizeW(target, ctypes.byref(ignored))
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(target, 0, size, buffer):
            return None

        pointer = wintypes.LPVOID()
        length = wintypes.UINT(0)
        if not version.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
        ):
            return None
        # VS_FIXEDFILEINFO 是 13 个 DWORD（52 字节）
        if length.value < 13 * ctypes.sizeof(wintypes.DWORD) or not pointer:
            return None

        info = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))
        if info[0] != _VS_FFI_SIGNATURE:
            return None
        return _format_fixed_file_version(int(info[2]), int(info[3]))
    except Exception:  # noqa: BLE001 - 读版本绝不能把闸门⑦带崩
        return None


def check_version(
    path: str,
    platform_name: str,
    *,
    runner: VersionRunner | None = None,
    timeout: float = DEFAULT_VERSION_TIMEOUT,
    file_version_reader: FileVersionReader | None = None,
) -> GateResult:
    """⑦ 版本可读：win32 先读 PE 元数据，读不到才回落 `--version`。

    为什么 win32 要反过来（真机事实）：Chrome 的单例机制让 `chrome.exe --version`
    在浏览器已运行时只回「正在现有的浏览器会话中打开。」（exit=0、没有版本号），
    正常浏览器会被判成 `version_unparsable`。所以：

    1. win32：`file_version_reader`（默认 `read_windows_file_version`）命中且形状
       合法（`a.b.c.d`）→ 直接 ok，detail 记「来自文件版本元数据」，**不 spawn**；
    2. win32 且 PE 读不到 / 读出的串不合法 → 回落 `--version` 子进程（timeout 语义不变）；
    3. 其它平台：行为与改动前逐字一致（只用 `--version`）。
    """
    real = os.path.realpath(path)

    if platform_name == "win32":
        reader = file_version_reader or read_windows_file_version
        try:
            detected = reader(real)
        except Exception:  # noqa: BLE001 - 注入的读取器出错按「没读到」处理
            detected = None
        if isinstance(detected, str):
            candidate = detected.strip()
            if _FILE_VERSION_RE.match(candidate):
                return _ok(GATE_VERSION, "来自文件版本元数据", version=candidate)

    run = runner or _default_version_runner(platform_name, timeout)
    try:
        code, stdout, stderr = run(real)
    except (OSError, subprocess.SubprocessError) as exc:
        return _fail(GATE_VERSION, bp.REASON_VERSION_UNPARSABLE, f"执行失败：{exc}")
    if code != 0:
        return _fail(GATE_VERSION, bp.REASON_VERSION_UNPARSABLE, f"--version 退出码 {code}")
    text = f"{stdout}\n{stderr}"
    match = _VERSION_RE.search(text)
    if not match:
        return _fail(GATE_VERSION, bp.REASON_VERSION_UNPARSABLE, "输出里没有版本号")
    return _ok(GATE_VERSION, "", version=match.group(1))


# ---------------------------------------------------------------- ⑧ 真启动（预留）


def _probe_passed(result: object) -> bool:
    """兼容三种探针返回值：bool、带 `.ok` 的结果对象、真值。"""
    ok = getattr(result, "ok", None)
    if ok is not None:
        return bool(ok)
    return bool(result)


def check_probe(engine: str, path: str, *, prober: Prober | None = None) -> GateResult:
    """⑧ 真启动（预留接口）：`prober=None` 时返回 ok + 「未跑」说明。

    真实接线在 T2：把 `libs.browser_readiness.kernel_ready` 扩展成可传
    `executable` 之后包一层 `lambda engine, path: kernel_ready(engine, executable=path)`。
    """
    if prober is None:
        return _ok(GATE_PROBE, "⑧ 预留：默认只在安装完成/用户点测试时跑")
    real = os.path.realpath(path)
    try:
        result = prober(engine, real)
    except Exception as exc:  # 探针内部的任何异常都等价于「起不来」
        return _fail(GATE_PROBE, bp.REASON_PROBE_FAILED, f"探针异常：{exc}")
    if _probe_passed(result):
        return _ok(GATE_PROBE, "")
    detail = getattr(result, "detail", "") or "启动探针失败"
    return _fail(GATE_PROBE, bp.REASON_PROBE_FAILED, str(detail))


# ---------------------------------------------------------------- 组装


def _detail(parts: Sequence[str]) -> str:
    return "；".join(part for part in parts if part)


def validate_candidate(
    candidate: bp.BrowserCandidate,
    host: bp.HostInfo,
    *,
    include_version: bool = False,
    prober: Prober | None = None,
    quarantine_reader: QuarantineReader | None = None,
    version_runner: VersionRunner | None = None,
    file_version_reader: FileVersionReader | None = None,
    strict_quarantine: bool = False,
) -> bp.BrowserCandidate:
    """对一个候选跑闸门，返回**新的**候选（原对象不可变，不原地改）。

    `include_version=True` 才会跑 ⑦（§4.3：只在选中时跑）；`prober` 非空才跑 ⑧。
    失败即返回 `ok=False` + §4.2 的 reason，`detail` 写清哪道闸门、为什么。
    """
    notes: list[str] = []
    arch = candidate.arch
    version = candidate.version

    exists = check_exists(candidate.path)
    if not exists.ok:
        return replace(candidate, ok=False, reason=exists.reason, detail=exists.detail)
    notes.append(exists.detail)

    executable = check_executable(candidate.path, host.platform_name)
    if not executable.ok:
        return replace(candidate, ok=False, reason=executable.reason, detail=executable.detail)

    magic = check_magic(candidate.path, host.platform_name)
    if not magic.ok:
        return replace(candidate, ok=False, reason=magic.reason, detail=magic.detail)
    notes.append(magic.detail)

    arch_gate = check_arch(candidate.path, host.platform_name, host.arch)
    if not arch_gate.ok:
        return replace(candidate, ok=False, reason=arch_gate.reason, detail=arch_gate.detail)
    arch = arch_gate.arch or arch
    notes.append(arch_gate.detail)

    perms = check_dir_perms(candidate.path, host.platform_name)
    if not perms.ok:
        return replace(candidate, ok=False, reason=perms.reason, detail=perms.detail)
    notes.append(perms.detail)

    quarantine = check_quarantine(
        candidate.path,
        host.platform_name,
        reader=quarantine_reader,
        strict=strict_quarantine,
    )
    if not quarantine.ok:
        return replace(candidate, ok=False, reason=quarantine.reason, detail=quarantine.detail)
    notes.append(quarantine.detail)

    if include_version:
        version_gate = check_version(
            candidate.path,
            host.platform_name,
            runner=version_runner,
            file_version_reader=file_version_reader,
        )
        if not version_gate.ok:
            return replace(
                candidate,
                ok=False,
                reason=version_gate.reason,
                detail=version_gate.detail,
            )
        version = version_gate.version or version

    if prober is not None:
        probe = check_probe(candidate.engine, candidate.path, prober=prober)
        if not probe.ok:
            return replace(
                candidate,
                ok=False,
                reason=probe.reason,
                detail=probe.detail,
                version=version,
                arch=arch,
            )

    # §3.4：自定义 Firefox 必须过真启动探针才允许置 ok；没过就是「不是 Playwright 构建」。
    if candidate.engine == bp.ENGINE_FIREFOX and candidate.source in {
        bp.SOURCE_CUSTOM_ENV,
        bp.SOURCE_CUSTOM_INI,
    }:
        if prober is None:
            return replace(
                candidate,
                ok=False,
                reason=bp.REASON_NOT_PLAYWRIGHT_BUILD,
                detail=(
                    "自定义 Firefox 未经真启动探针：系统 Firefox 不是 Playwright 构建，"
                    "驱动不了；请改用托管的 Firefox，或改选 Chrome/Chromium/Edge"
                ),
                version=version,
                arch=arch,
            )

    return replace(
        candidate,
        ok=True,
        reason=bp.REASON_OK,
        detail=_detail(notes),
        version=version,
        arch=arch,
    )


def validate_candidates(
    candidates: Sequence[bp.BrowserCandidate],
    host: bp.HostInfo,
    *,
    include_version: bool = False,
    prober: Prober | None = None,
    quarantine_reader: QuarantineReader | None = None,
    version_runner: VersionRunner | None = None,
    file_version_reader: FileVersionReader | None = None,
    strict_quarantine: bool = False,
) -> tuple[bp.BrowserCandidate, ...]:
    """批量过闸门（默认不跑 ⑦/⑧）；顺序与入参一致。"""
    return tuple(
        validate_candidate(
            item,
            host,
            include_version=include_version,
            prober=prober,
            quarantine_reader=quarantine_reader,
            version_runner=version_runner,
            file_version_reader=file_version_reader,
            strict_quarantine=strict_quarantine,
        )
        for item in candidates
    )


def validate_version(
    candidate: bp.BrowserCandidate,
    host: bp.HostInfo,
    *,
    runner: VersionRunner | None = None,
    timeout: float = DEFAULT_VERSION_TIMEOUT,
    file_version_reader: FileVersionReader | None = None,
) -> bp.BrowserCandidate:
    """⑦ 单独对「已选中的候选」跑版本闸门（§4.3：不为没选中的候选 fork）。"""
    result = check_version(
        candidate.path,
        host.platform_name,
        runner=runner,
        timeout=timeout,
        file_version_reader=file_version_reader,
    )
    if not result.ok:
        return replace(candidate, ok=False, reason=result.reason, detail=result.detail)
    return replace(
        candidate,
        version=result.version or candidate.version,
        detail=_detail([candidate.detail, result.detail]),
    )


def validate_probe(
    candidate: bp.BrowserCandidate,
    *,
    prober: Prober | None = None,
) -> bp.BrowserCandidate:
    """⑧ 单独对「安装完成 / 用户点测试」的候选跑真启动探针。"""
    result = check_probe(candidate.engine, candidate.path, prober=prober)
    if not result.ok:
        return replace(candidate, ok=False, reason=result.reason, detail=result.detail)
    return replace(
        candidate,
        ok=True,
        reason=bp.REASON_OK,
        detail=_detail([candidate.detail, result.detail]),
    )
