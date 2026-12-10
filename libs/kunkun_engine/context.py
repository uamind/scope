"""任务级执行上下文（计划书 §2.2 C1）。

把原先散落在共享 ``Ui_Widget`` 实例上的任务级状态收敛成不可变值对象：
``_activeTaskReportPath`` / ``_activeScanMode`` / ``_activeTraceDir`` /
``_lastAutomationElapsedSeconds`` / ``_lastSimulateClickAttempted`` 等字段
在引擎里只从 TaskContext 读取，不再读写宿主对象属性，从而支持并发任务。

本模块不 import PySide6，也不 import libs.KunScan，可在无头进程安全 import。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

__all__ = ["TaskContext"]


@dataclass(frozen=True, slots=True)
class TaskContext:
    """一次任务执行期间的不可变状态快照。

    字段语义：

    - report_path：本轮任务的上粉记录 JSON 落盘路径，None 表示不写报告；
    - scan_mode：wechat / qq / browser，写入报告与日志；
    - trace_dir：本轮任务的 trace 产物目录（截图/轨迹落在这里）；
    - last_automation_elapsed_seconds：上一轮自动化实际耗时（秒），
      访问编排会从配置停留时间里扣除，避免总停留被自动化等待放大；
    - last_click_attempted：上一轮自动化是否真正执行过模拟点击；
    - captcha_rate：自动验证码命中比例 0-1；
    - simulate_click_enabled：是否启用自动模拟点击；
    - simulate_click_rate：自动模拟点击命中比例 0-1；
    - record_automation：是否开启自动化脚本录制（page.pause 录制分支）。

    所有字段都有默认值，保证 GUI 侧只设置了个别属性的历史用法仍然可用；
    需要变更时用 updated() 生成新对象，避免并发任务之间互相覆盖。
    """

    report_path: str | None = None
    scan_mode: str = "wechat"
    trace_dir: str | None = None
    last_automation_elapsed_seconds: int = 0
    last_click_attempted: bool = False
    captcha_rate: float = 1.0
    simulate_click_enabled: bool = False
    simulate_click_rate: float = 1.0
    record_automation: bool = False

    def updated(self, **changes: object) -> TaskContext:
        """返回替换若干字段后的新上下文（不修改自身，便于并发安全）。"""
        return replace(self, **changes)
