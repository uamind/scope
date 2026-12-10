"""Action Rules 命令行入口（M1：validate / list）。

用法：
    uv run python -m libs.action_rule_cli validate [--json] [--strict] [path]
    uv run python -m libs.action_rule_cli list [--json] [path]

退出码：
    0  通过（validate：0 error；list：文件读取与结构正常）
    1  有 error（validate --strict 时 warning 也算失败；list 读取/结构错误）
    2  参数错误（argparse 处理）

子命令（计划书 7.3 节）：validate / list 只读；explain 只解析 target（--url 时
做只读定位，不点击）；draft 从录制产物生成 v2 草稿；merge / enable / disable
写规则文件（校验通过 + 备份 + 原子替换）；trace 汇总 JSONL trace 与失败截图。
退出码 3 表示运行时不可用（explain --url 打不开浏览器）。

设计约束：
- 只依赖 libs.action_rule_validator 与 libs.automation_models，不 import 规则
  加载器（它会拉起 config/logtools 与运行目录），保证 CLI 冷启动快、无 GUI
  依赖、可在 CI 与无浏览器环境跑；
- main(argv) 返回退出码而不是直接 sys.exit，测试可以直接调用并捕获 stdout/stderr；
- list 用 AutomationRule.from_dict(item, default_schema_version=file_version)
  解析每条规则，与加载器同口径（计划书 4.1 节：文件级 schema_version 生效）；
- validate 报告与 skill 脚本同格式/同错误码，两者可以互换使用。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from libs.action_rule_locator import parse_locator
from libs.action_rule_models import SCHEMA_VERSION_V2
from libs.action_rule_validator import (
    ValidationReport,
    rule_file_items,
    rule_file_schema_version,
    validate_file,
    validate_payload,
    validate_rule,
)
from libs.automation_models import AutomationRule

__all__ = [
    "DEFAULT_RULES_PATH",
    "EXIT_ISSUES",
    "EXIT_OK",
    "EXIT_USAGE",
    "RuleSummary",
    "build_parser",
    "main",
]

#: 默认规则文件（相对当前工作目录，即仓库/运行目录根）。
DEFAULT_RULES_PATH = "automation_rules/rules.json"

EXIT_OK = 0
EXIT_ISSUES = 1
EXIT_USAGE = 2

# list 表格列与对齐方式（数字列右对齐，文本列左对齐）。
_TABLE_HEADERS: tuple[str, ...] = (
    "#",
    "NAME",
    "VER",
    "EN",
    "PRI",
    "STEPS",
    "MIN",
    "ERR",
    "STATUS",
    "AUTHOR",
)
_TABLE_RIGHT_ALIGNED: frozenset[int] = frozenset({0, 2, 4, 5, 6, 7})


@dataclass(frozen=True)
class RuleSummary:
    """list 命令的单条规则摘要（也用于 --json 输出）。"""

    index: int
    name: str
    schema_version: int
    enabled: bool
    priority: int
    steps: int
    min_score: int
    status: str
    author: str
    errors: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "schema_version": self.schema_version,
            "enabled": self.enabled,
            "priority": self.priority,
            "steps": self.steps,
            "min_score": self.min_score,
            "status": self.status,
            "author": self.author,
            "errors": self.errors,
        }


# --------------------------------------------------------------------------- #
# 读取与汇总
# --------------------------------------------------------------------------- #


def _load_payload(path: Path) -> tuple[Any | None, str]:
    """读取并解析规则文件，返回 (payload, 错误消息)；成功时错误消息为空串。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return None, f"读取失败：{exc}"
    try:
        return json.loads(text), ""
    except json.JSONDecodeError as exc:
        return None, f"JSON 解析失败：{exc}"
    except RecursionError:
        return None, "JSON 解析失败：嵌套层级过深"


def _summarise(items: Sequence[Any], file_version: int) -> list[RuleSummary]:
    """把原始规则数组转成摘要列表；解析失败或无效条目也要占一行。"""
    summaries: list[RuleSummary] = []
    for index, item in enumerate(items, 1):
        error_count = len(validate_rule(item, file_version=file_version, index=index).errors)
        rule = AutomationRule.from_dict(item, default_schema_version=file_version)
        if rule is None:
            summaries.append(
                RuleSummary(
                    index=index,
                    name=f"<invalid:{index}>",
                    schema_version=file_version,
                    enabled=False,
                    priority=0,
                    steps=0,
                    min_score=0,
                    status="",
                    author="",
                    errors=error_count,
                )
            )
            continue
        summaries.append(
            RuleSummary(
                index=index,
                name=rule.name,
                schema_version=rule.schema_version,
                enabled=rule.enabled,
                priority=rule.priority,
                steps=len(rule.flat_steps()),
                min_score=rule.min_score,
                status=rule.status,
                author=rule.author,
                errors=error_count,
            )
        )
    return summaries


# --------------------------------------------------------------------------- #
# 文本渲染
# --------------------------------------------------------------------------- #


