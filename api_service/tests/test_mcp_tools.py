"""MCP 工具层与 stdio Server 单元测试（计划书 §6.2-§6.4 / §9.2）。

覆盖验收口径：

- tools/list 返回 20 个工具（10 任务 + 8 实例 + 2 浏览器），每个 schema 合法
  （type/properties/required/annotations）；
- kunkun_run_task 的 inputSchema 与 TaskSpec 字段一致（含嵌套字段、默认值、无 $ref）；
- tools/call 对每个工具都映射到正确的方法与路径（httpx.MockTransport 断言），
  并核对关键请求体/查询参数；
- stdio JSON-RPC 可完成 initialize → tools/list → tools/call 三步；
- 错误码：-32601 方法不存在、-32602 参数/工具名非法、-32603 内部错误、-32700 解析失败；
- 业务失败不抛异常：tool 返回 ok=False + 稳定 err_code，MCP 返回 isError=true；
- AI 文档含意图映射与推荐顺序，curl 示例的路径与真实路由一致、请求体能通过 TaskSpec 校验。
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from api_service import config as api_config
from api_service import mcp_server, tools
from api_service.main import create_app
from api_service.routers import tasks as tasks_router
from libs.kunkun_engine.spec import TaskSpec

#: markdown 代码围栏（写成 chr(96) 避免本文件出现嵌套围栏）
FENCE = chr(96) * 3

#: 计划书 6.2 节表格里的 10 个任务工具（顺序即 tools/list 前 10 项）
PLAN_TOOL_ORDER = (
    "kunkun_server_status",
    "kunkun_preview_task",
    "kunkun_run_task",
    "kunkun_get_task",
    "kunkun_wait_task",
    "kunkun_get_results",
    "kunkun_cancel_task",
    "kunkun_list_devices",
    "kunkun_check_proxy",
    "kunkun_get_report",
)

#: 需求文档 2026-11-26 §5.7 的 8 个实例工具（追加在任务工具之后）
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

#: 2026-11-26 浏览器供给计划 §7.3 的 2 个浏览器工具（追加在实例工具之后）
BROWSER_TOOL_ORDER = (
    "kunkun_browser_status",
    "kunkun_browser_install",
)

#: tools/list 的完整顺序（10 任务 + 8 实例 + 2 浏览器 = 20）
ALL_TOOL_ORDER = PLAN_TOOL_ORDER + INSTANCE_TOOL_ORDER + BROWSER_TOOL_ORDER

#: 只读工具（readOnlyHint=true）：写类工具（任务/实例/浏览器的创建、动作、租约、释放、
#: 取消、安装）之外
READ_ONLY_TOOLS = frozenset(ALL_TOOL_ORDER) - {
    "kunkun_run_task",
    "kunkun_cancel_task",
    "kunkun_instance_create",
    "kunkun_instance_cdp",  # rotate=true 会轮换票据
    "kunkun_instance_act",
    "kunkun_instance_close",
    "kunkun_browser_install",  # 会真的下载 ~160MB 到本机
}


# --------------------------------------------------------------------------- #
# 测试替身：记录请求的 MockTransport 客户端 + 假时钟
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Recorded:
    """一次被 MockTransport 捕获的请求。"""

    method: str
    path: str
    params: dict[str, str]
    body: Any
    headers: dict[str, str]


Step = tuple[int, dict[str, Any]] | httpx.Response | Exception


def _json_body(request: httpx.Request) -> Any:
    """解析请求体 JSON（空体返回 None）。"""
    raw = request.content
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.decode("utf-8", "replace")


def recording_client(*steps: Step) -> tuple[httpx.Client, list[Recorded]]:
    """构造记录请求的 httpx 客户端。

    steps 按顺序消费：tuple 表示 (HTTP 状态码, JSON 信封)，httpx.Response 原样返回，
    Exception 实例直接抛出（用于模拟连接失败）。
    """
    recorded: list[Recorded] = []
    pending = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(
            Recorded(
                method=request.method,
                path=request.url.path,
                params=dict(request.url.params),
                body=_json_body(request),
                headers=dict(request.headers),
            )
        )
        if not pending:
            raise AssertionError(f"出现未预设的请求：{request.method} {request.url}")
        step = pending.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, httpx.Response):
            return step
        status, payload = step
        return httpx.Response(status, json=payload)

    client = httpx.Client(
        base_url="http://kunkun.test", transport=httpx.MockTransport(handler)
    )
    return client, recorded


class FakeClock:
    """假时钟：sleep 推进 now，wait_task 用例无需真实等待。"""

    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """返回假时间。"""
        return self.now

    def sleep(self, seconds: float) -> None:
        """记录睡眠时长并推进假时间。"""
        self.sleeps.append(float(seconds))
        self.now += float(seconds)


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


def task_detail(status: str = "running") -> dict[str, Any]:
    """构造 GET /tasks/{id} 的 data（字段与 TaskDetailData 一致）。"""
    return {
        "task_id": "tsk_test_1",
        "status": status,
        "phase": "visits",
        "tag": "t10",
        "dry_run": False,
        "spec_digest": "a" * 64,
        "created_at": "2026-11-23T13:00:02+08:00",
        "updated_at": "2026-11-23T13:00:10+08:00",
        "started_at": "2026-11-23T13:00:04+08:00",
        "finished_at": "2026-11-23T13:02:11+08:00" if status == "succeeded" else None,
        "expires_at": "2026-11-30T13:00:02+08:00",
        "progress": {
            "planned_visits": 3,
            "completed_visits": 1,
            "succeeded": 1,
            "failed": 0,
            "current_visit": 2,
        },
        "summary": None,
        "error": None,
        "poll_url": "/api/v1/tasks/tsk_test_1",
        "stream_url": "/api/v1/tasks/tsk_test_1/events",
        "results_url": "/api/v1/tasks/tsk_test_1/results",
        "cancel_url": "/api/v1/tasks/tsk_test_1/cancel",
    }


RESULT_ITEM: dict[str, Any] = {
    "visit_index": 1,
    "status": "succeeded",
    "target_url": "https://example.com/landing",
    "landing_url": "https://example.com/final",
    "visited_at": "2026-11-23T13:02:11+08:00",
    "dwell_seconds": 12,
    "scan_count": 3,
    "clicked": True,
    "captcha_solved": False,
    "outbound_ip": "203.0.113.7",
    "user_agent": (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
        "MicroMessenger/8.0.73 NetType/WIFI"
    ),
    "device": {
        "platform": "Android",
        "width": 393,
        "height": 852,
        "pixel_ratio": 2.75,
        "renderer": "Adreno (TM) 740",
    },
    "proxy": {"kind": "socks5", "endpoint": "1.2.3.4:1080"},
    "artifacts": ["art_1"],
}


#: 实例对象样例（§5.3 字段的最小集，供 instance_create/get/list 的假响应复用）
INSTANCE_VIEW_SAMPLE: dict[str, Any] = {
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
    "created_at": "2026-11-26T10:12:03+08:00",
    "ready_at": "2026-11-26T10:12:05+08:00",
    "last_active_at": "2026-11-26T10:12:05+08:00",
    "expires_at": "2026-11-26T10:27:03+08:00",
    "closed_at": None,
    "close_reason": None,
    "failure": None,
    "tags": {},
}


def _success_steps(tool_name: str) -> list[Step]:
    """按工具返回它需要的成功响应序列。"""
    if tool_name == "kunkun_server_status":
        return [(200, envelope({"status": "ok", "ready": True}))]
    if tool_name == "kunkun_preview_task":
        return [(200, envelope({"dry_run": True, "estimated_visits": 2}))]
    if tool_name == "kunkun_run_task":
        return [(202, envelope({"task_id": "tsk_test_1", "status": "queued"}))]
    if tool_name == "kunkun_wait_task":
        return [(200, envelope(task_detail("succeeded")))]
    if tool_name == "kunkun_cancel_task":
        return [(200, envelope({"task_id": "tsk_test_1", "status": "cancelled"}))]
    if tool_name == "kunkun_list_devices":
        return [(200, envelope({"total_devices": 6, "include_ua": True}))]
    if tool_name == "kunkun_check_proxy":
        return [(200, envelope({"ok": True, "outbound_ip": "203.0.113.7"}))]
    if tool_name == "kunkun_get_report":
        return [
            (200, envelope(task_detail("succeeded"))),
            (200, envelope({"results": [RESULT_ITEM], "total": 1})),
        ]
    if tool_name == "kunkun_instance_create":
        return [(200, envelope(INSTANCE_VIEW_SAMPLE))]
    if tool_name == "kunkun_instance_list":
        return [
            (
                200,
                envelope(
                    {
                        "items": [INSTANCE_VIEW_SAMPLE],
                        "count": 1,
                        "next_cursor": None,
                    }
                ),
            )
        ]
    if tool_name == "kunkun_instance_get":
        return [(200, envelope(INSTANCE_VIEW_SAMPLE))]
    if tool_name == "kunkun_instance_cdp":
        return [
            (
                200,
                envelope(
                    {
                        "instance_id": "ins_test_1",
                        "status": "ready",
                        "cdp": {
                            "mode": "relay",
                            "role": "controller",
                            "protocol": "1.3",
                            "http_url": "http://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp",
                            "discovery_url": "http://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp/t/tk_1",
                            "ws_url": "ws://127.0.0.1:8787/api/v1/instances/ins_test_1/cdp/ws?ticket=tk_1",
                            "ticket": "tk_1",
                            "ticket_expires_at": "2026-11-26T10:22:03+08:00",
                        },
                    }
                ),
            )
        ]
    if tool_name == "kunkun_instance_act":
        return [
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
            )
        ]
    if tool_name == "kunkun_instance_screenshot":
        return [
            (
                200,
                envelope(
                    {
                        "instance_id": "ins_test_1",
                        "format": "png",
                        "image_base64": "iVBORw0KGgo=",
                        "width": 393,
                        "height": 873,
                        "bytes": 8,
                        "full_page": False,
                        "device": {"width": 393, "height": 873, "dpr": 2.75},
                    }
                ),
            )
        ]
    if tool_name == "kunkun_instance_actions":
        return [
            (
                200,
                envelope(
                    {
                        "instance_id": "ins_test_1",
                        "items": [
                            {
                                "seq": 3,
                                "at": "2026-11-26T10:12:09+08:00",
                                "source": "ai",
                                "kind": "click",
                                "x": 120.0,
                                "y": 240.0,
                                "label": "点击登录",
                                "method": "Input.dispatchMouseEvent",
                            }
                        ],
                        "count": 1,
                    }
                ),
            )
        ]
    if tool_name == "kunkun_instance_close":
        return [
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
            )
        ]
    if tool_name == "kunkun_browser_status":
        return [
            (
                200,
                envelope(
                    {
                        "checked_at": "2026-11-27T09:00:00+08:00",
                        "host": {"platform": "darwin", "arch": "arm64"},
                        "paths_masked": False,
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
                                    "warnings": [],
                                    "detail": "符号链接 -> /Applications/Google Chrome.app",
                                },
                                "reason": "",
                                "explanation": "",
                                "candidates": [],
                                "installs": [],
                                "lock_versions": ["145.0.7632.6"],
                                "warnings": [],
                            },
                            {
                                "engine": "firefox",
                                "available": False,
                                "selected": None,
                                "reason": "no_candidate",
                                "explanation": "未发现可驱动的 Firefox：只认托管的 Playwright 构建",
                                "candidates": [],
                                "installs": [],
                                "lock_versions": ["1509"],
                                "warnings": [],
                            },
                        ],
                        "lock": {
                            "found": True,
                            "path": "/Users/tester/browsers.lock.json",
                            "origin": "packaged",
                            "platform": "darwin",
                            "arch": "arm64",
                            "versions": {"chromium": ["145.0.7632.6"]},
                            "note": None,
                        },
                        "manifest": {
                            "schema_version": 1,
                            "updated_at": None,
                            "installs": 0,
                            "corrupt": False,
                        },
                        "warnings": [],
                    }
                ),
            )
        ]
    if tool_name == "kunkun_browser_install":
        return [
            (
                202,
                envelope(
                    {
                        "job_id": "bjob_test_1",
                        "engine": "chromium",
                        "source": "managed",
                        "version": "145.0.7632.6",
                        "state": "precheck",
                        "poll_url": "/api/v1/browsers/install/bjob_test_1",
                        "events_url": "/api/v1/browsers/install/bjob_test_1/events",
                        "created_at": "2026-11-27T09:00:00+08:00",
                    }
                ),
            )
        ]
    return [(200, envelope({"task_id": "tsk_test_1", "results": [], "total": 0}))]


#: 每个工具一次调用应命中的 (HTTP 方法, 路径)
EXPECTED_CALLS: dict[str, tuple[tuple[str, str], ...]] = {
    "kunkun_server_status": (("GET", "/healthz"),),
    "kunkun_preview_task": (("POST", "/api/v1/tasks/preview"),),
    "kunkun_run_task": (("POST", "/api/v1/tasks"),),
    "kunkun_get_task": (("GET", "/api/v1/tasks/tsk_test_1"),),
    "kunkun_wait_task": (("GET", "/api/v1/tasks/tsk_test_1"),),
    "kunkun_get_results": (("GET", "/api/v1/tasks/tsk_test_1/results"),),
    "kunkun_cancel_task": (("POST", "/api/v1/tasks/tsk_test_1/cancel"),),
    "kunkun_list_devices": (("GET", "/api/v1/devices/stats"),),
    "kunkun_check_proxy": (("POST", "/api/v1/proxies/test"),),
    "kunkun_get_report": (
        ("GET", "/api/v1/tasks/tsk_test_1"),
        ("GET", "/api/v1/tasks/tsk_test_1/results"),
    ),
    "kunkun_instance_create": (("POST", "/api/v1/instances"),),
    "kunkun_instance_list": (("GET", "/api/v1/instances"),),
    "kunkun_instance_get": (("GET", "/api/v1/instances/ins_test_1"),),
    "kunkun_instance_cdp": (("GET", "/api/v1/instances/ins_test_1/cdp"),),
    "kunkun_instance_act": (("POST", "/api/v1/instances/ins_test_1/actions"),),
    "kunkun_instance_screenshot": (
        ("POST", "/api/v1/instances/ins_test_1/screenshot"),
    ),
    "kunkun_instance_actions": (("GET", "/api/v1/instances/ins_test_1/actions"),),
    "kunkun_instance_close": (("DELETE", "/api/v1/instances/ins_test_1"),),
    # 2026-11-26 浏览器供给计划 §7.3：两个浏览器工具各映射到一条端点
    "kunkun_browser_status": (("GET", "/api/v1/browsers"),),
    "kunkun_browser_install": (("POST", "/api/v1/browsers/install"),),
}

#: 每个工具一次调用的示例参数
TOOL_CALL_SAMPLES: dict[str, dict[str, Any]] = {
    "kunkun_server_status": {},
    "kunkun_preview_task": {
        "url": "https://example.com/landing",
        "scan_mode": "wechat",
        "task_count": 2,
        "proxy": "1.2.3.4:1080",
    },
    "kunkun_run_task": {
        "target": {"url": "https://example.com/landing"},
        "visits": {"task_count": 2},
        "browser": {"tag": "t10"},
    },
    "kunkun_get_task": {"task_id": "tsk_test_1"},
    "kunkun_wait_task": {"task_id": "tsk_test_1"},
    "kunkun_get_results": {"task_id": "tsk_test_1", "limit": 25, "cursor": 3},
    "kunkun_cancel_task": {"task_id": "tsk_test_1"},
    "kunkun_list_devices": {"scan_mode": "wechat", "include_ua": True},
    "kunkun_check_proxy": {
        "endpoint": "1.2.3.4:1080",
        "target_url": "https://example.com/landing",
    },
    "kunkun_get_report": {"task_id": "tsk_test_1"},
    "kunkun_instance_create": {
        "mode": "wechat",
        "proxy": "1.2.3.4:1080",
        "headless": True,
        "profile": "ephemeral",
        "overlay": "viewer",
        "ttl_seconds": 900,
        "wait_seconds": 5,
        "dry_run": False,
    },
    "kunkun_instance_list": {"status": "ready", "limit": 20},
    "kunkun_instance_get": {"instance_id": "ins_test_1"},
    "kunkun_instance_cdp": {"instance_id": "ins_test_1", "rotate": False},
    "kunkun_instance_act": {
        "instance_id": "ins_test_1",
        "action": "click",
        "selector": "button.login",
        "label": "点击登录",
    },
    "kunkun_instance_screenshot": {
        "instance_id": "ins_test_1",
        "format": "png",
        "full_page": False,
    },
    "kunkun_instance_actions": {"instance_id": "ins_test_1", "limit": 50},
    "kunkun_instance_close": {"instance_id": "ins_test_1", "force": False},
    "kunkun_browser_status": {},
    "kunkun_browser_install": {"engine": "chromium", "version": "145.0.7632.6"},
}


# --------------------------------------------------------------------------- #
# 1. 工具定义与 schema
# --------------------------------------------------------------------------- #


def test_tools_payload_has_twenty_tools_with_writable_descriptions() -> None:
    """tools/list 返回 20 个工具（10 任务 + 8 实例 + 2 浏览器），描述含五要素。"""
    payload = tools.build_tools_payload()

    assert set(payload) == {"tools"}
    assert [item["name"] for item in payload["tools"]] == list(ALL_TOOL_ORDER)
    for item in payload["tools"]:
        assert set(item) == {"name", "title", "description", "inputSchema", "annotations"}
        assert item["title"], item["name"]
        description = item["description"]
        for keyword in ("何时用", "前置", "副作用", "耗时", "何时不要用"):
            assert keyword in description, (item["name"], keyword)
        assert len(description) >= 80, item["name"]
        json.dumps(item, ensure_ascii=False)


def test_every_tool_schema_and_annotations_are_valid() -> None:
    """每个 inputSchema 都是自包含对象 schema，annotations 是四个布尔提示。"""
    payload = tools.build_tools_payload()
    for item in payload["tools"]:
        schema = item["inputSchema"]
        assert schema["type"] == "object", item["name"]
        assert isinstance(schema["properties"], dict), item["name"]
        assert schema.get("additionalProperties") is False, item["name"]
        required = schema.get("required", [])
        assert set(required) <= set(schema["properties"]), item["name"]
        rendered = json.dumps(schema)
        assert "$ref" not in rendered, item["name"]
        assert "$defs" not in rendered, item["name"]
        for property_name, property_schema in schema["properties"].items():
            assert isinstance(property_schema, dict)
            assert (
                "type" in property_schema
                or "anyOf" in property_schema
                or "enum" in property_schema
                or "properties" in property_schema
            ), (item["name"], property_name)

        annotations = item["annotations"]
        assert set(annotations) == {
            "readOnlyHint",
            "idempotentHint",
            "openWorldHint",
            "destructiveHint",
        }, item["name"]
        assert all(isinstance(value, bool) for value in annotations.values())
        assert annotations["readOnlyHint"] is (item["name"] in READ_ONLY_TOOLS), item["name"]

    by_name = {item["name"]: item for item in payload["tools"]}
    assert {name: item["inputSchema"].get("required", []) for name, item in by_name.items()} == {
        "kunkun_server_status": [],
        "kunkun_preview_task": ["url"],
        "kunkun_run_task": ["target"],
        "kunkun_get_task": ["task_id"],
        "kunkun_wait_task": ["task_id"],
        "kunkun_get_results": ["task_id"],
        "kunkun_cancel_task": ["task_id"],
        "kunkun_list_devices": [],
        "kunkun_check_proxy": ["endpoint"],
        "kunkun_get_report": ["task_id"],
        "kunkun_instance_create": [],
        "kunkun_instance_list": [],
        "kunkun_instance_get": ["instance_id"],
        "kunkun_instance_cdp": ["instance_id"],
        "kunkun_instance_act": ["instance_id", "action"],
        "kunkun_instance_screenshot": ["instance_id"],
        "kunkun_instance_actions": ["instance_id"],
        "kunkun_instance_close": ["instance_id"],
        # 浏览器工具：status 无参数；install 至少要给 engine（唯一必填）
        "kunkun_browser_status": [],
        "kunkun_browser_install": ["engine"],
    }
    assert by_name["kunkun_run_task"]["annotations"] == {
        "readOnlyHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
        "destructiveHint": False,
    }
    assert by_name["kunkun_check_proxy"]["annotations"]["openWorldHint"] is True
    assert by_name["kunkun_cancel_task"]["annotations"]["idempotentHint"] is True
    assert by_name["kunkun_server_status"]["annotations"]["openWorldHint"] is False


def _leaves_without_default(
    schema: dict[str, Any], prefix: str = ""
) -> list[str]:
    """递归收集缺少 default 的叶子字段路径（分组对象的默认值由子字段携带）。"""
    missing: list[str] = []
    for name, child in (schema.get("properties") or {}).items():
        path = f"{prefix}{name}"
        if isinstance(child, dict) and isinstance(child.get("properties"), dict):
            missing.extend(_leaves_without_default(child, f"{path}."))
            continue
        if not isinstance(child, dict) or "default" not in child:
            missing.append(path)
    return missing


def test_run_task_schema_matches_task_spec_fields() -> None:
    """run_task 的 schema 与 TaskSpec 字段一一对应，且保留默认值（禁止省略隐式默认）。"""
    schema = tools.RUN_TASK_INPUT_SCHEMA
    properties = schema["properties"]

    assert set(properties) == set(TaskSpec.model_fields)
    assert schema["required"] == ["target"]
    # 每个叶子字段都显式带 default（分组对象的默认值由子字段携带）
    assert _leaves_without_default(schema) == []
    for group in (
        "visits",
        "dwell",
        "interval",
        "device",
        "proxy",
        "browser",
        "automation",
        "output",
        "limits",
    ):
        assert properties[group]["type"] == "object", group

    target = properties["target"]
    assert set(target["properties"]) == {"url", "urls"}
    assert target["properties"]["url"]["anyOf"][0]["type"] == "string"
    assert target["properties"]["urls"]["anyOf"][0]["items"] == {"type": "string"}

    assert properties["scan_mode"]["enum"] == ["wechat", "browser", "qq", "soul"]
    assert properties["scan_mode"]["default"] == "wechat"
    task_count = properties["visits"]["properties"]["task_count"]
    assert task_count["type"] == "integer"
    assert task_count["default"] == 1
    assert (task_count["minimum"], task_count["maximum"]) == (1, 20)
    scan_count = properties["visits"]["properties"]["scan_count"]["properties"]
    assert scan_count["min"]["default"] == 1 and scan_count["max"]["default"] == 3
    assert properties["dwell"]["properties"]["min_seconds"]["default"] == 8
    assert properties["dwell"]["properties"]["max_seconds"]["default"] == 20
    assert properties["interval"]["properties"]["max_seconds"]["default"] == 15
    assert properties["device"]["properties"]["android_ratio"]["default"] == 0.5
    assert properties["device"]["properties"]["engine"]["enum"] == [
        "auto",
        "chromium",
        "firefox",
    ]
    assert properties["proxy"]["properties"]["no_proxy"]["default"] is False
    assert properties["browser"]["properties"]["headless"]["default"] is True
    assert properties["browser"]["properties"]["tag"]["default"] == "api"
    assert (
        properties["automation"]["properties"]["captcha"]["properties"]["max_rounds"][
            "maximum"
        ]
        == 5
    )
    assert (
        properties["output"]["properties"]["callback_url"]["anyOf"][0]["type"] == "string"
    )
    limits = properties["limits"]["properties"]
    assert limits["timeout_seconds"]["default"] == 900
    assert limits["timeout_seconds"]["minimum"] == 60
    assert limits["timeout_seconds"]["maximum"] == 3600
    assert limits["max_vision_calls"]["maximum"] == 200
    assert limits["allow_test_mode"]["default"] is False
    assert properties["dry_run"]["type"] == "boolean"
    assert properties["dry_run"]["default"] is False

    assert tools.build_tools_payload()["tools"][2]["inputSchema"] == schema


def test_task_spec_schema_copy_is_isolated() -> None:
    """build_tools_payload 返回深拷贝：调用方改 schema 不会污染下一次读取。"""
    first = tools.build_tools_payload()
    first["tools"][2]["inputSchema"]["properties"]["target"]["properties"]["url"][
        "description"
    ] = "被改坏的描述"
    second = tools.build_tools_payload()
    assert (
        second["tools"][2]["inputSchema"]["properties"]["target"]["properties"]["url"][
            "description"
        ]
        != "被改坏的描述"
    )


def test_tool_constants_align_with_service_config() -> None:
    """工具层的路径常量与 API 服务配置保持一致（防止两处漂移）。"""
    assert tools.API_PREFIX == api_config.API_PREFIX == "/api/v1"
    assert tools.HEALTHZ_PATH == "/healthz"
    assert tools.MAX_PAGE_LIMIT == tasks_router.MAX_PAGE_LIMIT == 200
    assert tools.MAX_WAIT_TASK_SECONDS == 300


def test_get_tool_accepts_short_aliases_and_rejects_unknown() -> None:
    """工具名容忍省略 kunkun_ 前缀、- 与 _ 差异与大小写；未知工具抛 UnknownToolError。"""
    assert tools.get_tool("run_task").name == "kunkun_run_task"
    assert tools.get_tool("KUNKUN-GET-TASK").name == "kunkun_get_task"
    assert tools.get_tool(" kunkun_wait_task ").name == "kunkun_wait_task"
    assert set(tools.TOOL_ALIASES) == {
        name.removeprefix("kunkun_") for name in ALL_TOOL_ORDER
    }

    with pytest.raises(tools.UnknownToolError) as excinfo:
        tools.get_tool("kunkun_rm_rf")
    assert "kunkun_run_task" in str(excinfo.value)
    assert excinfo.value.available == ALL_TOOL_ORDER


# --------------------------------------------------------------------------- #
# 2. tools/call → HTTP 方法/路径映射
# --------------------------------------------------------------------------- #


def test_call_tool_maps_every_tool_to_expected_method_and_path() -> None:
    """20 个工具各自映射到唯一正确的方法与路径（MockTransport 记录断言）。"""
    for name in ALL_TOOL_ORDER:
        client, recorded = recording_client(*_success_steps(name))
        clock = FakeClock()
        try:
            result = tools.call_tool(
                name,
                TOOL_CALL_SAMPLES[name],
                client,
                sleep=clock.sleep,
                monotonic=clock.monotonic,
            )
        finally:
            client.close()

        assert result.ok, (name, result.err_code, result.message)
        expected = EXPECTED_CALLS[name]
        assert result.calls == tuple(
            f"{method} {path}" for method, path in expected
        ), name
        assert [(item.method, item.path) for item in recorded] == list(expected), name
        assert result.status_code is not None
        payload = result.to_payload()
        assert payload["ok"] is True and payload["err_code"] is None


def test_run_task_body_is_full_spec_with_defaults() -> None:
    """run_task 请求体是完整 TaskSpec（显式默认值），而不是只传少量字段。"""
    client, recorded = recording_client((202, envelope({"task_id": "tsk_test_1"})))
    try:
        result = tools.call_tool(
            "kunkun_run_task", TOOL_CALL_SAMPLES["kunkun_run_task"], client
        )
    finally:
        client.close()

    assert result.ok
    body = recorded[0].body
    assert body["target"]["url"] == "https://example.com/landing"
    assert body["target"]["urls"] is None
    assert body["visits"]["task_count"] == 2
    assert body["browser"]["tag"] == "t10"
    assert body["dry_run"] is False
    assert body["limits"]["timeout_seconds"] == 900
    assert body["dwell"]["min_seconds"] == 8
    assert body["scan_mode"] == "wechat"
    assert TaskSpec.model_validate(body).digest()


def test_preview_body_carries_flat_arguments() -> None:
    """preview 的扁平参数被拼成 TaskSpec 形状（目标/轮数/设备比例/代理）。"""
    client, recorded = recording_client((200, envelope({"dry_run": True})))
    try:
        result = tools.call_tool(
            "kunkun_preview_task", TOOL_CALL_SAMPLES["kunkun_preview_task"], client
        )
    finally:
        client.close()

    assert result.ok
    body = recorded[0].body
    assert body["target"]["url"] == "https://example.com/landing"
    assert body["visits"]["task_count"] == 2
    assert body["device"]["android_ratio"] == 0.5
    assert body["proxy"]["normal"] == "1.2.3.4:1080"
    assert body["proxy"]["no_proxy"] is False
    assert body["dry_run"] is False


def test_query_parameters_for_results_cancel_and_devices() -> None:
    """分页/等待/筛选参数走 query string，且只带需要的键。"""
    client, recorded = recording_client(
        (200, envelope({"results": [], "total": 0})),
        (200, envelope({"task_id": "tsk_test_1", "status": "cancelled"})),
        (200, envelope({"total_devices": 6})),
    )
    try:
        results = tools.call_tool(
            "kunkun_get_results",
            {"task_id": "tsk_test_1", "limit": 25, "cursor": 3},
            client,
        )
        cancelled = tools.call_tool(
            "kunkun_cancel_task", {"task_id": "tsk_test_1"}, client
        )
        devices = tools.call_tool("kunkun_list_devices", {"scan_mode": "qq"}, client)
    finally:
        client.close()

    assert results.ok and cancelled.ok and devices.ok
    assert recorded[0].params == {"limit": "25", "cursor": "3"}
    assert recorded[1].params == {"wait": "false"}
    assert recorded[2].params == {"mode": "qq"}
    assert recorded[1].method == "POST"
    assert recorded[2].method == "GET"


def test_unsafe_task_id_is_rejected_before_http() -> None:
    """task_id 含路径分隔符/空白/超长时本地拒绝，绝不拼出别的路由。"""
    client, recorded = recording_client()
    try:
        for unsafe in ("tsk/../etc", "../tasks", "tsk_1?x=1", "tsk 1", "a" * 65):
            result = tools.call_tool("kunkun_get_task", {"task_id": unsafe}, client)
            assert not result.ok, unsafe
            assert result.err_code == "invalid_spec", unsafe
            assert result.data["fields"][0]["field"] == "task_id", unsafe
            assert result.calls == (), unsafe
    finally:
        client.close()

    assert recorded == []


def test_task_id_is_sent_as_one_path_segment() -> None:
    """合法 task_id 原样作为单个路径段发送。"""
    client, recorded = recording_client((200, envelope(task_detail("running"))))
    try:
        result = tools.call_tool(
            "kunkun_get_task", {"task_id": "tsk_01jb8q2m4x"}, client
        )
    finally:
        client.close()

    assert result.ok
    assert result.calls == ("GET /api/v1/tasks/tsk_01jb8q2m4x",)
    assert recorded[0].path == "/api/v1/tasks/tsk_01jb8q2m4x"


def test_invalid_arguments_are_rejected_before_any_http_call() -> None:
    """必填缺失 / 额外参数 / 非对象 arguments 都在本地拒绝，不发起请求。"""
    client, recorded = recording_client()
    try:
        missing = tools.call_tool("kunkun_get_task", {}, client)
        extra = tools.call_tool(
            "kunkun_get_task", {"task_id": "tsk_test_1", "timeout": 5}, client
        )
        not_object = tools.call_tool("kunkun_get_task", [], client)  # type: ignore[arg-type]
        no_args_tool = tools.call_tool(
            "kunkun_server_status", {"verbose": True}, client
        )
    finally:
        client.close()

    for result in (missing, extra, not_object, no_args_tool):
        assert not result.ok
        assert result.err_code == "invalid_spec"
        assert result.calls == ()
    assert recorded == []
    assert missing.data["fields"][0]["field"] == "task_id"
    assert extra.data["fields"][0]["field"] == "timeout"
    assert not_object.data["fields"][0]["field"] == "arguments"
    assert no_args_tool.data["fields"][0]["field"] == "verbose"


def test_scalar_strings_are_coerced_for_llm_friendliness() -> None:
    """LLM 常把数字/布尔写成字符串：数字与布尔参数要宽松接受。"""
    client, recorded = recording_client(
        (200, envelope({"results": [], "total": 0})),
        (200, envelope({"total_devices": 6})),
        (200, envelope({"task_id": "tsk_test_1"})),
    )
    try:
        results = tools.call_tool(
            "kunkun_get_results",
            {"task_id": "tsk_test_1", "limit": "25", "cursor": "3"},
            client,
        )
        devices = tools.call_tool(
            "kunkun_list_devices",
            {"scan_mode": "WECHAT", "include_ua": "true", "limit": "10"},
            client,
        )
        cancelled = tools.call_tool(
            "kunkun_cancel_task", {"task_id": "tsk_test_1", "wait": "true"}, client
        )
    finally:
        client.close()

    assert results.ok and devices.ok and cancelled.ok
    assert recorded[0].params == {"limit": "25", "cursor": "3"}
    assert recorded[1].params == {"mode": "wechat", "include": "ua", "limit": "10"}
    assert recorded[2].params == {"wait": "true"}


def test_bad_argument_values_are_rejected_with_field_hint() -> None:
    """越界/类型错的参数返回 invalid_spec + 字段名，且不发请求。"""
    client, recorded = recording_client()
    try:
        timeout = tools.call_tool(
            "kunkun_wait_task",
            {"task_id": "tsk_test_1", "timeout_seconds": 301},
            client,
        )
        limit = tools.call_tool(
            "kunkun_get_results", {"task_id": "tsk_test_1", "limit": 0}, client
        )
        boolean = tools.call_tool(
            "kunkun_cancel_task", {"task_id": "tsk_test_1", "wait": "maybe"}, client
        )
        empty_id = tools.call_tool("kunkun_get_task", {"task_id": "   "}, client)
    finally:
        client.close()

    assert recorded == []
    assert timeout.data["fields"][0]["field"] == "timeout_seconds"
    assert limit.data["fields"][0]["field"] == "limit"
    assert boolean.data["fields"][0]["field"] == "wait"
    assert empty_id.data["fields"][0]["field"] == "task_id"
    for result in (timeout, limit, boolean, empty_id):
        assert not result.ok and result.err_code == "invalid_spec"


# --------------------------------------------------------------------------- #
# 3. 本地预检（TaskSpec）与 API 错误透传
# --------------------------------------------------------------------------- #


def test_run_task_preflight_rejects_infinite_test_mode_without_http() -> None:
    """dwell.min_seconds=0 必须显式 allow_test_mode：本地就拒绝，绝不建任务。"""
    client, recorded = recording_client()
    try:
        result = tools.call_tool(
            "kunkun_run_task",
            {"target": {"url": "https://example.com"}, "dwell": {"min_seconds": 0}},
            client,
        )
    finally:
        client.close()

    assert not result.ok
    assert result.err_code == "invalid_spec"
    assert result.calls == ()
    assert recorded == []
    messages = " ".join(field.get("message") or "" for field in result.data["fields"])
    assert "allow_test_mode" in messages


def test_run_task_preflight_rejects_unknown_field_and_bad_url() -> None:
    """未知字段与非法 URL 都由 TaskSpec 本地校验拦下（服务端零请求）。"""
    client, recorded = recording_client()
    try:
        unknown = tools.call_tool(
            "kunkun_run_task",
            {"target": {"url": "https://example.com"}, "unknown": 1},
            client,
        )
        bad_url = tools.call_tool(
            "kunkun_run_task", {"target": {"url": "ftp://example.com"}}, client
        )
    finally:
        client.close()

    assert recorded == []
    for result in (unknown, bad_url):
        assert not result.ok and result.err_code == "invalid_spec"
        assert result.calls == ()
    assert unknown.data["fields"][0]["field"] == "unknown"
    assert any(field["field"].startswith("target") for field in bad_url.data["fields"])


def test_api_error_envelope_becomes_readable_tool_result() -> None:
    """API 业务错误（422 invalid_spec）原样保留字段级信息，不抛异常。"""
    client, _ = recording_client(
        (
            422,
            envelope(
                {
                    "hint": "请按 data.fields[] 修正对应字段后重试",
                    "retriable": False,
                    "fields": [
                        {
                            "field": "visits.task_count",
                            "message": "超上限",
                            "hint": "<=20",
                        }
                    ],
                },
                message="任务参数校验失败",
                code=422,
                err_code="invalid_spec",
            ),
        )
    )
    try:
        result = tools.call_tool("kunkun_get_results", {"task_id": "tsk_test_1"}, client)
    finally:
        client.close()

    assert not result.ok
    assert result.err_code == "invalid_spec"
    assert result.status_code == 422
    assert result.message == "任务参数校验失败"
    assert result.request_id == "req_test"
    assert result.data["fields"][0]["field"] == "visits.task_count"
    assert result.data["retriable"] is False

    mcp_result = result.to_mcp_result()
    assert mcp_result["isError"] is True
    assert json.loads(mcp_result["content"][0]["text"]) == mcp_result["structuredContent"]


def test_transport_failure_is_reported_as_transport_error() -> None:
    """服务没起（ConnectError）要变成可行动提示，而不是抛异常。"""
    client, recorded = recording_client(httpx.ConnectError("connection refused"))
    try:
        result = tools.call_tool("kunkun_server_status", {}, client)
    finally:
        client.close()

    assert len(recorded) == 1
    assert not result.ok
    assert result.err_code == tools.TRANSPORT_ERR_CODE == "transport_error"
    assert result.status_code is None
    assert "连接" in result.message
    assert "api_service.run" in result.data["hint"]


def test_non_envelope_response_falls_back_to_status_err_code() -> None:
    """反向代理返回 HTML/502 时按状态码兜底，并保留正文摘要供排障。"""
    client, _ = recording_client(
        httpx.Response(
            502,
            text="<html>bad gateway</html>",
            headers={"content-type": "text/html"},
        )
    )
    try:
        result = tools.call_tool("kunkun_get_task", {"task_id": "tsk_test_1"}, client)
    finally:
        client.close()

    assert not result.ok
    assert result.err_code == "browser_launch_failed"
    assert result.status_code == 502
    assert result.data["http_status"] == 502
    assert "非 JSON 信封" in result.message
    assert "bad gateway" in result.message


def test_degraded_healthz_keeps_check_details() -> None:
    """服务未就绪（503 / ready=false）时仍把检查项交给 AI，只是 ok=false。"""
    degraded = {
        "status": "degraded",
        "alive": True,
        "ready": False,
        "browser": {
            "firefox_available": False,
            "chromium_available": True,
            "available": True,
        },
        "device_library": {"available": False, "device_count": 0},
        "database": {"ok": True},
    }
    client, _ = recording_client(
        (503, envelope(degraded, message="服务未就绪", code=503, err_code=None))
    )
    try:
        result = tools.call_tool("kunkun_server_status", {}, client)
    finally:
        client.close()

    assert not result.ok
    assert result.status_code == 503
    assert result.err_code == "internal_error"
    assert result.data["ready"] is False
    assert result.data["device_library"]["available"] is False
    assert result.message == "服务未就绪"


# --------------------------------------------------------------------------- #
# 4. wait_task 轮询与 get_report 渲染
# --------------------------------------------------------------------------- #


def test_wait_task_polls_until_terminal_with_injected_clock() -> None:
    """wait_task 轮询到终态即停止，返回轮询次数与等待秒数（假时钟不真实等待）。"""
    clock = FakeClock()
    client, recorded = recording_client(
        (200, envelope(task_detail("running"))),
        (200, envelope(task_detail("running"))),
        (200, envelope(task_detail("succeeded"))),
    )
    try:
        result = tools.call_tool(
            "kunkun_wait_task",
            {
                "task_id": "tsk_test_1",
                "timeout_seconds": 60,
                "poll_interval_seconds": 2,
            },
            client,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
    finally:
        client.close()

    assert result.ok
    assert result.data["status"] == "succeeded"
    assert result.data["terminal"] is True
    assert result.data["timed_out"] is False
    assert result.data["polls"] == 3
    assert result.data["waited_seconds"] == 4
    assert clock.sleeps == [2.0, 2.0]
    assert len(recorded) == 3
    assert result.calls == ("GET /api/v1/tasks/tsk_test_1",) * 3
    assert "终态" in result.message


def test_wait_task_times_out_without_being_an_error() -> None:
    """超时不是错误：返回 timed_out=true + 当前状态，提示继续等待或改查。"""
    clock = FakeClock()
    client, _ = recording_client(*[(200, envelope(task_detail("running")))] * 4)
    try:
        result = tools.call_tool(
            "kunkun_wait_task",
            {
                "task_id": "tsk_test_1",
                "timeout_seconds": 5,
                "poll_interval_seconds": 2,
            },
            client,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
    finally:
        client.close()

    assert result.ok
    assert result.data["timed_out"] is True
    assert result.data["terminal"] is False
    assert result.data["status"] == "running"
    assert result.data["polls"] == 4
    assert result.data["waited_seconds"] >= 5
    assert "未到终态" in result.message


def test_wait_task_stops_immediately_on_api_error() -> None:
    """轮询中遇到 404 立即返回错误，不继续打服务端。"""
    clock = FakeClock()
    client, recorded = recording_client(
        (
            404,
            envelope(
                {"hint": "核对 id"},
                message="任务不存在：tsk_x",
                code=404,
                err_code="not_found",
            ),
        )
    )
    try:
        result = tools.call_tool(
            "kunkun_wait_task",
            {"task_id": "tsk_x"},
            client,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
    finally:
        client.close()

    assert not result.ok
    assert result.err_code == "not_found"
    assert len(recorded) == 1
    assert clock.sleeps == []


def test_get_report_text_is_human_readable() -> None:
    """get_report(text) 输出固定行序的人读摘要，字段值来自结果最小集。"""
    detail = task_detail("succeeded")
    detail["progress"] = {
        "planned_visits": 3,
        "completed_visits": 3,
        "succeeded": 3,
        "failed": 0,
        "current_visit": 3,
    }
    detail["summary"] = {
        "outbound_ips": ["203.0.113.7"],
        "clicked": 1,
        "captcha_solved": 0,
    }
    client, recorded = recording_client(
        (200, envelope(detail)),
        (200, envelope({"results": [RESULT_ITEM], "total": 1})),
    )
    try:
        result = tools.call_tool(
            "kunkun_get_report", {"task_id": "tsk_test_1", "format": "text"}, client
        )
    finally:
        client.close()

    assert result.ok
    assert len(recorded) == 2
    assert recorded[1].params == {"limit": "200"}
    text = result.data["text"]
    assert result.data["format"] == "text"
    assert result.data["results_total"] == 1
    assert "任务 tsk_test_1：succeeded（计划 3 轮 / 完成 3 轮 / 成功 3 / 失败 0）" in text
    assert "出口 IP：203.0.113.7" in text
    assert "--- 第 1 轮 ---" in text
    assert "落地：https://example.com/final" in text
    assert "停留 12 秒；扫码 3 次；点击 是；验证码 否" in text
    assert "设备：Android 393x852 @2.75" in text
    assert "UA：Mozilla/5.0" in text
    assert "代理：socks5 1.2.3.4:1080" in text
    assert "产物：art_1" in text


def test_get_report_json_returns_structured_payload() -> None:
    """get_report(json) 返回 task + results 的结构化报告。"""
    client, _ = recording_client(
        (200, envelope(task_detail("succeeded"))),
        (200, envelope({"results": [RESULT_ITEM], "total": 1})),
    )
    try:
        result = tools.call_tool(
            "kunkun_get_report", {"task_id": "tsk_test_1", "format": "json"}, client
        )
    finally:
        client.close()

    assert result.ok
    assert result.data["format"] == "json"
    report = result.data["report"]
    assert report["task"]["task_id"] == "tsk_test_1"
    assert report["results"][0]["outbound_ip"] == "203.0.113.7"


# --------------------------------------------------------------------------- #
# 5. MCP stdio JSON-RPC
# --------------------------------------------------------------------------- #


def _stdio(server: mcp_server.MCPServer, messages: list[Any]) -> list[dict[str, Any]]:
    """把消息逐行喂给 run_stdio，返回解析后的响应列表。"""
    stdin = io.StringIO(
        "\n".join(
            item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            for item in messages
        )
        + "\n"
    )
    stdout = io.StringIO()
    assert mcp_server.run_stdio(server, stdin=stdin, stdout=stdout) == 0
    return [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]


def test_stdio_initialize_then_tools_list_then_tools_call() -> None:
    """stdio 上跑通 initialize → tools/list → tools/call 三步（通知不产生响应）。"""
    client, recorded = recording_client((200, envelope({"status": "ok", "ready": True})))
    try:
        server = mcp_server.MCPServer(http_client=client)
        responses = _stdio(
            server,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "kunkun_server_status", "arguments": {}},
                },
            ],
        )
    finally:
        client.close()

    assert [item["id"] for item in responses] == [1, 2, 3]
    assert all(item["jsonrpc"] == "2.0" for item in responses)

    init = responses[0]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["serverInfo"]["name"] == "kunkun-mcp"
    assert init["serverInfo"]["version"]
    assert init["capabilities"]["tools"]["listChanged"] is False
    assert "kunkun_run_task" in init["instructions"]

    listed = responses[1]["result"]["tools"]
    assert [item["name"] for item in listed] == list(ALL_TOOL_ORDER)

    call = responses[2]["result"]
    assert call["isError"] is False
    assert call["structuredContent"]["ok"] is True
    assert call["structuredContent"]["tool"] == "kunkun_server_status"
    assert json.loads(call["content"][0]["text"]) == call["structuredContent"]
    assert (recorded[0].method, recorded[0].path) == ("GET", "/healthz")


def test_mcp_protocol_version_negotiation() -> None:
    """客户端请求的受支持版本被回显；未知版本退回默认版本。"""
    client, _ = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        supported = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        unsupported = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            }
        )
        empty = server.handle(
            {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {}}
        )
    finally:
        client.close()

    assert supported is not None and unsupported is not None and empty is not None
    assert supported["result"]["protocolVersion"] == "2024-11-05"
    assert (
        unsupported["result"]["protocolVersion"] == mcp_server.DEFAULT_PROTOCOL_VERSION
    )
    assert empty["result"]["protocolVersion"] == mcp_server.DEFAULT_PROTOCOL_VERSION


def test_mcp_unknown_method_returns_32601() -> None:
    """未知方法返回 -32601（方法不存在）。"""
    client, _ = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        response = server.handle(
            {"jsonrpc": "2.0", "id": 7, "method": "resources/list"}
        )
    finally:
        client.close()

    assert response is not None
    assert response["error"]["code"] == mcp_server.METHOD_NOT_FOUND == -32601
    assert "resources/list" in response["error"]["message"]


def test_mcp_unknown_tool_and_missing_argument_return_32602() -> None:
    """未知工具名与缺少必填参数都是 -32602（参数非法），并给出可行动信息。"""
    client, _ = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        unknown = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "kunkun_nope", "arguments": {}},
            }
        )
        missing = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "kunkun_get_task", "arguments": {}},
            }
        )
        bad_params = server.handle(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": []}
        )
    finally:
        client.close()

    assert unknown is not None and missing is not None and bad_params is not None
    assert unknown["error"]["code"] == mcp_server.INVALID_PARAMS == -32602
    assert unknown["error"]["data"]["available_tools"] == list(ALL_TOOL_ORDER)
    assert missing["error"]["code"] == -32602
    assert missing["error"]["data"]["missing"] == ["task_id"]
    assert bad_params["error"]["code"] == -32602


def test_mcp_internal_error_returns_32603() -> None:
    """工具层抛未捕获异常时返回 -32603，且不把异常栈塞给客户端。"""
    client, _ = recording_client()

    def boom(name: str, arguments: Any, http_client: Any) -> tools.ToolResult:
        raise RuntimeError("boom")

    try:
        server = mcp_server.MCPServer(http_client=client, tool_caller=boom)
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "kunkun_server_status", "arguments": {}},
            }
        )
    finally:
        client.close()

    assert response is not None
    assert response["error"]["code"] == mcp_server.INTERNAL_ERROR == -32603
    assert "RuntimeError" in response["error"]["message"]
    assert "Traceback" not in json.dumps(response, ensure_ascii=False)


def test_mcp_invalid_message_and_notification_handling() -> None:
    """通知不产生响应；非 JSON-RPC 请求返回 -32600；ping 返回空对象。"""
    client, _ = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        notification = server.handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        no_method = server.handle({"id": 1})
        batch = server.handle([1, 2, 3])
        ping = server.handle({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    finally:
        client.close()

    assert notification is None
    assert no_method is not None and no_method["error"]["code"] == -32600
    assert batch is not None and batch["error"]["code"] == -32600 and batch["id"] is None
    assert ping is not None and ping["result"] == {}


def test_stdio_parse_error_returns_32700() -> None:
    """stdin 上的非 JSON 行返回 -32700，且 id 为 null。"""
    client, _ = recording_client()
    try:
        server = mcp_server.MCPServer(http_client=client)
        responses = _stdio(server, ["this-is-not-json", ""])
    finally:
        client.close()

    assert len(responses) == 1
    assert responses[0]["error"]["code"] == mcp_server.PARSE_ERROR == -32700
    assert responses[0]["id"] is None


def test_mcp_tools_call_marks_business_failure_as_is_error() -> None:
    """业务失败（409 proxy_unreachable）以 isError=true 返回，data 保留结构化探测结果。"""
    unreachable = {
        "ok": False,
        "endpoint": "1.2.3.4:1080",
        "connected": False,
        "outbound_ip": None,
        "latency_ms": 12,
        "error": "connect timeout",
        "retriable": True,
    }
    client, _ = recording_client(
        (
            409,
            envelope(
                unreachable,
                message="代理连通性测试失败",
                code=409,
                err_code="proxy_unreachable",
            ),
        )
    )
    try:
        server = mcp_server.MCPServer(http_client=client)
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "kunkun_check_proxy",
                    "arguments": {"endpoint": "1.2.3.4:1080"},
                },
            }
        )
    finally:
        client.close()

    assert response is not None
    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["err_code"] == "proxy_unreachable"
    assert result["structuredContent"]["data"]["latency_ms"] == 12
    assert result["structuredContent"]["data"]["retriable"] is True


# --------------------------------------------------------------------------- #
# 6. 命令行入口与 API 客户端
# --------------------------------------------------------------------------- #


def test_main_runs_stdio_with_env_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """main 从环境变量取 base_url/token，构造客户端后跑 stdio 并正常退出。"""
    captured: dict[str, Any] = {}

    class FakeClient:
        """只实现工具层用到的最小接口。"""

        def __init__(self) -> None:
            self.closed = False

        def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
            return httpx.Response(200, json=envelope({"status": "ok", "ready": True}))

        def close(self) -> None:
            self.closed = True

    def factory(**kwargs: Any) -> FakeClient:
        captured.update(kwargs)
        client = FakeClient()
        captured["client"] = client
        return client

    monkeypatch.setenv(mcp_server.BASE_URL_ENV, "http://127.0.0.1:9999/")
    monkeypatch.setenv(mcp_server.TOKEN_ENV, "kk_test_token")
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "kunkun_server_status", "arguments": {}},
            }
        )
        + "\n"
    )
    stdout = io.StringIO()

    code = mcp_server.main(
        ["--transport", "stdio"], stdin=stdin, stdout=stdout, client_factory=factory
    )

    assert code == 0
    assert captured["base_url"] == "http://127.0.0.1:9999"
    assert captured["token"] == "kk_test_token"
    assert captured["timeout"] == mcp_server.DEFAULT_TIMEOUT_SECONDS
    assert captured["client"].closed is True
    response = json.loads(stdout.getvalue())
    assert response["result"]["isError"] is False
    assert response["result"]["structuredContent"]["data"]["ready"] is True


def test_main_rejects_unsupported_transport_and_bad_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 stdio 传输与非法 base_url 都以退出码 2 拒绝，不创建客户端。"""
    created: list[dict[str, Any]] = []

    def factory(**kwargs: Any) -> Any:
        created.append(kwargs)
        raise AssertionError("不应创建客户端")

    assert mcp_server.main(["--transport", "http"], client_factory=factory) == 2
    assert created == []

    monkeypatch.setenv(mcp_server.BASE_URL_ENV, "127.0.0.1:8787")
    assert mcp_server.main([], client_factory=factory) == 2
    assert created == []


