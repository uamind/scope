"""manifest / browsers.lock / 文件锁单测（计划书 §3.5 / §3.6 / §5.5 / 附录 B）。

三类必覆盖（任务验收口径）：

1. **原子写**：`manifest.json.tmp-<pid>` → `fsync` → `os.replace`；中途失败
   保留旧清单、不残留临时文件；并发读者永远读不到半份 JSON；
2. **并发写**：`mutate()` 在 `manifest.lock` 内串行，多进程各自登记不丢记录；
   `.install.lock` 跨进程互斥（抢不到 = `install_in_progress`）；
3. **损坏重建**：坏 JSON / 错 schema → 先备份 `manifest.corrupt-<ts>.json` 再重建，
   只丢元数据不删二进制；**读路径绝不写盘**（字节/mtime/目录项三重断言）。

跨进程用例用 `sys.executable -c` 起子解释器（cwd=仓库根、PYTHONPATH 指向仓库根），
因此在 uv/pytest 环境里跑的就是同一个解释器与同一份 venv，不依赖外部脚本。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import types as pytypes
from datetime import datetime
from pathlib import Path

import pytest

from libs.browser_provision import lock, manifest, types as bp

ROOT = Path(__file__).resolve().parents[1]


# ================================================================ 公共工具


def child_env() -> dict[str, str]:
    """子进程环境：让 `-c` 脚本能 import libs.*（cwd 已指向仓库根）。"""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(ROOT) if not existing else str(ROOT) + os.pathsep + existing
    return env


def run_child(code: str, *args: str, timeout: float = 90.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=str(ROOT),
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def spawn_child(code: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", code, *args],
        cwd=str(ROOT),
        env=child_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    """`<runtime>/browsers`（本模块所有 IO 入口的参数都是这个目录）。"""
    return manifest.browsers_dir(tmp_path)


def record(version: str = "1509", *, path: str | None = None, **kwargs) -> manifest.InstallRecord:
    payload = {
        "version": version,
        "path": path or f"firefox/{version}/firefox",
        "browser_version": "146.0.1",
        "size_bytes": 94371840,
        "sha256": "a" * 64,
    }
    payload.update(kwargs)
    return manifest.InstallRecord(**payload)


def manifest_with(version: str = "1509", *, selected: str | None = None) -> manifest.Manifest:
    man = manifest.empty(bp.HostInfo("darwin", "arm64", "3.12.8"))
    man = manifest.add_install(man, "firefox", record(version), now="2026-11-26T18:02:11+08:00")
    if selected is not None:
        man = manifest.set_selected(man, "firefox", selected)
    return man


# ================================================================ 一、原子写


def test_write_produces_appendix_shaped_json(root: Path):
    path = manifest.write(manifest_with(), root)
    raw = json.loads(path.read_text(encoding="utf-8"))

    assert list(raw) == ["schema_version", "host", "engines", "tofu_digests", "updated_at"]
    assert list(raw["engines"]) == ["chromium", "firefox"]
    assert raw["engines"]["chromium"] == {"selected": None, "installs": []}
    assert list(raw["host"]) == ["platform", "arch", "python"]

    install = raw["engines"]["firefox"]["installs"][0]
    assert list(install) == [
        "version",
        "browser_version",
        "source",
        "path",
        "sha256",
        "size_bytes",
        "installed_at",
        "verified_at",
        "status",
        "leases",
    ]
    assert install["source"] == bp.SOURCE_MANAGED
    assert install["status"] == manifest.STATUS_OK


def test_write_then_load_roundtrips(root: Path):
    original = manifest.add_install(
        manifest.empty(),
        "firefox",
        record(leases=(manifest.Lease(task_id="t-1", acquired_at="2026-11-26T18:03:00+08:00"),)),
    )
    manifest.write(original, root)

    loaded = manifest.load(root)
    restored = loaded.installs("firefox")[0]

    assert restored.version == "1509"
    assert restored.path == "firefox/1509/firefox"
    assert restored.browser_version == "146.0.1"
    assert restored.size_bytes == 94371840
    assert restored.leases[0].task_id == "t-1"
    assert loaded.host["platform"] == original.host["platform"]


def test_write_commits_through_tmp_pid_file(root: Path, monkeypatch):
    seen: dict[str, str] = {}
    real_replace = os.replace

    def spy(src, dst):
        seen["src"] = Path(src).name
        seen["dst"] = Path(dst).name
        return real_replace(src, dst)

    monkeypatch.setattr(manifest.os, "replace", spy)

    manifest.write(manifest_with(), root)

    assert seen["src"] == f"manifest.json.tmp-{os.getpid()}"
    assert seen["dst"] == "manifest.json"
    assert not list(root.glob("manifest.json.tmp-*"))


def test_write_failure_keeps_old_manifest_and_cleans_tmp(root: Path, monkeypatch):
    manifest.write(manifest_with(), root)
    before = (root / "manifest.json").read_bytes()

    def boom(src, dst):
        raise OSError("模拟磁盘写满")

    monkeypatch.setattr(manifest.os, "replace", boom)

    with pytest.raises(OSError):
        manifest.write(manifest.empty(), root)

    assert (root / "manifest.json").read_bytes() == before
    assert not list(root.glob("manifest.json.tmp-*"))
    assert manifest.load(root).installs("firefox")[0].version == "1509"


READER_CODE = textwrap.dedent(
    """
    import json, os, sys, time

    path, stop, ready = sys.argv[1], sys.argv[2], sys.argv[3]
    open(ready, "w").close()
    bad = 0
    reads = 0
    deadline = time.monotonic() + 15
    while not os.path.exists(stop) and time.monotonic() < deadline:
        try:
            with open(path, encoding="utf-8") as handle:
                json.load(handle)
            reads += 1
        except FileNotFoundError:
            pass
        except Exception:
            bad += 1
    print(bad, reads)
    """
)


def test_concurrent_readers_never_see_partial_json(root: Path, tmp_path: Path):
    """`os.replace` 保证「旧文件或新文件」，永远不会是半份。"""
    root.mkdir(parents=True)
    target = root / "manifest.json"
    manifest.write(manifest_with(), root)

    stop = tmp_path / "stop"
    ready = tmp_path / "ready"
    reader = spawn_child(READER_CODE, str(target), str(stop), str(ready))

    try:
        deadline = datetime.now().timestamp() + 10
        while not ready.exists() and datetime.now().timestamp() < deadline:
            continue

        filler = "x" * 40000
        for index in range(1, 41):
            padded = manifest.add_install(
                manifest.empty(),
                "firefox",
                record(version="1509", path=f"firefox/{index}/{filler}/firefox"),
            )
            manifest.write(padded, root)
    finally:
        stop.write_text("done", encoding="utf-8")
        out, err = reader.communicate(timeout=60)

    assert reader.returncode == 0, err
    bad, reads = (int(part) for part in out.split())
    assert bad == 0
    assert reads > 0, "读者一次都没读到，说明原子性用例没真正并发"


# ================================================================ 二、并发写


WRITER_CODE = textwrap.dedent(
    """
    import sys

    from libs.browser_provision import manifest as m

    root, version = sys.argv[1], sys.argv[2]

    def add(man):
        return m.add_install(
            man,
            "firefox",
            m.InstallRecord(version=version, path=f"firefox/{version}/firefox"),
        )

    m.mutate(root, add, timeout=30)
    """
)


def test_concurrent_writers_do_not_lose_installs(root: Path):
    root.mkdir(parents=True)
    versions = [f"15{index:02d}" for index in range(4)]
    children = [spawn_child(WRITER_CODE, str(root), version) for version in versions]

    for child in children:
        out, err = child.communicate(timeout=90)
        assert child.returncode == 0, f"{out}\n{err}"

    loaded = manifest.load(root)
    assert sorted(item.version for item in loaded.installs("firefox")) == sorted(versions)
    assert loaded.updated_at


PROBE_LOCK_CODE = textwrap.dedent(
    """
    import sys

    from libs.browser_provision import manifest as m

    root, which = sys.argv[1], sys.argv[2]
    guard = m.install_lock(root) if which == "install" else m.write_lock(root, timeout=0)
    print("free" if guard.acquire() else "busy")
    guard.release()
    """
)


def test_install_lock_is_exclusive_across_processes(root: Path):
    root.mkdir(parents=True)
    guard = manifest.install_lock(root)
    assert guard.acquire() is True
    try:
        busy = run_child(PROBE_LOCK_CODE, str(root), "install")
        assert busy.returncode == 0, busy.stderr
        assert busy.stdout.strip() == "busy"
    finally:
        guard.release()

    free = run_child(PROBE_LOCK_CODE, str(root), "install")
    assert free.stdout.strip() == "free"


def test_write_lock_is_exclusive_across_processes(root: Path):
    root.mkdir(parents=True)
    guard = manifest.write_lock(root, timeout=0)
    assert guard.acquire() is True
    try:
        busy = run_child(PROBE_LOCK_CODE, str(root), "write")
        assert busy.stdout.strip() == "busy"
    finally:
        guard.release()


def test_mutate_does_not_write_when_mutator_raises(root: Path):
    manifest.write(manifest_with(), root)
    before = (root / "manifest.json").read_bytes()

    def explode(man):
        raise RuntimeError("mutator 炸了")

    with pytest.raises(RuntimeError):
        manifest.mutate(root, explode, timeout=5)

    assert (root / "manifest.json").read_bytes() == before
    # 异常路径也必须释放写锁（否则后续 mutate 会全部超时）
    guard = manifest.write_lock(root, timeout=0)
    assert guard.acquire() is True
    guard.release()


def test_install_lock_context_manager_raises_install_in_progress(root: Path):
    root.mkdir(parents=True)
    holder = manifest.install_lock(root)
    assert holder.acquire() is True
    try:
        with pytest.raises(lock.LockBusy) as excinfo:
            with manifest.install_lock(root, timeout=0.05):
                pass
    finally:
        holder.release()

    assert excinfo.value.reason == "install_in_progress"


def test_file_lock_times_out_and_releases(root: Path):
    root.mkdir(parents=True)
    first = lock.FileLock(root / "x.lock")
    second = lock.FileLock(root / "x.lock", timeout=0.05)

    assert first.acquire() is True
    assert second.acquire() is False
    assert second.held is False
    first.release()
    assert second.acquire() is True
    second.release()


def test_file_lock_release_is_idempotent(root: Path):
    guard = lock.FileLock(root / "x.lock", timeout=0)
    guard.acquire()
    guard.release()
    guard.release()

    assert guard.held is False
    assert lock.FileLock(root / "x.lock", timeout=0).acquire() is True


def test_file_lock_windows_flavor_uses_msvcrt_locking(tmp_path: Path, monkeypatch):
    calls: list[tuple[int, int]] = []
    fake = pytypes.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=1, LK_LOCK=0)
    fake.locking = lambda fd, mode, nbytes: calls.append((mode, nbytes))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)

    guard = lock.FileLock(tmp_path / "windows.lock", flavor="windows")
    assert guard.acquire() is True
    guard.release()

    assert calls == [(2, 1), (1, 1)]
    # msvcrt.locking 需要已存在的字节区间：文件必须被补到 1 字节
    assert (tmp_path / "windows.lock").stat().st_size >= 1


def test_file_lock_posix_flavor_works(tmp_path: Path):
    guard = lock.FileLock(tmp_path / "posix.lock", flavor="posix", timeout=0)
    assert guard.acquire() is True
    guard.release()


# ================================================================ 三、损坏重建


def test_load_corrupt_is_read_only(root: Path):
    root.mkdir(parents=True)
    target = root / "manifest.json"
    target.write_text("{ 这不是 json", encoding="utf-8")
    before_bytes = target.read_bytes()
    before_mtime = target.stat().st_mtime_ns

    with pytest.raises(manifest.ManifestCorrupt) as excinfo:
        manifest.load(root)

    assert excinfo.value.reason == "manifest_corrupt"
    assert target.read_bytes() == before_bytes
    assert target.stat().st_mtime_ns == before_mtime
    assert sorted(item.name for item in root.iterdir()) == ["manifest.json"]


def test_schema_mismatch_raises_schema_error(root: Path):
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps({"schema_version": 2, "engines": {}}), encoding="utf-8"
    )

    with pytest.raises(manifest.ManifestSchemaError) as excinfo:
        manifest.load(root)

    assert excinfo.value.reason == "manifest_schema_mismatch"


def test_load_or_rebuild_backs_up_and_keeps_binaries(root: Path):
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("{ 坏掉的清单", encoding="utf-8")
    binary = root / "firefox" / "1509" / "firefox"
    binary.parent.mkdir(parents=True)
    binary.write_text("binary-bytes", encoding="utf-8")

    recovered = manifest.load_or_rebuild(root)

    assert recovered.installs("firefox") == ()
    backups = sorted(root.glob("manifest.corrupt-*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{ 坏掉的清单"
    assert binary.read_text(encoding="utf-8") == "binary-bytes"
    assert not (root / "manifest.json").exists()


def test_load_or_rebuild_then_mutate_writes_valid_manifest(root: Path):
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("not-json", encoding="utf-8")

    restored = manifest.mutate(
        root,
        lambda man: manifest.add_install(man, "firefox", record()),
        timeout=5,
    )

    assert restored.installs("firefox")[0].version == "1509"
    assert manifest.load(root).installs("firefox")[0].version == "1509"
    assert len(list(root.glob("manifest.corrupt-*.json"))) == 1


def test_repair_backs_up_and_writes_empty_manifest(root: Path):
    root.mkdir(parents=True)
    (root / "manifest.json").write_text("broken", encoding="utf-8")

    path = manifest.repair(root)
    backups = sorted(root.glob("manifest.corrupt-*.json"))

    assert path.is_file()
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "broken"
    assert manifest.load(root).installs("chromium") == ()


def test_corrupt_backup_names_are_unique(root: Path):
    root.mkdir(parents=True)
    stamp = datetime(2026, 11, 26, 18, 2, 11)

    first = manifest.corrupt_backup_path(root, now=stamp)
    assert first.name == "manifest.corrupt-20261126-180211.json"
    first.write_text("x", encoding="utf-8")

    second = manifest.corrupt_backup_path(root, now=stamp)
    second.write_text("y", encoding="utf-8")

    third = manifest.corrupt_backup_path(root, now=stamp)
    assert len({first.name, second.name, third.name}) == 3


def test_read_paths_never_write(root: Path):
    manifest.write(manifest_with(selected="1509"), root)
    target = root / "manifest.json"
    before_bytes = target.read_bytes()
    before_mtime = target.stat().st_mtime_ns
    before_names = sorted(item.name for item in root.iterdir())

    loaded = manifest.load(root)
    manifest.engine_status(loaded, "firefox")
    manifest.browser_records(loaded, "firefox")
    manifest.resolve_version(loaded, "firefox")
    manifest.resolve_version(loaded, "firefox", pinned="1509")
    manifest.highest_install(loaded, "firefox")
    manifest.find_install(loaded, "firefox", "1509")
    manifest.has_lease(loaded, "firefox", "1509")
    manifest.leases_for(loaded, "firefox", "1509")
    manifest.tofu_digest(loaded, "chromium/cft/1/linux64")
    loaded.engine("chromium")

    assert target.read_bytes() == before_bytes
    assert target.stat().st_mtime_ns == before_mtime
    assert sorted(item.name for item in root.iterdir()) == before_names


def test_layout_paths_match_plan(tmp_path: Path):
    runtime = tmp_path / "runtime"
    browsers = manifest.browsers_dir(runtime)

    assert manifest.browsers_dir() == Path(manifest.runtime_root()) / "browsers"
    assert manifest.browsers_dir(browsers) == browsers
    assert manifest.manifest_path(browsers) == browsers / "manifest.json"
    assert manifest.downloads_dir(browsers) == browsers / "downloads"
    assert manifest.install_lock_path(browsers) == browsers / ".install.lock"
    assert manifest.write_lock_path(browsers) == browsers / "manifest.lock"
    assert lock.lock_path(browsers) == browsers / "browsers.lock.json"


def test_default_runtime_root_is_logtools_running_path():
    from libs import logtools

    assert manifest.runtime_root() == Path(logtools.RUNNING_PATH)


def test_load_missing_manifest_is_empty_and_creates_nothing(tmp_path: Path):
    root = manifest.browsers_dir(tmp_path / "runtime")

    loaded = manifest.load(root)

    assert loaded.installs("firefox") == ()
    assert loaded.engines == {}
    assert not root.exists()


# ================================================================ schema 与视图


def test_parse_rejects_absolute_install_path(root: Path):
    man = manifest.add_install(
        manifest.empty(), "firefox", record(path="/etc/passwd")
    )
    payload = man.to_dict()

    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse(payload)


def test_parse_rejects_parent_escape(root: Path):
    man = manifest.add_install(
        manifest.empty(), "firefox", record(path="../../evil/firefox")
    )

    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse(man.to_dict())


def test_parse_rejects_unknown_engine(root: Path):
    payload = {"schema_version": 1, "engines": {"safari": {"selected": None, "installs": []}}}

    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse(payload)


def test_parse_rejects_duplicate_versions(root: Path):
    man = manifest.add_install(manifest.empty(), "firefox", record())
    payload = man.to_dict()
    payload["engines"]["firefox"]["installs"].append(record().to_dict())

    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse(payload)


def test_selected_pointing_to_missing_version_is_ignored(root: Path):
    payload = manifest_with().to_dict()
    payload["engines"]["firefox"]["selected"] = "9999"

    parsed = manifest.parse(payload)

    assert parsed.engine("firefox").selected is None


def test_parse_rejects_bool_schema_version():
    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse({"schema_version": True, "engines": {}})


def test_parse_rejects_bad_sha256(root: Path):
    man = manifest.add_install(manifest.empty(), "firefox", record(sha256="not-a-digest"))

    with pytest.raises(manifest.ManifestSchemaError):
        manifest.parse(man.to_dict())


def test_lease_requires_task_or_instance():
    with pytest.raises(manifest.ManifestSchemaError):
        manifest.Lease.from_dict({"task_id": "", "instance_id": ""})


def test_engine_status_maps_leases_to_ids(root: Path):
    man = manifest_with()
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-9")

    status = manifest.engine_status(man, "firefox")

    assert status.engine == "firefox"
    assert status.installs[0].leases == ("task:t-9",)
    assert status.selected is None


def test_tofu_digest_is_idempotent_and_mismatch_raises():
    man = manifest.record_tofu(manifest.empty(), "chromium/cft/145/linux64", "a" * 64)
    again = manifest.record_tofu(man, "chromium/cft/145/linux64", "a" * 64)

    assert again.tofu_digests["chromium/cft/145/linux64"] == "a" * 64
    with pytest.raises(manifest.TofuMismatch) as excinfo:
        manifest.record_tofu(man, "chromium/cft/145/linux64", "b" * 64)

    assert excinfo.value.reason == "tofu_mismatch"


def test_tofu_digest_roundtrips_through_disk(root: Path):
    man = manifest.record_tofu(manifest.empty(), "chromium/cft/145/linux64", "c" * 64)
    manifest.write(man, root)

    assert manifest.tofu_digest(manifest.load(root), "chromium/cft/145/linux64") == "c" * 64


# ================================================================ 租约与版本解析（§3.6）


def test_add_install_does_not_switch_selected():
    man = manifest.add_install(manifest.empty(), "firefox", record("1509"))
    man = manifest.set_selected(man, "firefox", "1509")

    man = manifest.add_install(man, "firefox", record("1511"))

    assert man.engine("firefox").selected == "1509"
    assert manifest.resolve_version(man, "firefox") == "1509"


def test_resolve_version_prefers_pinned_then_selected_then_highest():
    man = manifest.add_install(manifest.empty(), "firefox", record("1509"))
    man = manifest.add_install(man, "firefox", record("1511"))

    assert manifest.resolve_version(man, "firefox") == "1511"
    assert manifest.resolve_version(man, "firefox", pinned="1509") == "1509"

    man = manifest.set_selected(man, "firefox", "1509")
    assert manifest.resolve_version(man, "firefox") == "1509"


def test_resolve_version_pinned_missing_reports_reason():
    man = manifest.add_install(manifest.empty(), "firefox", record("1509"))

    with pytest.raises(manifest.ManifestError) as excinfo:
        manifest.resolve_version(man, "firefox", pinned="9999")

    assert excinfo.value.reason == "version_not_installed"


def test_resolve_version_without_installs_reports_not_installed():
    with pytest.raises(manifest.ManifestError) as excinfo:
        manifest.resolve_version(manifest.empty(), "firefox")

    assert excinfo.value.reason == "browser_not_installed"


def test_broken_install_is_skipped_by_resolution():
    man = manifest.add_install(manifest.empty(), "firefox", record("1509"))
    man = manifest.add_install(man, "firefox", record("1511"))
    man = manifest.mark_verified(man, "firefox", "1511", status=manifest.STATUS_BROKEN)

    assert manifest.resolve_version(man, "firefox") == "1509"

    broken_only = manifest.mark_verified(man, "firefox", "1509", status=manifest.STATUS_BROKEN)
    with pytest.raises(manifest.ManifestError) as excinfo:
        manifest.resolve_version(broken_only, "firefox")
    assert excinfo.value.reason == "browser_not_installed"


def test_acquire_lease_is_idempotent_and_release_by_task():
    man = manifest.add_install(manifest.empty(), "firefox", record())
    man = manifest.acquire_lease(
        man, "firefox", "1509", task_id="t-1", now="2026-11-26T18:03:00+08:00"
    )
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-1")

    assert len(manifest.leases_for(man, "firefox", "1509")) == 1
    assert manifest.has_lease(man, "firefox", "1509") is True

    man = manifest.release_lease(man, "firefox", "1509", task_id="t-1")
    assert manifest.has_lease(man, "firefox", "1509") is False

    # 释放不存在的租约是幂等的
    assert manifest.release_lease(man, "firefox", "1509", task_id="t-1") is man


def test_release_lease_requires_selector():
    man = manifest.add_install(manifest.empty(), "firefox", record())
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-1")

    with pytest.raises(manifest.LeaseError) as excinfo:
        manifest.release_lease(man, "firefox", "1509")

    assert excinfo.value.reason == "internal_error"
    assert manifest.has_lease(man, "firefox", "1509") is True

    cleared = manifest.release_lease(man, "firefox", "1509", all_leases=True)
    assert manifest.has_lease(cleared, "firefox", "1509") is False


def test_release_lease_by_instance_only_removes_that_instance():
    man = manifest.add_install(manifest.empty(), "firefox", record())
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-1")
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-2")

    man = manifest.release_lease(man, "firefox", "1509", task_id="t-2")

    assert [lease.id for lease in manifest.leases_for(man, "firefox", "1509")] == ["task:t-1"]


def test_remove_install_refuses_when_lease_held():
    man = manifest.add_install(manifest.empty(), "firefox", record())
    man = manifest.acquire_lease(man, "firefox", "1509", task_id="t-1")

    with pytest.raises(manifest.LeaseError) as excinfo:
        manifest.remove_install(man, "firefox", "1509")

    assert excinfo.value.reason == "lease_held"
    assert "t-1" in excinfo.value.detail


def test_remove_install_force_clears_selected():
    man = manifest_with(selected="1509")

    forced = manifest.remove_install(man, "firefox", "1509", force=True)

    assert forced.installs("firefox") == ()
    assert forced.engine("firefox").selected is None


def test_set_selected_rejects_broken_install():
    man = manifest.add_install(manifest.empty(), "firefox", record())
    man = manifest.mark_verified(man, "firefox", "1509", status=manifest.STATUS_BROKEN)

    with pytest.raises(manifest.ManifestError) as excinfo:
        manifest.set_selected(man, "firefox", "1509")

    assert excinfo.value.reason == "browser_broken"


def test_mark_verified_updates_status_and_timestamp():
    man = manifest.add_install(manifest.empty(), "firefox", record())

    verified = manifest.mark_verified(
        man, "firefox", "1509", status=manifest.STATUS_BROKEN, now="2026-11-26T19:00:00+08:00"
    )

    stored = verified.installs("firefox")[0]
    assert stored.status == manifest.STATUS_BROKEN
    assert stored.verified_at == "2026-11-26T19:00:00+08:00"
    assert verified.updated_at == "2026-11-26T19:00:00+08:00"


# ================================================================ 四、版本矩阵（browsers.lock.json）


def lock_payload(*entries: dict) -> dict:
    default = {
        "engine": "firefox",
        "source": lock.SOURCE_PLAYWRIGHT,
        "version": "1509",
        "browser_version": "146.0.1",
        "platform": "darwin",
        "arch": "arm64",
        "url": "https://cdn.playwright.dev/builds/firefox-mac-arm64.zip",
        "size_bytes": 94371840,
        "sha256": "a" * 64,
        "exe_relpath": "firefox/Nightly.app/Contents/MacOS/firefox",
        "strip_top_dir": True,
    }
    return {
        "schema_version": lock.LOCK_SCHEMA_VERSION,
        "generated_at": "2026-11-26",
        "generator": "tools/gen_browser_lock.py",
        "entries": [*entries] if entries else [default],
    }


def write_lock_file(root: Path, payload: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / lock.LOCK_FILE_NAME
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_lock_table_roundtrip(root: Path):
    write_lock_file(root, lock_payload())

    table = lock.load_lock(root)

    assert table.generated_at == "2026-11-26"
    assert table.entries[0].engine == "firefox"
    assert table.to_dict()["entries"][0]["strip_top_dir"] is True
    assert lock.try_load_lock(root) == table


def test_lock_versions_sorted_newest_first(root: Path):
    older = {**lock_payload()["entries"][0], "version": "1509", "sha256": "a" * 64}
    newer = {**lock_payload()["entries"][0], "version": "1511", "sha256": "b" * 64}
    write_lock_file(root, lock_payload(older, newer))

    table = lock.load_lock(root)

    assert table.versions("firefox", "darwin", "arm64") == ("1511", "1509")
    assert table.require("firefox", "darwin", "arm64").version == "1511"


def test_lock_coverage_and_missing_matrix(root: Path):
    write_lock_file(root, lock_payload())
    table = lock.load_lock(root)

    assert table.coverage() == {"firefox": (("darwin", "arm64"),)}
    missing = table.missing(lock.required_matrix())
    assert ("chromium", "win32", "x86_64") in missing
    assert ("firefox", "linux", "x86_64") in missing
    assert ("firefox", "darwin", "arm64") not in missing
    assert len(missing) == len(lock.required_matrix()) - 1


def test_lock_require_unsupported_platform(root: Path):
    write_lock_file(root, lock_payload())
    table = lock.load_lock(root)

    with pytest.raises(lock.LockTableError) as excinfo:
        table.require("chromium", "linux", "x86_64")

    assert excinfo.value.reason == "unsupported_platform"
    assert table.supports("firefox", "darwin", "arm64") is True


def test_lock_require_version_not_in_lock(root: Path):
    write_lock_file(root, lock_payload())
    table = lock.load_lock(root)

    with pytest.raises(lock.LockTableError) as excinfo:
        table.require("firefox", "darwin", "arm64", version="9999")

    assert excinfo.value.reason == "version_not_in_lock"


def test_lock_rejects_schema_version_mismatch(root: Path):
    payload = lock_payload()
    payload["schema_version"] = 2
    write_lock_file(root, payload)

    with pytest.raises(lock.LockTableError) as excinfo:
        lock.load_lock(root)

    assert excinfo.value.reason == "lock_schema_mismatch"


def test_lock_rejects_bool_schema_version(root: Path):
    payload = lock_payload()
    payload["schema_version"] = True

    with pytest.raises(lock.LockTableError):
        lock.parse_lock(payload)


def test_lock_rejects_http_url(root: Path):
    entry = {**lock_payload()["entries"][0], "url": "http://cdn.playwright.dev/x.zip"}

    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(entry))


def test_lock_rejects_bad_sha256(root: Path):
    entry = {**lock_payload()["entries"][0], "sha256": "abc"}

    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(entry))


def test_lock_allows_empty_digest_only_for_cft(root: Path):
    cft = {**lock_payload()["entries"][0], "source": lock.SOURCE_CFT, "sha256": ""}
    assert lock.parse_lock(lock_payload(cft)).entries[0].source == lock.SOURCE_CFT

    playwright_without_digest = {**lock_payload()["entries"][0], "sha256": ""}
    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(playwright_without_digest))


def test_lock_rejects_duplicate_entries(root: Path):
    entry = lock_payload()["entries"][0]
    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(entry, dict(entry)))


def test_lock_rejects_absolute_exe_relpath(root: Path):
    entry = {**lock_payload()["entries"][0], "exe_relpath": "/usr/bin/firefox"}

    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(entry))


def test_lock_rejects_non_positive_size(root: Path):
    entry = {**lock_payload()["entries"][0], "size_bytes": 0}

    with pytest.raises(lock.LockTableError):
        lock.parse_lock(lock_payload(entry))


def test_lock_missing_file_reports_lock_missing(root: Path):
    with pytest.raises(lock.LockTableError) as excinfo:
        lock.load_lock(root)

    assert excinfo.value.reason == "lock_missing"
    assert lock.try_load_lock(root) is None
