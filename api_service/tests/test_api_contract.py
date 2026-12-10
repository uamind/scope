"""T12 OpenAPI 契约快照测试（计划书 5.4 / 9.2 节第 9 项）。

/api/v1/openapi.json 是对外契约的唯一机器可读来源（LLM function calling / Coze /
Dify / 自研 Agent 都直接消费它）。本文件把关键部分冻结成快照，任何破坏性变更
（删字段、改端点、加错误码、恢复占位路由）都必须同步修改本文件并写进发版报告。

快照范围：
1) 核心端点集合与方法（计划书 5.2 节端点清单 + T14 admin + T10 tools.json）；
2) 14 个稳定错误码与 HTTP 状态映射（5.1 节错误码表）；
3) TaskSpec 及其 10 个分组字段（4.1 节，对外唯一任务契约）；
4) 结果最小集 14 字段（4.5 节）与任务创建/详情/取消/结果/预览的响应字段；
5) 每个操作都有中文 summary + description（5.4 节，给 AI 读）；
6) T10/T14 收口断言：tools.json 与 admin/tokens 在契约中，且不再有任何
   占位/内部（skeleton）路径。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import audit as audit_module
from api_service import storage
from api_service.config import API_VERSION, APISettings
from api_service.main import create_app
from api_service.routers import resources as resources_module
from libs.kunkun_engine.errors import ERR_CODE_HTTP_STATUS, ErrCode
from libs.kunkun_engine.spec import TaskSpec

# --------------------------------------------------------------------------- #
# 契约快照常量
# --------------------------------------------------------------------------- #

#: 核心端点快照：路径 -> 允许的方法集合（计划书 5.2 节）
CORE_ENDPOINTS: dict[str, set[str]] = {
    "/healthz": {"get"},
    "/api/v1/version": {"get"},
    "/api/v1/capabilities": {"get"},
    "/api/v1/tasks": {"get", "post"},
    "/api/v1/tasks/preview": {"post"},
    "/api/v1/tasks/{task_id}": {"get"},
    "/api/v1/tasks/{task_id}/events": {"get"},
    "/api/v1/tasks/{task_id}/results": {"get"},
    "/api/v1/tasks/{task_id}/cancel": {"post"},
    "/api/v1/tasks/{task_id}/retry": {"post"},
    "/api/v1/artifacts/{artifact_id}": {"get"},
    "/api/v1/devices/stats": {"get"},
    "/api/v1/devices/preview": {"post"},
    "/api/v1/proxies/test": {"post"},
    "/api/v1/config": {"get"},
    "/api/v1/tools.json": {"get"},
    "/api/v1/admin/tokens": {"get", "post"},
    "/api/v1/admin/tokens/{token_id}": {"delete"},
    # 设备实例 / CDP（2026-11-26 实例需求 §5.1；WS 端点不进 OpenAPI）
    "/api/v1/instances": {"get", "post"},
    "/api/v1/instances/{instance_id}": {"get", "delete"},
    "/api/v1/instances/{instance_id}/keepalive": {"post"},
    "/api/v1/instances/{instance_id}/lease": {"post", "delete"},
    "/api/v1/instances/{instance_id}/cdp": {"get"},
    "/api/v1/instances/{instance_id}/cdp/json/version": {"get"},
    "/api/v1/instances/{instance_id}/cdp/json/list": {"get"},
    "/api/v1/instances/{instance_id}/cdp/t/{ticket}/json/version": {"get"},
    "/api/v1/instances/{instance_id}/cdp/t/{ticket}/json/list": {"get"},
    "/api/v1/instances/{instance_id}/screenshot": {"post"},
    "/api/v1/instances/{instance_id}/actions": {"get", "post"},
    "/api/v1/instances/{instance_id}/events": {"get"},
    # 浏览器供给（2026-11-26 供给计划 §7.1；T9 新增 6 条）
    # 说明：这次 OpenAPI 端点集合变化是**有意的契约新增**（AC-9「应用内一键初始化」），
    # 快照同步更新；错误码表（14 + 7 = 21）与 TaskSpec/结果最小集/信封形状均未变，
    # 因此 tests/test_engine_spec.py 的 SPEC_DIGEST_GOLDEN 不需要改（那是 TaskSpec 摘要）。
    "/api/v1/browsers": {"get"},
    "/api/v1/browsers/install": {"post"},
    "/api/v1/browsers/install/{job_id}": {"get"},
    "/api/v1/browsers/install/{job_id}/events": {"get"},
    "/api/v1/browsers/verify": {"post"},
    "/api/v1/browsers/{engine}/{version}": {"delete"},
}

#: 14 个稳定错误码与 HTTP 状态（计划书 5.1 节错误码表，顺序即定义顺序）
EXPECTED_ERR_CODES: list[tuple[str, int]] = [
    ("unauthorized", 401),
    ("forbidden_scope", 403),
    ("rate_limited", 429),
    ("queue_full", 429),
    ("invalid_spec", 422),
    ("invalid_target_url", 422),
    ("device_pool_empty", 409),
    ("proxy_unreachable", 409),
    ("browser_launch_failed", 502),
    ("vision_budget_exceeded", 409),
    ("task_timeout", 504),
    ("cancelled", 409),
    ("not_found", 404),
    ("internal_error", 500),
    # 设备实例 / CDP 扩展（2026-11-26 实例需求 §5.8；追加在既有 14 项之后）
    ("instance_limit_reached", 429),
    ("instance_conflict", 409),
    ("instance_not_ready", 409),
    ("instance_gone", 410),
    ("instance_lease_held", 409),
    ("cdp_policy_denied", 200),
    ("cdp_unauthorized", 401),
]

#: TaskSpec 顶层字段（计划书 4.1 节，对外唯一任务契约）
TASK_SPEC_FIELDS: set[str] = {
    "target",
    "scan_mode",
    "visits",
    "dwell",
    "interval",
    "device",
    "proxy",
    "browser",
    "automation",
    "output",
    "limits",
    "dry_run",
}

#: TaskSpec 各分组字段快照（4.1 节表格逐行）
TASK_SPEC_GROUP_FIELDS: dict[str, set[str]] = {
    "TargetSpec": {"url", "urls"},
    "VisitSpec": {"task_count", "scan_count", "scan_once_ratio"},
    "ScanCountSpec": {"min", "max"},
    "DwellSpec": {"min_seconds", "max_seconds"},
    "IntervalSpec": {"min_seconds", "max_seconds"},
    "DeviceSpec": {
        "android_ratio",
        "engine",
        "random_device",
        "no_edit_wechat_version",
        "android_wechat_version",
        "iphone_wechat_version",
    },
    "ProxySpec": {
        "normal",
        "traffic",
        "traffic_ratio",
        "no_proxy",
        "test_connectivity",
    },
    "BrowserSpec": {"headless", "tag", "record_automation", "driver"},
    "AutomationSpec": {"captcha", "simulate_click", "auto_reply"},
    "CaptchaSpec": {"enabled", "rate", "timeout_seconds", "max_rounds"},
    "SimulateClickSpec": {"enabled", "rate"},
    "AutoReplySpec": {"enabled"},
    "OutputSpec": {"report", "screenshots", "callback_url", "include_user_agent"},
    "LimitsSpec": {"timeout_seconds", "max_vision_calls", "allow_test_mode"},
}

#: 结果最小集 14 字段（计划书 4.5 节）
RESULT_ITEM_FIELDS: set[str] = {
    "visit_index",
    "status",
    "target_url",
    "landing_url",
    "visited_at",
    "dwell_seconds",
    "scan_count",
    "clicked",
    "captcha_solved",
    "outbound_ip",
    "user_agent",
    "device",
    "proxy",
    "artifacts",
}

#: 任务创建响应字段（5.3 节样例 + Idempotency 重放字段）
TASK_CREATED_FIELDS: set[str] = {
    "task_id",
    "status",
    "phase",
    "tag",
    "dry_run",
    "created_at",
    "updated_at",
    "planned_visits",
    "poll_url",
    "stream_url",
    "results_url",
    "cancel_url",
    "expires_at",
    "finished_at",
    "error",
    "replayed",
    "retried_from",
}

#: 任务详情响应字段（5.3 节样例 + 进度/摘要/链接）
TASK_DETAIL_FIELDS: set[str] = {
    "task_id",
    "status",
    "phase",
    "tag",
    "dry_run",
    "spec_digest",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "expires_at",
    "progress",
    "summary",
    "error",
    "poll_url",
    "stream_url",
    "results_url",
    "cancel_url",
}

#: 取消响应字段（幂等）
TASK_ACTION_FIELDS: set[str] = {
    "task_id",
    "status",
    "phase",
    "cancel_requested",
    "updated_at",
    "finished_at",
    "error",
    "already_terminal",
}

#: 结果分页响应字段
TASK_RESULTS_FIELDS: set[str] = {
    "task_id",
    "task_status",
    "results",
    "count",
    "total",
    "limit",
    "next_cursor",
}

#: 预览响应字段（5.3 节样例）
TASK_PREVIEW_FIELDS: set[str] = {
    "device_plan",
    "proxy_plan",
    "targets",
    "estimated_visits",
    "estimated_duration_seconds",
    "planned_visits",
    "spec_digest",
    "elapsed_ms",
    "warnings",
    "dry_run",
    "note",
}

#: 统一信封字段（5.1 节）
ENVELOPE_FIELDS: set[str] = {"code", "message", "err_code", "data", "request_id"}


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


@pytest.fixture
def settings(tmp_path: Path) -> APISettings:
    """每个用例独立的临时数据目录，避免污染工作区 api_data/。"""
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


@pytest.fixture
def client(settings: APISettings) -> Iterator[TestClient]:
    """进入 lifespan 的测试客户端（lifespan 会建表、引导 token 并拉起调度器）。"""
    application = create_app(settings)
    try:
        with TestClient(application, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        storage.close_connections()


@pytest.fixture
def schema(client: TestClient) -> dict[str, Any]:
    """拉取 /api/v1/openapi.json 的解析结果。"""
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200, response.text
    return response.json()


def _component(schema: dict[str, Any], name: str) -> dict[str, Any]:
    """取 components.schemas 里的一个模型定义。"""
    schemas = schema["components"]["schemas"]
    assert name in schemas, f"OpenAPI 缺少 schema：{name}"
    return schemas[name]


def _properties(schema: dict[str, Any], name: str) -> set[str]:
    """返回某个 schema 的属性名集合。"""
    return set(_component(schema, name).get("properties", {}))


# --------------------------------------------------------------------------- #
# 1. 端点与方法
# --------------------------------------------------------------------------- #


def test_openapi_is_31_and_core_endpoints_are_frozen(schema: dict[str, Any]) -> None:
    """OpenAPI 3.1 + 核心端点集合与方法必须与快照完全一致。"""
    assert schema["openapi"].startswith("3.1"), schema["openapi"]
    paths = schema["paths"]

    for path, methods in CORE_ENDPOINTS.items():
        assert path in paths, f"OpenAPI 缺少核心端点：{path}"
        actual = {method for method in paths[path] if method.islower()}
        missing = methods - actual
        assert not missing, f"{path} 缺少方法 {sorted(missing)}，实际 {sorted(actual)}"

    # 反向断言：不允许出现快照之外的端点（破坏性/意外新增都要改快照 + 写报告）
    assert set(paths) == set(CORE_ENDPOINTS), (
        "端点集合发生漂移：多出 "
        f"{sorted(set(paths) - set(CORE_ENDPOINTS))}；缺少 "
        f"{sorted(set(CORE_ENDPOINTS) - set(paths))}"
    )


def test_no_placeholder_or_internal_paths(schema: dict[str, Any]) -> None:
    """T14 收口：契约里不得再出现任何占位/内部路径。"""
    paths = schema["paths"]

    assert not [path for path in paths if "skeleton" in path.lower()]
    assert not [path for path in paths if path.startswith("/api/v1/_")]
    assert not [path for path in paths if path.startswith("/api/v1/tasks/_")]


def test_admin_tokens_and_tools_json_are_in_contract(schema: dict[str, Any]) -> None:
    """T14/T10 收口：admin/tokens 与 tools.json 必须在契约中。"""
    paths = schema["paths"]

    assert {"get", "post"} <= set(paths["/api/v1/admin/tokens"])
    assert "delete" in paths["/api/v1/admin/tokens/{token_id}"]
    assert "get" in paths["/api/v1/tools.json"]

    # tools.json 免鉴权（与 plan 5.2 节一致：scope = 无）
    operation = paths["/api/v1/tools.json"]["get"]
    assert operation.get("security") in (None, [])


def test_all_operations_have_chinese_summary_and_description(
    schema: dict[str, Any],
) -> None:
    """每个操作都必须有中文 summary 与 description（5.4 节，给 AI 读的契约）。"""
    problems: list[str] = []
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if method not in {"get", "post", "put", "delete", "patch"}:
                continue
            summary = operation.get("summary") or ""
            description = operation.get("description") or ""
            if not any("\u4e00" <= char <= "\u9fff" for char in summary):
                problems.append(f"{method.upper()} {path} 缺少中文 summary")
            if not any("\u4e00" <= char <= "\u9fff" for char in description):
                problems.append(f"{method.upper()} {path} 缺少中文 description")
    assert not problems, "；".join(problems)


# --------------------------------------------------------------------------- #
# 2. 错误码表
# --------------------------------------------------------------------------- #


def test_error_code_table_is_frozen(schema: dict[str, Any]) -> None:
    """14 个任务错误码 + 7 个实例/CDP 错误码必须与契约完全一致（顺序冻结）。"""
    assert len(ErrCode) == len(EXPECTED_ERR_CODES) == 21
    assert [code.value for code in ErrCode] == [code for code, _ in EXPECTED_ERR_CODES]

    for code, status in EXPECTED_ERR_CODES:
        error_code = ErrCode(code)
        assert error_code.http_status == status, f"{code} 应为 {status}"
        assert ERR_CODE_HTTP_STATUS[error_code] == status

    # 契约里也冻结了同一份枚举（AI 客户端可直接从 OpenAPI 读错误码）
    enum_values = _component(schema, "ErrCode")["enum"]
    assert enum_values == [code for code, _ in EXPECTED_ERR_CODES]


# --------------------------------------------------------------------------- #
# 3. TaskSpec 契约
# --------------------------------------------------------------------------- #


def test_task_spec_contract_fields_are_frozen(schema: dict[str, Any]) -> None:
    """TaskSpec 顶层字段 + 必填 + 10 个分组字段（4.1 节）。"""
    component = _component(schema, "TaskSpec")

    assert set(component["properties"]) == TASK_SPEC_FIELDS
    assert component.get("required") == ["target"], "只有 target 必填（其余走显式默认值）"

    # 与引擎的真实契约对象对齐，防止 OpenAPI 快照与代码漂移
    assert set(TaskSpec.model_fields) == TASK_SPEC_FIELDS
    assert TaskSpec.model_fields["target"].is_required()


def test_task_spec_group_fields_are_frozen(schema: dict[str, Any]) -> None:
    """TaskSpec 每个分组模型的字段集合（4.1 节表格）。"""
    for name, expected in TASK_SPEC_GROUP_FIELDS.items():
        assert _properties(schema, name) == expected, f"{name} 字段漂移"


def test_limits_and_dwell_guardrails_are_frozen(schema: dict[str, Any]) -> None:
    """安全阀字段仍在（limits.allow_test_mode / max_vision_calls / timeout_seconds）。"""
    limits = _component(schema, "LimitsSpec")["properties"]

    assert {"timeout_seconds", "max_vision_calls", "allow_test_mode"} <= set(limits)
    assert limits["allow_test_mode"]["default"] is False, "dwell=0 测试模式必须显式开启"
    assert limits["timeout_seconds"]["default"] == 900
    assert limits["max_vision_calls"]["default"] == 20


# --------------------------------------------------------------------------- #
# 4. 响应形状
# --------------------------------------------------------------------------- #


def test_result_min_set_is_frozen(schema: dict[str, Any]) -> None:
    """结果最小集 14 字段（4.5 节），新增必须改快照并写进发版报告。"""
    assert _properties(schema, "TaskResultItem") == RESULT_ITEM_FIELDS
    assert _properties(schema, "TaskResultDevice") == {
        "platform",
        "width",
        "height",
        "pixel_ratio",
        "renderer",
    }
    assert _properties(schema, "TaskResultProxy") == {"kind", "endpoint"}


def test_task_response_shapes_are_frozen(schema: dict[str, Any]) -> None:
    """创建/详情/取消/结果/预览的响应字段快照。"""
    assert _properties(schema, "TaskCreatedData") == TASK_CREATED_FIELDS
    assert _properties(schema, "TaskDetailData") == TASK_DETAIL_FIELDS
    assert _properties(schema, "TaskActionData") == TASK_ACTION_FIELDS
    assert _properties(schema, "TaskResultsData") == TASK_RESULTS_FIELDS
    assert _properties(schema, "TaskPreviewData") == TASK_PREVIEW_FIELDS


def test_task_progress_shape_is_frozen(schema: dict[str, Any]) -> None:
    """进度对象字段（5.3 节 progress）。"""
    assert _properties(schema, "TaskProgressData") == {
        "planned_visits",
        "completed_visits",
        "succeeded",
        "failed",
        "current_visit",
    }


def test_envelope_shape_is_frozen(schema: dict[str, Any]) -> None:
    """统一信封 5 字段（5.1 节），所有 Envelope_* 包装都继承同一形状。"""
    envelope_schemas = [
        name
        for name in schema["components"]["schemas"]
        if name.startswith("Envelope_")
    ]
    assert envelope_schemas, "OpenAPI 里应存在 Envelope_* 响应模型"

    for name in envelope_schemas:
        component = _component(schema, name)
        assert set(component["properties"]) == ENVELOPE_FIELDS, name

    # 健康检查：200 与 503 都必须声明（503 是探针摘流的关键契约）
    healthz_responses = schema["paths"]["/healthz"]["get"]["responses"]
    assert {"200", "503"} <= set(healthz_responses), healthz_responses

    # 版本/能力/创建任务等端点的成功响应必须是 JSON
    for endpoint, method in (
        ("/api/v1/version", "get"),
        ("/api/v1/capabilities", "get"),
        ("/api/v1/tasks", "post"),
    ):
        responses = schema["paths"][endpoint][method]["responses"]
        success_responses = [
            (status, response)
            for status, response in responses.items()
            if status.startswith("2")
        ]
        assert success_responses, f"{endpoint} 缺少 2xx 响应声明"
        media_types = [
            media_type
            for _status, response in success_responses
            for media_type in response.get("content", {})
        ]
        assert any(
            media_type.startswith("application/json") for media_type in media_types
        ), f"{endpoint} 的 2xx 响应媒体类型不是 JSON：{media_types}"


# --------------------------------------------------------------------------- #
# 5. T14/T12 收口复核
# --------------------------------------------------------------------------- #


def test_api_version_is_frozen(schema: dict[str, Any]) -> None:
    """OpenAPI 顶层 version 与路径版本一致。"""
    assert schema["info"]["version"] == API_VERSION


def test_resources_router_uses_shared_redact() -> None:
    """T14 收口复核：resources 路由不再有本地 redact 实现（实现唯一）。"""
    assert resources_module.redact is audit_module.redact
