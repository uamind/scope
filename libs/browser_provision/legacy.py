"""legacy 回滚开关与老用户迁移（计划书 §10.1 / §10.2 / AC-7）。

本模块只回答两个「退路」问题，正常路径不经过它：

1. **`SCOPE_BROWSER_PROVISION=legacy` 回滚**（§10.2）
   回到 2.9.0 的 `libs/browser_paths` 纯探测行为：**不下载、不读 manifest、
   不认 `<运行期目录>/browsers/`**。为了让「逐字一致」（AC-7）可验证，2.9.0 的
   平台表与解析顺序被**冻结**在下面（`_PLATFORM_*` 常量 + `legacy_*_path()`），
   `tests/test_browser_provision_legacy.py` 里另有一份从 git 历史抄下来的 2.9.0
   参考实现，两者在同一批假目录树上逐条对比（快照对比就是这条）。

   与 2.9.0 的**唯一**有意差异：环境变量路径同时认改名后的新名
   （`SCOPE_BROWSER_CHROME_PATH` / `SCOPE_BROWSER_FIREFOX_PATH`，新名优先、
   旧名 `KUNKUN_*` 仍生效）。理由：回滚开关不该顺手让「改名后的部署脚本」失效；
   这与 `config/env_compat.py` 的别名口径一致，且旧名行为不变。

2. **老用户迁移**（§10.1）
   exe 旁的 `<resource>/firefox/` → `<运行期目录>/browsers/firefox/<version>/`：
   - 同盘：`os.replace` 一次原子改名；
   - 跨盘（`errno.EXDEV`，Windows 上 `WinError 17` 同样映射到 EXDEV）：
     「复制 → 按文件清单 / 大小 / sha256 校验 → 校验通过才删源」；
   - **任何失败都保留原目录**（目标半成品回滚删掉，原目录一个字节不动）；
   - 成功后在 manifest 登记 `source=managed`（版本键 `legacy-<浏览器版本>`，
     排在所有真托管版本之后，见 `legacy_version_key()`），并在目标目录写
     `.legacy-migrated.json` 记录 `migrated_from=legacy_bundled`（manifest schema
     没有这个字段，附录 B.1 不为迁移单独加字段——审计信息放 marker，不改契约）。

import 期零 IO：所有探测、清单、文件操作都发生在函数调用里，`default_resource_dir()`
与 `_default_browsers_dir()` 也都是延迟 import（`libs.logtools` 在 import 期会建目录）。
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from . import errors
from . import types as bp

__all__ = [
    "ENGINE_CHROMIUM",
    "ENGINE_FIREFOX",
    "LEGACY_DIR_NAMES",
    "LEGACY_VERSION_FALLBACK",
    "LEGACY_VERSION_PREFIX",
    "METHOD_ALREADY_MIGRATED",
    "METHOD_COPY",
    "METHOD_RENAME",
    "MIGRATED_FROM",
    "MIGRATION_MARKER",
    "MODES",
    "MODE_AUTO",
    "MODE_LEGACY",
    "PROVISION_ENV",
    "LegacyBuild",
    "LegacyMigrationError",
    "MigrationResult",
    "default_resource_dir",
    "find_legacy_build",
    "legacy_chrome_path",
    "legacy_firefox_path",
    "legacy_mode_enabled",
    "legacy_version_key",
    "migrate_legacy_firefox",
    "provision_mode",
    "read_browser_version",
    "read_migration_marker",
    "resolve_executable",
]

# ================================================================ 回滚开关

#: 回滚开关的环境变量（§8.2 / §10.2）；没有旧名别名，改名时就叫这个。
PROVISION_ENV: str = "SCOPE_BROWSER_PROVISION"
#: 默认：新供给链路（探测 + 应用内安装）。
MODE_AUTO: str = "auto"
#: 回滚：只走 2.9.0 的纯探测行为。
MODE_LEGACY: str = "legacy"
MODES: tuple[str, ...] = (MODE_AUTO, MODE_LEGACY)

ENGINE_CHROMIUM: str = bp.ENGINE_CHROMIUM
ENGINE_FIREFOX: str = bp.ENGINE_FIREFOX

#: 环境变量显式路径：新名优先、旧名兜底（与 config/env_compat.py 的别名口径一致）。
_CHROME_ENV_NAMES: tuple[str, ...] = ("SCOPE_BROWSER_CHROME_PATH", "KUNKUN_CHROME_PATH")
_FIREFOX_ENV_NAMES: tuple[str, ...] = (
    "SCOPE_BROWSER_FIREFOX_PATH",
    "KUNKUN_FIREFOX_PATH",
)

#: 已经警告过的非法取值（同进程只提示一次，避免每次解析都刷日志）。
_warned_modes: set[str] = set()


def provision_mode(environ: Mapping[str, str] | None = None) -> str:
    """当前供给模式：`auto`（默认）或 `legacy`。

    - 未设 / 空白 / `auto` → `auto`；
    - `legacy`（大小写与首尾空白不敏感）→ `legacy`；
    - 其它值 → 按 `auto` 处理并 warning 一次（拼错不该让应用「悄悄回滚」，
      也不该让应用起不来）。
    """
    raw = (os.environ if environ is None else environ).get(PROVISION_ENV, "")
    text = str(raw or "").strip().lower()
    if not text:
        return MODE_AUTO
    if text == MODE_LEGACY:
        return MODE_LEGACY
    if text != MODE_AUTO and text not in _warned_modes:
        _warned_modes.add(text)
        logger.warning(
            "{}={!r} 不是受支持的值（{}），按 {} 处理",
            PROVISION_ENV,
            raw,
            " / ".join(MODES),
            MODE_AUTO,
        )
    return MODE_AUTO


def legacy_mode_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """是否处于 `SCOPE_BROWSER_PROVISION=legacy` 回滚模式（§10.2）。"""
    return provision_mode(environ) == MODE_LEGACY


# ================================================================ 2.9.0 冻结表
#
# 下面五张表与 `git show 4acfe7d:libs/browser_paths.py`（2.9.0）逐字一致：
# 表是回滚行为的一部分，改表 = 改回滚语义，必须同步改计划书 §10.2 与
# tests/test_browser_provision_legacy.py 里的参考实现（那份是从 git 抄的对照物）。

_PLATFORM_FIREFOX_RELATIVE: dict[str, tuple[str, ...]] = {
    "win32": ("firefox/firefox.exe", "Firefox/firefox.exe"),
    "darwin": (
        "firefox/Nightly.app/Contents/MacOS/firefox",
        "Firefox.app/Contents/MacOS/firefox",
        "firefox/Firefox.app/Contents/MacOS/firefox",
        "firefox/firefox",
    ),
    "linux": ("firefox/firefox", "firefox/firefox-bin"),
}

_PLATFORM_CHROME_CANDIDATES: dict[str, tuple[str, ...]] = {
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

_PLATFORM_CHROME_WHICH: dict[str, tuple[str, ...]] = {
    "win32": ("chrome.exe", "msedge.exe"),
    "darwin": ("google-chrome", "chromium", "chrome"),
    "linux": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
}

_PLATFORM_PLAYWRIGHT_CACHE_FIREFOX: dict[str, tuple[str, ...]] = {
    "win32": ("firefox/firefox.exe",),
    "darwin": ("firefox/Nightly.app/Contents/MacOS/firefox",),
    "linux": ("firefox/firefox", "firefox/firefox-bin"),
}

_PLATFORM_PLAYWRIGHT_CACHE_CHROMIUM: dict[str, tuple[str, ...]] = {
    "win32": ("chrome-win/chrome.exe",),
    "darwin": (
        "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    ),
    "linux": ("chrome-linux/chrome", "chrome-linux/chrome-wrapper"),
}


# ================================================================ 2.9.0 冻结实现


def _platform_key(platform_name: str | None = None) -> str:
    """平台归一（与 2.9.0 逐字一致：linux* → linux，win* → win32，其余原样）。"""
    name = platform_name or sys.platform
    if name.startswith("linux"):
        return "linux"
    if name.startswith("win"):
        return "win32"
    return name


def _existing_path(
    candidates: Iterable[str],
    exists: Callable[[str], bool],
) -> str | None:
    for candidate in candidates:
        if candidate and exists(candidate):
            return candidate
    return None


def _env_path(
    names: tuple[str, ...],
    environ: Mapping[str, str],
    exists: Callable[[str], bool],
) -> str | None:
    """环境变量显式路径：新名优先、旧名兜底；文件不存在视为未设（2.9.0 语义）。"""
    for name in names:
        value = str(environ.get(name) or "").strip()
        if value and exists(value):
            return value
    return None


def _playwright_cache_roots(
    platform_name: str | None,
    environ: Mapping[str, str],
    home: str | os.PathLike[str],
) -> list[Path]:
    """Playwright 缓存根：`PLAYWRIGHT_BROWSERS_PATH` 优先，其次平台默认（2.9.0）。"""
    env_path = environ.get("PLAYWRIGHT_BROWSERS_PATH")
    roots: list[Path] = []
    if env_path and env_path not in {"0", "false", "False"}:
        roots.append(Path(env_path).expanduser())

    key = _platform_key(platform_name)
    home_path = Path(home).expanduser()
    if key == "darwin":
        roots.append(home_path / "Library" / "Caches" / "ms-playwright")
    elif key == "win32":
        local_app_data = environ.get("LOCALAPPDATA")
        if local_app_data:
            roots.append(Path(local_app_data) / "ms-playwright")
    else:
        roots.append(home_path / ".cache" / "ms-playwright")

    seen: set[Path] = set()
    unique_roots: list[Path] = []
    for root in roots:
        resolved = root.expanduser()
        if resolved not in seen:
            seen.add(resolved)
            unique_roots.append(resolved)
    return unique_roots


def _cache_revision(path: Path) -> int:
    try:
        return int(path.name.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return -1


def _resolve_playwright_cache_executable(
    browser_prefix: str,
    relative_candidates: tuple[str, ...],
    *,
    platform_name: str | None,
    environ: Mapping[str, str],
    home: str | os.PathLike[str],
    exists: Callable[[str], bool],
) -> str | None:
    """在 ms-playwright 缓存里找真实存在的可执行文件（revision 大的优先，2.9.0）。"""
    for root in _playwright_cache_roots(platform_name, environ, home):
        if not root.exists():
            continue
        browser_dirs = sorted(
            root.glob(f"{browser_prefix}-*"), key=_cache_revision, reverse=True
        )
        for browser_dir in browser_dirs:
            found = _existing_path(
                (str(browser_dir / relative) for relative in relative_candidates),
                exists,
            )
            if found:
                return found
    return None


def _resolve_kwargs(
    environ: Mapping[str, str] | None,
    which: Callable[[str], str | None] | None,
    exists: Callable[[str], bool] | None,
    home: str | os.PathLike[str] | None,
) -> tuple[Mapping[str, str], Callable[[str], str | None], Callable[[str], bool], Path]:
    """默认值注入点：真机用 os/shutil，测试注入假目录树与假 which。"""
    return (
        os.environ if environ is None else environ,
        shutil.which if which is None else which,
        os.path.exists if exists is None else exists,
        Path.home() if home is None else Path(home),
    )


def legacy_firefox_path(
    base_path: str | os.PathLike[str],
    platform_name: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    exists: Callable[[str], bool] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> str | None:
    """2.9.0 的 `resolve_firefox_path`（§10.2 回滚口径，含 `which("firefox")` 兜底）。

    解析顺序：环境变量 → `<base>/firefox/...` 随包目录 → ms-playwright 缓存 →
    `which("firefox"/"firefox-bin")`。注意最后一步在**新链路里被有意去掉**
    （§3.4：系统 Firefox 不是 Playwright 构建），但回滚模式必须与 2.9.0 一致，
    所以这里保留。
    """
    environ, which, exists, home_path = _resolve_kwargs(environ, which, exists, home)

    env_path = _env_path(_FIREFOX_ENV_NAMES, environ, exists)
    if env_path:
        return env_path

    key = _platform_key(platform_name)
    base = Path(base_path)
    relative_candidates = _PLATFORM_FIREFOX_RELATIVE.get(
        key, _PLATFORM_FIREFOX_RELATIVE["linux"]
    )
    found = _existing_path(
        (str(base / relative) for relative in relative_candidates), exists
    )
    if found:
        return found

    found = _resolve_playwright_cache_executable(
        "firefox",
        _PLATFORM_PLAYWRIGHT_CACHE_FIREFOX.get(key, ()),
        platform_name=platform_name,
        environ=environ,
        home=home_path,
        exists=exists,
    )
    if found:
        return found

    for command in ("firefox", "firefox-bin"):
        found = which(command)
        if found:
            return found
    return None


def legacy_chrome_path(
    platform_name: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    exists: Callable[[str], bool] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> str | None:
    """2.9.0 的 `resolve_chrome_path`（§10.2 回滚口径）。

    解析顺序：环境变量 → `which(...)` → 平台绝对路径 → ms-playwright 缓存。
    `which` 排在绝对路径之前是 2.9.0 的原样顺序（新链路已改），这里不动。
    """
    environ, which, exists, home_path = _resolve_kwargs(environ, which, exists, home)

    env_path = _env_path(_CHROME_ENV_NAMES, environ, exists)
    if env_path:
        return env_path

    key = _platform_key(platform_name)
    for command in _PLATFORM_CHROME_WHICH.get(key, ("google-chrome", "chromium")):
        found = which(command)
        if found:
            return found

    found = _existing_path(_PLATFORM_CHROME_CANDIDATES.get(key, ()), exists)
    if found:
        return found

    return _resolve_playwright_cache_executable(
        "chromium",
        _PLATFORM_PLAYWRIGHT_CACHE_CHROMIUM.get(key, ()),
        platform_name=platform_name,
        environ=environ,
        home=home_path,
        exists=exists,
    )


def default_resource_dir() -> Path:
    """exe 旁的资源目录（老用户 `firefox/` 所在处）。

    延迟 import `libs.logtools`：那模块在 import 期就会建 `logs/` 目录，
    而 `browser_provision` 的 import 期必须是零 IO 的。
    """
    from libs import logtools

    return Path(logtools.RESOURCE_PATH)


def resolve_executable(
    engine: str,
    *,
    base_path: str | os.PathLike[str] | None = None,
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    exists: Callable[[str], bool] | None = None,
    home: str | os.PathLike[str] | None = None,
    refresh: bool = False,
) -> str | None:
    """回滚开关的**唯一分派点**：`legacy` → 2.9.0 纯探测；`auto` → 新入口。

    这是「一键回到旧行为」（§10.2 / AC-7）的可执行定义：调用方（启动链路、CLI、
    GUI 的「诊断」）走这一个函数就同时支持两种模式，不必自己判断环境变量。

    - legacy 模式**不 import `api`**（因此不读 manifest、不认 `browsers/`），
      也不做下载与闸门判定——返回「文件存在」的那个路径，与 2.9.0 一致；
    - auto 模式委托 `api.current_executable()`（过闸门①-⑥ + 5s 缓存）。
    """
    if engine not in bp.ENGINES:
        raise ValueError(f"未知引擎：{engine!r}（可选 {bp.ENGINES}）")

    mode_env: Mapping[str, str] = os.environ if environ is None else environ
    if legacy_mode_enabled(mode_env):
        if engine == ENGINE_FIREFOX:
            base = base_path if base_path is not None else default_resource_dir()
            return legacy_firefox_path(
                base,
                platform_name,
                environ=mode_env,
                which=which,
                exists=exists,
                home=home,
            )
        return legacy_chrome_path(
            platform_name,
            environ=mode_env,
            which=which,
            exists=exists,
            home=home,
        )

    # 只有 auto 才 import api：legacy 路径不得触碰 manifest / 新目录（§10.2）。
    from . import api

    return api.current_executable(
        engine,
        platform_name=platform_name,
        base_path=base_path,
        refresh=refresh,
        environ=mode_env,
        which=which,
    )


# ================================================================ 老用户迁移
#
# 计划书 §10.1：启动时探测到 legacy_bundled 且探针通过 → 正常可用 + 提示可迁移；
# 用户点迁移 → 同盘 os.replace / 跨盘复制+校验+删源；失败保留原目录不删。

#: 待迁移目录名（`<resource>/firefox` 是 2.9.0 的随包布局；`Firefox` 是旧 zip 形态）。
LEGACY_DIR_NAMES: tuple[str, ...] = ("firefox", "Firefox")

#: 迁移审计 marker（写在目标版本目录里；manifest schema 不加字段，见附录 B.1）。
MIGRATION_MARKER: str = ".legacy-migrated.json"
#: marker 与 manifest `migrated_from` 的取值（§10.1 第 3 条）。
MIGRATED_FROM: str = bp.SOURCE_LEGACY_BUNDLED

#: 版本键前缀：迁移来的构建**排在真托管版本之后**（`resolve.version_key()` 把
#: 认不出的版本串归到 UNKNOWN 档），这样「装了新的托管版本」不会被旧构建盖住。
LEGACY_VERSION_PREFIX: str = "legacy-"
LEGACY_VERSION_FALLBACK: str = "legacy"

METHOD_RENAME: str = "rename"
METHOD_COPY: str = "copy"
METHOD_ALREADY_MIGRATED: str = "already_migrated"

#: 迁移目录内可执行文件的相对布局（相对 `<resource>/firefox`，与 candidates §4.1 同源）。
_LEGACY_EXE_LAYOUTS: dict[str, tuple[str, ...]] = {
    "win32": ("firefox.exe",),
    "darwin": (
        "Nightly.app/Contents/MacOS/firefox",
        "Firefox.app/Contents/MacOS/firefox",
        "firefox",
    ),
    "linux": ("firefox", "firefox-bin"),
}

#: 版本号里的非法文件名字符（目录名安全化；`146.0.1` 原样保留）。
_UNSAFE_VERSION_RE = re.compile(r"[^0-9A-Za-z._-]+")
#: 复制校验的分块大小（1MiB：大文件不整块进内存）。
_HASH_CHUNK: int = 1024 * 1024


class LegacyMigrationError(errors.ProvisionError):
    """迁移 I/O 失败：**原目录保留**，目标半成品已回滚。

    reason 复用既有 `internal_error`（§7.2：零新增错误码），detail 写清原目录
    路径，UI 可以直接展示「原目录没动，可以重试」。
    """

    reason = "internal_error"

    def __init__(self, detail: str = "") -> None:
        super().__init__("internal_error", detail)


@dataclass(frozen=True, slots=True)
class LegacyBuild:
    """一份可迁移的随包 Firefox（§10.1 第 1 步的探测结果）。"""

    directory: str
    executable: str
    relative_executable: str
    browser_version: str | None
    version: str


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """一次迁移的结果（`method=already_migrated` 表示目标已在位、源未动）。"""

    engine: str
    version: str
    browser_version: str | None
    source_dir: str
    destination: str
    executable: str
    method: str
    source_removed: bool
    manifest_registered: bool


def legacy_version_key(browser_version: str | None) -> str:
    """浏览器版本 → manifest 版本键：`146.0.1` → `legacy-146.0.1`。

    读不到版本时用 `legacy`。前缀让迁移来的构建在
    `resolve.version_key()` 里落到 UNKNOWN 档（排在语义版本与 revision 之后），
    不会把用户后来装的托管版本顶掉。
    """
    if not browser_version:
        return LEGACY_VERSION_FALLBACK
    cleaned = _UNSAFE_VERSION_RE.sub("-", str(browser_version)).strip("-._")
    if not cleaned:
        return LEGACY_VERSION_FALLBACK
    return f"{LEGACY_VERSION_PREFIX}{cleaned}"


def _ini_value(path: Path, section: str, key: str) -> str | None:
    """极简 INI 取值（只认 `[section]` 下的 `key=value`，忽略注释）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip().lower()
            continue
        if current != section.lower() or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        if name.strip().lower() == key.lower():
            value = value.strip()
            if value:
                return value
    return None


