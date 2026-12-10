"""浏览器供给路由单元测试（计划书 §7.1 / §7.2 / §7.4，T9）。

覆盖验收口径：

- GET /api/v1/browsers：两引擎候选全表 + 选中结论 + 托管安装；每个候选带
  warnings[]，selected 为 null 时带 explanation；路径按 config:read 脱敏；
- POST /api/v1/browsers/install：202 + job_id，**真的起子进程**（注入子进程工厂断言
  目标函数与规格），precheck 失败按既有错误码 + details.reason 返回；
- GET /install/{job_id} 与 /events：状态机快照 + SSE 帧（browser.install.*）；
- POST /verify：真启动探针（注入替身），成功/失败都回写 manifest 状态；
- DELETE /{engine}/{version}：删记录 + 删目录，有租约 409 lease_held；
- browser_installs（schema v3）：独立落库、进度夹紧、重启恢复；
- /healthz 的 BrowserStatus 三字段形状不变。

所有下载/探针都用替身：测试不联网、不启动真实浏览器。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.audit import REDACTED_PATH
from api_service.auth import generate_api_token, hash_token, make_salt, token_prefix_of
from api_service.config import APISettings
from api_service.main import create_app
from api_service.models import BrowserInstallRequest
from api_service.routers import browsers as browsers_module
from libs.browser_provision import errors as provision_errors
from libs.browser_provision import install as provision_install
from libs.browser_provision import lock as provision_lock
from libs.browser_provision import manifest as manifest_mod
from libs.browser_provision import resolve as provision_resolve
from libs.browser_provision import types as provision_types
from libs.browser_provision import validate as provision_validate

#: 统一信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}
#: 当前宿主（lock 表条目要按真实平台写，测试才跨平台可跑）
HOST = provision_types.host_info()
#: 测试用版本号（与 lock 表条目一致）
VERSION = "145.0.7632.6"
#: Firefox 测试版本
FIREFOX_VERSION = "1509"


# --------------------------------------------------------------------------- #
# 夹具与替身
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path) -> APISettings:
    """构造指向临时目录的配置（数据目录与运行目录都在 tmp 下）。"""
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


def lock_entry(
    engine: str,
    *,
    version: str = VERSION,
    platform: str | None = None,
    arch: str | None = None,
    source: str = "cft",
    exe_relpath: str | None = None,
) -> dict[str, Any]:
    """构造一条 lock 表条目（默认按当前宿主平台/架构写）。"""
    digest = "a" * 64 if source == "cft" else "b" * 64
    return {
        "engine": engine,
        "source": source,
        "version": version,
        "browser_version": version,
        "platform": platform or HOST.platform_name,
        "arch": arch or HOST.arch,
        "url": f"https://mirror.example/{engine}-{version}.zip",
        "size_bytes": 1024,
        "sha256": digest,
        "exe_relpath": exe_relpath
        or ("chrome-linux64/chrome" if engine == "chromium" else "firefox/firefox"),
        "strip_top_dir": False,
    }


def write_lock_table(
    runtime_dir: Path, entries: list[dict[str, Any]] | None = None
) -> Path:
    """在 <runtime>/browsers/browsers.lock.json 写一份版本矩阵（运行期覆盖优先）。"""
    browsers = Path(runtime_dir) / "browsers"
    browsers.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "generated_at": "2026-11-27T00:00:00Z",
        "generator": "tests",
        "entries": entries
        if entries is not None
        else [lock_entry("chromium"), lock_entry("firefox", version=FIREFOX_VERSION, source="playwright")],
    }
    path = browsers / "browsers.lock.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def prepare_runtime(tmp_path: Path, *, lock_entries: list[dict[str, Any]] | None = None) -> APISettings:
    """造运行目录（版本矩阵 + API 目录），返回配置。"""
    write_lock_table(tmp_path, lock_entries)
    return make_settings(tmp_path)


def write_manifest(
    runtime_dir: Path,
    *,
    engine: str = "chromium",
    version: str = VERSION,
    status: str = "ok",
    leases: tuple[str, ...] = (),
) -> tuple[Path, manifest_mod.InstallRecord]:
    """在 manifest 登记一条托管安装，并把可执行文件真的落到磁盘上。"""
    browsers = manifest_mod.browsers_dir(runtime_dir)
    record = manifest_mod.InstallRecord(
        version=version,
        path=f"{engine}/{version}/bin/browser",
        browser_version=version,
        source=provision_types.SOURCE_MANAGED,
        sha256="c" * 64,
        size_bytes=12345,
        installed_at="2026-11-27T00:00:00+08:00",
        verified_at="2026-11-27T00:00:00+08:00",
        status=status,
    )
    manifest_mod.mutate(
        browsers, lambda man: manifest_mod.add_install(man, engine, record)
    )
    for holder in leases:
        manifest_mod.mutate(
            browsers,
            lambda man, holder=holder: manifest_mod.acquire_lease(
                man, engine, version, task_id=holder
            ),
        )
    executable = browsers / record.path
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    return browsers, record


@contextmanager
def running_client(settings: APISettings, **app_kwargs: Any) -> Iterator[tuple[TestClient, Any]]:
    """构造 app 并进入 lifespan；退出时释放 SQLite 连接。"""
    application = create_app(settings, **app_kwargs)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client, application
    finally:
        storage.close_connections()


def admin_headers(settings: APISettings) -> dict[str, str]:
    """读取首次启动写入的 admin token。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    return {"Authorization": f"Bearer {token}"}


def scoped_headers(settings: APISettings, scopes: list[str]) -> dict[str, str]:
    """登记一个受限 token 并返回鉴权头。"""
    token = generate_api_token()
    salt = make_salt()
    storage.create_api_token(
        name="browsers-test",
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=scopes,
        db_path=settings.db_path,
    )
    return {"Authorization": f"Bearer {token}"}


