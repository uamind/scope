#!/usr/bin/env python3
"""从 docs/realData/*.xlsx 生成统一三模式设备配置。"""

from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.configs import DEVICE_CONFIG_DATA_FILE  # noqa: E402
from libs import jsonToEn  # noqa: E402
from libs.device_config import (  # noqa: E402
    DEVICE_CONFIG_SCHEMA_VERSION,
    is_browser_user_agent,
    is_qq_user_agent,
    is_wechat_user_agent,
    make_browser_device,
    normalize_device_record,
    read_xlsx_rows,
)
from libs.device_manager import (  # noqa: E402
    DeviceGroup,
    apply_version_ratio,
)
from libs.logtools import logger  # noqa: E402

DEFAULT_MEDIA_TYPE = "maybe;maybe;maybe;maybe;maybe;maybe;probably;maybe;maybe;maybe;"

GPU_PROFILES = {
    "ios": {
        "vendor": "Apple Inc.",
        "renderer": "Apple GPU",
        "angleRenderer": "WebKit WebGL",
        "webkitVendor": "WebKit",
        "webglVersion": "WebGL 1.0",
        "glslVersion": "WebGL GLSL ES 1.0 (1.0)",
        "maxTextureSize": 16384,
        "pixelRatio": 3.0,
        "colorDepth": 24,
        "cpu": 6,
    },
    "android": {
        "vendor": "Qualcomm",
        "renderer": "Adreno (TM) 650",
        "angleRenderer": "WebKit WebGL",
        "webkitVendor": "WebKit",
        "webglVersion": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
        "glslVersion": "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
        "maxTextureSize": 4096,
        "pixelRatio": 2.75,
        "colorDepth": 24,
        "cpu": 6,
    },
    "desktop": {
        "vendor": "Google Inc. (Intel)",
        "renderer": "ANGLE (Intel, Intel(R) UHD Graphics Direct3D11 vs_5_0 ps_5_0)",
        "angleRenderer": "ANGLE WebGL",
        "webkitVendor": "Google Inc.",
        "webglVersion": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
        "glslVersion": "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
        "maxTextureSize": 16384,
        "pixelRatio": 1.0,
        "colorDepth": 24,
        "cpu": 8,
    },
}


def _cell(row: list[str], headers: dict[str, int], name: str) -> str:
    index = headers.get(name)
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


def _ua_environment(user_agent: str) -> str:
    match = re.search(r"Mozilla/5\.0 \(([^)]*)\)", user_agent)
    return match.group(1) if match else ""


def _ua_version(user_agent: str, fallback: str) -> str:
    if fallback:
        return fallback
    match = re.search(r"Android\s+([\w.]+)", user_agent)
    if match:
        return match.group(1)
    match = re.search(r"(?:CPU(?: iPhone)? OS|iPhone OS)\s+([\d_]+)", user_agent)
    if match:
        return match.group(1).replace("_", ".")
    match = re.search(r"OpenHarmony\s+([\w.]+)", user_agent)
    if match:
        return match.group(1)
    match = re.search(r"Windows NT\s+([\w.]+)", user_agent)
    if match:
        return match.group(1)
    return ""


def _is_ios(user_agent: str, system: str) -> bool:
    return system == "iOS" or any(
        token in user_agent for token in ("iPhone", "iPad", "iPod")
    )


def _platform(user_agent: str, system: str) -> str:
    if _is_ios(user_agent, system):
        return "iPad" if "iPad" in user_agent else "iPhone"
    if system in {"Windows", "macOS"}:
        return "Win32" if system == "Windows" else "MacIntel"
    return "Linux aarch64"


def _size_profile(user_agent: str, system: str) -> tuple[int, int]:
    if _is_ios(user_agent, system):
        return (820, 1180) if "iPad" in user_agent else (390, 844)
    if system in {"Windows", "macOS"}:
        return 1366, 768
    return 393, 873


def _gpu_profile(system: str, user_agent: str) -> dict[str, Any]:
    if _is_ios(user_agent, system):
        return copy.deepcopy(GPU_PROFILES["ios"])
    if system in {"Windows", "macOS"}:
        return copy.deepcopy(GPU_PROFILES["desktop"])
    return copy.deepcopy(GPU_PROFILES["android"])


def _browser_name(user_agent: str) -> str:
    if is_wechat_user_agent(user_agent):
        return "MicroMessenger"
    if is_qq_user_agent(user_agent):
        return "QQ"
    if "Edg/" in user_agent:
        return "Edge"
    if "Firefox/" in user_agent or "FxiOS/" in user_agent:
        return "Firefox"
    if "CriOS/" in user_agent or "Chrome/" in user_agent:
        return "Chrome"
    if "Safari/" in user_agent:
        return "Safari"
    return "Browser"


