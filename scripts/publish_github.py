#!/usr/bin/env python3
"""把 SCOPE 私有仓库快照发布到公开 GitHub 仓库（不带旧 git 历史）。

私有仓（Gitee）→ 干净快照 → 公开仓（GitHub uamind/scope）

设计口径：

1. 只取当前工作区快照：已跟踪文件 + 未被忽略的未跟踪文件（含尚未提交的最新改动），
   但不搬运任何 git 历史。旧历史里有早期硬编码的 Key/token 与第三方站点的反向工程
   产物，公开即永久可见，故一律不带。
2. 排除运行期产物与私有材料：见 EXCLUDE_FILES / EXCLUDE_PREFIXES。
3. 密钥 env 化：源码里少量硬编码 Key/token 在快照中改写为读环境变量，私有仓源码不动
   （见 REDACTS）。
4. 发布前体检：快照里若还能扫出疑似密钥，脚本直接失败，不推送。

用法::

    uv run python scripts/publish_github.py --dry-run   # 只重建快照并体检
    uv run python scripts/publish_github.py             # 重建快照、提交并推送
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
DST = Path(os.environ.get("SCOPE_PUBLIC_DIR", "~/Works/scope-public")).expanduser()
REMOTE = os.environ.get("SCOPE_PUBLIC_REMOTE", "git@github.com:uamind/scope.git")
BRANCH = "master"
#: 走 SSH 而不是 gh 的 OAuth token：后者没有 workflow scope，推送含
#: .github/workflows/ 的提交会被 GitHub 拒绝。
COMMIT_TITLE = "chore: 首次开源发布 —— SCOPE 巡界 v3.0.0 快照（AGPL-3.0）"

#: 不发布的单个文件（含真实凭证 / 个人账号信息）。
EXCLUDE_FILES: frozenset[str] = frozenset(
    {
        "docs/账号信息.txt",
    }
)

#: 不发布的目录前缀：第三方站点反向工程产物、运行期录像、未定稿的线上目标规则。
EXCLUDE_PREFIXES: tuple[str, ...] = (
    "docs/reverse/",
    "automation_rules/traces/",
    "automation_rules/drafts/",
)

#: (文件, 正则, 按序替换)：快照中把硬编码凭证改成读环境变量，私有仓不动。
#: 用正则而不是字面量，脚本本身因此不含任何真实凭证，可以随公开仓一起发布。
REDACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "config/configs.py",
        r'(?m)^VISION_API_KEYS = "[^"]*"$',
        (
            'VISION_API_KEYS = os.environ.get("VISION_API_KEYS", "")  # 开源版不内置 Key，走环境变量注入',
        ),
    ),
    (
        "libs/KunScan.py",
        r'(?m)^(\s*)token = "[0-9a-f]{32}"$',
        (
            r'\1token = os.environ.get("IP138_TOKEN", "")  # 开源版不内置 token',
            r'\1token = os.environ.get("IP138_TOKEN_ALT", "")  # 开源版不内置 token',
        ),
    ),
    (
        "main_app_control.py",
        r'(?m)^(\s*)token = "[0-9a-f]{32}"$',
        (
            r'\1token = os.environ.get("IP138_TOKEN", "")  # 开源版不内置 token',
            r'\1token = os.environ.get("IP138_TOKEN_ALT", "")  # 开源版不内置 token',
        ),
    ),
)

#: 私有仓文件名 → 公开仓文件名。README 双语落位：英文版是默认 README.md，
#: 中文版走 README.zh-CN.md（GitHub 只在 README.md 展示首页，故英文必须占这个位置）。
RENAMES: dict[str, str] = {
    "README.en.md": "README.md",
    "README.md": "README.zh-CN.md",
}

#: 两份源 README 里共用的语言切换行（源文件指向私有仓文件名）。
LANG_SWITCH_SRC = "> [English](README.en.md) · [简体中文](README.md)"

#: 公开仓里各文件自己的切换行（链接必须指向真实存在的文件名）。
LANG_SWITCH_PUBLIC: dict[str, str] = {
    "README.md": "> **English** · [简体中文](README.zh-CN.md)",
    "README.zh-CN.md": "> [English](README.md) · **简体中文**",
}

#: 快照体检：出现任何一条即判定失败，不推送。
SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("openai-ish-key", r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{32,}(?![A-Za-z0-9_-])"),
    ("github-token", r"gh[pousr]_[A-Za-z0-9]{20,}"),
    ("aws-akid", r"AKIA[0-9A-Z]{16}"),
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY"),
    ("bare-hex-token", r'token = "[0-9a-f]{32}"'),
)

TEXT_SUFFIXES = frozenset(
    {".py", ".md", ".json", ".txt", ".ini", ".toml", ".yml", ".yaml", ".sh", ".ps1",
     ".js", ".ts", ".html", ".css", ".kt", ".java", ".gradle", ".kts", ".xml", ".spec", ".cfg"}
)


def run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> str:
    """跑一条命令，返回 stdout（失败时按 check 决定是否抛错）。"""
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise SystemExit("命令失败：" + " ".join(cmd) + "\n" + proc.stdout + "\n" + proc.stderr)
    return proc.stdout


def candidate_files() -> list[str]:
    """已跟踪 + 未忽略的未跟踪文件，过掉排除项。"""
    raw = subprocess.run(
        ["git", "-C", str(SRC), "ls-files", "-z", "-co", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    picked: list[str] = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        rel = item.decode("utf-8")
        if rel in EXCLUDE_FILES or rel.startswith(EXCLUDE_PREFIXES):
            continue
        picked.append(rel)
    return sorted(picked)


def rebuild(files: list[str]) -> None:
    """清空目标目录（保留 .git），按文件清单重建快照。"""
    if DST.exists():
        for child in DST.iterdir():
            if child.name == ".git":
                continue
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    DST.mkdir(parents=True, exist_ok=True)
    for rel in files:
        dst = DST / RENAMES.get(rel, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / rel, dst)
    shutil.copy2(SRC / "scripts/templates/AGPL-3.0.txt", DST / "LICENSE")


def redact() -> list[str]:
    """按 REDACTS 改写快照里的硬编码凭证，返回实际改动的文件。"""
    touched: list[str] = []
    for rel, pattern, repls in REDACTS:
        path = DST / rel
        text = path.read_text(encoding="utf-8")
        seen = [0]

        def _sub(_match: re.Match[str]) -> str:
            index = seen[0]
            seen[0] += 1
            if index >= len(repls):
                raise SystemExit("改写点数量超出预期：" + rel)
            return _match.expand(repls[index])

        patched = re.sub(pattern, _sub, text)
        if seen[0] != len(repls):
            raise SystemExit(
                "改写点定位失败：" + rel + " 命中 " + str(seen[0]) + " 处（期望 " + str(len(repls)) + " 处）"
            )
        path.write_text(patched, encoding="utf-8")
        if rel not in touched:
            touched.append(rel)
    return touched


def fix_readme_links() -> list[str]:
    """按公开仓实际文件名改写两份 README 的语言切换行。"""
    touched: list[str] = []
    for name, line in LANG_SWITCH_PUBLIC.items():
        readme = DST / name
        text = readme.read_text(encoding="utf-8")
        if LANG_SWITCH_SRC not in text:
            raise SystemExit("语言切换行定位失败：" + name + " 里没有 " + LANG_SWITCH_SRC)
        readme.write_text(text.replace(LANG_SWITCH_SRC, line), encoding="utf-8")
        touched.append(name)
    return touched
def scan_secrets() -> list[str]:
    """快照体检：返回疑似密钥命中列表（为空才算干净）。"""
    found: list[str] = []
    for path in DST.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if path.stat().st_size > 8 * 1024 * 1024:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pattern in SECRET_PATTERNS:
            for match in re.finditer(pattern, text):
                found.append(str(path.relative_to(DST)) + ": " + label + ": " + match.group(0)[:24] + "…")
    return found


def commit_and_push() -> None:
    """在快照目录里提交并推送；远端已有旧历史则强制覆盖（快照永远单提交）。"""
    if not (DST / ".git").exists():
        run(["git", "init", "-q", "-b", BRANCH], cwd=DST)
    run(["git", "-C", str(DST), "remote", "add", "origin", REMOTE], check=False)
    run(["git", "-C", str(DST), "remote", "set-url", "origin", REMOTE], check=False)
    run(["git", "-C", str(DST), "checkout", "-q", "-B", BRANCH], check=False)
    run(["git", "-C", str(DST), "add", "-A", "-f", "."])
    status = run(["git", "-C", str(DST), "status", "--porcelain"])
    if not status.strip():
        print("快照无变化，跳过提交")
    else:
        run([
            "git", "-C", str(DST),
            "-c", "user.name=Geralt",
            "-c", "user.email=geralt@duodianmeihao.com",
            "commit", "-q", "-m", COMMIT_TITLE,
        ])
    run(["git", "-C", str(DST), "push", "-f", "-u", "origin", BRANCH + ":" + BRANCH])
    head = run(["git", "-C", str(DST), "log", "--oneline", "-1"]).strip()
    print("已推送：" + REMOTE + " " + BRANCH + " ← " + head)


def main() -> int:
    parser = argparse.ArgumentParser(description="发布 SCOPE 公开快照到 GitHub")
    parser.add_argument("--dry-run", action="store_true", help="只重建快照并体检，不提交不推送")
    args = parser.parse_args()

    files = candidate_files()
    rebuild(files)
    touched = redact()
    fix_readme_links()

    print("快照目录：" + str(DST))
    print("文件数：" + str(len(files) + 1) + "（含 LICENSE）")
    print("已改写凭证：" + (", ".join(touched) if touched else "无"))
    print("README 双语落位：README.md（英文）/ README.zh-CN.md（中文），切换行已改写")

    leaks = scan_secrets()
    if leaks:
        print("\n体检未通过，检出疑似密钥（已中止，未推送）：", file=sys.stderr)
        for line in leaks:
            print("  - " + line, file=sys.stderr)
        return 1
    print("体检通过：快照内没有任何疑似密钥")

    if args.dry_run:
        print("--dry-run：未提交、未推送")
        return 0
    commit_and_push()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
