from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

import pytest

from config.configs import (
    OAUTH_DEFAULT_DEVICE_MODE,
    OAUTH_STATUS_CLOSED,
    OAUTH_STATUS_COMPLETED,
    OAUTH_STATUS_FAILED,
    OAUTH_STATUS_PREFIX,
    PAGE_GOTO_TIMEOUT_MS,
)
from libs import oauth_login
from libs.oauth_login import (
    OAuthArgsError,
    OAuthLaunchArgs,
    OAuthLaunchError,
    build_fingerprint_seed,
    device_kernel_family,
    emit_oauth_status,
    extract_redirect_host,
    load_oauth_device,
    normalize_proxy,
    parse_oauth_args,
    parse_proxy_config,
    run_oauth_launch,
    select_device_by_profile_id,
    should_launch_chromium,
    status_for_window_close,
    summarize_exception,
    url_matches_completion,
)

REDIRECT_URI = "http://localhost:54545/callback"
AUTH_URL = (
    "https://auth.example.com/oauth?client_id=kunkun&redirect_uri="
    + quote(REDIRECT_URI, safe="")
)

DEVICES = [
    {
        "userAgent": (
            "Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/138.0.7204.180 Mobile Safari/537.36"
        ),
        "platform": "Linux aarch64",
        "width": 393,
        "height": 873,
        "pixelRatio": 2.75,
        "renderer": "Adreno (TM) 650",
        "browser": "Chrome",
        "version": "15",
    },
    {
        "userAgent": (
            "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
        ),
        "platform": "Linux x86_64",
        "width": 1920,
        "height": 1080,
        "pixelRatio": 1.0,
        "renderer": "Mesa",
        "browser": "Firefox",
        "version": "128.0",
    },
    {
        "userAgent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 "
            "Mobile/15E148 Safari/604.1"
        ),
        "platform": "iPhone",
        "width": 390,
        "height": 844,
        "pixelRatio": 3.0,
        "renderer": "Apple GPU",
        "browser": "Safari",
        "version": "18.0",
    },
]


def _oauth_argv(
    tmp_path: Path,
    *,
    omit: tuple[str, ...] = (),
    flags: tuple[str, ...] = (),
    **overrides: str,
) -> list[str]:
    values: dict[str, str | None] = {
        "--url": AUTH_URL,
        "--proxy": "socks5://127.0.0.1:1080",
        "--profile-id": "account-1",
        "--device-mode": "browser",
        "--user-data-dir": str(tmp_path / "profile"),
        "--callback-prefix": None,
    }
    values.update(overrides)
    argv = ["--oauth-launch", *flags]
    for key, value in values.items():
        if key in omit or value is None:
            continue
        argv.extend([key, value])
    return argv


def _make_args(tmp_path: Path, **overrides: str) -> OAuthLaunchArgs:
    return parse_oauth_args(_oauth_argv(tmp_path, **overrides))


def test_parse_oauth_args_full_contract(tmp_path: Path) -> None:
    args = _make_args(tmp_path)

    assert args.url == AUTH_URL
    assert args.proxy == "socks5://127.0.0.1:1080"
    assert args.profile_id == "account-1"
    assert args.device_mode == "browser"
    assert args.user_data_dir == (tmp_path / "profile").resolve()
    assert args.user_data_dir.is_dir()
    assert args.headless is False
    assert args.callback_prefix is None
    assert args.redirect_host == "localhost"


def test_parse_oauth_args_supports_flags_and_callback_prefix(tmp_path: Path) -> None:
    args = parse_oauth_args(
        _oauth_argv(
            tmp_path,
            flags=("--headless",),
            **{"--callback-prefix": REDIRECT_URI},
        )
    )

    assert args.headless is True
    assert args.callback_prefix == REDIRECT_URI


def test_parse_oauth_args_proxy_dash_means_no_proxy(tmp_path: Path) -> None:
    args = _make_args(tmp_path, **{"--proxy": "-"})

    assert args.proxy is None


def test_parse_oauth_args_defaults_device_mode(tmp_path: Path) -> None:
    args = parse_oauth_args(_oauth_argv(tmp_path, omit=("--device-mode",)))

    assert args.device_mode == OAUTH_DEFAULT_DEVICE_MODE


