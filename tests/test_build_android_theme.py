"""Android 双主题生成器测试（design/tokens.json → Compose ui/theme）。

覆盖六件事：
1. 生成物与令牌逐字节一致（--check 返回 0）；
2. 生成幂等：同一令牌生成两次字节一致，且与仓库内生成物一致；
3. Color.kt 的令牌常量与 tokens.json 一一对应（无多、无少、无手写色值）；
4. Type.kt / Shape.kt 的字号、行高、圆角来自令牌；
5. 禁用 dynamicColor，Theme.kt/Type.kt/Shape.kt 无字面色值；
6. ThemeMode 三态切换存在；手改生成物或令牌缺字段时 --check 返回非 0。
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKENS_PATH = ROOT / "design" / "tokens.json"
SCRIPT = ROOT / "scripts" / "build_android_theme.py"
THEME_DIR = ROOT / "android/app/src/main/java/com/scope/scanner/ui/theme"
GENERATED = ("Color.kt", "Type.kt", "Shape.kt", "Theme.kt")


def _load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("build_android_theme", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator() -> Any:
    return _load_generator()


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _copy_tokens_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "design").mkdir(parents=True)
    shutil.copy(TOKENS_PATH, repo / "design" / "tokens.json")
    return repo


def _token_objects(color_kt: str) -> dict[str, dict[str, str]]:
    """解析 Color.kt 里的 ScopeDarkTokens / ScopeLightTokens 对象。"""
    objects: dict[str, dict[str, str]] = {}
    pattern = re.compile(r"internal object Scope(Dark|Light)Tokens \{(.*?)\n\}", re.S)
    for match in pattern.finditer(color_kt):
        theme = match.group(1).lower()
        values = dict(re.findall(r"val (\w+) = Color\((0x[0-9A-F]{8})\)", match.group(2)))
        objects[theme] = values
    return objects


def test_generated_files_are_up_to_date() -> None:
    result = _run("--check")
    assert result.returncode == 0, result.stderr


def test_generation_is_idempotent(tmp_path: Path, generator: Any) -> None:
    repo = _copy_tokens_repo(tmp_path)
    tokens = generator.load_tokens(repo)
    outputs = generator.build_outputs(tokens)
    generator.write_outputs(repo, outputs)
    first = {name: (repo / generator.THEME_DIR_RELATIVE / name).read_bytes() for name in GENERATED}
    generator.write_outputs(repo, outputs)
    second = {name: (repo / generator.THEME_DIR_RELATIVE / name).read_bytes() for name in GENERATED}
    assert first == second, "两次生成结果不一致（幂等性破坏）"
    for name in GENERATED:
        assert (THEME_DIR / name).read_bytes() == first[name], f"{name} 与仓库内生成物不一致"


def test_color_constants_match_tokens(generator: Any) -> None:
    tokens = generator.load_tokens(ROOT)
    color_kt = (THEME_DIR / "Color.kt").read_text(encoding="utf-8")
    actual = _token_objects(color_kt)
    assert set(actual) == {"dark", "light"}

    for theme in ("dark", "light"):
        expected = {
            generator.camel(path): value
            for path, value in generator._flatten_theme_colors(tokens, theme).items()
        }
        assert actual[theme] == expected, f"{theme} 主题的 Color.kt 常量与 tokens.json 不一致"


def test_palette_covers_every_mapped_field(generator: Any) -> None:
    color_kt = (THEME_DIR / "Color.kt").read_text(encoding="utf-8")
    for field, _ in generator.PALETTE_MAPPING:
        assert re.search(rf"val {field}: Color,", color_kt), f"ScopePalette 缺少字段 {field}"
    # 每个主题都实例化全部字段
    for suffix in ("Dark", "Light"):
        block = re.search(
            rf"internal val Scope{suffix}Palette: ScopePalette = ScopePalette\((.*?)\n\)",
            color_kt,
            re.S,
        )
        assert block, f"缺少 Scope{suffix}Palette"
        for field, _ in generator.PALETTE_MAPPING:
            assert f"{field} = " in block.group(1)


def test_typography_and_shapes_match_tokens(generator: Any) -> None:
    tokens = generator.load_tokens(ROOT)
    font = tokens["font"]
    type_kt = (THEME_DIR / "Type.kt").read_text(encoding="utf-8")
    for _, style_key, weight_key in generator.TYPE_MAPPING:
        assert f"fontSize = {font[style_key]}.sp" in type_kt
        assert f"lineHeight = {font['line_height'][style_key]}.sp" in type_kt
        assert f"fontWeight = FontWeight({font['weight'][weight_key]})" in type_kt

    shape_kt = (THEME_DIR / "Shape.kt").read_text(encoding="utf-8")
    for _, key in generator.SHAPE_MAPPING:
        assert f"RoundedCornerShape({tokens['radius'][key]}.dp)" in shape_kt


def test_dynamic_color_is_disabled() -> None:
    for name in GENERATED:
        text = (THEME_DIR / name).read_text(encoding="utf-8")
        assert "dynamicDarkColorScheme(" not in text
        assert "dynamicLightColorScheme(" not in text
    color_kt = (THEME_DIR / "Color.kt").read_text(encoding="utf-8")
    assert "darkColorScheme(" in color_kt
    assert "lightColorScheme(" in color_kt


def test_non_color_sources_have_no_literal_colors() -> None:
    for name in ("Theme.kt", "Type.kt", "Shape.kt"):
        text = (THEME_DIR / name).read_text(encoding="utf-8")
        assert "Color(0x" not in text, f"{name} 不应出现字面色值"
        assert re.search(r"#[0-9a-fA-F]{6}\b", text) is None, f"{name} 不应出现 #rrggbb"


def test_theme_mode_switch_contract() -> None:
    text = (THEME_DIR / "Theme.kt").read_text(encoding="utf-8")
    for token in (
        "ThemeMode.SYSTEM",
        "ThemeMode.LIGHT",
        "ThemeMode.DARK",
        "isSystemInDarkTheme()",
        "resolveDarkTheme",
        "ScopeDarkColorScheme",
        "ScopeLightColorScheme",
        "MaterialTheme(",
    ):
        assert token in text, f"Theme.kt 缺少 {token}"


def test_check_rejects_hand_edit(tmp_path: Path) -> None:
    repo = _copy_tokens_repo(tmp_path)
    assert _run("--root", str(repo)).returncode == 0
    color_kt = repo / "android/app/src/main/java/com/scope/scanner/ui/theme/Color.kt"
    color_kt.write_text(color_kt.read_text(encoding="utf-8") + "\n// hand edit\n", encoding="utf-8")
    result = _run("--check", "--root", str(repo))
    assert result.returncode == 1
    assert "Color.kt" in result.stderr


def test_missing_token_returns_2(tmp_path: Path) -> None:
    tokens = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
    del tokens["themes"]["dark"]["accent"]["base"]
    repo = tmp_path / "repo"
    (repo / "design").mkdir(parents=True)
    (repo / "design" / "tokens.json").write_text(
        json.dumps(tokens, ensure_ascii=False), encoding="utf-8"
    )
    result = _run("--check", "--root", str(repo))
    assert result.returncode == 2
    assert "令牌" in result.stderr


def test_tokens_version_in_header(generator: Any) -> None:
    tokens = generator.load_tokens(ROOT)
    version = tokens["meta"]["version"]
    for name in GENERATED:
        assert f"design/tokens.json（v{version}）" in (THEME_DIR / name).read_text(encoding="utf-8")
