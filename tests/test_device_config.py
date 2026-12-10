import random
from collections import Counter
from pathlib import Path

from libs.device_config import (
    DEVICE_CONFIG_SCHEMA_VERSION,
    build_unified_device_config,
    is_browser_user_agent,
    load_device_pool,
    normalize_device_record,
    resolve_device_config_file,
    select_devices_for_mode,
)
from libs.device_manager import (
    apply_version_ratio,
    extract_mode_version,
    list_versions,
    quantize_ratio,
)

VERSION_SPECS_DIR = Path(__file__).resolve().parents[1] / "specs" / "versions"
DEVICE_DATA_PATH = Path(__file__).resolve().parents[1] / "DeviceDataDecode.json"


def _load_device_config() -> dict:
    import json

    return json.loads(DEVICE_DATA_PATH.read_text(encoding="utf-8"))


ANDROID_WECHAT = {
    "UserAgent": "Mozilla/5.0 (Linux; Android 15; Pixel 8 Build/AP3A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.69(0x2800455E) NetType/4G",
    "Platform": "Linux aarch64",
    "Width": 393,
    "Height": 873,
    "Vendor": "Qualcomm",
    "Renderer": "Adreno (TM) 730",
    "PixelRatio": 3,
    "ColorDepth": 24,
}

IPHONE_WECHAT = {
    "UserAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.70 NetType/WIFI",
    "platform": "iPhone",
    "version": "17.6",
    "width": 390,
    "height": 844,
    "vendor": "Apple Inc.",
    "renderer": "Apple GPU",
    "pixelRatio": 3,
    "colorDepth": 24,
}

QQ_ANDROID_UA = "Mozilla/5.0 (Linux; Android 14; V2314A Build/UP1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0.6478.186 Mobile Safari/537.36 V1_AND_SQ_9.1.35_9000_YYB_D QQ/9.1.35.29015 NetType/WIFI"
QQ_IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 QQ/9.1.35.29015 NetType/4G"


def test_build_unified_device_config_has_three_encrypted_modes(tmp_path):
    config = build_unified_device_config(
        android_devices=[ANDROID_WECHAT],
        iphone_devices=[IPHONE_WECHAT],
        qq_devices=[
            normalize_device_record({"userAgent": QQ_ANDROID_UA}, mode="qq"),
            normalize_device_record({"userAgent": QQ_IPHONE_UA}, mode="qq"),
        ],
    )

    assert config["schemaVersion"] == DEVICE_CONFIG_SCHEMA_VERSION
    assert set(config["modes"]) == {"wechat", "browser", "qq"}
    assert (
        config["modes"]["wechat"]["android"][0]["userAgent"]
        == ANDROID_WECHAT["UserAgent"]
    )
    assert config["modes"]["browser"] == {"android": [], "iphone": []}
    assert "QQ/" in config["modes"]["qq"]["android"][0]["userAgent"]
    assert "originalUserAgent" not in config["modes"]["qq"]["android"][0]
    assert config["modes"]["qq"]["android"][0]["forceChromium"] is False

    import json

    out_file = tmp_path / "DeviceDataDecode.json"
    out_file.write_text(json.dumps(config), encoding="utf-8")
    assert json.loads(out_file.read_text(encoding="utf-8")) == config


def test_load_device_pool_supports_new_config_and_mode_switching(tmp_path):
    import json

    decode_file = tmp_path / "DeviceDataDecode.json"
    decode_file.write_text(
        json.dumps(
            build_unified_device_config(
                android_devices=[ANDROID_WECHAT],
                iphone_devices=[IPHONE_WECHAT],
                qq_devices=[
                    normalize_device_record({"userAgent": QQ_ANDROID_UA}, mode="qq"),
                    normalize_device_record({"userAgent": QQ_IPHONE_UA}, mode="qq"),
                ],
            )
        ),
        encoding="utf-8",
    )

    wechat = load_device_pool("wechat", config_file=decode_file)
    browser = load_device_pool("browser", config_file=decode_file)
    qq = load_device_pool("qq", config_file=decode_file)

    assert "MicroMessenger" in wechat["android"][0]["userAgent"]
    assert browser == {"android": [], "iphone": []}
    assert qq["android"][0]["forceChromium"] is False

    selected, android_num = select_devices_for_mode(
        "qq",
        task_count=2,
        android_count=0.5,
        config_file=decode_file,
    )
    assert len(selected) == 2
    assert android_num == 1
    assert any(device["platform"] == "iPhone" for device in selected)
    assert any("Android" in device["userAgent"] for device in selected)


def test_resolve_device_config_file_prefers_runtime_file_over_bundled_file(tmp_path):
    runtime_dir = tmp_path / "exe-dir"
    resource_dir = tmp_path / "bundle"
    runtime_dir.mkdir()
    (resource_dir / "js").mkdir(parents=True)
    runtime_file = runtime_dir / "DeviceDataDecode.json"
    bundled_file = resource_dir / "js" / "DeviceDataDecode.json"
    runtime_file.write_text("runtime", encoding="utf-8")
    bundled_file.write_text("bundled", encoding="utf-8")

    assert resolve_device_config_file(runtime_dir, resource_dir) == runtime_file


