"""浏览器内核可选（browserEngine）：持久化与勾选链路验收。

计划书 §7.3 新增用例（本文件覆盖 #1-#4 与 #6/#8/#9/#10/#11）：
1. test_browser_engine_ini_roundtrip        —— ini 往返 + 勾选态读回
2. test_chrome_choice_persists_and_drives_kernel —— 勾选写盘并驱动内核
3. test_invalid_browser_engine_falls_back_to_auto —— 非法值回落 auto，不反切 Chromium
4. test_legacy_chrome_key_is_ignored       —— 旧键 chrome 被忽略（字符串 truthy 不再反切）
6. test_iphone_with_explicit_chromium_warns_and_marks_mismatch
8. test_engine_mismatch_is_false_on_normal_path
9. test_kernel_is_observable_in_result
10. test_gui_choice_does_not_leak_into_api_task
11. test_api_task_with_explicit_chromium_uses_chrome

默认内核不变：缺键 = auto = Firefox 优先；只有显式选择才切 Chromium。
"""

import asyncio
import os
import pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from libs import KunScan
from libs.kunkun_engine import session as engine_session
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.hooks import TaskHooks
from libs.kunkun_engine.planner import PlanBundle
from libs.kunkun_engine.runner import TaskRunner
from libs.kunkun_engine.spec import (
    PlannedDevice,
    PlannedVisit,
    TaskPlan,
    TaskSpec,
    VisitResult,
    spec_digest,
)

DEVICE = {
    "userAgent": (
        "Mozilla/5.0 (Linux; Android 14; SM-G991B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
    ),
    "width": 393,
    "height": 873,
    "pixelRatio": 3.0,
    "platform": "Linux aarch64",
    "renderer": "Adreno (TM) 730",
}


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

    def warning(self, message, *args, **kwargs) -> None:
        self._record(message, args)

    def info(self, message, *args, **kwargs) -> None:
        self._record(message, args)

    def error(self, message, *args, **kwargs) -> None:
        self._record(message, args)

    def debug(self, message, *args, **kwargs) -> None:
        self._record(message, args)

    def __getattr__(self, name):  # loguru 的其他级别/方法：静默吞掉
        def _noop(message, *args, **kwargs) -> None:
            return None

        return _noop


def _app():
    return QApplication.instance() or QApplication([])


