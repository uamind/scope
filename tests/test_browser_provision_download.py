"""下载 / 解压 / 安装编排单测（计划书 §5.2 / §5.3 / §5.5）。

覆盖口径（任务验收：≥12 条，含 416 / 500 / 中断 / 摘要不符 / zip-slip）：

- **download**：流式落盘、进度回调、Range 续传（206）、服务端忽略 Range（200 重写）、
  416 已完成、5xx 退避重试、重试耗尽、传输中断后续传、404 不重试、大小不符、
  摘要不符（删产物）、verify_artifact 语义、退避序列；
- **extract**：正常解压 + 权限位还原、主可执行补 0o755、zip-slip（绝对路径 / ..）、
  符号链接、条目数与总大小上限、目标越界、目标已存在、strip_top_dir、坏 zip、
  失败清理临时目录；
- **install**：状态机事件序列、真实 zip 端到端、dry-run 不联网、离线包、离线缺失、
  平台不支持、磁盘不足、安装互斥、摘要不符、探针失败（broken 保留文件）、
  skip_probe、幂等（已装不重下）、镜像改写（https/http/insecure）、
  forget（含 lease_held）、verify、cleanup_stale；
- **lock 表定位**（captain 追加）：打包资源命中、运行期覆盖优先、三处都缺时
  status 降级（warning + None）与 install 报 `lock_missing`。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import struct
import zipfile
from pathlib import Path

import httpx
import pytest

from libs.browser_provision import download, errors, extract, install, lock, manifest
from libs.browser_provision import types as bp

#: 一个「像可执行文件」的 Mach-O 头（内容本身不参与安装判定）。
MACHO = struct.pack("<II", 0xFEEDFACF, 0x0100000C) + b"\x00" * 8


# ================================================================ 构造工具


def build_zip_bytes(
    members: dict[str, bytes] | None = None,
    *,
    executable: str = "firefox/nightly/firefox",
) -> bytes:
    """构造一个最小安装包（默认含主可执行文件 + 4KB 填充，让续传用例有空间）。"""
    payload = dict(members if members is not None else {
        executable: MACHO,
        "firefox/padding.bin": b"P" * 4096,
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in payload.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o755) << 16
            archive.writestr(info, content)
    return buffer.getvalue()


PAYLOAD = build_zip_bytes()
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def write_zip(path: Path, members: dict[str, bytes], *, exec_members: tuple[str, ...] = ()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            info = zipfile.ZipInfo(name)
            mode = 0o755 if name in exec_members else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, content)
    return path


def write_symlink_zip(path: Path, link_name: str = "pkg/link") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        info = zipfile.ZipInfo(link_name)
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
    return path


def firefox_entry(**overrides) -> lock.LockEntry:
    data = {
        "engine": "firefox",
        "source": lock.SOURCE_PLAYWRIGHT,
        "version": "1509",
        "browser_version": "146.0.1",
        "platform": "darwin",
        "arch": "arm64",
        "url": "https://cdn.playwright.dev/builds/firefox-mac-arm64.zip",
        "size_bytes": len(PAYLOAD),
        "sha256": PAYLOAD_SHA,
        "exe_relpath": "firefox/nightly/firefox",
        "strip_top_dir": False,
    }
    data.update(overrides)
    return lock.LockEntry(**data)


def firefox_table(entry: lock.LockEntry | None = None) -> lock.LockTable:
    return lock.LockTable(entries=(entry or firefox_entry(),))


DARWIN = bp.HostInfo("darwin", "arm64", "3.12.8")


@pytest.fixture()
def browsers(tmp_path: Path) -> Path:
    return manifest.browsers_dir(tmp_path)


def serve_payload(payload: bytes = PAYLOAD, *, calls: list | None = None):
    """最简单的 MockTransport 处理器：忽略 Range 也能工作（200 全量）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request.headers.get("range"))
        return httpx.Response(
            200, headers={"Content-Length": str(len(payload))}, content=payload
        )

    return handler


def collect_events(sink: list) -> install.EventSink:
    def emit(event: install.InstallEvent) -> None:
        sink.append(event)

    return emit


# ================================================================ download


def test_download_happy_path(tmp_path: Path):
    dest = tmp_path / "pkg.zip"

    result = download.download(
        "https://example.test/pkg.zip",
        dest,
        expected_size=len(PAYLOAD),
        transport=httpx.MockTransport(serve_payload()),
    )

    assert dest.read_bytes() == PAYLOAD
    assert result.size_bytes == len(PAYLOAD)
    assert result.attempts == 1
    assert result.resumed_from == 0
    assert not Path(str(dest) + ".part").exists()


def test_download_reports_progress(tmp_path: Path):
    seen: list[download.DownloadProgress] = []

    download.download(
        "https://example.test/pkg.zip",
        tmp_path / "pkg.zip",
        transport=httpx.MockTransport(serve_payload()),
        on_progress=seen.append,
        chunk_size=1024,
    )

    assert seen
    assert seen[-1].downloaded == len(PAYLOAD)
    assert seen[-1].total == len(PAYLOAD)
    assert seen[-1].fraction == pytest.approx(1.0)
    assert all(item.attempt == 1 for item in seen)


def test_download_resumes_with_range(tmp_path: Path):
    dest = tmp_path / "pkg.zip"
    part = Path(str(dest) + ".part")
    part.write_bytes(PAYLOAD[:1000])
    ranges: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ranges.append(request.headers.get("range"))
        start = int(request.headers.get("range", "bytes=0-").split("=")[1].rstrip("-"))
        return httpx.Response(
            206,
            headers={"Content-Length": str(len(PAYLOAD) - start)},
            content=PAYLOAD[start:],
        )

    result = download.download(
        "https://example.test/pkg.zip",
        dest,
        expected_size=len(PAYLOAD),
        transport=httpx.MockTransport(handler),
    )

    assert ranges == ["bytes=1000-"]
    assert dest.read_bytes() == PAYLOAD
    assert result.resumed_from == 1000