def _display_width(text: str) -> int:
    """按东亚宽字符占 2 列估算显示宽度，保证含中文的表格对齐。"""
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _pad_cell(text: str, width: int, *, right: bool) -> str:
    padding = " " * max(0, width - _display_width(text))
    return padding + text if right else text + padding


def _render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    right_aligned: frozenset[int] = frozenset(),
) -> str:
    """渲染等宽文本表格；列宽按显示宽度计算，行尾空白裁掉。"""
    all_rows = [tuple(headers), *(tuple(row) for row in rows)]
    widths = [
        max(_display_width(row[index]) for row in all_rows)
        for index in range(len(headers))
    ]
    lines: list[str] = []
    for row in all_rows:
        cells = [
            _pad_cell(cell, widths[index], right=index in right_aligned)
            for index, cell in enumerate(row)
        ]
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines)


def _summary_rows(summaries: Sequence[RuleSummary]) -> list[tuple[str, ...]]:
    return [
        (
            str(summary.index),
            summary.name,
            str(summary.schema_version),
            "on" if summary.enabled else "off",
            str(summary.priority),
            str(summary.steps),
            str(summary.min_score),
            str(summary.errors),
            summary.status or "-",
            summary.author or "-",
        )
        for summary in summaries
    ]


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #


def _cmd_validate(args: argparse.Namespace) -> int:
    """静态校验规则文件；返回 0/1。"""
    report: ValidationReport = validate_file(Path(args.path).expanduser())
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.render(quiet=args.quiet, strict=args.strict))
    return EXIT_ISSUES if report.should_fail(strict=args.strict) else EXIT_OK


