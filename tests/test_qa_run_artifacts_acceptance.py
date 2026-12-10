"""T5 验收（QA 独立用例）：运行产物目录重构的验收口径。

对应 docs/plans/2026-11-25-kunkun-run-artifacts-layout-plan.md §七。本文件是
**QA 侧独立验收**：只补测试、不改实现，用自建桩直接驱动 GUI 任务启动路径
（不起真实浏览器、不起真实任务），锚定四条验收口径：

1. `test_preexisting_same_name_task_dir_keeps_marker_and_bumps_index`
   —— 任务开始之前就存在同名任务目录（里面带标记文件），再跑一次
   changeAndStart：新目录序号 +1、标记文件一个字节都没少、运行期根目录没有
   新增裸数字目录；
2. `test_task_report_filename_rule_unchanged_inside_task_dir`
   —— 报告仍由 libs/task_report.build_task_report_path 生成，签名与文件名规则
   （`<tag>---YYYY-MM-DD_HH-MM_上粉记录.json`）不变，只是父目录换成 runs/gui-…/；
3. `test_gui_task_dir_and_engine_default_root_share_runs_root`
   —— GUI 任务目录的父目录 == 引擎默认 run_root == <运行期目录>/runs，且没有
   runs/runs 嵌套（T3 对齐点）；
4. `test_no_delete_primitives_in_run_artifact_sources`
   —— 源码级防回归：changeAndStart 区域、libs/run_paths.py、scripts/migrate_run_dirs.py
   都不含删除原语（shutil.rmtree / os.remove / Path.unlink）。
"""

import ast
import inspect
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
MIGRATE_PATH = ROOT / "scripts" / "migrate_run_dirs.py"
FIXED_NOW = datetime(2026, 11, 25, 11, 45, 2)
FIRST_TASK_DIR = "gui-20261125-114502-wechat-1"
SECOND_TASK_DIR = "gui-20261125-114502-wechat-2"


class _FixedDatetime(datetime):
    """固定 datetime.now()：两次任务落在同一秒，序号冲突才可复现。"""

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
    """Worker 任务替身：changeAndStart 只把它透传给已打桩的 createGet。"""

    cancel_event = None


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _make_widget(monkeypatch, runtime_dir):
    """离屏 Widget：产物根指向 tmp（不往仓库写产物），不探测真实屏幕。"""
    _app()
    widget = Widget()
    ui = widget.ui
    monkeypatch.setattr(ui, "saveIni", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_paths, "RUNNING_PATH", str(runtime_dir))
    monkeypatch.setattr(KunScan, "datetime", _FixedDatetime)
    monkeypatch.setattr(KunScan, "get_screen_slots", lambda: [False])
    monkeypatch.setattr(KunScan, "get_partition_coordinates", lambda *a, **k: (0, 0))
    ui.autoQueery = False
    KunScan.ts.clear()
    return widget


def _stub_create_get(monkeypatch, ui, captured):
    def fake_create_get(x, y, path, setPath, tag, CNumber, task, tPath, *a, **k):
        captured.append({"tPath": tPath, "CNumber": CNumber})
        return {}

    monkeypatch.setattr(ui, "createGet", fake_create_get)


def test_preexisting_same_name_task_dir_keeps_marker_and_bumps_index(
    monkeypatch, tmp_path
):
    """同名目录先存在（带标记文件）→ 新目录序号 +1，标记文件仍在。"""
    runtime_dir = tmp_path / "runtime"
    runs_dir = runtime_dir / "runs"
    occupied = runs_dir / FIRST_TASK_DIR
    (occupied / "screenshots").mkdir(parents=True)
    marker = occupied / "MARKER.txt"
    marker.write_text("上一个任务的产物，不许动\n", encoding="utf-8")
    shot = occupied / "screenshots" / "click_after_1.jpeg"
    shot.write_bytes(b"\xff\xd8marker")

    widget = _make_widget(monkeypatch, runtime_dir)
    ui = widget.ui
    captured = []
    _stub_create_get(monkeypatch, ui, captured)
    try:
        ui.setScanMode("wechat")
        ui.changeAndStart(_FakeTask())
        assert len(captured) == 1

        text = captured[0]["tPath"]
        assert isinstance(text, str)
        task_dir = Path(text)
        # 形如 <运行期目录>/runs/gui-<YYYYMMDD>-<HHMMSS>-<mode>-<n>/
        assert task_dir.parent == runs_dir
        assert re.fullmatch(r"gui-20261125-114502-wechat-\d+", task_dir.name)
        # 冲突只加序号：占用者本身不动，新目录是 -2
        assert task_dir.name == SECOND_TASK_DIR
        assert task_dir.is_dir()

        # 标记文件与旧产物一个字节都没少
        assert marker.read_text(encoding="utf-8") == "上一个任务的产物，不许动\n"
        assert shot.read_bytes() == b"\xff\xd8marker"
        assert occupied.is_dir()

        # 运行期根目录没有新增裸数字目录（旧 CountNumber 写法的特征）
        runtime_entries = sorted(p.name for p in runtime_dir.iterdir())
        assert runtime_entries == ["runs"]
        assert not [name for name in runtime_entries if name.isdigit()]
        assert [
            name for name in runtime_entries if re.fullmatch(r"\d+", name)
        ] == []
        assert sorted(p.name for p in runs_dir.iterdir()) == [
            FIRST_TASK_DIR,
            SECOND_TASK_DIR,
        ]
    finally:
        KunScan.ts.clear()
        widget.close()


