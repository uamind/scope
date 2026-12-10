"""Action Rules v2 加载器测试（计划书 10.2 节 test_action_rule_loader_v2.py）。

覆盖：v1/v2 混排、文件级版本、坏 JSON last-good、空规则列表、坏条目跳过、
并发读、缓存清理。所有文件都在 tmp_path，绝不写仓库运行目录。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from libs.automation_rule_loader import (
    RuleLoadReport,
    cached_rules,
    clear_rule_cache,
    ensure_example_rules_file,
    load_rules,
    load_rules_with_report,
)


@pytest.fixture(autouse=True)
def _isolate_cache():
    clear_rule_cache()
    yield
    clear_rule_cache()


def _v2_rule(name="v2", **overrides):
    payload = {
        "name": name,
        "schema_version": 2,
        "match": {"domain_patterns": [r"fixture\.local$"], "dom_signatures": ["#go"]},
        "actions": [
            {"action": "click", "target": {"locator": "#go", "fallbacks": ["#alt"]}},
            {"action": "wait_for", "target": {"locator": "#done"}},
        ],
        "metadata": {"author": "qa", "status": "active"},
    }
    payload.update(overrides)
    return payload


def _v1_rule(name="v1"):
    return {
        "name": name,
        "schema_version": 1,
        "domain_patterns": [r"legacy\.local$"],
        "dom_signatures": ["button:has-text('满')"],
        "module": "handler",
        "function": "go",
    }


def _write(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# 混排与版本
# --------------------------------------------------------------------------- #


def test_mixed_v1_v2_rules_load(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(
        path,
        {
            "schema_version": 2,
            "rules": [_v2_rule(), _v1_rule()],
        },
    )

    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["v2", "v1"]
    assert rules[0].is_v2 is True and rules[0].has_actions is True
    assert rules[1].is_v2 is False and rules[1].has_handler is True
    assert isinstance(report, RuleLoadReport)
    assert report.file_version == 2
    assert (report.total, report.loaded, report.skipped) == (2, 2, 0)
    assert report.last_good is False
    assert report.ok is True


def test_file_level_version_applies_to_omitted_rule_version(tmp_path: Path):
    path = tmp_path / "rules.json"
    payload = _v2_rule()
    payload.pop("schema_version")
    _write(path, {"schema_version": 2, "rules": [payload]})

    rules = load_rules(path)

    assert len(rules) == 1
    assert rules[0].schema_version == 2
    assert rules[0].min_score == 60


def test_top_level_list_is_supported(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, [_v1_rule("a"), _v1_rule("b")])

    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["a", "b"]
    assert report.file_version == 1


# --------------------------------------------------------------------------- #
# 坏条目与坏文件
# --------------------------------------------------------------------------- #


def test_invalid_entries_are_skipped_but_valid_kept(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(
        path,
        {
            "schema_version": 2,
            "rules": [
                _v2_rule("good"),
                "not-a-dict",
                {"priority": 1},
                {"name": "no-condition"},
                _v2_rule("invalid-step", actions=[{"action": "teleport"}]),
                _v1_rule("legacy-kept"),
            ],
        },
    )

    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["good", "legacy-kept"]
    assert report.total == 6
    assert report.loaded == 2
    assert report.skipped == 4


def test_bad_json_uses_last_good_snapshot(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v2_rule("first")]})
    assert [rule.name for rule in load_rules(path)] == ["first"]

    path.write_text("{ broken json", encoding="utf-8")
    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["first"]
    assert report.last_good is True
    assert report.loaded == 1
    assert "json_invalid" in report.error
    assert [rule.name for rule in cached_rules(path)] == ["first"]


def test_empty_rules_list_is_respected(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v2_rule("first")]})
    load_rules(path)

    _write(path, {"rules": []})
    rules, report = load_rules_with_report(path)

    assert rules == []
    assert report.ok is True
    assert report.last_good is False
    assert report.loaded == 0


def test_missing_file_without_create_returns_empty(tmp_path: Path):
    path = tmp_path / "missing.json"

    rules, report = load_rules_with_report(path, create_if_missing=False)

    assert rules == []
    assert report.error == "file_missing"
    assert not path.exists()


def test_missing_file_with_create_writes_example(tmp_path: Path):
    path = tmp_path / "automation_rules" / "rules.json"

    rules = load_rules(path)

    assert path.exists()
    assert len(rules) == 2
    assert all(not rule.is_v2 for rule in rules)


def test_ensure_example_does_not_overwrite(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v1_rule("custom")]})

    assert ensure_example_rules_file(path) == path
    assert [rule.name for rule in load_rules(path)] == ["custom"]


def test_invalid_utf8_falls_back_without_raising(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v2_rule("first")]})
    load_rules(path)

    path.write_bytes(b"\xff\xfe\x00bad")

    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["first"]
    assert report.last_good is True
    assert "read_failed" in report.error


def test_non_object_top_level_uses_last_good(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v2_rule("first")]})
    load_rules(path)
    _write(path, 42)

    rules, report = load_rules_with_report(path)

    assert [rule.name for rule in rules] == ["first"]
    assert report.last_good is True
    assert report.error == "top_level_invalid"


# --------------------------------------------------------------------------- #
# 并发与缓存
# --------------------------------------------------------------------------- #


def test_concurrent_reads_are_safe(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"schema_version": 2, "rules": [_v2_rule("one"), _v1_rule("two")]})
    results: list[list[str]] = []
    errors: list[BaseException] = []

    def reader():
        try:
            results.append([rule.name for rule in load_rules(path)])
        except BaseException as exc:  # noqa: BLE001 - 测试收集所有异常
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert results == [["one", "two"]] * 8


def test_cache_is_cleared_and_copies_returned(tmp_path: Path):
    path = tmp_path / "rules.json"
    _write(path, {"rules": [_v2_rule("one")]})
    load_rules(path)

    snapshot = cached_rules(path)
    assert snapshot is not None
    snapshot.append("sentinel")  # 修改副本不影响缓存

    assert [rule.name for rule in cached_rules(path) or []] == ["one"]

    clear_rule_cache()
    assert cached_rules(path) is None
