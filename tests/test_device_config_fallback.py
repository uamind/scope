from pathlib import Path

import pytest

from libs import jsonToEn
from libs.device_config import (
    DEVICE_CONFIG_DATA_FILE,
    DEVICE_CONFIG_ENCODE_FILE,
    load_device_config,
    resolve_device_config_file,
)


@pytest.fixture(autouse=True)
def _legacy_device_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """本文件验证 legacy 档的路径优先级；三档开关见 test_device_source_switch.py。"""
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "legacy")


def _device_config(marker: str) -> dict:
    return {
        "schemaVersion": 2,
        "marker": marker,
        "modes": {
            "wechat": {"android": [], "iphone": []},
            "browser": {"android": [], "iphone": []},
            "qq": {"android": [], "iphone": []},
        },
    }


def _write_decode(path: Path, marker: str) -> None:
    import json

    path.write_text(json.dumps(_device_config(marker)), encoding="utf-8")


def _write_encode(path: Path, marker: str) -> None:
    jsonToEn.enCode(str(path), _device_config(marker))


def _make_dirs(tmp_path: Path) -> tuple[Path, Path]:
    runtime_dir = tmp_path / "runtime"
    resource_dir = tmp_path / "bundle"
    runtime_dir.mkdir()
    (resource_dir / "js").mkdir(parents=True)
    return runtime_dir, resource_dir


def test_decode_present_is_preferred_over_encode(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    decode_file = runtime_dir / DEVICE_CONFIG_DATA_FILE
    _write_decode(decode_file, "runtime-decode")
    _write_encode(runtime_dir / DEVICE_CONFIG_ENCODE_FILE, "runtime-encode")
    _write_encode(resource_dir / "js" / DEVICE_CONFIG_ENCODE_FILE, "bundle-encode")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)

    assert resolved == decode_file
    assert load_device_config(resolved)["marker"] == "runtime-decode"


def test_resource_decode_is_used_when_runtime_decode_is_missing(
    tmp_path: Path,
) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    decode_file = resource_dir / "js" / DEVICE_CONFIG_DATA_FILE
    _write_decode(decode_file, "bundle-decode")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)

    assert resolved == decode_file
    assert load_device_config(resolved)["marker"] == "bundle-decode"


def test_missing_decode_falls_back_to_runtime_encode(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    encode_file = runtime_dir / DEVICE_CONFIG_ENCODE_FILE
    _write_encode(encode_file, "runtime-encode")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)

    assert resolved == encode_file
    assert load_device_config(resolved)["marker"] == "runtime-encode"


def test_missing_decode_falls_back_to_resource_encode(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    encode_file = resource_dir / "js" / DEVICE_CONFIG_ENCODE_FILE
    _write_encode(encode_file, "bundle-encode")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)

    assert resolved == encode_file
    assert load_device_config(resolved)["marker"] == "bundle-encode"


def test_corrupt_decode_falls_back_to_encode(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    decode_file = runtime_dir / DEVICE_CONFIG_DATA_FILE
    decode_file.write_text("{not valid json", encoding="utf-8")
    encode_file = runtime_dir / DEVICE_CONFIG_ENCODE_FILE
    _write_encode(encode_file, "recovered-encode")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)

    assert resolved == decode_file
    assert load_device_config(resolved)["marker"] == "recovered-encode"


def test_missing_decode_and_encode_reports_both_paths(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)

    resolved = resolve_device_config_file(runtime_dir, resource_dir)
    assert resolved == resource_dir / "js" / DEVICE_CONFIG_DATA_FILE

    with pytest.raises(FileNotFoundError) as excinfo:
        load_device_config(resolved)

    message = str(excinfo.value)
    assert str(resource_dir / "js" / DEVICE_CONFIG_DATA_FILE) in message
    assert str(resource_dir / "js" / DEVICE_CONFIG_ENCODE_FILE) in message


def test_corrupt_encode_raises_clear_error(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    encode_file = runtime_dir / DEVICE_CONFIG_ENCODE_FILE
    encode_file.write_bytes(b"not-a-fernet-token")

    resolved = resolve_device_config_file(runtime_dir, resource_dir)
    assert resolved == encode_file

    with pytest.raises(ValueError) as excinfo:
        load_device_config(resolved)

    message = str(excinfo.value)
    assert str(encode_file) in message
    assert "无法解密" in message


def test_explicit_decode_file_name_also_falls_back_to_encode(tmp_path: Path) -> None:
    runtime_dir, resource_dir = _make_dirs(tmp_path)
    encode_file = runtime_dir / DEVICE_CONFIG_ENCODE_FILE
    _write_encode(encode_file, "oauth-encode")

    resolved = resolve_device_config_file(
        runtime_dir, resource_dir, DEVICE_CONFIG_DATA_FILE
    )

    assert resolved == encode_file
    assert load_device_config(resolved)["marker"] == "oauth-encode"
