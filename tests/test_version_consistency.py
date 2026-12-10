"""版本一致性与发版文档契约测试（计划书 9.2 节第 10 项 / 10.1 节 / 风险 R9）。

仓库此前没有版本一致性测试，实际出现过 RELEASE_NOTES 与 update_notes 条目漂移
（92 条 vs 78 条）。本文件把"三处版本 + 发版文档"冻结成可执行契约：

1) config/configs.py 的 APP_VERSION == pyproject [tool.kunkun.release].app_version；
2) config/configs.py 的 PYPROJECT_PACKAGE_VERSION == pyproject [project].version；
3) [tool.kunkun.release].package_version == [project].version；
4) CHANGELOG.md 顶部的最新版本小节与 APP_VERSION 一致，且同时写明包版本；
5) RELEASE_NOTES 与 [tool.kunkun.release].update_notes 的**最新一条**同文；
6) docs/releases/v<包版本>-<日期>.md 发版报告存在，且写明 App 与包版本。
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from config import configs

#: 仓库根目录（tests/ 的上一级）
ROOT = Path(__file__).resolve().parents[1]
#: pyproject.toml 路径
PYPROJECT_PATH = ROOT / "pyproject.toml"
#: CHANGELOG 路径
CHANGELOG_PATH = ROOT / "CHANGELOG.md"
#: 发版报告目录
RELEASES_DIR = ROOT / "docs" / "releases"
#: 语义化版本（三段数字）
SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
#: CHANGELOG 版本小节标题（## [2.5.0] - 2026-11-23）
CHANGELOG_HEADING_PATTERN = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.MULTILINE)


def load_pyproject() -> dict:
    """读取 pyproject.toml（TOML 解析，不依赖第三方库）。"""
    with PYPROJECT_PATH.open("rb") as handle:
        return tomllib.load(handle)


def release_section() -> dict:
    """返回 [tool.kunkun.release] 段。"""
    data = load_pyproject()
    return data["tool"]["kunkun"]["release"]


def test_app_version_matches_pyproject_release() -> None:
    """configs.APP_VERSION == pyproject [tool.kunkun.release].app_version。"""
    release = release_section()

    assert SEMVER_PATTERN.match(configs.APP_VERSION), configs.APP_VERSION
    assert configs.APP_VERSION == release["app_version"], (
        "config/configs.py 的 APP_VERSION 与 pyproject [tool.kunkun.release].app_version 不一致："
        f"{configs.APP_VERSION} != {release['app_version']}"
    )
    assert configs.APP_DISPLAY_VERSION.startswith(configs.APP_VERSION)
    assert configs.APP_VERSION_NOTE, "APP_VERSION_NOTE 不能为空"


def test_package_version_matches_pyproject_project_version() -> None:
    """configs.PYPROJECT_PACKAGE_VERSION == pyproject [project].version。"""
    project = load_pyproject()["project"]

    assert SEMVER_PATTERN.match(configs.PYPROJECT_PACKAGE_VERSION), (
        configs.PYPROJECT_PACKAGE_VERSION
    )
    assert configs.PYPROJECT_PACKAGE_VERSION == project["version"], (
        "config/configs.py 的 PYPROJECT_PACKAGE_VERSION 与 pyproject [project].version 不一致："
        f"{configs.PYPROJECT_PACKAGE_VERSION} != {project['version']}"
    )


def test_release_package_version_matches_project_version() -> None:
    """[tool.kunkun.release].package_version == [project].version（包版本单一来源）。"""
    data = load_pyproject()

    assert (
        data["tool"]["kunkun"]["release"]["package_version"]
        == data["project"]["version"]
    ), "pyproject 内部的包版本出现两处不一致"


def test_changelog_latest_section_matches_app_version() -> None:
    """CHANGELOG 最新版本小节 == APP_VERSION，且同时写明包版本。"""
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    versions = CHANGELOG_HEADING_PATTERN.findall(text)

    assert versions, "CHANGELOG.md 里没有任何 ## [x.y.z] 版本小节"
    assert versions[0] == configs.APP_VERSION, (
        f"CHANGELOG 最新版本 {versions[0]} 与 APP_VERSION {configs.APP_VERSION} 不一致"
    )
    latest_section = text.split(f"## [{versions[0]}]", 1)[1].split("\n## [", 1)[0]
    assert configs.PYPROJECT_PACKAGE_VERSION in latest_section, (
        "CHANGELOG 最新小节必须写明包版本（包 0.2.0）"
    )


def test_release_notes_head_matches_pyproject_update_notes() -> None:
    """RELEASE_NOTES 与 update_notes 的最新一条必须同文（防止再次漂移）。"""
    notes = release_section()["update_notes"]

    assert configs.RELEASE_NOTES, "configs.RELEASE_NOTES 不能为空"
    assert notes, "update_notes 不能为空"
    assert configs.RELEASE_NOTES[0] == notes[0], (
        "RELEASE_NOTES 与 update_notes 的最新条目不同文：\n"
        f"configs: {configs.RELEASE_NOTES[0][:80]}...\n"
        f"pyproject: {notes[0][:80]}..."
    )


def test_release_report_document_exists() -> None:
    """docs/releases/v<包版本>-<日期>.md 发版报告存在，且写明 App 与包版本。"""
    pattern = f"v{configs.PYPROJECT_PACKAGE_VERSION}-*.md"
    reports = sorted(RELEASES_DIR.glob(pattern))

    assert reports, f"缺少发版报告：{RELEASES_DIR / pattern}"
    report_path = reports[-1]
    text = report_path.read_text(encoding="utf-8")
    assert configs.APP_VERSION in text, f"{report_path.name} 未写明 App 版本"
    assert configs.PYPROJECT_PACKAGE_VERSION in text, f"{report_path.name} 未写明包版本"
    # 发版报告必须记录验证命令与结果（计划书 10.1 节惯例）
    assert "uv run pytest -q" in text, f"{report_path.name} 缺少 pytest 验证记录"
    assert "uvx ruff check" in text, f"{report_path.name} 缺少 ruff 验证记录"
