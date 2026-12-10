"""libs/run_paths.py 单元测试（计划书 §七 新增用例）。

覆盖计划书 §七 的 5 条：
1. test_runs_root_is_single_source —— GUI 与引擎解析到同一个 runs/；
2. test_task_dir_name_has_mode_and_timestamp —— 名字含 gui-/时间戳/模式；
3. test_task_dir_conflict_appends_index —— 冲突序号 +1 且旧目录内容不丢；
4. test_invalid_scan_mode_falls_back_to_task —— 非法 mode 兜底 "task"；
5. test_no_rmtree_on_existing_dir —— 源码级断言：changeAndStart 不再 rmtree。

第 5 条**依赖 T2**（libs/KunScan.py 的 changeAndStart 改用
run_paths.new_gui_task_dir）：T2 已落地，这里按原约定删掉 xfail 标记，
改为真实断言（旧写法会让它变红）。
"""

import ast
import re
from datetime import datetime
from pathlib import Path

from libs import run_paths

ROOT = Path(__file__).resolve().parents[1]
KUNSCAN_PATH = ROOT / "libs" / "KunScan.py"
STARTED_AT = datetime(2026, 11, 25, 11, 45, 2)


def test_runs_root_is_single_source():
    """产物根只有一个：<运行期目录>/runs，GUI 与引擎同源。"""
    from libs.kunkun_engine.runner import TaskRunner
    from libs.logtools import RUNNING_PATH

    assert run_paths.RUNS_DIR_NAME == "runs"
    assert run_paths.runs_root() == Path(RUNNING_PATH) / "runs"
    assert run_paths.runs_root().parent == Path(RUNNING_PATH)
    assert run_paths.runs_root().name == "runs"

    # 显式传基线只换前缀，末段仍是 runs（不引入第二个可写根）
    assert run_paths.runs_root("/tmp/kunkun-runtime") == Path("/tmp/kunkun-runtime/runs")

    # 引擎默认运行根与 GUI 同源：不会出现 runs/runs 嵌套（T3 复核点）
    engine_root = Path(TaskRunner()._run_root)
    assert engine_root == run_paths.runs_root()
    assert engine_root.parent == Path(RUNNING_PATH)


def test_task_dir_name_has_mode_and_timestamp(tmp_path):
    """目录名 = gui-<YYYYMMDD>-<HHMMSS>-<mode>-<序号>，含模式与开始时刻。"""
    assert (
        run_paths.gui_task_dir_name("wechat", STARTED_AT)
        == "gui-20261125-114502-wechat-1"
    )
    name = run_paths.gui_task_dir_name("browser", STARTED_AT, 12)
    assert name == "gui-20261125-114502-browser-12"
    assert re.fullmatch(r"gui-\d{8}-\d{6}-browser-\d+", name)

    # 序号从 1 起：0 / 负数 / None 都按 1 处理
    assert run_paths.gui_task_dir_name("qq", STARTED_AT, 0).endswith("-qq-1")
    assert run_paths.gui_task_dir_name("qq", STARTED_AT, -5).endswith("-qq-1")
    assert run_paths.gui_task_dir_name("soul", STARTED_AT, None).endswith("-soul-1")

    # create=False 只算名字不落盘，名字与纯函数一致
    root = tmp_path / "runs"
    path = run_paths.new_gui_task_dir("soul", STARTED_AT, create=False, root=root)
    assert path == root / "gui-20261125-114502-soul-1"
    assert not root.exists()


def test_task_dir_conflict_appends_index(tmp_path):
    """同名冲突序号 +1，旧目录与其内容一个字节都不动（禁止 rmtree 的核心回归点）。"""
    root = tmp_path / "runs"
    first = run_paths.new_gui_task_dir("wechat", STARTED_AT, root=root)
    assert first == root / "gui-20261125-114502-wechat-1"
    assert first.is_dir()

    report = first / "上粉记录.json"
    report.write_text("[]", encoding="utf-8")
    network_log = first / "networkLog.txt"
    network_log.write_text("2026-11-25 11:45:02 boot\n", encoding="utf-8")
    screenshot_dir = first / "screenshots"
    screenshot_dir.mkdir()
    screenshot = screenshot_dir / "click_after_1.jpeg"
    screenshot.write_bytes(b"\xff\xd8")

    second = run_paths.new_gui_task_dir("wechat", STARTED_AT, root=root)
    third = run_paths.new_gui_task_dir("wechat", STARTED_AT, root=root)

    assert second.name == "gui-20261125-114502-wechat-2"
    assert third.name == "gui-20261125-114502-wechat-3"

    # 旧目录既不被删也不被清空
    assert first.is_dir()
    assert report.read_text(encoding="utf-8") == "[]"
    assert network_log.read_text(encoding="utf-8") == "2026-11-25 11:45:02 boot\n"
    assert screenshot.read_bytes() == b"\xff\xd8"
    assert sorted(p.name for p in root.iterdir()) == [
        "gui-20261125-114502-wechat-1",
        "gui-20261125-114502-wechat-2",
        "gui-20261125-114502-wechat-3",
    ]

    # 本模块自身不具备删除能力：不 import shutil，也不调用 rmtree
    module_tree = ast.parse((ROOT / "libs" / "run_paths.py").read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(module_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(module_tree)
        if isinstance(node, ast.ImportFrom)
    }
    called = {
        ast.unparse(node.func)
        for node in ast.walk(module_tree)
        if isinstance(node, ast.Call)
    }
    assert "shutil" not in imported
    assert not [name for name in called if "rmtree" in name]


def test_invalid_scan_mode_falls_back_to_task(tmp_path):
    """白名单外的 scan_mode 兜底 "task"，不会拼出奇怪目录名。"""
    root = tmp_path / "runs"
    for bad in ("weibo", "soul2", "", None):
        assert run_paths.normalize_scan_mode(bad) == "task"
        path = run_paths.new_gui_task_dir(bad, STARTED_AT, create=False, root=root)
        assert path.name == "gui-20261125-114502-task-1"

    assert run_paths.FALLBACK_SCAN_MODE == "task"
    # 大小写/首尾空白归一后仍在白名单内
    for good in ("wechat", "browser", "qq", "soul"):
        assert run_paths.normalize_scan_mode(good) == good
    assert run_paths.normalize_scan_mode("  WeChat ") == "wechat"
    assert run_paths.normalize_scan_mode("SOUL") == "soul"


def test_no_rmtree_on_existing_dir():
    """源码级断言：GUI 任务启动不再「先删后建」。

    依赖 T2（libs/KunScan.py 的 changeAndStart）。T2 已落地，断言直接生效。
    """
    source = KUNSCAN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    segments = [
        ast.get_source_segment(source, node) or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "changeAndStart"
    ]

    assert segments, "libs/KunScan.py 里找不到 changeAndStart"
    for segment in segments:
        assert "shutil.rmtree" not in segment
        assert "run_paths" in segment