def test_resolve_device_config_file_falls_back_to_bundled_file(tmp_path, monkeypatch):
    monkeypatch.setenv("KUNKUN_DEVICE_SOURCE", "legacy")
    runtime_dir = tmp_path / "exe-dir"
    resource_dir = tmp_path / "bundle"
    runtime_dir.mkdir()
    bundled_file = resource_dir / "js" / "DeviceDataDecode.json"

    assert resolve_device_config_file(runtime_dir, resource_dir) == bundled_file


BAD_WECHAT_VERSION_SIGNATURE = "MicroMessenger/8.0.70(0x18004639)"
REMOVED_WECHAT_VERSION_SIGNATURES = (
    "MicroMessenger/8.0.73(0x18004929)",
    "MicroMessenger/8.0.73(0x1800492a)",
)
LATEST_WECHAT_VERSION_PREFIXES = ("8.0.74", "8.0.73", "8.0.72", "8.0.71")


def _load_version_spec(app: str) -> dict:
    import json

    return json.loads((VERSION_SPECS_DIR / f"{app}.json").read_text(encoding="utf-8"))


def _wechat_spec_tokens(group: str) -> set[str]:
    spec = _load_version_spec("wechat")
    return {f"{entry['ver']}({entry['hex']})" for entry in spec[group]["pool"]}


def _wechat_version(user_agent: str) -> str:
    return user_agent.split("MicroMessenger/", 1)[1].split()[0].split("(", 1)[0]


def _wechat_version_token(user_agent: str) -> str:
    return user_agent.split("MicroMessenger/", 1)[1].split()[0]


def _is_latest_wechat_version(version: str) -> bool:
    return any(version.startswith(prefix) for prefix in LATEST_WECHAT_VERSION_PREFIXES)


def _iter_string_values(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _iter_string_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_string_values(item)
    elif isinstance(value, str):
        yield value


def test_bundled_three_mode_config_excludes_bad_wechat_version_signature():
    config = _load_device_config()

    assert all(
        BAD_WECHAT_VERSION_SIGNATURE not in value
        for value in _iter_string_values(config)
    )


def test_bundled_three_mode_config_excludes_removed_wechat_version_signatures():
    config = _load_device_config()

    all_values = list(_iter_string_values(config))
    for signature in REMOVED_WECHAT_VERSION_SIGNATURES:
        assert all(signature not in value for value in all_values), signature


def test_bundled_browser_mode_excludes_wechat_and_qq_user_agents():
    config = _load_device_config()

    for devices in config["modes"]["browser"].values():
        assert all(is_browser_user_agent(device["userAgent"]) for device in devices)


def test_bundled_wechat_mode_uses_deduplicated_real_versions():
    config = _load_device_config()

    for group, devices in config["modes"]["wechat"].items():
        user_agents = [device["userAgent"] for device in devices]
        version_tokens = [_wechat_version_token(ua) for ua in user_agents]
        versions = [_wechat_version(ua) for ua in user_agents]
        version_counts = Counter(versions)
        latest_count = sum(_is_latest_wechat_version(version) for version in versions)
        spec_tokens = _wechat_spec_tokens(group)
        excluded = {"8.0.75.3120(0x28004A36)"} if group == "android" else set()

        assert user_agents, group
        # 根库确有 8.0.75.3120；它因 hex 冲突被排除，其余 token 必须全部在 spec 中。
        assert excluded <= set(version_tokens), group
        assert not (excluded & spec_tokens), group
        assert set(version_tokens) - excluded <= spec_tokens, group
        assert latest_count > 0, group
        assert len(version_counts) > 1, group
        assert all("MicroMessenger/" in user_agent for user_agent in user_agents), group


def test_bundled_android_wechat_versions_are_baked_to_configured_ratio():
    spec = _load_version_spec("wechat")
    config = _load_device_config()
    actual = list_versions(config, "wechat", "android")
    excluded_count = actual.pop("8.0.75.3120(0x28004A36)")
    total = sum(actual.values())
    counts = quantize_ratio(total, spec["android"]["ratio"])
    tokens = {
        entry["ver"]: f"{entry['ver']}({entry['hex']})"
        for entry in spec["android"]["pool"]
    }
    expected = {tokens[ver]: count for ver, count in counts.items()}

    assert excluded_count == 2
    assert total == 189
    assert sum(actual.values()) == 189
    assert actual == expected


def test_bundled_iphone_wechat_versions_are_baked_to_specs_ratio():
    spec = _load_version_spec("wechat")
    config = _load_device_config()
    total = len(config["modes"]["wechat"]["iphone"])
    counts = quantize_ratio(total, spec["iphone"]["ratio"])
    tokens = {
        entry["ver"]: f"{entry['ver']}({entry['hex']})"
        for entry in spec["iphone"]["pool"]
    }
    expected = {tokens[ver]: count for ver, count in counts.items()}

    assert list_versions(config, "wechat", "iphone") == expected


def test_wechat_spec_pool_entries_are_complete_four_tuples():
    spec = _load_version_spec("wechat")

    for group in ("android", "iphone"):
        for entry in spec[group]["pool"]:
            assert entry["hex"].startswith("0x") and len(entry["hex"]) == 10
            assert "xweb" in entry and "mmwebsdk" in entry
            if group == "android":
                assert entry["xweb"]
                assert entry["mmwebsdk"]

    versions = {
        entry["ver"] for group in ("android", "iphone") for entry in spec[group]["pool"]
    }
    # 无独立 hex 样本的版本不进 pool（root 库的 8.0.75.3120）。
    assert "8.0.75.3120" not in versions

    tokens = {
        f"{entry['ver']}({entry['hex']})"
        for group in ("android", "iphone")
        for entry in spec[group]["pool"]
    }
    assert BAD_WECHAT_VERSION_SIGNATURE.split("MicroMessenger/", 1)[1] not in tokens
    for signature in REMOVED_WECHAT_VERSION_SIGNATURES:
        assert signature.split("MicroMessenger/", 1)[1] not in tokens


def test_version_specs_pass_schema_and_validate_version():
    from libs import spec_registry as sr

    schema = sr.load_schema("version")
    for app in ("wechat", "qq", "soul"):
        document = _load_version_spec(app)
        schema_errors = [
            issue
            for issue in sr.validate_against_schema(document, schema)
            if issue.level == "error"
        ]
        assert schema_errors == [], (app, schema_errors)

        assert document["sources"][0]["sha256"] == (
            "dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038"
        )
        issues = sr.validate_version(document)
        # t15：hex 仅微信专属；QQ/Soul 的 hex=null 不适用、零告警。
        assert issues == [], app


def _version_ua(app: str, group: str) -> str:
    if app == "wechat":
        if group == "android":
            return (
                "Mozilla/5.0 (Linux; Android 14; Pixel Build/UP1A) "
                "MicroMessenger/0.0(0x00000000) NetType/WIFI"
            )
        return (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
            "MicroMessenger/0.0(0x00000000) NetType/WIFI"
        )
    if app == "qq":
        if group == "android":
            return (
                "Mozilla/5.0 (Linux; Android 14; Pixel Build/UP1A) "
                "V1_AND_SQ_0.0_1_YYB_D QQ/0.0 NetType/WIFI"
            )
        return (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) QQ/0.0 NetType/WIFI"
        )
    if group == "android":
        return (
            "Mozilla/5.0 (Linux; Android 14; Pixel Build/UP1A) "
            "SoulApp/0.0/token/000000/arm64"
        )
    return (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "SoulBegin-iOS-0.0-WIFI-SoulEnd"
    )


