"""`browserSource` / `browserPinnedVersion` 的执行期语义（t19）。

背景：t7 交付后这两个 ini 键只是「持久化 + 展示」，供给层完全没有执行期语义
（和 t17 的「开关点了没反应」同类问题）。本文件锁定三件事：

1. **来源过滤**：`resolve.rank/select/selection_for/resolve_all` 的
   `allowed_sources`；auto 不过滤、managed/system/custom 各自收窄；被过滤的候选
   进 `rejected` 且原因是候选级的 `source_not_allowed`（不进错误码表）。
2. **参数贯通**：`api.status(source=..., pinned=...)` 与
   `api.current_executable(engine, source=..., pinned=...)`；钉版未装时
   selected=None + explanation 指明钉版未安装（`version_not_installed` 词表）。
3. **默认行为逐字不变**：`source="auto", pinned=None` 与改动前实现（不传过滤）
   的结果对象相等，并有 golden 快照。

三平台假文件系统（win32/darwin/linux）各造一套「自定义 / 托管 / 系统 / 缓存」
候选，因此 4 种 source × 2 引擎 × 3 平台 = 24 组矩阵用例全部在任意一台机器可跑。
"""

from __future__ import annotations

import ast
import struct
from dataclasses import dataclass
from pathlib import Path

import pytest

from libs.browser_provision import api, candidates, errors, resolve
from libs.browser_provision import types as bp

ARM64 = 0x0100000C
X86_64 = 0x01000007
PLATFORMS = ("win32", "darwin", "linux")
MODES = ("auto", "managed", "system", "custom")

#: 每个 (source, engine) 的预期选中来源（None = 这个设置下没有可用候选）。
EXPECTED_SELECTED = {
    ("auto", "chromium"): bp.SOURCE_CUSTOM_ENV,
    ("auto", "firefox"): bp.SOURCE_MANAGED,
    ("managed", "chromium"): bp.SOURCE_MANAGED,
    ("managed", "firefox"): bp.SOURCE_MANAGED,
    ("system", "chromium"): bp.SOURCE_SYSTEM,
    ("system", "firefox"): None,
    ("custom", "chromium"): bp.SOURCE_CUSTOM_ENV,
    ("custom", "firefox"): None,
}


# ================================================================ 假文件系统


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    return path


def _macho(path: Path, cpu: int = ARM64) -> Path:
    return _write(path, struct.pack("<II", 0xFEEDFACF, cpu) + b"\x00" * 8)


def _elf(path: Path, machine: int = 0x3E) -> Path:
    ident = b"\x7fELF" + bytes([2, 1, 1, 0])
    return _write(path, ident + b"\x00" * 10 + struct.pack("<H", machine) + b"\x00" * 32)


def _pe(path: Path, machine: int = 0x8664) -> Path:
    body = (
        b"MZ"
        + b"\x00" * 58
        + struct.pack("<I", 0x40)
        + b"PE\x00\x00"
        + struct.pack("<H", machine)
        + b"\x00" * 8
    )
    return _write(path, body)


def _binary(platform: str, path: Path) -> Path:
    if platform == "darwin":
        return _macho(path)
    if platform == "linux":
        return _elf(path)
    return _pe(path)


@dataclass(frozen=True, slots=True)
class Tree:
    """一套假目录树：四种来源各一个候选（每平台一份）。"""

    platform: str
    env: candidates.ProbeEnv
    #: 按引擎给托管路径：`candidates` 不猜路径属于哪个引擎，两个引擎共用一个
    #: 列表会把 Firefox 的二进制算进 Chromium 的候选里。
    managed: dict[str, tuple[tuple[str, str], ...]]
    managed_paths: dict[str, str]
    system_chrome: str
    custom_paths: dict[str, str]
    cache_paths: dict[str, str]


