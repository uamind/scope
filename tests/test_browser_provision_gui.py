"""T7 GUI：浏览器设置区块 + 初始化向导 + 提示条八文案 + ini 九键。

覆盖范围（对应计划书 §6.1 / §6.2 / §6.3 / §8.1）：

1. setting.ini 九键：默认值（creIni）、保存白名单（saveIni）、读回归一（getIni）；
2. 顶部提示条的 8 种文案（含「使用我的 Chrome <版本>（就绪）」「托管 Firefox …」
   「未找到可用内核 · 点此初始化」三种新增）；
3. 引擎表三态：t1 复核的两条硬要求——隔离位是「警告」而不是纯就绪、来源 system 且
   通道 edge 必须提示「Edge 与 Chrome 指纹有差异」，系统包装器标「包装器」，
   版本未知显示「版本未知」；
4. 向导三态（检测 → 选择 → 执行）+ 「先跳过」写 browserSetupSeen；
5. 七个按钮：重新检测 / 下载或更新 / 指定路径 / 打开所在目录 / 运行探针 /
   设为当前 / 清理旧版本；
6. 安装进度：注入的安装执行器发事件 → 进度条 + 速度/剩余时间 + 完成后自动刷新。

所有宿主相关的动作（候选枚举、manifest、安装、探针、清理）都走
`KunScan.BROWSER_GUI_HOOKS` 注入点，测试不碰注册表、不下载、不 fork 浏览器。
"""

import os
import pathlib
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

from libs import KunScan
from libs.browser_provision import resolve
from libs.browser_provision import types as bp
from ui import browser_panel

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
class _LogRecorder:
    """替换 KunScan.logger，收集文案（loguru 的 {} 占位按 args 展开）。"""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def _record(self, message, args) -> None:
        text = str(message)
        if args:
            try:
                text = text.format(*args)
            except (IndexError, KeyError):
                text = " ".join([text, *[str(arg) for arg in args]])
        self.messages.append(text)

    def __getattr__(self, name):
        if name in {"warning", "info", "error", "debug", "exception"}:

            def _level(message, *args, **kwargs):
                self._record(message, args)

            return _level

        def _noop(*args, **kwargs):
            return None

        return _noop


#: 模块级强引用：PySide6 的 QApplication 一旦被 Python 回收，后续创建 QWidget 会原生崩溃
#: （Fatal Python error: Aborted）。测试文件里必须自己持住，不能只靠 Qt 的实例表。
_APP = None


def _app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _seed_ini(path: pathlib.Path) -> pathlib.Path:
    """原样调用 creIni（默认值覆盖用例直接读它）。"""
    _app()
    KunScan.Ui_Widget().creIni(str(path))
    return path


def _write_ini(tmp_path: pathlib.Path, **overrides: str) -> pathlib.Path:
    """用真实 creIni 生成 setting.ini，再按场景覆盖九个键。"""
    _app()  # QWidget 必须在 QApplication 之后创建：单独跑本用例时
    seed = KunScan.Ui_Widget()
    path = tmp_path / "setting.ini"
    seed.creIni(str(path))
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        key = line.partition(" = ")[0].strip()
        if key in KunScan.BROWSER_INI_KEYS:
            continue
        lines.append(line)
    for key, value in overrides.items():
        lines.append(f"{key} = {value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _candidate(**kwargs):
    """构造真实 BrowserCandidate（字段顺序与计划书 §4.2 一致）。"""
    base = dict(
        engine=bp.ENGINE_CHROMIUM,
        source=bp.SOURCE_SYSTEM,
        path="/opt/google/chrome/chrome",
        channel=bp.CHANNEL_STABLE,
        version="145.0.7632.46",
        arch="arm64",
        ok=True,
        reason=bp.REASON_OK,
        detail="",
    )
    base.update(kwargs)
    return bp.BrowserCandidate(**base)


def _report(*candidates):
    return resolve.resolve_all(candidates, host_arch="arm64")


def _fresh_ini_path() -> pathlib.Path:
    """每次构造 Widget 都换一个临时 ini：不写仓库里的 setting.ini，也不互相污染。"""
    return pathlib.Path(tempfile.mkdtemp(prefix="kunkun-gui-ini-")) / "setting.ini"


def _widget(monkeypatch, ini_path=None, *, report=None, manifest=None, hooks=None):
    """构造真实 Widget，但 ini 路径与所有宿主动作都指向注入点。"""
    _app()
    monkeypatch.setattr(KunScan, "cPath", ini_path or _fresh_ini_path())
    if report is not None:
        monkeypatch.setitem(KunScan.BROWSER_GUI_HOOKS, "status", lambda: report)
    if manifest is not None:
        monkeypatch.setitem(KunScan.BROWSER_GUI_HOOKS, "manifest", lambda: manifest)
    resolved_hooks = dict(hooks or {})
    # 版本闸门默认不 fork：需要版本列的用例自己注入 "version"。
    resolved_hooks.setdefault("version", lambda engine, candidate: None)
    for name, hook in resolved_hooks.items():
        monkeypatch.setitem(KunScan.BROWSER_GUI_HOOKS, name, hook)
    return KunScan.Widget()


def _ini_keys(path: pathlib.Path) -> list[str]:
    return [
        line.split(" = ")[0]
        for line in path.read_text(encoding="utf-8").splitlines()
        if " = " in line
    ]


def _cell(ui, row: int, column: int) -> str:
    item = ui.browserTable.item(row, column)
    return "" if item is None else item.text()


# ---------------------------------------------------------------------------
# 1. setting.ini 九键（§8.1）
# ---------------------------------------------------------------------------
def test_nine_browser_ini_keys_are_documented_defaults() -> None:
    """九键 = browserEngine + 八个新键；默认值逐字对齐计划书 §8.1。"""
    assert len(KunScan.BROWSER_INI_KEYS) == 9
    assert KunScan.BROWSER_INI_DEFAULTS == {
        "browserEngine": "auto",
        "browserChromePath": "",
        "browserFirefoxPath": "",
        "browserSource": "auto",
        "browserPinnedVersion": "",
        "browserAutoInit": "ask",
        "browserMirror": "",
        "browserDownloadProxy": "task",
        "browserSetupSeen": "0",
    }


def test_creIni_and_saveIni_both_cover_the_nine_keys(tmp_path: pathlib.Path) -> None:
    """默认值与保存白名单两处都要有这九键（漏一处 = 设置重启后丢失）。"""
    path = _seed_ini(tmp_path / "setting.ini")
    keys = _ini_keys(path)
    for key in KunScan.BROWSER_INI_KEYS:
        assert key in keys, f"creIni 没有写 {key}"

    _app()
    ui = KunScan.Ui_Widget()
    ui.browserSource = "managed"
    ui.browserSetupSeen = "1"
    ui.saveIni(str(path))
    keys = _ini_keys(path)
    for key in KunScan.BROWSER_INI_KEYS:
        assert keys.count(key) == 1, f"saveIni 白名单缺 {key} 或重复"


def test_ini_roundtrip_normalizes_and_persists(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(
        tmp_path,
        browserEngine="chromium",
        browserSource="system",
        browserChromePath='"/custom/chrome"',
        browserFirefoxPath="  /custom/firefox  ",
        browserPinnedVersion="146.0.1",
        browserAutoInit="always",
        browserMirror="https://mirror.example.com/",
        browserDownloadProxy="none",
        browserSetupSeen="1",
    )
    widget = _widget(monkeypatch, ini, report=_report())
    try:
        ui = widget.ui
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_CHROMIUM
        assert ui.browserSource == "system"
        assert ui.browserChromePath == "/custom/chrome"  # 引号被剥掉
        assert ui.browserFirefoxPath == "/custom/firefox"
        assert ui.browserPinnedVersion == "146.0.1"
        assert ui.browserAutoInit == "always"
        assert ui.browserMirror == "https://mirror.example.com"  # 尾斜杠去掉
        assert ui.browserDownloadProxy == "none"
        assert ui.browserSetupSeen == "1"
        # 高级项回填自 ini
        assert ui.browserMirrorLineEdit.text() == "https://mirror.example.com"
        assert ui.browserPinnedVersionLineEdit.text() == "146.0.1"
        assert ui.browserDownloadProxyComboBox.currentData() == "none"
        assert ui.browserAutoInitComboBox.currentData() == "always"
    finally:
        widget.close()


@pytest.mark.parametrize(
    ("key", "value", "attribute", "expected"),
    [
        ("browserSource", "chrome", "browserSource", "auto"),
        ("browserAutoInit", "sometimes", "browserAutoInit", "ask"),
        ("browserDownloadProxy", "tor", "browserDownloadProxy", "task"),
        ("browserSetupSeen", "yes-please", "browserSetupSeen", "0"),
    ],
)
def test_invalid_ini_values_fall_back_with_warning(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    value: str,
    attribute: str,
    expected: str,
) -> None:
    recorder = _LogRecorder()
    monkeypatch.setattr(KunScan, "logger", recorder)
    ini = _write_ini(tmp_path, **{key: value})
    widget = _widget(monkeypatch, ini, report=_report())
    try:
        assert getattr(widget.ui, attribute) == expected
        assert any(key in message for message in recorder.messages), recorder.messages
    finally:
        widget.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://m.example.com/", "https://m.example.com"),
        ("http://intranet.local/", "http://intranet.local"),
        ("", ""),
        ("file:///tmp/x", ""),
        ("not a url", ""),
    ],
)
def test_mirror_normalization(raw: str, expected: str) -> None:
    assert KunScan.normalize_browser_mirror(raw) == expected