def test_resolve_token_prefers_flag_then_env_then_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """token 解析优先级：命令行 > KUNKUN_API_TOKEN > KUNKUN_API_TOKEN_FILE。"""
    monkeypatch.delenv(mcp_server.TOKEN_ENV, raising=False)
    monkeypatch.delenv(mcp_server.TOKEN_FILE_ENV, raising=False)
    assert mcp_server.resolve_token() is None
    assert mcp_server.resolve_token("kk_flag") == "kk_flag"

    monkeypatch.setenv(mcp_server.TOKEN_ENV, "kk_env")
    assert mcp_server.resolve_token() == "kk_env"
    assert mcp_server.resolve_token("kk_flag") == "kk_flag"

    monkeypatch.delenv(mcp_server.TOKEN_ENV)
    token_file = tmp_path / "api_token.txt"
    token_file.write_text("kk_file\n", encoding="utf-8")
    monkeypatch.setenv(mcp_server.TOKEN_FILE_ENV, str(token_file))
    assert mcp_server.resolve_token() == "kk_file"

    monkeypatch.setenv(mcp_server.TOKEN_FILE_ENV, str(tmp_path / "missing.txt"))
    assert mcp_server.resolve_token() is None


def test_build_http_client_sets_auth_and_accept_headers() -> None:
    """内置 HTTP 客户端带 Bearer 鉴权与 Accept: application/json，无 token 时不带鉴权头。"""
    client = mcp_server.build_http_client(
        base_url="http://127.0.0.1:8787/", token="kk_x", timeout=5.0
    )
    try:
        assert str(client.base_url).rstrip("/") == "http://127.0.0.1:8787"
        assert client.headers["Authorization"] == "Bearer kk_x"
        assert client.headers["Accept"] == "application/json"
        assert client.headers["User-Agent"].startswith("kunkun-mcp/")
    finally:
        client.close()

    anonymous = mcp_server.build_http_client(
        base_url="http://127.0.0.1:8787", token=None
    )
    try:
        assert "Authorization" not in anonymous.headers
    finally:
        anonymous.close()


