"""T8 · 视觉一致性与可访问性基线校验（颜色来源 + WCAG 对比度）。

三件事：

1. **颜色来源**：解析 js/style_dark.qss、js/style_light.qss、ui_web/app.css 里的字面颜色，
   逐个比对 design/tokens.json —— 只允许该主题的令牌颜色，外加中性灰（r=g=b）；
   函数式颜色（rgb() / hsl() / color-mix()）与颜色关键字（white / black / …）一律判违规，
   因为它们绕过了「令牌是唯一颜色来源」这一约束。
2. **对比度**：按 WCAG 2.1 相对亮度公式计算令牌组合的对比度。正文 ≥4.5:1、
   按钮与焦点控件 ≥3.0:1 是门禁；次级文本（muted / subtle）与徽章只记录不门禁，
   因为前者是 WCAG 允许的弱化文本、后者是 11px 徽章。
3. **已知偏差**：docs/design/a11y-report.md 里用 HTML 注释 a11y-deviation: <pair_id>
   声明的偏差视为「报告中已列明」，默认不判失败；--strict 时仍然失败，方便修完后收紧。
   声明了却已不再失败的偏差记为 stale（只告警），拼错的偏差 id 记违规（防止笔误掩盖回归）。

用法：

    uv run python scripts/check_visual_tokens.py               # 人类可读报告
    uv run python scripts/check_visual_tokens.py --json        # 机读报告（测试用）
    uv run python scripts/check_visual_tokens.py --markdown    # 生成 a11y-report.md 的自动区块
    uv run python scripts/check_visual_tokens.py --strict      # 已知偏差也算失败
    uv run python scripts/check_visual_tokens.py --root DIR    # 校验另一份工作树（测试用）

退出码：0 通过；1 违规（或 --strict 下的已知偏差）；2 输入缺失 / 令牌结构错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
# 允许 python scripts/xxx.py 直接运行，也允许测试按文件路径加载后 import
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import build_theme  # 令牌读取与别名解析复用 T1 生成器，避免两套实现漂移

THEMES: tuple[str, ...] = ("dark", "light")
THEME_LABELS: dict[str, str] = {"dark": "深色", "light": "浅色"}

#: (相对路径, 主题（None = 两套主题共用）, 人读名称)
StyleFileSpec = tuple[str, str | None, str]
STYLE_FILES: tuple[StyleFileSpec, ...] = (
    ("js/style_dark.qss", "dark", "桌面深色 QSS"),
    ("js/style_light.qss", "light", "桌面浅色 QSS"),
    ("ui_web/app.css", None, "Web 组件样式"),
)

A11Y_REPORT_REL = Path("docs/design/a11y-report.md")
BLOCK_BEGIN = "<!-- BEGIN:check_visual_tokens -->"
BLOCK_END = "<!-- END:check_visual_tokens -->"
BACKTICK = chr(96)

COMMENT_PATTERN = re.compile(r"/\*.*?\*/", re.DOTALL)
# 选择器里的 QLabel#emptyState 不算颜色：'#' 前面是标识符字符时跳过
HEX_PATTERN = re.compile(r"(?<![\w-])#([0-9a-fA-F]{3,8})\b")
FUNCTION_COLOR_PATTERN = re.compile(
    r"(?<![-\w])(rgba?|hsla?|color-mix)\s*\(", re.IGNORECASE
)
NAMED_COLOR_PATTERN = re.compile(
    r"(?<![-\w])"
    r"(white|black|red|green|blue|gray|grey|silver|maroon|navy|teal|olive|purple|"
    r"fuchsia|aqua|yellow|lime|orange)"
    r"(?![-\w])",
    re.IGNORECASE,
)
DEVIATION_PATTERN = re.compile(r"<!--\s*a11y-deviation:\s*([A-Za-z0-9_.@-]+)\s*-->")

BODY_THRESHOLD = 4.5
CONTROL_THRESHOLD = 3.0
EVIDENCE_EPSILON = 1e-9

KIND_LABELS: dict[str, str] = {
    "body": "正文",
    "button": "按钮",
    "ui": "控件 / 焦点",
    "advisory": "建议项",
}
GATED_KINDS: tuple[str, ...] = ("body", "button", "ui")


# ---------------------------------------------------------------------------
# 颜色解析
# ---------------------------------------------------------------------------
def strip_comments(text: str) -> str:
    """把注释块替换成等长空白：保留换行，行号不漂移。"""

    def _blank(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    return COMMENT_PATTERN.sub(_blank, text)


def expand_hex(digits: str) -> str:
    """#abc / #abcd 展开成 #aabbcc / #aabbccdd，其余原样小写。"""
    value = digits.lower()
    if len(value) in (3, 4):
        value = "".join(char * 2 for char in value)
    return "#" + value