def test_parse_oauth_args_makes_relative_user_data_dir_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    args = parse_oauth_args(_oauth_argv(tmp_path, **{"--user-data-dir": "relative-profile"}))

    assert args.user_data_dir.is_absolute()
    assert args.user_data_dir == (tmp_path / "relative-profile").resolve()
    assert args.user_data_dir.is_dir()


@pytest.mark.parametrize(
    "overrides",
    [
        {"--url": "ftp://auth.example.com/oauth"},
        {"--url": "not-a-url"},
        {"--proxy": "ftp://127.0.0.1:21"},
        {"--proxy": "socks5://127.0.0.1"},
        {"--device-mode": "soul"},
        {"--profile-id": "   "},
        {"--callback-prefix": "not-a-url"},
    ],
)
def test_parse_oauth_args_rejects_invalid_values(
    tmp_path: Path, overrides: dict[str, str]
) -> None:
    with pytest.raises(OAuthArgsError):
        parse_oauth_args(_oauth_argv(tmp_path, **overrides))


@pytest.mark.parametrize(
    "missing",
    ["--url", "--proxy", "--profile-id", "--user-data-dir"],
)
def test_parse_oauth_args_requires_contract_options(
    tmp_path: Path, missing: str
) -> None:
    with pytest.raises(OAuthArgsError):
        parse_oauth_args(_oauth_argv(tmp_path, omit=(missing,)))


def test_normalize_proxy_bare_host_port_uses_project_socks5_default() -> None:
    assert normalize_proxy("127.0.0.1:1080") == "socks5://127.0.0.1:1080"


def test_parse_proxy_config_splits_credentials_and_engine_server() -> None:
    proxy = parse_proxy_config("http://user:p%40ss@proxy.example:8080")

    assert proxy.scheme == "http"
    assert proxy.host == "proxy.example"
    assert proxy.port == 8080
    assert proxy.username == "user"
    assert proxy.password == "p@ss"
    assert proxy.engine_server == "http://proxy.example:8080"


def test_parse_proxy_config_maps_socks5h_to_engine_socks5() -> None:
    proxy = parse_proxy_config("socks5h://proxy.example:1080")

    assert proxy.engine_scheme == "socks5"
    assert proxy.engine_server == "socks5://proxy.example:1080"


def test_extract_redirect_host_reads_redirect_uri() -> None:
    assert extract_redirect_host(AUTH_URL) == "localhost"
    assert extract_redirect_host("https://auth.example.com/oauth") is None


def test_url_matches_completion_uses_callback_prefix(tmp_path: Path) -> None:
    args = _make_args(tmp_path, **{"--callback-prefix": REDIRECT_URI})

    assert url_matches_completion(f"{REDIRECT_URI}?code=abc", args) is True
    assert url_matches_completion("http://localhost:54545/other", args) is False


def test_url_matches_completion_falls_back_to_redirect_host(
    tmp_path: Path,
) -> None:
    args = _make_args(tmp_path)

    assert args.callback_prefix is None
    assert url_matches_completion(f"{REDIRECT_URI}?code=abc", args) is True
    assert url_matches_completion(args.url, args) is False
    assert url_matches_completion("https://evil.example.com/callback", args) is False


def test_status_for_window_close_depends_on_callback_prefix(
    tmp_path: Path,
) -> None:
    without_prefix = _make_args(tmp_path)
    with_prefix = _make_args(tmp_path, **{"--callback-prefix": REDIRECT_URI})

    assert status_for_window_close(without_prefix) == OAUTH_STATUS_COMPLETED
    assert status_for_window_close(with_prefix) == OAUTH_STATUS_CLOSED


def test_build_fingerprint_seed_omits_proxy_credentials() -> None:
    device = {"userAgent": "UA", "width": 393, "height": 873, "pixelRatio": 3}

    seed = build_fingerprint_seed(device, "http://user:secret@proxy.example:8080")

    assert "user" not in seed
    assert "secret" not in seed
    assert "http://proxy.example:8080" in seed


def test_select_device_by_profile_id_is_deterministic() -> None:
    first = select_device_by_profile_id(DEVICES, "profile-a")
    second = select_device_by_profile_id(list(reversed(DEVICES)), "profile-a")

    assert first == second
    assert first in DEVICES


def test_select_device_by_profile_id_changes_with_profile_id() -> None:
    picks = {
        select_device_by_profile_id(DEVICES, f"profile-{index}")["userAgent"]
        for index in range(30)
    }

    assert len(picks) > 1


