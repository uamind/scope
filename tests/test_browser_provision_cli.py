"""浏览器供给 CLI（计划书 §6.4 / 附录 C）：四条命令的 e2e 与退出码契约。

覆盖 captain 复核的两条硬约束：

1. --browser-setup --dry-run --print-urls 只读版本矩阵表、**不发任何网络请求**；
   表缺失时输出一行「缺少版本矩阵表：<查找过的路径>」并退出 1，不抛 traceback。
2. --browser-status 把「表缺失」当**可降级**状态（warning + 仍返回 0）；
   只有「一个候选都没有」才返回 2。

e2e 用**离线包**（自建 zip + lock 表条目）跑真实的 install 状态机：不联网、不启动
浏览器（prober 注入桩），但写 manifest、校验 sha256、解压、登记、卸载都是真代码。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import main as app_entry
from libs import browser_readiness, logtools
from libs.browser_provision import (
    api,
    cli,
    errors,
    install as install_mod,
    lock,
    manifest,
    resolve,
)
from libs.browser_provision import types as bp

HOST = bp.host_info()
VERSION = "145.0.7632.46"
URL = "https://cdn.playwright.dev/dbazure/download/playwright/builds/chromium/1217/chromium-mac-arm64.zip"
SHA = "0" * 64


# --------------------------------------------------------------------------- #
# 测试替身：lock 表 / 离线 zip / 探针 / status 报告
# --------------------------------------------------------------------------- #


def _lock_entry(
    engine: str = bp.ENGINE_CHROMIUM,
    *,
    version: str = VERSION,
    size_bytes: int = 1,
    sha256: str = SHA,
    exe_relpath: str = "firefox/firefox",
) -> lock.LockEntry:
    return lock.LockEntry(
        engine=engine,
        source="playwright",
        version=version,
        platform=HOST.platform_name,
        arch=HOST.arch,
        url=URL,
        browser_version=version,
        size_bytes=size_bytes,
        sha256=sha256,
        exe_relpath=exe_relpath,
        strip_top_dir=True,
    )


def _lock_table(*entries: lock.LockEntry) -> lock.LockTable:
    return lock.LockTable(entries=tuple(entries))


def _write_lock_json(root: Path, table: lock.LockTable) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / lock.LOCK_FILE_NAME
    target.write_text(json.dumps(table.to_dict()), encoding="utf-8")
    return target


def _write_table_at(path: Path, table: lock.LockTable) -> Path:
    """把一张表写到指定文件路径（用于模拟「打包资源里的表」）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(table.to_dict()), encoding="utf-8")
    return path


def _table_with_version(version: str) -> lock.LockTable:
    return _lock_table(_lock_entry(version=version))


def _make_offline_zip(
    tmp_path: Path,
    *,
    engine: str = bp.ENGINE_CHROMIUM,
    version: str = VERSION,
    exe_relpath: str = "firefox/firefox",
) -> tuple[Path, int, str]:
    """造一个可解压的离线包，返回 (目录, size, sha256)。"""
    offline_dir = tmp_path / "offline"
    offline_dir.mkdir(parents=True, exist_ok=True)
    name = install_mod.offline_artifact_name(engine, version, HOST.platform_name, HOST.arch)
    payload = b"#!/bin/sh\necho fake browser\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        # 必须声明「普通文件 + 0o755」：extract 会拒绝没有文件类型位的特殊条目。
        info = zipfile.ZipInfo("pkg/" + exe_relpath)
        info.external_attr = (stat.S_IFREG | 0o755) << 16
        archive.writestr(info, payload)
    data = buffer.getvalue()
    (offline_dir / name).write_bytes(data)
    return offline_dir, len(data), hashlib.sha256(data).hexdigest()


class FakeProber:
    """探针桩：记录调用，按 ok 返回 ReadinessResult。"""

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[str, str]] = []

    def __call__(self, engine: str, executable: str):
        self.calls.append((engine, executable))
        return browser_readiness.ReadinessResult(
            kernel=engine, ok=self.ok, detail="探针桩"
        )


def _installed_manifest(root: Path, *, engine: str = bp.ENGINE_CHROMIUM, version: str = VERSION) -> Path:
    record = manifest.InstallRecord(
        version=version,
        path=f"{engine}/{version}/firefox/firefox",
        browser_version=version,
        source=bp.SOURCE_MANAGED,
        sha256="0" * 64,
        size_bytes=10,
        installed_at="2026-11-26T10:00:00+08:00",
        verified_at="2026-11-26T10:00:00+08:00",
        status="ok",
    )
    data = manifest.add_install(manifest.empty(), engine, record)
    return manifest.write(data, root)


def _candidate(
    engine: str = bp.ENGINE_CHROMIUM,
    *,
    source: str = bp.SOURCE_SYSTEM,
    channel: str = bp.CHANNEL_STABLE,
    version: str | None = VERSION,
    ok: bool = True,
    reason: str = bp.REASON_OK,
    path: str = "/usr/bin/google-chrome",
    detail: str = "",
) -> bp.BrowserCandidate:
    return bp.BrowserCandidate(
        engine=engine,
        source=source,
        path=path,
        channel=channel,
        version=version,
        arch=HOST.arch,
        ok=ok,
        reason=reason,
        detail=detail,
    )


def _selection(engine: str, *, ranked=(), rejected=()) -> resolve.EngineSelection:
    return resolve.EngineSelection(
        engine=engine,
        selected=ranked[0] if ranked else None,
        ranked=tuple(ranked),
        rejected=tuple(rejected),
    )


def _report(*selections: resolve.EngineSelection) -> resolve.ProvisionReport:
    return resolve.ProvisionReport(selections=selections, host_arch=HOST.arch)


