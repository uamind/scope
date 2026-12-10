"""三平台候选枚举（计划书 §4.1 / 附录 A）。

本模块只回答「这台机器上**有哪些**可能的浏览器可执行文件」，**不做判定**：
魔数、架构、可执行位、隔离位、版本探测全部在 `validate.py` 里做。这样做的
好处是同一份候选表既能给 GUI 列清单、也能给 `resolve` 排序，还能被单测注入
假目录树（`ProbeEnv`）在三平台上断言，而不需要真的换机器。

设计约束（改动前先读）：

- **判定层零 IO**（计划书 §2.3 C1）：本模块允许读文件系统（枚举本来就是 IO），
  但 `resolve.py` 一律不允许；两者之间的唯一通道是 `BrowserCandidate`。
- **枚举层做一次廉价存在性剪枝**：路径不存在就不产出候选。理由：三平台
  「基础目录 × 相对路径」是笛卡尔积（例如 `/opt/google/chrome` 下也试
  `google-chrome`），不剪枝会给 UI/status 塞几十条幽灵候选。闸门①仍然是
  判定权威——直接对原始路径调用 `validate_candidate` 依旧会得到 `not_found`，
  所以竞态（枚举后文件被删）不会漏判。
- **Firefox 只产出 custom / managed / playwright_cache / legacy 四类**（§3.4）：
  Playwright 的 Firefox 是 Juggler 补丁构建，系统 Firefox 驱动不了；扫系统
  安装路径只会制造「找到了但起不来」的误判，因此**本模块对 firefox 不查
  `which`、不查 /Applications、不查注册表**。
- **依赖注入而不是硬编码**：平台名、架构、home、外部命令查询（`which`）、
  Windows 注册表读取全部来自 `ProbeEnv`；默认值由 `make_env()` 按真实环境填。
- 候选的 `ok` 恒为 False、`reason` 恒为 `REASON_UNVALIDATED`：没判定就别说能用。
"""

from __future__ import annotations

import os
import platform as _platform
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import types as bp

__all__ = [
    "ProbeEnv",
    "enumerate_all",
    "enumerate_candidates",
    "make_env",
]

#: 注册表读取签名：`(hive, subkey, value_name) -> 字符串或 None`；`value_name` 为空串
#: 表示默认值。测试注入字典查表即可，不需要真的跑在 Windows 上。
RegistryReader = Callable[[str, str, str], "str | None"]
#: 命令名 → 绝对路径（生产是 `shutil.which`，测试注入假函数）。
WhichFn = Callable[[str], "str | None"]

#: 引擎 → 环境变量名（新名优先，旧名在过渡期仍生效，见计划书 §8.2）。
_CUSTOM_ENV_KEYS: dict[str, tuple[str, ...]] = {
    bp.ENGINE_CHROMIUM: ("SCOPE_BROWSER_CHROME_PATH", "KUNKUN_CHROME_PATH"),
    bp.ENGINE_FIREFOX: ("SCOPE_BROWSER_FIREFOX_PATH", "KUNKUN_FIREFOX_PATH"),
}

# ---------------------------------------------------------------- 平台布局表
#
# `_Layout` 只描述「基础目录下怎么拼」，基础目录由 `ProbeEnv` 注入：
#   系统         → env.system_dirs 逐个拼
#   应用包       → env.app_dirs 逐个拼（macOS /Applications 与 ~/Applications）
#   Caskroom     → env.caskroom_dirs 下的 `<cask>/<version>/` 再拼


@dataclass(frozen=True, slots=True)
class _Layout:
    group: str
    parts: tuple[str, ...]
    brand: str
    channel: str


_WIN32_LAYOUTS: tuple[_Layout, ...] = (
    # 附录 A：ProgramFiles / ProgramFiles(x86) / LOCALAPPDATA 三套前缀都走 system_dirs
    _Layout(
        "system",
        ("Google", "Chrome", "Application", "chrome.exe"),
        "chrome",
        bp.CHANNEL_STABLE,
    ),
    _Layout(
        "system",
        ("Chromium", "Application", "chrome.exe"),
        "chromium",
        bp.CHANNEL_UNKNOWN,
    ),
    _Layout(
        "system",
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        "edge",
        bp.CHANNEL_EDGE,
    ),
)