def _write_ini(
    tmp_path: pathlib.Path,
    *,
    browser_engine: str | None = "auto",
    legacy_chrome: str | None = None,
) -> pathlib.Path:
    """以 creIni 的真实格式生成 setting.ini，再按场景改写内核键。

    browser_engine=None 表示「ini 里没有 browserEngine 键」（全部存量用户的形态）。
    """
    _app()
    seed = KunScan.Ui_Widget()
    path = tmp_path / "setting.ini"
    seed.creIni(str(path))
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        key = stripped.partition("=")[0].strip()
        if key in {KunScan.BROWSER_ENGINE_INI_KEY, KunScan.LEGACY_CHROME_INI_KEY}:
            continue
        lines.append(line)
    if browser_engine is not None:
        lines.append(f"{KunScan.BROWSER_ENGINE_INI_KEY} = {browser_engine}")
    if legacy_chrome is not None:
        lines.append(f"{KunScan.LEGACY_CHROME_INI_KEY} = {legacy_chrome}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _widget(monkeypatch: pytest.MonkeyPatch, ini_path: pathlib.Path):
    """构造真实 Widget，但把 ini 路径指向临时文件（不碰仓库里的 setting.ini）。"""
    _app()
    monkeypatch.setattr(KunScan, "cPath", ini_path)
    return KunScan.Widget()


def _capture_open_session(
    monkeypatch: pytest.MonkeyPatch, *, firefox_available: bool
) -> dict:
    """把 KunScan.open_session 换成参数捕获，避免真起浏览器。"""
    captured: dict = {}
    monkeypatch.setattr(
        KunScan, "BROWSER_PATH", "/fake/firefox" if firefox_available else None
    )
    # 启动前可用性检查读模块级 CHROME_PATH；固定给假路径，测试不依赖宿主机。
    monkeypatch.setattr(KunScan, "CHROME_PATH", "/fake/chrome")

    async def fake_open_session(options, **kwargs):
        captured["options"] = options
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(KunScan, "open_session", fake_open_session)
    return captured


def _ini_keys(path: pathlib.Path) -> list[str]:
    return [
        line.split(" = ")[0]
        for line in path.read_text(encoding="utf-8").splitlines()
        if " = " in line
    ]


def test_browser_engine_ini_roundtrip(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.3 #1：写 chromium → 勾选；写 auto → 不勾选；往返写盘后键只出现一次。"""
    ini = _write_ini(tmp_path, browser_engine="chromium")
    widget = _widget(monkeypatch, ini)
    try:
        ui = widget.ui
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_CHROMIUM
        assert ui.chrome is True
        assert ui.chromeCheckBox.isChecked() is True

        # 取消勾选 → auto：写回 ini 且不再有第二个内核键
        ui.chromeCheckBox.setChecked(False)
        ui.chromeChange()
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        assert ui.chrome is False
        ui.saveIni(str(ini))

        keys = _ini_keys(ini)
        assert keys.count(KunScan.BROWSER_ENGINE_INI_KEY) == 1
        assert f"{KunScan.BROWSER_ENGINE_INI_KEY} = auto" in ini.read_text(
            encoding="utf-8"
        )
        assert KunScan.LEGACY_CHROME_INI_KEY not in keys
    finally:
        widget.close()

    # 往返：重新读盘后 auto 仍是不勾选
    reopened = _widget(monkeypatch, ini)
    try:
        assert reopened.ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        assert reopened.ui.chromeCheckBox.isChecked() is False
    finally:
        reopened.close()

    # 反向：chromium 从头读回就是勾选（GUI 显示与实际一致）
    chromium_dir = tmp_path / "chromium-case"
    chromium_dir.mkdir()
    ini_chromium = _write_ini(chromium_dir, browser_engine="chromium")
    checked = _widget(monkeypatch, ini_chromium)
    try:
        assert checked.ui.browserEngine == KunScan.BROWSER_ENGINE_CHROMIUM
        assert checked.ui.chromeCheckBox.isChecked() is True
    finally:
        checked.close()


def test_chrome_choice_persists_and_drives_kernel(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.3 #2：勾选 → engine/kernel 都是 chromium；取消 → auto/firefox（Firefox 可用时）。"""
    ini = _write_ini(tmp_path, browser_engine="auto")
    widget = _widget(monkeypatch, ini)
    saves: list[object] = []
    try:
        ui = widget.ui
        real_save = ui.saveIni

        def _recording_save(path=None):
            saves.append(path)
            return real_save(path)

        monkeypatch.setattr(ui, "saveIni", _recording_save)
        captured = _capture_open_session(monkeypatch, firefox_available=True)
        real_select = KunScan.select_engine
        intents: list[str] = []

        def _recording_select(**kwargs):
            intents.append(kwargs["engine"])
            return real_select(**kwargs)

        monkeypatch.setattr(KunScan, "select_engine", _recording_select)

        ui.chromeCheckBox.setChecked(True)
        ui.chromeChange()
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_CHROMIUM
        assert ui.chrome is True
        assert saves, "勾选内核选择必须写盘，否则重启后丢失"
        assert "browserEngine = chromium" in ini.read_text(encoding="utf-8")

        asyncio.run(
            KunScan.open_browser_driver(
                url="https://example.com/landing",
                proxy=None,
                device=DEVICE,
                chrome=ui.chrome,
                headless=True,
            )
        )
        assert intents[-1] == "chromium"  # 勾选 = 显式 chromium 意图
        assert captured["options"].engine == "chromium"
        assert captured["options"].kernel == "chromium"

        ui.chromeCheckBox.setChecked(False)
        ui.chromeChange()
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        assert ui.chrome is False
        assert "browserEngine = auto" in ini.read_text(encoding="utf-8")

        asyncio.run(
            KunScan.open_browser_driver(
                url="https://example.com/landing",
                proxy=None,
                device=DEVICE,
                chrome=ui.chrome,
                headless=True,
            )
        )
        assert intents[-1] == "auto"  # 取消 = 交回默认判定（auto）
        assert captured["options"].kernel == "firefox"
        assert captured["options"].driver == "playwright"
    finally:
        widget.close()


@pytest.mark.parametrize("bad_value", ["chrome", "True", "", "yes"])
def test_invalid_browser_engine_falls_back_to_auto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, bad_value: str
) -> None:
    """§7.3 #3：非法值归一为 auto，有 warning，且绝不变成 chromium。"""
    recorder = _LogRecorder()
    monkeypatch.setattr(KunScan, "logger", recorder)
    ini = _write_ini(tmp_path, browser_engine=bad_value)
    widget = _widget(monkeypatch, ini)
    try:
        ui = widget.ui
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        assert ui.chrome is False
        assert ui.chromeCheckBox.isChecked() is False
        assert any(
            KunScan.BROWSER_ENGINE_INI_KEY in message and "auto" in message
            for message in recorder.messages
        ), recorder.messages
    finally:
        widget.close()


@pytest.mark.parametrize("legacy_value", ["False", "True"])
def test_legacy_chrome_key_is_ignored(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, legacy_value: str
) -> None:
    """§7.3 #4：ini 只有旧键 chrome → 不反切 Chromium，内核仍是 Firefox，且有废弃提示。"""
    recorder = _LogRecorder()
    monkeypatch.setattr(KunScan, "logger", recorder)
    ini = _write_ini(tmp_path, browser_engine=None, legacy_chrome=legacy_value)
    assert KunScan.BROWSER_ENGINE_INI_KEY not in ini.read_text(encoding="utf-8")
    widget = _widget(monkeypatch, ini)
    try:
        ui = widget.ui
        assert ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        assert ui.chrome is False
        assert ui.chromeCheckBox.isChecked() is False
        assert any(
            "旧键" in message or "已废弃" in message for message in recorder.messages
        ), recorder.messages

        captured = _capture_open_session(monkeypatch, firefox_available=True)
        asyncio.run(
            KunScan.open_browser_driver(
                url="https://example.com/landing",
                proxy=None,
                device=DEVICE,
                chrome=ui.chrome,
                headless=True,
            )
        )
        assert captured["options"].kernel == "firefox"
    finally:
        widget.close()


# ---------------------------------------------------------------------------
# 引擎链路验收（session / runner）：只替换浏览器启动与访问编排，不起真浏览器
# ---------------------------------------------------------------------------

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)


class _RecordingLog:
    """TaskHooks.log sink：收集级别与文案。"""

    def __init__(self) -> None:
        self.entries: list[tuple[str, str]] = []

    def on_log(self, level, message, context=None) -> None:
        self.entries.append((str(level).lower(), str(message)))

    def warnings(self) -> list[str]:
        return [text for level, text in self.entries if level in {"warning", "warn"}]


class _FakePage:
    url = "https://example.com/landing"


class _FakeContext:
    def set_default_navigation_timeout(self, ms: int) -> None:
        self.nav_timeout = ms

    async def new_page(self):
        return _FakePage()


class _FakeDriver:
    async def new_context(self):
        return _FakeContext()

    async def close(self) -> None:
        return None


def _device(user_agent: str = DEVICE["userAgent"], platform: str = "Linux aarch64") -> dict:
    return {**DEVICE, "userAgent": user_agent, "platform": platform}


def _patch_engine_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    chrome_available: bool = True,
    firefox_available: bool = True,
) -> list:
    """替换浏览器启动、指纹注入与访问编排，只保留内核选择与结果组装。"""
    launched: list = []

    async def fake_open_session(options, **kwargs):
        launched.append(options)
        return _FakeDriver()

    async def fake_ruln(*args, **kwargs):
        return None

    async def fake_visit(*args, **kwargs):
        return True

    monkeypatch.setattr(engine_session, "open_session", fake_open_session)
    monkeypatch.setattr(engine_session, "_chrome_available", lambda: chrome_available)
    monkeypatch.setattr(engine_session, "_firefox_available", lambda: firefox_available)
    monkeypatch.setattr(engine_session.Ruln, "wechatRulnAsync", fake_ruln)
    monkeypatch.setattr(engine_session, "perform_page_visit_sequence", fake_visit)
    return launched


