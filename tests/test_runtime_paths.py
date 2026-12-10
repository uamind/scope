import importlib
import sys
from pathlib import Path


def _fresh_logtools(monkeypatch, *, frozen=False, executable=None, argv=None, cwd=None):
    sys.modules.pop("libs.logtools", None)
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    if executable is not None:
        monkeypatch.setattr(sys, "executable", str(executable))
    if argv is not None:
        monkeypatch.setattr(sys, "argv", [str(argv)])
    if cwd is not None:
        Path(cwd).mkdir(parents=True, exist_ok=True)
        monkeypatch.chdir(cwd)
    return importlib.import_module("libs.logtools")


def test_development_runtime_output_root_is_project_root(monkeypatch, tmp_path):
    module = _fresh_logtools(
        monkeypatch,
        frozen=False,
        cwd=tmp_path / "random-dev-cwd",
    )

    assert module.RUNNING_PATH == module.get_project_root_path()
    assert module.CWD_PATH == module.get_project_root_path()
    assert module.SCRIPT_PATH == module.get_project_root_path()


def test_frozen_executable_directory_is_runtime_output_root_for_windows(
    monkeypatch, tmp_path
):
    exe_dir = tmp_path / "dist"
    exe_dir.mkdir()
    module = _fresh_logtools(
        monkeypatch,
        frozen=True,
        executable=exe_dir / "KunKun.exe",
        argv=exe_dir / "KunKun.exe",
        cwd=tmp_path / "other-cwd",
    )

    assert module.RUNNING_PATH == exe_dir
    assert module.CWD_PATH == exe_dir
    assert module.SCRIPT_PATH == exe_dir
    assert module.WRITABLE_PATH == exe_dir
    assert module.LOG_DIR == exe_dir / "logs"


def test_frozen_executable_directory_is_runtime_output_root_for_macos_onefile(
    monkeypatch, tmp_path
):
    exe_dir = tmp_path / "dist"
    meipass = tmp_path / "_MEIxxxx"
    exe_dir.mkdir()
    meipass.mkdir()
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    module = _fresh_logtools(
        monkeypatch,
        frozen=True,
        executable=exe_dir / "KunKun",
        argv=exe_dir / "KunKun",
        cwd=tmp_path / "random-launch-cwd",
    )

    assert module.RUNNING_PATH == exe_dir
    assert module.CWD_PATH == exe_dir
    assert module.SCRIPT_PATH == exe_dir
    assert module.WRITABLE_PATH == exe_dir
    assert module.LOG_DIR == exe_dir / "logs"


def test_macos_app_bundle_runtime_output_root_is_app_parent(monkeypatch, tmp_path):
    app_parent = tmp_path / "dist"
    macos_dir = app_parent / "KunKun.app" / "Contents" / "MacOS"
    macos_dir.mkdir(parents=True)
    module = _fresh_logtools(
        monkeypatch,
        frozen=True,
        executable=macos_dir / "KunKun",
        argv=macos_dir / "KunKun",
        cwd=tmp_path / "random-launch-cwd",
    )

    assert module.PROGRAM_PATH == macos_dir
    assert module.RUNNING_PATH == app_parent
    assert module.CWD_PATH == app_parent
    assert module.SCRIPT_PATH == app_parent
    assert module.WRITABLE_PATH == app_parent
    assert module.LOG_DIR == app_parent / "logs"


def test_trace_artifacts_fallback_uses_running_path(monkeypatch, tmp_path):
    exe_dir = tmp_path / "dist"
    exe_dir.mkdir()
    module = _fresh_logtools(
        monkeypatch,
        frozen=True,
        executable=exe_dir / "KunKun",
        argv=exe_dir / "KunKun",
        cwd=tmp_path / "random-launch-cwd",
    )
    sys.modules.pop("libs.trace_artifacts", None)
    trace_artifacts = importlib.import_module("libs.trace_artifacts")

    assert trace_artifacts.get_page_trace_dir() == module.RUNNING_PATH
    assert trace_artifacts.artifact_dir() == module.RUNNING_PATH / "screenshots"