def is_neutral(color: str) -> bool:
    """中性灰白黑（r=g=b）不占语义令牌位，允许直接写在样式里。"""
    digits = color.lstrip("#")[:6]
    return digits[0:2] == digits[2:4] == digits[4:6]


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def token_colors(tokens: dict[str, Any], theme: str) -> set[str]:
    """某主题下全部颜色令牌（别名已解析成具体值）。"""
    resolved = build_theme.resolved_variables(tokens, theme)
    return {value.lower() for value in resolved.values() if value.startswith("#")}


# ---------------------------------------------------------------------------
# 对比度（WCAG 2.1）
# ---------------------------------------------------------------------------
def relative_luminance(color: str) -> float:
    """相对亮度；8 位 hex 只取前 6 位（alpha 不参与亮度计算）。"""
    digits = color.lstrip("#")
    if len(digits) == 8:
        digits = digits[:6]
    channels: list[float] = []
    for index in (0, 2, 4):
        raw = int(digits[index : index + 2], 16) / 255
        channels.append(raw / 12.92 if raw <= 0.03928 else ((raw + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(foreground: str, background: str) -> float:
    first, second = relative_luminance(foreground), relative_luminance(background)
    lighter, darker = (first, second) if first >= second else (second, first)
    return (lighter + 0.05) / (darker + 0.05)


@dataclass(frozen=True)
class ContrastPair:
    """一条对比度检查项：某主题下 fg 令牌叠在 bg 令牌上的实际组合。"""

    theme: str
    kind: str
    pair_id: str
    label: str
    fg: str
    bg: str
    threshold: float


#: 正文可能出现的地面（页面 / 面板 / 卡片 / 输入 / 表格各行）
BODY_SURFACES: tuple[tuple[str, str], ...] = (
    ("bg.base", "页面底色"),
    ("bg.surface", "面板 / 侧栏 / 顶栏"),
    ("bg.elevated", "卡片 / 浮层"),
    ("bg.input", "输入框"),
    ("bg.hover", "悬停行"),
    ("bg.active", "激活 / 按下"),
    ("table.header", "表头底"),
    ("table.row", "表格行"),
    ("table.row_alt", "斑马纹行"),
    ("table.row_selected", "选中行"),
)

#: (pair 短名, 前景令牌, 背景令牌, 人读说明)
BUTTON_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("button.primary", "accent.on", "accent.base", "主按钮 primary"),
    ("button.primary-hover", "accent.on", "accent.hover", "主按钮 hover"),
    ("button.primary-pressed", "accent.on", "accent.pressed", "主按钮 pressed"),
    ("button.secondary", "text.primary", "bg.elevated", "次级按钮 secondary"),
    ("button.danger", "text.inverse", "semantic.fail", "危险按钮 danger"),
)

UI_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("ui.focus-page", "border.focus", "bg.base", "焦点描边 @ 页面底"),
    ("ui.focus-panel", "border.focus", "bg.surface", "焦点描边 @ 面板底"),
    ("ui.progress", "accent.base", "bg.active", "进度条 / 轨道"),
)

ADVISORY_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("advisory.muted-page", "text.muted", "bg.base", "次级文本 @ 页面底"),
    ("advisory.muted-surface", "text.muted", "bg.surface", "次级文本 @ 面板底"),
    ("advisory.muted-elevated", "text.muted", "bg.elevated", "次级文本 @ 卡片底"),
    ("advisory.muted-header", "text.muted", "table.header", "表头文本"),
    ("advisory.faint-page", "text.subtle", "bg.base", "占位符 / 禁用文字"),
    ("advisory.faint-input", "text.subtle", "bg.input", "输入占位符"),
    ("advisory.badge-ok", "semantic.ok", "status_soft.success", "ok 徽章"),
    ("advisory.badge-run", "status.info", "status_soft.info", "run 徽章"),
    ("advisory.badge-fail", "semantic.fail", "status_soft.danger", "fail 徽章"),
    ("advisory.badge-wait", "text.muted", "status_soft.neutral", "wait 徽章"),
)


