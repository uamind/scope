"""探测层候选枚举 + 八道闸门单测（计划书 §4.1 / §4.3 / 附录 A / §13.1）。

覆盖口径（对应验收项 AC-4「探测覆盖」）：

- 附录 A 每个来源在对应平台至少 1 条用例：
  Windows（ProgramFiles / ProgramFiles(x86) / LOCALAPPDATA、注册表 App Paths +
  BLBeacon、PATH、ms-playwright、随包遗留）；
  macOS（/Applications、~/Applications、Homebrew Caskroom、PATH、ms-playwright）；
  Linux（/usr/bin、/opt/google/chrome、/usr/lib/chromium、snap、flatpak exports、
  PATH、$PLAYWRIGHT_BROWSERS_PATH、随包遗留）；
- 坏二进制全部被拦：0 字节（bad_magic）、错架构（arch_mismatch）、
  无执行位（not_executable）；
- Firefox 不扫系统安装路径（§3.4），自定义 Firefox 必须过真启动探针。

测试全部通过 `ProbeEnv` 注入假目录树 + 假注册表 + 假 which，因此在任意
一台机器上跑都得到同一结论（不依赖本机真的装了 Chrome）。
"""

from __future__ import annotations

import os
import struct
import tempfile
from pathlib import Path

import pytest

from libs.browser_provision import candidates, types as bp, validate

ARM64_CPU = 0x0100000C
X86_64_CPU = 0x01000007
X86_CPU = 0x00000007

# ---------------------------------------------------------------- 假二进制


def _make(path: Path, data: bytes, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def macho(path: Path, cputype: int = ARM64_CPU, mode: int = 0o755) -> Path:
    """64 位 Mach-O 头（macOS）。"""
    return _make(path, struct.pack("<II", 0xFEEDFACF, cputype) + b"\x00" * 8, mode)


def fat_macho(path: Path, cputypes: tuple[int, ...], mode: int = 0o755) -> Path:
    """universal（fat）二进制：多个 cputype 的表。"""
    header = struct.pack(">I", 0xCAFEBABE) + struct.pack(">I", len(cputypes))
    entries = b"".join(struct.pack(">IIIII", cputype, 0, 0, 0, 0) for cputype in cputypes)
    return _make(path, header + entries + b"\x00" * 8, mode)


def elf(path: Path, machine: int = 0x3E, mode: int = 0o755) -> Path:
    """ELF64 小端头（Linux）；machine 0x3E=x86_64、0xB7=arm64、0x03=x86。"""
    ident = b"\x7fELF" + bytes([2, 1, 1, 0])
    body = ident + b"\x00" * 10 + struct.pack("<H", machine) + b"\x00" * 32
    return _make(path, body, mode)


def pe(path: Path, machine: int = 0x8664, mode: int = 0o755) -> Path:
    """最小 PE 头（Windows）；machine 0x8664=x86_64、0xAA64=arm64、0x014C=x86。"""
    body = (
        b"MZ"
        + b"\x00" * 58
        + struct.pack("<I", 0x40)
        + b"PE\x00\x00"
        + struct.pack("<H", machine)
        + b"\x00" * 8
    )
    return _make(path, body, mode)


def script(path: Path, mode: int = 0o755) -> Path:
    """POSIX shell 包装器（/usr/bin/google-chrome、snap、flatpak 导出都是这种）。"""
    return _make(path, b'#!/bin/sh\nexec /opt/google/chrome/chrome "$@"\n', mode)


# ---------------------------------------------------------------- 假环境


def _no_which(name: str) -> None:
    return None


def _no_registry(hive: str, subkey: str, value: str) -> None:
    return None


def win_env(tmp_path: Path, registry=_no_registry, which=_no_which, environ=None, arch="x86_64"):
    """Windows 假环境：ProgramFiles 三套前缀都落在 tmp_path 下。"""
    roots = {
        "ProgramFiles": str(tmp_path / "ProgramFiles"),
        "ProgramFiles(x86)": str(tmp_path / "ProgramFilesX86"),
        "LOCALAPPDATA": str(tmp_path / "LocalAppData"),
    }
    roots.update(environ or {})
    env = candidates.make_env(
        "win32",
        arch=arch,
        environ=roots,
        which=which,
        home=str(tmp_path / "home"),
        registry_read=registry,
    )
    return env, Path(roots["ProgramFiles"]), Path(roots["ProgramFiles(x86)"]), Path(
        roots["LOCALAPPDATA"]
    )


def darwin_env(tmp_path: Path, *, cache: bool = False, which=_no_which, resource_dir=None):
    """macOS 假环境：/Applications 与 ~/Applications 都在 tmp_path 下。"""
    app_root = tmp_path / "Applications"
    cache_root = tmp_path / "ms-playwright" if cache else None
    env = candidates.make_env(
        "darwin",
        arch="arm64",
        environ={"HOME": str(tmp_path / "home")},
        which=which,
        home=str(tmp_path / "home"),
        resource_dir=resource_dir,
        app_dirs=(str(app_root), str(tmp_path / "home" / "Applications")),
        caskroom_dirs=(str(tmp_path / "Caskroom"),),
        playwright_cache_dirs=(str(cache_root),) if cache_root else (),
    )
    return env, app_root


def linux_env(tmp_path: Path, *, cache=None, which=_no_which, resource_dir=None):
    """Linux 假环境：/usr/bin、/opt/google/chrome、snap、flatpak 全部落在 tmp_path。"""
    usr_bin = tmp_path / "usr" / "bin"
    opt_chrome = tmp_path / "opt" / "google" / "chrome"
    env = candidates.make_env(
        "linux",
        arch="x86_64",
        environ={"HOME": str(tmp_path / "home")},
        which=which,
        home=str(tmp_path / "home"),
        resource_dir=resource_dir,
        system_dirs=(
            str(usr_bin),
            str(opt_chrome),
            str(tmp_path / "usr" / "lib" / "chromium"),
            str(tmp_path / "snap" / "bin"),
            str(tmp_path / "flatpak" / "exports" / "bin"),
        ),
        playwright_cache_dirs=(str(cache),) if cache else (),
    )
    return env, usr_bin, opt_chrome


def _paths(items) -> list[str]:
    return [item.path for item in items]


# ================================================================ Windows


def test_win32_chrome_under_program_files(tmp_path):
    env, program_files, _, _ = win_env(tmp_path)
    chrome = pe(program_files / "Google" / "Chrome" / "Application" / "chrome.exe")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].source == bp.SOURCE_SYSTEM
    assert result[0].channel == bp.CHANNEL_STABLE
    assert result[0].path.endswith("chrome.exe")


