"""浏览器供给设置的纯读取层（计划书 §8.1 / §6.4）。

覆盖三类输入（9 键齐全 / 缺失 / 非法）、warning 注入、from_attributes、与 KunScan
归一语义对齐，以及「import 本模块不拉起 PySide6」的纯模块约束；另加 browser_paths
可选 settings 参数的接线用例（source 过滤 / 钉版 / 回滚模式忽略设置）。
"""

from __future__ import annotations

import json
import os
import platform
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from libs import browser_paths, browser_settings as bs
from libs.browser_provision import api, legacy, validate
from libs.browser_provision import types as bp

REPO_ROOT = Path(__file__).resolve().parents[1]
IS_WINDOWS = os.name == "nt"


# --------------------------------------------------------------------------- #
# 测试工具
# --------------------------------------------------------------------------- #


def _write_ini(path: Path, values: dict[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# setting.ini（测试用）", "; 注释不参与解析", ""]
    for key, value in values.items():
        lines.append(f"{key} = {value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _host_binary_bytes() -> bytes:
    machine = bp.normalize_arch(platform.machine())
    system = platform.system().lower()
    if system == "darwin":
        cputype = 0x0100000C if machine == "arm64" else 0x01000007
        return b"\xcf\xfa\xed\xfe" + struct.pack("<I", cputype) + bytes(28)
    if system == "windows":
        pe_machine = {"arm64": 0xAA64, "x86_64": 0x8664, "x86": 0x014C}.get(
            machine, 0x8664
        )
        header = bytearray(0x40)
        header[0:2] = b"MZ"
        struct.pack_into("<I", header, 0x3C, 0x40)
        return bytes(header) + b"PE\x00\x00" + struct.pack("<H", pe_machine) + bytes(64)
    elf_machine = {"x86_64": 0x3E, "arm64": 0xB7, "x86": 0x03}.get(machine, 0x3E)
    return (
        b"\x7fELF"
        + bytes([2, 1, 1])
        + bytes(11)
        + struct.pack("<H", elf_machine)
        + bytes(16)
    )


def _write_host_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_host_binary_bytes())
    if os.name == "posix":
        path.chmod(0o755)
    return path


def _browser_name() -> str:
    return "chrome.exe" if IS_WINDOWS else "Google Chrome"


@pytest.fixture
def temp_binaries_allowed(monkeypatch: pytest.MonkeyPatch):
    """闸门⑤默认拒绝 /tmp 下的可执行文件；假二进制只能落临时目录，按需放行。"""
    monkeypatch.setattr(validate, "REFUSED_TEMP_DIRS", ())


@pytest.fixture(autouse=True)
def clean_browser_env(monkeypatch: pytest.MonkeyPatch):
    for name in (
        "SCOPE_BROWSER_CHROME_PATH",
        "KUNKUN_CHROME_PATH",
        "SCOPE_BROWSER_FIREFOX_PATH",
        "KUNKUN_FIREFOX_PATH",
        legacy.PROVISION_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    api.invalidate()
    yield
    api.invalidate()


# --------------------------------------------------------------------------- #
# 1. 九键：齐全 / 缺失 / 非法
# --------------------------------------------------------------------------- #


def test_missing_file_returns_all_defaults(tmp_path: Path) -> None:
    settings = bs.read_ini(tmp_path / "not-there.ini")

    assert settings == bs.BrowserSettings()
    assert settings.to_dict() == bs.BROWSER_INI_DEFAULTS
    assert set(settings.to_dict()) == set(bs.BROWSER_INI_KEYS) == set(settings.to_dict())


def test_reads_all_nine_keys_with_normalization(tmp_path: Path) -> None:
    ini = _write_ini(
        tmp_path / "setting.ini",
        {
            "browserEngine": " chromium ",
            "browserChromePath": '"/opt/google/chrome"',
            "browserFirefoxPath": "  /opt/firefox  ",
            "browserSource": " MANAGED ",
            "browserPinnedVersion": " 1509 ",
            "browserAutoInit": "never",
            "browserMirror": "https://mirror.example/playwright/",
            "browserDownloadProxy": "system",
            "browserSetupSeen": "true",
        },
    )
    warnings: list[str] = []

    settings = bs.read_ini(ini, warn=warnings.append)

    assert warnings == []
    assert settings.engine == "chromium"
    assert settings.chrome_path == "/opt/google/chrome"
    assert settings.firefox_path == "/opt/firefox"
    assert settings.source == "managed"
    assert settings.pinned_version == "1509"
    assert settings.auto_init == "never"
    assert settings.mirror == "https://mirror.example/playwright"
    assert settings.download_proxy == "system"
    assert settings.setup_seen == "1"


def test_missing_keys_fall_back_to_defaults(tmp_path: Path) -> None:
    ini = _write_ini(
        tmp_path / "setting.ini", {"browserEngine": "firefox", "browserSource": "system"}
    )

    settings = bs.read_ini(ini)

    assert settings.engine == "firefox"
    assert settings.source == "system"
    assert settings.download_proxy == "task"
    assert settings.auto_init == "ask"
    assert settings.setup_seen == "0"
    assert settings.mirror == ""
    assert settings.pinned_version == ""


def test_invalid_values_fall_back_with_one_warning_each(tmp_path: Path) -> None:
    ini = _write_ini(
        tmp_path / "setting.ini",
        {
            "browserEngine": "chrome",
            "browserSource": "镜像",
            "browserAutoInit": "sometimes",
            "browserDownloadProxy": "vpn",
            "browserSetupSeen": "2",
            "browserMirror": "ftp://mirror.example",
        },
    )
    warnings: list[str] = []

    settings = bs.read_ini(ini, warn=warnings.append)

    assert settings.engine == "auto"
    assert settings.source == "auto"
    assert settings.auto_init == "ask"
    assert settings.download_proxy == "task"
    assert settings.setup_seen == "0"
    assert settings.mirror == ""
    assert len(warnings) == 6, warnings
    for key in (
        "browserEngine",
        "browserSource",
        "browserAutoInit",
        "browserDownloadProxy",
        "browserSetupSeen",
        "browserMirror",
    ):
        assert any(key in message for message in warnings), (key, warnings)


def test_blank_values_are_silent(tmp_path: Path) -> None:
    ini = _write_ini(
        tmp_path / "setting.ini",
        {
            "browserEngine": "",
            "browserSource": "   ",
            "browserAutoInit": "",
            "browserDownloadProxy": "",
            "browserSetupSeen": "",
            "browserMirror": "",
            "browserPinnedVersion": "  ",
            "browserChromePath": "",
            "browserFirefoxPath": "",
        },
    )
    warnings: list[str] = []

    settings = bs.read_ini(ini, warn=warnings.append)

    assert warnings == []
    assert settings == bs.BrowserSettings()


@pytest.mark.parametrize(
    ("raw", "expected"), (("true", "1"), ("YES", "1"), ("on", "1"), ("false", "0"), ("off", "0"))
)
def test_setup_seen_truthy_and_falsy_forms(raw: str, expected: str) -> None:
    assert bs.normalize_browser_setup_seen(raw) == expected


def test_mirror_keeps_http_with_warning_but_rejects_other_schemes() -> None:
    warnings: list[str] = []
    assert bs.normalize_browser_mirror("http://mirror.local/x/", warn=warnings.append) == (
        "http://mirror.local/x"
    )
    assert any("SCOPE_ALLOW_INSECURE_BROWSER_MIRROR" in message for message in warnings)

    warnings.clear()
    assert bs.normalize_browser_mirror("file:///tmp/x", warn=warnings.append) == ""
    assert len(warnings) == 1


def test_unknown_ini_keys_are_ignored(tmp_path: Path) -> None:
    ini = _write_ini(
        tmp_path / "setting.ini",
        {"proxyUrl": "socks5://127.0.0.1:1080", "browserSource": "custom"},
    )

    settings = bs.read_ini(ini)

    assert settings.source == "custom"
    assert settings == bs.BrowserSettings(source="custom")


# --------------------------------------------------------------------------- #
# 2. from_attributes / 便捷方法
# --------------------------------------------------------------------------- #


class _GuiLike:
    browserEngine = "firefox"
    browserChromePath = '"C:/chrome.exe"'
    browserSource = "custom"
    browserPinnedVersion = "1509"
    browserDownloadProxy = "none"
    browserSetupSeen = "1"


def test_from_attributes_matches_read_ini() -> None:
    settings = bs.from_attributes(_GuiLike())

    assert settings.engine == "firefox"
    assert settings.chrome_path == "C:/chrome.exe"
    assert settings.source == "custom"
    assert settings.pinned_version == "1509"
    assert settings.download_proxy == "none"
    assert settings.setup_seen == "1"
    assert settings.auto_init == "ask"
    assert settings.mirror == ""


def test_from_attributes_missing_attributes_use_defaults() -> None:
    assert bs.from_attributes(object()) == bs.BrowserSettings()


def test_summary_and_with_overrides() -> None:
    settings = bs.BrowserSettings(source="system", pinned_version="1509")
    assert settings.summary() == {
        "engine": "auto",
        "source": "system",
        "pinned": "1509",
        "download_proxy": "task",
    }
    overridden = settings.with_overrides(source="managed", download_proxy=None)
    assert overridden.source == "managed"
    assert overridden.download_proxy == "task"
    assert settings.with_overrides() is settings


def test_is_valid_source() -> None:
    assert bs.is_valid_source("SYSTEM") is True
    assert bs.is_valid_source("auto") is True
    assert bs.is_valid_source("镜像") is False
    assert bs.is_valid_source(None) is False


# --------------------------------------------------------------------------- #
# 3. 纯模块：import 期不拉起 PySide6 / KunScan
# --------------------------------------------------------------------------- #


def test_import_does_not_pull_qt_or_kunscan() -> None:
    code = (
        "import sys, libs.browser_settings\n"
        "print([name for name in sys.modules if 'PySide6' in name])\n"
        "print('libs.KunScan' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "[]", lines
    assert lines[1] == "False", lines


# --------------------------------------------------------------------------- #
# 4. 归一语义与 KunScan 现行实现逐字一致
# --------------------------------------------------------------------------- #


def test_constants_match_kunscan() -> None:
    from libs import KunScan

    assert bs.BROWSER_INI_KEYS == KunScan.BROWSER_INI_KEYS
    assert bs.BROWSER_INI_DEFAULTS == KunScan.BROWSER_INI_DEFAULTS
    assert bs.BROWSER_ENGINE_CHOICES == KunScan.BROWSER_ENGINE_CHOICES
    assert bs.BROWSER_SOURCE_CHOICES == KunScan.BROWSER_SOURCE_CHOICES
    assert bs.BROWSER_AUTO_INIT_CHOICES == KunScan.BROWSER_AUTO_INIT_CHOICES
    assert bs.BROWSER_DOWNLOAD_PROXY_CHOICES == KunScan.BROWSER_DOWNLOAD_PROXY_CHOICES
    for name in (
        "BROWSER_ENGINE_INI_KEY",
        "BROWSER_CHROME_PATH_INI_KEY",
        "BROWSER_FIREFOX_PATH_INI_KEY",
        "BROWSER_SOURCE_INI_KEY",
        "BROWSER_PINNED_VERSION_INI_KEY",
        "BROWSER_AUTO_INIT_INI_KEY",
        "BROWSER_MIRROR_INI_KEY",
        "BROWSER_DOWNLOAD_PROXY_INI_KEY",
        "BROWSER_SETUP_SEEN_INI_KEY",
    ):
        assert getattr(bs, name) == getattr(KunScan, name), name


def test_normalizers_match_kunscan() -> None:
    from libs import KunScan

    source_values = (None, "", "auto", "SYSTEM", " managed ", "custom", "foo")
    for value in source_values:
        assert bs.normalize_browser_source(value) == KunScan.normalize_browser_source(value)
        assert bs.normalize_browser_auto_init(value) == KunScan.normalize_browser_auto_init(value)
        assert bs.normalize_browser_download_proxy(value) == (
            KunScan.normalize_browser_download_proxy(value)
        )
    for value in (None, "", "auto", "CHROMIUM", "Firefox", "chrome"):
        assert bs.normalize_browser_engine(value) == KunScan.normalize_browser_engine(value)
    for value in (None, "", "0", "1", "TRUE", "off", "yes", "2"):
        assert bs.normalize_browser_setup_seen(value) == (
            KunScan.normalize_browser_setup_seen(value)
        )
    for value in ('  "x"  ', "plain", '""', None):
        assert bs.normalize_browser_path(value) == KunScan.normalize_browser_path(value)
        assert bs.normalize_browser_pinned_version(value) == (
            KunScan.normalize_browser_pinned_version(value)
        )
    for value in ("https://a/b/", "http://a/b", "ftp://x", "", None):
        assert bs.normalize_browser_mirror(value) == KunScan.normalize_browser_mirror(value)


# --------------------------------------------------------------------------- #
# 5. browser_paths 的可选 settings 参数（source 过滤 / 钉版 / 回滚忽略）
# --------------------------------------------------------------------------- #


def test_resolve_chrome_without_settings_keeps_legacy_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chrome = _write_host_binary(tmp_path / _browser_name())
    monkeypatch.setenv("SCOPE_BROWSER_CHROME_PATH", str(chrome))

    expected = api.legacy_executable(
        api.ENGINE_CHROMIUM, exists=os.path.exists, which=browser_paths.shutil.which
    )
    assert browser_paths.resolve_chrome_path() == expected == str(chrome)


def test_resolve_chrome_settings_source_filters_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    chrome = _write_host_binary(tmp_path / _browser_name())
    monkeypatch.setenv("SCOPE_BROWSER_CHROME_PATH", str(chrome))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    # custom 只认显式路径（环境变量）：应命中我们造的二进制。
    custom = bs.BrowserSettings(source="custom")
    assert browser_paths.resolve_chrome_path(settings=custom) == str(chrome)

    # system 把 custom_env 过滤掉：不可能再返回这个路径（本机有系统 Chrome 就返回它，
    # 没有就返回 None；两种仓库态都不该是我们的临时文件）。
    api.invalidate()
    system = bs.BrowserSettings(source="system")
    assert browser_paths.resolve_chrome_path(settings=system) != str(chrome)


def test_resolve_chrome_settings_pinned_version_mismatch_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    chrome = _write_host_binary(tmp_path / _browser_name())
    monkeypatch.setenv("SCOPE_BROWSER_CHROME_PATH", str(chrome))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    pinned = bs.BrowserSettings(source="auto", pinned_version="9999.0.0")
    api.invalidate()
    assert browser_paths.resolve_chrome_path(settings=pinned) is None


def test_legacy_mode_ignores_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "app"
    packaged = base / "firefox" / "firefox"
    packaged.parent.mkdir(parents=True)
    packaged.write_text("", encoding="utf-8")
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)
    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")

    # 回滚模式走 2.9.0 冻结表：pinned/source 一律不参与，空文件也算命中。
    settings = bs.BrowserSettings(source="system", pinned_version="9999.0.0")
    assert (
        browser_paths.resolve_firefox_path(base, platform_name="linux", settings=settings)
        == str(packaged)
    )