# --------------------------------------------------------------------------- #
# 7. AI 文档：意图映射、推荐顺序、30 行 system prompt、curl 示例可执行
# --------------------------------------------------------------------------- #


CURL_DOC = Path("docs/api/curl-examples.md")
SKILL_DOC = Path("docs/api/kunkun-ai-skill.md")


def _bash_blocks(text: str) -> list[str]:
    """提取 markdown 里的 bash 代码块，并把续行折叠成单行命令。"""
    pattern = re.escape(FENCE + "bash") + r"\n(.*?)" + re.escape(FENCE)
    collapsed = [" ".join(block.replace("\\\n", " ").split()) for block in re.findall(pattern, text, re.DOTALL)]
    return [block for block in collapsed if block.strip().startswith("curl")]


def _parse_curl_commands(text: str) -> list[tuple[str, str, Any]]:
    """解析 curl 示例为 (方法, 路径, JSON body 或 None)。"""
    commands: list[tuple[str, str, Any]] = []
    for block in _bash_blocks(text):
        method_match = re.search(r"-X\s+(GET|POST|PUT|PATCH|DELETE)", block)
        method = method_match.group(1) if method_match else "GET"
        path_match = re.search(r"(/api/v1/[A-Za-z0-9_\-/{}.]+)", block)
        assert path_match, f"curl 示例缺少 /api/v1 路径：{block}"
        path = path_match.group(1)
        body: Any = None
        body_match = re.search(r"(?:--data-raw|-d)\s+'(\{.*\})'", block)
        if body_match:
            body = json.loads(body_match.group(1))
        commands.append((method, path, body))
    return commands