def read_browser_version(directory: str | os.PathLike[str]) -> str | None:
    """从 legacy 目录读浏览器版本（`platform.ini` 的 Milestone，其次 application.ini）。

    2.9.0 的随包 `firefox/` 带 `platform.ini`（`[Build] Milestone=146.0.1`）与
    `application.ini`（`[App] Version=146.0.1`）；macOS 的 `.app` 里版本在
    `Contents/Resources/application.ini`，一并兜住。
    """
    root = Path(directory)
    for relative, section, key in (
        ("platform.ini", "Build", "Milestone"),
        ("application.ini", "App", "Version"),
        (str(Path("browser") / "application.ini"), "App", "Version"),
    ):
        value = _ini_value(root / relative, section, key)
        if value:
            return value
    try:
        app_bundles = sorted(item for item in root.glob("*.app") if item.is_dir())
    except OSError:
        app_bundles = []
    for app in app_bundles:
        value = _ini_value(
            app / "Contents" / "Resources" / "application.ini", "App", "Version"
        )
        if value:
            return value
    return None


def find_legacy_build(
    base_path: str | os.PathLike[str] | None = None,
    platform_name: str | None = None,
    *,
    exists: Callable[[str], bool] | None = None,
) -> LegacyBuild | None:
    """探测 exe 旁可迁移的随包 Firefox；没有就返回 None（正常状态）。

    只认「一个目录 + 目录内可执行文件」的形态（`<resource>/firefox/firefox.exe`、
    `<resource>/firefox/Nightly.app/...`）：迁移是按目录搬的，散落在资源根上的
    老 zip 形态没有可搬的容器，留给探测层（仍然可用，只是不提示迁移）。
    """
    exists_fn = os.path.exists if exists is None else exists
    base = Path(base_path) if base_path is not None else default_resource_dir()
    key = _platform_key(platform_name)
    layouts = _LEGACY_EXE_LAYOUTS.get(key, _LEGACY_EXE_LAYOUTS["linux"])

    for name in LEGACY_DIR_NAMES:
        directory = base / name
        if not directory.is_dir():
            continue
        for relative in layouts:
            executable = directory / relative
            if not exists_fn(str(executable)):
                continue
            browser_version = read_browser_version(directory)
            return LegacyBuild(
                directory=str(directory),
                executable=str(executable),
                relative_executable=relative,
                browser_version=browser_version,
                version=legacy_version_key(browser_version),
            )
    return None


