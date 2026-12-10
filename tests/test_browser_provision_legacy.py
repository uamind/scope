"""legacy 回滚开关与老用户迁移单测（计划书 §10 / AC-7 / T12）。

三类必覆盖（任务验收口径）：

1. **回滚开关**：`SCOPE_BROWSER_PROVISION=legacy` → 只走 2.9.0 纯探测
   （不下载、不读 manifest、不认 `<runtime>/browsers/`）；
2. **逐字一致**：本文件冻结了一份 2.9.0 的 `libs/browser_paths.py`
   （从 `git show 4acfe7d:libs/browser_paths.py` 抄下来，只把 IO 换成注入），
   与 `legacy.legacy_*_path()` 在同一批假目录树上逐条对比（AC-7 的快照对比）。
   参考实现**故意与实现分开写**：改 `legacy.py` 的表却不改这里 → 立刻红；
3. **迁移**：同盘 rename / 跨盘 copy+校验+删源 / 各类失败保留原目录 /
   manifest 登记 / marker / 幂等 / 回滚模式下不动 `browsers/`。
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest

from libs.browser_provision import errors, legacy, manifest, resolve
from libs.browser_provision import types as bp

# ================================================================ 2.9.0 参考实现
#
# 下面这段是 2.9.0 `libs/browser_paths.py` 的原样逻辑，只把
# `os.environ / shutil.which / os.path.exists / Path.home()` 换成注入参数，
# 以便在三平台假目录树上跑（AC-7 的「快照对比」对照物）。
# **不要把它改成 import legacy 的实现**：那就失去了对照意义。

REF_FIREFOX_RELATIVE = {
    "win32": ("firefox/firefox.exe", "Firefox/firefox.exe"),
    "darwin": (
        "firefox/Nightly.app/Contents/MacOS/firefox",
        "Firefox.app/Contents/MacOS/firefox",
        "firefox/Firefox.app/Contents/MacOS/firefox",
        "firefox/firefox",
    ),
    "linux": ("firefox/firefox", "firefox/firefox-bin"),
}

REF_CHROME_CANDIDATES = {
    "win32": (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Chromium\Application\chrome.exe",
    ),
    "darwin": (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    ),
    "linux": (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
    ),
}

REF_CHROME_WHICH = {
    "win32": ("chrome.exe", "msedge.exe"),
    "darwin": ("google-chrome", "chromium", "chrome"),
    "linux": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
}

REF_CACHE_FIREFOX = {
    "win32": ("firefox/firefox.exe",),
    "darwin": ("firefox/Nightly.app/Contents/MacOS/firefox",),
    "linux": ("firefox/firefox", "firefox/firefox-bin"),
}

REF_CACHE_CHROMIUM = {
    "win32": ("chrome-win/chrome.exe",),
    "darwin": (
        "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    ),
    "linux": ("chrome-linux/chrome", "chrome-linux/chrome-wrapper"),
}


def ref_platform_key(platform_name: str | None = None) -> str:
    name = platform_name or sys.platform
    if name.startswith("linux"):
        return "linux"
    if name.startswith("win"):
        return "win32"
    return name


def ref_existing(candidates, exists):
    for candidate in candidates:
        if candidate and exists(candidate):
            return candidate
    return None


def ref_cache_roots(platform_name, environ, home):
    env_path = environ.get("PLAYWRIGHT_BROWSERS_PATH")
    roots = []
    if env_path and env_path not in {"0", "false", "False"}:
        roots.append(Path(env_path).expanduser())

    key = ref_platform_key(platform_name)
    home = Path(home)
    if key == "darwin":
        roots.append(home / "Library" / "Caches" / "ms-playwright")
    elif key == "win32":
        local_app_data = environ.get("LOCALAPPDATA")
        if local_app_data:
            roots.append(Path(local_app_data) / "ms-playwright")
    else:
        roots.append(home / ".cache" / "ms-playwright")

    seen = set()
    unique = []
    for root in roots:
        resolved = root.expanduser()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def ref_cache_revision(path: Path) -> int:
    try:
        return int(path.name.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return -1


def ref_cache_executable(prefix, relative_candidates, platform_name, environ, home, exists):
    for root in ref_cache_roots(platform_name, environ, home):
        if not root.exists():
            continue
        browser_dirs = sorted(
            root.glob(f"{prefix}-*"), key=ref_cache_revision, reverse=True
        )
        for browser_dir in browser_dirs:
            found = ref_existing(
                [str(browser_dir / relative) for relative in relative_candidates],
                exists,
            )
            if found:
                return found
    return None


def ref_firefox_path(base_path, platform_name=None, *, environ, which, exists, home):
    env_path = environ.get("KUNKUN_FIREFOX_PATH")
    if env_path and exists(env_path):
        return env_path

    key = ref_platform_key(platform_name)
    base = Path(base_path)
    relative_candidates = REF_FIREFOX_RELATIVE.get(key, REF_FIREFOX_RELATIVE["linux"])
    found = ref_existing(
        [str(base / relative) for relative in relative_candidates], exists
    )
    if found:
        return found

    found = ref_cache_executable(
        "firefox",
        REF_CACHE_FIREFOX.get(key, ()),
        platform_name,
        environ,
        home,
        exists,
    )
    if found:
        return found

    for command in ("firefox", "firefox-bin"):
        found = which(command)
        if found:
            return found
    return None


def ref_chrome_path(platform_name=None, *, environ, which, exists, home):
    env_path = environ.get("KUNKUN_CHROME_PATH")
    if env_path and exists(env_path):
        return env_path

    key = ref_platform_key(platform_name)
    for command in REF_CHROME_WHICH.get(key, ("google-chrome", "chromium")):
        found = which(command)
        if found:
            return found

    found = ref_existing(REF_CHROME_CANDIDATES.get(key, ()), exists)
    if found:
        return found

    return ref_cache_executable(
        "chromium",
        REF_CACHE_CHROMIUM.get(key, ()),
        platform_name,
        environ,
        home,
        exists,
    )


# ================================================================ 公共工具


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _build_scenario(name: str, tmp_path: Path):
    """构造一个假目录树场景，返回 `(base, platforms, environ, which_map, exists)`。"""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    base = tmp_path / "app"
    base.mkdir(parents=True, exist_ok=True)
    environ: dict[str, str] = {}
    which_map: dict[str, str] = {}
    platforms = ["linux", "darwin", "win32"]
    exists = os.path.exists

    if name == "empty":
        return base, platforms, environ, which_map, exists
    if name == "env_override":
        firefox = _touch(tmp_path / "custom" / "firefox")
        chrome = _touch(tmp_path / "custom" / "chrome")
        environ["KUNKUN_FIREFOX_PATH"] = str(firefox)
        environ["KUNKUN_CHROME_PATH"] = str(chrome)
        return base, platforms, environ, which_map, exists
    if name == "env_override_missing":
        environ["KUNKUN_FIREFOX_PATH"] = str(tmp_path / "nope" / "firefox")
        environ["KUNKUN_CHROME_PATH"] = str(tmp_path / "nope" / "chrome")
        return base, platforms, environ, which_map, exists
    if name == "packaged_firefox_linux":
        _touch(base / "firefox" / "firefox")
        return base, ["linux"], environ, which_map, exists
    if name == "packaged_firefox_darwin":
        _touch(base / "firefox" / "Nightly.app" / "Contents" / "MacOS" / "firefox")
        return base, ["darwin"], environ, which_map, exists
    if name == "cache_firefox_prefers_higher_revision":
        _touch(home / ".cache" / "ms-playwright" / "firefox-1509" / "firefox" / "firefox")
        _touch(home / ".cache" / "ms-playwright" / "firefox-1511" / "firefox" / "firefox")
        return base, ["linux"], environ, which_map, exists
    if name == "cache_firefox_env_root":
        root = tmp_path / "pw_cache"
        _touch(root / "firefox-1600" / "firefox" / "firefox")
        environ["PLAYWRIGHT_BROWSERS_PATH"] = str(root)
        return base, ["linux"], environ, which_map, exists
    if name == "which_firefox":
        which_map["firefox"] = str(_touch(tmp_path / "bin" / "firefox"))
        return base, ["linux"], environ, which_map, exists
    if name == "which_chrome":
        which_map["chromium"] = str(_touch(tmp_path / "bin" / "chromium"))
        return base, ["linux"], environ, which_map, exists
    if name == "cache_chrome_linux":
        _touch(
            home / ".cache" / "ms-playwright" / "chromium-1217" / "chrome-linux" / "chrome",
            b"\x7fELF",
        )
        return base, ["linux"], environ, which_map, exists
    if name == "cache_chrome_darwin":
        _touch(
            home
            / "Library"
            / "Caches"
            / "ms-playwright"
            / "chromium-1217"
            / "chrome-mac-arm64"
            / "Google Chrome for Testing.app"
            / "Contents"
            / "MacOS"
            / "Google Chrome for Testing"
        )
        return base, ["darwin"], environ, which_map, exists
    if name == "chrome_absolute_linux":
        # /usr/bin 在测试机上造不出来：用注入的 exists 模拟「绝对路径命中」分支。
        return (
            base,
            ["linux"],
            environ,
            which_map,
            lambda path: path == "/usr/bin/chromium",
        )
    raise AssertionError(f"未知场景：{name}")


SCENARIOS = (
    "empty",
    "env_override",
    "env_override_missing",
    "packaged_firefox_linux",
    "packaged_firefox_darwin",
    "cache_firefox_prefers_higher_revision",
    "cache_firefox_env_root",
    "which_firefox",
    "which_chrome",
    "cache_chrome_linux",
    "cache_chrome_darwin",
    "chrome_absolute_linux",
)


def _scenario_kwargs(environ, which_map, exists, tmp_path):
    return {
        "environ": environ,
        "which": which_map.get,
        "exists": exists,
        "home": tmp_path / "home",
    }


# ================================================================ AC-7：与 2.9.0 逐字一致


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_legacy_paths_match_2_9_0_reference(scenario, tmp_path):
    base, platforms, environ, which_map, exists = _build_scenario(scenario, tmp_path)
    kwargs = _scenario_kwargs(environ, which_map, exists, tmp_path)

    for platform_name in platforms:
        assert legacy.legacy_firefox_path(base, platform_name, **kwargs) == ref_firefox_path(
            base, platform_name, **kwargs
        ), f"{scenario}/{platform_name}/firefox"
        assert legacy.legacy_chrome_path(platform_name, **kwargs) == ref_chrome_path(
            platform_name, **kwargs
        ), f"{scenario}/{platform_name}/chromium"


def test_reference_comparison_is_not_vacuous(tmp_path):
    """场景必须真的命中候选，否则「两边都 None」的对比等于没测。"""
    base, _, environ, which_map, exists = _build_scenario(
        "packaged_firefox_linux", tmp_path
    )
    kwargs = _scenario_kwargs(environ, which_map, exists, tmp_path)
    assert legacy.legacy_firefox_path(base, "linux", **kwargs) == str(
        base / "firefox" / "firefox"
    )

    base, _, environ, which_map, exists = _build_scenario("which_chrome", tmp_path)
    kwargs = _scenario_kwargs(environ, which_map, exists, tmp_path)
    assert legacy.legacy_chrome_path("linux", **kwargs) == which_map["chromium"]


def test_legacy_env_reads_renamed_paths_first(tmp_path):
    """有意差异：新名 `SCOPE_BROWSER_*_PATH` 优先，旧名 `KUNKUN_*_PATH` 仍生效。"""
    old = _touch(tmp_path / "old_firefox")
    new = _touch(tmp_path / "new_firefox")
    base = tmp_path / "app"
    kwargs = {
        "environ": {
            "KUNKUN_FIREFOX_PATH": str(old),
            "SCOPE_BROWSER_FIREFOX_PATH": str(new),
        },
        "which": lambda name: None,
        "exists": os.path.exists,
        "home": tmp_path / "home",
    }
    assert legacy.legacy_firefox_path(base, "linux", **kwargs) == str(new)

    kwargs["environ"] = {"KUNKUN_FIREFOX_PATH": str(old)}
    assert legacy.legacy_firefox_path(base, "linux", **kwargs) == str(old)


# ================================================================ 回滚开关


@pytest.mark.parametrize("raw", [None, "", "   ", "auto", "AUTO"])
def test_provision_mode_defaults_to_auto(raw):
    environ = {} if raw is None else {legacy.PROVISION_ENV: raw}
    assert legacy.provision_mode(environ) == legacy.MODE_AUTO
    assert legacy.legacy_mode_enabled(environ) is False


@pytest.mark.parametrize("raw", ["legacy", "LEGACY", "  Legacy  "])
def test_provision_mode_accepts_legacy_case_insensitively(raw):
    environ = {legacy.PROVISION_ENV: raw}
    assert legacy.provision_mode(environ) == legacy.MODE_LEGACY
    assert legacy.legacy_mode_enabled(environ) is True


def test_provision_mode_unknown_value_falls_back_to_auto():
    assert legacy.provision_mode({legacy.PROVISION_ENV: "off"}) == legacy.MODE_AUTO


def _manifest_with_managed_firefox(browsers: Path) -> Path:
    executable = _touch(browsers / "firefox" / "1509" / "firefox.exe", b"MZ managed")
    record = manifest.InstallRecord(
        version="1509",
        path="firefox/1509/firefox.exe",
        browser_version="140.0",
        source=bp.SOURCE_MANAGED,
        installed_at="2026-11-26T18:00:00+08:00",
        verified_at="2026-11-26T18:00:00+08:00",
        status=manifest.STATUS_OK,
    )
    manifest.write(manifest.add_install(manifest.empty(), "firefox", record), browsers)
    return executable


def _boom(*args, **kwargs):
    raise AssertionError("legacy 模式不得读取 manifest，也不得走新入口")


def test_legacy_mode_returns_packaged_binary_without_reading_manifest(
    tmp_path, monkeypatch
):
    base = tmp_path / "app"
    packaged = _touch(base / "firefox" / "firefox.exe", b"")  # 0 字节：2.9.0 也算命中
    browsers = tmp_path / "runtime" / "browsers"
    managed = _manifest_with_managed_firefox(browsers)

    monkeypatch.setattr(manifest, "load", _boom)
    from libs.browser_provision import api

    monkeypatch.setattr(api, "current_executable", _boom)

    result = legacy.resolve_executable(
        legacy.ENGINE_FIREFOX,
        base_path=base,
        platform_name="win32",
        environ={legacy.PROVISION_ENV: legacy.MODE_LEGACY},
        which=lambda name: None,
        home=tmp_path,
    )
    assert result == str(packaged)
    assert managed.is_file()  # 托管安装确实在位，legacy 就是不认它


def test_legacy_mode_does_not_see_managed_installs(tmp_path, monkeypatch):
    browsers = tmp_path / "runtime" / "browsers"
    _manifest_with_managed_firefox(browsers)
    monkeypatch.setattr(manifest, "load", _boom)

    result = legacy.resolve_executable(
        legacy.ENGINE_FIREFOX,
        base_path=tmp_path / "app",
        platform_name="linux",
        environ={legacy.PROVISION_ENV: legacy.MODE_LEGACY},
        which=lambda name: None,
        home=tmp_path,
    )
    assert result is None


def test_auto_mode_delegates_to_current_executable(monkeypatch):
    from libs.browser_provision import api

    calls: list[tuple[str, dict]] = []

    def fake_current(engine, **kwargs):
        calls.append((engine, kwargs))
        return f"/managed/{engine}"

    monkeypatch.setattr(api, "current_executable", fake_current)

    assert legacy.resolve_executable("chromium", environ={}) == "/managed/chromium"
    assert calls and calls[0][0] == "chromium"


def test_resolve_executable_rejects_unknown_engine():
    with pytest.raises(ValueError):
        legacy.resolve_executable("webkit", environ={})


# ================================================================ 迁移


def _write_legacy_build(
    base: Path, *, version: str = "146.0.1", with_metadata: bool = True
) -> Path:
    """造一份 2.9.0 形态的随包 Firefox（Windows 布局：`firefox/firefox.exe`）。"""
    root = base / "firefox"
    (root / "browser").mkdir(parents=True)
    (root / "firefox.exe").write_bytes(b"MZ" + b"\x00" * 62)
    (root / "browser" / "omni.ja").write_bytes(b"x" * 128)
    if with_metadata:
        (root / "platform.ini").write_text(
            "[Build]\nBuildID=20260112105101\nMilestone=" + version + "\n",
            encoding="utf-8",
        )
        (root / "application.ini").write_text(
            "[App]\nName=Firefox\nVersion=" + version + "\n", encoding="utf-8"
        )
    return root


def _write_legacy_mac_build(base: Path, *, version: str = "146.0.1") -> Path:
    root = base / "firefox"
    resources = root / "Nightly.app" / "Contents" / "Resources"
    resources.mkdir(parents=True)
    executable = root / "Nightly.app" / "Contents" / "MacOS" / "firefox"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"\xcf\xfa\xed\xfe mac")
    (resources / "application.ini").write_text(
        "[App]\nVersion=" + version + "\n", encoding="utf-8"
    )
    return root


def _migrate(base: Path, browsers: Path, *, platform_name: str = "win32", **kwargs):
    return legacy.migrate_legacy_firefox(
        base_path=base,
        browsers_root=browsers,
        platform_name=platform_name,
        environ={legacy.PROVISION_ENV: legacy.MODE_AUTO},
        now="2026-11-27T09:30:00+08:00",
        invalidate_cache=False,
        **kwargs,
    )


def test_migrate_same_disk_renames_and_registers_manifest(tmp_path):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    result = _migrate(base, browsers)

    assert result is not None
    assert result.method == legacy.METHOD_RENAME
    assert result.source_removed is True
    assert result.version == "legacy-146.0.1"
    assert not source.exists()

    destination = browsers / "firefox" / "legacy-146.0.1"
    assert (destination / "firefox.exe").is_file()
    assert (destination / "browser" / "omni.ja").read_bytes() == b"x" * 128

    loaded = manifest.load(browsers)
    record = loaded.engine("firefox").find("legacy-146.0.1")
    assert record is not None
    assert record.source == bp.SOURCE_MANAGED
    assert record.browser_version == "146.0.1"
    assert record.status == manifest.STATUS_OK
    assert record.path == str(Path("firefox") / "legacy-146.0.1" / "firefox.exe")
    assert record.abs_path(browsers).is_file()
    assert record.sha256 and len(record.sha256) == 64
    assert record.size_bytes > 0
    assert record.verified_at == ""  # 没跑探针就不声称「已验证」
    # §3.6：迁移只登记，不改「当前版本」
    assert loaded.engine("firefox").selected is None

    marker = legacy.read_migration_marker(destination)
    assert marker is not None
    assert marker["migrated_from"] == bp.SOURCE_LEGACY_BUNDLED
    assert marker["method"] == legacy.METHOD_RENAME
    assert marker["source_dir"] == str(source)


def test_migrate_cross_device_copies_verifies_then_deletes_source(tmp_path, monkeypatch):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    original_exe = (source / "firefox.exe").read_bytes()
    browsers = tmp_path / "runtime" / "browsers"

    def cross_device(src, dst):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(legacy, "_rename", cross_device)

    result = _migrate(base, browsers)

    assert result is not None
    assert result.method == legacy.METHOD_COPY
    assert result.source_removed is True
    assert not source.exists()

    destination = browsers / "firefox" / "legacy-146.0.1"
    assert (destination / "firefox.exe").read_bytes() == original_exe
    assert manifest.load(browsers).engine("firefox").find("legacy-146.0.1") is not None


def test_migrate_copy_failure_keeps_source_and_removes_partial_target(
    tmp_path, monkeypatch
):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    monkeypatch.setattr(
        legacy, "_rename", lambda src, dst: (_ for _ in ()).throw(
            OSError(errno.EXDEV, "cross-device link")
        )
    )

    def disk_full(src, dst):
        Path(dst).mkdir(parents=True, exist_ok=True)
        (Path(dst) / "firefox.exe").write_bytes(b"partial")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(legacy, "_copy_tree", disk_full)

    with pytest.raises(legacy.LegacyMigrationError):
        _migrate(base, browsers)

    assert (source / "firefox.exe").is_file()
    assert not (browsers / "firefox" / "legacy-146.0.1").exists()
    assert manifest.load(browsers).engine("firefox").installs == ()


def test_migrate_verification_failure_rolls_back_target(tmp_path, monkeypatch):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    monkeypatch.setattr(
        legacy, "_rename", lambda src, dst: (_ for _ in ()).throw(
            OSError(errno.EXDEV, "cross-device link")
        )
    )

    def truncated_copy(src, dst):
        Path(dst).mkdir(parents=True, exist_ok=True)
        (Path(dst) / "firefox.exe").write_bytes(b"MZ")  # 内容不同 → 校验必失败
        (Path(dst) / "browser").mkdir()
        (Path(dst) / "browser" / "omni.ja").write_bytes(b"x" * 128)

    monkeypatch.setattr(legacy, "_copy_tree", truncated_copy)

    with pytest.raises(legacy.LegacyMigrationError, match="校验失败"):
        _migrate(base, browsers)

    assert (source / "firefox.exe").is_file()
    assert not (browsers / "firefox" / "legacy-146.0.1").exists()


def test_migrate_non_cross_device_error_keeps_source(tmp_path, monkeypatch):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    monkeypatch.setattr(
        legacy, "_rename", lambda src, dst: (_ for _ in ()).throw(
            OSError(errno.EACCES, "Permission denied")
        )
    )

    with pytest.raises(legacy.LegacyMigrationError):
        _migrate(base, browsers)

    assert (source / "firefox.exe").is_file()
    assert not (browsers / "firefox" / "legacy-146.0.1").exists()


def test_migrate_refuses_when_target_directory_is_incomplete(tmp_path):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"
    (browsers / "firefox" / "legacy-146.0.1").mkdir(parents=True)

    with pytest.raises(legacy.LegacyMigrationError, match="没有预期的可执行文件"):
        _migrate(base, browsers)

    assert (source / "firefox.exe").is_file()
    assert (browsers / "firefox" / "legacy-146.0.1").is_dir()


def test_migrate_source_delete_failure_keeps_source_but_reports_success(
    tmp_path, monkeypatch
):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    monkeypatch.setattr(
        legacy, "_rename", lambda src, dst: (_ for _ in ()).throw(
            OSError(errno.EXDEV, "cross-device link")
        )
    )
    monkeypatch.setattr(
        legacy,
        "_remove_tree",
        lambda path: (_ for _ in ()).throw(OSError(errno.EBUSY, "resource busy")),
    )

    result = _migrate(base, browsers)

    assert result is not None
    assert result.method == legacy.METHOD_COPY
    assert result.source_removed is False
    assert (source / "firefox.exe").is_file()  # 原目录保留
    assert (browsers / "firefox" / "legacy-146.0.1" / "firefox.exe").is_file()
    assert manifest.load(browsers).engine("firefox").find("legacy-146.0.1") is not None


def test_migrate_probe_failure_moves_nothing(tmp_path):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    with pytest.raises(errors.ProbeFailed) as excinfo:
        _migrate(base, browsers, prober=lambda path: False)

    assert excinfo.value.reason == "probe_failed"
    assert (source / "firefox.exe").is_file()
    assert not (browsers / "firefox").exists()


def test_migrate_probe_success_before_move(tmp_path):
    base = tmp_path / "app"
    _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"
    probed: list[str] = []

    result = _migrate(base, browsers, prober=lambda path: probed.append(path) or True)

    assert result is not None
    assert result.method == legacy.METHOD_RENAME
    assert probed and probed[0].endswith("firefox.exe")
    loaded = manifest.load(browsers)
    record = loaded.engine("firefox").find("legacy-146.0.1")
    assert record is not None
    assert record.verified_at == "2026-11-27T09:30:00+08:00"  # 探针跑过才写 verified_at


def test_migrate_returns_none_without_legacy_directory(tmp_path):
    browsers = tmp_path / "runtime" / "browsers"
    assert _migrate(tmp_path / "app", browsers) is None
    assert not browsers.exists()


def test_migrate_skipped_in_legacy_mode(tmp_path):
    base = tmp_path / "app"
    source = _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    result = legacy.migrate_legacy_firefox(
        base_path=base,
        browsers_root=browsers,
        platform_name="win32",
        environ={legacy.PROVISION_ENV: legacy.MODE_LEGACY},
        invalidate_cache=False,
    )

    assert result is None
    assert (source / "firefox.exe").is_file()
    assert not browsers.exists()


def test_migrate_is_idempotent(tmp_path):
    base = tmp_path / "app"
    _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    first = _migrate(base, browsers)
    assert first is not None and first.method == legacy.METHOD_RENAME

    # 老用户又解压了一份老的 firefox/：目标已在位 → 不动源目录，也不重复登记
    _write_legacy_build(base)
    second = _migrate(base, browsers)

    assert second is not None
    assert second.method == legacy.METHOD_ALREADY_MIGRATED
    assert second.source_removed is False
    assert second.manifest_registered is False
    assert (base / "firefox" / "firefox.exe").is_file()
    assert len(manifest.load(browsers).engine("firefox").installs) == 1


def test_migrate_without_metadata_uses_fallback_version(tmp_path):
    base = tmp_path / "app"
    _write_legacy_build(base, with_metadata=False)
    browsers = tmp_path / "runtime" / "browsers"

    result = _migrate(base, browsers)

    assert result is not None
    assert result.version == legacy.LEGACY_VERSION_FALLBACK
    assert (browsers / "firefox" / "legacy" / "firefox.exe").is_file()


def test_migrate_macos_layout(tmp_path):
    base = tmp_path / "app"
    _write_legacy_mac_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    result = _migrate(base, browsers, platform_name="darwin")

    assert result is not None
    assert result.version == "legacy-146.0.1"
    expected = (
        browsers
        / "firefox"
        / "legacy-146.0.1"
        / "Nightly.app"
        / "Contents"
        / "MacOS"
        / "firefox"
    )
    assert expected.is_file()
    record = manifest.load(browsers).engine("firefox").find("legacy-146.0.1")
    assert record is not None
    assert record.path == str(
        Path("firefox") / "legacy-146.0.1" / "Nightly.app" / "Contents" / "MacOS" / "firefox"
    )


def test_migrate_keeps_existing_selected_version(tmp_path):
    base = tmp_path / "app"
    _write_legacy_build(base)
    browsers = tmp_path / "runtime" / "browsers"

    managed_exe = _touch(browsers / "firefox" / "1509" / "firefox.exe", b"MZ managed")
    record = manifest.InstallRecord(
        version="1509",
        path="firefox/1509/firefox.exe",
        source=bp.SOURCE_MANAGED,
        installed_at="2026-11-26T18:00:00+08:00",
        verified_at="2026-11-26T18:00:00+08:00",
        status=manifest.STATUS_OK,
    )
    manifest.write(
        manifest.set_selected(
            manifest.add_install(manifest.empty(), "firefox", record),
            "firefox",
            "1509",
        ),
        browsers,
    )
    assert managed_exe.is_file()

    result = _migrate(base, browsers)

    assert result is not None
    loaded = manifest.load(browsers)
    assert loaded.engine("firefox").selected == "1509"
    assert loaded.engine("firefox").highest().version == "1509"  # 迁移版本不顶掉托管版本


def test_legacy_version_key_sorts_after_managed_versions():
    assert resolve.version_key(legacy.legacy_version_key("146.0.1")) > (
        resolve.version_key("1509")
    )