def test_win32_chrome_under_program_files_x86(tmp_path):
    env, _, program_files_x86, _ = win_env(tmp_path)
    chrome = pe(program_files_x86 / "Google" / "Chrome" / "Application" / "chrome.exe")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]


def test_win32_chrome_under_local_app_data_user_install(tmp_path):
    env, _, _, local_app_data = win_env(tmp_path)
    chrome = pe(local_app_data / "Google" / "Chrome" / "Application" / "chrome.exe")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert str(chrome) in _paths(result)


def test_win32_edge_channel_is_edge(tmp_path):
    env, program_files, _, _ = win_env(tmp_path)
    pe(program_files / "Microsoft" / "Edge" / "Application" / "msedge.exe")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert [item.channel for item in result] == [bp.CHANNEL_EDGE]


def test_win32_registry_app_paths_hits_custom_drive(tmp_path):
    env, _, _, _ = win_env(tmp_path)
    custom = pe(tmp_path / "D-Programs" / "Chrome" / "chrome.exe")

    def registry(hive, subkey, value):
        if hive == "HKLM" and subkey.endswith(r"App Paths\chrome.exe") and value == "":
            return str(custom)
        return None

    env = candidates.make_env(
        "win32",
        arch="x86_64",
        environ={"ProgramFiles": str(tmp_path / "ProgramFiles")},
        which=_no_which,
        home=str(tmp_path / "home"),
        registry_read=registry,
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(custom)]
    assert "注册表" in result[0].detail


def test_win32_registry_wow6432_view_is_queried(tmp_path):
    env, _, _, _ = win_env(tmp_path)
    seen: list[str] = []

    def registry(hive, subkey, value):
        seen.append(hive)
        return None

    env = candidates.make_env(
        "win32",
        arch="x86_64",
        environ={"ProgramFiles": str(tmp_path / "ProgramFiles")},
        which=_no_which,
        home=str(tmp_path / "home"),
        registry_read=registry,
    )

    candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert {"HKLM", "HKLM32", "HKCU", "HKCU32"} <= set(seen)


def test_win32_blbeacon_fills_version(tmp_path):
    program_files = tmp_path / "ProgramFiles"
    pe(program_files / "Google" / "Chrome" / "Application" / "chrome.exe")

    def registry(hive, subkey, value):
        if subkey.endswith("BLBeacon") and value == "version":
            return "145.0.7632.46"
        return None

    env = candidates.make_env(
        "win32",
        arch="x86_64",
        environ={"ProgramFiles": str(program_files)},
        which=_no_which,
        home=str(tmp_path / "home"),
        registry_read=registry,
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert result[0].version == "145.0.7632.46"


def test_win32_path_alias(tmp_path):
    env, _, _, _ = win_env(tmp_path)
    portable = pe(tmp_path / "portable" / "chrome.exe")
    env = candidates.make_env(
        "win32",
        arch="x86_64",
        environ={"ProgramFiles": str(tmp_path / "ProgramFiles")},
        which=lambda name: str(portable) if name == "chrome.exe" else None,
        home=str(tmp_path / "home"),
        registry_read=_no_registry,
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(portable)]
    assert "PATH" in result[0].detail


def test_win32_playwright_cache_chromium(tmp_path):
    env, _, _, local_app_data = win_env(tmp_path)
    chrome = pe(local_app_data / "ms-playwright" / "chromium-1217" / "chrome-win" / "chrome.exe")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].source == bp.SOURCE_PLAYWRIGHT_CACHE
    assert result[0].version == "rev1217"


