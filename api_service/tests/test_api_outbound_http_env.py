"""出站 HTTP 对 NO_PROXY 方括号条目的健壮性（t18）。

背景：httpx 0.28 在 trust_env=True 时会把 NO_PROXY 的每一项解析成 URLPattern；
带方括号的 IPv6（[::1]、[2001:db8::1]）会让 httpx.Client(...) / AsyncClient(...) 在
**建对象阶段**就抛 InvalidURL: Invalid port: ':1]'。真实用户（NO_PROXY=…,[::1],…）会因此：

- 实例探活 500：api_service/routers/instances.py 的两处回环调试端点透传；
- webhook 一次都投不出去：api_service/events.py 的 deliver_webhook。

修复口径（t18）：

1. **回环探测**（instances.py 两处）显式 trust_env=False：探测本机不该走用户代理，
   同时从根上免疫这个坑；
2. **webhook**（events.py）保留 trust_env（企业出网要靠系统代理），但在建 client
   之前把 NO_PROXY/no_proxy 里 httpx 解析不了的条目归一掉，合法条目逐字保留。

本文件的用例都显式把环境设成「含 [::1]」的形状：即使 api_service/tests/conftest.py
的会话夹具会把测试进程的 NO_PROXY 去噪，这里的断言也证明**产品代码**自己已经修好。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from api_service import events as events_module
from api_service import mcp_server
from api_service import no_proxy as no_proxy_module
from api_service import storage
from api_service.config import APISettings
from api_service.events import _sanitize_no_proxy, deliver_webhook
from api_service.routers import instances as instances_module
from api_service.supervisor import create_task_row, get_task_record, update_task_status
from libs.kunkun_engine.spec import TaskSpec, TaskState

#: 真机上踩到的形状（部分工具链会把 [::1] 写进 NO_PROXY）
HOSTILE_NO_PROXY = "localhost,[::1],127.0.0.1"


@pytest.fixture
def hostile_no_proxy(monkeypatch: pytest.MonkeyPatch) -> str:
    """把进程环境设成「httpx 会炸」的形状（含方括号 IPv6），退出时由 monkeypatch 还原。"""
    monkeypatch.setenv("NO_PROXY", HOSTILE_NO_PROXY)
    monkeypatch.setenv("no_proxy", HOSTILE_NO_PROXY)
    return HOSTILE_NO_PROXY


def make_settings(tmp_path: Path) -> APISettings:
    """临时数据目录的配置（不污染工作区 api_data/）。"""
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


def build_spec(callback_url: str | None = None) -> TaskSpec:
    """构造一个合法的 TaskSpec；callback_url 可选（webhook 用例使用）。"""
    payload: dict[str, Any] = {
        "target": {"url": "https://example.com/landing"},
        "browser": {"tag": "t18-outbound"},
    }
    if callback_url is not None:
        payload["output"] = {"callback_url": callback_url}
    return TaskSpec.model_validate(payload)


def create_succeeded_task(settings: APISettings, callback_url: str) -> str:
    """插入一行已成功的任务（webhook 只投递终态任务）。"""
    task_id = create_task_row(spec=build_spec(callback_url), db_path=settings.db_path)
    update_task_status(
        task_id,
        TaskState.SUCCEEDED,
        db_path=settings.db_path,
        summary={"planned_visits": 1},
    )
    return task_id


# --------------------------------------------------------------------------- #
# 1. 先证明「坑是真的」（否则下面的修复断言没有意义）
# --------------------------------------------------------------------------- #


def test_bracketed_no_proxy_breaks_default_httpx_clients(hostile_no_proxy: str) -> None:
    """NO_PROXY 含 [::1] 时：默认 trust_env 的 Client/AsyncClient 在建对象阶段就炸。"""
    with pytest.raises(httpx.InvalidURL):
        httpx.Client(timeout=1.0)
    with pytest.raises(httpx.InvalidURL):
        httpx.AsyncClient(timeout=1.0)

    # trust_env=False 免疫；归一之后默认构造也恢复
    httpx.Client(timeout=1.0, trust_env=False).close()
    assert _sanitize_no_proxy() == ("NO_PROXY", "no_proxy")
    httpx.Client(timeout=1.0).close()


# --------------------------------------------------------------------------- #
# 2. 回环探测：instances.py 两处必须 trust_env=False
# --------------------------------------------------------------------------- #


def test_direct_version_probe_is_immune_to_hostile_no_proxy(
    hostile_no_proxy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_direct_version（直连 /json/version 透传）用 trust_env=False，且能拿到 payload。"""
    real_client = httpx.Client
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/json/version"
        return httpx.Response(200, json={"Browser": "Chrome/145.0.7632.46"})

    def fake_client(**kwargs: Any) -> httpx.Client:
        captured.update(kwargs)
        # 先按真实生产路径构造一次（不带 transport）：trust_env 若没关，这里就会抛 InvalidURL
        guard = real_client(**kwargs)
        guard.close()
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(instances_module.httpx, "Client", fake_client)

    payload = instances_module._direct_version("http://127.0.0.1:9222")

    assert captured["trust_env"] is False
    assert payload == {"Browser": "Chrome/145.0.7632.46"}


