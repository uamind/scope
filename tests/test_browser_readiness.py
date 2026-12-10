"""F1 浏览器内核可用性探针测试（计划书 §三 F1 / §四 F1 / §五）。

覆盖计划书 §三 F1 的四条检查：

1. 探针失败 → `firefox_available=False`（含 `/healthz` 与引擎 R2 两处接线）；
2. 缓存只探一次（计数器断言：连续 3 次判定只真启动 1 次）；
3. 未开 `KUNKUN_BROWSER_PROBE` 时零行为变化（不探测、判定与 2.8.0 一致）；
4. 超时按不可用。

**所有用例都不真启动浏览器**：把 `libs.browser_readiness._launch_and_close`
换成计数器桩——真启动在本机实测会挂起 >35s（计划书 §二），测试里绝不能等它。
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
from loguru import logger

from libs import browser_readiness
from libs.kunkun_engine import session as engine_session

PROBE_ENV = browser_readiness.PROBE_ENV
TIMEOUT_ENV = browser_readiness.PROBE_TIMEOUT_ENV
DEFAULT_TIMEOUT = browser_readiness.DEFAULT_PROBE_TIMEOUT_SECONDS

#: 与 `/healthz` 的 browser 分项契约一致（三字段被 test_api_meta.py:136-141 冻结）。
BROWSER_STATUS_FIELDS = {"firefox_available", "chromium_available", "available"}


def _make_settings(tmp_path: Path):
    """构造指向临时目录的 APISettings（不污染工作区 api_data/）。"""
    from api_service.config import APISettings

    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


def _meta_router():
    return importlib.import_module("api_service.routers.meta")


@pytest.fixture(autouse=True)
def clean_probe_state(monkeypatch: pytest.MonkeyPatch):
    """每个用例从「探针关闭 + 空缓存 + 默认 TTL」开始，避免用例间串味。"""
    monkeypatch.delenv(PROBE_ENV, raising=False)
    monkeypatch.delenv(TIMEOUT_ENV, raising=False)
    monkeypatch.setattr(
        browser_readiness,
        "CACHE_TTL_SECONDS",
        browser_readiness.DEFAULT_CACHE_TTL_SECONDS,
    )
    browser_readiness.clear_cache()
    yield
    browser_readiness.clear_cache()


class LaunchStub:
    """真实启动的替身：记录调用次数与参数，返回预置结果或抛预置异常。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.result: tuple[bool, str] | BaseException = (True, "启动成功（桩）")

    def __call__(self, kernel: str, executable: str, timeout_ms: int):
        self.calls.append((kernel, executable, timeout_ms))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.fixture
def launch_stub(monkeypatch: pytest.MonkeyPatch) -> LaunchStub:
    """把「解析路径 + 真启动」都换成桩，测试永不拉起浏览器。"""
    stub = LaunchStub()
    monkeypatch.setattr(browser_readiness, "_launch_and_close", stub)
    monkeypatch.setattr(
        browser_readiness, "_resolve_executable", lambda kernel: "/fake/browser"
    )
    return stub


@pytest.fixture
def warnings() -> list[str]:
    """捕获 warning 级日志文本（loguru）。"""
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    try:
        yield messages
    finally:
        logger.remove(sink_id)


# --------------------------------------------------------------------------- #
# 1. 开关：默认关，只有真值才开
# --------------------------------------------------------------------------- #


