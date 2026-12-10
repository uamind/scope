"""兼容壳 / 惰性解析 / 环境变量别名（计划书 §4.4、§8.2、AC-9）。

覆盖四件事：

1. `libs.browser_paths.resolve_chrome_path` / `resolve_firefox_path` 保留 2.9.0 的
   签名与语义（「文件存在即返回」+ `platform_name` 注入），但候选来源下沉到
   `browser_provision`——托管安装、flatpak 等新来源经同一入口可见；
2. 新入口 `api.current_executable()`：过闸门（0 字节不算可用）+ 5s 进程内缓存 +
   `invalidate()`；
3. 「装完不重启即可用」：`libs.KunScan.BROWSER_PATH` / `CHROME_PATH` 不再是导入期
   常量，同一进程内装好浏览器后立即可见；三个既有调用点（`/healthz`、引擎 R2 回退、
   OAuth）也能看到「运行时才出现」的托管安装；
4. 环境变量别名：`SCOPE_BROWSER_CHROME_PATH/FIREFOX_PATH` ↔ `KUNKUN_*` 双向补齐、
   新名优先、幂等。

所有浏览器二进制都是临时目录里的**假二进制**（按宿主平台写真实文件头），
测试永不真启动浏览器。
"""

from __future__ import annotations

import importlib
import json
import os
import platform
import struct
from pathlib import Path

import pytest

from config import env_compat
from libs import browser_paths
from libs.browser_provision import api, candidates, types as bp, validate

CHROME_ENV = "SCOPE_BROWSER_CHROME_PATH"
CHROME_ENV_LEGACY = "KUNKUN_CHROME_PATH"
FIREFOX_ENV = "SCOPE_BROWSER_FIREFOX_PATH"
FIREFOX_ENV_LEGACY = "KUNKUN_FIREFOX_PATH"
PROBE_ENV = "KUNKUN_BROWSER_PROBE"
PROBE_ENV_NEW = "SCOPE_BROWSER_PROBE"

IS_WINDOWS = os.name == "nt"


# --------------------------------------------------------------------------- #
# 假二进制：只要文件头能让闸门③/④认出「与宿主同平台同架构」
# --------------------------------------------------------------------------- #


def _host_binary_bytes() -> bytes:
    """按宿主平台生成一个最小可执行文件头（Mach-O / PE / ELF）。"""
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
    """写一个能过闸门③/④的假浏览器；POSIX 上补执行位。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_host_binary_bytes())
    if os.name == "posix":
        path.chmod(0o755)
    return path


def _host_browser_name() -> str:
    return "chrome.exe" if IS_WINDOWS else "Google Chrome"


def _write_manifest(
    browsers_root: Path, engine: str, version: str, relative_path: str
) -> Path:
    """写一份合法 manifest（附录 B.1），登记一个 status=ok 的托管安装。"""
    payload: dict[str, object] = {
        "schema_version": 1,
        "host": {
            "platform": bp.normalize_platform(),
            "arch": bp.host_info().arch,
            "python": "3.12",
        },
        "engines": {
            api.ENGINE_CHROMIUM: {"selected": None, "installs": []},
            api.ENGINE_FIREFOX: {"selected": None, "installs": []},
        },
        "tofu_digests": {},
        "updated_at": "",
    }
    engines = payload["engines"]
    assert isinstance(engines, dict)
    engines[engine]["installs"].append(
        {
            "version": version,
            "browser_version": version,
            "source": bp.SOURCE_MANAGED,
            "path": relative_path,
            "sha256": "",
            "size_bytes": 1,
            "installed_at": "",
            "verified_at": "",
            "status": "ok",
            "leases": [],
        }
    )
    browsers_root.mkdir(parents=True, exist_ok=True)
    manifest_file = browsers_root / "manifest.json"
    manifest_file.write_text(json.dumps(payload), encoding="utf-8")
    return manifest_file


@pytest.fixture(autouse=True)
def clear_browser_state(monkeypatch: pytest.MonkeyPatch):
    """每个用例：清 api 缓存、清两个旧/新路径变量与探针开关。"""
    api.invalidate()
    for name in (
        CHROME_ENV,
        CHROME_ENV_LEGACY,
        FIREFOX_ENV,
        FIREFOX_ENV_LEGACY,
        PROBE_ENV,
        PROBE_ENV_NEW,
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    api.invalidate()


@pytest.fixture
def temp_binaries_allowed(monkeypatch: pytest.MonkeyPatch):
    """闸门⑤默认拒绝 /tmp 下的可执行文件；单测的假二进制只能落临时目录，按需放行。"""
    monkeypatch.setattr(validate, "REFUSED_TEMP_DIRS", ())


# --------------------------------------------------------------------------- #
# 1. 兼容壳：签名/语义不变，来源下沉到 browser_provision
# --------------------------------------------------------------------------- #


def test_legacy_chrome_keeps_env_override_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧名 `KUNKUN_CHROME_PATH` 仍生效（2.9.0 语义：存在即返回）。"""
    binary = _write_host_binary(tmp_path / _host_browser_name())
    monkeypatch.setenv(CHROME_ENV_LEGACY, str(binary))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    assert browser_paths.resolve_chrome_path(platform_name="darwin") == str(binary)