def build_pairs() -> list[ContrastPair]:
    """构造全部对比度检查项（主题 × 组合），顺序固定便于逐行 diff。"""
    pairs: list[ContrastPair] = []
    for theme in THEMES:
        for surface, note in BODY_SURFACES:
            pairs.append(
                ContrastPair(
                    theme=theme,
                    kind="body",
                    pair_id=f"{theme}.body.text.primary@{surface}",
                    label=f"正文 @ {note}",
                    fg="text.primary",
                    bg=surface,
                    threshold=BODY_THRESHOLD,
                )
            )
        for slug, fg, bg, label in BUTTON_ROWS:
            pairs.append(
                ContrastPair(
                    theme=theme,
                    kind="button",
                    pair_id=f"{theme}.{slug}",
                    label=label,
                    fg=fg,
                    bg=bg,
                    threshold=CONTROL_THRESHOLD,
                )
            )
        for slug, fg, bg, label in UI_ROWS:
            pairs.append(
                ContrastPair(
                    theme=theme,
                    kind="ui",
                    pair_id=f"{theme}.{slug}",
                    label=label,
                    fg=fg,
                    bg=bg,
                    threshold=CONTROL_THRESHOLD,
                )
            )
        for slug, fg, bg, label in ADVISORY_ROWS:
            pairs.append(
                ContrastPair(
                    theme=theme,
                    kind="advisory",
                    pair_id=f"{theme}.{slug}",
                    label=label,
                    fg=fg,
                    bg=bg,
                    threshold=BODY_THRESHOLD,
                )
            )
    return pairs


@dataclass
class PairResult:
    pair: ContrastPair
    fg_color: str
    bg_color: str
    ratio: float
    status: str  # pass | deviation | fail

    @property
    def rounded(self) -> float:
        return round(self.ratio, 2)


def evaluate_pair(
    pair: ContrastPair, values: dict[str, str], declared: Iterable[str]
) -> PairResult:
    fg_color = values.get(pair.fg, "")
    bg_color = values.get(pair.bg, "")
    if not fg_color.startswith("#") or not bg_color.startswith("#"):
        raise build_theme.ThemeTokenError(
            f"对比度检查项 {pair.pair_id} 引用了非颜色令牌：{pair.fg} / {pair.bg}"
        )
    ratio = contrast_ratio(fg_color, bg_color)
    failed = ratio + EVIDENCE_EPSILON < pair.threshold
    if not failed:
        status = "pass"
    elif pair.kind == "advisory":
        # 建议项低于阈值只记录（WCAG 允许弱化文本，11px 徽章另行评审），不参与门禁
        status = "note"
    elif pair.pair_id in set(declared):
        status = "deviation"
    else:
        status = "fail"
    return PairResult(pair=pair, fg_color=fg_color, bg_color=bg_color, ratio=ratio, status=status)


# ---------------------------------------------------------------------------
# 文件扫描
# ---------------------------------------------------------------------------
@dataclass
class FileScan:
    rel: str
    theme: str | None
    label: str
    colors: list[tuple[int, str]]
    function_colors: list[tuple[int, str]]
    named_colors: list[tuple[int, str]]
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.rel,
            "theme": self.theme,
            "label": self.label,
            "colors": len(self.colors),
            "function_colors": len(self.function_colors),
            "named_colors": len(self.named_colors),
            "ok": self.ok,
            "problems": list(self.problems),
        }