def test_probe_is_disabled_by_default(launch_stub: LaunchStub) -> None:
    """默认（未设环境变量）不启用：判定恒 True，且一次也不启动浏览器。"""
    assert browser_readiness.probe_enabled() is False
    assert browser_readiness.firefox_launchable() is True
    assert browser_readiness.chromium_launchable() is True
    assert browser_readiness.kernel_launchable("firefox") is True
    assert launch_stub.calls == [], "默认关时不得触发任何真实启动"


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "y", "on", " on "])
def test_probe_env_truthy_values_enable_probe(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(PROBE_ENV, value)
    assert browser_readiness.probe_enabled() is True


@pytest.mark.parametrize("value", ["", "0", "false", "off", "no", "2", "enabled"])
def test_probe_env_other_values_keep_probe_disabled(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(PROBE_ENV, value)
    assert browser_readiness.probe_enabled() is False


# --------------------------------------------------------------------------- #
# 2. 超时配置：默认 8s，可覆盖，非法值回落
# --------------------------------------------------------------------------- #


def test_probe_timeout_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert browser_readiness.probe_timeout_seconds() == DEFAULT_TIMEOUT == 8.0

    monkeypatch.setenv(TIMEOUT_ENV, "3.5")
    assert browser_readiness.probe_timeout_seconds() == 3.5

    for bad in ("abc", "0", "-2", "  "):
        monkeypatch.setenv(TIMEOUT_ENV, bad)
        assert browser_readiness.probe_timeout_seconds() == DEFAULT_TIMEOUT


# --------------------------------------------------------------------------- #
# 3. 探针结果：成功 / 失败 / 异常 / 缺可执行文件
# --------------------------------------------------------------------------- #


def test_probe_success_reports_ok(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    monkeypatch.setenv(PROBE_ENV, "1")

    result = browser_readiness.kernel_ready("firefox")

    assert result.ok is True
    assert result.cached is False
    assert result.kernel == "firefox"
    assert "启动成功" in result.detail
    # 默认超时 8s 换算成毫秒传给 launch(timeout=)
    assert launch_stub.calls == [("firefox", "/fake/browser", 8000)]
    assert browser_readiness.firefox_launchable() is True


def test_probe_failure_reports_unavailable_with_one_warning(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub, warnings: list[str]
) -> None:
    """探针失败：ok=False + 恰一条 warning（计划书 §三 F1「失败表现」）。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = (
        False,
        "TimeoutError: Timeout 8000ms exceeded during browserType.launch",
    )

    result = browser_readiness.kernel_ready("firefox")

    assert result.ok is False
    assert result.cached is False
    assert "TimeoutError" in result.detail
    assert len(launch_stub.calls) == 1
    failures = [message for message in warnings if "探针失败" in message]
    assert len(failures) == 1, failures


def test_probe_launch_exception_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """真启动抛异常（本机 `Failed to launch the browser process`）也只降级，不外抛。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = RuntimeError("Failed to launch the browser process")

    result = browser_readiness.kernel_ready("firefox")

    assert result.ok is False
    assert "RuntimeError" in result.detail
    assert "Failed to launch the browser process" in result.detail


def test_probe_without_executable_short_circuits(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """可执行文件都解析不到时不启动，直接判不可用。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    monkeypatch.setattr(browser_readiness, "_resolve_executable", lambda kernel: None)

    result = browser_readiness.kernel_ready("firefox")

    assert result.ok is False
    assert "未找到" in result.detail
    assert launch_stub.calls == []


def test_probe_rejects_unknown_kernel() -> None:
    with pytest.raises(ValueError):
        browser_readiness.kernel_ready("webkit")


def test_chromium_probe_is_supported(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """Chrome 探针实现已备好（本轮不接线，见计划书 §八 #4）。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    result = browser_readiness.kernel_ready("chromium")

    assert result.ok is True
    assert launch_stub.calls[0][0] == "chromium"


# --------------------------------------------------------------------------- #
# 4. TTL 缓存：一次进程只真启动一次
# --------------------------------------------------------------------------- #


def test_cache_probes_only_once(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """连续 3 次判定只触发 1 次真实启动，后两次 cached=True。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    results = [browser_readiness.kernel_ready("firefox") for _ in range(3)]

    assert len(launch_stub.calls) == 1
    assert [result.cached for result in results] == [False, True, True]
    assert {result.ok for result in results} == {True}


def test_cache_keeps_failure_result_too(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """失败结果同样进缓存：不会每次健康检查都重探（否则每次都 +8s）。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = (False, "TimeoutError")

    assert browser_readiness.firefox_launchable() is False
    assert browser_readiness.firefox_launchable() is False
    assert len(launch_stub.calls) == 1


def test_cache_expires_after_ttl(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    monkeypatch.setenv(PROBE_ENV, "1")
    monkeypatch.setattr(browser_readiness, "CACHE_TTL_SECONDS", 0.0)

    browser_readiness.kernel_ready("firefox")
    browser_readiness.kernel_ready("firefox")

    assert len(launch_stub.calls) == 2


def test_clear_cache_forces_new_probe(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    monkeypatch.setenv(PROBE_ENV, "1")

    browser_readiness.kernel_ready("firefox")
    browser_readiness.clear_cache()
    browser_readiness.kernel_ready("firefox")

    assert len(launch_stub.calls) == 2


# --------------------------------------------------------------------------- #
# 5. 硬超时：超时按不可用（不等挂起的启动）
# --------------------------------------------------------------------------- #


def test_probe_timeout_marks_unavailable(
    monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    """启动挂起时按「超时 + 宽限」返回不可用，绝不跟着卡到本机实测的 35–75s。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    monkeypatch.setenv(TIMEOUT_ENV, "0.05")
    monkeypatch.setattr(browser_readiness, "_JOIN_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(
        browser_readiness, "_resolve_executable", lambda kernel: "/fake/browser"
    )

    def _hanging_launch(kernel: str, executable: str, timeout_ms: int):
        time.sleep(0.6)
        return (True, "迟到的成功")

    monkeypatch.setattr(browser_readiness, "_launch_and_close", _hanging_launch)

    started = time.monotonic()
    result = browser_readiness.kernel_ready("firefox")
    elapsed = time.monotonic() - started

    assert result.ok is False
    assert "超时" in result.detail
    assert elapsed < 0.6, f"探针必须硬超时返回，实际耗时 {elapsed:.2f}s"
    assert [message for message in warnings if "探针失败" in message]


# --------------------------------------------------------------------------- #
# 6. 两处接线同源：/healthz 与引擎 R2 回退
# --------------------------------------------------------------------------- #


def _patch_path_resolvers(
    monkeypatch: pytest.MonkeyPatch, firefox_path: str | None
) -> None:
    """两处调用点的路径解析一起打桩（meta 是 from-import 绑定，需分别打）。"""
    monkeypatch.setattr(
        _meta_router(), "resolve_firefox_path", lambda base: firefox_path
    )
    monkeypatch.setattr(
        engine_session.browser_paths,
        "resolve_firefox_path",
        lambda base: firefox_path,
    )


@pytest.mark.parametrize(
    ("launch_result", "expected"),
    [
        pytest.param((True, "启动成功（桩）"), True, id="launch-ok"),
        pytest.param((False, "TimeoutError: 8000ms"), False, id="launch-fail"),
    ],
)
def test_healthz_and_engine_share_one_probe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    launch_stub: LaunchStub,
    launch_result: tuple[bool, str],
    expected: bool,
) -> None:
    """healthz 与引擎 R2 判定同源：同一份探针缓存，只真启动一次。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = launch_result
    _patch_path_resolvers(monkeypatch, "/fake/firefox")

    status = _meta_router().resolve_browser_status(_make_settings(tmp_path))
    engine_view = engine_session._firefox_available()

    assert status.firefox_available is expected
    assert engine_view is expected
    assert len(launch_stub.calls) == 1, "两处必须共用一份探针结果（同源）"


def test_healthz_warns_once_when_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    launch_stub: LaunchStub,
    warnings: list[str],
) -> None:
    """探针失败 → firefox_available=False + 一条 warning（healthz 与引擎合计一条）。"""
    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = (False, "TimeoutError: 8000ms")
    _patch_path_resolvers(monkeypatch, "/fake/firefox")

    _meta_router().resolve_browser_status(_make_settings(tmp_path))
    engine_session._firefox_available()

    assert len([message for message in warnings if "探针失败" in message]) == 1


def test_two_wiring_points_unchanged_when_probe_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, launch_stub: LaunchStub
) -> None:
    """未开探针：两处都只判路径（与 2.8.0 逐字一致），一次启动都不发生。"""
    settings = _make_settings(tmp_path)
    _patch_path_resolvers(monkeypatch, "/fake/firefox")

    assert _meta_router().resolve_browser_status(settings).firefox_available is True
    assert engine_session._firefox_available() is True
    assert launch_stub.calls == []

    # 路径缺失时同样只看路径：两处都为 False，也不触发探针。
    _patch_path_resolvers(monkeypatch, None)
    assert _meta_router().resolve_browser_status(settings).firefox_available is False
    assert engine_session._firefox_available() is False
    assert launch_stub.calls == []


def test_healthz_browser_block_keeps_three_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, launch_stub: LaunchStub
) -> None:
    """探针启用且失败时 /healthz 只改取值、不加字段（BrowserStatus 三字段冻结）。"""
    from fastapi.testclient import TestClient

    from api_service import storage
    from api_service.main import create_app

    monkeypatch.setenv(PROBE_ENV, "1")
    launch_stub.result = (False, "TimeoutError: 8000ms")
    _patch_path_resolvers(monkeypatch, "/fake/firefox")

    application = create_app(_make_settings(tmp_path))
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            body = client.get("/healthz").json()
    finally:
        storage.close_connections()

    browser_status = body["data"]["browser"]
    assert set(browser_status) == BROWSER_STATUS_FIELDS
    assert browser_status["firefox_available"] is False
    assert "detail" not in browser_status


# --------------------------------------------------------------------------- #
# 7. kernel_ready 的显式 executable / timeout（计划书 §4.3 闸门⑧ / t25 F1）
# --------------------------------------------------------------------------- #


def test_kernel_ready_uses_explicit_executable(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """显式 executable：直接探测该文件，不再走 _resolve_executable 解析路径。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    def _forbidden(_kernel: str) -> str | None:
        raise AssertionError("显式 executable 时不应再解析本机路径")

    monkeypatch.setattr(browser_readiness, "_resolve_executable", _forbidden)

    result = browser_readiness.kernel_ready("chromium", executable="/opt/managed/chrome")

    assert result.ok is True
    assert result.cached is False
    assert launch_stub.calls == [("chromium", "/opt/managed/chrome", 8000)]


def test_kernel_ready_explicit_executable_cache_keyed_by_path(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """显式 executable 的缓存按路径单独成键：换路径必须重探，同路径才命中缓存。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    first = browser_readiness.kernel_ready("firefox", executable="/a/firefox")
    again = browser_readiness.kernel_ready("firefox", executable="/a/firefox")
    other = browser_readiness.kernel_ready("firefox", executable="/b/firefox")

    assert [result.cached for result in (first, again, other)] == [False, True, False]
    assert [call[1] for call in launch_stub.calls] == ["/a/firefox", "/b/firefox"]


def test_kernel_ready_explicit_executable_does_not_pollute_default_cache(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub
) -> None:
    """显式路径的探测不会填充「默认解析路径」那条缓存。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    browser_readiness.kernel_ready("firefox", executable="/a/firefox")
    default = browser_readiness.kernel_ready("firefox")

    assert default.cached is False
    assert launch_stub.calls[-1] == ("firefox", "/fake/browser", 8000)


def test_kernel_ready_timeout_override_and_invalid_fallback(
    monkeypatch: pytest.MonkeyPatch, launch_stub: LaunchStub, warnings: list[str]
) -> None:
    """timeout 覆盖硬超时；非正数回落默认并留一条 warning。"""
    monkeypatch.setenv(PROBE_ENV, "1")

    browser_readiness.kernel_ready("firefox", executable="/x", timeout=0.5)
    assert launch_stub.calls[-1][2] == 500

    browser_readiness.clear_cache()
    browser_readiness.kernel_ready("firefox", executable="/x", timeout=0)
    assert launch_stub.calls[-1][2] == 8000
    assert any("不是正数" in message for message in warnings)