def test_download_restarts_when_server_ignores_range(tmp_path: Path):
    dest = tmp_path / "pkg.zip"
    Path(str(dest) + ".part").write_bytes(PAYLOAD[:1000])

    result = download.download(
        "https://example.test/pkg.zip",
        dest,
        transport=httpx.MockTransport(serve_payload()),
    )

    assert dest.read_bytes() == PAYLOAD
    assert result.resumed_from == 1000  # 首次确实尝试过续传


def test_download_treats_416_with_complete_part_as_done(tmp_path: Path):
    dest = tmp_path / "pkg.zip"
    Path(str(dest) + ".part").write_bytes(PAYLOAD)
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("range"))
        return httpx.Response(416, headers={"Content-Range": f"bytes */{len(PAYLOAD)}"})

    result = download.download(
        "https://example.test/pkg.zip",
        dest,
        expected_size=len(PAYLOAD),
        transport=httpx.MockTransport(handler),
    )

    assert calls == [f"bytes={len(PAYLOAD)}-"]
    assert dest.read_bytes() == PAYLOAD
    assert result.size_bytes == len(PAYLOAD)


def test_download_retries_5xx_with_backoff(tmp_path: Path):
    sleeps: list[float] = []
    failures = {"left": 2}
    hits = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["count"] += 1
        if failures["left"] > 0:
            failures["left"] -= 1
            return httpx.Response(503)
        return httpx.Response(
            200, headers={"Content-Length": str(len(PAYLOAD))}, content=PAYLOAD
        )

    result = download.download(
        "https://example.test/pkg.zip",
        tmp_path / "pkg.zip",
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
    )

    assert result.attempts == 3
    assert hits["count"] == 3
    assert sleeps == [1.0, 2.0]


def test_download_gives_up_after_max_attempts(tmp_path: Path):
    sleeps: list[float] = []
    retries: list[tuple[int, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with pytest.raises(errors.DownloadError) as excinfo:
        download.download(
            "https://example.test/pkg.zip",
            tmp_path / "pkg.zip",
            transport=httpx.MockTransport(handler),
            sleep=sleeps.append,
            on_retry=lambda attempt, message: retries.append((attempt, message)),
        )

    assert excinfo.value.reason == "download_failed"
    assert sleeps == [1.0, 2.0]
    assert [attempt for attempt, _ in retries] == [1, 2]


class _FailingStream(httpx.SyncByteStream):
    """在 yield 若干块之后抛 `httpx.ReadError`，模拟传输中断。"""

    def __init__(self, chunks: list[bytes], fail_after: int) -> None:
        self._chunks = chunks
        self._fail_after = fail_after

    def __iter__(self):
        for index, chunk in enumerate(self._chunks):
            if index >= self._fail_after:
                raise httpx.ReadError("模拟断线")
            yield chunk


def test_download_resumes_after_stream_interruption(tmp_path: Path):
    dest = tmp_path / "pkg.zip"
    ranges: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        header = request.headers.get("range")
        ranges.append(header)
        if header is None:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(PAYLOAD))},
                stream=_FailingStream([PAYLOAD[:300], PAYLOAD[300:]], 1),
            )
        start = int(header.split("=")[1].rstrip("-"))
        return httpx.Response(
            206,
            headers={"Content-Length": str(len(PAYLOAD) - start)},
            content=PAYLOAD[start:],
        )

    result = download.download(
        "https://example.test/pkg.zip",
        dest,
        expected_size=len(PAYLOAD),
        transport=httpx.MockTransport(handler),
        sleep=lambda seconds: None,
    )

    assert ranges == [None, "bytes=300-"]
    assert dest.read_bytes() == PAYLOAD
    assert result.attempts == 2


def test_download_does_not_retry_client_errors(tmp_path: Path):
    hits = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["count"] += 1
        return httpx.Response(404)

    with pytest.raises(errors.DownloadError):
        download.download(
            "https://example.test/pkg.zip",
            tmp_path / "pkg.zip",
            transport=httpx.MockTransport(handler),
            sleep=lambda seconds: None,
        )

    assert hits["count"] == 1


def test_download_size_mismatch_keeps_part_and_fails(tmp_path: Path):
    dest = tmp_path / "pkg.zip"
    part = Path(str(dest) + ".part")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Length": "100"}, content=PAYLOAD[:100])

    with pytest.raises(errors.DownloadError):
        download.download(
            "https://example.test/pkg.zip",
            dest,
            expected_size=len(PAYLOAD),
            transport=httpx.MockTransport(handler),
            sleep=lambda seconds: None,
        )

    assert part.exists(), "中断/截断必须保留 .part 供下次续传"


def test_verify_artifact_detects_checksum_mismatch(tmp_path: Path):
    artifact = tmp_path / "pkg.zip"
    artifact.write_bytes(PAYLOAD)

    with pytest.raises(errors.ChecksumMismatch) as excinfo:
        download.verify_artifact(
            artifact,
            expected_size=len(PAYLOAD),
            expected_sha256="0" * 64,
        )

    assert excinfo.value.reason == "checksum_mismatch"
    assert not artifact.exists(), "坏包必须删除，不能留着让下次续传出错"


def test_verify_artifact_returns_digest(tmp_path: Path):
    artifact = tmp_path / "pkg.zip"
    artifact.write_bytes(PAYLOAD)

    info = download.verify_artifact(
        artifact, expected_size=len(PAYLOAD), expected_sha256=PAYLOAD_SHA
    )

    assert info.sha256 == PAYLOAD_SHA
    assert info.size_bytes == len(PAYLOAD)