def test_legacy_chrome_reads_new_env_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新名 `SCOPE_BROWSER_CHROME_PATH` 由供给层环境变量表识别（§8.2）。"""
    binary = _write_host_binary(tmp_path / _host_browser_name())
    monkeypatch.setenv(CHROME_ENV, str(binary))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    assert browser_paths.resolve_chrome_path() == str(binary)


def test_legacy_chrome_sees_managed_install_through_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """托管安装（新来源，2.9.0 完全看不到）经同一兼容入口可见。"""
    binary = _write_host_binary(tmp_path / "managed" / _host_browser_name())
    monkeypatch.setattr(
        api,
        "MANAGED_PATH_PROVIDER",
        lambda engine: (("145.0.7632.46", str(binary)),)
        if engine == api.ENGINE_CHROMIUM
        else (),
    )
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    assert browser_paths.resolve_chrome_path(platform_name="linux") == str(binary)


def test_legacy_chrome_sees_flatpak_export_dir(tmp_path: Path) -> None:
    """Linux flatpak 导出目录（附录 A 新来源）经注入的假目录树命中。"""
    export_dir = tmp_path / "flatpak-exports"
    binary = _write_host_binary(export_dir / "com.google.Chrome")
    env = candidates.make_env(
        "linux",
        environ={},
        which=lambda name: None,
        home=str(tmp_path),
        system_dirs=[str(export_dir)],
        app_dirs=(),
        caskroom_dirs=(),
        playwright_cache_dirs=(),
    )

    assert api.legacy_executable(api.ENGINE_CHROMIUM, env=env) == str(binary)


def test_legacy_firefox_prefers_legacy_bundle_over_playwright_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.9.0 的顺序：随包遗留目录先于 ms-playwright 缓存。"""
    packaged = (
        tmp_path
        / "app"
        / "firefox"
        / "Nightly.app"
        / "Contents"
        / "MacOS"
        / "firefox"
    )
    packaged.parent.mkdir(parents=True)
    packaged.write_text("", encoding="utf-8")
    cache_root = tmp_path / "ms-playwright"
    cached = cache_root / "firefox-1511" / "firefox" / "Nightly.app" / "Contents" / "MacOS" / "firefox"
    cached.parent.mkdir(parents=True)
    cached.write_text("", encoding="utf-8")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache_root))

    assert (
        browser_paths.resolve_firefox_path(tmp_path / "app", platform_name="darwin")
        == str(packaged)
    )


# --------------------------------------------------------------------------- #
# 2. 新入口：闸门 + 5s 缓存 + invalidate
# --------------------------------------------------------------------------- #


def test_new_entry_rejects_empty_binary_while_legacy_accepts(tmp_path: Path) -> None:
    """0 字节假文件：兼容壳仍返回（2.9.0 语义），新入口必须拒绝（§4.3 闸门③）。"""
    empty = tmp_path / _host_browser_name()
    empty.write_bytes(b"")
    environ = {CHROME_ENV: str(empty), "HOME": str(tmp_path / "home")}

    assert (
        api.current_executable(
            api.ENGINE_CHROMIUM,
            platform_name="linux",
            environ=environ,
            which=lambda name: None,
            refresh=True,
        )
        is None
    )
    assert (
        api.legacy_executable(
            api.ENGINE_CHROMIUM,
            platform_name="linux",
            environ=environ,
            which=lambda name: None,
        )
        == str(empty)
    )


def test_current_executable_cache_then_invalidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    """装之前先解析一次 → 缓存期内看不到新装的浏览器 → invalidate() 后立即可用。"""
    binary = tmp_path / "browsers" / "chromium" / "145" / _host_browser_name()
    environ = {CHROME_ENV: str(binary), "HOME": str(tmp_path / "home")}
    kwargs = dict(platform_name=bp.normalize_platform(), environ=environ, which=lambda name: None)

    before = api.current_executable(api.ENGINE_CHROMIUM, refresh=True, **kwargs)
    assert before != str(binary), "文件还没写出来，不可能选中它"

    _write_host_binary(binary)  # 「应用内一键初始化」完成
    assert api.current_executable(api.ENGINE_CHROMIUM, **kwargs) == before, "5s 缓存期内不重新解析"

    api.invalidate()  # T4 的 install() 完成时调用
    assert api.current_executable(api.ENGINE_CHROMIUM, **kwargs) == str(binary)


