"""KunKun 设计令牌生成器：design/tokens.json → 桌面 QSS + Web CSS 变量。

用法：
    uv run python scripts/build_theme.py                  # 重新生成全部生成物
    uv run python scripts/build_theme.py --check          # 只校验：逐字节一致才返回 0
    uv run python scripts/build_theme.py --root <目录>    # 指定项目根目录（测试用）

设计约束：
- 令牌唯一来源是 design/tokens.json，生成物禁止手改；手改会被 --check 拦下；
- QSS 不支持变量，因此每个 QSS 顶部先输出「变量区」注释块（令牌 → 具体值），
  规则体内直接内联具体值；Web 端输出真正的 CSS 变量（含语义别名的 var() 引用）；
- 输出固定 UTF-8 + LF、不含时间戳与机器绝对路径，保证 --check 可逐字节复现。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from string import Template
from typing import Any

# 脚本位于 scripts/，项目根目录默认取上一层。
PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: 令牌文件（相对项目根目录）。
TOKENS_RELATIVE = Path("design/tokens.json")

#: 生成物清单：主题 QSS 与 Web CSS 变量。
QSS_TARGETS: dict[str, Path] = {
    "dark": Path("js/style_dark.qss"),
    "light": Path("js/style_light.qss"),
}
CSS_TARGET = Path("ui_web/tokens.css")

#: 主题中文名（用于生成物注释与校验信息）。
THEME_LABELS = {"dark": "深色", "light": "浅色"}

#: 与主题无关的共享令牌组（字号 / 间距 / 圆角 / 尺寸）。
SHARED_GROUPS = ("font", "space", "radius", "size")

#: 主题色令牌组（深浅两套键集必须完全一致）。
THEME_COLOR_GROUPS = (
    "bg",
    "border",
    "text",
    "accent",
    "status",
    "status_soft",
    "status_strong",
    "table",
    "scrollbar",
    "semantic",
)

#: 需要补 px 单位的令牌组；font 组内只对字号与行高补 px，字重保持无单位数值。
PX_GROUPS = ("space.", "radius.", "size.")
PX_FONT_LEAVES = ("caption", "body", "title", "display")

#: CSS 分组注释。
CSS_GROUP_LABELS = {
    "font": "字体",
    "space": "间距",
    "radius": "圆角",
    "size": "控件尺寸",
    "bg": "背景",
    "border": "描边",
    "text": "文本",
    "accent": "主色",
    "status": "状态色",
    "status_soft": "状态底色（徽章 / 行内提示）",
    "table": "表格",
    "scrollbar": "滚动条",
    "semantic": "语义别名（var() 引用，切换主题自动跟随）",
}

#: 选择器约定：桌面 QSS 与 Web 组件共用同一套属性名（写在生成物头部注释里）。
SELECTOR_CONVENTIONS = (
    (
        "uiRole",
        "page | sidebar | topbar | panel | drawer | drawer-body | card | group | divider | "
        + "stat | caption | title | display | stat-value | empty-state | empty-title | empty-hint",
    ),
    ("variant", "primary | secondary | ghost | danger（QPushButton；不写＝次级按钮）"),
    ("badge", "run | ok | err | fail | wait（QLabel 状态徽章；err 与 fail 同色）"),
    ("status", "success | warning | danger | info（QLabel / QProgressBar 状态着色）"),
    ("numeric", "true（等宽数字；QSS 无 tabular-nums，改用等宽字体族）"),
    ("muted", "true（次级文本）"),
    ("error", "true（输入校验失败描边）"),
)


# ---------------------------------------------------------------------------
# QSS 规则模板：只用 Qt Style Sheet 支持的属性，颜色/尺寸全部来自 $占位符
# ---------------------------------------------------------------------------
QSS_RULES_TEMPLATE = r"""
/* ── 基础容器 ──────────────────────────────────────────────────────────── */
QWidget {
    background-color: $semantic_app_bg;
    color: $semantic_text_default;
    font-family: $font_family_sans;
    font-size: $font_body;
    selection-background-color: $semantic_primary_soft;
    selection-color: $semantic_text_default;
}

QMainWindow, QDialog, QWidget[uiRole="page"] {
    background-color: $semantic_app_bg;
}

QWidget[uiRole="sidebar"] {
    background-color: $semantic_panel_bg;
    border-right: 1px solid $semantic_divider;
}

QWidget[uiRole="topbar"] {
    background-color: $semantic_panel_bg;
    border-bottom: 1px solid $semantic_divider;
    min-height: $size_topbar;
}

QWidget[uiRole="panel"], QFrame[uiRole="panel"] {
    background-color: $semantic_panel_bg;
    border: 1px solid $semantic_divider;
    border-radius: $radius_md;
}

QWidget[uiRole="drawer"], QFrame[uiRole="drawer"] {
    background-color: $semantic_panel_bg;
    border-left: 1px solid $semantic_divider;
}