def test_version_specs_1000_samples_match_quantize_ratio():
    for app in ("wechat", "qq", "soul"):
        spec = _load_version_spec(app)
        for group in ("android", "iphone"):
            ratio = spec[group]["ratio"]
            assert abs(sum(ratio.values()) - 1.0) <= 1e-6, (app, group)
            expected = quantize_ratio(1000, ratio)
            data = {
                "modes": {
                    app: {
                        group: [
                            {"userAgent": _version_ua(app, group)} for _ in range(1000)
                        ]
                    }
                }
            }

            result, applied = apply_version_ratio(data, app, {group: ratio})
            assert applied[group] == expected, (app, group)
            assert sum(expected.values()) == 1000

            actual = Counter(
                extract_mode_version(row["userAgent"], app)
                for row in result["modes"][app][group]
            )
            assert dict(actual) == expected, (app, group)


def test_qq_pool_has_observed_appid_and_sq_build():
    spec = _load_version_spec("qq")
    assert spec["sources"][0]["sha256"] == (
        "dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038"
    )
    for entry in spec["android"]["pool"]:
        assert entry["appid"]
        assert entry["build"]
        assert "build=sq_build" in (entry["notes"] or "")
    for entry in spec["iphone"]["pool"]:
        assert entry["appid"]
        assert entry["build"]
    assert any(
        "appid 观测" in (entry["notes"] or "") for entry in spec["android"]["pool"]
    )


def test_browser_webview_pools_have_ratio_and_1000_samples():
    for app in ("browser", "webview"):
        spec = _load_version_spec(app)
        assert spec["app"] == app
        assert spec["sources"][0]["sha256"] == (
            "dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038"
        )
        ratio = spec["android"]["ratio"]
        assert abs(sum(ratio.values()) - 1.0) <= 1e-6, app
        expected = quantize_ratio(1000, ratio)
        slots = [version for version, count in expected.items() for _ in range(count)]
        random.Random(20261125).shuffle(slots)
        assert dict(Counter(slots)) == expected, app
        assert sum(expected.values()) == 1000
        assert set(expected) <= {entry["ver"] for entry in spec["android"]["pool"]}
        if app == "browser":
            assert all(entry.get("brands") for entry in spec["android"]["pool"])
        else:
            assert all("brands" not in entry for entry in spec["android"]["pool"])