def _missing_lock_info(root: Path = Path("/nonexistent")) -> cli.LockTableInfo:
    """三处皆缺的 lock 表状态（人读/JSON 共用的唯一真相）。"""
    return cli.LockTableInfo(
        path=None,
        origin="missing",
        exists=False,
        generated_at="",
        table=None,
        searched=(root / lock.LOCK_FILE_NAME,),
        warning=cli._missing_table_line(root),
    )


def _lock_info(table, root: Path = Path("/runtime-browsers")) -> cli.LockTableInfo:
    return cli.LockTableInfo(
        path=root / lock.LOCK_FILE_NAME,
        origin="runtime",
        exists=True,
        generated_at=str(getattr(table, "generated_at", "") or ""),
        table=table,
        searched=(root / lock.LOCK_FILE_NAME,),
    )


def _patch_missing_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 status/setup 的取表真相置成「三处皆缺」（不依赖仓库里有没有随包表）。"""
    monkeypatch.setattr(cli, "lock_table_info", lambda *_a, **_k: _missing_lock_info())


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _explode(*_args, **_kwargs):
        raise AssertionError("该命令不允许发起网络请求")

    monkeypatch.setattr(socket, "create_connection", _explode)
    monkeypatch.setattr(socket.socket, "connect", _explode)


@pytest.fixture
def invalidation(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(api, "invalidate", lambda engine=None: calls.append(engine))
    return calls


# --------------------------------------------------------------------------- #
# 分派：命中浏览器开关时不得落到 GUI
# --------------------------------------------------------------------------- #


def test_dispatch_cli_returns_none_without_known_flags() -> None:
    assert app_entry.dispatch_cli([]) is None


def test_dispatch_cli_routes_each_browser_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def _fake_dispatch(flag: str, argv) -> int:
        seen.append(flag)
        return 0

    monkeypatch.setattr(cli, "dispatch", _fake_dispatch)

    for flag in cli.BROWSER_CLI_FLAGS:
        assert app_entry.dispatch_cli([flag]) == 0
    assert seen == list(cli.BROWSER_CLI_FLAGS)


def test_dispatch_cli_browser_command_failure_is_not_gui(capsys: pytest.CaptureFixture[str]) -> None:
    """--browser-verify 在没有托管版本时必须返回 1，而不是 None（None 会启动 GUI）。"""
    assert app_entry.dispatch_cli(["--browser-verify"]) == 1
    assert "没有可校验的托管版本" in capsys.readouterr().err


def test_dispatch_swallows_exceptions(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def _boom(*_args, **_kwargs) -> int:
        raise RuntimeError("boom")

    # dispatch 的 handlers 表在调用时从模块全局取实现，替换 run_status 即可覆盖异常路径。
    monkeypatch.setattr(cli, "run_status", _boom)
    assert app_entry.dispatch_cli(["--browser-status"]) == 1
    assert "boom" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --browser-status
# --------------------------------------------------------------------------- #


def test_status_returns_zero_with_candidates_and_warns_on_missing_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_missing_lock(monkeypatch)
    report = _report(
        _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
        _selection(bp.ENGINE_FIREFOX),
    )

    code = cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report)

    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    assert "缺少版本矩阵表" in captured.err
    assert "Chrome / Chromium" in captured.out and "[ok]" in captured.out
    assert "Firefox" in captured.out and "(none)" in captured.out


def test_status_returns_two_when_no_candidate_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_missing_lock(monkeypatch)
    report = _report(_selection(bp.ENGINE_CHROMIUM), _selection(bp.ENGINE_FIREFOX))

    code = cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report)

    assert code == cli.EXIT_NO_CANDIDATE == 2
    assert capsys.readouterr().out.count("(none)") == 2


def test_status_shows_rejected_candidates_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rejected = _candidate(
        bp.ENGINE_FIREFOX,
        source=bp.SOURCE_LEGACY_BUNDLED,
        channel=bp.CHANNEL_LEGACY,
        version=None,
        ok=False,
        reason=bp.REASON_BAD_MAGIC,
        path="/app/firefox/firefox",
        detail="Windows PE 二进制在 darwin 上无法运行",
    )
    _patch_missing_lock(monkeypatch)
    report = _report(_selection(bp.ENGINE_CHROMIUM), _selection(bp.ENGINE_FIREFOX, rejected=(rejected,)))

    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "[skip]" in out and "bad_magic" in out


def test_status_json_is_machine_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _lock_table(_lock_entry())
    monkeypatch.setattr(cli, "lock_table_info", lambda *_a, **_k: _lock_info(table))
    report = _report(
        _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
        _selection(bp.ENGINE_FIREFOX),
    )

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=tmp_path, report=report)
        == cli.EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["host_arch"] == HOST.arch
    assert payload["engines"][0]["engine"] == bp.ENGINE_CHROMIUM
    assert payload["engines"][0]["selected"] == "/usr/bin/google-chrome"
    assert payload["engines"][0]["candidates"][0]["source"] == bp.SOURCE_SYSTEM
    assert payload["engines"][1]["candidates"] == []


def test_status_rejects_unknown_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.run_status([cli.BROWSER_STATUS_FLAG, "--bogus"], root=tmp_path) == cli.EXIT_FAILED
    assert "无法识别的参数" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --browser-setup --dry-run --print-urls
# --------------------------------------------------------------------------- #


def test_setup_dry_run_prints_entries_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    table = _lock_table(_lock_entry(size_bytes=1024))

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--print-urls"],
        root=tmp_path,
        lock_table=table,
    )

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert URL in out and SHA in out
    assert "未发起任何网络请求" in out


def test_setup_dry_run_all_engines_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    table = _lock_table(
        _lock_entry(bp.ENGINE_CHROMIUM),
        _lock_entry(bp.ENGINE_FIREFOX, exe_relpath="firefox/firefox"),
    )

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "all", "--dry-run", "--json"],
        root=tmp_path,
        lock_table=table,
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert code == cli.EXIT_OK
    # 第一条是 setting.ini 的 settings 块（排障用），其余是每个引擎的安装计划。
    assert lines[0]["settings"]["source"] == "auto"
    plan_lines = [line for line in lines if "engine" in line]
    assert {line["engine"] for line in plan_lines} == set(bp.ENGINES)


def test_setup_dry_run_missing_table_prints_one_line_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[Path] = []

    def _missing(root: Path | None = None, **_kwargs):
        calls.append(root)
        return _missing_lock_info(tmp_path)

    # 注入式：无论仓库里有没有随包表，这里都必须走「缺表」分支（不依赖仓库态）。
    monkeypatch.setattr(cli, "lock_table_info", _missing)

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--print-urls"],
        root=tmp_path,
    )

    err = capsys.readouterr().err
    assert calls == [tmp_path], "必须使用注入的取表器，不能被随包表救活成假绿"
    assert code == cli.EXIT_FAILED == 1
    assert err.count("缺少版本矩阵表：") == 1
    assert str(tmp_path / lock.LOCK_FILE_NAME) in err
    assert "Traceback" not in err


def test_setup_dry_run_reads_packaged_table_when_runtime_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_network: None,
) -> None:
    """dry-run 走真实三级回退：运行期缺表 → 命中打包表 → 正常打印条目（不依赖仓库态）。"""
    packaged = _write_table_at(
        tmp_path / "packaged" / lock.LOCK_FILE_NAME, _table_with_version(VERSION)
    )
    monkeypatch.setattr(lock, "_resource_table_path", lambda: packaged)
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "no-source")

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--print-urls"],
        root=tmp_path / "runtime-empty",
    )

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert URL in out and "未发起任何网络请求" in out


def test_setup_dry_run_offline_dir_reports_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    offline_dir, size, digest = _make_offline_zip(tmp_path)
    table = _lock_table(_lock_entry(size_bytes=size, sha256=digest))

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--dry-run",
            "--print-urls",
            "--offline-dir",
            str(offline_dir),
        ],
        root=tmp_path / "browsers",
        lock_table=table,
    )

    assert code == cli.EXIT_OK
    assert "未发起任何网络请求" in capsys.readouterr().out


def test_setup_offline_dir_without_artifact_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _lock_table(_lock_entry(size_bytes=10, sha256="1" * 64))

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--dry-run",
            "--offline-dir",
            str(tmp_path / "empty"),
        ],
        root=tmp_path,
        lock_table=table,
    )

    assert code == cli.EXIT_FAILED
    assert "offline_artifact_missing" in capsys.readouterr().err


def test_setup_unknown_engine_and_version_with_all_are_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _lock_table(_lock_entry())
    assert cli.run_setup([cli.BROWSER_SETUP_FLAG, "--engine", "webkit"], root=tmp_path, lock_table=table) == 1
    assert "未知引擎" in capsys.readouterr().err
    assert (
        cli.run_setup(
            [cli.BROWSER_SETUP_FLAG, "--engine", "all", "--version", VERSION],
            root=tmp_path,
            lock_table=table,
        )
        == 1
    )
    assert "--version" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --browser-setup 真安装（离线包 e2e）
# --------------------------------------------------------------------------- #


def test_setup_requires_yes_in_non_interactive_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    table = _lock_table(_lock_entry())

    code = cli.run_setup([cli.BROWSER_SETUP_FLAG, "--engine", "chromium"], root=tmp_path, lock_table=table)

    assert code == cli.EXIT_FAILED
    assert "--yes" in capsys.readouterr().err


def test_setup_offline_install_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    invalidation: list[str],
    no_network: None,
) -> None:
    offline_dir, size, digest = _make_offline_zip(tmp_path)
    table = _lock_table(_lock_entry(size_bytes=size, sha256=digest))
    browsers_root = tmp_path / "browsers"
    prober = FakeProber(ok=True)

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--offline-dir",
            str(offline_dir),
            "--yes",
        ],
        root=browsers_root,
        lock_table=table,
        prober=prober,
        environ={},
    )

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "就绪" in out
    assert invalidation == [bp.ENGINE_CHROMIUM], "安装完成后必须失效 current_executable 缓存"
    data = manifest.load(browsers_root)
    record = manifest.find_install(data, bp.ENGINE_CHROMIUM, VERSION)
    assert record is not None and record.status == "ok"
    assert record.abs_path(browsers_root).is_file()
    assert prober.calls and prober.calls[0][0] == bp.ENGINE_CHROMIUM


def test_setup_checksum_mismatch_fails_and_registers_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    offline_dir, size, _digest = _make_offline_zip(tmp_path)
    table = _lock_table(_lock_entry(size_bytes=size, sha256="2" * 64))
    browsers_root = tmp_path / "browsers"

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--offline-dir",
            str(offline_dir),
            "--yes",
        ],
        root=browsers_root,
        lock_table=table,
        prober=FakeProber(ok=True),
        environ={},
    )

    assert code == cli.EXIT_FAILED
    assert "checksum_mismatch" in capsys.readouterr().err
    assert manifest.find_install(manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION) is None


def test_setup_json_mode_emits_events_and_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_network: None
) -> None:
    offline_dir, size, digest = _make_offline_zip(tmp_path)
    table = _lock_table(_lock_entry(size_bytes=size, sha256=digest))

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--offline-dir",
            str(offline_dir),
            "--yes",
            "--json",
        ],
        root=tmp_path / "browsers",
        lock_table=table,
        prober=FakeProber(ok=True),
        environ={},
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert code == cli.EXIT_OK
    assert any(line.get("state") == "ready" for line in lines)
    assert lines[-1]["ok"] is True and lines[-1]["version"] == VERSION


# --------------------------------------------------------------------------- #
# --browser-verify
# --------------------------------------------------------------------------- #


def test_verify_reports_ok_and_updates_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], invalidation: list[str]
) -> None:
    browsers_root = tmp_path / "browsers"
    _installed_manifest(browsers_root)
    prober = FakeProber(ok=True)

    code = cli.run_verify(
        [cli.BROWSER_VERIFY_FLAG, "--engine", "chromium"], root=browsers_root, prober=prober
    )

    assert code == cli.EXIT_OK
    assert "就绪" in capsys.readouterr().out
    record = manifest.find_install(manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION)
    assert record is not None and record.status == "ok" and record.verified_at
    assert invalidation == [bp.ENGINE_CHROMIUM]


def test_verify_failure_marks_broken_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    browsers_root = tmp_path / "browsers"
    _installed_manifest(browsers_root)

    code = cli.run_verify(
        [cli.BROWSER_VERIFY_FLAG], root=browsers_root, prober=FakeProber(ok=False)
    )

    assert code == cli.EXIT_FAILED
    assert "起不来" in capsys.readouterr().out
    record = manifest.find_install(manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION)
    assert record is not None and record.status == "broken"


def test_verify_without_installs_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run_verify([cli.BROWSER_VERIFY_FLAG], root=tmp_path, prober=FakeProber()) == 1
    assert "没有可校验的托管版本" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --browser-forget
# --------------------------------------------------------------------------- #


def test_forget_removes_record_and_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], invalidation: list[str]
) -> None:
    browsers_root = tmp_path / "browsers"
    _installed_manifest(browsers_root)
    installed_dir = browsers_root / bp.ENGINE_CHROMIUM / VERSION
    installed_dir.mkdir(parents=True, exist_ok=True)
    (installed_dir / "firefox").mkdir(exist_ok=True)
    (installed_dir / "firefox" / "firefox").write_text("", encoding="utf-8")

    code = cli.run_forget(
        [cli.BROWSER_FORGET_FLAG, "--engine", "chromium", "--version", VERSION],
        root=browsers_root,
    )

    assert code == cli.EXIT_OK
    assert "已卸载" in capsys.readouterr().out
    assert manifest.find_install(manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION) is None
    assert not installed_dir.exists()
    assert invalidation == [bp.ENGINE_CHROMIUM]


def test_forget_refuses_when_lease_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    browsers_root = tmp_path / "browsers"
    _installed_manifest(browsers_root)
    leased = manifest.acquire_lease(
        manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION, task_id="task-1"
    )
    manifest.write(leased, browsers_root)

    code = cli.run_forget(
        [cli.BROWSER_FORGET_FLAG, "--engine", "chromium", "--version", VERSION],
        root=browsers_root,
    )

    assert code == cli.EXIT_FAILED
    assert "lease_held" in capsys.readouterr().err
    assert manifest.find_install(manifest.load(browsers_root), bp.ENGINE_CHROMIUM, VERSION) is not None


def test_forget_requires_engine_and_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run_forget([cli.BROWSER_FORGET_FLAG], root=tmp_path) == 1
    assert "--version" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# 版本矩阵表定位
# --------------------------------------------------------------------------- #


def test_lock_search_paths_lists_three_locations_in_order(tmp_path: Path) -> None:
    """三处档位按顺序原样列出（不去重：排障要看到「三处都找过了」）。"""
    paths = cli.lock_search_paths(tmp_path)
    assert len(paths) == 3
    assert paths[0] == tmp_path / lock.LOCK_FILE_NAME
    assert paths[2] == lock.SOURCE_TABLE_DIR / lock.LOCK_FILE_NAME


def test_load_lock_table_reads_runtime_override(tmp_path: Path) -> None:
    table = _lock_table(_lock_entry())
    _write_lock_json(tmp_path, table)

    loaded = cli.load_lock_table(tmp_path)

    assert loaded is not None
    assert loaded.versions(bp.ENGINE_CHROMIUM, HOST.platform_name, HOST.arch) == (VERSION,)


def test_load_lock_table_returns_none_when_all_three_locations_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三处都没有 → None + warning（注入式：不依赖仓库里有没有随包表）。

    用 monkeypatch 把「打包资源」与「源码树」两处兜底都指到空目录，再断言真实
    load_resolved_lock 的降级语义；仓库里是否已生成 browsers.lock.json 都不影响本用例。
    """
    monkeypatch.setattr(logtools, "RESOURCE_PATH", tmp_path / "no-resource")
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "no-source")
    warnings: list[str] = []

    loaded = cli.load_lock_table(tmp_path / "runtime-empty", warnings=warnings)

    assert loaded is None
    assert len(warnings) == 1
    assert lock.LOCK_MISSING_WARNING in warnings[0]