_DARWIN_APP_LAYOUTS: tuple[_Layout, ...] = (
    _Layout(
        "app",
        ("Google Chrome.app", "Contents", "MacOS", "Google Chrome"),
        "chrome",
        bp.CHANNEL_STABLE,
    ),
    _Layout(
        "app",
        ("Google Chrome Canary.app", "Contents", "MacOS", "Google Chrome Canary"),
        "chrome-canary",
        bp.CHANNEL_DEV,
    ),
    _Layout(
        "app",
        ("Chromium.app", "Contents", "MacOS", "Chromium"),
        "chromium",
        bp.CHANNEL_UNKNOWN,
    ),
    _Layout(
        "app",
        ("Microsoft Edge.app", "Contents", "MacOS", "Microsoft Edge"),
        "edge",
        bp.CHANNEL_EDGE,
    ),
    _Layout(
        "app",
        ("Brave Browser.app", "Contents", "MacOS", "Brave Browser"),
        "brave",
        bp.CHANNEL_STABLE,
    ),
)

#: Homebrew Cask 布局：`<caskroom>/<cask>/<version>/<app>/Contents/MacOS/<exe>`。
#: 附录 A 只列了 google-chrome；其余三种与 /Applications 表同集合，保持体验一致。
_DARWIN_CASK_LAYOUTS: tuple[tuple[str, _Layout], ...] = (
    (
        "google-chrome",
        _Layout(
            "caskroom",
            ("Google Chrome.app", "Contents", "MacOS", "Google Chrome"),
            "chrome",
            bp.CHANNEL_STABLE,
        ),
    ),
    (
        "chromium",
        _Layout(
            "caskroom",
            ("Chromium.app", "Contents", "MacOS", "Chromium"),
            "chromium",
            bp.CHANNEL_UNKNOWN,
        ),
    ),
    (
        "microsoft-edge",
        _Layout(
            "caskroom",
            ("Microsoft Edge.app", "Contents", "MacOS", "Microsoft Edge"),
            "edge",
            bp.CHANNEL_EDGE,
        ),
    ),
    (
        "brave-browser",
        _Layout(
            "caskroom",
            ("Brave Browser.app", "Contents", "MacOS", "Brave Browser"),
            "brave",
            bp.CHANNEL_STABLE,
        ),
    ),
)

_LINUX_LAYOUTS: tuple[_Layout, ...] = (
    # 附录 A：/usr/bin 下的发行版别名 + /opt/google/chrome/chrome +
    # /usr/lib/chromium{, -browser} + snap + flatpak exports。
    # 基础目录在 system_dirs 里，跨基础目录的组合靠存在性剪枝消掉。
    _Layout("system", ("google-chrome",), "chrome", bp.CHANNEL_STABLE),
    _Layout("system", ("google-chrome-stable",), "chrome", bp.CHANNEL_STABLE),
    _Layout("system", ("chromium",), "chromium", bp.CHANNEL_UNKNOWN),
    _Layout("system", ("chromium-browser",), "chromium", bp.CHANNEL_UNKNOWN),
    _Layout("system", ("microsoft-edge",), "edge", bp.CHANNEL_EDGE),
    _Layout("system", ("microsoft-edge-stable",), "edge", bp.CHANNEL_EDGE),
    _Layout("system", ("microsoft-edge-beta",), "edge", bp.CHANNEL_BETA),
    _Layout("system", ("microsoft-edge-dev",), "edge", bp.CHANNEL_DEV),
    # /opt/google/chrome/chrome（真正的 ELF；/usr/bin/google-chrome 是脚本包装器）
    _Layout("system", ("chrome",), "chrome", bp.CHANNEL_STABLE),
    _Layout("system", ("brave-browser",), "brave", bp.CHANNEL_STABLE),
    _Layout("system", ("com.google.Chrome",), "chrome", bp.CHANNEL_STABLE),
    _Layout("system", ("com.microsoft.Edge",), "edge", bp.CHANNEL_EDGE),
)

