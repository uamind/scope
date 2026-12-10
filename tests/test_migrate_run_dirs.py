"""scripts/migrate_run_dirs.py 的迁移契约测试（计划书 §五 / §七）。

覆盖 5 条口径：

1. 只认运行期根目录下的「纯数字目录」：非数字目录、纯数字文件、runs/ 都不参与；
2. --dry-run 只打印清单：整棵树一个字节都不动，也不创建 runs/legacy；
3. 真跑：内容原样落进 runs/legacy/<原名>/，源目录消失、干扰项不动、再跑一次 0 项；
4. runs/legacy/<原名> 已存在时加 -1 后缀，既有归档一个字节都不动（绝不覆盖）；
5. 退出码契约：正常 0、运行期目录不存在 2（计划书 §六 T4 验收）。
"""

from __future__ import annotations

from pathlib import Path

from scripts import migrate_run_dirs

JSON_PAYLOAD = '{"task": 7}'


def _snapshot(root: Path) -> list[tuple[str, int, bytes]]:
    """整棵树的内容快照（相对路径 + 大小 + 内容），用于断言「一个字节都没动」。"""
    items: list[tuple[str, int, bytes]] = []
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_dir():
            items.append((relative, -1, b""))
        else:
            items.append((relative, path.stat().st_size, path.read_bytes()))
    return items


def _make_runtime(root: Path) -> None:
    """造 2 个历史数字目录 + 干扰项（非数字目录 / 纯数字文件 / 正常的 runs 产物）。"""
    (root / "7").mkdir()
    (root / "7" / "上粉记录.json").write_text(JSON_PAYLOAD, encoding="utf-8")
    (root / "7" / "screenshots").mkdir()
    (root / "7" / "screenshots" / "click_after_1.jpeg").write_bytes(b"\xff\xd8\x01")
    (root / "12").mkdir()
    (root / "12" / "networkLog.txt").write_text("boot\n", encoding="utf-8")
    (root / "logs").mkdir()
    (root / "logs" / "app.log").write_text("keep me\n", encoding="utf-8")
    (root / "9.txt").write_text("not a directory\n", encoding="utf-8")
    (root / "runs").mkdir()
    (root / "runs" / "gui-20261125-114502-wechat-1").mkdir()


def test_find_only_pure_digit_directories(tmp_path: Path) -> None:
    """只有「名字纯数字」的目录进清单，且按数字升序（7 在 12 前面）。"""
    _make_runtime(tmp_path)

    found = migrate_run_dirs.find_legacy_run_dirs(tmp_path)

    assert [path.name for path in found] == ["7", "12"]
    assert all(path.is_dir() for path in found)
    assert "logs" not in {path.name for path in found}
    assert "runs" not in {path.name for path in found}


def test_dry_run_does_not_move_and_creates_nothing(tmp_path: Path, capsys) -> None:
    """--dry-run 打印目录数/文件数/总字节，整棵树一个字节都不动、不建 legacy。"""
    _make_runtime(tmp_path)
    before = _snapshot(tmp_path)

    exit_code = migrate_run_dirs.main(["--dry-run", "--runtime-dir", str(tmp_path)])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert _snapshot(tmp_path) == before
    assert not (tmp_path / "runs" / "legacy").exists()
    assert "将搬迁 2 个历史数字目录" in output
    assert "目录 2 个 / 文件 3 个 / 总字节 19" in output
    assert "dry-run" in output


def test_real_run_moves_into_runs_legacy(tmp_path: Path) -> None:
    """真跑：内容原样进 runs/legacy/<原名>/，源目录消失，干扰项不动，再跑一次仍 0。"""
    _make_runtime(tmp_path)
    legacy = tmp_path / "runs" / "legacy"

    assert migrate_run_dirs.main(["--runtime-dir", str(tmp_path)]) == 0

    assert (
        (legacy / "7" / "上粉记录.json").read_text(encoding="utf-8") == JSON_PAYLOAD
    )
    assert (legacy / "7" / "screenshots" / "click_after_1.jpeg").read_bytes() == (
        b"\xff\xd8\x01"
    )
    assert (legacy / "12" / "networkLog.txt").read_text(encoding="utf-8") == "boot\n"
    assert not (tmp_path / "7").exists()
    assert not (tmp_path / "12").exists()

    # 干扰项原地不动
    assert (tmp_path / "logs" / "app.log").read_text(encoding="utf-8") == "keep me\n"
    assert (tmp_path / "9.txt").read_text(encoding="utf-8") == "not a directory\n"
    assert (tmp_path / "runs" / "gui-20261125-114502-wechat-1").is_dir()

    # 没有可搬迁目录之后依然 0 退出码（幂等）
    assert migrate_run_dirs.main(["--runtime-dir", str(tmp_path)]) == 0


def test_existing_archive_is_never_overwritten(tmp_path: Path) -> None:
    """runs/legacy/7 已存在：新目录落 7-1，既有归档一个字节都不动。"""
    _make_runtime(tmp_path)
    existing = tmp_path / "runs" / "legacy" / "7"
    existing.mkdir(parents=True)
    keep = existing / "keep.txt"
    keep.write_text("旧归档\n", encoding="utf-8")

    assert migrate_run_dirs.main(["--runtime-dir", str(tmp_path)]) == 0

    assert keep.read_text(encoding="utf-8") == "旧归档\n"
    assert not (existing / "上粉记录.json").exists()
    moved = tmp_path / "runs" / "legacy" / "7-1"
    assert (moved / "上粉记录.json").read_text(encoding="utf-8") == JSON_PAYLOAD


def test_no_legacy_dirs_is_success_and_creates_nothing(tmp_path: Path, capsys) -> None:
    """没有历史数字目录时输出 0 项、退出码 0，且不创建 runs/legacy。"""
    (tmp_path / "runs" / "gui-20261125-114502-wechat-1").mkdir(parents=True)

    assert migrate_run_dirs.main(["--dry-run", "--runtime-dir", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "0 项" in output
    assert not (tmp_path / "runs" / "legacy").exists()


def test_missing_runtime_dir_is_environment_not_applicable(tmp_path: Path) -> None:
    """运行期目录不存在属于「环境不适用」，退出码 2。"""
    assert migrate_run_dirs.main(["--runtime-dir", str(tmp_path / "nope")]) == 2