def test_load_lock_table_resolver_injection_can_simulate_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """注入式取表：resolver 返回 None 时同样给 None + 一条 warning（run_status 靠它降级）。"""
    calls: list[Path] = []
    warnings: list[str] = []

    def _resolver(root: Path):
        calls.append(root)
        return None

    loaded = cli.load_lock_table(
        tmp_path / "browsers", warnings=warnings, resolver=_resolver
    )

    assert loaded is None
    assert calls == [tmp_path / "browsers"]
    assert warnings == [cli._missing_table_line(tmp_path / "browsers")]


def test_runtime_override_table_wins_over_packaged(tmp_path: Path) -> None:
    """运行期覆盖表优先：<browsers>/browsers.lock.json 命中时 origin=runtime。"""
    runtime_root = tmp_path / "browsers"
    _write_lock_json(runtime_root, _table_with_version("999.0.0"))

    location = lock.resolve_table(runtime_root)
    assert location.origin == lock.LOCK_ORIGIN_RUNTIME
    assert location.path == runtime_root / lock.LOCK_FILE_NAME

    loaded = cli.load_lock_table(runtime_root)
    assert loaded is not None
    assert loaded.versions(bp.ENGINE_CHROMIUM, HOST.platform_name, HOST.arch) == ("999.0.0",)


