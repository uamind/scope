"""打分排序与唯一选择单测（计划书 §3.3 六条规则 / §13.1）。

本文件只测**纯函数**：输入是手工构造的 `BrowserCandidate`，不碰文件系统
（最后两条是端到端集成用例，单独标注）。规则顺序按计划书逐条断言：

1. 过滤未过闸门的候选；
2. 按 source_rank 升序；
3. 同来源按 channel_rank（stable < unknown < edge < beta < dev < legacy）；
4. 同来源优先 arch == host_arch（Rosetta 降权但保留）；
5. 同分按版本号倒序；
6. 无候选 → None + 每个引擎的「为什么没有」明细。
"""

from __future__ import annotations

import inspect
import struct

import pytest

from libs.browser_provision import candidates, resolve, types as bp, validate


def cand(
    *,
    engine: str = bp.ENGINE_CHROMIUM,
    source: str = bp.SOURCE_SYSTEM,
    path: str = "/opt/chrome",
    channel: str = bp.CHANNEL_STABLE,
    version: str | None = None,
    arch: str | None = None,
    ok: bool = True,
    reason: str | None = None,
    detail: str = "",
) -> bp.BrowserCandidate:
    """构造一条候选；`ok=True` 时 reason 自动补 `ok`。"""
    return bp.BrowserCandidate(
        engine=engine,
        source=source,
        path=path,
        channel=channel,
        version=version,
        arch=arch,
        ok=ok,
        reason=reason if reason is not None else (bp.REASON_OK if ok else bp.REASON_BAD_MAGIC),
        detail=detail,
    )


# ================================================================ 规则 2：来源


def test_source_priority_custom_env_beats_everything():
    items = [
        cand(source=bp.SOURCE_SYSTEM, path="/system"),
        cand(source=bp.SOURCE_LEGACY_BUNDLED, path="/legacy"),
        cand(source=bp.SOURCE_MANAGED, path="/managed"),
        cand(source=bp.SOURCE_PLAYWRIGHT_CACHE, path="/cache"),
        cand(source=bp.SOURCE_CUSTOM_INI, path="/ini"),
        cand(source=bp.SOURCE_CUSTOM_ENV, path="/env"),
    ]

    assert resolve.select(items).path == "/env"


def test_source_priority_full_order():
    items = [
        cand(source=source, path=f"/{source}")
        for source in reversed(bp.SOURCES)
    ]

    ranked = [item.source for item in resolve.rank(items)]

    assert ranked == list(bp.SOURCES)


def test_unknown_source_ranked_last():
    items = [cand(source="future_source", path="/future"), cand(source=bp.SOURCE_SYSTEM, path="/s")]

    assert resolve.select(items).path == "/s"


# ================================================================ 规则 3：通道


def test_channel_order_within_same_source():
    items = [
        cand(channel=bp.CHANNEL_DEV, path="/dev"),
        cand(channel=bp.CHANNEL_BETA, path="/beta"),
        cand(channel=bp.CHANNEL_EDGE, path="/edge"),
        cand(channel=bp.CHANNEL_UNKNOWN, path="/chromium"),
        cand(channel=bp.CHANNEL_STABLE, path="/chrome"),
    ]

    ranked = [item.path for item in resolve.rank(items)]

    assert ranked == ["/chrome", "/chromium", "/edge", "/beta", "/dev"]


def test_legacy_channel_ranked_last():
    items = [cand(channel=bp.CHANNEL_LEGACY, path="/legacy"), cand(channel=bp.CHANNEL_DEV, path="/dev")]

    assert resolve.select(items).path == "/dev"


def test_source_beats_channel():
    """§3.3：来源优先级高于通道（托管 dev 仍胜系统 stable）。"""
    items = [
        cand(source=bp.SOURCE_SYSTEM, channel=bp.CHANNEL_STABLE, path="/system"),
        cand(source=bp.SOURCE_MANAGED, channel=bp.CHANNEL_DEV, path="/managed"),
    ]

    assert resolve.select(items).path == "/managed"


