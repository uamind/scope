"""外部 JSON 自动化规则的热更新加载器（v1 + Action Rules v2）。

从运行目录下的 automation_rules/rules.json 读取规则：文件缺失时按需写入示例
文件；解析支持顶层数组与 {"rules": [...]} 两种形态；文件级 schema_version 决定
缺省版本，条目级 schema_version 可覆盖；v1 与 v2 规则允许混排（计划书 4.1）。

热加载与容错：

- 每次 load_rules() 都重新读盘，不监听文件系统事件、不需要重启（计划书 6.4）；
- 原子读：先 read_text 再 json.loads，捕获 OSError / UnicodeError /
  JSONDecodeError；读坏时回退到本进程内该路径上一份成功快照（last-good），
  并记录 rules_last_good_used；
- 单条规则解析失败、不可用（enabled + name + 至少一个匹配条件）或 v2 规则未过
  静态校验时跳过该条并记录 warning，其余规则照常生效；
- 任何 I/O / JSON / 校验错误都不向调用方抛异常。

公开 API：

    get_rules_dir() -> Path
    get_rules_file_path() -> Path
    ensure_example_rules_file(path: Path | None = None) -> Path
    load_rules(path=None, *, create_if_missing=True) -> list[AutomationRule]
    load_rules_with_report(path=None, *, create_if_missing=True)
        -> tuple[list[AutomationRule], RuleLoadReport]
    cached_rules(path=None) -> list[AutomationRule] | None
    clear_rule_cache() -> None

与计划书 6.2 的一处刻意差异：计划书写「本次解析失败或校验 0 条可用时，返回上一次
成功快照」。本实现只在**读取 / 解析 / 顶层结构失败**时回退 last-good——把文件改成
{"rules": []} 是用户明确的关闭操作，不应被旧快照悄悄覆盖。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from config.configs import (
    AUTOMATION_RULES_DIR_NAME,
    AUTOMATION_RULES_FILE_NAME,
)
from libs.action_rule_models import SCHEMA_VERSION_V1
from libs.action_rule_validator import (
    rule_file_items,
    rule_file_schema_version,
    validate_rule,
)
from libs.automation_models import AutomationRule
from libs.logtools import RUNNING_PATH, logger

__all__ = [
    "RuleLoadReport",
    "cached_rules",
    "clear_rule_cache",
    "ensure_example_rules_file",
    "get_rules_dir",
    "get_rules_file_path",
    "load_rules",
    "load_rules_with_report",
]

# 全新安装时写入的示例规则：均为可用（is_actionable）规则，方便开箱即用。
_EXAMPLE_RULES: dict[str, Any] = {
    "rules": [
        {
            "name": "ecommerce_example",
            "enabled": True,
            "priority": 10,
            "domain_patterns": [r".*\.example-shop\.com$"],
            # 普通主页面元素，直接用字符串
            "dom_signatures": [".cart-button", "#checkout"],
            "module": "handler",
            "function": "ecommerce_process",
            "requires_sms": False,
            "metadata": {"desc": "电商下单页示例规则"},
        },
        {
            "name": "captcha_example",
            "enabled": True,
            "priority": 20,
            "domain_patterns": [r".*\.example-captcha\.com$"],
            # 包含 iframe 元素的混合列表
            "dom_signatures": [
                {
                    "frame_locator": "iframe",
                    "element_locator": "button.el-button--danger:has-text('满')",
                },
                {"frame_locator": "iframe", "element_locator": "#verify-slider"},
                ".fallback-captcha-button",  # 依然可以兼容普通字符串配置
            ],
            "module": "handler",
            "function": "captcha_process",
            "requires_sms": True,
            "metadata": {"desc": "验证码页面及 iframe 示例规则"},
        },
    ]
}

# last-good 快照上限：规则文件通常只有一份，上限只为防止长进程里路径爆炸。
_CACHE_LIMIT = 32
_CACHE_LOCK = threading.Lock()
_LAST_GOOD: dict[str, _Snapshot] = {}


@dataclass(frozen=True)
class RuleLoadReport:
    """一次加载的结果摘要（日志 / CLI / 测试共用，不参与业务判定）。"""

    path: str = ""
    file_version: int = SCHEMA_VERSION_V1
    total: int = 0
    loaded: int = 0
    skipped: int = 0
    last_good: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        """本次是否按磁盘内容成功解析（last-good 回退也算失败）。"""
        return not self.error

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "file_version": self.file_version,
            "total": self.total,
            "loaded": self.loaded,
            "skipped": self.skipped,
            "last_good": self.last_good,
            "error": self.error,
        }


@dataclass(frozen=True)
class _Snapshot:
    """某个路径上一次成功加载的规则（last-good 回退用）。"""

    rules: tuple[AutomationRule, ...]
    file_version: int


# --------------------------------------------------------------------------- #
# 路径
# --------------------------------------------------------------------------- #


def get_rules_dir() -> Path:
    """返回规则目录路径：RUNNING_PATH / automation_rules。"""
    return Path(RUNNING_PATH) / AUTOMATION_RULES_DIR_NAME


def get_rules_file_path() -> Path:
    """返回规则文件路径：<规则目录> / rules.json。"""
    return get_rules_dir() / AUTOMATION_RULES_FILE_NAME


def ensure_example_rules_file(path: Path | None = None) -> Path:
    """规则文件缺失时写入示例文件；已存在则原样返回，绝不覆盖。

    任何 I/O 错误都被捕获并记录 error，仍返回目标路径。
    """
    target = path if path is not None else get_rules_file_path()
    if target.exists():
        return target

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(_EXAMPLE_RULES, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info(f"已创建示例自动化规则文件: {target}")
    except OSError as exc:
        logger.error(f"创建示例自动化规则文件失败: {target} ({exc})")
    return target


# --------------------------------------------------------------------------- #
# last-good 缓存
# --------------------------------------------------------------------------- #


def _cache_key(target: Path) -> str:
    """缓存键：优先绝对路径；解析失败时退回原始路径字符串。"""
    try:
        return str(target.resolve())
    except OSError:
        return str(target)


def _remember(target: Path, rules: list[AutomationRule], file_version: int) -> None:
    """记录一次成功加载；写缓存本身绝不抛异常。"""
    try:
        key = _cache_key(target)
        with _CACHE_LOCK:
            if key not in _LAST_GOOD and len(_LAST_GOOD) >= _CACHE_LIMIT:
                _LAST_GOOD.pop(next(iter(_LAST_GOOD)))
            _LAST_GOOD[key] = _Snapshot(tuple(rules), file_version)
    except Exception as exc:  # noqa: BLE001 - 缓存失败不影响加载结果
        logger.debug(f"记录规则 last-good 快照失败：{exc}")


def _recall(target: Path) -> _Snapshot | None:
    """取该路径上一份成功快照；无快照返回 None。"""
    with _CACHE_LOCK:
        return _LAST_GOOD.get(_cache_key(target))


def cached_rules(path: Path | None = None) -> list[AutomationRule] | None:
    """返回该路径的 last-good 快照副本；从未成功加载过返回 None（诊断/测试用）。"""
    snapshot = _recall(Path(path) if path is not None else get_rules_file_path())
    if snapshot is None:
        return None
    return list(snapshot.rules)


def clear_rule_cache() -> None:
    """清空 last-good 缓存（测试隔离与手工排障用）。"""
    with _CACHE_LOCK:
        _LAST_GOOD.clear()


# --------------------------------------------------------------------------- #
# 加载
# --------------------------------------------------------------------------- #


def _fallback(
    target: Path,
    report: RuleLoadReport,
    error: str,
) -> tuple[list[AutomationRule], RuleLoadReport]:
    """读取/解析失败：记录 error，必要时回退 last-good。"""
    logger.error(f"读取/解析自动化规则文件失败: {target} ({error})")
    snapshot = _recall(target)
    if snapshot is None:
        return [], replace(report, error=error)
    logger.warning(
        f"rules_last_good_used path={target} rules={len(snapshot.rules)} "
        f"error={error}"
    )
    return (
        list(snapshot.rules),
        replace(
            report,
            file_version=snapshot.file_version,
            total=len(snapshot.rules),
            loaded=len(snapshot.rules),
            last_good=True,
            error=error,
        ),
    )


def _skip_invalid(index: int, item: Any, reason: str) -> None:
    """跳过条目时统一记一条 warning（保持既有日志口径）。"""
    snippet = repr(item)
    if len(snippet) > 80:
        snippet = snippet[:80] + "..."
    logger.warning(f"跳过无效自动化规则条目 [index={index}] {reason}: {snippet}")


def load_rules_with_report(
    path: Path | None = None,
    *,
    create_if_missing: bool = True,
) -> tuple[list[AutomationRule], RuleLoadReport]:
    """加载并校验外部 JSON 规则，同时返回加载报告。

    - path 为空时使用 get_rules_file_path()
    - 文件缺失且 create_if_missing=True 时先写入示例文件再加载；
      缺失且 create_if_missing=False 时返回 ([], report(error="file_missing"))
    - 容忍顶层 list 或 {"rules": [...]} 字典；其它结构按解析失败回退 last-good
    - 逐条经 AutomationRule.from_dict(item, default_schema_version=file_version)
      解析；无效或不可用条目跳过并记 warning
    - v2 规则额外过静态校验（libs.action_rule_validator），有 error 时跳过该条；
      v1 规则保持历史宽容语义
    - 读取 / 解码 / JSON / 结构失败时回退 last-good，绝不抛异常
    """
    target = path if path is not None else get_rules_file_path()
    report = RuleLoadReport(path=str(target))

    if not target.exists():
        if create_if_missing:
            ensure_example_rules_file(target)
        if not target.exists():
            logger.debug(f"自动化规则文件不存在: {target}")
            return [], replace(report, error="file_missing")

    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return _fallback(target, report, f"read_failed: {exc}")

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _fallback(target, report, f"json_invalid: {exc}")
    except (RecursionError, TypeError) as exc:
        return _fallback(target, report, f"json_invalid: {exc}")

    items = rule_file_items(parsed)
    if items is None:
        return _fallback(target, report, "top_level_invalid")

    file_version = rule_file_schema_version(parsed)
    report = replace(report, file_version=file_version, total=len(items))

    rules: list[AutomationRule] = []
    skipped = 0
    for index, item in enumerate(items):
        rule = AutomationRule.from_dict(item, default_schema_version=file_version)
        if rule is None:
            skipped += 1
            _skip_invalid(index, item, "无法解析（缺 name 或非对象）")
            continue
        if not rule.is_actionable:
            skipped += 1
            logger.warning(f"跳过不可用自动化规则（无匹配条件）: name={rule.name!r}")
            continue
        if rule.is_v2:
            try:
                rule_report = validate_rule(
                    item, file_version=file_version, index=index + 1
                )
                codes = ",".join(rule_report.error_codes)
                valid = rule_report.ok
            except Exception as exc:  # noqa: BLE001 - 校验器异常不得阻断加载
                logger.debug(f"校验 v2 规则 {rule.name!r} 时异常，按通过处理：{exc}")
                codes = ""
                valid = True
            if not valid:
                skipped += 1
                logger.warning(
                    f"跳过未通过静态校验的 v2 规则 name={rule.name!r} codes={codes}"
                )
                continue
        rules.append(rule)

    _remember(target, rules, file_version)
    report = replace(report, loaded=len(rules), skipped=skipped)
    if skipped:
        logger.info(
            f"自动化规则加载完成 path={target} v{file_version} "
            f"loaded={len(rules)} skipped={skipped}"
        )
    return rules, report


def load_rules(
    path: Path | None = None,
    *,
    create_if_missing: bool = True,
) -> list[AutomationRule]:
    """加载并校验外部 JSON 规则，返回可用规则列表（失败时回退 last-good）。"""
    rules, _report = load_rules_with_report(path, create_if_missing=create_if_missing)
    return rules
