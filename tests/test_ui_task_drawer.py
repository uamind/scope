"""任务表六列 + 详情抽屉（详情 / 事件 / 结果）+ 事件按 seq 去重 + 空状态。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QListWidget, QPlainTextEdit, QStackedWidget

from libs.KunScan import TASK_TABLE_HEADERS, Widget


def _app():
    return QApplication.instance() or QApplication([])


def _widget(monkeypatch):
    _app()
    widget = Widget()
    monkeypatch.setattr(widget.ui, "saveIni", lambda *args, **kwargs: None)
    return widget


def _seed(ui):
    return ui.upsertTaskRecord(
        "tsk_9f2a",
        target="example.com/landing",
        status="run",
        progress=0.62,
        exit_ip="203.0.113.7",
        user_agent="MicroMessenger 8.0.73",
        dwell="12s",
        result="https://example.com/code/ABC123",
    )


def test_task_table_six_columns_and_empty_state(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert ui.taskTableWidget.columnCount() == 6
        headers = [ui.taskTableWidget.horizontalHeaderItem(i).text() for i in range(6)]
        assert headers == list(TASK_TABLE_HEADERS)

        assert ui.taskTableWidget.rowCount() == 0
        assert ui.taskEmptyState.isHidden() is False
        assert ui.taskTableWidget.isHidden() is True

        _seed(ui)
        assert ui.taskTableWidget.rowCount() == 1
        assert ui.taskEmptyState.isHidden() is True
        assert ui.taskTableWidget.isHidden() is False
        assert [
            ui.taskTableWidget.item(0, column).text() for column in range(6)
        ] == [
            "tsk_9f2a",
            "● 运行中",
            "62%",
            "203.0.113.7",
            "MicroMessenger 8.0.73",
            "12s",
        ]

        ui.upsertTaskRecord("tsk_9f2a", status="ok", progress=1.0)
        assert ui.taskTableWidget.rowCount() == 1
        assert ui.taskTableWidget.item(0, 1).text() == "✓ 成功"
        assert ui.taskTableWidget.item(0, 2).text() == "100%"

        ui.resetTaskRecords()
        assert ui.taskTableWidget.rowCount() == 0
        assert ui.taskEmptyState.isHidden() is False
    finally:
        widget.close()


def test_task_summary_counts_states(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        ui.upsertTaskRecord("tsk_a", status="run", progress=0.2)
        ui.upsertTaskRecord("tsk_b", status="ok", progress=1.0)
        ui.upsertTaskRecord("tsk_c", status="fail", progress=0.3)
        assert ui.taskSummaryLabel.text() == "3 条 · 运行 1 / 成功 1 / 失败 1"
    finally:
        widget.close()


def test_events_are_deduped_by_seq(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _seed(ui)
        assert ui.appendTaskEvent("tsk_9f2a", 1, "task.started", "", ts="15:42:01") is True
        assert ui.appendTaskEvent("tsk_9f2a", 2, "visit.started", "#1", ts="15:42:02") is True
        # SSE 续传会重放同一 seq：必须丢弃且不改列表
        assert ui.appendTaskEvent("tsk_9f2a", 2, "visit.started", "#1", ts="15:42:02") is False
        assert ui.appendTaskEvent("tsk_9f2a", 3, "visit.completed", "ip 203.0.113.7") is True
        assert sorted(ui.task_events["tsk_9f2a"]) == [1, 2, 3]

        ui.selectTaskRecord("tsk_9f2a")
        ui.setDetailTab("events")
        assert isinstance(ui.detailEventList, QListWidget)
        assert ui.detailEventList.count() == 3
        assert ui.detailEventEmptyLabel.isHidden() is True
        texts = [ui.detailEventList.item(i).text() for i in range(3)]
        assert texts[0].startswith("15:42:01")
        assert "task.started" in texts[0]
    finally:
        widget.close()


def test_row_selection_opens_drawer_with_three_tabs(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _seed(ui)
        assert ui.uiDetailDock.isHidden() is True

        ui.taskTableWidget.selectRow(0)
        assert ui.uiDetailDock.isHidden() is False
        assert isinstance(ui.detailTabStack, QStackedWidget)
        assert ui.detailTabStack.count() == 3
        assert ui.detailTabStack.currentIndex() == 0
        assert ui.detailTaskIdLabel.text() == "tsk_9f2a"
        assert ui.detailStatusBadge.text() == "运行中"
        assert ui.detailStatusBadge.property("badge") == "run"
        assert ui.detailProgressLabel.text() == "62%"
        assert ui.detailExitIpLabel.text() == "203.0.113.7"
        assert ui.detailUserAgentLabel.text() == "MicroMessenger 8.0.73"
        assert ui.detailDwellLabel.text() == "12s"

        ui.setDetailTab("events")
        assert ui.detailTabStack.currentIndex() == 1
        assert ui.detailTabEventsButton.isChecked() is True
        assert ui.detailTabInfoButton.isChecked() is False

        ui.setDetailTab("result")
        assert ui.detailTabStack.currentIndex() == 2
        assert isinstance(ui.detailResultView, QPlainTextEdit)
        assert "ABC123" in ui.detailResultView.toPlainText()
        assert ui.detailResultEmptyLabel.isHidden() is True

        # 未知 tab 回落到详情页，不抛异常
        ui.setDetailTab("unknown")
        assert ui.detailTabStack.currentIndex() == 0
    finally:
        widget.close()


def test_drawer_close_button_hides_panel(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _seed(ui)
        ui.taskTableWidget.selectRow(0)
        assert ui.uiDetailDock.isHidden() is False
        ui.detailCloseButton.click()
        assert ui.uiDetailDock.isHidden() is True
    finally:
        widget.close()


def test_legacy_table_rows_mirror_into_drawer(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        ui.url = "https://example.com/landing"
        ui.populateTableData(
            0,  # number
            1,  # current
            3,  # count
            0,  # taskStatus
            3,  # taskCount
            0,  # taskSure
            0,  # taskFaild
            0,  # androidNum
            1,  # CNumber
            8,  # lowRemain
            12,  # highRemain
            5,  # lowTaskTime
            10,  # highTaskTime
            0.7,  # linkOne
            "run-01",  # tag
            False,  # proxyCC
            False,  # noProxy
        )
        assert "tsk_001" in ui.task_records
        record = ui.task_records["tsk_001"]
        assert record["target"].endswith("example.com/landing")
        assert record["dwell"] == "8-12s"
        assert ui.taskTableWidget.rowCount() == 1

        ui.updateTableRowData(0, 3, 2, 1, 2)
        record = ui.task_records["tsk_001"]
        assert record["status"] == "fail"
        assert record["progress"] == 1.0

        ui.updateStatus(0, 3)
        assert ui.task_records["tsk_001"]["status"] == "ok"
    finally:
        widget.close()
