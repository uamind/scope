"""KunKun adaptive Qt stylesheet management."""

from __future__ import annotations

import importlib
import platform
import subprocess
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QWidget

from config.configs import DARK_THEME_FILE, FALLBACK_THEME_FILE, LIGHT_THEME_FILE


def detect_system_dark_mode() -> bool:
    """检测系统级别的黑暗模式设置。"""
    system = platform.system()

    if system == "Windows":
        try:
            winreg = importlib.import_module("winreg")
            connect_registry = getattr(winreg, "ConnectRegistry")
            hkey_current_user = getattr(winreg, "HKEY_CURRENT_USER")
            open_key = getattr(winreg, "OpenKey")
            query_value_ex = getattr(winreg, "QueryValueEx")
            close_key = getattr(winreg, "CloseKey")
            registry = connect_registry(None, hkey_current_user)
            key = open_key(
                registry,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            )
            value, _ = query_value_ex(key, "AppsUseLightTheme")
            close_key(key)
            return value == 0
        except Exception:
            pass

    elif system == "Darwin":
        try:
            result = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True,
                check=False,
                text=True,
            )
            return "Dark" in result.stdout
        except Exception:
            pass

    elif system == "Linux":
        try:
            settings = QSettings("org.gnome.desktop.interface", "gtk-theme")
            theme = str(settings.value("gtk-theme", ""))
            return "dark" in theme.lower()
        except Exception:
            pass

    app = cast(QApplication | None, QApplication.instance())
    if app:
        palette = app.palette()
        return palette.color(QPalette.ColorRole.Window).lightness() < 128

    return False


def _theme_search_dirs(resource_root: str | Path) -> list[Path]:
    root = Path(resource_root)
    return [root / "js", root.parent / "js"]


def _read_theme_file(resource_root: str | Path, file_name: str) -> str:
    for theme_dir in _theme_search_dirs(resource_root):
        theme_file = theme_dir / file_name
        if theme_file.exists():
            return theme_file.read_text(encoding="utf-8")
    return ""


class AdvancedThemeManager:
    """根据系统深浅色模式自动切换 KunKun QSS。"""

    def __init__(
        self,
        app: QApplication,
        resource_root: str | Path,
        main_window: QWidget | None = None,
        logger: Any | None = None,
        interval_ms: int = 2000,
    ) -> None:
        self.app = app
        self.resource_root = Path(resource_root)
        self.main_window = main_window
        self.logger = logger
        self.current_theme: str | None = None
        self._themes = {
            "dark": _read_theme_file(resource_root, DARK_THEME_FILE)
            or _read_theme_file(resource_root, FALLBACK_THEME_FILE),
            "light": _read_theme_file(resource_root, LIGHT_THEME_FILE),
        }
        if not self._themes["light"]:
            self._themes["light"] = self._themes["dark"]

        self.timer = QTimer(app)
        self.timer.timeout.connect(self.check_theme_change)
        self.timer.start(interval_ms)
        self.update_theme()

    def update_theme(self) -> None:
        is_dark = detect_system_dark_mode()
        theme_name = "dark" if is_dark else "light"
        stylesheet = self._themes[theme_name]
        if theme_name != self.current_theme and stylesheet:
            self.app.setStyleSheet(stylesheet)
            self.current_theme = theme_name
            refresh_simple_style = getattr(
                getattr(self.main_window, "ui", self.main_window),
                "refreshSimpleModeThemeStyle",
                None,
            )
            if callable(refresh_simple_style):
                refresh_simple_style()
            if self.logger:
                self.logger.info("主题已切换为: {}", "深色" if is_dark else "浅色")

    def check_theme_change(self) -> None:
        self.update_theme()


def is_light_theme_active(app: QApplication | None = None) -> bool:
    """Return whether KunKun currently uses the light application stylesheet."""
    current_app = app or cast(QApplication | None, QApplication.instance())
    manager = (
        getattr(current_app, "_kunkun_theme_manager", None) if current_app else None
    )
    current_theme = getattr(manager, "current_theme", None)
    if current_theme:
        return current_theme == "light"
    return not detect_system_dark_mode()


def install_theme_manager(
    app: QApplication,
    resource_root: str | Path,
    main_window: QWidget | None = None,
    logger: Any | None = None,
) -> AdvancedThemeManager:
    """安装主题管理器，并挂到 QApplication 防止被垃圾回收。"""
    manager = AdvancedThemeManager(app, resource_root, main_window, logger)
    setattr(app, "_kunkun_theme_manager", manager)
    return manager