def test_packaged_table_is_used_when_runtime_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """运行期没有表时回落到打包资源表：返回表、warning 为空、缺表行不出现。

    打包位置用 monkeypatch 指到 tmp（避免依赖仓库里是否已有随包表）；源码树兜底也
    指到空目录，保证命中的是「打包资源」这一档。
    """
    packaged = _write_table_at(
        tmp_path / "packaged" / lock.LOCK_FILE_NAME, _table_with_version("888.0.0")
    )
    monkeypatch.setattr(lock, "_resource_table_path", lambda: packaged)
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "no-source")
    runtime_root = tmp_path / "runtime-empty"
    warnings: list[str] = []

    loaded = cli.load_lock_table(runtime_root, warnings=warnings)

    assert loaded is not None, "运行期缺表时必须回落到打包资源表，而不是 None"
    assert loaded.versions(bp.ENGINE_CHROMIUM, HOST.platform_name, HOST.arch) == ("888.0.0",)
    assert warnings == [], "命中打包表时不得触发缺表提示"

    # 同一仓库态下跑一次 status：stderr 不应出现 _missing_table_line() 的文案。
    report = _report(
        _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
        _selection(bp.ENGINE_FIREFOX),
    )
    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG], root=runtime_root, report=report)
        == cli.EXIT_OK
    )
    assert "缺少版本矩阵表" not in capsys.readouterr().err