def test_win32_legacy_firefox_is_bundled_source_only(tmp_path):
    resource = tmp_path / "resource"
    legacy = pe(resource / "firefox" / "firefox.exe")
    env, _, _, _ = win_env(tmp_path)
    env = candidates.make_env(
        "win32",
        arch="x86_64",
        environ={"ProgramFiles": str(tmp_path / "ProgramFiles")},
        which=_no_which,
        home=str(tmp_path / "home"),
        resource_dir=str(resource),
        registry_read=_no_registry,
    )

    firefox = candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env)

    # 大小写不敏感的文件系统上 `Firefox/` 与 `firefox/` 是同一个文件：只留一条。
    assert len(firefox) == 1
    assert os.path.samefile(firefox[0].path, legacy)
    assert firefox[0].source == bp.SOURCE_LEGACY_BUNDLED
    assert firefox[0].channel == bp.CHANNEL_LEGACY


# ================================================================ macOS


def test_darwin_applications_chrome(tmp_path):
    env, app_root = darwin_env(tmp_path)
    chrome = macho(app_root / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].channel == bp.CHANNEL_STABLE


def test_darwin_user_applications_cover_no_admin_install(tmp_path):
    env, _ = darwin_env(tmp_path)
    chrome = macho(
        tmp_path / "home" / "Applications" / "Chromium.app" / "Contents" / "MacOS" / "Chromium"
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].channel == bp.CHANNEL_UNKNOWN


def test_darwin_canary_channel_is_dev(tmp_path):
    env, app_root = darwin_env(tmp_path)
    macho(
        app_root
        / "Google Chrome Canary.app"
        / "Contents"
        / "MacOS"
        / "Google Chrome Canary"
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert [item.channel for item in result] == [bp.CHANNEL_DEV]


def test_darwin_caskroom_version_directory(tmp_path):
    env, _ = darwin_env(tmp_path)
    chrome = macho(
        tmp_path
        / "Caskroom"
        / "google-chrome"
        / "145.0.7632.46"
        / "Google Chrome.app"
        / "Contents"
        / "MacOS"
        / "Google Chrome"
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].version == "145.0.7632.46"
    assert "Cask" in result[0].detail


def test_darwin_playwright_cache_firefox(tmp_path):
    env, _ = darwin_env(tmp_path, cache=True)
    firefox = macho(
        tmp_path
        / "ms-playwright"
        / "firefox-1509"
        / "firefox"
        / "Nightly.app"
        / "Contents"
        / "MacOS"
        / "firefox"
    )

    result = candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env)

    assert _paths(result) == [str(firefox)]
    assert result[0].source == bp.SOURCE_PLAYWRIGHT_CACHE
    assert result[0].version == "rev1509"


def test_darwin_which_alias(tmp_path):
    wrapper = macho(tmp_path / "usr" / "local" / "bin" / "google-chrome")
    env, _ = darwin_env(
        tmp_path,
        which=lambda name: str(wrapper) if name == "google-chrome" else None,
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(wrapper)]


def test_darwin_legacy_nightly_app(tmp_path):
    resource = tmp_path / "resource"
    legacy = macho(resource / "firefox" / "Nightly.app" / "Contents" / "MacOS" / "firefox")
    env, _ = darwin_env(tmp_path, resource_dir=str(resource))

    result = candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env)

    assert len(result) == 1
    assert os.path.samefile(result[0].path, legacy)
    assert result[0].source == bp.SOURCE_LEGACY_BUNDLED
    assert result[0].channel == bp.CHANNEL_LEGACY


# ================================================================ Linux


def test_linux_usr_bin_alias(tmp_path):
    env, usr_bin, _ = linux_env(tmp_path)
    chromium = elf(usr_bin / "chromium")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chromium)]
    assert result[0].channel == bp.CHANNEL_UNKNOWN


def test_linux_opt_google_chrome_binary(tmp_path):
    env, _, opt_chrome = linux_env(tmp_path)
    chrome = elf(opt_chrome / "chrome")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]


def test_linux_usr_lib_chromium_directory(tmp_path):
    env, _, _ = linux_env(tmp_path)
    binary = elf(tmp_path / "usr" / "lib" / "chromium" / "chromium")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(binary)]


def test_linux_user_flatpak_export(tmp_path):
    home_export = tmp_path / "home" / ".local" / "share" / "flatpak" / "exports" / "bin"
    binary = script(home_export / "com.google.Chrome")
    env = candidates.make_env(
        "linux",
        arch="x86_64",
        environ={"HOME": str(tmp_path / "home")},
        which=_no_which,
        home=str(tmp_path / "home"),
        system_dirs=(str(home_export),),
        playwright_cache_dirs=(),
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(binary)]


def test_linux_snap_chromium(tmp_path):
    env, _, _ = linux_env(tmp_path)
    snap = script(tmp_path / "snap" / "bin" / "chromium")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(snap)]


def test_linux_flatpak_exports(tmp_path):
    env, _, _ = linux_env(tmp_path)
    flatpak = script(tmp_path / "flatpak" / "exports" / "bin" / "com.google.Chrome")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(flatpak)]


def test_linux_playwright_browsers_path_env_is_respected(tmp_path):
    cache = tmp_path / "custom-cache"
    chrome = elf(cache / "chromium-1217" / "chrome-linux" / "chrome")
    env = candidates.make_env(
        "linux",
        arch="x86_64",
        environ={"HOME": str(tmp_path / "home"), "PLAYWRIGHT_BROWSERS_PATH": str(cache)},
        which=_no_which,
        home=str(tmp_path / "home"),
        system_dirs=(),
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(chrome)]
    assert result[0].source == bp.SOURCE_PLAYWRIGHT_CACHE


