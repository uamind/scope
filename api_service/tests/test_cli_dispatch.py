"""T15：源码入口 main.py 与打包入口 mainbo.py 的 CLI 分派一致性测试。

不启动 GUI、不真的起服务：monkeypatch libs.KunScan.main 与 api_service.run.main，
验证两个入口共用同一份 dispatch_cli，且各自的默认行为（KunScan.main(1)/(2)）不变。

放 api_service/tests 的原因：本任务 inScope 只含 main.py / mainbo.py / docs/api /
api_service / libs/kunkun_engine，入口分派与 API 服务强相关，这里是最贴近的测试目录。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

#: 仓库根目录（api_service/tests 的上两级）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # pragma: no cover - pytest 的 pythonpath 已覆盖
    sys.path.insert(0, str(ROOT))


def reload_entry(module_name: str) -> Any:
    """重新导入入口模块，避免其它用例的 monkeypatch / 模块缓存影响断言。"""
    sys.modules.pop(module_name, None)
    return importlib.import_module(module_name)


@pytest.fixture
def gui_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """拦截 GUI 入口：记录 KunScan.main 的参数，绝不真的启动 GUI。"""
    kunscan = importlib.import_module("libs.KunScan")
    calls: list[int] = []
    monkeypatch.setattr(kunscan, "main", lambda arg: calls.append(arg))
    return calls


@pytest.fixture
def api_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """拦截 API 入口：记录 api_service.run.main 收到的 argv，不真的监听端口。"""
    api_run = importlib.import_module("api_service.run")
    calls: list[list[str]] = []
    monkeypatch.setattr(api_run, "main", lambda argv: calls.append(list(argv)) or 0)
    return calls


def test_entries_share_one_dispatch_implementation() -> None:
    """main.py 与 mainbo.py 共用同一个 dispatch_cli，打包入口不自己解析标志。"""
    main_module = reload_entry("main")
    mainbo_module = reload_entry("mainbo")

    assert mainbo_module.dispatch_cli is main_module.dispatch_cli
    assert callable(main_module.dispatch_cli)

    mainbo_source = Path(mainbo_module.__file__).read_text(encoding="utf-8")
    for flag_name in ("OAUTH_LAUNCH_FLAG", "API_SERVE_FLAG"):
        assert flag_name not in mainbo_source, (
            "mainbo.py 不允许出现第二份标志解析逻辑（应统一调用 main.dispatch_cli）"
        )


def test_mainbo_without_args_keeps_gui_default(
    gui_calls: list[int], api_calls: list[list[str]]
) -> None:
    """无参数运行打包入口：仍进入 KunScan.main(2)，不触发 API/OAuth 分派。"""
    mainbo_module = reload_entry("mainbo")

    exit_code = mainbo_module.main([])

    assert exit_code == 0
    assert gui_calls == [2], "打包入口默认行为必须保持 KunScan.main(2)"
    assert api_calls == []


def test_main_without_args_keeps_gui_default(
    gui_calls: list[int], api_calls: list[list[str]]
) -> None:
    """无参数运行源码入口：仍进入 KunScan.main(1)（既有行为不变）。"""
    main_module = reload_entry("main")

    exit_code = main_module.main([])

    assert exit_code == 0
    assert gui_calls == [1]
    assert api_calls == []


def test_mainbo_api_serve_dispatches_to_api_service(
    gui_calls: list[int], api_calls: list[list[str]]
) -> None:
    """打包入口带 --api-serve：与源码入口一样分派到 api_service.run.main，不启动 GUI。"""
    main_module = reload_entry("main")
    mainbo_module = reload_entry("mainbo")
    argv = ["--api-serve", "--port", "8797"]

    assert mainbo_module.main(argv) == 0
    assert main_module.main(argv) == 0

    assert api_calls == [argv, argv], "两个入口都必须把 argv 原样交给 API 启动器"
    assert gui_calls == [], "带 --api-serve 时不得进入 GUI"


def test_mainbo_oauth_launch_dispatches_to_oauth(
    monkeypatch: pytest.MonkeyPatch, gui_calls: list[int]
) -> None:
    """打包入口带 --oauth-launch：复用同一分派，走 OAuth 流程而不启动 GUI。"""
    mainbo_module = reload_entry("mainbo")
    oauth = importlib.import_module("libs.oauth_login")
    recorded: dict[str, Any] = {}

    def fake_parse(argv: list[str]) -> object:
        recorded["argv"] = list(argv)
        return object()

    async def fake_run(_args: object) -> int:
        recorded["ran"] = True
        return 0

    monkeypatch.setattr(oauth, "parse_oauth_args", fake_parse)
    monkeypatch.setattr(oauth, "run_oauth_launch", fake_run)
    argv = ["--oauth-launch", "--url", "https://example.com/login"]

    assert mainbo_module.main(argv) == 0
    assert recorded["ran"] is True
    assert recorded["argv"] == argv
    assert gui_calls == []


def test_dispatch_cli_returns_none_without_known_flags() -> None:
    """没有 --oauth-launch / --api-serve 时 dispatch_cli 返回 None（交给默认行为）。"""
    main_module = reload_entry("main")

    assert main_module.dispatch_cli([]) is None
    assert main_module.dispatch_cli(["--help"]) is None


def test_dispatch_cli_api_failure_returns_failure_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API 启动异常必须转成退出码 1（不把堆栈抛给最终用户，保持既有契约）。"""
    main_module = reload_entry("main")
    api_run = importlib.import_module("api_service.run")

    def boom(_argv: list[str]) -> int:
        raise RuntimeError("预期内的启动失败")

    monkeypatch.setattr(api_run, "main", boom)

    assert main_module.dispatch_cli(["--api-serve"]) == 1
