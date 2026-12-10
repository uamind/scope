from __future__ import annotations

import copy
import hashlib
import json
import random
import re
import secrets
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from libs import jsonToEn

DeviceMode = Literal["wechat", "qq", "soul"]
DeviceGroup = Literal["android", "iphone"]
RevSummary = dict[str, Any]

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DECODE_FILE = PROJECT_ROOT / "js" / "DeviceDataDecode.json"
DEFAULT_ENCODE_FILE = PROJECT_ROOT / "js" / "DeviceDataDecode.json"

_MODE_LABELS: dict[DeviceMode, str] = {"wechat": "微信", "qq": "QQ", "soul": "Soul"}
_GROUP_LABELS: dict[DeviceGroup, str] = {"android": "Android", "iphone": "iPhone"}

_WECHAT_RE = re.compile(r"MicroMessenger/([^\s]+)")
_QQ_RE = re.compile(r"\bQQ/([^\s]+)")
_MQQ_RE = re.compile(r"MQQBrowser/([^\s]+)")
_SOUL_RE = re.compile(r"SoulApp/([^\s/]+)")
_SOUL_IOS_RE = re.compile(r"SoulBegin-iOS-([^\s-]+)")
_REV_RE = re.compile(r"(?<!\S)REV/([^\s]+)")


def load_decoded_device_config(
    path: str | Path = DEFAULT_DECODE_FILE,
) -> dict[str, Any]:
    """读取明文设备配置。"""
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8"))


def load_device_config(path: str | Path = DEFAULT_ENCODE_FILE) -> dict[str, Any]:
    """读取设备配置（明文 JSON）。"""
    return load_decoded_device_config(path)


def write_decoded_device_config(
    data: dict[str, Any], path: str | Path = DEFAULT_DECODE_FILE
) -> None:
    """写入明文设备配置。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def write_encoded_device_config(
    data: dict[str, Any], path: str | Path = DEFAULT_ENCODE_FILE
) -> bool:
    """写入加密设备配置。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return bool(jsonToEn.enCode(str(path), data))


def extract_mode_version(user_agent: str, mode: DeviceMode) -> str:
    """从 UA 中提取微信、QQ 或 Soul 版本字符串。"""
    ua = str(user_agent or "")
    if mode == "wechat":
        match = _WECHAT_RE.search(ua)
        return match.group(1) if match else ""
    if mode == "soul":
        match = _SOUL_RE.search(ua) or _SOUL_IOS_RE.search(ua)
        return match.group(1) if match else ""
    match = _QQ_RE.search(ua) or _MQQ_RE.search(ua)
    return match.group(1) if match else ""


def replace_mode_version(user_agent: str, mode: DeviceMode, target_version: str) -> str:
    """替换 UA 中的微信、QQ 或 Soul 版本，保留其它设备信息不变。"""
    ua = str(user_agent or "")
    target_version = str(target_version or "").strip()
    if not target_version:
        return ua
    if mode == "wechat":
        return _WECHAT_RE.sub(f"MicroMessenger/{target_version}", ua, count=1)
    if mode == "soul":
        if _SOUL_RE.search(ua):
            return _SOUL_RE.sub(f"SoulApp/{target_version}", ua, count=1)
        if _SOUL_IOS_RE.search(ua):
            return _SOUL_IOS_RE.sub(f"SoulBegin-iOS-{target_version}", ua, count=1)
        return ua
    if _QQ_RE.search(ua):
        return _QQ_RE.sub(f"QQ/{target_version}", ua, count=1)
    return _MQQ_RE.sub(f"MQQBrowser/{target_version}", ua, count=1)


def list_versions(
    data: dict[str, Any], mode: DeviceMode, group: DeviceGroup | None = None
) -> dict[str, int]:
    """统计指定模式/设备组中的版本列表。"""
    groups: tuple[DeviceGroup, ...]
    groups = (group,) if group else ("android", "iphone")
    counter: Counter[str] = Counter()
    for group_name in groups:
        for device in data.get("modes", {}).get(mode, {}).get(group_name, []):
            version = extract_mode_version(str(device.get("userAgent") or ""), mode)
            if version:
                counter[version] += 1
    return dict(sorted(counter.items()))


