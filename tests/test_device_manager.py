from __future__ import annotations

from pathlib import Path
from typing import cast

from PySide6.QtWidgets import QApplication, QComboBox

import json
from libs.device_manager import (
    DEFAULT_ENCODE_FILE,
    apply_version_ratio,
    apply_version_replacement,
    export_device_config,
    extract_mode_version,
    load_device_config,
    list_versions,
    normalize_wechat_rev_values,
    quantize_ratio,
    replace_mode_version,
)
from main_device_manager import DeviceManagerWindow


def test_replace_wechat_and_qq_versions_preserves_other_ua_parts() -> None:
    wechat_ua = (
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
        "MicroMessenger/8.0.72(0x28004835) NetType/WIFI"
    )
    qq_ua = "Mozilla/5.0 (iPhone) QQ/9.1.60.610 NetType/4G"

    new_wechat = replace_mode_version(wechat_ua, "wechat", "8.0.73(0x28004953)")
    new_qq = replace_mode_version(qq_ua, "qq", "9.1.95.620")

    assert "MicroMessenger/8.0.73(0x28004953)" in new_wechat
    assert "Android 14" in new_wechat
    assert "NetType/WIFI" in new_wechat
    assert "QQ/9.1.95.620" in new_qq
    assert "iPhone" in new_qq
    assert "NetType/4G" in new_qq


def test_apply_version_replacement_updates_selected_versions_only() -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    {
                        "userAgent": "UA MicroMessenger/8.0.71.3080(0x2800473E) NetType/WIFI"
                    },
                    {
                        "userAgent": "UA MicroMessenger/8.0.72.3080(0x28004832) NetType/WIFI"
                    },
                ],
                "iphone": [
                    {"userAgent": "UA MicroMessenger/8.0.71(0x18004730) NetType/4G"},
                    {"userAgent": "UA MicroMessenger/8.0.73(0x1800492d) NetType/4G"},
                ],
            },
            "qq": {
                "android": [{"userAgent": "UA QQ/9.1.60.610 NetType/WIFI"}],
                "iphone": [{"userAgent": "UA QQ/9.1.55.603 NetType/5G"}],
            },
        },
    }

    replaced, counts = apply_version_replacement(
        data,
        "wechat",
        {"android": "8.0.88.3080(0x28004832)", "iphone": "8.0.73(0x1800492d)"},
        {"android": "8.0.72.3080(0x28004832)", "iphone": "8.0.71(0x18004730)"},
    )

    assert counts == {"android": 1, "iphone": 1}
    assert (
        extract_mode_version(
            replaced["modes"]["wechat"]["android"][0]["userAgent"], "wechat"
        )
        == "8.0.71.3080(0x2800473E)"
    )
    assert (
        extract_mode_version(
            replaced["modes"]["wechat"]["android"][1]["userAgent"], "wechat"
        )
        == "8.0.88.3080(0x28004832)"
    )
    assert (
        extract_mode_version(
            replaced["modes"]["wechat"]["iphone"][0]["userAgent"], "wechat"
        )
        == "8.0.73(0x1800492d)"
    )
    assert (
        extract_mode_version(
            replaced["modes"]["wechat"]["iphone"][1]["userAgent"], "wechat"
        )
        == "8.0.73(0x1800492d)"
    )
    assert replaced["modes"]["qq"] == data["modes"]["qq"]
    assert list_versions(replaced, "wechat", "android") == {
        "8.0.71.3080(0x2800473E)": 1,
        "8.0.88.3080(0x28004832)": 1,
    }


def test_quantize_ratio_strict_count_sums_to_total() -> None:
    counts = quantize_ratio(100, {"A": 0.7, "B": 0.2, "C": 0.1})
    assert counts == {"A": 70, "B": 20, "C": 10}
    assert sum(counts.values()) == 100


def test_quantize_ratio_normalizes_unnormalized_weights() -> None:
    counts = quantize_ratio(10, {"A": 7, "B": 3})
    assert counts == {"A": 7, "B": 3}
    assert sum(counts.values()) == 10


def test_quantize_ratio_largest_remainder_fills_exact_total() -> None:
    counts = quantize_ratio(7, {"A": 0.5, "B": 0.3, "C": 0.2})
    assert sum(counts.values()) == 7
    assert counts["A"] >= counts["B"] >= counts["C"]


def test_quantize_ratio_empty_inputs_return_empty() -> None:
    assert quantize_ratio(0, {"A": 1.0}) == {}
    assert quantize_ratio(10, {}) == {}
    assert quantize_ratio(10, {"A": 0.0}) == {}


