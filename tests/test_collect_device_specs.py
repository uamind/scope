"""scripts/collect_device_specs.py 的契约测试（计划书 §6.1 / S3 验收）。

覆盖 8 条口径：

1. --dry-run 零网络零写盘：不发请求、不建目录、不写缓存；未命中缓存时只把
   「本来会请求的 URL」列出来；
2. 缓存命中时 dry-run 仍能打印「将写入的行」，且不联网；
3. 一次真实运行的证据行必含 source / ref / sha256 / fetched_at / license 等必填字段；
4. 源只给物理 PPI 时 density_dpi 落 missing + value=None（不从 PPI 反推密度）；
5. 频控：同域名两次请求之间至少间隔 1/rate 秒（假时钟断言，不真等待）；
6. 多源冲突不猜：写 conflict 行（value=None + candidates）并进人工队列；
7. 未知源 / 侦察专用源不能进生产采集（exit 2）；
8. append-only：同日重跑不产生重复行，既有内容不被改写。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import collect_device_specs as collector

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ANDROID = ROOT / "specs" / "models" / "sample.android.jsonl"

SEARCH_HTML = """
<html><body>
<a title="Xiaomi Redmi K80 5G Premium Edition Dual SIM TD-LTE CN 512GB 24117RK2CC"
   href="index.php?m=device&id=24223">details</a>
</body></html>
"""

DEVICE_HTML = """
<html><body><table>
<tr><td>Display</td><td>Resolution 1440x3200 Horizontal</td></tr>
<tr><td>Pixel Density</td><td>526 PPI</td></tr>
<tr><td>Application processor, Chipset</td>
    <td>CPU Qualcomm Snapdragon 8 Gen 3 SM8650-AB (Lanai), 2023, 64 bit, octa-core</td></tr>
<tr><td>Graphical Subsystem</td>
    <td>Graphical Controller Qualcomm Adreno 750 GPU Clock : 770 MHz</td></tr>
</table></body></html>
"""


class FakeTransport:
    """把 urllib 换成按 URL 回 canned HTML 的假传输层，并记录调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(
        self,
        url: str,
        method: str,
        data: bytes | None,
        headers: dict[str, str],
        timeout: float,
    ) -> tuple[int, bytes]:
        self.calls.append((method, url))
        if "m=device&s=list" in url:
            return 200, SEARCH_HTML.encode()
        if "m=device&id=" in url:
            return 200, DEVICE_HTML.encode()
        return 404, b"not found"


