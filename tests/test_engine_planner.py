"""引擎计划器（libs/kunkun_engine/planner.py）单元测试。

覆盖：简易模式纯函数平移、spec -> TaskPlan 分配（目标/扫码/停留/间隔/代理/设备）、
同一随机种子可复现、dry_run 与 no_proxy 语义、设备池为空的错误码。
"""

import random

import pytest

from libs.device_config import write_encrypted_device_config
from libs.kunkun_engine.errors import ErrCode, TaskError
from libs.kunkun_engine.planner import (
    PlanError,
    build_simple_task_plan,
    build_task_plan,
    build_task_plan_bundle,
    calculate_simple_task_interval_bounds,
    normalize_slider_ratio_pair,
    random_int_values_by_ratio,
    select_devices_for_simple_plan,
    select_numbers_with_ratio,
    validate_simple_ratio_pair,
)
from libs.kunkun_engine.spec import (
    BrowserEngine,
    ScanMode,
    TaskSpec,
    spec_digest,
)


ANDROID_UA = "Mozilla/5.0 (Linux; Android 15) MicroMessenger/8.0 NetType/WIFI"
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) "
    "MicroMessenger/8.0 NetType/WIFI"
)


def _write_device_config(path, *, wechat=True):
    """写一份最小加密设备配置，供计划器按比例挑选设备。"""
    modes = {
        "wechat": {
            "android": [
                {
                    "userAgent": ANDROID_UA,
                    "platform": "Linux aarch64",
                    "width": 393,
                    "height": 873,
                    "pixelRatio": 3.0,
                    "renderer": "Adreno (TM) 740",
                }
            ],
            "iphone": [
                {
                    "userAgent": IPHONE_UA,
                    "platform": "iPhone",
                    "width": 390,
                    "height": 844,
                    "pixelRatio": 3.0,
                    "renderer": "Apple GPU",
                }
            ],
        },
        "browser": {"android": [], "iphone": []},
        "qq": {"android": [], "iphone": []},
    }
    if not wechat:
        modes["wechat"] = {"android": [], "iphone": []}
    write_encrypted_device_config(
        path,
        {"schemaVersion": 2, "modes": modes},
    )


def _task_spec(**overrides):
    """构造一个最小可执行 TaskSpec（4 轮微信访问，带双代理与混合比例）。"""
    payload = {
        "target": {"urls": ["https://a.example/x", "https://b.example/y"]},
        "scan_mode": "wechat",
        "visits": {
            "task_count": 4,
            "scan_count": {"min": 1, "max": 3},
            "scan_once_ratio": 0.5,
        },
        "dwell": {"min_seconds": 3, "max_seconds": 10},
        "interval": {"min_seconds": 2, "max_seconds": 8},
        "device": {"android_ratio": 0.5, "engine": "chromium"},
        "proxy": {
            "normal": "10.0.0.1:1080",
            "traffic": "10.0.0.2:8080",
            "traffic_ratio": 0.5,
        },
    }
    payload.update(overrides)
    return TaskSpec(**payload)


def test_validate_simple_ratio_pair_rejects_bad_ratio():
    """比例必须在 0-1 且相加为 1。"""
    validate_simple_ratio_pair("扫码比例", 0.4, 0.6)
    with pytest.raises(ValueError, match="扫码比例"):
        validate_simple_ratio_pair("扫码比例", 0.4, 0.7)
    with pytest.raises(ValueError):
        validate_simple_ratio_pair("扫码比例", -0.1, 1.1)


def test_normalize_slider_and_interval_bounds():
    """滑条百分比换算与间隔上下限规整与旧实现一致。"""
    assert normalize_slider_ratio_pair(35) == (0.35, 0.65)
    assert normalize_slider_ratio_pair(-5) == (0.0, 1.0)
    assert normalize_slider_ratio_pair(135) == (1.0, 0.0)
    assert calculate_simple_task_interval_bounds(
        min_interval_seconds=60, max_interval_seconds=30
    ) == (30, 60)


def test_random_int_values_by_ratio_is_reproducible_with_seed():
    """按比例桶分配数量，并可用固定随机种子完全复现。"""
    first = random_int_values_by_ratio(
        10, [(0.4, 5, 8), (0.6, 9, 12)], rng=random.Random(7)
    )
    second = random_int_values_by_ratio(
        10, [(0.4, 5, 8), (0.6, 9, 12)], rng=random.Random(7)
    )
    assert first == second
    assert len(first) == 10
    assert sum(1 for value in first if 5 <= value <= 8) == 4
    assert sum(1 for value in first if 9 <= value <= 12) == 6


def test_select_numbers_with_ratio_short_circuits_single_scan():
    """扫码比例 100% 时每轮只扫码 1 次（与旧 UI 方法一致）。"""
    assert select_numbers_with_ratio(1.0, 1, 10, 5) == [1, 1, 1, 1, 1]
    assert select_numbers_with_ratio(0.5, 1, 3, 0) == []
    values = select_numbers_with_ratio(0.5, 2, 4, 10, rng=random.Random(7))
    assert len(values) == 10
    assert sum(1 for value in values if value == 1) == 5
    assert sum(1 for value in values if 2 <= value <= 4) == 5


