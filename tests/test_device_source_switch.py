"""KUNKUN_DEVICE_SOURCE=specs|compiled|legacy 三档开关、过滤与回滚路径。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs import device_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SPECS_ROOT = PROJECT_ROOT / "specs"


def _row(
    *,
    width: int | None = 1080,
    height: int | None = 2400,
    renderer: str | None = "Adreno (TM) 650",
) -> dict:
    return {
        "userAgent": (
            "Mozilla/5.0 (Linux; Android 14; Pixel Build/UP1A) "
            "MicroMessenger/8.0.70 NetType/WIFI"
        ),
        "version": "14",
        "width": width,
        "height": height,
        "renderer": renderer,
    }


def _payload(marker: str, android: list[dict] | None = None) -> dict:
    return {
        "schemaVersion": 2,
        "marker": marker,
        "modes": {
            "wechat": {
                "android": [_row()] if android is None else android,
                "iphone": [],
            },
            "browser": {"android": [], "iphone": []},
            "qq": {"android": [], "iphone": []},
            "soul": {"android": [], "iphone": []},
        },
    }


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_legacy_source_keeps_runtime_then_bundled_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "legacy")
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()

    bundled = resource / "js" / device_config.DEVICE_CONFIG_DATA_FILE
    _write(bundled, _payload("legacy-bundle"))
    assert device_config.resolve_device_config_file(runtime, resource) == bundled
    assert device_config.load_device_config(bundled)["marker"] == "legacy-bundle"

    runtime_file = runtime / device_config.DEVICE_CONFIG_DATA_FILE
    _write(runtime_file, _payload("legacy-runtime"))
    assert device_config.resolve_device_config_file(runtime, resource) == runtime_file


def test_default_source_is_legacy_and_keeps_legacy_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_DEVICE_SOURCE", raising=False)
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    bundled = resource / "js" / device_config.DEVICE_CONFIG_DATA_FILE
    _write(bundled, _payload("default-legacy"))
    _write(
        runtime / device_config.COMPILED_DEVICE_CONFIG,
        _payload("compiled-should-not-win"),
    )

    assert device_config.get_device_source() == "legacy"
    assert device_config.resolve_device_config_file(runtime, resource) == bundled
    pool, stats = device_config.load_device_pool_with_stats("wechat", bundled)
    assert pool["android"]
    assert stats["removed"] == 0


def test_invalid_source_falls_back_to_legacy_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "not-a-source")
    messages: list[tuple] = []
    monkeypatch.setattr(
        device_config.logger,
        "warning",
        lambda *args, **kwargs: messages.append(args),
    )
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    bundled = resource / "js" / device_config.DEVICE_CONFIG_DATA_FILE
    _write(bundled, _payload("fallback-legacy"))

    assert device_config.get_device_source() == "legacy"
    assert messages
    assert "not-a-source" in str(messages[0])
    assert "legacy" in str(messages[0])
    assert device_config.resolve_device_config_file(runtime, resource) == bundled


def test_unset_source_runtime_file_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_DEVICE_SOURCE", raising=False)
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    runtime_file = runtime / device_config.DEVICE_CONFIG_DATA_FILE
    _write(runtime_file, _payload("unset-runtime"))

    path, effective = device_config.resolve_device_config_with_source(runtime, resource)
    assert path == runtime_file
    assert effective == "legacy"


def test_legacy_source_runtime_file_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "legacy")
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    runtime_file = runtime / device_config.DEVICE_CONFIG_DATA_FILE
    _write(runtime_file, _payload("legacy-runtime"))
    _write(
        runtime / device_config.COMPILED_DEVICE_CONFIG,
        _payload("compiled-should-not-win"),
    )

    path, effective = device_config.resolve_device_config_with_source(runtime, resource)
    assert path == runtime_file
    assert effective == "legacy"


def test_compiled_overrides_runtime_file_even_in_repo_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "compiled")
    runtime_file = PROJECT_ROOT / device_config.DEVICE_CONFIG_DATA_FILE
    compiled = PROJECT_ROOT / device_config.COMPILED_DEVICE_CONFIG
    if not runtime_file.is_file() or not compiled.is_file():
        pytest.skip("需要仓库根 DeviceDataDecode.json 与 generated/v2")
    infos: list[tuple] = []
    monkeypatch.setattr(
        device_config.logger,
        "info",
        lambda *args, **kwargs: infos.append(args),
    )

    path, effective = device_config.resolve_device_config_with_source(
        PROJECT_ROOT, PROJECT_ROOT
    )
    assert path == compiled
    assert (
        device_config.resolve_device_config_file(PROJECT_ROOT, PROJECT_ROOT) == compiled
    )
    assert path.parent.name == "generated"
    assert effective == "compiled"
    assert any("source_effective=compiled" in str(item) for item in infos)


def test_specs_overrides_runtime_file_even_in_repo_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "specs")
    monkeypatch.setenv("KUNKUN_SPECS_ROOT", str(SPECS_ROOT))
    runtime_file = PROJECT_ROOT / device_config.DEVICE_CONFIG_DATA_FILE
    if not runtime_file.is_file():
        pytest.skip("需要仓库根 DeviceDataDecode.json")
    infos: list[tuple] = []
    monkeypatch.setattr(
        device_config.logger,
        "info",
        lambda *args, **kwargs: infos.append(args),
    )

    path, effective = device_config.resolve_device_config_with_source(
        PROJECT_ROOT, PROJECT_ROOT
    )
    assert path == SPECS_ROOT
    assert (
        device_config.resolve_device_config_file(PROJECT_ROOT, PROJECT_ROOT)
        == SPECS_ROOT
    )
    assert effective == "specs"
    assert any("source_effective=specs" in str(item) for item in infos)


def test_compiled_without_generated_warns_and_falls_back_to_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "compiled")
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    empty_root = tmp_path / "empty-root"
    runtime.mkdir()
    resource.mkdir()
    empty_root.mkdir()
    monkeypatch.setattr(device_config, "PROJECT_ROOT", empty_root)
    runtime_file = runtime / device_config.DEVICE_CONFIG_DATA_FILE
    _write(runtime_file, _payload("fallback-runtime"))
    warnings: list[tuple] = []
    monkeypatch.setattr(
        device_config.logger,
        "warning",
        lambda *args, **kwargs: warnings.append(args),
    )

    path, effective = device_config.resolve_device_config_with_source(runtime, resource)
    assert path == runtime_file
    assert effective == "legacy"
    assert warnings
    assert "compiled" in str(warnings[0])
    assert "回退 legacy" in str(warnings[0])


def test_compiled_source_filters_incomplete_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "compiled")
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    compiled = runtime / device_config.COMPILED_DEVICE_CONFIG
    absent_width = _row()
    absent_width.pop("width")
    rows = [
        _row(),
        _row(width=None),
        _row(renderer=None),
        absent_width,
    ]
    _write(compiled, _payload("compiled", rows))

    resolved = device_config.resolve_device_config_file(runtime, resource)
    assert resolved == compiled
    pool, stats = device_config.load_device_pool_with_stats("wechat", resolved)
    assert stats["source"] == "compiled"
    assert stats["source_effective"] == "compiled"
    assert stats["candidates"] == 4
    assert stats["kept"] == 1
    assert stats["removed"] == 3
    assert stats["removed_by_field"]["width"] == 2
    assert stats["removed_by_field"]["renderer"] == 1
    assert len(pool["android"]) == 1
    assert int(pool["android"][0]["width"]) == 1080
    assert int(pool["android"][0]["height"]) == 2400
    assert pool["android"][0]["renderer"] == "Adreno (TM) 650"

    devices, _android_count = device_config.select_devices_for_mode(
        "wechat", 1, 1.0, resolved
    )
    assert devices and devices[0]["width"] is not None


def test_compiled_empty_pool_does_not_raise_int_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "compiled")
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()
    compiled = runtime / device_config.COMPILED_DEVICE_CONFIG
    _write(
        compiled,
        _payload(
            "compiled-empty",
            [_row(width=None, renderer=None), _row(height=None)],
        ),
    )
    resolved = device_config.resolve_device_config_file(runtime, resource)

    pool, stats = device_config.load_device_pool_with_stats("wechat", resolved)
    assert pool == {"android": [], "iphone": []}
    assert stats["removed"] == 2
    devices, _android_count = device_config.select_devices_for_mode(
        "wechat", 2, 1.0, resolved
    )
    assert devices == []


def test_specs_source_compiles_and_filters_null_fingerprints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "specs")
    monkeypatch.setenv("KUNKUN_SPECS_ROOT", str(SPECS_ROOT))
    runtime = tmp_path / "runtime"
    resource = tmp_path / "bundle"
    runtime.mkdir()

    resolved = device_config.resolve_device_config_file(runtime, resource)
    assert resolved == SPECS_ROOT

    config = device_config.load_device_config(resolved)
    assert config["schemaVersion"] == 2
    assert config["modes"]["wechat"]["android"]

    pool, stats = device_config.load_device_pool_with_stats("wechat", resolved)
    assert stats["source"] == "specs"
    assert stats["removed"] > 0
    assert stats["kept"] == 0
    assert pool == {"android": [], "iphone": []}


def test_compiled_repo_artifact_is_filtered_not_used_blindly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "compiled")
    compiled = PROJECT_ROOT / device_config.COMPILED_DEVICE_CONFIG
    if not compiled.is_file():
        pytest.skip("generated/device_config.v2.json 尚未产出（t7）")
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    resolved = device_config.resolve_device_config_file(runtime, PROJECT_ROOT)
    assert resolved == compiled
    pool, stats = device_config.load_device_pool_with_stats("wechat", resolved)
    assert stats["source_effective"] == "compiled"
    assert stats["removed"] > 0
    assert pool == {"android": [], "iphone": []}
