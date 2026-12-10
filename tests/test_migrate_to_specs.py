"""S2 迁移产物的验收：行数账目、权重、schema / validate_model、dry-run 零写盘。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "migrate_to_specs.py"
ANDROID_PATH = PROJECT_ROOT / "specs" / "models" / "android.jsonl"
IOS_PATH = PROJECT_ROOT / "specs" / "models" / "ios.jsonl"
PINNED_PATH = PROJECT_ROOT / "specs" / "pinned.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("migrate_to_specs", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    module = _load_module()
    return module, module.build_migration()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_hashes(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): _sha256(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_ledger_matches_s2b_baseline(migration):
    module, result = migration
    stats = result.stats

    assert stats["source_rows"] == 2474
    assert stats["android"]["rows"] == 1977
    assert stats["android"]["build_rows"] == 1742
    assert stats["android"]["no_build_identified_rows"] == 191
    assert stats["android"]["harmony_literal_rows"] == 116
    assert stats["android"]["hms_only_rows"] == 6
    assert stats["android"]["hybrid_rows"] == 2
    assert stats["android"]["android_form_harmony_rows"] == 124
    assert stats["android"]["plain_nobuild_rows"] == 69
    assert stats["android"]["pure_openharmony_rows"] == 27
    assert stats["android"]["desktop_rows"] == 12
    assert stats["android"]["unidentified_rows"] == 3
    assert stats["android"]["models"] == 670
    assert stats["android"]["variants"] == 850
    assert stats["android"]["multi"] == 150
    assert stats["harmonyos"] == {"rows": 27, "models": 1, "variants": 1}
    assert stats["ios"]["rows"] == 497
    assert stats["ios"]["model_rows"] == 173
    assert stats["ios"]["modelless_rows"] == 324
    assert stats["ios"]["generic_rows"] == 58
    assert stats["ios"]["covered_rows"] == 264
    assert stats["ios"]["dirty_rows"] == 2
    assert stats["ios"]["models"] == 21
    assert stats["ios"]["variants"] == 118
    assert stats["ios"]["multi"] == 16
    assert stats["records"] == 692

    # 90 = 75(t2 no_build) + 3(K) + 12(desktop)
    assert (
        stats["android"]["plain_nobuild_rows"]
        + stats["android"]["hms_only_rows"]
        + stats["android"]["unidentified_rows"]
        + stats["android"]["desktop_rows"]
        == 90
    )
    # 151 = 116 literal + 6 HMS + 2 hybrid + 27 pure OpenHarmony
    assert (
        stats["android"]["harmony_literal_rows"]
        + stats["android"]["hms_only_rows"]
        + stats["android"]["hybrid_rows"]
        + stats["android"]["pure_openharmony_rows"]
        == 151
    )
    # 124 android 形态 = 116 + 6 + 2；其中 122 有型号、2 混排无型号
    assert (
        stats["android"]["harmony_literal_rows"]
        + stats["android"]["hms_only_rows"]
        + stats["android"]["hybrid_rows"]
        == 124
    )
    assert stats["android"]["models"] + stats["harmonyos"]["models"] == 671
    assert stats["ios"]["models"] == 21
    assert stats["modeled_rows"] == 2455
    assert stats["desktop_rows"] == 12
    assert stats["dirty_rows"] == 7
    assert stats["reconciliation_total"] == 2474
    assert stats["modeled_rows"] + stats["desktop_rows"] + stats["dirty_rows"] == 2474
    assert sum(module.EXPECTED.values()) > 0


def test_android_models_have_no_desktop_ua(migration):
    _, result = migration
    android_records = [
        record for record in result.android if record["platform"] == "android"
    ]
    harmony_records = [
        record for record in result.android if record["platform"] == "harmonyos"
    ]
    assert all(record["identity"]["model"] for record in android_records)
    assert len(harmony_records) == 1
    assert harmony_records[0]["identity"]["model"] is None
    # 桌面 UA 的行没有型号 token，不能变成 android 机型。
    assert not any(
        record["identity"]["model"].casefold()
        in {"windows", "macintosh", "x11", "linux"}
        for record in android_records
    )


def test_all_records_pass_schema_and_validate_model(migration):
    _, result = migration
    schema = __import__("libs.spec_registry", fromlist=["load_schema"]).load_schema(
        "model"
    )
    spec_registry = __import__("libs.spec_registry", fromlist=["validate_model"])
    for record in [*result.android, *result.ios]:
        issues = spec_registry.validate_against_schema(record, schema)
        issues += spec_registry.validate_model(record)
        errors = [issue for issue in issues if issue.level == "error"]
        assert errors == [], (record["id"], errors)


def test_variant_weights_sum_to_one(migration):
    _, result = migration
    for record in [*result.android, *result.ios]:
        total = sum(float(item["weight"]) for item in record["os"]["variants"])
        assert abs(total - 1.0) <= 1e-9, (record["id"], total)
    assert (
        sum(1 for record in result.android if len(record["os"]["variants"]) > 1) == 150
    )
    assert sum(1 for record in result.ios if len(record["os"]["variants"]) > 1) == 16
    for record in result.android:
        variants = record["os"]["variants"]
        assert len(variants) >= 1
        if len(variants) == 1:
            assert variants[0]["weight"] == 1.0


def test_multi_version_convergence_examples(migration):
    _, result = migration
    by_model = {record["identity"]["model"]: record for record in result.android}

    redmi = by_model["24117RK2CC"]
    versions = [item["version"] for item in redmi["os"]["variants"]]
    assert versions == ["15", "16", "17"]
    assert redmi["os"]["support"] == {"min_version": "15", "max_version": "17"}
    assert all(item["build"]["id"] for item in redmi["os"]["variants"])
    assert "build" not in redmi["identity"]

    pls = by_model["PLS120"]
    assert [item["version"] for item in pls["os"]["variants"]] == ["15", "16"]
    assert (
        abs(sum(float(item["weight"]) for item in pls["os"]["variants"]) - 1.0) <= 1e-9
    )


def test_ios_display_is_public_fixed_spec(migration):
    _, result = migration
    known = [record for record in result.ios if record["identity"]["model"] is not None]
    assert len(known) == 20
    by_name = {record["identity"]["marketname"]: record for record in known}
    assert "iPhone X" in by_name
    assert "iPhone 11 Pro Max" in by_name
    assert "iPhone 7Plus" in by_name
    for record in known:
        display = record["display"]
        physical = display["physical"]
        css = display["css"]
        assert record["evidence"]["level"] == "imported"
        assert display["form_factor"] == "phone"
        assert physical["width_px"] and physical["height_px"]
        assert css["pixel_ratio"]
        assert abs(css["width"] * css["pixel_ratio"] - physical["width_px"]) <= 1
        assert abs(css["height"] * css["pixel_ratio"] - physical["height_px"]) <= 1
        assert record["identity"]["model"].startswith("A")
        assert record["identity"]["device"]
        assert record["identity"]["product"]

    assert by_name["iPhone X"]["display"]["physical"]["width_px"] == 1125
    assert by_name["iPhone 11 Pro Max"]["display"]["css"]["pixel_ratio"] == 3.0
    assert by_name["iPhone 7Plus"]["display"]["physical"]["width_px"] == 1242


def test_ios_variants_come_from_device_apple_rows(migration):
    _, result = migration
    by_name = {record["identity"]["marketname"]: record for record in result.ios}
    iphone_x = by_name["iPhone X"]
    assert len(iphone_x["os"]["variants"]) == 17
    assert iphone_x["os"]["support"] == {"min_version": "15.5", "max_version": "26.5"}
    assert all(item["build"]["id"] is None for item in iphone_x["os"]["variants"])
    assert all(item["sdk_int"] is None for item in iphone_x["os"]["variants"])


def test_pinned_records_device_faker_config(migration):
    _, result = migration
    pinned = result.pinned
    config = pinned["sources"]["device_faker_config"]
    assert config["short_commit"] == "c42b6b6"
    assert config["commit"].startswith("c42b6b6")
    assert config["blob"] == "dist/templates.toml"
    assert config["blob_sha1"].startswith("e14c6be0")
    assert config["license"] == "MIT"
    assert pinned["outputs"]["specs/models/android.jsonl"]["sha256"] == _sha256(
        ANDROID_PATH
    )
    assert pinned["outputs"]["specs/models/ios.jsonl"]["sha256"] == _sha256(IOS_PATH)
    assert json.loads(PINNED_PATH.read_text(encoding="utf-8")) == pinned


def test_dry_run_writes_nothing(tmp_path):
    specs_root = tmp_path / "specs"
    before = _tree_hashes(specs_root)
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--specs-root", str(specs_root)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert _tree_hashes(specs_root) == before == {}
    assert not specs_root.exists()


def test_dry_run_does_not_touch_repo_specs():
    targets = [
        PROJECT_ROOT / "specs" / "models",
        PROJECT_ROOT / "specs" / "pinned.json",
        PROJECT_ROOT / "specs" / "reports",
    ]
    before = {str(path): _sha256(path) for path in targets if path.is_file()}
    before.update(_tree_hashes(PROJECT_ROOT / "specs" / "models"))
    completed = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    after = {str(path): _sha256(path) for path in targets if path.is_file()}
    after.update(_tree_hashes(PROJECT_ROOT / "specs" / "models"))
    assert after == before


def test_write_then_check_is_byte_identical(tmp_path):
    specs_root = tmp_path / "specs"
    write = subprocess.run(
        [sys.executable, str(SCRIPT), "--write", "--specs-root", str(specs_root)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert write.returncode == 0, write.stderr
    assert (specs_root / "models" / "android.jsonl").is_file()
    assert (specs_root / "models" / "ios.jsonl").is_file()
    assert (specs_root / "pinned.json").is_file()
    assert (specs_root / "reports" / "s2-migration.md").is_file()

    check = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--specs-root", str(specs_root)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr

    android_path = specs_root / "models" / "android.jsonl"
    lines = android_path.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace('"platform":"android"', '"platform":"ios"', 1)
    android_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    broken = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--specs-root", str(specs_root)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert broken.returncode == 1


def test_generation_is_deterministic(migration):
    module, first = migration
    second = module.build_migration()
    assert module._jsonl(first.android) == module._jsonl(second.android)
    assert module._jsonl(first.ios) == module._jsonl(second.ios)
    assert first.pinned == second.pinned
    assert first.report == second.report
    assert not list((PROJECT_ROOT / "specs" / "models").glob("*.toml"))


def test_no_build_android_models_are_kept_with_null_build(migration):
    _, result = migration
    android_records = [
        record for record in result.android if record["platform"] == "android"
    ]
    no_build_models = [
        record
        for record in android_records
        if all(item["build"]["id"] is None for item in record["os"]["variants"])
    ]
    assert len(no_build_models) == 26
    sp100 = next(
        record for record in android_records if record["identity"]["model"] == "SP100"
    )
    assert sp100["id"] == "android:unknown:sp100"
    assert sp100["os"]["variants"][0]["build"]["id"] is None
    assert sp100["os"]["variants"][0]["sdk_int"] == 30
    assert "未观测 AOSP Build" in sp100["os"]["variants"][0]["notes"]
    assert sp100["display"]["physical"]["width_px"] is None


def test_harmonyos_android_shape_stays_android(migration):
    _, result = migration
    by_model = {
        record["identity"]["model"]: record
        for record in result.android
        if record["platform"] == "android"
    }
    v2148a = by_model["V2148A"]
    assert v2148a["platform"] == "android"
    assert "harmonyos" in v2148a["tags"]
    assert "HMSCore/6.15.4.341" in v2148a["tags"]
    assert "GMSCore/0.3.9.250932" in v2148a["tags"]
    assert v2148a["display"]["vendor_overrides"]["status_bar_px"] is not None

    tdt = by_model["TDT-MA01"]
    assert tdt["platform"] == "android"
    assert "harmonyos" in tdt["tags"]
    assert "HMSCore/6.15.6.312" in tdt["tags"]


def test_openharmony_generic_record(migration):
    _, result = migration
    harmony = [record for record in result.android if record["platform"] == "harmonyos"]
    assert len(harmony) == 1
    record = harmony[0]
    assert record["id"] == "harmonyos:unknown:openharmony-generic"
    assert record["identity"]["model"] is None
    assert record["identity"]["family"] == "openharmony-generic"
    assert [item["version"] for item in record["os"]["variants"]] == ["6.1"]
    assert record["display"]["physical"]["width_px"] is None
    assert record["display"]["css"]["pixel_ratio"] is None
    assert record["soc"]["chipset"] is None
    assert "只登记" in record["notes"]


def test_ios_generic_record_and_dirty_exclusion(migration):
    _, result = migration
    generic = [
        record
        for record in result.ios
        if record["identity"].get("family") == "iphone-generic"
    ]
    assert len(generic) == 1
    record = generic[0]
    assert record["id"] == "ios:apple:iphone-generic"
    assert record["identity"]["model"] is None
    assert record["display"]["physical"]["width_px"] is None
    versions = {item["version"] for item in record["os"]["variants"]}
    assert "13.6.1" in versions
    assert "18.0.1" in versions
    assert "4.3" not in versions
    all_ios_versions = {
        item["version"] for model in result.ios for item in model["os"]["variants"]
    }
    assert "4.3" not in all_ios_versions


def test_qq_pixel_and_vendor_observations_backfill(migration):
    _, result = migration
    by_model = {
        record["identity"]["model"]: record
        for record in result.android
        if record["platform"] == "android"
    }
    record = by_model["2106118C"]
    display = record["display"]
    assert display["physical"]["width_px"] == 1080
    assert display["physical"]["density_dpi"] is None
    assert display["css"]["pixel_ratio"] is None
    assert display["vendor_overrides"]["status_bar_px"] == 104
    assert display["vendor_overrides"]["density_scale"] is not None
    assert display["vendor_overrides"]["font_scale"] is not None
    assert "display.vendor_overrides.font_scale" in record["evidence"]["fields"]
    assert "display.physical.width_px" in record["evidence"]["fields"]
    assert record["evidence"]["level"] == "observed"
    observation_source = next(
        source for source in record["sources"] if source["source"] == "ua_observation"
    )
    assert observation_source["ref"] == ("dee311c74495")
    assert observation_source["sha256"] == (
        "dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038"
    )
    assert "Pixel/" in (record["notes"] or "") or "Pixel/" in (
        record["evidence"]["notes"] or ""
    )

    stats = result.stats
    assert stats["android"]["pixel_models"] >= 290
    assert stats["android"]["observed_models"] == 297
    assert stats["android"]["pixel_conflicts"] >= 1


def test_observed_relabel_covers_exactly_297_width_records(migration):
    _, result = migration
    android = [record for record in result.android if record["platform"] == "android"]
    width_records = [
        record
        for record in android
        if record["display"]["physical"]["width_px"] is not None
    ]
    observed = [
        record for record in android if record["evidence"]["level"] == "observed"
    ]

    assert len(width_records) == 305
    assert len(observed) == 297
    assert all(
        record["evidence"]["level"] in {"observed", "imported"}
        for record in width_records
    )
    assert all(
        record["display"]["physical"]["width_px"] is None
        for record in android
        if record["evidence"]["level"] not in {"observed", "imported"}
    )
    for record in observed:
        vendor = record["display"]["vendor_overrides"]
        assert all(
            vendor[key] is not None
            for key in ("status_bar_px", "density_scale", "font_scale")
        )
        fields = set(record["evidence"]["fields"])
        assert {
            "display.physical.width_px",
            "display.vendor_overrides.status_bar_px",
            "display.vendor_overrides.density_scale",
            "display.vendor_overrides.font_scale",
        } <= fields
        assert any(source["source"] == "ua_observation" for source in record["sources"])

    ios_levels = {record["evidence"]["level"] for record in result.ios}
    assert ios_levels == {"imported"}


def test_s2d_evidence_backfill_and_invariant_hits(migration):
    _, result = migration
    stats = result.stats
    assert stats["evidence_models"] == 10
    assert stats["evidence_conflicts"] == []
    assert stats["evidence_fields"]["display.physical.height_px"] == 10
    assert stats["evidence_fields"]["soc.chipset"] == 9
    assert stats["evidence_fields"]["soc.gpu"] == 6
    assert stats["evidence_fields"]["webgl.renderer"] == 6
    assert stats["derived_dpi_models"] == 20
    assert stats["derived_css_models"] == 20
    assert stats["sdk_int_variants"] == 842
    assert stats["invariants"] == {
        "dpr_bucket": 20,
        "soc_gpu": 6,
        "sdk_registered": 842,
        "build_prefix": 806,
    }
    assert stats["evidence_levels"] == {
        "observed": 297,
        "imported": 178,
        "derived": 196,
    }

    by_id = {record["id"]: record for record in result.android}
    xiaomi = by_id["android:xiaomi:2107119dc"]
    assert xiaomi["evidence"]["level"] == "imported"
    assert xiaomi["display"]["physical"] == {
        "width_px": 1080,
        "height_px": 2400,
        "density_dpi": None,
    }
    assert xiaomi["soc"]["chipset"] == "SM7325"
    assert xiaomi["soc"]["gpu"] == "Adreno 642L"
    assert xiaomi["webgl"]["renderer"] == "Adreno 642L"
    assert any(source["source"] == "phonedb" for source in xiaomi["sources"])
    assert {"soc.chipset", "soc.gpu", "webgl.renderer"} <= set(
        xiaomi["evidence"]["fields"]
    )