def test_unknown_channel_value_treated_as_unknown():
    items = [cand(channel="nightly", path="/nightly"), cand(channel=bp.CHANNEL_BETA, path="/beta")]

    assert [item.path for item in resolve.rank(items)] == ["/nightly", "/beta"]


# ================================================================ 规则 4：架构


def test_host_arch_candidate_ranks_before_rosetta():
    items = [
        cand(arch="x86_64", path="/rosetta"),
        cand(arch="arm64", path="/native"),
    ]

    assert resolve.select(items, host_arch="arm64").path == "/native"


def test_rosetta_candidate_is_kept_not_dropped():
    items = [cand(arch="x86_64", path="/rosetta")]

    selection = resolve.selection_for(bp.ENGINE_CHROMIUM, items, host_arch="arm64")

    assert selection.selected is not None
    assert selection.selected.path == "/rosetta"


def test_unknown_arch_arch_is_not_penalised():
    items = [cand(arch=None, path="/unknown"), cand(arch="x86_64", path="/rosetta")]

    assert resolve.select(items, host_arch="arm64").path == "/unknown"
    assert resolve.arch_penalty(cand(arch=None), "arm64") == 0


def test_arch_penalty_is_zero_without_host_arch():
    assert resolve.arch_penalty(cand(arch="x86_64"), "") == 0


def test_source_beats_arch():
    items = [
        cand(source=bp.SOURCE_SYSTEM, arch="arm64", path="/system"),
        cand(source=bp.SOURCE_MANAGED, arch="x86_64", path="/managed"),
    ]

    assert resolve.select(items, host_arch="arm64").path == "/managed"


# ================================================================ 规则 5：版本


def test_newer_semver_wins():
    items = [cand(version="145.0.7632.46", path="/old"), cand(version="146.0.1", path="/new")]

    assert resolve.select(items).path == "/new"


def test_version_segments_compare_numerically_not_lexically():
    items = [cand(version="99.0.1", path="/99"), cand(version="145.0.1", path="/145")]

    assert resolve.select(items).path == "/145"


def test_shorter_version_is_older():
    items = [cand(version="145.0", path="/short"), cand(version="145.0.1", path="/long")]

    assert resolve.select(items).path == "/long"


def test_semver_beats_revision():
    items = [cand(version="rev1217", path="/cache"), cand(version="120.0.6099.109", path="/build")]

    assert resolve.select(items).path == "/build"


def test_revision_versions_compare_numerically():
    items = [cand(version="rev1509", path="/1509"), cand(version="rev1511", path="/1511")]

    assert resolve.select(items).path == "/1511"


def test_missing_version_ranked_last():
    items = [cand(version=None, path="/none"), cand(version="145.0", path="/has")]

    assert resolve.select(items).path == "/has"


def test_garbage_version_does_not_crash():
    items = [cand(version="Chrome Dev", path="/garbage"), cand(version="145.0", path="/ok")]

    assert resolve.select(items).path == "/ok"


def test_version_key_ordering_is_consistent():
    """升序 = 更优先：新版本在前，revision 其次，无版本最后。"""
    versions = ["rev1509", "145.0", "146.0.1", "145.0.7632.46", None]
    ordered = sorted(versions, key=resolve.version_key)

    assert ordered == ["146.0.1", "145.0.7632.46", "145.0", "rev1509", None]


# ================================================================ 规则 1 / 6：过滤与空


def test_rejected_candidates_are_filtered_out():
    items = [
        cand(path="/broken", ok=False, reason=bp.REASON_BAD_MAGIC),
        cand(path="/good"),
    ]

    ranked = resolve.rank(items)

    assert [item.path for item in ranked] == ["/good"]
    assert resolve.select(items).path == "/good"


