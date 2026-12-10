#!/usr/bin/env python3
"""重建 KunKun 三模式加密设备配置。

默认读取：
- js/AndroidDataEncode.json
- js/iPhoneDataEncode.json
- /Users/crymang/Works/catFen/realData/qqxlsx/*.xlsx

默认输出：
- js/DeviceDataEncode.json

常用命令：
    uv run python tools/build_device_config.py
    uv run python tools/build_device_config.py --summary
    uv run python tools/build_device_config.py --output /tmp/DeviceDataEncode.json --summary
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.configs import (  # noqa: E402
    ANDROID_DEVICE_DATA_FILE,
    DEVICE_CONFIG_DATA_FILE,
    IPHONE_DEVICE_DATA_FILE,
    QQ_XLSX_PATH,
)
from libs import device_config  # noqa: E402


def _default_path(relative: str) -> Path:
    return PROJECT_ROOT / relative


def _structure_summary(config: dict) -> dict:
    modes = config.get("modes", {})
    summary = {
        "schemaVersion": config.get("schemaVersion"),
        "modes": {},
    }
    for mode, pool in modes.items():
        mode_summary = {}
        for group, devices in pool.items():
            first_device = devices[0] if devices else {}
            mode_summary[group] = {
                "count": len(devices),
                "fields": list(first_device.keys()),
                "sample": first_device,
            }
        summary["modes"][mode] = mode_summary
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="重建 KunKun 三模式加密设备配置")
    parser.add_argument(
        "--android",
        type=Path,
        default=_default_path(f"js/{ANDROID_DEVICE_DATA_FILE}"),
        help="旧版 Android 微信设备加密文件路径",
    )
    parser.add_argument(
        "--iphone",
        type=Path,
        default=_default_path(f"js/{IPHONE_DEVICE_DATA_FILE}"),
        help="旧版 iPhone 微信设备加密文件路径",
    )
    parser.add_argument(
        "--qq-dir",
        type=Path,
        default=QQ_XLSX_PATH,
        help="QQ xlsx 数据目录，表格列名需包含 访客UA 或 User-Agent",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=_default_path(f"js/{DEVICE_CONFIG_DATA_FILE}"),
        help="输出的统一三模式加密设备配置路径",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="生成后打印结构、数量和每组样例；注意会展示解密后的样例 UA",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = device_config.generate_unified_device_config_file(
        android_file=args.android,
        iphone_file=args.iphone,
        qq_data_dir=args.qq_dir,
        output_file=args.output,
    )
    counts = {
        mode: {group: len(devices) for group, devices in pool.items()}
        for mode, pool in config["modes"].items()
    }
    print(f"已生成统一设备配置: {args.output}")
    print(json.dumps({"counts": counts}, ensure_ascii=False, indent=2))
    if args.summary:
        print(json.dumps(_structure_summary(config), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