def _version_sort_key(version: str) -> tuple[list[int], str]:
    number_part = version.split("(", 1)[0]
    numbers = [int(item) for item in re.findall(r"\d+", number_part)]
    return numbers, version


def sorted_versions(version_counts: dict[str, int]) -> list[str]:
    """按版本号升序输出版本列表。"""
    return sorted(version_counts, key=_version_sort_key)


def apply_version_replacement(
    data: dict[str, Any],
    mode: DeviceMode,
    replacements: dict[DeviceGroup, str],
    source_versions: dict[DeviceGroup, str] | None = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """将指定模式中选中的 Android/iPhone UA 版本替换为目标版本。"""
    result = copy.deepcopy(data)
    counts: dict[str, int] = {"android": 0, "iphone": 0}
    mode_data = result.setdefault("modes", {}).setdefault(mode, {})
    for group, target_version in replacements.items():
        target_version = str(target_version or "").strip()
        if not target_version:
            continue
        source_version = str((source_versions or {}).get(group) or "").strip()
        devices = mode_data.get(group, [])
        for device in devices:
            ua = str(device.get("userAgent") or "")
            if source_version and extract_mode_version(ua, mode) != source_version:
                continue
            new_ua = replace_mode_version(ua, mode, target_version)
            if new_ua != ua:
                device["userAgent"] = new_ua
                counts[group] += 1
    return result, counts


def quantize_ratio(total: int, ratio: dict[str, float]) -> dict[str, int]:
    """把比例按设备总数严格定量为各版本数量。

    先按权重归一化乘以总数得到名义份额，向下取整后用最大余数法补足差额，
    确保各版本数量之和恰好等于 total，不做逐台概率随机。
    """
    total = max(0, int(total))
    items = [(token, float(weight)) for token, weight in ratio.items() if weight > 0]
    if total == 0 or not items:
        return {}
    weight_sum = sum(weight for _, weight in items)
    if weight_sum <= 0:
        return {}
    shares = [(token, total * weight / weight_sum) for token, weight in items]
    counts = {token: int(share) for token, share in shares}
    remainder = total - sum(counts.values())
    if remainder > 0:
        leftovers = sorted(
            shares, key=lambda item: item[1] - int(item[1]), reverse=True
        )
        for index in range(remainder):
            token = leftovers[index % len(leftovers)][0]
            counts[token] += 1
    return counts


def apply_version_ratio(
    data: dict[str, Any],
    mode: DeviceMode,
    ratios: dict[DeviceGroup, dict[str, float]],
) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """按比例严格定量重写指定模式各设备组的版本 token。

    每个设备组内：按组内设备总数和比例算出各版本数量，随机打散后逐台写入对应版本，
    其余 UA 片段（机型、网络类型等）保持不变。返回处理后的数据与各组实际写入统计。
    """
    result = copy.deepcopy(data)
    applied: dict[str, dict[str, int]] = {"android": {}, "iphone": {}}
    mode_data = result.setdefault("modes", {}).setdefault(mode, {})
    for group in ("android", "iphone"):
        ratio = {
            str(token).strip(): float(weight)
            for token, weight in (ratios.get(group) or {}).items()
            if str(token).strip() and float(weight) > 0
        }
        devices = mode_data.get(group, [])
        if not ratio or not devices:
            continue
        counts = quantize_ratio(len(devices), ratio)
        version_slots: list[str] = []
        for token, count in counts.items():
            version_slots.extend([token] * count)
        random.shuffle(version_slots)
        for device, target_version in zip(devices, version_slots):
            ua = str(device.get("userAgent") or "")
            new_ua = replace_mode_version(ua, mode, target_version)
            if new_ua != ua:
                device["userAgent"] = new_ua
        applied[group] = counts
    return result, applied


def _generate_unique_rev(used_revs: set[str]) -> str:
    """生成微信 Android UA 使用的唯一 REV token。"""
    while True:
        rev = secrets.token_hex(20)
        if rev not in used_revs:
            used_revs.add(rev)
            return rev


def _replace_rev(user_agent: str, rev: str) -> str:
    """替换已有 REV，若缺失则插入到 MicroMessenger 片段之前。"""
    ua = str(user_agent or "")
    if _REV_RE.search(ua):
        return _REV_RE.sub(f"REV/{rev}", ua, count=1)
    if _WECHAT_RE.search(ua):
        return _WECHAT_RE.sub(f"REV/{rev} \\g<0>", ua, count=1)
    return ua


def _remove_rev(user_agent: str) -> str:
    """删除非微信 Android 设备 UA 中不应存在的 REV token。"""
    return " ".join(_REV_RE.sub("", str(user_agent or "")).split())


def _rev_value(user_agent: str) -> str:
    """提取 UA 中的 REV token。"""
    match = _REV_RE.search(str(user_agent or ""))
    return match.group(1) if match else ""


def _is_valid_rev(rev: str) -> bool:
    """判断 REV 是否为 40 位 hex token。"""
    return bool(re.fullmatch(r"[0-9a-fA-F]{40}", rev))


def _duplicate_count(values: list[str]) -> int:
    """统计列表内重复项数量。"""
    return sum(count - 1 for count in Counter(values).values() if count > 1)


def _deduplicate_ua(user_agent: str, mode: str, group: str, index: int) -> str:
    """为仍然重复的 UA 注入稳定随机标识，避免烘焙导出后 UA 完全重复。"""
    ua = str(user_agent or "")
    salt = f"{mode}:{group}:{index}:{ua}"
    digest = hashlib.sha1(salt.encode()).hexdigest()[:12]
    if mode == "wechat" and group == "iphone":
        if " MMWEBID/" in ua:
            return re.sub(r" MMWEBID/[^\s]+", f" MMWEBID/{digest}", ua, count=1)
        if " MicroMessenger/" in ua:
            return ua.replace(
                " MicroMessenger/", f" MMWEBID/{digest} MicroMessenger/", 1
            )
    return f"{ua} KUNKUNID/{digest}"


def _ensure_unique_user_agents(
    devices: list[dict[str, Any]], mode: str, group: str
) -> int:
    """确保指定设备组内 UA 无重复，返回改写数量。"""
    seen: set[str] = set()
    rewritten = 0
    for index, device in enumerate(devices):
        ua = str(device.get("userAgent") or "")
        if ua not in seen:
            seen.add(ua)
            continue
        new_ua = _deduplicate_ua(ua, mode, group, index)
        while new_ua in seen:
            index += 1
            new_ua = _deduplicate_ua(ua, mode, group, index)
        device["userAgent"] = new_ua
        seen.add(new_ua)
        rewritten += 1
    return rewritten


def _ensure_unique_wechat_android_rev(
    devices: list[dict[str, Any]], used_revs: set[str]
) -> dict[str, int]:
    """确保微信 Android 设备 UA 中 REV 存在且唯一。"""
    stats = {"rev_added": 0, "rev_regenerated": 0}
    for device in devices:
        ua = str(device.get("userAgent") or "")
        current_rev = _rev_value(ua)
        if current_rev and _is_valid_rev(current_rev) and current_rev not in used_revs:
            used_revs.add(current_rev)
            continue
        new_rev = _generate_unique_rev(used_revs)
        device["userAgent"] = _replace_rev(ua, new_rev)
        if current_rev:
            stats["rev_regenerated"] += 1
        else:
            stats["rev_added"] += 1
    return stats


def _new_summary_entry() -> dict[str, int]:
    """创建 REV/UA 处理统计。"""
    return {
        "rev_added": 0,
        "rev_regenerated": 0,
        "rev_removed": 0,
        "ua_regenerated": 0,
        "ua_duplicates_remaining": 0,
        "rev_duplicates_remaining": 0,
    }


def _normalize_non_wechat_rev_values(
    modes_data: dict[str, Any], mode: str
) -> dict[str, dict[str, int]]:
    """删除非微信设备池 REV 并确保组内 UA 不重复。"""
    mode_summary = {"android": _new_summary_entry(), "iphone": _new_summary_entry()}
    mode_data = modes_data.setdefault(mode, {})
    for group in ("android", "iphone"):
        devices = [
            device for device in mode_data.get(group, []) if isinstance(device, dict)
        ]
        for device in devices:
            ua = str(device.get("userAgent") or "")
            if _rev_value(ua):
                device["userAgent"] = _remove_rev(ua)
                mode_summary[group]["rev_removed"] += 1
        mode_summary[group]["ua_regenerated"] = _ensure_unique_user_agents(
            devices, mode, group
        )
        uas = [str(device.get("userAgent") or "") for device in devices]
        revs = [rev for ua in uas if (rev := _rev_value(ua))]
        mode_summary[group]["ua_duplicates_remaining"] = _duplicate_count(uas)
        mode_summary[group]["rev_duplicates_remaining"] = _duplicate_count(revs)
    return mode_summary


def normalize_wechat_rev_values(
    data: dict[str, Any],
) -> tuple[dict[str, Any], RevSummary]:
    """规范烘焙设备库中的 REV 与 UA，避免导出后出现重复。

    REV 是微信 Android UA 的设备标识：微信 Android 中缺失或重复的 REV 会随机生成
    40 位 hex token；微信 iPhone、browser、qq 设备池不会新增 REV，误带 REV 会被删除。
    所有模式/设备组都会做组内 UA 去重，函数返回新数据与每组处理统计。
    """
    result = copy.deepcopy(data)
    summary: RevSummary = {
        "wechat": {"android": _new_summary_entry(), "iphone": _new_summary_entry()},
        "browser": {},
        "qq": {},
    }
    modes_data = result.setdefault("modes", {})
    wechat_data = modes_data.setdefault("wechat", {})
    android_devices = [
        device for device in wechat_data.get("android", []) if isinstance(device, dict)
    ]
    android_stats = _ensure_unique_wechat_android_rev(android_devices, set())
    summary["wechat"]["android"].update(android_stats)
    iphone_devices = [
        device for device in wechat_data.get("iphone", []) if isinstance(device, dict)
    ]
    for device in iphone_devices:
        ua = str(device.get("userAgent") or "")
        if _rev_value(ua):
            device["userAgent"] = _remove_rev(ua)
            summary["wechat"]["iphone"]["rev_removed"] += 1
    summary["wechat"]["android"]["ua_regenerated"] = _ensure_unique_user_agents(
        android_devices, "wechat", "android"
    )
    summary["wechat"]["iphone"]["ua_regenerated"] = _ensure_unique_user_agents(
        iphone_devices, "wechat", "iphone"
    )
    for group, devices in (("android", android_devices), ("iphone", iphone_devices)):
        uas = [str(device.get("userAgent") or "") for device in devices]
        revs = [rev for ua in uas if (rev := _rev_value(ua))]
        summary["wechat"][group]["ua_duplicates_remaining"] = _duplicate_count(uas)
        summary["wechat"][group]["rev_duplicates_remaining"] = _duplicate_count(revs)

    for mode in ("browser", "qq", "soul"):
        summary[mode] = _normalize_non_wechat_rev_values(modes_data, mode)

    summary["android"] = summary["wechat"]["android"]
    summary["iphone"] = summary["wechat"]["iphone"]
    return result, summary


def export_device_config(
    data: dict[str, Any], encode_path: str | Path = DEFAULT_ENCODE_FILE
) -> None:
    """导出处理后的设备文件（明文 JSON）。"""
    write_decoded_device_config(data, encode_path)


def build_summary(data: dict[str, Any]) -> str:
    """生成人类可读的设备版本统计。"""
    lines: list[str] = []
    for mode in ("wechat", "qq", "soul"):
        lines.append(f"{_MODE_LABELS[mode]}版本统计")
        for group in ("android", "iphone"):
            counts = list_versions(data, mode, group)
            total = sum(counts.values())
            versions = ", ".join(
                f"{version}({count})" for version, count in counts.items()
            )
            lines.append(f"  {_GROUP_LABELS[group]}: {total} 条 | {versions}")
    return "\n".join(lines)