def _cmd_list(args: argparse.Namespace) -> int:
    """列出规则与状态；文件读取/结构错误返回 1，其余恒 0。"""
    path = Path(args.path).expanduser()
    payload, error = _load_payload(path)
    if error:
        print(f"error: {path}: {error}", file=sys.stderr)
        return EXIT_ISSUES
    items = rule_file_items(payload)
    if items is None:
        print(f"error: {path}: 顶层需要规则数组或带 rules 的对象", file=sys.stderr)
        return EXIT_ISSUES

    file_version = rule_file_schema_version(payload)
    summaries = _summarise(items, file_version)
    v1 = sum(1 for item in summaries if item.schema_version < SCHEMA_VERSION_V2)
    v2 = len(summaries) - v1

    if args.json:
        print(
            json.dumps(
                {
                    "file": str(path),
                    "schema_version": file_version,
                    "rules_total": len(summaries),
                    "rules_v1": v1,
                    "rules_v2": v2,
                    "rules": [item.as_dict() for item in summaries],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return EXIT_OK

    # 文件级校验摘要：暴露没有归属规则的错误（如文件级 schema_version 非法）。
    file_report = validate_payload(payload, path=str(path))
    print(f"file: {path}")
    print(f"schema_version: {file_version}")
    print(f"rules: {len(summaries)} (v1={v1}, v2={v2})")
    print(
        f"validate: {len(file_report.errors)} error(s), "
        f"{len(file_report.warnings)} warning(s)"
    )
    print()
    print(
        _render_table(
            _TABLE_HEADERS,
            _summary_rows(summaries),
            right_aligned=_TABLE_RIGHT_ALIGNED,
        )
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# 规则文件读写（draft / merge / enable / disable 共用）
# --------------------------------------------------------------------------- #

DEFAULT_DRAFTS_DIR = "automation_rules/drafts"
DEFAULT_TRACES_DIR = "automation_rules/traces"
_BACKUP_KEEP = 5


@dataclass(frozen=True)
class RuleDocument:
    """已解析的规则文件：保留原始形态（顶层对象或数组）与规则条目。"""

    path: Path
    payload: Any
    items: list[Any]
    file_version: int

    @property
    def is_mapping(self) -> bool:
        return isinstance(self.payload, dict)

    def names(self) -> list[str]:
        return [_rule_name(item, index) for index, item in enumerate(self.items, 1)]


def _rule_name(item: Any, index: int) -> str:
    """规则名；缺 name 的条目用 <rule-{index}> 占位（与校验器口径一致）。"""
    if isinstance(item, dict):
        name = item.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return f"<rule-{index}>"


def _read_rule_document(path: Path) -> tuple[RuleDocument | None, str]:
    """读取规则文件并解析顶层结构；失败返回 (None, 错误消息)。"""
    payload, error = _load_payload(path)
    if error:
        return None, error
    items = rule_file_items(payload)
    if items is None:
        return None, "顶层需要规则数组或带 rules 的对象"
    return (
        RuleDocument(
            path=path,
            payload=payload,
            items=list(items),
            file_version=rule_file_schema_version(payload),
        ),
        "",
    )


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _write_json_atomic(path: Path, payload: Any) -> None:
    """原子写：同目录临时文件 + fsync + os.replace（计划书 6.2 节）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(_dump_json(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _backup_rules_file(path: Path, *, keep: int = _BACKUP_KEEP) -> Path | None:
    """复制一份 rules.json.bak.<ts> 备份，并只保留最近 keep 份。"""
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    backup = path.with_name(f"{path.name}.bak.{stamp}")
    index = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak.{stamp}-{index}")
        index += 1
    shutil.copy2(path, backup)
    backups = sorted(path.parent.glob(f"{path.name}.bak.*"))
    for stale in backups[:-keep] if keep > 0 else backups:
        try:
            stale.unlink()
        except OSError:
            pass
    return backup


def _payload_with_items(
    document: RuleDocument, items: list[Any], *, min_version: int = 1
) -> Any:
    """把新的规则数组写回原文档形态（对象保留其它顶层键与文件级版本）。"""
    if document.is_mapping:
        payload = dict(document.payload)
        payload["rules"] = items
        payload["schema_version"] = max(document.file_version, min_version)
        return payload
    return items


def _write_with_backup(path: Path, payload: Any, *, dry_run: bool) -> Path | None:
    """备份 + 原子写；dry_run 时只返回 None。"""
    if dry_run:
        return None
    backup = _backup_rules_file(path)
    _write_json_atomic(path, payload)
    return backup


def _report_issues(report: ValidationReport, *, limit: int = 8) -> str:
    """渲染问题列表：error 在前（阻断原因优先展示），warning 在后。"""
    ordered = sorted(report.issues, key=lambda issue: not issue.is_error)
    lines = [issue.render() for issue in ordered[:limit]]
    if len(ordered) > limit:
        lines.append(f"  ... 另有 {len(ordered) - limit} 条")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# draft：从录制产物生成 v2 草稿
# --------------------------------------------------------------------------- #


def _slug(value: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+", "_", value).strip("_")
    return safe or "draft"


def _load_recording_snapshot(recording: Path) -> tuple[dict[str, Any] | None, str]:
    """读取录制目录里的 dom_summary.json（缺失时退回 dom_snapshot.json）。"""
    for name in ("dom_summary.json", "dom_snapshot.json"):
        candidate = recording / name
        if not candidate.exists():
            continue
        payload, error = _load_payload(candidate)
        if error:
            return None, f"{candidate.name}: {error}"
        if isinstance(payload, dict):
            return payload, ""
        return None, f"{candidate.name}: 需要 JSON 对象"
    return None, f"目录中没有 dom_summary.json / dom_snapshot.json：{recording}"


def _cmd_draft(args: argparse.Namespace) -> int:
    """从录制产物生成 Action Rules v2 草稿（enabled=false、actions=[]）。"""
    from libs.automation_recorder import (
        AUTOMATION_RECORDING_AI_CONTEXT_NAME,
        build_ai_context,
        build_candidate_rule,
    )

    recording = Path(args.recording).expanduser()
    if not recording.is_dir():
        print(f"error: 录制目录不存在：{recording}", file=sys.stderr)
        return EXIT_ISSUES

    snapshot, error = _load_recording_snapshot(recording)
    if snapshot is None:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ISSUES

    context_path = recording / AUTOMATION_RECORDING_AI_CONTEXT_NAME
    context: Any = None
    if context_path.exists():
        context, context_error = _load_payload(context_path)
        if context_error:
            print(f"warning: 复用 {context_path} 失败：{context_error}", file=sys.stderr)
            context = None
    if not isinstance(context, dict):
        context = build_ai_context(snapshot)

    rule = build_candidate_rule(snapshot)
    if args.name:
        rule["name"] = _slug(args.name)
    out_path = (
        Path(args.out).expanduser()
        if args.out
        else Path(DEFAULT_DRAFTS_DIR) / f"{_slug(rule['name'])}.json"
    )
    context_out = out_path.with_name(f"{out_path.stem}.ai_context.json")
    rule["metadata"]["source"] = f"recording:{recording}"
    rule["metadata"]["ai_context"] = str(context_out)

    payload = {"schema_version": 2, "rules": [rule]}
    report = validate_payload(payload, path=str(out_path))

    if args.dry_run:
        print(_dump_json(payload), end="")
    else:
        try:
            _write_json_atomic(out_path, payload)
            _write_json_atomic(context_out, context)
        except OSError as exc:
            print(f"error: 写入草稿失败：{exc}", file=sys.stderr)
            return EXIT_ISSUES

    if args.json:
        print(
            _dump_json(
                {
                    "draft": str(out_path),
                    "ai_context": str(context_out),
                    "rule": rule["name"],
                    "candidates": len(context.get("candidates") or []),
                    "suggested_actions": len(context.get("suggested_actions") or []),
                    "warnings": context.get("warnings") or [],
                    "validation": report.as_dict(),
                }
            ),
            end="",
        )
    else:
        print(f"draft: {out_path}")
        print(f"ai_context: {context_out}")
        print(
            f"rule: {rule['name']} candidates={len(context.get('candidates') or [])} "
            f"suggested_actions={len(context.get('suggested_actions') or [])}"
        )
        for warning in context.get("warnings") or []:
            print(f"  warning: {warning}")
        print(
            f"validate: {len(report.errors)} error(s), "
            f"{len(report.warnings)} warning(s)"
        )
        if report.issues:
            print(_report_issues(report))
        if report.ok:
            print(f"next: 补全 actions 后运行 validate {out_path}")

    return EXIT_OK if report.ok else EXIT_ISSUES


def _commit_with_validation(
    path: Path, payload: Any
) -> tuple[bool, ValidationReport, Path | None]:
    """把 payload 写到临时文件 -> 校验临时文件 -> 备份 -> 原子替换。

    返回 (是否写入, 校验报告, 备份路径)。校验有 error 时不替换原文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(_dump_json(payload), encoding="utf-8")
        report = validate_file(tmp)
        if not report.ok:
            return False, report, None
        backup = _backup_rules_file(path)
        os.replace(tmp, path)
        return True, report, backup
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# merge：草稿并入正式规则文件
# --------------------------------------------------------------------------- #


def _cmd_merge(args: argparse.Namespace) -> int:
    """把草稿并入 rules.json：查重 -> 校验 -> 备份 -> 原子替换。"""
    draft_path = Path(args.draft).expanduser()
    rules_path = Path(args.rules).expanduser() if args.rules else Path(DEFAULT_RULES_PATH)

    draft_payload, error = _load_payload(draft_path)
    if error:
        print(f"error: {draft_path}: {error}", file=sys.stderr)
        return EXIT_ISSUES
    draft_items = rule_file_items(draft_payload)
    if draft_items is None:
        print(f"error: {draft_path}: 顶层需要规则数组或带 rules 的对象", file=sys.stderr)
        return EXIT_ISSUES
    draft_version = rule_file_schema_version(draft_payload)

    target, error = _read_rule_document(rules_path)
    if target is None:
        if rules_path.exists():
            print(f"error: {rules_path}: {error}", file=sys.stderr)
            return EXIT_ISSUES
        target = RuleDocument(
            path=rules_path,
            payload={"schema_version": draft_version, "rules": []},
            items=[],
            file_version=draft_version,
        )

    draft_names = [_rule_name(item, index) for index, item in enumerate(draft_items, 1)]
    existing = {name: index for index, name in enumerate(target.names())}
    conflicts = [name for name in draft_names if name in existing]
    if conflicts and not args.replace:
        print(
            "error: 规则名已存在（如确认覆盖请加 --replace）：" + ", ".join(conflicts),
            file=sys.stderr,
        )
        return EXIT_ISSUES

    merged_items = list(target.items)
    for name, item in zip(draft_names, draft_items):
        if name in existing:
            merged_items[existing[name]] = item
        else:
            merged_items.append(item)
    # 文件级 schema_version 保持不变：提升它会把既有 v1 规则按 v2 重新解释
    # （例如 v1 遗留的 :has-text 签名会从 W003 变成 E006，计划书 4.1/4.9）。
    payload = _payload_with_items(
        target, merged_items, min_version=target.file_version
    )

    if args.dry_run:
        report = validate_payload(payload, path=str(rules_path))
        action = "replace" if conflicts else "add"
        print(
            f"dry-run: {action} {', '.join(draft_names)} -> {rules_path} "
            f"(rules {len(target.items)} -> {len(merged_items)})"
        )
        print(
            f"validate: {len(report.errors)} error(s), "
            f"{len(report.warnings)} warning(s)"
        )
        if report.issues:
            print(_report_issues(report))
        return EXIT_OK if report.ok else EXIT_ISSUES

    written, report, backup = _commit_with_validation(rules_path, payload)
    if not written:
        print(f"error: 合并后校验失败，未写入 {rules_path}", file=sys.stderr)
        print(_report_issues(report), file=sys.stderr)
        return EXIT_ISSUES

    print(
        f"merged: {', '.join(draft_names)} -> {rules_path} "
        f"(rules {len(target.items)} -> {len(merged_items)})"
    )
    if backup is not None:
        print(f"backup: {backup}")
    print(
        f"validate: {len(report.errors)} error(s), "
        f"{len(report.warnings)} warning(s)"
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# enable / disable
# --------------------------------------------------------------------------- #


def _set_rule_enabled(args: argparse.Namespace, *, enabled: bool) -> int:
    """切换单条规则的 enabled 与 metadata.status（备份 + 原子写）。"""
    rules_path = Path(args.rules).expanduser() if args.rules else Path(DEFAULT_RULES_PATH)
    document, error = _read_rule_document(rules_path)
    if document is None:
        print(f"error: {rules_path}: {error}", file=sys.stderr)
        return EXIT_ISSUES

    names = document.names()
    if args.rule not in names:
        print(
            f"error: 规则不存在：{args.rule}（可选：{', '.join(names) or '无'}）",
            file=sys.stderr,
        )
        return EXIT_ISSUES

    items: list[Any] = []
    for index, item in enumerate(document.items):
        if names[index] != args.rule or not isinstance(item, dict):
            items.append(item)
            continue
        updated = dict(item)
        updated["enabled"] = enabled
        metadata = updated.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        metadata["status"] = "active" if enabled else "deprecated"
        updated["metadata"] = metadata
        items.append(updated)

    payload = _payload_with_items(document, items)
    report = validate_payload(payload, path=str(rules_path))
    action = "enable" if enabled else "disable"
    if args.dry_run:
        print(
            f"dry-run: {action} {args.rule} (enabled={enabled}) "
            f"validate: {len(report.errors)} error(s)"
        )
        return EXIT_OK if report.ok or not enabled else EXIT_ISSUES
    if enabled and report.errors:
        print(
            f"error: 启用 {args.rule} 会引入校验错误，已中止（可用 --dry-run 查看）",
            file=sys.stderr,
        )
        print(_report_issues(report), file=sys.stderr)
        return EXIT_ISSUES
    if not enabled and report.errors:
        print(
            f"warning: 文件仍有 {len(report.errors)} 个 error，disable 为回滚操作，继续写入",
            file=sys.stderr,
        )

    try:
        backup = _write_with_backup(rules_path, payload, dry_run=False)
    except OSError as exc:
        print(f"error: 写入失败：{exc}", file=sys.stderr)
        return EXIT_ISSUES
    status = "active" if enabled else "deprecated"
    print(f"{action}: {args.rule} -> enabled={enabled} status={status}")
    if backup is not None:
        print(f"backup: {backup}")
    return EXIT_OK


def _cmd_enable(args: argparse.Namespace) -> int:
    return _set_rule_enabled(args, enabled=True)


def _cmd_disable(args: argparse.Namespace) -> int:
    return _set_rule_enabled(args, enabled=False)


# --------------------------------------------------------------------------- #
# explain：只解析 target、打印 locator/bbox/frame，不点击
# --------------------------------------------------------------------------- #


def _frame_text(frame: Any) -> str:
    """target.frame 的展示文本（主文档为空串）。"""
    if frame is None:
        return ""
    url_contains = getattr(frame, "url_contains", "") or ""
    if url_contains:
        return f"url_contains={url_contains}"
    index = getattr(frame, "index", None)
    return f"index={index}" if index is not None else ""


def _locator_parsed(raw: str) -> dict[str, Any]:
    """用 T3 的 parse_locator 解析一个 locator（不触碰页面）。"""
    spec = parse_locator(raw)
    data = spec.as_dict()
    data["selector"] = spec.selector
    data["raw"] = raw
    return data


def _target_explain(target: Any) -> dict[str, Any] | None:
    if target is None:
        return None
    locators = [
        {"raw": raw, "parsed": _locator_parsed(raw)} for raw in target.locators
    ]
    return {
        "locator": target.locator,
        "fallbacks": list(target.fallbacks),
        "frame": _frame_text(target.frame),
        "nth": target.nth,
        "timeout_ms": target.timeout_ms,
        "require_visible": target.require_visible,
        "scroll_into_view": target.scroll_into_view,
        "locators": locators,
    }


def _condition_text(condition: Any) -> str:
    if condition is None:
        return ""
    target = _target_explain(condition.target)
    if target is not None:
        return f"target={target['locator']}"
    for key in ("text_contains", "url_contains", "title_contains"):
        value = getattr(condition, key, "")
        if value:
            return f"{key}={value}"
    return ""


def _explain_rule(rule: AutomationRule) -> dict[str, Any]:
    """把一条规则展开成可打印/可序列化的解析结果（只解析，不点击）。"""
    steps: list[dict[str, Any]] = []
    for index, step in enumerate(rule.flat_steps(), 1):
        steps.append(
            {
                "index": index,
                "id": step.id,
                "action": step.action,
                "optional": step.optional,
                "retry": step.retry,
                "timeout_ms": step.timeout_ms,
                "on_error": step.on_error,
                "target": _target_explain(step.target),
                "condition": _condition_text(step.condition),
            }
        )
    match = rule.match
    return {
        "name": rule.name,
        "schema_version": rule.schema_version,
        "enabled": rule.enabled,
        "priority": rule.priority,
        "min_score": rule.min_score,
        "match": {
            "domain_patterns": len(match.domain_patterns),
            "url_patterns": len(match.url_patterns),
            "title_patterns": len(match.title_patterns),
            "frame_urls": len(match.frame_urls),
            "dom_signatures": len(match.dom_signatures),
            "text_any": len(match.text_any),
        },
        "steps": steps,
    }


def _print_rule_explain(entry: dict[str, Any]) -> None:
    state = "on" if entry["enabled"] else "off"
    print(
        f"rule: {entry['name']} (v{entry['schema_version']}, enabled={state}, "
        f"priority={entry['priority']}, min_score={entry['min_score']})"
    )
    match = entry["match"]
    print(
        "  match: "
        f"domain={match['domain_patterns']} url={match['url_patterns']} "
        f"title={match['title_patterns']} frame={match['frame_urls']} "
        f"dom={match['dom_signatures']} text={match['text_any']}"
    )
    for step in entry["steps"]:
        print(f"  [{step['index']}] {step['id'] or '-'} {step['action']}")
        if step["condition"]:
            print(f"      condition: {step['condition']}")
        target = step["target"]
        if target is None:
            continue
        print(f"      locator: {target['locator']}")
        for locator in target["locators"]:
            parsed = locator["parsed"]
            detail = parsed.get("selector") or parsed.get("name") or ""
            note = parsed.get("error") or parsed.get("warning") or ""
            suffix = f" | {note}" if note else ""
            selector = f" selector={detail}" if detail else ""
            print(
                f"        - {locator['raw']} -> kind={parsed['kind']}"
                f"{selector}{suffix}"
            )
        if target["fallbacks"]:
            print(f"      fallbacks: {', '.join(target['fallbacks'])}")
        extras = [
            f"frame={target['frame']}" if target["frame"] else "",
            f"nth={target['nth']}",
            f"timeout={target['timeout_ms']}",
        ]
        print("      " + "  ".join(item for item in extras if item))


async def _explain_live(rule: AutomationRule, url: str) -> list[dict[str, Any]]:
    """打开页面并定位每个 target（只解析、不点击），返回 bbox/frame 结果。"""
    from libs.action_rule_locator import locate_target
    from libs.browser_driver import LaunchOptions, open_session

    driver = await open_session(LaunchOptions(target_url=url))
    try:
        context = await driver.new_context()
        page = await context.new_page()
        await page.navigate(url, wait_until="domcontentloaded")
        results: list[dict[str, Any]] = []
        for index, step in enumerate(rule.flat_steps(), 1):
            if step.target is None:
                continue
            located = await locate_target(page, step.target, timeout_ms=3000)
            payload = located.as_dict()
            payload["index"] = index
            payload["id"] = step.id
            payload["action"] = step.action
            if located.match is not None:
                payload["bbox"] = list(located.match.bbox)
            results.append(payload)
        return results
    finally:
        await driver.close()


EXIT_UNAVAILABLE = 3


def _cmd_explain(args: argparse.Namespace) -> int:
    """explain：静态解析 target（默认）或对 --url 做只读定位。"""
    rules_path = Path(args.rules).expanduser() if args.rules else Path(DEFAULT_RULES_PATH)
    document, error = _read_rule_document(rules_path)
    if document is None:
        print(f"error: {rules_path}: {error}", file=sys.stderr)
        return EXIT_ISSUES

    parsed: list[AutomationRule] = []
    for item in document.items:
        rule = AutomationRule.from_dict(item, default_schema_version=document.file_version)
        if rule is not None:
            parsed.append(rule)
    if args.rule:
        selected = [rule for rule in parsed if rule.name == args.rule]
        if not selected:
            names = ", ".join(rule.name for rule in parsed)
            print(f"error: 规则不存在：{args.rule}（可选：{names}）", file=sys.stderr)
            return EXIT_ISSUES
    else:
        selected = parsed

    entries = [_explain_rule(rule) for rule in selected]
    live_results: dict[str, list[dict[str, Any]]] = {}
    if args.url:
        import asyncio

        for rule in selected:
            try:
                live_results[rule.name] = asyncio.run(_explain_live(rule, args.url))
            except Exception as exc:  # noqa: BLE001 - 浏览器/驱动不可用时退出 3
                print(f"error: 无法打开页面 {args.url}：{exc}", file=sys.stderr)
                return EXIT_UNAVAILABLE

    if args.json:
        print(
            _dump_json(
                {
                    "file": str(rules_path),
                    "url": args.url or "",
                    "rules": entries,
                    "live": live_results,
                }
            ),
            end="",
        )
        return EXIT_OK

    print(f"file: {rules_path}")
    if args.url:
        print(f"url: {args.url}（只读定位，不点击）")
    for entry in entries:
        _print_rule_explain(entry)
        for located in live_results.get(entry["name"], []):
            if located.get("ok"):
                print(
                    f"      live [{located['index']}] ok frame={located.get('frame') or '-'} "
                    f"bbox={located.get('bbox')} matched_by="
                    f"{(located.get('match') or {}).get('matched_by', '')}"
                )
            else:
                print(
                    f"      live [{located['index']}] {located.get('error_code')}: "
                    f"{located.get('detail')}"
                )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# trace：汇总 JSONL trace 与失败截图路径
# --------------------------------------------------------------------------- #


def _trace_date_dirs(base: Path, date: str | None) -> list[Path]:
    """trace 根目录下的日期子目录（YYYYMMDD），新日期在前。"""
    if not base.is_dir():
        return []
    dirs = [item for item in base.iterdir() if item.is_dir() and item.name.isdigit()]
    if date:
        dirs = [item for item in dirs if item.name == date]
    return sorted(dirs, reverse=True)


def _parse_trace_file(path: Path) -> dict[str, Any]:
    """解析单个 JSONL trace：start / step / end 三类行。"""
    start: dict[str, Any] = {}
    end: dict[str, Any] = {}
    steps = 0
    bad_lines = 0
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        if not isinstance(record, dict):
            bad_lines += 1
            continue
        event = record.get("event")
        if event == "start":
            start = record
        elif event == "end":
            end = record
        elif event == "step":
            steps += 1
    screenshots = [
        str(item) for item in sorted(path.parent.glob(f"{path.stem}-failure-*.png"))
    ]
    return {
        "file": str(path),
        "date": path.parent.name,
        "rule": start.get("rule") or end.get("rule") or "",
        "host": start.get("host") or "",
        "url": start.get("url") or "",
        "schema_version": start.get("schema_version"),
        "result": end.get("result") or "unknown",
        "duration_ms": end.get("duration_ms"),
        "clicks": end.get("clicks"),
        "error": end.get("error"),
        "steps_recorded": steps,
        "declared_steps": start.get("steps"),
        "screenshots": screenshots,
        "bad_lines": bad_lines,
    }


def _cmd_trace(args: argparse.Namespace) -> int:
    """汇总 trace：结果分布、耗时、点击次数、失败截图路径。"""
    base = Path(args.dir).expanduser() if args.dir else Path(DEFAULT_TRACES_DIR)
    dirs = _trace_date_dirs(base, args.date)
    if not dirs:
        print(f"error: 没有可读的 trace 目录：{base}", file=sys.stderr)
        return EXIT_ISSUES

    files: list[Path] = []
    selected_dirs = [item for item in dirs if item.name == args.date] if args.date else dirs
    for directory in selected_dirs:
        files.extend(directory.glob("*.jsonl"))
    if args.rule:
        files = [item for item in files if args.rule in item.name]
    files.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    if args.limit > 0:
        files = files[: args.limit]
    if not files:
        print(f"error: {base} 下没有匹配的 trace 文件", file=sys.stderr)
        return EXIT_ISSUES

    rows = [_parse_trace_file(path) for path in files]
    summary: dict[str, Any] = {"total": len(rows)}
    for row in rows:
        summary[row["result"]] = summary.get(row["result"], 0) + 1
    durations = [row["duration_ms"] for row in rows if isinstance(row["duration_ms"], int)]
    summary["avg_duration_ms"] = round(sum(durations) / len(durations)) if durations else 0
    summary["failures"] = sum(1 for row in rows if row["screenshots"])

    if args.json:
        print(_dump_json({"dir": str(base), "rows": rows, "summary": summary}), end="")
        return EXIT_OK

    table_rows = [
        (
            row["rule"] or "-",
            row["result"],
            str(row["duration_ms"] if row["duration_ms"] is not None else "-"),
            str(row["clicks"] if row["clicks"] is not None else "-"),
            f"{row['steps_recorded']}/{row['declared_steps'] or '-'}",
            row["error"] or "-",
            str(len(row["screenshots"])),
            Path(row["file"]).relative_to(base).as_posix(),
        )
        for row in rows
    ]
    print(f"trace dir: {base}")
    print(
        "summary: "
        f"total={summary['total']} ok={summary.get('ok', 0)} "
        f"fallback={summary.get('fallback', 0)} failed={summary.get('failed', 0)} "
        f"avg_ms={summary['avg_duration_ms']} files_with_shots={summary['failures']}"
    )
    print()
    print(
        _render_table(
            ("RULE", "RESULT", "MS", "CLICKS", "STEPS", "ERROR", "SHOTS", "FILE"),
            table_rows,
            right_aligned=frozenset({2, 3, 6}),
        )
    )
    failure_shots = [
        shot for row in rows for shot in row["screenshots"]
    ]
    if failure_shots:
        print()
        print("failure screenshots:")
        for shot in failure_shots:
            print(f"  {shot}")
    return EXIT_OK


# __T7_APPEND_PARSER__





# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    """构造 argparse；子命令必填，缺省直接退出 2。"""
    parser = argparse.ArgumentParser(
        prog="python -m libs.action_rule_cli",
        description=(
            "KunKun Action Rules 规则工具"
            "（validate / list / explain / draft / merge / enable / disable / trace）"
        ),
        epilog=(
            "退出码：0 通过；1 有 error（--strict 时 warning 也算）；2 参数错误；"
            "3 运行时不可用（explain --url 打不开浏览器）。"
            "错误码表见 .claude/skills/kunkun-action-rules/references/rule-schema.md"
        ),
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="{validate,list,explain,draft,merge,enable,disable,trace}",
    )

    validate_parser = subparsers.add_parser(
        "validate",
        help="静态校验规则文件",
        description="静态校验规则文件（v1 + v2 混排），不启动浏览器、不写文件。",
    )
    validate_parser.add_argument(
        "path",
        nargs="?",
        default=DEFAULT_RULES_PATH,
        help=f"规则文件路径（默认 {DEFAULT_RULES_PATH}）",
    )
    validate_parser.add_argument(
        "--json", action="store_true", help="输出机器可读 JSON 报告"
    )
    validate_parser.add_argument(
        "--strict", action="store_true", help="warning 也按失败计（退出码 1）"
    )
    validate_parser.add_argument(
        "--quiet", action="store_true", help="只输出一行汇总"
    )
    validate_parser.set_defaults(handler=_cmd_validate)

    list_parser = subparsers.add_parser(
        "list",
        help="列出规则与状态",
        description=(
            "列出规则文件中的规则、版本、预算与校验状态；"
            "ERR 列是每条规则的 error 数，validate 行是文件级汇总。"
        ),
    )
    list_parser.add_argument(
        "path",
        nargs="?",
        default=DEFAULT_RULES_PATH,
        help=f"规则文件路径（默认 {DEFAULT_RULES_PATH}）",
    )
    list_parser.add_argument(
        "--json", action="store_true", help="输出机器可读 JSON"
    )
    list_parser.set_defaults(handler=_cmd_list)

    explain_parser = subparsers.add_parser(
        "explain",
        help="只解析规则 target，不点击",
        description="打印每条规则的 match 维度、每个 target 的 locator 解析结果、frame 与超时。",
    )
    explain_parser.add_argument("--rule", default="", help="规则名（缺省打印全部）")
    explain_parser.add_argument(
        "--rules", default="", help=f"规则文件（默认 {DEFAULT_RULES_PATH}）"
    )
    explain_parser.add_argument(
        "--url", default="", help="可选：打开该 URL 做只读定位（不点击）"
    )
    explain_parser.add_argument(
        "--json", action="store_true", help="输出机器可读 JSON"
    )
    explain_parser.set_defaults(handler=_cmd_explain)

    draft_parser = subparsers.add_parser(
        "draft",
        help="从录制产物生成 v2 草稿",
        description="读取录制目录的 dom_summary.json，生成 enabled=false、actions=[] 的 v2 草稿与 ai_context.json。",
    )
    draft_parser.add_argument(
        "--recording", required=True, help="录制目录（含 dom_summary.json / dom_snapshot.json）"
    )
    draft_parser.add_argument(
        "--out", default="", help=f"输出路径（默认 {DEFAULT_DRAFTS_DIR}/<name>.json）"
    )
    draft_parser.add_argument("--name", default="", help="覆盖规则名")
    draft_parser.add_argument("--dry-run", action="store_true", help="只打印草稿，不写文件")
    draft_parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    draft_parser.set_defaults(handler=_cmd_draft)

    merge_parser = subparsers.add_parser(
        "merge",
        help="草稿并入规则文件",
        description="查重 -> 写临时文件并校验 -> 备份 -> 原子替换。",
    )
    merge_parser.add_argument("--draft", required=True, help="草稿文件")
    merge_parser.add_argument(
        "--rules", default="", help=f"目标规则文件（默认 {DEFAULT_RULES_PATH}）"
    )
    merge_parser.add_argument(
        "--replace", action="store_true", help="同名规则覆盖（默认拒绝）"
    )
    merge_parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")
    merge_parser.set_defaults(handler=_cmd_merge)

    for command_name, command_handler, command_help in (
        ("enable", _cmd_enable, "启用规则（enabled=true + status=active）"),
        ("disable", _cmd_disable, "停用规则（enabled=false + status=deprecated）"),
    ):
        toggle_parser = subparsers.add_parser(
            command_name, help=command_help, description=command_help + "。"
        )
        toggle_parser.add_argument("--rule", required=True, help="规则名")
        toggle_parser.add_argument(
            "--rules", default="", help=f"规则文件（默认 {DEFAULT_RULES_PATH}）"
        )
        toggle_parser.add_argument(
            "--dry-run", action="store_true", help="只打印计划，不写文件"
        )
        toggle_parser.set_defaults(handler=command_handler)

    trace_parser = subparsers.add_parser(
        "trace",
        help="汇总 trace 与失败截图",
        description="扫描 automation_rules/traces/<日期>/*.jsonl，汇总结果/耗时/点击/失败截图路径。",
    )
    trace_parser.add_argument(
        "--dir", default="", help=f"trace 根目录（默认 {DEFAULT_TRACES_DIR}）"
    )
    trace_parser.add_argument("--date", default="", help="只读某一天（YYYYMMDD）")
    trace_parser.add_argument("--rule", default="", help="按文件名里的规则名过滤")
    trace_parser.add_argument(
        "--limit", type=int, default=20, help="最多读取多少个 trace（默认 20，0=全部）"
    )
    trace_parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    trace_parser.set_defaults(handler=_cmd_trace)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口；返回退出码，便于测试直接调用。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:  # pragma: no cover - argparse required=True 已兜住
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