def test_select_device_by_profile_id_rejects_empty_pool() -> None:
    with pytest.raises(OAuthLaunchError):
        select_device_by_profile_id([], "profile-a")


def test_load_oauth_device_reads_requested_mode_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {
        "modes": {
            "browser": {
                "android": [{"UserAgent": DEVICES[0]["userAgent"]}],
                "iphone": [],
            },
            "wechat": {
                "android": [
                    {
                        "UserAgent": (
                            "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 "
                            "Chrome/138.0.0.0 Mobile Safari/537.36 "
                            "MicroMessenger/8.0.75"
                        )
                    }
                ],
                "iphone": [],
            },
        }
    }
    monkeypatch.setattr(
        oauth_login.device_config,
        "resolve_device_config_file",
        lambda *_args, **_kwargs: tmp_path / "DeviceDataDecode.json",
    )
    monkeypatch.setattr(
        oauth_login.device_config,
        "load_device_config",
        lambda _path: config,
    )

    device = load_oauth_device(_make_args(tmp_path))

    assert "Chrome/138" in device["userAgent"]
    assert "MicroMessenger" not in device["userAgent"]


@pytest.mark.parametrize(
    ("device", "expected_family", "expected_chromium"),
    [
        (
            {"userAgent": "Mozilla/5.0 Chrome/138.0.0.0 Mobile Safari/537.36"},
            "chromium",
            True,
        ),
        (
            {"userAgent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Firefox/128.0"},
            "firefox",
            False,
        ),
        (
            {"userAgent": "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 FxiOS/128.0"},
            "firefox",
            False,
        ),
        (
            {"userAgent": "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Safari/604.1"},
            "firefox",
            False,
        ),
        (
            {"userAgent": "custom-agent", "browser": "Chrome"},
            "chromium",
            True,
        ),
    ],
)
def test_kernel_family_matches_ua(
    device: dict, expected_family: str, expected_chromium: bool
) -> None:
    assert device_kernel_family(device) == expected_family
    assert should_launch_chromium(device) is expected_chromium


def test_build_launch_options_chromium_uses_proxy_and_webrtc_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    args = _make_args(tmp_path, **{"--proxy": "http://user:pass@proxy.example:8080"})

    options = oauth_login._build_launch_options(args, DEVICES[0], True, {})
    launch_args = options["args"]

    assert options["proxy"] == {
        "server": "http://proxy.example:8080",
        "username": "user",
        "password": "pass",
    }
    assert options["user_agent"] == DEVICES[0]["userAgent"]
    assert options["is_mobile"] is True
    assert "executable_path" not in options
    assert isinstance(launch_args, list)
    assert any("disable_non_proxied_udp" in arg for arg in launch_args)


def test_build_launch_options_firefox_uses_socks_prefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    args = _make_args(tmp_path, **{"--proxy": "socks5://127.0.0.1:1080"})

    options = oauth_login._build_launch_options(args, DEVICES[2], False, {})
    prefs = options["firefox_user_prefs"]

    assert "proxy" not in options
    assert isinstance(prefs, dict)
    assert prefs["network.proxy.socks"] == "127.0.0.1"
    assert prefs["network.proxy.socks_port"] == 1080
    assert prefs["network.proxy.socks_version"] == 5
    assert prefs["general.useragent.override"] == DEVICES[2]["userAgent"]
    assert options["is_mobile"] is False


def test_build_launch_options_firefox_supports_http_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    args = _make_args(tmp_path, **{"--proxy": "http://proxy.example:8080"})

    options = oauth_login._build_launch_options(args, DEVICES[2], False, {})
    prefs = options["firefox_user_prefs"]

    assert isinstance(prefs, dict)
    assert prefs["network.proxy.http"] == "proxy.example"
    assert prefs["network.proxy.http_port"] == 8080
    assert prefs["network.proxy.ssl"] == "proxy.example"
    assert "network.proxy.socks" not in prefs


def test_build_launch_options_no_proxy_has_no_proxy_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    args = _make_args(tmp_path, **{"--proxy": "-"})

    options = oauth_login._build_launch_options(args, DEVICES[2], False, {})
    prefs = options["firefox_user_prefs"]

    assert "proxy" not in options
    assert isinstance(prefs, dict)
    assert "network.proxy.type" not in prefs


def test_build_launch_options_rejects_socks_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    args = _make_args(tmp_path, **{"--proxy": "socks5://user:pass@127.0.0.1:1080"})

    with pytest.raises(OAuthLaunchError):
        oauth_login._build_launch_options(args, DEVICES[2], False, {})