def scan_style_file(
    path: Path, rel: str, theme: str | None, label: str, allowed: set[str]
) -> FileScan:
    """扫描单个样式文件的字面颜色；problems 为空即合规。"""
    text = strip_comments(path.read_text(encoding="utf-8"))
    colors: list[tuple[int, str]] = []
    function_colors: list[tuple[int, str]] = []
    named_colors: list[tuple[int, str]] = []
    problems: list[str] = []

    for match in HEX_PATTERN.finditer(text):
        digits = match.group(1)
        line = _line_of(text, match.start())
        if len(digits) not in (3, 4, 6, 8):
            problems.append(f"{rel}:{line} 非法颜色写法 #{digits}（只接受 3/4/6/8 位 hex）")
            continue
        color = expand_hex(digits)
        colors.append((line, color))
        if color in allowed or is_neutral(color):
            continue
        scope = f"{theme} 主题令牌" if theme else "任何主题令牌"
        problems.append(
            f"{rel}:{line} 颜色 {color} 不在 {scope}里，也不是中性灰"
            "（颜色唯一来源：design/tokens.json）"
        )

    for match in FUNCTION_COLOR_PATTERN.finditer(text):
        line = _line_of(text, match.start())
        name = match.group(1).lower()
        function_colors.append((line, name))
        problems.append(
            f"{rel}:{line} 出现函数式颜色 {name}(…)，绕过令牌校验；"
            "请改用令牌 hex 或 var(--令牌)"
        )

    for match in NAMED_COLOR_PATTERN.finditer(text):
        line = _line_of(text, match.start())
        name = match.group(1).lower()
        named_colors.append((line, name))
        problems.append(f"{rel}:{line} 出现颜色关键字 {name}；请改用令牌 hex 或 var(--令牌)")

    return FileScan(
        rel=rel,
        theme=theme,
        label=label,
        colors=colors,
        function_colors=function_colors,
        named_colors=named_colors,
        problems=problems,
    )


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
@dataclass
class Report:
    root: Path
    root_label: str
    strict: bool
    files: list[FileScan]
    results: list[PairResult]
    declared: list[str]
    stale: list[str]
    unknown: list[str]
    violations: list[str]

    @property
    def gated(self) -> list[PairResult]:
        return [result for result in self.results if result.pair.kind in GATED_KINDS]

    @property
    def advisory(self) -> list[PairResult]:
        return [result for result in self.results if result.pair.kind == "advisory"]

    @property
    def deviations(self) -> list[PairResult]:
        return [result for result in self.results if result.status == "deviation"]

    @property
    def gated_failures(self) -> list[PairResult]:
        return [result for result in self.results if result.status == "fail"]

    @property
    def advisory_below(self) -> list[PairResult]:
        return [
            result
            for result in self.advisory
            if result.ratio + EVIDENCE_EPSILON < result.pair.threshold
        ]

    @property
    def ok(self) -> bool:
        """有违规即失败；--strict 下把「已列明的偏差 / 过期声明」也算失败。"""
        return not (self.violations or (self.strict and (self.deviations or self.stale)))

    def counts(self) -> dict[str, int]:
        return {
            "gated_total": len(self.gated),
            "gated_passed": sum(1 for item in self.gated if item.status == "pass"),
            "gated_deviation": len(self.deviations),
            "gated_failed": len(self.gated_failures),
            "advisory_total": len(self.advisory),
            "advisory_below": len(self.advisory_below),
        }


def _ratio_text(value: float) -> str:
    return f"{value:.2f}"


def _marker(status: str) -> str:
    return {"pass": "✓", "deviation": "△", "fail": "✗", "note": "!"}[status]


def _pair_line(result: PairResult) -> str:
    return (
        f"  {_marker(result.status)} {result.pair.theme:<5} "
        f"{KIND_LABELS[result.pair.kind]:<6} {result.pair.label:<22} "
        f"{_ratio_text(result.ratio):>6} : 1  阈值 {result.pair.threshold:.1f}"
    )


