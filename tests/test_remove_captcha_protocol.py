import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
KUNSCAN_PATH = ROOT / "libs" / "KunScan.py"
GUI_UI_PATH = ROOT / "ui" / "GUI.ui"
GUI_PY_PATH = ROOT / "ui" / "GUI.py"
CONFIGS_PATH = ROOT / "config" / "configs.py"


REMOVED_MARKERS = (
    "captcha_protocol",
    "captchaProtocolBypass",
    "captchaProtocolRate",
    "CAPTCHA_PROTOCOL_RULES_RELATIVE_PATH",
    "协议验证码",
    "协议比例",
    "验证码协议绕过",
)


def test_protocol_captcha_runtime_entry_points_are_removed():
    source = KUNSCAN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    call_names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                call_names.append(func.attr)
    assert "install_protocol_bypass" not in call_names
    assert "captcha_protocol" not in source


def test_protocol_captcha_ui_and_config_markers_are_removed():
    combined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (KUNSCAN_PATH, GUI_UI_PATH, GUI_PY_PATH, CONFIGS_PATH)
    )
    for marker in REMOVED_MARKERS:
        assert marker not in combined


def test_protocol_captcha_files_are_removed():
    assert not (ROOT / "libs" / "captcha_protocol.py").exists()
    assert not (ROOT / "config" / "captcha_protocol_rules.json").exists()
    assert not (ROOT / "tests" / "test_captcha_protocol.py").exists()