def read_migration_marker(directory: str | os.PathLike[str]) -> dict[str, object] | None:
    """读迁移 marker（审计/诊断用；没有或损坏返回 None）。"""
    path = Path(directory) / MIGRATION_MARKER
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _probe_ok(prober: Callable[[str], object], path: str) -> bool:
    """真启动探针（与 install.py 同口径：`.ok` 优先，否则按 truthy）。"""
    try:
        result = prober(path)
    except Exception:  # noqa: BLE001 - 探针任何异常都等价于「起不来」
        return False
    if isinstance(result, bool):
        return result
    ok = getattr(result, "ok", None)
    return bool(ok) if ok is not None else bool(result)


def _file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _tree_digest(root: Path) -> dict[str, tuple[str, int]]:
    """目录指纹：相对路径 → (sha256 / link 目标, 大小)。用于复制后校验。"""
    result: dict[str, tuple[str, int]] = {}
    base = Path(root)
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(base).as_posix()
        if relative == MIGRATION_MARKER:
            continue
        if path.is_symlink():
            try:
                target = os.readlink(path)
            except OSError:
                target = ""
            result[relative] = (f"link:{target}", 0)
            continue
        if not path.is_file():
            continue
        info = path.stat()
        result[relative] = (f"sha256:{_file_sha256(path)}", info.st_size)
    return result


