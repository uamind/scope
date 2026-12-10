"""任务计划器（计划书 §4.3：spec -> TaskPlan）。

把 libs/KunScan.py 的简易模式纯函数（build_simple_task_plan /
calculate_simple_task_interval_bounds / normalize_slider_ratio_pair /
random_int_values_by_ratio / select_devices_for_simple_plan 等）平移到引擎，
并新增 spec -> TaskPlan 的 build_task_plan：轮流分配目标 URL、设备、扫码次数、
停留/间隔与代理，满足 TaskSpec 约束且同一随机种子可复现。

本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

import random
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.configs import DEVICE_CONFIG_DATA_FILE
from libs import device_config
from libs.kunkun_engine.proxy import parse_proxy_server
from libs.kunkun_engine.spec import (
    BrowserEngine,
    PlannedDevice,
    PlannedProxy,
    PlannedVisit,
    TaskPlan,
    TaskSpec,
    spec_digest,
)
from libs.logtools import BASE_PATH, RUNNING_PATH


class PlanError(Exception):
    """计划阶段失败：携带稳定的 TaskError（TaskError 是 Pydantic 模型，不能直接 raise）。"""

    __slots__ = ("error",)

    def __init__(self, error) -> None:
        super().__init__(error.message)
        self.error = error


__all__ = [
    "PlanBundle",
    "PlanError",
    "build_simple_task_plan",
    "build_task_plan",
    "build_task_plan_bundle",
    "calculate_simple_task_interval_bounds",
    "normalize_slider_ratio_pair",
    "random_int_values_by_ratio",
    "select_devices_for_simple_plan",
    "select_numbers_with_ratio",
    "validate_simple_ratio_pair",
]


def normalize_slider_ratio_pair(first_percent):
    """把 0-100 的滑条百分比换算成 (first, second) 比例对，总和恒为 1。"""
    first_percent = max(0, min(100, int(round(float(first_percent)))))
    first_ratio = round(first_percent / 100, 2)
    return first_ratio, round(1.0 - first_ratio, 2)


def validate_simple_ratio_pair(label, first_ratio, second_ratio, tolerance=0.001):
    """校验两个比例都在 0-1 且相加为 1，非法时抛 ValueError（中文提示）。"""
    first_ratio = float(first_ratio)
    second_ratio = float(second_ratio)
    if not 0 <= first_ratio <= 1 or not 0 <= second_ratio <= 1:
        raise ValueError(f"{label}比例必须在 0 到 1 之间")
    if abs((first_ratio + second_ratio) - 1.0) > tolerance:
        raise ValueError(f"{label}两个比例相加必须等于 1")


def _ratio_count(total, ratio):
    """按比例换算严格数量（四舍五入并夹在 0..total）。"""
    return max(0, min(int(total), int(round(int(total) * float(ratio)))))


def _even_values(count, low, high):
    """在 [low, high] 上均匀取 count 个值（旧实现的辅助函数，保留以对齐行为）。"""
    count = int(count)
    low = int(low)
    high = int(high)
    if low > high:
        low, high = high, low
    if count <= 0:
        return []
    if low == high:
        return [low] * count
    span = high - low + 1
    return [low + (index % span) for index in range(count)]


def calculate_simple_task_interval_bounds(
    *,
    min_interval_seconds,
    max_interval_seconds,
):
    """把配置的任务间隔上下限规整为合法的 (low, high)。"""
    low_interval = max(1, int(min_interval_seconds))
    high_interval = max(1, int(max_interval_seconds))
    if low_interval > high_interval:
        low_interval, high_interval = high_interval, low_interval
    return low_interval, high_interval


def random_int_values_by_ratio(total, ratio_ranges, *, rng=None):
    """按比例桶生成随机整数并整体打乱（最后一个桶收下剩余数量）。"""
    total = max(0, int(total))
    if total <= 0:
        return []
    rng = rng or random
    values = []
    used = 0
    normalized_ranges = []
    for index, (ratio, low, high) in enumerate(ratio_ranges):
        ratio = max(0.0, min(1.0, float(ratio)))
        low = int(low)
        high = int(high)
        if low > high:
            low, high = high, low
        if index == len(ratio_ranges) - 1:
            count = total - used
        else:
            count = _ratio_count(total, ratio)
            used += count
        normalized_ranges.append((count, low, high))

    for count, low, high in normalized_ranges:
        values.extend(rng.randint(low, high) for _ in range(max(0, count)))
    values = values[:total]
    rng.shuffle(values)
    return values


def shuffled_ratio_flags(total, first_ratio, *, rng=None):
    """生成 total 个布尔值，其中 first_ratio 比例为 True 并随机打乱。"""
    total = max(0, int(total))
    first_count = _ratio_count(total, first_ratio)
    flags = [True] * first_count + [False] * (total - first_count)
    (rng or random).shuffle(flags)
    return flags


def build_simple_task_plan(
    *,
    task_count,
    scan_once_ratio,
    scan_multi_ratio,
    scan_multi_min,
    scan_multi_max,
    dwell_short_ratio,
    dwell_long_ratio,
    dwell_short_min,
    dwell_short_max,
    dwell_long_min,
    dwell_long_max,
    traffic_proxy_ratio,
    normal_proxy_ratio,
    min_interval_ratio=0.5,
    max_interval_ratio=0.5,
    min_interval_min=5,
    min_interval_max=30,
    max_interval_min=31,
    max_interval_max=60,
    rng=None,
):
    """按简易模式比例生成每个任务的扫码次数/停留区间/代理/间隔（旧版计划）。

    rng 用于注入随机源：GUI 侧传入 KunScan.random，测试可用固定种子复现。
    """
    validate_simple_ratio_pair("扫码次数", scan_once_ratio, scan_multi_ratio)
    validate_simple_ratio_pair("停留时长", dwell_short_ratio, dwell_long_ratio)
    validate_simple_ratio_pair("代理", traffic_proxy_ratio, normal_proxy_ratio)
    validate_simple_ratio_pair("任务间隔", min_interval_ratio, max_interval_ratio)
    rng = rng or random
    task_count = max(0, int(task_count))
    scan_once_flags = shuffled_ratio_flags(task_count, scan_once_ratio, rng=rng)
    dwell_short_flags = shuffled_ratio_flags(task_count, dwell_short_ratio, rng=rng)
    traffic_proxy_flags = shuffled_ratio_flags(task_count, traffic_proxy_ratio, rng=rng)

    scan_counts = [
        1 if use_scan_once else rng.randint(int(scan_multi_min), int(scan_multi_max))
        for use_scan_once in scan_once_flags
    ]
    dwell_ranges = [
        (
            (int(dwell_short_min), int(dwell_short_max))
            if use_short_dwell
            else (int(dwell_long_min), int(dwell_long_max))
        )
        for use_short_dwell in dwell_short_flags
    ]
    interval_bounds = random_int_values_by_ratio(
        task_count,
        [
            (min_interval_ratio, min_interval_min, min_interval_max),
            (max_interval_ratio, max_interval_min, max_interval_max),
        ],
        rng=rng,
    )
    proxy_flags = traffic_proxy_flags

    plan = []
    for index in range(task_count):
        proxy_select = proxy_flags[index]
        plan.append(
            {
                "scan_count": scan_counts[index],
                "dwell_range": dwell_ranges[index],
                "proxy_select": proxy_select,
                "en_net_type": proxy_select,
                "wifi": not proxy_select,
                "task_interval": interval_bounds[index],
            }
        )
    return plan


def select_numbers_with_ratio(link_one, low_link, high_link, all_link, *, rng=None):
    """旧版 Ui_Widget.selectNumbersWithRatio 的纯函数实现（扫码次数分配）。"""
    rng = rng or random
    link_one = max(0.0, min(1.0, float(link_one)))
    low_link = int(low_link)
    high_link = int(high_link)
    all_link = int(all_link)
    if all_link <= 0:
        return []
    if link_one >= 1.0:
        return [1] * all_link
    if low_link > high_link:
        low_link, high_link = high_link, low_link
    one_task = int(round(link_one * all_link))
    time_task = all_link - one_task
    if low_link == 1:
        min_num = int(low_link) + 1
    else:
        min_num = int(low_link)
    max_num = int(high_link)
    max_num = max(max_num, min_num)
    selected_numbers = [rng.randint(min_num, max_num) for _ in range(time_task)]
    selected_numbers += [1] * one_task
    while len(selected_numbers) < all_link:
        selected_numbers.append(rng.randint(min_num, max_num))
    rng.shuffle(selected_numbers)
    return selected_numbers


def _pick_devices_with_rng(
    pool: dict[str, list[dict]], task_count: int, android_count: float, rng
) -> tuple[list[dict], int]:
    """按 Android 比例随机挑选设备（与 device_config._pick_devices 同算法，随机源可注入）。"""
    task_count = max(1, int(task_count))
    android_num = round(task_count * float(android_count))
    android_num = max(0, min(task_count, int(android_num)))
    iphone_num = task_count - android_num
    selected: list[dict] = []
    for group, count in (("android", android_num), ("iphone", iphone_num)):
        devices = pool.get(group, [])
        if devices:
            selected.extend(deepcopy(rng.choice(devices)) for _ in range(count))
    all_devices = [*pool.get("android", []), *pool.get("iphone", [])]
    while len(selected) < task_count and all_devices:
        selected.append(deepcopy(rng.choice(all_devices)))
    rng.shuffle(selected)
    return selected[:task_count], sum(
        1
        for item in selected[:task_count]
        if device_config._device_group(item) == "android"
    )


def _sequential_devices(
    pool: dict[str, list[dict]], task_count: int, android_ratio: float
) -> list[dict]:
    """device.random_device=false 时按池顺序取设备（先 Android 后 iPhone，循环取满）。"""
    task_count = max(1, int(task_count))
    android_num = max(0, min(task_count, int(round(task_count * float(android_ratio)))))
    android_pool = pool.get("android", [])
    iphone_pool = pool.get("iphone", [])
    ordered = [*android_pool, *iphone_pool]
    selected: list[dict] = []
    for index in range(task_count):
        candidates = android_pool if index < android_num else iphone_pool
        if not candidates:
            candidates = ordered
        if not candidates:
            break
        selected.append(deepcopy(candidates[index % len(candidates)]))
    while len(selected) < task_count and ordered:
        selected.append(deepcopy(ordered[len(selected) % len(ordered)]))
    return selected[:task_count]


def _replace_net_type_with_rng(device: dict, net_type_wifi: bool, rng) -> dict:
    """替换 UA 中的网络类型标记（与 device_config._replace_net_type 一致，随机源可注入）。"""
    result = deepcopy(device)
    ua = str(result.get("userAgent") or "")
    net_type = (
        "NetType/WIFI" if net_type_wifi else rng.choice(["NetType/4G", "NetType/5G"])
    )
    for old in ("NetType/4G", "NetType/5G", "NetType/WIFI"):
        if old in ua:
            result["userAgent"] = ua.replace(old, net_type)
            break
    if "SoulBegin-iOS-" in ua and "-SoulEnd" in ua:
        soul_net = "WIFI" if net_type_wifi else rng.choice(["5G", "4G"])
        result["userAgent"] = re.sub(
            r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)",
            rf"\g<1>{soul_net}\g<2>",
            result["userAgent"],
        )
    return result


def select_devices_for_simple_plan(
    *,
    mode,
    plan,
    android_count,
    config_file,
    android_wechat_ver="",
    iphone_wechat_ver="",
    no_edit_wechat_ver=False,
    rng=None,
):
    """按简易模式计划逐任务分配设备（网络类型/微信版本随计划项生效）。"""
    rng = rng or random
    plan = list(plan or [])
    pool = device_config.load_device_pool(mode, config_file)
    selected, android_num = _pick_devices_with_rng(pool, len(plan), android_count, rng)
    result = []
    for device, plan_item in zip(selected, plan, strict=False):
        device = _replace_net_type_with_rng(device, bool(plan_item.get("wifi")), rng)
        if mode == "wechat":
            device = device_config._replace_wechat_version(
                device,
                android_wechat_ver,
                iphone_wechat_ver,
                no_edit_wechat_ver,
            )
        result.append(device)
    return result, android_num


def _resolve_device_config_file(
    device_config_file: str | Path | None,
    runtime_dir: str | Path | None,
    resource_dir: str | Path | None,
) -> Path:
    """解析设备配置文件路径：显式入参优先，否则按运行目录/资源目录规则查找。"""
    if device_config_file:
        return Path(device_config_file)
    return device_config.resolve_device_config_file(
        runtime_dir or RUNNING_PATH,
        resource_dir or BASE_PATH,
        DEVICE_CONFIG_DATA_FILE,
    )


def _resolve_planned_engine(spec: TaskSpec) -> BrowserEngine:
    """把 spec.device.engine 解析为计划里的具体内核（auto 沿用旧 GUI 默认 Firefox）。"""
    if spec.device.engine is BrowserEngine.CHROMIUM:
        return BrowserEngine.CHROMIUM
    return BrowserEngine.FIREFOX


def _planned_proxy(endpoint: str | None) -> PlannedProxy | None:
    """把代理端点转成计划里的 PlannedProxy（脱敏为 host:port）。"""
    if not endpoint:
        return None
    scheme, host, port, _ = parse_proxy_server(endpoint)
    return PlannedProxy(kind=scheme or "socks5", endpoint=f"{host}:{port}")


def _device_id(mode: str, device: dict, index: int) -> str:
    """生成稳定的设备标识（模式-平台-序号），便于结果与日志追溯。"""
    group = "iphone" if device_config._device_group(device) == "iphone" else "android"
    return f"{mode}-{group}-{index:03d}"


@dataclass(slots=True)
class PlanBundle:
    """计划 + 与 visits 一一对应的完整设备记录（session 启动浏览器需要指纹字段）。"""

    plan: TaskPlan
    devices: list[dict]


def build_task_plan_bundle(
    spec: TaskSpec,
    *,
    device_config_file: str | Path | None = None,
    runtime_dir: str | Path | None = None,
    resource_dir: str | Path | None = None,
    rng: Any = None,
) -> PlanBundle:
    """把 TaskSpec 展开成 TaskPlan + 完整设备记录（session 需要 width/height/renderer 等指纹字段）。

    rng 默认使用模块 random；传入 random.Random(seed) 可得到完全可复现的计划。
    设备池为空时抛 TaskError(device_pool_empty)，由 runner 映射成任务失败。
    """
    # 延迟到函数内 import，避免 planner 顶层依赖错误码模块的顺序问题
    from libs.kunkun_engine.errors import ErrCode, TaskError

    engine_rng = rng or random
    task_count = int(spec.visits.task_count)
    targets = _unique_targets(spec)

    scan_min = int(spec.visits.scan_count.min)
    scan_max = int(spec.visits.scan_count.max)
    scan_once_flags = shuffled_ratio_flags(
        task_count, spec.visits.scan_once_ratio, rng=engine_rng
    )
    scan_counts = [
        1 if once else engine_rng.randint(scan_min, scan_max)
        for once in scan_once_flags
    ]
    dwell_seconds = [
        engine_rng.randint(spec.dwell.min_seconds, spec.dwell.max_seconds)
        for _ in range(task_count)
    ]
    interval_seconds = [
        engine_rng.randint(spec.interval.min_seconds, spec.interval.max_seconds)
        for _ in range(task_count)
    ]
    if interval_seconds:
        interval_seconds[-1] = 0

    if spec.proxy.no_proxy:
        proxy_flags = [False] * task_count
    else:
        proxy_flags = shuffled_ratio_flags(
            task_count, spec.proxy.traffic_ratio, rng=engine_rng
        )

    device_file = _resolve_device_config_file(
        device_config_file, runtime_dir, resource_dir
    )
    pool = device_config.load_device_pool(spec.scan_mode.value, device_file)
    if not pool.get("android") and not pool.get("iphone"):
        raise PlanError(
            TaskError.from_code(
                ErrCode.DEVICE_POOL_EMPTY,
                f"设备池为空：{device_file} 的 {spec.scan_mode.value} 模式没有可用设备",
                hint=(
                    "检查 KUNKUN_DEVICE_SOURCE 与设备库；compiled/specs 缺 "
                    "width/height/renderer 的行会被剔除，等 S3/S4 或改用 legacy"
                ),
            )
        )
    if spec.device.random_device:
        selected, _android_num = _pick_devices_with_rng(
            pool, task_count, spec.device.android_ratio, engine_rng
        )
    else:
        selected = _sequential_devices(pool, task_count, spec.device.android_ratio)

    visits: list[PlannedVisit] = []
    device_records: list[dict] = []
    warnings: list[str] = []
    if (
        not spec.proxy.no_proxy
        and spec.proxy.traffic_ratio > 0
        and not spec.proxy.traffic
    ):
        warnings.append(
            "proxy.traffic_ratio 大于 0 但未配置 proxy.traffic，已回退普通代理"
        )
    if spec.proxy.no_proxy and (spec.proxy.normal or spec.proxy.traffic):
        warnings.append("proxy.no_proxy=true，已忽略 proxy.normal / proxy.traffic")
    if spec.device.engine is BrowserEngine.AUTO:
        warnings.append(
            "device.engine=auto 沿用旧 GUI 默认 Firefox 内核；"
            "如需系统 Chrome 请显式传 device.engine=chromium"
        )

    for index in range(task_count):
        use_traffic = proxy_flags[index]
        endpoint = None
        if not spec.proxy.no_proxy:
            endpoint = spec.proxy.traffic if use_traffic else spec.proxy.normal
            if use_traffic and not endpoint:
                endpoint = spec.proxy.normal
        device = selected[index]
        device = _replace_net_type_with_rng(device, not use_traffic, engine_rng)
        if spec.scan_mode.value == "wechat":
            device = device_config._replace_wechat_version(
                device,
                spec.device.android_wechat_version or "",
                spec.device.iphone_wechat_version or "",
                spec.device.no_edit_wechat_version,
            )
        device_records.append(device)
        visits.append(
            PlannedVisit(
                visit_index=index + 1,
                target_url=targets[index % len(targets)],
                device=PlannedDevice(
                    id=_device_id(spec.scan_mode.value, device, index),
                    platform=str(device.get("platform") or ""),
                    user_agent=str(device.get("userAgent") or ""),
                    engine=_resolve_planned_engine(spec),
                ),
                proxy=_planned_proxy(endpoint),
                scan_count=scan_counts[index],
                dwell_seconds=dwell_seconds[index],
                interval_seconds=interval_seconds[index],
            )
        )

    estimated = sum(dwell_seconds) + sum(interval_seconds)
    plan = TaskPlan(
        spec=spec,
        spec_digest=spec_digest(spec),
        scan_mode=spec.scan_mode,
        targets=targets,
        visits=visits,
        estimated_duration_seconds=estimated,
        dry_run=spec.dry_run,
        warnings=warnings,
    )
    return PlanBundle(plan=plan, devices=device_records)


def build_task_plan(
    spec: TaskSpec,
    *,
    device_config_file: str | Path | None = None,
    runtime_dir: str | Path | None = None,
    resource_dir: str | Path | None = None,
    rng: Any = None,
) -> TaskPlan:
    """把 TaskSpec 展开成可执行 TaskPlan（API 预览 / 计划接口使用）。"""
    return build_task_plan_bundle(
        spec,
        device_config_file=device_config_file,
        runtime_dir=runtime_dir,
        resource_dir=resource_dir,
        rng=rng,
    ).plan


def _unique_targets(spec: TaskSpec) -> list[str]:
    """按顺序去重目标 URL（url 或 urls）；重复抓取同一落地页没有意义。"""
    targets: list[str] = []
    for url in spec.target.all_urls():
        if url not in targets:
            targets.append(url)
    return targets
