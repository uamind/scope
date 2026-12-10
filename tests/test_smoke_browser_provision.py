"""`scripts/smoke_browser_provision.py` 的判定/聚合口径单测（t34）。

背景（Linux 真机踩坑）：纯净机上逐步结果全是 pass —— `detect=unavailable`（没有
浏览器 → 触发 `--install`）、`install=pass`、`detect-after-install=pass`、
`probe=pass`、`task=pass` —— 但聚合却给出 exit=2。根因是旧口径「**任一步
unavailable** 就判引擎 unavailable」，而 `detect=unavailable` 只是安装路径的
**正常触发条件**，不是「这台机器不可用」。

本文件把四条判定规则冻结成可执行契约：

1. **fail 优先**：任何一步 `fail` 都不被别的通过掩盖（要查代码，不是环境问题）；
2. **任一 `LAUNCH_STEPS`（`probe` / `task`）pass → 引擎 pass**：真的拉起过浏览器
   就是本脚本要的验证（§13.1 / AC-2 的干净机口径）；
3. 没有 launch 验证时，任一步 unavailable → unavailable；
4. 全 skipped / 空列表 → unavailable（`--skip-probe`：未验证不是通过）。

脚本位于 `scripts/`（不是包），这里用 importlib 按路径加载，加载期不执行 main。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "smoke_browser_provision.py"


def _load_smoke():
    """按路径加载冒烟脚本（模块名唯一，重复 import 复用缓存）。"""
    name = "smoke_browser_provision_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


smoke = _load_smoke()


# ---------------------------------------------------------------- 构造工具


def _step(name: str, status: str, detail: str = "") -> object:
    return smoke.Step(name, status, detail)


def _report(*steps: object, engine: str = "chromium") -> object:
    return smoke.EngineReport(engine=engine, steps=list(steps))


def _linux_chromium_steps() -> list:
    """Linux 纯净机实测的 chromium 步骤序列（t34 的复现样本）。"""
    return [
        _step("detect", smoke.STATUS_UNAVAILABLE, "no_candidate"),
        _step("install", smoke.STATUS_PASS, "145.0.7632.6"),
        _step("detect-after-install", smoke.STATUS_PASS, "managed 145.0.7632.6"),
        _step("probe", smoke.STATUS_PASS, "headless 2.73s"),
        _step("task", smoke.STATUS_PASS, "kernel=chromium backend=nodriver"),
    ]


# ---------------------------------------------------------------- ① 纯净机 + 真验证 = PASS


def test_detect_unavailable_then_install_and_launch_is_pass() -> None:
    """detect=unavailable + install/probe/task=pass → PASS，聚合 exit=0（t34 主回归）。"""
    report = _report(*_linux_chromium_steps())

    assert [step.status for step in report.steps][0] == smoke.STATUS_UNAVAILABLE
    assert report.status == smoke.STATUS_PASS
    assert smoke._aggregate([report]) == smoke.EXIT_PASS


def test_two_engines_both_verified_after_install_is_pass() -> None:
    """Linux `--engine all` 实测：两个引擎都走「纯净机 → 安装 → 真启动」→ exit=0。"""
    chromium = _report(*_linux_chromium_steps())
    firefox = _report(
        _step("detect", smoke.STATUS_UNAVAILABLE),
        _step("install", smoke.STATUS_PASS),
        _step("detect-after-install", smoke.STATUS_PASS),
        _step("probe", smoke.STATUS_PASS, "headless 0.71s"),
        _step("task", smoke.STATUS_PASS, "kernel=firefox backend=playwright"),
        engine="firefox",
    )

    assert chromium.status == smoke.STATUS_PASS
    assert firefox.status == smoke.STATUS_PASS
    assert smoke._aggregate([chromium, firefox]) == smoke.EXIT_PASS


def test_launch_pass_with_detect_unavailable_and_no_install_step_is_pass() -> None:
    """只要有 launch 验证通过，detect 的 unavailable 不淹没它（规则 2 的最小形态）。"""
    report = _report(
        _step("detect", smoke.STATUS_UNAVAILABLE),
        _step("probe", smoke.STATUS_PASS),
    )

    assert report.status == smoke.STATUS_PASS
    assert smoke._aggregate([report]) == smoke.EXIT_PASS


# ---------------------------------------------------------------- ② 没有 launch 验证 = UNAVAILABLE


def test_install_without_launch_verification_is_unavailable() -> None:
    """detect=unavailable + install=pass、但没有 probe/task → 未验证（未装≠能跑）。"""
    report = _report(
        _step("detect", smoke.STATUS_UNAVAILABLE),
        _step("install", smoke.STATUS_PASS),
        _step("detect-after-install", smoke.STATUS_PASS),
    )

    assert report.status == smoke.STATUS_UNAVAILABLE
    assert smoke._aggregate([report]) == smoke.EXIT_UNAVAILABLE


def test_skip_probe_without_task_stays_unavailable() -> None:
    """`--skip-probe` 的既有语义：没有 launch pass → 未验证 → exit=2。"""
    report = _report(
        _step("detect", smoke.STATUS_PASS),
        _step("probe", smoke.STATUS_SKIPPED, "按 --skip-probe 跳过"),
    )

    assert report.status == smoke.STATUS_UNAVAILABLE
    assert smoke._aggregate([report]) == smoke.EXIT_UNAVAILABLE


def test_skipped_probe_but_task_pass_is_pass() -> None:
    """task 是比 probe 更强的真实验证：跳过探针但会话跑通 → 通过。"""
    report = _report(
        _step("detect", smoke.STATUS_PASS),
        _step("probe", smoke.STATUS_SKIPPED),
        _step("task", smoke.STATUS_PASS, "kernel=chromium"),
    )

    assert report.status == smoke.STATUS_PASS
    assert smoke._aggregate([report]) == smoke.EXIT_PASS


def test_all_skipped_or_empty_steps_are_unavailable() -> None:
    """全 skipped / 空列表都算未验证。"""
    skipped = _report(
        _step("detect", smoke.STATUS_SKIPPED),
        _step("probe", smoke.STATUS_SKIPPED),
    )
    empty = _report()

    assert skipped.status == smoke.STATUS_UNAVAILABLE
    assert empty.status == smoke.STATUS_UNAVAILABLE
    assert smoke._aggregate([skipped, empty]) == smoke.EXIT_UNAVAILABLE
    assert smoke._aggregate([]) == smoke.EXIT_UNAVAILABLE


# ---------------------------------------------------------------- ③ fail 优先


def test_fail_beats_launch_pass() -> None:
    """install=fail + task=pass → FAIL（断言失败不被「别的步骤通过」掩盖）。"""
    report = _report(
        _step("detect", smoke.STATUS_UNAVAILABLE),
        _step("install", smoke.STATUS_FAIL, "manifest 没有 ok 记录"),
        _step("task", smoke.STATUS_PASS),
    )

    assert report.status == smoke.STATUS_FAIL
    assert smoke._aggregate([report]) == smoke.EXIT_FAILED


def test_fail_beats_unavailable_across_engines() -> None:
    """跨引擎聚合：fail 优先于 unavailable。"""
    failed = _report(_step("probe", smoke.STATUS_FAIL), engine="chromium")
    unavailable = _report(_step("detect", smoke.STATUS_UNAVAILABLE), engine="firefox")

    assert failed.status == smoke.STATUS_FAIL
    assert unavailable.status == smoke.STATUS_UNAVAILABLE
    assert smoke._aggregate([failed, unavailable]) == smoke.EXIT_FAILED
    assert smoke._aggregate([unavailable, failed]) == smoke.EXIT_FAILED


def test_fail_also_beats_pass_across_engines() -> None:
    """一个引擎 pass、另一个 fail → 整体 exit=1（不能因为一半通过就记通过）。"""
    passed = _report(*_linux_chromium_steps())
    failed = _report(_step("probe", smoke.STATUS_FAIL), engine="firefox")

    assert smoke._aggregate([passed, failed]) == smoke.EXIT_FAILED


# ---------------------------------------------------------------- 输出结构


def test_as_dict_exposes_aggregated_status() -> None:
    """JSON/报告消费的是 as_dict()，必须带聚合后的 status（不是逐步原样）。"""
    report = _report(*_linux_chromium_steps())
    payload = report.as_dict()

    assert payload["engine"] == "chromium"
    assert payload["status"] == smoke.STATUS_PASS
    assert [step["step"] for step in payload["steps"]] == [
        "detect",
        "install",
        "detect-after-install",
        "probe",
        "task",
    ]


def _minimal_payload(exit_code: int) -> dict:
    return {
        "script": "smoke_browser_provision",
        "schema_version": 1,
        "generated_at": "2026-11-27T14:00:00+08:00",
        "command": "uv run python scripts/smoke_browser_provision.py --engine all --json",
        "host": {"platform": "linux", "arch": "x86_64", "python": "3.12.12", "frozen": False},
        "mode": {"engine": "all", "engines": ["chromium", "firefox"], "install": True, "probe": True, "task": True, "offline_dir": None, "mirror": None},
        "provision_mode": "auto",
        "lock_table": {
            "path": "/tmp/browsers.lock.json",
            "origin": "packaged",
            "generated_at": "2026-11-27",
            "entries": 8,
        },
        "lock_table_searched": [],
        "engines": [
            {
                "engine": "chromium",
                "status": smoke.STATUS_PASS,
                "steps": [
                    {"step": "detect", "status": smoke.STATUS_UNAVAILABLE, "detail": "no_candidate"},
                    {"step": "probe", "status": smoke.STATUS_PASS, "detail": "headless 2.73s"},
                ],
                "commands": [],
            }
        ],
        "result": "pass" if exit_code == 0 else "unavailable",
        "exit_code": exit_code,
        "report": {"path": "", "written": False},
    }


def test_report_text_documents_new_semantics() -> None:
    """报告里的「判定口径」必须写清：安装路径只算未验证、launch 通过才算通过。"""
    text = smoke._render_report(_minimal_payload(smoke.EXIT_PASS), {})

    assert "detect=unavailable" in text and "正常路径" in text
    assert "没有发生任何启动验证" in text
    assert "--skip-probe" in text