def _tree_size(root: Path) -> int:
    total = 0
    for path in Path(root).rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _rename(source: Path, destination: Path) -> None:
    """同盘原子改名（单独一个函数，测试用 monkeypatch 模拟跨盘 EXDEV）。"""
    os.replace(source, destination)


def _copy_tree(source: Path, destination: Path) -> None:
    """跨盘复制（保留符号链接；单独一个函数，测试可注入部分复制模拟校验失败）。"""
    shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copy2)


def _remove_tree(path: Path) -> None:
    if Path(path).exists():
        shutil.rmtree(path)


def _discard_partial(path: Path) -> None:
    """回滚半成品目标：删不掉也只告警，绝不把原始错误盖掉（原目录无论如何保留）。"""
    try:
        _remove_tree(path)
    except OSError as exc:
        logger.warning("回滚半成品目录失败（请手工清理）：{}：{}", path, exc)


def _copy_verify_delete(source: Path, destination: Path) -> None:
    """跨盘路径：复制 → 校验 → 才删源。任何一步失败都保留原目录。"""
    try:
        before = _tree_digest(source)
        _copy_tree(source, destination)
    except OSError as exc:
        _discard_partial(destination)
        raise LegacyMigrationError(
            f"跨盘复制失败，原目录保留：{source}（{exc}）"
        ) from exc

    after = _tree_digest(destination)
    if before != after:
        _discard_partial(destination)
        raise LegacyMigrationError(
            f"跨盘复制校验失败（文件清单/大小/sha256 不一致），原目录保留、目标已回滚：{source}"
        )

    try:
        _remove_tree(source)
    except OSError as exc:
        # 目标已校验通过，删源失败只是「多留一份」：不把迁移判失败，只告警。
        logger.warning("迁移完成但原目录删除失败（原目录保留，不影响使用）：{}：{}", source, exc)