def test_linux_legacy_firefox_pe_is_rejected_by_gate(tmp_path):
    resource = tmp_path / "resource"
    legacy = pe(resource / "firefox" / "firefox")  # 仓库内随包的是 Windows 构建
    env, _, _ = linux_env(tmp_path, resource_dir=str(resource))

    found = candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env)
    validated = validate.validate_candidate(found[0], bp.host_info("linux", arch="x86_64"))

    assert validated.ok is False
    assert validated.reason == bp.REASON_BAD_MAGIC


# ================================================================ 通用枚举


def test_candidates_are_never_marked_ok_before_validation(tmp_path):
    env, app_root = darwin_env(tmp_path)
    macho(app_root / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert result[0].ok is False
    assert result[0].reason == bp.REASON_UNVALIDATED


def test_unknown_engine_raises(tmp_path):
    env, _ = darwin_env(tmp_path)
    with pytest.raises(ValueError):
        candidates.enumerate_candidates("safari", env)


def test_nonexistent_layout_paths_are_pruned(tmp_path):
    env, _, _ = linux_env(tmp_path)
    elf(tmp_path / "usr" / "bin" / "chromium")

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    # /opt/google/chrome/chromium、/usr/bin/chrome 等 11 个跨界组合都不得出现
    assert len(result) == 1


def test_custom_env_new_name_wins_and_legacy_still_works(tmp_path):
    binary = macho(tmp_path / "custom" / "Chrome")
    env, _ = darwin_env(tmp_path)
    env = candidates.make_env(
        "darwin",
        arch="arm64",
        environ={"SCOPE_BROWSER_CHROME_PATH": str(binary)},
        which=_no_which,
        home=str(tmp_path / "home"),
        app_dirs=(),
        caskroom_dirs=(),
        playwright_cache_dirs=(),
    )
    legacy_env = candidates.make_env(
        "darwin",
        arch="arm64",
        environ={"KUNKUN_CHROME_PATH": str(binary)},
        which=_no_which,
        home=str(tmp_path / "home"),
        app_dirs=(),
        caskroom_dirs=(),
        playwright_cache_dirs=(),
    )

    for current in (env, legacy_env):
        result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, current)
        assert _paths(result) == [str(binary)]
        assert result[0].source == bp.SOURCE_CUSTOM_ENV


def test_custom_ini_paths_are_custom_ini_source(tmp_path):
    binary = macho(tmp_path / "ini" / "Chrome")
    env, _ = darwin_env(tmp_path)

    result = candidates.enumerate_candidates(
        bp.ENGINE_CHROMIUM, env, custom_ini_paths=[str(binary)]
    )

    assert result[0].source == bp.SOURCE_CUSTOM_INI


def test_managed_paths_are_managed_source(tmp_path):
    binary = macho(tmp_path / "browsers" / "firefox" / "1509" / "firefox")
    env, _ = darwin_env(tmp_path)

    result = candidates.enumerate_candidates(
        bp.ENGINE_FIREFOX, env, managed_paths=[("1509", str(binary))]
    )

    assert result[0].source == bp.SOURCE_MANAGED
    assert result[0].version == "1509"


def test_enumeration_order_follows_source_priority(tmp_path):
    custom = macho(tmp_path / "custom" / "Chrome")
    ini = macho(tmp_path / "ini" / "Chrome")
    managed = macho(tmp_path / "managed" / "Chrome")
    cached = macho(tmp_path / "ms-playwright" / "chromium-1217" / "chrome-mac-arm64" /
                   "Google Chrome for Testing.app" / "Contents" / "MacOS" /
                   "Google Chrome for Testing")
    app = macho(tmp_path / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" /
                "Google Chrome")

    env = candidates.make_env(
        "darwin",
        arch="arm64",
        environ={"HOME": str(tmp_path / "home"), "SCOPE_BROWSER_CHROME_PATH": str(custom)},
        which=_no_which,
        home=str(tmp_path / "home"),
        app_dirs=(str(tmp_path / "Applications"),),
        caskroom_dirs=(),
        playwright_cache_dirs=(str(tmp_path / "ms-playwright"),),
    )
    result = candidates.enumerate_candidates(
        bp.ENGINE_CHROMIUM,
        env,
        custom_ini_paths=[str(ini)],
        managed_paths=[("1217", str(managed))],
    )

    assert [item.source for item in result] == [
        bp.SOURCE_CUSTOM_ENV,
        bp.SOURCE_CUSTOM_INI,
        bp.SOURCE_MANAGED,
        bp.SOURCE_PLAYWRIGHT_CACHE,
        bp.SOURCE_SYSTEM,
    ]
    assert _paths(result)[-1] == str(app)
    assert str(cached) in _paths(result)


def test_same_path_from_which_and_system_is_deduped(tmp_path):
    env, _, _ = linux_env(tmp_path)
    binary = elf(tmp_path / "usr" / "bin" / "chromium")
    env = candidates.make_env(
        "linux",
        arch="x86_64",
        environ={"HOME": str(tmp_path / "home")},
        which=lambda name: str(binary) if name == "chromium" else None,
        home=str(tmp_path / "home"),
        system_dirs=(str(tmp_path / "usr" / "bin"),),
        playwright_cache_dirs=(),
    )

    result = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)

    assert _paths(result) == [str(binary)]