def test_select_returns_none_when_everything_rejected():
    assert resolve.select([cand(ok=False)]) is None


def test_select_returns_none_on_empty_list():
    assert resolve.select([]) is None


def test_rank_can_include_rejected_for_ui():
    items = [cand(path="/broken", ok=False), cand(path="/good")]

    ranked = resolve.rank(items, include_rejected=True)

    assert len(ranked) == 2


def test_tie_breaks_on_path_for_determinism():
    items = [cand(path="/b"), cand(path="/a"), cand(path="/c")]

    assert [item.path for item in resolve.rank(items)] == ["/a", "/b", "/c"]


# ================================================================ 选择结果与明细


def test_selection_keeps_rejected_with_reasons():
    items = [
        cand(path="/bad", ok=False, reason=bp.REASON_NOT_EXECUTABLE, detail="缺少执行权限"),
        cand(path="/good"),
    ]

    selection = resolve.selection_for(bp.ENGINE_CHROMIUM, items)

    assert selection.selected.path == "/good"
    assert [item.reason for item in selection.rejected] == [bp.REASON_NOT_EXECUTABLE]
    assert selection.explanation == ""


def test_selection_without_any_candidate_explains_why():
    selection = resolve.selection_for(bp.ENGINE_CHROMIUM, [], host_arch="arm64")

    assert selection.selected is None
    assert selection.reason == bp.SELECTION_NO_CANDIDATE
    assert "Chrome" in selection.explanation
    assert selection.available is False


def test_firefox_explanation_mentions_no_system_scan():
    explanation = resolve.explain_missing(bp.ENGINE_FIREFOX, [])

    assert "Playwright" in explanation
    assert "不扫描" in explanation


def test_all_rejected_explanation_lists_each_reason():
    items = [
        cand(path="/tmp/x", ok=False, reason=bp.REASON_WORLD_WRITABLE, detail="目录对所有人可写"),
        cand(path="/opt/y", ok=False, reason=bp.REASON_BAD_MAGIC, detail="Windows PE 二进制"),
    ]

    selection = resolve.selection_for(bp.ENGINE_CHROMIUM, items)

    assert selection.reason == bp.SELECTION_ALL_REJECTED
    assert bp.REASON_WORLD_WRITABLE in selection.explanation
    assert bp.REASON_BAD_MAGIC in selection.explanation
    assert "/tmp/x" in selection.explanation


def test_explain_missing_is_empty_when_a_candidate_passes():
    assert resolve.explain_missing(bp.ENGINE_CHROMIUM, [cand(path="/ok")]) == ""


def test_engines_do_not_leak_into_each_other():
    items = [cand(engine=bp.ENGINE_CHROMIUM, path="/chrome")]

    selection = resolve.selection_for(bp.ENGINE_FIREFOX, items)

    assert selection.selected is None
    assert selection.reason == bp.SELECTION_NO_CANDIDATE


def test_report_groups_by_engine_and_reports_ready():
    items = [
        cand(engine=bp.ENGINE_FIREFOX, source=bp.SOURCE_MANAGED, path="/ff", version="1509"),
        cand(engine=bp.ENGINE_CHROMIUM, path="/chrome"),
    ]

    report = resolve.resolve_all(items, host_arch="arm64")

    assert report.ready is True
    assert report.for_engine(bp.ENGINE_FIREFOX).selected.path == "/ff"
    assert report.for_engine(bp.ENGINE_CHROMIUM).selected.path == "/chrome"
    assert set(report.by_engine) == set(bp.ENGINES)


def test_report_not_ready_when_nothing_selected():
    report = resolve.resolve_all([], host_arch="arm64")

    assert report.ready is False
    assert all(selection.reason == bp.SELECTION_NO_CANDIDATE for selection in report.selections)


