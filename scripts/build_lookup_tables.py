#!/usr/bin/env python3
"""四张查表生成器：sdk_map / density_buckets / soc_gpu / build_prefix_family（S3b）。

背景（t10 验收 F2）：这四张表没有落盘，Registries.missing() 列出 4 张缺失，导致真实库上
「DPR 密度桶、SoC↔GPU、Build 前缀族、SDK 登记」四条不变量整体跳过——最硬的四条约束在
真实数据上变成空转。本脚本把它们落成 specs/ 下的单一真相，并把出处写进每张表的 _meta。

口径（逐条对应任务书）：

1. sdk_map.json：Android 版本 → SDK int，按 Android 官方 API levels 文档登记；
   尚未发布的版本（如 17）不写——缺表项 = 跳过检查，不猜。
2. density_buckets.json：dpi → DPR。任务书给的 8 档（120/160/213/240/320/480/560/640）
   全部登记；另补 Android DisplayMetrics 里同样有常量、且真机大量使用的
   400/420/440（2.5 / 2.625 / 2.75），否则 2.75 这类真实 DPR 会被误判为「不在桶内」。
3. soc_gpu.json：chipset → 允许的 GPU renderer 列表。**只登记有公开出处的映射**：
   Wikipedia 的 Snapdragon / MediaTek 型号表（带 revid + sha256）+ S3 采集器在 PhoneDB
   设备页上实测到的 (chipset, GPU) 对（带 ref + sha256）。拿不到的 chipset 不写。
4. build_prefix_family.json：manufacturer → version → 前缀列表，**以根库实测为准**：
   逐条扫 specs/models/android.jsonl 的 os.variants[].build.id，按 (厂商, 版本) 收集
   观测到的首字母（A=15/B=16/T=13/U=14 的 AOSP 族；华为/荣耀 H*）。未观测到的组合不写。

可复现：生成的 JSON 不含时间戳，同一份 specs/models 重跑逐字节一致；
用 --check 可以在 CI 里验「表 = 重新生成的结果」。

用法：

    uv run python scripts/build_lookup_tables.py                 # 生成/覆盖四张表
    uv run python scripts/build_lookup_tables.py --check         # 只比对，不一致 exit 1
    uv run python scripts/build_lookup_tables.py --stats         # 打印真实库的覆盖/跳过统计

退出码：0 = 成功/一致；1 = --check 不一致或写盘失败；2 = 参数/环境错误。
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.spec_registry import default_specs_root, read_jsonl

# ---------------------------------------------------------------------------
# 1) sdk_map：Android 版本 → SDK int（官方 API level）
# ---------------------------------------------------------------------------

#: 出处：https://developer.android.com/tools/releases/platforms 的 API level 表。
#: 版本写法跟根库 os.variants[].version 对齐（8.0.0 / 8.1.0 带补丁位）；17 未发布不写。
SDK_MAP: dict[str, int] = {
    "6.0.1": 23,
    "7.0": 24,
    "7.1": 25,
    "8.0.0": 26,
    "8.1.0": 27,
    "9": 28,
    "10": 29,
    "11": 30,
    "12": 31,
    "13": 33,
    "14": 34,
    "15": 35,
    "16": 36,
}

SDK_MAP_SOURCE = {
    "source": "android_platforms",
    "ref": "https://developer.android.com/tools/releases/platforms",
    "note": "官方 API levels 表；版本 12 取 API 31（12L/32 未在根库出现，不登记）",
}

# ---------------------------------------------------------------------------
# 2) density_buckets：dpi → DPR
# ---------------------------------------------------------------------------

#: 出处：计划书 §3.1 的密度桶表 + Android DisplayMetrics 常量
#: （120/160/213/240/320/480/640 七档官方桶，400/420/440/560 是框架里同样有常量、
#:  真机大量使用的非七档值）。
DENSITY_BUCKETS: dict[str, float] = {
    "120": 0.75,
    "160": 1.0,
    "213": 1.33,
    "240": 1.5,
    "320": 2.0,
    "400": 2.5,
    "420": 2.625,
    "440": 2.75,
    "480": 3.0,
    "560": 3.5,
    "640": 4.0,
}

DENSITY_SOURCE = {
    "source": "android_displaymetrics",
    "ref": "https://developer.android.com/reference/android/util/DisplayMetrics",
    "note": "计划书 §3.1 的 8 档 + 真实设备常用的 400/420/440（2.5/2.625/2.75）",
}

# ---------------------------------------------------------------------------
# 3) soc_gpu：chipset → 允许的 GPU renderer
# ---------------------------------------------------------------------------

#: Wikipedia 型号表的两个页面（本次采样时的 revid + 解析后 HTML 的 sha256）。
WIKI_QUALCOMM = {
    "source": "wikipedia_snapdragon_list",
    "ref": "https://en.wikipedia.org/w/index.php?oldid=1386177649",
    "sha256": "ee049e9ae41434de667e7cd1e67ce0d1d300e3854f0aeda6ec09b0c32dcf17c4",
    "note": "List of Qualcomm Snapdragon systems on chips（表格里的 SoC 型号 ↔ GPU 列）",
}
WIKI_MEDIATEK = {
    "source": "wikipedia_mediatek_list",
    "ref": "https://en.wikipedia.org/w/index.php?oldid=1383869787",
    "sha256": "a625f5294a0384facc4ae66d5dee32c4332e4aeab164f1b9297c40e3fbb03350",
    "note": "List of MediaTek systems on chips（同上）",
}

#: PhoneDB 实测页（S3 采集器实际解析出的 chipset + GPU，逐页 sha256）。
PHONEDB_888PLUS = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=19458",
    "sha256": "73c37964ae1e6cb00c3e8f47401bb236e2f4988489a1e10a66928bd3c71abb1c",
    "note": "Snapdragon 888+ / SM8350-AC 实测页",
}
PHONEDB_778G = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=19596",
    "sha256": "55ab809fd6ef1a6e68d6d2ff3fda1b133d77652e0e16b879f912b4d1ce3a1050",
    "note": "Snapdragon 778G / SM7325 实测页",
}
PHONEDB_G810 = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=19726",
    "sha256": "a5a739621968d9f0b921d55358b462410462196007d22a582c1cf89475365b34",
    "note": "Dimensity 810 / MT6833P 实测页",
}
PHONEDB_8GEN1 = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=20530",
    "sha256": "5397ae6c12b1214623a12ecf9148ac94561a4ace8912dba06a00de63372820f3",
    "note": "Snapdragon 8 Gen 1 / SM8450 实测页",
}
PHONEDB_870 = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=20180",
    "sha256": "57470e85b552e14140eec5a7aed339cf7c739723a59139702c06b7ac75df7c33",
    "note": "Snapdragon 870 / SM8250-AC 实测页",
}
PHONEDB_KIRIN = {
    "source": "phonedb",
    "ref": "https://phonedb.net/index.php?m=device&id=23172",
    "sha256": "eebec42759b658f50ca9eacfea36a9fcb8b796735f111dbe1b5b5f51ca486330",
    "note": "HiSilicon KIRIN9000S / Hi36A0 实测页",
}

#: 表体：别名（型号名 / 部件号）→ (GPU 列表, 出处列表)。
#: GPU 字符串同时给两种书写：真机 WebGL 里常见 "Adreno (TM) 750"，营销资料写 "Adreno 750"；
#: 二者是同一颗 GPU，宁可多写一个拼写也不要让真实 renderer 被误判。
SOC_GPU_TABLE: dict[str, tuple[tuple[str, ...], tuple[Mapping[str, Any], ...]]] = {
    "SM8650": (("Adreno (TM) 750", "Adreno 750"), (WIKI_QUALCOMM,)),
    "Snapdragon 8 Gen 3": (("Adreno (TM) 750", "Adreno 750"), (WIKI_QUALCOMM,)),
    "SM8750": (("Adreno (TM) 830", "Adreno 830"), (WIKI_QUALCOMM,)),
    "Snapdragon 8 Elite": (("Adreno (TM) 830", "Adreno 830"), (WIKI_QUALCOMM,)),
    "SM8550": (("Adreno (TM) 740", "Adreno 740"), (WIKI_QUALCOMM,)),
    "Snapdragon 8 Gen 2": (("Adreno (TM) 740", "Adreno 740"), (WIKI_QUALCOMM,)),
    "SM8450": (("Adreno (TM) 730", "Adreno 730"), (WIKI_QUALCOMM, PHONEDB_8GEN1)),
    "Snapdragon 8 Gen 1": (
        ("Adreno (TM) 730", "Adreno 730"),
        (WIKI_QUALCOMM, PHONEDB_8GEN1),
    ),
    "SM8350": (("Adreno (TM) 660", "Adreno 660"), (WIKI_QUALCOMM,)),
    "SM8350-AC": (("Adreno (TM) 660", "Adreno 660"), (PHONEDB_888PLUS,)),
    "Snapdragon 888": (("Adreno (TM) 660", "Adreno 660"), (WIKI_QUALCOMM,)),
    "Snapdragon 888+": (("Adreno (TM) 660", "Adreno 660"), (PHONEDB_888PLUS,)),
    "SM8250": (("Adreno (TM) 650", "Adreno 650"), (WIKI_QUALCOMM,)),
    "SM8250-AC": (("Adreno (TM) 650", "Adreno 650"), (PHONEDB_870,)),
    "Snapdragon 865": (("Adreno (TM) 650", "Adreno 650"), (WIKI_QUALCOMM,)),
    "Snapdragon 870": (("Adreno (TM) 650", "Adreno 650"), (PHONEDB_870,)),
    "SM7325": (("Adreno (TM) 642L", "Adreno 642L"), (PHONEDB_778G,)),
    "Snapdragon 778G": (("Adreno (TM) 642L", "Adreno 642L"), (PHONEDB_778G,)),
    "SM7675": (("Adreno (TM) 732", "Adreno 732"), (WIKI_QUALCOMM,)),
    "Snapdragon 7+ Gen 3": (("Adreno (TM) 732", "Adreno 732"), (WIKI_QUALCOMM,)),
    "MT6989": (("Mali-G720 MC12", "Immortalis-G720 MC12"), (WIKI_MEDIATEK,)),
    "Dimensity 9300": (("Mali-G720 MC12", "Immortalis-G720 MC12"), (WIKI_MEDIATEK,)),
    "MT6983": (("Mali-G710 MC10",), (WIKI_MEDIATEK,)),
    "Dimensity 9000": (("Mali-G710 MC10",), (WIKI_MEDIATEK,)),
    "MT6833P": (("Mali-G57MP2", "Mali-G57 MC2"), (PHONEDB_G810,)),
    "Dimensity 810": (("Mali-G57MP2", "Mali-G57 MC2"), (PHONEDB_G810,)),
    "Hi36A0": (("Maleoon 910",), (PHONEDB_KIRIN,)),
    "KIRIN9000S": (("Maleoon 910",), (PHONEDB_KIRIN,)),
    "Kirin 9000S": (("Maleoon 910",), (PHONEDB_KIRIN,)),
}

SOC_GPU_NOTE = (
    "键是同一颗 SoC 的多种写法（部件号 + 营销名），查表大小写不敏感；值是允许的 WebGL "
    "renderer 拼写。未登记的 chipset 表示公开出处不足，校验时跳过该条（不猜）。"
)


# ---------------------------------------------------------------------------
# 4) build_prefix_family：以根库实测为准
# ---------------------------------------------------------------------------


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).split("."):
        if not chunk.isdigit():
            return ()
        parts.append(int(chunk))
    return tuple(parts)


def collect_prefixes(
    models: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """扫 os.variants[].build.id，按 (厂商, 版本) 收集观测到的首字母前缀。"""
    table: dict[str, dict[str, set[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(set)
    )
    observed = 0
    variants = 0
    for record in models:
        identity = record.get("identity") or {}
        manufacturer = str(identity.get("manufacturer") or "").strip()
        for variant in (record.get("os") or {}).get("variants") or []:
            variants += 1
            build = ((variant.get("build") or {}).get("id") or "").strip()
            version = str(variant.get("version") or "").strip()
            if not build or not version or not manufacturer:
                continue
            observed += 1
            table[manufacturer][version].add(build[0])
    rendered: dict[str, Any] = {}
    for manufacturer in sorted(table):
        versions = {}
        for version in sorted(table[manufacturer], key=_version_tuple):
            versions[version] = sorted(table[manufacturer][version])
        rendered[manufacturer] = versions
    stats = {
        "variants": variants,
        "variants_with_build": observed,
        "manufacturers": len(rendered),
        "version_entries": sum(len(versions) for versions in rendered.values()),
    }
    return rendered, stats


# ---------------------------------------------------------------------------
# 表体组装
# ---------------------------------------------------------------------------


def build_sdk_map() -> dict[str, Any]:
    return {
        "_meta": {
            "schema": "sdk-map/1",
            "sources": [SDK_MAP_SOURCE],
            "coverage": {"versions": len(SDK_MAP), "omitted": ["17"]},
            "note": "值 = Android API level；未登记的版本（含尚未发布的 17）表示不参与合成，不猜。",
        },
        "android": dict(sorted(SDK_MAP.items(), key=lambda kv: _version_tuple(kv[0]))),
    }


def build_density_buckets() -> dict[str, Any]:
    return {
        "_meta": {
            "schema": "density-buckets/1",
            "sources": [DENSITY_SOURCE],
            "coverage": {"buckets": len(DENSITY_BUCKETS)},
            "note": "键 = Android 逻辑密度 dpi，值 = devicePixelRatio；校验用容差比对桶值。",
        },
        "buckets": dict(sorted(DENSITY_BUCKETS.items(), key=lambda kv: int(kv[0]))),
    }


def build_soc_gpu() -> dict[str, Any]:
    chipsets: dict[str, Any] = {}
    for key in sorted(SOC_GPU_TABLE):
        gpus, sources = SOC_GPU_TABLE[key]
        chipsets[key] = {
            "gpus": list(gpus),
            "sources": [dict(item) for item in sources],
        }
    refs = {
        item["ref"]
        for _gpus, source_list in SOC_GPU_TABLE.values()
        for item in source_list
    }
    return {
        "_meta": {
            "schema": "soc-gpu/1",
            "sources": sorted(
                {
                    (item["source"], item["ref"], item.get("sha256", ""))
                    for _gpus, source_list in SOC_GPU_TABLE.values()
                    for item in source_list
                }
            ),
            "coverage": {"chipsets": len(chipsets), "distinct_sources": len(refs)},
            "normalization": "同一颗 GPU 的两种书写（Adreno (TM) N / Adreno N）都登记；"
            "不登记未验证的 chipset",
            "note": SOC_GPU_NOTE,
        },
        "chipsets": chipsets,
    }


def build_build_prefix_family(models: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    table, stats = collect_prefixes(models)
    return {
        "_meta": {
            "schema": "build-prefix-family/1",
            "sources": [
                {
                    "source": "specs/models/android.jsonl",
                    "note": "逐条扫描 os.variants[].build.id 的首字母（实测，不是推断）",
                }
            ],
            "coverage": stats,
            "note": "未观测到的 (厂商, 版本) 组合不写；查表大小写不敏感（厂商标识在库里大小写不一）。",
        },
        "manufacturers": table,
    }


# ---------------------------------------------------------------------------
# 覆盖统计（真实库：哪些记录真的会被这四张表校验到）
# ---------------------------------------------------------------------------


def compute_stats(
    models: Sequence[Mapping[str, Any]], tables: Mapping[str, Any]
) -> dict[str, Any]:
    sdk_map = tables["sdk_map"]["android"]
    prefixes = tables["build_prefix_family"]["manufacturers"]
    chipsets = {
        key.casefold(): value for key, value in tables["soc_gpu"]["chipsets"].items()
    }
    buckets = [float(value) for value in tables["density_buckets"]["buckets"].values()]
    stats: dict[str, Any] = {
        "models": len(models),
        "variants": 0,
        "build_prefix_checked": 0,
        "build_prefix_unchecked": 0,
        "sdk_checked": 0,
        "sdk_unregistered": [],
        "dpr_checked": 0,
        "soc_checked": 0,
        "soc_unregistered": [],
        "dpr_no_data": 0,
        "soc_no_data": 0,
    }
    for record in models:
        identity = record.get("identity") or {}
        manufacturer = str(identity.get("manufacturer") or "")
        display = record.get("display") or {}
        ratio = (display.get("css") or {}).get("pixel_ratio")
        if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
            stats["dpr_checked"] += 1
        else:
            stats["dpr_no_data"] += 1
        chipset = (record.get("soc") or {}).get("chipset")
        renderer = (record.get("webgl") or {}).get("renderer")
        if chipset and renderer:
            if str(chipset).casefold() in chipsets:
                stats["soc_checked"] += 1
            else:
                stats["soc_unregistered"].append(str(chipset))
        else:
            stats["soc_no_data"] += 1
        for variant in (record.get("os") or {}).get("variants") or []:
            stats["variants"] += 1
            version = str(variant.get("version") or "")
            build = ((variant.get("build") or {}).get("id") or "").strip()
            if build and manufacturer and version in prefixes.get(manufacturer, {}):
                stats["build_prefix_checked"] += 1
            elif build:
                stats["build_prefix_unchecked"] += 1
            sdk_int = variant.get("sdk_int")
            if isinstance(sdk_int, int) and not isinstance(sdk_int, bool):
                if version in sdk_map:
                    stats["sdk_checked"] += 1
                else:
                    stats["sdk_unregistered"].append(version)
    stats["sdk_unregistered"] = sorted(
        set(stats["sdk_unregistered"]), key=_version_tuple
    )
    stats["soc_unregistered"] = sorted(set(stats["soc_unregistered"]))
    stats["buckets"] = buckets
    return stats


# ---------------------------------------------------------------------------
# 落盘 / 校验 / CLI
# ---------------------------------------------------------------------------


def _dump(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def targets(specs_root: Path) -> dict[str, Path]:
    return {
        "sdk_map": specs_root / "os" / "sdk_map.json",
        "density_buckets": specs_root / "hardware" / "density_buckets.json",
        "soc_gpu": specs_root / "hardware" / "soc_gpu.json",
        "build_prefix_family": specs_root / "os" / "build_prefix_family.json",
    }


def load_models(patterns: Sequence[str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pattern in patterns:
        matches = sorted(glob.glob(pattern))
        if not matches and Path(pattern).is_file():
            matches = [pattern]
        for match in matches:
            path = Path(match)
            if not path.is_file() or path.name.startswith("sample."):
                continue
            for record in read_jsonl(path):
                key = str(record.get("id") or "")
                if key in seen:
                    continue
                seen.add(key)
                records.append(record)
    return records


def build_all(models: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "sdk_map": build_sdk_map(),
        "density_buckets": build_density_buckets(),
        "soc_gpu": build_soc_gpu(),
        "build_prefix_family": build_build_prefix_family(models),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成/校验四张查表（S3b）")
    parser.add_argument("--specs-root", default=None)
    parser.add_argument(
        "--models",
        action="append",
        default=None,
        metavar="GLOB",
        help="机型库（可重复/通配）；默认 <specs>/models/android.jsonl",
    )
    parser.add_argument(
        "--check", action="store_true", help="只比对磁盘上的表与重新生成结果"
    )
    parser.add_argument("--stats", action="store_true", help="打印真实库覆盖/跳过统计")
    args = parser.parse_args(argv)

    specs_root = (
        Path(args.specs_root).expanduser() if args.specs_root else default_specs_root()
    )
    patterns = args.models or [str(specs_root / "models" / "android.jsonl")]
    models = load_models(patterns)
    if not models:
        print(f"没有从 {patterns} 读到机型记录", file=sys.stderr)
        return 2
    tables = build_all(models)
    paths = targets(specs_root)

    if args.stats:
        stats = compute_stats(models, tables)
        print(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.check:
        mismatched = []
        for name, path in paths.items():
            expected = _dump(tables[name])
            if not path.is_file() or path.read_text(encoding="utf-8") != expected:
                mismatched.append(str(path))
        if mismatched:
            print(
                "以下表与重新生成的结果不一致：" + "、".join(mismatched),
                file=sys.stderr,
            )
            return 1
        print(f"四张表与重新生成结果一致：{', '.join(sorted(tables))}")
        return 0

    for name, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump(tables[name]), encoding="utf-8")
        print(f"已写 {path}")
    stats = compute_stats(models, tables)
    print(
        "真实库覆盖："
        f"机型 {stats['models']} · 变体 {stats['variants']} · "
        f"Build 前缀命中 {stats['build_prefix_checked']} · "
        f"DPR 命中 {stats['dpr_checked']} · "
        f"SoC↔GPU 命中 {stats['soc_checked']} · SDK 命中 {stats['sdk_checked']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