def test_status_constants_match_frozen_contract() -> None:
    assert OAUTH_STATUS_PREFIX == "OAUTH_STATUS:"
    assert {
        OAUTH_STATUS_COMPLETED,
        OAUTH_STATUS_FAILED,
        OAUTH_STATUS_CLOSED,
    } == {"completed", "failed", "closed"}


def test_emit_oauth_status_prints_single_flushed_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    emit_oauth_status(OAUTH_STATUS_COMPLETED)

    captured = capsys.readouterr()
    assert captured.out == "OAUTH_STATUS:completed\n"


def test_summarize_exception_redacts_urls_and_tokens() -> None:
    summary = summarize_exception(
        RuntimeError(
            "navigation failed https://auth.example.com/cb?code=SECRET&access_token=TOKEN"
        )
    )

    assert "SECRET" not in summary
    assert "TOKEN" not in summary
    assert "https://" not in summary
    assert summary.startswith("RuntimeError:")


def test_run_oauth_launch_completed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _make_args(tmp_path)

    async def fake_launch(_args: OAuthLaunchArgs) -> str:
        return OAUTH_STATUS_COMPLETED

    monkeypatch.setattr(oauth_login, "_launch_and_wait", fake_launch)

    assert asyncio.run(run_oauth_launch(args)) == 0
    assert capsys.readouterr().out == "OAUTH_STATUS:completed\n"


def test_run_oauth_launch_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _make_args(tmp_path)

    async def fake_launch(_args: OAuthLaunchArgs) -> str:
        return OAUTH_STATUS_CLOSED

    monkeypatch.setattr(oauth_login, "_launch_and_wait", fake_launch)

    assert asyncio.run(run_oauth_launch(args)) == 1
    assert capsys.readouterr().out == "OAUTH_STATUS:closed\n"


def test_run_oauth_launch_failure_emits_failed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = _make_args(tmp_path)

    async def fake_launch(_args: OAuthLaunchArgs) -> str:
        raise RuntimeError("launch failed https://auth.example.com/cb?code=SECRET")

    monkeypatch.setattr(oauth_login, "_launch_and_wait", fake_launch)

    assert asyncio.run(run_oauth_launch(args)) == 1
    captured = capsys.readouterr()
    assert captured.out == "OAUTH_STATUS:failed\n"
    assert "OAUTH_ERROR:" in captured.err
    assert "SECRET" not in captured.err


# ---------------------------------------------------------------------------
# 驱动灰度：Chromium 走 libs.browser_driver，Firefox / 回滚保留 Playwright
# ---------------------------------------------------------------------------


class _FakeContractPage:
    def __init__(self, urls, *, raises_at=None):
        self._urls = list(urls)
        self._index = 0
        self._raises_at = raises_at
        self.navigations = []

    @property
    def url(self):
        if self._raises_at is not None and self._index >= self._raises_at:
            raise RuntimeError("page closed")
        url = self._urls[min(self._index, len(self._urls) - 1)]
        self._index += 1
        return url

    async def navigate(self, url, wait_until="domcontentloaded", timeout_ms=None):
        self.navigations.append((url, wait_until, timeout_ms))


class _FakeContractContext:
    def __init__(self, page):
        self.page = page
        self.scripts = []
        self.navigation_timeout_ms = None

    async def new_page(self):
        return self.page

    async def add_init_script(self, js):
        self.scripts.append(js)

    def set_default_navigation_timeout(self, ms):
        self.navigation_timeout_ms = ms


class _FakeContractDriver:
    def __init__(self, context):
        self.context = context
        self.closed = 0

    async def new_context(self, options=None):
        return self.context

    async def close(self):
        self.closed += 1


def _install_driver_path(monkeypatch, *, urls, raises_at=None, device=None):
    """把 OAuth 驱动层路径替换成 fake 驱动，并捕获 LaunchOptions。"""
    page = _FakeContractPage(urls, raises_at=raises_at)
    context = _FakeContractContext(page)
    driver = _FakeContractDriver(context)
    captured = {}

    async def fake_open_session(options, **kwargs):
        captured["options"] = options
        captured["kwargs"] = kwargs
        return driver

    monkeypatch.setattr(oauth_login, "open_session", fake_open_session)
    monkeypatch.setattr(
        oauth_login, "load_oauth_device", lambda _args: dict(device or DEVICES[0])
    )
    monkeypatch.setattr(oauth_login, "OAUTH_COMPLETED_GRACE_SECONDS", 0)
    monkeypatch.setattr(oauth_login, "_resolve_executable", lambda _use: None)
    captured["page"] = page
    captured["context"] = context
    captured["driver"] = driver
    return captured