def test_verify_artifact_missing_file(tmp_path: Path):
    with pytest.raises(errors.DownloadError) as excinfo:
        download.verify_artifact(tmp_path / "nope.zip")

    assert excinfo.value.reason == "artifact_missing"


def test_backoff_sequence_is_exponential():
    assert [download.backoff_seconds(n) for n in (1, 2, 3)] == [1.0, 2.0, 4.0]


# ================================================================ extract


def test_extract_writes_files_and_restores_exec_bit(tmp_path: Path):
    archive = write_zip(
        tmp_path / "pkg.zip",
        {"pkg/firefox": MACHO, "pkg/readme.txt": b"hi"},
        exec_members=("pkg/firefox",),
    )
    target = tmp_path / "browsers" / "firefox" / "1509"

    result = extract.extract(archive, target, within=tmp_path / "browsers")

    binary = target / "pkg" / "firefox"
    assert binary.read_bytes() == MACHO
    assert (target / "pkg" / "readme.txt").read_text(encoding="utf-8") == "hi"
    assert result.entries == 2
    assert os.name == "nt" or os.access(binary, os.X_OK)


def test_extract_adds_exec_bit_for_main_executable(tmp_path: Path):
    archive = write_zip(tmp_path / "pkg.zip", {"pkg/firefox": MACHO})
    target = tmp_path / "root" / "firefox" / "1509"

    extract.extract(
        archive,
        target,
        within=tmp_path / "root",
        executables=("pkg/firefox",),
    )

    binary = target / "pkg" / "firefox"
    assert os.name == "nt" or os.access(binary, os.X_OK)


def test_extract_rejects_absolute_path(tmp_path: Path):
    archive = write_zip(tmp_path / "evil.zip", {"/etc/passwd": b"x"})

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.extract(archive, tmp_path / "target", within=tmp_path)

    assert excinfo.value.reason == "zip_slip"


def test_extract_rejects_parent_traversal(tmp_path: Path):
    archive = write_zip(tmp_path / "evil.zip", {"../evil.txt": b"x"})

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.inspect_zip(archive)

    assert excinfo.value.reason == "zip_slip"


def test_extract_rejects_symlink_entries(tmp_path: Path):
    archive = write_symlink_zip(tmp_path / "evil.zip")

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.extract(archive, tmp_path / "target", within=tmp_path)

    assert excinfo.value.reason == "unsafe_entry"


def test_extract_rejects_too_many_entries(tmp_path: Path):
    archive = write_zip(tmp_path / "many.zip", {"a": b"1", "b": b"2", "c": b"3"})

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.inspect_zip(archive, max_entries=2)

    assert excinfo.value.reason == "limit_exceeded"


def test_extract_rejects_total_size_limit(tmp_path: Path):
    archive = write_zip(tmp_path / "bomb.zip", {"a": b"x" * 100})

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.inspect_zip(archive, max_total_bytes=10)

    assert excinfo.value.reason == "limit_exceeded"


def test_extract_rejects_target_outside_allowed_root(tmp_path: Path):
    archive = write_zip(tmp_path / "pkg.zip", {"a": b"x"})

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.extract(archive, tmp_path / "outside", within=tmp_path / "browsers")

    assert excinfo.value.reason == "unsafe_target"


def test_extract_refuses_existing_target(tmp_path: Path):
    archive = write_zip(tmp_path / "pkg.zip", {"a": b"x"})
    target = tmp_path / "browsers" / "firefox" / "1509"
    target.mkdir(parents=True)

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.extract(archive, target, within=tmp_path / "browsers")

    assert excinfo.value.reason == "target_exists"


def test_extract_strip_top_dir(tmp_path: Path):
    archive = write_zip(tmp_path / "pkg.zip", {"wrapper/firefox": MACHO})
    target = tmp_path / "browsers" / "firefox" / "1509"

    result = extract.extract(
        archive,
        target,
        within=tmp_path / "browsers",
        strip_top_dir=True,
        executables=("firefox",),
    )

    assert (target / "firefox").read_bytes() == MACHO
    assert result.top_level == "wrapper"


def test_extract_rejects_corrupt_zip(tmp_path: Path):
    archive = tmp_path / "broken.zip"
    archive.write_bytes(b"PK\x03\x04definitely-not-a-zip")

    with pytest.raises(errors.ExtractError) as excinfo:
        extract.extract(archive, tmp_path / "target", within=tmp_path)

    assert excinfo.value.reason == "extract_failed"


def test_extract_cleans_tmp_dir_on_failure(tmp_path: Path, monkeypatch):
    archive = write_zip(tmp_path / "pkg.zip", {"pkg/firefox": MACHO})

    def boom(destination, info):
        raise OSError("模拟磁盘写失败")

    monkeypatch.setattr(extract, "_apply_mode", boom)

    with pytest.raises(OSError):
        extract.extract(
            archive,
            tmp_path / "browsers" / "firefox" / "1509",
            within=tmp_path / "browsers",
        )

    leftovers = list((tmp_path / "browsers").glob("*.tmp-*"))
    assert leftovers == []
    assert not (tmp_path / "browsers" / "firefox" / "1509").exists()


# ================================================================ install


def run_install(
    browsers: Path,
    *,
    table: lock.LockTable | None = None,
    options: install.InstallOptions | None = None,
    **kwargs,
):
    events: list[install.InstallEvent] = []
    result = install.install(
        options or install.InstallOptions(engine="firefox"),
        browsers_root=browsers,
        lock_table=table if table is not None else firefox_table(),
        events=collect_events(events),
        host=kwargs.pop("host", DARWIN),
        disk_free=kwargs.pop("disk_free", lambda root: 10**12),
        environ=kwargs.pop("environ", {}),
        now=kwargs.pop("now", "2026-11-26T18:02:11+08:00"),
        **kwargs,
    )
    return result, events