QFrame[uiRole="card"], QFrame[uiRole="group"] {
    background-color: $semantic_panel_bg;
    border: 1px solid $semantic_divider;
    border-radius: $radius_md;
}

QFrame[uiRole="divider"] {
    background-color: $semantic_divider;
    border: 0;
    max-height: 1px;
}

QWidget[uiRole="stat"] {
    background-color: $semantic_panel_bg_elevated;
    border: 1px solid $semantic_divider;
    border-radius: $radius_sm;
}

QScrollArea {
    background-color: transparent;
    border: 0;
}

/* ── 文本 ──────────────────────────────────────────────────────────────── */
QLabel {
    background-color: transparent;
    color: $semantic_text_default;
}

QLabel[muted="true"] {
    color: $semantic_text_weak;
}

QLabel[uiRole="caption"] {
    color: $semantic_text_weak;
    font-size: $font_caption;
}

QLabel[uiRole="title"] {
    color: $semantic_text_default;
    font-size: $font_title;
    font-weight: $font_weight_semibold;
}

QLabel[uiRole="display"] {
    color: $semantic_text_default;
    font-size: $font_display;
    font-weight: $font_weight_semibold;
}

QLabel[uiRole="stat-value"] {
    color: $semantic_text_default;
    font-family: $font_family_mono;
    font-size: $font_title;
}

QLabel[numeric="true"] {
    font-family: $font_family_mono;
}

QLabel[status="muted"] {
    color: $semantic_text_weak;
}

QLabel[status="success"] {
    color: $semantic_ok;
}

QLabel[status="warning"] {
    color: $semantic_warn;
}

QLabel[status="danger"] {
    color: $semantic_fail;
}

QLabel[status="info"] {
    color: $semantic_info;
}

/* ── 按钮 ──────────────────────────────────────────────────────────────── */
QPushButton {
    background-color: $bg_elevated;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider_strong;
    border-radius: $radius_sm;
    padding: 5px 12px;
    min-height: $size_control_sm;
    font-weight: $font_weight_medium;
}

QPushButton:hover {
    background-color: $semantic_row_hover;
    border-color: $semantic_focus_ring;
}

QPushButton:pressed {
    background-color: $bg_active;
}

QPushButton:focus {
    /* T9 S5：1px 边框在深色下不够醒目，焦点态用 2px 内描边（不改变控件几何） */
    border: 2px solid $semantic_focus_ring;
}

QPushButton:disabled {
    background-color: $bg_base;
    color: $semantic_text_faint;
    border-color: $semantic_divider;
}

QPushButton:default {
    border-color: $semantic_focus_ring;
}

QPushButton[variant="secondary"] {
    background-color: $bg_elevated;
    color: $semantic_text_default;
    border-color: $semantic_divider_strong;
}

QPushButton[variant="secondary"]:hover {
    background-color: $semantic_row_hover;
    border-color: $semantic_focus_ring;
}

QPushButton[variant="secondary"]:pressed {
    background-color: $bg_active;
}

QPushButton[variant="secondary"]:disabled {
    background-color: $bg_base;
    color: $semantic_text_faint;
    border-color: $semantic_divider;
}

QPushButton[variant="primary"] {
    background-color: $semantic_primary;
    color: $semantic_on_primary;
    border-color: $semantic_primary;
    font-weight: $font_weight_semibold;
}

QPushButton[variant="primary"]:hover {
    background-color: $semantic_primary_hover;
    border-color: $semantic_primary_hover;
}

QPushButton[variant="primary"]:pressed {
    background-color: $semantic_primary_pressed;
    border-color: $semantic_primary_pressed;
}

QPushButton[variant="primary"]:disabled {
    background-color: $bg_active;
    color: $semantic_text_faint;
    border-color: $semantic_divider;
}

QPushButton[variant="ghost"] {
    background-color: transparent;
    border-color: transparent;
    color: $semantic_text_weak;
}

QPushButton[variant="ghost"]:hover {
    background-color: $semantic_row_hover;
    color: $semantic_text_default;
}

QPushButton[variant="ghost"]:pressed {
    background-color: $bg_active;
}

QPushButton[variant="danger"] {
    background-color: $semantic_fail;
    color: $text_inverse;
    border-color: $semantic_fail;
}

QPushButton[variant="danger"]:hover {
    background-color: $semantic_fail;
    border-color: $semantic_fail;
}

QToolButton {
    background-color: transparent;
    color: $semantic_text_weak;
    border: 1px solid transparent;
    border-radius: $radius_sm;
    padding: $space_1;
    min-width: $size_icon;
    min-height: $size_icon;
}

QToolButton:hover {
    background-color: $semantic_row_hover;
    color: $semantic_text_default;
}

QToolButton:checked {
    background-color: $semantic_primary_soft;
    color: $semantic_primary;
    border-color: $semantic_primary;
}

QToolButton:disabled {
    color: $semantic_text_faint;
}

