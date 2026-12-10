"""高级态参数校验：必填 / 互斥 / 停留为 0 需允许测试模式，命中时可见提示并阻止运行。"""

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from libs.KunScan import Widget, apply_ui_properties

ROOT = Path(__file__).resolve().parents[1]
TOKENS = json.loads((ROOT / "design" / "tokens.json").read_text(encoding="utf-8"))


def _app():
    return QApplication.instance() or QApplication([])


def _widget(monkeypatch):
    _app()
    widget = Widget()
    monkeypatch.setattr(widget.ui, "saveIni", lambda *args, **kwargs: None)
    return widget


def _issues(ui):
    return ui.collectAdvancedValidationIssues()


def _reset(ui):
    ui.urlLineEdit.setText("https://example.com/landing")
    ui.lowRemainLineEdit.setText("8")
    ui.highRemainLineEdit.setText("12")
    ui.gameModeCheckBox.setChecked(False)
    ui.chromeCheckBox.setChecked(False)
    ui.allowTestModeCheckBox.setChecked(False)


def test_required_url_rule(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _reset(ui)
        assert _issues(ui) == []
        ui.urlLineEdit.setText("")
        issues = _issues(ui)
        assert len(issues) == 1
        assert "必填" in issues[0]
    finally:
        widget.close()


def test_focus_mode_conflicts_with_external_browser(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _reset(ui)
        ui.gameModeCheckBox.setChecked(True)
        assert _issues(ui) == []
        ui.chromeCheckBox.setChecked(True)
        issues = _issues(ui)
        assert len(issues) == 1
        assert "互斥" in issues[0]
    finally:
        widget.close()


def test_zero_dwell_requires_allow_test_mode(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _reset(ui)
        ui.lowRemainLineEdit.setText("0")
        issues = _issues(ui)
        assert len(issues) == 1
        assert "允许测试模式" in issues[0]

        ui.allowTestModeCheckBox.setChecked(True)
        ui.allowTestModeChange()
        assert ui.allowTestMode is True
        assert _issues(ui) == []
    finally:
        widget.close()


def test_validation_banner_blocks_run_until_fixed(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        assert ui.runValidationLabel.isHidden() is True
        _reset(ui)
        ui.urlLineEdit.setText("")

        assert ui.validateAdvancedParams() is False
        assert ui.runValidationLabel.isHidden() is False
        assert ui.runValidationLabel.property("status") == "danger"
        assert "无法运行" in ui.runValidationLabel.text()

        ui.urlLineEdit.setText("https://example.com/landing")
        assert ui.validateAdvancedParams() is True
        assert ui.runValidationLabel.isHidden() is True
        assert ui.runValidationLabel.text() == ""
    finally:
        widget.close()


def test_validation_summary_lists_every_hit(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        _reset(ui)
        ui.urlLineEdit.setText("")
        ui.lowRemainLineEdit.setText("0")
        ui.gameModeCheckBox.setChecked(True)
        ui.chromeCheckBox.setChecked(True)
        issues = _issues(ui)
        assert len(issues) == 3
        assert ui.validateAdvancedParams() is False
        text = ui.runValidationLabel.text()
        assert text.startswith("无法运行")
        for keyword in ("必填", "互斥", "允许测试模式"):
            assert keyword in text
    finally:
        widget.close()


def test_role_properties_land_before_first_polish(monkeypatch):
    """属性在 polish 之前写入：直接套用令牌 QSS 后主按钮就是主色填充。"""
    app = _app()
    widget = _widget(monkeypatch)
    ui = widget.ui
    previous_stylesheet = app.styleSheet()
    try:
        # 构造完成、尚未 show / processEvents 时属性已就位
        assert ui.addTaskButton.property("variant") == "primary"
        assert ui.topBarFrame.property("uiRole") == "topbar"
        assert ui.uiNavRail.property("uiRole") == "sidebar"

        app.setStyleSheet((ROOT / "js" / "style_dark.qss").read_text(encoding="utf-8"))
        widget.resize(1280, 820)
        widget.show()
        app.processEvents()

        button = ui.addTaskButton
        pixmap = button.grab()
        assert pixmap.width() > 10 and pixmap.height() > 10
        image = pixmap.toImage()
        sample = image.pixelColor(max(3, pixmap.width() // 8), pixmap.height() // 2)
        accent = TOKENS["themes"]["dark"]["accent"]["base"]
        expected = tuple(int(accent[i : i + 2], 16) for i in (1, 3, 5))
        assert abs(sample.red() - expected[0]) <= 20, (sample.name(), accent)
        assert abs(sample.green() - expected[1]) <= 20, (sample.name(), accent)
        assert abs(sample.blue() - expected[2]) <= 20, (sample.name(), accent)
    finally:
        app.setStyleSheet(previous_stylesheet)
        widget.close()


def test_apply_ui_properties_repolishes_widget(monkeypatch):
    widget = _widget(monkeypatch)
    ui = widget.ui
    try:
        applied = apply_ui_properties(ui.taskSummaryLabel, status="muted", numeric="true")
        assert applied == ("status", "numeric")
        assert ui.taskSummaryLabel.property("status") == "muted"
        assert ui.taskSummaryLabel.property("numeric") == "true"
        assert apply_ui_properties(ui.taskSummaryLabel, status=None) == ()
    finally:
        widget.close()
