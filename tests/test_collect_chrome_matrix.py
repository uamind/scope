"""scripts/collect_chrome_matrix.py 的解析/推导契约测试（S3 追加口径）。

只测纯函数与离线路径：解析 Android 平台页、版本对齐、双向区间推导、
覆盖率四分类、--dry-run 不写盘。真实抓取在采集运行时完成，不进单元测试。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import collect_chrome_matrix as matrix

PLATFORMS_HTML = """
<h2 id="16" data-text="Android 16 (API level 36)" tabindex="-1">Android 16 (API level 36)</h2>
<h4 data-text="Revision 1 (March 2025)">Revision 1 (March 2025)</h4>
<h2 id="12" data-text="Android 12 (API levels 31, 32)" tabindex="-1">Android 12 (API levels 31, 32)</h2>
<h4 data-text="Revision 1 (March 2022)">Revision 1 (March 2022)</h4>
<h2 id="10" data-text="Android 10 (API level 29)" tabindex="-1">Android 10 (API level 29)</h2>
<h4 data-text="Revision 5 (July 2020)">Revision 5 (July 2020)</h4>
<h2 id="8.0" data-text="Android 8.0 (API level 26)" tabindex="-1">Android 8.0 (API level 26)</h2>
<h4 data-text="Revision 1 (August 2017)">Revision 1 (August 2017)</h4>
"""


def test_parse_android_platforms_reads_api_levels_plural_and_any_revision() -> None:
    parsed = matrix.parse_android_platforms(PLATFORMS_HTML, sha="deadbeef")
    assert parsed["16"].released_month == "2025-03"
    assert parsed["12"].api_level == 31  # "API levels 31, 32" 取第一个
    assert parsed["12"].released_month == "2022-03"
    assert parsed["10"].released_month == "2020-07"  # Revision 5 也接受
    assert parsed["8.0"].api_level == 26


def test_resolve_platform_matches_model_version_spelling() -> None:
    parsed = matrix.parse_android_platforms(PLATFORMS_HTML, sha="x")
    assert matrix._resolve_platform("8.0.0", parsed) is parsed["8.0"]
    assert matrix._resolve_platform("12", parsed) is parsed["12"]
    assert matrix._resolve_platform("17", parsed) is None


def _chrome(milestone: int, date: str) -> matrix.ChromeRelease:
    return matrix.ChromeRelease(
        milestone=milestone,
        version=f"{milestone}.0.0.0",
        released_at=date,
        ref="u",
        sha256="s",
    )


def test_derive_uses_documented_bounds_and_leaves_blanks() -> None:
    android = matrix.parse_android_platforms(PLATFORMS_HTML, sha="x")
    chrome = {
        84: _chrome(84, "2020-07-15"),
        99: _chrome(99, "2022-03-10"),
        135: _chrome(135, "2025-03-20"),
        143: _chrome(143, "2025-11-20"),
    }
    timeline = [
        matrix.RequirementSnapshot(
            "20240105063807", "2024-01-05", "8.0", "wb1", "sha1"
        ),
        matrix.RequirementSnapshot("20260103112033", "2026-01-03", "10", "wb2", "sha2"),
    ]
    derivations = matrix.derive(["8.0.0", "10", "16"], chrome, android, timeline)
    # Android 8.0.0：官方文档 2026-01 已要求 10+，当时最新稳定版 M143 → 上界 143。
    assert derivations["8.0.0"].chrome_min == 84
    assert derivations["8.0.0"].chrome_max == 143
    # Android 10 仍被当前文档支持 → max 留空（不猜）。
    assert derivations["10"].chrome_max is None
    # Android 16 的平台记录在（2025-03），M135 是其后的第一个稳定版；max 留空。
    assert derivations["16"].chrome_min == 135
    assert derivations["16"].chrome_max is None


def test_coverage_classes_splits_four_ways() -> None:
    rows = {
        "9": {"chrome_min": 69, "chrome_max": 143},
        "10": {"chrome_min": 84, "chrome_max": None},
        "17": {"chrome_min": None, "chrome_max": None},
        "18": {"chrome_min": None, "chrome_max": 120},
    }
    classes = matrix.coverage_classes(rows)
    assert classes["both"] == ["9"]
    assert classes["min_only"] == ["10"]
    assert classes["max_only"] == ["18"]
    assert classes["neither"] == ["17"]


def test_evidence_rows_carry_ref_and_sha_for_every_bound() -> None:
    android = matrix.parse_android_platforms(PLATFORMS_HTML, sha="x")
    chrome = {84: _chrome(84, "2020-07-15"), 143: _chrome(143, "2025-11-20")}
    timeline = [
        matrix.RequirementSnapshot("20260103112033", "2026-01-03", "10", "wb2", "sha2")
    ]
    derivations = matrix.derive(["9", "10"], chrome, android, timeline)
    rows = matrix.build_evidence_rows(
        derivations, chrome=chrome, android=android, timeline=timeline
    )
    bound_rows = [
        row
        for row in rows
        if row["field"].startswith("os.min_sdk_matrix.")
        and ".source." not in row["field"]
    ]
    assert len(bound_rows) == 4  # 2 个版本 × 2 个方向
    for row in bound_rows:
        assert row["schema"] == "spec-evidence/1"
        assert row["evidence_level"] == "derived"
        if row["status"] == "ok":
            assert row["ref"] and isinstance(row["value"], int)
            assert row["sha256"]
        else:
            assert row["value"] is None
    sources = {
        row["source"] for row in rows if row["field"].endswith(".source.chromiumdash")
    }
    assert sources == {"chromiumdash"}


def test_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "os" / "min_sdk_matrix.json"
    evidence = tmp_path / "evidence" / "20261125.jsonl"
    code = matrix.main(
        ["--out", str(out), "--evidence", str(evidence), "--dry-run", "--no-cache"]
    )
    assert code == 0
    assert not out.exists()
    assert not evidence.exists()
    assert "[dry-run]" in capsys.readouterr().out