/* ── 输入 ──────────────────────────────────────────────────────────────── */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: $semantic_input_bg;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider_strong;
    border-radius: $radius_sm;
    padding: 4px 8px;
    min-height: $size_control_sm;
    selection-background-color: $semantic_primary;
    selection-color: $semantic_on_primary;
}

QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    /* T9 S5：焦点态 2px 内描边 */
    border: 2px solid $semantic_focus_ring;
}

QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled,
QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {
    background-color: $bg_base;
    color: $semantic_text_faint;
    border-color: $semantic_divider;
}

QLineEdit:read-only, QPlainTextEdit:read-only, QTextEdit:read-only {
    background-color: $bg_base;
    color: $semantic_text_weak;
}

QLineEdit[error="true"], QPlainTextEdit[error="true"],
QSpinBox[error="true"], QDoubleSpinBox[error="true"], QComboBox[error="true"] {
    border-color: $semantic_fail;
}

QComboBox::drop-down {
    border: 0;
    width: $size_icon;
}

QComboBox QAbstractItemView {
    background-color: $bg_elevated;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider_strong;
    border-radius: $radius_sm;
    selection-background-color: $semantic_primary_soft;
    selection-color: $semantic_text_default;
    outline: 0;
}

/* ── 勾选 ──────────────────────────────────────────────────────────────── */
QCheckBox, QRadioButton {
    background-color: transparent;
    color: $semantic_text_default;
    spacing: $space_2;
}

QCheckBox::indicator, QRadioButton::indicator {
    width: 15px;
    height: 15px;
    border: 1px solid $semantic_divider_strong;
    background-color: $semantic_input_bg;
}

QCheckBox::indicator {
    border-radius: 4px;
}

QRadioButton::indicator {
    border-radius: 8px;
}

QCheckBox::indicator:hover, QRadioButton::indicator:hover {
    border-color: $semantic_focus_ring;
}

QCheckBox::indicator:checked, QRadioButton::indicator:checked {
    background-color: $semantic_primary;
    border-color: $semantic_primary;
}

QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {
    background-color: $bg_base;
    border-color: $semantic_divider;
}

QCheckBox:disabled, QRadioButton:disabled {
    color: $semantic_text_faint;
}

/* ── 滑杆 ──────────────────────────────────────────────────────────────── */
QSlider {
    background-color: transparent;
}

QSlider::groove:horizontal {
    height: $space_1;
    background-color: $bg_active;
    border-radius: 2px;
}

QSlider::add-page:horizontal {
    background-color: $bg_active;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background-color: $semantic_primary;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    background-color: $accent_on;
    border: 2px solid $semantic_primary;
    width: 12px;
    margin: -6px 0;
    border-radius: 7px;
}

QSlider::handle:horizontal:hover {
    border-color: $semantic_primary_hover;
}

QSlider::handle:horizontal:disabled {
    background-color: $semantic_text_faint;
    border-color: $semantic_divider;
}

QSlider::groove:vertical {
    width: $space_1;
    background-color: $bg_active;
    border-radius: 2px;
}

QSlider::add-page:vertical {
    background-color: $semantic_primary;
    border-radius: 2px;
}

QSlider::sub-page:vertical {
    background-color: $bg_active;
    border-radius: 2px;
}

QSlider::handle:vertical {
    background-color: $accent_on;
    border: 2px solid $semantic_primary;
    height: 12px;
    margin: 0 -6px;
    border-radius: 7px;
}

/* ── 进度 ──────────────────────────────────────────────────────────────── */
QProgressBar {
    background-color: $bg_active;
    border: 0;
    border-radius: 2px;
    min-height: 6px;
    max-height: 6px;
}

QProgressBar::chunk {
    background-color: $semantic_primary;
    border-radius: 2px;
}

QProgressBar[status="success"]::chunk {
    background-color: $status_success;
}

QProgressBar[status="warning"]::chunk {
    background-color: $semantic_warn;
}

QProgressBar[status="danger"]::chunk {
    background-color: $status_danger;
}

/* ── 表格 ──────────────────────────────────────────────────────────────── */
QTableWidget, QTableView {
    background-color: $table_row;
    alternate-background-color: $table_row_alt;
    color: $semantic_text_default;
    gridline-color: $table_grid;
    border: 1px solid $semantic_divider;
    border-radius: $radius_sm;
    selection-background-color: $table_row_selected;
    selection-color: $semantic_text_default;
}

QTableWidget::item, QTableView::item {
    padding: 5px 8px;
    border: 0;
}

QTableWidget::item:hover, QTableView::item:hover {
    background-color: $table_row_hover;
}

QTableWidget::item:selected, QTableView::item:selected {
    background-color: $table_row_selected;
    color: $semantic_text_default;
}

QHeaderView {
    background-color: $table_header;
    border: 0;
}

QHeaderView::section {
    background-color: $table_header;
    color: $semantic_text_weak;
    border: 0;
    border-right: 1px solid $table_grid;
    border-bottom: 1px solid $table_grid;
    padding: 6px 8px;
    font-size: $font_caption;
    font-weight: $font_weight_semibold;
}