class FakeProcess:
    """假子进程：join() 阻塞到 finish()/terminate()，供看护线程断言终态补写。"""

    def __init__(self, spec: browsers_module.InstallSpawnSpec, *, exitcode: int = 0) -> None:
        self.spec = spec
        self.pid = 4242
        self.exitcode = exitcode
        self._done = threading.Event()

    def join(self, timeout: float | None = None) -> None:
        self._done.wait(timeout)

    def start(self) -> None:
        """multiprocessing.Process 兼容：假进程不需要真的启动。"""

    def is_alive(self) -> bool:
        return not self._done.is_set()

    def terminate(self) -> None:
        self.exitcode = -15
        self._done.set()

    def kill(self) -> None:
        self.terminate()

    def finish(self, exitcode: int = 0) -> None:
        self.exitcode = exitcode
        self._done.set()


class SpawnRecorder:
    """记录子进程规格的假 spawn 工厂（可配置成直接抛异常）。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.specs: list[browsers_module.InstallSpawnSpec] = []
        self.processes: list[FakeProcess] = []
        self.fail = fail

    def __call__(self, spec: browsers_module.InstallSpawnSpec) -> FakeProcess:
        self.specs.append(spec)
        if self.fail:
            raise RuntimeError("spawn boom")
        process = FakeProcess(spec)
        self.processes.append(process)
        return process


def wait_until(predicate: Any, *, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """轮询直到 predicate() 为真（看护线程是异步的，测试需要等它写完）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def job_row(settings: APISettings, job_id: str) -> dict[str, Any]:
    """读任务行（断言用，读不到直接失败）。"""
    row = storage.get_browser_install(job_id, settings.db_path)
    assert row is not None, job_id
    return row


def fake_report(
    *,
    chromium: list[provision_types.BrowserCandidate] | None = None,
    firefox: list[provision_types.BrowserCandidate] | None = None,
) -> provision_resolve.ProvisionReport:
    """按候选列表构造 ProvisionReport（替掉真实探测，测试断言视图逻辑）。"""
    candidates = [*(chromium or ()), *(firefox or ())]
    return provision_resolve.resolve_all(candidates, host_arch=HOST.arch)


def candidate(
    engine: str = "chromium",
    *,
    source: str = provision_types.SOURCE_SYSTEM,
    path: str = "/opt/browser/chrome",
    ok: bool = True,
    reason: str = provision_types.REASON_OK,
    channel: str = provision_types.CHANNEL_STABLE,
    version: str = "145.0.7632.46",
) -> provision_types.BrowserCandidate:
    """构造一个已过/未过闸门的候选。"""
    return provision_types.BrowserCandidate(
        engine=engine,
        source=source,
        path=path,
        channel=channel,
        version=version,
        arch=HOST.arch,
        ok=ok,
        reason=reason,
        detail="符号链接 -> /opt/browser/chrome",
    )


# --------------------------------------------------------------------------- #
# 1. GET /api/v1/browsers
# --------------------------------------------------------------------------- #


def test_browsers_status_returns_envelope_with_full_shape(tmp_path: Path) -> None:
    """状态端点：信封 + 两引擎候选全表 + 选中结论 + lock/manifest/host。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0 and body["err_code"] is None
    assert body["request_id"].startswith("req_")

    data = body["data"]
    assert set(data) == {
        "checked_at",
        "host",
        "paths_masked",
        "available",
        "selected",
        "engines",
        "lock",
        "manifest",
        "warnings",
    }
    assert data["host"]["platform"] == HOST.platform_name
    assert data["host"]["arch"] == HOST.arch
    assert data["paths_masked"] is False  # admin 带 config:read
    assert [item["engine"] for item in data["engines"]] == list(provision_types.ENGINES)
    assert set(data["selected"]) == set(provision_types.ENGINES)
    assert data["lock"]["found"] is True
    assert data["lock"]["platform"] == HOST.platform_name
    assert data["lock"]["versions"]["chromium"] == [VERSION]
    assert data["manifest"]["schema_version"] == manifest_mod.SCHEMA_VERSION
    assert isinstance(data["warnings"], list)

    for engine in data["engines"]:
        assert set(engine) == {
            "engine",
            "available",
            "selected",
            "reason",
            "explanation",
            "candidates",
            "installs",
            "lock_versions",
            "warnings",
        }
        # t1 复核要求：每个候选都必须带 warnings[]，selected 为 null 必须有 explanation
        for item in engine["candidates"]:
            assert {"source", "channel", "version", "ok", "reason", "warnings"} <= set(item)
            assert isinstance(item["warnings"], list)
        if engine["selected"] is None:
            assert engine["explanation"], engine["engine"]
            assert engine["reason"] in {
                provision_types.SELECTION_NO_CANDIDATE,
                provision_types.SELECTION_ALL_REJECTED,
            }


def test_browsers_status_masks_paths_without_config_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有 config:read 时路径一律 <redacted-path>、detail 为 null（不泄漏本机布局）。"""
    settings = prepare_runtime(tmp_path)
    report = fake_report(chromium=[candidate()])
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )
    monkeypatch.setattr(browsers_module, "paths_masked_for", lambda context: True)

    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["paths_masked"] is True
    chromium = data["engines"][0]
    assert chromium["selected"]["path"] == REDACTED_PATH
    assert chromium["selected"]["detail"] is None
    rendered = json.dumps(data, ensure_ascii=False)
    assert "/opt/browser/chrome" not in rendered
    assert "/Users/" not in rendered and "/private/" not in rendered


def test_build_status_masks_paths_and_explanation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """build_status(masked=True) 同时抹掉候选路径、install 路径与 explanation 里的路径。"""
    settings = prepare_runtime(tmp_path)
    browsers, _record = write_manifest(tmp_path)
    assert browsers.is_dir()
    rejected = candidate("firefox", ok=False, reason=provision_types.REASON_NOT_EXECUTABLE)
    report = fake_report(firefox=[rejected])
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )

    data = browsers_module.build_status(settings, masked=True)

    firefox = data.engines[1]
    assert firefox.engine == "firefox"
    assert firefox.selected is None
    assert firefox.reason == provision_types.SELECTION_ALL_REJECTED
    assert "候选全部被闸门拦下" in firefox.explanation
    assert rejected.path not in firefox.explanation
    assert REDACTED_PATH in firefox.explanation
    for item in firefox.candidates:
        assert item.path == REDACTED_PATH
        assert item.detail is None
    assert data.paths_masked is True
    assert data.lock.path == REDACTED_PATH
    for engine in data.engines:
        for install in engine.installs:
            assert install.path in {None, REDACTED_PATH}