def test_build_simple_task_plan_is_reproducible_with_rng():
    """简易模式计划：比例桶严格、同种子结果一致。"""
    kwargs = dict(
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
    first = build_simple_task_plan(**kwargs, rng=random.Random(11))
    second = build_simple_task_plan(**kwargs, rng=random.Random(11))
    assert first == second
    assert len(first) == 10
    assert sum(1 for item in first if item["scan_count"] == 1) == 4
    assert sum(1 for item in first if item["proxy_select"]) == 2
    assert sum(1 for item in first if item["dwell_range"] == (3, 10)) == 3


def test_select_devices_for_simple_plan_applies_per_task_net_type(tmp_path):
    """简易模式设备分配：WIFI/移动网络按计划项各占一半。"""
    config_file = tmp_path / "DeviceDataEncode.json"
    _write_device_config(config_file)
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
        rng=random.Random(5),
    )
    devices, android_num = select_devices_for_simple_plan(
        mode="wechat",
        plan=plan,
        android_count=0.5,
        config_file=config_file,
        rng=random.Random(5),
    )
    assert len(devices) == 10
    assert android_num == 5
    uas = [device["userAgent"] for device in devices]
    assert sum("NetType/WIFI" in ua for ua in uas) == 5
    assert sum("NetType/4G" in ua or "NetType/5G" in ua for ua in uas) == 5


def test_build_task_plan_assigns_constraints_and_is_reproducible(tmp_path):
    """spec -> plan：目标轮流、扫码/停留/间隔在约束内、代理比例正确且同种子可复现。"""
    config_file = tmp_path / "DeviceDataEncode.json"
    _write_device_config(config_file)
    spec = _task_spec()

    bundle = build_task_plan_bundle(
        spec, device_config_file=config_file, rng=random.Random(7)
    )
    plan = bundle.plan

    assert plan.visit_count == 4
    assert plan.targets == ["https://a.example/x", "https://b.example/y"]
    assert plan.scan_mode is ScanMode.WECHAT
    assert plan.spec_digest == spec_digest(spec)
    assert plan.dry_run is False
    assert [visit.target_url for visit in plan.visits] == [
        "https://a.example/x",
        "https://b.example/y",
        "https://a.example/x",
        "https://b.example/y",
    ]
    assert all(1 <= visit.scan_count <= 3 for visit in plan.visits)
    assert all(3 <= visit.dwell_seconds <= 10 for visit in plan.visits)
    assert all(2 <= visit.interval_seconds <= 8 for visit in plan.visits[:-1])
    assert plan.visits[-1].interval_seconds == 0

    traffic = [
        visit
        for visit in plan.visits
        if visit.proxy and visit.proxy.endpoint == "10.0.0.2:8080"
    ]
    normal = [
        visit
        for visit in plan.visits
        if visit.proxy and visit.proxy.endpoint == "10.0.0.1:1080"
    ]
    assert len(traffic) == 2
    assert len(normal) == 2
    assert all(visit.proxy.kind == "socks5" for visit in plan.visits)

    assert len(bundle.devices) == 4
    for visit, device in zip(plan.visits, bundle.devices, strict=False):
        assert device["userAgent"] == visit.device.user_agent

    again = build_task_plan_bundle(
        spec, device_config_file=config_file, rng=random.Random(7)
    )
    assert again.plan.model_dump(exclude={"created_at"}) == plan.model_dump(
        exclude={"created_at"}
    )
    assert [item["userAgent"] for item in again.devices] == [
        item["userAgent"] for item in bundle.devices
    ]


def test_build_task_plan_supports_no_proxy_dry_run_and_engine_choice(tmp_path):
    """no_proxy 清空代理、dry_run 透传、auto 引擎沿用 Firefox、显式 chromium 生效。"""
    config_file = tmp_path / "DeviceDataEncode.json"
    _write_device_config(config_file)

    spec = _task_spec(
        proxy={"normal": "10.0.0.1:1080", "no_proxy": True},
        dry_run=True,
        device={"android_ratio": 0.5, "engine": "auto"},
    )
    plan = build_task_plan(
        spec, device_config_file=config_file, rng=random.Random(3)
    )
    assert plan.dry_run is True
    assert all(visit.proxy is None for visit in plan.visits)
    assert all(visit.device.engine is BrowserEngine.FIREFOX for visit in plan.visits)
    assert any("no_proxy" in warning for warning in plan.warnings)
    assert any("device.engine=auto" in warning for warning in plan.warnings)


def test_build_task_plan_raises_device_pool_empty(tmp_path):
    """设备池为空时抛 device_pool_empty，供 runner 映射成任务失败。"""
    config_file = tmp_path / "DeviceDataEncode.json"
    _write_device_config(config_file, wechat=False)
    spec = _task_spec()
    with pytest.raises(PlanError) as excinfo:
        build_task_plan(spec, device_config_file=config_file)
    assert excinfo.value.error.code is ErrCode.DEVICE_POOL_EMPTY
