import pytest

from libs.KunScan import (
    build_simple_task_plan,
    calculate_simple_task_interval_bounds,
    normalize_slider_ratio_pair,
    random_int_values_by_ratio,
    select_devices_for_simple_plan,
    validate_simple_ratio_pair,
)
from libs.device_config import _pick_devices, write_encrypted_device_config


def test_validate_simple_ratio_pair_requires_sum_to_one():
    validate_simple_ratio_pair("扫码比例", 0.4, 0.6)

    with pytest.raises(ValueError, match="扫码比例"):
        validate_simple_ratio_pair("扫码比例", 0.4, 0.7)


def test_pick_devices_uses_strict_ratio_count_for_single_task():
    pool = {
        "android": [{"userAgent": "Mozilla/5.0 (Linux; Android 15)"}],
        "iphone": [{"userAgent": "Mozilla/5.0 (iPhone)"}],
    }

    selected, android_num = _pick_devices(pool, task_count=1, android_count=0.5)

    assert len(selected) == 1
    assert android_num == 0
    assert "iPhone" in selected[0]["userAgent"]


def _write_simple_wechat_device_config(path):
    write_encrypted_device_config(
        path,
        {
            "schemaVersion": 2,
            "modes": {
                "wechat": {
                    "android": [
                        {
                            "userAgent": "Mozilla/5.0 (Linux; Android 15) MicroMessenger/8.0 NetType/WIFI",
                            "platform": "Linux aarch64",
                        }
                    ],
                    "iphone": [
                        {
                            "userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) MicroMessenger/8.0 NetType/WIFI",
                            "platform": "iPhone",
                        }
                    ],
                },
                "browser": {"android": [], "iphone": []},
                "qq": {"android": [], "iphone": []},
            },
        },
    )


def test_simple_plan_selects_devices_with_per_task_net_type(tmp_path):
    config_file = tmp_path / "DeviceDataEncode.json"
    _write_simple_wechat_device_config(config_file)
    plan = build_simple_task_plan(
        task_count=100,
        scan_once_ratio=0.5,
        scan_multi_ratio=0.5,
        scan_multi_min=3,
        scan_multi_max=5,
        dwell_short_ratio=0.5,
        dwell_long_ratio=0.5,
        dwell_short_min=3,
        dwell_short_max=10,
        dwell_long_min=11,
        dwell_long_max=20,
        traffic_proxy_ratio=0.5,
        normal_proxy_ratio=0.5,
        min_interval_ratio=0.5,
        max_interval_ratio=0.5,
        min_interval_min=5,
        min_interval_max=8,
        max_interval_min=9,
        max_interval_max=12,
    )

    devices, android_num = select_devices_for_simple_plan(
        mode="wechat",
        plan=plan,
        android_count=0.5,
        config_file=config_file,
    )

    assert len(devices) == 100
    assert android_num == 50
    uas = [device["userAgent"] for device in devices]
    assert sum("NetType/WIFI" in ua for ua in uas) == 50
    assert sum("NetType/4G" in ua or "NetType/5G" in ua for ua in uas) == 50


def test_build_simple_task_plan_splits_counts_by_ratios():
    plan = build_simple_task_plan(
        task_count=10,
        scan_once_ratio=0.4,
        scan_multi_ratio=0.6,
        scan_multi_min=3,
        scan_multi_max=5,
        dwell_short_ratio=0.3,
        dwell_long_ratio=0.7,
        dwell_short_min=3,
        dwell_short_max=10,
        dwell_long_min=11,
        dwell_long_max=20,
        traffic_proxy_ratio=0.2,
        normal_proxy_ratio=0.8,
        min_interval_ratio=0.4,
        max_interval_ratio=0.6,
        min_interval_min=5,
        min_interval_max=8,
        max_interval_min=9,
        max_interval_max=12,
    )

    assert len(plan) == 10
    assert sum(1 for item in plan if item["scan_count"] == 1) == 4
    assert sum(1 for item in plan if 3 <= item["scan_count"] <= 5) == 6
    assert sum(1 for item in plan if item["dwell_range"] == (3, 10)) == 3
    assert sum(1 for item in plan if item["dwell_range"] == (11, 20)) == 7
    traffic_items = [item for item in plan if item["proxy_select"]]
    normal_items = [item for item in plan if not item["proxy_select"]]
    assert len(traffic_items) == 2
    assert len(normal_items) == 8
    assert all(item["en_net_type"] and not item["wifi"] for item in traffic_items)
    assert all(item["wifi"] and not item["en_net_type"] for item in normal_items)
    assert sum(1 for item in plan if 5 <= item["task_interval"] <= 8) == 4
    assert sum(1 for item in plan if 9 <= item["task_interval"] <= 12) == 6


def test_random_int_values_by_ratio_uses_random_values_inside_each_ratio_bucket():
    values = random_int_values_by_ratio(
        10,
        [(0.4, 5, 8), (0.6, 9, 12)],
    )

    assert len(values) == 10
    assert sum(1 for value in values if 5 <= value <= 8) == 4
    assert sum(1 for value in values if 9 <= value <= 12) == 6


class AlwaysFirstRandom:
    def randint(self, low, high):
        return low

    def shuffle(self, values):
        return None


def test_build_simple_task_plan_randomizes_order_but_keeps_strict_bucket_counts(
    monkeypatch,
):
    rng = AlwaysFirstRandom()
    monkeypatch.setattr("libs.KunScan.random", rng)

    plan = build_simple_task_plan(
        task_count=10,
        scan_once_ratio=0.5,
        scan_multi_ratio=0.5,
        scan_multi_min=3,
        scan_multi_max=5,
        dwell_short_ratio=0.5,
        dwell_long_ratio=0.5,
        dwell_short_min=3,
        dwell_short_max=10,
        dwell_long_min=11,
        dwell_long_max=20,
        traffic_proxy_ratio=0.5,
        normal_proxy_ratio=0.5,
        min_interval_ratio=0.5,
        max_interval_ratio=0.5,
        min_interval_min=5,
        min_interval_max=8,
        max_interval_min=9,
        max_interval_max=12,
    )

    assert [item["proxy_select"] for item in plan].count(True) == 5
    assert [item["proxy_select"] for item in plan].count(False) == 5
    assert [item["scan_count"] for item in plan].count(1) == 5
    assert sum(3 <= item["scan_count"] <= 5 for item in plan) == 5
    assert [item["dwell_range"] for item in plan].count((3, 10)) == 5
    assert [item["dwell_range"] for item in plan].count((11, 20)) == 5
    assert sum(5 <= item["task_interval"] <= 8 for item in plan) == 5
    assert sum(9 <= item["task_interval"] <= 12 for item in plan) == 5


def test_calculate_simple_task_interval_bounds_uses_configured_bounds():
    low_interval, high_interval = calculate_simple_task_interval_bounds(
        min_interval_seconds=30,
        max_interval_seconds=60,
    )

    assert low_interval == 30
    assert high_interval == 60


def test_normalize_slider_ratio_pair_converts_percent_to_pair():
    assert normalize_slider_ratio_pair(35) == (0.35, 0.65)
    assert normalize_slider_ratio_pair(-5) == (0.0, 1.0)
    assert normalize_slider_ratio_pair(135) == (1.0, 0.0)
