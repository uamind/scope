"""scripts/compile_specs.py 的编译、确定性与 --check 用例（S7 交付）。

覆盖：

1. 一条机型 × N 个 os.variants 展开为 N 行；失败变体只剔行并计数；
2. 同一输入两次编译产物逐字节一致；
3. 空池（browser/qq/soul 等）不中止编译，v2 视图照常产出空数组并写原因；
4. --write / --check 的 exit code 语义：未改动 0，改一个字节 1，缺产物 1；
5. 不产出任何 TOML；report 含可用量、剔除与 js 差异。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from libs import spec_registry
from scripts import compile_specs as compiler

ROOT = Path(__file__).resolve().parents[1]
SPECS_ROOT = ROOT / "specs"
SAMPLE_MODEL = spec_registry.read_jsonl(SPECS_ROOT / "models" / "sample.android.jsonl")[
    0
]
WECHAT_SHELL_DOC = json.loads(
    (SPECS_ROOT / "shells" / "wechat.json").read_text(encoding="utf-8")
)
SHELLS_ALL = spec_registry.load_shells(SPECS_ROOT)
WECHAT_ENTRY = {"ver": "8.0.74.3120", "hex": "0x28004A36"}
WECHAT_VERSION_DOC = {
    "app": "wechat",
    "android": {"pool": [WECHAT_ENTRY], "ratio": {"8.0.74.3120": 1.0}},
}


def _make_specs(tmp_path: Path, *, with_versions: bool = True) -> Path:
    specs = tmp_path / "specs"
    (specs / "models").mkdir(parents=True)
    (specs / "models" / "android.jsonl").write_text(
        json.dumps(SAMPLE_MODEL, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (specs / "shells").mkdir()
    (specs / "shells" / "wechat.json").write_text(
        json.dumps(WECHAT_SHELL_DOC, ensure_ascii=False), encoding="utf-8"
    )
    if with_versions:
        (specs / "versions").mkdir()
        (specs / "versions" / "wechat.json").write_text(
            json.dumps(WECHAT_VERSION_DOC, ensure_ascii=False), encoding="utf-8"
        )
    return specs


def _cli(tmp_path: Path, specs: Path, *args: str) -> int:
    return compiler.main(
        [
            "--specs-root",
            str(specs),
            "--out-dir",
            str(tmp_path / "generated"),
            "--js-path",
            str(tmp_path / "js" / "DeviceDataDecode.json"),
            "--report",
            str(tmp_path / "report.md"),
            "--date",
            "20261125",
            *args,
        ]
    )


def test_compile_expands_each_variant_and_reports_missing_build():
    """样品 3 个 variant：15/16 有 Build 各出一行，17 缺 Build 只剔该行。"""
    result = compiler.compile_specs_data(
        [SAMPLE_MODEL],
        {"wechat": WECHAT_SHELL_DOC},
        {"wechat": WECHAT_VERSION_DOC},
        None,
        specs_root=SPECS_ROOT,
    )
    rows = result.v2["modes"]["wechat"]["android"]
    assert len(rows) == 2
    assert [row["version"] for row in rows] == ["15", "16"]
    assert list(rows[0].keys()) == list(compiler.BASE_KEYS)
    stats = next(item for item in result.stats if item.shell_id == "wechat.android")
    assert stats.rows == 2
    assert stats.models_all_ok == 0  # 17 缺 Build，整机不算可用
    assert stats.models_any_ok == 1
    assert stats.failures["ua.missing_build"] == 1


def test_compile_is_deterministic():
    """同一输入两次编译（含 v3/v2 渲染）逐字节一致。"""
    first = compiler.compile_specs_data(
        [SAMPLE_MODEL],
        {"wechat": WECHAT_SHELL_DOC},
        {"wechat": WECHAT_VERSION_DOC},
        None,
        specs_root=SPECS_ROOT,
    )
    second = compiler.compile_specs_data(
        [SAMPLE_MODEL],
        {"wechat": WECHAT_SHELL_DOC},
        {"wechat": WECHAT_VERSION_DOC},
        None,
        specs_root=SPECS_ROOT,
    )
    assert compiler.render_artifacts(first) == compiler.render_artifacts(second)
    assert first.stats[0].rows == second.stats[0].rows


def test_empty_pools_do_not_fail_compilation():
    """没有任何版本池时仍产出 v2 视图（空数组），并写阻塞原因。"""
    result = compiler.compile_specs_data(
        [SAMPLE_MODEL], SHELLS_ALL, {}, None, specs_root=SPECS_ROOT
    )
    for mode in compiler.MODES:
        for group in compiler.GROUPS:
            assert result.v2["modes"][mode][group] == []
    stats = {item.shell_id: item for item in result.stats}
    assert (
        stats["wechat.android"].blocked_reason == "version_pool_missing:wechat/android"
    )
    assert (
        stats["browser.android"].blocked_reason
        == "version_pool_missing:browser/android"
    )
    v3_bytes, v2_bytes = compiler.render_artifacts(result)
    assert json.loads(v2_bytes)["schemaVersion"] == 2
    assert json.loads(v3_bytes)["schemaVersion"] == 3


def test_validation_errors_exclude_model():
    """validate_model error 的机型整机不进池，并在 stats 计数。"""
    broken = copy.deepcopy(SAMPLE_MODEL)
    broken["os"]["variants"][0]["weight"] = 2.0
    result = compiler.compile_specs_data(
        [broken],
        {"wechat": WECHAT_SHELL_DOC},
        {"wechat": WECHAT_VERSION_DOC},
        None,
        specs_root=SPECS_ROOT,
    )
    assert result.model_excluded == 1
    assert result.model_errors["os.variant_weight_invalid"] == 1
    assert result.v2["modes"]["wechat"]["android"] == []


def test_cli_write_check_and_mutable_byte(tmp_path):
    specs = _make_specs(tmp_path)
    assert _cli(tmp_path, specs, "--write", "--js") == 0
    v2_path = tmp_path / "generated" / "device_config.v2.json"
    v3_path = tmp_path / "generated" / "device_config.v3.json"
    js_path = tmp_path / "js" / "DeviceDataDecode.json"
    assert v2_path.is_file() and v3_path.is_file() and js_path.is_file()
    assert js_path.read_bytes() == v2_path.read_bytes()
    assert (tmp_path / "report.md").is_file()
    assert _cli(tmp_path, specs, "--check", "--js") == 0

    original = v2_path.read_bytes()
    v2_path.write_bytes(original + b" ")
    assert _cli(tmp_path, specs, "--check", "--js") == 1
    v2_path.write_bytes(original)
    assert _cli(tmp_path, specs, "--check", "--js") == 0


def test_check_detects_missing_artifacts(tmp_path):
    specs = _make_specs(tmp_path)
    assert _cli(tmp_path, specs, "--check") == 1


def test_js_export_is_opt_in(tmp_path):
    """默认只写/比 generated 两件；js 覆盖运行库必须显式 --js。"""
    specs = _make_specs(tmp_path)
    assert _cli(tmp_path, specs, "--write") == 0
    js_path = tmp_path / "js" / "DeviceDataDecode.json"
    assert not js_path.exists()
    assert _cli(tmp_path, specs, "--check") == 0
    assert _cli(tmp_path, specs, "--check", "--js") == 1
    assert _cli(tmp_path, specs, "--write", "--js") == 0
    assert js_path.is_file()
    assert _cli(tmp_path, specs, "--check", "--js") == 0


def test_dry_run_writes_nothing(tmp_path):
    specs = _make_specs(tmp_path)
    assert _cli(tmp_path, specs) == 0
    assert not (tmp_path / "generated").exists()
    assert not (tmp_path / "js").exists()
    assert not (tmp_path / "report.md").exists()


def test_report_lists_availability_and_diff(tmp_path):
    specs = _make_specs(tmp_path)
    assert _cli(tmp_path, specs, "--write") == 0
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "## 1. 九壳前后可用量" in report
    assert "wechat.android" in report
    assert "ua.missing_build" in report
    assert "比较基准" in report
    assert "不产出 device_faker TOML" in report
    assert "null 字段" in report
    assert "--js" in report
    assert not list(tmp_path.rglob("*.toml"))


def test_two_write_runs_are_byte_identical(tmp_path):
    specs = _make_specs(tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    for base in (first, second):
        base.mkdir()
        code = compiler.main(
            [
                "--specs-root",
                str(specs),
                "--out-dir",
                str(base / "generated"),
                "--js-path",
                str(base / "js" / "DeviceDataDecode.json"),
                "--report",
                str(base / "report.md"),
                "--date",
                "20261125",
                "--write",
            ]
        )
        assert code == 0
    for name in ("device_config.v3.json", "device_config.v2.json"):
        assert (first / "generated" / name).read_bytes() == (
            second / "generated" / name
        ).read_bytes()


def test_check_detects_spec_change(tmp_path):
    """改一个 specs 字段后 --check 必须失败；还原后恢复 0。"""
    specs = _make_specs(tmp_path)
    models_path = specs / "models" / "android.jsonl"
    original = models_path.read_text(encoding="utf-8")
    assert _cli(tmp_path, specs, "--write") == 0
    assert _cli(tmp_path, specs, "--check") == 0

    record = json.loads(original)
    record["identity"]["model"] = "CHANGED-MODEL"
    models_path.write_text(
        json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    assert _cli(tmp_path, specs, "--check") == 1

    models_path.write_text(original, encoding="utf-8")
    assert _cli(tmp_path, specs, "--check") == 0


def test_safari_ios_needs_no_version_pool_but_browser_and_webview_do():
    """safari.ios 无池也能合成；browser.android / webview.android 缺池仍被拒。"""
    ios_model = spec_registry.read_jsonl(SPECS_ROOT / "models" / "sample.ios.jsonl")[0]
    result = compiler.compile_specs_data(
        [ios_model], SHELLS_ALL, {}, None, specs_root=SPECS_ROOT
    )
    safari_rows = result.v2["modes"]["browser"]["iphone"]
    assert len(safari_rows) == len(ios_model["os"]["variants"])
    assert all("Version/" in row["userAgent"] for row in safari_rows)
    stats = {item.shell_id: item for item in result.stats}
    assert stats["safari.ios"].blocked_reason is None
    assert stats["safari.ios"].models_all_ok == 1
    assert stats["browser.android"].blocked_reason == (
        "version_pool_missing:browser/android"
    )
    assert stats["webview.android"].blocked_reason == (
        "version_pool_missing:webview/android"
    )
    assert stats["browser.android"].rows == 0
    assert stats["webview.android"].rows == 0


def test_availability_diagnostics_explain_626_vs_630():
    """同一模型库的三种口径：严格全变体 / 首变体 / 任一变体；差集可定位。"""
    result = compiler.compile_specs_data(
        [SAMPLE_MODEL],
        {"wechat": WECHAT_SHELL_DOC},
        {"wechat": WECHAT_VERSION_DOC},
        None,
        specs_root=SPECS_ROOT,
    )
    diagnostics = result.availability
    assert diagnostics["android_models"] == 1
    assert diagnostics["strict_all_variants"] == 0  # 17 缺 build
    assert diagnostics["first_variant"] == 1
    assert diagnostics["any_variant"] == 1
    assert diagnostics["first_ok_later_missing"] == [SAMPLE_MODEL["id"]]
