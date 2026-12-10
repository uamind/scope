"""SCOPE Android 双主题生成器：design/tokens.json → Compose 主题源码。

用法：
    uv run python scripts/build_android_theme.py            # 生成 ui/theme 下 4 个 Kotlin 文件
    uv run python scripts/build_android_theme.py --check    # 只校验：与令牌逐字节一致才返回 0
    uv run python scripts/build_android_theme.py --root DIR # 指定仓库根目录（测试用）

设计约束：
- 唯一来源 design/tokens.json；生成物禁止手改，手改会被 --check 拦下；
- 禁用 dynamicColor：不生成 dynamicDarkColorScheme / dynamicLightColorScheme；
- 颜色只出现在 Color.kt 的令牌常量里，Theme.kt / Type.kt / Shape.kt 不出现字面色值；
- 输出固定 UTF-8 + LF，不含时间戳与绝对路径，保证幂等、可 --check 逐字节复现。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

#: 脚本位于 scripts/，仓库根目录默认取上一层。
PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: 令牌文件（相对仓库根目录）。
TOKENS_RELATIVE = Path("design/tokens.json")

#: 生成物目录（相对仓库根目录）。
THEME_DIR_RELATIVE = Path("android/app/src/main/java/com/scope/scanner/ui/theme")

#: 主题色令牌组；顺序即生成顺序，保证输出稳定。
COLOR_GROUPS: tuple[str, ...] = (
    "bg",
    "border",
    "text",
    "accent",
    "status",
    "status_soft",
    "status_strong",
    "table",
    "scrollbar",
)

GROUP_LABELS: dict[str, str] = {
    "bg": "背景",
    "border": "描边",
    "text": "文本",
    "accent": "主色",
    "status": "状态色",
    "status_soft": "状态底色",
    "status_strong": "状态强调色",
    "table": "表格",
    "scrollbar": "滚动条",
}

THEME_NAMES: tuple[str, ...] = ("dark", "light")
THEME_LABELS: dict[str, str] = {"dark": "深色", "light": "浅色"}
THEME_SUFFIX: dict[str, str] = {"dark": "Dark", "light": "Light"}

#: 合法色值：#rrggbb 或 #rrggbbaa（CSS 顺序，生成时转成 0xAARRGGBB）。
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

#: Material 3 ColorScheme 映射：Kotlin 参数 → 令牌路径（计划书 §7.3 + 扩展槽位）。
SCHEME_MAPPING: tuple[tuple[str, str], ...] = (
    ("primary", "accent.base"),
    ("onPrimary", "accent.on"),
    ("primaryContainer", "accent.soft"),
    ("onPrimaryContainer", "text.primary"),
    ("inversePrimary", "accent.hover"),
    ("secondary", "accent.pressed"),
    ("onSecondary", "accent.on"),
    ("secondaryContainer", "status_soft.neutral"),
    ("onSecondaryContainer", "text.primary"),
    ("tertiary", "status.info"),
    ("onTertiary", "accent.on"),
    ("tertiaryContainer", "status_soft.info"),
    ("onTertiaryContainer", "status.info"),
    ("background", "bg.base"),
    ("onBackground", "text.primary"),
    ("surface", "bg.surface"),
    ("onSurface", "text.primary"),
    ("surfaceVariant", "bg.elevated"),
    ("onSurfaceVariant", "text.muted"),
    ("surfaceTint", "accent.base"),
    ("inverseSurface", "text.primary"),
    ("inverseOnSurface", "bg.base"),
    ("error", "status.danger"),
    ("onError", "accent.on"),
    ("errorContainer", "status_soft.danger"),
    ("onErrorContainer", "status.danger"),
    ("outline", "border.strong"),
    ("outlineVariant", "border.subtle"),
    ("scrim", "bg.overlay"),
    ("surfaceBright", "bg.elevated"),
    ("surfaceDim", "bg.base"),
    ("surfaceContainerLowest", "bg.base"),
    ("surfaceContainerLow", "bg.surface"),
    ("surfaceContainer", "bg.elevated"),
    ("surfaceContainerHigh", "bg.input"),
    ("surfaceContainerHighest", "bg.hover"),
)

#: Material ColorScheme 覆盖不到的语义令牌：ScopePalette 字段 → 令牌路径。
PALETTE_MAPPING: tuple[tuple[str, str], ...] = (
    ("success", "status.success"),
    ("warning", "status.warning"),
    ("danger", "status.danger"),
    ("info", "status.info"),
    ("neutral", "status.neutral"),
    ("successSoft", "status_soft.success"),
    ("warningSoft", "status_soft.warning"),
    ("dangerSoft", "status_soft.danger"),
    ("infoSoft", "status_soft.info"),
    ("neutralSoft", "status_soft.neutral"),
    ("successStrong", "status_strong.success"),
    ("dangerStrong", "status_strong.danger"),
    ("appBackground", "bg.base"),
    ("panelBackground", "bg.surface"),
    ("panelElevated", "bg.elevated"),
    ("inputBackground", "bg.input"),
    ("rowHover", "bg.hover"),
    ("divider", "border.subtle"),
    ("dividerStrong", "border.strong"),
    ("focusRing", "border.focus"),
    ("textDefault", "text.primary"),
    ("textWeak", "text.muted"),
    ("textFaint", "text.subtle"),
    ("tableRowAlt", "table.row_alt"),
    ("tableRowSelected", "table.row_selected"),
    ("tableGrid", "table.grid"),
    ("scrollbarThumb", "scrollbar.thumb"),
)

#: 字体令牌 → Material 槽位（字号 / 行高取令牌，字重取令牌 weight 组）。
TYPE_MAPPING: tuple[tuple[str, str, str], ...] = (
    ("labelSmall", "caption", "regular"),
    ("bodyMedium", "body", "regular"),
    ("titleMedium", "title", "semibold"),
    ("displaySmall", "display", "bold"),
)

#: 圆角令牌 → Material Shapes 槽位。
SHAPE_MAPPING: tuple[tuple[str, str], ...] = (
    ("extraSmall", "sm"),
    ("small", "sm"),
    ("medium", "md"),
    ("large", "lg"),
    ("extraLarge", "lg"),
)


class ThemeTokenError(RuntimeError):
    """令牌结构不满足生成器契约。"""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ThemeTokenError(f"design/tokens.json 存在重复键：{key}")
        result[key] = value
    return result


def load_tokens(root: str | Path = PROJECT_ROOT) -> dict[str, Any]:
    """读取并校验 design/tokens.json。"""
    path = Path(root) / TOKENS_RELATIVE
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ThemeTokenError(f"无法读取令牌文件 {path}：{exc}") from exc
    try:
        tokens = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ThemeTokenError(f"design/tokens.json 不是合法 JSON：{exc}") from exc
    if not isinstance(tokens, dict):
        raise ThemeTokenError("design/tokens.json 顶层必须是对象")
    return tokens


def _theme_tokens(tokens: dict[str, Any], theme: str) -> dict[str, Any]:
    themes = tokens.get("themes")
    if not isinstance(themes, dict) or theme not in themes:
        raise ThemeTokenError(f"令牌缺少 themes.{theme}")
    node = themes[theme]
    if not isinstance(node, dict):
        raise ThemeTokenError(f"themes.{theme} 必须是对象")
    return node


def _lookup(theme: dict[str, Any], dotted: str) -> Any:
    node: Any = theme
    for key in dotted.split("."):
        if not isinstance(node, dict) or key not in node:
            raise ThemeTokenError(f"令牌缺少字段 themes.*.{dotted}")
        node = node[key]
    return node


def argb(hex_value: str) -> str:
    """CSS 色值 → Kotlin 0xAARRGGBB 字面量（不含 0x 前缀的大小写规范化）。"""
    if not isinstance(hex_value, str) or not HEX_RE.match(hex_value):
        raise ThemeTokenError(f"非法色值：{hex_value!r}（要求 #rrggbb 或 #rrggbbaa）")
    digits = hex_value.removeprefix("#").upper()
    if len(digits) == 6:
        return f"0xFF{digits}"
    return f"0x{digits[6:8]}{digits[0:6]}"


def camel(path: str) -> str:
    """令牌路径 → Kotlin 属性名：status_soft.success → statusSoftSuccess。"""
    parts = re.split(r"[._]", path)
    head, *rest = parts
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _header(title: str, description: str, version: str) -> str:
    return (
        "/*\n"
        f" * SCOPE 双主题 · {title} —— 自动生成，请勿手改。\n"
        f" * 唯一来源：design/tokens.json（v{version}）\n"
        " * 生成器：uv run python scripts/build_android_theme.py\n"
        f" * {description}\n"
        " */\n"
    )


def _flatten_theme_colors(tokens: dict[str, Any], theme_name: str) -> dict[str, str]:
    """按固定组顺序展开主题色令牌：路径 → 0xAARRGGBB。"""
    theme = _theme_tokens(tokens, theme_name)
    flattened: dict[str, str] = {}
    for group in COLOR_GROUPS:
        node = theme.get(group)
        if not isinstance(node, dict) or not node:
            raise ThemeTokenError(f"令牌缺少 themes.{theme_name}.{group}")
        for field, value in node.items():
            flattened[f"{group}.{field}"] = argb(value)
    return flattened


def _require_mappings(tokens: dict[str, Any]) -> None:
    for theme_name in THEME_NAMES:
        theme = _theme_tokens(tokens, theme_name)
        for _, path in SCHEME_MAPPING:
            _lookup(theme, path)
        for _, path in PALETTE_MAPPING:
            _lookup(theme, path)

    radius = tokens.get("radius")
    if not isinstance(radius, dict):
        raise ThemeTokenError("令牌缺少 radius 组")
    for _, key in SHAPE_MAPPING:
        if key not in radius:
            raise ThemeTokenError(f"令牌缺少 radius.{key}")

    font = tokens.get("font")
    if not isinstance(font, dict):
        raise ThemeTokenError("令牌缺少 font 组")
    for _, style_key, weight_key in TYPE_MAPPING:
        if style_key not in font:
            raise ThemeTokenError(f"令牌缺少 font.{style_key}")
        weight = font.get("weight")
        if not isinstance(weight, dict) or weight_key not in weight:
            raise ThemeTokenError(f"令牌缺少 font.weight.{weight_key}")
        line_height = font.get("line_height")
        if not isinstance(line_height, dict) or style_key not in line_height:
            raise ThemeTokenError(f"令牌缺少 font.line_height.{style_key}")


def render_color_kt(tokens: dict[str, Any]) -> str:
    version = str(tokens.get("meta", {}).get("version", "unknown"))
    colors = {theme: _flatten_theme_colors(tokens, theme) for theme in THEME_NAMES}

    lines: list[str] = [
        _header(
            "Color",
            "覆盖 Material 3 ColorScheme（深/浅）与品牌状态色 ScopePalette；禁用 dynamicColor。",
            version,
        ),
        "package com.scope.scanner.ui.theme",
        "",
        "import androidx.compose.material3.ColorScheme",
        "import androidx.compose.material3.darkColorScheme",
        "import androidx.compose.material3.lightColorScheme",
        "import androidx.compose.runtime.Immutable",
        "import androidx.compose.ui.graphics.Color",
        "",
    ]

    for theme in THEME_NAMES:
        label = THEME_LABELS[theme]
        suffix = THEME_SUFFIX[theme]
        lines.append(f"/** {label}主题原始令牌（themes.{theme}）。 */")
        lines.append(f"internal object Scope{suffix}Tokens {{")
        for group in COLOR_GROUPS:
            lines.append(f"    // {GROUP_LABELS[group]}（{group}）")
            for path, value in colors[theme].items():
                if not path.startswith(f"{group}."):
                    continue
                lines.append(f"    val {camel(path)} = Color({value})")
            lines.append("")
        if lines[-1] == "":
            lines.pop()
        lines.append("}")
        lines.append("")

    lines.extend(
        [
            "/** Material ColorScheme 覆盖不到的语义令牌：状态色、表格、滚动条、文本层级。 */",
            "@Immutable",
            "internal data class ScopePalette(",
        ]
    )
    for field, _ in PALETTE_MAPPING:
        lines.append(f"    val {field}: Color,")
    lines.append(")")
    lines.append("")

    for theme in THEME_NAMES:
        suffix = THEME_SUFFIX[theme]
        label = THEME_LABELS[theme]
        factory = "darkColorScheme" if theme == "dark" else "lightColorScheme"
        lines.append(f"/** {label}主题 Material 3 ColorScheme（令牌映射见设计计划书 §7.3）。 */")
        lines.append('@Suppress("DEPRECATION")')
        lines.append(f"internal val Scope{suffix}ColorScheme: ColorScheme = {factory}(")
        for param, path in SCHEME_MAPPING:
            lines.append(f"    {param} = Scope{suffix}Tokens.{camel(path)},")
        lines.append(")")
        lines.append("")

        lines.append(f"/** {label}主题品牌令牌（ScopePalette）。 */")
        lines.append(f"internal val Scope{suffix}Palette: ScopePalette = ScopePalette(")
        for field, path in PALETTE_MAPPING:
            lines.append(f"    {field} = Scope{suffix}Tokens.{camel(path)},")
        lines.append(")")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_type_kt(tokens: dict[str, Any]) -> str:
    version = str(tokens.get("meta", {}).get("version", "unknown"))
    font = tokens["font"]
    weight = font["weight"]
    line_height = font["line_height"]

    lines: list[str] = [
        _header(
            "Type",
            "字号 / 行高 / 字重全部来自令牌 font 组；Android 交回系统 sans 字体。",
            version,
        ),
        "package com.scope.scanner.ui.theme",
        "",
        "import androidx.compose.material3.Typography",
        "import androidx.compose.ui.text.TextStyle",
        "import androidx.compose.ui.text.font.FontFamily",
        "import androidx.compose.ui.text.font.FontWeight",
        "import androidx.compose.ui.unit.sp",
        "",
        "/** 令牌 font.numeric_variant = tabular-nums 对应的字体特性（数字等宽）。 */",
        'private const val TABULAR_NUMS = "tnum"',
        "",
        "/** 令牌字体栈是桌面字体列表；Android 交给系统 sans，跟随系统 CJK 字体。 */",
        "internal val ScopeSansFontFamily = FontFamily.SansSerif",
        "",
        "/** 等宽字体：UA 摘要、数据版本号等技术信息。 */",
        "internal val ScopeMonoFontFamily = FontFamily.Monospace",
        "",
        "/**",
        " * Material 3 字体映射（令牌 → 槽位）：",
    ]
    for slot, style_key, weight_key in TYPE_MAPPING:
        lines.append(
            f" * - {style_key} {font[style_key]}/{line_height[style_key]}"
            f" → {slot}（weight {weight[weight_key]}）"
        )
    lines.extend(
        [
            " */",
            "internal val ScopeTypography = Typography(",
        ]
    )
    for slot, style_key, weight_key in TYPE_MAPPING:
        lines.extend(
            [
                f"    {slot} = TextStyle(",
                "        fontFamily = ScopeSansFontFamily,",
                f"        fontWeight = FontWeight({weight[weight_key]}),",
                f"        fontSize = {font[style_key]}.sp,",
                f"        lineHeight = {line_height[style_key]}.sp,",
                "        fontFeatureSettings = TABULAR_NUMS,",
                "    ),",
            ]
        )
    lines.extend([")", ""])
    return "\n".join(lines).rstrip() + "\n"


def render_shape_kt(tokens: dict[str, Any]) -> str:
    version = str(tokens.get("meta", {}).get("version", "unknown"))
    radius = tokens["radius"]
    lines: list[str] = [
        _header(
            "Shape",
            "圆角全部来自令牌 radius 组：sm/md/lg。",
            version,
        ),
        "package com.scope.scanner.ui.theme",
        "",
        "import androidx.compose.foundation.shape.RoundedCornerShape",
        "import androidx.compose.material3.Shapes",
        "import androidx.compose.ui.unit.dp",
        "",
        "/** Material 3 Shapes 映射：extraSmall/small=radius.sm，"
        "medium=radius.md，large/extraLarge=radius.lg。 */",
        "internal val ScopeShapes = Shapes(",
    ]
    for slot, key in SHAPE_MAPPING:
        lines.append(f"    {slot} = RoundedCornerShape({radius[key]}.dp),")
    lines.extend([")", ""])
    return "\n".join(lines).rstrip() + "\n"


THEME_KT_TEMPLATE = '''/*
 * SCOPE 双主题 · Theme —— 自动生成，请勿手改。
 * 唯一来源：design/tokens.json（v@VERSION@）
 * 生成器：uv run python scripts/build_android_theme.py
 * 主题入口：跟随系统 / 浅色 / 深色；禁用 dynamicColor，切换只重组合不重建 Activity。
 */
package com.scope.scanner.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.staticCompositionLocalOf
import com.scope.scanner.data.ThemeMode

/** 当前主题的品牌令牌；由 [ScopeTheme] 提供，UI 通过 [ScopeColors] 读取。 */
internal val LocalScopePalette = staticCompositionLocalOf { ScopeLightPalette }

/**
 * 主题模式 + 系统深色状态 → 是否使用深色主题。
 *
 * 单独抽成纯函数，便于 JVM 单测覆盖 ThemeMode 的三个分支（不依赖 Compose 运行时）。
 */
internal fun resolveDarkTheme(themeMode: ThemeMode, systemInDarkTheme: Boolean): Boolean =
    when (themeMode) {
        ThemeMode.SYSTEM -> systemInDarkTheme
        ThemeMode.LIGHT -> false
        ThemeMode.DARK -> true
    }

/**
 * SCOPE 双主题入口。
 *
 * - 颜色 100% 来自 design/tokens.json 生成的 ColorScheme，不使用 dynamicColor；
 * - 切换 [themeMode] 只触发重组合，不重建 Activity、无闪屏；
 * - 品牌状态色通过 [ScopeColors] 读取（Material ColorScheme 之外的令牌）。
 */
@Composable
fun ScopeTheme(
    themeMode: ThemeMode = ThemeMode.Default,
    content: @Composable () -> Unit,
) {
    val darkTheme = resolveDarkTheme(themeMode, isSystemInDarkTheme())
    val colorScheme = if (darkTheme) ScopeDarkColorScheme else ScopeLightColorScheme
    val palette = if (darkTheme) ScopeDarkPalette else ScopeLightPalette
    CompositionLocalProvider(LocalScopePalette provides palette) {
        MaterialTheme(
            colorScheme = colorScheme,
            typography = ScopeTypography,
            shapes = ScopeShapes,
            content = content,
        )
    }
}

/** 在 Composable 中读取品牌令牌：ScopeColors.palette.success。 */
internal object ScopeColors {
    val palette: ScopePalette
        @Composable
        @ReadOnlyComposable
        get() = LocalScopePalette.current
}
'''


def render_theme_kt(tokens: dict[str, Any]) -> str:
    version = str(tokens.get("meta", {}).get("version", "unknown"))
    return THEME_KT_TEMPLATE.replace("@VERSION@", version)


def build_outputs(tokens: dict[str, Any]) -> dict[Path, str]:
    """令牌 → 生成物（相对路径 → 文本）。"""
    _require_mappings(tokens)
    return {
        THEME_DIR_RELATIVE / "Color.kt": render_color_kt(tokens),
        THEME_DIR_RELATIVE / "Type.kt": render_type_kt(tokens),
        THEME_DIR_RELATIVE / "Shape.kt": render_shape_kt(tokens),
        THEME_DIR_RELATIVE / "Theme.kt": render_theme_kt(tokens),
    }


def write_outputs(root: str | Path, outputs: dict[Path, str]) -> list[Path]:
    written: list[Path] = []
    base = Path(root)
    for relative_path, content in outputs.items():
        target = base / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written.append(relative_path)
    return written


def _first_difference(current: str, expected: str) -> str:
    current_lines = current.splitlines()
    expected_lines = expected.splitlines()
    for index, (current_line, expected_line) in enumerate(zip(current_lines, expected_lines), 1):
        if current_line != expected_line:
            return f"第 {index} 行：期望 {expected_line!r}，实际 {current_line!r}"
    if len(current_lines) != len(expected_lines):
        return f"行数不一致：期望 {len(expected_lines)} 行，实际 {len(current_lines)} 行"
    return "内容一致但字节不同（检查换行符 / 编码）"


def check_outputs(root: str | Path, outputs: dict[Path, str]) -> list[str]:
    problems: list[str] = []
    base = Path(root)
    for relative_path, expected in outputs.items():
        target = base / relative_path
        if not target.exists():
            problems.append(f"{relative_path} 不存在")
            continue
        current = target.read_text(encoding="utf-8")
        if current != expected:
            problems.append(f"{relative_path} 与令牌不一致（{_first_difference(current, expected)}）")
    return problems


def main(argv: list[str] | None = None) -> int:
    """命令行入口：默认生成，--check 只校验。"""
    parser = argparse.ArgumentParser(
        description="SCOPE Android 双主题生成器（design/tokens.json → Compose ui/theme）"
    )
    parser.add_argument("--check", action="store_true", help="只校验生成物是否与令牌逐字节一致")
    parser.add_argument("--root", default=None, help="仓库根目录（默认脚本所在仓库）")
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
                "校验失败：以下生成物与 design/tokens.json 不一致，"
                "请运行 scripts/build_android_theme.py",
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