def _task_spec(*, engine: str, target: str = "https://example.com/landing") -> TaskSpec:
    return TaskSpec(
        target={"url": target},
        scan_mode="wechat",
        visits={"task_count": 1, "scan_count": {"min": 1, "max": 1}},
        dwell={"min_seconds": 1, "max_seconds": 1},
        interval={"min_seconds": 0, "max_seconds": 0},
        device={"engine": engine, "random_device": False},
        browser={"headless": True},
        output={"report": False, "screenshots": False},
        automation={
            "captcha": {"enabled": False},
            "simulate_click": {"enabled": False},
            "auto_reply": {"enabled": False},
        },
    )


def _run_engine_session(spec: TaskSpec, device: dict, hooks=None):
    return asyncio.run(
        engine_session.run_session(spec, device, None, TaskContext(), hooks)
    )


def _plan_bundle(spec: TaskSpec, device: dict, *, platform: str = "Android") -> PlanBundle:
    visit = PlannedVisit(
        visit_index=1,
        target_url=spec.target.all_urls()[0],
        device=PlannedDevice(
            id="device-001",
            platform=platform,
            user_agent=device["userAgent"],
            engine=spec.device.engine,
        ),
        proxy=None,
        scan_count=1,
        dwell_seconds=1,
        interval_seconds=0,
    )
    plan = TaskPlan(
        spec=spec,
        spec_digest=spec_digest(spec),
        scan_mode=spec.scan_mode,
        targets=[visit.target_url],
        visits=[visit],
    )
    return PlanBundle(plan=plan, devices=[device])