def test_http_mirror_warns_but_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _LogRecorder()
    monkeypatch.setattr(KunScan, "logger", recorder)
    assert KunScan.normalize_browser_mirror("http://10.0.0.2/mirror") == "http://10.0.0.2/mirror"
    assert any("SCOPE_ALLOW_INSECURE_BROWSER_MIRROR" in message for message in recorder.messages)


# ---------------------------------------------------------------------------
# 2. 顶部提示条：8 种文案（§6.3）
# ---------------------------------------------------------------------------
def test_hint_variants_are_exactly_nine() -> None:
    """t21 新增第 9 种 source_filtered：来源被 browserSource 收窄后必须指出来源。"""
    assert len(KunScan.BROWSER_HINT_VARIANTS) == 9
    assert KunScan.BROWSER_HINT_VARIANTS["no_kernel"] == "未找到可用内核 · 点此初始化"
    assert "{version}" in KunScan.BROWSER_HINT_VARIANTS["managed_firefox_ready"]
    filtered = KunScan.BROWSER_HINT_VARIANTS["source_filtered"]
    assert "{source_label}" in filtered and "{source}" in filtered
    for key, template in KunScan.BROWSER_HINT_VARIANTS.items():
        assert template.strip(), f"{key} 文案为空"
        assert KunScan.BROWSER_HINT_STATUS.get(key), f"{key} 缺少提示条着色"


def _hint(monkeypatch, candidates) -> tuple[str, str]:
    widget = _widget(monkeypatch, report=_report(*candidates))
    try:
        return widget.ui.browserHintState()
    finally:
        widget.close()


def test_hint_managed_firefox_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    key, text = _hint(
        monkeypatch,
        [_candidate(engine="firefox", source="managed", path="/r/firefox/firefox", version="146.0.1")],
    )
    assert key == "managed_firefox_ready"
    assert text == "托管 Firefox 146.0.1（就绪）"


def test_hint_user_chrome_ready_carries_version(monkeypatch: pytest.MonkeyPatch) -> None:
    widget = _widget(
        monkeypatch,
        report=_report(_candidate(channel=bp.CHANNEL_STABLE, version="145.0.7632.46")),
    )
    try:
        widget.ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        key, text = widget.ui.browserHintState()
        assert key == "chrome_ready"
        assert text == "使用我的 Chrome 145.0.7632.46（就绪）"
        assert widget.ui.browserHintText() == text
    finally:
        widget.close()


def test_hint_edge_warns_about_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    """t1 硬要求②：来源 system + 通道 edge 必须提示指纹差异。"""
    widget = _widget(
        monkeypatch,
        report=_report(_candidate(channel=bp.CHANNEL_EDGE, path="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", version="145.0.1")),
    )
    try:
        widget.ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        key, text = widget.ui.browserHintState()
        assert key == "chrome_warning"
        assert "Edge" in text
        assert "Edge 与 Chrome 指纹有差异" in text
    finally:
        widget.close()


def test_hint_quarantine_is_warning_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """t1 硬要求①：隔离位候选 ok=True，但提示条必须是警告并给右键提示。"""
    widget = _widget(
        monkeypatch,
        report=_report(
            _candidate(detail="带隔离位：首次启动需右键打开一次", version="145.0.7632.46")
        ),
    )
    try:
        widget.ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        key, text = widget.ui.browserHintState()
        assert key == "chrome_warning"
        assert "警告" in text
        assert "右键打开一次" in text
    finally:
        widget.close()


def test_hint_chrome_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        widget.ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        key, text = widget.ui.browserHintState()
        assert key == "chrome_missing"
        assert text == "已选 Chrome · 未检测到 Chrome（将失败）"
    finally:
        widget.close()


def test_hint_no_kernel_points_to_wizard(monkeypatch: pytest.MonkeyPatch) -> None:
    key, text = _hint(monkeypatch, [])
    assert key == "no_kernel"
    assert text == "未找到可用内核 · 点此初始化"


def test_hint_auto_fallback_and_firefox_ini_and_default_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # auto + 只有 Chrome → 自动切 Chrome 的兜底文案
    key, text = _hint(monkeypatch, [_candidate()])
    assert key == "auto_fallback_chromium"
    assert text == "默认 Firefox · 未检测到 Firefox（自动切 Chrome）"

    # auto + 非托管的 Firefox（playwright 缓存）→ 默认 Firefox 可用
    key, text = _hint(
        monkeypatch,
        [_candidate(engine="firefox", source="playwright_cache", path="/c/ms-playwright/firefox-1509/firefox", version="rev1509")],
    )
    assert key == "default_firefox_ready"
    assert text == "默认 Firefox（当前可用）"

    # ini 显式 firefox 但只有非托管候选 → 「配置文件已指定 Firefox」
    widget = _widget(
        monkeypatch,
        report=_report(
            _candidate(engine="firefox", source="playwright_cache", path="/c/firefox", version="rev1509")
        ),
    )
    try:
        widget.ui.browserEngine = KunScan.BROWSER_ENGINE_FIREFOX
        assert widget.ui.browserHintState() == ("firefox_ini", "配置文件已指定 Firefox")
    finally:
        widget.close()


