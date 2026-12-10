"""T2 验收：GUI 任务产物落到 <运行期目录>/runs/gui-<时间戳>-<模式>-<序号>/。

计划书 §六 T2 / §七 的验收口径（不依赖真实浏览器，全部用桩）：

* changeAndStart 通过 libs/run_paths.py 取目录，tPath 指向 runs/gui-…；
* 名称冲突只加序号，上一个任务目录里的产物一个字节都不动；
* tPath 仍是字符串，报告路径（build_task_report_path）与 networkLog
  跟着同一个目录走，下游 os.path.join 用法不变；
* 源码级：libs/KunScan.py 不再出现 shutil.rmtree。
"""

import os
import re
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from libs import KunScan, run_paths
from libs.KunScan import Widget
from libs.task_report import build_task_report_path

ROOT = Path(__file__).resolve().parents[1]
KUNSCAN_PATH = ROOT / "libs" / "KunScan.py"
FIXED_NOW = datetime(2026, 11, 25, 11, 45, 2)


class _FixedDatetime(datetime):
    """固定 datetime.now()，让两次任务落在同一秒，序号冲突可复现。"""

    @classmethod
    def now(cls, tz=None):
        return cls(
            FIXED_NOW.year,
            FIXED_NOW.month,
            FIXED_NOW.day,
            FIXED_NOW.hour,
            FIXED_NOW.minute,
            FIXED_NOW.second,
        )


class _FakeTask:
    """Worker 替身：changeAndStart 只把它透传给 createGet（已打桩）。"""

    cancel_event = None


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _widget(monkeypatch, runtime_dir):
    """建一个离屏 Widget，并把产物根指到 tmp_path（不往仓库写产物）。"""
    _app()
    widget = Widget()
    ui = widget.ui
    monkeypatch.setattr(ui, "saveIni", lambda *args, **kwargs: None)
    # 产物根的唯一来源是 logtools.RUNNING_PATH，run_paths 在 import 期取了同名值。
    monkeypatch.setattr(run_paths, "RUNNING_PATH", str(runtime_dir))
    # 固定时钟：目录名里的时间戳可预测，两次任务同秒。
    monkeypatch.setattr(KunScan, "datetime", _FixedDatetime)
    # 窗口槽位/显示器探测与真实屏幕无关，直接给固定结果。
    monkeypatch.setattr(KunScan, "get_screen_slots", lambda: [False])
    monkeypatch.setattr(KunScan, "get_partition_coordinates", lambda *a, **k: (0, 0))
    ui.autoQueery = False
    KunScan.ts.clear()
    return widget


def _install_create_get(monkeypatch, ui, captured):
    """替身 createGet：只记录本次拿到的 tPath / 行号，不碰浏览器与网络。"""

    def fake_create_get(x, y, path, setPath, tag, CNumber, task, tPath, *args, **kwargs):
        captured.append({"tPath": tPath, "CNumber": CNumber})
        return {}

    monkeypatch.setattr(ui, "createGet", fake_create_get)


def test_change_and_start_writes_into_runs_gui_dir(monkeypatch, tmp_path):
    """跑一次 changeAndStart：tPath = <运行期目录>/runs/gui-<时间戳>-<模式>-<序号>。"""
    widget = _widget(monkeypatch, tmp_path)
    ui = widget.ui
    captured = []
    _install_create_get(monkeypatch, ui, captured)
    try:
        ui.setScanMode("wechat")
        ui.changeAndStart(_FakeTask())

        assert len(captured) == 1
        tPath = captured[0]["tPath"]
        # tPath 仍是字符串，下游 os.path.join / open 的既有用法不变
        assert isinstance(tPath, str)
        assert "runs/gui-" in tPath.replace(os.sep, "/")

        task_dir = Path(tPath)
        assert task_dir.parent == tmp_path / "runs"
        assert task_dir.is_dir()
        assert re.fullmatch(r"gui-20261125-114502-wechat-\d+", task_dir.name)
        # 不再出现裸数字目录
        assert not re.fullmatch(r"\d+", task_dir.name)

        # 行号仍从 1 起（旧 CountNumber 语义），且不再依赖全局计数器
        assert captured[0]["CNumber"] == 1

        # 报告路径与 networkLog 跟着同一个 tPath，不另起目录
        report_path = build_task_report_path(tPath, "窗口A", FIXED_NOW)
        assert Path(report_path).parent == task_dir
        assert Path(os.path.join(tPath, "networkLog.txt")).parent == task_dir
    finally:
        KunScan.ts.clear()
        widget.close()


