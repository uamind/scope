"""方案 A · Ops 控制台外壳：顶部状态条 + 左导航 + 7 页页面栈 + 右侧抽屉。"""

import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDockWidget, QLineEdit, QStackedWidget

from libs.KunScan import SHELL_NAV_ITEMS, Widget

ROOT = Path(__file__).resolve().parents[1]

NEV_NAV_LABELS = [label for label, _ in SHELL_NAV_ITEMS]
EXPECTED_NAV_LABELS = ["运行台", "任务", "设备池", "代理", "日志", "设置"]
assert NEV_NAV_LABELS == EXPECTED_NAV_LABELS
PAGE_OBJECT_NAMES = [
    "runPage",
    "tasksPage",
    "devicesPage",
    "proxiesPage",
    "logsPage",
    "settingsPage",
    "apiPage",
]


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _widget(monkeypatch=None):
    _app()
    widget = Widget()
    if monkeypatch is not None:
        # 外壳测试不写 setting.ini：把落盘动作替换为空实现
        monkeypatch.setattr(widget.ui, "saveIni", lambda *args, **kwargs: None)
    return widget


def test_shell_has_topbar_56px_nav_seven_pages_and_right_drawer(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert ui.topBarFrame.property("uiRole") == "topbar"
        assert ui.uiNavRail.property("uiRole") == "sidebar"
        assert ui.uiNavRail.minimumWidth() == 56
        assert ui.uiNavRail.maximumWidth() == 56

        assert ui.uiNavList.count() == 6
        assert [ui.uiNavList.item(i).text() for i in range(6)] == NEV_NAV_LABELS
        assert [
            ui.uiNavList.item(i).data(Qt.ItemDataRole.UserRole) for i in range(6)
        ] == list(range(6))

        assert isinstance(ui.uiPageStack, QStackedWidget)
        assert ui.uiPageStack.count() == 7
        assert [ui.uiPageStack.widget(i).objectName() for i in range(7)] == PAGE_OBJECT_NAMES
        for index in range(7):
            assert ui.uiPageStack.widget(index).property("uiRole") == "page"

        assert isinstance(ui.uiDetailDock, QDockWidget)
        assert ui.uiDetailDock.property("uiRole") == "drawer"
        assert ui.detailDockBody.property("uiRole") == "drawer-body"
        assert ui.uiDetailDock.isHidden() is True
    finally:
        widget.close()


def test_nav_switching_and_drawer_toggle(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        ui.uiNavList.setCurrentRow(1)
        assert ui.uiPageStack.currentIndex() == 1
        ui.uiNavList.setCurrentRow(5)
        assert ui.uiPageStack.currentIndex() == 5

        # API 与 MCP 是第 7 页，没有独占导航项，从设置页进入
        assert ui.setActivePage(6) is True
        assert ui.uiPageStack.currentIndex() == 6
        assert ui.setActivePage(99) is False
        assert ui.uiPageStack.currentIndex() == 6
        assert ui.setActivePage(0) is True

        assert ui.showDetailDock() is True
        assert ui.uiDetailDock.isHidden() is False
        assert ui.hideDetailDock() is True
        assert ui.uiDetailDock.isHidden() is True
        ui.toggleDetailDock()
        assert ui.uiDetailDock.isHidden() is False
        ui.toggleDetailDock()
        assert ui.uiDetailDock.isHidden() is True
    finally:
        widget.close()


def test_mode_switch_keeps_same_page_and_values(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert isinstance(ui.configStackedWidget, QStackedWidget)
        assert isinstance(ui.uiModeComboBox, QComboBox)
        assert ui.configStackedWidget.count() == 2
        assert ui.uiModeComboBox.itemData(0) == "advanced"
        assert ui.uiModeComboBox.itemData(1) == "simple"

        ui.uiNavList.setCurrentRow(0)
        ui.urlLineEdit.setText("https://example.com/landing")
        ui.scanLowLineEdit.setText("2")
        ui.highRemainLineEdit.setText("44")
        ui.taskCountLineEdit.setText("7")

        ui.uiModeComboBox.setCurrentIndex(1)
        ui.onUiModeChanged()
        assert ui.simpleMode is True
        assert ui.configStackedWidget.currentIndex() == 1
        # 简易 / 高级互切不跳整页
        assert ui.uiPageStack.currentIndex() == 0
        assert ui.urlLineEdit.displayText() == "https://example.com/landing"
        assert ui.taskCountLineEdit.displayText() == "7"

        ui.uiModeComboBox.setCurrentIndex(0)
        ui.onUiModeChanged()
        assert ui.simpleMode is False
        assert ui.configStackedWidget.currentIndex() == 0
        assert ui.uiPageStack.currentIndex() == 0
        assert ui.scanLowLineEdit.displayText() == "2"
        assert ui.highRemainLineEdit.displayText() == "44"
        assert ui.taskCountLineEdit.displayText() == "7"
        assert ui.urlLineEdit.displayText() == "https://example.com/landing"
    finally:
        widget.close()


def test_legacy_control_names_are_preserved(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        legacy_names = [
            "urlLineEdit",
            "proxyUrlLineEdit",
            "proxyUrl2LineEdit",
            "curlButton",
            "testButton",
            "test2Button",
            "scanLowLineEdit",
            "scanHighLineEdit",
            "lowRemainLineEdit",
            "highRemainLineEdit",
            "lowTaskTimeLineEdit",
            "highTaskTimeLineEdit",
            "taskCountLineEdit",
            "tagLineEdit",
            "scanOneQSlider",
            "androidNumQSlider",
            "scanModeComboBox",
            "autoWindowCheckBox",
            "randomCheckBox",
            "chromeCheckBox",
            "noEditWechatVerCheckBox",
            "netTypeCheckBox",
            "noProxyCheckBox",
            "enNetTypeCheckBox",
            "gameModeCheckBox",
            "proxySelectCheckBox",
            "captchaCheckBox",
            "captchaRateQSlider",
            "captchaReplyInputAbsorbCheckBox",
            "simulateClickCheckBox",
            "simulateClickRateQSlider",
            "recordAutomationCheckBox",
            "openWrtGroupBox",
            "openWrtCheckBox",
            "tableWidget",
            "simpleConfigPage",
            "simpleQuickGridFrame",
            "simpleAddTaskButton",
            "simpleNoProxyCheckBox",
            "simpleScanModeComboBox",
            "simpleTaskCountLineEdit",
        ]
        for name in legacy_names:
            assert hasattr(ui, name), f"旧控件名丢失: {name}"
        assert ui.tableWidget.columnCount() == 14
        assert isinstance(ui.urlLineEdit, QLineEdit)
    finally:
        widget.close()


def test_shell_roles_variants_and_numeric_labels(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        # 属性必须在 polish 之前就已写入：构造完成即可读到
        assert ui.topBarFrame.property("uiRole") == "topbar"
        assert ui.uiNavRail.property("uiRole") == "sidebar"
        assert ui.runScrollContent.property("uiRole") == "panel"

        for group_name in (
            "accessGroupBox",
            "runtimeGroupBox",
            "intervalGroupBox",
            "ratioGroupBox",
            "envGroupBox",
            "networkGroupBox",
            "autoReplyGroupBox",
            "limitsGroupBox",
        ):
            assert getattr(ui, group_name).property("uiRole") == "card"

        primary_buttons = [ui.topRunButton, ui.addTaskButton, ui.simpleAddTaskButton]
        for button in primary_buttons:
            assert button.property("variant") == "primary"
        for button in (ui.testButton, ui.test2Button, ui.curlButton, ui.detailCloseButton):
            assert button.property("variant") == "ghost"
        assert ui.topPreviewButton.property("variant") == "secondary"

        assert ui.apiStatusBadge.property("badge") == "ok"
        assert ui.detailStatusBadge.property("badge") == "wait"
        for label in (ui.devicePoolBadge, ui.browserHintLabel):
            assert label.property("status") in {"info", "warning", "success", "danger"}
        for label in (ui.queueBadge, ui.taskSummaryLabel, ui.detailProgressLabel):
            assert label.property("numeric") == "true"
        assert ui.runValidationLabel.property("status") == "danger"
        assert ui.taskEmptyState.property("uiRole") == "empty-state"
        assert ui.detailEventEmptyLabel.property("uiRole") == "empty-hint"
    finally:
        widget.close()


def test_gui_ui_and_gui_py_are_generated_and_in_sync():
    ui_xml = (ROOT / "ui" / "GUI.ui").read_text(encoding="utf-8")
    generated = (ROOT / "ui" / "GUI_ui.py").read_text(encoding="utf-8")
    legacy = (ROOT / "ui" / "GUI.py").read_text(encoding="utf-8")

    assert generated == legacy
    assert "QTabWidget" not in generated
    assert "self.rootLayout.addWidget(self.tableWidget)" in generated

    object_names = set(re.findall(r'<widget class="[^"]+" name="([^"]+)"', ui_xml))
    object_names |= set(re.findall(r'<layout class="[^"]+" name="([^"]+)"', ui_xml))
    object_names |= set(re.findall(r'<spacer name="([^"]+)"', ui_xml))
    assert object_names, "GUI.ui 解析失败"
    missing = sorted(name for name in object_names if name not in generated)
    assert missing == []
