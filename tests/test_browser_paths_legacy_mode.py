"""SCOPE_BROWSER_PROVISION=legacy 回滚分派的调用点接线测试（计划书 §10.2 / D8）。

t12 的 tests/test_browser_provision_legacy.py 覆盖 legacy 模块内部语义（冻结表与
2.9.0 参考实现逐条对比）；这里只验证 libs/browser_paths 的两个 resolve_* 真的分派
过去，而不是继续走新链路。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from libs import browser_paths
from libs.browser_provision import api, cli, legacy, manifest, resolve
from libs.browser_provision import types as bp

PLATFORMS = ("win32", "darwin", "linux")
HOST_ARCH = bp.host_info().arch

_WHICH_NAME = {"win32": "chrome.exe", "darwin": "google-chrome", "linux": "google-chrome"}

_FIREFOX_LAYOUT = {
    "win32": ("firefox", "firefox.exe"),
    "darwin": ("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),
    "linux": ("firefox", "firefox"),
}


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


def _which_stub(targets: dict[str, str]):
    return lambda name: targets.get(name)


def _exists_only(allowed: set[str]):
    return lambda path: str(path) in allowed


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """HOME / Playwright 缓存 / 路径环境变量全部隔离，避免本机真实浏览器串味。"""
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "empty-cache"
    cache.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    for name in (
        "SCOPE_BROWSER_CHROME_PATH",
        "KUNKUN_CHROME_PATH",
        "SCOPE_BROWSER_FIREFOX_PATH",
        "KUNKUN_FIREFOX_PATH",
        legacy.PROVISION_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(api, "MANAGED_PATH_PROVIDER", lambda engine: ())
    yield


@pytest.mark.parametrize("platform_name", PLATFORMS)
@pytest.mark.parametrize("engine", (bp.ENGINE_CHROMIUM, bp.ENGINE_FIREFOX))
@pytest.mark.parametrize(
    ("env_value", "expected_branch"),
    (
        pytest.param(None, "auto", id="unset"),
        pytest.param("auto", "auto", id="auto"),
        pytest.param("legacy", "legacy", id="legacy"),
        pytest.param(" LEGACY ", "legacy", id="legacy-trimmed"),
    ),
)
def test_resolve_dispatches_by_provision_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_env,
    platform_name: str,
    engine: str,
    env_value: str | None,
    expected_branch: str,
) -> None:
    chrome = _write(tmp_path / "bin" / "chrome")
    base = tmp_path / "app"
    firefox = _write(base.joinpath(*_FIREFOX_LAYOUT[platform_name]))

    which_names = {
        _WHICH_NAME[platform_name],
        "chrome",
        "chromium",
        "google-chrome",
        "google-chrome-stable",
        "chromium-browser",
        "chrome.exe",
        "firefox",
        "firefox-bin",
    }
    monkeypatch.setattr(
        browser_paths.shutil,
        "which",
        _which_stub({name: str(chrome) for name in which_names}),
    )
    monkeypatch.setattr(
        browser_paths.os.path,
        "exists",
        _exists_only({str(chrome), str(firefox)}),
    )
    if env_value is not None:
        monkeypatch.setenv(legacy.PROVISION_ENV, env_value)

    calls: list[str] = []
    real_legacy = legacy.resolve_executable
    real_auto = api.legacy_executable
    monkeypatch.setattr(
        legacy,
        "resolve_executable",
        lambda target, **kwargs: (calls.append("legacy"), real_legacy(target, **kwargs))[1],
    )
    monkeypatch.setattr(
        api,
        "legacy_executable",
        lambda target, **kwargs: (calls.append("auto"), real_auto(target, **kwargs))[1],
    )

    if engine == bp.ENGINE_CHROMIUM:
        result = browser_paths.resolve_chrome_path(platform_name=platform_name)
        expected = str(chrome)
    else:
        result = browser_paths.resolve_firefox_path(base, platform_name=platform_name)
        expected = str(firefox)

    assert result == expected
    assert calls == [expected_branch], f"三态分派错误：env={env_value!r} calls={calls}"


def test_legacy_mode_does_not_import_or_call_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_env
) -> None:
    chrome = _write(tmp_path / "bin" / "chrome")
    base = tmp_path / "app"
    firefox = _write(base / "firefox" / "firefox")
    monkeypatch.setattr(
        browser_paths.shutil,
        "which",
        _which_stub(
            {
                name: str(chrome)
                for name in (
                    "google-chrome",
                    "google-chrome-stable",
                    "chromium",
                    "chromium-browser",
                )
            }
        ),
    )
    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")

    def _boom(*_args, **_kwargs):
        raise AssertionError("legacy 模式不得 import / 调用 api")

    monkeypatch.setattr(api, "legacy_executable", _boom)
    monkeypatch.setattr(api, "current_executable", _boom)
    monkeypatch.setitem(sys.modules, "libs.browser_provision.api", None)
    monkeypatch.setattr(manifest, "load", _boom)
    monkeypatch.setattr(manifest, "browsers_dir", _boom)

    assert browser_paths.resolve_chrome_path(platform_name="linux") == str(chrome)
    assert browser_paths.resolve_firefox_path(base, platform_name="linux") == str(firefox)


def test_legacy_mode_ignores_managed_install_while_auto_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "empty-cache"
    cache.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    for name in (
        "SCOPE_BROWSER_CHROME_PATH",
        "KUNKUN_CHROME_PATH",
        "SCOPE_BROWSER_FIREFOX_PATH",
        "KUNKUN_FIREFOX_PATH",
        legacy.PROVISION_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(api, "MANAGED_PATH_PROVIDER", None)
    api.invalidate()

    base = tmp_path / "app"
    packaged = _write(base / "firefox" / "firefox")
    browsers = tmp_path / "browsers"
    managed = _write(browsers / "firefox" / "legacy-146.0.1" / "firefox" / "firefox")
    record = manifest.InstallRecord(
        version="legacy-146.0.1",
        path="firefox/legacy-146.0.1/firefox/firefox",
        browser_version="146.0.1",
        source=bp.SOURCE_MANAGED,
        sha256="0" * 64,
        size_bytes=1,
        installed_at="2026-11-26T10:00:00+08:00",
        verified_at="",
        status="ok",
    )
    manifest.write(
        manifest.add_install(manifest.empty(), bp.ENGINE_FIREFOX, record), browsers
    )
    monkeypatch.setattr(manifest, "browsers_dir", lambda root=None: browsers)
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        browser_paths.os.path,
        "exists",
        _exists_only({str(packaged), str(managed)}),
    )

    assert browser_paths.resolve_firefox_path(base, platform_name="linux") == str(managed)

    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")
    assert browser_paths.resolve_firefox_path(base, platform_name="linux") == str(packaged)


def test_auto_mode_matches_compat_shell_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_env
) -> None:
    chrome = _write(tmp_path / "bin" / "chrome")
    monkeypatch.setenv("SCOPE_BROWSER_CHROME_PATH", str(chrome))
    expected_chrome = api.legacy_executable(
        api.ENGINE_CHROMIUM, exists=os.path.exists, which=browser_paths.shutil.which
    )
    assert browser_paths.resolve_chrome_path(platform_name="darwin") == expected_chrome
    assert expected_chrome == str(chrome)

    base = tmp_path / "app"
    firefox = _write(base / "firefox" / "firefox")
    expected_firefox = api.legacy_executable(
        api.ENGINE_FIREFOX,
        base_path=base,
        platform_name="linux",
        exists=os.path.exists,
        which=browser_paths.shutil.which,
    )
    assert (
        browser_paths.resolve_firefox_path(base, platform_name="linux")
        == expected_firefox
        == str(firefox)
    )


def _candidate(engine: str = bp.ENGINE_CHROMIUM) -> bp.BrowserCandidate:
    return bp.BrowserCandidate(
        engine=engine,
        source=bp.SOURCE_SYSTEM,
        path="/usr/bin/google-chrome",
        channel=bp.CHANNEL_STABLE,
        version="145.0.7632.46",
        arch=HOST_ARCH,
        ok=True,
        reason=bp.REASON_OK,
    )


def _report(*selections: resolve.EngineSelection) -> resolve.ProvisionReport:
    return resolve.ProvisionReport(selections=selections, host_arch=HOST_ARCH)


def _selection(engine: str, *, ranked=()) -> resolve.EngineSelection:
    return resolve.EngineSelection(
        engine=engine, selected=ranked[0] if ranked else None, ranked=tuple(ranked)
    )


def test_status_shows_legacy_banner_and_keeps_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_lock_table", lambda *_a, **_k: None)
    report = _report(
        _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
        _selection(bp.ENGINE_FIREFOX),
    )

    monkeypatch.delenv(legacy.PROVISION_ENV, raising=False)
    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report) == 0
    auto_out = capsys.readouterr().out
    assert cli.LEGACY_MODE_BANNER not in auto_out

    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")
    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report) == 0
    legacy_out = capsys.readouterr().out
    assert legacy_out.splitlines()[0] == cli.LEGACY_MODE_BANNER
    assert "Chrome / Chromium" in legacy_out

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=tmp_path, report=report)
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["provision_mode"] == "legacy"

    empty = _report(_selection(bp.ENGINE_CHROMIUM), _selection(bp.ENGINE_FIREFOX))
    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=empty)
        == cli.EXIT_NO_CANDIDATE
    )