def test_browsers_status_explains_why_none_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """selected 为 null：no_candidate 与 all_rejected 两种 explanation 都要有内容。"""
    settings = prepare_runtime(tmp_path)
    report = fake_report(
        chromium=[],
        firefox=[
            candidate(
                "firefox",
                ok=False,
                reason=provision_types.REASON_NOT_PLAYWRIGHT_BUILD,
            )
        ],
    )
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )
    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    data = response.json()["data"]
    chromium = data["engines"][0]
    firefox = data["engines"][1]
    assert chromium["available"] is False and chromium["selected"] is None
    assert chromium["reason"] == provision_types.SELECTION_NO_CANDIDATE
    assert "未发现" in chromium["explanation"]
    assert firefox["reason"] == provision_types.SELECTION_ALL_REJECTED
    assert "not_playwright_build" in firefox["explanation"]
    assert data["selected"]["chromium"]["explanation"] == chromium["explanation"]
    assert data["available"] is False


def test_browsers_status_surfaces_quarantine_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """隔离位告警：候选 warnings[] 带 quarantined，全局 warnings 也有提示（WebUI 要显示）。"""
    settings = prepare_runtime(tmp_path)
    report = fake_report(chromium=[candidate()])
    quarantine = provision_validate.GateResult(
        ok=True,
        gate=provision_validate.GATE_QUARANTINE,
        warnings=("quarantined",),
        detail="带隔离位",
    )
    monkeypatch.setattr(
        browsers_module.provision_api, "status", lambda *args, **kwargs: report
    )
    monkeypatch.setattr(
        browsers_module.provision_validate,
        "check_quarantine",
        lambda *args, **kwargs: quarantine,
    )
    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    data = response.json()["data"]
    chromium = data["engines"][0]
    assert chromium["candidates"][0]["warnings"] == ["quarantined"]
    assert chromium["warnings"] == ["quarantined"]
    assert any("隔离位" in item for item in data["warnings"])


def test_browsers_status_degrades_when_lock_table_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """lock 表缺失：状态仍 200，但 lock.found=false + note（可探测不可装）。"""
    settings = make_settings(tmp_path)  # 故意不写 lock 表
    missing = provision_lock.LockLocation(
        path=tmp_path / "nowhere" / "browsers.lock.json", origin="source", exists=False
    )
    monkeypatch.setattr(browsers_module.provision_lock, "resolve_table", lambda root=None: missing)

    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["lock"]["found"] is False
    assert "browsers.lock.json" in data["lock"]["note"]
    assert any("browsers.lock.json" in item for item in data["warnings"])
    assert data["engines"][0]["lock_versions"] == []


def test_browsers_status_survives_corrupt_manifest(tmp_path: Path) -> None:
    """manifest 损坏：按空清单降级（200 + corrupt 标记 + 告警），不 500。"""
    settings = prepare_runtime(tmp_path)
    browsers = manifest_mod.browsers_dir(tmp_path)
    browsers.mkdir(parents=True, exist_ok=True)
    (browsers / "manifest.json").write_text("{ not json", encoding="utf-8")

    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["manifest"]["corrupt"] is True
    assert data["manifest"]["installs"] == 0
    assert any("manifest.json" in item for item in data["warnings"])


def test_browsers_status_lists_managed_installs(tmp_path: Path) -> None:
    """托管安装列表：版本/状态/租约数/绝对路径（admin 可见）。"""
    settings = prepare_runtime(tmp_path)
    browsers, record = write_manifest(tmp_path, leases=("tsk_a",))
    with running_client(settings) as (client, _app):
        response = client.get("/api/v1/browsers", headers=admin_headers(settings))

    engine = response.json()["data"]["engines"][0]
    assert engine["engine"] == "chromium"
    assert len(engine["installs"]) == 1
    install = engine["installs"][0]
    assert install["version"] == VERSION
    assert install["status"] == "ok"
    assert install["leases"] == 1
    assert install["path"] == str(browsers / record.path)
    assert install["size_bytes"] == 12345


def test_browsers_status_requires_read_scope(tmp_path: Path) -> None:
    """只有 tasks:read 的 token：403 forbidden_scope + required_scopes=[read]。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        headers = scoped_headers(settings, ["tasks:read"])
        response = client.get("/api/v1/browsers", headers=headers)

    assert response.status_code == 403
    body = response.json()
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["read"]


# --------------------------------------------------------------------------- #
# 2. POST /api/v1/browsers/install
# --------------------------------------------------------------------------- #


def test_install_accepts_job_and_spawns_child_process(tmp_path: Path) -> None:
    """受理：202 + job_id；安装交给子进程（请求线程只做 precheck 与落任务行）。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["job_id"].startswith("bjob_")
        assert data["engine"] == "chromium"
        assert data["version"] == VERSION
        assert data["state"] == "precheck"
        assert data["poll_url"] == f"/api/v1/browsers/install/{data['job_id']}"
        assert data["events_url"] == data["poll_url"] + "/events"
        assert data["created_at"]

        assert len(recorder.specs) == 1
        spec = recorder.specs[0]
        assert spec.job_id == data["job_id"]
        assert spec.engine == "chromium"
        assert spec.version == VERSION
        assert Path(spec.browsers_root).name == "browsers"
        assert Path(spec.db_path).is_absolute()

        row = job_row(settings, data["job_id"])
        assert row["pid"] == 4242
        assert row["state"] == "precheck"

        # 子进程异常退出且没写终态 → 看护线程补 failed（不会永远转圈）
        recorder.processes[0].finish(0)
        assert wait_until(
            lambda: job_row(settings, data["job_id"])["state"] == "failed"
        )
        row = job_row(settings, data["job_id"])
        assert row["reason"] == browsers_module.DEFAULT_FAILURE_REASON
        assert row["exit_code"] == 0


