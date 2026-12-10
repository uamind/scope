"""运行期内核可观测性统计（计划书 §4.6）。

VisitResult 里的 kernel / backend / engine_mismatch 会随结果落进
`task_results.payload_json`；本模块只提供把这些值聚合成「内核分布 +
mismatch 占比」的纯函数，供报告、发版统计与排障脚本复用：

- summarize_kernel_distribution：输入 VisitResult 或 payload_json 解出来的
  dict，输出 total / kernel / backend / engine_mismatch 四段；
- format_kernel_distribution：把上面的汇总压成一行，可直接进日志。

约束：纯函数，不读文件、不连库、不 import PySide6；未取到内核的结果统一计入
unknown，保证分布条数之和恒等于 total（宁可显示 unknown，也不猜测）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from libs.kunkun_engine.spec import VisitResult

__all__ = [
    "UNKNOWN_KERNEL",
    "format_kernel_distribution",
    "summarize_kernel_distribution",
]

#: 没拿到内核结论（例如开始前已取消、单轮超时）时的归集键
UNKNOWN_KERNEL: Final[str] = "unknown"


def _field(item: VisitResult | Mapping[str, Any], name: str) -> Any:
    """从 VisitResult 或 payload_json dict 上取一个字段。"""
    if isinstance(item, Mapping):
        return item.get(name)
    return getattr(item, name, None)


def _count_key(value: Any) -> str:
    """把内核/后端值归一成计数的键；空值计入 unknown。"""
    text = str(value or "").strip()
    return text or UNKNOWN_KERNEL


def summarize_kernel_distribution(
    results: Iterable[VisitResult | Mapping[str, Any]],
) -> dict[str, Any]:
    """统计内核/后端分布与 engine_mismatch 占比（计划书 §4.6）。

    参数：results 可以是 VisitResult 列表，也可以是 payload_json 解出来的 dict
    列表（服务层导出脚本直接读库时用后者）。返回值结构固定：

    - total：参与统计的轮数；
    - kernel / backend：{取值: 轮数}，未取到结论计 unknown；
    - engine_mismatch：{"count": 命中轮数, "ratio": 占比（0-1，四位小数）}。
    """
    items = list(results)
    total = len(items)
    kernel_counts: dict[str, int] = {}
    backend_counts: dict[str, int] = {}
    mismatch_count = 0
    for item in items:
        kernel_key = _count_key(_field(item, "kernel"))
        kernel_counts[kernel_key] = kernel_counts.get(kernel_key, 0) + 1
        backend_key = _count_key(_field(item, "backend"))
        backend_counts[backend_key] = backend_counts.get(backend_key, 0) + 1
        if bool(_field(item, "engine_mismatch")):
            mismatch_count += 1
    return {
        "total": total,
        "kernel": kernel_counts,
        "backend": backend_counts,
        "engine_mismatch": {
            "count": mismatch_count,
            "ratio": round(mismatch_count / total, 4) if total else 0.0,
        },
    }


def _format_counts(counts: Mapping[str, int], total: int) -> str:
    """把 {取值: 轮数} 压成 "firefox=2/3, chromium=1/3"（按轮数降序）。"""
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{name}={count}/{total}" for name, count in ordered)


def format_kernel_distribution(summary: Mapping[str, Any]) -> str:
    """把 summarize_kernel_distribution 的结果压成一行可读文本。"""
    total = int(summary.get("total") or 0)
    if total <= 0:
        return "total=0"
    mismatch = summary.get("engine_mismatch") or {}
    mismatch_count = int(mismatch.get("count") or 0)
    ratio = float(mismatch.get("ratio") or 0.0)
    kernel_text = _format_counts(dict(summary.get("kernel") or {}), total)
    backend_text = _format_counts(dict(summary.get("backend") or {}), total)
    return (
        f"total={total}; kernel: {kernel_text}; backend: {backend_text}; "
        f"engine_mismatch: {mismatch_count}/{total} ({ratio * 100:.1f}%)"
    )