def test_apply_version_ratio_rewrites_wechat_by_strict_count() -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    {
                        "userAgent": f"UA{i} MicroMessenger/8.0.10.100(0x28000001) NetType/WIFI"
                    }
                    for i in range(10)
                ],
                "iphone": [
                    {"userAgent": f"UA{i} MicroMessenger/8.0.10(0x18000001) NetType/4G"}
                    for i in range(4)
                ],
            },
            "qq": {
                "android": [{"userAgent": "UA QQ/9.1.60.610 NetType/WIFI"}],
                "iphone": [],
            },
        },
    }

    ratios = {
        "android": {
            "8.0.72.3100(0x280048D8)": 0.7,
            "8.0.71.3080(0x28004750)": 0.2,
            "8.0.70.3060(0x28004652)": 0.1,
        },
        "iphone": {
            "8.0.74(0x18004a28)": 0.5,
            "8.0.73(0x18004939)": 0.5,
        },
    }

    result, applied = apply_version_ratio(data, "wechat", ratios)

    android_counts = list_versions(result, "wechat", "android")
    assert android_counts == {
        "8.0.70.3060(0x28004652)": 1,
        "8.0.71.3080(0x28004750)": 2,
        "8.0.72.3100(0x280048D8)": 7,
    }
    assert sum(android_counts.values()) == 10
    iphone_counts = list_versions(result, "wechat", "iphone")
    assert iphone_counts == {
        "8.0.73(0x18004939)": 2,
        "8.0.74(0x18004a28)": 2,
    }
    assert applied["android"] == {
        "8.0.72.3100(0x280048D8)": 7,
        "8.0.71.3080(0x28004750)": 2,
        "8.0.70.3060(0x28004652)": 1,
    }
    # 其余 UA 片段（机型前缀、网络类型）保持不变
    for device in result["modes"]["wechat"]["android"]:
        assert "NetType/WIFI" in device["userAgent"]
    # QQ 池不受影响
    assert result["modes"]["qq"] == data["modes"]["qq"]


def test_apply_version_ratio_skips_empty_group_or_ratio() -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    {"userAgent": "UA MicroMessenger/8.0.10.100(0x1) NetType/WIFI"}
                ],
                "iphone": [],
            },
        },
    }
    result, applied = apply_version_ratio(
        data, "wechat", {"android": {}, "iphone": {"8.0.74(0x1)": 1.0}}
    )
    # android 比例为空 -> 不变；iphone 无设备 -> 不变
    assert (
        result["modes"]["wechat"]["android"][0]["userAgent"]
        == (data["modes"]["wechat"]["android"][0]["userAgent"])
    )
    assert applied["android"] == {}
    assert applied["iphone"] == {}


def test_normalize_wechat_rev_values_generates_unique_rev_and_user_agents() -> None:
    duplicate_rev = "abcdef0123456789abcdef0123456789abcdef01"
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    {
                        "userAgent": (
                            "UA One REV/"
                            f"{duplicate_rev} "
                            "MicroMessenger/8.0.72.3100(0x28004853) NetType/WIFI"
                        )
                    },
                    {
                        "userAgent": (
                            "UA Two REV/"
                            f"{duplicate_rev} "
                            "MicroMessenger/8.0.72.3100(0x28004853) NetType/WIFI"
                        )
                    },
                    {
                        "userAgent": (
                            "UA Three REV/unique00000000000000000000000000000000000 "
                            "MicroMessenger/8.0.71.3080(0x28004750) NetType/WIFI"
                        )
                    },
                ],
                "iphone": [
                    {
                        "userAgent": (
                            "iPhone UA REV/should-be-removed "
                            "MicroMessenger/8.0.74(0x18004a2b) NetType/4G"
                        )
                    },
                    {
                        "userAgent": "iPhone UA MicroMessenger/8.0.74(0x18004a2b) NetType/4G"
                    },
                ],
            },
            "browser": {
                "android": [
                    {"userAgent": f"Browser REV/{duplicate_rev} Safari/537.36"}
                ],
                "iphone": [],
            },
            "qq": {
                "android": [{"userAgent": f"QQ UA REV/{duplicate_rev} QQ/9.1.60.610"}],
                "iphone": [],
            },
        },
    }

    result, summary = normalize_wechat_rev_values(data)

    android_uas = [
        device["userAgent"] for device in result["modes"]["wechat"]["android"]
    ]
    android_revs = [ua.split("REV/", 1)[1].split()[0] for ua in android_uas]
    assert len(android_revs) == len(set(android_revs))
    assert len(android_uas) == len(set(android_uas))
    assert all(len(rev) == 40 for rev in android_revs)
    assert android_revs[0] == duplicate_rev
    assert android_revs[1] != duplicate_rev
    assert summary["android"]["rev_regenerated"] == 2
    assert summary["android"]["ua_duplicates_remaining"] == 0
    assert summary["android"]["rev_duplicates_remaining"] == 0
    iphone_uas = [device["userAgent"] for device in result["modes"]["wechat"]["iphone"]]
    assert all(" REV/" not in ua and not ua.startswith("REV/") for ua in iphone_uas)
    assert summary["iphone"]["rev_removed"] == 1
    assert summary["iphone"]["ua_regenerated"] == 1
    assert " REV/" not in result["modes"]["browser"]["android"][0]["userAgent"]
    assert " REV/" not in result["modes"]["qq"]["android"][0]["userAgent"]
    assert summary["browser"]["android"]["rev_removed"] == 1
    assert summary["qq"]["android"]["rev_removed"] == 1


