"""T8 · 视觉一致性与可访问性基线（测试）。

覆盖四件事：

1. **截图基线**：docs/design/ui-preview/impl-desktop-*.png 必须 1440×900，
   impl-web-*.png 必须 ≥1280×800；缺一张就失败（防止「口头验收」）。
2. **颜色与对比度**：调用 scripts/check_visual_tokens.py 断言当前工作树通过；
   再用临时工作树证明检查器对「非令牌颜色 / 函数式颜色 / 正文对比度回归 /
   按钮对比度回归」确实返回非 0（否则门禁等于没门禁）。
3. **令牌结构**：design/tokens.json 深/浅两套主题的键集完全一致、颜色都是 #rrggbb。
4. **报告真实性**：docs/design/a11y-report.md 的自动区块与生成器逐行一致；
   报告里声明的偏差、Tab 顺序里的 DOM id、桌面 Tab 顺序的说法都能在代码里对上，
   防止报告写成「自我感觉良好」的散文。
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_visual_tokens.py"
TOKENS_JSON = ROOT / "design" / "tokens.json"
A11Y_REPORT = ROOT / "docs" / "design" / "a11y-report.md"
PREVIEW_DIR = ROOT / "docs" / "design" / "ui-preview"
WEB_INDEX = ROOT / "ui_web" / "index.html"
GUI_UI = ROOT / "ui" / "GUI.ui"
KUNSCAN = ROOT / "libs" / "KunScan.py"

DESKTOP_EXPECTED_SIZE = (1440, 900)
WEB_MIN_SIZE = (1280, 800)
DESKTOP_EXPECTED_COUNT = 4
WEB_EXPECTED_COUNT = 3

BLOCK_BEGIN = "<!-- BEGIN:check_visual_tokens -->"
BLOCK_END = "<!-- END:check_visual_tokens -->"
REPORT_HEADER = "#### 颜色来源（令牌一致性）"


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def png_size(path: Path) -> tuple[int, int]:
    """只读 PNG 的 IHDR 取宽高（不引入 Pillow 依赖）。"""
    data = path.read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} 不是 PNG"
    assert data[12:16] == b"IHDR", f"{path.name} 缺少 IHDR"
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def run_checker(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    """以子进程方式跑检查器：证明它可独立运行，不依赖 pytest 进程状态。"""
    return subprocess.run(
        [sys.executable, str(CHECKER), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # 退出码是断言对象，非 0 不算子进程异常
    )


def checker_json(*args: str) -> tuple[int, dict[str, Any]]:
    result = run_checker("--json", *args)
    payload = json.loads(result.stdout) if result.stdout.strip() else {}
    return result.returncode, payload


def _load_tokens(path: Path = TOKENS_JSON) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _theme_color(tokens: dict[str, Any], theme: str, *path: str) -> str:
    node: Any = tokens["themes"][theme]
    for key in path:
        node = node[key]
    return str(node)


def _patch(tokens: dict[str, Any], theme: str, *path: str, value: str) -> dict[str, Any]:
    node: Any = tokens["themes"][theme]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return tokens


def _stage_tree(
    tmp_path: Path,
    *,
    tokens: dict[str, Any] | None = None,
    app_css: str | None = None,
    dark_qss: str | None = None,
    light_qss: str | None = None,
    report_text: str | None = None,
) -> Path:
    """在临时目录搭一份最小工作树：令牌 + 两份 QSS + app.css (+ 可选的 a11y 报告)。"""
    root = tmp_path / "tree"
    for sub in ("design", "js", "ui_web"):
        (root / sub).mkdir(parents=True)

    data = tokens if tokens is not None else _load_tokens()
    (root / "design" / "tokens.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    dark_default = (
        "QWidget {\n"
        f"    background-color: {_theme_color(data, 'dark', 'bg', 'base')};\n"
        f"    color: {_theme_color(data, 'dark', 'text', 'primary')};\n"
        "}\n"
    )
    light_default = (
        "QWidget {\n"
        f"    background-color: {_theme_color(data, 'light', 'bg', 'base')};\n"
        f"    color: {_theme_color(data, 'light', 'text', 'primary')};\n"
        "}\n"
    )
    (root / "js" / "style_dark.qss").write_text(dark_qss or dark_default, encoding="utf-8")
    (root / "js" / "style_light.qss").write_text(light_qss or light_default, encoding="utf-8")
    (root / "ui_web" / "app.css").write_text(
        app_css if app_css is not None else "body {\n  color: var(--text-default);\n}\n",
        encoding="utf-8",
    )

    if report_text is not None:
        (root / "docs" / "design").mkdir(parents=True)
        (root / "docs" / "design" / "a11y-report.md").write_text(report_text, encoding="utf-8")
    return root


def _real_report_text() -> str:
    return A11Y_REPORT.read_text(encoding="utf-8")


def _block_body(text: str) -> str:
    """取报告里自动区块的内容（去掉首尾空行，便于逐行比较）。"""
    assert BLOCK_BEGIN in text and BLOCK_END in text, "a11y 报告缺少自动区块标记"
    inner = text.split(BLOCK_BEGIN, 1)[1].split(BLOCK_END, 1)[0]
    return inner.strip("\n")


# ---------------------------------------------------------------------------
# 1. 截图基线
# ---------------------------------------------------------------------------
def test_reference_previews_exist() -> None:
    """视觉基准（option-a 两张）必须在位，否则下游无从对齐。"""
    for name in ("option-a.png", "option-a-adv.png"):
        path = PREVIEW_DIR / name
        assert path.is_file(), f"缺少视觉基准：{name}"
        width, height = png_size(path)
        assert width >= 1000 and height >= 700, f"{name} 尺寸异常：{width}x{height}"


def test_desktop_screenshots_match_baseline() -> None:
    """桌面实现截图：4 张、每张 1440×900（T3 交付口径）。"""
    shots = sorted(PREVIEW_DIR.glob("impl-desktop-*.png"))
    assert len(shots) >= DESKTOP_EXPECTED_COUNT, (
        f"桌面实现截图不足：{len(shots)} 张（期望 ≥{DESKTOP_EXPECTED_COUNT}）："
        f"{[path.name for path in shots]}"
    )
    for path in shots:
        width, height = png_size(path)
        assert (width, height) == DESKTOP_EXPECTED_SIZE, (
            f"{path.name} 尺寸 {width}x{height}，期望 {DESKTOP_EXPECTED_SIZE[0]}x"
            f"{DESKTOP_EXPECTED_SIZE[1]}"
        )
        assert path.stat().st_size > 20_000, f"{path.name} 疑似空图（{path.stat().st_size} 字节）"


def test_web_screenshots_match_baseline() -> None:
    """Web 实现截图：3 张、每张 ≥1280×800（T5/T6/T7 交付口径）。"""
    shots = sorted(PREVIEW_DIR.glob("impl-web-*.png"))
    assert len(shots) >= WEB_EXPECTED_COUNT, (
        f"Web 实现截图不足：{len(shots)} 张（期望 ≥{WEB_EXPECTED_COUNT}）："
        f"{[path.name for path in shots]}"
    )
    for path in shots:
        width, height = png_size(path)
        assert width >= WEB_MIN_SIZE[0] and height >= WEB_MIN_SIZE[1], (
            f"{path.name} 尺寸 {width}x{height}，期望 ≥{WEB_MIN_SIZE[0]}x{WEB_MIN_SIZE[1]}"
        )
        assert path.stat().st_size > 20_000, f"{path.name} 疑似空图（{path.stat().st_size} 字节）"


def test_screenshot_names_are_stable() -> None:
    """截图命名固定，避免下游按名字检索时踩空。"""
    desktop = {path.name for path in PREVIEW_DIR.glob("impl-desktop-*.png")}
    web = {path.name for path in PREVIEW_DIR.glob("impl-web-*.png")}
    assert {"impl-desktop-shell.png", "impl-desktop-simple.png"} <= desktop
    assert {"impl-desktop-tasks.png", "impl-desktop-advanced.png"} <= desktop
    assert {"impl-web-run.png", "impl-web-tasks.png", "impl-web-resources.png"} <= web


# ---------------------------------------------------------------------------
# 2. 检查器：当前工作树通过
# ---------------------------------------------------------------------------
def test_checker_passes_on_workspace() -> None:
    """颜色来源与对比度门禁在当前工作树全绿，且没有未修复的已知偏差。"""
    code, payload = checker_json()
    assert code == 0, f"检查器返回 {code}：{payload.get('violations')}"
    assert payload["ok"] is True
    assert payload["violations"] == []
    assert payload["deviations"] == [], "门禁偏差应已全部修复（原 D1 已关闭）"

    files = {item["path"]: item for item in payload["files"]}
    assert set(files) == {"js/style_dark.qss", "js/style_light.qss", "ui_web/app.css"}
    assert files["js/style_dark.qss"]["colors"] > 0
    assert files["js/style_light.qss"]["colors"] > 0
    assert files["ui_web/app.css"]["colors"] == 0, "app.css 只允许 var(--令牌)，不允许字面颜色"
    assert all(item["ok"] for item in files.values()), files

    gated = [item for item in payload["pairs"] if item["kind"] in {"body", "button", "ui"}]
    assert len(gated) >= 30, f"门禁项过少：{len(gated)}"
    assert all(item["status"] in {"pass", "deviation"} for item in gated), [
        item for item in gated if item["status"] not in {"pass", "deviation"}
    ]
    body = [item for item in gated if item["kind"] == "body"]
    assert body and min(item["ratio"] for item in body) >= 4.5 - 1e-9

    # 已知偏差必须和报告里的声明一一对上（当前应为空）
    declared = set(re.findall(r"<!--\s*a11y-deviation:\s*([A-Za-z0-9_.@-]+)\s*-->", _real_report_text()))
    assert {item["id"] for item in payload["deviations"]} == declared
    assert payload["stale_deviations"] == []
    assert payload["unknown_deviations"] == []

    pairs = {item["id"]: item for item in payload["pairs"]}
    danger = pairs["dark.button.danger"]
    assert danger["fg_color"] == "#0b0e14", "深色危险按钮文字应改用 text/inverse"
    assert danger["ratio"] >= 3.0, f"危险按钮对比度 {danger['ratio']} 低于 3:1"

    # S1/S2/S4 修复后：次级文本与浅色徽章都应达到 4.5:1
    for pair_id in (
        "dark.advisory.muted-page",
        "dark.advisory.muted-surface",
        "dark.advisory.muted-elevated",
        "dark.advisory.muted-header",
        "light.advisory.muted-page",
        "light.advisory.muted-surface",
        "light.advisory.muted-elevated",
        "light.advisory.muted-header",
        "light.advisory.badge-ok",
        "light.advisory.badge-fail",
        "light.advisory.badge-wait",
    ):
        assert pairs[pair_id]["ratio"] >= 4.5, (
            f"{pair_id} 对比度 {pairs[pair_id]['ratio']} 低于 4.5:1"
        )


def test_checker_text_report_is_readable() -> None:
    """人类可读输出要写明口径与结论，便于贴进 PR。"""
    result = run_checker()
    assert result.returncode == 0
    assert "正文 ≥4.5:1" in result.stdout
    assert "按钮 / 焦点控件 ≥3.0:1" in result.stdout
    assert "结果：PASS" in result.stdout


def test_checker_rejects_foreign_color(tmp_path: Path) -> None:
    """非令牌颜色（既不是令牌值也不是中性灰）必须判失败。"""
    root = _stage_tree(
        tmp_path,
        app_css="body {\n  color: #123456;\n}\n",
        report_text=_real_report_text(),
    )
    code, payload = checker_json("--root", str(root))
    assert code == 1, payload
    assert payload["ok"] is False
    assert any("#123456" in item for item in payload["violations"]), payload["violations"]
    app = next(item for item in payload["files"] if item["path"] == "ui_web/app.css")
    assert app["ok"] is False and app["colors"] == 1


def test_checker_allows_neutral_grays(tmp_path: Path) -> None:
    """中性灰（r=g=b）不占语义令牌位，允许直接出现。"""
    root = _stage_tree(
        tmp_path,
        app_css="body {\n  color: #808080;\n  caret-color: #fff;\n}\n",
        report_text=_real_report_text(),
    )
    code, payload = checker_json("--root", str(root))
    assert code == 0, payload["violations"]
    app = next(item for item in payload["files"] if item["path"] == "ui_web/app.css")
    assert app["colors"] == 2 and app["ok"] is True


def test_checker_rejects_function_color(tmp_path: Path) -> None:
    """函数式颜色绕过令牌校验，必须判失败。"""
    root = _stage_tree(
        tmp_path,
        app_css="body {\n  color: rgb(18, 52, 86);\n}\n",
        report_text=_real_report_text(),
    )
    code, payload = checker_json("--root", str(root))
    assert code == 1
    assert any("函数式颜色" in item for item in payload["violations"]), payload["violations"]
    app = next(item for item in payload["files"] if item["path"] == "ui_web/app.css")
    assert app["function_colors"] == 1


def test_checker_rejects_named_color_keyword(tmp_path: Path) -> None:
    """颜色关键字（如 white）同样绕开令牌，必须判失败。"""
    root = _stage_tree(
        tmp_path,
        app_css="body {\n  color: white;\n  white-space: nowrap;\n}\n",
        report_text=_real_report_text(),
    )
    code, payload = checker_json("--root", str(root))
    assert code == 1
    assert any("颜色关键字 white" in item for item in payload["violations"]), payload["violations"]
    # white-space 是属性名，不该被误判成颜色
    assert not any("颜色关键字 space" in item for item in payload["violations"])


# ---------------------------------------------------------------------------
# 3. 检查器：对比度回归必须拦得住
# ---------------------------------------------------------------------------
def test_checker_rejects_body_contrast_regression(tmp_path: Path) -> None:
    """正文对比度掉到 4.5:1 以下必须判失败（改令牌就能造回归）。"""
    tokens = _patch(copy.deepcopy(_load_tokens()), "dark", "text", "primary", value="#101010")
    root = _stage_tree(tmp_path, tokens=tokens, report_text=_real_report_text())
    code, payload = checker_json("--root", str(root))
    assert code == 1, payload["violations"]
    ids = {item["id"] for item in payload["pairs"] if item["status"] == "fail"}
    assert "dark.body.text.primary@bg.base" in ids, ids
    failing = next(
        item for item in payload["pairs"] if item["id"] == "dark.body.text.primary@bg.base"
    )
    assert failing["ratio"] < 4.5


def test_checker_strict_mode_passes_on_clean_workspace() -> None:
    """没有已知偏差时 --strict 也必须转绿（修完 D1 后的门禁口径）。"""
    result = run_checker("--strict")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 已知偏差" in result.stdout
    assert "结果：PASS" in result.stdout


def test_checker_rejects_button_contrast_regression(tmp_path: Path) -> None:
    """按钮文字与底色撞色（对比度 1:1）必须判失败。"""
    tokens = _patch(
        copy.deepcopy(_load_tokens()), "dark", "accent", "on", value="#2f6fe0"
    )
    root = _stage_tree(tmp_path, tokens=tokens, report_text=_real_report_text())
    code, payload = checker_json("--root", str(root))
    assert code == 1, payload["violations"]
    ids = {item["id"] for item in payload["pairs"] if item["status"] == "fail"}
    assert "dark.button.primary" in ids, ids
    primary = next(item for item in payload["pairs"] if item["id"] == "dark.button.primary")
    assert primary["ratio"] <= 1.01


def test_checker_strict_mode_fails_on_declared_deviation(tmp_path: Path) -> None:
    """已列明的偏差在 --strict 下仍然失败：机制独立于仓库当前是否还有偏差。"""
    # 造一条只影响单个门禁项的回归：深色主按钮 pressed 用与文字同色 → 1:1
    tokens = _patch(copy.deepcopy(_load_tokens()), "dark", "accent", "pressed", value="#ffffff")
    report = "<!-- a11y-deviation: dark.button.primary-pressed -->\n# 临时报告\n"
    root = _stage_tree(tmp_path, tokens=tokens, report_text=report)

    relaxed_code, relaxed = checker_json("--root", str(root))
    assert relaxed_code == 0, relaxed["violations"]
    assert [item["id"] for item in relaxed["deviations"]] == ["dark.button.primary-pressed"]

    strict_code, strict = checker_json("--root", str(root), "--strict")
    assert strict_code == 1
    assert strict["strict"] is True and strict["ok"] is False


def test_checker_reports_malformed_deviation_id(tmp_path: Path) -> None:
    """报告里拼错的偏差 id 必须判失败，防止笔误顺手放过回归。"""
    report = _real_report_text() + "\n<!-- a11y-deviation: dark.button.denger -->\n"
    root = _stage_tree(tmp_path, report_text=report)
    code, payload = checker_json("--root", str(root))
    assert code == 1
    assert payload["unknown_deviations"] == ["dark.button.denger"]
    assert any("不存在的偏差 id" in item for item in payload["violations"])


def test_checker_missing_input_exits_with_2(tmp_path: Path) -> None:
    """缺文件属于输入错误（退出码 2），不要和「违规」（1）混在一起。"""
    root = _stage_tree(tmp_path, report_text=_real_report_text())
    (root / "ui_web" / "app.css").unlink()
    result = run_checker("--root", str(root))
    assert result.returncode == 2
    assert "样式文件" in result.stderr


# ---------------------------------------------------------------------------
# 4. a11y 报告：自动区块与声明
# ---------------------------------------------------------------------------
def test_a11y_report_block_matches_generator() -> None:
    """报告里的对比度区块必须与生成器一致（防手改、防令牌改了报告没跟着改）。"""
    text = _real_report_text()
    generated = run_checker("--markdown")
    assert generated.returncode == 0
    assert _block_body(text) == generated.stdout.strip("\n")
    assert REPORT_HEADER in text


def test_a11y_report_covers_required_topics() -> None:
    """报告要覆盖对比度、键盘顺序、焦点可见、空状态朗读、ARIA、遗留问题。"""
    text = _real_report_text()
    for marker in (
        "## 2. 对比度",
        "### 3.1 Web：Tab 顺序",
        "### 3.2 桌面：Tab 顺序",
        "### 3.3 焦点可见",
        "### 4.4 空状态朗读",
        "## 4. ARIA 使用",
        "## 5. 遗留问题",
        "4.5:1",
        "3.0:1",
    ):
        assert marker in text, f"报告缺少章节/口径：{marker}"

    # 每条仍声明的偏差都要写明责任方与最小修复；D1 已修复，正文仍保留修复记录
    declared = re.findall(r"<!--\s*a11y-deviation:\s*([A-Za-z0-9_.@-]+)\s*-->", text)
    for pair_id in declared:
        assert pair_id in text, f"偏差 {pair_id} 只有标记没有正文"
    assert "最小修复" in text
    assert "D1" in text
    assert "已修复" in text


def test_report_tab_order_ids_exist_in_markup() -> None:
    """Tab 顺序表里点名的 DOM id 必须真的存在于 index.html。"""
    text = _real_report_text()
    section = text.split("### 3.1 Web：Tab 顺序", 1)[1].split("### 3.2", 1)[0]
    ids = {match.group(1) for match in re.finditer(r"#([A-Za-z][\w-]*)", section)}
    assert ids, "3.1 节没有点名任何 DOM id，报告失去可核对性"
    markup = WEB_INDEX.read_text(encoding="utf-8")
    missing = sorted(item for item in ids if f'id="{item}"' not in markup)
    assert not missing, f"报告里提到的 id 在 index.html 不存在：{missing}"


def test_web_markup_aria_claims_match() -> None:
    """报告第 4 节声称的 ARIA 语义必须能在 markup 里找到。"""
    markup = WEB_INDEX.read_text(encoding="utf-8")
    for needle in (
        'role="dialog"',
        'aria-modal="true"',
        'aria-labelledby="loginTitle"',
        'role="alert"',
        'role="status"',
        'aria-live="polite"',
        'aria-label="主导航"',
        'tabindex="-1"',
        'aria-hidden="true"',
    ):
        assert needle in markup, f"index.html 缺少报告声称的语义：{needle}"

    report = _real_report_text()
    for needle in ("role=", "aria-modal", "aria-current", "aria-busy", "aria-selected"):
        assert needle in report, f"报告没有覆盖：{needle}"


def test_desktop_tab_order_claim_matches_code() -> None:
    """S13 修复后：KunScan 必须显式 setTabOrder，报告 3.2 节也要写明。"""
    ui = GUI_UI.read_text(encoding="utf-8")
    scan = KUNSCAN.read_text(encoding="utf-8")
    assert "<tabstops>" not in ui, "GUI.ui 出现了 tabstops，报告 3.2 节需要同步更新"
    assert "apply_accessibility" in scan, "S13 应由 Ui_Widget.apply_accessibility 统一接线"
    assert "setTabOrder" in scan, "S13 已修复：KunScan 应显式设置 Tab 顺序"
    report = _real_report_text()
    assert "setTabOrder" in report
    assert "S13 已修复" in report


# ---------------------------------------------------------------------------
# 5. 令牌结构
# ---------------------------------------------------------------------------
def _build_module() -> Any:
    """按路径加载 T1 的令牌生成器，复用其别名解析。"""
    spec = importlib.util.spec_from_file_location("kunkun_build_theme_baseline", CHECKER.parent / "build_theme.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tokens_theme_key_sets_match() -> None:
    """深浅两套主题的键集必须完全一致（否则切换主题就会丢样式）。"""
    tokens = _load_tokens()
    themes = tokens["themes"]
    assert set(themes) >= {"dark", "light"}
    dark_keys = set(themes["dark"])
    light_keys = set(themes["light"])
    assert dark_keys == light_keys, f"键集不一致：{sorted(dark_keys ^ light_keys)}"

    module = _build_module()
    resolved_dark = module.resolved_variables(tokens, "dark")
    resolved_light = module.resolved_variables(tokens, "light")
    assert set(resolved_dark) == set(resolved_light)

    color_pattern = re.compile(r"^#[0-9a-f]{6}$")
    for theme, values in (("dark", resolved_dark), ("light", resolved_light)):
        for path, value in values.items():
            if not value.startswith("#"):
                continue
            assert color_pattern.match(value), f"{theme} 的 {path} 不是 #rrggbb：{value}"

    # 关键令牌值锁定：与计划书 §5.2 及报告里的对比度数字绑定
    assert resolved_dark["accent.base"] == "#2f6fe0"
    assert resolved_dark["bg.base"] == "#0b0e14"
    assert resolved_light["accent.base"] == "#4f46e5"
    assert resolved_light["bg.base"] == "#f7f8fb"