PACKAGED_TABLE = Path(lock.SOURCE_TABLE_DIR) / lock.LOCK_FILE_NAME


@pytest.mark.skipif(
    not PACKAGED_TABLE.is_file(), reason="随包 browsers.lock.json 尚未入库（t4 生成任务）"
)
def test_shipped_packaged_table_loads(tmp_path: Path) -> None:
    """真实随包表存在时：运行期缺表 → load_lock_table 返回它（不是 None）。"""
    loaded = cli.load_lock_table(tmp_path / "runtime-empty")

    assert loaded is not None
    assert loaded.entries, "随包表不应是空表"


# --------------------------------------------------------------------------- #
# setting.ini 九键接线（t20）：source / pinned / download_proxy / --json settings
# --------------------------------------------------------------------------- #


def _point_settings_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **values: object) -> Path:
    """把 CLI 的 setting.ini 指到 tmp（与 GUI 同源：logtools.RUNNING_PATH）。"""
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    lines = [f"{key} = {value}" for key, value in values.items()]
    ini = runtime / "setting.ini"
    ini.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(logtools, "RUNNING_PATH", runtime)
    return ini


def test_status_json_reads_settings_from_ini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(
        tmp_path,
        monkeypatch,
        browserEngine="chromium",
        browserSource="system",
        browserPinnedVersion="145.0.7632.46",
        browserDownloadProxy="none",
    )
    _patch_missing_lock(monkeypatch)
    calls: list[dict] = []

    def _fake_status(**kwargs):
        calls.append(kwargs)
        return _report(
            _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
            _selection(bp.ENGINE_FIREFOX),
        )

    monkeypatch.setattr(api, "status", _fake_status)

    code = cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=tmp_path)

    payload = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK
    assert calls == [{"source": "system", "pinned": "145.0.7632.46"}]
    assert payload["settings"] == {
        "engine": "chromium",
        "source": "system",
        "pinned": "145.0.7632.46",
        "download_proxy": "none",
    }


def test_status_ini_source_system_filters_managed_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """对照 t19：source=system 时托管候选应进 rejected（reason=source_not_allowed）。"""
    _point_settings_at(tmp_path, monkeypatch, browserSource="system")
    _patch_missing_lock(monkeypatch)
    managed = _candidate(source=bp.SOURCE_MANAGED, path="/managed/chrome")
    system = _candidate(source=bp.SOURCE_SYSTEM, path="/usr/bin/google-chrome")

    def _fake_status(*, source: str, pinned: str | None):
        return resolve.resolve_all(
            (managed, system),
            host_arch=HOST.arch,
            allowed_sources=resolve.allowed_sources_for(source),
        )

    monkeypatch.setattr(api, "status", _fake_status)

    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "[ok] system stable" in out
    assert "[skip] managed" in out and "source_not_allowed" in out

    # 同一份候选在 source=auto 下托管会被选中（对照）。
    _point_settings_at(tmp_path, monkeypatch, browserSource="auto")
    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path) == cli.EXIT_OK
    auto_out = capsys.readouterr().out
    assert "[ok] managed stable" in auto_out
    assert "source_not_allowed" not in auto_out


def test_setup_rejects_ini_source_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(tmp_path, monkeypatch, browserSource="system")
    table = _lock_table(_lock_entry())

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--print-urls"],
        root=tmp_path,
        lock_table=table,
    )

    err = capsys.readouterr().err
    assert code == cli.EXIT_FAILED
    assert "browserSource=system" in err and "不能安装托管版本" in err


def test_setup_rejects_explicit_source_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(tmp_path, monkeypatch)  # ini 全默认（source=auto）
    table = _lock_table(_lock_entry())

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--source",
            "system",
            "--dry-run",
            "--print-urls",
        ],
        root=tmp_path,
        lock_table=table,
    )

    err = capsys.readouterr().err
    assert code == cli.EXIT_FAILED
    assert "--source=system" in err and "不能安装托管版本" in err
    assert str(table.entries[0].url) not in capsys.readouterr().out