_LAYOUTS: dict[str, tuple[_Layout, ...]] = {
    "win32": _WIN32_LAYOUTS,
    "darwin": _DARWIN_APP_LAYOUTS,
    "linux": _LINUX_LAYOUTS,
}

#: PATH 别名（附录 A 的 PATH 行）。Firefox 不在表里：见模块 docstring 与 §3.4。
_WHICH_NAMES: dict[str, tuple[str, ...]] = {
    "win32": ("chrome.exe", "chromium.exe", "msedge.exe"),
    "darwin": ("google-chrome", "chromium", "chrome"),
    "linux": (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
        "brave-browser",
    ),
}

#: 命令名/品牌名 → (brand, channel)。仅用于给候选补「像什么」，不影响排序。
_BRAND_BY_NAME: dict[str, tuple[str, str]] = {
    "chrome": ("chrome", bp.CHANNEL_STABLE),
    "chrome.exe": ("chrome", bp.CHANNEL_STABLE),
    "google-chrome": ("chrome", bp.CHANNEL_STABLE),
    "google-chrome-stable": ("chrome", bp.CHANNEL_STABLE),
    "google-chrome-canary": ("chrome-canary", bp.CHANNEL_DEV),
    "google-chrome-beta": ("chrome", bp.CHANNEL_BETA),
    "google-chrome-unstable": ("chrome", bp.CHANNEL_DEV),
    "chromium": ("chromium", bp.CHANNEL_UNKNOWN),
    "chromium.exe": ("chromium", bp.CHANNEL_UNKNOWN),
    "chromium-browser": ("chromium", bp.CHANNEL_UNKNOWN),
    "msedge": ("edge", bp.CHANNEL_EDGE),
    "msedge.exe": ("edge", bp.CHANNEL_EDGE),
    "microsoft-edge": ("edge", bp.CHANNEL_EDGE),
    "microsoft-edge-stable": ("edge", bp.CHANNEL_EDGE),
    "microsoft-edge-beta": ("edge", bp.CHANNEL_BETA),
    "microsoft-edge-dev": ("edge", bp.CHANNEL_DEV),
    "brave-browser": ("brave", bp.CHANNEL_STABLE),
    "brave": ("brave", bp.CHANNEL_STABLE),
    "com.google.Chrome": ("chrome", bp.CHANNEL_STABLE),
    "com.microsoft.Edge": ("edge", bp.CHANNEL_EDGE),
    "com.brave.Browser": ("brave", bp.CHANNEL_STABLE),
}

# ---------------------------------------------------------------- Playwright 缓存