def test_hint_version_unknown_is_never_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    widget = _widget(
        monkeypatch,
        report=_report(_candidate(engine="firefox", source="managed", path="/r/firefox", version=None)),
    )
    try:
        _key, text = widget.ui.browserHintState()
        assert "版本未知" in text
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 3. 引擎表：三态 + 包装器 + 路径粒度（§6.2）
# ---------------------------------------------------------------------------
def test_engine_table_shows_warning_for_quarantined_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(
        monkeypatch,
        report=_report(
            _candidate(detail="带隔离位：首次启动需右键打开一次", version="145.0.7632.46")
        ),
        manifest={"path": "/tmp/browsers/manifest.json", "state": "ok", "installs": [
            {"engine": "chromium", "version": "145.0.7632.46", "status": "ok",
             "verified_at": "2026-11-27T09:00:00Z", "selected": True, "path": "/opt/google/chrome/chrome"},
        ]},
    )
    try:
        ui = widget.ui
        assert ui.browserTable.rowCount() == 1
        assert _cell(ui, 0, 5).startswith("警告")
        assert "右键打开一次" in _cell(ui, 0, 5)
        assert ui.browserTable.item(0, 5).data(KunScan.Qt.ItemDataRole.UserRole) == "warning"
        assert _cell(ui, 0, 6) == "2026-11-27T09:00:00Z"
        assert "警告" in ui.browserStatusLabel.text()
    finally:
        widget.close()


def test_engine_table_marks_wrapper_and_edge(monkeypatch: pytest.MonkeyPatch) -> None:
    """系统包装器标「包装器」；Edge 行同时带指纹差异提示。"""
    widget = _widget(
        monkeypatch,
        report=_report(
            _candidate(
                path="/usr/bin/google-chrome",
                channel=bp.CHANNEL_STABLE,
                detail="脚本包装器（真正的内核由它 exec）",
            ),
            _candidate(
                path="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                channel=bp.CHANNEL_EDGE,
                version="145.0.1",
            ),
        ),
    )
    try:
        ui = widget.ui
        statuses = [_cell(ui, row, 5) for row in range(ui.browserTable.rowCount())]
        assert any("包装器" in text for text in statuses)
        assert any("Edge 与 Chrome 指纹有差异" in text for text in statuses)
        # 包装器只是标注，不是告警：那一行仍是「就绪」
        wrapper_row = next(
            row for row in range(ui.browserTable.rowCount()) if "包装器" in _cell(ui, row, 5)
        )
        assert _cell(ui, wrapper_row, 5).startswith("就绪")
    finally:
        widget.close()


def test_engine_table_path_shows_basename_and_toggles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report(_candidate(path="/opt/google/chrome/chrome")))
    try:
        ui = widget.ui
        assert _cell(ui, 0, 4) == "chrome"
        assert ui.browserTable.item(0, 4).toolTip() == "/opt/google/chrome/chrome"
        ui.browserShowPathCheckBox.setChecked(True)
        ui.onBrowserShowPathToggled()
        assert _cell(ui, 0, 4) == "/opt/google/chrome/chrome"
    finally:
        widget.close()


def test_engine_table_rejected_row_keeps_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(
        monkeypatch,
        report=_report(
            _candidate(
                ok=False,
                reason=bp.REASON_ARCH_MISMATCH,
                detail="x86_64 二进制无法在 arm64 宿主上运行",
                arch="x86_64",
            )
        ),
    )
    try:
        ui = widget.ui
        assert _cell(ui, 0, 5).startswith("不可用")
        assert "arch_mismatch" in _cell(ui, 0, 5)
        assert ui.browserTable.item(0, 5).data(KunScan.Qt.ItemDataRole.UserRole) == "rejected"
    finally:
        widget.close()


def test_engine_table_version_and_arch_never_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(
        monkeypatch, report=_report(_candidate(version=None, arch=None))
    )
    try:
        ui = widget.ui
        assert _cell(ui, 0, 2) == browser_panel.VERSION_UNKNOWN
        assert _cell(ui, 0, 3) == "未知"
    finally:
        widget.close()