def test_current_executable_cache_expires_by_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    """没有 invalidate 时，TTL 到期后也能看到新装的浏览器。"""
    binary = tmp_path / "browsers" / "chromium" / "145" / _host_browser_name()
    environ = {CHROME_ENV: str(binary), "HOME": str(tmp_path / "home")}
    kwargs = dict(platform_name=bp.normalize_platform(), environ=environ, which=lambda name: None)

    before = api.current_executable(api.ENGINE_CHROMIUM, refresh=True, **kwargs)
    _write_host_binary(binary)
    assert api.current_executable(api.ENGINE_CHROMIUM, **kwargs) == before

    monkeypatch.setattr(api, "CACHE_TTL_SECONDS", 0.0)
    assert api.current_executable(api.ENGINE_CHROMIUM, **kwargs) == str(binary)


def test_manifest_managed_install_is_selected_after_invalidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    """T3 manifest 里登记好的托管安装：装完（写完 manifest）→ invalidate → 立即可用。"""
    from libs.browser_provision import manifest as manifest_module

    browsers_root = tmp_path / "browsers"
    relative = f"chromium/145.0.7632.46/{_host_browser_name()}"
    binary = _write_host_binary(browsers_root / relative)
    monkeypatch.setattr(manifest_module, "browsers_dir", lambda root=None: browsers_root)
    monkeypatch.setattr(api, "MANAGED_PATH_PROVIDER", None)

    api.invalidate()
    assert api.current_executable(api.ENGINE_CHROMIUM, refresh=True) != str(binary), "还没有 manifest"

    _write_manifest(browsers_root, api.ENGINE_CHROMIUM, "145.0.7632.46", relative)
    api.invalidate()

    assert api.current_executable(api.ENGINE_CHROMIUM) == str(binary)


def test_manifest_write_invalidates_cache_even_without_invalidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    """兜底：即使 T4 的 install() 忘了调 invalidate()，manifest 一变缓存也得失效。"""
    from libs.browser_provision import manifest as manifest_module

    browsers_root = tmp_path / "browsers"
    relative = f"chromium/145.0.7632.46/{_host_browser_name()}"
    binary = _write_host_binary(browsers_root / relative)
    monkeypatch.setattr(manifest_module, "browsers_dir", lambda root=None: browsers_root)
    monkeypatch.setattr(api, "MANAGED_PATH_PROVIDER", None)
    api.invalidate()

    assert api.current_executable(api.ENGINE_CHROMIUM) != str(binary)

    _write_manifest(browsers_root, api.ENGINE_CHROMIUM, "145.0.7632.46", relative)

    # 注意：这里**不**调 api.invalidate()，靠 manifest 指纹变化失效。
    assert api.current_executable(api.ENGINE_CHROMIUM) == str(binary)


def test_invalidate_keeps_other_engine_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """按引擎清理：只清 chromium，不动 firefox 的缓存条目。"""
    calls: list[str] = []
    real_collect = api.collect

    def _counting_collect(engine: str, **kwargs):
        calls.append(engine)
        return real_collect(engine, **kwargs)

    monkeypatch.setattr(api, "collect", _counting_collect)
    monkeypatch.setattr(api, "MANAGED_PATH_PROVIDER", lambda engine: ())
    api.invalidate()
    api.current_executable(api.ENGINE_CHROMIUM, platform_name="linux", which=lambda name: None)
    api.current_executable(api.ENGINE_FIREFOX, platform_name="linux", which=lambda name: None)
    assert calls == [api.ENGINE_CHROMIUM, api.ENGINE_FIREFOX]

    api.invalidate(api.ENGINE_CHROMIUM)
    api.current_executable(api.ENGINE_CHROMIUM, platform_name="linux", which=lambda name: None)
    api.current_executable(api.ENGINE_FIREFOX, platform_name="linux", which=lambda name: None)
    assert calls == [
        api.ENGINE_CHROMIUM,
        api.ENGINE_FIREFOX,
        api.ENGINE_CHROMIUM,
    ]


# --------------------------------------------------------------------------- #
# 3. 装完不重启即可用（AC-9）
# --------------------------------------------------------------------------- #