def test_direct_targets_probe_is_immune_to_hostile_no_proxy(
    hostile_no_proxy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_direct_targets（直连 /json/list 透传）同样 trust_env=False，并返回 target 列表。"""
    real_client = httpx.Client
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/json/list"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "page-1",
                    "type": "page",
                    "url": "about:blank",
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/page-1",
                }
            ],
        )

    def fake_client(**kwargs: Any) -> httpx.Client:
        captured.update(kwargs)
        guard = real_client(**kwargs)
        guard.close()
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(instances_module.httpx, "Client", fake_client)

    targets = instances_module._direct_targets("http://127.0.0.1:9222")

    assert captured["trust_env"] is False
    assert targets is not None and len(targets) == 1
    assert targets[0]["id"] == "page-1"


# --------------------------------------------------------------------------- #
# 3. NO_PROXY 归一函数：只删方括号条目，合法值逐字不动
# --------------------------------------------------------------------------- #


def test_sanitize_no_proxy_filters_only_bracketed_entries() -> None:
    """只过滤含 '[' 的条目（httpx 解析不了），其余条目与顺序逐字保留。"""
    environ = {
        "NO_PROXY": "localhost,[::1],10.0.0.8/8,*.local",
        "no_proxy": "[2001:db8::1],::1",
    }

    changed = _sanitize_no_proxy(environ)

    assert changed == ("NO_PROXY", "no_proxy")
    assert environ["NO_PROXY"] == "localhost,10.0.0.8/8,*.local"
    assert environ["no_proxy"] == "::1"


def test_sanitize_no_proxy_keeps_legal_values_verbatim() -> None:
    """合法值（含 ::1 裸写、CIDR、通配域、带端口）一个字符都不改，返回空元组。"""
    legal = "localhost,127.0.0.1,::1,10.0.0.8/8,*.local,example.com:8080"
    environ = {"NO_PROXY": legal, "no_proxy": legal}

    assert _sanitize_no_proxy(environ) == ()
    assert environ["NO_PROXY"] == legal
    assert environ["no_proxy"] == legal


def test_sanitize_no_proxy_is_noop_without_entries() -> None:
    """环境里没有 NO_PROXY：什么都不做（不新增变量、不抛异常）。"""
    environ: dict[str, str] = {}

    assert _sanitize_no_proxy(environ) == ()
    assert environ == {}


# --------------------------------------------------------------------------- #
# 4. webhook：保留 trust_env，但归一后能真的投出去
# --------------------------------------------------------------------------- #


def test_webhook_delivery_survives_hostile_no_proxy(
    hostile_no_proxy: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NO_PROXY 含 [::1] 时 webhook 仍能建 client 并投递到正确 URL（trust_env 未被关掉）。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    real_async_client = httpx.AsyncClient
    captured: dict[str, Any] = {}
    delivered: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        delivered.append({"method": request.method, "url": str(request.url)})
        return httpx.Response(200, json={"ok": True})

    def fake_async_client(**kwargs: Any) -> httpx.AsyncClient:
        # 生产代码会显式传 transport（默认 None）；这里换成 MockTransport，其余 kwargs 原样保留
        captured.update(kwargs)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(**kwargs)

    try:
        task_id = create_succeeded_task(settings, "https://hooks.example/notify")
        monkeypatch.setattr(
            "api_service.events.httpx.AsyncClient", fake_async_client
        )

        # 修复前：真实 client 在这一行就会 InvalidURL（建对象阶段），webhook 根本发不出去
        with pytest.raises(httpx.InvalidURL):
            real_async_client(timeout=1.0)

        async def scenario() -> Any:
            record = get_task_record(task_id, settings.db_path)
            assert record is not None
            result = await deliver_webhook(
                record, secret="s3cret", db_path=settings.db_path
            )
            # 归一之后：普通 client（真实 trust_env 路径）不再抛
            probe = real_async_client(timeout=1.0)
            await probe.aclose()
            return result

        result = asyncio.run(scenario())
    finally:
        storage.close_connections(settings.db_path)

    assert result.delivered is True
    assert result.attempts == 1
    assert result.status_code == 200
    assert delivered == [{"method": "POST", "url": "https://hooks.example/notify"}]
    # 保留出网能力：没有为了绕坑把 trust_env 关掉
    assert captured.get("trust_env", True) is True
    # 归一落到了进程环境：方括号条目被移除，合法条目保留
    assert "[" not in os.environ["NO_PROXY"]
    assert "localhost" in os.environ["NO_PROXY"]
    assert "127.0.0.1" in os.environ["NO_PROXY"]


def test_webhook_sanitizes_no_proxy_but_keeps_cidr_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """归一不能顺手改坏合法条目：10.0.0.8/8 这类 CIDR 必须原样留下。"""
    monkeypatch.setenv("NO_PROXY", "10.0.0.8/8,[::1],example.com:8080")
    monkeypatch.setenv("no_proxy", "10.0.0.8/8,[::1],example.com:8080")
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    real_async_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    def fake_async_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(**kwargs)

    try:
        task_id = create_succeeded_task(settings, "https://hooks.example/notify")
        monkeypatch.setattr(
            "api_service.events.httpx.AsyncClient", fake_async_client
        )

        async def scenario() -> Any:
            record = get_task_record(task_id, settings.db_path)
            assert record is not None
            return await deliver_webhook(
                record, secret="s3cret", db_path=settings.db_path
            )

        result = asyncio.run(scenario())
    finally:
        storage.close_connections(settings.db_path)

    assert result.delivered is True
    assert os.environ["NO_PROXY"] == "10.0.0.8/8,example.com:8080"
    assert os.environ["no_proxy"] == "10.0.0.8/8,example.com:8080"


# --------------------------------------------------------------------------- #
# 5. t23：归一函数提升为共享模块，MCP server 的 build_http_client 也接线
# --------------------------------------------------------------------------- #


def test_sanitize_no_proxy_has_a_single_shared_implementation() -> None:
    """同一份实现：events 的旧私有名与 mcp_server 的引用都指向 api_service.no_proxy。"""
    assert events_module._sanitize_no_proxy is no_proxy_module.sanitize_no_proxy
    assert mcp_server.sanitize_no_proxy is no_proxy_module.sanitize_no_proxy
    assert events_module.NO_PROXY_ENVS is no_proxy_module.NO_PROXY_ENVS
    assert no_proxy_module.NO_PROXY_ENVS == ("NO_PROXY", "no_proxy")


def test_shared_module_is_pure_and_idempotent() -> None:
    """注入 dict 调两次：第一次只删方括号条目，第二次返回空元组且内容不变。"""
    environ = {"NO_PROXY": "[::1],localhost,10.0.0.0/8", "no_proxy": "[::1],localhost"}

    assert no_proxy_module.sanitize_no_proxy(environ) == ("NO_PROXY", "no_proxy")
    assert environ == {"NO_PROXY": "localhost,10.0.0.0/8", "no_proxy": "localhost"}

    assert no_proxy_module.sanitize_no_proxy(environ) == ()
    assert environ == {"NO_PROXY": "localhost,10.0.0.0/8", "no_proxy": "localhost"}


def test_build_http_client_survives_hostile_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP 启动路径：NO_PROXY 含 [::1] 时 build_http_client 不抛，且环境被归一。"""
    monkeypatch.setenv("NO_PROXY", "[::1],localhost,10.0.0.0/8")
    monkeypatch.setenv("no_proxy", "[::1],localhost,10.0.0.0/8")

    client = mcp_server.build_http_client(
        base_url="http://127.0.0.1:8787", token="kk_test"
    )
    try:
        assert str(client.base_url).rstrip("/") == "http://127.0.0.1:8787"
        assert client.headers["Authorization"] == "Bearer kk_test"
        # 保留 trust_env：没有为了绕坑把出网能力关掉
        assert client.trust_env is True
    finally:
        client.close()

    assert os.environ["NO_PROXY"] == "localhost,10.0.0.0/8"
    assert os.environ["no_proxy"] == "localhost,10.0.0.0/8"


def test_build_http_client_is_idempotent_under_hostile_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连调两次：第二次归一返回空元组，环境与第一次结果逐字一致（可重入）。"""
    monkeypatch.setenv("NO_PROXY", "[::1],localhost,10.0.0.0/8")
    monkeypatch.setenv("no_proxy", "[::1],localhost,10.0.0.0/8")

    first = mcp_server.build_http_client(base_url="http://127.0.0.1:8787", token=None)
    first.close()
    after_first = (os.environ["NO_PROXY"], os.environ["no_proxy"])
    changed = no_proxy_module.sanitize_no_proxy()

    second = mcp_server.build_http_client(base_url="http://127.0.0.1:8787", token=None)
    second.close()

    assert changed == ()
    assert (os.environ["NO_PROXY"], os.environ["no_proxy"]) == after_first
    assert after_first == ("localhost,10.0.0.0/8", "localhost,10.0.0.0/8")


def test_build_http_client_without_sanitizer_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反向用例：把归一换成 no-op，hostile 环境下必须抛 InvalidURL。

    这条防的是「以后有人顺手删掉归一调用」：删了它上面所有正向用例会静默通过，
    但用户会在 MCP 启动路径上重新踩 InvalidURL。
    """
    monkeypatch.setenv("NO_PROXY", "[::1],localhost")
    monkeypatch.setenv("no_proxy", "[::1],localhost")
    monkeypatch.setattr(mcp_server, "sanitize_no_proxy", lambda *args, **kwargs: ())

    with pytest.raises(httpx.InvalidURL):
        mcp_server.build_http_client(base_url="http://127.0.0.1:8787", token=None)


def test_build_http_client_works_in_a_fresh_interpreter_without_conftest() -> None:
    """子进程用例：新解释器、不加载本测试包（无 conftest）、hostile env 下构造成功。

    conftest.py 的会话夹具会把 NO_PROXY 去噪；本用例刻意绕开 pytest，证明**产品代码**
    自己在裸环境里也能起来（MCP server 启动路径不依赖测试夹具）。
    """
    repo_root = Path(__file__).resolve().parents[2]
    script = (
        "import os\n"
        "import api_service.mcp_server as m\n"
        "client = m.build_http_client(base_url='http://127.0.0.1:8787', token='t')\n"
        "client.close()\n"
        "assert '[' not in os.environ['NO_PROXY'], os.environ['NO_PROXY']\n"
        "print('OK')\n"
    )
    env = dict(os.environ)
    env["NO_PROXY"] = "[::1],localhost"
    env["no_proxy"] = "[::1],localhost"

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "OK"
    assert "InvalidURL" not in completed.stderr

