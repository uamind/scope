#!/usr/bin/env python3
"""浏览器指纹采集器：本机内核探针 + 真机 ADB props 两条通道（计划书 §6.2 / S4）。

为什么需要它：规格库能给出「这台机应该是什么」，但 devicePixelRatio、screen.*、
WebGL VENDOR/RENDERER、userAgentData.model、Pixel/、StatusBarHeight 这些只有真实
浏览器/真机才能回答。本脚本把「规范期望」与「实测值」逐字段摆在一起，差异即回归用例。

两条通道：

1. 本机内核（chromium / firefox）：走仓内既有的 libs/browser_driver 抽象层
   （Chromium→nodriver，Firefox→Playwright；默认内核仍是 Firefox，本脚本不改默认值），
   打开离线探针页 js/probe/probe.html，读 window.__kunkunProbe() 的采样结果。
   探针页自包含：无外链、无 fetch/XHR/WebSocket，打开不产生任何网络请求。
2. 真机（android-device）：adb -s SERIAL shell getprop KEY，一 key 一条证据。
   介于两者之间的事实是：density/SoC 这类字段只有真机 props 给得出来，网页侧只能给
   PPI，不能反推（S3 已确认）。

产物：

* specs/evidence/probe/<YYYYMMDD>.jsonl：逐字段证据行，带 channel / source / ref /
  sha256 / fetched_at / evidence_level=measured；同一天重跑按幂等键去重。
* specs/reports/fingerprint-diff-<YYYYMMDD>.md：规范期望 vs 实测 的逐字段差异表，
  每行都带目标（model id 或 profile 名），判定分 match / mismatch / missing_expected /
  missing_measured / not_comparable。

三条硬口径：

* 缺数据留 null：探针拿不到的字段（例如 Firefox 没有 userAgentData、部分环境没有
  deviceMemory）落 status=missing 的 null 行，不填默认值；
* 环境不可用就退出：找不到 Chrome/Firefox、adb 不存在、没有连接设备 → exit 2 并说明
  原因，**不产出任何伪造数据**；
* 只读：只打开离线文件页、只执行 adb getprop，不改设备、不写 cookie。

用法：

    # 本机 Chromium：按规范里的 css 视口 + DPR 布景，再逐字段比对
    uv run python scripts/collect_fingerprint.py --engine chromium \
        --model-id android:xiaomi:24117rk2cc

    # 本机 Firefox（仓内默认内核），用一个命名 profile 的视口/DPR
    uv run python scripts/collect_fingerprint.py --engine firefox --profile android_1080p_2_75

    # 真机：读密度/SoC props（serial 用 adb devices 查）
    uv run python scripts/collect_fingerprint.py --engine android-device --serial SERIAL \
        --props ro.sf.lcd_density,ro.soc.model,ro.board.platform

    # 只看计划：不启动浏览器、不写盘
    uv run python scripts/collect_fingerprint.py --engine chromium --model-id android:xiaomi:24117rk2cc --dry-run

退出码：0 = 跑完（含「有字段对不上」——那是结论不是错误）；2 = 环境不可用/参数错误；
1 = 写盘失败。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import glob
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import browser_paths
from libs.browser_driver import (
    DriverError,
    LaunchOptions,
    open_session,
    require_kernel_available,
)
from libs.browser_driver.options import Viewport
from libs.spec_registry import default_specs_root, read_jsonl
from scripts.collect_device_specs import append_jsonl, now_iso, sha256_bytes

#: 证据行 schema（与 S3 的 spec-evidence/1 同族，但来源不同：这里是 measured）。
EVIDENCE_SCHEMA = "fingerprint-evidence/1"

#: 探针页路径（离线、自包含）。
PROBE_PAGE = ROOT / "js" / "probe" / "probe.html"

#: 探针/真机采集到的字段全集（本脚本产出的 field 名）。null 也落行，不省略。
PROBE_FIELDS: tuple[str, ...] = (
    "probe.userAgent",
    "probe.platform",
    "probe.languages",
    "probe.maxTouchPoints",
    "probe.hardwareConcurrency",
    "probe.deviceMemory",
    "probe.webdriver",
    "probe.screen.width",
    "probe.screen.height",
    "probe.screen.availWidth",
    "probe.screen.availHeight",
    "probe.screen.colorDepth",
    "probe.devicePixelRatio",
    "probe.innerWidth",
    "probe.innerHeight",
    "probe.webgl.vendor",
    "probe.webgl.renderer",
    "probe.webgl.maxTextureSize",
    "probe.webgl.version",
    "probe.timezone",
    "probe.timezoneOffsetMinutes",
    "probe.userAgentData.platform",
    "probe.userAgentData.model",
    "probe.userAgentData.mobile",
)

#: 每条通道跑完都落一条汇总行（探针版本、UA、耗时、失败原因都塞这里）。
SUMMARY_FIELD = "__probe__"

#: 命名 profile：只给视口与 DPR（UA/身份由 S5 合成，不在这里编）。
PROFILES: Mapping[str, Mapping[str, Any]] = {
    "android_1080p_2_75": {
        "width": 393,
        "height": 873,
        "pixel_ratio": 2.75,
        "note": "1080p 宽度档 2.75 DPR 的常见安卓 CSS 视口",
    },
    "android_1440p_3_0": {
        "width": 407,
        "height": 904,
        "pixel_ratio": 3.0,
        "note": "1440p 宽度档 3.0 DPR 的常见安卓 CSS 视口",
    },
    "iphone_15_pro": {
        "width": 393,
        "height": 852,
        "pixel_ratio": 3.0,
        "note": "iPhone 15 Pro 公开 CSS 视口",
    },
    "desktop_1080p": {
        "width": 1920,
        "height": 1080,
        "pixel_ratio": 1.0,
        "note": "桌面参照组（用于确认采集链路本身没被移动端参数污染）",
    },
}

#: 真机默认要读的 props（density/SoC/机型三件套）。
DEFAULT_PROPS: tuple[str, ...] = (
    "ro.sf.lcd_density",
    "ro.soc.model",
    "ro.board.platform",
    "ro.product.model",
    "ro.product.manufacturer",
)


# ---------------------------------------------------------------------------
# 探针 payload → 逐字段
# ---------------------------------------------------------------------------


def _pick(source: Mapping[str, Any], *path: str) -> Any:
    node: Any = source
    for part in path:
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def flatten_probe(payload: Mapping[str, Any]) -> dict[str, Any]:
    """把探针 JSON 拍成 field → value；拿不到的字段留 None（不填默认值）。"""
    webgl = payload.get("webgl") or {}
    ua_data = payload.get("userAgentData") or {}
    high = payload.get("userAgentDataHighEntropy") or {}
    languages = payload.get("languages")
    languages_text = (
        ",".join(str(item) for item in languages)
        if isinstance(languages, list)
        else None
    )
    renderer = webgl.get("UNMASKED_RENDERER_WEBGL") or webgl.get("RENDERER")
    vendor = webgl.get("UNMASKED_VENDOR_WEBGL") or webgl.get("VENDOR")
    return {
        "probe.userAgent": payload.get("userAgent"),
        "probe.platform": payload.get("platform"),
        "probe.languages": languages_text,
        "probe.maxTouchPoints": payload.get("maxTouchPoints"),
        "probe.hardwareConcurrency": payload.get("hardwareConcurrency"),
        "probe.deviceMemory": payload.get("deviceMemory"),
        "probe.webdriver": payload.get("webdriver"),
        "probe.screen.width": _pick(payload, "screen", "width"),
        "probe.screen.height": _pick(payload, "screen", "height"),
        "probe.screen.availWidth": _pick(payload, "screen", "availWidth"),
        "probe.screen.availHeight": _pick(payload, "screen", "availHeight"),
        "probe.screen.colorDepth": _pick(payload, "screen", "colorDepth"),
        "probe.devicePixelRatio": _pick(payload, "viewport", "devicePixelRatio"),
        "probe.innerWidth": _pick(payload, "viewport", "innerWidth"),
        "probe.innerHeight": _pick(payload, "viewport", "innerHeight"),
        "probe.webgl.vendor": vendor,
        "probe.webgl.renderer": renderer,
        "probe.webgl.maxTextureSize": webgl.get("MAX_TEXTURE_SIZE"),
        "probe.webgl.version": webgl.get("VERSION"),
        "probe.timezone": payload.get("timezone"),
        "probe.timezoneOffsetMinutes": payload.get("timezoneOffsetMinutes"),
        "probe.userAgentData.platform": ua_data.get("platform"),
        "probe.userAgentData.model": high.get("model"),
        "probe.userAgentData.mobile": ua_data.get("mobile"),
    }


def flatten_props(props: Mapping[str, str]) -> dict[str, Any]:
    """adb getprop 的输出拍成 field → value；空串按 None 处理（真机常返回空）。"""
    return {
        f"android.prop.{key}": (value if value != "" else None)
        for key, value in props.items()
    }


def build_rows(
    flat: Mapping[str, Any],
    *,
    channel: str,
    target: str,
    source: str,
    ref: str,
    sha256: str,
    fetched_at: str,
    payload: Mapping[str, Any] | None = None,
    detail: str | None = None,
) -> list[dict[str, Any]]:
    """逐字段证据行 + 一条 __probe__ 汇总行（与 S3 同一套必填字段）。"""
    base = {
        "schema": EVIDENCE_SCHEMA,
        "id": f"probe:{target}",
        "channel": channel,
        "target": target,
        "source": source,
        "ref": ref,
        "sha256": sha256,
        "fetched_at": fetched_at,
        "license": "本机/本设备实测（本仓自产，无第三方版权）",
        "evidence_level": "measured",
    }
    rows: list[dict[str, Any]] = [
        {
            **base,
            "field": SUMMARY_FIELD,
            "value": None,
            "raw": None,
            "status": "ok",
            "detail": detail,
            "summary": dict(payload or {}),
        }
    ]
    for field, value in flat.items():
        rows.append(
            {
                **base,
                "field": field,
                "value": value,
                "raw": None,
                "status": "ok" if value is not None else "missing",
                "detail": None if value is not None else "not_reported_by_probe",
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 规范期望 vs 实测
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class DiffRow:
    field: str
    expected: Any
    measured: Any
    verdict: str
    note: str = ""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _same_number(left: Any, right: Any, tolerance: float) -> bool:
    if not (_is_number(left) and _is_number(right)):
        return False
    return abs(float(left) - float(right)) <= tolerance


def _normalize_gpu(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(
        r"\(tm\)|\(r\)|corporation|inc\.|graphics", " ", text, flags=re.IGNORECASE
    )
    return re.sub(r"\s+", " ", cleaned).strip().casefold()


def _same_gpu_text(expected: Any, measured: Any) -> bool:
    left = _normalize_gpu(expected)
    right = _normalize_gpu(measured)
    if not left or not right:
        return False
    return left == right or left in right or right in left


#: 本机内核通道里「必然不同、不计失败」的字段（计划书 §九 ⑧）。
#: 本机是 Mac 的 ANGLE/Metal，目标机型是手机的 Adreno/Mali：GPU/SoC 名天然对不上；
#: 桌面 UA-CH 的 model 也是空的。这些差异说明「通道没在冒充真机」，不是缺陷。
LOCAL_CHANNEL_EXPECTED_ONLY: tuple[str, ...] = (
    "webgl.renderer",
    "webgl.vendor",
    "soc.gpu",
    "identity.model",
)

#: 本机内核通道真正负责一致的字段类别：屏幕 / DPR / 视口 / 纹理上限。
LOCAL_CHANNEL_JUDGEABLE: tuple[str, ...] = (
    "display.css.pixel_ratio",
    "display.css.width",
    "display.css.height",
    "display.physical.width_px",
    "display.physical.height_px",
    "webgl.max_texture_size",
)


def _verdict(expected: Any, measured: Any, *, equal: bool) -> str:
    if expected is None or expected == "":
        return "missing_expected"
    if measured is None or measured == "":
        return "missing_measured"
    return "consistent" if equal else "real_mismatch"


def classify_local(rows: Sequence[DiffRow]) -> list[DiffRow]:
    """本机通道的差异分流：GPU/SoC/UA-CH 型号归「预期差异」，其余差异是真缺陷。"""
    for row in rows:
        if row.verdict == "real_mismatch" and row.field in LOCAL_CHANNEL_EXPECTED_ONLY:
            row.verdict = "expected_mismatch"
    return list(rows)


def diff_local(
    expected: Mapping[str, Any] | None, flat: Mapping[str, Any], *, label: str
) -> list[DiffRow]:
    """本机内核通道：规范 display/webgl 与实测探针值逐字段对照。"""
    rows: list[DiffRow] = []
    display = (expected or {}).get("display") or {}
    css = display.get("css") or {}
    physical = display.get("physical") or {}
    webgl = (expected or {}).get("webgl") or {}
    identity = (expected or {}).get("identity") or {}
    soc = (expected or {}).get("soc") or {}

    dpr = flat.get("probe.devicePixelRatio")
    screen_w = flat.get("probe.screen.width")
    screen_h = flat.get("probe.screen.height")
    derived_w = (
        round(float(screen_w) * float(dpr))
        if _is_number(screen_w) and _is_number(dpr)
        else None
    )
    derived_h = (
        round(float(screen_h) * float(dpr))
        if _is_number(screen_h) and _is_number(dpr)
        else None
    )

    rows.append(
        DiffRow(
            "display.css.pixel_ratio",
            css.get("pixel_ratio"),
            dpr,
            _verdict(
                css.get("pixel_ratio"),
                dpr,
                equal=_same_number(css.get("pixel_ratio"), dpr, 0.01),
            ),
            "容差 ±0.01",
        )
    )
    rows.append(
        DiffRow(
            "display.css.width",
            css.get("width"),
            flat.get("probe.innerWidth"),
            _verdict(
                css.get("width"),
                flat.get("probe.innerWidth"),
                equal=_same_number(css.get("width"), flat.get("probe.innerWidth"), 1),
            ),
            "CSS 视口宽度 vs innerWidth（容差 1px）",
        )
    )
    rows.append(
        DiffRow(
            "display.css.height",
            css.get("height"),
            flat.get("probe.innerHeight"),
            _verdict(
                css.get("height"),
                flat.get("probe.innerHeight"),
                equal=_same_number(css.get("height"), flat.get("probe.innerHeight"), 1),
            ),
            "CSS 视口高度 vs innerHeight（容差 1px）",
        )
    )
    rows.append(
        DiffRow(
            "display.physical.width_px",
            physical.get("width_px"),
            derived_w,
            _verdict(
                physical.get("width_px"),
                derived_w,
                equal=_same_number(physical.get("width_px"), derived_w, 2),
            ),
            "推导值 = screen.width × devicePixelRatio（容差 2px）",
        )
    )
    rows.append(
        DiffRow(
            "display.physical.height_px",
            physical.get("height_px"),
            derived_h,
            _verdict(
                physical.get("height_px"),
                derived_h,
                equal=_same_number(physical.get("height_px"), derived_h, 2),
            ),
            "推导值 = screen.height × devicePixelRatio（容差 2px）",
        )
    )
    rows.append(
        DiffRow(
            "webgl.renderer",
            webgl.get("renderer"),
            flat.get("probe.webgl.renderer"),
            _verdict(
                webgl.get("renderer"),
                flat.get("probe.webgl.renderer"),
                equal=_same_gpu_text(
                    webgl.get("renderer"), flat.get("probe.webgl.renderer")
                ),
            ),
            "归一化去 (TM)/Corporation 后比较（含包含关系）",
        )
    )
    rows.append(
        DiffRow(
            "webgl.vendor",
            webgl.get("vendor"),
            flat.get("probe.webgl.vendor"),
            _verdict(
                webgl.get("vendor"),
                flat.get("probe.webgl.vendor"),
                equal=_same_gpu_text(
                    webgl.get("vendor"), flat.get("probe.webgl.vendor")
                ),
            ),
            "归一化比较",
        )
    )
    rows.append(
        DiffRow(
            "webgl.max_texture_size",
            webgl.get("max_texture_size"),
            flat.get("probe.webgl.maxTextureSize"),
            _verdict(
                webgl.get("max_texture_size"),
                flat.get("probe.webgl.maxTextureSize"),
                equal=_same_number(
                    webgl.get("max_texture_size"),
                    flat.get("probe.webgl.maxTextureSize"),
                    0,
                ),
            ),
            "精确比较",
        )
    )
    rows.append(
        DiffRow(
            "soc.gpu",
            soc.get("gpu"),
            flat.get("probe.webgl.renderer"),
            _verdict(
                soc.get("gpu"),
                flat.get("probe.webgl.renderer"),
                equal=_same_gpu_text(soc.get("gpu"), flat.get("probe.webgl.renderer")),
            ),
            "SoC 规范里的 GPU 名 vs WebGL renderer",
        )
    )
    rows.append(
        DiffRow(
            "identity.model",
            identity.get("model"),
            flat.get("probe.userAgentData.model"),
            _verdict(
                identity.get("model"),
                flat.get("probe.userAgentData.model"),
                equal=str(identity.get("model") or "").casefold()
                == str(flat.get("probe.userAgentData.model") or "").casefold(),
            ),
            "Chromium 的 userAgentData.model（Firefox 无该字段 → missing_measured）",
        )
    )
    for row in rows:
        row.note = f"{row.note} · 目标 {label}"
    return classify_local(rows)


def diff_device(
    expected: Mapping[str, Any] | None, flat: Mapping[str, Any]
) -> list[DiffRow]:
    """真机通道：规范字段 vs adb getprop 实测值。"""
    display = (expected or {}).get("display") or {}
    physical = display.get("physical") or {}
    soc = (expected or {}).get("soc") or {}
    identity = (expected or {}).get("identity") or {}
    density = flat.get("android.prop.ro.sf.lcd_density")
    try:
        density_value = int(str(density)) if density is not None else None
    except ValueError:
        density_value = None
    return [
        DiffRow(
            "display.physical.density_dpi",
            physical.get("density_dpi"),
            density_value,
            _verdict(
                physical.get("density_dpi"),
                density_value,
                equal=_same_number(physical.get("density_dpi"), density_value, 0),
            ),
            "真机 ro.sf.lcd_density 与规范密度精确比较",
        ),
        DiffRow(
            "identity.model",
            identity.get("model"),
            flat.get("android.prop.ro.product.model"),
            _verdict(
                identity.get("model"),
                flat.get("android.prop.ro.product.model"),
                equal=str(identity.get("model") or "").casefold()
                == str(flat.get("android.prop.ro.product.model") or "").casefold(),
            ),
            "ro.product.model 常是营销名或双卡后缀，不等即 mismatch（不自动模糊匹配）",
        ),
        DiffRow(
            "soc.chipset",
            soc.get("chipset"),
            flat.get("android.prop.ro.board.platform"),
            "not_comparable" if soc.get("chipset") else "missing_expected",
            "ro.board.platform 是厂商内部代号（如 pineapple），与营销名不可直接比较",
        ),
        DiffRow(
            "soc.model",
            soc.get("model"),
            flat.get("android.prop.ro.soc.model"),
            "not_comparable" if soc.get("model") else "missing_expected",
            "ro.soc.model 仅部分 Android 12+ 设备提供",
        ),
    ]


#: 判定标签：只有 real_mismatch 算失败；expected_mismatch 是本机通道的预期差异。
VERDICT_LABEL: Mapping[str, str] = {
    "consistent": "一致",
    "expected_mismatch": "预期差异（不计失败）",
    "real_mismatch": "真缺陷（不一致）",
    "missing_expected": "规范缺值",
    "missing_measured": "实测缺值",
    "not_comparable": "不可比",
}

#: 判定严重度顺序（报告与退出码都用它）：真缺陷 > 预期差异 > 一致 > 缺值/不可比。
VERDICT_ORDER: tuple[str, ...] = (
    "real_mismatch",
    "expected_mismatch",
    "consistent",
    "missing_expected",
    "missing_measured",
    "not_comparable",
)


def summarize_verdicts(rows: Sequence[DiffRow]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.verdict] = counts.get(row.verdict, 0) + 1
    return counts


def exit_code_for(rows: Sequence[DiffRow]) -> int:
    """real_mismatch > 0 → 1；只有预期差异/缺值 → 0（环境不可用由调用方给 2）。"""
    return 1 if any(row.verdict == "real_mismatch" for row in rows) else 0


def render_diff_report(
    rows: Sequence[DiffRow],
    *,
    channel: str,
    target: str,
    probe_sha: str | None,
    payload: Mapping[str, Any] | None,
    command: str,
    generated_at: str | None = None,
) -> str:
    """逐字段差异报告（markdown）；每行都带目标，便于定位到 model id。"""
    generated = generated_at or now_iso()
    counts = summarize_verdicts(rows)
    summary = " · ".join(
        f"{VERDICT_LABEL[key]} {counts[key]}" for key in VERDICT_ORDER if key in counts
    )
    is_local = channel.startswith("local:")
    code = exit_code_for(rows)
    lines = [
        f"# 指纹差异报告 {generated[:10]}",
        "",
        f"- 通道：{channel}",
        f"- 通道类型：{'本机内核（Chromium / Firefox）' if is_local else '真机 ADB getprop'}",
        f"- 目标：{target}",
        f"- 生成时间：{generated}",
        f"- 探针页：js/probe/probe.html sha256={probe_sha or 'n/a'}",
        f"- 复现命令：{command}",
        "- 参与判定字段："
        + (
            "、".join(LOCAL_CHANNEL_JUDGEABLE)
            if is_local
            else "全部字段（真机通道逐项可比）"
        ),
        "- 不参与判定字段："
        + (
            "、".join(LOCAL_CHANNEL_EXPECTED_ONLY)
            + "（本机 GPU/SoC 与目标机型天然不同，桌面 UA-CH 也没有 model；按预期差异计，不计失败）"
            if is_local
            else "无"
        ),
        (
            f"- 退出码：real_mismatch={counts.get('real_mismatch', 0)} → {code}"
            "（0=只有预期差异/缺值；1=有真缺陷；2=环境不可用）"
        ),
    ]
    if payload:
        webgl = payload.get("webgl") or {}
        lines.append(
            f"- 实测 UA：{payload.get('userAgent') or 'n/a'}（platform={payload.get('platform')}）"
        )
        lines.append(
            "- 实测 WebGL：VENDOR="
            f"{webgl.get('UNMASKED_VENDOR_WEBGL') or webgl.get('VENDOR')} · RENDERER="
            f"{webgl.get('UNMASKED_RENDERER_WEBGL') or webgl.get('RENDERER')} · "
            f"MAX_TEXTURE_SIZE={webgl.get('MAX_TEXTURE_SIZE')}"
        )
    lines += [
        "",
        f"判定汇总：{summary or '无字段'}",
        "",
        "| 目标 | 字段 | 规范期望 | 实测 | 判定 | 说明 |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {target} | {row.field} | {_cell(row.expected)} | {_cell(row.measured)} | "
            f"{VERDICT_LABEL.get(row.verdict, row.verdict)} | {row.note} |"
        )
    expected = [row for row in rows if row.verdict == "expected_mismatch"]
    lines += ["", "## 预期差异（不计失败）", ""]
    if expected:
        lines.append(
            "本机通道只对屏幕/DPR/视口/纹理上限负责一致；下列字段的差异属于预期"
            "（本机是 Mac 的 ANGLE/Metal，目标机型是手机的 Adreno/Mali），**不计失败**："
        )
        for row in expected:
            lines.append(
                f"- {row.field}：规范 {_cell(row.expected)} ≠ 实测 {_cell(row.measured)}"
                f"（{row.note}）"
            )
    else:
        lines.append("- 无：本次没有预期差异。")

    mismatches = [row for row in rows if row.verdict == "real_mismatch"]
    lines += ["", "## 不一致明细（可直接当回归用例）", ""]
    if mismatches:
        for row in mismatches:
            lines.append(
                f"- {row.field}：规范 {_cell(row.expected)} ≠ 实测 {_cell(row.measured)}"
                f"（{row.note}）"
            )
    else:
        lines.append("- 无：没有真缺陷（real_mismatch=0）。")
    lines.append("")
    return "\n".join(lines)


def _cell(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    text = str(value).replace("|", "\\|")
    return text if text else "null"


# ---------------------------------------------------------------------------
# 通道一：本机内核（Chromium → nodriver / Firefox → Playwright）
# ---------------------------------------------------------------------------


def probe_url() -> str:
    return PROBE_PAGE.resolve().as_uri()


def probe_sha() -> str:
    return sha256_bytes(PROBE_PAGE.read_bytes())


def kernel_flags() -> tuple[bool, bool]:
    chrome_available = browser_paths.resolve_chrome_path() is not None
    firefox_available = browser_paths.resolve_firefox_path(str(ROOT)) is not None
    return chrome_available, firefox_available


async def collect_local(
    *,
    kernel: str,
    driver: str = "auto",
    viewport: Viewport | None,
    user_agent: str | None,
    headless: bool,
    timeout_ms: int,
    session_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """启动本机内核，打开离线探针页并读回采样结果。"""
    chrome_available, firefox_available = kernel_flags()
    require_kernel_available(kernel, chrome_available, firefox_available)
    options = LaunchOptions(
        engine=kernel,
        driver=driver,
        headless=headless,
        viewport=viewport,
        user_agent=user_agent,
        timeout_ms=timeout_ms,
    )
    opener = session_factory or open_session
    url = probe_url()
    driver = await opener(options, target_url=url, firefox_available=firefox_available)
    try:
        context = await driver.new_context()
        page = await context.new_page()
        await page.navigate(url)
        payload = await _read_probe(page)
    finally:
        await driver.close()
    return payload


async def _read_probe(page: Any) -> dict[str, Any]:
    """先读同步快照（页面加载即写），读不到再向页面要一次异步重采样。"""
    for _attempt in range(6):
        snapshot = await page.evaluate("() => window.__KUNKUN_PROBE__ || null")
        if isinstance(snapshot, Mapping) and snapshot.get("probeVersion"):
            return dict(snapshot)
        await asyncio.sleep(0.25)
    refreshed = await page.evaluate(
        "() => window.__kunkunProbe ? window.__kunkunProbe() : null"
    )
    if isinstance(refreshed, Mapping) and refreshed.get("probeVersion"):
        return dict(refreshed)
    raise RuntimeError("探针页没有返回采样结果（window.__KUNKUN_PROBE__ 为空）")


# ---------------------------------------------------------------------------
# 通道二：真机（adb shell getprop）
# ---------------------------------------------------------------------------


def adb_getprop(
    serial: str,
    keys: Sequence[str],
    *,
    adb: str = "adb",
    timeout: float = 20.0,
    runner: Callable[..., Any] | None = None,
) -> dict[str, str]:
    """逐个 key 读 getprop；命令失败即抛 RuntimeError（不编造空值）。"""
    run = runner or subprocess.run
    values: dict[str, str] = {}
    for key in keys:
        completed = run(
            [adb, "-s", serial, "shell", "getprop", key],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if getattr(completed, "returncode", 0) != 0:
            stderr = (getattr(completed, "stderr", "") or "").strip()
            raise RuntimeError(f"adb getprop {key} 失败：{stderr or '未知错误'}")
        values[key] = (getattr(completed, "stdout", "") or "").strip()
    return values


# ---------------------------------------------------------------------------
# 规范模型与报告落盘
# ---------------------------------------------------------------------------


def load_model(model_id: str | None, patterns: Sequence[str]) -> dict[str, Any] | None:
    """按 id 找机型规范记录；找不到返回 None（不猜）。"""
    if not model_id:
        return None
    wanted = model_id.strip().casefold()
    for path in _expand(patterns):
        for record in read_jsonl(path):
            record_id = str(record.get("id") or "").casefold()
            identity_model = str(
                (record.get("identity") or {}).get("model") or ""
            ).casefold()
            if record_id == wanted or (identity_model and identity_model == wanted):
                return record
    return None


def _expand(patterns: Sequence[str]) -> list[Path]:
    paths: dict[str, Path] = {}
    for pattern in patterns:
        matches = sorted(glob.glob(pattern))
        if not matches and Path(pattern).is_file():
            matches = [pattern]
        for match in matches:
            candidate = Path(match)
            if candidate.is_file():
                paths.setdefault(str(candidate), candidate)
    return list(paths.values())


def expected_viewport(
    model: Mapping[str, Any] | None, profile: Mapping[str, Any] | None, *, mobile: bool
) -> Viewport | None:
    """规范 display.css 优先；没有规范记录时退回命名 profile。"""
    css = ((model or {}).get("display") or {}).get("css") or {}
    width = css.get("width") or (profile or {}).get("width")
    height = css.get("height") or (profile or {}).get("height")
    ratio = css.get("pixel_ratio") or (profile or {}).get("pixel_ratio")
    if not width or not height:
        return None
    return Viewport(
        width=int(width),
        height=int(height),
        device_scale_factor=float(ratio) if ratio else 1.0,
        is_mobile=bool(mobile),
        has_touch=bool(mobile),
    )


def expected_for_diff(
    model: Mapping[str, Any] | None, profile: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """期望值来源：完整规范记录优先；只有 profile 时给最小可比的 display.css。

    规范里 display.css 还没采到（null）而命令行给了 --profile 时，用 profile 的
    视口/DPR 补齐 css 三项再比对——补的是「布景参数」，不是伪造规范值（报告里
    说明来自 profile）。
    """
    if model is not None:
        merged = json.loads(json.dumps(model))
        if profile:
            css = merged.setdefault("display", {}).setdefault("css", {}) or {}
            for key in ("width", "height", "pixel_ratio"):
                if css.get(key) is None:
                    css[key] = profile.get(key)
        return merged
    if profile:
        return {
            "display": {
                "css": {
                    "width": profile.get("width"),
                    "height": profile.get("height"),
                    "pixel_ratio": profile.get("pixel_ratio"),
                }
            }
        }
    return None


def target_label(model_id: str | None, profile_name: str | None, engine: str) -> str:
    if model_id:
        return f"model:{model_id}"
    if profile_name:
        return f"profile:{profile_name}"
    return f"{engine}:adhoc"


def build_command(argv: Sequence[str]) -> str:
    parts = ["uv run python scripts/collect_fingerprint.py"]
    parts.extend(argv)
    return " ".join(parts)


def default_out(specs_root: Path) -> Path:
    return (
        specs_root / "evidence" / "probe" / f"{datetime.now().strftime('%Y%m%d')}.jsonl"
    )


def default_report(specs_root: Path) -> Path:
    return (
        specs_root
        / "reports"
        / f"fingerprint-diff-{datetime.now().strftime('%Y%m%d')}.md"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

ENGINES = ("chromium", "firefox", "android-device")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="浏览器指纹采集器：本机内核探针 + 真机 ADB props，产出实测证据与差异报告",
    )
    parser.add_argument("--engine", required=True, choices=ENGINES, help="采集通道")
    parser.add_argument(
        "--driver",
        default="auto",
        choices=("auto", "nodriver", "playwright"),
        help="本机内核用的驱动后端（默认 auto：Chromium→nodriver，Firefox→playwright）",
    )
    parser.add_argument(
        "--serial", default=None, help="android-device 通道的 adb 序列号"
    )
    parser.add_argument(
        "--props",
        default=",".join(DEFAULT_PROPS),
        help=f"android-device 通道要读的 prop key（逗号分隔，默认 {','.join(DEFAULT_PROPS)}）",
    )
    parser.add_argument(
        "--profile",
        default=None,
        choices=sorted(PROFILES),
        help="命名视口/DPR profile（没有 --model-id 时用它布景与比对）",
    )
    parser.add_argument(
        "--model-id", default=None, help="specs/models 里的机型 id（决定视口与期望值）"
    )
    parser.add_argument(
        "--models",
        action="append",
        default=None,
        metavar="GLOB",
        help="机型规范文件（可重复/通配）；默认 specs/models/*.jsonl",
    )
    parser.add_argument("--specs-root", default=None)
    parser.add_argument(
        "--out", default=None, help="证据文件；默认 specs/evidence/probe/<date>.jsonl"
    )
    parser.add_argument(
        "--report",
        default=None,
        help="差异报告；默认 specs/reports/fingerprint-diff-<date>.md",
    )
    parser.add_argument(
        "--user-agent",
        default=None,
        help="给本机内核显式设置 UA（用于验证 S5 合成结果）",
    )
    parser.add_argument(
        "--headed", action="store_true", help="显示浏览器窗口（默认无头）"
    )
    parser.add_argument(
        "--timeout", type=float, default=60.0, help="单次导航/启动超时秒数"
    )
    parser.add_argument("--adb", default="adb", help="adb 可执行文件路径")
    parser.add_argument(
        "--print-payload", action="store_true", help="把探针原始 JSON 打到 stdout"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="不启动浏览器、不写盘，只打印计划"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(argv) if argv is not None else sys.argv[1:]
    args = build_parser().parse_args(raw_args)
    specs_root = (
        Path(args.specs_root).expanduser() if args.specs_root else default_specs_root()
    )
    patterns = args.models or [str(specs_root / "models" / "*.jsonl")]
    out_path = Path(args.out).expanduser() if args.out else default_out(specs_root)
    report_path = (
        Path(args.report).expanduser() if args.report else default_report(specs_root)
    )

    model = load_model(args.model_id, patterns)
    if args.model_id and model is None:
        print(
            f"在 {patterns} 里找不到机型 {args.model_id!r}（先确认 specs/models 已生成该记录）",
            file=sys.stderr,
        )
        return 2
    profile = PROFILES.get(args.profile) if args.profile else None
    expected = expected_for_diff(model, profile)
    target = target_label(args.model_id, args.profile, args.engine)
    command = build_command(raw_args)
    mobile = bool(args.model_id) or (args.profile not in (None, "desktop_1080p"))

    if not PROBE_PAGE.is_file():
        print(f"探针页不存在：{PROBE_PAGE}", file=sys.stderr)
        return 2

    if args.engine != "android-device":
        viewport = (
            expected_viewport(model, profile, mobile=mobile)
            if args.engine == "chromium"
            else (expected_viewport(model, profile, mobile=False))
        )
        if args.dry_run:
            print("[dry-run] 通道 " + f"local:{args.engine}")
            print(f"[dry-run] 目标 {target} · 视口 {viewport}")
            print(f"[dry-run] 探针页 {probe_url()} sha256={probe_sha()[:16]}…")
            print(f"[dry-run] 证据 {out_path}（未创建）· 报告 {report_path}（未创建）")
            return 0

        async def _run() -> dict[str, Any]:
            return await asyncio.wait_for(
                collect_local(
                    kernel=args.engine,
                    driver=args.driver,
                    viewport=viewport,
                    user_agent=args.user_agent,
                    headless=not args.headed,
                    timeout_ms=int(args.timeout * 1000),
                ),
                timeout=args.timeout + 15.0,
            )

        try:
            payload = asyncio.run(_run())
        except TimeoutError:
            print(
                f"采集超时：{args.timeout + 15.0:.0f}s 内浏览器没有产出探针结果"
                f"（内核 {args.engine} / 驱动 {args.driver}）",
                file=sys.stderr,
            )
            return 2
        except DriverError as exc:
            print(f"浏览器不可用：{exc}", file=sys.stderr)
            return 2
        except (RuntimeError, OSError) as exc:
            print(f"采集失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        if args.print_payload:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        flat = flatten_probe(payload)
        fetched_at = now_iso()
        channel = f"local:{args.engine}"
        rows = build_rows(
            flat,
            channel=channel,
            target=target,
            source="probe_page",
            ref=probe_url(),
            sha256=probe_sha(),
            fetched_at=fetched_at,
            payload=payload,
            detail=f"engine={args.engine} headless={not args.headed} viewport={viewport}",
        )
        diff = diff_local(expected, flat, label=target)
        report_channel = channel
    else:
        serial = (args.serial or "").strip()
        if not serial:
            print(
                "android-device 通道必须给 --serial（先用 adb devices 查）",
                file=sys.stderr,
            )
            return 2
        if args.dry_run:
            print(f"[dry-run] 通道 adb · serial={serial}")
            print(f"[dry-run] props {args.props}")
            print(f"[dry-run] 证据 {out_path}（未创建）· 报告 {report_path}（未创建）")
            return 0
        if not shutil.which(args.adb) and not Path(args.adb).is_file():
            print(
                f"找不到 adb：{args.adb}（真机通道需要 platform-tools）",
                file=sys.stderr,
            )
            return 2
        keys = [key.strip() for key in args.props.split(",") if key.strip()]
        if not keys:
            print("--props 至少给一个 prop key", file=sys.stderr)
            return 2
        try:
            props = adb_getprop(serial, keys, adb=args.adb, timeout=args.timeout)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"真机采集失败：{exc}", file=sys.stderr)
            return 2
        if args.print_payload:
            print(json.dumps(props, ensure_ascii=False, indent=2))
        flat = flatten_props(props)
        fetched_at = now_iso()
        channel = "android-device"
        rows = build_rows(
            flat,
            channel=channel,
            target=f"serial:{serial}",
            source="adb_getprop",
            ref=f"adb://{serial}/getprop",
            sha256=sha256_bytes(
                json.dumps(props, ensure_ascii=False, sort_keys=True).encode()
            ),
            fetched_at=fetched_at,
            payload=props,
            detail=f"props={','.join(keys)}",
        )
        diff = diff_device(expected, flat)
        report_channel = f"android-device（serial={serial}）"

    report_payload = payload if args.engine != "android-device" else None
    try:
        written, duplicates = append_jsonl(out_path, rows)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            render_diff_report(
                diff,
                channel=report_channel,
                target=target
                if args.engine != "android-device"
                else f"serial:{args.serial}",
                probe_sha=probe_sha() if args.engine != "android-device" else None,
                payload=report_payload,
                command=command,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"写盘失败：{exc}", file=sys.stderr)
        return 1
    counts = summarize_verdicts(diff)
    print(f"证据：{out_path} 写入 {written} 行（重复跳过 {duplicates}）")
    print(f"差异报告：{report_path}")
    for row in diff:
        print(
            f"  {row.field}: 规范={_cell(row.expected)} 实测={_cell(row.measured)} "
            f"→ {VERDICT_LABEL.get(row.verdict, row.verdict)}"
        )
    print(
        "判定汇总："
        + " · ".join(
            f"{VERDICT_LABEL[key]} {counts[key]}"
            for key in VERDICT_ORDER
            if key in counts
        )
    )
    return exit_code_for(diff)


if __name__ == "__main__":
    raise SystemExit(main())