def test_kunscan_browser_paths_are_lazy_and_pick_up_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_binaries_allowed
) -> None:
    """`KunScan.CHROME_PATH` 不再是导入期常量：同一进程内装好即可见。"""
    kunscan = importlib.import_module("libs.KunScan")
    view = kunscan.__dict__["CHROME_PATH"]
    assert isinstance(
        view, kunscan._LazyExecutablePath
    ), "CHROME_PATH 必须是惰性视图，不能是导入期算好的字符串"

    binary = tmp_path / "browsers" / "chromium" / "145" / _host_browser_name()
    monkeypatch.setenv(CHROME_ENV, str(binary))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)
    api.invalidate()

    assert kunscan.CHROME_PATH != str(binary), "文件还没写出来，视图不可能解析到它"

    _write_host_binary(binary)
    api.invalidate()  # 安装完成后由 T4 调用

    assert kunscan.CHROME_PATH == str(binary), "同一进程、没有重新 import 也必须看到新浏览器"
    assert str(kunscan.CHROME_PATH) == str(binary)
    assert bool(kunscan.CHROME_PATH) is True
    assert kunscan.BROWSER_PATH == api.current_executable(
        api.ENGINE_FIREFOX, base_path=kunscan.PATH
    )


def test_healthz_and_engine_and_oauth_see_runtime_managed_firefox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三个既有调用点都能看到「运行时才出现」的托管安装（不需要重启）。

    - `api_service.routers.meta.resolve_browser_status`（/healthz）
    - `libs.kunkun_engine.session._firefox_available`（引擎 auto 回退依据）
    - `libs.oauth_login._resolve_executable`（OAuth 启动）
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)

    from api_service.config import APISettings

    meta = importlib.import_module("api_service.routers.meta")
    engine_session = importlib.import_module("libs.kunkun_engine.session")
    oauth_login = importlib.import_module("libs.oauth_login")
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)

    assert meta.resolve_browser_status(settings).firefox_available is False
    assert engine_session._firefox_available() is False
    assert oauth_login._resolve_executable(use_chromium=False) is None

    managed = _write_host_binary(
        tmp_path / "browsers" / "firefox" / "1509" / "firefox"
    )
    monkeypatch.setattr(
        api,
        "MANAGED_PATH_PROVIDER",
        lambda engine: (("1509", str(managed)),)
        if engine == api.ENGINE_FIREFOX
        else (),
    )

    assert meta.resolve_browser_status(settings).firefox_available is True
    assert engine_session._firefox_available() is True
    assert oauth_login._resolve_executable(use_chromium=False) == str(managed)


# --------------------------------------------------------------------------- #
# 4. 环境变量别名：两对路径变量
# --------------------------------------------------------------------------- #


def test_env_aliases_cover_browser_path_pairs() -> None:
    pairs = dict(env_compat.ENV_ALIASES)
    assert pairs[CHROME_ENV] == CHROME_ENV_LEGACY
    assert pairs[FIREFOX_ENV] == FIREFOX_ENV_LEGACY


def test_install_env_aliases_backfills_new_chrome_path() -> None:
    env = {CHROME_ENV_LEGACY: "/opt/google/chrome"}
    warnings: list[str] = []

    deprecated = env_compat.install_env_aliases(env, warn=warnings.append)

    assert env[CHROME_ENV] == "/opt/google/chrome"
    assert deprecated == [CHROME_ENV_LEGACY]
    assert len(warnings) == 1
    assert CHROME_ENV_LEGACY in warnings[0] and CHROME_ENV in warnings[0]


def test_install_env_aliases_new_name_wins_for_firefox_path() -> None:
    env = {FIREFOX_ENV: "/new/firefox", FIREFOX_ENV_LEGACY: "/old/firefox"}

    assert env_compat.install_env_aliases(env, warn=lambda _: None) == []
    assert env[FIREFOX_ENV_LEGACY] == "/new/firefox"


def test_install_env_aliases_is_idempotent_for_browser_paths() -> None:
    env = {FIREFOX_ENV_LEGACY: "/playwright/firefox"}
    warnings: list[str] = []

    assert env_compat.install_env_aliases(env, warn=warnings.append) == [FIREFOX_ENV_LEGACY]
    snapshot = dict(env)
    assert env_compat.install_env_aliases(env, warn=warnings.append) == []
    assert env == snapshot
    assert len(warnings) == 1, "幂等：第二次不得重复告警"


def test_install_env_aliases_treats_blank_chrome_path_as_unset() -> None:
    env = {CHROME_ENV: "   ", CHROME_ENV_LEGACY: "/legacy/chrome"}

    env_compat.install_env_aliases(env, warn=lambda _: None)

    assert env[CHROME_ENV] == "/legacy/chrome"
