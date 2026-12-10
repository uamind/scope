"""browsers.lock.json 与生成器单测（计划书 §5.1 / 附录 B.2 / T5）。

验收口径：**不发真网络**。所有 `--live` 用例都注入 `fetch_entry`，所有
`--offline`/`--check` 用例本身就不联网；另有"毒化 httpx"用例证明这两条
路径确实不碰网络。

覆盖：

- 随包表本身：可解析、四平台×两引擎齐全、https/64 位 sha256/exe 可反推、
  版本钉版形态、条目排序与规范格式；
- 生成器：Playwright 版本真相解析、平台布局与 URL 拼接、`--live` 注入式生成、
  失败不写半张表、`--offline` 幂等、`--check` 对坏表/缺组合/手改格式全部报错；
- 与运行期契约的衔接：`lock.require()` 与 `install.plan_install()` 能直接吃这张表。
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from libs.browser_provision import install, lock
from libs.browser_provision import types as bp

ROOT = Path(__file__).resolve().parents[1]
TABLE_PATH = ROOT / "libs" / "browser_provision" / "browsers.lock.json"
SCRIPT = ROOT / "tools" / "gen_browser_lock.py"


def load_generator():
    """按文件路径加载生成器脚本（`tools/` 不是包，不能直接 import）。

    必须先注册到 `sys.modules`：`@dataclass(slots=True)` 会在装饰期反查
    `cls.__module__`，未注册时拿到 None 直接崩。
    """
    name = "gen_browser_lock_for_tests"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gen = load_generator()
COMMITTED = lock.load_lock(TABLE_PATH)
COMBOS = tuple(lock.REQUIRED_COMBOS)


# ================================================================ 随包表本身


def test_committed_table_exists_and_parses():
    assert TABLE_PATH.is_file()
    raw = json.loads(TABLE_PATH.read_text(encoding="utf-8"))

    assert raw["schema_version"] == lock.LOCK_SCHEMA_VERSION
    assert raw["generator"] == "tools/gen_browser_lock.py"
    assert raw["generated_at"]
    assert len(raw["entries"]) == len(lock.required_matrix())


def test_committed_table_covers_required_matrix():
    assert COMMITTED.missing(lock.required_matrix()) == ()
    assert len(COMMITTED.entries) == len(bp.ENGINES) * len(COMBOS)

    present = {(entry.engine, entry.platform, entry.arch) for entry in COMMITTED.entries}
    assert present == set(lock.required_matrix())


def test_committed_entries_are_self_proving():
    for entry in COMMITTED.entries:
        where = f"{entry.engine}/{entry.platform}/{entry.arch}"
        assert entry.url.startswith("https://"), where
        assert len(entry.sha256) == 64 and entry.sha256 == entry.sha256.lower(), where
        int(entry.sha256, 16)  # 必须是十六进制
        assert entry.size_bytes > 0, where
        assert entry.browser_version, where
        assert entry.strip_top_dir is False, f"{where}: 顶层目录属于 exe_relpath，不能剥"

        relative = Path(entry.exe_relpath)
        assert not relative.is_absolute(), where
        assert ".." not in relative.parts, where
        assert relative.parts[0] == gen.expected_top_level_dir(entry.url), where

        if entry.platform == "win32":
            assert relative.name.endswith(".exe"), where
        else:
            assert not relative.name.endswith(".exe"), where


def test_committed_versions_are_pinned():
    firefox = [entry for entry in COMMITTED.entries if entry.engine == "firefox"]
    chromium = [entry for entry in COMMITTED.entries if entry.engine == "chromium"]

    assert len({entry.version for entry in firefox}) == 1
    assert len({entry.version for entry in chromium}) == 1
    assert firefox[0].version.isdigit(), "firefox 的 version 是 Playwright revision"
    assert chromium[0].version.count(".") >= 2, "chromium 的 version 是 CfT 正式版本号"
    assert all(entry.source == "playwright" for entry in firefox)
    assert all(entry.source == "cft" for entry in chromium)


def test_committed_entries_are_sorted():
    keys = [(entry.engine, entry.platform, entry.arch) for entry in COMMITTED.entries]
    assert keys == sorted(keys)


def test_committed_file_is_canonical():
    assert TABLE_PATH.read_text(encoding="utf-8") == gen.serialize(COMMITTED)


def test_committed_urls_follow_playwright_cdn_layout():
    firefox = [entry for entry in COMMITTED.entries if entry.engine == "firefox"]
    chromium = [entry for entry in COMMITTED.entries if entry.engine == "chromium"]

    for entry in firefox:
        assert "/builds/firefox/" in entry.url
        assert entry.url.endswith(".zip")
    for entry in chromium:
        assert "/chrome-for-testing-public/" in entry.url
        assert entry.url.endswith(".zip")


@pytest.mark.parametrize("platform,arch", lock.REQUIRED_COMBOS)
@pytest.mark.parametrize("engine", bp.ENGINES)
def test_committed_table_plans_every_combo(tmp_path: Path, engine: str, platform: str, arch: str):
    """四平台 × 两引擎都能直接生成安装计划（URL/摘要/目标目录自洽）。"""
    plan = install.plan_install(
        install.InstallOptions(engine=engine),
        browsers_root=tmp_path / "browsers",
        lock_table=COMMITTED,
        host=bp.HostInfo(platform, arch, "3.12.8"),
        disk_free=lambda root: 10**12,
        environ={},
    )

    entry = COMMITTED.require(engine, platform, arch)
    assert plan.url == entry.url
    assert plan.size_bytes == entry.size_bytes
    assert plan.sha256 == entry.sha256
    assert plan.exe_relpath == entry.exe_relpath
    assert plan.target_dir.parent.name == engine
    assert plan.target_dir.name == entry.version
    assert plan.archive_path.name == f"{engine}-{entry.version}-{platform}-{arch}.zip"


def test_committed_table_is_consumable_by_runtime_contracts(tmp_path: Path):
    entry = COMMITTED.require("firefox", "darwin", "arm64")
    assert entry.version == COMMITTED.versions("firefox", "darwin", "arm64")[0]

    plan = install.plan_install(
        install.InstallOptions(engine="firefox"),
        browsers_root=tmp_path / "browsers",
        lock_table=COMMITTED,
        host=bp.HostInfo("darwin", "arm64", "3.12.8"),
        disk_free=lambda root: 10**12,
        environ={},
    )

    assert plan.url == entry.url
    assert plan.sha256 == entry.sha256
    assert plan.size_bytes == entry.size_bytes
    assert plan.target_dir.name == entry.version
    assert plan.exe_relpath == entry.exe_relpath


# ================================================================ 生成器：布局与自证


FIREFOX_CDN = "https://cdn.playwright.dev/dbazure/download/playwright/builds/firefox/1509"
CFT_CDN = "https://cdn.playwright.dev/chrome-for-testing-public/145.0.7632.6"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{FIREFOX_CDN}/firefox-win64.zip", "firefox"),
        (f"{FIREFOX_CDN}/firefox-mac.zip", "firefox"),
        (f"{FIREFOX_CDN}/firefox-mac-arm64.zip", "firefox"),
        (f"{FIREFOX_CDN}/firefox-ubuntu-22.04.zip", "firefox"),
        (f"{CFT_CDN}/win64/chrome-win64.zip", "chrome-win64"),
        (f"{CFT_CDN}/mac-x64/chrome-mac-x64.zip", "chrome-mac-x64"),
        (f"{CFT_CDN}/mac-arm64/chrome-mac-arm64.zip", "chrome-mac-arm64"),
        (f"{CFT_CDN}/linux64/chrome-linux64.zip", "chrome-linux64"),
    ],
)
def test_expected_top_level_dir(url: str, expected: str):
    assert gen.expected_top_level_dir(url) == expected


def test_expected_top_level_dir_rejects_non_zip():
    with pytest.raises(gen.GenerationError):
        gen.expected_top_level_dir("https://example.test/chrome.tar.gz")


def test_entry_problems_flag_bad_entries():
    good = COMMITTED.entries[0]

    assert gen.entry_problems(good) == []
    assert gen.entry_problems(gen.replace(good, sha256="abc"))
    assert gen.entry_problems(gen.replace(good, url="http://cdn.playwright.dev/x.zip"))
    assert gen.entry_problems(gen.replace(good, size_bytes=0))
    assert gen.entry_problems(gen.replace(good, exe_relpath="/etc/passwd"))
    assert gen.entry_problems(gen.replace(good, exe_relpath="../escape"))
    assert gen.entry_problems(gen.replace(good, exe_relpath="elsewhere/firefox"))


def test_entry_problems_checks_windows_suffix():
    windows = next(entry for entry in COMMITTED.entries if entry.platform == "win32")

    assert gen.entry_problems(gen.replace(windows, exe_relpath="firefox/firefox")) != []


def test_build_entries_uses_playwright_metadata():
    meta = gen.PlaywrightMeta(
        chromium_revision="1208",
        chromium_version="145.0.7632.6",
        firefox_revision="1509",
        firefox_version="146.0.1",
    )

    entries = gen.build_entries(meta)

    assert len(entries) == len(lock.required_matrix())
    firefox = [entry for entry in entries if entry.engine == "firefox"]
    chromium = [entry for entry in entries if entry.engine == "chromium"]
    assert {entry.version for entry in firefox} == {"1509"}
    assert {entry.browser_version for entry in firefox} == {"146.0.1"}
    assert {entry.version for entry in chromium} == {"145.0.7632.6"}
    assert all("firefox/1509/firefox-" in entry.url for entry in firefox)
    assert all("145.0.7632.6" in entry.url for entry in chromium)
    assert all(entry.strip_top_dir is False for entry in entries)


def test_table_problems_detects_missing_combo():
    table = lock.LockTable(entries=COMMITTED.entries[1:])

    problems = gen.table_problems(table)

    assert any("缺少组合" in problem for problem in problems)


def test_playwright_metadata_reads_fixture(tmp_path: Path):
    registry = tmp_path / "browsers.json"
    registry.write_text(
        json.dumps(
            {
                "browsers": [
                    {"name": "chromium", "revision": "1208", "browserVersion": "145.0.7632.6"},
                    {"name": "firefox", "revision": "1509", "browserVersion": "146.0.1"},
                ]
            }
        ),
        encoding="utf-8",
    )

    meta = gen.playwright_metadata(registry)

    assert meta == gen.PlaywrightMeta("1208", "145.0.7632.6", "1509", "146.0.1")


def test_playwright_metadata_rejects_missing_engine(tmp_path: Path):
    registry = tmp_path / "browsers.json"
    registry.write_text(
        json.dumps({"browsers": [{"name": "webkit", "revision": "1"}]}),
        encoding="utf-8",
    )

    with pytest.raises(gen.GenerationError):
        gen.playwright_metadata(registry)


# ================================================================ 生成器：--check / --offline


def test_check_table_passes_on_committed():
    assert gen.check_table(TABLE_PATH) == []


def test_check_table_detects_broken_json(tmp_path: Path):
    broken = tmp_path / "browsers.lock.json"
    broken.write_text("{ not json", encoding="utf-8")

    problems = gen.check_table(broken)

    assert problems and "不是合法 JSON" in problems[0]


def test_check_table_detects_missing_platform(tmp_path: Path):
    partial = tmp_path / "browsers.lock.json"
    table = lock.LockTable(entries=COMMITTED.entries[1:])
    partial.write_text(gen.serialize(table), encoding="utf-8")

    problems = gen.check_table(partial)

    assert any("缺少组合" in problem for problem in problems)


def test_check_table_detects_hand_edited_formatting(tmp_path: Path):
    edited = tmp_path / "browsers.lock.json"
    # 改动缩进：语义不变，但不再是规范格式（应该被 --check 拦下）
    edited.write_text(
        TABLE_PATH.read_text(encoding="utf-8").replace("\n  ", "\n   "),
        encoding="utf-8",
    )

    problems = gen.check_table(edited)

    assert any("规范格式" in problem for problem in problems)


def test_offline_write_is_idempotent(tmp_path: Path):
    copy = tmp_path / "browsers.lock.json"
    shutil.copyfile(TABLE_PATH, copy)

    assert gen.main(["--offline", "--write", "--output", str(copy)]) == 0
    assert copy.read_text(encoding="utf-8") == TABLE_PATH.read_text(encoding="utf-8")


def test_offline_print_matches_committed(capsys):
    assert gen.main(["--offline", "--print", "--output", str(TABLE_PATH)]) == 0
    captured = capsys.readouterr()

    assert captured.out == TABLE_PATH.read_text(encoding="utf-8")


def test_offline_reports_missing_table(tmp_path: Path):
    missing = tmp_path / "browsers.lock.json"

    assert gen.main(["--offline", "--output", str(missing)]) == 2


def test_check_cli_reports_missing_table(tmp_path: Path):
    assert gen.main(["--check", "--output", str(tmp_path / "nope.json")]) == 1


# ================================================================ 生成器：--live（注入 fetch，不联网）


def fake_meta() -> "gen.PlaywrightMeta":
    return gen.PlaywrightMeta("1208", "145.0.7632.6", "1509", "146.0.1")


def fake_fetch(entry, **kwargs):
    digest = ("a" * 63) + format(abs(hash(entry.url)) % 10, "x")
    return gen.FetchResult(
        size_bytes=1024 * 1024,
        sha256=digest,
        top_level=gen.expected_top_level_dir(entry.url),
        exe_found=True,
    )


def test_live_writes_table_with_injected_fetch(tmp_path: Path, monkeypatch):
    output = tmp_path / "browsers.lock.json"
    monkeypatch.setattr(gen, "playwright_metadata", lambda registry=None: fake_meta())
    monkeypatch.setattr(gen, "fetch_entry", fake_fetch)

    assert gen.main(["--live", "--output", str(output), "--jobs", "2"]) == 0

    table = lock.load_lock(output)
    assert table.missing(lock.required_matrix()) == ()
    assert len(table.entries) == len(lock.required_matrix())
    assert all(entry.size_bytes == 1024 * 1024 for entry in table.entries)
    assert output.read_text(encoding="utf-8") == gen.serialize(table)


def test_live_does_not_write_when_fetch_fails(tmp_path: Path, monkeypatch):
    output = tmp_path / "browsers.lock.json"

    def explode(entry, **kwargs):
        raise gen.GenerationError(f"下载失败：{entry.url}")

    monkeypatch.setattr(gen, "playwright_metadata", lambda registry=None: fake_meta())
    monkeypatch.setattr(gen, "fetch_entry", explode)

    assert gen.main(["--live", "--output", str(output)]) == 2
    assert not output.exists()


def test_live_rejects_wrong_top_level(tmp_path: Path, monkeypatch):
    output = tmp_path / "browsers.lock.json"

    def wrong(entry, **kwargs):
        return gen.FetchResult(
            size_bytes=1, sha256="a" * 64, top_level="wrong-dir", exe_found=True
        )

    monkeypatch.setattr(gen, "playwright_metadata", lambda registry=None: fake_meta())
    monkeypatch.setattr(gen, "fetch_entry", wrong)

    assert gen.main(["--live", "--output", str(output)]) == 2
    assert not output.exists()


def test_verify_fetch_rejects_missing_executable():
    entry = COMMITTED.entries[0]
    result = gen.FetchResult(
        size_bytes=1,
        sha256="a" * 64,
        top_level=gen.expected_top_level_dir(entry.url),
        exe_found=False,
    )

    with pytest.raises(gen.GenerationError):
        gen.verify_fetch(entry, result)


def test_inspect_archive_accepts_zip_with_executable(tmp_path: Path):
    archive = tmp_path / "firefox-win64.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("firefox/firefox.exe", b"MZ")

    size, digest, top = gen.inspect_archive(archive, "firefox/firefox.exe")

    assert size > 0
    assert len(digest) == 64
    assert top == "firefox"


def test_inspect_archive_rejects_missing_executable(tmp_path: Path):
    archive = tmp_path / "firefox-win64.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("firefox/readme.txt", b"hi")

    with pytest.raises(gen.GenerationError):
        gen.inspect_archive(archive, "firefox/firefox.exe")


def test_inspect_archive_rejects_non_zip(tmp_path: Path):
    archive = tmp_path / "fake.zip"
    archive.write_bytes(b"not-a-zip")

    with pytest.raises(gen.GenerationError):
        gen.inspect_archive(archive, "firefox/firefox.exe")


# ================================================================ 不联网证明与 CLI 契约


def test_offline_and_check_never_fetch(tmp_path: Path, monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("--offline/--check 不允许联网")

    monkeypatch.setattr(gen, "fetch_entry", explode)
    monkeypatch.setattr(gen, "download_artifact", explode)

    assert gen.main(["--check", "--output", str(TABLE_PATH)]) == 0
    assert gen.main(["--offline", "--output", str(TABLE_PATH)]) == 0
    assert gen.check_table(TABLE_PATH) == []


def test_default_output_is_the_packaged_table():
    assert Path(gen.DEFAULT_OUTPUT).resolve() == TABLE_PATH.resolve()


def test_cli_check_subprocess_exit_zero():
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert "校验通过" in completed.stdout


def test_cli_check_subprocess_fails_on_bad_table(tmp_path: Path):
    broken = tmp_path / "browsers.lock.json"
    broken.write_text("{}", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--output", str(broken)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 1
    assert "校验失败" in completed.stderr or "校验失败" in completed.stdout
