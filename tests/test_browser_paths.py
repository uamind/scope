
from libs import browser_paths


def test_resolve_firefox_prefers_platform_packaged_binary(tmp_path, monkeypatch):
    packaged = tmp_path / "firefox" / "firefox"
    packaged.parent.mkdir()
    packaged.write_text("", encoding="utf-8")

    monkeypatch.delenv("KUNKUN_FIREFOX_PATH", raising=False)

    assert browser_paths.resolve_firefox_path(str(tmp_path), platform_name="linux") == str(packaged)


def test_resolve_firefox_falls_back_to_existing_playwright_cache(tmp_path, monkeypatch):
    cache_root = tmp_path / "ms-playwright"
    current = cache_root / "firefox-1511" / "firefox" / "Nightly.app" / "Contents" / "MacOS" / "firefox"
    current.parent.mkdir(parents=True)
    current.write_text("", encoding="utf-8")

    monkeypatch.delenv("KUNKUN_FIREFOX_PATH", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache_root))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)

    assert browser_paths.resolve_firefox_path(tmp_path / "app", platform_name="darwin") == str(current)


def test_resolve_chrome_falls_back_to_playwright_cache(tmp_path, monkeypatch):
    cache_root = tmp_path / "ms-playwright"
    chrome = (
        cache_root
        / "chromium-1217"
        / "chrome-mac-arm64"
        / "Google Chrome for Testing.app"
        / "Contents"
        / "MacOS"
        / "Google Chrome for Testing"
    )
    chrome.parent.mkdir(parents=True)
    chrome.write_text("", encoding="utf-8")

    monkeypatch.delenv("KUNKUN_CHROME_PATH", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache_root))
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)
    monkeypatch.setattr(browser_paths.os.path, "exists", lambda path: str(path).startswith(str(cache_root)))

    assert browser_paths.resolve_chrome_path(platform_name="darwin") == str(chrome)


def test_resolve_chrome_uses_env_override_when_file_exists(tmp_path, monkeypatch):
    chrome = tmp_path / "Google Chrome"
    chrome.write_text("", encoding="utf-8")
    monkeypatch.setenv("KUNKUN_CHROME_PATH", str(chrome))

    assert browser_paths.resolve_chrome_path(platform_name="darwin") == str(chrome)


def test_resolve_chrome_returns_none_when_no_candidate_exists(monkeypatch):
    monkeypatch.delenv("KUNKUN_CHROME_PATH", raising=False)
    monkeypatch.setattr(browser_paths.shutil, "which", lambda name: None)
    monkeypatch.setattr(browser_paths.os.path, "exists", lambda path: False)

    assert browser_paths.resolve_chrome_path(platform_name="linux") is None


def test_launch_kwargs_omit_missing_executable_path():
    assert browser_paths.launch_kwargs(None, headless=True) == {"headless": True}


def test_launch_kwargs_include_existing_executable_path(tmp_path):
    executable = tmp_path / "chrome"
    executable.write_text("", encoding="utf-8")

    assert browser_paths.launch_kwargs(str(executable), headless=False) == {
        "headless": False,
        "executable_path": str(executable),
    }