@pytest.mark.parametrize(
    ("platform_name", "builder"),
    [
        ("win32", "win"),
        ("darwin", "mac"),
        ("linux", "linux"),
    ],
)
def test_firefox_never_scans_system_install_paths(tmp_path, platform_name, builder):
    """§3.4：系统 Firefox 不是 Playwright 构建，枚举层连候选都不产生。"""
    if builder == "win":
        system_firefox = pe(tmp_path / "ProgramFiles" / "Mozilla Firefox" / "firefox.exe")
        env = candidates.make_env(
            "win32",
            arch="x86_64",
            environ={"ProgramFiles": str(tmp_path / "ProgramFiles")},
            which=lambda name: str(system_firefox),
            home=str(tmp_path / "home"),
            registry_read=lambda hive, subkey, value: str(system_firefox)
            if "firefox" in subkey.lower()
            else None,
        )
    elif builder == "mac":
        system_firefox = macho(
            tmp_path / "Applications" / "Firefox.app" / "Contents" / "MacOS" / "firefox"
        )
        env = candidates.make_env(
            "darwin",
            arch="arm64",
            environ={"HOME": str(tmp_path / "home")},
            which=lambda name: str(system_firefox),
            home=str(tmp_path / "home"),
            app_dirs=(str(tmp_path / "Applications"),),
            caskroom_dirs=(),
            playwright_cache_dirs=(),
        )
    else:
        system_firefox = elf(tmp_path / "usr" / "bin" / "firefox")
        env = candidates.make_env(
            "linux",
            arch="x86_64",
            environ={"HOME": str(tmp_path / "home")},
            which=lambda name: str(system_firefox),
            home=str(tmp_path / "home"),
            system_dirs=(str(tmp_path / "usr" / "bin"),),
            playwright_cache_dirs=(),
        )

    assert system_firefox.exists()
    result = candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env)

    assert result == ()
    assert all(item.source != bp.SOURCE_SYSTEM for item in result)


# ================================================================ 闸门 ① 存在


def test_gate_exists_missing_file(tmp_path):
    result = validate.check_exists(str(tmp_path / "nope"))

    assert result.ok is False
    assert result.reason == bp.REASON_NOT_FOUND


def test_gate_exists_rejects_directory(tmp_path):
    directory = tmp_path / "Chrome.app"
    directory.mkdir()

    result = validate.check_exists(str(directory))

    assert result.reason == bp.REASON_NOT_FOUND
    assert "普通文件" in result.detail


def test_gate_exists_accepts_symlink_to_file(tmp_path):
    target = macho(tmp_path / "real" / "chrome")
    link = tmp_path / "chrome-link"
    link.symlink_to(target)

    result = validate.check_exists(str(link))

    assert result.ok is True
    assert "符号链接" in result.detail


# ================================================================ 闸门 ② 可执行


def test_gate_executable_rejects_missing_x_bit(tmp_path):
    binary = macho(tmp_path / "chrome", mode=0o644)

    result = validate.check_executable(str(binary), "darwin")

    assert result.ok is False
    assert result.reason == bp.REASON_NOT_EXECUTABLE


def test_gate_executable_win32_requires_exe_suffix(tmp_path):
    binary = _make(tmp_path / "chrome", pe(tmp_path / "x").read_bytes())

    result = validate.check_executable(str(binary), "win32")

    assert result.reason == bp.REASON_NOT_EXECUTABLE


def test_gate_executable_win32_accepts_exe(tmp_path):
    binary = pe(tmp_path / "chrome.exe")

    assert validate.check_executable(str(binary), "win32").ok is True


# ================================================================ 闸门 ③ 魔数


def test_gate_magic_rejects_zero_byte_file(tmp_path):
    binary = _make(tmp_path / "chrome", b"")

    result = validate.check_magic(str(binary), "darwin")

    assert result.ok is False
    assert result.reason == bp.REASON_BAD_MAGIC
    assert "0 字节" in result.detail


def test_gate_magic_rejects_windows_pe_on_linux(tmp_path):
    binary = pe(tmp_path / "firefox")

    result = validate.check_magic(str(binary), "linux")

    assert result.reason == bp.REASON_BAD_MAGIC
    assert "Windows PE" in result.detail


def test_gate_magic_rejects_elf_on_darwin(tmp_path):
    binary = elf(tmp_path / "chrome")

    assert validate.check_magic(str(binary), "darwin").reason == bp.REASON_BAD_MAGIC


def test_gate_magic_accepts_posix_script_wrapper(tmp_path):
    binary = script(tmp_path / "google-chrome")

    result = validate.check_magic(str(binary), "linux")

    assert result.ok is True
    assert "脚本包装器" in result.detail


def test_gate_magic_rejects_script_on_windows(tmp_path):
    binary = script(tmp_path / "chrome.exe")

    assert validate.check_magic(str(binary), "win32").reason == bp.REASON_BAD_MAGIC


def test_gate_magic_rejects_garbage(tmp_path):
    binary = _make(tmp_path / "chrome", b"\x00\x01\x02\x03garbage")

    assert validate.check_magic(str(binary), "linux").reason == bp.REASON_BAD_MAGIC


