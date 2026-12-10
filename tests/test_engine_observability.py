"""运行期内核可观测性统计（libs/kunkun_engine/observability.py）单元测试。

覆盖 §4.6 的报告侧口径：内核/后端分布、engine_mismatch 占比，以及
「没拿到内核结论」的轮次计入 unknown（不猜测）。
"""

from libs.kunkun_engine.observability import (
    UNKNOWN_KERNEL,
    format_kernel_distribution,
    summarize_kernel_distribution,
)
from libs.kunkun_engine.spec import VisitResult


def _visit(index: int, kernel=None, backend=None, mismatch=False) -> VisitResult:
    """构造一条只关心内核字段的 VisitResult。"""
    return VisitResult(
        visit_index=index,
        target_url="https://example.test/landing",
        kernel=kernel,
        backend=backend,
        engine_mismatch=mismatch,
    )


def test_summarize_kernel_distribution_counts_kernel_and_backend() -> None:
    """内核/后端按轮数计数，未取到结论的轮次计入 unknown。"""
    summary = summarize_kernel_distribution(
        [
            _visit(1, "firefox", "playwright"),
            _visit(2, "chromium", "nodriver"),
            _visit(3),
        ]
    )

    assert summary["total"] == 3
    assert summary["kernel"] == {"firefox": 1, "chromium": 1, UNKNOWN_KERNEL: 1}
    assert summary["backend"] == {"playwright": 1, "nodriver": 1, UNKNOWN_KERNEL: 1}
    assert sum(summary["kernel"].values()) == summary["total"]


def test_summarize_kernel_distribution_reports_mismatch_ratio() -> None:
    """engine_mismatch 给出命中轮数与四位小数占比；空输入不为零除。"""
    summary = summarize_kernel_distribution(
        [
            _visit(1, "chromium", "nodriver", mismatch=True),
            _visit(2, "firefox", "playwright"),
            _visit(3, "firefox", "playwright"),
            _visit(4, "firefox", "playwright"),
        ]
    )

    assert summary["engine_mismatch"] == {"count": 1, "ratio": 0.25}
    empty = summarize_kernel_distribution([])
    assert empty["total"] == 0
    assert empty["engine_mismatch"] == {"count": 0, "ratio": 0.0}


def test_summarize_kernel_distribution_accepts_payload_json_dicts() -> None:
    """payload_json 解出来的 dict 与 VisitResult 走同一套口径。"""
    payloads = [
        {"kernel": "chromium", "backend": "nodriver", "engine_mismatch": True},
        {"kernel": None, "backend": None, "engine_mismatch": False},
    ]

    summary = summarize_kernel_distribution(payloads)

    assert summary["kernel"] == {"chromium": 1, UNKNOWN_KERNEL: 1}
    assert summary["engine_mismatch"] == {"count": 1, "ratio": 0.5}


def test_format_kernel_distribution_is_single_readable_line() -> None:
    """格式化输出含 total / kernel / backend / engine_mismatch 四段且不含换行。"""
    summary = summarize_kernel_distribution(
        [_visit(1, "firefox", "playwright"), _visit(2, "firefox", "playwright")]
    )

    line = format_kernel_distribution(summary)

    assert "total=2" in line
    assert "kernel: firefox=2/2" in line
    assert "backend: playwright=2/2" in line
    assert "engine_mismatch: 0/2 (0.0%)" in line
    assert "\n" not in line


def test_format_kernel_distribution_handles_empty_summary() -> None:
    """没有结果时只报 total=0，不打印零分布的噪音。"""
    assert format_kernel_distribution(summarize_kernel_distribution([])) == "total=0"