QHeaderView::section:hover {
    color: $semantic_text_default;
}

QTableCornerButton::section {
    background-color: $table_header;
    border: 0;
}

/* ── 页签 ──────────────────────────────────────────────────────────────── */
QTabWidget::pane {
    background-color: $semantic_panel_bg;
    border: 1px solid $semantic_divider;
    border-radius: $radius_md;
    top: -1px;
}

QTabBar::tab {
    background-color: transparent;
    color: $semantic_text_weak;
    border: 0;
    border-bottom: 2px solid transparent;
    padding: 7px 14px;
    margin-right: $space_1;
}

QTabBar::tab:hover {
    color: $semantic_text_default;
}

QTabBar::tab:selected {
    color: $semantic_primary;
    border-bottom: 2px solid $semantic_primary;
    font-weight: $font_weight_semibold;
}

QTabBar::tab:disabled {
    color: $semantic_text_faint;
}

/* ── 列表 / 树 ─────────────────────────────────────────────────────────── */
QListView, QListWidget, QTreeView, QTreeWidget {
    background-color: $semantic_panel_bg;
    alternate-background-color: $semantic_panel_bg_elevated;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider;
    border-radius: $radius_sm;
    outline: 0;
}

QListView::item, QListWidget::item, QTreeView::item, QTreeWidget::item {
    padding: 5px 8px;
    border-radius: 4px;
}

QListView::item:hover, QListWidget::item:hover,
QTreeView::item:hover, QTreeWidget::item:hover {
    background-color: $semantic_row_hover;
}

QListView::item:selected, QListWidget::item:selected,
QTreeView::item:selected, QTreeWidget::item:selected {
    background-color: $semantic_primary_soft;
    color: $semantic_text_default;
}

/* ── 分组框 ────────────────────────────────────────────────────────────── */
QGroupBox {
    background-color: $semantic_panel_bg;
    border: 1px solid $semantic_divider;
    border-radius: $radius_md;
    margin-top: $space_3;
    padding: $space_3;
    color: $semantic_text_default;
    font-weight: $font_weight_semibold;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: $space_2;
    padding: 0 $space_1;
    color: $semantic_text_weak;
    background-color: $semantic_app_bg;
}

/* ── 抽屉（QDockWidget：任务详情 / 事件流）────────────────────────────── */
QDockWidget {
    background-color: $semantic_panel_bg;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider;
}

QDockWidget::title {
    background-color: $bg_elevated;
    color: $semantic_text_weak;
    border-bottom: 1px solid $semantic_divider;
    padding: 6px 10px;
    text-align: left;
    font-weight: $font_weight_semibold;
}

QDockWidget::close-button, QDockWidget::float-button {
    background-color: transparent;
    border: 0;
    padding: 2px;
}

QDockWidget::close-button:hover, QDockWidget::float-button:hover {
    background-color: $semantic_primary_soft;
}

QWidget[uiRole="drawer-body"] {
    background-color: $semantic_panel_bg;
}

/* ── 空状态（只保留属性选择器，T9 S9：避免死选择器）────────────────────── */
QLabel[uiRole="empty-state"] {
    color: $semantic_text_weak;
    background-color: transparent;
    border: 1px dashed $semantic_divider_strong;
    border-radius: $radius_md;
    padding: $space_5;
    font-size: $font_body;
}

QLabel[uiRole="empty-title"] {
    color: $semantic_text_default;
    font-size: $font_title;
    font-weight: $font_weight_semibold;
}

QLabel[uiRole="empty-hint"] {
    color: $semantic_text_weak;
    font-size: $font_body;
}

/* ── 状态徽章（QLabel[badge=...]）────────────────────────────────────── */
QLabel[badge="run"] {
    background-color: $semantic_badge_run_bg;
    color: $semantic_info;
    border-radius: $radius_sm;
    padding: 1px 6px;
    font-size: $font_caption;
    font-weight: $font_weight_medium;
}

QLabel[badge="ok"] {
    background-color: $semantic_badge_ok_bg;
    color: $semantic_ok;
    border-radius: $radius_sm;
    padding: 1px 6px;
    font-size: $font_caption;
    font-weight: $font_weight_medium;
}

QLabel[badge="fail"] {
    background-color: $semantic_badge_fail_bg;
    color: $semantic_fail;
    border-radius: $radius_sm;
    padding: 1px 6px;
    font-size: $font_caption;
    font-weight: $font_weight_medium;
}

QLabel[badge="err"] {
    background-color: $semantic_badge_fail_bg;
    color: $semantic_fail;
    border-radius: $radius_sm;
    padding: 1px 6px;
    font-size: $font_caption;
    font-weight: $font_weight_medium;
}

QLabel[badge="wait"] {
    background-color: $semantic_badge_wait_bg;
    color: $semantic_text_weak;
    border-radius: $radius_sm;
    padding: 1px 6px;
    font-size: $font_caption;
    font-weight: $font_weight_medium;
}