def render_text(report: Report) -> str:
    """人类可读报告：颜色来源 + 每个对比度检查项 + 结论。"""
    lines: list[str] = [
        "KunKun · 视觉令牌与对比度校验（T8）",
        f"工作树：{report.root_label}" + ("（--strict）" if report.strict else ""),
        "",
        "── 颜色来源 ────────────────────────────────────────────────────────────",
    ]
    for scan in report.files:
        if scan.ok and scan.colors:
            scope = (
                f"全部来自 {scan.theme} 令牌或中性灰"
                if scan.theme
                else "全部属于令牌或中性灰"
            )
            lines.append(f"  ✓ {scan.rel:<22} {len(scan.colors)} 个字面颜色（{scope}）")
        elif scan.ok:
            lines.append(f"  ✓ {scan.rel:<22} 0 个字面颜色（全部走 var(--令牌)）")
        else:
            lines.append(f"  ✗ {scan.rel:<22} {len(scan.problems)} 处违规")
            lines.extend(f"      {problem}" for problem in scan.problems)

    lines.append("")
    lines.append("── 门禁对比度（正文 ≥4.5:1；按钮 / 焦点控件 ≥3.0:1）──────────────────")
    lines.extend(_pair_line(result) for result in report.gated)

    lines.append("")
    lines.append("── 建议项（不门禁，只记录）─────────────────────────────────────────────")
    lines.extend(_pair_line(result) for result in report.advisory)

    counts = report.counts()
    lines.append("")
    lines.append("── 结论 ────────────────────────────────────────────────────────────────")
    lines.append(
        f"  门禁 {counts['gated_total']} 项：{counts['gated_passed']} 通过 · "
        f"{counts['gated_deviation']} 已知偏差 · {counts['gated_failed']} 违规；"
        f"建议项 {counts['advisory_total']} 项（{counts['advisory_below']} 项低于 "
        f"{BODY_THRESHOLD:.1f}，已列进 docs/design/a11y-report.md）"
    )
    if report.stale:
        lines.append(f"  ! 已声明但已不再失败的偏差（可清理）：{', '.join(report.stale)}")
    if report.unknown:
        lines.append(f"  ✗ 报告里声明了不存在的偏差 id：{', '.join(report.unknown)}")
    if report.violations:
        lines.append("  ✗ 违规明细：")
        lines.extend(f"      {item}" for item in report.violations)
    verdict = "PASS" if report.ok else "FAIL"
    suffix = "（--strict 下视为失败：存在已知偏差）" if report.deviations and not report.strict else ""
    lines.append(f"  结果：{verdict}{suffix}")
    return "\n".join(lines) + "\n"


def report_to_json(report: Report) -> dict[str, Any]:
    return {
        "root": report.root_label,
        "ok": report.ok,
        "strict": report.strict,
        "counts": report.counts(),
        "files": [scan.to_json() for scan in report.files],
        "pairs": [
            {
                "id": result.pair.pair_id,
                "theme": result.pair.theme,
                "kind": result.pair.kind,
                "label": result.pair.label,
                "fg": result.pair.fg,
                "bg": result.pair.bg,
                "fg_color": result.fg_color,
                "bg_color": result.bg_color,
                "ratio": result.rounded,
                "threshold": result.pair.threshold,
                "status": result.status,
            }
            for result in report.results
        ],
        "deviations": [
            {
                "id": result.pair.pair_id,
                "ratio": result.rounded,
                "threshold": result.pair.threshold,
            }
            for result in report.deviations
        ],
        "stale_deviations": list(report.stale),
        "unknown_deviations": list(report.unknown),
        "advisory_below": [result.pair.pair_id for result in report.advisory_below],
        "violations": list(report.violations),
    }


def _md_table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |"]
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def _md_code(text: str) -> str:
    return BACKTICK + text + BACKTICK


def _md_pair_table(results: Sequence[PairResult]) -> list[str]:
    status_text = {
        "pass": "✓",
        "deviation": "△ 已知偏差（第 5 节）",
        "fail": "✗ 违规",
        "note": "! 低于阈值（仅记录）",
    }
    rows = [
        [
            THEME_LABELS.get(result.pair.theme, result.pair.theme),
            result.pair.label,
            _md_code(result.fg_color) + " → " + _md_code(result.bg_color),
            _ratio_text(result.ratio),
            f"{result.pair.threshold:.1f}",
            status_text[result.status],
        ]
        for result in results
    ]
    return _md_table(["主题", "组合", "前景 → 背景", "对比度", "阈值", "结论"], rows)