def test_sort_key_is_monotonic_with_plan_rules():
    """同一来源同通道下：宿主架构优先 → 新版本优先。"""
    items = [
        cand(arch="x86_64", version="146.0.1", path="/rosetta-new"),
        cand(arch="arm64", version="145.0.7632.46", path="/native-old"),
        cand(arch="arm64", version="146.0.1", path="/native-new"),
    ]

    assert [item.path for item in resolve.rank(items, host_arch="arm64")] == [
        "/native-new",
        "/native-old",
        "/rosetta-new",
    ]


def test_resolve_module_does_no_io():
    """判定层零 IO（§2.3 C1）：源码里不得出现 os / pathlib / open。"""
    source = inspect.getsource(resolve)

    assert "import os" not in source
    assert "from pathlib" not in source
    assert "open(" not in source


# ================================================================ 端到端（假文件系统）


def _macho(path, cputype=0x0100000C):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<II", 0xFEEDFACF, cputype) + b"\x00" * 8)
    path.chmod(0o755)
    return path


def _pe(path, machine=0x8664):
    body = (
        b"MZ"
        + b"\x00" * 58
        + struct.pack("<I", 0x40)
        + b"PE\x00\x00"
        + struct.pack("<H", machine)
        + b"\x00" * 8
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    path.chmod(0o755)
    return path


def test_end_to_end_macos_legacy_pe_is_rejected_and_chrome_selected(tmp_path):
    app_root = tmp_path / "Applications"
    chrome = _macho(app_root / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome")
    resource = tmp_path / "resource"
    _pe(resource / "firefox" / "Nightly.app" / "Contents" / "MacOS" / "firefox")

    env = candidates.make_env(
        "darwin",
        arch="arm64",
        environ={"HOME": str(tmp_path / "home")},
        which=lambda name: None,
        home=str(tmp_path / "home"),
        resource_dir=str(resource),
        app_dirs=(str(app_root),),
        caskroom_dirs=(),
        playwright_cache_dirs=(),
    )
    found = [
        *candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env),
        *candidates.enumerate_candidates(bp.ENGINE_FIREFOX, env),
    ]
    validated = validate.validate_candidates(
        found,
        bp.host_info("darwin", arch="arm64"),
        quarantine_reader=lambda path: None,
    )
    report = resolve.resolve_all(validated, host_arch="arm64")

    assert report.for_engine(bp.ENGINE_CHROMIUM).selected.path == str(chrome)
    firefox = report.for_engine(bp.ENGINE_FIREFOX)
    assert firefox.selected is None
    assert firefox.reason == bp.SELECTION_ALL_REJECTED
    assert bp.REASON_BAD_MAGIC in firefox.explanation


def test_end_to_end_playwright_cache_beats_system_install(tmp_path):
    """§3.3：playwright_cache（4）优先于 system（5）。"""
    cache = tmp_path / "ms-playwright" / "chromium-1217" / "chrome-linux" / "chrome"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\x00" * 10 + struct.pack("<H", 0x3E))
    cache.chmod(0o755)
    system = tmp_path / "usr" / "bin" / "google-chrome"
    system.parent.mkdir(parents=True)
    system.write_bytes(b'#!/bin/sh\nexec /opt/google/chrome/chrome "$@"\n')
    system.chmod(0o755)

    env = candidates.make_env(
        "linux",
        arch="x86_64",
        environ={"HOME": str(tmp_path / "home")},
        which=lambda name: None,
        home=str(tmp_path / "home"),
        system_dirs=(str(tmp_path / "usr" / "bin"),),
        playwright_cache_dirs=(str(tmp_path / "ms-playwright"),),
    )
    found = candidates.enumerate_candidates(bp.ENGINE_CHROMIUM, env)
    validated = validate.validate_candidates(found, bp.host_info("linux", arch="x86_64"))
    selection = resolve.selection_for(bp.ENGINE_CHROMIUM, validated, host_arch="x86_64")

    assert selection.selected.source == bp.SOURCE_PLAYWRIGHT_CACHE
    assert selection.selected.path == str(cache)
