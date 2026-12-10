"""Action Rules v2 执行引擎测试（计划书 10.1 节）。

覆盖：成功路径（click/fill/select/wait/assert/navigate/scroll/press/hover/
screenshot）、超时、optional、retry、预算、取消、on_error、危险词与坐标拦截、
if/repeat/extract/sms/handler 高级步骤、入口守卫。全部用 fake page，
trace 一律落在 tmp_path，绝不写仓库目录。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_action_rule_fakes import CancelEvent, FakeClock, FakePage

from libs.action_rule_engine import (
    ERR_BUDGET,
    ERR_CANCELLED,
    ERR_COORDINATES,
    ERR_DANGEROUS,
    ERR_HANDLER_NOT_ALLOWED,
    ERR_NO_ACTIONS,
    ERR_NO_PAGE,
    ERR_NO_RULE,
    ERR_SMS_NOT_CONFIGURED,
    ERR_UNKNOWN_ACTION,
    ERR_VARIABLE_MISSING,
    ActionRuleExecutor,
    TraceWriter,
    run_action_rule,
)
from libs.automation_models import (
    AutomationHandlerContext,
    AutomationHandlerResult,
    AutomationRule,
)
from libs.sms_models import SmsCodeResult
from libs.sms_provider import SmsNotConfiguredError


def _rule(actions, *, name="fixture", **overrides):
    payload = {
        "name": name,
        "schema_version": 2,
        "match": {"domain_patterns": [r"fixture\.local$"], "dom_signatures": ["#app"]},
        "actions": actions,
        "trace": "off",
        "metadata": {"author": "qa", "status": "active"},
    }
    payload.update(overrides)
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def _run(rule, page, *, extra=None):
    context = AutomationHandlerContext(page=page, rule=rule, extra=dict(extra or {}))
    return asyncio.run(run_action_rule(context))


def _button_page(text="提交") -> FakePage:
    page = FakePage(url="https://fixture.local/form", title="表单页", text="初始状态")
    page.add("button", id="submit", text=text, effect="text=已提交")
    page.add("input", id="phone", attrs={"name": "phone", "type": "text"})
    return page


# --------------------------------------------------------------------------- #
# 成功路径
# --------------------------------------------------------------------------- #


def test_click_success_uses_real_mouse_and_reports_ok():
    page = _button_page()
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])

    result = _run(rule, page)

    assert result.handled is True
    assert result.need_ai_fallback is False
    assert result.detail == "action_rule:fixture"
    assert len(page.clicks) == 1
    click = page.clicks[0]
    assert click["x"] == pytest.approx(70.0)
    assert click["y"] == pytest.approx(35.0)
    assert page.mouse_moves == [(70.0, 35.0)]
    assert page.text == "已提交"


def test_fill_and_submit_types_real_text():
    page = _button_page()
    rule = _rule(
        [
            {
                "action": "fill",
                "target": {"locator": "#phone"},
                "value": "13800000000",
                "submit": True,
            }
        ]
    )

    result = _run(rule, page)

    assert result.handled is True
    assert page.typed == ["13800000000"]
    assert "Meta+A" in page.keys or "Control+A" in page.keys
    assert "Enter" in page.keys
    assert page.find_by_id("phone").value == "13800000000"


def test_select_option_sets_value():
    page = FakePage(url="https://fixture.local/form")
    select = page.add("select", id="city")
    select.options = (("bj", "北京"), ("sh", "上海"))
    rule = _rule(
        [{"action": "select", "target": {"locator": "#city"}, "option_label": "上海"}]
    )

    result = _run(rule, page)

    assert result.handled is True
    assert select.value == "sh"


def test_wait_for_visible_then_hidden():
    page = FakePage(url="https://fixture.local/")
    page.add("div", id="popup", text="提示")
    rule = _rule(
        [
            {
                "action": "wait_for",
                "target": {"locator": "#popup"},
                "timeout_ms": 200,
            },
            {"action": "click", "target": {"locator": "#popup"}},
        ]
    )

    first = _run(rule, page)
    assert first.handled is True

    page.find_by_id("popup").visible = False
    rule_hidden = _rule(
        [
            {
                "action": "wait_for",
                "target": {"locator": "#popup"},
                "state": "hidden",
                "timeout_ms": 200,
            }
        ]
    )
    second = _run(rule_hidden, page)
    assert second.handled is True


def test_assert_text_url_and_title():
    page = FakePage(url="https://fixture.local/done", title="完成页", text="提交成功")
    rule = _rule(
        [
            {
                "action": "assert",
                "text_contains": "提交成功",
                "url_contains": "/done",
                "title_contains": "完成",
                "timeout_ms": 200,
            }
        ]
    )

    assert _run(rule, page).handled is True


def test_assert_failure_returns_fallback_with_detail():
    page = FakePage(url="https://fixture.local/", text="初始")
    rule = _rule(
        [{"action": "assert", "text_contains": "不存在的文案", "timeout_ms": 100}]
    )

    result = _run(rule, page)

    assert result.handled is False
    assert result.need_ai_fallback is True
    assert result.error == "assert_failed"
    assert "断言失败" in result.detail


def test_navigate_updates_url_and_records_wait_until():
    page = FakePage(url="https://fixture.local/a")
    rule = _rule(
        [
            {
                "action": "navigate",
                "url": "https://fixture.local/b",
                "wait_until": "load",
            }
        ]
    )

    assert _run(rule, page).handled is True
    assert page.navigations == [
        {"url": "https://fixture.local/b", "wait_until": "load"}
    ]


def test_scroll_and_press_and_hover():
    page = _button_page()
    rule = _rule(
        [
            {"action": "scroll", "dy": 300},
            {"action": "press", "key": "Escape"},
            {"action": "hover", "target": {"locator": "#submit"}},
        ]
    )

    assert _run(rule, page).handled is True
    assert page.wheels == [(0.0, 300.0)]
    assert "Escape" in page.keys
    assert page.mouse_moves == [(70.0, 35.0)]


def test_screenshot_step_writes_file(tmp_path: Path):
    page = _button_page()
    trace = TraceWriter(rule="fixture", mode="full", host="h", base_dir=tmp_path)
    rule = _rule([{"action": "screenshot", "name": "shot-1"}])

    result = _run(rule, page, extra={"trace": trace})

    assert result.handled is True
    shots = list(trace.directory.glob("shot-1.png"))
    assert len(shots) == 1
    assert shots[0].read_bytes().startswith(b"\x89PNG")


# --------------------------------------------------------------------------- #
# 失败路径：超时 / optional / retry / 预算 / 取消 / 策略
# --------------------------------------------------------------------------- #


def test_timeout_returns_fallback():
    page = FakePage(url="https://fixture.local/")
    clock = FakeClock()
    page.clock = clock
    rule = _rule(
        [{"action": "click", "target": {"locator": "#absent", "timeout_ms": 100}}]
    )

    result = _run(rule, page, extra={"clock": clock})

    assert result.handled is False
    assert result.error == "locator_not_found"
    assert result.need_ai_fallback is True


def test_optional_step_is_skipped_and_run_continues(tmp_path: Path):
    page = _button_page()
    trace = TraceWriter(rule="fixture", mode="full", host="h", base_dir=tmp_path)
    rule = _rule(
        [
            {
                "action": "click",
                "optional": True,
                "target": {"locator": "#absent", "timeout_ms": 100},
            },
            {"action": "click", "target": {"locator": "#submit"}},
        ]
    )

    result = _run(rule, page, extra={"trace": trace})

    assert result.handled is True
    assert len(page.clicks) == 1
    rows = _read_trace(trace)
    statuses = [row.get("result") for row in rows if row["event"] == "step"]
    assert statuses == ["skipped", "ok"]


def test_retry_succeeds_on_second_attempt(tmp_path: Path):
    page = _button_page()
    page.locate_misses = 1
    trace = TraceWriter(rule="fixture", mode="full", host="h", base_dir=tmp_path)
    rule = _rule(
        [
            {
                "action": "click",
                "retry": 1,
                "target": {"locator": "#submit", "timeout_ms": 100},
            }
        ]
    )

    result = _run(rule, page, extra={"trace": trace})
    trace.close()

    assert result.handled is True
    rows = _read_trace(trace)
    step_rows = [row for row in rows if row["event"] == "step"]
    assert step_rows[0]["result"] == "ok"


def test_budget_max_clicks_fails_without_ai():
    page = _button_page()
    rule = _rule(
        [
            {"action": "click", "target": {"locator": "#submit"}},
            {"action": "click", "target": {"locator": "#submit"}},
        ],
        limits={"max_clicks": 1},
    )

    result = _run(rule, page)

    assert result.handled is False
    assert result.need_ai_fallback is False
    assert result.error == ERR_BUDGET


def test_budget_max_steps_fails():
    page = _button_page()
    rule = _rule(
        [
            {"action": "click", "target": {"locator": "#submit"}},
            {"action": "wait_ms", "ms": 10},
        ],
        limits={"max_steps": 1},
    )

    result = _run(rule, page)

    assert result.error == ERR_BUDGET
    assert result.need_ai_fallback is False


def test_budget_duration_exceeded_before_wait():
    page = _button_page()
    clock = FakeClock()
    page.clock = clock
    rule = _rule(
        [{"action": "wait_ms", "ms": 2000}],
        limits={"max_duration_ms": 1000},
    )

    result = _run(rule, page, extra={"clock": clock})

    assert result.error == ERR_BUDGET


def test_cancel_event_returns_cancelled():
    page = _button_page()
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])
    context = AutomationHandlerContext(
        page=page, rule=rule, cancel_event=CancelEvent(True), extra={}
    )

    result = asyncio.run(run_action_rule(context))

    assert result.error == ERR_CANCELLED
    assert result.need_ai_fallback is True
    assert page.clicks == []


def test_step_on_error_abort_and_rule_abort():
    page = _button_page()
    abort_step = _rule(
        [
            {
                "action": "click",
                "on_error": "abort",
                "target": {"locator": "#absent", "timeout_ms": 100},
            }
        ]
    )
    abort_rule = _rule(
        [{"action": "click", "target": {"locator": "#absent", "timeout_ms": 100}}],
        on_error="abort",
    )

    step_result = _run(abort_step, page)
    rule_result = _run(abort_rule, page)

    assert step_result.need_ai_fallback is False
    assert rule_result.need_ai_fallback is False


def test_unknown_action_reports_unknown_action():
    page = _button_page()
    rule = _rule([{"action": "teleport", "target": "#submit"}])

    result = _run(rule, page)

    assert result.error == ERR_UNKNOWN_ACTION
    assert result.need_ai_fallback is True


def test_engine_exception_degrades_to_step_error():
    class ExplodingPage(FakePage):
        async def mouse_click(self, *args, **kwargs):
            raise RuntimeError("boom click")

    page = ExplodingPage(url="https://fixture.local/")
    page.add("button", id="submit", text="提交")
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])

    result = _run(rule, page)

    assert result.error == "step_error"
    assert result.need_ai_fallback is True


# --------------------------------------------------------------------------- #
# 危险词 / 坐标 / 变量
# --------------------------------------------------------------------------- #


def test_dangerous_click_blocked_unless_allowed():
    page = _button_page(text="删除订单")
    blocked = _rule([{"action": "click", "target": {"locator": "#submit"}}])
    allowed = _rule(
        [{"action": "click", "target": {"locator": "#submit"}}],
        metadata={
            "author": "qa",
            "status": "active",
            "allow_dangerous": True,
            "reason": "删除测试订单",
        },
    )

    blocked_result = _run(blocked, page)
    allowed_result = _run(allowed, page)

    assert blocked_result.error == ERR_DANGEROUS
    assert blocked_result.need_ai_fallback is False
    assert allowed_result.handled is True


def test_coordinate_click_requires_permission():
    page = _button_page()
    denied = _rule([{"action": "click", "point": [10, 20]}])
    allowed = _rule(
        [{"action": "click", "point": [10, 20]}],
        metadata={
            "author": "qa",
            "status": "active",
            "allow_coordinates": True,
            "coordinate_source": "recording:auto_recordings/x",
        },
    )

    denied_result = _run(denied, page)
    allowed_result = _run(allowed, page)

    assert denied_result.error == ERR_COORDINATES
    assert denied_result.need_ai_fallback is False
    assert allowed_result.handled is True
    assert page.clicks[-1]["x"] == pytest.approx(10.0)
    assert page.clicks[-1]["y"] == pytest.approx(20.0)


def test_missing_variable_fails_with_variable_missing():
    page = _button_page()
    rule = _rule(
        [{"action": "fill", "target": {"locator": "#phone"}, "value": "${nope}"}]
    )

    result = _run(rule, page)

    assert result.error == ERR_VARIABLE_MISSING
    assert "nope" in result.detail


# --------------------------------------------------------------------------- #
# 高级步骤：if / repeat / extract / sms / handler
# --------------------------------------------------------------------------- #


def test_if_condition_target_and_text_branches():
    page = _button_page()
    page.add("div", id="popup", text="活动弹窗")
    close_rule = _rule(
        [
            {
                "action": "if",
                "condition": {"target": {"locator": "#popup", "timeout_ms": 100}},
                "then": [{"action": "click", "target": {"locator": "#popup"}}],
            }
        ]
    )

    assert _run(close_rule, page).handled is True
    popup = page.find_by_id("popup")
    assert popup is not None and popup.clicked == 1

    popup.removed = True
    popup.visible = False
    skipped = _run(close_rule, page)
    assert skipped.handled is True
    assert popup.clicked == 1


def test_if_else_branch_and_negate():
    page = _button_page()
    rule = _rule(
        [
            {
                "action": "if",
                "condition": {"text_contains": "初始状态", "negate": True},
                "then": [{"action": "click", "target": {"locator": "#submit"}}],
                "else": [{"action": "wait_ms", "ms": 10}],
            }
        ]
    )

    assert _run(rule, page).handled is True
    assert page.clicks == []


def test_repeat_runs_times_and_counts_budget():
    page = _button_page()
    rule = _rule(
        [
            {
                "action": "repeat",
                "times": 2,
                "steps": [
                    {"action": "click", "target": {"locator": "#submit"}},
                ],
            }
        ]
    )

    assert _run(rule, page).handled is True
    assert len(page.clicks) == 2

    over_budget = _rule(
        [
            {
                "action": "repeat",
                "times": 3,
                "steps": [{"action": "wait_ms", "ms": 1}],
            }
        ],
        limits={"max_repeat_total": 2},
    )
    assert _run(over_budget, page).error == ERR_BUDGET


def test_navigate_inside_repeat_is_invalid_step():
    page = _button_page()
    rule = _rule(
        [
            {
                "action": "repeat",
                "times": 1,
                "steps": [{"action": "navigate", "url": "https://fixture.local/x"}],
            }
        ]
    )

    result = _run(rule, page)

    assert result.error == "invalid_step"
    assert page.navigations == []


def test_extract_value_feeds_later_fill():
    page = _button_page()
    page.find_by_id("submit").text = "张三"
    page.add("input", id="name")
    rule = _rule(
        [
            {"action": "extract", "target": {"locator": "#submit"}, "save_as": "who"},
            {
                "action": "fill",
                "target": {"locator": "#name"},
                "value": "你好 ${who}",
            },
        ]
    )

    result = _run(rule, page)

    assert result.handled is True
    assert page.find_by_id("name").value == "你好 张三"


def test_extract_requires_save_as():
    page = _button_page()
    rule = _rule([{"action": "extract", "target": {"locator": "#submit"}}])

    assert _run(rule, page).error == "invalid_step"


class FakeSmsProvider:
    def __init__(self, *, configured=True, code="246810"):
        self.configured = configured
        self.code = code
        self.released: list[str] = []

    async def request_number(self, request):
        if not self.configured:
            raise SmsNotConfiguredError("未配置接码平台")
        return "order-1"

    async def wait_code(self, order_id, timeout_s):
        return SmsCodeResult.ok(
            phone_number="13800000000", code=self.code, provider_order_id=order_id
        )

    async def release_number(self, order_id):
        self.released.append(order_id)


def test_sms_writes_code_into_variable():
    page = _button_page()
    page.add("input", id="code")
    provider = FakeSmsProvider(code="246810")
    rule = _rule(
        [
            {"action": "sms", "purpose": "login", "timeout_s": 30},
            {
                "action": "fill",
                "target": {"locator": "#code"},
                "value": "${sms_code}",
            },
        ],
        limits={"max_duration_ms": 120_000},
    )

    result = _run(rule, page, extra={"sms_provider": provider})

    assert result.handled is True
    assert page.find_by_id("code").value == "246810"
    assert provider.released == ["order-1"]


def test_sms_not_configured_falls_back():
    page = _button_page()
    provider = FakeSmsProvider(configured=False)
    rule = _rule(
        [{"action": "sms", "purpose": "login", "timeout_s": 30}],
        limits={"max_duration_ms": 120_000},
    )

    result = _run(rule, page, extra={"sms_provider": provider})

    assert result.error == ERR_SMS_NOT_CONFIGURED
    assert result.need_ai_fallback is True


def test_handler_passthrough_returns_handler_result(monkeypatch):
    page = _button_page()
    rule = _rule(
        [
            {
                "action": "handler",
                "module": "handlers.fake",
                "function": "process",
            }
        ],
        metadata={"author": "qa", "status": "active", "allow_handler": True},
    )

    async def fake_dispatch(context):
        return AutomationHandlerResult.ok("handler-done")

    monkeypatch.setattr(
        "libs.action_rule_engine.dispatch_automation_handler", fake_dispatch
    )

    result = _run(rule, page)

    assert result.handled is True
    assert result.detail == "handler-done"


def test_handler_passthrough_stops_remaining_steps(monkeypatch):
    """handler 透传即终止：其后的步骤不再执行（计划书 5.4 节）。"""
    page = _button_page()
    rule = _rule(
        [
            {"action": "handler", "module": "handlers.fake", "function": "process"},
            {"action": "click", "target": {"locator": "#submit"}},
        ],
        metadata={"author": "qa", "status": "active", "allow_handler": True},
    )

    async def fake_dispatch(context):
        return AutomationHandlerResult.ok("handler-took-over")

    monkeypatch.setattr(
        "libs.action_rule_engine.dispatch_automation_handler", fake_dispatch
    )

    result = _run(rule, page)

    assert result.handled is True
    assert result.detail == "handler-took-over"
    assert page.clicks == []


def test_handler_requires_allow_handler():
    page = _button_page()
    rule = _rule(
        [{"action": "handler", "module": "handlers.fake", "function": "process"}]
    )

    result = _run(rule, page)

    assert result.error == ERR_HANDLER_NOT_ALLOWED
    assert result.need_ai_fallback is False


# --------------------------------------------------------------------------- #
# 入口守卫与 trace 能力矩阵
# --------------------------------------------------------------------------- #


def test_run_action_rule_guards():
    page = _button_page()
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])

    assert asyncio.run(run_action_rule(AutomationHandlerContext(page=page))).error == ERR_NO_RULE
    assert (
        asyncio.run(run_action_rule(AutomationHandlerContext(rule=rule))).error
        == ERR_NO_PAGE
    )
    no_actions = AutomationRule(name="empty", domain_patterns=["fixture.local"])
    no_actions_result = asyncio.run(
        run_action_rule(AutomationHandlerContext(page=page, rule=no_actions))
    )
    assert no_actions_result.error == ERR_NO_ACTIONS


def test_trace_capabilities_track_backend(monkeypatch, tmp_path: Path):
    page = _button_page()
    trace = TraceWriter(rule="fixture", mode="full", host="h", base_dir=tmp_path)
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])
    monkeypatch.setattr("libs.action_rule_engine.backend_label", lambda _page: "playwright")

    result = _run(rule, page, extra={"trace": trace})

    assert result.handled is True
    rows = _read_trace(trace)
    start = next(row for row in rows if row["event"] == "start")
    assert start["capabilities"]["backend"] == "playwright"
    assert start["capabilities"]["cross_origin_frame"] == "yes"
    assert start["steps"] == 1
    assert start["schema_version"] == 2


def test_executor_accepts_injected_trace_and_clock(tmp_path: Path):
    page = _button_page()
    clock = FakeClock()
    trace = TraceWriter(rule="fixture", mode="summary", host="h", base_dir=tmp_path)
    rule = _rule([{"action": "click", "target": {"locator": "#submit"}}])

    executor = ActionRuleExecutor(
        rule, page, AutomationHandlerContext(page=page, rule=rule, extra={}),
        clock=clock, trace=trace,
    )
    result = asyncio.run(executor.run())

    assert result.handled is True
    assert [row["event"] for row in _read_trace(trace)] == ["start", "end"]


def _read_trace(trace: TraceWriter):
    """读取 trace JSONL（end 行已 close 时也能读）。"""
    import json

    path = trace.path
    assert path is not None
    trace.close()
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