def render_markdown(report: Report) -> str:
    """a11y-report.md 的自动区块内容（不含 BEGIN/END 标记，便于测试逐行比对）。"""
    counts = report.counts()
    lines: list[str] = ["#### 颜色来源（令牌一致性）", ""]
    file_rows: list[list[str]] = []
    for scan in report.files:
        if not scan.ok:
            verdict = f"✗ {len(scan.problems)} 处违规"
        elif scan.colors:
            verdict = "全部来自令牌或中性灰 ✓"
        else:
            verdict = "无字面颜色（全部 " + _md_code("var(--令牌)") + "）✓"
        file_rows.append(
            [
                _md_code(scan.rel),
                str(len(scan.colors)),
                str(len(scan.function_colors)),
                verdict,
            ]
        )
    lines.extend(_md_table(["文件", "字面颜色", "函数式颜色", "结论"], file_rows))
    lines.append("")
    lines.append(
        f"门禁 {counts['gated_total']} 项：**{counts['gated_passed']} 通过** · "
        f"{counts['gated_deviation']} 已知偏差 · {counts['gated_failed']} 违规；"
        f"建议项 {counts['advisory_total']} 项，其中 {counts['advisory_below']} 项低于 "
        f"{BODY_THRESHOLD:.1f}:1（只记录，见第 5 节）。"
    )
    for kind, title in (
        ("body", "正文（阈值 ≥ 4.5:1）"),
        ("button", "按钮（阈值 ≥ 3.0:1）"),
        ("ui", "焦点与控件（阈值 ≥ 3.0:1）"),
        ("advisory", "建议项（不门禁；4.5:1 仅为参考）"),
    ):
        subset = [result for result in report.results if result.pair.kind == kind]
        if not subset:
            continue
        lines.append("")
        lines.append("#### " + title)
        lines.append("")
        lines.extend(_md_pair_table(subset))
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 校验主流程
# ---------------------------------------------------------------------------
class InputError(RuntimeError):
    """工作树缺文件 / 令牌结构异常（退出码 2）。"""


def load_declared_deviations(root: Path) -> list[str]:
    """从 a11y 报告里读出已声明的偏差 id（报告不存在 = 没有声明）。"""
    path = root / A11Y_REPORT_REL
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return sorted({match.group(1) for match in DEVIATION_PATTERN.finditer(text)})


def build_report(root: Path, root_label: str, strict: bool) -> Report:
    if not root.exists():
        raise InputError(f"工作树不存在：{root_label}")

    try:
        tokens = build_theme.load_tokens(root)
        theme_colors = {theme: token_colors(tokens, theme) for theme in THEMES}
        resolved = {theme: build_theme.resolved_variables(tokens, theme) for theme in THEMES}
    except build_theme.ThemeTokenError as exc:
        raise InputError(str(exc)) from exc

    files: list[FileScan] = []
    violations: list[str] = []
    for rel, theme, label in STYLE_FILES:
        path = root / rel
        if not path.exists():
            raise InputError(f"缺少样式文件：{rel}（工作树：{root_label}）")
        allowed = theme_colors[theme] if theme else set().union(*theme_colors.values())
        scan = scan_style_file(path, rel, theme, label, allowed)
        files.append(scan)
        violations.extend(scan.problems)

    declared = load_declared_deviations(root)
    results: list[PairResult] = []
    for pair in build_pairs():
        result = evaluate_pair(pair, resolved[pair.theme], declared)
        results.append(result)
        if result.status == "fail":  # 只有门禁项（body / button / ui）会落到 fail
            violations.append(
                f"{pair.pair_id} 对比度 {_ratio_text(result.ratio)}:1 低于阈值 "
                f"{pair.threshold:.1f}:1（{pair.fg} on {pair.bg}，"
                f"{result.fg_color} / {result.bg_color}）"
            )

    known_ids = {result.pair.pair_id for result in results}
    unknown = [item for item in declared if item not in known_ids]
    for item in unknown:
        violations.append(f"docs/design/a11y-report.md 声明了不存在的偏差 id：{item}")

    declared_set = set(declared)
    stale = sorted(
        result.pair.pair_id
        for result in results
        if result.status == "pass" and result.pair.pair_id in declared_set
    )

    return Report(
        root=root,
        root_label=root_label,
        strict=strict,
        files=files,
        results=results,
        declared=declared,
        stale=stale,
        unknown=unknown,
        violations=violations,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="校验桌面 QSS / Web app.css 的颜色来源与 WCAG 对比度基线",
    )
    parser.add_argument("--root", default=".", help="工作树根目录（默认当前目录）")
    parser.add_argument("--json", action="store_true", help="输出机读 JSON")
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="输出 a11y-report.md 的自动区块（不写文件，由调用方粘贴 / 比对）",
    )
    parser.add_argument("--strict", action="store_true", help="已知偏差（已列明）也判失败")
    args = parser.parse_args(list(argv) if argv is not None else None)

    root_label = args.root or "."
    root = Path(root_label).resolve()
    try:
        report = build_report(root, root_label, bool(args.strict))
    except InputError as exc:
        print(f"输入错误：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report_to_json(report), ensure_ascii=False, indent=2))
    elif args.markdown:
        sys.stdout.write(render_markdown(report) + "\n")
    else:
        sys.stdout.write(render_text(report))

    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
