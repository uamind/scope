"""设备实例 MCP 工具层测试（需求文档 2026-11-26 §4.3 FR-3.2 / §5.7）。

覆盖：

1. tools/list 20 个工具（10 任务 + 8 实例 + 2 浏览器），实例/浏览器工具追加在尾部，schema/annotations 合法；
2. tools.json（build_tools_payload）与 MCP tools/list 同源一致；
3. create → act → close 闭环（MockTransport 记录真实发出的 REST 请求）；
4. 参数映射：create 的 body/query、act 的扁平参数落位、instance_id 本地校验；
5. 错误映射：REST 的 instance_not_ready / instance_gone / instance_limit_reached /
   browser_launch_failed 原样透传 err_code 与 hint；动作参数缺失一律本地 invalid_spec；
6. 只走 REST：工具层不 import 实例管理器（禁止绕过 /api/v1 直连 manager）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from api_service import mcp_server, tools

#: 8 个实例工具（顺序即 tools/list 尾部顺序）
INSTANCE_TOOL_ORDER = (
    "kunkun_instance_create",
    "kunkun_instance_list",
    "kunkun_instance_get",
    "kunkun_instance_cdp",
    "kunkun_instance_act",
    "kunkun_instance_screenshot",
    "kunkun_instance_actions",
    "kunkun_instance_close",
)

#: 只读的实例工具（readOnlyHint=true）
INSTANCE_READ_ONLY = frozenset(
    {
        "kunkun_instance_list",
        "kunkun_instance_get",
        "kunkun_instance_screenshot",
        "kunkun_instance_actions",
    }
)

#: 实例对象样例（REST /instances 的 §5.3 字段）
INSTANCE_VIEW: dict[str, Any] = {
    "instance_id": "ins_test_1",
    "status": "ready",
    "engine": "chromium",
    "driver": "nodriver",
    "headless": True,
    "mode": "wechat",
    "device": {
        "device_id": "dev_wechat_android_042",
        "mode": "wechat",
        "group": "android",
        "model": "PLS120",
        "platform": "Android",
        "os_version": "16",
        "user_agent": "Mozilla/5.0 (Linux; Android 16; PLS120)",
        "viewport": {"width": 393, "height": 873, "dpr": 2.75},
        "renderer": "Adreno (TM) 740",
    },
    "profile": {"mode": "ephemeral", "key": None},
    "proxy": {"configured": False, "digest": None},
    "cdp": {
        "mode": "relay",
        "role": "controller",
        "protocol": "1.3",
        "http_url": "http://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp",
        "ticket_expires_at": "2026-11-26T10:22:03+08:00",
        "ticket_available": True,
    },
    "overlay": {"mode": "viewer", "label": "AI", "show_input": False},
    "clients": [],
    "stats": {"frames": 0, "actions": 0, "messages_in": 0, "messages_out": 0},
    "created_at": "2026-11-26T10:12:03+08:00",
    "ready_at": "2026-11-26T10:12:05+08:00",
    "last_active_at": "2026-11-26T10:12:05+08:00",
    "expires_at": "2026-11-26T10:27:03+08:00",
    "closed_at": None,
    "close_reason": None,
    "failure": None,
    "tags": {},
    "links": {"self": "/api/v1/instances/ins_test_1"},
}


# --------------------------------------------------------------------------- #
# 测试替身：记录请求的 httpx 客户端
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Recorded:
    """一次被 MockTransport 捕获的请求。"""

    method: str
    path: str
    params: dict[str, str]
    body: Any


Step = tuple[int, dict[str, Any]] | Exception


def envelope(
    data: Any = None,
    *,
    message: str = "ok",
    code: int = 0,
    err_code: str | None = None,
    request_id: str = "req_test",
) -> dict[str, Any]:
    """构造统一响应信封（与 api_service.models.envelope 同形）。"""
    return {
        "code": code,
        "message": message,
        "err_code": err_code,
        "data": data,
        "request_id": request_id,
    }


def recording_client(*steps: Step) -> tuple[httpx.Client, list[Recorded]]:
    """按顺序消费 steps 的 httpx 客户端（记录方法与路径）。"""
    recorded: list[Recorded] = []
    pending = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        body: Any = None
        if request.content:
            try:
                body = json.loads(request.content)
            except json.JSONDecodeError:  # pragma: no cover - 工具层只发 JSON
                body = request.content.decode("utf-8", "replace")
        recorded.append(
            Recorded(
                method=request.method,
                path=request.url.path,
                params=dict(request.url.params),
                body=body,
            )
        )
        if not pending:
            raise AssertionError(f"多余的请求：{request.method} {request.url}")
        step = pending.pop(0)
        if isinstance(step, Exception):
            raise step
        status, payload = step
        return httpx.Response(status, json=payload, request=request)

    return httpx.Client(
        base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(handler)
    ), recorded


def call(name: str, arguments: dict[str, Any] | None, *steps: Step) -> tuple[Any, list[Recorded]]:
    """用假 HTTP 客户端执行一次工具调用，返回 (ToolResult, 记录的请求)。"""
    client, recorded = recording_client(*steps)
    try:
        result = tools.call_tool(name, arguments or {}, client)
    finally:
        client.close()
    return result, recorded


# --------------------------------------------------------------------------- #
# 1. 工具定义：20 个、顺序、schema、annotations
# --------------------------------------------------------------------------- #


def test_tools_list_has_twenty_tools_in_order() -> None:
    """tools/list = 10 个任务工具 + 8 个实例工具 + 2 个浏览器工具，顺序固定且与代码同名。"""
    payload = tools.build_tools_payload()
    names = [item["name"] for item in payload["tools"]]
    assert len(names) == 20
    assert names[:10] == list(tools.TOOL_NAMES[:10])
    assert names[10:18] == list(INSTANCE_TOOL_ORDER)
    # 2026-11-26 浏览器供给计划 §7.3：浏览器工具追加在实例工具之后
    assert names[18:] == list(tools.BROWSER_TOOL_NAMES)
    assert tools.INSTANCE_TOOL_NAMES == INSTANCE_TOOL_ORDER
    assert tools.BROWSER_TOOL_NAMES == ("kunkun_browser_status", "kunkun_browser_install")
    assert list(tools.TOOL_NAMES) == names


def test_instance_tool_definitions_have_full_descriptions_and_schemas() -> None:
    """每个实例工具：title/description 五要素、inputSchema 自包含、annotations 四布尔。"""
    by_name = {
        item["name"]: item for item in tools.build_tools_payload()["tools"]
    }
    for name in INSTANCE_TOOL_ORDER:
        item = by_name[name]
        assert item["title"], name
        description = item["description"]
        for keyword in ("何时用", "前置", "副作用", "耗时", "何时不要用"):
            assert keyword in description, (name, keyword)
        schema = item["inputSchema"]
        assert schema["type"] == "object", name
        assert schema["additionalProperties"] is False, name
        rendered = json.dumps(schema)
        assert "$ref" not in rendered and "$defs" not in rendered, name
        required = set(schema.get("required") or ())
        assert required <= set(schema["properties"]), name
        annotations = item["annotations"]
        assert set(annotations) == {
            "readOnlyHint",
            "idempotentHint",
            "openWorldHint",
            "destructiveHint",
        }, name
        assert annotations["readOnlyHint"] is (name in INSTANCE_READ_ONLY), name
        json.dumps(item, ensure_ascii=False)


def test_instance_tool_required_parameters_are_flat() -> None:
    """实例工具的参数是扁平结构：只有 instance_id / action 这类平铺键。"""
    by_name = {
        item["name"]: item for item in tools.build_tools_payload()["tools"]
    }
    required = {
        name: by_name[name]["inputSchema"].get("required", [])
        for name in INSTANCE_TOOL_ORDER
    }
    assert required == {
        "kunkun_instance_create": [],
        "kunkun_instance_list": [],
        "kunkun_instance_get": ["instance_id"],
        "kunkun_instance_cdp": ["instance_id"],
        "kunkun_instance_act": ["instance_id", "action"],
        "kunkun_instance_screenshot": ["instance_id"],
        "kunkun_instance_actions": ["instance_id"],
        "kunkun_instance_close": ["instance_id"],
    }
    # act 的动作枚举必须覆盖 9 种语义动作（§5.5）
    act_props = by_name["kunkun_instance_act"]["inputSchema"]["properties"]
    assert act_props["action"]["enum"] == list(tools.INSTANCE_ACTIONS)
    assert set(tools.INSTANCE_ACTIONS) == {
        "navigate",
        "click",
        "hover",
        "type",
        "press",
        "scroll",
        "wait_for",
        "evaluate",
        "screenshot",
    }


# --------------------------------------------------------------------------- #
# 2. tools.json 与 MCP tools/list 同源
# --------------------------------------------------------------------------- #


def test_tools_json_and_mcp_tools_list_are_identical() -> None:
    """build_tools_payload（tools.json 的数据源）与 MCP tools/list 逐字节一致。"""
    client, _recorded = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    finally:
        client.close()
    assert response is not None
    listed = response["result"]["tools"]
    payload = tools.build_tools_payload()["tools"]
    assert listed == payload
    assert json.dumps(listed, ensure_ascii=False, sort_keys=True) == json.dumps(
        payload, ensure_ascii=False, sort_keys=True
    )


# --------------------------------------------------------------------------- #
# 3. create → act → close 闭环
# --------------------------------------------------------------------------- #


def test_instance_create_act_close_loop_over_rest() -> None:
    """AI 闭环：create → act(click) → close，全部走 /api/v1/instances*。"""
    created = dict(INSTANCE_VIEW)
    client, recorded = recording_client(
        (202, envelope(created, message="accepted")),
        (
            200,
            envelope(
                {
                    "instance_id": "ins_test_1",
                    "action": "click",
                    "clicked": True,
                    "x": 120.0,
                    "y": 240.0,
                    "seq": 3,
                }
            ),
        ),
        (
            200,
            envelope(
                {
                    "instance_id": "ins_test_1",
                    "status": "closed",
                    "close_reason": "client_request",
                    "closed_at": "2026-11-26T10:13:00+08:00",
                }
            ),
        ),
    )
    try:
        create_result = tools.call_tool(
            "kunkun_instance_create",
            {"mode": "wechat", "wait_seconds": 0},
            client,
        )
        act_result = tools.call_tool(
            "kunkun_instance_act",
            {
                "instance_id": "ins_test_1",
                "action": "click",
                "selector": "button.login",
                "label": "点击登录",
            },
            client,
        )
        close_result = tools.call_tool(
            "kunkun_instance_close", {"instance_id": "ins_test_1"}, client
        )
    finally:
        client.close()

    assert create_result.ok and create_result.status_code == 202
    assert create_result.data["status"] == "ready"
    assert create_result.data["instance_id"] == "ins_test_1"
    # 最小集：不返回 links/stats/clients 这些 REST 详情字段
    assert "links" not in create_result.data and "stats" not in create_result.data
    assert create_result.data["device"]["device_id"] == "dev_wechat_android_042"
    assert create_result.calls == ("POST /api/v1/instances",)

    assert act_result.ok
    assert act_result.data["clicked"] is True
    assert act_result.data["seq"] == 3
    assert act_result.calls == ("POST /api/v1/instances/ins_test_1/actions",)

    assert close_result.ok
    assert close_result.data == {
        "instance_id": "ins_test_1",
        "status": "closed",
        "close_reason": "client_request",
        "closed_at": "2026-11-26T10:13:00+08:00",
    }
    assert close_result.calls == ("DELETE /api/v1/instances/ins_test_1",)

    assert [(item.method, item.path) for item in recorded] == [
        ("POST", "/api/v1/instances"),
        ("POST", "/api/v1/instances/ins_test_1/actions"),
        ("DELETE", "/api/v1/instances/ins_test_1"),
    ]
    assert recorded[0].body["device"] == {"mode": "wechat"}
    assert recorded[1].body == {
        "action": "click",
        "selector": "button.login",
        "label": "点击登录",
    }


# --------------------------------------------------------------------------- #
# 4. 参数映射
# --------------------------------------------------------------------------- #


def test_create_maps_flat_params_and_wait_query() -> None:
    """create 的扁平参数 → REST body；wait_seconds → ?wait=；dry_run → body.dry_run。"""
    result, recorded = call(
        "kunkun_instance_create",
        {
            "mode": "browser",
            "device_id": "dev_browser_iphone_003",
            "proxy": "socks5://1.2.3.4:1080",
            "headless": False,
            "profile": "persist",
            "overlay": "page",
            "ttl_seconds": 120,
            "wait_seconds": 4.5,
            "dry_run": False,
        },
        (200, envelope(dict(INSTANCE_VIEW))),
    )
    assert result.ok
    request = recorded[0]
    assert (request.method, request.path) == ("POST", "/api/v1/instances")
    assert request.params["wait"] == "4.5"
    assert request.body == {
        "device": {"mode": "browser", "id": "dev_browser_iphone_003"},
        "browser": {"headless": False, "profile": "persist"},
        "overlay": {"mode": "page"},
        "ttl_seconds": 120,
        "dry_run": False,
        "proxy": {"endpoint": "socks5://1.2.3.4:1080"},
    }


def test_create_dry_run_returns_plan_without_instance_id() -> None:
    """dry_run=true：只回设备与启动计划（不启动浏览器、不占配额）。"""
    result, recorded = call(
        "kunkun_instance_create",
        {"mode": "wechat", "dry_run": True},
        (
            200,
            envelope(
                {
                    "dry_run": True,
                    "instance_id": None,
                    "status": "planned",
                    "device": INSTANCE_VIEW["device"],
                    "plan": {"engine": "chromium", "driver": "nodriver"},
                    "cdp": {"mode": "relay", "protocol": "1.3"},
                }
            ),
        ),
    )
    assert result.ok
    assert result.data["dry_run"] is True
    assert result.data["plan"]["engine"] == "chromium"
    assert "instance_id" not in result.data or result.data["instance_id"] is None
    assert recorded[0].body["dry_run"] is True
    assert "wait" not in recorded[0].params


def test_act_passes_flat_action_parameters_to_rest() -> None:
    """act 的每个动作参数都原样落到 REST body（不做私有协议转换）。"""
    result, recorded = call(
        "kunkun_instance_act",
        {
            "instance_id": "ins_test_1",
            "action": "type",
            "selector": "#q",
            "text": "kunkun",
            "clear": False,
            "label": "输入关键词",
        },
        (200, envelope({"instance_id": "ins_test_1", "action": "type", "length": 6})),
    )
    assert result.ok
    assert recorded[0].body == {
        "action": "type",
        "selector": "#q",
        "text": "kunkun",
        "clear": False,
        "label": "输入关键词",
    }
    assert result.data["length"] == 6


def test_act_supports_all_nine_actions() -> None:
    """9 种动作都能构造出合法请求体（必填参数各自满足）。"""
    samples: dict[str, dict[str, Any]] = {
        "navigate": {"url": "https://example.com/landing", "wait_until": "load"},
        "click": {"x": 120, "y": 240},
        "hover": {"selector": "a.login"},
        "type": {"selector": "#q", "text": "kunkun"},
        "press": {"key": "Enter"},
        "scroll": {"delta_y": 480},
        "wait_for": {"selector": "#done", "state": "visible", "timeout_ms": 5000},
        "evaluate": {"expression": "document.title", "await_promise": False},
        "screenshot": {"format": "jpeg", "quality": 70, "full_page": True},
    }
    assert set(samples) == set(tools.INSTANCE_ACTIONS)
    for action, extra in samples.items():
        payload = {"instance_id": "ins_test_1", "action": action, **extra}
        result, recorded = call(
            "kunkun_instance_act",
            payload,
            (200, envelope({"instance_id": "ins_test_1", "action": action})),
        )
        assert result.ok, (action, result.err_code, result.message)
        body = recorded[0].body
        assert body["action"] == action
        for key, value in extra.items():
            assert body[key] == value, (action, key)


def test_instance_id_is_validated_locally_without_http() -> None:
    """instance_id 只允许安全字符集：非法值本地拒绝，不发任何请求。"""
    for bad in ("../etc/passwd", "ins 1", "ins_test_1/../../x"):
        result, recorded = call(
            "kunkun_instance_get", {"instance_id": bad}, (200, envelope(INSTANCE_VIEW))
        )
        assert result.ok is False
        assert result.err_code == "invalid_spec"
        assert result.status_code is None
        assert recorded == []
        assert result.data["fields"][0]["field"] == "instance_id"


# --------------------------------------------------------------------------- #
# 5. 参数校验与错误映射
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("arguments", "field_name"),
    [
        ({"instance_id": "ins_test_1"}, "action"),
        ({"instance_id": "ins_test_1", "action": "teleport"}, "action"),
        ({"instance_id": "ins_test_1", "action": "click"}, "selector"),
        ({"instance_id": "ins_test_1", "action": "hover"}, "selector"),
        ({"instance_id": "ins_test_1", "action": "type", "selector": "#q"}, "text"),
        ({"instance_id": "ins_test_1", "action": "press"}, "key"),
        ({"instance_id": "ins_test_1", "action": "wait_for"}, "selector"),
        ({"instance_id": "ins_test_1", "action": "evaluate"}, "expression"),
        ({"instance_id": "ins_test_1", "action": "scroll"}, "delta_y"),
        ({"instance_id": "ins_test_1", "action": "navigate"}, "url"),
    ],
)
def test_act_argument_errors_are_local_invalid_spec(
    arguments: dict[str, Any], field_name: str
) -> None:
    """act 的参数缺失/枚举非法：本地 invalid_spec，字段名与 REST 一致，且不发请求。"""
    result, recorded = call(
        "kunkun_instance_act", arguments, (200, envelope({"ok": True}))
    )
    assert result.ok is False
    assert result.err_code == "invalid_spec"
    assert result.status_code is None
    assert result.data["retriable"] is False
    assert result.data["fields"][0]["field"] == field_name
    assert recorded == []


def test_unsupported_parameter_is_rejected_locally() -> None:
    """未知参数（例如拼错 action_name）本地拒绝，避免静默忽略。"""
    result, recorded = call(
        "kunkun_instance_close",
        {"instance_id": "ins_test_1", "action": "close"},
        (200, envelope({"status": "closed"})),
    )
    assert result.ok is False
    assert result.err_code == "invalid_spec"
    assert result.data["fields"][0]["field"] == "action"
    assert recorded == []


@pytest.mark.parametrize(
    ("status", "err_code", "message", "extra"),
    [
        (409, "instance_not_ready", "实例尚未就绪", {"status": "preparing"}),
        (410, "instance_gone", "实例已关闭或已过期", {"status": "closed"}),
        (429, "instance_limit_reached", "实例数已达全局上限 2", {"scope": "global"}),
        (502, "browser_launch_failed", "浏览器启动失败", {"hint": "检查 Chrome"}),
    ],
)
def test_rest_errors_are_mapped_without_new_codes(
    status: int, err_code: str, message: str, extra: dict[str, Any]
) -> None:
    """REST 的实例错误码原样透传（不新增错误码），hint/字段进 data。"""
    result, _recorded = call(
        "kunkun_instance_get",
        {"instance_id": "ins_test_1"},
        (status, envelope({**extra, "retriable": True}, message=message, code=status, err_code=err_code)),
    )
    assert result.ok is False
    assert result.status_code == status
    assert result.err_code == err_code
    assert result.message == message
    assert result.data.get("retriable") is True
    for key, value in extra.items():
        assert result.data[key] == value


def test_transport_failure_returns_transport_error() -> None:
    """连不上服务：transport_error（MCP 层独有），提示如何启动服务。"""
    result, _recorded = call(
        "kunkun_instance_list", {}, httpx.ConnectError("boom")
    )
    assert result.ok is False
    assert result.err_code == tools.TRANSPORT_ERR_CODE
    assert "无法连接 SCOPE API 服务" in result.message
    assert "启动服务" in str(result.data.get("hint") or "")


# --------------------------------------------------------------------------- #
# 6. 最小集 + 只走 REST
# --------------------------------------------------------------------------- #


def test_list_and_actions_project_minimal_items() -> None:
    """list / actions 返回最小集：只保留挑选与复盘需要的字段。"""
    list_result, _ = call(
        "kunkun_instance_list",
        {"status": "ready", "limit": 5},
        (
            200,
            envelope({"items": [INSTANCE_VIEW], "count": 1, "next_cursor": "cur_2"}),
        ),
    )
    assert list_result.ok
    item = list_result.data["items"][0]
    assert item["instance_id"] == "ins_test_1"
    assert set(item["device"]) <= {"device_id", "model", "platform", "group"}
    assert item["cdp_mode"] == "relay"
    assert list_result.data["next_cursor"] == "cur_2"

    actions_result, _ = call(
        "kunkun_instance_actions",
        {"instance_id": "ins_test_1", "limit": 10},
        (
            200,
            envelope(
                {
                    "instance_id": "ins_test_1",
                    "items": [
                        {
                            "instance_id": "ins_test_1",
                            "seq": 3,
                            "at": "2026-11-26T10:12:09+08:00",
                            "source": "ai",
                            "kind": "click",
                            "x": 120.0,
                            "y": 240.0,
                            "label": "点击登录",
                            "method": "Input.dispatchMouseEvent",
                            "digest": "abc",
                        }
                    ],
                    "count": 1,
                }
            ),
        ),
    )
    assert actions_result.ok
    action_item = actions_result.data["items"][0]
    assert action_item["seq"] == 3 and action_item["kind"] == "click"
    assert "digest" not in action_item  # 只回最小集


def test_cdp_and_screenshot_payloads() -> None:
    """cdp 返回 ws_url + 票据；screenshot 返回 base64 + 尺寸。"""
    cdp_result, cdp_requests = call(
        "kunkun_instance_cdp",
        {"instance_id": "ins_test_1", "rotate": True},
        (
            200,
            envelope(
                {
                    "instance_id": "ins_test_1",
                    "status": "ready",
                    "cdp": {
                        "mode": "relay",
                        "protocol": "1.3",
                        "ws_url": "ws://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp/ws?ticket=tk_1",
                        "http_url": "http://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp",
                        "discovery_url": "http://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp/t/tk_1",
                        "ticket": "tk_1",
                        "ticket_expires_at": "2026-11-26T10:22:03+08:00",
                    },
                }
            ),
        ),
    )
    assert cdp_result.ok
    assert cdp_result.data["cdp"]["ws_url"].startswith("ws://")
    assert cdp_result.data["cdp"]["ticket"] == "tk_1"
    assert cdp_requests[0].params == {"rotate": "true"}

    shot_result, shot_requests = call(
        "kunkun_instance_screenshot",
        {"instance_id": "ins_test_1", "format": "jpeg", "quality": 70, "full_page": True},
        (
            200,
            envelope(
                {
                    "instance_id": "ins_test_1",
                    "format": "jpeg",
                    "image_base64": "/9j/4AAQ",
                    "width": 393,
                    "height": 873,
                    "bytes": 6,
                    "full_page": True,
                }
            ),
        ),
    )
    assert shot_result.ok
    assert shot_result.data["image_base64"] == "/9j/4AAQ"
    assert shot_result.data["width"] == 393
    assert shot_requests[0].body == {
        "format": "jpeg",
        "quality": 70,
        "full_page": True,
    }


def test_tools_layer_never_imports_instance_manager() -> None:
    """工具层只走 REST：AST 里没有 instance 相关 import（禁止绕过 /api/v1）。"""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(tools))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not [name for name in imported if "instances" in name], imported
    assert not [name for name in imported if name.endswith("supervisor")], imported
    assert not hasattr(tools, "InstanceManager")
    # 8 个实例工具都能按名字取到定义（名字与定义表一致）
    for name in INSTANCE_TOOL_ORDER:
        assert tools.get_tool(name).name == name
