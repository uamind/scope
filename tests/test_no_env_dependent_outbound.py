"""回环请求不吃 NO_PROXY 的回归防线（t24）。

背景：httpx 0.28 在 trust_env=True 时会把 NO_PROXY 的每一项解析成 URLPattern；
带方括号的 IPv6（[::1]）会让 httpx.get(...) / httpx.Client(...) 在**建对象阶段**
就抛 InvalidURL: Invalid port: ':1]'。

t18 修的是**产品侧**（api_service/events.py 的 webhook 归一、routers/instances.py 的
回环探活 trust_env=False）；t24 修的是**测试夹具自己**——
tests/test_instances_acceptance.py 与 tests/test_instances_p1_acceptance.py 里每个打
127.0.0.1 的 httpx 调用都改成显式 trust_env=False。

本文件两道防线：

1. **AST 扫描**（防回潮）：上述两个文件里任何一个 httpx 调用点缺少
   trust_env=False 都直接失败——新增一条没写 trust_env 的回环请求会立刻变红；
2. **注入式用例**：用 shim 替换模块里的 httpx，直接走 _client() 的构造路径断言
   kwargs['trust_env'] is False；再用反向用例证明「不传 trust_env 在 hostile 环境下
   会抛 InvalidURL」，锁定修复的必要性。

刻意**不**加 tests/conftest.py 的自动清理环境夹具：要的是调用点显式正确，
而不是把环境藏起来（api_service/tests 的那条夹具与本次讨论无关，保留）。
"""

from __future__ import annotations

import ast
import socket
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest

from api_service.config import APISettings

#: 仓库根（tests/ 的上一级）
REPO_ROOT = Path(__file__).resolve().parents[1]
#: 本次修的两个实例验收集（其余 tests/ 文件不在 t24 范围）
TARGET_FILES = (
    "tests/test_instances_acceptance.py",
    "tests/test_instances_p1_acceptance.py",
)
#: 会产生「出站连接」的 httpx 入口（Timeout/URL 这类纯值构造不算）
HTTPX_CALL_NAMES = frozenset(
    {
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
        "request",
        "stream",
        "Client",
        "AsyncClient",
    }
)


def _iter_httpx_calls(path: Path) -> Iterator[tuple[ast.Call, str]]:
    """产出文件里所有 httpx.<name>(...) 调用（含 Client/AsyncClient 构造）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Name):
            continue
        if func.value.id == "httpx" and func.attr in HTTPX_CALL_NAMES:
            yield node, func.attr


def _passes_trust_env_false(node: ast.Call) -> bool:
    """调用是否显式传了 trust_env=False（关键字参数形式）。"""
    for keyword in node.keywords:
        if keyword.arg == "trust_env":
            return isinstance(keyword.value, ast.Constant) and keyword.value.value is False
    return False


def test_every_httpx_call_in_instance_acceptance_disables_env_proxies() -> None:
    """两个实例验收文件的每个 httpx 调用点都必须显式 trust_env=False。"""
    checked: list[str] = []
    for relative in TARGET_FILES:
        path = REPO_ROOT / relative
        assert path.is_file(), relative
        for node, name in _iter_httpx_calls(path):
            checked.append(f"{relative}:{node.lineno} httpx.{name}")
            assert _passes_trust_env_false(node), (
                f"{relative}:{node.lineno} 的 httpx.{name}(...) 缺 trust_env=False："
                "本机回环请求不该走用户代理（NO_PROXY 含 [::1] 时会在建对象阶段抛 InvalidURL）"
            )
    # 扫描数下限：防止文件被改名/清空后这条用例「空跑通过」
    assert len(checked) >= 5, checked


def test_p1_acceptance_client_factory_builds_without_env_proxies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """注入式：_client() 构造路径的 kwargs 里必须有 trust_env=False。"""
    import test_instances_p1_acceptance as p1  # noqa: PLC0415 - 只在用例内 import（模块较重）

    captured: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc: Any) -> bool:
            return False

    class _Shim:
        """替掉模块里的 httpx：只实现 _client() 用到的那三个入口。"""

        Client = _FakeClient

        @staticmethod
        def Timeout(*args: Any, **kwargs: Any) -> tuple[Any, Any]:
            return ("timeout", args, kwargs)

    monkeypatch.setattr(p1, "httpx", _Shim)
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    live = p1.LiveApi(
        base_url="http://127.0.0.1:9",
        settings=settings,
        token="t",
        launcher=object(),  # 只为构造数据类，不启动任何东西
    )

    client = p1._client(live)

    assert isinstance(client, _FakeClient)
    assert captured["trust_env"] is False
    assert captured["base_url"] == "http://127.0.0.1:9"
    assert captured["headers"]["Authorization"] == "Bearer t"


def test_hostile_no_proxy_breaks_plain_call_but_not_explicit_trust_env_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反向锁定：hostile NO_PROXY 下默认调用在建对象阶段炸；显式 trust_env=False 只报连接错误。"""
    monkeypatch.setenv("NO_PROXY", "[::1],localhost")
    monkeypatch.setenv("no_proxy", "[::1],localhost")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/healthz"

    # 未归一且默认 trust_env：httpx 解析 NO_PROXY 时抛 InvalidURL（不是连接错误）
    with pytest.raises(httpx.InvalidURL):
        httpx.get(url, timeout=0.2)

    # 显式 trust_env=False：不再解析用户代理环境，失败类型变成「连不上」——证明修复点正确
    with pytest.raises(httpx.ConnectError):
        httpx.get(url, timeout=0.2, trust_env=False)
