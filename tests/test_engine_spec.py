"""T1 契约测试：TaskSpec 校验、spec_digest、错误码与 hooks 协议。

覆盖验收标准：
1. TaskSpec 及全部子模型按计划书 4.1 节字段/默认值/范围实现，
   非法输入抛 ValidationError 且携带字段路径；
2. ErrCode 覆盖 5.1 节全部 14 个错误码，TaskError 可序列化为信封片段；
3. spec_digest 对同一 spec 稳定、对任意字段变化敏感（含黄金摘要冻结）；
4. import libs.kunkun_engine 不加载 PySide6 / libs.KunScan（子进程 + 源码断言）；
5. 执行计划 / 结果 / 摘要 / 事件模型与 hooks 协议的契约回归。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

import libs.kunkun_engine as engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: 最小合法 spec：只给 target.url，其余全部走默认值
DEFAULT_PAYLOAD: dict = {"target": {"url": "https://example.com/landing"}}

#: 契约冻结黄金摘要：任何字段/默认值/范围变更都必须同步更新此值
SPEC_DIGEST_GOLDEN = "6cb4f72b5eb73c823c116440ac9e1906974f5d9ae2625a8c2e43bf3c3e098126"


# ---------------------------------------------------------------------------
# 测试辅助
# ---------------------------------------------------------------------------


def _deep_merge(base: dict, override: dict) -> dict:
    """递归合并两个 dict，override 覆盖 base，返回新对象。"""
    merged = json.loads(json.dumps(base))
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _make_spec(override: dict | None = None) -> engine.TaskSpec:
    """构造一个合法 TaskSpec（默认最小 spec + 覆盖项）。"""
    payload = _deep_merge(DEFAULT_PAYLOAD, override or {})
    return engine.TaskSpec.model_validate(payload)


def _set_path(payload: dict, path: str, value: object) -> dict:
    """按点分路径修改浅拷贝后的 payload，用于 digest 敏感性测试。"""
    data = json.loads(json.dumps(payload))
    cursor = data
    parts = path.split(".")
    for part in parts[:-1]:
        cursor = cursor[part]
    cursor[parts[-1]] = value
    return data


def _leaf_paths(payload: dict, prefix: str = "") -> list[str]:
    """列出 payload 中所有叶子字段的点分路径。"""
    paths: list[str] = []
    for key, value in payload.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            paths.extend(_leaf_paths(value, path + "."))
        else:
            paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# 1. 非法输入样例（>= 12 条，逐条断言字段路径）
# ---------------------------------------------------------------------------

INVALID_SPEC_CASES = [
    pytest.param(
        {"target": {"url": "ftp://example.com/a"}},
        ("target", "url"),
        id="target-url-scheme-ftp",
    ),
    pytest.param(
        {"target": {"url": "https:///missing-host"}},
        ("target", "url"),
        id="target-url-empty-host",
    ),
    pytest.param(
        {"target": {"url": None}},
        ("target",),
        id="target-url-and-urls-both-missing",
    ),
    pytest.param(
        {
            "target": {
                "urls": ["https://a.example/1", "http://b.example/2"],
            }
        },
        ("target",),
        id="target-url-and-urls-both-provided",
    ),
    pytest.param(
        {
            "target": {
                "url": None,
                "urls": [f"https://example.com/{index}" for index in range(11)],
            }
        },
        ("target", "urls"),
        id="target-urls-over-ten",
    ),
    pytest.param(
        {"target": {"url": None, "urls": ["file:///etc/passwd"]}},
        ("target", "urls"),
        id="target-urls-file-scheme",
    ),
    pytest.param({"scan_mode": "douyin"}, ("scan_mode",), id="scan-mode-unknown"),
    pytest.param(
        {"visits": {"task_count": 0}}, ("visits", "task_count"), id="task-count-zero"
    ),
    pytest.param(
        {"visits": {"task_count": 21}},
        ("visits", "task_count"),
        id="task-count-over-limit",
    ),
    pytest.param(
        {"visits": {"scan_count": {"min": 5, "max": 3}}},
        ("visits", "scan_count", "max"),
        id="scan-count-min-over-max",
    ),
    pytest.param(
        {"visits": {"scan_once_ratio": 1.2}},
        ("visits", "scan_once_ratio"),
        id="scan-once-ratio-over-one",
    ),
    pytest.param(
        {"dwell": {"min_seconds": 30, "max_seconds": 10}},
        ("dwell", "max_seconds"),
        id="dwell-min-over-max",
    ),
    pytest.param(
        {"dwell": {"min_seconds": 0}},
        ("limits",),
        id="dwell-zero-without-test-mode",
    ),
    pytest.param(
        {"interval": {"min_seconds": 30, "max_seconds": 10}},
        ("interval", "max_seconds"),
        id="interval-min-over-max",
    ),
    pytest.param(
        {"device": {"android_ratio": -0.1}},
        ("device", "android_ratio"),
        id="android-ratio-negative",
    ),
    pytest.param(
        {"device": {"engine": "webkit"}},
        ("device", "engine"),
        id="device-engine-unknown",
    ),
    pytest.param(
        {"proxy": {"traffic_ratio": 2}},
        ("proxy", "traffic_ratio"),
        id="proxy-traffic-ratio-over-one",
    ),
    pytest.param(
        {"proxy": {"normal": "1.2.3.4:70000"}},
        ("proxy", "normal"),
        id="proxy-port-out-of-range",
    ),
    pytest.param(
        {"proxy": {"normal": "http://"}},
        ("proxy", "normal"),
        id="proxy-endpoint-missing-port",
    ),
    pytest.param({"browser": {"tag": ""}}, ("browser", "tag"), id="tag-empty"),
    pytest.param(
        {"browser": {"tag": "x" * 33}},
        ("browser", "tag"),
        id="tag-too-long",
    ),
    pytest.param(
        {"automation": {"captcha": {"max_rounds": 6}}},
        ("automation", "captcha", "max_rounds"),
        id="captcha-max-rounds-over-five",
    ),
    pytest.param(
        {"automation": {"captcha": {"rate": -0.1}}},
        ("automation", "captcha", "rate"),
        id="captcha-rate-negative",
    ),
    pytest.param(
        {"automation": {"captcha": {"timeout_seconds": 0}}},
        ("automation", "captcha", "timeout_seconds"),
        id="captcha-timeout-zero",
    ),
    pytest.param(
        {"output": {"callback_url": "javascript:alert(1)"}},
        ("output", "callback_url"),
        id="callback-url-bad-scheme",
    ),
    pytest.param(
        {"limits": {"timeout_seconds": 30}},
        ("limits", "timeout_seconds"),
        id="timeout-below-minimum",
    ),
    pytest.param(
        {"limits": {"max_vision_calls": 201}},
        ("limits", "max_vision_calls"),
        id="vision-calls-over-limit",
    ),
    pytest.param({"unknown_field": 1}, ("unknown_field",), id="unknown-field"),
    pytest.param(
        {"visits": {"task_count": "many"}},
        ("visits", "task_count"),
        id="task-count-not-int",
    ),
    pytest.param(
        {"limits": {"allow_test_mode": "notabool"}},
        ("limits", "allow_test_mode"),
        id="allow-test-mode-not-bool",
    ),
]


@pytest.mark.parametrize("override, expected_loc", INVALID_SPEC_CASES)
def test_invalid_spec_is_rejected_with_field_path(
    override: dict, expected_loc: tuple
) -> None:
    """每条非法样例都必须抛 ValidationError，且定位到对应字段路径。"""
    payload = _deep_merge(DEFAULT_PAYLOAD, override)
    with pytest.raises(ValidationError) as excinfo:
        engine.TaskSpec.model_validate(payload)
    actual_locs = [tuple(item["loc"]) for item in excinfo.value.errors()]
    assert actual_locs, "非法 spec 必须至少产生一条校验错误"
    assert expected_loc in actual_locs, (
        f"期望字段路径 {expected_loc}，实际 {actual_locs}"
    )
    for item in excinfo.value.errors():
        assert item["msg"], "每条校验错误都必须带可读信息"


def test_invalid_spec_sample_count_at_least_twelve() -> None:
    """计划书要求覆盖 12 条非法样例，这里显式锁住下限。"""
    assert len(INVALID_SPEC_CASES) >= 12


# ---------------------------------------------------------------------------
# 2. 合法 spec：默认值、范围边界与 round-trip
# ---------------------------------------------------------------------------


def test_default_spec_fields_match_plan_table() -> None:
    """最小 spec 的默认值必须与计划书 4.1 节表格逐项一致。"""
    spec = _make_spec()
    assert spec.target.url == "https://example.com/landing"
    assert spec.target.urls is None
    assert spec.resolved_urls == ["https://example.com/landing"]
    assert spec.scan_mode is engine.ScanMode.WECHAT
    assert spec.visits.task_count == 1
    assert spec.visits.scan_count.min == 1
    assert spec.visits.scan_count.max == 3
    assert spec.visits.scan_once_ratio == 0.5
    assert spec.dwell.min_seconds == 8
    assert spec.dwell.max_seconds == 20
    assert spec.interval.min_seconds == 5
    assert spec.interval.max_seconds == 15
    assert spec.device.android_ratio == 0.5
    assert spec.device.engine is engine.BrowserEngine.AUTO
    assert spec.device.random_device is True
    assert spec.device.no_edit_wechat_version is True
    assert spec.device.android_wechat_version is None
    assert spec.device.iphone_wechat_version is None
    assert spec.proxy.normal is None
    assert spec.proxy.traffic is None
    assert spec.proxy.traffic_ratio == 0.0
    assert spec.proxy.no_proxy is False
    assert spec.proxy.test_connectivity is True
    assert spec.browser.headless is True
    assert spec.browser.tag == "api"
    assert spec.browser.record_automation is False
    assert spec.automation.captcha.enabled is True
    assert spec.automation.captcha.rate == 1.0
    assert spec.automation.captcha.timeout_seconds == 20
    assert spec.automation.captcha.max_rounds == 5
    assert spec.automation.simulate_click.enabled is True
    assert spec.automation.simulate_click.rate == 1.0
    assert spec.automation.auto_reply.enabled is False
    assert spec.output.report is True
    assert spec.output.screenshots is True
    assert spec.output.callback_url is None
    assert spec.output.include_user_agent is True
    assert spec.limits.timeout_seconds == 900
    assert spec.limits.max_vision_calls == 20
    assert spec.limits.allow_test_mode is False
    assert spec.dry_run is False


def test_valid_spec_round_trip() -> None:
    """合法 spec 经 model_dump / JSON 往返后完全等价。"""
    spec = _make_spec(
        {
            "scan_mode": "qq",
            "visits": {
                "task_count": 3,
                "scan_count": {"min": 2, "max": 4},
                "scan_once_ratio": 0.25,
            },
            "dwell": {"min_seconds": 10, "max_seconds": 30},
            "interval": {"min_seconds": 6, "max_seconds": 20},
            "device": {
                "android_ratio": 0.4,
                "engine": "firefox",
                "random_device": False,
                "no_edit_wechat_version": False,
                "android_wechat_version": "8.0.73",
                "iphone_wechat_version": "8.0.72",
            },
            "proxy": {
                "normal": "1.2.3.4:1080",
                "traffic": "socks5://5.6.7.8:1080",
                "traffic_ratio": 0.3,
                "test_connectivity": False,
            },
            "browser": {"headless": False, "tag": "ai-run-001", "record_automation": True},
            "automation": {
                "captcha": {"enabled": False, "rate": 0.5, "timeout_seconds": 30, "max_rounds": 3},
                "simulate_click": {"enabled": False, "rate": 0.5},
                "auto_reply": {"enabled": False},
            },
            "output": {
                "report": False,
                "screenshots": False,
                "callback_url": "https://inner.example/hook",
                "include_user_agent": False,
            },
            "limits": {"timeout_seconds": 1800, "max_vision_calls": 10},
            "dry_run": True,
        }
    )
    dumped = spec.model_dump(mode="json")
    assert dumped["scan_mode"] == "qq"
    assert dumped["device"]["engine"] == "firefox"
    restored = engine.TaskSpec.model_validate(dumped)
    assert restored == spec
    assert engine.TaskSpec.model_validate_json(spec.model_dump_json()) == spec


def test_urls_only_spec_is_valid() -> None:
    """url 与 urls 二选一：只给 urls 也是合法 spec。"""
    urls = [f"https://example.com/{index}" for index in range(10)]
    spec = _make_spec({"target": {"url": None, "urls": urls}})
    assert spec.target.url is None
    assert spec.target.urls == urls
    assert spec.resolved_urls == urls


def test_test_mode_requires_explicit_allow_test_mode() -> None:
    """dwell.min_seconds=0 必须配合 allow_test_mode=true 才合法。"""
    spec = _make_spec(
        {
            "dwell": {"min_seconds": 0, "max_seconds": 1},
            "limits": {"allow_test_mode": True},
        }
    )
    assert spec.dwell.min_seconds == 0
    assert spec.limits.allow_test_mode is True
    with pytest.raises(ValidationError) as excinfo:
        _make_spec({"dwell": {"min_seconds": 0, "max_seconds": 1}})
    assert ("limits",) in [tuple(item["loc"]) for item in excinfo.value.errors()]


@pytest.mark.parametrize(
    "override, assertions",
    [
        ({"visits": {"task_count": 20}}, {"task_count": 20}),
        ({"visits": {"scan_count": {"min": 1, "max": 20}}}, {"scan_max": 20}),
        ({"dwell": {"min_seconds": 0, "max_seconds": 600}, "limits": {"allow_test_mode": True}}, {"dwell": 600}),
        ({"interval": {"min_seconds": 0, "max_seconds": 600}}, {"interval": 600}),
        ({"proxy": {"traffic_ratio": 1.0, "normal": "1.2.3.4:1"}}, {"ratio": 1.0}),
        ({"limits": {"timeout_seconds": 60}}, {"timeout": 60}),
        ({"limits": {"timeout_seconds": 3600, "max_vision_calls": 200}}, {"timeout": 3600}),
        ({"limits": {"max_vision_calls": 0}}, {"vision": 0}),
        ({"automation": {"captcha": {"max_rounds": 0, "rate": 0.0}}}, {"rounds": 0}),
        ({"browser": {"tag": "中文窗口标识"}}, {"tag": "中文窗口标识"}),
        ({"device": {"android_wechat_version": "  "}}, {"version": None}),
        ({"proxy": {"normal": "  "}}, {"proxy": None}),
        ({"output": {"callback_url": "  "}}, {"callback": None}),
    ],
)
def test_boundary_values_are_accepted(override: dict, assertions: dict) -> None:
    """区间上下限与空串归一化都必须被接受。"""
    spec = _make_spec(override)
    if "task_count" in assertions:
        assert spec.visits.task_count == assertions["task_count"]
    if "scan_max" in assertions:
        assert spec.visits.scan_count.max == assertions["scan_max"]
    if "dwell" in assertions:
        assert spec.dwell.max_seconds == assertions["dwell"]
    if "interval" in assertions:
        assert spec.interval.max_seconds == assertions["interval"]
    if "ratio" in assertions:
        assert spec.proxy.traffic_ratio == assertions["ratio"]
    if "timeout" in assertions:
        assert spec.limits.timeout_seconds == assertions["timeout"]
    if "vision" in assertions:
        assert spec.limits.max_vision_calls == assertions["vision"]
    if "rounds" in assertions:
        assert spec.automation.captcha.max_rounds == assertions["rounds"]
    if "tag" in assertions:
        assert spec.browser.tag == assertions["tag"]
    if "version" in assertions:
        assert spec.device.android_wechat_version is assertions["version"]
    if "proxy" in assertions:
        assert spec.proxy.normal is assertions["proxy"]
    if "callback" in assertions:
        assert spec.output.callback_url is assertions["callback"]


def test_task_spec_json_schema_is_serializable() -> None:
    """TaskSpec schema 必须可 JSON 序列化，供 OpenAPI / MCP 工具生成使用。"""
    schema = engine.TaskSpec.model_json_schema()
    text = json.dumps(schema, ensure_ascii=False)
    assert "target" in schema["properties"]
    assert "target" in schema["required"]
    assert schema["properties"]["dry_run"]["default"] is False
    assert schema["properties"]["scan_mode"]["default"] == "wechat"
    assert json.loads(text)["title"] == "TaskSpec"
    assert "properties" in json.loads(text)


def test_unknown_field_is_forbidden() -> None:
    """extra=forbid：未知字段必须判为非法，不能被静默忽略。"""
    with pytest.raises(ValidationError) as excinfo:
        _make_spec({"unexpected": True})
    assert ("unexpected",) in [tuple(item["loc"]) for item in excinfo.value.errors()]


# ---------------------------------------------------------------------------
# 3. spec_digest：稳定性、规范 JSON、字段敏感性
# ---------------------------------------------------------------------------


def test_spec_digest_is_stable_and_hex() -> None:
    """同一 spec 两次摘要一致，且为 64 位小写十六进制。"""
    spec = _make_spec()
    first = engine.spec_digest(spec)
    second = engine.spec_digest(spec)
    assert first == second
    assert len(first) == 64
    assert all(char in "0123456789abcdef" for char in first)
    assert spec.digest() == first
    assert spec.canonical_json() == engine.canonical_spec_json(spec)


def test_spec_digest_golden_is_frozen() -> None:
    """契约冻结：默认 spec 的摘要与黄金值一致（字段/默认值变更必须显式更新）。"""
    assert engine.spec_digest(_make_spec()) == SPEC_DIGEST_GOLDEN


def test_canonical_json_is_sorted_compact_and_utf8() -> None:
    """规范 JSON 必须 sort_keys + 紧凑分隔符 + 中文不转义。"""
    spec = _make_spec({"browser": {"tag": "中文标签"}})
    canonical = engine.canonical_spec_json(spec)
    assert ": " not in canonical
    assert ", " not in canonical
    assert "中文标签" in canonical
    assert "\\u" not in canonical
    parsed = json.loads(canonical)
    keys = list(parsed.keys())
    assert keys == sorted(keys)


def test_spec_digest_ignores_dict_key_order() -> None:
    """字典键顺序不同的等价 spec 必须得到同一摘要。"""
    payload_a = {
        "target": {"url": "https://example.com/landing"},
        "scan_mode": "wechat",
        "limits": {"timeout_seconds": 900},
    }
    payload_b = {
        "limits": {"timeout_seconds": 900},
        "scan_mode": "wechat",
        "target": {"url": "https://example.com/landing"},
    }
    digest_a = engine.spec_digest(engine.TaskSpec.model_validate(payload_a))
    digest_b = engine.spec_digest(engine.TaskSpec.model_validate(payload_b))
    assert digest_a == digest_b


def test_spec_digest_changes_when_urls_instead_of_url() -> None:
    """url 与 urls 是不同字段，切换后摘要必须变化。"""
    url_spec = _make_spec()
    urls_spec = _make_spec({"target": {"url": None, "urls": ["https://example.com/landing"]}})
    assert engine.spec_digest(url_spec) != engine.spec_digest(urls_spec)


#: 每个叶子字段的合法替代值，用于证明摘要对任意字段变化敏感
DIGEST_ALTERNATIVES: dict[str, object] = {
    "target.url": "https://example.com/other",
    "scan_mode": "browser",
    "visits.task_count": 2,
    "visits.scan_count.min": 2,
    "visits.scan_count.max": 4,
    "visits.scan_once_ratio": 0.6,
    "dwell.min_seconds": 10,
    "dwell.max_seconds": 30,
    "interval.min_seconds": 6,
    "interval.max_seconds": 20,
    "device.android_ratio": 0.6,
    "device.engine": "firefox",
    "device.random_device": False,
    "device.no_edit_wechat_version": False,
    "device.android_wechat_version": "8.0.73",
    "device.iphone_wechat_version": "8.0.73",
    "proxy.normal": "1.2.3.4:1080",
    "proxy.traffic": "5.6.7.8:1080",
    "proxy.traffic_ratio": 0.5,
    "proxy.no_proxy": True,
    "proxy.test_connectivity": False,
    "browser.headless": False,
    "browser.tag": "api-x",
    "browser.record_automation": True,
    "browser.driver": "nodriver",
    "automation.captcha.enabled": False,
    "automation.captcha.rate": 0.5,
    "automation.captcha.timeout_seconds": 30,
    "automation.captcha.max_rounds": 3,
    "automation.simulate_click.enabled": False,
    "automation.simulate_click.rate": 0.5,
    "automation.auto_reply.enabled": True,
    "output.report": False,
    "output.screenshots": False,
    "output.callback_url": "https://inner.example/hook",
    "output.include_user_agent": False,
    "limits.timeout_seconds": 1800,
    "limits.max_vision_calls": 10,
    "limits.allow_test_mode": True,
    "dry_run": True,
}


def test_digest_alternatives_cover_every_leaf_field() -> None:
    """除 target.urls 外的每个叶子字段都必须有摘要敏感性样例。"""
    base_payload = _make_spec().model_dump(mode="json")
    leaves = set(_leaf_paths(base_payload))
    assert leaves - {"target.urls"} == set(DIGEST_ALTERNATIVES)


@pytest.mark.parametrize("path", sorted(DIGEST_ALTERNATIVES))
def test_spec_digest_is_sensitive_to_each_field(path: str) -> None:
    """任意单个字段变化都会改变 spec_digest。"""
    base_payload = _make_spec().model_dump(mode="json")
    original_digest = engine.spec_digest(engine.TaskSpec.model_validate(base_payload))
    mutated_payload = _set_path(base_payload, path, DIGEST_ALTERNATIVES[path])
    mutated = engine.TaskSpec.model_validate(mutated_payload)
    assert engine.spec_digest(mutated) != original_digest, f"{path} 未影响摘要"


def test_spec_digest_sensitive_to_urls_list() -> None:
    """urls 列表元素变化同样改变摘要。"""
    base = _make_spec(
        {"target": {"url": None, "urls": ["https://example.com/a"]}}
    ).model_dump(mode="json")
    mutated_payload = _set_path(base, "target.urls", ["https://example.com/b"])
    mutated = engine.TaskSpec.model_validate(mutated_payload)
    assert engine.spec_digest(mutated) != engine.spec_digest(
        engine.TaskSpec.model_validate(base)
    )


def test_digest_helpers_reject_non_spec() -> None:
    """非 TaskSpec 输入必须判为编程错误（TypeError）。"""
    with pytest.raises(TypeError):
        engine.spec_digest({"target": {"url": "https://example.com"}})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        engine.canonical_spec_json("not-a-spec")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 4. 错误码与 TaskError
# ---------------------------------------------------------------------------

#: 计划书 5.1 节错误码 + 实例/CDP 扩展 -> HTTP 状态（共 21 项，冻结顺序）
EXPECTED_ERR_CODES: dict[str, int] = {
    "unauthorized": 401,
    "forbidden_scope": 403,
    "rate_limited": 429,
    "queue_full": 429,
    "invalid_spec": 422,
    "invalid_target_url": 422,
    "device_pool_empty": 409,
    "proxy_unreachable": 409,
    "browser_launch_failed": 502,
    "vision_budget_exceeded": 409,
    "task_timeout": 504,
    "cancelled": 409,
    "not_found": 404,
    "internal_error": 500,
    # 设备实例 / CDP 扩展（2026-11-26 实例需求 §5.8，追加在既有 14 项之后）
    "instance_limit_reached": 429,
    "instance_conflict": 409,
    "instance_not_ready": 409,
    "instance_gone": 410,
    "instance_lease_held": 409,
    "cdp_policy_denied": 200,
    "cdp_unauthorized": 401,
}


def test_err_code_covers_plan_table_exactly() -> None:
    """ErrCode 必须恰好覆盖 5.1 节 14 项 + 实例/CDP 扩展 7 项。"""
    assert len(EXPECTED_ERR_CODES) == 21
    assert {code.value for code in engine.ErrCode} == set(EXPECTED_ERR_CODES)


@pytest.mark.parametrize("name, http_status", sorted(EXPECTED_ERR_CODES.items()))
def test_err_code_http_status_mapping(name: str, http_status: int) -> None:
    """每个错误码都有稳定的 HTTP 状态与数字别名。"""
    code = engine.ErrCode(name)
    assert code.value == name
    assert code.http_status == http_status
    assert engine.http_status_for(code) == http_status
    assert engine.ERR_CODE_HTTP_STATUS[code] == http_status
    assert json.loads(json.dumps(code)) == name


def test_task_error_envelope_fragment() -> None:
    """TaskError 序列化为统一信封的错误片段（5.1 节）。"""
    error = engine.TaskError(
        code=engine.ErrCode.INVALID_SPEC,
        message="任务参数校验失败",
        hint="请按 data.fields[] 修正字段",
        retriable=False,
        fields=[
            engine.FieldError(
                field="visits.task_count",
                message="Input should be less than or equal to 20",
                hint="取值超出允许上限",
            )
        ],
    )
    envelope = error.to_envelope("req_9f1a")
    assert envelope["code"] == 422
    assert envelope["err_code"] == "invalid_spec"
    assert envelope["message"] == "任务参数校验失败"
    assert envelope["request_id"] == "req_9f1a"
    assert envelope["data"]["hint"] == "请按 data.fields[] 修正字段"
    assert envelope["data"]["retriable"] is False
    assert envelope["data"]["fields"] == [
        {
            "field": "visits.task_count",
            "message": "Input should be less than or equal to 20",
            "hint": "取值超出允许上限",
        }
    ]
    assert error.http_status == 422
    # 信封片段必须可 JSON 序列化（中文字段不转义）
    text = json.dumps(envelope, ensure_ascii=False)
    assert "任务参数校验失败" in text
    # 额外上下文（例如已脱敏代理）合并进 data
    extended = error.to_envelope("req_1", data={"proxy": "1.2.3.4:1080"})
    assert extended["data"]["proxy"] == "1.2.3.4:1080"
    assert extended["data"]["fields"]


def test_task_error_from_code_retriable_defaults() -> None:
    """from_code 按 RETRIABLE_ERR_CODES 判断默认可重试性。"""
    limited = engine.TaskError.from_code(engine.ErrCode.RATE_LIMITED, "太快了")
    assert limited.retriable is True
    unauthorized = engine.TaskError.from_code(engine.ErrCode.UNAUTHORIZED, "缺少 token")
    assert unauthorized.retriable is False
    forced = engine.TaskError.from_code(
        engine.ErrCode.UNAUTHORIZED, "缺少 token", retriable=True
    )
    assert forced.retriable is True
    assert engine.RETRIABLE_ERR_CODES <= set(engine.ErrCode)


def test_task_error_from_validation_error_keeps_field_paths() -> None:
    """ValidationError 转 invalid_spec 时保留字段路径与中文修正提示。"""
    with pytest.raises(ValidationError) as excinfo:
        _make_spec({"visits": {"task_count": 21}, "dwell": {"min_seconds": 0}})
    error = engine.TaskError.from_validation_error(excinfo.value)
    assert error.code is engine.ErrCode.INVALID_SPEC
    assert error.retriable is False
    assert error.fields, "必须产出字段级错误"
    paths = {item.field for item in error.fields}
    assert "visits.task_count" in paths
    assert "limits" in paths
    hints = [item.hint for item in error.fields if item.field == "visits.task_count"]
    assert hints and hints[0]
    envelope = error.to_envelope("req_1")
    assert json.loads(json.dumps(envelope, ensure_ascii=False))["err_code"] == "invalid_spec"


def test_task_error_round_trip_and_extra_forbidden() -> None:
    """TaskError / FieldError 往返序列化等价，且拒绝未知字段。"""
    error = engine.TaskError.from_code(
        engine.ErrCode.PROXY_UNREACHABLE,
        "代理连不上目标",
        hint="检查代理白名单",
        fields=[engine.FieldError(field="proxy.normal", message="unreachable")],
    )
    restored = engine.TaskError.model_validate(error.model_dump(mode="json"))
    assert restored == error
    with pytest.raises(ValidationError):
        engine.TaskError.model_validate(
            {"code": "not_found", "message": "x", "unknown": 1}
        )
    with pytest.raises(ValidationError):
        engine.FieldError.model_validate({"field": "x", "message": "y", "extra": 1})


# ---------------------------------------------------------------------------
# 5. 枚举契约
# ---------------------------------------------------------------------------


def test_task_state_enum_matches_state_machine() -> None:
    """TaskState 必须与 4.2 节状态机一致，终态/活动态划分正确。"""
    assert {state.value for state in engine.TaskState} == {
        "queued",
        "preparing",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "timed_out",
        "interrupted",
    }
    terminal = {state for state in engine.TaskState if state.is_terminal}
    active = {state for state in engine.TaskState if state.is_active}
    assert terminal == set(engine.TERMINAL_TASK_STATES)
    assert active == set(engine.ACTIVE_TASK_STATES)
    assert terminal.isdisjoint(active)
    assert active == {
        engine.TaskState.QUEUED,
        engine.TaskState.PREPARING,
        engine.TaskState.RUNNING,
    }


def test_event_and_visit_enums_match_plan() -> None:
    """事件类型与访问状态枚举对齐计划书 4.4 / 4.5 节。"""
    event_types = {item.value for item in engine.TaskEventType}
    assert {
        "task.queued",
        "task.started",
        "task.phase",
        "visit.started",
        "visit.completed",
        "visit.failed",
        "task.succeeded",
        "task.failed",
        "task.cancelled",
        "task.timed_out",
        "callback_failed",
        "heartbeat",
    } <= event_types
    assert {item.value for item in engine.VisitStatus} == {
        "succeeded",
        "failed",
        "cancelled",
        "skipped",
    }
    assert {item.value for item in engine.ScanMode} == {
        "wechat",
        "browser",
        "qq",
        "soul",
    }
    assert {item.value for item in engine.BrowserEngine} == {
        "auto",
        "chromium",
        "firefox",
    }
    assert {item.value for item in engine.TaskPhase} == {
        "preparing",
        "running",
        "visits",
        "finalizing",
    }


# ---------------------------------------------------------------------------
# 6. 计划 / 结果 / 摘要 / 事件模型
# ---------------------------------------------------------------------------


def _make_plan(spec: engine.TaskSpec | None = None) -> engine.TaskPlan:
    """构造一个合法的 TaskPlan（一轮访问）。"""
    spec = spec or _make_spec()
    visit = engine.PlannedVisit(
        visit_index=1,
        target_url="https://example.com/landing",
        device=engine.PlannedDevice(
            id="wx-android-014",
            platform="Android",
            user_agent="Mozilla/5.0 (Linux; Android 14)",
            engine=engine.BrowserEngine.FIREFOX,
        ),
        proxy=engine.PlannedProxy(
            kind="socks5", endpoint="1.2.3.4:1080", reachable=True
        ),
        scan_count=3,
        dwell_seconds=12,
        interval_seconds=0,
    )
    return engine.TaskPlan(
        spec=spec,
        spec_digest=engine.spec_digest(spec),
        scan_mode=spec.scan_mode,
        targets=spec.resolved_urls,
        visits=[visit],
        estimated_duration_seconds=96,
        dry_run=True,
        warnings=["captcha 已开启"],
    )


def test_task_plan_round_trip_and_consistency() -> None:
    """TaskPlan 可 JSON 往返，且 spec_digest / scan_mode 必须与 spec 一致。"""
    spec = _make_spec()
    plan = _make_plan(spec)
    assert plan.visit_count == 1
    assert plan.created_at.tzinfo is not None
    dumped = plan.model_dump(mode="json")
    restored = engine.TaskPlan.model_validate(dumped)
    assert restored == plan
    assert restored.visits[0].device.id == "wx-android-014"
    assert restored.visits[0].proxy.kind == "socks5"


def test_task_plan_rejects_digest_or_mode_drift() -> None:
    """计划与 spec 漂移（摘要/模式不一致）必须被拒绝。"""
    spec = _make_spec()
    plan = _make_plan(spec)
    bad = plan.model_dump(mode="json")
    bad["spec_digest"] = "0" * 64
    with pytest.raises(ValidationError) as excinfo:
        engine.TaskPlan.model_validate(bad)
    assert "spec_digest" in str(excinfo.value)
    bad_mode = plan.model_dump(mode="json")
    bad_mode["scan_mode"] = "qq"
    with pytest.raises(ValidationError):
        engine.TaskPlan.model_validate(bad_mode)


def test_planned_visit_validates_url_and_ranges() -> None:
    """PlannedVisit 的 target_url 与区间必须受校验。"""
    with pytest.raises(ValidationError) as excinfo:
        engine.PlannedVisit(
            visit_index=0,
            target_url="file:///etc/passwd",
            device=engine.PlannedDevice(id="dev-1"),
            scan_count=-1,
            dwell_seconds=0,
            interval_seconds=0,
        )
    locs = [tuple(item["loc"]) for item in excinfo.value.errors()]
    assert ("target_url",) in locs
    assert ("visit_index",) in locs
    assert ("scan_count",) in locs


def test_visit_result_defaults_and_json_round_trip() -> None:
    """VisitResult 字段与 4.5 节结果最小集一致，可 JSON 往返。"""
    result = engine.VisitResult(
        visit_index=1,
        status=engine.VisitStatus.SUCCEEDED,
        target_url="https://example.com/landing",
        landing_url="https://example.com/landing",
        visited_at=datetime(2026, 11, 23, 13, 2, 11, tzinfo=UTC),
        dwell_seconds=12,
        scan_count=3,
        clicked=True,
        captcha_solved=False,
        outbound_ip="203.0.113.7",
        user_agent="Mozilla/5.0 (Linux; Android 14; MicroMessenger/8.0.73)",
        device=engine.DeviceInfo(
            platform="Android",
            width=393,
            height=852,
            pixel_ratio=2.75,
            renderer="Adreno (TM) 740",
        ),
        proxy=engine.ProxyInfo(kind="socks5", endpoint="1.2.3.4:1080"),
        artifacts=["art_01J"],
    )
    dumped = result.model_dump(mode="json")
    assert dumped["outbound_ip"] == "203.0.113.7"
    assert dumped["device"]["pixel_ratio"] == 2.75
    assert dumped["status"] == "succeeded"
    assert engine.VisitResult.model_validate(dumped) == result


def test_visit_result_normalizes_datetime_and_empty_landing_url() -> None:
    """naive 时间补时区，空落地页归一化为 None。"""
    result = engine.VisitResult(
        visit_index=1,
        target_url="https://example.com/landing",
        landing_url="",
        visited_at=datetime(2026, 11, 23, 13, 2, 11),
    )
    assert result.visited_at.tzinfo is not None
    assert result.landing_url is None
    with pytest.raises(ValidationError):
        engine.VisitResult(visit_index=1, target_url="not-a-url")


def test_task_summary_contract_and_results_limit() -> None:
    """TaskSummary 汇总字段与 500 条结果上限。"""
    result = engine.VisitResult(visit_index=1, target_url="https://example.com/a")
    summary = engine.TaskSummary(
        status=engine.TaskState.SUCCEEDED,
        phase=engine.TaskPhase.FINALIZING,
        planned_visits=1,
        completed_visits=1,
        succeeded=1,
        outbound_ips=["203.0.113.7"],
        clicked=1,
        captcha_solved=0,
        started_at=datetime(2026, 11, 23, 13, 0, 2),
        finished_at=datetime(2026, 11, 23, 13, 2, 11),
        duration_seconds=129,
        visit_results=[result],
    )
    assert summary.started_at is not None and summary.started_at.tzinfo is not None
    assert summary.finished_at is not None and summary.finished_at.tzinfo is not None
    assert engine.TaskSummary.model_validate(summary.model_dump(mode="json")) == summary
    too_many = [
        engine.VisitResult(visit_index=index, target_url="https://example.com/a")
        for index in range(1, engine.MAX_VISIT_RESULTS + 2)
    ]
    with pytest.raises(ValidationError):
        engine.TaskSummary(visit_results=too_many)


def test_task_summary_error_envelope_and_states() -> None:
    """TaskSummary 可携带 TaskError，并可直接判终态。"""
    error = engine.TaskError.from_code(engine.ErrCode.TASK_TIMEOUT, "任务超时")
    summary = engine.TaskSummary(status=engine.TaskState.TIMED_OUT, error=error)
    assert summary.status.is_terminal
    assert summary.error is not None and summary.error.code is engine.ErrCode.TASK_TIMEOUT
    assert json.loads(summary.model_dump_json())["error"]["code"] == "task_timeout"


def test_task_event_contract() -> None:
    """TaskEvent 字段对齐 SSE data，序号本地默认 0、时间带时区。"""
    event = engine.TaskEvent(
        type=engine.TaskEventType.VISIT_COMPLETED,
        task_id="  tsk_01JB8Q2M4X  ",
        data={"visit_index": 1, "outbound_ip": "203.0.113.7"},
    )
    assert event.seq == 0
    assert event.task_id == "tsk_01JB8Q2M4X"
    assert event.at.tzinfo is not None
    payload = json.loads(event.model_dump_json())
    assert payload["type"] == "visit.completed"
    assert payload["data"]["visit_index"] == 1
    with pytest.raises(ValidationError):
        engine.TaskEvent.model_validate({"type": "unknown.event"})


# ---------------------------------------------------------------------------
# 7. hooks 协议与取消令牌
# ---------------------------------------------------------------------------


class _RecordingProgressSink:
    """记录事件的测试 sink。"""

    def __init__(self) -> None:
        self.events: list[engine.TaskEvent] = []

    def on_event(self, event: engine.TaskEvent) -> None:
        self.events.append(event)


class _RecordingResultSink:
    """记录单轮结果的测试 sink。"""

    def __init__(self) -> None:
        self.results: list[engine.VisitResult] = []

    def on_result(self, result: engine.VisitResult) -> None:
        self.results.append(result)


class _RecordingLogSink:
    """记录日志的测试 sink。"""

    def __init__(self) -> None:
        self.logs: list[tuple[str, str, object]] = []

    def on_log(self, level: str, message: str, context=None) -> None:
        self.logs.append((level, message, context))


class _FakeRunner:
    """最小 EngineRunner 实现，用于证明协议可注入。"""

    async def run_task(
        self,
        spec: engine.TaskSpec,
        hooks: engine.TaskHooks,
        cancel_token: engine.CancelToken,
    ) -> engine.TaskSummary:
        hooks.emit_event(
            engine.TaskEvent(type=engine.TaskEventType.TASK_STARTED, task_id="tsk_1")
        )
        return engine.TaskSummary(
            status=(
                engine.TaskState.CANCELLED
                if cancel_token.cancelled
                else engine.TaskState.SUCCEEDED
            ),
            dry_run=spec.dry_run,
        )


def test_task_hooks_dispatch_to_sinks() -> None:
    """TaskHooks 把事件/结果/日志分发给对应 sink。"""
    progress = _RecordingProgressSink()
    result_sink = _RecordingResultSink()
    log_sink = _RecordingLogSink()
    hooks = engine.TaskHooks(progress=progress, result=result_sink, log=log_sink)
    event = engine.TaskEvent(type=engine.TaskEventType.TASK_QUEUED)
    visit_result = engine.VisitResult(
        visit_index=1, target_url="https://example.com/landing"
    )
    hooks.emit_event(event)
    hooks.emit_result(visit_result)
    hooks.emit_log("info", "开始访问", {"visit_index": 1})
    assert progress.events == [event]
    assert result_sink.results == [visit_result]
    assert log_sink.logs == [("info", "开始访问", {"visit_index": 1})]
    # 空容器不会抛异常
    empty = engine.TaskHooks.empty()
    assert empty.progress is None and empty.result is None and empty.log is None
    empty.emit_event(event)
    empty.emit_result(visit_result)
    empty.emit_log("warning", "无 sink 时回退 loguru")


def test_hook_protocols_support_isinstance() -> None:
    """三个 sink 与 EngineRunner / CancelToken 都是 runtime_checkable 协议。"""
    assert isinstance(_RecordingProgressSink(), engine.ProgressSink)
    assert isinstance(_RecordingResultSink(), engine.ResultSink)
    assert isinstance(_RecordingLogSink(), engine.LogSink)
    assert isinstance(_FakeRunner(), engine.EngineRunner)
    assert isinstance(engine.AsyncioCancelToken(), engine.CancelToken)


def test_asyncio_cancel_token_semantics() -> None:
    """取消令牌：未取消时 wait 超时返回 False，取消后立即返回 True。"""

    async def scenario() -> tuple[bool, bool, bool]:
        token = engine.AsyncioCancelToken()
        initial = token.cancelled
        timed_out = await token.wait(0.01)
        token.cancel()
        cancelled = await token.wait(1.0)
        return initial, timed_out, cancelled

    initial, timed_out, cancelled = asyncio.run(scenario())
    assert initial is False
    assert timed_out is False
    assert cancelled is True


def test_engine_runner_protocol_is_awaitable() -> None:
    """EngineRunner 协议方法可被 await，并返回 TaskSummary。"""
    runner = _FakeRunner()
    token = engine.AsyncioCancelToken()
    hooks = engine.TaskHooks(progress=_RecordingProgressSink())
    summary = asyncio.run(
        runner.run_task(_make_spec(), hooks, token)  # type: ignore[arg-type]
    )
    assert summary.status is engine.TaskState.SUCCEEDED
    assert hooks.progress is not None
    token.cancel()
    cancelled_summary = asyncio.run(
        runner.run_task(_make_spec(), hooks, token)  # type: ignore[arg-type]
    )
    assert cancelled_summary.status is engine.TaskState.CANCELLED


# ---------------------------------------------------------------------------
# 8. URL / 代理端点校验工具
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/landing",
        "http://example.com",
        "https://example.com:8443/a?b=1#c",
        "HTTP://Example.COM/x",
        "https://127.0.0.1:8080/",
    ],
)
def test_validate_http_url_accepts_http_and_https(url: str) -> None:
    """合法 http/https URL 原样返回（不做归一化）。"""
    assert engine.validate_http_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "example.com",
        "ftp://example.com/x",
        "file:///etc/passwd",
        "https:///path",
        "https://",
        "http://exa mple.com/x",
        "javascript:alert(1)",
    ],
)
def test_validate_http_url_rejects_invalid(url: str) -> None:
    """非法 URL 抛 ValueError。"""
    with pytest.raises(ValueError):
        engine.validate_http_url(url)


@pytest.mark.parametrize(
    "endpoint",
    [
        "1.2.3.4:1080",
        "socks5://1.2.3.4:1080",
        "socks5h://1.2.3.4:1080",
        "http://1.2.3.4:8080",
        "https://user:pass@1.2.3.4:8443",
        "[::1]:1080",
        "proxy.example.com:1080",
    ],
)
def test_validate_proxy_endpoint_accepts(endpoint: str) -> None:
    """合法代理端点原样返回。"""
    assert engine.validate_proxy_endpoint(endpoint) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "1.2.3.4",
        "ftp://1.2.3.4:1080",
        "1.2.3.4:0",
        "1.2.3.4:65536",
        "://1.2.3.4:1080",
        "1.2.3.4:abc",
    ],
)
def test_validate_proxy_endpoint_rejects(endpoint: str) -> None:
    """非法代理端点抛 ValueError。"""
    with pytest.raises(ValueError):
        engine.validate_proxy_endpoint(endpoint)


# ---------------------------------------------------------------------------
# 9. import 期无 PySide6 / 无 libs.KunScan 副作用
# ---------------------------------------------------------------------------

_CHILD_IMPORT_CHECK = """
import json
import sys

