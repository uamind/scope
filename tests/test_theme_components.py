"""组件样式测试（T2）：桌面 QSS 组件类 + Web app.css 令牌约束。

覆盖四件事：
1. 深浅两套 QSS 都含按钮/输入/表格/分组/徽章/滚动条/抽屉/空状态规则；
2. QSS 规则体里的颜色全部来自 design/tokens.json（不允许凭空写色）；
3. ui_web/app.css 不含硬编码颜色，只允许 var(--令牌)，且引用的变量都真实存在；
4. 生成后的 QSS 能被 QApplication 加载、能被既有主题管理器装载，无解析告警。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path
from typing import Any, cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, qInstallMessageHandler
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

ROOT = Path(__file__).resolve().parents[1]
TOKENS_JSON = ROOT / "design" / "tokens.json"
BUILD_SCRIPT = ROOT / "scripts" / "build_theme.py"
DARK_QSS = ROOT / "js" / "style_dark.qss"
LIGHT_QSS = ROOT / "js" / "style_light.qss"
WEB_TOKENS_CSS = ROOT / "ui_web" / "tokens.css"
WEB_APP_CSS = ROOT / "ui_web" / "app.css"

#: 两套 QSS 都必须出现的组件选择器（T2 验收口径）。
REQUIRED_QSS_SELECTORS = (
    'QPushButton[variant="primary"]',
    'QPushButton[variant="secondary"]',
    'QPushButton[variant="danger"]',
    "QPushButton:default",
    "QLineEdit",
    "QLineEdit:read-only",
    "QComboBox",
    "QSlider::handle:horizontal",
    "QTableWidget",
    "QHeaderView::section",
    "QTableWidget::item:selected",
    "alternate-background-color",
    "QGroupBox",
    'QFrame[uiRole="card"]',
    'QLabel[badge="run"]',
    'QLabel[badge="ok"]',
    'QLabel[badge="err"]',
    'QLabel[badge="wait"]',
    "QScrollBar:vertical",
    "QScrollBar::handle:vertical",
    "QDockWidget",
    "QDockWidget::title",
    'QWidget[uiRole="drawer-body"]',
    'QLabel[uiRole="empty-state"]',
)

#: app.css 必须提供的组件类 / 布局类。
REQUIRED_APP_CSS_CLASSES = (
    ".app-shell",
    ".app-rail",
    ".nav-item",
    ".nav-item.is-active",
    ".nav-item__icon",
    ".app-body",
    ".app-topbar",
    ".app-main",
    ".app-content",
    ".stack",
    ".cluster",
    ".grid-2",
    ".grid-3",
    ".grid-4",
    ".sr-only",
    ".numeric",
    ".numeric--end",
    ".muted",
    ".divider",
    ".panel",
    ".card",
    ".group",
    ".btn",
    ".btn--primary",
    ".btn--secondary",
    ".btn--ghost",
    ".btn--danger",
    ".btn--sm",
    ".field",
    ".input",
    ".select",
    ".slider",
    ".login-gate",
    ".login-card",
    ".form-error",
    ".badge",
    ".badge--run",
    ".badge--ok",
    ".badge--err",
    ".badge--wait",
    ".table-wrap",
    ".table thead th",
    ".table tbody tr:nth-child(even)",
    ".table tbody tr.is-selected",
    ".table__empty",
    ".drawer",
    ".drawer__header",
    ".drawer__body",
    ".drawer__footer",
    ".empty",
    ".empty__title",
    ".empty__hint",
    ".progress",
    ".progress__bar",
)

#: app.css 里必须用令牌实现的语义变量。
REQUIRED_APP_CSS_VARS = (
    "--app-bg",
    "--panel-bg",
    "--text-default",
    "--text-weak",
    "--primary",
    "--on-primary",
    "--divider",
    "--divider-strong",
    "--table-header",
    "--table-row-alt",
    "--table-row-selected",
    "--badge-run-bg",
    "--badge-ok-bg",
    "--badge-fail-bg",
    "--badge-wait-bg",
    "--size-drawer",
    "--size-control",
    "--radius-md",
    "--space-3",
    "--font-caption",
    "--font-family-mono",
    "--font-numeric-variant",
)

#: 不允许出现在组件样式里的裸颜色关键字。
NAMED_COLORS = (
    "white",
    "black",
    "red",
    "green",
    "blue",
    "gray",
    "grey",
    "silver",
    "maroon",
    "navy",
    "teal",
    "olive",
    "purple",
    "fuchsia",
    "aqua",
    "yellow",
    "lime",
    "orange",
)

_BUILD_MODULE: Any = None


def _build_module() -> Any:
    """按文件路径加载生成器，复用其令牌解析函数。"""
    global _BUILD_MODULE
    if _BUILD_MODULE is None:
        spec = importlib.util.spec_from_file_location("kunkun_build_theme_components", BUILD_SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BUILD_MODULE = module
    return _BUILD_MODULE


def _tokens() -> dict[str, Any]:
    return json.loads(TOKENS_JSON.read_text(encoding="utf-8"))


def _strip_comments(text: str) -> str:
    """去掉 CSS/QSS 注释块（注释里的令牌对照表不算规则体）。"""
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def _hex_colors(text: str) -> list[str]:
    return re.findall(r"#[0-9a-fA-F]{3,8}\b", text)


def _css_declaration_values(text: str) -> list[str]:
    """只取声明块的“值”部分，避免把 white-space 这类属性名误判成颜色关键字。"""
    values: list[str] = []
    for block in re.findall(r"\{([^{}]*)\}", text, flags=re.DOTALL):
        for declaration in block.split(";"):
            if ":" not in declaration:
                continue
            _, value = declaration.split(":", 1)
            values.append(value.strip())
    return values


def _theme_token_colors(theme: str) -> set[str]:
    module = _build_module()
    resolved = module.resolved_variables(_tokens(), theme)
    return {value.lower() for value in resolved.values() if value.startswith("#")}


def _app() -> QApplication:
    return cast(QApplication, QApplication.instance() or QApplication([]))


# ---------------------------------------------------------------------------
# 1. QSS 组件选择器
# ---------------------------------------------------------------------------
def test_qss_contains_component_rules_in_both_themes() -> None:
    for qss_path in (DARK_QSS, LIGHT_QSS):
        text = qss_path.read_text(encoding="utf-8")
        missing = [selector for selector in REQUIRED_QSS_SELECTORS if selector not in text]
        assert not missing, f"{qss_path.name} 缺少组件选择器：{missing}"
        # 斑马纹与选中行必须真的给出具体值，而不是只有选择器
        body = _strip_comments(text)
        assert "alternate-background-color:" in body
        assert "QTableWidget::item:selected" in body
        assert "QDockWidget::title" in body
        assert 'QLabel[uiRole="empty-state"]' in body


def test_qss_component_colors_all_come_from_tokens() -> None:
    for theme, qss_path in (("dark", DARK_QSS), ("light", LIGHT_QSS)):
        body = _strip_comments(qss_path.read_text(encoding="utf-8"))
        colors = _hex_colors(body)
        assert colors, f"{qss_path.name} 规则体没有任何颜色，生成可能异常"
        allowed = _theme_token_colors(theme)
        foreign = sorted({color.lower() for color in colors} - allowed)
        assert not foreign, f"{qss_path.name} 出现非令牌颜色：{foreign}"

        # 令牌只有 #rrggbb，出现 3/8 位简写说明有人手写了颜色
        for color in colors:
            assert re.fullmatch(r"#[0-9a-f]{6}", color.lower()), f"非法颜色写法：{color}"

        assert not re.search(r"\b(?:rgb|rgba|hsl|hsla|color-mix)\(", body, re.IGNORECASE), (
            f"{qss_path.name} 出现函数式颜色，应改为令牌 hex"
        )


def test_qss_keeps_theme_specific_palette_isolated() -> None:
    dark = _strip_comments(DARK_QSS.read_text(encoding="utf-8"))
    light = _strip_comments(LIGHT_QSS.read_text(encoding="utf-8"))
    assert "#0b0e14" in dark and "#f7f8fb" not in dark
    assert "#f7f8fb" in light and "#0b0e14" not in light
    assert "#38d39f" in dark and "#1f8f5f" in light


# ---------------------------------------------------------------------------
# 2. Web app.css：无硬编码颜色、只引用已定义令牌
# ---------------------------------------------------------------------------
def test_web_app_css_has_no_hardcoded_colors() -> None:
    body = _strip_comments(WEB_APP_CSS.read_text(encoding="utf-8"))
    assert not _hex_colors(body), f"app.css 出现硬编码 hex：{_hex_colors(body)}"
    assert not re.search(r"\b(?:rgb|rgba|hsl|hsla|color-mix)\(", body, re.IGNORECASE), (
        "app.css 出现函数式颜色，应改为 var(--令牌)"
    )
    for value in _css_declaration_values(body):
        for word in re.findall(r"[a-zA-Z]+", value):
            assert word.lower() not in NAMED_COLORS, (
                f"app.css 出现硬编码颜色关键字：{word}（声明值：{value}）"
            )
    # 除了 transparent / currentColor / none，不应出现其它“颜色世界”
    assert body.count("var(--") >= 80, "app.css 的令牌引用过少，疑似写死了颜色"


def test_web_app_css_references_only_defined_tokens() -> None:
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", WEB_TOKENS_CSS.read_text(encoding="utf-8")))
    body = _strip_comments(WEB_APP_CSS.read_text(encoding="utf-8"))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", body))
    missing = sorted(used - defined)
    assert not missing, f"app.css 引用了 tokens.css 未定义的变量：{missing}"
    for name in REQUIRED_APP_CSS_VARS:
        assert name in used, f"app.css 未使用关键令牌：{name}"


def test_web_app_css_has_reset_layout_and_component_classes() -> None:
    text = WEB_APP_CSS.read_text(encoding="utf-8")
    for marker in (
        "box-sizing: border-box;",
        "margin: 0;",
        ":focus-visible",
        "::selection",
        "scrollbar-color:",
        "font-variant-numeric: var(--font-numeric-variant);",
    ):
        assert marker in text, f"app.css 缺少基础标记：{marker}"

    missing = [name for name in REQUIRED_APP_CSS_CLASSES if name not in text]
    assert not missing, f"app.css 缺少组件/布局类：{missing}"


# ---------------------------------------------------------------------------
# 3. QSS 加载与既有主题切换
# ---------------------------------------------------------------------------
def _component_smoke_window() -> QMainWindow:
    """搭一个覆盖 T2 组件的最小窗口，用于触发 QSS 解析与 polish。"""
    window = QMainWindow()
    central = QWidget()
    central.setProperty("uiRole", "page")
    window.setCentralWidget(central)

    widgets: list[QWidget] = []
    for variant in ("primary", "secondary", "ghost", "danger"):
        button = QPushButton(variant)
        button.setProperty("variant", variant)
        widgets.append(button)

    read_only = QLineEdit("127.0.0.1:8787")
    read_only.setReadOnly(True)
    widgets.extend([read_only, QLineEdit("https://example.com"), QComboBox(), QSlider()])

    table = QTableWidget(2, 2)
    table.setAlternatingRowColors(True)
    table.setItem(0, 0, QTableWidgetItem("tsk_1"))
    table.setItem(1, 0, QTableWidgetItem("tsk_2"))
    widgets.append(table)

    widgets.append(QGroupBox("分组"))
    widgets.append(QCheckBox("自动点击"))
    for badge in ("run", "ok", "err", "wait"):
        label = QLabel(badge)
        label.setProperty("badge", badge)
        widgets.append(label)

    empty = QLabel("暂无任务")
    empty.setProperty("uiRole", "empty-state")
    widgets.append(empty)

    for widget in widgets:
        widget.setParent(central)
        widget.ensurePolished()

    dock = QDockWidget("任务详情")
    dock.setWidget(QLabel("drawer"))
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    return window


def test_qss_component_widgets_load_without_parse_warnings() -> None:
    parse_markers = (
        "unknown property",
        "could not parse",
        "stylesheet parse error",
        "unable to parse stylesheet",
        "invalid stylesheet",
    )
    messages: list[str] = []

    def handler(_mode: object, _context: object, message: str) -> None:
        messages.append(message)

    app = _app()
    previous = qInstallMessageHandler(handler)
    try:
        for qss_path in (DARK_QSS, LIGHT_QSS):
            messages.clear()
            app.setStyleSheet(qss_path.read_text(encoding="utf-8"))
            window = _component_smoke_window()
            window.ensurePolished()
            app.processEvents()
            problems = [
                message
                for message in messages
                if any(marker in message.lower() for marker in parse_markers)
            ]
            assert not problems, f"{qss_path.name} 组件规则解析告警：{problems}"
            window.close()
    finally:
        qInstallMessageHandler(previous)
        app.setStyleSheet("")


def test_existing_theme_manager_still_installs_generated_qss() -> None:
    from libs.theme_manager import install_theme_manager

    app = _app()
    manager = None
    try:
        manager = install_theme_manager(app, ROOT)
        assert manager.current_theme in {"dark", "light"}
        expected = {
            "dark": DARK_QSS.read_text(encoding="utf-8"),
            "light": LIGHT_QSS.read_text(encoding="utf-8"),
        }
        assert app.styleSheet() == expected[cast(str, manager.current_theme)]
    finally:
        if manager is not None:
            manager.timer.stop()
        app.setStyleSheet("")
        if hasattr(app, "_kunkun_theme_manager"):
            delattr(app, "_kunkun_theme_manager")