def test_setup_explicit_source_managed_overrides_ini_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(tmp_path, monkeypatch, browserSource="system")
    table = _lock_table(_lock_entry())
    recorded: dict[str, object] = {}

    def _fake_plan(options, **_kwargs):
        recorded["options"] = options
        return SimpleNamespace(
            engine=options.engine,
            version=options.version or VERSION,
            platform=HOST.platform_name,
            arch=HOST.arch,
            url=URL,
            sha256=SHA,
            size_bytes=1,
            mode="network",
        )

    monkeypatch.setattr(install_mod, "plan_install", _fake_plan)

    code = cli.run_setup(
        [
            cli.BROWSER_SETUP_FLAG,
            "--engine",
            "chromium",
            "--source",
            "managed",
            "--dry-run",
            "--print-urls",
        ],
        root=tmp_path,
        lock_table=table,
    )

    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert recorded["options"] is not None
    assert "未发起任何网络请求" in out


def test_setup_passes_pinned_and_download_proxy_to_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(
        tmp_path,
        monkeypatch,
        browserSource="managed",
        browserPinnedVersion="145.0.7632.46",
        browserDownloadProxy="none",
    )
    table = _lock_table(_lock_entry(version="145.0.7632.46"))
    recorded: dict[str, object] = {}

    def _fake_plan(options, **_kwargs):
        recorded["options"] = options
        return SimpleNamespace(
            engine=options.engine,
            version=options.version,
            platform=HOST.platform_name,
            arch=HOST.arch,
            url=URL,
            sha256=SHA,
            size_bytes=1,
            mode="network",
        )

    monkeypatch.setattr(install_mod, "plan_install", _fake_plan)

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--json"],
        root=tmp_path,
        lock_table=table,
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    options = recorded["options"]
    assert code == cli.EXIT_OK
    assert options.version == "145.0.7632.46"
    assert options.download_proxy == "none"
    assert lines[0]["settings"] == {
        "engine": "auto",
        "source": "managed",
        "pinned": "145.0.7632.46",
        "download_proxy": "none",
    }


def test_status_rejects_unknown_explicit_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_settings_at(tmp_path, monkeypatch)

    code = cli.run_status(
        [cli.BROWSER_STATUS_FLAG, "--source", "镜像"], root=tmp_path
    )

    assert code == cli.EXIT_FAILED
    assert "未知来源" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# lock_table 字段：人读 / JSON 单一真相（t22）
# --------------------------------------------------------------------------- #


def _one_candidate_report() -> resolve.ProvisionReport:
    return _report(
        _selection(bp.ENGINE_CHROMIUM, ranked=(_candidate(),)),
        _selection(bp.ENGINE_FIREFOX),
    )


def test_status_json_reports_packaged_lock_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """随包表存在：JSON 的 lock_table 必须是绝对路径（不能是空串），origin 为实际来源。"""
    if not PACKAGED_TABLE.is_file():
        pytest.skip("随包 browsers.lock.json 尚未入库（t4 生成任务）")
    report = _one_candidate_report()
    runtime_root = tmp_path / "runtime-empty"

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=runtime_root, report=report)
        == cli.EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["lock_table"], "有表时 JSON 不能报空串（CI 会误判为不可装）"
    assert Path(payload["lock_table"]).is_absolute()
    assert payload["lock_table"].endswith(
        str(Path("libs", "browser_provision", "browsers.lock.json"))
    )
    assert payload["lock_table_origin"] in {"source_tree", "resource"}
    assert payload["lock_table_generated_at"]

    # 人读与机器读对同一台机器给出一致结论：都「有表」。
    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=runtime_root, report=report) == cli.EXIT_OK
    human = capsys.readouterr().out
    assert "版本矩阵表：" in human
    assert "版本矩阵表：缺失" not in human


def test_status_json_reports_missing_lock_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """三处皆缺（注入式）：lock_table 才是空串，origin=missing，searched 三项齐全。"""
    monkeypatch.setattr(logtools, "RESOURCE_PATH", tmp_path / "no-resource")
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "no-source")
    runtime_root = tmp_path / "runtime-empty"

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=runtime_root, report=_one_candidate_report())
        == cli.EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["lock_table"] == ""
    assert payload["lock_table_origin"] == "missing"
    assert payload["lock_table_generated_at"] == ""
    searched = payload["lock_table_searched"]
    assert len(searched) == 3, searched
    assert searched[0] == str(runtime_root / lock.LOCK_FILE_NAME)
    assert searched[1] == str(
        tmp_path / "no-resource" / "libs" / "browser_provision" / lock.LOCK_FILE_NAME
    )
    assert searched[2] == str(tmp_path / "no-source" / lock.LOCK_FILE_NAME)


def test_status_json_prefers_runtime_lock_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """运行期覆盖表存在：优先命中 <runtime>/browsers/browsers.lock.json，origin=runtime。"""
    runtime_root = tmp_path / "runtime"
    table = lock.LockTable(entries=(_lock_entry(),), generated_at="2030-01-01")
    _write_lock_json(runtime_root, table)
    monkeypatch.setattr(logtools, "RESOURCE_PATH", tmp_path / "no-resource")
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "no-source")

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=runtime_root, report=_one_candidate_report())
        == cli.EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["lock_table"] == str(runtime_root / lock.LOCK_FILE_NAME)
    assert payload["lock_table_origin"] == "runtime"
    assert payload["lock_table_generated_at"] == "2030-01-01"