def _move_into_place(build: LegacyBuild, destination: Path) -> tuple[str, bool]:
    """把 legacy 目录搬到目标位置，返回 `(method, source_removed)`。"""
    source = Path(build.directory)
    try:
        _rename(source, destination)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise LegacyMigrationError(
                f"迁移失败，原目录保留：{source}（{exc}）"
            ) from exc
        _copy_verify_delete(source, destination)
        return METHOD_COPY, not source.exists()
    return METHOD_RENAME, True


def _default_browsers_dir() -> Path:
    from . import manifest as manifest_mod

    return manifest_mod.browsers_dir()


def _register_install(
    browsers_root: Path,
    build: LegacyBuild,
    destination: Path,
    *,
    stamp: str,
    verified: bool,
) -> bool:
    """在 manifest 登记 `source=managed` 的迁移结果（幂等：已有 ok 记录就跳过）。"""
    from . import manifest as manifest_mod

    try:
        loaded = manifest_mod.load(browsers_root)
        existing = manifest_mod.find_install(loaded, ENGINE_FIREFOX, build.version)
        if (
            existing is not None
            and existing.ok
            and existing.abs_path(browsers_root).is_file()
        ):
            return False
    except Exception:  # noqa: BLE001 - 清单损坏交给 mutate() 备份重建
        pass

    executable = destination / build.relative_executable
    record = manifest_mod.InstallRecord(
        version=build.version,
        path=str(Path(ENGINE_FIREFOX) / build.version / build.relative_executable),
        browser_version=build.browser_version,
        source=bp.SOURCE_MANAGED,
        sha256=_file_sha256(executable),
        size_bytes=_tree_size(destination),
        installed_at=stamp,
        # 只有真的跑过真启动探针才写 verified_at（§5.2：没验证过就别声称验证过）。
        verified_at=stamp if verified else "",
        status=manifest_mod.STATUS_OK,
    )
    manifest_mod.mutate(
        browsers_root,
        lambda man: manifest_mod.add_install(man, ENGINE_FIREFOX, record),
        timeout=manifest_mod.DEFAULT_WRITE_LOCK_TIMEOUT,
    )
    return True


