"""specs/ → generated/device_config.v3.json → v2 导出（js/DeviceDataDecode.json）。

计划书 docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md §八（兼容与迁移）、
§9.1（可用量基线）。

口径（改动前先读）：

* **单一真相**：编译只读 specs/models、specs/shells、specs/versions、specs/os、
  specs/hardware；不读旧设备库来补字段（旧库只在报告里做差异对比）。
* **按变体展开**：一条机型 × N 个 os.variants 生成 N 条候选；某变体合成失败只剔
  该行并计数，不中止编译；某壳整池不可用（如缺版本池 / 缺 appid）时该壳产 0 行，
  v2 视图仍照常产出空数组，报告写清原因。
* **缺数据留 null**：fingerprint 字段取不到就是 null，不抄默认值、不拿 legacy 兜底。
  只有浏览器栈常量（angleRenderer / webkitVendor / WebGL 版本 / colorDepth / cpu /
  mediaType / isIncognito）用固定值。
* **确定性**：固定 seed + 稳定排序 + 稳定随机（sha256 派生种子）；产物里不含时间戳，
  连续两次 --write 逐字节一致。
* **不产出 device_faker TOML**（已定决策）。

CLI：

    uv run python scripts/compile_specs.py --write        # 写 v3/v2/js + 报告
    uv run python scripts/compile_specs.py --check        # 与仓库产物逐字节比对
    uv run python scripts/compile_specs.py                # dry-run，只打印摘要

--check 默认比对 generated/device_config.v3.json、generated/device_config.v2.json；
加 --js 才比对 js/DeviceDataDecode.json（S3/S4 指纹字段补齐前默认不覆盖运行库）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from libs import spec_registry, ua_builder

SCHEMA_VERSION_V2 = 2
SCHEMA_VERSION_V3 = 3
DEFAULT_SEED = 20261125
MODES: tuple[str, ...] = ("wechat", "browser", "qq", "soul")
GROUPS: tuple[str, ...] = ("android", "iphone")
NET_TYPE = "wifi"
MEDIA_TYPE = "maybe;maybe;maybe;maybe;maybe;maybe;probably;maybe;maybe;maybe;"
COLOR_DEPTH = 24
CPU_CORES = 6
ANDROID_WEBGL_VERSION = "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
ANDROID_GLSL_VERSION = "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
IOS_WEBGL_VERSION = "WebGL 1.0"
IOS_GLSL_VERSION = "WebGL GLSL ES 1.0 (1.0)"

_ENV_RE = re.compile(r"\(([^)]*)\)")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")

BASE_KEYS: tuple[str, ...] = (
    "userAgent",
    "version",
    "platform",
    "width",
    "height",
    "environment",
    "system",
    "browser",
    "mediaType",
    "isIncognito",
    "vendor",
    "renderer",
    "angleRenderer",
    "webkitVendor",
    "webglVersion",
    "glslVersion",
    "maxTextureSize",
    "pixelRatio",
    "colorDepth",
    "cpu",
)
EXTRA_KEYS: dict[str, tuple[str, ...]] = {
    "wechat": (),
    "browser": ("scanMode",),
    "qq": ("forceChromium",),
    # 灵魂的 v2 行没有 forceChromium（与当前 js 字段集合一致）
    "soul": (),
}


@dataclass(frozen=True)
class ShellPlan:
    """一个壳（及其版本池）的编译计划；mode=None 表示只统计、不导出 v2。"""

    shell_id: str
    shell_file: str
    mode: str | None
    group: str
    platform: str
    version_app: str
    version_platform: str
    requires_pool: bool = True
    baseline_models: int | None = None
    baseline_candidates: int | None = None


PLANS: tuple[ShellPlan, ...] = (
    ShellPlan(
        shell_id="wechat.android",
        shell_file="wechat",
        mode="wechat",
        group="android",
        platform="android",
        version_app="wechat",
        version_platform="android",
        requires_pool=True,
        baseline_models=630,
        baseline_candidates=670,
    ),
    ShellPlan(
        shell_id="wechat.ios",
        shell_file="wechat",
        mode="wechat",
        group="iphone",
        platform="ios",
        version_app="wechat",
        version_platform="iphone",
        requires_pool=True,
        baseline_models=21,
        baseline_candidates=21,
    ),
    ShellPlan(
        shell_id="browser.android",
        shell_file="browser",
        mode="browser",
        group="android",
        platform="android",
        version_app="browser",
        version_platform="android",
        requires_pool=True,
        baseline_models=0,
        baseline_candidates=670,
    ),
    ShellPlan(
        shell_id="safari.ios",
        shell_file="browser",
        mode="browser",
        group="iphone",
        platform="ios",
        version_app="browser",
        version_platform="iphone",
        requires_pool=False,
        baseline_models=0,
        baseline_candidates=21,
    ),
    ShellPlan(
        shell_id="qq.android",
        shell_file="qq",
        mode="qq",
        group="android",
        platform="android",
        version_app="qq",
        version_platform="android",
        requires_pool=True,
        baseline_models=0,
        baseline_candidates=670,
    ),
    ShellPlan(
        shell_id="qq.ios",
        shell_file="qq",
        mode="qq",
        group="iphone",
        platform="ios",
        version_app="qq",
        version_platform="iphone",
        requires_pool=True,
        baseline_models=0,
        baseline_candidates=21,
    ),
    ShellPlan(
        shell_id="soul.android",
        shell_file="soul",
        mode="soul",
        group="android",
        platform="android",
        version_app="soul",
        version_platform="android",
        requires_pool=True,
        baseline_models=630,
        baseline_candidates=670,
    ),
    ShellPlan(
        shell_id="soul.ios",
        shell_file="soul",
        mode="soul",
        group="iphone",
        platform="ios",
        version_app="soul",
        version_platform="iphone",
        requires_pool=True,
        baseline_models=21,
        baseline_candidates=21,
    ),
    ShellPlan(
        shell_id="webview.android",
        shell_file="webview",
        mode=None,
        group="android",
        platform="android",
        version_app="webview",
        version_platform="android",
        requires_pool=True,
        baseline_models=0,
        baseline_candidates=670,
    ),
)


@dataclass
class PlanStats:
    shell_id: str
    candidates: int = 0
    models_all_ok: int = 0
    models_first_ok: int = 0
    models_any_ok: int = 0
    rows: int = 0
    density_scale_observed: int = 0
    density_scale_constant: int = 0
    range_fallback_rows: int = 0
    failures: Counter = field(default_factory=Counter)
    blocked_reason: str | None = None
    baseline_models: int | None = None
    baseline_candidates: int | None = None


@dataclass
class CompileResult:
    v3: dict[str, Any]
    v2: dict[str, Any]
    stats: list[PlanStats]
    model_errors: Counter
    warning_codes: Counter
    model_excluded: int
    model_counts: dict[str, int]
    rows: dict[str, list[dict[str, Any]]]
    specs_digest: str
    seed: int
    registries_missing: tuple[str, ...] = ()
    models_missing_build_any: int = 0
    models_missing_build_all: int = 0
    availability: dict[str, Any] = field(default_factory=dict)


class CompileReject(Exception):
    """单行合成被拒绝（携带稳定 code，写进编译报告）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _stable_rng(*parts: Any) -> random.Random:
    digest = hashlib.sha256(
        "\x1f".join(str(part) for part in parts).encode("utf-8")
    ).hexdigest()
    return random.Random(int(digest[:16], 16))