/* ── 菜单 / 提示 / 状态栏 ─────────────────────────────────────────────── */
QMenu {
    background-color: $bg_elevated;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider_strong;
    border-radius: $radius_sm;
    padding: $space_1;
}

QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: $semantic_primary_soft;
    color: $semantic_text_default;
}

QMenu::item:disabled {
    color: $semantic_text_faint;
}

QMenu::separator {
    height: 1px;
    background-color: $semantic_divider;
    margin: 4px 6px;
}

QToolTip {
    background-color: $bg_elevated;
    color: $semantic_text_default;
    border: 1px solid $semantic_divider_strong;
    padding: 4px 6px;
}

QStatusBar {
    background-color: $semantic_panel_bg;
    color: $semantic_text_weak;
    border-top: 1px solid $semantic_divider;
}

QStatusBar::item {
    border: 0;
}

QMessageBox {
    background-color: $semantic_panel_bg;
}

/* ── 滚动条 ────────────────────────────────────────────────────────────── */
QAbstractScrollArea::corner {
    background-color: transparent;
    border: 0;
}

QScrollBar:vertical {
    background-color: transparent;
    width: $size_scrollbar;
    margin: 0;
}

QScrollBar::handle:vertical {
    background-color: $scrollbar_thumb;
    min-height: 24px;
    border-radius: 5px;
}

QScrollBar::handle:vertical:hover {
    background-color: $scrollbar_thumb_hover;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background-color: transparent;
    border: 0;
    height: 0;
}

QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background-color: transparent;
}

QScrollBar:horizontal {
    background-color: transparent;
    height: $size_scrollbar;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background-color: $scrollbar_thumb;
    min-width: 24px;
    border-radius: 5px;
}

QScrollBar::handle:horizontal:hover {
    background-color: $scrollbar_thumb_hover;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    background-color: transparent;
    border: 0;
    width: 0;
}

QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background-color: transparent;
}

/* ── 分隔条 ────────────────────────────────────────────────────────────── */
QSplitter::handle {
    background-color: $semantic_divider;
}

QSplitter::handle:horizontal {
    width: 1px;
}

QSplitter::handle:vertical {
    height: 1px;
}

QSplitter::handle:hover {
    background-color: $semantic_focus_ring;
}
"""

class ThemeTokenError(RuntimeError):
    """令牌结构不合法（缺组、别名悬空、数值类型错误等）时抛出。"""


# ---------------------------------------------------------------------------
# 令牌读取与展平
# ---------------------------------------------------------------------------
def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON 重复键会让后者静默覆盖前者，这里直接报错。"""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ThemeTokenError(f"design/tokens.json 存在重复键：{key}")
        result[key] = value
    return result


def load_tokens(root: str | Path = PROJECT_ROOT) -> dict[str, Any]:
    """读取并解析令牌文件。"""
    tokens_path = Path(root) / TOKENS_RELATIVE
    if not tokens_path.exists():
        raise ThemeTokenError(f"未找到令牌文件：{tokens_path}")
    try:
        raw = tokens_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:  # pragma: no cover - 文件损坏时的兜底
        raise ThemeTokenError(f"令牌文件不是 UTF-8：{tokens_path}") from exc
    try:
        tokens = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ThemeTokenError(f"令牌文件不是合法 JSON：{tokens_path}（{exc}）") from exc
    if not isinstance(tokens, dict):
        raise ThemeTokenError("design/tokens.json 顶层必须是对象")
    return tokens