def _mode_for_ua(user_agent: str) -> str:
    if is_qq_user_agent(user_agent):
        return "qq"
    if is_wechat_user_agent(user_agent):
        return "wechat"
    return "browser"


def _row_to_device(row: list[str], headers: dict[str, int]) -> dict[str, Any]:
    ua = _cell(row, headers, "访客UA") or _cell(row, headers, "User-Agent")
    system = _cell(row, headers, "系统类型") or "Unknown"
    width, height = _size_profile(ua, system)
    record: dict[str, Any] = {
        "userAgent": ua,
        "version": _ua_version(ua, _cell(row, headers, "系统版本")),
        "platform": _platform(ua, system),
        "width": width,
        "height": height,
        "environment": _ua_environment(ua),
        "system": system,
        "browser": _browser_name(ua),
        "mediaType": DEFAULT_MEDIA_TYPE,
        "isIncognito": False,
    }
    record.update(_gpu_profile(system, ua))
    return record


def _group_for_device(device: dict[str, Any]) -> str:
    ua = str(device.get("userAgent") or "")
    platform = str(device.get("platform") or "")
    system = str(device.get("system") or "")
    if (
        system == "iOS"
        or platform in {"iPhone", "iPad"}
        or any(token in ua for token in ("iPhone", "iPad", "iPod"))
    ):
        return "iphone"
    return "android"


def _stats_template() -> dict[str, Any]:
    return {
        "rawRows": 0,
        "withUserAgent": 0,
        "includedRows": 0,
        "deduplicatedRows": 0,
        "excluded": Counter(),
        "rawByStatus": Counter(),
        "rawByDeviceType": Counter(),
        "rawBySystem": Counter(),
        "includedBySystem": Counter(),
        "includedByDeviceType": Counter(),
        "includedByMode": Counter(),
        "deduplicatedBySystem": Counter(),
        "deduplicatedByMode": Counter(),
        "deduplicatedByModeGroup": defaultdict(Counter),
        "files": {},
    }


def _serializable_stats(stats: dict[str, Any]) -> dict[str, Any]:
    result = dict(stats)
    for key, value in list(result.items()):
        if isinstance(value, Counter):
            result[key] = dict(value)
        elif isinstance(value, defaultdict):
            result[key] = {name: dict(counter) for name, counter in value.items()}
    return result