def test_status_settings_json_and_human_line_share_one_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """行式「设置：」行与 JSON settings 块必须同源（读同一份 setting.ini）。"""
    _point_settings_at(
        tmp_path,
        monkeypatch,
        browserEngine="chromium",
        browserSource="system",
        browserPinnedVersion="1.2.3",
        browserDownloadProxy="none",
    )
    _patch_missing_lock(monkeypatch)
    report = _one_candidate_report()

    assert cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=report) == cli.EXIT_OK
    human = capsys.readouterr().out
    line = next(item for item in human.splitlines() if item.startswith("设置："))
    parsed = dict(
        item.split("=", 1) for item in line[len("设置：") :].strip().split()
    )

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG, "--json"], root=tmp_path, report=report)
        == cli.EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    settings = payload["settings"]
    assert parsed == {
        "engine": settings["engine"],
        "source": settings["source"],
        "pinned": settings["pinned"],
        "download_proxy": settings["download_proxy"],
    }
    assert settings == {
        "engine": "chromium",
        "source": "system",
        "pinned": "1.2.3",
        "download_proxy": "none",
    }


# --------------------------------------------------------------------------- #
# t25：F1 公开探针入口 / F3 回滚模式不再显示 lock 表 / F2 下载失败三段式文案
# --------------------------------------------------------------------------- #


def test_default_prober_goes_through_public_kernel_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI 的默认探针必须走 browser_readiness.kernel_ready(executable=...) 公开入口。"""
    import inspect

    from libs import browser_readiness

    calls: list[tuple[str, str | None, float | None]] = []

    def _fake_kernel_ready(kernel, *, executable=None, timeout=None):
        calls.append((kernel, executable, timeout))
        return browser_readiness.ReadinessResult(kernel=kernel, ok=True, detail="桩")

    monkeypatch.setattr(browser_readiness, "kernel_ready", _fake_kernel_ready)

    result = cli.default_prober("chromium", "/managed/chrome")

    assert result.ok is True
    assert calls == [("chromium", "/managed/chrome", None)]
    assert "_run_with_hard_timeout" not in inspect.getsource(cli), (
        "CLI 不得直接依赖 browser_readiness 的私有实现"
    )


def test_status_legacy_mode_does_not_show_lock_table_generated_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F3：回滚模式不使用 lock 表，人读输出不能显示它的生成时间。"""
    from libs.browser_provision import legacy

    table = lock.LockTable(entries=_lock_table(_lock_entry()).entries, generated_at="2026-11-27")
    monkeypatch.setattr(cli, "lock_table_info", lambda *_a, **_k: _lock_info(table))
    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=_one_candidate_report())
        == cli.EXIT_OK
    )
    out = capsys.readouterr().out
    assert "版本矩阵表：不使用（回滚模式走 2.9.0 冻结表）" in out
    assert "版本矩阵表：2026-11-27" not in out


def test_status_legacy_mode_does_not_warn_missing_lock_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F3：回滚模式不依赖 lock 表，缺表也不该报「缺少版本矩阵表」误导排障。"""
    from libs.browser_provision import legacy

    _patch_missing_lock(monkeypatch)
    monkeypatch.setenv(legacy.PROVISION_ENV, "legacy")

    assert (
        cli.run_status([cli.BROWSER_STATUS_FLAG], root=tmp_path, report=_one_candidate_report())
        == cli.EXIT_OK
    )
    captured = capsys.readouterr()
    assert "缺少版本矩阵表" not in captured.err
    assert "版本矩阵表：不使用（回滚模式走 2.9.0 冻结表）" in captured.out


def test_setup_dry_run_download_failure_hints_three_ways(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F2：下载失败同时给镜像 / 系统代理 / 离线三条出路，键名与 setting.ini 逐字一致。"""
    table = _lock_table(_lock_entry())

    def _boom(options, **_kwargs):
        raise errors.DownloadError("网络中断", engine=options.engine)

    monkeypatch.setattr(install_mod, "plan_install", _boom)

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--dry-run", "--print-urls"],
        root=tmp_path,
        lock_table=table,
    )

    err = capsys.readouterr().err
    assert code == cli.EXIT_FAILED
    assert "download_failed" in err
    assert "browserMirror" in err
    assert "browserDownloadProxy = system" in err
    assert "--offline-dir" in err