def _write_marker(
    destination: Path, build: LegacyBuild, method: str, *, stamp: str
) -> None:
    """写迁移审计 marker（`migrated_from=legacy_bundled`，§10.1 第 3 条）。"""
    payload = {
        "migrated_from": MIGRATED_FROM,
        "source_dir": build.directory,
        "version": build.version,
        "browser_version": build.browser_version,
        "method": method,
        "migrated_at": stamp,
    }
    try:
        (destination / MIGRATION_MARKER).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:  # marker 只是审计，不影响迁移结果
        logger.warning("迁移 marker 写入失败（不影响安装）：{}：{}", destination, exc)


def _now_iso() -> str:
    from . import manifest as manifest_mod

    return manifest_mod.now_iso()


def migrate_legacy_firefox(
    *,
    base_path: str | os.PathLike[str] | None = None,
    browsers_root: str | os.PathLike[str] | None = None,
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    exists: Callable[[str], bool] | None = None,
    prober: Callable[[str], object] | None = None,
    now: str | None = None,
    invalidate_cache: bool = True,
) -> MigrationResult | None:
    """把 exe 旁的 `firefox/` 迁移到托管目录并登记 manifest（§10.1）。

    参数：
        base_path：资源目录（默认 `logtools.RESOURCE_PATH`，即 exe 旁）。
        browsers_root：`<运行期目录>/browsers`（默认 `manifest.browsers_dir()`）。
        prober：真启动探针；**在搬动之前**跑（§10.1 第 1 步「探针通过」），
            失败抛 `errors.ProbeFailed`，原目录一个字节不动。
        environ：回滚开关的读点；`SCOPE_BROWSER_PROVISION=legacy` 时**直接跳过**
            （回滚模式不认 `browsers/` 目录，§10.2）。
        now：时间戳（测试注入）；默认本地时区 ISO。
        invalidate_cache：迁移后清 `api` 的进程内缓存（装完不重启即可用，AC-9）。

    返回：
        None = 没有可迁移的随包目录（正常状态，含回滚模式）；
        MigrationResult = 已迁移或目标已在位。

    异常：
        errors.ProbeFailed：探针失败（未搬动）。
        LegacyMigrationError：I/O 失败（原目录保留）。
    """
    mode_env: Mapping[str, str] = os.environ if environ is None else environ
    if legacy_mode_enabled(mode_env):
        logger.debug(
            "{}={}：回滚模式不认 browsers/ 目录，跳过迁移", PROVISION_ENV, MODE_LEGACY
        )
        return None

    build = find_legacy_build(base_path, platform_name, exists=exists)
    if build is None:
        return None

    browsers = (
        Path(browsers_root) if browsers_root is not None else _default_browsers_dir()
    )
    destination = browsers / ENGINE_FIREFOX / build.version
    destination_exe = destination / build.relative_executable
    stamp = now or _now_iso()

    if destination.exists() and not destination_exe.is_file():
        # 目标目录在、可执行文件不在：可能是上次中断的半成品，也可能是不同布局的
        # 有效安装（zip 里的顶层目录不同）。两种都不能删用户的目录，直接报错让人看。
        raise LegacyMigrationError(
            f"目标目录已存在但没有预期的可执行文件，未迁移（原目录保留）：{destination}"
        )

    if destination_exe.is_file():
        registered = _register_install(
            browsers, build, destination, stamp=stamp, verified=prober is not None
        )
        if invalidate_cache:
            _invalidate(ENGINE_FIREFOX)
        return MigrationResult(
            engine=ENGINE_FIREFOX,
            version=build.version,
            browser_version=build.browser_version,
            source_dir=build.directory,
            destination=str(destination),
            executable=str(destination_exe),
            method=METHOD_ALREADY_MIGRATED,
            source_removed=False,
            manifest_registered=registered,
        )

    if prober is not None and not _probe_ok(prober, build.executable):
        raise errors.ProbeFailed(
            f"随包 Firefox 真启动探针失败，未迁移（原目录保留）：{build.executable}",
            engine=ENGINE_FIREFOX,
            version=build.version,
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    method, source_removed = _move_into_place(build, destination)
    if not destination_exe.is_file():
        raise LegacyMigrationError(
            f"迁移后找不到可执行文件：{destination_exe}（原目录：{build.directory}）"
        )

    _write_marker(destination, build, method, stamp=stamp)
    registered = _register_install(
        browsers, build, destination, stamp=stamp, verified=prober is not None
    )
    if invalidate_cache:
        _invalidate(ENGINE_FIREFOX)

    return MigrationResult(
        engine=ENGINE_FIREFOX,
        version=build.version,
        browser_version=build.browser_version,
        source_dir=build.directory,
        destination=str(destination),
        executable=str(destination_exe),
        method=method,
        source_removed=source_removed,
        manifest_registered=registered,
    )


def _invalidate(engine: str) -> None:
    """清 `api` 的进程内解析缓存；缓存清理失败不影响迁移结果。"""
    try:
        from . import api

        api.invalidate(engine)
    except Exception as exc:  # noqa: BLE001 - 缓存是优化，不是正确性依赖
        logger.debug("清理浏览器解析缓存失败（忽略）：{}", exc)
