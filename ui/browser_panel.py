"""浏览器区块的纯展示层（计划书 §6.2 / §6.3）：候选 → 表格行 / 状态 / 告警文案。

零 IO、零 Qt import：桌面 GUI（`libs/KunScan.py`）与测试共用同一份口径，避免
「表格里一套、提示条里另一套」。事实来源只有两处：

- `BrowserCandidate` 的字段（计划书 §4.2，契约冻结：加字段会同时让 manifest、
  API、GUI 三处漂移，见 `libs/browser_provision/types.py` 的模块注释）；
- `validate.py` 写进 `candidate.detail` 的闸门说明（⑥ 隔离位、③ 脚本包装器、
  ④ 架构降权）。候选对象**没有** `warnings` 字段，所以这里按固定文案识别，
  文案常量集中在 `DETAIL_*`，改 `validate.py` 时同步这几行即可。

t1 复核的两条硬要求在这里落地：

1. **隔离位（闸门⑥）默认只告警**：`GateResult.warnings=('quarantined',)` 且候选仍然
   `ok=True`。UI 必须把它显示成「警告」态并给「右键打开一次」提示，**不能**显示成
   纯就绪——`candidate_status()` 因此先看 warnings 再看 ok。
2. **Edge 与系统包装器**：来源 `system` 且通道 `edge` 必须提示「Edge 与 Chrome
   指纹有差异」；snap/flatpak/`/usr/bin/google-chrome` 这类 `#!` 脚本标「包装器」；
   版本缺失一律显示「版本未知」，绝不渲染成空白。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from typing import Any

__all__ = [
    "DETAIL_ARCH_DOWNGRADE",
    "DETAIL_QUARANTINE",
    "DETAIL_WRAPPER",
    "ENGINE_LABELS",
    "NOTE_TEXTS",
    "REASON_SOURCE_NOT_ALLOWED",
    "SOURCE_LABELS",
    "STATUS_LABELS",
    "STATUS_READY",
    "STATUS_REJECTED",
    "STATUS_WARNING",
    "VERSION_UNKNOWN",
    "WARNING_ARCH",
    "WARNING_EDGE",
    "WARNING_LEGACY",
    "WARNING_QUARANTINE",
    "candidate_notes",
    "candidate_status",
    "candidate_warnings",
    "diagnostics_text",
    "engine_summary",
    "format_arch",
    "format_path",
    "format_version",
    "reason_text",
    "row_for_candidate",
    "rows_for_candidates",
    "status_text",
]

# ---------------------------------------------------------------- 常量

#: `validate.check_quarantine()` 的 detail 关键字（⑥ 隔离位，只告警）。
DETAIL_QUARANTINE: str = "隔离位"
#: `validate.check_magic()` 接受 `#!` 时写的说明（③ 系统包装器）。
DETAIL_WRAPPER: str = "脚本包装器"
#: `validate.check_arch()` 降权时写的说明（④ Rosetta / 32 位兼容层）。
DETAIL_ARCH_DOWNGRADE: str = "降权"
#: t19 的来源过滤原因（不进错误码表，只在展示层需要一句人话解释）。
REASON_SOURCE_NOT_ALLOWED: str = "source_not_allowed"

#: 表格状态：警告 != 不可用，必须分开显示。
STATUS_READY: str = "ready"
STATUS_WARNING: str = "warning"
STATUS_REJECTED: str = "rejected"

STATUS_LABELS: dict[str, str] = {
    STATUS_READY: "就绪",
    STATUS_WARNING: "警告",
    STATUS_REJECTED: "不可用",
}

ENGINE_LABELS: dict[str, str] = {
    "chromium": "Chrome / Chromium",
    "firefox": "Firefox",
}

SOURCE_LABELS: dict[str, str] = {
    "custom_env": "自定义（环境变量）",
    "custom_ini": "自定义（ini）",
    "managed": "托管",
    "playwright_cache": "Playwright 缓存",
    "system": "系统",
    "legacy_bundled": "随包遗留",
}

#: 告警码（机读，写进 tooltip / 诊断信息）。
WARNING_QUARANTINE: str = "quarantined"
WARNING_EDGE: str = "edge_fingerprint"
WARNING_ARCH: str = "arch_downgrade"
WARNING_LEGACY: str = "legacy_bundled"
NOTE_WRAPPER: str = "wrapper"

#: 告警码 → 人读文案（GUI 只渲染这里，不再各写一份）。
NOTE_TEXTS: dict[str, str] = {
    WARNING_QUARANTINE: "带隔离位：先右键打开一次",
    WARNING_EDGE: "Edge 与 Chrome 指纹有差异",
    WARNING_ARCH: "架构与宿主不一致：转译运行（降权）",
    WARNING_LEGACY: "随包遗留：建议迁移到托管版本",
    NOTE_WRAPPER: "包装器（由它 exec 真正的内核）",
}

#: 版本/架构缺失时的兜底文案（任何位置都不允许出现空白）。
VERSION_UNKNOWN: str = "版本未知"
ARCH_UNKNOWN: str = "未知"


# ---------------------------------------------------------------- 单候选
def format_version(version: str | None) -> str:
    """版本显示：空/空白 → 「版本未知」（硬要求：不允许空白单元格）。"""
    text = str(version or "").strip()
    return text or VERSION_UNKNOWN


def format_arch(arch: str | None) -> str:
    """架构显示：空 → 「未知」。"""
    text = str(arch or "").strip()
    return text or ARCH_UNKNOWN


def format_path(path: str | None, *, show_full: bool = False) -> str:
    """路径显示：默认只给文件名（计划书 §6.2），`show_full` 才展开全路径。"""
    text = str(path or "").strip()
    if not text:
        return "—"
    if show_full:
        return text
    name = os.path.basename(text.rstrip("/\\"))
    return name or text


def candidate_warnings(candidate: Any) -> tuple[str, ...]:
    """能用但必须说一声的项（只读候选字段，不碰文件系统）。

    顺序固定：隔离位 → Edge 指纹 → 架构降权 → 随包遗留，方便测试与截图比对。
    """
    detail = str(getattr(candidate, "detail", "") or "")
    source = str(getattr(candidate, "source", "") or "")
    channel = str(getattr(candidate, "channel", "") or "")
    ok = bool(getattr(candidate, "ok", False))

    found: list[str] = []
    # ⑥ 隔离位：ok 仍为 True（默认不淘汰），但必须显示成警告态。
    if DETAIL_QUARANTINE in detail:
        found.append(WARNING_QUARANTINE)
    # Edge：只有系统安装才会撞上指纹差异。
    if source == "system" and channel == "edge":
        found.append(WARNING_EDGE)
    if ok and DETAIL_ARCH_DOWNGRADE in detail:
        found.append(WARNING_ARCH)
    if source == "legacy_bundled":
        found.append(WARNING_LEGACY)
    return tuple(found)


def candidate_notes(candidate: Any) -> tuple[str, ...]:
    """候选要显示的全部附注：告警文案 + 包装器标注（包装器不是告警）。"""
    notes = [NOTE_TEXTS[code] for code in candidate_warnings(candidate)]
    if DETAIL_WRAPPER in str(getattr(candidate, "detail", "") or ""):
        notes.append(NOTE_TEXTS[NOTE_WRAPPER])
    return tuple(notes)


def candidate_status(candidate: Any) -> str:
    """三态：不可用（未过闸门）→ 警告（能用但要提示）→ 就绪。"""
    if not bool(getattr(candidate, "ok", False)):
        return STATUS_REJECTED
    if candidate_warnings(candidate):
        return STATUS_WARNING
    return STATUS_READY


def status_text(candidate: Any) -> str:
    """状态列文案：`警告 · 带隔离位：先右键打开一次` 这类，告警不会被吞掉。"""
    label = STATUS_LABELS[candidate_status(candidate)]
    notes = candidate_notes(candidate)
    return " · ".join((label, *notes)) if notes else label


def reason_text(candidate: Any) -> str:
    """不可用候选的原因：`arch_mismatch（x86_64 二进制无法在 arm64 宿主上运行）`。

    `source_not_allowed` 是 t19 新增的「被 browserSource 过滤」原因（不进错误码表）：
    这里补一句可行动的说明，免得用户以为浏览器坏了而去重装。
    """
    reason = str(getattr(candidate, "reason", "") or "").strip()
    detail = str(getattr(candidate, "detail", "") or "").strip()
    if reason == REASON_SOURCE_NOT_ALLOWED:
        return f"{reason}（被 browserSource 过滤：改回 auto 或换来源即可）"
    if not reason:
        return detail or "原因未知"
    return f"{reason}（{detail}）" if detail else reason


def row_for_candidate(candidate: Any, *, show_full_path: bool = False) -> dict[str, Any]:
    """一个候选 → 表格行（键名就是列名，GUI 不再自己做格式化）。"""
    status = candidate_status(candidate)
    engine = str(getattr(candidate, "engine", "") or "")
    source = str(getattr(candidate, "source", "") or "")
    channel = str(getattr(candidate, "channel", "") or "")
    notes = candidate_notes(candidate)
    detail = str(getattr(candidate, "detail", "") or "")
    reason = str(getattr(candidate, "reason", "") or "").strip()
    status_text = STATUS_LABELS[status]
    if notes:
        status_text = " · ".join((status_text, *notes))
    if status == STATUS_REJECTED and reason:
        # 不可用行必须把 reason 写在明面上（「为什么没有」不该只藏在 tooltip 里）。
        status_text = f"{status_text} · {reason}"
        if reason == REASON_SOURCE_NOT_ALLOWED:
            # t21：被 browserSource 过滤不是「浏览器坏了」，给一句可行动的话。
            status_text = f"{status_text}（被 browserSource 过滤）"
    return {
        "engine": engine,
        "engine_label": ENGINE_LABELS.get(engine, engine or "—"),
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source or "—"),
        "channel": channel or "unknown",
        "version": format_version(getattr(candidate, "version", None)),
        "arch": format_arch(getattr(candidate, "arch", None)),
        "path": format_path(getattr(candidate, "path", None), show_full=show_full_path),
        "path_full": str(getattr(candidate, "path", "") or ""),
        "status": status,
        "status_label": STATUS_LABELS[status],
        "status_text": status_text,
        "notes": notes,
        "reason": reason,
        "reason_text": "" if status != STATUS_REJECTED else reason_text(candidate),
        "detail": detail,
        "ok": bool(getattr(candidate, "ok", False)),
        "verified_at": "",
        "tooltip": "；".join(part for part in (detail, *notes) if part),
    }


def rows_for_candidates(
    candidates: Iterable[Any],
    *,
    show_full_path: bool = False,
) -> list[dict[str, Any]]:
    """批量转行（保持入参顺序：调用方已经按 rank 排过）。"""
    return [
        row_for_candidate(candidate, show_full_path=show_full_path)
        for candidate in candidates
    ]


# ---------------------------------------------------------------- 汇总
def engine_summary(rows: Sequence[dict[str, Any]], engine: str) -> str:
    """卡片标题用的一句话：`Chrome / Chromium：2 个候选（1 就绪 / 1 警告）`。"""
    label = ENGINE_LABELS.get(engine, engine)
    items = [row for row in rows if row.get("engine") == engine]
    if not items:
        return f"{label}：未找到候选"
    counts: dict[str, int] = {}
    for row in items:
        key = str(row.get("status") or "")
        counts[key] = counts.get(key, 0) + 1
    parts = [
        f"{counts[key]} {STATUS_LABELS[key]}"
        for key in (STATUS_READY, STATUS_WARNING, STATUS_REJECTED)
        if counts.get(key)
    ]
    return f"{label}：{len(items)} 个候选（{' / '.join(parts)}）"


def diagnostics_text(
    rows: Sequence[dict[str, Any]],
    *,
    platform_name: str = "",
    host_arch: str = "",
    manifest_path: str = "",
    manifest_state: str = "",
    selected: Sequence[tuple[str, str]] = (),
) -> str:
    """「复制诊断信息」（计划书 §6.2 只读区）：版本 / 平台 / 候选全表，便于报障。"""
    lines = [
        "SCOPE 浏览器诊断信息",
        f"平台：{platform_name or '未知'}（{host_arch or '架构未知'}）",
        f"manifest：{manifest_path or '未定位'}",
    ]
    if manifest_state:
        lines.append(f"manifest 状态：{manifest_state}")
    for engine, version in selected:
        lines.append(f"当前内核：{ENGINE_LABELS.get(engine, engine)} {version}")
    lines.append("候选：")
    if not rows:
        lines.append("  （未枚举到任何候选）")
    for row in rows:
        suffix = ""
        if row.get("notes"):
            suffix += " · " + "；".join(row["notes"])
        if row.get("reason_text"):
            suffix += " · " + str(row["reason_text"])
        lines.append(
            f"  [{row.get('status')}] {row.get('engine')} {row.get('source')} "
            f"{row.get('channel')} {row.get('version')} {row.get('arch')} "
            f"{row.get('path_full') or row.get('path')}{suffix}"
        )
    return "\n".join(lines)