def test_setup_install_download_failure_hints_three_ways(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F2 真安装路径同样给三段式（cli.py 的 install() 失败分支）。"""
    table = _lock_table(_lock_entry())

    def _boom(options, **_kwargs):
        raise errors.DownloadError("下载中断", engine=options.engine)

    monkeypatch.setattr(install_mod, "install", _boom)

    code = cli.run_setup(
        [cli.BROWSER_SETUP_FLAG, "--engine", "chromium", "--yes"],
        root=tmp_path,
        lock_table=table,
    )

    err = capsys.readouterr().err
    assert code == cli.EXIT_FAILED
    assert "browserMirror" in err
    assert "browserDownloadProxy = system" in err
    assert "--browser-setup --engine chromium --offline-dir" in err


# --------------------------------------------------------------------------- #
# t29：frozen CLI 退出卡死（loguru enqueue sink -> multiprocessing.resource_tracker）
# --------------------------------------------------------------------------- #

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_python(
    code: str,
    *,
    env_extra: dict[str, str] | None = None,
    args: list[str] | None = None,
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("SCOPE_LOG_SYNC", None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-c", code, *(args or [])],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


def test_logtools_uses_sync_sink_when_scope_log_sync_set() -> None:
    """SCOPE_LOG_SYNC=1：loguru 不再收到 enqueue=True，也不创建 multiprocessing.Queue。"""
    flags_code = (
        "import os\n"
        "os.environ['SCOPE_LOG_SYNC'] = '1'\n"
        "import loguru\n"
        "captured = []\n"
        "original = loguru.logger.add\n"
        "def fake_add(*args, **kwargs):\n"
        "    captured.append(bool(kwargs.get('enqueue', False)))\n"
        "    return 0\n"
        "loguru.logger.add = fake_add\n"
        "import libs.logtools as logtools\n"
        "print(logtools.LOG_SYNC_MODE)\n"
        "print(logtools.FILE_LOG_ENQUEUE)\n"
        "print(any(captured))\n"
    )
    result = _run_python(flags_code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines() == ["True", "False", "False"], result.stdout

    queue_code = (
        "import os\n"
        "os.environ['SCOPE_LOG_SYNC'] = '1'\n"
        "import multiprocessing\n"
        "calls = []\n"
        "class _Boom:\n"
        "    def __init__(self, *args, **kwargs):\n"
        "        calls.append(1)\n"
        "        raise AssertionError('CLI 同步模式不应创建 multiprocessing.Queue')\n"
        "multiprocessing.Queue = _Boom\n"
        "import libs.logtools\n"
        "print('queue_calls', len(calls))\n"
    )
    queue_result = _run_python(queue_code)
    assert queue_result.returncode == 0, queue_result.stderr
    assert queue_result.stdout.strip() == "queue_calls 0"


def test_logtools_keeps_enqueue_sink_by_default() -> None:
    """未设 SCOPE_LOG_SYNC：GUI/任务链路仍是原来的 enqueue=True（行为不变）。"""
    code = (
        "import os\n"
        "os.environ.pop('SCOPE_LOG_SYNC', None)\n"
        "import loguru\n"
        "captured = []\n"
        "original = loguru.logger.add\n"
        "def fake_add(*args, **kwargs):\n"
        "    captured.append(bool(kwargs.get('enqueue', False)))\n"
        "    return 0\n"
        "loguru.logger.add = fake_add\n"
        "import libs.logtools as logtools\n"
        "print(logtools.LOG_SYNC_MODE)\n"
        "print(logtools.FILE_LOG_ENQUEUE)\n"
        "print(any(captured))\n"
    )
    result = _run_python(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines() == ["False", "True", "True"], result.stdout


def test_main_detects_browser_cli_flags() -> None:
    for flag in cli.BROWSER_CLI_FLAGS:
        assert app_entry._browser_cli_requested([flag, "--json"]) is True
    assert app_entry._browser_cli_requested(["--api-serve"]) is False
    assert app_entry._browser_cli_requested([]) is False


def test_dispatch_cli_does_not_touch_process_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """t33：dispatch_cli 不得改写进程环境（改不了已建好的 sink，还会泄漏给子进程）。"""
    monkeypatch.setattr(cli, "dispatch", lambda flag, argv: 0)
    assert app_entry.SYNC_LOG_ENV not in os.environ

    for flag in cli.BROWSER_CLI_FLAGS:
        assert app_entry.dispatch_cli([flag]) == 0
        assert app_entry.SYNC_LOG_ENV not in os.environ, (
            "dispatch 期写 SCOPE_LOG_SYNC 会污染同进程后续用例并泄漏到 spawn 的任务子进程"
        )

    assert app_entry.dispatch_cli([]) is None
    assert app_entry.SYNC_LOG_ENV not in os.environ


def test_import_main_does_not_set_sync_env() -> None:
    """被 import 的 main（测试/其它模块）不得在 import 期改环境。"""
    code = (
        "import os\n"
        "os.environ.pop('SCOPE_LOG_SYNC', None)\n"
        "import main\n"
        "print('after_import', os.environ.get('SCOPE_LOG_SYNC'))\n"
    )
    result = _run_python(code, args=["--browser-status"])

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "after_import None", result.stdout


def test_import_main_under_frozen_sets_sync_env_only_with_browser_flag() -> None:
    """frozen 入口：带 browser CLI 开关时 import 期置位；不带开关不动环境。"""
    code = (
        "import os, sys\n"
        "os.environ.pop('SCOPE_LOG_SYNC', None)\n"
        "sys.frozen = True\n"
        "import main\n"
        "print(os.environ.get('SCOPE_LOG_SYNC'))\n"
    )
    with_flag = _run_python(code, args=["--browser-status"])
    assert with_flag.returncode == 0, with_flag.stderr
    assert with_flag.stdout.strip() == "1", with_flag.stdout

    without_flag = _run_python(code)
    assert without_flag.returncode == 0, without_flag.stderr
    assert without_flag.stdout.strip() == "None", without_flag.stdout


def test_should_auto_sync_logging_predicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实入口判定：__main__ 或 frozen 才允许 import 期自动置位。"""
    monkeypatch.delattr(app_entry.sys, "frozen", raising=False)
    monkeypatch.setattr(app_entry, "__name__", "main")
    assert app_entry._should_auto_sync_logging() is False

    monkeypatch.setattr(app_entry, "__name__", "__main__")
    assert app_entry._should_auto_sync_logging() is True

    monkeypatch.setattr(app_entry, "__name__", "main")
    monkeypatch.setattr(app_entry.sys, "frozen", True, raising=False)
    assert app_entry._should_auto_sync_logging() is True





def test_exit_after_cli_only_exits_when_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    """mainbo 兜底：frozen 且 browser CLI 才 os._exit；开发环境正常返回。"""
    import mainbo

    exits: list[int] = []
    completed: list[int] = []
    flushed: list[str] = []
    monkeypatch.setattr(mainbo.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(
        mainbo.sys, "stdout", SimpleNamespace(flush=lambda: flushed.append("out"))
    )
    monkeypatch.setattr(
        mainbo.sys, "stderr", SimpleNamespace(flush=lambda: flushed.append("err"))
    )
    monkeypatch.setattr("loguru.logger.complete", lambda: completed.append(1))

    monkeypatch.setattr(mainbo.sys, "frozen", True, raising=False)
    mainbo.exit_after_cli(3)
    assert exits == [3]
    assert flushed == ["out", "err"]
    assert completed == [1]

    exits.clear()
    flushed.clear()
    completed.clear()
    monkeypatch.delattr(mainbo.sys, "frozen", raising=False)
    mainbo.exit_after_cli(3)
    assert exits == [] and flushed == [] and completed == []