def test_gate_magic_accepts_correct_platform_binaries(tmp_path):
    assert validate.check_magic(str(pe(tmp_path / "a.exe")), "win32").ok is True
    assert validate.check_magic(str(macho(tmp_path / "b")), "darwin").ok is True
    assert validate.check_magic(str(elf(tmp_path / "c")), "linux").ok is True


# ================================================================ 闸门 ④ 架构


def test_gate_arch_rejects_arm64_elf_on_x86_64(tmp_path):
    binary = elf(tmp_path / "chrome", machine=0xB7)

    result = validate.check_arch(str(binary), "linux", "x86_64")

    assert result.ok is False
    assert result.reason == bp.REASON_ARCH_MISMATCH


def test_gate_arch_rejects_arm64_pe_on_x86_64(tmp_path):
    binary = pe(tmp_path / "chrome.exe", machine=0xAA64)

    result = validate.check_arch(str(binary), "win32", "x86_64")

    assert result.ok is False
    assert result.reason == bp.REASON_ARCH_MISMATCH


def test_gate_arch_downgrades_x86_64_macho_on_arm64(tmp_path):
    binary = macho(tmp_path / "chrome", cputype=X86_64_CPU)

    result = validate.check_arch(str(binary), "darwin", "arm64")

    assert result.ok is True
    assert result.downgraded is True
    assert result.reason == bp.REASON_ARCH_MISMATCH
    assert "Rosetta" in result.detail


def test_gate_arch_downgrades_x86_on_x86_64(tmp_path):
    binary = elf(tmp_path / "chrome", machine=0x03)

    result = validate.check_arch(str(binary), "linux", "x86_64")

    assert result.ok is True
    assert result.downgraded is True


def test_gate_arch_universal_binary_prefers_host_arch(tmp_path):
    binary = fat_macho(tmp_path / "chrome", (X86_64_CPU, ARM64_CPU))

    result = validate.check_arch(str(binary), "darwin", "arm64")

    assert result.ok is True
    assert result.arch == "arm64"
    assert result.downgraded is False


def test_gate_arch_unknown_host_arch_does_not_eliminate(tmp_path):
    binary = elf(tmp_path / "chrome", machine=0xB7)

    result = validate.check_arch(str(binary), "linux", "")

    assert result.ok is True


# ================================================================ 闸门 ⑤ 目录权限