def test_chromium_oauth_uses_driver_layer_with_persisted_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_BROWSER_DRIVER", raising=False)
    args = _make_args(tmp_path, **{"--proxy": "1.2.3.4:1080"})
    captured = _install_driver_path(monkeypatch, urls=[f"{REDIRECT_URI}?code=abc"])

    status = asyncio.run(oauth_login._launch_and_wait(args))

    assert status == OAUTH_STATUS_COMPLETED
    options = captured["options"]
    assert options.engine == options.kernel == "chromium"
    assert options.driver == "nodriver"
    assert options.user_data_dir == str(args.user_data_dir)  # --user-data-dir 持久化
    assert options.proxy == args.proxy  # OAuth CLI 归一化后的串原样交给驱动后端
    assert options.headless is False
    assert options.device_record["userAgent"] == DEVICES[0]["userAgent"]

    context = captured["context"]
    assert context.navigation_timeout_ms == PAGE_GOTO_TIMEOUT_MS
    assert len(context.scripts) == 1
    assert "navigator" in context.scripts[0]

    page = captured["page"]
    assert page.navigations and page.navigations[0][0] == args.url
    assert page.navigations[0][1] == "domcontentloaded"
    assert 0 < page.navigations[0][2] <= PAGE_GOTO_TIMEOUT_MS
    assert captured["driver"].closed == 1


def test_oauth_rollback_to_playwright_keeps_persistent_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUNKUN_BROWSER_DRIVER", "playwright")
    args = _make_args(tmp_path)
    called = {}

    async def fake_playwright(args_, device, use_chromium):
        called["use_chromium"] = use_chromium
        return OAUTH_STATUS_COMPLETED

    async def fake_driver(args_, device):
        raise AssertionError("回滚到 playwright 时不应走驱动层")

    monkeypatch.setattr(oauth_login, "load_oauth_device", lambda _args: dict(DEVICES[0]))
    monkeypatch.setattr(oauth_login, "_launch_and_wait_playwright", fake_playwright)
    monkeypatch.setattr(oauth_login, "_launch_and_wait_nodriver", fake_driver)

    assert asyncio.run(oauth_login._launch_and_wait(args)) == OAUTH_STATUS_COMPLETED
    assert called["use_chromium"] is True


def test_firefox_device_always_uses_playwright_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_BROWSER_DRIVER", raising=False)
    args = _make_args(tmp_path)
    called = {}

    async def fake_playwright(args_, device, use_chromium):
        called["use_chromium"] = use_chromium
        return OAUTH_STATUS_CLOSED

    async def fake_driver(args_, device):
        raise AssertionError("Firefox 内核只能由 Playwright 驱动")

    monkeypatch.setattr(oauth_login, "load_oauth_device", lambda _args: dict(DEVICES[1]))
    monkeypatch.setattr(oauth_login, "_launch_and_wait_playwright", fake_playwright)
    monkeypatch.setattr(oauth_login, "_launch_and_wait_nodriver", fake_driver)

    assert asyncio.run(oauth_login._launch_and_wait(args)) == OAUTH_STATUS_CLOSED
    assert called["use_chromium"] is False


def test_driver_path_reports_closed_when_window_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_BROWSER_DRIVER", raising=False)
    args = _make_args(tmp_path, **{"--callback-prefix": REDIRECT_URI})
    captured = _install_driver_path(monkeypatch, urls=[args.url], raises_at=1)

    assert asyncio.run(oauth_login._launch_and_wait(args)) == OAUTH_STATUS_CLOSED
    assert captured["driver"].closed == 1


def test_driver_path_times_out_before_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUNKUN_BROWSER_DRIVER", raising=False)
    args = _make_args(tmp_path)
    captured = _install_driver_path(monkeypatch, urls=[args.url])
    monkeypatch.setattr(oauth_login, "OAUTH_LAUNCH_TIMEOUT_SECONDS", 0)

    with pytest.raises(OAuthLaunchError):
        asyncio.run(oauth_login._launch_and_wait(args))
    assert captured["driver"].closed == 1