def test_manifest_area_shows_path_and_missing_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(
        monkeypatch,
        report=_report(),
        manifest={"path": "", "state": "missing", "installs": []},
    )
    try:
        ui = widget.ui
        assert "未定位" in ui.browserManifestPathLabel.text()
        assert "尚无托管安装" in ui.browserStatusLabel.text()
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 4. 向导三态（§6.1）
# ---------------------------------------------------------------------------
def test_wizard_starts_in_detect_and_advances(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(monkeypatch, ini, report=_report(_candidate()))
    try:
        ui = widget.ui
        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_DETECT
        assert ui.browserWizardStack.currentIndex() == 0
        assert ui.browserWizardTable.rowCount() >= 1

        ui.browserWizardNextButton.click()
        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_CHOOSE
        assert ui.browserWizardStack.currentIndex() == 1

        ui.browserWizardBackButton.click()
        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_DETECT
        assert ui.browserWizardStack.currentIndex() == 0
    finally:
        widget.close()


def test_wizard_choose_managed_writes_ini(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(monkeypatch, ini, report=_report(_candidate()))
    try:
        ui = widget.ui
        ui.browserWizardManagedRadio.setChecked(True)
        written = ui.chooseBrowserKernel()
        assert written == {
            "browserEngine": "auto",
            "browserSource": "managed",
            "browserSetupSeen": "1",
        }
        text = ini.read_text(encoding="utf-8")
        assert "browserSource = managed" in text
        assert "browserSetupSeen = 1" in text
        assert ui.chromeCheckBox.isChecked() is False
    finally:
        widget.close()


def test_wizard_choose_system_chrome_writes_chromium(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(monkeypatch, ini, report=_report(_candidate()))
    try:
        ui = widget.ui
        ui.browserWizardSystemRadio.setChecked(True)
        written = ui.chooseBrowserKernel()
        assert written["browserEngine"] == "chromium"
        assert written["browserSource"] == "system"
        assert ui.chromeCheckBox.isChecked() is True
        assert "browserEngine = chromium" in ini.read_text(encoding="utf-8")
    finally:
        widget.close()


def test_wizard_skip_writes_setup_seen(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(monkeypatch, ini, report=_report())
    try:
        ui = widget.ui
        ui.browserWizardSkipRadio.setChecked(True)
        written = ui.onBrowserWizardSkip()
        assert written[KunScan.BROWSER_SETUP_SEEN_INI_KEY] == "1"
        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_SKIPPED
        assert "browserSetupSeen = 1" in ini.read_text(encoding="utf-8")
        assert "已跳过" in ui.browserStatusLabel.text()
    finally:
        widget.close()


def test_wizard_system_option_requires_detected_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = _widget(monkeypatch, report=_report())
    try:
        assert empty.ui.browserWizardSystemRadio.isEnabled() is False
        assert "未检测到系统 Chrome" in empty.ui.browserWizardSystemRadio.toolTip()
    finally:
        empty.close()

    ready = _widget(monkeypatch, report=_report(_candidate()))
    try:
        assert ready.ui.browserWizardSystemRadio.isEnabled() is True
    finally:
        ready.close()


def test_wizard_fold_hides_progress_page_and_done_restores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report(_candidate()))
    try:
        ui = widget.ui
        ui.onBrowserWizardFold()
        assert ui.browserWizardStack.isHidden() is True
        assert "后台" in ui.browserStatusLabel.text()
        ui.onBrowserWizardDone()
        assert ui.browserWizardStack.isHidden() is False
        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_DETECT
    finally:
        widget.close()


def test_wizard_rejects_unknown_state(monkeypatch: pytest.MonkeyPatch) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        with pytest.raises(ValueError):
            widget.ui.setBrowserWizardState("installing")
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 5. 七个按钮 + 高级项
# ---------------------------------------------------------------------------
def test_seven_buttons_are_wired(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _fake_probe(engine, path):
        calls.append(f"probe:{engine}")
        return SimpleNamespace(ok=True, detail="启动成功")

    def _fake_cleanup():
        calls.append("cleanup")
        return (pathlib.Path("/tmp/a.part"),)

    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: ("/custom/chrome", "")),
    )
    ini = _write_ini(tmp_path)
    widget = _widget(
        monkeypatch,
        ini,
        report=_report(_candidate()),
        hooks={"probe": _fake_probe, "cleanup": _fake_cleanup},
    )
    try:
        ui = widget.ui
        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM

        # 重新检测
        ui.browserRedetectButton.click()
        assert "已重新检测" in ui.browserStatusLabel.text()

        # 指定路径…（对话框已打桩）
        ui.browserPathButton.click()
        assert "browserChromePath = /custom/chrome" in ini.read_text(encoding="utf-8")
        assert ui.browserSource == "custom"

        # 打开所在目录（QDesktopServices 在 offscreen 下返回 False，只断言不抛）
        ui.browserOpenDirButton.click()

        # 运行探针（注入）
        ui.browserProbeButton.click()
        assert calls == ["probe:chromium"]
        assert "探针通过" in ui.browserStatusLabel.text()

        # 设为当前 → 写 browserPinnedVersion
        ui.browserSetCurrentButton.click()
        assert ui.browserPinnedVersion == "145.0.7632.46"
        assert "browserPinnedVersion = 145.0.7632.46" in ini.read_text(encoding="utf-8")

        # 清理旧版本（注入）
        ui.browserCleanupButton.click()
        assert calls[-1] == "cleanup"
        assert "已清理 1 个临时产物" in ui.browserStatusLabel.text()

        # 复制诊断信息
        text = ui.onBrowserCopyDiagnostics()
        assert "SCOPE 浏览器诊断信息" in text
        assert "chromium" in text
    finally:
        widget.close()


def test_advanced_fields_persist(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(monkeypatch, ini, report=_report())
    try:
        ui = widget.ui
        ui.browserMirrorLineEdit.setText("https://mirror.example.com/")
        assert ui.onBrowserMirrorChanged() == "https://mirror.example.com"

        ui.browserPinnedVersionLineEdit.setText(" 146.0.1 ")
        assert ui.onBrowserPinnedVersionChanged() == "146.0.1"

        ui.browserDownloadProxyComboBox.setCurrentIndex(
            ui.browserDownloadProxyComboBox.findData("none")
        )
        assert ui.onBrowserDownloadProxyChanged() == "none"

        ui.browserAutoInitComboBox.setCurrentIndex(
            ui.browserAutoInitComboBox.findData("always")
        )
        assert ui.onBrowserAutoInitChanged() == "always"

        text = ini.read_text(encoding="utf-8")
        assert "browserMirror = https://mirror.example.com" in text
        assert "browserPinnedVersion = 146.0.1" in text
        assert "browserDownloadProxy = none" in text
        assert "browserAutoInit = always" in text
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 6. 安装：后台线程 + 事件队列（§6.1 第 3 步）
# ---------------------------------------------------------------------------
def _fake_installer(spec, emit):
    emit(SimpleNamespace(state="precheck", message="校验版本矩阵表"))
    emit(
        SimpleNamespace(
            state="downloading", bytes_done=50 * 1024, bytes_total=100 * 1024
        )
    )
    emit(SimpleNamespace(state="ready", message="已安装，跳过"))
    return SimpleNamespace(
        engine=spec["engine"],
        ok=True,
        state="ready",
        version="146.0.1",
        path="/r/firefox/firefox",
        detail="已安装，跳过",
    )


def test_install_button_runs_job_and_refreshes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _write_ini(tmp_path)
    widget = _widget(
        monkeypatch,
        ini,
        report=_report(
            _candidate(engine="firefox", source="managed", path="/r/firefox/firefox", version="146.0.1")
        ),
        hooks={"install": _fake_installer},
    )
    try:
        ui = widget.ui
        assert ui.onBrowserInstall() is True
        worker = ui._browser_install_worker
        assert worker.wait(5000) is True
        ui.drainBrowserInstallEvents()
        ui.stopBrowserInstallPoller()

        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_READY
        assert ui.browserWizardProgressBar.value() == 100
        assert "安装完成" in ui.browserStatusLabel.text()
        assert ui._browser_install_result["version"] == "146.0.1"
    finally:
        widget.close()


def test_install_progress_text_has_percent_and_eta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        ui = widget.ui
        first = ui.applyBrowserInstallEvent(
            SimpleNamespace(state="downloading", bytes_done=25 * 1024, bytes_total=100 * 1024)
        )
        assert ui.browserWizardProgressBar.value() == 25
        assert "下载中 25%" in first
        assert "KB / 100.0 KB" in first

        second = ui.applyBrowserInstallEvent(
            SimpleNamespace(state="downloading", bytes_done=50 * 1024, bytes_total=100 * 1024)
        )
        assert ui.browserWizardProgressBar.value() == 50
        assert "下载中 50%" in second
        assert "/s" in second or "剩余" in second
    finally:
        widget.close()


def test_install_failure_marks_status_and_keeps_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        ui = widget.ui
        text = ui.applyBrowserInstallEvent(
            SimpleNamespace(state="failed", message="摘要不符", reason="checksum_mismatch")
        )
        assert "失败" in text
        assert "checksum_mismatch" in text
        assert "安装失败" in ui.browserStatusLabel.text()
        assert ui.browserWizardProgressBar.value() == 0
    finally:
        widget.close()


def test_install_job_reports_failure_from_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ProvisionError(Exception):
        reason = "lock_missing"

        def __init__(self):
            super().__init__("缺少版本矩阵表")
            self.detail = "缺少版本矩阵表 browsers.lock.json"

    def _broken(spec, emit):
        raise _ProvisionError()

    widget = _widget(monkeypatch, report=_report(), hooks={"install": _broken})
    try:
        ui = widget.ui
        summary = ui.runBrowserInstallJob({"engine": "firefox"})
        assert summary["ok"] is False
        assert summary["reason"] == "lock_missing"
        ui.drainBrowserInstallEvents()
        assert "安装失败" in ui.browserStatusLabel.text()
        assert "lock_missing" in ui.browserStatusLabel.text()
        assert ui._browser_install_running is False
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 7. 展示层纯函数（ui/browser_panel.py）
# ---------------------------------------------------------------------------
def test_panel_rows_keep_three_states_and_notes() -> None:
    ready = browser_panel.row_for_candidate(_candidate())
    warned = browser_panel.row_for_candidate(
        _candidate(detail="带隔离位：首次启动需右键打开一次")
    )
    rejected = browser_panel.row_for_candidate(
        _candidate(ok=False, reason=bp.REASON_BAD_MAGIC, detail="空文件（0 字节）")
    )
    assert ready["status"] == browser_panel.STATUS_READY
    assert warned["status"] == browser_panel.STATUS_WARNING
    assert rejected["status"] == browser_panel.STATUS_REJECTED
    assert "右键打开一次" in warned["status_text"]
    assert "bad_magic" in rejected["status_text"]


def test_panel_summary_and_diagnostics() -> None:
    rows = browser_panel.rows_for_candidates([_candidate()])
    assert "1 个候选" in browser_panel.engine_summary(rows, "chromium")
    assert "未找到候选" in browser_panel.engine_summary(rows, "firefox")
    text = browser_panel.diagnostics_text(
        rows,
        platform_name="darwin",
        host_arch="darwin/arm64",
        manifest_path="/r/browsers/manifest.json",
        selected=[("chromium", "145.0.7632.46")],
    )
    assert "SCOPE 浏览器诊断信息" in text
    assert "darwin/arm64" in text
    assert "当前内核：Chrome / Chromium 145.0.7632.46" in text


def test_format_bytes() -> None:
    assert KunScan.format_bytes(0) == "0 B"
    assert KunScan.format_bytes(1024) == "1.0 KB"
    assert KunScan.format_bytes(1024 * 1024) == "1.0 MB"

# ---------------------------------------------------------------------------
# 8. 向导卡片 / 提示条着色 / 三段式失败文案
# ---------------------------------------------------------------------------
def test_wizard_cards_summarize_each_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """§6.1 第 1 步的「两张卡片」：一行一句话说清每个引擎找到几个候选。"""
    widget = _widget(monkeypatch, report=_report(_candidate()))
    try:
        ui = widget.ui
        assert ui.browserWizardChromiumCardLabel.text() == "Chrome / Chromium：1 个候选（1 就绪）"
        assert ui.browserWizardFirefoxCardLabel.text() == "Firefox：未找到候选"
    finally:
        widget.close()


def test_hint_label_status_follows_variant(monkeypatch: pytest.MonkeyPatch) -> None:
    """提示条着色：就绪 success、告警 warning、缺失 danger（§6.3 八种文案分档）。"""
    ready = _widget(
        monkeypatch,
        report=_report(
            _candidate(engine="firefox", source="managed", path="/r/firefox", version="146.0.1")
        ),
    )
    try:
        assert ready.ui.browserHintLabel.property("status") == "success"
    finally:
        ready.close()

    warned = _widget(
        monkeypatch,
        report=_report(_candidate(detail="带隔离位：首次启动需右键打开一次")),
    )
    try:
        warned.ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        warned.ui.refreshBrowserHint()
        assert warned.ui.browserHintLabel.property("status") == "warning"
    finally:
        warned.close()

    missing = _widget(monkeypatch, report=_report())
    try:
        assert missing.ui.browserHintLabel.property("status") == "danger"
    finally:
        missing.close()


def test_failure_hint_is_three_segments() -> None:
    """§1.5 判断三：缺什么 / 一条可执行命令 / 一个界面入口。"""
    text = KunScan.browser_failure_hint(
        "chromium", "checksum_mismatch", platform_label="darwin", arch="arm64"
    )
    assert "缺少 Chrome / Chromium（darwin/arm64）" in text
    assert "checksum_mismatch" in text
    assert "python main.py --browser-setup --engine chromium" in text
    assert "--offline-dir" in text
    assert "设置 → 浏览器" in text


def test_missing_version_is_probed_for_selected_candidate(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """闸门⑦ 只对「选中的候选」跑：补上版本列、提示条与「设为当前」。"""
    calls: list[tuple[str, str]] = []

    def _fake_version(engine, candidate):
        calls.append((engine, str(getattr(candidate, "path", ""))))
        return "145.0.7632.46"

    ini = _write_ini(tmp_path)
    widget = _widget(
        monkeypatch,
        ini,
        report=_report(_candidate(version=None)),
        hooks={"version": _fake_version},
    )
    try:
        ui = widget.ui
        assert _cell(ui, 0, 2) == "145.0.7632.46"
        assert calls == [("chromium", "/opt/google/chrome/chrome")]

        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        assert "145.0.7632.46" in ui.browserHintText()

        ui.onBrowserSetCurrent()
        assert ui.browserPinnedVersion == "145.0.7632.46"
        assert "browserPinnedVersion = 145.0.7632.46" in ini.read_text(encoding="utf-8")
    finally:
        widget.close()


def test_version_probe_skips_candidates_that_already_have_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def _fake_version(engine, candidate):
        calls.append(engine)
        return "999.0"

    widget = _widget(
        monkeypatch,
        report=_report(_candidate(version="145.0.7632.46")),
        hooks={"version": _fake_version},
    )
    try:
        assert calls == []
        assert _cell(widget.ui, 0, 2) == "145.0.7632.46"
    finally:
        widget.close()


def test_install_failure_uses_three_segment_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        ui = widget.ui
        ui._browser_install_engine = "chromium"
        ui.applyBrowserInstallEvent(
            SimpleNamespace(state="failed", message="摘要不符", reason="checksum_mismatch")
        )
        text = ui.browserStatusLabel.text()
        assert text.startswith("安装失败")
        assert "--browser-setup --engine chromium" in text
        assert "设置 → 浏览器" in text
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 9. 首次启动触发（§6.1）：纯净机 / 有机 / 坏机 + 任务前提示
# ---------------------------------------------------------------------------
def _prompt_recorder():
    calls: list[tuple[str, dict]] = []

    def _prompt(kind, payload):
        calls.append((kind, dict(payload)))

    return calls, _prompt


def test_onboarding_pure_machine_ask_opens_wizard(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """纯净机（两个引擎都没候选）+ ask：直接停在「设置 → 浏览器」检测页。"""
    calls, prompt = _prompt_recorder()
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path),
        report=_report(),
        hooks={"prompt": prompt},
    )
    try:
        ui = widget.ui
        decision = ui.startFirstRunOnboarding()

        assert decision["show"] is True
        assert decision["mode"] == "ask"
        assert decision["started"] is False
        assert decision["settings_page"] == KunScan.BROWSER_SETTINGS_PAGE_INDEX
        assert decision["wizard_state"] == KunScan.BROWSER_WIZARD_DETECT
        assert decision["available"]["available"] is False

        # 界面真的停在设置页 + 向导检测页，且没有替用户做主写 ini
        assert ui.uiPageStack.currentIndex() == KunScan.BROWSER_SETTINGS_PAGE_INDEX
        assert ui.browserWizardStack.isHidden() is False
        assert ui.browserWizardStack.currentIndex() == 0
        assert ui.browserSetupSeen == "0"
        assert ui.browserHintText() == "未找到可用内核 · 点此初始化"
        assert calls and calls[-1][0] == "onboarding"
        assert calls[-1][1]["mode"] == "ask"
    finally:
        widget.close()


def test_onboarding_machine_with_kernel_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有机（本机可用 Chrome）：无论 sees/autoInit 如何都不打扰。"""
    calls, prompt = _prompt_recorder()
    widget = _widget(
        monkeypatch,
        report=_report(_candidate()),
        hooks={"prompt": prompt},
    )
    try:
        ui = widget.ui
        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is False
        assert decision["mode"] == "ready"
        assert ui.uiPageStack.currentIndex() == 0  # 仍停在运行台
        assert calls == []
    finally:
        widget.close()


def test_onboarding_does_not_nag_when_only_one_engine_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只有 Chrome、没有可驱动 Firefox：任务能跑（auto 回退 chromium），不算纯净机。

    §6.1 的触发条件是「任一引擎都没有可用候选」（= 一个能用的都没有），
    不是「某个引擎缺候选」——否则装浏览器之前天天弹向导。
    """
    widget = _widget(monkeypatch, report=_report(_candidate()))
    try:
        ui = widget.ui
        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is False
        assert decision["mode"] == "ready"
        assert decision["available"]["chromium"] is True
        assert decision["available"]["firefox"] is False
        assert decision["available"]["available"] is True
        assert ui.uiPageStack.currentIndex() == 0
    finally:
        widget.close()


def test_onboarding_broken_machine_triggers_wizard_and_shows_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """坏机（枚举到候选但全被闸门拦下）：同样进向导，并在表里给出原因。"""
    broken = _candidate(
        ok=False, reason=bp.REASON_BAD_MAGIC, detail="空文件（0 字节）"
    )
    widget = _widget(monkeypatch, report=_report(broken))
    try:
        ui = widget.ui
        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is True
        assert decision["mode"] == "ask"
        assert decision["available"]["available"] is False
        assert ui.browserTable.rowCount() == 1
        assert "bad_magic" in ui.browserTable.item(0, 5).text()
    finally:
        widget.close()


def test_onboarding_always_writes_ini_and_autostarts_install(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """browserAutoInit=always：直接按托管 Firefox 执行，装完提示条立刻变就绪。"""
    calls, prompt = _prompt_recorder()
    ini = _write_ini(tmp_path, browserAutoInit="always")
    state = {"report": _report()}
    widget = _widget(
        monkeypatch,
        ini,
        report=state["report"],
        hooks={"install": _fake_installer, "prompt": prompt},
    )
    try:
        ui = widget.ui
        monkeypatch.setitem(
            KunScan.BROWSER_GUI_HOOKS, "status", lambda: state["report"]
        )

        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is True
        assert decision["mode"] == "always"
        assert decision["started"] is True
        assert decision["wizard_state"] == KunScan.BROWSER_WIZARD_INSTALL

        text = ini.read_text(encoding="utf-8")
        assert "browserSource = managed" in text
        assert "browserSetupSeen = 1" in text
        assert ui.browserSetupSeen == "1"

        worker = ui._browser_install_worker
        assert worker.wait(5000) is True
        # 装完后一次检测就能看见托管版本（invalidate + 刷新，不重启）
        state["report"] = _report(
            _candidate(
                engine="firefox",
                source="managed",
                path="/r/firefox/firefox",
                version="146.0.1",
            )
        )
        ui.drainBrowserInstallEvents()
        ui.stopBrowserInstallPoller()

        assert ui.browserWizardState() == KunScan.BROWSER_WIZARD_READY
        assert ui.browserHintState() == (
            "managed_firefox_ready",
            "托管 Firefox 146.0.1（就绪）",
        )
        assert calls[-1][0] == "onboarding"
    finally:
        widget.close()


def test_onboarding_always_is_idempotent_once_seen(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二次启动不再重复安装：browserSetupSeen=1 就收敛成 skipped。"""
    ini = _write_ini(tmp_path, browserAutoInit="always")
    widget = _widget(
        monkeypatch, ini, report=_report(), hooks={"install": _fake_installer}
    )
    try:
        ui = widget.ui
        first = ui.startFirstRunOnboarding()
        assert first["started"] is True
        worker = ui._browser_install_worker
        assert worker.wait(5000) is True
        ui.drainBrowserInstallEvents()
        ui.stopBrowserInstallPoller()

        second = ui.startFirstRunOnboarding()
        assert second["show"] is False
        assert second["mode"] == "skipped"
        assert second["started"] is False
        assert ui._browser_install_worker is worker  # 没有第二次安装
    finally:
        widget.close()


def test_onboarding_never_only_hints(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """browserAutoInit=never：不弹向导、不写 ini，只把状态行置成「未找到可用内核」。"""
    calls, prompt = _prompt_recorder()
    ini = _write_ini(tmp_path, browserAutoInit="never")
    widget = _widget(
        monkeypatch, ini, report=_report(), hooks={"prompt": prompt}
    )
    try:
        ui = widget.ui
        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is False
        assert decision["mode"] == "never"
        assert decision["started"] is False
        assert ui.uiPageStack.currentIndex() == 0
        assert "browserAutoInit=never" in ui.browserStatusLabel.text()
        assert ui.browserSetupSeen == "0"
        assert ui.browserHintText() == "未找到可用内核 · 点此初始化"
        assert calls and calls[-1][0] == "onboarding"
        assert calls[-1][1]["mode"] == "never"
    finally:
        widget.close()


def test_onboarding_does_not_nag_when_setup_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report())
    try:
        ui = widget.ui
        ui.browserSetupSeen = "1"
        decision = ui.startFirstRunOnboarding()
        assert decision["show"] is False
        assert decision["mode"] == "skipped"
        assert ui.uiPageStack.currentIndex() == 0
    finally:
        widget.close()


def test_task_gate_allows_when_kernel_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widget = _widget(monkeypatch, report=_report(_candidate()))
    try:
        gate = widget.ui.browserTaskGate()
        assert gate["ok"] is True
        assert gate["mode"] == "ready"
    finally:
        widget.close()


def test_task_gate_pending_before_wizard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """还没看过向导：任务闸门不拦（启动时已进向导，失败由既有错误路径兜底）。"""
    widget = _widget(monkeypatch, report=_report())
    try:
        gate = widget.ui.browserTaskGate()
        assert gate["ok"] is True
        assert gate["mode"] == "pending"
        assert gate["reason"] == "onboarding_pending"
    finally:
        widget.close()


def test_task_gate_blocks_after_skip_and_shows_three_segments(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「先跳过」不阻断启动，但点「添加任务」时要给三段式提示并且不启动任务线程。"""
    calls, prompt = _prompt_recorder()
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path, browserSetupSeen="1"),
        report=_report(),
        hooks={"prompt": prompt},
    )
    try:
        ui = widget.ui
        ui.urlLineEdit.setText("https://example.com/landing")

        gate = ui.browserTaskGate()
        assert gate["ok"] is False
        assert gate["reason"] == "skipped"
        assert "已跳过浏览器初始化" in gate["message"]
        assert "--browser-setup" in gate["message"]
        assert "设置 → 浏览器" in gate["message"]

        ui.onAddTaskButtonClicked()

        assert getattr(ui, "work", None) is None, "被拦下时不能启动任务线程"
        assert ui.runValidationLabel.isHidden() is False
        assert "无法运行" in ui.runValidationLabel.text()
        assert "已跳过浏览器初始化" in ui.runValidationLabel.text()
        assert ui.browserStatusLabel.text() == gate["message"]
        assert calls and calls[-1][0] == "task_blocked"
    finally:
        widget.close()


def test_task_gate_blocks_when_auto_init_never(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path, browserAutoInit="never"),
        report=_report(),
    )
    try:
        gate = widget.ui.browserTaskGate()
        assert gate["ok"] is False
        assert gate["reason"] == "auto_init_never"
        assert "browserAutoInit=never" in gate["message"]
    finally:
        widget.close()


def test_wizard_completion_refreshes_hint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """向导选完（托管 Firefox）就写 setupSeen=1，并立刻刷新提示条。"""
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path),
        report=_report(
            _candidate(
                engine="firefox",
                source="managed",
                path="/r/firefox/firefox",
                version="146.0.1",
            )
        ),
    )
    try:
        ui = widget.ui
        ui.browserWizardManagedRadio.setChecked(True)
        ui.chooseBrowserKernel()
        assert ui.browserSetupSeen == "1"
        assert ui.browserHintText() == "托管 Firefox 146.0.1（就绪）"
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 10. t21：把 browserSource / pinned / downloadProxy 真正喂进供给层
# ---------------------------------------------------------------------------
def test_ini_nine_keys_roundtrip_through_browser_settings(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """① ini 九键经 browser_settings 往返一致（GUI 属性 = 文件 = 快照，三处同源）。"""
    from libs import browser_settings

    expected = {
        "browserEngine": "chromium",
        "browserChromePath": "/custom/chrome",
        "browserFirefoxPath": "/custom/firefox",
        "browserSource": "system",
        "browserPinnedVersion": "146.0.1",
        "browserAutoInit": "never",
        "browserMirror": "https://mirror.example.com",
        "browserDownloadProxy": "none",
        "browserSetupSeen": "1",
    }
    ini = _write_ini(tmp_path, **expected)
    widget = _widget(monkeypatch, ini, report=_report(_candidate()))
    try:
        ui = widget.ui
        assert browser_settings.from_attributes(ui).to_dict() == expected
        # GUI 发布的「当前快照」与服务层直接读盘完全一致（单一来源的两条消费路径）
        assert ui.browserSettings().to_dict() == expected
        assert browser_settings.read_ini(ini).to_dict() == expected

        # 保存后再读回来还是同一份（白名单 + 默认值 + 归一都委托同一模块）
        ui.saveIni(str(ini))
        assert browser_settings.read_ini(ini).to_dict() == expected
        assert browser_settings.from_attributes(ui).to_dict() == expected
    finally:
        widget.close()


def test_status_request_carries_source_and_pinned(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """启动/状态路径必须把 source / pinned 传给供给层（t19 签名）。"""
    calls: list[dict] = []

    def _fake_status(**kwargs):
        calls.append(dict(kwargs))
        return _report(_candidate())

    monkeypatch.setattr(KunScan.browser_provision_api, "status", _fake_status)
    ini = _write_ini(tmp_path, browserSource="system", browserPinnedVersion="146.0.1")
    widget = _widget(monkeypatch, ini)
    try:
        widget.ui.invalidateBrowserCache()
        widget.ui.browserStatusReport()
        assert calls, "没有调用供给层 status()"
        assert calls[-1]["source"] == "system"
        assert calls[-1]["pinned"] == "146.0.1"
    finally:
        widget.close()


def test_lazy_executable_view_passes_source_and_pinned(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """惰性可执行视图（BROWSER_PATH/CHROME_PATH）同样按当前设置解析。"""
    calls: list[tuple[str, dict]] = []

    def _fake_current_executable(engine, **kwargs):
        calls.append((engine, dict(kwargs)))
        return "/fake/firefox" if engine == "firefox" else "/fake/chrome"

    monkeypatch.setattr(
        KunScan.browser_provision_api, "current_executable", _fake_current_executable
    )
    ini = _write_ini(tmp_path, browserSource="system", browserPinnedVersion="146.0.1")
    widget = _widget(monkeypatch, ini, report=_report())
    try:
        assert bool(KunScan.BROWSER_PATH) is True
        engine, kwargs = calls[-1]
        assert engine == "firefox"
        assert kwargs["source"] == "system"
        assert kwargs["pinned"] == "146.0.1"
        assert kwargs["base_path"]  # Firefox 仍带 resource 目录
    finally:
        widget.close()


def test_source_system_hides_managed_candidate_and_hint_says_system(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """② browserSource=system + 只有托管安装：表里不可选、提示条点名「系统浏览器」。"""
    managed_only = _candidate(
        engine="chromium",
        source="managed",
        path="/r/browsers/chromium/146.0.1/chrome",
        version="146.0.1",
        ok=False,
        reason="source_not_allowed",
        detail="",
    )
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path, browserSource="system"),
        report=_report(managed_only),
    )
    try:
        ui = widget.ui
        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        ui.refreshBrowserSettings()

        key, text = ui.browserHintState()
        assert key == "source_filtered"
        assert "系统浏览器" in text
        assert "browserSource=system" in text

        assert "browserSource=system" in ui.browserStatusLabel.text()
        assert "系统来源" in ui.browserStatusLabel.text()
        # 托管行不能被当成可选：状态列为「不可用」且点名被来源过滤
        assert ui.browserTable.rowCount() == 1
        status_cell = ui.browserTable.item(0, 5)
        assert status_cell.data(KunScan.Qt.ItemDataRole.UserRole) == "rejected"
        assert "source_not_allowed" in status_cell.text()
        assert "被 browserSource 过滤" in status_cell.text()
    finally:
        widget.close()


def test_source_auto_keeps_chrome_missing_wording(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对照：source=auto 且没有候选时仍是 chrome_missing（回归保护）。"""
    widget = _widget(
        monkeypatch, _write_ini(tmp_path, browserSource="auto"), report=_report()
    )
    try:
        ui = widget.ui
        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        assert ui.browserHintState()[0] == "chrome_missing"
        assert "系统浏览器" not in ui.browserHintText()
    finally:
        widget.close()


def test_pinned_missing_version_explains_and_disables_set_current(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """③ 钉版指向未安装版本：状态行说明、引擎表照常、但「设为当前」禁用。"""
    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path, browserPinnedVersion="999.0"),
        report=_report(_candidate(version="145.0.7632.46")),
    )
    try:
        ui = widget.ui
        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        ui.refreshBrowserSettings()

        assert ui.browserPinnedVersionMissing() is True
        assert "已钉版 999.0" in ui.browserStatusLabel.text()
        assert "browserPinnedVersion" in ui.browserStatusLabel.text()
        assert ui.browserSetCurrentButton.isEnabled() is False
        assert "999.0" in ui.browserSetCurrentButton.toolTip()
        # 钉版命中时按钮恢复可用
        ui.browserPinnedVersion = "145.0.7632.46"
        ui.refreshBrowserSettings()
        assert ui.browserPinnedVersionMissing() is False
        assert ui.browserSetCurrentButton.isEnabled() is True
    finally:
        widget.close()


def test_custom_source_without_paths_blocks_download(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """browserSource=custom 但路径为空：先提示并禁用下载，别让用户点出必失败的任务。"""
    widget = _widget(
        monkeypatch, _write_ini(tmp_path, browserSource="custom"), report=_report()
    )
    try:
        ui = widget.ui
        ui.browserEngine = KunScan.BROWSER_ENGINE_CHROMIUM
        ui.refreshBrowserSettings()

        assert ui.browserCustomSourceBlocked() is True
        assert ui.browserInstallButton.isEnabled() is False
        assert "自定义来源需要填路径" in ui.browserInstallButton.toolTip()
        assert "自定义来源需要填路径" in ui.browserStatusLabel.text()
        assert ui.browserWizardInstallButton.isEnabled() is False

        # 填了路径就放行（setBrowserCustomPath 会写 ini 并刷新）
        ui.setBrowserCustomPath("/custom/chrome")
        assert ui.browserCustomSourceBlocked() is False
        assert ui.browserInstallButton.isEnabled() is True
        assert ui.browserInstallButton.toolTip() == ""
    finally:
        widget.close()


@pytest.mark.parametrize("mode", ["task", "system", "none"])
def test_download_proxy_reaches_install_options(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """④ browserDownloadProxy 必须落到 InstallOptions.download_proxy（t19 的落点）。"""
    from libs.browser_provision import cli as cli_mod
    from libs.browser_provision import install as install_mod

    captured: dict = {}

    def _fake_install(options, **kwargs):
        captured["options"] = options
        captured["kwargs"] = kwargs
        return SimpleNamespace(
            engine=options.engine,
            ok=True,
            state="ready",
            version="146.0.1",
            path="/r/firefox/firefox",
            detail="已安装，跳过",
            reason="",
        )

    monkeypatch.setattr(install_mod, "install", _fake_install)
    monkeypatch.setattr(cli_mod, "load_lock_table", lambda *a, **k: object())
    monkeypatch.setattr(cli_mod, "browsers_root", lambda *a, **k: tmp_path)
    monkeypatch.setattr(
        cli_mod, "default_prober", lambda engine, path: SimpleNamespace(ok=True, detail="")
    )

    KunScan.default_browser_install(
        {"engine": "firefox", "download_proxy": mode}, lambda event: None
    )
    assert captured["options"].download_proxy == mode


def test_gui_install_spec_carries_download_proxy(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GUI → 安装线程 → install()：spec 里带着当前 download_proxy 设置。"""
    specs: list[dict] = []

    def _runner(spec, emit):
        specs.append(dict(spec))
        emit(SimpleNamespace(state="ready", message="已安装，跳过"))
        return SimpleNamespace(
            engine=spec["engine"],
            ok=True,
            state="ready",
            version="146.0.1",
            path="/r/firefox/firefox",
            detail="已安装，跳过",
            reason="",
        )

    widget = _widget(
        monkeypatch,
        _write_ini(tmp_path, browserDownloadProxy="none"),
        report=_report(),
        hooks={"install": _runner},
    )
    try:
        ui = widget.ui
        assert ui.onBrowserInstall() is True
        assert ui._browser_install_worker.wait(5000) is True
        ui.drainBrowserInstallEvents()
        ui.stopBrowserInstallPoller()
        assert specs and specs[0]["download_proxy"] == "none"
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 11. t26 / verify F2：下载失败文案要同时给 browserMirror 与 browserDownloadProxy
# ---------------------------------------------------------------------------
#: 四类下载失败：机读原因 / 首段关键字 / 人读说明（首段要能区分这四类）。
DOWNLOAD_FAILURE_CASES = (
    ("download_failed", "下载", "连接超时"),
    (
        "offline_artifact_missing",
        "离线包缺失",
        "离线目录里没有 chromium-146.0.1-darwin-arm64.zip",
    ),
    ("checksum_mismatch", "校验失败", "sha256 与版本矩阵不一致"),
    ("disk_full", "磁盘空间不足", "剩余 120 MB，需要 1.2 GB"),
)


@pytest.mark.parametrize(("code", "head_keyword", "detail"), DOWNLOAD_FAILURE_CASES)
def test_download_failure_hint_carries_mirror_and_proxy(
    code: str, head_keyword: str, detail: str
) -> None:
    """F2：四类下载失败都要给两条出路，且保持 §1.5 判断三的三段式。"""
    text = KunScan.browser_failure_hint(
        "chromium", detail, platform_label="darwin", arch="arm64", code=code
    )
    segments = text.split(" · ")
    assert len(segments) == 3, f"必须是三段式（缺什么/命令/界面）：{text!r}"

    # 第一段：四类原因各给不同解释，并带上机读码与人读说明
    assert segments[0].startswith(head_keyword), segments[0]
    assert code in segments[0]
    assert detail in segments[0]

    # 两条出路：键名与 setting.ini 逐字一致；并说明默认 task 在安装场景等价直连
    assert "browserMirror" in text
    assert "browserDownloadProxy=system" in text
    assert "task 在安装场景等价直连" in text

    # 第二段仍是可执行命令；第三段是界面入口
    assert "python main.py --browser-setup --engine chromium" in segments[1]
    assert segments[2] == "界面：设置 → 浏览器 → 「下载或更新」或走向导"

    # 这两条只是文案：九键集合不变（没有偷偷新增 ini 键）
    assert len(KunScan.BROWSER_INI_KEYS) == 9
    assert set(KunScan.BROWSER_INI_KEYS) == set(KunScan.BROWSER_INI_DEFAULTS)


def test_offline_failure_hint_prefers_offline_dir_command() -> None:
    """离线缺包那类：命令段先给 --offline-dir（镜像在离线场景不是出路）。"""
    text = KunScan.browser_failure_hint(
        "firefox", "离线目录里没有 firefox-146.0.1-darwin-arm64.zip",
        platform_label="darwin", arch="arm64", code="offline_artifact_missing",
    )
    command_segment = text.split(" · ")[1]
    assert "--offline-dir <zip 目录>" in command_segment
    assert "--mirror <https 镜像>（离线" not in command_segment
    # 两条出路仍然都在（要求 2 的四类一致）
    assert "browserMirror" in text
    assert "browserDownloadProxy=system" in text


def test_install_failure_status_shows_mirror_and_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """安装线程的失败事件走到状态行时，两条出路必须真的出现在用户眼前。"""
    widget = _widget(monkeypatch, report=_report())
    try:
        ui = widget.ui
        ui._browser_install_engine = "chromium"
        ui.applyBrowserInstallEvent(
            SimpleNamespace(state="failed", message="连接超时", reason="download_failed")
        )
        text = ui.browserStatusLabel.text()
        assert text.startswith("安装失败")
        assert "下载 Chrome / Chromium 失败" in text
        assert "browserMirror" in text
        assert "browserDownloadProxy=system" in text
    finally:
        widget.close()
