#!/usr/bin/env python3
"""把运行期根目录下的历史「纯数字任务目录」归档进 runs/legacy/（计划书 §五 / §六 T4）。

2.9.0 之前 GUI 每条任务都在运行期根目录直接建一个裸数字目录（1/、2/、3/ …），
里面是上粉记录 JSON、networkLog.txt 与 screenshots/。2.9.0 起产物统一落到
<运行期目录>/runs/（GUI：runs/gui-<时间戳>-<模式>-<序号>/；API：
runs/<task_id>/run-<n>/），历史数字目录不会再生成，但已经存在的那些是真实运行记录，
升级不会替你删除或搬迁。

本脚本只做一件事：把「运行期根目录下名字纯数字的目录」搬到
<运行期目录>/runs/legacy/<原名>/（目标已存在则加 -1、-2 后缀）。

安全口径（对应计划书 §四 D5 / §五）：

1. **默认先看清单**：--dry-run 只打印目录数 / 文件数 / 总字节，不建目录、不搬文件；
   不带参数才真正搬迁，且搬迁前后各打印一份清单。
2. **不删除任何文件**：只用同一文件系统内的原子 rename（Path.rename），不做
   copy + delete，也不做「先删后建」；源目录消失只是因为整个目录被改名了。
3. **不覆盖**：runs/legacy/<原名> 已存在就加后缀，绝不覆盖既有归档。
4. **只认纯数字目录**：1、23 这类目录才动；9.txt 之类的文件、logs/、runs/、
   screenshots/ 与非数字目录一律不碰；符号链接目录也不碰（搬走链接会让真实数据留在
   原地，这种历史产物交给用户人工判断）。
5. **产物根只有一个**：runs/legacy 由 libs.run_paths.runs_root() 派生，与 GUI / 引擎 /
   API 同一个 <运行期目录>/runs，脚本不引入第二个可写根。

用法：

    uv run python scripts/migrate_run_dirs.py --dry-run    # 先看清单，不落盘
    uv run python scripts/migrate_run_dirs.py              # 真正搬迁
    uv run python scripts/migrate_run_dirs.py --dry-run --runtime-dir /path/to/runtime

退出码：0 = 成功（含 --dry-run、含「没有可搬迁目录」）；1 = 有目录搬迁失败（其余项
继续，逐个报错）；2 = 环境不适用（运行期目录不存在 / 不是目录 / 不可写）。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.logtools import RUNNING_PATH
from libs.run_paths import runs_root

#: 历史目录的归档父目录：<运行期目录>/runs/legacy（计划书 §五.2 / D5）。
LEGACY_DIR_NAME = "legacy"

#: 只处理「名字纯数字」的目录：2.9.0 之前 GUI 的裸序号目录（计划书 §五.3）。
DIGIT_DIR_PATTERN = re.compile(r"[0-9]+")

#: 目标已存在时最多试到 <原名>-N；超限只报错，绝不覆盖既有归档。
MAX_COLLISION_SUFFIX = 100


@dataclass(frozen=True, slots=True)
class TreeSummary:
    """一份清单：目录数 / 文件数 / 总字节（计划书 §五.4 的输出口径）。"""

    dirs: int = 0
    files: int = 0
    size_bytes: int = 0

    def describe(self) -> str:
        """人读一行：目录 2 个 / 文件 3 个 / 总字节 19（19 B）。"""
        return (
            f"目录 {self.dirs} 个 / 文件 {self.files} 个 / "
            f"总字节 {self.size_bytes}（{human_size(self.size_bytes)}）"
        )


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    """一条搬迁计划：源目录、归档目标与源目录自身的清单。"""

    source: Path
    target: Path
    summary: TreeSummary


def human_size(size: int) -> str:
    """把字节数转成人读字符串（只用于打印，不参与任何判断）。"""
    value = float(size)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def is_legacy_run_dir(path: Path) -> bool:
    """是否是「运行期根目录下的历史数字任务目录」：纯数字名字 + 真目录 + 非符号链接。"""
    return (
        path.is_dir()
        and not path.is_symlink()
        and DIGIT_DIR_PATTERN.fullmatch(path.name) is not None
    )


def find_legacy_run_dirs(runtime_dir: Path) -> list[Path]:
    """返回运行期根目录下待归档的历史数字目录（按名字数字升序：7 排在 12 前面）。"""
    try:
        entries = list(runtime_dir.iterdir())
    except OSError:
        return []
    found = [entry for entry in entries if is_legacy_run_dir(entry)]
    return sorted(found, key=lambda item: (int(item.name), item.name))


def tree_totals(path: Path) -> tuple[int, int]:
    """递归统计目录内的文件数与总字节；不跟随符号链接，读不到的项跳过。"""
    files = 0
    size = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as scan:
                entries = list(scan)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                files += 1
                size += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return files, size


def summarize(directories: Sequence[Path]) -> TreeSummary:
    """把一批目录汇总成「目录数 / 文件数 / 总字节」。"""
    files = 0
    size = 0
    for directory in directories:
        directory_files, directory_size = tree_totals(directory)
        files += directory_files
        size += directory_size
    return TreeSummary(dirs=len(directories), files=files, size_bytes=size)


def unique_target(legacy_dir: Path, name: str) -> Path:
    """给 <legacy_dir>/<name> 找一个未被占用的目标名（已存在则加 -1、-2 …）。"""
    candidate = legacy_dir / name
    if not candidate.exists():
        return candidate
    for suffix in range(1, MAX_COLLISION_SUFFIX + 1):
        candidate = legacy_dir / f"{name}-{suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError(
        f"{MAX_COLLISION_SUFFIX} 个后缀都被占用，放弃搬迁 {name}（不覆盖既有归档）"
    )


def plan_migrations(runtime_dir: Path, legacy_dir: Path) -> list[MigrationPlan]:
    """为每个历史数字目录生成一条搬迁计划（纯计算，不建目录、不搬文件）。"""
    plans = []
    for source in find_legacy_run_dirs(runtime_dir):
        target = unique_target(legacy_dir, source.name)
        plans.append(
            MigrationPlan(source=source, target=target, summary=summarize([source]))
        )
    return plans


def migrate(plan: MigrationPlan) -> None:
    """执行一条搬迁：补出 runs/legacy 目录 + 同一文件系统内的原子 rename。

    绝不 copy + delete，也绝不覆盖已存在的目标；跨卷 / 权限不足会抛 OSError，
    由调用方按「该项失败、其余继续」处理，不会留下半搬状态。
    """
    plan.target.parent.mkdir(parents=True, exist_ok=True)
    if plan.target.exists():
        raise FileExistsError(f"目标已存在，拒绝覆盖：{plan.target}")
    plan.source.rename(plan.target)


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="migrate_run_dirs.py",
        description=(
            "把运行期根目录下的历史「纯数字任务目录」归档进 "
            "<运行期目录>/runs/legacy/<原名>/；不删除、不覆盖，目标已存在则加 -1、-2 后缀"
            "（计划书 §五 / §六 T4）。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  uv run python scripts/migrate_run_dirs.py --dry-run\n"
            "  uv run python scripts/migrate_run_dirs.py\n"
            "  uv run python scripts/migrate_run_dirs.py --dry-run --runtime-dir /tmp/kunkun\n"
            "\n退出码：0 = 成功；1 = 有目录搬迁失败；2 = 环境不适用（运行期目录缺失/不可写）。\n"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将被搬迁的目录清单（目录数/文件数/总字节），不建目录、不搬任何文件",
    )
    parser.add_argument(
        "--runtime-dir",
        default=None,
        help="运行期目录（默认 libs.logtools.RUNNING_PATH；只给单测与干跑指定基线）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """入口：解析参数、打印清单、按需搬迁。"""
    args = build_parser().parse_args(argv)
    runtime_dir = (
        Path(args.runtime_dir).expanduser()
        if args.runtime_dir
        else Path(RUNNING_PATH)
    )

    if not runtime_dir.is_dir():
        print(f"[环境不适用] 运行期目录不存在或不是目录：{runtime_dir}", file=sys.stderr)
        return 2
    if not os.access(runtime_dir, os.W_OK | os.X_OK):
        print(f"[环境不适用] 运行期目录不可写：{runtime_dir}", file=sys.stderr)
        return 2

    legacy_dir = runs_root(runtime_dir) / LEGACY_DIR_NAME
    mode = "dry-run（只打印，不落盘）" if args.dry_run else "搬运"
    print(f"运行期目录：{runtime_dir}")
    print(f"产物根：{runs_root(runtime_dir)}")
    print(f"归档目录：{legacy_dir}")
    print(f"模式：{mode}")

    plans = plan_migrations(runtime_dir, legacy_dir)
    if not plans:
        print("清单：没有可搬迁的历史数字目录（0 项），运行期根目录保持原样。")
        return 0

    print(f"清单：将搬迁 {len(plans)} 个历史数字目录")
    for plan in plans:
        print(f"  {plan.source.name} -> {plan.target}（{plan.summary.describe()}）")
    before = summarize([plan.source for plan in plans])
    print(f"迁移前合计：{before.describe()}")

    if args.dry_run:
        print("dry-run：未创建任何目录，未移动任何文件。")
        return 0

    moved = 0
    failures: list[tuple[MigrationPlan, str]] = []
    for plan in plans:
        try:
            migrate(plan)
        except OSError as exc:  # 权限 / 跨卷 / 目标被抢占：该项失败，其余继续
            failures.append((plan, f"{type(exc).__name__}: {exc}"))
            print(f"[失败] {plan.source.name} -> {plan.target}：{exc}", file=sys.stderr)
            continue
        moved += 1
        print(f"[完成] {plan.source.name} -> {plan.target}")

    remaining = find_legacy_run_dirs(runtime_dir)
    archived = []
    if legacy_dir.is_dir():
        archived = sorted(
            (item for item in legacy_dir.iterdir() if item.is_dir()),
            key=lambda item: item.name,
        )
    after = summarize(archived)
    print(f"迁移后合计（runs/legacy 下 {len(archived)} 个归档目录）：{after.describe()}")
    print(
        f"结果：成功 {moved} 个，失败 {len(failures)} 个，"
        f"运行期根目录仍剩 {len(remaining)} 个数字目录。"
    )
    if failures:
        print("[失败清单]", file=sys.stderr)
        for plan, reason in failures:
            print(f"  {plan.source} -> {plan.target}：{reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
