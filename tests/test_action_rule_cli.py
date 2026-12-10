"""Action Rules CLI 测试（validate / list / draft / merge / enable / disable / trace）。

全部在 tmp_path 上跑：不读也不写仓库的 automation_rules/ 与 traces/，
唯一例外是 validate 只读仓库 rules.json（回归基线）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.action_rule_cli import EXIT_ISSUES, EXIT_OK, EXIT_USAGE, main
from libs.automation_rule_loader import clear_rule_cache, load_rules


def _draft_rule(name="draft", **overrides):
    payload = {
        "name": name,
        "enabled": False,
        "schema_version": 2,
        "match": {
            "domain_patterns": [r"fixture\.local$"],
            "dom_signatures": ["#go"],
        },
        "actions": [
            {
                "action": "click",
                "target": {"locator": "#go", "fallbacks": ["#alt"]},
            },
            {
                "action": "wait_for",
                "target": {"locator": "#done", "fallbacks": ["#done-alt"]},
            },
        ],
        "metadata": {"author": "qa", "status": "draft"},
    }
    payload.update(overrides)
    return payload


def _write(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# validate
# --------------------------------------------------------------------------- #


def test_validate_ok_and_json(tmp_path: Path, capsys):
    path = tmp_path / "rules.json"
    _write(path, {"schema_version": 2, "rules": [_draft_rule()]})

    assert main(["validate", str(path)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "ok: 0 error(s), 0 warning(s)" in out

    assert main(["validate", str(path), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["rules_v2"] == 1


def test_validate_error_returns_one(tmp_path: Path, capsys):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_draft_rule(actions=[{"action": "teleport"}])]})

    assert main(["validate", str(path)]) == EXIT_ISSUES
    out = capsys.readouterr().out
    assert "[E004]" in out
    assert "summary: 1 error(s)" in out


def test_validate_strict_fails_on_warning(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_draft_rule(metadata={"status": "draft"})]})

    assert main(["validate", str(path)]) == EXIT_OK
    assert main(["validate", str(path), "--strict"]) == EXIT_ISSUES
    assert main(["validate", str(path), "--strict", "--json"]) == EXIT_ISSUES


def test_validate_repo_rules_is_clean(capsys):
    assert main(["validate", "automation_rules/rules.json"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "rules: 3 (v1=3, v2=0)" in out
    assert "summary: 0 error(s), 3 warning(s)" in out


def test_validate_missing_file_returns_one(tmp_path: Path):
    assert main(["validate", str(tmp_path / "missing.json")]) == EXIT_ISSUES


# --------------------------------------------------------------------------- #
# list
# --------------------------------------------------------------------------- #


def test_list_table_and_json(tmp_path: Path, capsys):
    path = tmp_path / "rules.json"
    _write(
        path,
        {
            "schema_version": 2,
            "rules": [
                _draft_rule("alpha"),
                {
                    "name": "legacy",
                    "schema_version": 1,
                    "domain_patterns": [r"old\.local$"],
                    "module": "handler",
                    "function": "go",
                },
            ],
        },
    )

    assert main(["list", str(path)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "rules: 2 (v1=1, v2=1)" in out
    assert "alpha" in out and "legacy" in out
    assert "NAME" in out and "STEPS" in out and "AUTHOR" in out

    assert main(["list", str(path), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["rules_total"] == 2
    assert payload["schema_version"] == 2
    assert [item["name"] for item in payload["rules"]] == ["alpha", "legacy"]
    assert payload["rules"][0]["steps"] == 2
    assert payload["rules"][1]["schema_version"] == 1


def test_list_missing_or_bad_file(tmp_path: Path, capsys):
    assert main(["list", str(tmp_path / "missing.json")]) == EXIT_ISSUES
    assert "error:" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    assert main(["list", str(bad)]) == EXIT_ISSUES


# --------------------------------------------------------------------------- #
# draft
# --------------------------------------------------------------------------- #


def _recording(tmp_path: Path) -> Path:
    recording = tmp_path / "recording"
    recording.mkdir()
    summary = {
        "url": "https://shop.example.com/login",
        "title": "登录页",
        "hostname": "shop.example.com",
        "top_text": "登录",
        "selector_count": 1,
        "visible_selectors": [
            {
                "tag": "button",
                "role": "button",
                "testid": "",
                "id": "login",
                "classes": "",
                "name": "",
                "type": "submit",
                "placeholder": "",
                "aria_label": "登录",
                "title": "",
                "text": "登录",
                "css_selector": "#login",
                "structural": "button:nth-of-type(1)",
                "visible": True,
            }
        ],
        "iframes": [],
    }
    _write(recording / "dom_summary.json", summary)
    return recording


def test_draft_writes_rule_and_context(tmp_path: Path, capsys):
    recording = _recording(tmp_path)
    out_path = tmp_path / "drafts" / "demo.json"

    code = main(
        [
            "draft",
            "--recording",
            str(recording),
            "--out",
            str(out_path),
            "--name",
            "demo",
        ]
    )

    assert code == EXIT_OK
    printed = capsys.readouterr().out
    assert f"draft: {out_path}" in printed
    assert str(out_path.with_name("demo.ai_context.json")) in printed

    payload = _read(out_path)
    rule = payload["rules"][0]
    assert rule["name"] == "demo"
    assert rule["schema_version"] == 2
    assert rule["enabled"] is False
    assert rule["actions"] == []
    assert rule["match"]["min_score"] == 70
    assert rule["metadata"]["source"] == f"recording:{recording}"
    assert rule["metadata"]["ai_context"] == str(
        out_path.with_name("demo.ai_context.json")
    )
    context = _read(out_path.with_name("demo.ai_context.json"))
    assert context["candidates"]
    assert "suggested_actions" in context


def test_draft_dry_run_does_not_write(tmp_path: Path, capsys):
    recording = _recording(tmp_path)
    out_path = tmp_path / "drafts" / "dry.json"

    code = main(
        ["draft", "--recording", str(recording), "--out", str(out_path), "--dry-run"]
    )

    assert code == EXIT_OK
    assert not out_path.exists()
    head = capsys.readouterr().out.strip()
    assert head.startswith("{")
    assert '"schema_version": 2' in head


def test_draft_missing_recording(tmp_path: Path, capsys):
    assert main(["draft", "--recording", str(tmp_path / "nope")]) == EXIT_ISSUES
    assert "录制目录不存在" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# merge
# --------------------------------------------------------------------------- #


def _rules_file(tmp_path: Path, items) -> Path:
    path = tmp_path / "rules.json"
    _write(path, {"schema_version": 1, "rules": items})
    return path


def test_merge_adds_and_backs_up(tmp_path: Path, capsys):
    rules_path = _rules_file(
        tmp_path,
        [
            {
                "name": "legacy",
                "domain_patterns": [r"old\.local$"],
                "module": "handler",
                "function": "go",
            }
        ],
    )
    draft_path = tmp_path / "draft.json"
    _write(draft_path, {"schema_version": 2, "rules": [_draft_rule("new-rule")]})

    clear_rule_cache()
    assert main(["merge", "--draft", str(draft_path), "--rules", str(rules_path)]) == 0
    out = capsys.readouterr().out
    assert "merged: new-rule" in out
    assert "backup:" in out

    payload = _read(rules_path)
    assert [item["name"] for item in payload["rules"]] == ["legacy", "new-rule"]
    assert payload["schema_version"] == 1
    assert list(tmp_path.glob("rules.json.bak.*"))

    # 草稿 enabled=false：加载器按不可用规则跳过，启用后才参与匹配
    assert [rule.name for rule in load_rules(rules_path)] == ["legacy"]
    assert main(["enable", "--rule", "new-rule", "--rules", str(rules_path)]) == 0
    assert [rule.name for rule in load_rules(rules_path)] == ["legacy", "new-rule"]
    clear_rule_cache()


def test_merge_rejects_duplicate_unless_replace(tmp_path: Path, capsys):
    rules_path = _rules_file(
        tmp_path,
        [
            {
                "name": "draft",
                "schema_version": 1,
                "domain_patterns": [r"old\.local$"],
                "module": "handler",
                "function": "go",
            }
        ],
    )
    draft_path = tmp_path / "draft.json"
    _write(draft_path, {"schema_version": 2, "rules": [_draft_rule("draft")]})

    assert main(["merge", "--draft", str(draft_path), "--rules", str(rules_path)]) == 1
    assert "规则名已存在" in capsys.readouterr().err
    assert _read(rules_path)["rules"][0]["schema_version"] == 1

    assert (
        main(
            [
                "merge",
                "--draft",
                str(draft_path),
                "--rules",
                str(rules_path),
                "--replace",
            ]
        )
        == 0
    )
    payload = _read(rules_path)
    assert len(payload["rules"]) == 1
    assert payload["rules"][0]["schema_version"] == 2


def test_merge_rejects_invalid_draft(tmp_path: Path, capsys):
    rules_path = _rules_file(tmp_path, [])
    draft_path = tmp_path / "draft.json"
    _write(
        draft_path,
        {"schema_version": 2, "rules": [_draft_rule("bad", actions=[{"action": "x"}])]},
    )
    before = rules_path.read_text(encoding="utf-8")

    assert main(["merge", "--draft", str(draft_path), "--rules", str(rules_path)]) == 1
    assert "校验失败" in capsys.readouterr().err
    assert rules_path.read_text(encoding="utf-8") == before


def test_merge_dry_run_does_not_write(tmp_path: Path, capsys):
    rules_path = _rules_file(tmp_path, [])
    draft_path = tmp_path / "draft.json"
    _write(draft_path, {"schema_version": 2, "rules": [_draft_rule("planned")]})
    before = rules_path.read_text(encoding="utf-8")

    assert (
        main(
            [
                "merge",
                "--draft",
                str(draft_path),
                "--rules",
                str(rules_path),
                "--dry-run",
            ]
        )
        == 0
    )
    assert "dry-run: add planned" in capsys.readouterr().out
    assert rules_path.read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------- #
# enable / disable
# --------------------------------------------------------------------------- #


def test_enable_and_disable_toggle_rule(tmp_path: Path, capsys):
    rules_path = tmp_path / "rules.json"
    _write(rules_path, {"schema_version": 2, "rules": [_draft_rule("toggle")]})

    assert main(["enable", "--rule", "toggle", "--rules", str(rules_path)]) == 0
    payload = _read(rules_path)
    assert payload["rules"][0]["enabled"] is True
    assert payload["rules"][0]["metadata"]["status"] == "active"
    assert "enable: toggle -> enabled=True status=active" in capsys.readouterr().out

    assert main(["disable", "--rule", "toggle", "--rules", str(rules_path)]) == 0
    payload = _read(rules_path)
    assert payload["rules"][0]["enabled"] is False
    assert payload["rules"][0]["metadata"]["status"] == "deprecated"


def test_enable_unknown_rule_fails(tmp_path: Path, capsys):
    rules_path = tmp_path / "rules.json"
    _write(rules_path, {"schema_version": 2, "rules": [_draft_rule("toggle")]})

    assert main(["enable", "--rule", "nope", "--rules", str(rules_path)]) == 1
    assert "规则不存在" in capsys.readouterr().err


def test_enable_dry_run_keeps_file(tmp_path: Path, capsys):
    rules_path = tmp_path / "rules.json"
    _write(rules_path, {"schema_version": 2, "rules": [_draft_rule("toggle")]})

    assert (
        main(["enable", "--rule", "toggle", "--rules", str(rules_path), "--dry-run"])
        == 0
    )
    assert "dry-run: enable toggle" in capsys.readouterr().out
    assert _read(rules_path)["rules"][0]["enabled"] is False


# --------------------------------------------------------------------------- #
# trace
# --------------------------------------------------------------------------- #


def _trace_file(base: Path) -> Path:
    directory = base / "20261201"
    directory.mkdir(parents=True)
    path = directory / "shop.example.com-101010-demo.jsonl"
    rows = [
        {"event": "start", "rule": "demo", "host": "shop.example.com", "url": "u", "steps": 2, "schema_version": 2},
        {"event": "step", "id": "a", "action": "click", "result": "ok", "duration_ms": 5},
        {"event": "step", "id": "b", "action": "click", "result": "failed", "duration_ms": 7},
        {"event": "end", "result": "fallback", "duration_ms": 12, "clicks": 1, "error": "locator_not_found"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    (directory / "shop.example.com-101010-demo-failure-b.png").write_bytes(b"png")
    return path


def test_trace_summary_and_json(tmp_path: Path, capsys):
    base = tmp_path / "traces"
    path = _trace_file(base)

    assert main(["trace", "--dir", str(base)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "summary: total=1 ok=0 fallback=1 failed=0 avg_ms=12 files_with_shots=1" in out
    assert "locator_not_found" in out
    assert "failure screenshots:" in out
    assert str(path.parent / "shop.example.com-101010-demo-failure-b.png") in out

    assert main(["trace", "--dir", str(base), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total"] == 1
    assert payload["rows"][0]["rule"] == "demo"
    assert payload["rows"][0]["steps_recorded"] == 2
    assert payload["rows"][0]["declared_steps"] == 2
    assert len(payload["rows"][0]["screenshots"]) == 1


def test_trace_filters_and_missing_dir(tmp_path: Path, capsys):
    base = tmp_path / "traces"
    _trace_file(base)

    assert main(["trace", "--dir", str(base), "--rule", "nomatch"]) == EXIT_ISSUES
    assert main(["trace", "--dir", str(base), "--date", "19990101"]) == EXIT_ISSUES
    assert main(["trace", "--dir", str(tmp_path / "none")]) == EXIT_ISSUES
    assert "error:" in capsys.readouterr().err


def test_cli_requires_subcommand():
    with pytest.raises(SystemExit) as excinfo:
        main([])

    assert excinfo.value.code == EXIT_USAGE