import libs.kunkun_engine as engine

payload = {"target": {"url": "https://example.com/landing"}}
spec = engine.TaskSpec.model_validate(payload)
print(json.dumps({
    "pyside6_loaded": "PySide6" in sys.modules,
    "kunkscan_loaded": "libs.KunScan" in sys.modules,
    "digest": engine.spec_digest(spec),
    "default_headless": spec.browser.headless,
}, ensure_ascii=False))
"""


def test_import_engine_in_clean_process_has_no_gui_side_effects() -> None:
    """子进程 import libs.kunkun_engine：不加载 PySide6、不加载 libs.KunScan。"""
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    env.pop("DISPLAY", None)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(PROJECT_ROOT), env.get("PYTHONPATH", "")]
    ).strip(os.pathsep)
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD_IMPORT_CHECK],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["pyside6_loaded"] is False, "import libs.kunkun_engine 不得加载 PySide6"
    assert payload["kunkscan_loaded"] is False, "import libs.kunkun_engine 不得加载 libs.KunScan"
    assert payload["digest"] == engine.spec_digest(_make_spec())
    assert payload["default_headless"] is True


_GUI_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(?:PySide6|libs\.KunScan)\b", re.MULTILINE)


def test_engine_source_never_references_gui_modules() -> None:
    """引擎包源码不得 import PySide6 / libs.KunScan（静态断言）。"""
    package_dir = Path(engine.__file__).resolve().parent
    sources = sorted(package_dir.glob("*.py"))
    assert sources, "引擎包应当至少包含 __init__.py"
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert not _GUI_IMPORT_RE.search(text), f"{path.name} 不得 import GUI 模块"


def test_engine_public_api_is_exported() -> None:
    """__init__ 只导出 __all__ 中的公共符号，且全部可解析。"""
    assert engine.__all__
    missing = [name for name in engine.__all__ if not hasattr(engine, name)]
    assert missing == []
    assert "TaskSpec" in engine.__all__
    assert "ErrCode" in engine.__all__
    assert "EngineRunner" in engine.__all__
    assert "TaskHooks" in engine.__all__
