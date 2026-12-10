"""Action Rules v2 trace 测试（计划书 10.1 节 test_action_rule_trace.py）。

覆盖 summary/full 行数、失败截图路径、写盘失败降级、mode=off、敏感字段脱敏。
所有 trace 都写在 tmp_path。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from test_action_rule_fakes import FakePage

from libs.action_rule_engine import TraceWriter, run_action_rule
from libs.action_rule_models import ActionStep, StepResult
from libs.automation_models import AutomationHandlerContext, AutomationRule


def _rule(actions, *, trace="summary", name="trace-rule"):
    payload = {
        "name": name,
        "schema_version": 2,
        "match": {"domain_patterns": [r"fixture\.local$"], "dom_signatures": ["#x"]},
        "actions": actions,
        "trace": trace,
        "metadata": {"author": "qa", "status": "active"},
    }
    rule = AutomationRule.from_dict(payload)
    assert rule is not None
    return rule


def _page() -> FakePage:
    page = FakePage(url="https://fixture.local/form", title="表单页", text="初始")
    page.add("button", id="go", text="提交", effect="text=已提交")
    return page


def _rows(trace: TraceWriter):
    path = trace.path
    if path is None or not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run(rule, page, trace: TraceWriter):
    context = AutomationHandlerContext(
        page=page, rule=rule, extra={"trace": trace, "last_good": True}
    )
    return asyncio.run(run_action_rule(context))


# --------------------------------------------------------------------------- #
# 行数与字段
# --------------------------------------------------------------------------- #


def test_summary_mode_writes_start_and_end_only(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="summary", host="fixture.local", base_dir=tmp_path)
    page = _page()
    rule = _rule(
        [
            {"action": "click", "target": {"locator": "#go"}},
            {"action": "wait_for", "target": {"locator": "#go"}, "timeout_ms": 200},
        ]
    )

    assert _run(rule, page, trace).handled is True
    rows = _rows(trace)

    assert [row["event"] for row in rows] == ["start", "end"]
    assert rows[0]["rule"] == "trace-rule"
    assert rows[0]["host"] == "fixture.local"
    assert rows[0]["last_good"] is True
    assert rows[0]["steps"] == 2
    assert rows[0]["url"] == "https://fixture.local/form"
    assert rows[0]["capabilities"]["same_origin_frame"] == "yes"
    assert rows[1]["result"] == "ok"
    assert rows[1]["error"] is None
    assert rows[1]["clicks"] == 1


def test_full_mode_writes_step_rows(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="full", host="h", base_dir=tmp_path)
    page = _page()
    rule = _rule(
        [
            {"action": "click", "id": "go-step", "target": {"locator": "#go"}},
            {"action": "wait_for", "target": {"locator": "#go"}, "timeout_ms": 200},
        ],
        trace="full",
    )

    assert _run(rule, page, trace).handled is True
    rows = _rows(trace)
    steps = [row for row in rows if row["event"] == "step"]

    assert len(steps) == 2
    assert steps[0] == {
        "ts": steps[0]["ts"],
        "event": "step",
        "id": "go-step",
        "action": "click",
        "result": "ok",
        "duration_ms": steps[0]["duration_ms"],
        "locator": "#go",
        "matched_by": "css",
        "bbox": [10, 20, 120, 30],
    }
    assert steps[1]["action"] == "wait_for"
    assert steps[1]["locator"] == "#go"


def test_full_mode_records_failure_and_screenshot(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="full", host="h", base_dir=tmp_path)
    page = _page()
    rule = _rule(
        [
            {
                "action": "click",
                "id": "missing",
                "target": {"locator": "#absent", "timeout_ms": 100},
            }
        ],
        trace="full",
    )

    result = _run(rule, page, trace)

    assert result.handled is False
    assert result.error == "locator_not_found"
    rows = _rows(trace)
    step = next(row for row in rows if row["event"] == "step")
    end = next(row for row in rows if row["event"] == "end")

    assert step["result"] == "failed"
    assert step["error"] == "locator_not_found"
    shot = Path(step["screenshot"])
    assert shot.exists()
    assert shot.name.endswith("-failure-missing.png")
    assert end["result"] == "fallback"
    assert end["error"] == "locator_not_found"


def test_mode_off_writes_nothing(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="off", host="h", base_dir=tmp_path)
    page = _page()
    rule = _rule([{"action": "click", "target": {"locator": "#go"}}], trace="off")

    assert _run(rule, page, trace).handled is True

    assert trace.path is None
    assert trace.failure_shot_path("x") is None
    assert list(tmp_path.iterdir()) == []


def test_invalid_mode_falls_back_to_summary(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="verbose", host="h", base_dir=tmp_path)
    page = _page()
    rule = _rule([{"action": "click", "target": {"locator": "#go"}}], trace="summary")

    assert _run(rule, page, trace).handled is True
    assert [row["event"] for row in _rows(trace)] == ["start", "end"]


# --------------------------------------------------------------------------- #
# 写盘失败降级
# --------------------------------------------------------------------------- #


def test_write_failure_does_not_break_rule(tmp_path: Path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    trace = TraceWriter(rule="trace-rule", mode="full", host="h", base_dir=blocker)
    page = _page()
    rule = _rule(
        [{"action": "click", "target": {"locator": "#go"}}],
        trace="full",
    )

    result = _run(rule, page, trace)

    assert result.handled is True
    assert trace.path is not None
    assert not trace.path.exists()


def test_screenshot_paths_are_safe_and_counted(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="full", host="h", base_dir=tmp_path)

    first = trace.screenshot_path()
    second = trace.screenshot_path()
    named = trace.screenshot_path("a/b c")
    failure = trace.failure_shot_path("step/1")

    assert first.name.endswith("-shot-1.png")
    assert second.name.endswith("-shot-2.png")
    assert "/" not in named.name
    assert named.name.endswith(".png")
    assert failure is not None and "failure-" in failure.name


# --------------------------------------------------------------------------- #
# 脱敏
# --------------------------------------------------------------------------- #


def test_step_data_is_redacted(tmp_path: Path):
    trace = TraceWriter(rule="trace-rule", mode="full", host="h", base_dir=tmp_path)
    step = ActionStep.from_dict({"action": "sms", "purpose": "login"})

    assert step is not None
    trace.step(
        StepResult.for_step(
            step,
            status="ok",
            data={"phone": "13800000000", "purpose": "login"},
        )
    )
    trace.close()

    row = _rows(trace)[0]
    assert row["data"] == {"phone": "***", "purpose": "login"}