def test_install_job_reports_progress_then_ready(tmp_path: Path) -> None:
    """任务态：downloading 的字节进度可见；ready 后 terminal=true / ok=true。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        started = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        ).json()["data"]
        job_id = started["job_id"]

        storage.update_browser_install(
            job_id,
            db_path=settings.db_path,
            state="downloading",
            progress=0.5,
            bytes_done=50,
            bytes_total=100,
            message="下载中",
        )
        job = client.get(
            f"/api/v1/browsers/install/{job_id}", headers=admin_headers(settings)
        ).json()["data"]
        assert job["state"] == "downloading"
        assert job["progress"] == 0.5
        assert job["bytes_done"] == 50 and job["bytes_total"] == 100
        assert job["terminal"] is False and job["ok"] is False

        installed = str(
            tmp_path / "browsers" / "chromium" / VERSION / "bin" / "browser"
        )
        storage.update_browser_install(
            job_id,
            db_path=settings.db_path,
            state="ready",
            progress=1.0,
            bytes_done=100,
            path=installed,
            message="就绪",
        )
        recorder.processes[0].finish(0)
        assert wait_until(lambda: job_row(settings, job_id)["exit_code"] == 0)

        job = client.get(
            f"/api/v1/browsers/install/{job_id}", headers=admin_headers(settings)
        ).json()["data"]
        assert job["terminal"] is True
        assert job["ok"] is True
        assert job["path"] == installed
        assert job["reason"] == ""


def test_install_rejects_second_job_with_install_in_progress(tmp_path: Path) -> None:
    """单飞：已有活动安装任务时再装 → 429 queue_full + reason=install_in_progress。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        headers = admin_headers(settings)
        first = client.post(
            "/api/v1/browsers/install", json={"engine": "chromium"}, headers=headers
        ).json()["data"]
        second = client.post(
            "/api/v1/browsers/install", json={"engine": "firefox"}, headers=headers
        )
        assert second.status_code == 429, second.text
        body = second.json()
        assert body["err_code"] == "queue_full"
        assert body["data"]["reason"] == "install_in_progress"
        assert body["data"]["job_id"] == first["job_id"]
        assert body["data"]["engine"] == "chromium"
        assert len(recorder.specs) == 1


def test_install_rejects_when_external_install_lock_is_held(tmp_path: Path) -> None:
    """CLI/GUI 持有 .install.lock 时，受理阶段就给 429（不落一个注定失败的任务）。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    guard = manifest_mod.install_lock(manifest_mod.browsers_dir(tmp_path), timeout=0)
    assert guard.acquire()
    try:
        with running_client(settings, browser_install_spawn=recorder) as (client, _app):
            response = client.post(
                "/api/v1/browsers/install",
                json={"engine": "chromium"},
                headers=admin_headers(settings),
            )
    finally:
        guard.release()

    assert response.status_code == 429
    assert response.json()["data"]["reason"] == "install_in_progress"
    assert recorder.specs == []
    assert storage.count_browser_installs(settings.db_path) == 0


def test_install_precheck_reports_unsupported_platform(tmp_path: Path) -> None:
    """平台/架构不在 lock 表：400 invalid_spec + reason=unsupported_platform。"""
    settings = prepare_runtime(
        tmp_path,
        lock_entries=[
            lock_entry("chromium", platform="win32", arch="x86_64"),
            lock_entry("firefox", platform="win32", arch="x86_64", source="playwright"),
        ],
    )
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 400
    body = response.json()
    assert body["err_code"] == "invalid_spec"
    assert body["data"]["reason"] == "unsupported_platform"
    assert recorder.specs == []
    assert storage.count_browser_installs(settings.db_path) == 0


def test_install_precheck_reports_version_not_in_lock(tmp_path: Path) -> None:
    """指定版本不在矩阵：400 invalid_spec + reason=version_not_in_lock。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium", "version": "9.9.9"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 400
    assert response.json()["data"]["reason"] == "version_not_in_lock"
    assert recorder.specs == []


def test_install_precheck_reports_offline_artifact_missing(tmp_path: Path) -> None:
    """离线目录里没有期望 zip：500 internal_error + reason=offline_artifact_missing。"""
    settings = prepare_runtime(tmp_path)
    offline = tmp_path / "offline"
    offline.mkdir()
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium", "offline_dir": str(offline)},
            headers=admin_headers(settings),
        )

    assert response.status_code == 500
    body = response.json()
    assert body["err_code"] == "internal_error"
    assert body["data"]["reason"] == "offline_artifact_missing"
    assert recorder.specs == []


def test_install_precheck_rejects_insecure_mirror(tmp_path: Path) -> None:
    """http 镜像未放行：400 invalid_spec + reason=insecure_mirror（不开始下载）。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium", "mirror": "http://mirror.example"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 400
    assert response.json()["data"]["reason"] == "insecure_mirror"
    assert recorder.specs == []


def test_install_requires_admin_scope(tmp_path: Path) -> None:
    """安装是 admin 动作：read token → 403 forbidden_scope。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=scoped_headers(settings, ["read"]),
        )

    assert response.status_code == 403
    assert response.json()["data"]["required_scopes"] == ["admin"]


def test_install_validates_body(tmp_path: Path) -> None:
    """请求体校验：未知引擎 / 非 http 镜像 / 非法版本号都落到 422 invalid_spec。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    cases = [
        {"engine": "safari"},
        {"engine": "chromium", "mirror": "ftp://mirror.example"},
        {"engine": "chromium", "version": "../etc/passwd"},
        {"engine": "chromium", "source": "system"},
    ]
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        headers = admin_headers(settings)
        for payload in cases:
            response = client.post("/api/v1/browsers/install", json=payload, headers=headers)
            assert response.status_code == 422, (payload, response.text)
            body = response.json()
            assert body["err_code"] == "invalid_spec"
            assert body["data"]["fields"]

    assert recorder.specs == []


def test_install_spawn_failure_marks_job_failed(tmp_path: Path) -> None:
    """起子进程失败：500 internal_error，任务行落 failed（不会停在 precheck）。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder(fail=True)
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        response = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 500
    assert response.json()["err_code"] == "internal_error"
    assert storage.count_browser_installs(settings.db_path) == 1


