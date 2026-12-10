"""T10：MCP 浏览器工具（kunkun_browser_status / kunkun_browser_install）专项测试。

计划书 §7.3 的三条硬口径：

1. **browser_status 只读**：两引擎可用性 + 选中来源/版本，**不返回本机绝对路径**
   —— path/detail 键被删，explanation/message 里内嵌的绝对路径也会被脱敏
   （即使调用方的 token 带 config:read，REST 会回绝对路径，MCP 层仍兜一层）；
2. **browser_install 显式安装**：走 Bearer 鉴权的 HTTP 客户端，参数扁平，
   返回 job_id；未知引擎/非 managed 来源在本地就拒绝（不产生任何 HTTP 调用）；
3. **工具清单 18→20**：两个工具追加在实例工具之后，schema/annotations/描述合规。

本文件的 HTTP 层用 httpx.MockTransport 记录请求，不联网、不启动浏览器。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from api_service import mcp_server, tools


# --------------------------------------------------------------------------- #
# 测试替身：记录请求的 MockTransport 客户端
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Recorded:
    """一次被 MockTransport 捕获的请求。"""

    method: str
    path: str
    params: dict[str, str]
    body: Any
    headers: dict[str, str]


Step = tuple[int, dict[str, Any]] | Exception


def _json_body(request: httpx.Request) -> Any:
    """解析请求体 JSON（空体返回 None）。"""
    raw = request.content
    if not raw:
        return None
    return json.loads(raw)


def recording_client(*steps: Step) -> tuple[httpx.Client, list[Recorded]]:
    """构造带 Bearer 鉴权、并记录每个请求的 httpx 客户端。"""
    recorded: list[Recorded] = []
    pending = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(
            Recorded(
                method=request.method,
                path=request.url.path,
                params=dict(request.url.params),
                body=_json_body(request),
                headers={key.lower(): value for key, value in request.headers.items()},
            )
        )
        if not pending:
            raise AssertionError(f"未预期的请求：{request.method} {request.url}")
        step = pending.pop(0)
        if isinstance(step, Exception):
            raise step
        status, body = step
        return httpx.Response(status, json=body)

    client = httpx.Client(
        base_url="http://api.test",
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer kk_test"},
    )
    return client, recorded


def envelope(
    data: Any = None,
    *,
    code: int = 0,
    err_code: str | None = None,
    message: str = "ok",
) -> dict[str, Any]:
    """统一信封（计划书 5.1 节）。"""
    return {
        "code": code,
        "message": message,
        "err_code": err_code,
        "data": data,
        "request_id": "req_test",
    }


def call(name: str, arguments: dict[str, Any] | None, *steps: Step) -> tuple[Any, list[Recorded]]:
    """用假 HTTP 客户端执行一次工具调用，返回 (ToolResult, 记录的请求)。"""
    client, recorded = recording_client(*steps)
    try:
        result = tools.call_tool(name, arguments or {}, client)
    finally:
        client.close()
    return result, recorded


def _all_keys(value: Any, found: set[str] | None = None) -> set[str]:
    """递归收集所有 dict 键（断言「path/detail 键被删干净」）。"""
    keys: set[str] = set() if found is None else found
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            _all_keys(item, keys)
    elif isinstance(value, list):
        for item in value:
            _all_keys(item, keys)
    return keys


def browser_status_payload() -> dict[str, Any]:
    """一份带本机绝对路径的 /browsers 响应（用于断言 MCP 层脱敏）。"""
    return {
        "checked_at": "2026-11-27T09:00:00+08:00",
        "host": {"platform": "darwin", "arch": "arm64"},
        "paths_masked": False,  # 调用方 token 带 config:read，REST 回了绝对路径
        "available": True,
        "selected": {
            "chromium": {
                "engine": "chromium",
                "available": True,
                "candidate": {
                    "engine": "chromium",
                    "source": "system",
                    "path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    "channel": "stable",
                    "version": "145.0.7632.46",
                    "arch": "arm64",
                    "ok": True,
                    "reason": "ok",
                    "warnings": [],
                    "detail": "符号链接 -> /Applications/Google Chrome.app",
                },
                "explanation": "",
            }
        },
        "engines": [
            {
                "engine": "chromium",
                "available": True,
                "selected": {
                    "engine": "chromium",
                    "source": "system",
                    "path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    "channel": "stable",
                    "version": "145.0.7632.46",
                    "arch": "arm64",
                    "ok": True,
                    "reason": "ok",
                    "warnings": ["quarantined"],
                    "detail": "符号链接 -> /Applications/Google Chrome.app",
                },
                "reason": "",
                "explanation": "",
                "candidates": [
                    {
                        "engine": "chromium",
                        "source": "system",
                        "path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                        "channel": "stable",
                        "version": "145.0.7632.46",
                        "arch": "arm64",
                        "ok": True,
                        "reason": "ok",
                        "warnings": ["quarantined"],
                        "detail": "符号链接 -> /Applications/Google Chrome.app",
                    }
                ],
                "installs": [
                    {
                        "version": "145.0.7632.6",
                        "status": "ok",
                        "browser_version": "145.0.7632.6",
                        "size_bytes": 12345,
                        "installed_at": "2026-11-27T00:00:00+08:00",
                        "verified_at": None,
                        "leases": 0,
                        "path": "/Users/tester/browsers/chromium/145.0.7632.6/chrome",
                    }
                ],
                "lock_versions": ["145.0.7632.6"],
                "warnings": ["quarantined"],
            },
            {
                "engine": "firefox",
                "available": False,
                "selected": None,
                "reason": "all_rejected",
                "explanation": (
                    "候选全部被闸门拦下（1 条）：\n"
                    "  - custom_env stable 未知版本 /opt/firefox/firefox：not_playwright_build"
                    "（系统 Firefox 不是 Playwright 构建）"
                ),
                "candidates": [],
                "installs": [],
                "lock_versions": ["1509"],
                "warnings": [],
            },
        ],
        "lock": {
            "found": True,
            "path": "/Users/tester/Library/Application Support/SCOPE/browsers/browsers.lock.json",
            "origin": "runtime",
            "platform": "darwin",
            "arch": "arm64",
            "versions": {"chromium": ["145.0.7632.6"], "firefox": ["1509"]},
            "note": None,
        },
        "manifest": {
            "schema_version": 1,
            "updated_at": "2026-11-27T00:00:00+08:00",
            "installs": 1,
            "corrupt": False,
        },
        "warnings": ["chromium 有候选中带 macOS 隔离位：首次启动需右键打开一次"],
    }


# --------------------------------------------------------------------------- #
# 1. kunkun_browser_status：只读、脱敏、失败可读
# --------------------------------------------------------------------------- #


def test_browser_status_tool_is_read_only_and_hits_status_endpoint() -> None:
    """只读工具：一次 GET /api/v1/browsers，无参数、无请求体，带调用方 Bearer。"""
    result, recorded = call(
        "kunkun_browser_status", {}, (200, envelope(browser_status_payload()))
    )

    assert result.ok, (result.err_code, result.message)
    assert result.calls == ("GET /api/v1/browsers",)
    assert len(recorded) == 1
    assert recorded[0].method == "GET"
    assert recorded[0].path == "/api/v1/browsers"
    assert recorded[0].params == {}
    assert recorded[0].body is None
    assert recorded[0].headers["authorization"] == "Bearer kk_test"


def test_browser_status_tool_never_returns_local_absolute_paths() -> None:
    """§7.3 硬约束：path/detail 键被删，explanation 里的绝对路径也被脱敏。"""
    result, _recorded = call(
        "kunkun_browser_status", {}, (200, envelope(browser_status_payload()))
    )
    assert result.ok

    payload = result.to_payload()
    rendered = json.dumps(payload, ensure_ascii=False)
    assert "/Applications" not in rendered
    assert "/Users" not in rendered
    assert "/opt/firefox" not in rendered
    assert "/Library" not in rendered
    assert "<redacted-path>" in rendered

    keys = _all_keys(payload["data"])
    assert "path" not in keys, "path 键必须被剥掉"
    assert "detail" not in keys, "detail 键必须被剥掉（人读文本可能带路径）"

    # 非路径字段完整保留：模型仍要能判断「有没有、为什么没有」
    chromium, firefox = payload["data"]["engines"]
    assert chromium["selected"]["source"] == "system"
    assert chromium["selected"]["version"] == "145.0.7632.46"
    assert chromium["installs"][0]["version"] == "145.0.7632.6"
    assert chromium["warnings"] == ["quarantined"]
    assert firefox["reason"] == "all_rejected"
    assert "候选全部被闸门拦下" in firefox["explanation"]
    assert "not_playwright_build" in firefox["explanation"]


def test_browser_status_tool_summarises_engine_availability() -> None:
    """message 直接给结论（AI 复述用户时不用自己拼），data 保留两引擎结构。"""
    result, _recorded = call(
        "kunkun_browser_status", {}, (200, envelope(browser_status_payload()))
    )

    assert result.ok
    assert "chromium=可用" in result.message
    assert "firefox=不可用" in result.message
    assert [item["engine"] for item in result.data["engines"]] == ["chromium", "firefox"]
    assert result.data["available"] is True
    assert result.data["host"] == {"platform": "darwin", "arch": "arm64"}


def test_browser_status_tool_keeps_null_selection_explanation() -> None:
    """selected 为 null 时 explanation 必须原样交给模型（否则 AI 无从解释「为什么没有」）。"""
    result, _recorded = call(
        "kunkun_browser_status", {}, (200, envelope(browser_status_payload()))
    )
    firefox = result.data["engines"][1]
    assert firefox["selected"] is None
    assert firefox["explanation"].strip()
    assert "<redacted-path>" in firefox["explanation"]


def test_browser_status_tool_maps_forbidden_scope() -> None:
    """token 缺 read scope：403 forbidden_scope 原样带回 required_scopes。"""
    body = envelope(
        {"required_scopes": ["read"], "missing_scopes": ["read"]},
        code=403,
        err_code="forbidden_scope",
        message="token 缺少访问该接口所需的 scope",
    )
    result, _recorded = call("kunkun_browser_status", {}, (403, body))

    assert not result.ok
    assert result.status_code == 403
    assert result.err_code == "forbidden_scope"
    assert result.data["required_scopes"] == ["read"]
    assert result.data["http_status"] == 403


def test_browser_status_tool_survives_connection_error() -> None:
    """服务没起：transport_error（不是 500 也不是崩溃）。"""
    result, _recorded = call(
        "kunkun_browser_status", {}, httpx.ConnectError("connection refused")
    )

    assert not result.ok
    assert result.err_code == "transport_error"
    assert result.status_code is None
    assert "启动服务" in result.data["hint"]


# --------------------------------------------------------------------------- #
# 2. kunkun_browser_install：显式安装、扁平参数、job_id
# --------------------------------------------------------------------------- #


def install_accepted(job_id: str = "bjob_test_1") -> dict[str, Any]:
    """一份 /browsers/install 的 202 响应。"""
    return envelope(
        {
            "job_id": job_id,
            "engine": "chromium",
            "source": "managed",
            "version": "145.0.7632.6",
            "state": "precheck",
            "poll_url": f"/api/v1/browsers/install/{job_id}",
            "events_url": f"/api/v1/browsers/install/{job_id}/events",
            "created_at": "2026-11-27T09:00:00+08:00",
        },
        message="安装任务已受理",
    )


def test_browser_install_tool_sends_minimal_body_with_bearer() -> None:
    """最小调用：body 只含 engine/source；Bearer 由客户端携带；message 带 job_id。"""
    result, recorded = call(
        "kunkun_browser_install", {"engine": "chromium"}, (202, install_accepted())
    )

    assert result.ok, (result.err_code, result.message)
    assert result.calls == ("POST /api/v1/browsers/install",)
    assert recorded[0].method == "POST"
    assert recorded[0].path == "/api/v1/browsers/install"
    assert recorded[0].body == {"engine": "chromium", "source": "managed"}
    assert recorded[0].headers["authorization"] == "Bearer kk_test"
    assert result.data["job_id"] == "bjob_test_1"
    assert "bjob_test_1" in result.message
    assert "/api/v1/browsers/install/bjob_test_1" in result.message


def test_browser_install_tool_passes_optional_fields() -> None:
    """可选参数（版本/镜像/离线目录）原样进请求体；空白参数不传。"""
    result, recorded = call(
        "kunkun_browser_install",
        {
            "engine": "firefox",
            "version": " 1509 ",
            "mirror": "https://mirror.example/browsers",
            "offline_dir": "/data/offline",
        },
        (202, install_accepted()),
    )

    assert result.ok
    body = recorded[0].body
    assert body["engine"] == "firefox"
    assert body["version"] == "1509"
    assert body["mirror"] == "https://mirror.example/browsers"
    assert body["offline_dir"] == "/data/offline"

    _result, recorded2 = call(
        "kunkun_browser_install", {"engine": "chromium", "version": "   "}, (202, install_accepted())
    )
    assert "version" not in recorded2[0].body


def test_browser_install_tool_rejects_unknown_engine_locally() -> None:
    """未知引擎：本地 invalid_spec，**不产生任何 HTTP 调用**（AI 传错不落到服务端）。"""
    result, recorded = call("kunkun_browser_install", {"engine": "safari"})

    assert not result.ok
    assert result.err_code == "invalid_spec"
    assert result.status_code is None
    assert recorded == []
    assert result.calls == ()
    assert "chromium" in result.data["fields"][0]["hint"]


def test_browser_install_tool_rejects_non_managed_source_locally() -> None:
    """来源只支持 managed：其它取值本地拒绝（避免「以为装到系统目录」的误解）。"""
    result, recorded = call(
        "kunkun_browser_install", {"engine": "chromium", "source": "system"}
    )

    assert not result.ok
    assert result.err_code == "invalid_spec"
    assert recorded == []


def test_browser_install_tool_preserves_install_in_progress_reason() -> None:
    """429 queue_full：details.reason=install_in_progress 原样交给 AI（含在跑的任务 id）。"""
    body = envelope(
        {"reason": "install_in_progress", "job_id": "bjob_running", "engine": "chromium"},
        code=429,
        err_code="queue_full",
        message="已有安装任务在进行，请等它结束后再试",
    )
    result, _recorded = call("kunkun_browser_install", {"engine": "chromium"}, (429, body))

    assert not result.ok
    assert result.status_code == 429
    assert result.err_code == "queue_full"
    assert result.data["reason"] == "install_in_progress"
    assert result.data["job_id"] == "bjob_running"


def test_browser_install_tool_maps_unsupported_platform() -> None:
    """平台不在版本矩阵：400 invalid_spec + details.reason=unsupported_platform。"""
    body = envelope(
        {"reason": "unsupported_platform", "engine": "chromium"},
        code=400,
        err_code="invalid_spec",
        message="chromium 不支持 linux/arm64",
    )
    result, _recorded = call("kunkun_browser_install", {"engine": "chromium"}, (400, body))

    assert not result.ok
    assert result.err_code == "invalid_spec"
    assert result.data["reason"] == "unsupported_platform"
    assert result.status_code == 400


# --------------------------------------------------------------------------- #
# 3. 工具定义与清单（18→20）
# --------------------------------------------------------------------------- #


def test_browser_tool_definitions_are_frozen() -> None:
    """两个工具的 schema/annotations/描述（五要素 + 脱敏承诺）都被冻结。"""
    payload = tools.build_tools_payload()
    by_name = {item["name"]: item for item in payload["tools"]}

    assert list(by_name)[-2:] == list(tools.BROWSER_TOOL_NAMES) == [
        "kunkun_browser_status",
        "kunkun_browser_install",
    ]
    assert len(payload["tools"]) == 20

    status = by_name["kunkun_browser_status"]
    assert status["annotations"] == {
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
        "destructiveHint": False,
    }
    assert status["inputSchema"]["properties"] == {}
    assert "不返回本机绝对路径" in status["description"]

    install = by_name["kunkun_browser_install"]
    assert install["annotations"] == {
        "readOnlyHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    }
    assert install["inputSchema"]["required"] == ["engine"]
    assert set(install["inputSchema"]["properties"]) == {
        "engine",
        "source",
        "version",
        "mirror",
        "offline_dir",
    }
    assert install["inputSchema"]["properties"]["engine"]["enum"] == ["chromium", "firefox"]
    rendered = json.dumps(install["inputSchema"])
    assert "$ref" not in rendered and "$defs" not in rendered
    assert "admin" in install["description"]

    for name in tools.BROWSER_TOOL_NAMES:
        description = by_name[name]["description"]
        for keyword in ("何时用", "前置", "副作用", "耗时", "何时不要用"):
            assert keyword in description, (name, keyword)


def test_browser_tools_accept_short_aliases() -> None:
    """kunkun_ 前缀可省略（MCP 客户端常直接用短名），- 与 _ 等价。"""
    assert tools.get_tool("browser_status") is tools.get_tool("kunkun_browser_status")
    assert tools.get_tool("browser-install") is tools.get_tool("kunkun_browser_install")
    assert set(tools.BROWSER_TOOL_NAMES) <= set(tools.TOOL_ALIASES.values())


def test_mcp_instructions_point_at_browser_tools() -> None:
    """MCP initialize 的 instructions 要告诉 AI 先用 status 再考虑 install。"""
    text = mcp_server.INSTRUCTIONS
    assert "kunkun_browser_status" in text
    assert "kunkun_browser_install" in text
    assert "admin scope" in text


def test_tools_json_payload_is_json_serializable_with_browser_tools() -> None:
    """tools.json 是免鉴权的静态定义：必须可 JSON 序列化（中文不转义）。"""
    payload = tools.build_tools_payload()
    rendered = json.dumps(payload, ensure_ascii=False)
    assert "kunkun_browser_status" in rendered
    assert "kunkun_browser_install" in rendered