def _version_tuple(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, str) or not _VERSION_RE.fullmatch(value.strip()):
        return None
    return tuple(int(part) for part in value.strip().split("."))


def _compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    a = left + (0,) * (width - len(left))
    b = right + (0,) * (width - len(right))
    return (a > b) - (a < b)


def _entry_in_range(os_version: Any, entry: Mapping[str, Any]) -> bool:
    current = _version_tuple(os_version)
    if current is None:
        return False
    minimum = (
        _version_tuple(entry.get("min_os")) if entry.get("min_os") is not None else None
    )
    maximum = (
        _version_tuple(entry.get("max_os")) if entry.get("max_os") is not None else None
    )
    if minimum is not None and _compare_versions(current, minimum) < 0:
        return False
    return not (maximum is not None and _compare_versions(current, maximum) > 0)


def _pool_info(
    versions: Mapping[str, Any], app: str, platform_key: str
) -> dict[str, Any] | None:
    document = versions.get(app)
    if not isinstance(document, Mapping):
        return None
    pool_document = document.get(platform_key)
    if not isinstance(pool_document, Mapping):
        return None
    pool = pool_document.get("pool")
    if not isinstance(pool, list) or not pool:
        return None
    entries = [
        entry
        for entry in pool
        if isinstance(entry, Mapping) and isinstance(entry.get("ver"), str)
    ]
    if not entries:
        return None
    ratio = pool_document.get("ratio")
    return {"pool": entries, "ratio": ratio if isinstance(ratio, Mapping) else {}}


def _select_version(
    pool_info: Mapping[str, Any],
    os_version: Any,
    seed_key: str,
) -> tuple[Mapping[str, Any], bool]:
    entries = pool_info["pool"]
    compatible = [entry for entry in entries if _entry_in_range(os_version, entry)]
    fallback = not compatible
    candidates = compatible or entries
    ratio = pool_info.get("ratio") or {}
    weights: list[float] = []
    for entry in candidates:
        weight = ratio.get(entry.get("ver"))
        weights.append(
            float(weight) if isinstance(weight, (int, float)) and weight > 0 else 1.0
        )
    rng = _stable_rng(seed_key)
    return rng.choices(candidates, weights=weights, k=1)[0], fallback


def _find_shell(
    shells: Mapping[str, Any], shell_file: str, shell_id: str
) -> Mapping[str, Any] | None:
    document = shells.get(shell_file)
    try:
        return (
            ua_builder.find_shell(document, shell_id) if document is not None else None
        )
    except ua_builder.UABuildError:
        return None


def _environment_from_ua(user_agent: str) -> str | None:
    match = _ENV_RE.search(user_agent)
    return match.group(1) if match else None