def _matches_route(candidates: set[str], path: str) -> bool:
    """按段比较路径，把 {task_id} 这类模板段当通配符。"""
    parts = [item for item in path.split("/") if item]
    for candidate in candidates:
        candidate_parts = [item for item in candidate.split("/") if item]
        if len(candidate_parts) != len(parts):
            continue
        matched = True
        for template, actual in zip(candidate_parts, parts):
            if template.startswith("{") and template.endswith("}"):
                continue
            if template != actual:
                matched = False
                break
        if matched:
            return True
    return False


def test_curl_examples_are_executable_against_real_routes(tmp_path: Path) -> None:
    """5 条 curl 示例的方法/路径都真实存在，创建任务的请求体能通过 TaskSpec 校验。"""
    assert CURL_DOC.is_file(), "缺少 docs/api/curl-examples.md"
    text = CURL_DOC.read_text(encoding="utf-8")
    blocks = _bash_blocks(text)
    commands = _parse_curl_commands(text)
    assert len(commands) == 5, [item[:2] for item in commands]
    assert len(blocks) == 5

    app = create_app(
        api_config.APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    )
    route_methods: dict[str, set[str]] = {}
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in getattr(route, "methods", None) or set():
            route_methods.setdefault(method, set()).add(path)

    seen_paths: set[str] = set()
    for method, path, body in commands:
        assert _matches_route(route_methods.get(method, set()), path), (method, path)
        seen_paths.add(path)
        if body is not None:
            spec = TaskSpec.model_validate(body)
            if path == "/api/v1/tasks":
                assert spec.target.url == "https://example.com/landing"
                assert spec.visits.task_count == 3
                assert spec.browser.tag == "ai-run-001"

    assert {
        "/api/v1/tasks",
        "/api/v1/tasks/tsk_01JB8Q2M4X",
        "/api/v1/tasks/tsk_01JB8Q2M4X/cancel",
        "/api/v1/tasks/tsk_01JB8Q2M4X/events",
        "/api/v1/tasks/tsk_01JB8Q2M4X/results",
    } == seen_paths
    assert all(
        "Authorization: Bearer $KUNKUN_API_TOKEN" in block for block in blocks
    )