def test_normalize_wechat_rev_values_makes_exact_duplicate_wechat_ua_unique() -> None:
    ua = (
        "UA REV/abcdef0123456789abcdef0123456789abcdef01 "
        "MicroMessenger/8.0.72.3100(0x28004853) NetType/WIFI"
    )
    iphone_ua = "iPhone UA MicroMessenger/8.0.74(0x18004a2b) NetType/WIFI"
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [{"userAgent": ua}, {"userAgent": ua}],
                "iphone": [{"userAgent": iphone_ua}, {"userAgent": iphone_ua}],
            }
        },
    }

    result, summary = normalize_wechat_rev_values(data)

    uas = [device["userAgent"] for device in result["modes"]["wechat"]["android"]]
    assert len(uas) == len(set(uas))
    iphone_uas = [device["userAgent"] for device in result["modes"]["wechat"]["iphone"]]
    assert len(iphone_uas) == len(set(iphone_uas))
    assert "MMWEBID/" in iphone_uas[1]
    assert summary["android"]["ua_duplicates_remaining"] == 0
    assert summary["android"]["rev_duplicates_remaining"] == 0
    assert summary["iphone"]["ua_regenerated"] == 1
    assert summary["iphone"]["ua_duplicates_remaining"] == 0


def test_normalize_wechat_rev_values_removes_rev_and_deduplicates_other_modes() -> None:
    duplicate_rev = "abcdef0123456789abcdef0123456789abcdef01"
    browser_ua = f"Browser UA REV/{duplicate_rev} Safari/537.36"
    qq_ua = f"QQ UA REV/{duplicate_rev} QQ/9.1.60.610"
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {"android": [], "iphone": []},
            "browser": {
                "android": [{"userAgent": browser_ua}, {"userAgent": browser_ua}],
                "iphone": [{"userAgent": browser_ua}],
            },
            "qq": {
                "android": [{"userAgent": qq_ua}, {"userAgent": qq_ua}],
                "iphone": [{"userAgent": qq_ua}],
            },
        },
    }

    result, summary = normalize_wechat_rev_values(data)

    for mode in ("browser", "qq"):
        for group in ("android", "iphone"):
            uas = [device["userAgent"] for device in result["modes"][mode][group]]
            assert len(uas) == len(set(uas))
            assert all(" REV/" not in ua and not ua.startswith("REV/") for ua in uas)
            assert summary[mode][group]["rev_removed"] == len(uas)
            assert summary[mode][group]["ua_duplicates_remaining"] == 0
            assert summary[mode][group]["rev_duplicates_remaining"] == 0


def test_load_device_config_reads_encrypted_file_and_keeps_all_modes(
    tmp_path: Path,
) -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {"android": [], "iphone": []},
            "browser": {"android": [], "iphone": []},
            "qq": {"android": [], "iphone": []},
        },
    }
    encode_path = tmp_path / "DeviceDataDecode.json"
    encode_path.write_text(json.dumps(data), encoding="utf-8")

    loaded = load_device_config(encode_path)

    assert loaded == data


def test_export_device_config_writes_only_encrypted_device_data_encode(
    tmp_path: Path,
) -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {"android": [], "iphone": []},
            "browser": {"android": [{"userAgent": "browser UA"}], "iphone": []},
            "qq": {"android": [], "iphone": []},
        },
    }
    encode_path = tmp_path / "DeviceDataDecode.json"

    export_device_config(data, encode_path)

    assert encode_path.name == DEFAULT_ENCODE_FILE.name
    assert not list(tmp_path.glob("*processed*"))
    assert json.loads(encode_path.read_text(encoding="utf-8")) == data