def test_install_end_to_end_writes_manifest(browsers: Path):
    result, events = run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    states = [event.state for event in events]
    assert states[0] == install.STATE_PRECHECK
    assert install.STATE_DOWNLOADING in states
    assert install.STATE_VERIFYING in states
    assert install.STATE_EXTRACTING in states
    assert install.STATE_REGISTERING in states
    assert install.STATE_PROBING in states
    assert states[-1] == install.STATE_READY

    assert result.ok is True
    assert result.state == install.STATE_READY
    assert result.version == "1509"

    executable = Path(result.path)
    assert executable.is_file()
    assert executable.read_bytes() == MACHO

    stored = manifest.load(browsers).installs("firefox")[0]
    assert stored.version == "1509"
    assert stored.path == "firefox/1509/firefox/nightly/firefox"
    assert stored.sha256 == PAYLOAD_SHA
    assert stored.size_bytes == len(PAYLOAD)
    assert stored.status == manifest.STATUS_OK
    assert stored.installed_at == "2026-11-26T18:02:11+08:00"
    archive = browsers / "downloads" / "firefox-1509-darwin-arm64.zip"
    assert not Path(str(archive) + ".part").exists()


def test_install_progress_events_carry_bytes(browsers: Path):
    _, events = run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    progress = [
        event
        for event in events
        if event.state == install.STATE_DOWNLOADING and event.bytes_done
    ]
    assert progress
    assert progress[-1].bytes_done == len(PAYLOAD)
    assert progress[-1].bytes_total == len(PAYLOAD)


def test_install_dry_run_does_not_touch_network(browsers: Path):
    def explode(request: httpx.Request) -> httpx.Response:
        raise AssertionError("dry-run 不应该发请求")

    result, events = run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", dry_run=True),
        transport=httpx.MockTransport(explode),
    )

    assert result.state == install.STATE_IDLE
    assert "firefox-mac-arm64.zip" in (result.detail or "")
    assert [event.state for event in events] == [install.STATE_PRECHECK, install.STATE_IDLE]
    assert not (browsers / "downloads").exists()


def test_install_from_offline_dir(browsers: Path, tmp_path: Path):
    offline = tmp_path / "offline"
    offline.mkdir()
    (offline / "firefox-1509-darwin-arm64.zip").write_bytes(PAYLOAD)

    def explode(request: httpx.Request) -> httpx.Response:
        raise AssertionError("离线安装不应该发请求")

    result, _ = run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", offline_dir=str(offline)),
        transport=httpx.MockTransport(explode),
        prober=lambda engine, path: True,
    )

    assert result.ok is True
    assert manifest.load(browsers).installs("firefox")[0].sha256 == PAYLOAD_SHA


def test_install_offline_missing_artifact(browsers: Path, tmp_path: Path):
    offline = tmp_path / "offline"
    offline.mkdir()

    with pytest.raises(errors.OfflineArtifactMissing) as excinfo:
        run_install(
            browsers,
            options=install.InstallOptions(engine="firefox", offline_dir=str(offline)),
            transport=httpx.MockTransport(serve_payload()),
        )

    assert excinfo.value.reason == "offline_artifact_missing"


def test_install_unsupported_platform(browsers: Path):
    with pytest.raises(errors.ProvisionError) as excinfo:
        run_install(browsers, host=bp.HostInfo("linux", "x86_64", "3.12"))

    assert excinfo.value.reason == "unsupported_platform"


def test_install_disk_full(browsers: Path):
    with pytest.raises(errors.DiskFull) as excinfo:
        run_install(browsers, disk_free=lambda root: 1024)

    assert excinfo.value.reason == "disk_full"


def test_install_reports_install_in_progress(browsers: Path):
    browsers.mkdir(parents=True)
    guard = manifest.install_lock(browsers)
    assert guard.acquire() is True
    events: list[install.InstallEvent] = []
    try:
        with pytest.raises(errors.InstallInProgress) as excinfo:
            install.install(
                install.InstallOptions(engine="firefox"),
                browsers_root=browsers,
                lock_table=firefox_table(),
                events=collect_events(events),
                host=DARWIN,
                disk_free=lambda root: 10**12,
                environ={},
            )
    finally:
        guard.release()

    assert excinfo.value.reason == "install_in_progress"
    assert events[-1].state == install.STATE_FAILED
    assert events[-1].reason == "install_in_progress"


def test_install_checksum_mismatch_cleans_up(browsers: Path):
    bad = firefox_entry(sha256="0" * 64)

    with pytest.raises(errors.ChecksumMismatch) as excinfo:
        run_install(
            browsers,
            table=firefox_table(bad),
            transport=httpx.MockTransport(serve_payload()),
        )

    assert excinfo.value.reason == "checksum_mismatch"
    assert manifest.load(browsers).installs("firefox") == ()
    assert not (browsers / "downloads" / "firefox-1509-darwin-arm64.zip").exists()
    assert not (browsers / "firefox" / "1509").exists()


def test_install_probe_failure_keeps_files_and_marks_broken(browsers: Path):
    with pytest.raises(errors.ProbeFailed) as excinfo:
        run_install(
            browsers,
            transport=httpx.MockTransport(serve_payload()),
            prober=lambda engine, path: False,
        )

    assert excinfo.value.reason == "probe_failed"
    stored = manifest.load(browsers).installs("firefox")[0]
    assert stored.status == manifest.STATUS_BROKEN
    assert stored.abs_path(browsers).is_file(), "已下载但起不来：文件必须保留供排查"