#: `ms-playwright/<prefix>-<rev>/<相对路径>`；macOS 同时覆盖 arm64/x64 两种目录名。
_PLAYWRIGHT_CACHE_LAYOUTS: dict[str, dict[str, tuple[tuple[str, ...], ...]]] = {
    "win32": {
        "chromium": (("chrome-win", "chrome.exe"),),
        "firefox": (("firefox", "firefox.exe"),),
    },
    "darwin": {
        "chromium": (
            (
                "chrome-mac-arm64",
                "Google Chrome for Testing.app",
                "Contents",
                "MacOS",
                "Google Chrome for Testing",
            ),
            (
                "chrome-mac",
                "Google Chrome for Testing.app",
                "Contents",
                "MacOS",
                "Google Chrome for Testing",
            ),
            ("chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"),
        ),
        "firefox": (("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),),
    },
    "linux": {
        "chromium": (("chrome-linux", "chrome"), ("chrome-linux64", "chrome")),
        "firefox": (("firefox", "firefox"), ("firefox", "firefox-bin")),
    },
}

#: 随包遗留（`<resource>/firefox/...`，只读兼容）。附录 A 三平台各一行。
_LEGACY_LAYOUTS: dict[str, tuple[tuple[str, ...], ...]] = {
    # 附录 A：`<resource>/firefox/...`；第一个是本仓随包的布局，其余是老版本 zip 形态。
    "win32": (("firefox", "firefox.exe"), ("Firefox", "firefox.exe")),
    "darwin": (
        ("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),
        ("Nightly.app", "Contents", "MacOS", "firefox"),
        ("Firefox.app", "Contents", "MacOS", "firefox"),
        ("firefox", "Firefox.app", "Contents", "MacOS", "firefox"),
        ("firefox",),
    ),
    "linux": (("firefox", "firefox"), ("firefox", "firefox-bin")),
}

# ---------------------------------------------------------------- Windows 注册表

_APP_PATHS_ROOT: str = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
#: (exe 名, brand, channel)——附录 A「注册表 App Paths」行。
_APP_PATHS_EXES: tuple[tuple[str, str, str], ...] = (
    ("chrome.exe", "chrome", bp.CHANNEL_STABLE),
    ("chromium.exe", "chromium", bp.CHANNEL_UNKNOWN),
    ("msedge.exe", "edge", bp.CHANNEL_EDGE),
)
#: 四个视图：HKLM/HKCU 各带 32 位（WOW6432Node）视图。
_REGISTRY_VIEWS: tuple[str, ...] = ("HKLM", "HKLM32", "HKCU", "HKCU32")
_BLBEACON_SUBKEY: str = r"Software\Google\Chrome\BLBeacon"

_HIVE_KEYS: dict[str, tuple[int, int]] = {}


def _read_registry(hive: str, subkey: str, value_name: str) -> str | None:
    """默认注册表读取（只在 Windows 且真的 import 到 winreg 时生效）。

    用 `KEY_WOW64_32KEY` 表达 WOW6432Node 视图，而不是把 `WOW6432Node` 写进
    键名：两者等价，但前者在 32 位系统上不会拼出无效键。任何异常都按「没有」
    处理——探测层不允许因为注册表权限问题让整个扫描失败。
    """
    try:
        import winreg
    except ImportError:  # 非 Windows 平台
        return None

    if not _HIVE_KEYS:
        _HIVE_KEYS.update(
            {
                "HKLM": (winreg.HKEY_LOCAL_MACHINE, 0),
                "HKLM32": (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                "HKCU": (winreg.HKEY_CURRENT_USER, 0),
                "HKCU32": (winreg.HKEY_CURRENT_USER, winreg.KEY_WOW64_32KEY),
            }
        )
    root, view = _HIVE_KEYS.get(hive, (None, 0))
    if root is None:
        return None
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ | view) as key:
            data, _ = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None
    text = str(data).strip() if data else ""
    return text or None


# ---------------------------------------------------------------- 注入环境


@dataclass(frozen=True, slots=True)
class ProbeEnv:
    """枚举所需的全部外部事实（平台、目录根、外部查询）。

    所有字段都可注入，因此三平台分支可以在任意一台机器上跑单测：
    `make_env("win32", environ={"ProgramFiles": str(tmp)}, ...)`。
    """

    platform_name: str
    arch: str
    home: str
    environ: Mapping[str, str] = field(default_factory=dict)
    which: WhichFn = shutil.which
    resource_dir: str | None = None
    system_dirs: tuple[str, ...] = ()
    app_dirs: tuple[str, ...] = ()
    caskroom_dirs: tuple[str, ...] = ()
    playwright_cache_dirs: tuple[str, ...] = ()
    registry_read: RegistryReader | None = None


def _expand(value: str, home: str = "") -> str:
    """展开 `~` 前缀（不依赖真实 HOME，测试注入的 home 说了算）。"""
    text = value.strip()
    base = home or os.path.expanduser("~")
    if text in {"~", "~/"}:
        return base
    if text.startswith("~/") or text.startswith("~\\"):
        return os.path.join(base, text[2:])
    return text


def _playwright_cache_defaults(
    platform_name: str, environ: Mapping[str, str], home: str
) -> tuple[str, ...]:
    """`ms-playwright` 缓存根：`PLAYWRIGHT_BROWSERS_PATH` 优先，其次平台默认。"""
    roots: list[str] = []
    explicit = (environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if explicit and explicit.lower() not in {"0", "false"}:
        roots.append(_expand(explicit, home=home))
    if platform_name == "darwin":
        roots.append(os.path.join(home, "Library", "Caches", "ms-playwright"))
    elif platform_name == "win32":
        local_app_data = (environ.get("LOCALAPPDATA") or "").strip()
        if local_app_data:
            roots.append(os.path.join(_expand(local_app_data, home=home), "ms-playwright"))
    else:
        roots.append(os.path.join(home, ".cache", "ms-playwright"))
    return tuple(dict.fromkeys(roots))


def make_env(
    platform_name: str | None = None,
    *,
    arch: str | None = None,
    environ: Mapping[str, str] | None = None,
    which: WhichFn | None = None,
    home: str | None = None,
    resource_dir: str | None = None,
    registry_read: RegistryReader | None = None,
    system_dirs: Sequence[str] | None = None,
    app_dirs: Sequence[str] | None = None,
    caskroom_dirs: Sequence[str] | None = None,
    playwright_cache_dirs: Sequence[str] | None = None,
) -> ProbeEnv:
    """构造枚举环境；未指定的字段按平台默认值补齐。"""
    key = bp.normalize_platform(platform_name)
    env_map: dict[str, str] = dict(os.environ if environ is None else environ)
    home_dir = home or env_map.get("HOME") or env_map.get("USERPROFILE") or str(Path.home())
    arch_name = bp.normalize_arch(arch or _platform.machine())

    if system_dirs is None:
        if key == "win32":
            system_dirs = tuple(
                text
                for text in (
                    (env_map.get("ProgramFiles") or "").strip(),
                    (env_map.get("ProgramFiles(x86)") or "").strip(),
                    (env_map.get("LOCALAPPDATA") or "").strip(),
                )
                if text
            )
        elif key == "linux":
            system_dirs = (
                "/usr/bin",
                "/opt/google/chrome",
                "/usr/lib/chromium",
                "/usr/lib/chromium-browser",
                "/snap/bin",
                "/var/lib/flatpak/exports/bin",
                os.path.join(home_dir, ".local", "share", "flatpak", "exports", "bin"),
            )
        else:
            system_dirs = ()

    if app_dirs is None:
        app_dirs = (
            ("/Applications", os.path.join(home_dir, "Applications"))
            if key == "darwin"
            else ()
        )

    if caskroom_dirs is None:
        caskroom_dirs = (
            ("/opt/homebrew/Caskroom", "/usr/local/Caskroom") if key == "darwin" else ()
        )

    if playwright_cache_dirs is None:
        playwright_cache_dirs = _playwright_cache_defaults(key, env_map, home_dir)

    return ProbeEnv(
        platform_name=key,
        arch=arch_name,
        home=home_dir,
        environ=env_map,
        which=which or shutil.which,
        resource_dir=resource_dir,
        system_dirs=tuple(system_dirs),
        app_dirs=tuple(app_dirs),
        caskroom_dirs=tuple(caskroom_dirs),
        playwright_cache_dirs=tuple(playwright_cache_dirs),
        registry_read=(
            registry_read
            if registry_read is not None
            else (_read_registry if key == "win32" else None)
        ),
    )


# ---------------------------------------------------------------- 内部工具


def _is_present(path: str) -> bool:
    """枚举层廉价剪枝：只有真实存在的普通文件才进候选表（见模块 docstring）。"""
    try:
        return os.path.isfile(path)
    except OSError:  # 权限/长路径异常按「没有」处理
        return False


def _absolute(path: str) -> str:
    return os.path.normpath(os.path.abspath(path))


def _candidate(
    engine: str,
    source: str,
    path: str,
    channel: str,
    *,
    version: str | None = None,
    detail: str = "",
) -> bp.BrowserCandidate:
    return bp.BrowserCandidate(
        engine=engine,
        source=source,
        path=_absolute(path),
        channel=channel,
        version=version,
        arch=None,
        ok=False,
        reason=bp.REASON_UNVALIDATED,
        detail=detail,
    )


def _identity(path: str) -> tuple[object, ...]:
    """候选身份：优先用 `(st_dev, st_ino)`，退化为归一化路径。

    用 inode 而不是字符串：① macOS/Windows 文件系统大小写不敏感，同一文件
    可能以 `firefox/firefox.exe` 与 `Firefox/firefox.exe` 两种写法命中；
    ② 符号链接与硬链接也指向同一个二进制。两者都只该在候选表里出现一次。
    """
    try:
        info = os.stat(path)
    except OSError:
        return ("path", os.path.normcase(os.path.normpath(path)))
    return ("inode", info.st_dev, info.st_ino)


def _dedupe(candidates: Sequence[bp.BrowserCandidate]) -> tuple[bp.BrowserCandidate, ...]:
    """按真实文件身份去重，先到先得（先到的是优先级更高的来源）。"""
    seen: set[tuple[object, ...]] = set()
    unique: list[bp.BrowserCandidate] = []
    for candidate in candidates:
        key = _identity(candidate.path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    return tuple(unique)


def _revision(name: str) -> str | None:
    """`chromium-1217` → `1217`；没有数字尾巴返回 None。"""
    tail = name.rsplit("-", 1)[-1]
    return tail if tail.isdigit() else None


def _join(base: str, parts: tuple[str, ...]) -> str:
    return os.path.join(base, *parts)


def _custom_env_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """环境变量显式路径（最高优先级，§3.3 第 1 条）。"""
    found: list[bp.BrowserCandidate] = []
    for name in _CUSTOM_ENV_KEYS.get(engine, ()):
        raw = (env.environ.get(name) or "").strip().strip('"')
        if not raw:
            continue
        path = _expand(raw, home=env.home)
        if not _is_present(path):
            continue
        found.append(
            _candidate(
                engine,
                bp.SOURCE_CUSTOM_ENV,
                path,
                bp.CHANNEL_UNKNOWN,
                detail=f"环境变量 {name}",
            )
        )
    return found


def _managed_candidates(
    engine: str, env: ProbeEnv, managed_paths: Sequence[tuple[str | None, str]]
) -> list[bp.BrowserCandidate]:
    """应用托管安装（清单层解析出的路径，T3 的 manifest 负责喂进来）。"""
    found: list[bp.BrowserCandidate] = []
    for version, path in managed_paths:
        if not path or not _is_present(path):
            continue
        found.append(
            _candidate(
                engine,
                bp.SOURCE_MANAGED,
                path,
                bp.CHANNEL_STABLE,
                version=version,
                detail="应用托管安装",
            )
        )
    return found


def _ini_candidates(
    engine: str, env: ProbeEnv, ini_paths: Sequence[str]
) -> list[bp.BrowserCandidate]:
    """`setting.ini` 自定义路径（优先级仅次于环境变量，§3.3 第 2 条）。"""
    found: list[bp.BrowserCandidate] = []
    for raw in ini_paths:
        text = (raw or "").strip().strip('"')
        if not text:
            continue
        path = _expand(text, home=env.home)
        if not _is_present(path):
            continue
        found.append(
            _candidate(
                engine,
                bp.SOURCE_CUSTOM_INI,
                path,
                bp.CHANNEL_UNKNOWN,
                detail="setting.ini 自定义路径",
            )
        )
    return found


def _playwright_cache_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """`ms-playwright/<engine>-<rev>/...`（可复用、可迁移，§3.3 第 4 条）。"""
    layouts = _PLAYWRIGHT_CACHE_LAYOUTS.get(env.platform_name, {}).get(engine, ())
    if not layouts:
        return []
    prefix = "chromium" if engine == bp.ENGINE_CHROMIUM else "firefox"
    found: list[bp.BrowserCandidate] = []
    for root in env.playwright_cache_dirs:
        base = Path(root)
        if not base.is_dir():
            continue
        directories = sorted(
            (entry for entry in base.glob(f"{prefix}-*") if entry.is_dir()),
            key=lambda entry: int(_revision(entry.name) or -1),
            reverse=True,
        )
        for directory in directories:
            revision = _revision(directory.name)
            version = f"rev{revision}" if revision else None
            for parts in layouts:
                path = str(directory.joinpath(*parts))
                if not _is_present(path):
                    continue
                found.append(
                    _candidate(
                        engine,
                        bp.SOURCE_PLAYWRIGHT_CACHE,
                        path,
                        bp.CHANNEL_STABLE,
                        version=version,
                        detail=f"Playwright 缓存 {directory.name}",
                    )
                )
    return found


def _registry_candidates(env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """Windows 注册表 App Paths（自定义安装盘也能命中，计划书 §4.1）。"""
    reader = env.registry_read
    if env.platform_name != "win32" or reader is None:
        return []

    found: list[bp.BrowserCandidate] = []
    for hive in _REGISTRY_VIEWS:
        for exe, brand, channel in _APP_PATHS_EXES:
            subkey = f"{_APP_PATHS_ROOT}\\{exe}"
            for value_name in ("", "Path"):
                data = reader(hive, subkey, value_name)
                if not data:
                    continue
                path = _expand(data, home=env.home)
                if not _is_present(path):
                    break
                found.append(
                    _candidate(
                        bp.ENGINE_CHROMIUM,
                        bp.SOURCE_SYSTEM,
                        path,
                        channel,
                        detail=f"注册表 App Paths（{hive}）{brand}",
                    )
                )
                break
    return found


def _blbeacon_version(env: ProbeEnv) -> str | None:
    r"""`HKCU\Software\Google\Chrome\BLBeacon\version`：只补版本号，不产生候选。"""
    reader = env.registry_read
    if env.platform_name != "win32" or reader is None:
        return None
    for hive in ("HKCU", "HKLM", "HKCU32", "HKLM32"):
        data = reader(hive, _BLBEACON_SUBKEY, "version")
        if data:
            return data.strip()
    return None


def _layout_dirs(env: ProbeEnv, group: str) -> tuple[str, ...]:
    if group == "system":
        return env.system_dirs
    if group == "app":
        return env.app_dirs
    return ()


def _layout_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """系统安装：布局表 × 基础目录（Windows 注册表另算，见 `_registry_candidates`）。"""
    found: list[bp.BrowserCandidate] = []
    blbeacon = _blbeacon_version(env) if engine == bp.ENGINE_CHROMIUM else None
    for layout in _LAYOUTS.get(env.platform_name, ()):
        for base in _layout_dirs(env, layout.group):
            path = _join(_expand(base, home=env.home), layout.parts)
            if not _is_present(path):
                continue
            version = blbeacon if layout.brand == "chrome" else None
            found.append(
                _candidate(
                    engine,
                    bp.SOURCE_SYSTEM,
                    path,
                    layout.channel,
                    version=version,
                    detail=f"系统安装 {layout.brand}",
                )
            )
    return found


def _caskroom_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """Homebrew Cask：`<caskroom>/<cask>/<version>/...`（版本目录是通配）。"""
    if env.platform_name != "darwin":
        return []
    found: list[bp.BrowserCandidate] = []
    for caskroom in env.caskroom_dirs:
        root = Path(_expand(caskroom, home=env.home))
        if not root.is_dir():
            continue
        for cask, layout in _DARWIN_CASK_LAYOUTS:
            for version_dir in sorted(root.glob(f"{cask}/*")):
                if not version_dir.is_dir():
                    continue
                path = str(version_dir.joinpath(*layout.parts))
                if not _is_present(path):
                    continue
                found.append(
                    _candidate(
                        engine,
                        bp.SOURCE_SYSTEM,
                        path,
                        layout.channel,
                        version=version_dir.name,
                        detail=f"Homebrew Cask {cask}",
                    )
                )
    return found


def _which_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """PATH 别名（便携版/开发者）。

    **Firefox 不查 PATH**：系统 Firefox 不是 Playwright 构建（§3.4）。
    """
    if engine != bp.ENGINE_CHROMIUM:
        return []
    found: list[bp.BrowserCandidate] = []
    for name in _WHICH_NAMES.get(env.platform_name, ()):
        path = env.which(name)
        if not path or not _is_present(path):
            continue
        brand, channel = _BRAND_BY_NAME.get(name, (name, bp.CHANNEL_UNKNOWN))
        found.append(
            _candidate(
                engine,
                bp.SOURCE_SYSTEM,
                path,
                channel,
                detail=f"PATH 命中 {name}（{brand}）",
            )
        )
    return found


def _legacy_candidates(engine: str, env: ProbeEnv) -> list[bp.BrowserCandidate]:
    """随包遗留 `<resource>/firefox/...`（只读兼容，UI 提示迁移）。"""
    if engine != bp.ENGINE_FIREFOX or not env.resource_dir:
        return []
    found: list[bp.BrowserCandidate] = []
    for parts in _LEGACY_LAYOUTS.get(env.platform_name, ()):
        path = _join(_expand(env.resource_dir, home=env.home), parts)
        if not _is_present(path):
            continue
        found.append(
            _candidate(
                engine,
                bp.SOURCE_LEGACY_BUNDLED,
                path,
                bp.CHANNEL_LEGACY,
                detail="随包遗留（只读兼容，建议迁移到托管安装）",
            )
        )
    return found


# ---------------------------------------------------------------- 对外入口


def enumerate_candidates(
    engine: str,
    env: ProbeEnv,
    *,
    custom_ini_paths: Sequence[str] = (),
    managed_paths: Sequence[tuple[str | None, str]] = (),
) -> tuple[bp.BrowserCandidate, ...]:
    """枚举某引擎的候选（按来源优先级排序，未判定）。

    参数：
        engine：`chromium` 或 `firefox`，其它值 `ValueError`。
        env：注入的平台事实（`make_env()` 构造）。
        custom_ini_paths：`setting.ini` 里的自定义路径（由配置层解析后传入）。
        managed_paths：托管安装的 `(version, 绝对路径)`（由 manifest 层传入）。

    返回：
        按 custom_env → custom_ini → managed → playwright_cache → system →
        legacy 顺序排列的候选元组；同一路径只保留最优先的一条。
    """
    if engine not in bp.ENGINES:
        raise ValueError(f"未知引擎：{engine!r}（可选 {bp.ENGINES}）")

    collected: list[bp.BrowserCandidate] = []
    collected.extend(_custom_env_candidates(engine, env))
    collected.extend(_ini_candidates(engine, env, custom_ini_paths))
    collected.extend(_managed_candidates(engine, env, managed_paths))
    collected.extend(_playwright_cache_candidates(engine, env))
    if engine == bp.ENGINE_CHROMIUM:
        collected.extend(_registry_candidates(env))
        collected.extend(_layout_candidates(engine, env))
        collected.extend(_caskroom_candidates(engine, env))
        collected.extend(_which_candidates(engine, env))
    collected.extend(_legacy_candidates(engine, env))
    return _dedupe(collected)


def enumerate_all(
    env: ProbeEnv,
    *,
    custom_ini_paths: Mapping[str, Sequence[str]] | None = None,
    managed_paths: Mapping[str, Sequence[tuple[str | None, str]]] | None = None,
) -> dict[str, tuple[bp.BrowserCandidate, ...]]:
    """两个引擎一起枚举（`--browser-status` 与 GUI 向导的入口）。"""
    ini_map = custom_ini_paths or {}
    managed_map = managed_paths or {}
    return {
        engine: enumerate_candidates(
            engine,
            env,
            custom_ini_paths=ini_map.get(engine, ()),
            managed_paths=managed_map.get(engine, ()),
        )
        for engine in bp.ENGINES
    }
