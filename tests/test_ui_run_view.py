"""运行台双模：简易态 ≤6 个可见参数，高级态 8 组 25 参数且滚动区不遮挡主按钮。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QLineEdit,
    QScrollArea,
    QSlider,
)

from libs import KunScan
from libs.KunScan import (
    ADVANCED_PARAM_GROUPS,
    SIMPLE_PRIMARY_WIDGETS,
    TASK_TABLE_HEADERS,
    Widget,
)

PARAM_KINDS = (QLineEdit, QComboBox, QSlider, QCheckBox, QAbstractSpinBox)


def _app():
    return QApplication.instance() or QApplication([])


def _widget(monkeypatch):
    _app()
    widget = Widget()
    monkeypatch.setattr(widget.ui, "saveIni", lambda *args, **kwargs: None)
    return widget


def _visible_params(page):
    names = set()
    for kind in PARAM_KINDS:
        for param in page.findChildren(kind):
            if param.isVisibleTo(page):
                names.add(param.objectName())
    return names


def _enter_simple_mode(ui):
    ui.uiModeComboBox.setCurrentIndex(1)
    ui.onUiModeChanged()


def test_simple_mode_exposes_exactly_six_params(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _enter_simple_mode(ui)
        visible = _visible_params(ui.simpleConfigPage)
        assert len(visible) == 6
        assert visible == set(SIMPLE_PRIMARY_WIDGETS)
        assert ui.runModeHintLabel.text() == "简易参数 · 6 个"
        # 简易页自带主按钮，动作条不再重复一个「添加任务」
        assert ui.addTaskButton.isHidden() is True
        ui.uiModeComboBox.setCurrentIndex(0)
        ui.onUiModeChanged()
        assert ui.addTaskButton.isHidden() is False
    finally:
        widget.close()


def test_simple_more_toggle_reveals_ratio_and_extra_settings(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _enter_simple_mode(ui)
        assert ui.simpleAccessGroupBox.isHidden() is True
        assert ui.simpleRatioGroupBox.isHidden() is True
        assert ui.simpleMoreToggleButton.text() == "更多参数"

        ui.simpleMoreToggleButton.setChecked(True)
        ui.onSimpleMoreToggled(True)
        assert ui.simpleAccessGroupBox.isHidden() is False
        assert ui.simpleRatioGroupBox.isHidden() is False
        assert len(_visible_params(ui.simpleConfigPage)) > 6
        assert ui.simpleMoreToggleButton.text() == "收起参数"

        ui.simpleMoreToggleButton.setChecked(False)
        ui.onSimpleMoreToggled(False)
        assert len(_visible_params(ui.simpleConfigPage)) == 6
    finally:
        widget.close()


def test_advanced_panel_groups_25_params_into_eight_boxes(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        ui.uiModeComboBox.setCurrentIndex(0)
        ui.onUiModeChanged()

        assert len(ADVANCED_PARAM_GROUPS) == 8
        counted = [name for _, _, params in ADVANCED_PARAM_GROUPS for name in params]
        assert len(counted) == 25
        assert len(set(counted)) == 25

        visible = _visible_params(ui.advancedConfigPage)
        assert set(counted) <= visible

        for group_name, group_title, params in ADVANCED_PARAM_GROUPS:
            group_box = getattr(ui, group_name)
            assert isinstance(group_box, QGroupBox)
            assert group_box.title() == group_title
            assert group_box.property("uiRole") == "card"
            for param_name in params:
                param = getattr(ui, param_name)
                assert param.isVisibleTo(ui.advancedConfigPage), param_name
                assert group_box.isAncestorOf(param), (
                    f"{param_name} 应该收纳在 {group_name}"
                )
        assert ui.runModeHintLabel.text() == "高级参数 · 8 组 / 25 个"
    finally:
        widget.close()


def test_scroll_area_never_covers_primary_action(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert isinstance(ui.runScrollArea, QScrollArea)
        assert ui.runScrollArea.widgetResizable() is True
        assert ui.runScrollArea.isAncestorOf(ui.configStackedWidget)
        assert ui.runScrollArea.isAncestorOf(ui.advancedConfigPage)
        # 主按钮与任务表都在滚动区之外，滚动到底也不会被参数区挤走
        assert not ui.runScrollArea.isAncestorOf(ui.addTaskButton)
        assert not ui.runScrollArea.isAncestorOf(ui.taskTableWidget)
    finally:
        widget.close()


def test_preview_and_run_are_blocked_by_advanced_validation(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    started = []

    class _FakeSignal:
        def connect(self, _callback):
            return None

    class _FakeWorker:
        def __init__(self, _parent=None):
            self.finished = _FakeSignal()
            self.workerFunction = None

        def start(self):
            started.append(True)

        def cancel(self):
            return None

        def isRunning(self):
            return False

    monkeypatch.setattr(KunScan, "Worker", _FakeWorker)
    try:
        ui.uiModeComboBox.setCurrentIndex(0)
        ui.onUiModeChanged()
        ui.urlLineEdit.setText("")

        # 必填缺失：预演也要被拦下
        assert ui.onPreviewButtonClicked() is False
        assert ui.runValidationLabel.isHidden() is False
        assert "必填" in ui.runValidationLabel.text()

        # 必填缺失：不允许开任务线程
        ui.onAddTaskButtonClicked()
        assert started == []

        # 停留为 0 但没有允许测试模式
        ui.urlLineEdit.setText("https://example.com/landing")
        ui.lowRemainLineEdit.setText("0")
        assert ui.validateAdvancedParams() is False
        assert "允许测试模式" in ui.runValidationLabel.text()
        ui.allowTestModeCheckBox.setChecked(True)
        assert ui.validateAdvancedParams() is True
        assert ui.runValidationLabel.isHidden() is True

        # 专注模式与外部浏览器互斥
        ui.gameModeCheckBox.setChecked(True)
        ui.chromeCheckBox.setChecked(True)
        assert ui.validateAdvancedParams() is False
        assert "互斥" in ui.runValidationLabel.text()
        ui.chromeCheckBox.setChecked(False)
        assert ui.validateAdvancedParams() is True

        # 校验通过后预演给出参数摘要，运行按钮才允许起线程
        assert ui.onPreviewButtonClicked() is True
        assert "预演" in ui.runValidationLabel.text()
        ui.onAddTaskButtonClicked()
        assert started == [True]
    finally:
        KunScan.ts.clear()
        widget.close()


def test_task_table_declares_six_columns(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert ui.taskTableWidget.columnCount() == 6
        headers = [
            ui.taskTableWidget.horizontalHeaderItem(i).text() for i in range(6)
        ]
        assert headers == list(TASK_TABLE_HEADERS)
    finally:
        widget.close()
