"""scripts/collect_fingerprint.py 与 js/probe/probe.html 的契约测试（计划书 §6.2 / S4）。

覆盖 7 条口径：

1. 探针页自包含：无 http(s) 外链、无 src/href、无 fetch/XHR/WebSocket/@import —— 打开
   页面不产生任何网络请求；
2. 探针 JSON → 逐字段证据行：缺字段落 status=missing 的 null 行，不填默认值；
3. 证据行必含 channel/target/source/ref/sha256/fetched_at/evidence_level；
4. 差异报告逐字段给判定（一致/不一致/规范缺值/实测缺值/不可比），且每行带 model id；
5. 本机通道缺浏览器 → exit 2、不写盘（不伪造数据）；--dry-run 不启动浏览器；
6. 真机通道读 adb getprop 并落盘；adb 失败 → exit 2、不写盘；
7. 参数校验：未知通道 / 缺 --serial → exit 2。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from scripts import collect_fingerprint as cf

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ANDROID = ROOT / "specs" / "models" / "sample.android.jsonl"

PROBE_PAYLOAD: dict[str, Any] = {
    "probeVersion": "kunkun-probe/1",
    "userAgent": "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv)",
    "platform": "Linux armv8l",
    "languages": ["zh-CN", "en-US"],
    "language": "zh-CN",
    "maxTouchPoints": 5,
    "hardwareConcurrency": 8,
    "deviceMemory": 8,
    "webdriver": False,
    "screen": {
        "width": 407,
        "height": 904,
        "availWidth": 407,
        "availHeight": 904,
        "colorDepth": 24,
        "pixelDepth": 24,
    },
    "viewport": {"devicePixelRatio": 3, "innerWidth": 407, "innerHeight": 904},
    "webgl": {
        "supported": True,
        "VENDOR": "WebKit",
        "RENDERER": "WebKit WebGL",
        "UNMASKED_VENDOR_WEBGL": "Qualcomm",
        "UNMASKED_RENDERER_WEBGL": "Adreno (TM) 750",
        "MAX_TEXTURE_SIZE": 16384,
        "VERSION": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
    },
    "timezone": "Asia/Shanghai",
    "timezoneOffsetMinutes": -480,
    "userAgentData": {"brands": [], "mobile": True, "platform": "Android"},
    "userAgentDataHighEntropy": {"model": "24117RK2CC", "platformVersion": "16.0.0"},
}


def _read_rows(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_probe_page_is_offline_and_self_contained() -> None:
    html = (ROOT / "js" / "probe" / "probe.html").read_text(encoding="utf-8")
    stripped = re.sub(r"<!--.*?-->", " ", html, flags=re.DOTALL)
    assert "http://" not in stripped
    assert "https://" not in stripped
    assert not re.search(r"\bsrc\s*=", stripped)
    assert not re.search(r"\bhref\s*=", stripped)
    for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "@import", "url(http"):
        assert forbidden not in stripped, forbidden
    # 探针必须真的产出可读结果
    assert "__KUNKUN_PROBE__" in html
    assert "__kunkunProbe" in html
    assert "MAX_TEXTURE_SIZE" in html
    assert "devicePixelRatio" in html


def test_flatten_probe_maps_fields_and_keeps_nulls() -> None:
    flat = cf.flatten_probe(PROBE_PAYLOAD)
    assert flat["probe.userAgent"].startswith("Mozilla/5.0")
    assert flat["probe.devicePixelRatio"] == 3
    assert flat["probe.screen.width"] == 407
    assert flat["probe.webgl.renderer"] == "Adreno (TM) 750"
    assert flat["probe.webgl.maxTextureSize"] == 16384
    assert flat["probe.userAgentData.model"] == "24117RK2CC"
    assert flat["probe.languages"] == "zh-CN,en-US"
    for field in cf.PROBE_FIELDS:
        assert field in flat, field
    empty = cf.flatten_probe({})
    assert empty["probe.userAgent"] is None


def test_build_rows_carries_required_fields_and_marks_missing() -> None:
    flat = cf.flatten_probe(PROBE_PAYLOAD)
    rows = cf.build_rows(
        flat,
        channel="local:chromium",
        target="model:android:xiaomi:24117rk2cc",
        source="probe_page",
        ref="file:///probe.html",
        sha256="a" * 64,
        fetched_at="2026-11-25T16:00:00+08:00",
        payload=PROBE_PAYLOAD,
    )
    required = {
        "schema",
        "id",
        "channel",
        "target",
        "source",
        "ref",
        "sha256",
        "fetched_at",
        "license",
        "evidence_level",
        "field",
        "value",
        "status",
    }
    for row in rows:
        assert required <= set(row), row
        assert row["evidence_level"] == "measured"
        assert row["channel"] == "local:chromium"
    summary = rows[0]
    assert summary["field"] == cf.SUMMARY_FIELD
    assert summary["summary"]["userAgent"].startswith("Mozilla/5.0")
    missing = [row for row in rows if row["status"] == "missing"]
    assert missing == []
    sparse = cf.build_rows(
        cf.flatten_probe({"probeVersion": "kunkun-probe/1", "userAgent": "x"}),
        channel="local:firefox",
        target="profile:desktop_1080p",
        source="probe_page",
        ref="file:///probe.html",
        sha256="b" * 64,
        fetched_at="2026-11-25T16:00:00+08:00",
    )
    missing_fields = {row["field"] for row in sparse if row["status"] == "missing"}
    assert "probe.deviceMemory" in missing_fields
    assert "probe.webgl.renderer" in missing_fields


def _sample_model() -> dict[str, Any]:
    first = json.loads(SAMPLE_ANDROID.read_text(encoding="utf-8").splitlines()[0])
    return first


def test_diff_local_reports_match_and_mismatch() -> None:
    flat = cf.flatten_probe(PROBE_PAYLOAD)
    model = _sample_model()
    rows = cf.diff_local(model, flat, label="model:android:xiaomi:24117rk2cc")
    by_field = {row.field: row for row in rows}
    assert by_field["display.css.pixel_ratio"].verdict == "consistent"
    assert by_field["display.css.width"].verdict == "consistent"
    assert by_field["display.physical.width_px"].verdict == "consistent"
    assert by_field["webgl.max_texture_size"].verdict == "consistent"
    assert (
        by_field["soc.gpu"].verdict == "consistent"
    )  # 规范 Adreno (TM) 750 与本机不同则归预期差异
    # 故意把实测 DPR 改错 → 本机通道的可判字段 → real_mismatch
    wrong = dict(flat)
    wrong["probe.devicePixelRatio"] = 2
    mismatched = {row.field: row for row in cf.diff_local(model, wrong, label="x")}
    assert mismatched["display.css.pixel_ratio"].verdict == "real_mismatch"
    # 本机通道下 GPU/SoC 不一致是预期的（Mac 的 ANGLE/Metal vs 手机 Adreno），不计失败
    local_gpu = json.loads(json.dumps(PROBE_PAYLOAD))
    local_gpu["webgl"]["UNMASKED_RENDERER_WEBGL"] = (
        "ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)"
    )
    local_flat = cf.flatten_probe(local_gpu)
    local_rows = {row.field: row for row in cf.diff_local(model, local_flat, label="x")}
    assert local_rows["soc.gpu"].verdict == "expected_mismatch"
    assert local_rows["webgl.renderer"].verdict == "expected_mismatch"
    assert local_rows["webgl.vendor"].verdict == "consistent"  # vendor 仍是 Qualcomm
    assert local_rows["display.css.pixel_ratio"].verdict == "consistent"
    # 规范缺值 → missing_expected（既不是忽略也不是失败）
    assert cf.diff_local(None, flat, label="x")[0].verdict == "missing_expected"


def test_diff_report_mentions_model_id_and_counts() -> None:
    local_gpu = json.loads(json.dumps(PROBE_PAYLOAD))
    local_gpu["webgl"]["UNMASKED_RENDERER_WEBGL"] = (
        "ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)"
    )
    flat = cf.flatten_probe(local_gpu)
    rows = cf.diff_local(_sample_model(), flat, label="model:android:xiaomi:24117rk2cc")
    report = cf.render_diff_report(
        rows,
        channel="local:chromium",
        target="model:android:xiaomi:24117rk2cc",
        probe_sha="c" * 64,
        payload=PROBE_PAYLOAD,
        command="uv run python scripts/collect_fingerprint.py --engine chromium",
        generated_at="2026-11-25T16:00:00+08:00",
    )
    assert "model:android:xiaomi:24117rk2cc" in report
    assert "判定汇总" in report
    assert "| 目标 | 字段 | 规范期望 | 实测 | 判定 | 说明 |" in report
    assert "Adreno" in report
    # 本机通道：说明哪些字段不参与判定，并给出退出码语义
    assert "通道类型：本机内核" in report
    assert "不参与判定字段" in report and "webgl.renderer" in report
    assert "退出码：real_mismatch=" in report
    # GPU 三项落在「预期差异」，不进回归用例
    expected_section = report.split("## 预期差异（不计失败）", 1)[1].split(
        "## 不一致明细", 1
    )[0]
    assert "webgl.renderer" in expected_section
    assert "soc.gpu" in expected_section
    regression_section = report.split("## 不一致明细（可直接当回归用例）", 1)[1]
    assert "webgl.renderer" not in regression_section
    assert "没有真缺陷" in regression_section


def test_local_channel_writes_evidence_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_collect_local(**_: Any) -> dict[str, Any]:
        return dict(PROBE_PAYLOAD)

    monkeypatch.setattr(cf, "collect_local", fake_collect_local)
    out = tmp_path / "probe.jsonl"
    report = tmp_path / "diff.md"
    code = cf.main(
        [
            "--engine",
            "chromium",
            "--models",
            str(SAMPLE_ANDROID),
            "--model-id",
            "android:xiaomi:24117rk2cc",
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    rows = _read_rows(out)
    assert rows and rows[0]["field"] == cf.SUMMARY_FIELD
    fields = {row["field"]: row for row in rows}
    assert fields["probe.webgl.renderer"]["value"] == "Adreno (TM) 750"
    assert fields["probe.devicePixelRatio"]["value"] == 3
    assert "model:android:xiaomi:24117rk2cc" in report.read_text(encoding="utf-8")


def test_missing_browser_exits_2_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cf, "kernel_flags", lambda: (False, False))
    out = tmp_path / "probe.jsonl"
    code = cf.main(
        ["--engine", "chromium", "--out", str(out), "--report", str(tmp_path / "d.md")]
    )
    assert code == 2
    assert "浏览器不可用" in capsys.readouterr().err
    assert not out.exists()


def test_dry_run_does_not_launch_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def bomb(**_: Any) -> dict[str, Any]:
        raise AssertionError("dry-run 不允许启动浏览器")

    monkeypatch.setattr(cf, "collect_local", bomb)
    out = tmp_path / "probe.jsonl"
    code = cf.main(
        [
            "--engine",
            "chromium",
            "--profile",
            "android_1080p_2_75",
            "--out",
            str(out),
            "--dry-run",
        ]
    )
    assert code == 0
    assert not out.exists()


def test_adb_channel_writes_props(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cf,
        "adb_getprop",
        lambda serial, keys, **kwargs: {
            "ro.sf.lcd_density": "480",
            "ro.soc.model": "SM8650",
            "ro.board.platform": "pineapple",
            "ro.product.model": "24117RK2CC",
            "ro.product.manufacturer": "Xiaomi",
        },
    )
    monkeypatch.setattr(cf.shutil, "which", lambda name: "/opt/homebrew/bin/adb")
    out = tmp_path / "probe.jsonl"
    report = tmp_path / "diff.md"
    code = cf.main(
        [
            "--engine",
            "android-device",
            "--serial",
            "SERIAL123",
            "--models",
            str(SAMPLE_ANDROID),
            "--model-id",
            "android:xiaomi:24117rk2cc",
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    fields = {row["field"]: row for row in _read_rows(out)}
    assert fields["android.prop.ro.sf.lcd_density"]["value"] == "480"
    assert fields["android.prop.ro.board.platform"]["value"] == "pineapple"
    text = report.read_text(encoding="utf-8")
    assert "serial:SERIAL123" in text
    assert "display.physical.density_dpi" in text


def test_adb_failure_exits_2_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(serial: str, keys: Any, **kwargs: Any) -> dict[str, str]:
        raise RuntimeError("device offline")

    monkeypatch.setattr(cf, "adb_getprop", boom)
    monkeypatch.setattr(cf.shutil, "which", lambda name: "/opt/homebrew/bin/adb")
    out = tmp_path / "probe.jsonl"
    code = cf.main(
        [
            "--engine",
            "android-device",
            "--serial",
            "S",
            "--out",
            str(out),
            "--report",
            str(tmp_path / "d.md"),
        ]
    )
    assert code == 2
    assert "真机采集失败" in capsys.readouterr().err
    assert not out.exists()


def test_parameter_errors_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cf.main(["--engine", "webkit"])
    assert excinfo.value.code == 2
    assert cf.main(["--engine", "android-device"]) == 2
    assert "--serial" in capsys.readouterr().err
    assert cf.main(["--engine", "chromium", "--model-id", "android:no:such"]) == 2


def test_local_gpu_difference_is_expected_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """本机通道 GPU/SoC 与规范不同 → 预期差异，退出码 0。"""

    async def fake_collect_local(**_: Any) -> dict[str, Any]:
        return dict(PROBE_PAYLOAD)

    monkeypatch.setattr(cf, "collect_local", fake_collect_local)
    out = tmp_path / "probe.jsonl"
    report = tmp_path / "diff.md"
    code = cf.main(
        [
            "--engine",
            "chromium",
            "--models",
            str(SAMPLE_ANDROID),
            "--model-id",
            "android:xiaomi:24117rk2cc",
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "预期差异（不计失败）" in text
    assert "real_mismatch=0 → 0" in text


def test_real_mismatch_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """可判字段（DPR）对不上 → real_mismatch，退出码 1，且进回归用例。"""
    broken = json.loads(json.dumps(PROBE_PAYLOAD))
    broken["viewport"]["devicePixelRatio"] = 2

    async def fake_collect_local(**_: Any) -> dict[str, Any]:
        return broken

    monkeypatch.setattr(cf, "collect_local", fake_collect_local)
    out = tmp_path / "probe.jsonl"
    report = tmp_path / "diff.md"
    code = cf.main(
        [
            "--engine",
            "chromium",
            "--models",
            str(SAMPLE_ANDROID),
            "--model-id",
            "android:xiaomi:24117rk2cc",
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert code == 1
    text = report.read_text(encoding="utf-8")
    regression = text.split("## 不一致明细（可直接当回归用例）", 1)[1]
    assert "display.css.pixel_ratio" in regression
    assert "退出码：real_mismatch=" in text and "→ 1" in text


def test_device_channel_mismatch_is_real_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真机通道所有字段都可判：密度对不上算真缺陷。"""
    monkeypatch.setattr(
        cf,
        "adb_getprop",
        lambda serial, keys, **kwargs: {
            "ro.sf.lcd_density": "440",
            "ro.product.model": "24117RK2CC",
        },
    )
    monkeypatch.setattr(cf.shutil, "which", lambda name: "/opt/homebrew/bin/adb")
    out = tmp_path / "probe.jsonl"
    report = tmp_path / "diff.md"
    code = cf.main(
        [
            "--engine",
            "android-device",
            "--serial",
            "SERIAL123",
            "--models",
            str(SAMPLE_ANDROID),
            "--model-id",
            "android:xiaomi:24117rk2cc",
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert code == 1
    text = report.read_text(encoding="utf-8")
    assert "通道类型：真机 ADB getprop" in text
    assert "不参与判定字段：无" in text
    assert "display.physical.density_dpi" in text.split("## 不一致明细", 1)[1]