def test_install_skip_probe_does_not_call_prober(browsers: Path):
    def explode(engine: str, path: str) -> bool:
        raise AssertionError("skip_probe 不应该调用探针")

    result, _ = run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", skip_probe=True),
        transport=httpx.MockTransport(serve_payload()),
        prober=explode,
    )

    assert result.ok is True


def test_install_is_idempotent_when_already_installed(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    def explode(request: httpx.Request) -> httpx.Response:
        raise AssertionError("已安装不应重复下载")

    result, _ = run_install(
        browsers,
        transport=httpx.MockTransport(explode),
        prober=lambda engine, path: True,
    )

    assert result.ok is True
    assert result.detail == "已安装，跳过"


def test_install_reports_retrying_events(browsers: Path):
    attempts = {"left": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        if attempts["left"] > 0:
            attempts["left"] -= 1
            return httpx.Response(503)
        return httpx.Response(
            200, headers={"Content-Length": str(len(PAYLOAD))}, content=PAYLOAD
        )

    _, events = run_install(
        browsers,
        transport=httpx.MockTransport(handler),
        prober=lambda engine, path: True,
        sleep=lambda seconds: None,
    )

    retrying = [event for event in events if event.state == install.STATE_RETRYING]
    assert len(retrying) == 1
    assert retrying[0].attempt == 1
    assert [event.state for event in events][-1] == install.STATE_READY


def test_install_missing_executable_removes_target(browsers: Path):
    package = build_zip_bytes({"firefox/something-else": MACHO})
    entry = firefox_entry(size_bytes=len(package), sha256=hashlib.sha256(package).hexdigest())

    with pytest.raises(errors.InvalidArtifact) as excinfo:
        run_install(
            browsers,
            table=firefox_table(entry),
            transport=httpx.MockTransport(serve_payload(package)),
        )

    assert excinfo.value.reason == "invalid_artifact"
    assert not (browsers / "firefox" / "1509").exists()
    assert manifest.load(browsers).installs("firefox") == ()


def test_install_applies_https_mirror(browsers: Path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, headers={"Content-Length": str(len(PAYLOAD))}, content=PAYLOAD)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", mirror="https://mirror.example/pw"),
        transport=httpx.MockTransport(handler),
        prober=lambda engine, path: True,
    )

    assert seen == ["https://mirror.example/pw/builds/firefox-mac-arm64.zip"]


def test_install_rejects_insecure_mirror(browsers: Path):
    with pytest.raises(errors.ProvisionError) as excinfo:
        run_install(
            browsers,
            options=install.InstallOptions(engine="firefox", mirror="http://mirror.example"),
        )

    assert excinfo.value.reason == "insecure_mirror"


def test_install_allows_http_mirror_when_explicitly_allowed(browsers: Path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, headers={"Content-Length": str(len(PAYLOAD))}, content=PAYLOAD)

    run_install(
        browsers,
        options=install.InstallOptions(
            engine="firefox", mirror="http://mirror.internal", allow_insecure_mirror=True
        ),
        transport=httpx.MockTransport(handler),
        prober=lambda engine, path: True,
    )

    assert seen == ["http://mirror.internal/builds/firefox-mac-arm64.zip"]


def test_install_uses_playwright_download_host_env(browsers: Path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, headers={"Content-Length": str(len(PAYLOAD))}, content=PAYLOAD)

    run_install(
        browsers,
        transport=httpx.MockTransport(handler),
        prober=lambda engine, path: True,
        environ={"PLAYWRIGHT_DOWNLOAD_HOST": "https://intranet.example"},
    )

    assert seen == ["https://intranet.example/builds/firefox-mac-arm64.zip"]


def test_install_rejects_invalid_mirror(browsers: Path):
    with pytest.raises(errors.ProvisionError) as excinfo:
        run_install(
            browsers,
            options=install.InstallOptions(engine="firefox", mirror="mirror.example"),
        )

    assert excinfo.value.reason == "invalid_mirror"


def test_install_locks_and_forgets(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )
    target = browsers / "firefox" / "1509"
    assert target.is_dir()

    result = install.forget("firefox", "1509", browsers_root=browsers)

    assert result.ok is True
    assert manifest.load(browsers).installs("firefox") == ()
    assert not target.exists()


def test_forget_refuses_when_lease_held(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )
    manifest.mutate(
        browsers,
        lambda man: manifest.acquire_lease(man, "firefox", "1509", task_id="t-1"),
    )

    with pytest.raises(errors.LeaseHeld) as excinfo:
        install.forget("firefox", "1509", browsers_root=browsers)

    assert excinfo.value.reason == "lease_held"
    assert (browsers / "firefox" / "1509").is_dir(), "有租约时不能删目录"


def test_verify_marks_broken_and_ok(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    broken = install.verify("firefox", "1509", browsers_root=browsers, prober=lambda e, p: False)
    assert broken.ok is False
    assert broken.reason == "probe_failed"
    assert manifest.load(browsers).installs("firefox")[0].status == manifest.STATUS_BROKEN

    ok = install.verify("firefox", "1509", browsers_root=browsers, prober=lambda e, p: True)
    assert ok.ok is True
    assert manifest.load(browsers).installs("firefox")[0].status == manifest.STATUS_OK


def test_verify_requires_prober(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    with pytest.raises(errors.ProbeFailed):
        install.verify("firefox", "1509", browsers_root=browsers, prober=None)


def test_cleanup_stale_only_removes_old_artifacts(browsers: Path):
    run_install(
        browsers,
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )
    downloads = browsers / "downloads"
    stale_part = downloads / "old.zip.part"
    stale_part.write_bytes(b"x")
    fresh_part = downloads / "new.zip.part"
    fresh_part.write_bytes(b"x")
    stale_tmp = browsers / "firefox" / "9999.tmp-1234"
    stale_tmp.mkdir(parents=True)

    now = 10_000_000.0
    os.utime(stale_part, (now - 90_000, now - 90_000))
    os.utime(stale_tmp, (now - 90_000, now - 90_000))
    os.utime(fresh_part, (now, now))

    removed = install.cleanup_stale(browsers, now=now)

    assert set(removed) == {stale_part, stale_tmp}
    assert fresh_part.exists()
    assert (browsers / "firefox" / "1509").is_dir(), "已登记的安装目录绝不能被清理"


# ================================================================ 错误码契约（§7.2）


def test_error_reasons_map_to_frozen_error_codes():
    expected = {
        "browser_not_installed": ("browser_launch_failed", 502),
        "browser_broken": ("browser_launch_failed", 502),
        "unsupported_platform": ("invalid_spec", 400),
        "install_in_progress": ("queue_full", 429),
        "download_failed": ("internal_error", 500),
        "checksum_mismatch": ("internal_error", 500),
        "disk_full": ("internal_error", 500),
        "offline_artifact_missing": ("internal_error", 500),
        "lease_held": ("instance_conflict", 409),
    }
    for reason, (code, status) in expected.items():
        assert errors.error_code_for(reason) == code
        assert errors.http_status_for(reason) == status


def test_unknown_reason_falls_back_to_internal_error():
    assert errors.error_code_for("something_new") == "internal_error"
    assert errors.http_status_for("something_new") == 500
    assert errors.ProvisionError("something_new").to_details() == {"reason": "something_new"}


def test_provision_error_details_include_engine_and_version():
    error = errors.ChecksumMismatch("坏包", engine="firefox", version="1509")

    assert error.err_code == "internal_error"
    assert error.http_status == 500
    assert error.to_details() == {
        "reason": "checksum_mismatch",
        "engine": "firefox",
        "version": "1509",
    }


# ================================================================ 下载代理模式（t19）


def record_trust_env(monkeypatch):
    """替换 `download.build_client`，记录每次构造客户端的 `trust_env` 取值。"""
    seen: list[bool] = []
    real = download.build_client

    def factory(**kwargs):
        seen.append(bool(kwargs.get("trust_env")))
        return real(**kwargs)

    monkeypatch.setattr(download, "build_client", factory)
    return seen


def test_install_system_proxy_mode_uses_environment_proxy(browsers: Path, monkeypatch):
    seen = record_trust_env(monkeypatch)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", download_proxy="system"),
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert seen == [True], "system 模式必须让 httpx 读系统/环境代理"


def test_install_none_proxy_mode_forces_direct(browsers: Path, monkeypatch):
    seen = record_trust_env(monkeypatch)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", download_proxy="none"),
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert seen == [False], "none 模式必须忽略环境里的代理变量"


def test_install_task_proxy_mode_is_direct_without_task_context(browsers: Path, monkeypatch):
    """task = 任务代理；安装发生在任务之前、无任务上下文 → 等价直连。"""
    seen = record_trust_env(monkeypatch)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox"),  # 默认 download_proxy="task"
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert seen == [False]


def test_invalid_download_proxy_falls_back_to_task_with_warning(browsers: Path, monkeypatch):
    seen = record_trust_env(monkeypatch)
    warnings: list[str] = []

    class _Recorder:
        def warning(self, message, *args):
            warnings.append(message.format(*args))

    monkeypatch.setattr(install, "logger", _Recorder())

    result, _ = run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", download_proxy="proxy-from-env"),
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert result.ok is True, "非法值不得让安装失败"
    assert seen == [False], "非法值按 task（无任务上下文=直连）处理"
    assert warnings and "browserDownloadProxy" in warnings[0]


def test_download_build_client_is_the_single_trust_env_entry(tmp_path: Path):
    """下载层自己的开关也要走 build_client（注入工厂能拦住 trust_env）。"""
    seen: list[bool] = []
    real = download.build_client

    def factory(**kwargs):
        seen.append(bool(kwargs.get("trust_env")))
        return real(**kwargs)

    result = download.download(
        "https://example.test/pkg.zip",
        tmp_path / "pkg.zip",
        transport=httpx.MockTransport(serve_payload()),
        client_factory=factory,
        trust_env=False,
    )

    assert result.size_bytes == len(PAYLOAD)
    assert seen == [False]


# ================================================================ 系统代理探测（t31）


def registry(values: dict[str, str]):
    """假注册表读取器：只认识给定的值名（不碰真注册表）。"""

    def reader(name: str) -> str | None:
        return values.get(name)

    return reader


def test_detect_system_proxy_reads_wininet_registry():
    """真机形态：ProxyEnable=1 + ProxyServer=127.0.0.1:10808 → http://127.0.0.1:10808。"""
    proxy = download.detect_system_proxy(
        "win32",
        {},
        registry_reader=registry(
            {"ProxyEnable": "1", "ProxyServer": "127.0.0.1:10808"}
        ),
    )

    assert proxy == "http://127.0.0.1:10808"


def test_detect_system_proxy_prefers_https_entry_in_multi_scheme_value():
    proxy = download.detect_system_proxy(
        "win32",
        {},
        registry_reader=registry(
            {
                "ProxyEnable": "1",
                "ProxyServer": "http=10.0.0.1:8080;https=10.0.0.2:8443",
            }
        ),
    )

    assert proxy == "http://10.0.0.2:8443"


def test_detect_system_proxy_falls_back_to_http_entry():
    proxy = download.detect_system_proxy(
        "win32",
        {},
        registry_reader=registry(
            {"ProxyEnable": "1", "ProxyServer": "http=10.0.0.1:8080;ftp=10.0.0.9:21"}
        ),
    )

    assert proxy == "http://10.0.0.1:8080"


def test_detect_system_proxy_ignores_disabled_or_empty_registry():
    assert (
        download.detect_system_proxy(
            "win32",
            {},
            registry_reader=registry({"ProxyEnable": "0", "ProxyServer": "127.0.0.1:10808"}),
        )
        is None
    )
    assert (
        download.detect_system_proxy(
            "win32", {}, registry_reader=registry({"ProxyEnable": "1", "ProxyServer": ""})
        )
        is None
    )
    assert download.detect_system_proxy("win32", {}, registry_reader=registry({})) is None


def test_detect_system_proxy_environment_wins_over_registry():
    proxy = download.detect_system_proxy(
        "win32",
        {"HTTPS_PROXY": "http://env-proxy:3128"},
        registry_reader=registry({"ProxyEnable": "1", "ProxyServer": "127.0.0.1:10808"}),
    )

    assert proxy == "http://env-proxy:3128"


def test_detect_system_proxy_reads_registry_only_on_windows():
    consulted: list[str] = []

    def reader(name: str) -> str | None:
        consulted.append(name)
        return "127.0.0.1:10808"

    for platform in ("darwin", "linux"):
        assert download.detect_system_proxy(platform, {}, registry_reader=reader) is None
        assert (
            download.detect_system_proxy(
                platform, {"HTTP_PROXY": "http://env:1234"}, registry_reader=reader
            )
            == "http://env:1234"
        )

    # macOS/Linux 只认环境变量：注册表读取函数一次都不该被调用
    assert consulted == []


def test_detect_system_proxy_honours_proxy_override():
    values = {
        "ProxyEnable": "1",
        "ProxyServer": "127.0.0.1:10808",
        "ProxyOverride": "*.local;cdn.playwright.dev;<local>",
    }

    assert (
        download.detect_system_proxy(
            "win32", {}, registry_reader=registry(values), target_host="cdn.playwright.dev"
        )
        is None
    )
    assert download.detect_system_proxy(
        "win32", {}, registry_reader=registry(values), target_host="example.com"
    ) == "http://127.0.0.1:10808"


def capture_client_kwargs(monkeypatch) -> list[dict]:
    """记录 `build_client` 收到的 kwargs，并摘掉 `proxy` 后再真正建 client。

    测试机器上没有本地代理在跑：断言「传了什么」之后必须把 `proxy` 置空，
    否则 httpx 会真的去连 127.0.0.1:10808（连接被拒），MockTransport 也就接管不了了。
    """
    seen: list[dict] = []
    real = download.build_client

    def factory(**kwargs):
        seen.append(dict(kwargs))
        kwargs["proxy"] = None
        return real(**kwargs)

    monkeypatch.setattr(download, "build_client", factory)
    return seen


def test_install_system_mode_passes_detected_wininet_proxy(browsers: Path, monkeypatch):
    """system 模式：环境变量缺失时把 WinINET 代理显式传给 httpx。"""
    detected: list[str | None] = []

    def fake_detect(platform_name=None, environ=None, registry_reader=None, **kwargs):
        detected.append(platform_name)
        return "http://127.0.0.1:10808"

    monkeypatch.setattr(download, "detect_system_proxy", fake_detect)
    seen = capture_client_kwargs(monkeypatch)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", download_proxy="system"),
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert seen and seen[0]["proxy"] == "http://127.0.0.1:10808"
    assert seen[0]["trust_env"] is True
    assert detected == [DARWIN.platform_name]


def test_system_mode_logs_wininet_proxy(browsers: Path, monkeypatch):
    monkeypatch.setattr(
        download,
        "detect_system_proxy",
        lambda platform_name=None, environ=None, registry_reader=None, **kwargs: (
            "http://127.0.0.1:10808"
        ),
    )
    messages: list[str] = []

    class _Recorder:
        def debug(self, message, *args):
            messages.append(message.format(*args))

        def warning(self, message, *args):
            messages.append(message.format(*args))

    monkeypatch.setattr(install, "logger", _Recorder())
    capture_client_kwargs(monkeypatch)

    run_install(
        browsers,
        options=install.InstallOptions(engine="firefox", download_proxy="system"),
        transport=httpx.MockTransport(serve_payload()),
        prober=lambda engine, path: True,
    )

    assert any("使用系统代理 127.0.0.1:10808（来源：WinINET）" in text for text in messages)


def test_system_mode_skips_detection_when_environment_proxy_present(monkeypatch):
    """环境变量已配时不再探测 WinINET（交给 httpx 的 trust_env）。"""
    calls: list[object] = []

    def fake_detect(*args, **kwargs):
        calls.append(args)
        return "http://127.0.0.1:10808"

    monkeypatch.setattr(download, "detect_system_proxy", fake_detect)

    assert (
        install.download_proxy_url(
            "system", platform_name="win32", environ={"HTTPS_PROXY": "http://env:3128"}
        )
        is None
    )
    assert calls == []


def test_non_system_modes_never_use_detected_proxy(monkeypatch):
    monkeypatch.setattr(
        download,
        "detect_system_proxy",
        lambda *args, **kwargs: "http://127.0.0.1:10808",
    )

    assert install.download_proxy_url("none", platform_name="win32", environ={}) is None
    assert install.download_proxy_url("task", platform_name="win32", environ={}) is None


def test_download_failure_hints_system_proxy(browsers: Path, monkeypatch):
    """连接类失败 + 机器上其实有代理 + 本次不是 system → detail 追加可行动提示。"""
    monkeypatch.setattr(
        download,
        "detect_system_proxy",
        lambda platform_name=None, environ=None, registry_reader=None, **kwargs: (
            "http://127.0.0.1:10808"
        ),
    )

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[WinError 10054] 远程主机强迫关闭了一个现有的连接")

    with pytest.raises(errors.DownloadError) as excinfo:
        run_install(
            browsers,
            transport=httpx.MockTransport(refuse),
            sleep=lambda seconds: None,
        )

    detail = excinfo.value.detail
    assert "检测到系统代理 http://127.0.0.1:10808" in detail
    assert "browserDownloadProxy=system 重试" in detail


def test_system_mode_failure_does_not_repeat_proxy_hint(browsers: Path, monkeypatch):
    monkeypatch.setattr(
        download,
        "detect_system_proxy",
        lambda platform_name=None, environ=None, registry_reader=None, **kwargs: (
            "http://127.0.0.1:10808"
        ),
    )

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    capture_client_kwargs(monkeypatch)

    with pytest.raises(errors.DownloadError) as excinfo:
        run_install(
            browsers,
            options=install.InstallOptions(engine="firefox", download_proxy="system"),
            transport=httpx.MockTransport(refuse),
            sleep=lambda seconds: None,
        )

    assert "browserDownloadProxy=system 重试" not in excinfo.value.detail


def test_checksum_failure_does_not_claim_proxy_problem(browsers: Path, monkeypatch):
    """摘要不符是数据问题，不该提示「换代理」误导用户。"""
    monkeypatch.setattr(
        download,
        "detect_system_proxy",
        lambda platform_name=None, environ=None, registry_reader=None, **kwargs: (
            "http://127.0.0.1:10808"
        ),
    )
    bad = firefox_entry(sha256="0" * 64)

    with pytest.raises(errors.ChecksumMismatch) as excinfo:
        run_install(
            browsers,
            table=firefox_table(bad),
            transport=httpx.MockTransport(serve_payload()),
        )

    assert "browserDownloadProxy=system" not in excinfo.value.detail


# ================================================================ lock 表定位（captain 追加）


def lock_payload(entries: list[dict] | None = None) -> dict:
    return {
        "schema_version": lock.LOCK_SCHEMA_VERSION,
        "generated_at": "2026-11-26",
        "generator": "tools/gen_browser_lock.py",
        "entries": entries
        if entries is not None
        else [
            {
                "engine": "firefox",
                "source": "playwright",
                "version": "1509",
                "browser_version": "146.0.1",
                "platform": "darwin",
                "arch": "arm64",
                "url": "https://cdn.playwright.dev/builds/firefox-mac-arm64.zip",
                "size_bytes": 1024,
                "sha256": "a" * 64,
                "exe_relpath": "firefox/nightly/firefox",
                "strip_top_dir": False,
            }
        ],
    }


def install_packaged_table(resource_root: Path) -> Path:
    target = resource_root / "libs" / "browser_provision" / lock.LOCK_FILE_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(lock_payload()), encoding="utf-8")
    return target


def test_lock_resolution_prefers_runtime_override(tmp_path: Path, monkeypatch):
    from libs import logtools

    resource_root = tmp_path / "resource"
    packaged = install_packaged_table(resource_root)
    monkeypatch.setattr(logtools, "RESOURCE_PATH", resource_root)
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "nowhere")

    browsers = tmp_path / "runtime" / "browsers"
    browsers.mkdir(parents=True)
    override = browsers / lock.LOCK_FILE_NAME
    override.write_text(
        json.dumps(lock_payload([{**lock_payload()["entries"][0], "version": "1511"}])),
        encoding="utf-8",
    )

    location = lock.resolve_table(browsers)

    assert location.origin == lock.LOCK_ORIGIN_RUNTIME
    assert location.path == override
    assert location.exists is True
    assert lock.load_resolved_lock(browsers, warn=lambda message: None).versions(
        "firefox", "darwin", "arm64"
    ) == ("1511",)
    assert packaged.exists()


def test_lock_resolution_falls_back_to_packaged_resource(tmp_path: Path, monkeypatch):
    from libs import logtools

    resource_root = tmp_path / "resource"
    packaged = install_packaged_table(resource_root)
    monkeypatch.setattr(logtools, "RESOURCE_PATH", resource_root)
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "nowhere")

    browsers = tmp_path / "runtime" / "browsers"  # 运行期覆盖不存在

    location = lock.resolve_table(browsers)

    assert location.origin == lock.LOCK_ORIGIN_PACKAGED
    assert location.path == packaged
    assert lock.require_lock(browsers).versions("firefox", "darwin", "arm64") == ("1509",)


def test_lock_missing_degrades_for_status_but_fails_install(tmp_path: Path, monkeypatch):
    from libs import logtools

    monkeypatch.setattr(logtools, "RESOURCE_PATH", tmp_path / "empty-resource")
    monkeypatch.setattr(lock, "SOURCE_TABLE_DIR", tmp_path / "empty-source")

    browsers = tmp_path / "runtime" / "browsers"
    warnings: list[str] = []

    assert lock.resolve_table(browsers).exists is False
    assert lock.load_resolved_lock(browsers, warn=warnings.append) is None
    assert warnings and "browsers.lock.json" in warnings[0]

    with pytest.raises(lock.LockTableError) as excinfo:
        lock.require_lock(browsers)
    assert excinfo.value.reason == "lock_missing"

    with pytest.raises(errors.ProvisionError) as excinfo:
        install.plan_install(
            install.InstallOptions(engine="firefox"),
            browsers_root=browsers,
            host=DARWIN,
            disk_free=lambda root: 10**12,
            environ={},
        )
    assert excinfo.value.reason == "lock_missing"
