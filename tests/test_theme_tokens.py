"""设计令牌与生成物测试（T1：design/tokens.json → QSS / tokens.css）。

覆盖四件事：
1. 令牌结构完整（计划书 5.2 全部令牌组）且深/浅两套键集一致；
2. 方案 A 调色板在令牌与生成物中齐全；
3. 生成物可由令牌逐字节复现，--check 在未篡改时通过、被篡改后返回非 0；
4. 生成的 QSS 能被 QApplication 加载且不产生解析警告。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import qInstallMessageHandler
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QTableWidget,
    QTabWidget,
    QWidget,
)

ROOT = Path(__file__).resolve().parents[1]
TOKENS_PATH = ROOT / "design" / "tokens.json"
BUILD_SCRIPT = ROOT / "scripts" / "build_theme.py"
DARK_QSS = ROOT / "js" / "style_dark.qss"
LIGHT_QSS = ROOT / "js" / "style_light.qss"
WEB_CSS = ROOT / "ui_web" / "tokens.css"

#: 计划书 5.2 的全部令牌组（深浅两套都必须具备）。
REQUIRED_THEME_PATHS = (
    "bg.base",
    "bg.surface",
    "border.subtle",
    "text.primary",
    "text.muted",
    "accent.base",
    "status.success",
    "status.warning",
    "status.danger",
    "radius.sm",
    "radius.md",
    "radius.lg",
    "font.caption",
    "font.body",
    "font.title",
    "font.display",
    "space.1",
    "space.2",
    "space.3",
    "space.4",
    "space.5",
    "space.6",
)

#: 方案 A 深色调色板（含计划书点名的 7 个色值）。
DARK_PALETTE = {
    "bg.base": "#0b0e14",
    "bg.surface": "#0f131b",
    "border.subtle": "#1c2230",
    "accent.base": "#2f6fe0",
    "status.success": "#38d39f",
    "status.warning": "#f5b23e",
    "status.danger": "#ff6b6b",
}

#: 方案 A 浅色对应值。
LIGHT_PALETTE = {
    "bg.base": "#f7f8fb",
    "bg.surface": "#ffffff",
    "border.subtle": "#e9ecf3",
    "accent.base": "#4f46e5",
    "status.success": "#1f8f5f",
    "status.warning": "#b7791f",
    "status.danger": "#cf3b3b",
}

#: 语义别名（深/浅同键），用于确认别名层不是空壳。
REQUIRED_SEMANTIC_ALIASES = (
    "app_bg",
    "panel_bg",
    "divider",
    "focus_ring",
    "text_default",
    "text_weak",
    "primary",
    "on_primary",
    "ok",
    "warn",
    "fail",
    "info",
    "badge_run_bg",
    "badge_ok_bg",
    "badge_fail_bg",
    "badge_wait_bg",
)

#: 生成物清单（与 build_theme.py 保持一致）。
GENERATED_FILES = (DARK_QSS, LIGHT_QSS, WEB_CSS)

_BUILD_MODULE: Any = None


def _build_module() -> Any:
    """按文件路径加载生成器模块，测试直接复用其渲染/校验函数。"""
    global _BUILD_MODULE
    if _BUILD_MODULE is None:
        spec = importlib.util.spec_from_file_location("kunkun_build_theme", BUILD_SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BUILD_MODULE = module
    return _BUILD_MODULE


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """令牌文件出现重复键时直接失败（重复键会被 JSON 静默覆盖）。"""
    result: dict[str, Any] = {}
    for key, value in pairs:
        assert key not in result, f"design/tokens.json 存在重复键：{key}"
        result[key] = value
    return result


def _tokens() -> dict[str, Any]:
    """读取令牌文件（严格模式）。"""
    return json.loads(
        TOKENS_PATH.read_text(encoding="utf-8"),
        object_pairs_hook=_reject_duplicate_keys,
    )


def _flatten(mapping: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """把嵌套令牌展平成点号路径。"""
    flattened: dict[str, Any] = {}
    for key, value in mapping.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flattened.update(_flatten(value, f"{path}."))
        else:
            flattened[path] = value
    return flattened


def _key_paths(mapping: dict[str, Any], prefix: str = "") -> list[str]:
    """只取键路径（不含值），用于比较深浅两套结构。"""
    paths: list[str] = []
    for key, value in mapping.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            paths.extend(_key_paths(value, f"{path}."))
        else:
            paths.append(path)
    return paths


def _run_build(*args: str) -> subprocess.CompletedProcess[str]:
    """以当前解释器运行生成器，避免依赖 PATH 里的 python。"""
    return subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _app() -> QApplication:
    return cast(QApplication, QApplication.instance() or QApplication([]))


# ---------------------------------------------------------------------------
# 1. 令牌结构
# ---------------------------------------------------------------------------
def test_tokens_cover_plan_section_5_2_groups() -> None:
    tokens = _tokens()
    shared = {}
    for group in ("font", "space", "radius", "size"):
        assert isinstance(tokens.get(group), dict), f"缺少共享令牌组：{group}"
        shared.update(_flatten(tokens[group], f"{group}."))

    dark = _flatten(tokens["themes"]["dark"])
    light = _flatten(tokens["themes"]["light"])

    for path in REQUIRED_THEME_PATHS:
        assert path in shared or path in dark, f"令牌缺失：{path}"
        assert path in shared or path in light, f"浅色令牌缺失：{path}"

    # 计划书给定的具体数值
    assert [shared["font.caption"], shared["font.body"], shared["font.title"], shared["font.display"]] == [11, 13, 17, 26]
    assert [shared["space.1"], shared["space.2"], shared["space.3"], shared["space.4"], shared["space.5"], shared["space.6"]] == [4, 8, 12, 16, 24, 32]
    assert [shared["radius.sm"], shared["radius.md"], shared["radius.lg"]] == [7, 10, 16]


def test_dark_and_light_key_sets_are_identical() -> None:
    tokens = _tokens()
    dark_paths = _key_paths(tokens["themes"]["dark"])
    light_paths = _key_paths(tokens["themes"]["light"])
    assert dark_paths == light_paths, (
        f"深/浅键集不一致：深色多 {sorted(set(dark_paths) - set(light_paths))}，"
        f"浅色多 {sorted(set(light_paths) - set(dark_paths))}"
    )
    assert set(tokens["themes"]) == {"dark", "light"}


def test_every_theme_group_expected_by_generator_exists() -> None:
    tokens = _tokens()
    expected_groups = _build_module().THEME_COLOR_GROUPS
    for theme in ("dark", "light"):
        theme_tokens = tokens["themes"][theme]
        assert set(expected_groups) <= set(theme_tokens), (
            f"主题 {theme} 缺少令牌组：{sorted(set(expected_groups) - set(theme_tokens))}"
        )


def test_option_a_palette_is_complete_in_both_themes() -> None:
    tokens = _tokens()
    dark = _flatten(tokens["themes"]["dark"])
    light = _flatten(tokens["themes"]["light"])
    for path, expected in DARK_PALETTE.items():
        assert dark[path].lower() == expected, f"深色令牌 {path} 应为 {expected}"
    for path, expected in LIGHT_PALETTE.items():
        assert light[path].lower() == expected, f"浅色令牌 {path} 应为 {expected}"

    # 生成物里同样能看到方案 A 调色板
    dark_qss = DARK_QSS.read_text(encoding="utf-8")
    light_qss = LIGHT_QSS.read_text(encoding="utf-8")
    web_css = WEB_CSS.read_text(encoding="utf-8")
    for value in set(DARK_PALETTE.values()):
        assert value in dark_qss, f"深色 QSS 缺少方案 A 色值 {value}"
        assert value in web_css
    for value in set(LIGHT_PALETTE.values()):
        assert value in light_qss, f"浅色 QSS 缺少对等色值 {value}"
        assert value in web_css


def test_semantic_aliases_resolve_to_theme_colors() -> None:
    module = _build_module()
    tokens = _tokens()
    for theme in ("dark", "light"):
        resolved = module.resolved_variables(tokens, theme)
        raw = module.theme_token_values(tokens, theme)
        for name in REQUIRED_SEMANTIC_ALIASES:
            alias_path = f"semantic.{name}"
            assert alias_path in raw, f"{theme} 缺少语义别名 {alias_path}"
            assert raw[alias_path].startswith("@"), f"{alias_path} 必须是 @令牌 别名"
            value = resolved[alias_path]
            assert value.startswith("#"), f"{alias_path} 解析结果不是颜色：{value}"
            assert value == resolved[raw[alias_path][1:]], (
                f"{alias_path} 未指向来源令牌的值 {raw[alias_path][1:]}"
            )


def test_token_loader_rejects_duplicate_keys(tmp_path: Path) -> None:
    module = _build_module()
    tokens_dir = tmp_path / "design"
    tokens_dir.mkdir()
    (tokens_dir / "tokens.json").write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(module.ThemeTokenError):
        module.load_tokens(tmp_path)


# ---------------------------------------------------------------------------
# 2. 生成物可复现 / --check
# ---------------------------------------------------------------------------
def test_generated_files_exist_and_are_reproducible() -> None:
    module = _build_module()
    outputs = module.build_outputs(_tokens())
    assert {path.as_posix() for path in outputs} == {
        "js/style_dark.qss",
        "js/style_light.qss",
        "ui_web/tokens.css",
    }
    for relative_path, content in outputs.items():
        target = ROOT / relative_path
        assert target.exists(), f"生成物缺失：{relative_path}"
        assert target.read_bytes() == content.encode("utf-8"), (
            f"{relative_path} 与令牌重新生成结果不一致，请运行 scripts/build_theme.py"
        )


def test_generated_files_are_marked_as_generated() -> None:
    for target in GENERATED_FILES:
        text = target.read_text(encoding="utf-8")
        assert "自动生成，请勿手改" in text
        assert "design/tokens.json" in text
        assert "scripts/build_theme.py" in text


def test_check_mode_passes_on_clean_tree() -> None:
    result = _run_build("--check")
    assert result.returncode == 0, result.stderr
    assert "校验通过" in result.stdout


def test_check_mode_fails_after_tampering_any_generated_file(tmp_path: Path) -> None:
    """篡改任一生成物（含 QSS 与 tokens.css）都应让 --check 返回非 0。"""
    module = _build_module()
    tokens = _tokens()
    relative_files = ("js/style_dark.qss", "js/style_light.qss", "ui_web/tokens.css")
    for relative_path in relative_files:
        root = tmp_path / relative_path.replace("/", "_")
        (root / "design").mkdir(parents=True)
        (root / "design" / "tokens.json").write_bytes(TOKENS_PATH.read_bytes())
        module.write_outputs(root, module.build_outputs(tokens))

        clean = _run_build("--check", "--root", str(root))
        assert clean.returncode == 0, clean.stderr

        target = root / relative_path
        target.write_bytes(target.read_bytes() + b"\n/* tampered */\n")
        tampered = _run_build("--check", "--root", str(root))
        assert tampered.returncode == 1, f"{relative_path} 被篡改后 --check 仍返回 0"
        assert "校验失败" in tampered.stderr
        assert relative_path in tampered.stderr


def test_check_mode_reports_missing_artifact(tmp_path: Path) -> None:
    module = _build_module()
    tokens = _tokens()
    (tmp_path / "design").mkdir(parents=True)
    (tmp_path / "design" / "tokens.json").write_bytes(TOKENS_PATH.read_bytes())
    module.write_outputs(tmp_path, module.build_outputs(tokens))
    (tmp_path / "ui_web" / "tokens.css").unlink()

    result = _run_build("--check", "--root", str(tmp_path))
    assert result.returncode == 1
    assert "生成物缺失" in result.stderr


# ---------------------------------------------------------------------------
# 3. Web CSS 变量
# ---------------------------------------------------------------------------
def test_web_tokens_expose_css_variables_and_theme_switch() -> None:
    text = WEB_CSS.read_text(encoding="utf-8")
    assert "--bg-base: #0b0e14;" in text
    assert "--bg-base: #f7f8fb;" in text
    assert "--border-subtle: #1c2230;" in text
    assert "--accent-base: #2f6fe0;" in text
    assert "--accent-base: #4f46e5;" in text
    assert "--status-success: #38d39f;" in text
    assert "--status-danger: #ff6b6b;" in text
    assert "--status-strong-success: #38d39f;" in text
    assert "--status-strong-danger: #b83232;" in text
    assert "--text-muted: #7f8a9d;" in text
    assert "--text-muted: #666d7a;" in text
    assert "--space-1: 4px;" in text
    assert "--space-6: 32px;" in text
    assert "--radius-sm: 7px;" in text
    assert "--radius-lg: 16px;" in text
    assert "--font-caption: 11px;" in text
    assert "--font-display: 26px;" in text
    assert "--font-numeric-variant: tabular-nums;" in text
    assert "--app-bg: var(--bg-base);" in text
    assert "--ok: var(--status-strong-success);" in text
    assert "--fail: var(--status-strong-danger);" in text
    assert '[data-theme="light"]' in text
    assert "prefers-color-scheme: light" in text
    assert "color-scheme: dark;" in text
    assert "color-scheme: light;" in text


# ---------------------------------------------------------------------------
# 4. QSS 可被 QApplication 加载且无解析警告
# ---------------------------------------------------------------------------
def _qt_messages_of(text: str) -> list[str]:
    """在 offscreen QApplication 上装载 QSS 并收集 Qt 警告。"""
    messages: list[str] = []

    def handler(_mode: object, _context: object, message: str) -> None:
        messages.append(message)

    app = _app()
    previous = qInstallMessageHandler(handler)
    try:
        app.setStyleSheet(text)
        # 触发一次样式解析与 polish：把生成物里用到的属性/伪状态都过一遍
        host = QWidget()
        widgets: list[QWidget] = [
            QPushButton("primary"),
            QPushButton("ghost"),
            QPushButton("danger"),
            QLineEdit("x"),
            QComboBox(),
            QCheckBox("a"),
            QSlider(),
            QProgressBar(),
            QTableWidget(2, 2),
            QTabWidget(),
            QGroupBox("g"),
            QLabel("label"),
        ]
        widgets[0].setProperty("variant", "primary")
        widgets[1].setProperty("variant", "ghost")
        widgets[2].setProperty("variant", "danger")
        widgets[3].setProperty("error", "true")
        widgets[4].setProperty("badge", "run")
        widgets[5].setProperty("badge", "ok")
        widgets[6].setProperty("badge", "fail")
        widgets[7].setProperty("status", "danger")
        widgets[8].setProperty("numeric", "true")
        widgets[11].setProperty("uiRole", "stat-value")
        widgets[11].setProperty("muted", "true")
        for widget in widgets:
            widget.setParent(host)
            widget.ensurePolished()
        host.ensurePolished()
        app.processEvents()
    finally:
        qInstallMessageHandler(previous)
        app.setStyleSheet("")
    return messages


def test_qss_loads_in_qapplication_without_parse_warnings() -> None:
    parse_markers = (
        "unknown property",
        "could not parse",
        "stylesheet parse error",
        "unable to parse stylesheet",
        "invalid stylesheet",
        "error in style sheet",
    )
    for qss_path in (DARK_QSS, LIGHT_QSS):
        messages = _qt_messages_of(qss_path.read_text(encoding="utf-8"))
        problems = [
            message
            for message in messages
            if any(marker in message.lower() for marker in parse_markers)
        ]
        assert not problems, f"{qss_path.name} 解析告警：{problems}"


def test_qss_contains_option_a_selectors_and_semantic_colors() -> None:
    dark = DARK_QSS.read_text(encoding="utf-8")
    for selector in (
        'QPushButton[variant="primary"]',
        'QLabel[badge="run"]',
        'QFrame[uiRole="card"]',
        'QWidget[uiRole="sidebar"]',
        "QTableWidget",
        "QHeaderView::section",
        "QScrollBar::handle:vertical",
        "QSlider::handle:horizontal",
    ):
        assert selector in dark, f"生成 QSS 缺少选择器：{selector}"

    # 变量区（QSS 无变量，用注释块 + 具体值）
    assert "变量区（QSS 不支持变量" in dark
    assert "bg/base" in dark and "#0b0e14" in dark
    assert "#d7dce6" in dark
    assert "semantic/panel_bg" in dark

    light = LIGHT_QSS.read_text(encoding="utf-8")
    assert "浅色主题 QSS" in light
    assert "#f7f8fb" in light
    assert "#1e2433" in light
