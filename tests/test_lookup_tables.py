"""四张查表（S3b）的落表契约测试。

覆盖 5 条口径：

1. Registries.missing() 为空——四张表都真的落盘了，不变量不再整体跳过；
2. sdk_map 与官方 API level 对齐（15→35 / 16→36 / 6.0.1→23），未发布的 17 不登记；
3. density_buckets 覆盖常见 DPR（含 2.625 / 2.75 这类真实设备值），dpr_buckets() 非空；
4. soc_gpu 每个条目都有出处（ref + sha256），且部件号与营销名两条键都能查到；
5. build_prefix_family 是根库实测（AOSP 的 A=15/B=16/T=13/U=14 + 华为/荣耀 H*）；
6. 生成器 --check 可复现：磁盘上的表与重新生成结果逐字节一致。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs import spec_registry
from scripts import build_lookup_tables as tables

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"


def _load(name: str) -> dict:
    return json.loads((SPECS / name).read_text(encoding="utf-8"))


def test_registries_missing_is_empty() -> None:
    registries = spec_registry.load_registries(SPECS)
    assert registries.missing() == ()


def test_sdk_map_follows_published_api_levels() -> None:
    document = _load("os/sdk_map.json")
    mapping = document["android"]
    assert mapping["6.0.1"] == 23
    assert mapping["8.0.0"] == 26
    assert mapping["13"] == 33
    assert mapping["15"] == 35
    assert mapping["16"] == 36
    assert "17" not in mapping  # 未发布，不猜
    assert document["_meta"]["sources"][0]["ref"].startswith(
        "https://developer.android.com/"
    )


def test_density_buckets_cover_common_dprs() -> None:
    document = _load("hardware/density_buckets.json")
    buckets = document["buckets"]
    assert buckets["120"] == 0.75
    assert buckets["480"] == 3.0
    assert buckets["420"] == 2.625
    assert buckets["440"] == 2.75
    registries = spec_registry.load_registries(SPECS)
    assert 3.0 in registries.dpr_buckets()
    assert 2.75 in registries.dpr_buckets()


def test_soc_gpu_entries_have_sources_and_aliases() -> None:
    document = _load("hardware/soc_gpu.json")
    chipsets = document["chipsets"]
    assert len(chipsets) >= 20
    for key, entry in chipsets.items():
        assert entry["gpus"], key
        assert entry["sources"], key
        for source in entry["sources"]:
            assert source["ref"].startswith("https://"), key
            assert len(source["sha256"]) == 64, key
    registries = spec_registry.load_registries(SPECS)
    assert "Adreno (TM) 750" in registries.gpus_for("SM8650")
    assert "Adreno (TM) 750" in registries.gpus_for(
        "snapdragon 8 gen 3"
    )  # 大小写不敏感
    assert registries.gpus_for("Maleoon 910") is None  # GPU 不是 chipset，不该命中


def test_build_prefix_family_comes_from_observed_library() -> None:
    document = _load("os/build_prefix_family.json")
    families = document["manufacturers"]
    assert families["Xiaomi"]["15"] == ["A"]
    assert families["Xiaomi"]["16"] == ["B"]
    assert families["Xiaomi"]["13"] == ["T"]
    assert families["HUAWEI"]["12"] == ["H"]
    registries = spec_registry.load_registries(SPECS)
    assert registries.prefixes_for("Xiaomi", "15") == ("A",)
    assert registries.prefixes_for("HONOR", "14") == ("H",)
    assert registries.prefixes_for("NoSuchVendor", "15") is None


def test_generator_check_is_reproducible() -> None:
    assert tables.main(["--check", "--specs-root", str(SPECS)]) == 0


def test_generator_stats_reports_real_library_hits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert tables.main(["--stats", "--specs-root", str(SPECS)]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["models"] > 600
    assert stats["build_prefix_checked"] > 0
    # S2d 已把真实库的 dpr/soc 字段回填；命中必须 >0，证明表已生效。
    assert stats["dpr_checked"] >= 20
    assert stats["soc_checked"] >= 6
