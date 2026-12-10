"""libs.automation_rule_loader 的单元测试。

测试保持完全 hermetic：所有 load_rules / ensure_example_rules_file 调用均显式传入
tmp_path 下的临时文件路径，不依赖真实 RUNNING_PATH。
"""

from __future__ import annotations

import json
from pathlib import Path

from libs.automation_rule_loader import (
    ensure_example_rules_file,
    load_rules,
)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def test_ensure_example_creates_file_and_parent(tmp_path: Path) -> None:
    """示例文件缺失时创建文件及父目录，且能被 load_rules 解析出 >=1 条可用规则。"""
    rules_file = tmp_path / "automation_rules" / "rules.json"
    assert not rules_file.exists()

    returned = ensure_example_rules_file(rules_file)

    assert returned == rules_file
    assert rules_file.exists()
    assert rules_file.parent.is_dir()

    # 示例内容必须是合法 JSON
    data = _read_json(rules_file)
    assert isinstance(data, dict)
    assert isinstance(data.get("rules"), list)

    rules = load_rules(rules_file)
    assert len(rules) >= 1
    assert all(rule.is_actionable for rule in rules)


def test_ensure_example_is_idempotent(tmp_path: Path) -> None:
    """文件已存在时不覆盖原有内容。"""
    rules_file = tmp_path / "rules.json"
    custom = {"rules": [{"name": "custom", "domain_patterns": ["example.com"]}]}
    rules_file.write_text(json.dumps(custom), encoding="utf-8")

    ensure_example_rules_file(rules_file)

    assert _read_json(rules_file) == custom


def test_load_missing_no_create_returns_empty(tmp_path: Path) -> None:
    """文件缺失且 create_if_missing=False 时返回空列表。"""
    rules_file = tmp_path / "missing.json"
    result = load_rules(rules_file, create_if_missing=False)
    assert result == []
    assert not rules_file.exists()


def test_load_top_level_list_form(tmp_path: Path) -> None:
    """支持顶层为规则列表的形式。"""
    rules_file = tmp_path / "rules.json"
    payload = [
        {"name": "alpha", "domain_patterns": ["a.com"]},
        {"name": "beta", "dom_signatures": ["#login"]},
    ]
    rules_file.write_text(json.dumps(payload), encoding="utf-8")

    rules = load_rules(rules_file)
    names = {rule.name for rule in rules}
    assert names == {"alpha", "beta"}


def test_load_dict_rules_form(tmp_path: Path) -> None:
    """支持 {"rules": [...]} 字典形式。"""
    rules_file = tmp_path / "rules.json"
    payload = {"rules": [{"name": "gamma", "domain_patterns": ["g.com"]}]}
    rules_file.write_text(json.dumps(payload), encoding="utf-8")

    rules = load_rules(rules_file)
    assert len(rules) == 1
    assert rules[0].name == "gamma"


def test_load_skips_invalid_keeps_valid(tmp_path: Path) -> None:
    """跳过无效条目（缺 name / 非 dict / 无 pattern 不可用），保留有效条目。"""
    rules_file = tmp_path / "rules.json"
    payload = {
        "rules": [
            {"name": "valid", "domain_patterns": ["v.com"]},
            {"priority": 1},  # 缺 name -> from_dict 返回 None
            "not-a-dict",  # 非 dict -> from_dict 返回 None
            {"name": "no-patterns"},  # 无 pattern/signature -> 不可用
        ]
    }
    rules_file.write_text(json.dumps(payload), encoding="utf-8")

    rules = load_rules(rules_file)
    assert len(rules) == 1
    assert rules[0].name == "valid"


def test_load_malformed_json_returns_empty(tmp_path: Path) -> None:
    """JSON 解析错误时返回空列表且不抛异常。"""
    rules_file = tmp_path / "rules.json"
    rules_file.write_text("{not valid json", encoding="utf-8")

    result = load_rules(rules_file)
    assert result == []


def test_load_non_list_non_dict_returns_empty(tmp_path: Path) -> None:
    """JSON 既不是列表也不是 {"rules":...} 时返回空列表。"""
    rules_file = tmp_path / "rules.json"
    rules_file.write_text("42", encoding="utf-8")

    result = load_rules(rules_file)
    assert result == []


def test_load_invalid_utf8_returns_empty(tmp_path: Path) -> None:
    """文件含非 UTF-8 字节（如 GBK 误存）时返回空列表且不抛异常。"""
    rules_file = tmp_path / "rules.json"
    rules_file.write_bytes(b"\xff\xfe\x00bad non-utf8")

    result = load_rules(rules_file)
    assert result == []


def test_load_rules_null_returns_empty(tmp_path: Path) -> None:
    """{"rules": null} 结构无法识别，安全降级为空列表。"""
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps({"rules": None}), encoding="utf-8")

    result = load_rules(rules_file)
    assert result == []


def test_load_empty_list_returns_empty(tmp_path: Path) -> None:
    """合法的空列表返回空结果（区别于结构无法识别）。"""
    rules_file = tmp_path / "rules.json"
    rules_file.write_text("[]", encoding="utf-8")

    result = load_rules(rules_file)
    assert result == []