def test_device_manager_window_loads_version_options() -> None:
    app = cast(QApplication, QApplication.instance() or QApplication([]))
    window = DeviceManagerWindow()

    assert app is not None
    # 微信改为比例表，默认载入比例后至少有一行
    assert window.wechatAndroidTable.rowCount() > 0
    assert window.wechatIphoneTable.rowCount() > 0
    android_ratio = window.wechatAndroidTable.collect_ratio()
    iphone_ratio = window.wechatIphoneTable.collect_ratio()
    assert android_ratio
    assert iphone_ratio
    # QQ 仍是单版本替换
    assert window.qqAndroidComboBox.count() > 0
    assert window.qqIphoneComboBox.count() > 0
    assert window.qqAndroidLineEdit.text()


def _table_tokens(window: DeviceManagerWindow, group: str) -> list[str]:
    table = (
        window.wechatAndroidTable if group == "android" else window.wechatIphoneTable
    )
    return [
        cast(QComboBox, table.cellWidget(row, 0)).currentText()
        for row in range(table.rowCount())
    ]


def test_device_manager_window_refreshes_wechat_ratios_from_loaded_file(
    tmp_path: Path,
) -> None:
    data = {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    {
                        "userAgent": "UA MicroMessenger/8.0.70.3060(0x28004652) NetType/WIFI"
                    }
                    for _ in range(6)
                ]
                + [
                    {
                        "userAgent": "UA MicroMessenger/8.0.71.3080(0x28004750) NetType/WIFI"
                    }
                    for _ in range(6)
                ]
                + [
                    {
                        "userAgent": "UA MicroMessenger/8.0.72.3100(0x28004853) NetType/WIFI"
                    }
                    for _ in range(179)
                ],
                "iphone": [
                    {
                        "userAgent": "UA iPhone MicroMessenger/8.0.71(0x18004730) NetType/4G"
                    }
                    for _ in range(2)
                ]
                + [
                    {
                        "userAgent": "UA iPhone MicroMessenger/8.0.72(0x18004825) NetType/4G"
                    }
                    for _ in range(2)
                ]
                + [
                    {
                        "userAgent": "UA iPhone MicroMessenger/8.0.73(0x18004939) NetType/4G"
                    }
                    for _ in range(2)
                ]
                + [
                    {
                        "userAgent": "UA iPhone MicroMessenger/8.0.74(0x18004a2b) NetType/4G"
                    }
                    for _ in range(50)
                ],
            },
            "browser": {"android": [], "iphone": []},
            "qq": {
                "android": [{"userAgent": "UA QQ/9.1.60.610 NetType/WIFI"}],
                "iphone": [{"userAgent": "UA iPhone QQ/9.1.55.603 NetType/4G"}],
            },
        },
    }
    encode_path = tmp_path / "DeviceDataDecode.json"
    encode_path.write_text(json.dumps(data), encoding="utf-8")
    app = cast(QApplication, QApplication.instance() or QApplication([]))
    window = DeviceManagerWindow()

    window.load_source_file(encode_path)

    assert app is not None
    assert list_versions(window._data, "wechat", "android") == {
        "8.0.70.3060(0x28004652)": 6,
        "8.0.71.3080(0x28004750)": 6,
        "8.0.72.3100(0x28004853)": 179,
    }
    assert list_versions(window._data, "wechat", "iphone") == {
        "8.0.71(0x18004730)": 2,
        "8.0.72(0x18004825)": 2,
        "8.0.73(0x18004939)": 2,
        "8.0.74(0x18004a2b)": 50,
    }
    assert _table_tokens(window, "android") == [
        "8.0.70.3060(0x28004652)",
        "8.0.71.3080(0x28004750)",
        "8.0.72.3100(0x28004853)",
    ]
    assert _table_tokens(window, "iphone") == [
        "8.0.71(0x18004730)",
        "8.0.72(0x18004825)",
        "8.0.73(0x18004939)",
        "8.0.74(0x18004a2b)",
    ]
    assert "8.0.72.3100(0x280048D8)" not in _table_tokens(window, "android")
    assert "8.0.74(0x18004a28)" not in _table_tokens(window, "iphone")
    assert "Android: 191 条" in window.summaryTextEdit.toPlainText()
    assert "8.0.72.3100(0x28004853)(179)" in window.summaryTextEdit.toPlainText()