def test_scan_mode_is_carried_into_dir_name(monkeypatch, tmp_path):
    """目录名带扫描模式；白名单外的模式兜底 task（不拼出奇怪目录名）。"""
    widget = _widget(monkeypatch, tmp_path)
    ui = widget.ui
    captured = []
    _install_create_get(monkeypatch, ui, captured)
    try:
        ui.setScanMode("qq")
        ui.changeAndStart(_FakeTask())
        assert Path(captured[0]["tPath"]).name == "gui-20261125-114502-qq-1"

        ui.scanMode = "weibo"  # 模拟脏配置直写
        ui.changeAndStart(_FakeTask())
        assert Path(captured[-1]["tPath"]).name == "gui-20261125-114502-task-2"
    finally:
        KunScan.ts.clear()
        widget.close()


def test_second_run_keeps_previous_task_dir(monkeypatch, tmp_path):
    """同秒再跑一次：序号 +1 新建，上一个任务目录与产物一个字节都不动。"""
    widget = _widget(monkeypatch, tmp_path)
    ui = widget.ui
    captured = []
    _install_create_get(monkeypatch, ui, captured)
    try:
        ui.setScanMode("wechat")
        ui.changeAndStart(_FakeTask())
        first = Path(captured[0]["tPath"])
        report = first / "上粉记录.json"
        report.write_text("[]", encoding="utf-8")
        network_log = first / "networkLog.txt"
        network_log.write_text("boot\n", encoding="utf-8")
        screenshots = first / "screenshots"
        screenshots.mkdir()
        (screenshots / "click_after_1.jpeg").write_bytes(b"\xff\xd8")

        ui.changeAndStart(_FakeTask())
        second = Path(captured[1]["tPath"])

        assert first.name == "gui-20261125-114502-wechat-1"
        assert second.name == "gui-20261125-114502-wechat-2"
        assert first.is_dir() and second.is_dir()
        assert report.read_text(encoding="utf-8") == "[]"
        assert network_log.read_text(encoding="utf-8") == "boot\n"
        assert (screenshots / "click_after_1.jpeg").read_bytes() == b"\xff\xd8"
        assert sorted(p.name for p in (tmp_path / "runs").iterdir()) == [
            "gui-20261125-114502-wechat-1",
            "gui-20261125-114502-wechat-2",
        ]
    finally:
        KunScan.ts.clear()
        widget.close()


def test_kunscan_source_has_no_rmtree():
    """源码级：GUI 任务启动链路不再出现 shutil.rmtree（计划书 D3 / §七）。"""
    source = KUNSCAN_PATH.read_text(encoding="utf-8")
    assert "shutil.rmtree" not in source
    assert "import shutil" not in source

def _fake_worker(monkeypatch, started):
    """QThread 替身：start() 只登记，不真起线程（同 tests/test_ui_run_view.py 的桩）。"""

    class _FakeSignal:
        def connect(self, callback):
            self.callback = callback

    class _FakeWorker:
        def __init__(self, _parent=None):
            self.finished = _FakeSignal()
            self.workerFunction = None

        def start(self):
            started.append(self)

        def cancel(self):
            return None

        def isRunning(self):
            return False

    monkeypatch.setattr(KunScan, "Worker", _FakeWorker)
    return _FakeWorker


def test_add_task_button_registers_worker_and_uses_runs_dir(monkeypatch, tmp_path):
    """点「添加任务」→ 线程登记从 1 起，线程函数体同步跑也落到 runs/gui-…/。"""
    widget = _widget(monkeypatch, tmp_path)
    ui = widget.ui
    captured = []
    started = []
    _install_create_get(monkeypatch, ui, captured)
    _fake_worker(monkeypatch, started)
    try:
        ui.setScanMode("soul")
        ui.urlLineEdit.setText("https://example.com/landing")
        ui.gameModeCheckBox.setChecked(False)
        ui.chromeCheckBox.setChecked(False)
        assert ui.validateAdvancedParams() is True

        ui.onAddTaskButtonClicked()
        assert len(started) == 1
        assert list(KunScan.ts) == [1]

        # 同步执行线程函数体（不真起线程），验证目录确实来自 run_paths
        started[0].workerFunction(_FakeTask())
        task_dir = Path(captured[0]["tPath"])
        assert task_dir.name == "gui-20261125-114502-soul-1"
        assert task_dir.parent == tmp_path / "runs"
        assert task_dir.is_dir()
    finally:
        KunScan.ts.clear()
        widget.close()