def test_iphone_with_explicit_chromium_warns_and_marks_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§7.3 #6：iPhone UA + 显式 chromium → kernel=chromium、engine_mismatch=True、有 warning。"""
    _patch_engine_session(monkeypatch, chrome_available=True, firefox_available=True)
    log_sink = _RecordingLog()

    result = _run_engine_session(
        _task_spec(engine="chromium"),
        _device(IPHONE_UA, platform="iPhone"),
        TaskHooks(log=log_sink),
    )

    assert result.ok is True
    assert result.kernel == "chromium"
    assert result.backend == "nodriver"
    assert result.engine_mismatch is True
    assert any(
        ("iOS" in message) or ("家族不一致" in message)
        for message in log_sink.warnings()
    ), log_sink.entries
    # 冲突只用 engine_mismatch + 日志表达，VisitResult 保持 18 字段（不新增 warnings）。
    assert "warnings" not in VisitResult.model_fields


def test_engine_mismatch_is_false_on_normal_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§7.3 #8：Android + chromium → False；auto 路径恒为 False。"""
    _patch_engine_session(monkeypatch, chrome_available=True, firefox_available=True)

    explicit = _run_engine_session(_task_spec(engine="chromium"), _device())
    assert explicit.kernel == "chromium"
    assert explicit.engine_mismatch is False

    auto_log = _RecordingLog()
    auto = _run_engine_session(
        _task_spec(engine="auto"), _device(), TaskHooks(log=auto_log)
    )
    assert auto.kernel == "firefox"
    assert auto.engine_mismatch is False
    assert auto_log.warnings() == []