def build_config(realdata_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    stats = _stats_template()
    devices_by_mode = {"wechat": [], "browser": [], "qq": []}
    seen_user_agents: set[str] = set()

    for xlsx_path in sorted(realdata_dir.glob("*.xlsx")):
        rows = list(read_xlsx_rows(xlsx_path))
        if not rows:
            stats["files"][xlsx_path.name] = {
                "rows": 0,
                "included": 0,
                "deduplicated": 0,
            }
            continue
        headers = {str(header).strip(): i for i, header in enumerate(rows[0])}
        file_rows = file_included = file_deduped = 0
        for row in rows[1:]:
            stats["rawRows"] += 1
            file_rows += 1
            ua = _cell(row, headers, "访客UA") or _cell(row, headers, "User-Agent")
            status = _cell(row, headers, "状态")
            device_type = _cell(row, headers, "设备类型") or "(空)"
            system = _cell(row, headers, "系统类型") or "Unknown"
            abnormal = _cell(row, headers, "是否异常设备")
            simulator = _cell(row, headers, "是否模拟器")
            stats["rawByStatus"][status or "(空)"] += 1
            stats["rawByDeviceType"][device_type] += 1
            stats["rawBySystem"][system] += 1
            if not ua:
                stats["excluded"]["emptyUserAgent"] += 1
                continue
            stats["withUserAgent"] += 1
            if status == "无效":
                stats["excluded"]["invalidStatus"] += 1
                continue
            if abnormal == "是":
                stats["excluded"]["abnormalDevice"] += 1
                continue
            if simulator == "是":
                stats["excluded"]["simulator"] += 1
                continue
            stats["includedRows"] += 1
            file_included += 1
            stats["includedBySystem"][system] += 1
            stats["includedByDeviceType"][device_type] += 1
            mode = _mode_for_ua(ua)
            stats["includedByMode"][mode] += 1
            if ua in seen_user_agents:
                stats["excluded"]["duplicateUserAgent"] += 1
                continue
            seen_user_agents.add(ua)
            device = normalize_device_record(_row_to_device(row, headers), mode=mode)
            if mode == "browser":
                if not is_browser_user_agent(ua):
                    stats["excluded"]["nonBrowserInBrowserMode"] += 1
                    continue
                device = make_browser_device(device)
            devices_by_mode[mode].append(device)
            stats["deduplicatedRows"] += 1
            file_deduped += 1
            stats["deduplicatedBySystem"][system] += 1
            stats["deduplicatedByMode"][mode] += 1
            stats["deduplicatedByModeGroup"][mode][_group_for_device(device)] += 1
        stats["files"][xlsx_path.name] = {
            "rows": file_rows,
            "included": file_included,
            "deduplicated": file_deduped,
        }

    config = {
        "schemaVersion": DEVICE_CONFIG_SCHEMA_VERSION,
        "modes": {
            mode: {"android": [], "iphone": []} for mode in ("wechat", "browser", "qq")
        },
    }
    for mode, devices in devices_by_mode.items():
        for device in devices:
            config["modes"][mode][_group_for_device(device)].append(device)
    return config, _serializable_stats(stats)


def _empty_mode_pool() -> dict[str, list[dict[str, Any]]]:
    return {"android": [], "iphone": []}


def load_existing_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {
            "schemaVersion": DEVICE_CONFIG_SCHEMA_VERSION,
            "modes": {mode: _empty_mode_pool() for mode in ("wechat", "browser", "qq")},
        }
    try:
        return jsonToEn.unCode(str(path))
    except Exception:
        return json.loads(path.read_text(encoding="utf-8"))


def merge_missing_mode_groups(
    imported_config: dict[str, Any], existing_config: dict[str, Any]
) -> dict[str, Any]:
    result = copy.deepcopy(imported_config)
    result.setdefault("schemaVersion", DEVICE_CONFIG_SCHEMA_VERSION)
    result.setdefault("modes", {})
    existing_modes = existing_config.get("modes", {})
    for mode in ("wechat", "browser", "qq"):
        mode_pool = result["modes"].setdefault(mode, _empty_mode_pool())
        existing_pool = existing_modes.get(mode, {})
        for group in ("android", "iphone"):
            mode_pool.setdefault(group, [])
            if mode_pool[group]:
                continue
            existing_devices = existing_pool.get(group, [])
            if existing_devices:
                mode_pool[group] = copy.deepcopy(existing_devices)
    return result


def bake_wechat_versions(config: dict[str, Any]) -> dict[str, Any]:
    ratios: dict[DeviceGroup, dict[str, float]] = {
        "android": {},
        "iphone": {},
    }
    baked, _applied = apply_version_ratio(config, "wechat", ratios)
    return baked


def write_outputs(
    config: dict[str, Any],
    stats: dict[str, Any],
    output_encode: Path,
    output_decode: Path,
    stats_output: Path,
    backup_old: bool,
) -> None:
    if backup_old:
        old_encode = output_encode.with_name("old" + output_encode.name)
        old_decode = output_decode.with_name("old" + output_decode.name)
        if output_encode.exists():
            shutil.copy2(output_encode, old_encode)
        if output_decode.exists():
            shutil.copy2(output_decode, old_decode)
    output_decode.write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    jsonToEn.enCode(str(output_encode), config)
    stats_output.parent.mkdir(parents=True, exist_ok=True)
    stats_output.write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="从 docs/realData 生成 DeviceDataEncode/Decode"
    )
    parser.add_argument(
        "--input", type=Path, default=PROJECT_ROOT / "docs" / "realData"
    )
    parser.add_argument(
        "--output-encode",
        type=Path,
        default=PROJECT_ROOT / "js" / DEVICE_CONFIG_DATA_FILE,
    )
    parser.add_argument(
        "--output-decode",
        type=Path,
        default=PROJECT_ROOT / "js" / "DeviceDataDecode.json",
    )
    parser.add_argument(
        "--stats-output",
        type=Path,
        default=PROJECT_ROOT / "docs" / "realData" / "deviceData_stats.json",
    )
    parser.add_argument("--no-backup-old", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config, stats = build_config(args.input)
    config = merge_missing_mode_groups(config, load_existing_config(args.output_decode))
    config = bake_wechat_versions(config)
    write_outputs(
        config=config,
        stats=stats,
        output_encode=args.output_encode,
        output_decode=args.output_decode,
        stats_output=args.stats_output,
        backup_old=not args.no_backup_old,
    )
    logger.info("已生成设备配置: {}", args.output_encode)
    logger.info("已生成解码配置: {}", args.output_decode)
    logger.info("已生成统计文件: {}", args.stats_output)
    logger.info("设备统计: {}", json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
