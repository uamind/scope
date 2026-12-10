#!/usr/bin/env python3
"""S2 一次性迁移：DeviceDataDecode.json（schemaVersion 2）→ specs/models/*.jsonl。

计划书 docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md §3.2 / §3.3 / §八：

* 一行一机型：同一型号的多条设备行收敛成 1 条机型 + N 个 os.variants；
* Build ID 属于系统版本，下沉到 os.variants[].build；
* 变体权重 = 该机型原始设备行数占比，权重和必须为 1；
* 取不到的字段留 null（= 尚未采集），不编默认值；
* iOS 的 display 直接写死公开固定规格，证据等级 imported；
* device_faker_config（MIT, pin c42b6b6）只读引入
  device / product / marketname / characteristics，不导出任何 TOML。

默认 --dry-run：只算、只打印对账表，零写盘。--write 才落盘，
--check 与仓库内产物逐字节比对（CI / 验收用）。

用法::

    uv run python scripts/migrate_to_specs.py                 # dry-run + 对账表
    uv run python scripts/migrate_to_specs.py --write         # 写 specs/
    uv run python scripts/migrate_to_specs.py --check         # 逐字节比对

    # 从 pin 的 device_faker_config 快照重新生成 identity evidence（一次性）
    uv run python scripts/migrate_to_specs.py \
        --config-toml /path/to/dist/templates.toml \
        --export-evidence specs/evidence/device_faker_config/20261125.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from libs import spec_registry

# ---------------------------------------------------------------------------
# 固定输入 / pin
# ---------------------------------------------------------------------------

DEFAULT_SOURCE = PROJECT_ROOT / "DeviceDataDecode.json"
DEFAULT_SPECS_ROOT = PROJECT_ROOT / "specs"
DEFAULT_EVIDENCE = (
    PROJECT_ROOT / "specs" / "evidence" / "device_faker_config" / "20261125.jsonl"
)
DEFAULT_SPEC_EVIDENCE = (
    PROJECT_ROOT / "specs" / "evidence" / "spec_db" / "20261125.jsonl"
)
STATUS_BAR_DP = 24

#: 迁移基线（计划书 S2 的 master d115cc9）。
BASELINE_COMMIT = "d115cc9"
LIBRARY_SOURCE = "device_library_v2"

#: device_faker_config @ c42b6b6（MIT）。blob sha 是 git blob sha1，
#: sha256 是对 dist/templates.toml 原始字节的摘要（迁移时核验）。
DEVICE_FAKER_CONFIG: dict[str, Any] = {
    "repo": "https://github.com/Seyud/device_faker_config",
    "commit": "c42b6b646664f9c98a268619d3e2aabfc166398b",
    "short_commit": "c42b6b6",
    "blob": "dist/templates.toml",
    "blob_sha1": "e14c6be018d6334ab477bf55a69bfce677d73cb5",
    "sha256": "37e182c13816ac4340deaf75d3db058cede1040854d056ea746a3e72c54443f3",
    "size": 270687,
    "license": "MIT",
    "license_blob": "LICENSE-MIT",
}

#: 固定时间戳：保证 --check / 两次运行逐字节一致。
GENERATED_AT = "2026-11-25T15:04:39+08:00"

#: 一次迁移的期望账目（与计划书 §3.3 / S2 验收一致；只告警，不覆盖数据）。
EXPECTED = {
    "android_rows": 1977,
    "android_build_rows": 1742,
    "android_models": 670,
    "android_variants": 850,
    "android_multi": 150,
    "ios_rows": 497,
    "ios_model_rows": 173,
    "ios_models": 21,
    "ios_variants": 118,
    "ios_multi": 16,
    "total_rows": 2474,
}

# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

_ANDROID_RE = re.compile(r"Android (\d+(?:\.\d+)*)")
_BUILD_RE = re.compile(r"Build/([^;)\s]+)")
_APPLE_DEVICE_RE = re.compile(r"Device/Apple\(([^)]*)\)")
_PIXEL_RE = re.compile(r"Pixel/(\d+)")
_OPENHARMONY_RE = re.compile(r"OpenHarmony\s*([0-9]+(?:\.[0-9]+)*)")
_HARMONY_RE = re.compile(r"HarmonyOS")
_HMS_CORE_RE = re.compile(r"HMSCore\s*([^;)]+)")
_GMS_CORE_RE = re.compile(r"GMSCore\s*([^;)]+)")
_QQ_STATUS_BAR_RE = re.compile(r"StatusBarHeight/([^\s]+)")
_QQ_DENSITY_SCALE_RE = re.compile(r"GlobalDensityScale/([^\s]+)")
_QQ_FONT_SCALE_RE = re.compile(r"CurrentFontScale/([^\s]+)")
_DIRTY_IOS_VERSIONS = frozenset({"4.3", "?"})
_LANGUAGE_RE = re.compile(
    r"(?:zh|en|ja|ko|fr|de|es|ru|pt|it|ar|nl|pl|tr|th|vi|id|ms|hi)"
    r"(?:-[A-Za-z0-9]+)*",
    re.IGNORECASE,
)
_MODEL_NOISE = frozenset({"u", "wv", "k", "harmonyos", "phone"})
_MODEL_NOISE_PREFIX = ("hmscore", "gmscore", "openharmony")

#: AOSP Build ID 形状（TP1A. / QKQ1.）；厂商自有 Build（HUAWEI... / HONOR... /
#: 天翼 / WIKO / CMDC 等）不参与版本首字母判定。
_AOSP_BUILD_RE = re.compile(r"^(?:[A-Z]{3}\d|[A-Z]{2}\d[A-Z])\.")
#: AOSP 首字母 ↔ Android 版本（T=13 / U=14 / A=15 / B=16 / C=17）。
#: 只用于同一版本多 Build 时的选取偏好；冲突照实写 notes，不静默改数据。
_AOSP_PREFIX_BY_VERSION = {
    "9": "P",
    "10": "Q",
    "11": "R",
    "12": "S",
    "13": "T",
    "14": "U",
    "15": "A",
    "16": "B",
    "17": "C",
}

_IOS_MARKETNAME_ALIAS = {
    # UA 的 Device/Apple(...) token → device_faker_config 的 marketname。
    "iPhone 7Plus": "iPhone 7 Plus",
    "iPhone 8Plus": "iPhone 8 Plus",
    "iPhone SE 2": "iPhone SE (第 2 代)",
}

#: iOS 公开固定显示规格：marketname token → (width_px, height_px, dpr)。
#: css = physical / dpr（均为整数）。证据等级 imported（计划书「已定决策 1」）。
IOS_DISPLAY: dict[str, tuple[int, int, int]] = {
    "iPhone 7Plus": (1242, 2208, 3),
    "iPhone 8Plus": (1242, 2208, 3),
    "iPhone X": (1125, 2436, 3),
    "iPhone XR": (828, 1792, 2),
    "iPhone XS Max": (1242, 2688, 3),
    "iPhone 11": (828, 1792, 2),
    "iPhone 11 Pro": (1125, 2436, 3),
    "iPhone 11 Pro Max": (1242, 2688, 3),
    "iPhone 12": (1170, 2532, 3),
    "iPhone 12 mini": (1080, 2340, 3),
    "iPhone 12 Pro": (1170, 2532, 3),
    "iPhone 12 Pro Max": (1284, 2778, 3),
    "iPhone 13": (1170, 2532, 3),
    "iPhone 13 mini": (1080, 2340, 3),
    "iPhone 13 Pro": (1170, 2532, 3),
    "iPhone 13 Pro Max": (1284, 2778, 3),
    "iPhone 14": (1170, 2532, 3),
    "iPhone 14 Pro": (1179, 2556, 3),
    "iPhone 14 Pro Max": (1290, 2796, 3),
    "iPhone SE 2": (750, 1334, 2),
}


def _version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in str(value).split(".") if part.isdigit())


def _norm_key(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _slug(value: Any) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    text = re.sub(r"[^a-z0-9.]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-.")
    return text or "unknown"


def parse_android_environment(
    environment: str,
) -> tuple[str, str | None, str | None] | None:
    """从 environment 抽 (Android 版本, 型号 token, Build ID)。

    型号取 Build/ 前的最后一段；HarmonyOS 行跳过多出来的 OS 名；语言段 / wv /
    HMSCore / GMSCore 不是型号。抽不到就返回 None（不猜）。
    """
    text = str(environment or "")
    version_match = _ANDROID_RE.search(text)
    if version_match is None:
        return None
    version = version_match.group(1)
    after = text[version_match.end() :].lstrip("; ").strip()
    build_match = _BUILD_RE.search(after)
    build = build_match.group(1) if build_match else None
    if build_match is not None:
        model = after[: build_match.start()].rstrip().split(";")[-1].strip()
    else:
        model = None
        for raw in after.split(";"):
            candidate = raw.strip()
            if not candidate:
                continue
            lowered = candidate.casefold()
            if lowered in _MODEL_NOISE or lowered.startswith(_MODEL_NOISE_PREFIX):
                continue
            if _LANGUAGE_RE.fullmatch(candidate):
                continue
            model = candidate
            break
    return version, model, build


@dataclass
class AndroidClassification:
    models: dict[str, dict[str, list[str | None]]]
    counts: dict[str, int]
    harmony_models: set[str]
    hms_observations: dict[str, Counter[tuple[str | None, str | None]]]
    samples: dict[str, list[str]]
    openharmony_versions: Counter[str]
    openharmony_samples: list[str]


def _remember_sample(bucket: dict[str, list[str]], category: str, value: str) -> None:
    items = bucket.setdefault(category, [])
    if len(items) < 3:
        items.append(value)


def _classify_android_rows(data: Mapping[str, Any]) -> AndroidClassification:
    """把 Android 池全部行分类，并只把「型号可辨识」的行收敛成机型。

    与 t2 的差分（唯一定义）：
    - build_rows：有 AOSP Build/ 的行，1742；
    - no_build_identified_rows：有型号、无 Build 的 191 行 =
      116 literal HarmonyOS + 6 HMSCore/GMSCore-only + 69 plain；
    - pure_openharmony_rows：只有 OpenHarmony、无 Android token 的 27 行；
    - desktop_rows：Windows / Macintosh / X11 共 12 行；
    - unparsed_rows：3 个 K + 2 个 (Phone; OpenHarmony …; Android 10) 混排 = 5。
    t2 的 75 no_build = 69 plain + 6 HMS；116 harmony = literal HarmonyOS；
    39 non_android = 27 pure OpenHarmony + 12 desktop；5 unparsed = 3 K + 2 hybrid。
    """
    models: dict[str, dict[str, list[str | None]]] = defaultdict(
        lambda: defaultdict(list)
    )
    counts: Counter[str] = Counter()
    harmony_models: set[str] = set()
    hms_observations: dict[str, Counter[tuple[str | None, str | None]]] = defaultdict(
        Counter
    )
    samples: dict[str, list[str]] = {}
    openharmony_versions: Counter[str] = Counter()
    openharmony_samples: list[str] = []

    for mode in ("wechat", "browser", "qq", "soul"):
        for row in data["modes"][mode]["android"]:
            counts["rows"] += 1
            environment = str(row.get("environment") or "")
            if "Android" not in environment:
                if _OPENHARMONY_RE.search(environment):
                    counts["pure_openharmony_rows"] += 1
                    version_match = _OPENHARMONY_RE.search(environment)
                    version = version_match.group(1) if version_match else "unknown"
                    openharmony_versions[version] += 1
                    if len(openharmony_samples) < 3:
                        openharmony_samples.append(f"{mode}: {environment}")
                    continue
                counts["desktop_rows"] += 1
                if "X11" in environment:
                    counts["desktop_x11_rows"] += 1
                else:
                    counts["desktop_windows_mac_rows"] += 1
                _remember_sample(samples, "desktop", f"{mode}: {environment}")
                continue

            parsed = parse_android_environment(environment)
            if parsed is None or parsed[1] is None:
                if _OPENHARMONY_RE.search(environment):
                    counts["hybrid_rows"] += 1
                    _remember_sample(samples, "hybrid", f"{mode}: {environment}")
                else:
                    counts["unidentified_rows"] += 1
                    _remember_sample(samples, "unidentified", f"{mode}: {environment}")
                continue
            version, model, build = parsed
            if model.casefold() in ("k", "unknown"):
                counts["unidentified_rows"] += 1
                _remember_sample(samples, "unidentified", f"{mode}: {environment}")
                continue

            is_harmony = bool(_HARMONY_RE.search(environment))
            hms_match = _HMS_CORE_RE.search(environment)
            gms_match = _GMS_CORE_RE.search(environment)
            is_hms = bool(hms_match or gms_match)
            if is_harmony or is_hms:
                counts["harmony_android_rows"] += 1
                if is_harmony:
                    counts["harmony_literal_rows"] += 1
                    _remember_sample(samples, "harmony", f"{mode}: {environment}")
                else:
                    counts["hms_only_rows"] += 1
                    _remember_sample(samples, "hms_only", f"{mode}: {environment}")
                harmony_models.add(model)
                hms_observations[model][
                    (
                        hms_match.group(1).strip() if hms_match else None,
                        gms_match.group(1).strip() if gms_match else None,
                    )
                ] += 1
            elif build is not None:
                counts["build_rows"] += 1
                _remember_sample(samples, "build", f"{mode}: {environment}")
            else:
                counts["plain_nobuild_rows"] += 1
                _remember_sample(samples, "plain_nobuild", f"{mode}: {environment}")

            models[model][version].append(build)
            if build is not None:
                counts["build_row_models"] += 1
            else:
                counts["no_build_identified_rows"] += 1

    counts["android_form_harmony_rows"] = (
        counts["harmony_literal_rows"] + counts["hms_only_rows"] + counts["hybrid_rows"]
    )
    return AndroidClassification(
        models={model: dict(versions) for model, versions in models.items()},
        counts=dict(counts),
        harmony_models=harmony_models,
        hms_observations={
            model: Counter(values) for model, values in hms_observations.items()
        },
        samples=samples,
        openharmony_versions=openharmony_versions,
        openharmony_samples=openharmony_samples,
    )


@dataclass
class IosClassification:
    models: dict[str, dict[str, Any]]
    counts: dict[str, int]
    modelless_versions: Counter[str]
    modelless_samples: dict[str, list[str]]
    dirty_versions: Counter[str]
    dirty_samples: list[str]


def _collect_ios_rows(data: Mapping[str, Any]) -> IosClassification:
    """iOS 身份段：QQ UA 的 Device/Apple(...) 型号 token；无型号行单独统计。"""
    models: dict[str, dict[str, Any]] = {}
    counts: Counter[str] = Counter()
    modelless_versions: Counter[str] = Counter()
    modelless_samples: dict[str, list[str]] = {}
    dirty_versions: Counter[str] = Counter()
    dirty_samples: list[str] = []
    for mode in ("wechat", "browser", "qq", "soul"):
        for row in data["modes"][mode]["iphone"]:
            counts["rows"] += 1
            user_agent = str(row.get("userAgent") or "")
            match = _APPLE_DEVICE_RE.search(user_agent)
            if match is None or not match.group(1).strip():
                counts["modelless_rows"] += 1
                version = str(row.get("version") or "").strip()
                if not version or version in _DIRTY_IOS_VERSIONS:
                    counts["dirty_rows"] += 1
                    dirty_versions[version or "?"] += 1
                    if len(dirty_samples) < 3:
                        dirty_samples.append(f"{mode}: version={version!r}")
                    continue
                modelless_versions[version] += 1
                _remember_sample(
                    modelless_samples,
                    "covered",
                    f"{mode}: version={version}",
                )
                continue
            token = match.group(1).strip()
            entry = models.setdefault(
                token,
                {"versions": Counter(), "pixels": Counter(), "rows": 0},
            )
            version = str(row.get("version") or "").strip()
            if version:
                entry["versions"][version] += 1
            pixel = _PIXEL_RE.search(user_agent)
            if pixel is not None:
                entry["pixels"][int(pixel.group(1))] += 1
            entry["rows"] += 1
            counts["model_rows"] += 1
    return IosClassification(
        models=models,
        counts=dict(counts),
        modelless_versions=modelless_versions,
        modelless_samples=modelless_samples,
        dirty_versions=dirty_versions,
        dirty_samples=dirty_samples,
    )


# ---------------------------------------------------------------------------
# device_faker_config（只读）
# ---------------------------------------------------------------------------


def _identity_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "key": row.get("key"),
        "manufacturer": row.get("manufacturer"),
        "brand": row.get("brand"),
        "model": row.get("model"),
        "device": row.get("device"),
        "product": row.get("product"),
        "marketname": row.get("marketname"),
        "characteristics": row.get("characteristics"),
    }


def load_identity_evidence(path: str | Path) -> list[dict[str, Any]]:
    """读取 S2 的 identity evidence JSONL（device_faker_config 的只读投影）。"""
    records: list[dict[str, Any]] = []
    file_path = Path(path)
    if not file_path.is_file():
        return records
    for line_number, line in enumerate(
        file_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError as exc:  # pragma: no cover - 防御性
            raise SystemExit(
                f"{file_path}:{line_number}: JSON 解析失败: {exc}"
            ) from exc
        if isinstance(row, Mapping):
            records.append(dict(row))
    return records


def export_identity_evidence(config_toml: str | Path, out_path: str | Path) -> int:
    """把 pinned device_faker_config 的 device/product/marketname/characteristics
    投影成 JSONL（只读引入；不产出 TOML）。"""
    import tomllib

    source = Path(config_toml)
    if not source.is_file():
        raise SystemExit(f"device_faker_config 快照不存在: {source}")
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != DEVICE_FAKER_CONFIG["sha256"]:
        raise SystemExit(
            "device_faker_config 快照 sha256 不符："
            f"期望 {DEVICE_FAKER_CONFIG['sha256']}，实际 {digest}"
        )
    document = tomllib.loads(raw.decode("utf-8"))
    templates = document.get("templates")
    if not isinstance(templates, Mapping):
        raise SystemExit("快照缺少 [templates] 表")
    rows = []
    for key in sorted(templates):
        row = _identity_fields(dict(templates[key]))
        row["key"] = key
        rows.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return len(rows)


class IdentityIndex:
    """device_faker_config 的字段索引。

    同一模板可被 model/device/product/name/marketname 命中；候选按模板 key 排序，
    保证两次运行取同一条。
    """

    def __init__(self, records: Iterable[Mapping[str, Any]]) -> None:
        self._by_key: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for record in records:
            identity = dict(record)
            key = str(identity.get("key") or "")
            for field_name in ("model", "device", "product", "name", "marketname"):
                value = identity.get(field_name)
                if value:
                    self._by_key[_norm_key(value)][key] = identity

    def match(self, value: str) -> list[dict[str, Any]]:
        hits = self._by_key.get(_norm_key(value), {})
        return [hits[key] for key in sorted(hits)]

    def match_ios(self, marketname: str) -> list[dict[str, Any]]:
        alias = _IOS_MARKETNAME_ALIAS.get(marketname, marketname)
        return [
            row for row in self.match(alias) if str(row.get("manufacturer")) == "Apple"
        ]


def _infer_manufacturer(model: str, builds: Sequence[str]) -> tuple[str, str, str]:
    """型号前缀 → (manufacturer, brand, rule)。只做可解释的命名约定推导。"""
    for build in builds:
        if build.startswith("HUAWEI"):
            return "HUAWEI", "HUAWEI", "build_prefix"
        if build.startswith("HONOR"):
            return "HONOR", "HONOR", "build_prefix"
    name_match = re.match(r"([A-Za-z]+)\s", model)
    if name_match:
        prefix = name_match.group(1)
        upper = prefix.upper()
        table = {
            "REDMI": ("Xiaomi", prefix),
            "MI": ("Xiaomi", prefix),
            "POCO": ("Xiaomi", prefix),
            "OPPO": ("OPPO", "OPPO"),
            "VIVO": ("vivo", "vivo"),
            "MEIZU": ("meizu", "MEIZU"),
            "REALME": ("realme", "realme"),
            "HUAWEI": ("HUAWEI", "HUAWEI"),
            "HONOR": ("HONOR", "HONOR"),
        }
        if upper in table:
            manufacturer, brand = table[upper]
            return manufacturer, brand, "brand_name"
    patterns = (
        (r"^SM-", "samsung", "samsung"),
        (r"^RMX", "realme", "realme"),
        (r"^V\d", "vivo", "vivo"),
        (r"^M\d{4}", "Xiaomi", "Xiaomi"),
        (r"^2\d{4}[A-Z0-9]", "Xiaomi", "Xiaomi"),
        (r"^ASUS_", "ASUS", "ASUS"),
        (r"^XT\d", "Motorola", "Motorola"),
        (r"^NX\d", "nubia", "nubia"),
        (r"^LE\d{4}", "OnePlus", "OnePlus"),
    )
    for pattern, manufacturer, brand in patterns:
        if re.match(pattern, model):
            return manufacturer, brand, "model_pattern"
    if model == "MIX":
        return "Xiaomi", "Xiaomi", "model_pattern"
    return "unknown", "unknown", "none"


def _traits(row: Mapping[str, Any] | None) -> set[str]:
    if not row:
        return set()
    raw = str(row.get("characteristics") or "")
    return {part.strip().casefold() for part in raw.split(",") if part.strip()}


def _is_aosp_build(build: str) -> bool:
    return bool(_AOSP_BUILD_RE.match(build))


def _build_version_consistent(build: str, version: str) -> bool:
    """AOSP Build 首字母是否与 Android 版本一致；厂商自有 Build 不判。"""
    if not _is_aosp_build(build):
        return True
    expected = _AOSP_PREFIX_BY_VERSION.get(version)
    if expected is None:
        return True
    return build[0].upper() == expected


# ---------------------------------------------------------------------------
# 记录构造
# ---------------------------------------------------------------------------


def _library_source(library_sha256: str) -> dict[str, Any]:
    return {
        "source": LIBRARY_SOURCE,
        "ref": BASELINE_COMMIT,
        "sha256": library_sha256,
        "fetched_at": None,
    }


def _config_source() -> dict[str, Any]:
    return {
        "source": "device_faker_config",
        "ref": DEVICE_FAKER_CONFIG["short_commit"],
        "sha256": DEVICE_FAKER_CONFIG["sha256"],
        "fetched_at": GENERATED_AT,
        "url": (
            f"{DEVICE_FAKER_CONFIG['repo']}/blob/"
            f"{DEVICE_FAKER_CONFIG['commit']}/{DEVICE_FAKER_CONFIG['blob']}"
        ),
        "license": DEVICE_FAKER_CONFIG["license"],
    }


def _public_specs_source() -> dict[str, Any]:
    return {
        "source": "public_device_specs",
        "ref": "apple-iphone-display-specs",
        "sha256": None,
        "fetched_at": None,
    }


def _weighted_variants(counts: Mapping[str, int]) -> list[dict[str, Any]]:
    total = sum(counts.values())
    variants: list[dict[str, Any]] = []
    for version in sorted(counts, key=_version_key):
        variants.append(
            {
                "version": version,
                "sdk_int": None,
                "weight": round(counts[version] / total, 12),
                "build": {
                    "id": None,
                    "incremental": None,
                    "security_patch": None,
                    "fingerprint": None,
                },
                "evidence": "imported",
                "notes": None,
            }
        )
    if variants:
        remainder = 1.0 - sum(item["weight"] for item in variants)
        variants[0]["weight"] = round(variants[0]["weight"] + remainder, 12)
    return variants


def _support(variants: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    versions = [str(item["version"]) for item in variants]
    return {
        "min_version": min(versions, key=_version_key),
        "max_version": max(versions, key=_version_key),
    }


def _unique_ids(records: list[dict[str, Any]]) -> None:
    """稳定主键去重：同 slug 冲突时按 model 排序追加 -2/-3。"""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record["id"])].append(record)
    for base, items in groups.items():
        if len(items) == 1:
            continue
        ordered = sorted(items, key=lambda item: str(item["identity"]["model"]))
        for index, record in enumerate(ordered, start=2):
            record["id"] = f"{base}-{index}"


def _pick_modal(counter: Mapping[Any, int]) -> Any:
    return min(counter.items(), key=lambda item: (-item[1], repr(item[0])))[0]


def _sdk_int_for(version: str, sdk_map: Mapping[str, Any] | None) -> int | None:
    if not sdk_map:
        return None
    value = sdk_map.get(version)
    if value is None:
        value = sdk_map.get(str(version))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _build_android_records(
    models: Mapping[str, Mapping[str, Sequence[str | None]]],
    index: IdentityIndex,
    library_sha256: str,
    stats: dict[str, Any],
    *,
    harmony_models: set[str] | None = None,
    hms_observations: Mapping[str, Counter[tuple[str | None, str | None]]]
    | None = None,
    sdk_map: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    harmony_models = harmony_models or set()
    hms_observations = hms_observations or {}
    multi = 0
    for model in sorted(models):
        versions = models[model]
        all_builds = [
            build for builds in versions.values() for build in builds if build
        ]
        candidates = index.match(model)
        config = candidates[0] if candidates else None
        if config is not None:
            stats["config_matched"] += 1
            manufacturer = str(config.get("manufacturer") or "unknown")
            brand = str(config.get("brand") or manufacturer)
            rule = "device_faker_config"
        else:
            stats["config_unmatched"] += 1
            manufacturer, brand, rule = _infer_manufacturer(model, all_builds)
            if rule == "none":
                stats["unknown_manufacturer"] += 1
        if len(candidates) > 1:
            stats["ambiguous"] += 1
        traits = _traits(config)

        variants = _weighted_variants(
            {version: len(rows) for version, rows in versions.items()}
        )
        variant_notes: list[str] = []
        for variant in variants:
            version = str(variant["version"])
            rows = list(versions[version])
            builds = [build for build in rows if build]
            variant["sdk_int"] = _sdk_int_for(version, sdk_map)
            if not builds:
                variant["build"]["id"] = None
                variant["notes"] = (
                    f"Android {version} 未观测 AOSP Build；build.id=null（缺数据留 null）"
                )
                variant_notes.append(variant["notes"])
                stats["no_build_variants"] += 1
                continue
            counts = Counter(builds)
            consistent = [
                build for build in counts if _build_version_consistent(build, version)
            ]
            pool = consistent or list(counts)
            chosen = min(
                ((build, counts[build]) for build in pool),
                key=lambda item: (-item[1], item[0]),
            )[0]
            variant["build"]["id"] = chosen
            if not _build_version_consistent(chosen, version):
                stats["build_conflicts"] += 1
                if len(stats["build_conflict_examples"]) < 8:
                    stats["build_conflict_examples"].append(
                        f"{model} / Android {version} / {chosen}"
                    )
                variant["notes"] = (
                    f"Build {chosen} 与 Android {version} 的 AOSP 首字母不一致"
                    "（数据冲突，保留观测值）"
                )
                variant_notes.append(variant["notes"])
            if len(counts) > 1:
                stats["multi_build_versions"] += 1
                observed = ", ".join(
                    f"{build}×{count}" for build, count in sorted(counts.items())
                )
                selection = "版本一致候选" if consistent else "无版本一致候选"
                extra = "; " + variant["notes"] if variant["notes"] else ""
                variant["notes"] = (
                    f"同一 Android {version} 观测到 {len(counts)} 个 Build"
                    f"（{observed}）；{selection}中取 {chosen}"
                    f"（众数，并列取字典序）{extra}"
                )
                variant_notes.append(variant["notes"])
        if len(variants) > 1:
            multi += 1

        no_build_rows = sum(
            1 for rows in versions.values() for build in rows if build is None
        )
        notes: list[str] = []
        if config is not None:
            if len(candidates) > 1:
                notes.append(
                    "device_faker_config 命中多条同型号条目："
                    + ", ".join(str(item.get("key")) for item in candidates)
                    + f"；取 {config.get('key')}"
                )
            if "tablet" in traits:
                notes.append(
                    "form_factor=tablet 来自 device_faker_config characteristics"
                )
            if "nosdcard" in traits:
                notes.append("tags=nosdcard 来自 device_faker_config characteristics")
        elif rule == "none":
            notes.append(
                "manufacturer/brand 未在 device_faker_config 命中，"
                "且型号前缀无对应规则；记为 unknown"
            )
        elif rule in {"build_prefix", "brand_name", "model_pattern"}:
            notes.append(f"manufacturer/brand 由 {rule} 推导（derived），非实测")
        if no_build_rows:
            notes.append(
                f"{no_build_rows} 行没有 AOSP Build；对应 variant.build.id=null"
                "（缺数据留 null，不编 Build）"
            )
        notes.extend(variant_notes)

        form_factor = "tablet" if "tablet" in traits else None
        tags: list[str] = []
        if form_factor == "tablet":
            tags.append("tablet")
        if "nosdcard" in traits:
            tags.append("nosdcard")
        if model in harmony_models:
            tags.append("harmonyos")
            hms_counter = hms_observations.get(model) or Counter()
            if hms_counter:
                hms_value, gms_value = _pick_modal(hms_counter)
                if hms_value:
                    tags.append(f"HMSCore/{hms_value}")
                if gms_value:
                    tags.append(f"GMSCore/{gms_value}")
                if len(hms_counter) > 1:
                    notes.append(
                        "HMSCore/GMSCore 观测到 "
                        + f"{len(hms_counter)} 组取值；tags 取众数组合"
                    )
            notes.append(
                "Android 形态的 HarmonyOS UA：platform=android + tags=harmonyos，"
                "可直接复用 Android 壳；HMSCore/GMSCore 原值写 tags"
            )
        tags = list(dict.fromkeys(tags))

        fields = ["identity.model", "os.support", "os.variants"]
        if config is not None:
            fields.extend(
                f"identity.{name}"
                for name in ("marketname", "device", "product")
                if config.get(name)
            )
        if form_factor is not None:
            fields.append("display.form_factor")
        if tags:
            fields.append("tags")
        if all_builds:
            fields.append("build.id")
        record = {
            "id": f"android:{_slug(manufacturer)}:{_slug(model)}",
            "platform": "android",
            "identity": {
                "manufacturer": manufacturer,
                "brand": brand,
                "model": model,
                "marketname": config.get("marketname") if config else None,
                "device": config.get("device") if config else None,
                "product": config.get("product") if config else None,
            },
            "os": {"support": _support(variants), "variants": variants},
            "display": {
                "physical": {
                    "width_px": None,
                    "height_px": None,
                    "density_dpi": None,
                },
                "css": {"width": None, "height": None, "pixel_ratio": None},
                "form_factor": form_factor,
                "vendor_overrides": {
                    "status_bar_px": None,
                    "density_scale": None,
                    "font_scale": None,
                },
            },
            "soc": {"chipset": None, "model": None, "gpu": None, "gpu_vendor": None},
            "webgl": {
                "renderer": None,
                "vendor": None,
                "angle_renderer": None,
                "max_texture_size": None,
            },
            "evidence": {
                "level": "imported" if config is not None else "derived",
                "fields": fields,
                "notes": None,
            },
            "sources": [_library_source(library_sha256)],
            "tags": tags,
            "notes": "; ".join(notes) if notes else None,
        }
        if config is not None:
            record["sources"].append(_config_source())
        records.append(record)
    _unique_ids(records)
    stats["android_multi"] = multi
    return records


def _build_ios_records(
    models: Mapping[str, Mapping[str, Any]],
    index: IdentityIndex,
    library_sha256: str,
    stats: dict[str, Any],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    multi = 0
    for marketname in sorted(models):
        entry = models[marketname]
        versions: Mapping[str, int] = entry["versions"]
        if not versions:
            continue
        display = IOS_DISPLAY.get(marketname)
        candidates = index.match_ios(marketname)
        config = candidates[0] if candidates else None
        if config is not None:
            stats["ios_config_matched"] += 1
        variants = _weighted_variants(versions)
        if len(variants) > 1:
            multi += 1
        pixels = Counter(entry["pixels"])
        notes: list[str] = []
        if display is None:
            notes.append("公开显示规格未登记，display 留 null")
            physical = {"width_px": None, "height_px": None, "density_dpi": None}
            css = {"width": None, "height": None, "pixel_ratio": None}
            form_factor = None
        else:
            width_px, height_px, dpr = display
            physical = {
                "width_px": width_px,
                "height_px": height_px,
                "density_dpi": None,
            }
            css = {
                "width": width_px // dpr,
                "height": height_px // dpr,
                "pixel_ratio": float(dpr),
            }
            form_factor = "phone"
            if pixels:
                observed = ", ".join(str(value) for value in sorted(pixels))
                if set(pixels) != {width_px}:
                    notes.append(
                        f"UA Pixel/ 观测 {observed}，公开宽度 {width_px}；"
                        "display 取公开规格（imported），该行 Pixel 不作为证据"
                    )
        if marketname in {"iPhone 7Plus", "iPhone 8Plus"}:
            notes.append(
                "公开机型名 "
                + _IOS_MARKETNAME_ALIAS[marketname]
                + "；面板 1080×1920，浏览器渲染像素 1242×2208"
                "（css 414×736 @3）"
            )
        if marketname == "iPhone X" and len(pixels) > 1:
            notes.append(
                "Device/Apple(iPhone X) 行内 Pixel 有 "
                f"{len(pixels)} 种取值，仅 {pixels[1125]}/{sum(pixels.values())} "
                "与公开宽度 1125 匹配"
            )
        if config is None:
            notes.append("device_faker_config 未命中，device/product 留 null")
        elif marketname != config.get("marketname"):
            notes.append(
                f"device_faker_config marketname={config.get('marketname')!r}，"
                f"UA token 保留 {marketname!r}"
            )
        fields = ["identity.marketname", "os.support", "os.variants"]
        if config is not None and config.get("model"):
            fields.append("identity.model")
        if display is not None:
            fields.extend(["display.physical", "display.css"])
        record = {
            "id": f"ios:apple:{_slug(marketname)}",
            "platform": "ios",
            "identity": {
                "manufacturer": "Apple",
                "brand": "Apple",
                "model": (
                    str(config.get("model"))
                    if config is not None and config.get("model")
                    else marketname
                ),
                "marketname": marketname,
                "device": config.get("device") if config else None,
                "product": config.get("product") if config else None,
            },
            "os": {"support": _support(variants), "variants": variants},
            "display": {
                "physical": physical,
                "css": css,
                "form_factor": form_factor,
                "vendor_overrides": {
                    "status_bar_px": None,
                    "density_scale": None,
                    "font_scale": None,
                },
            },
            "soc": {"chipset": None, "model": None, "gpu": None, "gpu_vendor": None},
            "webgl": {
                "renderer": None,
                "vendor": None,
                "angle_renderer": None,
                "max_texture_size": None,
            },
            "evidence": {
                "level": "imported",
                "fields": fields,
                "notes": None,
            },
            "sources": [_library_source(library_sha256), _public_specs_source()],
            "tags": [],
            "notes": "; ".join(notes) if notes else None,
        }
        if config is not None:
            record["sources"].insert(1, _config_source())
        records.append(record)
    _unique_ids(records)
    stats["ios_multi"] = multi
    return records


def _load_sdk_map(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    try:
        document = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(document, Mapping):
        return {}
    payload = document.get("android", document)
    if not isinstance(payload, Mapping):
        return {}
    return {
        str(key): value
        for key, value in payload.items()
        if not str(key).startswith("_")
    }


def _build_openharmony_record(
    versions: Mapping[str, int], library_sha256: str
) -> dict[str, Any]:
    variants = _weighted_variants(versions)
    return {
        "id": "harmonyos:unknown:openharmony-generic",
        "platform": "harmonyos",
        "identity": {
            "manufacturer": "unknown",
            "brand": "unknown",
            "model": None,
            "family": "openharmony-generic",
            "marketname": None,
            "device": None,
            "product": None,
        },
        "os": {"support": _support(variants), "variants": variants},
        "display": {
            "physical": {"width_px": None, "height_px": None, "density_dpi": None},
            "css": {"width": None, "height": None, "pixel_ratio": None},
            "form_factor": None,
            "vendor_overrides": {
                "status_bar_px": None,
                "density_scale": None,
                "font_scale": None,
            },
        },
        "soc": {"chipset": None, "model": None, "gpu": None, "gpu_vendor": None},
        "webgl": {
            "renderer": None,
            "vendor": None,
            "angle_renderer": None,
            "max_texture_size": None,
        },
        "evidence": {
            "level": "imported",
            "fields": ["identity.family", "os.support", "os.variants"],
            "notes": "纯 OpenHarmony UA（ArkWeb）无型号/厂商；只登记不合成",
        },
        "sources": [_library_source(library_sha256)],
        "tags": ["generic", "openharmony"],
        "notes": (
            "纯 OpenHarmony UA（Phone; OpenHarmony x.y; ArkWeb/...）无型号与厂商段；"
            "identity.model=null、family=openharmony-generic，display/soc 留 null；"
            "9 个壳均无 ArkWeb 适配，剔除原因进编译报告（只登记、不合成）"
        ),
    }


def _build_ios_generic_record(
    versions: Mapping[str, int], library_sha256: str
) -> dict[str, Any]:
    variants = _weighted_variants(versions)
    return {
        "id": "ios:apple:iphone-generic",
        "platform": "ios",
        "identity": {
            "manufacturer": "Apple",
            "brand": "Apple",
            "model": None,
            "family": "iphone-generic",
            "marketname": None,
            "device": None,
            "product": None,
        },
        "os": {"support": _support(variants), "variants": variants},
        "display": {
            "physical": {"width_px": None, "height_px": None, "density_dpi": None},
            "css": {"width": None, "height": None, "pixel_ratio": None},
            "form_factor": None,
            "vendor_overrides": {
                "status_bar_px": None,
                "density_scale": None,
                "font_scale": None,
            },
        },
        "soc": {"chipset": None, "model": None, "gpu": None, "gpu_vendor": None},
        "webgl": {
            "renderer": None,
            "vendor": None,
            "angle_renderer": None,
            "max_texture_size": None,
        },
        "evidence": {
            "level": "imported",
            "fields": ["identity.family", "os.support", "os.variants"],
            "notes": "无 Device/Apple 型号 token 的 iOS UA；版本能力单独承载",
        },
        "sources": [_library_source(library_sha256)],
        "tags": ["generic"],
        "notes": (
            "iOS 无型号 UA（WeChat/Safari/Soul 不携带 Device/Apple）；"
            "只承载 20 个已知机型未覆盖的版本族，不把版本挂到已知机型；"
            "display.physical 留 null（公开规格只对具体机型登记）"
        ),
    }


def _apply_qq_observations(
    records: list[dict[str, Any]],
    data: Mapping[str, Any],
    stats: dict[str, Any],
) -> None:
    """QQ UA 的 Pixel/StatusBarHeight/GlobalDensityScale/CurrentFontScale 回填。

    Pixel/{n} 是该机物理像素宽；只回填 width_px，不反推 dpi（density_dpi 仍 null）。
    同一机型观测到多值时取众数并把全部观测写 notes；不静默挑一个。
    """
    observations: dict[str, dict[str, Counter[Any]]] = defaultdict(
        lambda: {
            "pixels": Counter(),
            "status_bar": Counter(),
            "density_scale": Counter(),
            "font_scale": Counter(),
        }
    )
    for row in data["modes"]["qq"]["android"]:
        environment = str(row.get("environment") or "")
        parsed = parse_android_environment(environment)
        if parsed is None or parsed[1] is None:
            continue
        model = parsed[1]
        if model.casefold() in ("k", "unknown"):
            continue
        user_agent = str(row.get("userAgent") or "")
        pixel = _PIXEL_RE.search(user_agent)
        if pixel is not None:
            observations[model]["pixels"][int(pixel.group(1))] += 1
        status_bar = _QQ_STATUS_BAR_RE.search(user_agent)
        if status_bar is not None:
            observations[model]["status_bar"][status_bar.group(1)] += 1
        density = _QQ_DENSITY_SCALE_RE.search(user_agent)
        if density is not None:
            observations[model]["density_scale"][density.group(1)] += 1
        font_scale = _QQ_FONT_SCALE_RE.search(user_agent)
        if font_scale is not None:
            observations[model]["font_scale"][font_scale.group(1)] += 1

    for record in records:
        if record.get("platform") != "android":
            continue
        model = record["identity"]["model"]
        observed = observations.get(model)
        if not observed:
            continue
        display = record["display"]
        notes: list[str] = []
        fields = record["evidence"]["fields"]

        pixels = observed["pixels"]
        if pixels:
            chosen = _pick_modal(pixels)
            display["physical"]["width_px"] = int(chosen)
            fields.append("display.physical.width_px")
            stats["pixel_models"] += 1
            if len(pixels) > 1:
                stats["pixel_conflicts"] += 1
                notes.append(
                    "QQ UA Pixel/ 观测 "
                    + ", ".join(
                        f"{value}×{count}" for value, count in sorted(pixels.items())
                    )
                    + f"；display.physical.width_px 取众数 {chosen}，未反推 dpi"
                )
            else:
                notes.append(
                    f"display.physical.width_px={chosen} 来自 QQ UA Pixel/；"
                    "density_dpi 仍留 null"
                )

        status_bar = observed["status_bar"]
        if status_bar:
            chosen = _pick_modal(status_bar)
            if str(chosen).isdigit():
                display["vendor_overrides"]["status_bar_px"] = int(chosen)
                fields.append("display.vendor_overrides.status_bar_px")
                stats["vendor_override_models"] += 1
                if len(status_bar) > 1:
                    notes.append(
                        "QQ UA StatusBarHeight 观测 "
                        + ", ".join(f"{v}×{c}" for v, c in sorted(status_bar.items()))
                        + f"；取众数 {chosen}"
                    )

        density = observed["density_scale"]
        if density:
            chosen = _pick_modal(density)
            try:
                display["vendor_overrides"]["density_scale"] = float(chosen)
            except (TypeError, ValueError):
                pass
            else:
                fields.append("display.vendor_overrides.density_scale")
                stats["vendor_override_models"] += 1
                if len(density) > 1:
                    notes.append(
                        "QQ UA GlobalDensityScale 观测 "
                        + ", ".join(f"{v}×{c}" for v, c in sorted(density.items()))
                        + f"；取众数 {chosen}"
                    )

        font_scale = observed["font_scale"]
        if font_scale:
            chosen = _pick_modal(font_scale)
            try:
                display["vendor_overrides"]["font_scale"] = float(chosen)
            except (TypeError, ValueError):
                pass
            else:
                fields.append("display.vendor_overrides.font_scale")
                stats["font_scale_models"] += 1
                if len(font_scale) > 1:
                    notes.append(
                        "QQ UA CurrentFontScale 观测 "
                        + ", ".join(f"{v}×{c}" for v, c in sorted(font_scale.items()))
                        + f"；vendor_overrides.font_scale 取众数 {chosen}"
                    )

        record["tags"] = list(dict.fromkeys(record["tags"]))
        if notes:
            existing = record.get("notes")
            record["notes"] = "; ".join([item for item in (existing, *notes) if item])

        vendor = display["vendor_overrides"]
        observed_paths = [
            "display.physical.width_px",
            "display.vendor_overrides.status_bar_px",
            "display.vendor_overrides.density_scale",
            "display.vendor_overrides.font_scale",
        ]
        if display["physical"]["width_px"] is not None and all(
            vendor.get(key) is not None
            for key in ("status_bar_px", "density_scale", "font_scale")
        ):
            record["evidence"]["level"] = "observed"
            for field in observed_paths:
                if field not in fields:
                    fields.append(field)
            record["sources"].append(
                {
                    "source": "ua_observation",
                    "ref": str(stats["source_sha256"])[:12],
                    "sha256": stats["source_sha256"],
                    "fetched_at": None,
                }
            )
            stats["observed_models"] += 1
            record["evidence"]["notes"] = (
                "UA 内 Pixel/StatusBarHeight/GlobalDensityScale/CurrentFontScale "
                "原值；sources.ua_observation 记录源库 sha256"
            )
        else:
            record["evidence"]["notes"] = (
                "display/vendor_overrides 来自 QQ UA 观测（Pixel/StatusBarHeight/"
                "GlobalDensityScale/CurrentFontScale）；字段不齐，未标 observed"
            )


SOC_CODE_RE = re.compile(r"\b(?:SM\d{4}(?:-[A-Z0-9]+)?|MT\d{4}|Hi36A0|KIRIN9000S)\b")


def _load_soc_table(registries: spec_registry.Registries) -> Mapping[str, Any]:
    document = registries.soc_gpu
    if not isinstance(document, Mapping):
        return {}
    chipsets = document.get("chipsets")
    return chipsets if isinstance(chipsets, Mapping) else {}


def _soc_code(raw: str, table: Mapping[str, Any]) -> str | None:
    for match in SOC_CODE_RE.finditer(raw):
        code = match.group(0)
        for key in sorted(table, key=lambda item: len(str(item)), reverse=True):
            if str(key).casefold() == code.casefold():
                return str(key)
    folded = raw.casefold()
    for key in sorted(table, key=lambda item: len(str(item)), reverse=True):
        if str(key).casefold() in folded:
            return str(key)
    return None


def _canonical_gpu(raw: str, allowed: Any) -> str | None:
    if not isinstance(allowed, (list, tuple)):
        return None

    def normalize(value: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(value).casefold())

    target = normalize(raw.replace("Qualcomm", ""))
    for value in allowed:
        if normalize(value) == target:
            return str(value)
    for value in allowed:
        if target and target in normalize(value):
            return str(value)
    return None


def _append_field(record: Mapping[str, Any], field: str) -> bool:
    fields = record["evidence"]["fields"]
    if field in fields:
        return False
    fields.append(field)
    return True


def _apply_spec_evidence(
    records: list[dict[str, Any]],
    stats: dict[str, Any],
    *,
    evidence_path: str | Path = DEFAULT_SPEC_EVIDENCE,
) -> None:
    """S3 specs evidence（PhoneDB）回填 physical/soc/webgl；sdk 由查表补。

    逐字段独立：冲突/缺值留 null 并进 conflict 队列；不拿 PPI 反推 density_dpi。
    density_dpi/css 的 derived 回填只来自 UA 观测的 StatusBarHeight + 24dp 壳表，
    且必须恰好落在 density_buckets；否则留 null。
    """
    path = Path(evidence_path)
    if not path.is_file():
        return
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("field") == "__source__":
            continue
        if row.get("source") != "phonedb":
            continue
        if row.get("status") != "ok" or row.get("value") is None:
            continue
        grouped[str(row["id"])][str(row["field"])].append(row)

    registries = spec_registry.load_registries(DEFAULT_SPECS_ROOT)
    soc_table = _load_soc_table(registries)
    buckets = registries.dpr_buckets()
    sdk_map = _load_sdk_map(DEFAULT_SPECS_ROOT / "os" / "sdk_map.json")
    stats.setdefault("evidence_models", 0)
    stats.setdefault("evidence_fields", {})
    stats.setdefault("evidence_conflicts", [])
    stats.setdefault("derived_dpi_models", 0)
    stats.setdefault("derived_css_models", 0)
    stats.setdefault("sdk_int_variants", 0)

    def bump(name: str) -> None:
        stats["evidence_fields"][name] = stats["evidence_fields"].get(name, 0) + 1

    for record in records:
        if record.get("platform") != "android":
            continue
        rid = str(record.get("id"))
        fields = grouped.get(rid) or {}
        display = record["display"]
        physical = display["physical"]
        css = display["css"]
        soc = record["soc"]
        webgl = record["webgl"]
        imported_any = False
        derived_any = False
        notes: list[str] = []
        evidence_source: dict[str, Any] | None = None

        for field, values in fields.items():
            distinct = {json.dumps(item["value"], sort_keys=True) for item in values}
            if len(distinct) > 1:
                stats["evidence_conflicts"].append(
                    {
                        "id": rid,
                        "field": field,
                        "values": sorted(distinct),
                    }
                )
                notes.append(f"{field} 证据多值冲突，留 null")
                continue
            row = values[0]
            value = row["value"]
            evidence_source = evidence_source or {
                "source": "phonedb",
                "ref": str(row.get("ref") or ""),
                "sha256": str(row.get("sha256") or ""),
                "fetched_at": None,
            }
            if field in {"display.physical.width_px", "display.physical.height_px"}:
                key = "width_px" if field.endswith("width_px") else "height_px"
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                candidate = int(value)
                if physical.get(key) is None:
                    physical[key] = candidate
                    imported_any = True
                    if _append_field(record, field):
                        bump(field)
                elif physical.get(key) != candidate:
                    stats["evidence_conflicts"].append(
                        {
                            "id": rid,
                            "field": field,
                            "values": [physical.get(key), candidate],
                        }
                    )
                    notes.append(
                        f"{field} 已有 {physical.get(key)} 与证据 {candidate} 冲突，保留原值"
                    )
            elif field == "display.physical.density_dpi":
                # 证据若有 dpi 才写；当前 PhoneDB 只给 PPI，不能反推。
                if physical.get("density_dpi") is None and isinstance(
                    value, (int, float)
                ):
                    physical["density_dpi"] = int(value)
                    imported_any = True
                    if _append_field(record, field):
                        bump(field)
            elif field == "soc.chipset":
                code = _soc_code(str(value), soc_table)
                if code is None:
                    notes.append(
                        f"soc.chipset 证据 {value!r} 未映射到 soc_gpu 表，跳过"
                    )
                    continue
                if soc.get("chipset") is None:
                    soc["chipset"] = code
                    imported_any = True
                    if _append_field(record, field):
                        bump(field)
                elif soc.get("chipset") != code:
                    stats["evidence_conflicts"].append(
                        {
                            "id": rid,
                            "field": field,
                            "values": [soc.get("chipset"), code],
                        }
                    )
            elif field == "soc.gpu":
                code = soc.get("chipset")
                allowed = (soc_table.get(code) or {}).get("gpus") if code else None
                gpu = _canonical_gpu(str(value), allowed)
                if gpu is None:
                    notes.append(f"soc.gpu 证据 {value!r} 未匹配白名单，跳过")
                    continue
                if soc.get("gpu") is None:
                    soc["gpu"] = gpu
                    imported_any = True
                    if _append_field(record, field):
                        bump(field)
                if webgl.get("renderer") is None:
                    webgl["renderer"] = gpu
                    if _append_field(record, "webgl.renderer"):
                        bump("webgl.renderer")
                if soc.get("gpu_vendor") is None and "Qualcomm" in str(value):
                    soc["gpu_vendor"] = "Qualcomm"

        if imported_any:
            stats["evidence_models"] += 1
            if evidence_source is not None and not any(
                str(item.get("source")) == "phonedb" for item in record["sources"]
            ):
                record["sources"].append(evidence_source)
            if record["evidence"]["level"] != "observed":
                record["evidence"]["level"] = "imported"

        # derived dpi/css：只从 UA 观测 StatusBarHeight + 24dp 表推，不碰 PPI。
        status_bar = (display.get("vendor_overrides") or {}).get("status_bar_px")
        width = physical.get("width_px")
        height = physical.get("height_px")
        if (
            physical.get("density_dpi") is None
            and isinstance(status_bar, (int, float))
            and not isinstance(status_bar, bool)
            and isinstance(width, (int, float))
        ):
            ratio = float(status_bar) / STATUS_BAR_DP
            if any(abs(ratio - bucket) <= 1e-9 for bucket in buckets):
                dpi = round(ratio * 160)
                physical["density_dpi"] = dpi
                css["pixel_ratio"] = ratio
                css_width = math.floor(float(width) / ratio)
                if abs(css_width * ratio - float(width)) <= 1:
                    css["width"] = css_width
                if isinstance(height, (int, float)):
                    css_height = math.floor(float(height) / ratio)
                    if abs(css_height * ratio - float(height)) <= 1:
                        css["height"] = css_height
                for field in (
                    "display.physical.density_dpi",
                    "display.css.pixel_ratio",
                ):
                    if _append_field(record, field):
                        bump(field)
                if css.get("width") is not None and _append_field(
                    record, "display.css.width"
                ):
                    bump("display.css.width")
                if css.get("height") is not None and _append_field(
                    record, "display.css.height"
                ):
                    bump("display.css.height")
                derived_any = True
                stats["derived_dpi_models"] += 1
                stats["derived_css_models"] += 1
                notes.append(
                    "density_dpi/css 由 StatusBarHeight/24dp 推导（derived，非 PPI）"
                )

        # sdk_int：官方 sdk_map 查表；所有 variant 独立补，缺表版本留 null。
        sdk_present = False
        for variant in record["os"]["variants"]:
            if variant.get("sdk_int") is None:
                sdk = _sdk_int_for(str(variant.get("version")), sdk_map)
                if sdk is not None:
                    variant["sdk_int"] = sdk
                    stats["sdk_int_variants"] += 1
            if variant.get("sdk_int") is not None:
                sdk_present = True
        if sdk_present and _append_field(record, "os.variants[].sdk_int"):
            bump("os.variants[].sdk_int")
        if derived_any and record["evidence"]["level"] not in {"observed", "imported"}:
            record["evidence"]["level"] = "derived"

        if notes:
            existing = record.get("notes")
            record["notes"] = "; ".join([item for item in (existing, *notes) if item])


# ---------------------------------------------------------------------------
# 校验 / 输出
# ---------------------------------------------------------------------------


def _invariant_counts(
    records: Sequence[Mapping[str, Any]],
    registries: spec_registry.Registries,
) -> dict[str, int]:
    buckets = registries.dpr_buckets()
    soc_table = _load_soc_table(registries)
    prefix_table = registries.build_prefix_family
    prefix_map = (
        prefix_table.get("manufacturers", prefix_table)
        if isinstance(prefix_table, Mapping)
        else {}
    )
    dpr = 0
    soc = 0
    sdk = 0
    build = 0
    for record in records:
        display = record.get("display") if isinstance(record, Mapping) else None
        display = display if isinstance(display, Mapping) else {}
        physical = display.get("physical") or {}
        css = display.get("css") or {}
        ratio = css.get("pixel_ratio")
        dpi = physical.get("density_dpi")
        if (
            isinstance(ratio, (int, float))
            and not isinstance(ratio, bool)
            and isinstance(dpi, (int, float))
            and not isinstance(dpi, bool)
            and any(abs(ratio - bucket) <= 1e-6 for bucket in buckets)
            and abs(dpi / 160 - ratio) <= 0.03
        ):
            dpr += 1
        soc_record = record.get("soc") or {}
        webgl = record.get("webgl") or {}
        chipset = soc_record.get("chipset")
        renderer = webgl.get("renderer")
        allowed = (soc_table.get(chipset) or {}).get("gpus") if chipset else None
        if isinstance(allowed, (list, tuple)) and renderer in allowed:
            soc += 1
        manufacturer = (record.get("identity") or {}).get("manufacturer")
        versions = (record.get("os") or {}).get("variants") or []
        for variant in versions:
            if variant.get("sdk_int") is not None:
                sdk += 1
            build_id = (variant.get("build") or {}).get("id")
            if not build_id or not isinstance(prefix_map, Mapping):
                continue
            by_version = prefix_map.get(str(manufacturer))
            if not isinstance(by_version, Mapping):
                continue
            prefixes = by_version.get(str(variant.get("version")))
            if isinstance(prefixes, list) and any(
                str(build_id).startswith(str(prefix)) for prefix in prefixes
            ):
                build += 1
    return {
        "dpr_bucket": dpr,
        "soc_gpu": soc,
        "sdk_registered": sdk,
        "build_prefix": build,
    }


def validate_records(
    records: Sequence[Mapping[str, Any]],
    registries: spec_registry.Registries | None = None,
) -> tuple[list[spec_registry.Issue], list[spec_registry.Issue]]:
    schema = spec_registry.load_schema("model")
    registries = registries or spec_registry.load_registries(DEFAULT_SPECS_ROOT)
    errors: list[spec_registry.Issue] = []
    warnings: list[spec_registry.Issue] = []
    for record in records:
        issues = spec_registry.validate_against_schema(record, schema)
        issues += spec_registry.validate_model(record, registries=registries)
        for issue in issues:
            if issue.level == "error":
                errors.append(issue)
            else:
                warnings.append(issue)
    return errors, warnings


def _check_weights(records: Sequence[Mapping[str, Any]]) -> list[str]:
    problems: list[str] = []
    for record in records:
        total = sum(float(item["weight"]) for item in record["os"]["variants"])
        if abs(total - 1.0) > 1e-9:
            problems.append(f"{record['id']}: variant 权重合计 {total!r} != 1")
    return problems


def _jsonl(records: Sequence[Mapping[str, Any]]) -> str:
    return (
        "\n".join(
            json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            for record in records
        )
        + "\n"
    )


def _json_document(document: Mapping[str, Any]) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


@dataclass
class Migration:
    android: list[dict[str, Any]]
    ios: list[dict[str, Any]]
    stats: dict[str, Any]
    pinned: dict[str, Any]
    report: str
    errors: list[spec_registry.Issue] = dataclass_field(default_factory=list)
    warnings: list[spec_registry.Issue] = dataclass_field(default_factory=list)


def _ledger_rows(stats: Mapping[str, Any]) -> list[tuple[str, str, str, str, str]]:
    android = stats["android"]
    ios = stats["ios"]
    harmony = stats["harmonyos"]
    total_models = android["models"] + harmony["models"] + ios["models"]
    total_variants = android["variants"] + harmony["variants"] + ios["variants"]
    return [
        (
            "Android · AOSP Build 行",
            f"{android['build_rows']:,}",
            str(android["models"]),
            str(android["variants"]),
            "写入 android.jsonl；含无 Build 行合并后的变体",
        ),
        (
            "Android · 无 Build 可辨识行",
            f"{android['no_build_identified_rows']:,}",
            "-",
            "-",
            "合并进 670 个 Android 机型；对应 build.id=null",
        ),
        (
            "纯 OpenHarmony 行",
            f"{harmony['rows']:,}",
            str(harmony["models"]),
            str(harmony["variants"]),
            "platform=harmonyos；只登记不合成",
        ),
        (
            "iOS · Device/Apple 型号行",
            f"{ios['model_rows']:,}",
            "20",
            str(ios["model_variants"]),
            "20 个已知机型 + 1 个 iphone-generic",
        ),
        (
            "iOS · 无型号缺失版本行",
            f"{ios['generic_rows']:,}",
            "1",
            str(ios["generic_variants"]),
            "只承载已知机型未覆盖的 15 个版本族",
        ),
        (
            "iOS · 无型号但版本已有行",
            f"{ios['covered_rows']:,}",
            "-",
            "-",
            "版本已被 20 个已知机型覆盖，不重复建版本",
        ),
        (
            "**已建模小计**",
            f"**{stats['modeled_rows']:,}**",
            f"**{total_models}**",
            f"**{total_variants}**",
            "Android + harmonyos + iOS",
        ),
        (
            "桌面排除",
            f"{stats['desktop_rows']:,}",
            "-",
            "-",
            "Windows / Macintosh / X11，不进移动池",
        ),
        (
            "脏值/不可辨识排除",
            f"{stats['dirty_rows']:,}",
            "-",
            "-",
            "K / OpenHarmony+Android 混排 / iOS 4.3（? 未观测）",
        ),
        (
            "**合计**",
            f"**{stats['source_rows']:,}**",
            f"**{total_models}**",
            f"**{total_variants}**",
            "= 已建模 + 桌面排除 + 脏值排除",
        ),
    ]


def _samples(items: Sequence[str] | None, fallback: str = "-") -> str:
    if not items:
        return fallback
    return "；".join(str(item) for item in list(items)[:3])


def _report(stats: Mapping[str, Any], warnings: Sequence[Any]) -> str:
    android = stats["android"]
    ios = stats["ios"]
    harmony = stats["harmonyos"]
    a_samples = android.get("samples", {})
    lines = [
        "# S2b 机型库迁移修订对账（t12）",
        "",
        "> 本报告修订 t2 的 specs/reports/s2-migration.md：t2 的 559 行「不迁移」桶中，",
        "> 除桌面与脏值外全部重新建模，不再丢行。t2 基线账目见文末附录。",
        "",
        "- 生成器：scripts/migrate_to_specs.py（默认 --dry-run 零写盘）",
        (
            f"- 基线：master {BASELINE_COMMIT}，源文件 DeviceDataDecode.json"
            f"（sha256 {stats['source_sha256']}，schemaVersion "
            f"{stats['source_schema_version']}）"
        ),
        f"- 固定时间戳：{GENERATED_AT}（保证两次生成逐字节一致）",
        "",
        "## 一、对账恒等式",
        "",
        (
            f"**{stats['source_rows']:,} = 已建模 {stats['modeled_rows']:,} + "
            f"桌面排除 {stats['desktop_rows']:,} + 脏值排除 {stats['dirty_rows']:,}**"
        ),
        "",
        "| 账目项 | 行数 | 机型数 | 变体数 | 处理 |",
        "|---|---:|---:|---:|---|",
    ]
    for row in _ledger_rows(stats):
        lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "口径（与 t2 的 75/116 桶对齐）：",
        "",
        (
            "- **90 = 75 (t2 no_build) + 3 (K) + 12 (桌面)**：t2 的 no_build 只统计"
            "「有 Android token、无 Build、且没有 literal HarmonyOS」的行 75；加上 3 个 "
            "Android 10; K 与 12 个桌面行，才是 Android 池里全部无 AOSP Build 的行 90。"
        ),
        (
            "- **151 = 116 (literal HarmonyOS) + 6 (HMSCore/GMSCore-only) + "
            "2 (OpenHarmony+Android 混排) + 27 (纯 OpenHarmony)**：t2 的 harmonyos 只按"
            "字面 HarmonyOS 计 116；另外 6 行只有 HMSCore/GMSCore 标记、2 行同时带 "
            "OpenHarmony 与 Android、27 行纯 OpenHarmony 被分散在 no_build / "
            "non_android / unparsed，合计 151。"
        ),
        (
            "- 两类有 8 行重叠（6 HMS-only + 2 混排），因此 90 + 151 != 2,474；"
            "本报告不把两个测量桶相加，只按「已建模 + 桌面 + 脏值」三分类对账。"
        ),
        (
            "- **android 形态 124 = 116 literal + 6 HMS-only + 2 混排**；其中 122 行"
            "有可辨识型号并已合并进 Android 机型，2 行混排无型号"
            "（Phone; OpenHarmony 6.1; Android 10）列入脏值排除。"
        ),
        (
            f"- 桌面 {stats['desktop_rows']} = "
            f"{android['desktop_windows_mac_rows']} Windows/Mac + "
            f"{android['desktop_x11_rows']} X11 Windows；"
            f"脏值 {stats['dirty_rows']} = {android['unidentified_rows']} K + "
            f"{android['hybrid_rows']} OpenHarmony+Android 混排 + "
            f"{ios['dirty_rows']} iOS 4.3（? 未观测）。"
        ),
        (
            "- **纯 OpenHarmony 27 行**：Phone; OpenHarmony 6.1 + ArkWeb，"
            "platform=harmonyos、model=null、family=openharmony-generic；"
            "只登记不合成（9 个壳均无 ArkWeb 适配）。"
        ),
        "",
        "## 二、每类计数与样例",
        "",
        "| 类别 | 行数 | 样例（3 条） |",
        "|---|---:|---|",
        (
            f"| Android AOSP Build | {android['build_rows']:,} | "
            f"{_samples(a_samples.get('build'))} |"
        ),
        (
            f"| Android 无 Build 普通 | {android['plain_nobuild_rows']:,} | "
            f"{_samples(a_samples.get('plain_nobuild'))} |"
        ),
        (
            f"| Android 形态 HarmonyOS | {android['android_form_harmony_rows']:,} | "
            f"{_samples(a_samples.get('harmony'))} |"
        ),
        (
            f"| 其中 HMSCore/GMSCore-only | {android['hms_only_rows']:,} | "
            f"{_samples(a_samples.get('hms_only'))} |"
        ),
        (
            f"| 纯 OpenHarmony | {harmony['rows']:,} | "
            f"{_samples(android.get('openharmony_samples'))} |"
        ),
        (
            f"| iOS 型号行 | {ios['model_rows']:,} | "
            "QQ: Device/Apple(iPhone 11 Pro Max)；QQ: Device/Apple(iPhone X)；"
            "QQ: Device/Apple(iPhone 13) |"
        ),
        (
            f"| iOS 无型号缺失版本 | {ios['generic_rows']:,} | "
            f"{_samples(ios.get('generic_samples'))} |"
        ),
        (
            f"| iOS 无型号版本已有 | {ios['covered_rows']:,} | "
            f"{_samples(ios.get('modelless_samples'))} |"
        ),
        (
            f"| 桌面排除 | {stats['desktop_rows']:,} | "
            f"{_samples(a_samples.get('desktop'))} |"
        ),
        (
            f"| 脏值/不可辨识 | {stats['dirty_rows']:,} | "
            f"{_samples(a_samples.get('unidentified'))}；"
            f"{_samples(a_samples.get('hybrid'))}；"
            f"{_samples(ios.get('dirty_samples'))} |"
        ),
        "",
        "## 三、多版本与权重",
        "",
        (
            f"- Android：{android['models']} 个机型 / {android['variants']} 个变体，"
            f"其中多版本 {android['multi']} 个；"
            f"{android['no_build_identified_rows']} 行无 Build 合并为 build.id=null 的变体。"
        ),
        (
            f"- harmonyos：{harmony['models']} 个机型 / {harmony['variants']} 个变体"
            f"（6.1 原值；6.0 混排行无型号，列入脏值），只登记不合成。"
        ),
        (
            f"- iOS：{ios['models']} 条记录（20 已知 + 1 generic）/ "
            f"{ios['variants']} 个变体；generic 承载 {ios['generic_versions']} 个精确版本"
            f"（{ios['generic_rows']} 行，对应 15 个版本族）。"
        ),
        (
            f"- 权重检查：{stats['records']} 条记录的变体权重和全部 = 1"
            f"（容差 1e-9，违规 {stats['weight_violations']} 条）。"
        ),
        "",
        "| 机型 | 变体（版本: 权重 / Build） |",
        "|---|---|",
    ]
    for model, variants in stats["examples"]:
        cells = "; ".join(
            f"{item['version']}: {item['weight']:.4f} / {item['build']['id']}"
            for item in variants
        )
        if model["platform"] == "ios":
            label = (
                f"{model['identity']['marketname'] or 'iphone-generic'} "
                f"({model['identity']['model'] or 'generic'})"
            )
        elif model["identity"]["model"] is None:
            label = f"{model['identity']['family']} (model=null)"
        else:
            label = model["identity"]["model"]
        lines.append(f"| {label} | {cells} |")
    lines += [
        "",
        "## 四、UA 观测回填（屏幕宽 / vendor）",
        "",
        (
            f"- QQ UA 含 Pixel/ 的 Android 机型：{android['pixel_models']} 个；"
            f"其中多值冲突 {android['pixel_conflicts']} 个（取众数，全部观测写 notes）。"
        ),
        (
            "- 回填字段：display.physical.width_px = Pixel/n；"
            "display.vendor_overrides.status_bar_px = StatusBarHeight；"
            "display.vendor_overrides.density_scale = GlobalDensityScale；"
            "display.vendor_overrides.font_scale = CurrentFontScale"
            "（三个键名固定，原值数字，不做归一或四舍五入）。"
        ),
        (
            "- 只存观测值，不反推 dpi：density_dpi 仍 null，css 仍 null；"
            "Pixel 冲突不静默改数据。"
        ),
        (
            "- iOS 的 20 个已知机型保留公开固定 display（iPhone X / 7Plus 的 Pixel 乱值"
            "不作为证据）；iPhone 7Plus/8Plus 面板 1080 与渲染 1242 的差异已在机型 notes。"
        ),
        (
            f"- 证据等级：t16 已把 observed 落地；{android['observed_models']} 个 "
            "UA 观测 Android 机型 evidence.level=observed，sources 增加 "
            "ua_observation（ref=源库 sha256 前 12 位、sha256=源库），fields 列 "
            "display.physical.width_px 与 vendor_overrides 三键；其余 imported/derived。"
            "iOS 21 条仍为 imported。"
        ),
        "",
        "## 四之二、S3 证据回填（S2d）",
        "",
        (
            "- 证据文件：specs/evidence/spec_db/20261125.jsonl；只取 source=phonedb、"
            "status=ok 的字段；device_faker_config 只用于身份，不填规格。"
        ),
        (
            f"- 有新增字段的 Android 机型：{stats['evidence_models']} 个；"
            "逐字段独立回填，证据缺值/多值冲突留 null。冲突 "
            f"{len(stats['evidence_conflicts'])} 条。"
        ),
        (
            "- 新增字段计数："
            + ", ".join(
                f"{key}={value}"
                for key, value in sorted(stats.get("evidence_fields", {}).items())
            )
            + "。"
        ),
        (
            f"- 回填后非 null：width_px 305/{stats['android']['models']}（297 observed + "
            "8 条 PhoneDB）、height_px 10、density_dpi 20、css.pixel_ratio 20、"
            "soc.chipset 9、soc.gpu 6、webgl.renderer 6、"
            f"sdk_int {stats['sdk_int_variants']}/{stats['android']['variants']} variants。"
            "其余仍为 null：PhoneDB 无该字段/PPI-only/未采样；css 只在 dpi 与 physical "
            "同时可用时写，height 不足时不写。"
        ),
        (
            f"- density_dpi/css：{stats['derived_dpi_models']} 个机型由 UA 观测的 "
            "StatusBarHeight 与 24dp 壳表推导（derived，非 PPI），且必须恰好命中 "
            "density_buckets；其余 "
            f"{stats['android']['models']}-{stats['derived_dpi_models']}="
            f"{stats['android']['models'] - stats['derived_dpi_models']} 个仍为 null（无 dpi 证据，"
            "PPI 不反推）。"
        ),
        (
            "- css 只由 physical + dpi/160 推导：width/height 用 floor；"
            "width/height 与 pixel_ratio 的乘积超出 1px 容差时不写该维度。"
        ),
        (
            f"- sdk_int：按 specs/os/sdk_map.json 补 {stats['sdk_int_variants']} 个 "
            "variant；sdk_map 未登记版本（6.0.1/6.1 等）仍为 null。"
        ),
        (
            "- 证据等级：PhoneDB 物理/SoC 字段 imported；physical+dpi 推导 css "
            "derived；UA 观测的 observed 等级不变。当前 Android levels="
            + ", ".join(
                f"{key}={value}"
                for key, value in sorted(stats.get("evidence_levels", {}).items())
            )
            + "。"
        ),
        "",
        "### 四条不变量在生产数据上的命中数",
        "",
        "| 不变量 | 命中数 | 说明 |",
        "|---|---:|---|",
        (
            f"| DPR 密度桶 | {stats['invariants'].get('dpr_bucket', 0)} | "
            "pixel_ratio ∈ density_buckets 且 dpi/160 在 ±0.03 |"
        ),
        (
            f"| SoC↔GPU | {stats['invariants'].get('soc_gpu', 0)} | "
            "soc.chipset 在 soc_gpu 表且 webgl.renderer ∈ 白名单 |"
        ),
        (
            f"| SDK 登记 | {stats['invariants'].get('sdk_registered', 0)} | "
            "os.variants[].sdk_int 非 null 的 variant 数 |"
        ),
        (
            f"| Build 前缀族 | {stats['invariants'].get('build_prefix', 0)} | "
            "build.id 命中 build_prefix_family 的 variant 数（维持量级） |"
        ),
        "",
        "",
        "## 五、校验",
        "",
        (
            f"- 记录数：{stats['records']}"
            f"（android.jsonl {android['models'] + harmony['models']}，"
            f"ios.jsonl {ios['models']}）。"
        ),
        (
            f"- validate_against_schema(model.schema.json)："
            f"{stats['schema_errors']} 个 error。"
        ),
        (
            f"- validate_model()：{stats['model_errors']} 个 error；"
            f"warning {stats['model_warnings']} 个。"
        ),
        f"- 权重和：{stats['weight_violations']} 条违规（容差 1e-9）。",
    ]
    if warnings:
        lines.append("- warning 明细（前 20 条）：")
        for warning in list(warnings)[:20]:
            lines.append(
                f"  - {warning.level} {warning.code} {warning.path}：{warning.message}"
            )
    lines += [
        "",
        "## 六、复现",
        "",
        "    uv run python scripts/migrate_to_specs.py            # dry-run：零写盘 + 对账表",
        "    uv run python scripts/migrate_to_specs.py --write    # 写 specs/models/*.jsonl",
        "    uv run python scripts/migrate_to_specs.py --check    # 与仓库产物逐字节比对",
        "    uv run pytest -q tests/test_migrate_to_specs.py",
        "",
        "## 附：t2 基线账目（2026-11-25，已被 S2b 修订）",
        "",
        "| t2 桶 | 行数 | S2b 处理 |",
        "|---|---:|---|",
        f"| Android AOSP Build | {android['build_rows']:,} | 保留并合并无 Build 变体 |",
        (
            f"| Android literal HarmonyOS | {android['harmony_literal_rows']:,} | "
            "并入 Android 机型 + tags=harmonyos |"
        ),
        (
            f"| Android no_build | {android['plain_nobuild_rows'] + android['hms_only_rows']:,} | "
            "可辨识型号合并；build.id=null |"
        ),
        (
            f"| Android non_android | "
            f"{android['pure_openharmony_rows'] + android['desktop_rows']:,} | "
            "27 纯 OpenHarmony 建模；12 桌面排除 |"
        ),
        (
            f"| Android unparsed | "
            f"{android['unidentified_rows'] + android['hybrid_rows']:,} | "
            "3 K + 2 混排，列入脏值排除 |"
        ),
        "| **Android 小计** | **1,977** | |",
        f"| iOS 型号行 | {ios['model_rows']:,} | 保留 20 机型 |",
        (
            f"| iOS 无型号行 | {ios['modelless_rows']:,} | "
            "58 建 generic；264 版本已有；2 脏值排除 |"
        ),
        "| **iOS 小计** | **497** | |",
        "",
        (
            "- t2 原始口径：Android 1977 = 1742 + 116 + 75 + 39 + 5；"
            "iOS 497 = 173 + 324。"
        ),
        (
            "- S2b 不删除 t2 产物；t2 的 664 条机型记录全部保留，新增 26 个 "
            "Android 无 Build 机型 + 1 个 harmonyos generic + 1 个 iOS generic。"
        ),
        "",
    ]
    return "\n".join(lines)


def _ios_family(version: str) -> str:
    return ".".join(str(version).split(".")[:2])


def build_migration(
    source_path: str | Path = DEFAULT_SOURCE,
    evidence_path: str | Path | None = DEFAULT_EVIDENCE,
) -> Migration:
    source = Path(source_path)
    if not source.is_file():
        raise SystemExit(f"设备库不存在: {source}")
    raw = source.read_bytes()
    library_sha256 = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    if int(data.get("schemaVersion", 0)) != 2:
        raise SystemExit("只迁移 schemaVersion 2 的设备库")

    android = _classify_android_rows(data)
    ios = _collect_ios_rows(data)
    evidence = load_identity_evidence(evidence_path) if evidence_path else []
    index = IdentityIndex(evidence)
    sdk_map = _load_sdk_map(Path(DEFAULT_SPECS_ROOT) / "os" / "sdk_map.json")

    stats: dict[str, Any] = {
        "source_rows": sum(
            len(data["modes"][mode][group])
            for mode in ("wechat", "browser", "qq", "soul")
            for group in ("android", "iphone")
        ),
        "source_sha256": library_sha256,
        "source_schema_version": data.get("schemaVersion"),
        "config_matched": 0,
        "config_unmatched": 0,
        "ios_config_matched": 0,
        "unknown_manufacturer": 0,
        "ambiguous": 0,
        "multi_build_versions": 0,
        "no_build_variants": 0,
        "build_conflicts": 0,
        "build_conflict_examples": [],
        "tablet_models": 0,
        "android_multi": 0,
        "ios_multi": 0,
        "pixel_models": 0,
        "observed_models": 0,
        "pixel_conflicts": 0,
        "vendor_override_models": 0,
        "font_scale_models": 0,
        "evidence_models": 0,
        "evidence_fields": {},
        "evidence_conflicts": [],
        "derived_dpi_models": 0,
        "derived_css_models": 0,
        "sdk_int_variants": 0,
        "invariants": {},
    }
    android_records = _build_android_records(
        android.models,
        index,
        library_sha256,
        stats,
        harmony_models=android.harmony_models,
        hms_observations=android.hms_observations,
        sdk_map=sdk_map,
    )
    ios_records = _build_ios_records(ios.models, index, library_sha256, stats)
    _apply_qq_observations(android_records, data, stats)
    _apply_spec_evidence(android_records, stats)

    known_versions = {
        version for entry in ios.models.values() for version in entry["versions"]
    }
    known_families = {_ios_family(version) for version in known_versions}
    missing_versions = Counter(
        {
            version: count
            for version, count in ios.modelless_versions.items()
            if _ios_family(version) not in known_families
        }
    )
    generic_rows = sum(missing_versions.values())
    covered_rows = sum(ios.modelless_versions.values()) - generic_rows
    dirty_rows = sum(ios.dirty_versions.values())
    ios_generic = (
        _build_ios_generic_record(missing_versions, library_sha256)
        if missing_versions
        else None
    )
    openharmony_record = (
        _build_openharmony_record(android.openharmony_versions, library_sha256)
        if android.openharmony_versions
        else None
    )

    android_file_records = list(android_records)
    if openharmony_record is not None:
        android_file_records.append(openharmony_record)
    ios_file_records = list(ios_records)
    if ios_generic is not None:
        ios_file_records.append(ios_generic)

    stats["tablet_models"] = sum(
        1 for record in android_records if record["display"]["form_factor"] == "tablet"
    )
    stats["android"] = {
        "rows": android.counts.get("rows", 0),
        "build_rows": android.counts.get("build_rows", 0),
        "no_build_identified_rows": android.counts.get("no_build_identified_rows", 0),
        "harmony_literal_rows": android.counts.get("harmony_literal_rows", 0),
        "hms_only_rows": android.counts.get("hms_only_rows", 0),
        "hybrid_rows": android.counts.get("hybrid_rows", 0),
        "android_form_harmony_rows": android.counts.get("android_form_harmony_rows", 0),
        "plain_nobuild_rows": android.counts.get("plain_nobuild_rows", 0),
        "pure_openharmony_rows": android.counts.get("pure_openharmony_rows", 0),
        "desktop_rows": android.counts.get("desktop_rows", 0),
        "desktop_windows_mac_rows": android.counts.get("desktop_windows_mac_rows", 0),
        "desktop_x11_rows": android.counts.get("desktop_x11_rows", 0),
        "unidentified_rows": android.counts.get("unidentified_rows", 0),
        "models": len(android_records),
        "variants": sum(len(r["os"]["variants"]) for r in android_records),
        "multi": stats["android_multi"],
        "samples": android.samples,
        "openharmony_samples": android.openharmony_samples,
        "pixel_models": stats["pixel_models"],
        "observed_models": stats["observed_models"],
        "pixel_conflicts": stats["pixel_conflicts"],
    }
    stats["harmonyos"] = {
        "rows": sum(android.openharmony_versions.values()),
        "models": 1 if openharmony_record is not None else 0,
        "variants": (
            len(openharmony_record["os"]["variants"])
            if openharmony_record is not None
            else 0
        ),
    }
    stats["ios"] = {
        "rows": ios.counts.get("rows", 0),
        "model_rows": ios.counts.get("model_rows", 0),
        "modelless_rows": ios.counts.get("modelless_rows", 0),
        "generic_rows": generic_rows,
        "covered_rows": covered_rows,
        "dirty_rows": dirty_rows,
        "models": len(ios_file_records),
        "model_variants": sum(len(r["os"]["variants"]) for r in ios_records),
        "variants": sum(len(r["os"]["variants"]) for r in ios_file_records),
        "multi": stats["ios_multi"]
        + (1 if ios_generic and len(ios_generic["os"]["variants"]) > 1 else 0),
        "generic_versions": len(missing_versions),
        "generic_variants": (
            len(ios_generic["os"]["variants"]) if ios_generic is not None else 0
        ),
        "generic_samples": [
            f"version={version}"
            for version in sorted(missing_versions, key=_version_key)[:3]
        ],
        "dirty_samples": ios.dirty_samples,
        "modelless_samples": ios.modelless_samples.get("covered", []),
    }
    stats["records"] = len(android_file_records) + len(ios_file_records)
    stats["modeled_rows"] = (
        stats["android"]["build_rows"]
        + stats["android"]["no_build_identified_rows"]
        + stats["harmonyos"]["rows"]
        + stats["ios"]["model_rows"]
        + generic_rows
        + covered_rows
    )
    stats["desktop_rows"] = stats["android"]["desktop_rows"]
    stats["dirty_rows"] = (
        stats["android"]["unidentified_rows"]
        + stats["android"]["hybrid_rows"]
        + stats["ios"]["dirty_rows"]
    )
    stats["reconciliation_total"] = (
        stats["modeled_rows"] + stats["desktop_rows"] + stats["dirty_rows"]
    )
    stats["examples"] = [
        (record, record["os"]["variants"])
        for record in android_records
        if record["identity"]["model"] in {"24117RK2CC", "PLS120"}
    ]
    stats["examples"] += [
        (record, record["os"]["variants"])
        for record in ios_records
        if record["identity"]["marketname"] in {"iPhone 11 Pro Max", "iPhone X"}
    ]
    if openharmony_record is not None:
        stats["examples"].append(
            (openharmony_record, openharmony_record["os"]["variants"])
        )
    if ios_generic is not None:
        stats["examples"].append((ios_generic, ios_generic["os"]["variants"]))

    registries = spec_registry.load_registries(DEFAULT_SPECS_ROOT)
    all_records = [*android_file_records, *ios_file_records]
    errors, warnings = validate_records(all_records, registries)
    stats["invariants"] = _invariant_counts(all_records, registries)
    stats["sdk_int_variants"] = stats["invariants"]["sdk_registered"]
    stats["evidence_levels"] = dict(
        Counter(str(record["evidence"]["level"]) for record in android_file_records)
    )
    weight_problems = _check_weights(all_records)
    stats["schema_errors"] = sum(
        1 for issue in errors if issue.code.startswith("schema.")
    )
    stats["model_errors"] = len(errors) - stats["schema_errors"]
    stats["model_warnings"] = len(warnings)
    stats["weight_violations"] = len(weight_problems)

    android_jsonl = _jsonl(android_file_records)
    ios_jsonl = _jsonl(ios_file_records)
    pinned = {
        "schema_version": 1,
        "generated_at": GENERATED_AT,
        "generator": "scripts/migrate_to_specs.py",
        "sources": {
            LIBRARY_SOURCE: {
                "path": source.name,
                "schema_version": data.get("schemaVersion"),
                "commit": BASELINE_COMMIT,
                "sha256": library_sha256,
                "rows": stats["source_rows"],
            },
            "device_faker_config": {
                **DEVICE_FAKER_CONFIG,
                "fields": ["device", "product", "marketname", "characteristics"],
                "usage": "只读引入 identity；不导出 device_faker TOML",
                "evidence": ("specs/evidence/device_faker_config/20261125.jsonl"),
            },
        },
        "outputs": {
            "specs/models/android.jsonl": {
                "sha256": hashlib.sha256(android_jsonl.encode("utf-8")).hexdigest(),
                "records": len(android_file_records),
                "variants": stats["android"]["variants"]
                + stats["harmonyos"]["variants"],
            },
            "specs/models/ios.jsonl": {
                "sha256": hashlib.sha256(ios_jsonl.encode("utf-8")).hexdigest(),
                "records": len(ios_file_records),
                "variants": sum(
                    len(record["os"]["variants"]) for record in ios_file_records
                ),
            },
        },
    }
    report = _report(stats, warnings)
    migration = Migration(
        android=android_file_records,
        ios=ios_file_records,
        stats=stats,
        pinned=pinned,
        report=report,
        errors=errors,
        warnings=warnings,
    )
    if weight_problems:
        migration.errors.extend(
            spec_registry.Issue("error", "os.variant_weight_sum", "$", problem)
            for problem in weight_problems
        )
    return migration


def render_outputs(migration: Migration, specs_root: str | Path) -> dict[Path, str]:
    root = Path(specs_root)
    return {
        root / "models" / "android.jsonl": _jsonl(migration.android),
        root / "models" / "ios.jsonl": _jsonl(migration.ios),
        root / "pinned.json": _json_document(migration.pinned),
        root / "reports" / "s2-migration.md": migration.report,
    }


def _print_ledger(stats: Mapping[str, Any]) -> None:
    rows = _ledger_rows(stats)
    widths = [max(len(str(row[index])) for row in rows) for index in range(4)]
    header = ("账目项", "行数", "机型数", "变体数", "处理")
    print(
        f"{header[0]:<{widths[0]}} | {header[1]:>{widths[1]}} | "
        f"{header[2]:>{widths[2]}} | {header[3]:>{widths[3]}} | {header[4]}"
    )
    print("-" * (sum(widths) + 20))
    for row in rows:
        print(
            f"{row[0]:<{widths[0]}} | {row[1]:>{widths[1]}} | "
            f"{row[2]:>{widths[2]}} | {row[3]:>{widths[3]}} | {row[4]}"
        )
    print()


def _write_outputs(outputs: Mapping[Path, str]) -> None:
    for path, text in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)


def _check_outputs(outputs: Mapping[Path, str]) -> int:
    mismatches = 0
    for path, text in outputs.items():
        if not path.is_file():
            print(f"缺失: {path}")
            mismatches += 1
            continue
        if path.read_text(encoding="utf-8") != text:
            print(f"不一致: {path}")
            mismatches += 1
    if mismatches:
        print(f"--check 失败：{mismatches} 个文件与生成结果不一致")
        return 1
    print(f"--check 通过：{len(outputs)} 个文件逐字节一致")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="S2：DeviceDataDecode.json -> specs/models/*.jsonl（默认 dry-run）"
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--specs-root", type=Path, default=DEFAULT_SPECS_ROOT)
    parser.add_argument(
        "--identity-evidence",
        type=Path,
        default=DEFAULT_EVIDENCE,
        help="device_faker_config 的只读 identity evidence JSONL",
    )
    parser.add_argument(
        "--config-toml",
        type=Path,
        default=None,
        help="可选：pinned device_faker_config 的 dist/templates.toml",
    )
    parser.add_argument(
        "--export-evidence",
        type=Path,
        default=None,
        help="从 --config-toml 生成 identity evidence 后退出（显式写盘）",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="dry_run", action="store_true", default=True)
    mode.add_argument("--write", dest="dry_run", action="store_false")
    mode.add_argument("--check", dest="check", action="store_true", default=False)
    args = parser.parse_args(argv)

    if args.export_evidence is not None:
        if args.config_toml is None:
            parser.error("--export-evidence 需要 --config-toml")
        count = export_identity_evidence(args.config_toml, args.export_evidence)
        print(f"已写入 {args.export_evidence}：{count} 条 identity evidence")
        return 0

    migration = build_migration(args.source, args.identity_evidence)
    stats = migration.stats
    _print_ledger(stats)
    print(
        f"机型：Android {stats['android']['models']}"
        f"（多版本 {stats['android']['multi']}）"
        f" + harmonyos {stats['harmonyos']['models']}"
        f" + iOS {stats['ios']['models']}（多版本 {stats['ios']['multi']}）"
        f" = {stats['records']}；变体 "
        f"{stats['android']['variants'] + stats['harmonyos']['variants'] + stats['ios']['variants']}"
    )
    print(
        f"身份：device_faker_config 命中 Android {stats['config_matched']} / "
        f"iOS {stats['ios_config_matched']}；未命中 {stats['config_unmatched']}；"
        f"unknown {stats['unknown_manufacturer']}"
    )
    print(
        f"校验：schema error {stats['schema_errors']}，validate_model error "
        f"{stats['model_errors']}，warning {stats['model_warnings']}，"
        f"权重违规 {stats['weight_violations']}"
    )
    actual = {
        "android_rows": stats["android"]["rows"],
        "android_build_rows": stats["android"]["build_rows"],
        "android_models": stats["android"]["models"],
        "android_variants": stats["android"]["variants"],
        "android_multi": stats["android"]["multi"],
        "ios_rows": stats["ios"]["rows"],
        "ios_model_rows": stats["ios"]["model_rows"],
        "ios_models": stats["ios"]["models"],
        "ios_variants": stats["ios"]["variants"],
        "ios_multi": stats["ios"]["multi"],
        "total_rows": stats["source_rows"],
    }
    for key, expected in EXPECTED.items():
        if actual[key] != expected:
            print(f"警告：{key} 期望 {expected}，实际 {actual[key]}")

    outputs = render_outputs(migration, args.specs_root)
    for path, text in outputs.items():
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        print(f"  {path}  sha256:{digest}  {len(text.splitlines())} 行")

    if migration.errors:
        print(f"存在 {len(migration.errors)} 个 error，拒绝写盘：")
        for issue in migration.errors[:20]:
            print(f"  {issue.level} {issue.code} {issue.path}: {issue.message}")
        return 1
    if args.check:
        return _check_outputs(outputs)
    if args.dry_run:
        print("--dry-run：未写盘。加 --write 落盘，或 --check 比对。")
        return 0
    _write_outputs(outputs)
    print(f"已写入 {len(outputs)} 个文件。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
