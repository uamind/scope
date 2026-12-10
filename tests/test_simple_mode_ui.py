from typing import Any, cast

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHeaderView,
    QLineEdit,
    QSlider,
)

from libs.KunScan import Widget
from libs.theme_manager import AdvancedThemeManager


def _app() -> QApplication:
    return cast(QApplication, QApplication.instance() or QApplication([]))


def test_simple_mode_uses_ratio_sliders_instead_of_ratio_line_edits():
    _app()
    widget = Widget()
    ui = widget.ui
    try:
        slider_names = [
            "simpleScanRatioSlider",
            "simpleDwellRatioSlider",
            "simpleDeviceRatioSlider",
            "simpleProxyRatioSlider",
            "simpleTaskIntervalRatioSlider",
        ]
        for name in slider_names:
            slider = getattr(ui, name)
            assert isinstance(slider, QSlider)
            assert slider.orientation() == Qt.Orientation.Horizontal
            assert slider.minimum() == 0
            assert slider.maximum() == 100
            assert slider.minimumWidth() >= 260

        assert not hasattr(ui, "simpleScanOnceRatioLineEdit")
        assert not hasattr(ui, "simpleScanMultiRatioLineEdit")
        assert not hasattr(ui, "simpleDwellShortRatioLineEdit")
        assert not hasattr(ui, "simpleDwellLongRatioLineEdit")
        assert not hasattr(ui, "simpleAndroidRatioLineEdit")
        assert not hasattr(ui, "simpleIphoneRatioLineEdit")
        assert not hasattr(ui, "simpleTrafficProxyRatioLineEdit")
        assert not hasattr(ui, "simpleNormalProxyRatioLineEdit")
        assert not hasattr(ui, "simpleTotalDurationLineEdit")
        compact_inputs = [
            ui.simpleScanMultiMaxLineEdit,
            ui.simpleDwellLongMaxLineEdit,
            ui.simpleMinIntervalMinLineEdit,
            ui.simpleMinIntervalMaxLineEdit,
            ui.simpleMaxIntervalMinLineEdit,
            ui.simpleMaxIntervalMaxLineEdit,
        ]
        for line_edit in compact_inputs:
            assert isinstance(line_edit, QLineEdit)
            assert 0 < line_edit.maximumWidth() <= 56
    finally:
        widget.close()


def test_simple_mode_has_polished_visual_structure_and_stylesheet():
    _app()
    widget = Widget()
    ui = widget.ui
    try:
        assert ui.simpleConfigPage.property("uiRole") == "simple-page"
        assert not hasattr(ui, "simpleHeroFrame")
        assert not hasattr(ui, "simpleEyebrowLabel")
        assert not hasattr(ui, "simpleTitleLabel")
        assert not hasattr(ui, "simpleSubtitleLabel")
        assert not hasattr(ui, "simpleHeroBadgeLabel")
        assert ui.simpleQuickGridFrame.property("uiRole") == "simple-quick-grid"
        assert ui.simpleAccessGroupBox.property("uiRole") == "simple-card"
        assert ui.simpleRatioGroupBox.property("uiRole") == "simple-card"
        assert ui.simpleRunGroupBox.property("uiRole") == "simple-card"
        assert isinstance(ui.simpleQuickGridFrame, QFrame)
        assert "simple-hero" not in ui.simpleConfigPage.styleSheet()
        assert "QSlider::handle:horizontal" in ui.simpleConfigPage.styleSheet()
        assert ui.simplePageLayout.spacing() <= 10
    finally:
        widget.close()


def test_simple_mode_no_proxy_checkbox_syncs_to_advanced_no_proxy():
    _app()
    widget = Widget()
    ui = widget.ui
    try:
        assert isinstance(ui.simpleNoProxyCheckBox, QCheckBox)
        assert ui.simpleNoProxyCheckBox.text() == "不使用代理"

        ui.simpleNoProxyCheckBox.setChecked(True)
        ui.onSimpleNoProxyChanged()
        assert ui.noProxy is True
        assert ui.noProxyCheckBox.isChecked() is True

        ui.simpleNoProxyCheckBox.setChecked(False)
        ui.onSimpleNoProxyChanged()
        assert ui.noProxy is False
        assert ui.noProxyCheckBox.isChecked() is False
    finally:
        widget.close()


def test_simple_mode_apply_maps_no_proxy_into_advanced_fields():
    _app()
    widget = Widget()
    ui = widget.ui
    try:
        ui.simpleNoProxyCheckBox.setChecked(True)
        assert ui.applySimpleModeToAdvancedFields(save=False) is True
        assert ui.noProxy is True
        assert ui.noProxyCheckBox.isChecked() is True
    finally:
        widget.close()


def test_task_table_columns_use_adaptive_resize_modes():
    _app()
    widget = Widget()
    ui = widget.ui
    try:
        header = ui.tableWidget.horizontalHeader()
        assert header.stretchLastSection() is True
        assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.ResizeToContents
        assert header.sectionResizeMode(2) == QHeaderView.ResizeMode.ResizeToContents
        assert header.sectionResizeMode(12) == QHeaderView.ResizeMode.ResizeToContents
        assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch
        assert header.sectionResizeMode(13) == QHeaderView.ResizeMode.Stretch
        assert ui.tableWidget.wordWrap() is False
    finally:
        widget.close()


def test_simple_mode_switches_to_full_light_palette_when_app_theme_is_light():
    app = _app()
    widget = Widget()
    manager = AdvancedThemeManager(app, ".", interval_ms=60_000)
    manager.current_theme = "light"
    setattr(app, "_kunkun_theme_manager", manager)
    try:
        cast(Any, widget.ui).refreshSimpleModeThemeStyle()
        stylesheet = cast(Any, widget.ui).simpleConfigPage.styleSheet()

        assert "stop:0 #f8fafc" in stylesheet
        assert "background: #ffffff;" in stylesheet
        assert "color: #0f172a;" in stylesheet
        assert "#0b0f19" not in stylesheet
        assert "rgba(8, 10, 16" not in stylesheet
    finally:
        widget.close()
        manager.timer.stop()
        delattr(app, "_kunkun_theme_manager")