def _write_local(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


def _read_rows(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_dry_run_is_zero_network_and_zero_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--dry-run：不联网、不建目录、不写缓存，只打印计划。"""
    calls: list[str] = []

    def bomb(*args: Any, **kwargs: Any) -> Any:  # pragma: no cover - 调用即失败
        calls.append(str(args[0]))
        raise AssertionError("dry-run 不允许发请求")

    monkeypatch.setattr(collector.urllib.request, "urlopen", bomb)
    out = tmp_path / "evidence" / "spec_db" / "20261125.jsonl"
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb,device_faker_config",
            "--out",
            str(out),
            "--cache-dir",
            str(tmp_path / "evidence" / "spec_db" / "cache"),
            "--dry-run",
        ]
    )
    assert code == 0
    assert calls == []
    assert not out.exists()
    assert not (tmp_path / "evidence").exists()


def test_dry_run_reports_planned_fetches_and_planned_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "20261125.jsonl"
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb",
            "--out",
            str(out),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--dry-run",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "计划写入" in printed
    assert "本应请求" in printed
    assert "phonedb.net" in printed
    assert not out.exists()


def test_dry_run_uses_cache_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """先跑一次真采把缓存填上，再 dry-run：不联网也能打印将写入的行。"""
    out = tmp_path / "20261125.jsonl"
    cache = tmp_path / "cache"
    transport = FakeTransport()
    monkeypatch.setattr(collector, "default_transport", transport)
    assert (
        collector.main(
            [
                "--models",
                str(SAMPLE_ANDROID),
                "--sources",
                "phonedb",
                "--out",
                str(out),
                "--cache-dir",
                str(cache),
            ]
        )
        == 0
    )
    calls_before = len(transport.calls)
    capsys.readouterr()

    def bomb(*args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("dry-run 不允许发请求")

    monkeypatch.setattr(collector.urllib.request, "urlopen", bomb)
    assert (
        collector.main(
            [
                "--models",
                str(SAMPLE_ANDROID),
                "--sources",
                "phonedb",
                "--out",
                str(tmp_path / "b.jsonl"),
                "--cache-dir",
                str(cache),
                "--dry-run",
            ]
        )
        == 0
    )
    printed = capsys.readouterr().out
    assert "display.physical.width_px = 1440" in printed
    assert len(transport.calls) == calls_before


def test_real_run_evidence_rows_have_all_required_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "20261125.jsonl"
    monkeypatch.setattr(collector, "default_transport", FakeTransport())
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb",
            "--out",
            str(out),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--limit",
            "1",
        ]
    )
    assert code == 0
    rows = _read_rows(out)
    assert rows
    required = {
        "schema",
        "id",
        "platform",
        "model",
        "field",
        "value",
        "source",
        "ref",
        "sha256",
        "fetched_at",
        "license",
        "evidence_level",
        "status",
    }
    for row in rows:
        assert required <= set(row), row
        assert row["source"] == "phonedb"
        assert row["ref"] and row["ref"].startswith("https://phonedb.net/")
        assert isinstance(row["sha256"], str) and len(row["sha256"]) == 64
        assert "T" in row["fetched_at"]
        assert row["license"]
    fields = {row["field"]: row for row in rows}
    assert fields["display.physical.width_px"]["value"] == 1440
    assert fields["display.physical.height_px"]["value"] == 3200
    assert fields["display.physical.ppi"]["value"] == 526
    assert (
        fields["soc.chipset"]["value"]
        == "Qualcomm Snapdragon 8 Gen 3 SM8650-AB (Lanai)"
    )
    assert fields["soc.gpu"]["value"] == "Qualcomm Adreno 750"
    assert fields[collector.SOURCE_FIELD]["status"] == "ok"


def test_density_dpi_is_missing_not_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "20261125.jsonl"
    monkeypatch.setattr(collector, "default_transport", FakeTransport())
    collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb",
            "--out",
            str(out),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--limit",
            "1",
        ]
    )
    rows = {row["field"]: row for row in _read_rows(out)}
    density = rows["display.physical.density_dpi"]
    assert density["status"] == "missing"
    assert density["value"] is None
    assert density["detail"] == "source_reports_ppi_only"


def test_rate_limiter_spaces_requests_per_host() -> None:
    clock = {"now": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    limiter = collector.RateLimiter(2.0, clock=lambda: clock["now"], sleep=fake_sleep)
    limiter.wait("example.com")
    limiter.wait("example.com")
    assert limiter.sleeps and limiter.sleeps[0] == pytest.approx(0.5, abs=0.01)
    limiter.wait("other.example")
    assert len(limiter.sleeps) == 1  # 不同域名各自计时


def test_cache_prevents_second_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "20261125.jsonl"
    cache = tmp_path / "cache"
    transport = FakeTransport()
    monkeypatch.setattr(collector, "default_transport", transport)
    collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb",
            "--out",
            str(out),
            "--cache-dir",
            str(cache),
        ]
    )
    first_calls = len(transport.calls)
    assert first_calls >= 2
    collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "phonedb",
            "--out",
            str(out),
            "--cache-dir",
            str(cache),
        ]
    )
    assert len(transport.calls) == first_calls  # 第二次全命中缓存


def test_conflict_is_queued_not_guessed(tmp_path: Path) -> None:
    first = _write_local(
        tmp_path / "a.jsonl",
        [
            {
                "model": "24117RK2CC",
                "display.physical.width_px": 1440,
                "soc.chipset": "Snapdragon 8 Gen 3",
            }
        ],
    )
    second = _write_local(
        tmp_path / "b.jsonl",
        [
            {
                "model": "24117RK2CC",
                "display.physical.width_px": 1220,
                "soc.chipset": "Snapdragon 8 Gen 3",
            }
        ],
    )
    out = tmp_path / "evidence" / "20261125.jsonl"
    queue = tmp_path / "evidence" / "conflicts-20261125.jsonl"
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "",
            "--local-source",
            str(first),
            "--local-source",
            str(second),
            "--out",
            str(out),
            "--queue",
            str(queue),
            "--limit",
            "1",
        ]
    )
    assert code == 0
    rows = _read_rows(out)
    conflicts = [row for row in rows if row["status"] == "conflict"]
    assert len(conflicts) == 1
    assert conflicts[0]["field"] == "display.physical.width_px"
    assert conflicts[0]["value"] is None
    assert {item["value"] for item in conflicts[0]["candidates"]} == {1440, 1220}
    queued = _read_rows(queue)
    assert len(queued) == 1
    assert queued[0]["resolution"] == "pending"
    assert queued[0]["field"] == "display.physical.width_px"


def test_unknown_source_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "no_such_source",
            "--out",
            str(tmp_path / "o.jsonl"),
        ]
    )
    assert code == 2
    assert "未知源" in capsys.readouterr().err


def test_recon_only_source_refused_for_collection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = collector.main(
        [
            "--models",
            str(SAMPLE_ANDROID),
            "--sources",
            "gsmarena",
            "--out",
            str(tmp_path / "o.jsonl"),
        ]
    )
    assert code == 2
    assert "侦察" in capsys.readouterr().err


def test_rerun_is_append_only_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "20261125.jsonl"
    out.write_text('{"schema": "keep-me"}\n', encoding="utf-8")
    monkeypatch.setattr(collector, "default_transport", FakeTransport())
    args = [
        "--models",
        str(SAMPLE_ANDROID),
        "--sources",
        "phonedb",
        "--out",
        str(out),
        "--cache-dir",
        str(tmp_path / "cache"),
        "--limit",
        "1",
    ]
    assert collector.main(args) == 0
    written_rows = _read_rows(out)
    assert written_rows[0] == {"schema": "keep-me"}  # 既有行一个字节都没改
    assert collector.main(args) == 0
    assert _read_rows(out) == written_rows  # 同日重跑不新增重复行


def test_ios_models_are_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ios = tmp_path / "ios.jsonl"
    ios.write_text(
        json.dumps(
            {
                "id": "ios:apple:iphone-15-pro",
                "platform": "ios",
                "identity": {"model": "iPhone 15 Pro"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    code = collector.main(
        [
            "--models",
            str(ios),
            "--sources",
            "phonedb",
            "--out",
            str(tmp_path / "o.jsonl"),
            "--dry-run",
        ]
    )
    assert code == 2
    assert "没有从" in capsys.readouterr().err


def test_phonedb_parse_page_marks_missing_fields() -> None:
    observations = collector.PhoneDbSource().parse_page("no specs here")
    assert observations["display.physical.width_px"].status == "missing"
    assert observations["soc.chipset"].detail == "no_cpu_field"


def test_models_from_library_extracts_model_codes(tmp_path: Path) -> None:
    library = tmp_path / "DeviceDataDecode.json"
    library.write_text(
        json.dumps(
            {
                "modes": {
                    "browser": {
                        "android": [
                            {
                                "userAgent": "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) AppleWebKit/537.36"
                            },
                            {
                                "userAgent": "Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; HMSCore 6.15) AppleWebKit/537.36"
                            },
                            {
                                "userAgent": "Mozilla/5.0 (Linux; Android 14; zh-cn; 23127PN0CC Build/UKQ1) AppleWebKit/537.36"
                            },
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    models = collector.models_from_library(library)
    assert models == ["23127PN0CC", "24117RK2CC", "V2148A"]


def test_conflict_key_treats_vendor_prefix_as_same_value() -> None:
    assert collector.canonical_compare_key(
        "soc.gpu", "Qualcomm Adreno 750"
    ) == collector.canonical_compare_key("soc.gpu", "Adreno 750")
    assert collector.canonical_compare_key(
        "display.physical.width_px", 1440
    ) == collector.canonical_compare_key("display.physical.width_px", 1440.0)
    assert collector.canonical_compare_key(
        "soc.chipset", "Snapdragon 8 Gen 3"
    ) != collector.canonical_compare_key("soc.chipset", "Snapdragon 8 Gen 2")