def test_kernel_is_observable_in_result(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.3 #9：VisitResult.kernel/backend 可读，且对外 TaskResultItem 仍是 14 字段。"""
    from api_service.routers.tasks import TaskResultItem

    _patch_engine_session(monkeypatch, chrome_available=True, firefox_available=True)
    spec = _task_spec(engine="chromium")
    bundle = _plan_bundle(spec, _device())
    log_sink = _RecordingLog()
    runner = TaskRunner(
        session_factory=engine_session.run_session,
        plan_builder=lambda _spec: bundle,
        run_root=tmp_path,
        run_id="kernel-observable",
    )

    summary = asyncio.run(runner.run_task(spec, TaskHooks(log=log_sink), None))

    assert summary.failed == 0
    result = summary.visit_results[0]
    assert (result.kernel, result.backend) == ("chromium", "nodriver")
    assert result.engine_mismatch is False
    assert {"kernel", "backend", "engine_mismatch"} <= set(result.model_dump())
    assert len(VisitResult.model_fields) == 18
    assert len(TaskResultItem.model_fields) == 14
    assert any("内核分布" in message for _level, message in log_sink.entries)


def test_gui_choice_does_not_leak_into_api_task(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.3 #10：桌面 ini 选了 Chrome，spec.device.engine=auto 仍走 auto（不跨层）。"""
    ini = _write_ini(tmp_path, browser_engine="chromium")
    widget = _widget(monkeypatch, ini)
    try:
        assert widget.ui.chromeCheckBox.isChecked() is True  # GUI 已选 Chrome
        _patch_engine_session(monkeypatch, chrome_available=True, firefox_available=True)
        real_select = engine_session.select_engine
        intents: list[str] = []

        def _recording_select(**kwargs):
            intents.append(kwargs["engine"])
            return real_select(**kwargs)

        monkeypatch.setattr(engine_session, "select_engine", _recording_select)
        spec = _task_spec(engine="auto")

        # 分支①：Firefox 可用 → 默认内核仍是 Firefox
        firefox_case = _run_engine_session(spec, _device())
        assert intents[-1] == "auto", "API 任务不得继承桌面勾选态"
        assert firefox_case.kernel == "firefox"
        assert firefox_case.engine_mismatch is False

        # 分支②：Firefox 不可用 → R2 既有回退成 chromium，但不是桌面偏好在起作用
        _patch_engine_session(
            monkeypatch, chrome_available=True, firefox_available=False
        )
        r2_log = _RecordingLog()
        fallback = _run_engine_session(spec, _device(), TaskHooks(log=r2_log))
        assert intents[-1] == "auto"
        assert fallback.kernel == "chromium"
        assert fallback.engine_mismatch is False
        assert all(
            "GUI" not in message and "桌面" not in message
            for _level, message in r2_log.entries
        ), r2_log.entries
    finally:
        widget.close()


def test_api_task_with_explicit_chromium_uses_chrome(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§7.3 #11：同一台机器 ini=auto，spec.device.engine=chromium → kernel=chromium。"""
    ini = _write_ini(tmp_path, browser_engine="auto")
    widget = _widget(monkeypatch, ini)
    try:
        assert widget.ui.browserEngine == KunScan.BROWSER_ENGINE_AUTO
        _patch_engine_session(monkeypatch, chrome_available=True, firefox_available=True)
        real_select = engine_session.select_engine
        intents: list[str] = []

        def _recording_select(**kwargs):
            intents.append(kwargs["engine"])
            return real_select(**kwargs)

        monkeypatch.setattr(engine_session, "select_engine", _recording_select)

        result = _run_engine_session(_task_spec(engine="chromium"), _device())

        # 必须走「显式 chromium」入口：auto + 勾选位也会选到 chromium，
        # 只看 kernel 无法区分两条入口，所以同时锁 select_engine 收到的意图。
        assert intents[-1] == "chromium"
        assert result.ok is True
        assert result.kernel == "chromium"
        assert result.backend == "nodriver"
    finally:
        widget.close()