def build_tree(tmp_path: Path, platform: str) -> Tree:
    """按平台布局造「自定义 / 托管 / 系统 / Playwright 缓存」四类候选。"""
    arch = "arm64" if platform == "darwin" else "x86_64"
    home = tmp_path / "home"
    system_root = tmp_path / ("ProgramFiles" if platform == "win32" else "sys-root")
    apps = tmp_path / "Applications"
    cache = tmp_path / "ms-playwright"
    custom_dir = tmp_path / "custom"
    managed_dir = tmp_path / "managed"

    # 系统安装：只有 chromium 有（Firefox 不扫系统路径，§3.4）
    system_chrome = {
        "win32": system_root / "Google" / "Chrome" / "Application" / "chrome.exe",
        "darwin": apps / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
        "linux": system_root / "usr" / "bin" / "google-chrome",
    }[platform]
    _binary(platform, system_chrome)

    # Windows 上闸门②要求 .exe 后缀（POSIX 上不需要）
    suffix = ".exe" if platform == "win32" else ""

    # 自定义：环境变量指定的 Chrome / Firefox（Firefox 会被 §3.4 的探针规则拦下）
    custom_chrome = _binary(platform, custom_dir / f"chrome-custom{suffix}")
    custom_firefox = _binary(platform, custom_dir / f"firefox-custom{suffix}")

    # 托管安装：manifest 里登记的版本
    managed_paths = {
        "chromium": str(
            _binary(platform, managed_dir / "chromium" / "145.0.7632.6" / f"chrome{suffix}")
        ),
        "firefox": str(
            _binary(platform, managed_dir / "firefox" / "1509" / f"firefox{suffix}")
        ),
    }

    # Playwright 缓存
    chromium_rel = {
        "win32": ("chrome-win", "chrome.exe"),
        "darwin": (
            "chrome-mac-arm64",
            "Google Chrome for Testing.app",
            "Contents",
            "MacOS",
            "Google Chrome for Testing",
        ),
        "linux": ("chrome-linux", "chrome"),
    }[platform]
    firefox_rel = {
        "win32": ("firefox", "firefox.exe"),
        "darwin": ("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),
        "linux": ("firefox", "firefox"),
    }[platform]
    cache_paths = {
        "chromium": str(_binary(platform, cache / "chromium-1217" / Path(*chromium_rel))),
        "firefox": str(_binary(platform, cache / "firefox-1509" / Path(*firefox_rel))),
    }

    environ = {
        "HOME": str(home),
        "SCOPE_BROWSER_CHROME_PATH": str(custom_chrome),
        "SCOPE_BROWSER_FIREFOX_PATH": str(custom_firefox),
    }
    kwargs: dict[str, object] = {"playwright_cache_dirs": (str(cache),)}
    if platform == "win32":
        environ["ProgramFiles"] = str(system_root)
        environ["LOCALAPPDATA"] = str(tmp_path / "LocalAppData")
        kwargs["system_dirs"] = (str(system_root),)
    elif platform == "darwin":
        kwargs["app_dirs"] = (str(apps),)
        kwargs["caskroom_dirs"] = ()
    else:
        kwargs["system_dirs"] = (str(system_root / "usr" / "bin"),)

    env = candidates.make_env(
        platform,
        arch=arch,
        environ=environ,
        which=lambda name: None,
        home=str(home),
        **kwargs,  # type: ignore[arg-type]
    )
    managed = {
        "firefox": (("1509", managed_paths["firefox"]),),
        "chromium": (("145.0.7632.6", managed_paths["chromium"]),),
    }
    return Tree(
        platform=platform,
        env=env,
        managed=managed,
        managed_paths=managed_paths,
        system_chrome=str(system_chrome),
        custom_paths={"chromium": str(custom_chrome), "firefox": str(custom_firefox)},
        cache_paths=cache_paths,
    )


@pytest.fixture(params=PLATFORMS)
def tree(request, tmp_path: Path) -> Tree:
    return build_tree(tmp_path, request.param)


# ================================================================ 来源映射（纯函数）


def test_allowed_sources_mapping():
    assert resolve.allowed_sources_for("auto") is None
    assert resolve.allowed_sources_for(None) is None
    assert resolve.allowed_sources_for("") is None
    assert resolve.allowed_sources_for("MANAGED") == frozenset(
        {bp.SOURCE_MANAGED, bp.SOURCE_PLAYWRIGHT_CACHE}
    )
    assert resolve.allowed_sources_for("system") == frozenset({bp.SOURCE_SYSTEM})
    assert resolve.allowed_sources_for("custom") == frozenset(
        {bp.SOURCE_CUSTOM_ENV, bp.SOURCE_CUSTOM_INI}
    )


def test_unknown_source_mode_falls_back_to_auto():
    assert resolve.allowed_sources_for("whatever") is None


def test_source_not_allowed_is_not_an_error_code():
    """新常量只是候选原因：不得进 §7.2 的 reason→错误码表。"""
    assert "source_not_allowed" not in errors.ERROR_CODES
    assert "source_not_allowed" not in bp.REASONS
    # §7.2 的 9 条映射保持原样
    assert errors.error_code_for("unsupported_platform") == "invalid_spec"
    assert errors.http_status_for("install_in_progress") == 429


def _cand(source: str, *, engine: str = "chromium", path: str | None = None, version=None, ok=True):
    return bp.BrowserCandidate(
        engine=engine,
        source=source,
        path=path or f"/{source}",
        channel=bp.CHANNEL_STABLE,
        version=version,
        ok=ok,
        reason=bp.REASON_OK if ok else bp.REASON_BAD_MAGIC,
    )


def test_rank_filters_disallowed_sources_and_keeps_them_when_asked():
    items = [_cand(bp.SOURCE_MANAGED), _cand(bp.SOURCE_SYSTEM)]

    assert [c.source for c in resolve.rank(items, allowed_sources={"system"})] == [
        bp.SOURCE_SYSTEM
    ]
    with_rejected = resolve.rank(
        items, allowed_sources={"system"}, include_rejected=True
    )
    filtered = [c for c in with_rejected if c.source == bp.SOURCE_MANAGED]
    assert filtered and filtered[0].ok is False
    assert filtered[0].reason == bp.REASON_SOURCE_NOT_ALLOWED


def test_select_respects_allowed_sources():
    items = [_cand(bp.SOURCE_CUSTOM_ENV), _cand(bp.SOURCE_SYSTEM)]

    assert resolve.select(items).source == bp.SOURCE_CUSTOM_ENV
    assert resolve.select(items, allowed_sources={"system"}).source == bp.SOURCE_SYSTEM
    assert resolve.select(items, allowed_sources={"managed"}) is None


def test_selection_for_puts_filtered_candidates_into_rejected():
    items = [_cand(bp.SOURCE_CUSTOM_ENV), _cand(bp.SOURCE_MANAGED)]

    selection = resolve.selection_for(
        "chromium", items, allowed_sources={bp.SOURCE_MANAGED}
    )

    assert selection.selected.source == bp.SOURCE_MANAGED
    assert [c.source for c in selection.ranked] == [bp.SOURCE_MANAGED]
    assert [(c.source, c.reason) for c in selection.rejected] == [
        (bp.SOURCE_CUSTOM_ENV, bp.REASON_SOURCE_NOT_ALLOWED)
    ]


def test_selection_all_filtered_explains_source_filtering():
    items = [_cand(bp.SOURCE_CUSTOM_ENV), _cand(bp.SOURCE_MANAGED)]

    selection = resolve.selection_for("chromium", items, allowed_sources={"system"})

    assert selection.selected is None
    assert selection.reason == bp.SELECTION_ALL_REJECTED
    assert "browserSource" in selection.explanation
    assert bp.REASON_SOURCE_NOT_ALLOWED in selection.explanation


def test_gate_rejected_candidates_keep_their_own_reason():
    """来源过滤不覆盖闸门原因：错架构就还是 arch_mismatch。"""
    broken = bp.BrowserCandidate(
        engine="firefox",
        source=bp.SOURCE_CUSTOM_ENV,
        path="/broken",
        channel=bp.CHANNEL_UNKNOWN,
        ok=False,
        reason=bp.REASON_NOT_PLAYWRIGHT_BUILD,
    )
    selection = resolve.selection_for(
        "firefox", [broken], allowed_sources={bp.SOURCE_MANAGED}
    )

    assert selection.rejected[0].reason == bp.REASON_NOT_PLAYWRIGHT_BUILD


# ================================================================ 4 × 2 × 3 矩阵


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("engine", bp.ENGINES)
def test_source_matrix(tree: Tree, mode: str, engine: str):
    report = api.status(env=tree.env, managed_paths=tree.managed, source=mode)
    selection = report.for_engine(engine)
    allowed = resolve.allowed_sources_for(mode)

    # 1) 选中的来源必须在允许集合内
    if allowed is not None and selection.selected is not None:
        assert selection.selected.source in allowed

    # 2) 排名表里绝不能出现被禁来源
    if allowed is not None:
        assert all(candidate.source in allowed for candidate in selection.ranked)

    # 3) 基线下可用、但被本模式过滤掉的候选 → rejected + source_not_allowed
    baseline = api.status(env=tree.env, managed_paths=tree.managed)
    for candidate in baseline.for_engine(engine).ranked:
        if allowed is not None and candidate.source not in allowed:
            matches = [
                item
                for item in selection.rejected
                if item.path == candidate.path
                and item.reason == bp.REASON_SOURCE_NOT_ALLOWED
            ]
            assert matches, f"{mode}/{engine}: 过滤候选未进 rejected：{candidate.path}"

    # 4) 预期选中来源
    expected = EXPECTED_SELECTED[(mode, engine)]
    assert (selection.selected.source if selection.selected else None) == expected


def test_source_system_ignores_managed_install(tree: Tree):
    """对照输出 1：source=system 时托管安装被忽略（但仍在 rejected 里可解释）。"""
    report = api.status(env=tree.env, managed_paths=tree.managed, source="system")
    selection = report.for_engine("chromium")

    assert selection.selected.source == bp.SOURCE_SYSTEM
    managed_rejected = [
        item
        for item in selection.rejected
        if item.source == bp.SOURCE_MANAGED
    ]
    assert managed_rejected
    assert managed_rejected[0].reason == bp.REASON_SOURCE_NOT_ALLOWED
    assert all(item.source == bp.SOURCE_SYSTEM for item in selection.ranked)


def test_source_managed_ignores_system_chrome(tree: Tree):
    """对照输出 2：source=managed 时系统 Chrome 被忽略（自定义来源同理）。"""
    report = api.status(env=tree.env, managed_paths=tree.managed, source="managed")
    selection = report.for_engine("chromium")

    assert selection.selected.source == bp.SOURCE_MANAGED
    rejected_sources = {item.source for item in selection.rejected}
    assert bp.SOURCE_SYSTEM in rejected_sources
    assert bp.SOURCE_CUSTOM_ENV in rejected_sources
    assert all(
        item.reason == bp.REASON_SOURCE_NOT_ALLOWED
        for item in selection.rejected
        if item.source in {bp.SOURCE_SYSTEM, bp.SOURCE_CUSTOM_ENV}
    )


def test_source_managed_accepts_playwright_cache_when_no_managed_install(tree: Tree):
    """managed 口径包含 playwright_cache（没有托管安装时仍可用）。"""
    report = api.status(env=tree.env, managed_paths=(), source="managed")
    selection = report.for_engine("chromium")

    assert selection.selected is not None
    assert selection.selected.source == bp.SOURCE_PLAYWRIGHT_CACHE


# ================================================================ 钉版


def test_pinned_version_selects_only_that_version(tmp_path: Path):
    tree = build_tree(tmp_path, "darwin")
    extra = _macho(tmp_path / "managed" / "firefox" / "1511" / "firefox")
    managed = {
        **tree.managed,
        "firefox": (*tree.managed["firefox"], ("1511", str(extra))),
    }

    report = api.status(env=tree.env, managed_paths=managed, pinned="1511")
    selection = report.for_engine("firefox")

    assert selection.selected is not None
    assert selection.selected.version == "1511"
    assert all(item.version == "1511" for item in selection.ranked)
    mismatch = [
        item for item in selection.rejected if item.reason == bp.REASON_VERSION_NOT_INSTALLED
    ]
    # 其它版本（含 Playwright 缓存的 rev1509）都被标成「钉版不匹配」
    assert mismatch and all(item.version != "1511" for item in mismatch)


def test_pinned_missing_reports_version_not_installed(tmp_path: Path):
    tree = build_tree(tmp_path, "darwin")

    report = api.status(env=tree.env, managed_paths=tree.managed, pinned="9999")
    selection = report.for_engine("firefox")

    assert selection.selected is None
    assert selection.reason == bp.SELECTION_ALL_REJECTED
    assert "已钉版 9999" in selection.explanation
    assert "现有" in selection.explanation
    assert any(
        item.reason == bp.REASON_VERSION_NOT_INSTALLED for item in selection.rejected
    )
    # 闸门已判死的候选保留自己的原因（例如 Firefox 自定义路径），不会被改写成版本不符
    assert any(
        item.reason == bp.REASON_NOT_PLAYWRIGHT_BUILD for item in selection.rejected
    )


def test_pinned_missing_without_candidates_mentions_pin(tree: Tree):
    report = api.status(env=tree.env, managed_paths=(), pinned="9999", source="managed")
    selection = report.for_engine("firefox")

    assert selection.selected is None
    assert "已钉版 9999" in selection.explanation


def test_current_executable_honours_pinned_and_source(tmp_path: Path):
    tree = build_tree(tmp_path, "darwin")
    api.invalidate()

    assert api.current_executable(
        "chromium", env=tree.env, managed_paths=tree.managed, source="system"
    ) == tree.system_chrome
    assert api.current_executable(
        "chromium", env=tree.env, managed_paths=tree.managed, source="managed"
    ) == tree.managed_paths["chromium"]
    assert api.current_executable(
        "chromium",
        env=tree.env,
        managed_paths=tree.managed,
        source="managed",
        pinned="9999",
    ) is None
    assert api.current_executable(
        "chromium",
        env=tree.env,
        managed_paths=tree.managed,
        source="managed",
        pinned="145.0.7632.6",
    ) == tree.managed_paths["chromium"]


def test_current_executable_cache_key_separates_source_and_pin(tmp_path: Path):
    """同一进程内换 source/pin 必须立刻换答案（缓存键包含两者）。"""
    tree = build_tree(tmp_path, "darwin")
    api.invalidate()

    system = api.current_executable(
        "chromium", env=tree.env, managed_paths=tree.managed, source="system"
    )
    managed = api.current_executable(
        "chromium", env=tree.env, managed_paths=tree.managed, source="managed"
    )
    custom = api.current_executable(
        "chromium", env=tree.env, managed_paths=tree.managed, source="custom"
    )

    assert system == tree.system_chrome
    assert managed == tree.managed_paths["chromium"]
    assert custom == tree.custom_paths["chromium"]
    assert len({system, managed, custom}) == 3


# ================================================================ 默认行为不变（快照）


def test_default_status_matches_unfiltered_implementation(tmp_path: Path):
    """`source="auto", pinned=None` 必须与「不传过滤」的实现逐字段相等。"""
    tree = build_tree(tmp_path, "darwin")

    report = api.status(env=tree.env, managed_paths=tree.managed)
    collected = [
        api.collect(engine, env=tree.env, managed_paths=tree.managed[engine])
        for engine in bp.ENGINES
    ]
    expected = resolve.resolve_all(
        tuple(candidate for item in collected for candidate in item.validated),
        host_arch=collected[0].host.arch,
    )

    assert report == expected


def test_default_status_golden_snapshot(tmp_path: Path):
    """golden：darwin 假目录树上 auto 模式的选择结构（改动前后应完全一致）。"""
    tree = build_tree(tmp_path, "darwin")

    report = api.status(env=tree.env, managed_paths=tree.managed)
    summary = {
        selection.engine: {
            "selected": selection.selected.source if selection.selected else None,
            "ranked": [candidate.source for candidate in selection.ranked],
            "rejected": [
                (candidate.source, candidate.reason) for candidate in selection.rejected
            ],
            "reason": selection.reason,
            "explanation": selection.explanation,
        }
        for selection in report.selections
    }

    assert summary == {
        "chromium": {
            "selected": bp.SOURCE_CUSTOM_ENV,
            "ranked": [
                bp.SOURCE_CUSTOM_ENV,
                bp.SOURCE_MANAGED,
                bp.SOURCE_PLAYWRIGHT_CACHE,
                bp.SOURCE_SYSTEM,
            ],
            "rejected": [],
            "reason": "",
            "explanation": "",
        },
        "firefox": {
            "selected": bp.SOURCE_MANAGED,
            "ranked": [bp.SOURCE_MANAGED, bp.SOURCE_PLAYWRIGHT_CACHE],
            # Firefox 自定义路径必须过真启动探针（§3.4），未注入探针时按
            # not_playwright_build 保留在 rejected 里
            "rejected": [(bp.SOURCE_CUSTOM_ENV, bp.REASON_NOT_PLAYWRIGHT_BUILD)],
            "reason": "",
            "explanation": "",
        },
    }


# ================================================================ 分层约束


def test_supply_layer_does_not_import_gui_or_cli():
    """供给层必须能被任何入口 import：不得反向依赖 GUI / WebUI / API / CLI。"""
    forbidden = ("ui", "ui_web", "api_service", "PySide6", "libs.KunScan", "KunScan")
    package = Path(api.__file__).resolve().parent
    offenders: list[str] = []

    for path in sorted(package.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == bad or name.startswith(bad + ".") for bad in forbidden):
                    offenders.append(f"{path.name}: {name}")

    assert offenders == []