def test_task_report_filename_rule_unchanged_inside_task_dir(monkeypatch, tmp_path):
    """报告文件名规则与签名不变，只是父目录换成 runs/gui-…/。"""
    params = list(inspect.signature(build_task_report_path).parameters)
    assert params == ["report_dir", "tag", "started_at"]

    widget = _make_widget(monkeypatch, tmp_path)
    ui = widget.ui
    captured = []
    _stub_create_get(monkeypatch, ui, captured)
    try:
        ui.setScanMode("browser")
        ui.changeAndStart(_FakeTask())
        task_dir = Path(captured[0]["tPath"])
        assert task_dir.name == "gui-20261125-114502-browser-1"

        report_path = build_task_report_path(task_dir, "窗口A", FIXED_NOW)
        assert report_path.parent == task_dir
        assert report_path.name == "窗口A---2026-11-25_11-45_上粉记录.json"
        # 名称里的标签会被安全化，规则本身没变
        unsafe = build_task_report_path(task_dir, "窗口/A", FIXED_NOW)
        assert unsafe.parent == task_dir
        assert unsafe.name == "窗口_A---2026-11-25_11-45_上粉记录.json"

        # networkLog 与截图子目录继续跟同一任务目录
        assert Path(os.path.join(captured[0]["tPath"], "networkLog.txt")).parent == (
            task_dir
        )
        assert (task_dir / "screenshots").parent == task_dir
    finally:
        KunScan.ts.clear()
        widget.close()


def test_gui_task_dir_and_engine_default_root_share_runs_root(monkeypatch, tmp_path):
    """GUI 任务目录的父目录 == 引擎默认 run_root == <运行期目录>/runs。"""
    from libs.kunkun_engine.runner import TaskRunner

    monkeypatch.setattr(run_paths, "RUNNING_PATH", str(tmp_path))
    shared_root = run_paths.runs_root()
    assert shared_root == tmp_path / "runs"
    assert not shared_root.exists()  # runs_root 是纯函数，不落盘

    engine_root = Path(TaskRunner()._run_root)
    assert engine_root == shared_root
    assert engine_root.parent == tmp_path  # 没有 runs/runs 嵌套

    gui_dir = run_paths.new_gui_task_dir("wechat", FIXED_NOW, create=False)
    assert gui_dir.parent == shared_root
    assert gui_dir.parent.parent == tmp_path
    assert not gui_dir.exists()  # create=False 只探测，不落盘


def _forbidden_calls(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            dotted = ast.unparse(node.func)
            if "rmtree" in dotted or dotted.endswith("unlink") or "os.remove" in dotted:
                names.add(dotted)
    return names


def _imported_modules(tree: ast.AST) -> set[str]:
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    return imported


def test_no_delete_primitives_in_run_artifact_sources():
    """源码级防回归：产物路径三处源码都不具备删除能力。"""
    kunscan_source = KUNSCAN_PATH.read_text(encoding="utf-8")
    kunscan_tree = ast.parse(kunscan_source)
    segments = [
        ast.get_source_segment(kunscan_source, node) or ""
        for node in ast.walk(kunscan_tree)
        if isinstance(node, ast.FunctionDef) and node.name == "changeAndStart"
    ]
    assert segments, "libs/KunScan.py 里找不到 changeAndStart"
    for segment in segments:
        assert "shutil.rmtree" not in segment
        assert "os.remove" not in segment
        assert "run_paths" in segment

    run_paths_tree = ast.parse(
        (ROOT / "libs" / "run_paths.py").read_text(encoding="utf-8")
    )
    assert "shutil" not in _imported_modules(run_paths_tree)
    assert _forbidden_calls(run_paths_tree) == set()

    migrate_tree = ast.parse(MIGRATE_PATH.read_text(encoding="utf-8"))
    assert "shutil" not in _imported_modules(migrate_tree)
    assert _forbidden_calls(migrate_tree) == set()
    # 迁移脚本只做同一文件系统内的 rename，不做 copy+delete
    assert not [
        ast.unparse(node.func)
        for node in ast.walk(migrate_tree)
        if isinstance(node, ast.Call) and "copy" in ast.unparse(node.func)
    ]