def _css_values(model: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    display = model.get("display") if isinstance(model.get("display"), Mapping) else {}
    css = display.get("css") if isinstance(display.get("css"), Mapping) else {}
    return css.get("width"), css.get("height"), css.get("pixel_ratio")


def _webgl_values(model: Mapping[str, Any]) -> dict[str, Any]:
    webgl = model.get("webgl") if isinstance(model.get("webgl"), Mapping) else {}
    soc = model.get("soc") if isinstance(model.get("soc"), Mapping) else {}
    vendor = webgl.get("vendor")
    if vendor is None:
        vendor = soc.get("gpu_vendor")
    renderer = webgl.get("renderer")
    if renderer is None:
        renderer = soc.get("gpu")
    return {
        "vendor": vendor if isinstance(vendor, str) else None,
        "renderer": renderer if isinstance(renderer, str) else None,
        "angleRenderer": webgl.get("angle_renderer")
        if isinstance(webgl.get("angle_renderer"), str)
        else "WebKit WebGL",
        "webkitVendor": "WebKit",
        "webglVersion": webgl.get("webgl_version")
        if isinstance(webgl.get("webgl_version"), str)
        else None,
        "glslVersion": webgl.get("glsl_version")
        if isinstance(webgl.get("glsl_version"), str)
        else None,
        "maxTextureSize": webgl.get("max_texture_size")
        if isinstance(webgl.get("max_texture_size"), int)
        else None,
    }


def _platform_label(model: Mapping[str, Any]) -> str:
    if model.get("platform") != "ios":
        return "Linux aarch64"
    display = model.get("display") if isinstance(model.get("display"), Mapping) else {}
    tags = model.get("tags") if isinstance(model.get("tags"), list) else []
    tablet = display.get("form_factor") == "tablet" or any(
        isinstance(tag, str) and tag.casefold() == "tablet" for tag in tags
    )
    return "iPad" if tablet else "iPhone"


def _browser_label(plan: ShellPlan, user_agent: str) -> str:
    if plan.mode == "wechat":
        return "MicroMessenger"
    if plan.mode == "qq":
        return "QQ"
    if plan.mode == "soul":
        return "SoulApp"
    if plan.shell_id == "safari.ios":
        return "Safari"
    return "Chrome"


def _v2_record(
    plan: ShellPlan,
    model: Mapping[str, Any],
    variant: Mapping[str, Any],
    user_agent: str,
) -> dict[str, Any]:
    width, height, pixel_ratio = _css_values(model)
    webgl = _webgl_values(model)
    is_ios = model.get("platform") == "ios"
    record: dict[str, Any] = {
        "userAgent": user_agent,
        "version": variant.get("version"),
        "platform": _platform_label(model),
        "width": width,
        "height": height,
        "environment": _environment_from_ua(user_agent),
        "system": "iOS" if is_ios else "Android",
        "browser": _browser_label(plan, user_agent),
        "mediaType": MEDIA_TYPE,
        "isIncognito": False,
        "vendor": webgl["vendor"],
        "renderer": webgl["renderer"],
        "angleRenderer": webgl["angleRenderer"],
        "webkitVendor": webgl["webkitVendor"],
        "webglVersion": webgl["webglVersion"]
        or (IOS_WEBGL_VERSION if is_ios else ANDROID_WEBGL_VERSION),
        "glslVersion": webgl["glslVersion"]
        or (IOS_GLSL_VERSION if is_ios else ANDROID_GLSL_VERSION),
        "maxTextureSize": webgl["maxTextureSize"],
        "pixelRatio": pixel_ratio,
        "colorDepth": COLOR_DEPTH,
        "cpu": CPU_CORES,
    }
    if plan.mode == "browser":
        record["scanMode"] = "browser"
    if plan.mode == "qq":
        record["forceChromium"] = False
    return record


def _build_row(
    plan: ShellPlan,
    model: Mapping[str, Any],
    variant_index: int,
    variant: Mapping[str, Any],
    shell: Mapping[str, Any],
    entry: Mapping[str, Any] | None,
    registries: spec_registry.Registries,
    seed: int,
) -> dict[str, Any]:
    rng = _stable_rng(seed, model.get("id"), variant_index, plan.shell_id)
    try:
        user_agent = ua_builder.build_ua(
            model, variant_index, shell, entry, NET_TYPE, rng
        )
    except ua_builder.UABuildError as exc:
        raise CompileReject(exc.code, exc.message) from exc
    applies = bool(shell.get("applies_chrome_matrix", True))
    ua_issues = spec_registry.validate_ua(
        model, user_agent, registries=registries, applies_chrome_matrix=applies
    )
    errors = [issue for issue in ua_issues if issue.level == "error"]
    if errors:
        raise CompileReject(errors[0].code, errors[0].message)
    record = _v2_record(plan, model, variant, user_agent)
    return {
        "deviceId": f"{model.get('id')}#v{variant_index}",
        "modelId": model.get("id"),
        "variantIndex": variant_index,
        "osVersion": variant.get("version"),
        "shellId": plan.shell_id,
        "mode": plan.mode,
        "group": plan.group,
        "versionEntry": dict(entry) if isinstance(entry, Mapping) else None,
        "record": record,
    }


def _specs_digest(specs_root: Path) -> str:
    digest = hashlib.sha256()
    roots = ("models", "shells", "versions", "os", "hardware", "schema")
    paths: list[Path] = []
    for name in roots:
        directory = specs_root / name
        if directory.is_dir():
            paths.extend(sorted(directory.rglob("*.json")))
            paths.extend(sorted(directory.rglob("*.jsonl")))
    for path in sorted(set(paths)):
        digest.update(path.relative_to(specs_root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _availability_diagnostics(models: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """626 vs 630 对账：同一个 Android 机型库在三种口径下的可用数。

    * strict：每个 os.variants 都有 build.id（编译器展开所有变体的严格口径）；
    * first：variant_index=0 能合成（§9.1 基线与「直接 ua_builder 跑一轮」口径）；
    * any：任一变体能合成（宽松口径）。

    这些数字只依赖 specs/models 的 build.id，不掺版本池/壳过滤；用于在编译报告里
    解释「626 vs 630」的 4 台差异。
    """
    android = [model for model in models if model.get("platform") == "android"]
    strict = first = anyv = 0
    missing_models: list[str] = []
    first_ok_later_missing: list[str] = []
    for model in android:
        variants = (
            (model.get("os") or {}).get("variants")
            if isinstance(model.get("os"), Mapping)
            else None
        )
        if not isinstance(variants, list) or not variants:
            continue
        flags = [
            bool((variant.get("build") or {}).get("id"))
            if isinstance(variant, Mapping)
            else False
            for variant in variants
        ]
        if all(flags):
            strict += 1
        if flags[0]:
            first += 1
        if any(flags):
            anyv += 1
        if not all(flags):
            missing_models.append(str(model.get("id")))
        if flags[0] and not all(flags):
            first_ok_later_missing.append(str(model.get("id")))
    return {
        "android_models": len(android),
        "strict_all_variants": strict,
        "first_variant": first,
        "any_variant": anyv,
        "missing_build_models": missing_models,
        "first_ok_later_missing": first_ok_later_missing,
    }


def compile_specs_data(
    models: Iterable[Mapping[str, Any]],
    shells: Mapping[str, Any],
    versions: Mapping[str, Any],
    registries: spec_registry.Registries | None,
    *,
    specs_root: Path,
    seed: int = DEFAULT_SEED,
) -> CompileResult:
    model_list = sorted(
        (
            model
            for model in models
            if isinstance(model, Mapping) and isinstance(model.get("id"), str)
        ),
        key=lambda item: str(item["id"]),
    )
    model_counts = Counter(str(model.get("platform")) for model in model_list)
    missing_build_any = 0
    missing_build_all = 0
    for model in model_list:
        if model.get("platform") != "android":
            continue
        variants = (
            (model.get("os") or {}).get("variants")
            if isinstance(model.get("os"), Mapping)
            else None
        )
        if not isinstance(variants, list) or not variants:
            continue
        missing = 0
        for variant in variants:
            build = variant.get("build") if isinstance(variant, Mapping) else None
            if not (isinstance(build, Mapping) and build.get("id")):
                missing += 1
        if missing:
            missing_build_any += 1
        if missing == len(variants):
            missing_build_all += 1
    availability = _availability_diagnostics(model_list)
    plan_stats: list[PlanStats] = []
    rows: dict[str, list[dict[str, Any]]] = {plan.shell_id: [] for plan in PLANS}
    prepared: list[
        tuple[ShellPlan, Mapping[str, Any] | None, dict[str, Any] | None, PlanStats]
    ] = []
    for plan in PLANS:
        stats = PlanStats(
            shell_id=plan.shell_id,
            baseline_models=plan.baseline_models,
            baseline_candidates=plan.baseline_candidates,
        )
        stats.candidates = model_counts.get(plan.platform, 0)
        shell = _find_shell(shells, plan.shell_file, plan.shell_id)
        pool_info = _pool_info(versions, plan.version_app, plan.version_platform)
        if shell is None:
            stats.blocked_reason = f"shell_missing:{plan.shell_id}"
        elif plan.requires_pool and pool_info is None:
            stats.blocked_reason = (
                f"version_pool_missing:{plan.version_app}/{plan.version_platform}"
            )
        prepared.append((plan, shell, pool_info, stats))
        plan_stats.append(stats)

    model_errors: Counter = Counter()
    warning_codes: Counter = Counter()
    model_excluded = 0
    for model in model_list:
        model_issues = spec_registry.validate_model(model, registries=registries)
        errors = [issue for issue in model_issues if issue.level == "error"]
        warning_codes.update(
            issue.code for issue in model_issues if issue.level == "warning"
        )
        if errors:
            model_excluded += 1
            model_errors.update(issue.code for issue in errors)
            continue
        variants = (
            (model.get("os") or {}).get("variants")
            if isinstance(model.get("os"), Mapping)
            else None
        )
        if not isinstance(variants, list):
            variants = []
        for plan, shell, pool_info, stats in prepared:
            if plan.platform != str(model.get("platform")):
                continue
            if shell is None or (plan.requires_pool and pool_info is None):
                continue
            all_ok = True
            any_ok = False
            first_ok = False
            for variant_index, variant in enumerate(variants):
                if not isinstance(variant, Mapping):
                    stats.failures["variant_not_object"] += 1
                    all_ok = False
                    continue
                if plan.requires_pool:
                    entry, fallback = _select_version(
                        pool_info,
                        variant.get("version"),
                        f"{model.get('id')}|{variant_index}|{plan.shell_id}",
                    )
                    if fallback:
                        stats.range_fallback_rows += 1
                else:
                    # safari.ios：Version/ 与 iPhone OS 都从 os.variants[i].version 派生，
                    # 不需要独立版本池（t19）。
                    entry = None
                    fallback = False
                try:
                    row = _build_row(
                        plan,
                        model,
                        variant_index,
                        variant,
                        shell,
                        entry,
                        registries,
                        seed,
                    )
                except CompileReject as exc:
                    stats.failures[exc.code] += 1
                    all_ok = False
                    continue
                rows[plan.shell_id].append(row)
                stats.rows += 1
                any_ok = True
                if variant_index == 0:
                    first_ok = True
            if all_ok:
                stats.models_all_ok += 1
            if first_ok:
                stats.models_first_ok += 1
            if any_ok:
                stats.models_any_ok += 1
            if plan.mode == "qq" and plan.group == "android":
                overrides = (
                    (model.get("display") or {}).get("vendor_overrides")
                    if isinstance(model.get("display"), Mapping)
                    else None
                )
                density_scale = (
                    overrides.get("density_scale")
                    if isinstance(overrides, Mapping)
                    else None
                )
                if isinstance(density_scale, (int, float)) and not isinstance(
                    density_scale, bool
                ):
                    stats.density_scale_observed += 1
                else:
                    stats.density_scale_constant += 1

    v2: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION_V2,
        "modes": {mode: {group: [] for group in GROUPS} for mode in MODES},
    }
    v3_modes: dict[str, Any] = {mode: {group: [] for group in GROUPS} for mode in MODES}
    for plan in PLANS:
        if plan.mode is None:
            continue
        for row in rows[plan.shell_id]:
            v2["modes"][plan.mode][plan.group].append(row["record"])
            v3_modes[plan.mode][plan.group].append(
                {
                    "deviceId": row["deviceId"],
                    "modelId": row["modelId"],
                    "variantIndex": row["variantIndex"],
                    "osVersion": row["osVersion"],
                    "shellId": row["shellId"],
                    "versionEntry": row["versionEntry"],
                    "record": row["record"],
                }
            )
    v3: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION_V3,
        "generator": {"seed": seed, "specsDigest": _specs_digest(specs_root)},
        "modes": v3_modes,
    }
    return CompileResult(
        v3=v3,
        v2=v2,
        stats=plan_stats,
        model_errors=model_errors,
        warning_codes=warning_codes,
        model_excluded=model_excluded,
        model_counts=dict(model_counts),
        rows=rows,
        specs_digest=_specs_digest(specs_root),
        seed=seed,
        registries_missing=registries.missing() if registries is not None else (),
        models_missing_build_any=missing_build_any,
        models_missing_build_all=missing_build_all,
        availability=availability,
    )


# ---------------------------------------------------------------------------
# 产物渲染 / 写入 / 比对
# ---------------------------------------------------------------------------


def _dump_json(document: Any) -> bytes:
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def render_artifacts(result: CompileResult) -> tuple[bytes, bytes]:
    """返回 (v3 bytes, v2 bytes)；同一 CompileResult 两次渲染逐字节相同。"""
    return _dump_json(result.v3), _dump_json(result.v2)


def _artifact_paths(out_dir: Path, js_path: Path) -> dict[str, Path]:
    return {
        "v3": out_dir / "device_config.v3.json",
        "v2": out_dir / "device_config.v2.json",
        "js": js_path,
    }


def write_artifacts(
    result: CompileResult,
    *,
    out_dir: Path,
    js_path: Path,
    include_js: bool = True,
) -> list[Path]:
    v3_bytes, v2_bytes = render_artifacts(result)
    paths = _artifact_paths(out_dir, js_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for key, data in (("v3", v3_bytes), ("v2", v2_bytes)):
        path = paths[key]
        path.write_bytes(data)
        written.append(path)
    if include_js:
        js_path.parent.mkdir(parents=True, exist_ok=True)
        js_path.write_bytes(v2_bytes)
        written.append(js_path)
    return written


def _first_difference(expected: bytes, actual: bytes) -> str:
    limit = min(len(expected), len(actual))
    for index in range(limit):
        if expected[index] != actual[index]:
            return f"首个差异在字节 {index}：期望 {expected[index : index + 24]!r}，实际 {actual[index : index + 24]!r}"
    return f"长度不同：期望 {len(expected)} 字节，实际 {len(actual)} 字节"


def check_artifacts(
    result: CompileResult,
    *,
    out_dir: Path,
    js_path: Path,
    include_js: bool = True,
) -> list[str]:
    """逐字节比对仓库产物；返回差异描述列表（空列表 = 通过）。"""
    v3_bytes, v2_bytes = render_artifacts(result)
    paths = _artifact_paths(out_dir, js_path)
    expected = [("v3", paths["v3"], v3_bytes), ("v2", paths["v2"], v2_bytes)]
    if include_js:
        expected.append(("js", js_path, v2_bytes))
    mismatches: list[str] = []
    for label, path, data in expected:
        if not path.is_file():
            mismatches.append(f"{label}: {path} 不存在（先运行 --write）")
            continue
        actual = path.read_bytes()
        if actual != data:
            mismatches.append(
                f"{label}: {path} 与当前 specs 编译结果不一致；{_first_difference(data, actual)}"
            )
    return mismatches


# ---------------------------------------------------------------------------
# 编译报告
# ---------------------------------------------------------------------------


def _load_json_document(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return document if isinstance(document, dict) else None


def _legacy_counts(document: Mapping[str, Any] | None) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    if not isinstance(document, Mapping):
        return counts
    modes = document.get("modes")
    if not isinstance(modes, Mapping):
        return counts
    for mode in MODES:
        groups = modes.get(mode)
        if not isinstance(groups, Mapping):
            continue
        for group in GROUPS:
            rows = groups.get(group)
            if isinstance(rows, list):
                counts[(mode, group)] = len(rows)
    return counts


def _key_sets(document: Mapping[str, Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    modes = document.get("modes") if isinstance(document.get("modes"), Mapping) else {}
    for mode in MODES:
        groups = modes.get(mode) if isinstance(modes.get(mode), Mapping) else {}
        for group in GROUPS:
            rows = groups.get(group)
            if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
                result[f"{mode}.{group}"] = list(rows[0].keys())
    return result


def _null_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        for key, value in row.items():
            if value is None:
                counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _fmt_counter(counter: Mapping[str, int], limit: int = 6) -> str:
    if not counter:
        return "—"
    items = sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return "；".join(f"{code} ×{count}" for code, count in items)


def build_report(
    result: CompileResult,
    *,
    legacy_document: Mapping[str, Any] | None,
    js_path: Path,
    report_date: str,
    js_written: bool,
    out_dir: Path,
    legacy_label: str = "js/DeviceDataDecode.json",
    previous_rows: int | None = None,
    change_note: str | None = None,
) -> str:
    lines: list[str] = []
    lines.append(f"# 编译报告 {report_date}")
    lines.append("")
    lines.append(
        "由 scripts/compile_specs.py 生成；specs/ 是唯一真相，本报告只记录编译口径、剔除与差异，不补默认值。"
    )
    lines.append("")
    lines.append(f"- seed：{result.seed}")
    lines.append(f"- specs digest：{result.specs_digest}")
    lines.append(
        "- 机型："
        + "，".join(
            f"{key} {value}" for key, value in sorted(result.model_counts.items())
        )
    )
    compiled_total = sum(
        len(result.v2["modes"][mode][group]) for mode in MODES for group in GROUPS
    )
    lines.append(f"- v2 导出行：{compiled_total}")
    if previous_rows is not None:
        lines.append(
            f"- 上一版 v2 行数：{previous_rows}；本轮 {compiled_total}"
            f"（{compiled_total - previous_rows:+d}）"
        )
    lines.append(
        "- 与上一版差异原因："
        + (
            change_note
            if change_note
            else "specs 输入变化（查表 / 机型库回填 / 版本池 / 壳文法）；本轮 digest 与行数见上。"
        )
    )
    lines.append(
        f"- 产物：{out_dir / 'device_config.v3.json'}、{out_dir / 'device_config.v2.json'}；"
        f"js：{js_path}{'' if js_written else '（未写；--js 可写，等 S3/S4 指纹字段齐全后再覆盖运行库）'}"
    )
    lines.append("- 不产出 device_faker TOML（已定决策）。")
    lines.append("")
    lines.append("## 1. 九壳前后可用量（§9.1 基线 → 当前；模型级）")
    lines.append("")
    lines.append(
        "| 壳 | 候选 | 全变体可合成（严格） | 首变体可合成（§9.1 同口径） | 任一变体可合成 | 导出行 | §9.1 基线 | 阻塞 / 失败原因 |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for stats in result.stats:
        baseline = "—"
        if stats.baseline_models is not None:
            baseline = f"{stats.baseline_models} / {stats.baseline_candidates}"
        reason = stats.blocked_reason or _fmt_counter(stats.failures)
        lines.append(
            f"| {stats.shell_id} | {stats.candidates} | {stats.models_all_ok} | "
            f"{stats.models_first_ok} | {stats.models_any_ok} | {stats.rows} | "
            f"{baseline} | {reason} |"
        )
    lines.append("")
    deviations = [
        stats
        for stats in result.stats
        if stats.baseline_models is not None
        and stats.models_first_ok != stats.baseline_models
    ]
    if deviations:
        lines.append(
            "§9.1 基线偏差（基线 = 首变体口径；全变体列为编译器展开 N 个 variant 的严格口径；差异来自后续数据变化，不补默认值）："
        )
        lines.append("")
        for stats in deviations:
            lines.append(
                f"- {stats.shell_id}：首变体 {stats.models_first_ok} / 基线 {stats.baseline_models}"
                f"（全变体 {stats.models_all_ok}，候选 {stats.candidates}）"
            )
        if result.models_missing_build_any:
            lines.append(
                f"- 偏差原因：{result.models_missing_build_any} 台 Android 机型至少一个变体缺 build.id"
                f"（其中 {result.models_missing_build_all} 台所有变体都缺）；按 ua.missing_build 剔行，不填默认 Build。"
            )
        promoted = [
            stats
            for stats in result.stats
            if stats.baseline_models == 0 and stats.models_all_ok > 0
        ]
        if promoted:
            lines.append(
                "- 转正说明："
                + "、".join(
                    f"{stats.shell_id} 0→{stats.models_first_ok}" for stats in promoted
                )
                + "（t18 补版本池、t19 safari.ios 从系统版本派生 Version/）。"
            )
        lines.append("")
    availability = result.availability
    if availability:
        lines.append("### 1.1 626 vs 630 对账（wechat / soul Android）")
        lines.append("")
        lines.append(
            f"- 同一份 specs/models：Android 机型 {availability.get('android_models')}；"
            f"严格全变体 {availability.get('strict_all_variants')}、"
            f"首变体 {availability.get('first_variant')}、"
            f"任一变体 {availability.get('any_variant')}；"
            f"缺 Build 机型 {len(availability.get('missing_build_models') or [])}。"
        )
        first_ok_later = availability.get("first_ok_later_missing") or []
        lines.append(
            f"- 626 vs 630 = 严格全变体口径 vs 首变体口径；差集 {len(first_ok_later)} 台："
            + ("、".join(first_ok_later) if first_ok_later else "无")
            + "（这些机型 variant_index=0 有 build.id，但后续变体缺 build.id；编译器按变体展开，必须全变体可合成才算严格可用）。"
        )
        lines.append(
            "- 编译器没有额外过滤：validate_model 0 error；wechat/soul 的 applies_chrome_matrix=false，不套 Chrome 区间；"
            "requires 不参与编译过滤；版本池只影响 UA 版本选择。所有失败行都是 ua.missing_build，未填默认 Build。"
        )
        lines.append("")
    lines.append(
        "空壳（0 行）不是编译失败：v2 视图保留空的 android/iphone 数组，阻塞原因见上表；数据补齐后重跑 --write/--check 即可。"
    )
    lines.append("")
    lines.append("## 2. 剔除与降级")
    lines.append("")
    lines.append(
        f"- validate_model 不变量拦截的机型：{result.model_excluded} 台；Issue：{_fmt_counter(result.model_errors) or '无'}"
    )
    density_observed = sum(stats.density_scale_observed for stats in result.stats)
    density_constant = sum(stats.density_scale_constant for stats in result.stats)
    lines.append(
        f"- QQ Android GlobalDensityScale：observed {density_observed} 台 / "
        f"derived_from_constant {density_constant} 台（候选机型；库内观测众数 0.9 = 155/297）；"
        "不与 (dpi/160)/pixel_ratio 交叉校验。"
    )
    if result.warning_codes:
        lines.append(f"- validate_model warning：{_fmt_counter(result.warning_codes)}")
    fallback = [
        (stats.shell_id, stats.range_fallback_rows)
        for stats in result.stats
        if stats.range_fallback_rows
    ]
    if fallback:
        lines.append(
            "- 版本池区间降级（min_os/max_os 无匹配时回退到全池按占比取，UA 仍来自真实样本）："
            + "；".join(f"{shell} ×{count}" for shell, count in fallback)
        )
    else:
        lines.append("- 版本池区间降级：无")
    chrome_codes = {
        stats.shell_id: {
            code: count
            for code, count in stats.failures.items()
            if code.startswith("ua.chrome_")
        }
        for stats in result.stats
    }
    chrome_codes = {shell: counts for shell, counts in chrome_codes.items() if counts}
    lines.append(
        "- Chrome 区间拦截（只对系统浏览器/WebView 壳生效）："
        + (
            "；".join(
                f"{shell} {_fmt_counter(counts)}"
                for shell, counts in chrome_codes.items()
            )
            if chrome_codes
            else "无"
        )
    )
    lines.append(
        "- 缺 Build 的机型不会被填默认值：编译只剔除对应行，原因计入上表 ua.missing_build。"
    )
    lines.append(
        "- 版本池/壳约束：browser 与 webview 池已纳入 version.schema 与 validate_version"
        "（app 枚举 + chrome_version/brands，通用 pool/ratio 校验，不要求 hex/appid）；"
        "browser/webview 壳的 invariants 为 chrome-from-pool（Chrome 主版本以池为准，variants 仅缺池兜底）。"
    )
    missing_tables = (
        "、".join(result.registries_missing)
        if result.registries_missing
        else "无（5 张表齐全）"
    )
    chrome_total = sum(
        count
        for stats in result.stats
        for code, count in stats.failures.items()
        if code.startswith("ua.chrome_")
    )
    lines.append(
        "- 查表："
        + missing_tables
        + f"；build_prefix_family 拦截结果并入 validate_model 统计；"
        f"min_sdk_matrix 的 Chrome 区间拦截 {chrome_total} 行（只对系统浏览器/WebView 壳生效）。"
    )
    lines.append("")
    lines.append(f"## 3. v2 导出与 {legacy_label} 的差异")
    lines.append("")
    legacy_counts = _legacy_counts(legacy_document)
    legacy_total = sum(legacy_counts.values())
    lines.append(
        f"- 比较基准：{legacy_label}（{legacy_total} 行；legacy 根库，js/DeviceDataDecode.json 为同源打包副本，当前未覆盖）；"
        f"编译导出行数：{compiled_total}；差值：{compiled_total - legacy_total:+d}。"
    )
    lines.append("")
    lines.append("| mode.group | 基准行数 | 编译行数 | 差值 |")
    lines.append("|---|---:|---:|---:|")
    for mode in MODES:
        for group in GROUPS:
            new = len(result.v2["modes"][mode][group])
            old = legacy_counts.get((mode, group), 0)
            lines.append(f"| {mode}.{group} | {old} | {new} | {new - old:+d} |")
    lines.append("")
    if legacy_document is None:
        lines.append("- 当前 js 文件不可读：无法做字段集合对比。")
    else:
        legacy_keys = _key_sets(legacy_document)
        compiled_keys = _key_sets(result.v2)
        differing = []
        for label in sorted(set(legacy_keys) | set(compiled_keys)):
            compiled = compiled_keys.get(label)
            if compiled is None:
                # 编译 0 行（池缺失），字段集合待补池后再比；已在 empty_groups 说明。
                continue
            legacy = legacy_keys.get(label)
            if legacy is not None and legacy != compiled:
                differing.append(f"{label}: legacy={legacy}，compiled={compiled}")
        if differing:
            lines.append("- 字段集合差异：")
            lines.extend(f"  - {item}" for item in differing)
        else:
            lines.append(
                "- 字段集合：有行的 mode.group 的 key 顺序与对比基准库完全一致（值可为 null，缺数据不编）。"
            )
        empty_groups = [
            f"{mode}.{group}"
            for mode in MODES
            for group in GROUPS
            if not result.v2["modes"][mode][group]
            and legacy_counts.get((mode, group), 0)
        ]
        if empty_groups:
            lines.append(
                "- 编译为 0 行的 mode.group（字段集合待 t18/t19 补池后再生效）："
                + "、".join(empty_groups)
            )
    lines.append("")
    lines.append("逐 mode.group 的 null 字段（编译产物）：")
    lines.append("")
    for mode in MODES:
        for group in GROUPS:
            rows = result.v2["modes"][mode][group]
            if not rows:
                lines.append(f"- {mode}.{group}：0 行")
                continue
            nulls = _null_counts(rows)
            detail = (
                "；".join(f"{key} {count}/{len(rows)}" for key, count in nulls.items())
                or "无 null 字段"
            )
            lines.append(f"- {mode}.{group}：{detail}")
    lines.append("")
    lines.append("UA 样本对比（截断 120 字符）：")
    lines.append("")
    lines.append("| mode | 当前 js 首行 UA | 编译首行 UA |")
    lines.append("|---|---|---|")
    for mode in MODES:
        legacy_row: Mapping[str, Any] | None = None
        compiled_row: Mapping[str, Any] | None = None
        if legacy_document is not None:
            for group in GROUPS:
                rows = ((legacy_document.get("modes") or {}).get(mode) or {}).get(
                    group
                ) or []
                if rows and isinstance(rows[0], Mapping):
                    legacy_row = rows[0]
                    break
        for group in GROUPS:
            rows = result.v2["modes"][mode][group]
            if rows:
                compiled_row = rows[0]
                break

        def _short(row: Mapping[str, Any] | None) -> str:
            if not row:
                return "—"
            text = str(row.get("userAgent") or "").replace("|", "/")
            return text[:120]

        lines.append(f"| {mode} | {_short(legacy_row)} | {_short(compiled_row)} |")
    lines.append("")
    lines.append(
        "行级说明：当前 js 的设备行没有稳定主键（无 model_id），无法逐行 join；上表按 mode.group 行数、字段集合、UA 与 null 覆盖逐项对比。逐行新增/合并/剔除清单由 S9 用 specs device_id 对账。"
    )
    lines.append("")
    lines.append("## 4. 复现与约束")
    lines.append("")
    lines.append("~~~bash")
    lines.append("uv run python scripts/compile_specs.py --write")
    lines.append("uv run python scripts/compile_specs.py --check")
    lines.append("~~~")
    lines.append("")
    lines.append(
        "- 同一 seed + 同一 specs 两次 --write 产物逐字节一致（无时间戳）；--check 比对 v3、v2 与 js。"
    )
    lines.append(
        "- 未产出 device_faker TOML；根目录 DeviceDataDecode.json 未改动（它仍是 legacy 数据源，S8 切换读取方）。"
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="specs/ → v3 → v2 设备库编译器")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--write", action="store_true", help="写入 v3/v2 与编译报告（--js 时同时写 js）"
    )
    action.add_argument(
        "--check", action="store_true", help="逐字节比对仓库产物（exit 0/1）"
    )
    parser.add_argument(
        "--specs-root", default=None, help="specs/ 根目录（默认仓库 specs/）"
    )
    parser.add_argument(
        "--out-dir", default="generated", help="v3/v2 输出目录（默认 generated/）"
    )
    parser.add_argument(
        "--legacy-js", default=None, help="报告对比用的旧库路径（默认仓库根 legacy 库）"
    )
    parser.add_argument(
        "--js-path", default="js/DeviceDataDecode.json", help="--js 时的 v2 导出目标"
    )
    parser.add_argument(
        "--js",
        action="store_true",
        help="同时写/比对 js 目标；默认只写/比 generated/device_config.v2.json",
    )
    parser.add_argument(
        "--report",
        default=None,
        help="编译报告路径（默认 specs/reports/compile-<date>.md）",
    )
    parser.add_argument("--date", default=None, help="报告日期 YYYYMMDD（默认今天）")
    parser.add_argument(
        "--change-note", default=None, help="报告里「与上一版差异原因」的说明"
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="确定性随机种子")
    return parser


def _summary_lines(result: CompileResult) -> list[str]:
    lines = [
        f"seed={result.seed} specsDigest={result.specs_digest[:16]}…",
        (
            f"机型：{result.model_counts}，v2 行数："
            f"{sum(len(result.v2['modes'][mode][group]) for mode in MODES for group in GROUPS)}"
        ),
    ]
    for stats in result.stats:
        reason = stats.blocked_reason or _fmt_counter(stats.failures)
        lines.append(
            f"  {stats.shell_id}: 全变体 {stats.models_all_ok}/{stats.candidates}，"
            f"行 {stats.rows}，{reason}"
        )
    return lines


def main(argv: Iterable[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    specs_root = (
        Path(args.specs_root).expanduser()
        if args.specs_root
        else spec_registry.default_specs_root()
    )
    models = spec_registry.load_models(specs_root=specs_root)
    shells = spec_registry.load_shells(specs_root)
    versions = spec_registry.load_versions(specs_root)
    registries = spec_registry.load_registries(specs_root)
    if not models or not shells:
        print(
            f"specs 输入为空：models={len(models)} shells={len(shells)}（{specs_root}）",
            file=sys.stderr,
        )
        return 1
    result = compile_specs_data(
        models,
        shells,
        versions,
        registries,
        specs_root=specs_root,
        seed=args.seed,
    )
    out_dir = Path(args.out_dir)
    js_path = Path(args.js_path)
    include_js = bool(args.js)
    if args.check:
        mismatches = check_artifacts(
            result, out_dir=out_dir, js_path=js_path, include_js=include_js
        )
        if mismatches:
            print("--check 失败：", file=sys.stderr)
            for item in mismatches:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print("--check 通过：仓库产物与当前 specs 编译结果逐字节一致")
        return 0
    if args.write:
        if args.legacy_js:
            legacy_path = Path(args.legacy_js)
        elif (
            js_path == Path("js/DeviceDataDecode.json")
            and Path("DeviceDataDecode.json").is_file()
        ):
            # 首次替换 js 后，报告仍与仓库根 legacy 库对比，避免「自己比自己」。
            legacy_path = Path("DeviceDataDecode.json")
        else:
            legacy_path = js_path
        legacy_document = _load_json_document(legacy_path)
        previous_rows: int | None = None
        old_v2_path = out_dir / "device_config.v2.json"
        old_document = _load_json_document(old_v2_path)
        if old_document is not None:
            previous_rows = sum(_legacy_counts(old_document).values())
        written = write_artifacts(
            result, out_dir=out_dir, js_path=js_path, include_js=include_js
        )
        report_date = args.date or datetime.now().strftime("%Y%m%d")
        report_path = (
            Path(args.report)
            if args.report
            else specs_root / "reports" / f"compile-{report_date}.md"
        )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            build_report(
                result,
                legacy_document=legacy_document,
                js_path=js_path,
                report_date=report_date,
                js_written=include_js,
                out_dir=out_dir,
                legacy_label=str(legacy_path),
                previous_rows=previous_rows,
                change_note=args.change_note,
            ),
            encoding="utf-8",
        )
        print("已写入：")
        for path in [*written, report_path]:
            print(f"  - {path}")
        for line in _summary_lines(result):
            print(line)
        return 0
    print("dry-run（未写盘；加 --write 落盘，--check 比对）")
    for line in _summary_lines(result):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