def test_install_request_model_defaults() -> None:
    """请求模型：engine 必填、source 只允许 managed、版本号去空白。"""
    payload = BrowserInstallRequest(engine="firefox", version=" 1509 ")
    assert payload.version == "1509"
    assert payload.source == "managed"
    assert payload.force is False and payload.skip_probe is False


# --------------------------------------------------------------------------- #
# 3. GET /install/{job_id} 与 SSE
# --------------------------------------------------------------------------- #


def test_install_job_not_found_returns_404(tmp_path: Path) -> None:
    """未知 job_id：404 not_found + reason=job_not_found（既有错误码）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.get(
            "/api/v1/browsers/install/bjob_missing", headers=admin_headers(settings)
        )

    assert response.status_code == 404
    body = response.json()
    assert body["err_code"] == "not_found"
    assert body["data"]["reason"] == "job_not_found"


def test_install_events_streams_terminal_frame(tmp_path: Path) -> None:
    """SSE：已到终态的任务只发一帧 browser.install.succeeded 就结束。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        storage.init_db(settings.db_path)
        job_id = storage.create_browser_install(
            engine="chromium",
            version=VERSION,
            state="ready",
            db_path=settings.db_path,
        )
        response = client.get(
            f"/api/v1/browsers/install/{job_id}/events", headers=admin_headers(settings)
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    text = response.text
    assert "event: browser.install.succeeded" in text
    assert job_id in text
    assert text.rstrip().endswith("}")


def test_install_events_unknown_job_returns_404(tmp_path: Path) -> None:
    """未知 job 的 SSE 也是 404（先校验存在性，不挂一个空流）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.get(
            "/api/v1/browsers/install/bjob_missing/events", headers=admin_headers(settings)
        )

    assert response.status_code == 404
    assert response.json()["data"]["reason"] == "job_not_found"


def test_install_event_stream_emits_progress_then_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SSE 生成器：状态变化发 progress，ready 发 succeeded 并结束（含 15s 心跳语义）。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)
    job_id = storage.create_browser_install(
        engine="chromium",
        version=VERSION,
        state="downloading",
        db_path=settings.db_path,
    )
    monkeypatch.setattr(browsers_module, "STREAM_POLL_SECONDS", 0.01)

    frames: list[str] = []

    async def _consume() -> None:
        stream = browsers_module._install_event_stream(
            job_id, settings, masked=False
        )
        async for frame in stream:
            frames.append(frame)
            if len(frames) == 1:
                storage.update_browser_install(
                    job_id, db_path=settings.db_path, state="ready", progress=1.0
                )

    asyncio.run(asyncio.wait_for(_consume(), timeout=5.0))

    assert len(frames) == 2
    assert frames[0].startswith("event: browser.install.progress")
    assert frames[1].startswith("event: browser.install.succeeded")
    payload = json.loads(frames[1].split("data: ", 1)[1].strip())
    assert payload["state"] == "ready"
    assert payload["terminal"] is True and payload["ok"] is True


def test_install_event_stream_stops_when_job_disappears(tmp_path: Path) -> None:
    """任务行不存在时生成器直接结束（不空转心跳）。"""
    settings = make_settings(tmp_path)
    storage.init_db(settings.db_path)

    async def _consume() -> list[str]:
        stream = browsers_module._install_event_stream(
            "bjob_missing", settings, masked=False
        )
        return [frame async for frame in stream]

    assert asyncio.run(asyncio.wait_for(_consume(), timeout=5.0)) == []


# --------------------------------------------------------------------------- #
# 4. POST /api/v1/browsers/verify
# --------------------------------------------------------------------------- #


def test_verify_runs_probe_and_returns_results(tmp_path: Path) -> None:
    """验证：真启动探针（替身）通过 → 200 ok=true，并把 verified_at 回写 manifest。"""
    settings = prepare_runtime(tmp_path)
    browsers, record = write_manifest(tmp_path)
    calls: list[tuple[str, str]] = []

    def prober(engine: str, path: str) -> browsers_module.ProbeOutcome:
        calls.append((engine, path))
        return browsers_module.ProbeOutcome(ok=True, detail="启动成功（0.42s）", elapsed_ms=42)

    with running_client(settings, browser_prober=prober) as (client, _app):
        response = client.post(
            "/api/v1/browsers/verify",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ok"] is True
    assert len(data["results"]) == 1
    result = data["results"][0]
    assert result["engine"] == "chromium"
    assert result["version"] == VERSION
    assert result["ok"] is True
    assert result["detail"] == "启动成功（0.42s）"
    assert result["elapsed_ms"] >= 0
    assert calls == [("chromium", str(browsers / record.path))]
    saved = manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION)
    assert saved is not None and saved.status == "ok"
    assert saved.verified_at


def test_verify_marks_broken_when_probe_fails(tmp_path: Path) -> None:
    """探针失败：200（结果本身不是错误）但 ok=false，manifest 状态回写 broken。"""
    settings = prepare_runtime(tmp_path)
    browsers, _record = write_manifest(tmp_path)

    def prober(engine: str, path: str) -> browsers_module.ProbeOutcome:
        return browsers_module.ProbeOutcome(ok=False, detail="启动超时（8s）", elapsed_ms=8000)

    with running_client(settings, browser_prober=prober) as (client, _app):
        response = client.post(
            "/api/v1/browsers/verify",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    data = response.json()["data"]
    assert data["ok"] is False
    assert data["results"][0]["ok"] is False
    assert data["results"][0]["detail"] == "启动超时（8s）"
    saved = manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION)
    assert saved is not None and saved.status == "broken"


def test_verify_without_installation_returns_browser_not_installed(tmp_path: Path) -> None:
    """没有托管安装：502 browser_launch_failed + reason=browser_not_installed。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.post(
            "/api/v1/browsers/verify",
            json={"engine": "firefox"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 502
    body = response.json()
    assert body["err_code"] == "browser_launch_failed"
    assert body["data"]["reason"] == "browser_not_installed"


def test_verify_requires_admin_scope(tmp_path: Path) -> None:
    """验证是 admin 动作：read token → 403。"""
    settings = prepare_runtime(tmp_path)
    write_manifest(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.post(
            "/api/v1/browsers/verify",
            json={"engine": "chromium"},
            headers=scoped_headers(settings, ["read"]),
        )

    assert response.status_code == 403
    assert response.json()["data"]["required_scopes"] == ["admin"]


# --------------------------------------------------------------------------- #
# 5. DELETE /api/v1/browsers/{engine}/{version}
# --------------------------------------------------------------------------- #


def test_delete_removes_manifest_record_and_directory(tmp_path: Path) -> None:
    """卸载：manifest 记录删除 + 二进制目录删除，返回 removed=true。"""
    settings = prepare_runtime(tmp_path)
    browsers, record = write_manifest(tmp_path)
    executable = browsers / record.path
    assert executable.is_file()

    with running_client(settings) as (client, _app):
        response = client.delete(
            f"/api/v1/browsers/chromium/{VERSION}", headers=admin_headers(settings)
        )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == {
        "engine": "chromium",
        "version": VERSION,
        "removed": True,
        "message": "已卸载",
    }
    assert not executable.exists()
    assert not (browsers / "chromium" / VERSION).exists()
    assert manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION) is None


def test_delete_is_blocked_by_lease(tmp_path: Path) -> None:
    """有租约：409 instance_conflict + reason=lease_held，文件保留。"""
    settings = prepare_runtime(tmp_path)
    browsers, record = write_manifest(tmp_path, leases=("tsk_holder",))
    executable = browsers / record.path

    with running_client(settings) as (client, _app):
        response = client.delete(
            f"/api/v1/browsers/chromium/{VERSION}", headers=admin_headers(settings)
        )

    assert response.status_code == 409
    body = response.json()
    assert body["err_code"] == "instance_conflict"
    assert body["data"]["reason"] == "lease_held"
    assert executable.is_file()
    assert manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION) is not None


def test_delete_with_force_ignores_lease(tmp_path: Path) -> None:
    """force=true：忽略租约强制删除（运维出口）。"""
    settings = prepare_runtime(tmp_path)
    browsers, record = write_manifest(tmp_path, leases=("tsk_holder",))
    executable = browsers / record.path

    with running_client(settings) as (client, _app):
        response = client.delete(
            f"/api/v1/browsers/chromium/{VERSION}?force=true",
            headers=admin_headers(settings),
        )

    assert response.status_code == 200
    assert not executable.exists()
    assert manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION) is None


def test_delete_unknown_version_returns_404(tmp_path: Path) -> None:
    """版本不在 manifest：404 not_found + reason=version_not_installed。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.delete(
            f"/api/v1/browsers/chromium/{VERSION}", headers=admin_headers(settings)
        )

    assert response.status_code == 404
    body = response.json()
    assert body["err_code"] == "not_found"
    assert body["data"]["reason"] == "version_not_installed"


def test_delete_rejects_invalid_version(tmp_path: Path) -> None:
    """非法版本号：422 invalid_spec（字段级错误），不会拼出越界路径。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.delete(
            "/api/v1/browsers/chromium/v1:beta", headers=admin_headers(settings)
        )

    assert response.status_code == 422
    body = response.json()
    assert body["err_code"] == "invalid_spec"
    assert body["data"]["fields"][0]["field"] == "version"


def test_delete_requires_admin_scope(tmp_path: Path) -> None:
    """卸载是 admin 动作：read token → 403。"""
    settings = prepare_runtime(tmp_path)
    write_manifest(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.delete(
            f"/api/v1/browsers/chromium/{VERSION}",
            headers=scoped_headers(settings, ["read"]),
        )

    assert response.status_code == 403
    assert response.json()["data"]["required_scopes"] == ["admin"]


# --------------------------------------------------------------------------- #
# 6. browser_installs（schema v3）与安装管理器细节
# --------------------------------------------------------------------------- #


def test_schema_v3_adds_browser_installs_table(tmp_path: Path) -> None:
    """schema 迁移到 v3：browser_installs 存在且幂等，既有表不动。"""
    db_path = tmp_path / "api" / "kunkun.db"
    storage.init_db(db_path)
    storage.init_db(db_path)  # 幂等
    assert storage.get_schema_version(db_path) == 3
    assert "browser_installs" in storage.TABLES
    conn = storage.get_connection(db_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(browser_installs)")}
    assert {
        "job_id",
        "engine",
        "source",
        "version",
        "state",
        "progress",
        "bytes_done",
        "bytes_total",
        "reason",
        "err_code",
        "path",
        "pid",
        "exit_code",
        "created_at",
        "updated_at",
        "finished_at",
    } <= columns
    # 独立落库：tasks 表没有被加浏览器字段
    task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
    assert not task_columns & {"engine", "browser_state", "install_reason"}


def test_update_browser_install_clamps_progress_and_rejects_unknown_state(
    tmp_path: Path,
) -> None:
    """进度夹到 [0,1]；未知状态直接 ValueError（状态机词表是封闭的）。"""
    db_path = tmp_path / "api" / "kunkun.db"
    storage.init_db(db_path)
    job_id = storage.create_browser_install(engine="chromium", db_path=db_path)
    row = storage.update_browser_install(job_id, progress=2.0, db_path=db_path)
    assert row is not None and row["progress"] == 1.0
    row = storage.update_browser_install(job_id, progress=-3.0, db_path=db_path)
    assert row is not None and row["progress"] == 0.0
    with pytest.raises(ValueError):
        storage.update_browser_install(job_id, state="bogus", db_path=db_path)


def test_recover_unfinished_browser_installs_marks_cancelled(tmp_path: Path) -> None:
    """重启恢复：活动态任务标 cancelled（父进程已死），终态任务不动。"""
    db_path = tmp_path / "api" / "kunkun.db"
    storage.init_db(db_path)
    active = storage.create_browser_install(engine="chromium", state="downloading", db_path=db_path)
    done = storage.create_browser_install(engine="firefox", state="ready", db_path=db_path)

    assert storage.recover_unfinished_browser_installs(db_path) == 1
    assert storage.get_browser_install(active, db_path)["state"] == "cancelled"
    assert storage.get_browser_install(active, db_path)["reason"] == "cancelled"
    assert storage.get_browser_install(done, db_path)["state"] == "ready"
    assert storage.recover_unfinished_browser_installs(db_path) == 0
    assert storage.active_browser_install(db_path) is None


def test_manager_stop_cancels_live_jobs(tmp_path: Path) -> None:
    """服务停止：仍在跑的子进程被 terminate，任务行标 cancelled（不留半截进度条）。"""
    settings = prepare_runtime(tmp_path)
    recorder = SpawnRecorder()
    with running_client(settings, browser_install_spawn=recorder) as (client, _app):
        job_id = client.post(
            "/api/v1/browsers/install",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        ).json()["data"]["job_id"]
        assert recorder.processes[0].is_alive()

    row = job_row(settings, job_id)
    assert row["state"] == "cancelled"
    assert row["reason"] == "cancelled"
    assert recorder.processes[0].exitcode == -15


def test_default_spawn_targets_install_worker_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认子进程工厂：multiprocessing spawn + install_worker_main(target)（不在请求线程下）。"""
    captured: dict[str, Any] = {}
    spec = browsers_module.InstallSpawnSpec(
        job_id="bjob_x",
        db_path=str(tmp_path / "kunkun.db"),
        browsers_root=str(tmp_path / "browsers"),
        engine="chromium",
        version=VERSION,
    )

    class FakeContext:
        def Process(self, **kwargs: Any) -> FakeProcess:  # noqa: N802 - 对齐 multiprocessing
            captured.update(kwargs)
            return FakeProcess(spec)

    monkeypatch.setattr(
        browsers_module.multiprocessing, "get_context", lambda method: FakeContext()
    )
    process = browsers_module._default_spawn(spec)

    assert captured["target"] is browsers_module.install_worker_main
    assert captured["args"] == (spec,)
    assert captured["daemon"] is True
    assert process.pid == 4242


def test_progress_for_maps_download_ratio() -> None:
    """进度映射：下载按字节比例，其余状态跳变，未知状态 0。"""
    assert browsers_module._progress_for("precheck") == 0.02
    assert browsers_module._progress_for("downloading", 0, 100) == pytest.approx(0.05)
    assert browsers_module._progress_for("downloading", 50, 100) == pytest.approx(0.425)
    assert browsers_module._progress_for("downloading", 100, 100) == pytest.approx(0.80)
    assert browsers_module._progress_for("verifying") == 0.85
    assert browsers_module._progress_for("ready") == 1.0
    assert browsers_module._progress_for("cancelled") == 0.0


# --------------------------------------------------------------------------- #
# 7. /healthz 形状不变
# --------------------------------------------------------------------------- #


def test_healthz_browser_shape_is_unchanged(tmp_path: Path) -> None:
    """BrowserStatus 仍然只有三个布尔字段（细分信息只在新端点）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as (client, _app):
        response = client.get("/healthz")

    body = response.json()
    assert set(body["data"]["browser"]) == {
        "firefox_available",
        "chromium_available",
        "available",
    }
    rendered = json.dumps(body, ensure_ascii=False)
    assert "managed" not in rendered
    assert "/browsers" not in rendered


# --------------------------------------------------------------------------- #
# 8. 错误语义：reason → 既有错误码
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("reason", "err_code", "http_status"),
    [
        ("browser_not_installed", "browser_launch_failed", 502),
        ("browser_broken", "browser_launch_failed", 502),
        ("unsupported_platform", "invalid_spec", 400),
        ("install_in_progress", "queue_full", 429),
        ("download_failed", "internal_error", 500),
        ("checksum_mismatch", "internal_error", 500),
        ("disk_full", "internal_error", 500),
        ("offline_artifact_missing", "internal_error", 500),
        ("lease_held", "instance_conflict", 409),
        ("unknown_reason_not_registered", "internal_error", 500),
    ],
)
def test_provision_reason_maps_to_existing_error_codes(
    reason: str, err_code: str, http_status: int
) -> None:
    """§7.2 的 9 条 reason 全部落在既有错误码上（未登记 reason 兜底 500）。"""
    error = browsers_module._provision_error(reason, "detail")
    assert error.code.value == err_code
    assert error.http_status == http_status
    assert error.data["reason"] == reason
    assert error.to_envelope("req_x")["err_code"] == err_code


def test_error_codes_table_stays_frozen() -> None:
    """错误码表零新增：provision 层的 reason 不改变 ErrCode 成员数（21 个）。"""
    from libs.kunkun_engine.errors import ErrCode

    assert len(ErrCode) == 21
    for reason in provision_errors.REASONS:
        code = provision_errors.error_code_for(reason)
        assert code in {item.value for item in ErrCode}


# --------------------------------------------------------------------------- #
# 9. 真实子进程端到端（离线 zip + TOFU 摘要，不联网、不启动浏览器）
# --------------------------------------------------------------------------- #


def wait_job_terminal(
    client: TestClient,
    headers: dict[str, str],
    job_id: str,
    *,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """轮询任务直到终态（真实子进程安装用；超时把最后一个快照带进断言信息）。"""
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/browsers/install/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()["data"]
        if last["terminal"]:
            return last
        time.sleep(0.05)
    raise AssertionError(f"安装任务未在 {timeout}s 内到终态：{last}")


def test_install_runs_in_real_subprocess_and_reaches_ready(tmp_path: Path) -> None:
    """端到端：POST 只受理，真实子进程完成「离线包→校验→解压→登记」，父进程只读状态。"""
    settings = make_settings(tmp_path)
    offline = tmp_path / "offline"
    offline.mkdir()
    archive = offline / provision_install.offline_artifact_name(
        "chromium", VERSION, HOST.platform_name, HOST.arch
    )
    with zipfile.ZipFile(archive, "w") as bundle:
        info = zipfile.ZipInfo("chrome-linux64/chrome")
        info.external_attr = (0o100755 << 16)  # S_IFREG | 0755（解压层拒绝非普通条目）
        bundle.writestr(info, b"#!/bin/sh\necho 145.0.7632.6\n")
    entry = lock_entry("chromium", exe_relpath="chrome-linux64/chrome")
    entry.update({"size_bytes": archive.stat().st_size, "sha256": ""})
    write_lock_table(tmp_path, [entry])

    with running_client(settings) as (client, _app):
        headers = admin_headers(settings)
        response = client.post(
            "/api/v1/browsers/install",
            json={
                "engine": "chromium",
                "offline_dir": str(offline),
                "skip_probe": True,
            },
            headers=headers,
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["data"]["job_id"]
        job = wait_job_terminal(client, headers, job_id)
        assert job["state"] == "ready", job

    assert job["ok"] is True and job["terminal"] is True
    assert job["progress"] == 1.0
    assert job["pid"] and int(job["pid"]) != os.getpid(), "安装必须在独立子进程里执行"
    executable = Path(job["path"])
    assert executable.is_file()
    browsers = manifest_mod.browsers_dir(tmp_path)
    saved = manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION)
    assert saved is not None and saved.status == "ok"
    assert (browsers / "downloads" / archive.name).is_file(), "产物应留在 downloads/ 供续传/复用"



# --------------------------------------------------------------------------- #
# 10. 真启动探针的唯一入口（t27：browser_readiness.kernel_ready）
# --------------------------------------------------------------------------- #


def test_default_prober_calls_public_kernel_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API 探针走公开入口：kernel_ready(engine, executable=候选路径, timeout=硬超时)。"""
    from libs import browser_readiness

    calls: list[dict[str, Any]] = []

    def fake_kernel_ready(
        kernel: str, *, executable: str | None = None, timeout: float | None = None
    ) -> browser_readiness.ReadinessResult:
        calls.append({"kernel": kernel, "executable": executable, "timeout": timeout})
        return browser_readiness.ReadinessResult(
            kernel, True, "启动成功（chromium, headless, 0.42s）"
        )

    monkeypatch.setattr(browser_readiness, "kernel_ready", fake_kernel_ready)

    outcome = browsers_module.default_prober("chromium", "/opt/browser/chrome")

    assert calls == [
        {
            "kernel": "chromium",
            "executable": "/opt/browser/chrome",
            "timeout": pytest.approx(browser_readiness.probe_timeout_seconds()),
        }
    ]
    assert outcome.ok is True
    assert outcome.detail == "启动成功（chromium, headless, 0.42s）"
    assert isinstance(outcome.elapsed_ms, int) and outcome.elapsed_ms >= 0


def test_default_prober_maps_failed_probe_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ok=False 的 ReadinessResult 原样映射：ok False + detail 透传（单行限长）。"""
    from libs import browser_readiness

    detail = "启动超时（超过 8s 未返回，按不可用处理）"
    monkeypatch.setattr(
        browser_readiness,
        "kernel_ready",
        lambda kernel, *, executable=None, timeout=None: browser_readiness.ReadinessResult(
            kernel, False, detail
        ),
    )

    outcome = browsers_module.default_prober("firefox", "/opt/firefox/firefox")

    assert outcome.ok is False
    assert outcome.detail == detail
    assert outcome.elapsed_ms >= 0


def test_default_prober_maps_probe_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """探针抛异常也不许冒到路由：映射成 ok=False + 「探针异常」说明。"""
    from libs import browser_readiness

    def boom(kernel: str, *, executable: str | None = None, timeout: float | None = None):
        raise RuntimeError("driver crashed")

    monkeypatch.setattr(browser_readiness, "kernel_ready", boom)

    outcome = browsers_module.default_prober("chromium", "/opt/browser/chrome")

    assert outcome.ok is False
    assert "探针异常" in outcome.detail
    assert "RuntimeError" in outcome.detail


def test_verify_maps_failed_public_probe_to_200_with_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """端到端：不注入 prober（走 default_prober）→ kernel_ready 失败 → 200 + ok=false + detail。"""
    from libs import browser_readiness

    settings = prepare_runtime(tmp_path)
    browsers, _record = write_manifest(tmp_path)
    detail = "启动超时（超过 8s 未返回，按不可用处理）"
    monkeypatch.setattr(
        browser_readiness,
        "kernel_ready",
        lambda kernel, *, executable=None, timeout=None: browser_readiness.ReadinessResult(
            kernel, False, detail
        ),
    )

    with running_client(settings) as (client, _app):
        response = client.post(
            "/api/v1/browsers/verify",
            json={"engine": "chromium"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is False
    assert data["results"][0]["ok"] is False
    assert data["results"][0]["detail"] == detail
    saved = manifest_mod.find_install(manifest_mod.load(browsers), "chromium", VERSION)
    assert saved is not None and saved.status == "broken"


#: 被禁用的私有名（用 join 拼、而不是相邻字面量相加：后者会被编译器常量折叠，
#: 让 .pyc 里又出现这个字面量，仓库级 grep 回潮检查会被测试代码自己触发）
_PRIVATE_PROBE_HELPER = "".join(("_run_with", "_hard_timeout"))


def test_prober_has_no_private_browser_readiness_reference() -> None:
    """AST/源码断言：不许再引用 browser_readiness 的私有名（防回潮成双层实现）。"""
    source = Path(browsers_module.__file__).read_text(encoding="utf-8")

    assert _PRIVATE_PROBE_HELPER not in source
    assert "getattr(browser_readiness" not in source
    assert "kernel_ready(" in source

