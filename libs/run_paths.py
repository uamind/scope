"""运行产物目录构造：产物根与 GUI 任务目录的唯一真相。

计划书 docs/plans/2026-11-25-kunkun-run-artifacts-layout-plan.md §三 / §四：
所有运行产物统一落到 ``<运行期目录>/runs/``，GUI 链路每个任务再取一个专属
子目录 ``gui-<YYYYMMDD>-<HHMMSS>-<mode>-<序号>``。

设计约束（改动前请先读）：

* 产物根只有一个 ``runs/``，运行期目录沿用 ``libs.logtools.RUNNING_PATH``
  语义（开发=项目根、Windows onefile=exe 目录、macOS=.app 外层），本模块不引入
  第二个可写根；
* **绝不删除已有目录**：名称冲突一律序号 +1 新建。旧实现
  （``libs/KunScan.py`` 的全局 ``CountNumber`` + ``shutil.rmtree``）先删后建，
  多窗口/多实例会互删，所以本模块连 ``shutil`` 都不 import；
* 本模块不 import GUI / 引擎，除 ``new_gui_task_dir(create=True)`` 的建目录外
  没有任何副作用；「名字」与「占位」拆成两个函数，单测可只算名字不落盘；
* 报告文件名规则仍归 ``libs/task_report.py`` 的 ``build_task_report_path``
  （签名与文件名格式不动），本模块只决定父目录。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from libs.logtools import RUNNING_PATH

__all__ = [
    "FALLBACK_SCAN_MODE",
    "GUI_SCAN_MODES",
    "GUI_TASK_DIR_PREFIX",
    "GUI_TASK_TIMESTAMP_FORMAT",
    "MAX_GUI_TASK_DIR_RETRIES",
    "RUNS_DIR_NAME",
    "gui_task_dir_name",
    "new_gui_task_dir",
    "normalize_scan_mode",
    "runs_root",
]

#: 唯一的产物根目录名（计划书 D1）。
RUNS_DIR_NAME = "runs"

#: GUI 任务目录固定前缀，与 API 链路的 ``<task_id>`` 区分（计划书 §3.2）。
GUI_TASK_DIR_PREFIX = "gui"

#: 目录名里的时间戳格式：日期与时刻用 "-" 连接，便于字典序排序。
GUI_TASK_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"

#: 合法 scan_mode 白名单，与 libs/KunScan.py 的 setScanMode 保持一致。
GUI_SCAN_MODES = ("wechat", "browser", "qq", "soul")

#: 非法/缺失 scan_mode 的兜底段。
FALLBACK_SCAN_MODE = "task"

#: 同名冲突时的最大候选数（序号从起始值连续 +1 试探）。
MAX_GUI_TASK_DIR_RETRIES = 50


def _sequence_number(index: int | None) -> int:
    """把外部传入的序号收敛成 >= 1 的整数（序号从 1 起，计划书 §3.2）。"""
    try:
        sequence = int(index)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1
    return max(sequence, 1)


def runs_root(runtime_dir: str | Path | None = None) -> Path:
    """返回唯一的产物根 ``<运行期目录>/runs``（纯函数，不建目录、无副作用）。

    Args:
        runtime_dir: 运行期目录；None 时取 ``libs.logtools.RUNNING_PATH``。
            这个参数只为单测与迁移脚本显式指定基线，正常调用一律省略。

    Returns:
        ``Path``：``<运行期目录>/runs``。
    """
    base = Path(runtime_dir) if runtime_dir is not None else Path(RUNNING_PATH)
    return base / RUNS_DIR_NAME


def normalize_scan_mode(scan_mode: str | None) -> str:
    """把 scan_mode 收敛到白名单；非法/缺失兜底 ``"task"``。

    去首尾空白并小写后比对 ``GUI_SCAN_MODES``；白名单外的值（如 "weibo"、
    ""、None）返回 ``FALLBACK_SCAN_MODE``，保证目录名永远可安全落盘。
    """
    text = str(scan_mode or "").strip().lower()
    return text if text in GUI_SCAN_MODES else FALLBACK_SCAN_MODE


def gui_task_dir_name(
    scan_mode: str | None = "wechat",
    started_at: datetime | None = None,
    index: int | None = 1,
) -> str:
    """纯函数生成 GUI 任务目录名，不碰磁盘。

    规则（计划书 §3.2）：``gui-<YYYYMMDD>-<HHMMSS>-<mode>-<序号>``，
    例如 ``gui-20261125-114502-wechat-1``。序号从 1 起，``index`` 传 0、负数、
    None 或多个候选都被占用时的递增由 ``new_gui_task_dir`` 负责。

    Args:
        scan_mode: wechat / browser / qq / soul；其余值兜底 "task"。
        started_at: 任务开始时刻；None 取 ``datetime.now()``。
        index: 序号（1 起）。

    Returns:
        目录名字符串（不含父目录）。
    """
    started_at = started_at or datetime.now()
    return "-".join(
        (
            GUI_TASK_DIR_PREFIX,
            started_at.strftime(GUI_TASK_TIMESTAMP_FORMAT),
            normalize_scan_mode(scan_mode),
            str(_sequence_number(index)),
        )
    )


def new_gui_task_dir(
    scan_mode: str | None,
    started_at: datetime | None = None,
    index: int | None = 0,
    *,
    create: bool = True,
    root: str | Path | None = None,
) -> Path:
    """在产物根下取一个未被占用的 GUI 任务目录并返回其 ``Path``。

    名称冲突时**只做序号 +1 重试，绝不删除任何已有目录/文件**（计划书 D3）：
    同一秒内并发启动、或重跑同一秒任务，都不会丢历史产物。

    Args:
        scan_mode: wechat / browser / qq / soul；其余值兜底 "task"。
        started_at: 任务开始时刻；None 取 ``datetime.now()``。
        index: 起始序号，0/负数/None 按 1 处理。
        create: True（默认）时用 ``mkdir`` 原子占位，返回的目录已存在，调用方
            可直接往里写文件；False 时只探测「是否被占用」，**不落盘**，供单测
            与干跑使用。
        root: 产物根覆盖，None 取 ``runs_root()``；仅测试/迁移脚本显式传入。

    Returns:
        ``<产物根>/gui-<时间戳>-<mode>-<序号>``。

    Raises:
        FileExistsError: 连续 ``MAX_GUI_TASK_DIR_RETRIES`` 个候选名都被占用时
            （不静默覆盖，也不删除占用者）。
    """
    base = Path(root) if root is not None else runs_root()
    start = _sequence_number(index)
    for offset in range(MAX_GUI_TASK_DIR_RETRIES):
        candidate = base / gui_task_dir_name(scan_mode, started_at, start + offset)
        if create:
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            return candidate
        if not candidate.exists():
            return candidate
    raise FileExistsError(
        f"{MAX_GUI_TASK_DIR_RETRIES} 个候选目录名都被占用：{base}"
    )
