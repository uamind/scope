#!/usr/bin/env python3
"""从 Soul 访问日志 CSV 提取并清洗真实设备，烘焙注入 DeviceDataDecode.json。

默认数据源：
    /Users/crymang/Downloads/访问日志_20261019_225254.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_CSV_PATH = Path("/Users/crymang/Downloads/访问日志_20261019_225254.csv")
ROOT_DECODE_JSON = PROJECT_ROOT / "DeviceDataDecode.json"
JS_DECODE_JSON = PROJECT_ROOT / "js" / "DeviceDataDecode.json"


def get_android_gpu(model_str: str) -> tuple[str, str]:
    """根据主流 Android 机型型号匹配对应的 GPU 供应商与渲染器。"""
    model = model_str.upper()
    if any(k in model for k in ["23127PN0CC", "2410DPN6CC", "24129PN74C", "23116PN5BC"]):
        # 小米 14 / 15 系列 (骁龙 8 Gen3 / Gen4)
        return "Qualcomm", "Adreno (TM) 750"
    if any(k in model for k in ["23113RKC6C", "PHK110", "V2241A", "2211133C"]):
        # Redmi K70 Pro / 一加 11 / vivo X90 Pro+ / 小米 13 (骁龙 8 Gen2)
        return "Qualcomm", "Adreno (TM) 740"
    if any(k in model for k in ["24117RK2CC", "2407FRK8EC"]):
        # Redmi K70 至尊版 / K70E (天玑 9300+ / 8300-Ultra)
        return "ARM", "Mali-G720 MC12"
    if any(k in model for k in ["PKB110", "PJD110"]):
        # 一加 Ace 3V (骁龙 7+ Gen3)
        return "Qualcomm", "Adreno (TM) 732"
    if any(k in model for k in ["ALN-AL", "NAM-AL", "TET-AN", "LGN-AN"]):
        # 华为 Mate 60 系列 / 荣耀
        return "HUAWEI", "Maleoon 910"
    if any(k in model for k in ["V230", "V22", "V21"]):
        # vivo / iQOO 系列
        return "Qualcomm", "Adreno (TM) 740"
    return "Qualcomm", "Adreno (TM) 740"


def parse_soul_devices_from_csv(
    csv_path: str | Path,
    android_limit: int = 400,
    iphone_limit: int = 250,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从 CSV 解析并去重提取 Android 与 iOS Soul 设备。"""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Soul CSV 文件不存在: {csv_path}")

    android_candidates: list[dict[str, Any]] = []
    ios_candidates: list[dict[str, Any]] = []
    seen_android_uas: set[str] = set()
    seen_ios_uas: set[str] = set()

    with csv_path.open("r", encoding="utf-8-sig") as file_obj:
        reader = csv.DictReader(file_obj)
        for row in reader:
            ua = str(row.get("UA") or "").strip()
            if not ua:
                continue

            # Android Soul 设备
            if "SoulApp" in ua and ua not in seen_android_uas:
                seen_android_uas.add(ua)
                m_ver = re.search(r"Android ([0-9.]+);", ua)
                version = m_ver.group(1) if m_ver else "14"

                m_model = re.search(r"Android [0-9.]+;\s*([^;]+?)\s*Build/", ua)
                model_str = m_model.group(1).strip() if m_model else "23113RKC6C"

                m_env = re.search(r"\((Linux;[^)]+)\)", ua)
                environment = (
                    m_env.group(1)
                    if m_env
                    else f"Linux; Android {version}; {model_str} Build/BP2A.250605.031.A3; wv"
                )

                vendor, renderer = get_android_gpu(model_str)
                device = {
                    "userAgent": ua,
                    "version": version,
                    "platform": "Linux aarch64",
                    "width": 393,
                    "height": 873,
                    "environment": environment,
                    "system": "Android",
                    "browser": "SoulApp",
                    "mediaType": "maybe;maybe;maybe;maybe;maybe;maybe;probably;maybe;maybe;maybe;",
                    "isIncognito": False,
                    "vendor": vendor,
                    "renderer": renderer,
                    "angleRenderer": "WebKit WebGL",
                    "webkitVendor": "WebKit",
                    "webglVersion": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
                    "glslVersion": "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
                    "maxTextureSize": 8192,
                    "pixelRatio": 3.0,
                    "colorDepth": 24,
                    "cpu": 8,
                }
                android_candidates.append(device)

            # iOS Soul 设备
            elif "SoulBegin" in ua and ua not in seen_ios_uas:
                seen_ios_uas.add(ua)
                m_ver = re.search(r"CPU iPhone OS ([0-9_]+) like", ua)
                raw_ver = m_ver.group(1) if m_ver else "18_7"
                version = raw_ver.replace("_", ".")

                m_env = re.search(r"\((iPhone;[^)]+)\)", ua)
                environment = (
                    m_env.group(1)
                    if m_env
                    else f"iPhone; CPU iPhone OS {raw_ver} like Mac OS X"
                )

                # 初始将网络标记规范为 WIFI，任务运行时动态切换
                norm_ua = re.sub(
                    r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)",
                    r"\g<1>WIFI\g<2>",
                    ua,
                )

                device = {
                    "userAgent": norm_ua,
                    "version": version,
                    "platform": "iPhone",
                    "width": 390,
                    "height": 844,
                    "environment": environment,
                    "system": "iOS",
                    "browser": "SoulApp",
                    "mediaType": "maybe;maybe;maybe;maybe;maybe;maybe;probably;maybe;maybe;maybe;",
                    "isIncognito": False,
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
                }
                ios_candidates.append(device)

    return android_candidates[:android_limit], ios_candidates[:iphone_limit]


def inject_soul_devices_to_config(
    android_devices: list[dict[str, Any]],
    ios_devices: list[dict[str, Any]],
    target_files: list[Path],
) -> None:
    """将清洗出的 Soul 设备池注入指定的 DeviceDataDecode.json 文件中。"""
    for file_path in target_files:
        if not file_path.exists():
            continue
        data = json.loads(file_path.read_text(encoding="utf-8"))
        modes = data.setdefault("modes", {})
        modes["soul"] = {
            "android": android_devices,
            "iphone": ios_devices,
        }
        file_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"成功注入 Soul 设备池至: {file_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="从 Soul 访问日志 CSV 提取并烘焙 Soul 设备池")
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help="Soul 访问日志 CSV 文件路径",
    )
    parser.add_argument(
        "--android-limit",
        type=int,
        default=400,
        help="Android Soul 设备数量上限（默认 400）",
    )
    parser.add_argument(
        "--iphone-limit",
        type=int,
        default=250,
        help="iPhone Soul 设备数量上限（默认 250）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅解析统计，不写入 DeviceDataDecode.json",
    )
    args = parser.parse_args()

    android_devices, ios_devices = parse_soul_devices_from_csv(
        args.csv,
        android_limit=args.android_limit,
        iphone_limit=args.iphone_limit,
    )

    print("=== Soul 设备解析统计 ===")
    print(f"Android 设备数: {len(android_devices)}")
    print(f"iPhone  设备数: {len(ios_devices)}")

    # 统计 Android 机型分布
    models = Counter(
        d.get("environment", "").split("Android")[1].split("Build")[0].replace(";", "").strip()
        for d in android_devices
        if "Android" in d.get("environment", "")
    )
    print("\nAndroid 主要机型 Top 5:")
    for model, count in models.most_common(5):
        print(f"  - {model}: {count} 台")

    if not args.dry_run:
        inject_soul_devices_to_config(
            android_devices,
            ios_devices,
            [ROOT_DECODE_JSON, JS_DECODE_JSON],
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