def _system_prompt_lines(text: str) -> list[str]:
    """提取 skill 文档里的 30 行 system prompt（按标题特征定位，不绑定章节编号）。"""
    pattern = (
        r"## [^\n]*system prompt[^\n]*30 行[^\n]*\n"
        + r".*?"
        + re.escape(FENCE + "text")
        + r"\n(.*?)"
        + re.escape(FENCE)
    )
    match = re.search(pattern, text, re.DOTALL)
    assert match, "skill 文档缺少 system prompt 代码块"
    return [line for line in match.group(1).splitlines() if line.strip()]


def test_skill_doc_has_intent_map_order_and_system_prompt() -> None:
    """AI skill 文档含意图映射表、推荐顺序、禁止事项与 30 行 system prompt。"""
    assert SKILL_DOC.is_file(), "缺少 docs/api/kunkun-ai-skill.md"
    text = SKILL_DOC.read_text(encoding="utf-8")

    assert "意图 → 工具 → 参数映射表" in text
    assert "## 三、推荐调用顺序" in text
    assert (
        "kunkun_server_status → kunkun_preview_task → kunkun_run_task → "
        "kunkun_wait_task → kunkun_get_results"
    ) in text
    # 章节编号会随文档增补变化（P1 新增「设备实例」后禁止事项后移），按标题特征断言
    assert re.search(r"^## [^\n]*禁止事项", text, re.MULTILINE), "skill 文档缺少禁止事项章节"
    assert "dwell.min_seconds=0" in text
    assert "dry_run" in text
    assert "mcpServers" in text  # 可直接粘贴的客户端配置
    # skill 文档是任务链路的使用说明：10 个任务工具必须出现（实例工具由 kunkun-cdp skill 覆盖）
    for tool_name in PLAN_TOOL_ORDER:
        assert tool_name in text, tool_name
    for err_code in ("invalid_spec", "unauthorized", "proxy_unreachable", "transport_error"):
        assert err_code in text

    prompt_lines = _system_prompt_lines(text)
    assert len(prompt_lines) == 30
    assert prompt_lines[0].startswith("1.")
    assert prompt_lines[-1].startswith("30.")
    for index, line in enumerate(prompt_lines, start=1):
        assert line.startswith(f"{index}."), (index, line)