def test_gate_dir_perms_rejects_world_writable_directory(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    binary = macho(shared / "chrome")

    result = validate.check_dir_perms(str(binary), "darwin")

    assert result.ok is False
    assert result.reason == bp.REASON_WORLD_WRITABLE


def test_gate_dir_perms_refuses_tmp_directory():
    workdir = Path(tempfile.mkdtemp(dir="/tmp"))
    try:
        binary = macho(workdir / "chrome")
        result = validate.check_dir_perms(str(binary), "linux")
    finally:
        for child in workdir.iterdir():
            child.unlink()
        workdir.rmdir()

    assert result.ok is False
    assert result.reason == bp.REASON_WORLD_WRITABLE


def test_gate_dir_perms_accepts_private_directory(tmp_path):
    binary = macho(tmp_path / "chrome")

    assert validate.check_dir_perms(str(binary), "darwin").ok is True


def test_gate_dir_perms_skips_windows(tmp_path):
    binary = pe(tmp_path / "chrome.exe")

    assert validate.check_dir_perms(str(binary), "win32").ok is True


# ================================================================ 闸门 ⑥ 隔离位


def test_gate_quarantine_warns_without_rejecting(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_quarantine(
        str(binary), "darwin", reader=lambda path: "0081;abc;Chrome;"
    )

    assert result.ok is True
    assert result.warnings == ("quarantined",)
    assert "右键" in result.detail


def test_gate_quarantine_strict_mode_rejects(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_quarantine(
        str(binary), "darwin", reader=lambda path: "0081;abc;Chrome;", strict=True
    )

    assert result.ok is False
    assert result.reason == bp.REASON_QUARANTINED


def test_gate_quarantine_clean_binary_passes(tmp_path):
    binary = macho(tmp_path / "chrome")

    assert validate.check_quarantine(str(binary), "darwin", reader=lambda path: None).ok is True


def test_gate_quarantine_ignores_non_macos(tmp_path):
    binary = elf(tmp_path / "chrome")

    result = validate.check_quarantine(str(binary), "linux", reader=lambda path: "never-called")

    assert result.ok is True


# ================================================================ 闸门 ⑦ 版本


def test_gate_version_parses_chrome_output(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_version(
        str(binary), "darwin", runner=lambda path: (0, "Google Chrome 145.0.7632.46\n", "")
    )

    assert result.ok is True
    assert result.version == "145.0.7632.46"


def test_gate_version_parses_firefox_output_on_stderr(tmp_path):
    binary = macho(tmp_path / "firefox")

    result = validate.check_version(
        str(binary), "darwin", runner=lambda path: (0, "", "Mozilla Firefox 146.0.1\n")
    )

    assert result.version == "146.0.1"


def test_gate_version_nonzero_exit_is_unparsable(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_version(str(binary), "darwin", runner=lambda path: (3, "", "boom"))

    assert result.ok is False
    assert result.reason == bp.REASON_VERSION_UNPARSABLE


def test_gate_version_garbage_output_is_unparsable(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_version(
        str(binary), "darwin", runner=lambda path: (0, "no version here", "")
    )

    assert result.reason == bp.REASON_VERSION_UNPARSABLE


def test_gate_version_runner_error_is_unparsable(tmp_path):
    binary = macho(tmp_path / "chrome")

    def runner(path):
        raise OSError("exec format error")

    result = validate.check_version(str(binary), "darwin", runner=runner)

    assert result.reason == bp.REASON_VERSION_UNPARSABLE


def test_gate_version_prefers_windows_file_version_and_skips_spawn(tmp_path):
    """① win32：PE 命中即 ok，且**不 spawn**（runner 是 raise 版）。"""
    binary = pe(tmp_path / "chrome.exe")

    def boom(path):
        raise AssertionError("PE 命中时不应该 fork 浏览器")

    result = validate.check_version(
        str(binary),
        "win32",
        runner=boom,
        file_version_reader=lambda path: "145.0.7632.6",
    )

    assert result.ok is True
    assert result.version == "145.0.7632.6"
    assert "文件版本元数据" in result.detail


def test_gate_version_falls_back_to_runner_when_pe_missing(tmp_path):
    """② PE 读不到 → 回落 --version（timeout 语义不变）。"""
    binary = pe(tmp_path / "chrome.exe")

    result = validate.check_version(
        str(binary),
        "win32",
        runner=lambda path: (0, "Google Chrome 158.0.8127.37\n", ""),
        file_version_reader=lambda path: None,
    )

    assert result.ok is True
    assert result.version == "158.0.8127.37"


def test_gate_version_pe_hit_beats_singleton_session_message(tmp_path):
    """③ 真机形态：Chrome 正在运行时 --version 只回「正在现有的浏览器会话中打开」。"""
    binary = pe(tmp_path / "chrome.exe")
    spawned: list[str] = []

    def singleton_runner(path):
        spawned.append(path)
        return 0, "正在现有的浏览器会话中打开。\n", ""

    result = validate.check_version(
        str(binary),
        "win32",
        runner=singleton_runner,
        file_version_reader=lambda path: "145.0.7632.6",
    )

    assert result.ok is True
    assert result.version == "145.0.7632.6"
    assert spawned == [], "PE 命中时不该再去跑单例的 --version"


def test_singleton_message_alone_is_still_unparsable(tmp_path):
    """对照：没有 PE 兜底时，这句输出确实解析不出（说明修复点在这里）。"""
    binary = pe(tmp_path / "chrome.exe")

    result = validate.check_version(
        str(binary),
        "win32",
        runner=lambda path: (0, "正在现有的浏览器会话中打开。\n", ""),
        file_version_reader=lambda path: None,
    )

    assert result.ok is False
    assert result.reason == bp.REASON_VERSION_UNPARSABLE
    assert "没有版本号" in result.detail


def test_gate_version_does_not_read_pe_on_non_windows(tmp_path):
    """④ 非 win32 平台行为逐字不变：不读 PE、只用 --version。"""
    binary = macho(tmp_path / "chrome")
    consulted: list[str] = []

    def reader(path):
        consulted.append(path)
        return "145.0.7632.6"

    passed = validate.check_version(
        str(binary),
        "darwin",
        runner=lambda path: (0, "Google Chrome 145.0.7632.46", ""),
        file_version_reader=reader,
    )
    failed = validate.check_version(
        str(binary),
        "darwin",
        runner=lambda path: (0, "no version here", ""),
        file_version_reader=reader,
    )

    assert passed.version == "145.0.7632.46"
    assert failed.reason == bp.REASON_VERSION_UNPARSABLE
    assert consulted == []


def test_gate_version_invalid_pe_value_falls_back_to_runner(tmp_path):
    """⑤ PE 返回非法串 → 回落 runner（不把垃圾写进 version 字段）。"""
    binary = pe(tmp_path / "chrome.exe")

    result = validate.check_version(
        str(binary),
        "win32",
        runner=lambda path: (0, "Google Chrome 145.0.7632.6", ""),
        file_version_reader=lambda path: "not-a-version",
    )

    assert result.ok is True
    assert result.version == "145.0.7632.6"


def test_gate_version_malformed_pe_four_parts_only(tmp_path):
    binary = pe(tmp_path / "chrome.exe")

    result = validate.check_version(
        str(binary),
        "win32",
        runner=lambda path: (0, "", ""),
        file_version_reader=lambda path: "145",
    )

    assert result.ok is False
    assert result.reason == bp.REASON_VERSION_UNPARSABLE


def test_format_fixed_file_version_assembles_four_parts():
    """VS_FIXEDFILEINFO 的 MS/LS → a.b.c.d（145.0.7632.6 的真实位形）。"""
    assert validate._format_fixed_file_version(0x00910000, 0x1DD00006) == "145.0.7632.6"


@pytest.mark.skipif(os.name == "nt", reason="该用例验证「非 Windows 直接短路」")
def test_read_windows_file_version_returns_none_off_windows(tmp_path):
    binary = pe(tmp_path / "chrome.exe")

    assert validate.read_windows_file_version(binary) is None


def test_validate_candidate_version_gate_uses_pe_on_windows(tmp_path):
    """端到端：win32 候选走闸门⑦时用的就是 PE 版本（不 spawn）。"""
    binary = pe(tmp_path / "chrome.exe")
    candidate = bp.BrowserCandidate(
        engine=bp.ENGINE_CHROMIUM,
        source=bp.SOURCE_SYSTEM,
        path=str(binary),
        channel=bp.CHANNEL_STABLE,
    )

    result = validate.validate_candidate(
        candidate,
        bp.HostInfo("win32", "x86_64", "3.12.8"),
        include_version=True,
        version_runner=lambda path: (_ for _ in ()).throw(AssertionError("不该 spawn")),
        file_version_reader=lambda path: "145.0.7632.6",
    )

    assert result.ok is True
    assert result.version == "145.0.7632.6"


# ================================================================ 闸门 ⑧ 真启动


def test_gate_probe_is_reserved_noop_by_default(tmp_path):
    binary = macho(tmp_path / "chrome")

    result = validate.check_probe(bp.ENGINE_CHROMIUM, str(binary))

    assert result.ok is True
    assert "预留" in result.detail


def test_gate_probe_failure_is_probe_failed(tmp_path):
    binary = macho(tmp_path / "firefox")

    result = validate.check_probe(
        bp.ENGINE_FIREFOX, str(binary), prober=lambda engine, path: False
    )

    assert result.ok is False
    assert result.reason == bp.REASON_PROBE_FAILED


def test_gate_probe_accepts_readiness_result_object(tmp_path):
    class Result:
        ok = True
        detail = "ok"

    binary = macho(tmp_path / "firefox")

    result = validate.check_probe(
        bp.ENGINE_FIREFOX, str(binary), prober=lambda engine, path: Result()
    )

    assert result.ok is True


def test_gate_probe_exception_is_probe_failed(tmp_path):
    binary = macho(tmp_path / "firefox")

    def prober(engine, path):
        raise RuntimeError("juggler never handshakes")

    result = validate.check_probe(bp.ENGINE_FIREFOX, str(binary), prober=prober)

    assert result.ok is False
    assert result.reason == bp.REASON_PROBE_FAILED


# ================================================================ 组装行为


def test_validate_candidate_ok_fills_arch_and_detail(tmp_path):
    binary = macho(tmp_path / "chrome")
    candidate = bp.BrowserCandidate(
        engine=bp.ENGINE_CHROMIUM,
        source=bp.SOURCE_SYSTEM,
        path=str(binary),
        channel=bp.CHANNEL_STABLE,
    )

    result = validate.validate_candidate(candidate, bp.host_info("darwin", arch="arm64"))

    assert result.ok is True
    assert result.reason == bp.REASON_OK
    assert result.arch == "arm64"


def test_validate_candidate_stops_at_first_failing_gate(tmp_path):
    binary = _make(tmp_path / "chrome", b"")  # ② 通过、③ 失败
    candidate = bp.BrowserCandidate(
        engine=bp.ENGINE_CHROMIUM,
        source=bp.SOURCE_SYSTEM,
        path=str(binary),
        channel=bp.CHANNEL_STABLE,
    )

    result = validate.validate_candidate(candidate, bp.host_info("darwin", arch="arm64"))

    assert result.reason == bp.REASON_BAD_MAGIC


def test_validate_candidate_include_version_runs_gate_seven(tmp_path):
    binary = macho(tmp_path / "chrome")
    candidate = bp.BrowserCandidate(
        engine=bp.ENGINE_CHROMIUM,
        source=bp.SOURCE_SYSTEM,
        path=str(binary),
        channel=bp.CHANNEL_STABLE,
    )

    result = validate.validate_candidate(
        candidate,
        bp.host_info("darwin", arch="arm64"),
        include_version=True,
        version_runner=lambda path: (0, "Google Chrome 145.0.7632.46", ""),
    )

    assert result.version == "145.0.7632.46"


def test_validate_custom_firefox_requires_probe(tmp_path):
    binary = macho(tmp_path / "firefox")
    candidate = bp.BrowserCandidate(
        engine=bp.ENGINE_FIREFOX,
        source=bp.SOURCE_CUSTOM_ENV,
        path=str(binary),
        channel=bp.CHANNEL_UNKNOWN,
    )

    rejected = validate.validate_candidate(candidate, bp.host_info("darwin", arch="arm64"))
    passed = validate.validate_candidate(
        candidate,
        bp.host_info("darwin", arch="arm64"),
        prober=lambda engine, path: True,
    )

    assert rejected.ok is False
    assert rejected.reason == bp.REASON_NOT_PLAYWRIGHT_BUILD
    assert passed.ok is True


def test_validate_candidates_keeps_input_order_and_count(tmp_path):
    good = macho(tmp_path / "good")
    bad = _make(tmp_path / "bad", b"")
    items = tuple(
        bp.BrowserCandidate(
            engine=bp.ENGINE_CHROMIUM,
            source=bp.SOURCE_SYSTEM,
            path=str(path),
            channel=bp.CHANNEL_STABLE,
        )
        for path in (bad, good)
    )

    result = validate.validate_candidates(items, bp.host_info("darwin", arch="arm64"))

    assert [item.ok for item in result] == [False, True]
    assert [item.path for item in result] == [item.path for item in items]