def _flatten(mapping: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """把嵌套令牌展平成 bg.base 形式的路径，保持 JSON 中的书写顺序。"""
    for key, value in mapping.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            yield from _flatten(value, f"{path}.")
        else:
            yield path, value


def shared_token_values(tokens: dict[str, Any]) -> dict[str, Any]:
    """取与主题无关的共享令牌（字号 / 间距 / 圆角 / 尺寸）。"""
    values: dict[str, Any] = {}
    for group in SHARED_GROUPS:
        group_tokens = tokens.get(group)
        if not isinstance(group_tokens, dict):
            raise ThemeTokenError(f"design/tokens.json 缺少令牌组：{group}")
        values.update(dict(_flatten(group_tokens, f"{group}.")))
    return values


def theme_token_values(tokens: dict[str, Any], theme: str) -> dict[str, Any]:
    """取指定主题的颜色令牌（含语义别名原始值）。"""
    themes = tokens.get("themes")
    if not isinstance(themes, dict):
        raise ThemeTokenError("design/tokens.json 缺少 themes 组")
    if theme not in themes:
        raise ThemeTokenError(f"design/tokens.json 缺少主题：{theme}")
    theme_tokens = themes[theme]
    if not isinstance(theme_tokens, dict):
        raise ThemeTokenError(f"主题 {theme} 必须是对象")
    return dict(_flatten(theme_tokens))


def _resolve_alias(
    path: str,
    values: dict[str, Any],
    theme: str,
    stack: tuple[str, ...] = (),
) -> Any:
    """解析 @token.path 形式的语义别名，并检测悬空引用与循环。"""
    value = values[path]
    if not (isinstance(value, str) and value.startswith("@")):
        return value
    target = value[1:]
    if target not in values:
        raise ThemeTokenError(f"主题 {theme} 的令牌 {path} 指向不存在的令牌：{target}")
    if target in stack or target == path:
        chain = " -> ".join((*stack, path, target))
        raise ThemeTokenError(f"主题 {theme} 出现令牌别名循环：{chain}")
    return _resolve_alias(target, values, theme, (*stack, path))


def _needs_px(path: str) -> bool:
    """判断该令牌是否需要补 px 单位。"""
    if path.startswith(PX_GROUPS):
        return True
    if path.startswith("font.line_height."):
        return True
    return path.startswith("font.") and path.split(".", 1)[1] in PX_FONT_LEAVES


def _format_value(path: str, value: Any) -> str:
    """令牌值 → 生成物里的字面量（颜色原样，尺寸补 px，字重保持数字）。"""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise ThemeTokenError(f"令牌 {path} 不支持布尔值")
    if isinstance(value, (int, float)):
        if _needs_px(path):
            number = int(value) if float(value).is_integer() else value
            return f"{number}px"
        if float(value).is_integer():
            return str(int(value))
        return str(value)
    raise ThemeTokenError(f"令牌 {path} 的类型不受支持：{type(value).__name__}")


def resolved_variables(tokens: dict[str, Any], theme: str) -> dict[str, str]:
    """合并共享令牌与主题令牌，解析别名并格式化为生成物可用的字面量。"""
    values: dict[str, Any] = {}
    values.update(shared_token_values(tokens))
    values.update(theme_token_values(tokens, theme))
    resolved: dict[str, str] = {}
    for path, value in values.items():
        is_alias = isinstance(value, str) and value.startswith("@")
        final_value = _resolve_alias(path, values, theme) if is_alias else value
        resolved[path] = _format_value(path, final_value)
    return resolved


def _qss_key(path: str) -> str:
    """令牌路径 → QSS 模板占位符名（bg.base → bg_base）。"""
    return path.replace(".", "_").replace("-", "_")


def _template_variables(tokens: dict[str, Any], theme: str) -> dict[str, str]:
    """构造 QSS 模板变量，并检查占位符名冲突。"""
    variables: dict[str, str] = {}
    for path, value in resolved_variables(tokens, theme).items():
        key = _qss_key(path)
        if key in variables:
            raise ThemeTokenError(f"令牌占位符冲突：{path} -> {key}")
        variables[key] = value
    return variables


def _css_var_name(path: str) -> str:
    """令牌路径 → CSS 变量名（status_soft.success → --status-soft-success）。"""
    return "--" + path.replace(".", "-").replace("_", "-")


def _css_alias_name(path: str) -> str:
    """语义别名路径 → 语义 CSS 变量名（semantic.app_bg → --app-bg）。"""
    return "--" + path.split(".", 1)[1].replace(".", "-").replace("_", "-")


def _semantic_target(path: str, value: Any) -> str:
    """取语义别名的目标令牌路径。"""
    if not (isinstance(value, str) and value.startswith("@")):
        raise ThemeTokenError(f"semantic.{path.split('.', 1)[1]} 必须是 @令牌 形式的别名")
    return value[1:]


# ---------------------------------------------------------------------------
# QSS 生成
# ---------------------------------------------------------------------------
def _meta(tokens: dict[str, Any]) -> dict[str, Any]:
    """取 tokens.json 的 meta 段（缺失时返回空字典，保证生成物不退化为报错）。"""
    meta = tokens.get("meta")
    return meta if isinstance(meta, dict) else {}


def _aligned_rows(rows: list[tuple[str, str, str]]) -> list[str]:
    """把 (名称, 值, 备注) 对齐成注释行，保证生成物稳定可读。"""
    if not rows:
        return []
    name_width = max(len(name) for name, _, _ in rows)
    value_width = max(len(value) for _, value, _ in rows)
    lines: list[str] = []
    for name, value, note in rows:
        suffix = f"  ← {note}" if note else ""
        lines.append(f" *   {name.ljust(name_width)}  {value.ljust(value_width)}{suffix}".rstrip())
    return lines


def _token_doc_rows(
    tokens: dict[str, Any], theme: str
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """生成「变量区」与「语义别名」两段注释行。"""
    shared = shared_token_values(tokens)
    theme_values = theme_token_values(tokens, theme)
    resolved = resolved_variables(tokens, theme)

    variable_rows: list[tuple[str, str, str]] = []
    for path in list(shared) + [item for item in theme_values if not item.startswith("semantic.")]:
        variable_rows.append((path.replace(".", "/"), resolved[path], ""))

    alias_rows: list[tuple[str, str, str]] = []
    for path, value in theme_values.items():
        if not path.startswith("semantic."):
            continue
        target = _semantic_target(path, value)
        alias_rows.append((path.replace(".", "/"), resolved[path], target.replace(".", "/")))
    return variable_rows, alias_rows


def _qss_header(tokens: dict[str, Any], theme: str) -> str:
    """QSS 文件头：生成说明 + 变量区 + 语义别名 + 选择器约定。"""
    meta = _meta(tokens)
    label = meta.get("label", "方案 A · Ops 控制台")
    version = meta.get("version", "0")
    plan = meta.get("plan", "docs/plans/2026-11-24-kunkun-ui-webui-redesign-plan.md")
    previews = "、".join(meta.get("preview") or ["docs/design/ui-preview/option-a.png"])
    theme_label = THEME_LABELS.get(theme, theme)

    variable_rows, alias_rows = _token_doc_rows(tokens, theme)
    lines = [
        "/* " + "=" * 76,
        f" * KunKun · {label} —— {theme_label}主题 QSS（自动生成，请勿手改）",
        " *",
        " * 生成器：uv run python scripts/build_theme.py",
        f" * 唯一来源：design/tokens.json（version {version}）",
        f" * 计划书：{plan}",
        f" * 视觉稿：{previews}",
        " *",
        " * ── 变量区（QSS 不支持变量：以下为令牌对照，规则体内直接内联具体值）──",
    ]
    lines.extend(_aligned_rows(variable_rows))
    lines.append(" *")
    lines.append(" * ── 语义别名（按本主题解析后的值，← 指向来源令牌）──")
    lines.extend(_aligned_rows(alias_rows))
    lines.append(" *")
    lines.append(" * ── 选择器约定（与 ui_web 组件属性同名，便于两端对齐）──")
    for name, description in SELECTOR_CONVENTIONS:
        lines.append(f" *   {name:<8} {description}")
    lines.append(" *")
    lines.append(' * 注意：CSS 的 tabular-nums 在 QSS 不生效，等宽数字走 QLabel[numeric="true"]。')
    lines.append(" * " + "=" * 76 + " */")
    return "\n".join(lines)


def render_qss(tokens: dict[str, Any], theme: str) -> str:
    """渲染某主题的完整 QSS（变量区注释块 + 规则体）。"""
    variables = _template_variables(tokens, theme)
    try:
        rules = Template(QSS_RULES_TEMPLATE).substitute(variables)
    except KeyError as exc:  # 模板里写了令牌不存在的占位符
        raise ThemeTokenError(f"QSS 模板引用了未定义的令牌占位符：{exc}") from exc
    except ValueError as exc:  # 模板里出现孤立的 $ 符号
        raise ThemeTokenError(f"QSS 模板存在非法占位符：{exc}") from exc
    header = _qss_header(tokens, theme)
    return f"{header}\n{rules.lstrip()}".rstrip() + "\n"


# ---------------------------------------------------------------------------
# Web CSS 生成
# ---------------------------------------------------------------------------
def _css_group_lines(paths: list[str], values: dict[str, str]) -> list[str]:
    """按顶层分组输出 CSS 变量，并在每组前加中文注释。"""
    lines: list[str] = []
    current_group = ""
    for path in paths:
        group = path.split(".", 1)[0]
        if group != current_group:
            current_group = group
            if lines:
                lines.append("")
            label = CSS_GROUP_LABELS.get(group, group)
            lines.append(f"  /* ── {label} ── */")
        lines.append(f"  {_css_var_name(path)}: {values[path]};")
    return lines


def _css_root_block(tokens: dict[str, Any]) -> list[str]:
    """深色默认块：共享令牌 + 颜色 + 语义别名（var() 引用）。"""
    resolved = resolved_variables(tokens, "dark")
    shared = shared_token_values(tokens)
    theme_values = theme_token_values(tokens, "dark")
    color_paths = [path for path in theme_values if not path.startswith("semantic.")]
    alias_paths = [path for path in theme_values if path.startswith("semantic.")]

    body: list[str] = []
    body.extend(_css_group_lines(list(shared), resolved))
    body.append("")
    body.extend(_css_group_lines(color_paths, resolved))
    body.append("")
    body.append(f"  /* ── {CSS_GROUP_LABELS['semantic']} ── */")
    for path in alias_paths:
        target = _semantic_target(path, theme_values[path])
        body.append(f"  {_css_alias_name(path)}: var({_css_var_name(target)});")
    return [":root {", "  color-scheme: dark;", "", *body, "}"]


def _css_light_block(tokens: dict[str, Any], selector: str) -> list[str]:
    """浅色块：只覆盖颜色；共享令牌与语义别名沿用 :root（var() 自动跟随）。"""
    resolved = resolved_variables(tokens, "light")
    theme_values = theme_token_values(tokens, "light")
    color_paths = [path for path in theme_values if not path.startswith("semantic.")]
    return [f"{selector} {{", "  color-scheme: light;", "", *_css_group_lines(color_paths, resolved), "}"]


def render_css(tokens: dict[str, Any]) -> str:
    """渲染 ui_web/tokens.css：深色默认 + [data-theme=light] + 系统偏好兜底。"""
    meta = _meta(tokens)
    label = meta.get("label", "方案 A · Ops 控制台")
    version = meta.get("version", "0")
    themes = tokens.get("themes")
    if not isinstance(themes, dict) or "dark" not in themes or "light" not in themes:
        raise ThemeTokenError("design/tokens.json 必须同时包含 themes.dark 与 themes.light")

    lines = [
        "/* " + "=" * 76,
        f" * KunKun · {label} —— Web 设计令牌（自动生成，请勿手改）",
        " *",
        " * 生成器：uv run python scripts/build_theme.py",
        f" * 唯一来源：design/tokens.json（version {version}）",
        ' * 用法：<html data-theme="dark"> / <html data-theme="light">；',
        " *       不写 data-theme 时跟随系统 prefers-color-scheme。",
        " * 说明：--font-caption / --space-* / --radius-* 为共享令牌；颜色在浅色块内被覆盖；",
        " *       --app-bg / --ok / --fail 等为语义别名，底层用 var() 引用，切换主题自动跟随。",
        " * " + "=" * 76 + " */",
        "",
    ]
    lines.extend(_css_root_block(tokens))
    lines.append("")
    lines.extend(_css_light_block(tokens, ':root[data-theme="light"]'))
    lines.append("")
    lines.append("@media (prefers-color-scheme: light) {")
    for line in _css_light_block(tokens, ':root:not([data-theme="dark"])'):
        lines.append("  " + line if line else "")
    lines.append("}")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# 生成物读写与校验
# ---------------------------------------------------------------------------
def build_outputs(tokens: dict[str, Any]) -> dict[Path, str]:
    """按固定顺序生成全部文件内容。"""
    outputs: dict[Path, str] = {}
    for theme, relative_path in QSS_TARGETS.items():
        outputs[relative_path] = render_qss(tokens, theme)
    outputs[CSS_TARGET] = render_css(tokens)
    return outputs


def write_outputs(root: str | Path, outputs: dict[Path, str]) -> list[Path]:
    """把生成结果写入项目根目录，返回实际写入的文件。"""
    root_path = Path(root)
    written: list[Path] = []
    for relative_path, content in outputs.items():
        target = root_path / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
        written.append(relative_path)
    return written


def _first_difference(current: str, expected: str) -> str:
    """定位第一处差异，便于自查。"""
    current_lines = current.splitlines()
    expected_lines = expected.splitlines()
    for index, (left, right) in enumerate(zip(current_lines, expected_lines), start=1):
        if left != right:
            return f"第 {index} 行不一致：仓库={left.strip()!r}，生成={right.strip()!r}"
    return f"行数不一致：仓库 {len(current_lines)} 行，生成 {len(expected_lines)} 行"


def check_outputs(root: str | Path, outputs: dict[Path, str]) -> list[str]:
    """逐字节比对生成物；返回问题列表（为空表示一致）。"""
    root_path = Path(root)
    problems: list[str] = []
    for relative_path, expected in outputs.items():
        target = root_path / relative_path
        if not target.exists():
            problems.append(f"{relative_path}: 生成物缺失")
            continue
        current_bytes = target.read_bytes()
        expected_bytes = expected.encode("utf-8")
        if current_bytes == expected_bytes:
            continue
        try:
            current_text = current_bytes.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{relative_path}: 不是 UTF-8 文本，与令牌生成结果不一致")
            continue
        problems.append(f"{relative_path}: {_first_difference(current_text, expected)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    """命令行入口：默认生成，--check 只校验。"""
    parser = argparse.ArgumentParser(
        description="KunKun 设计令牌生成器（design/tokens.json → QSS / tokens.css）"
    )
    parser.add_argument("--check", action="store_true", help="只校验生成物是否与令牌逐字节一致")
    parser.add_argument("--root", default=None, help="项目根目录（默认脚本所在仓库）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else PROJECT_ROOT
    try:
        tokens = load_tokens(root)
        outputs = build_outputs(tokens)
        if args.check:
            problems = check_outputs(root, outputs)
        else:
            written = write_outputs(root, outputs)
    except ThemeTokenError as exc:
        print(f"令牌错误：{exc}", file=sys.stderr)
        return 2

    if args.check:
        if problems:
            print(
                "校验失败：以下生成物与 design/tokens.json 不一致，请运行 scripts/build_theme.py",
                file=sys.stderr,
            )
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        print(f"校验通过：{len(outputs)} 个生成物与 design/tokens.json 逐字节一致。")
        return 0

    print(f"已生成 {len(written)} 个文件（唯一来源 design/tokens.json）：")
    for relative_path in written:
        print(f"  - {relative_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
