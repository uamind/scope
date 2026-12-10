# SCOPE · 巡界

> **English** · [简体中文](README.zh-CN.md)

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue.svg"></a>
  <a href="https://github.com/uamind/scope/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/uamind/scope?style=social"></a>
  <a href="https://github.com/uamind/scope/commits/master"><img alt="Last commit" src="https://img.shields.io/github/last-commit/uamind/scope"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
</p>

> SCOPE (巡界) — a task console for mobile-environment fingerprint browsers.

SCOPE is a PySide6-based automation platform for mobile fingerprint browsing (the rename history is recorded in the `Unreleased` section of `CHANGELOG.md`). The driver layer has two backends — nodriver (Chromium, direct CDP) and Playwright (Firefox engine plus a Chromium fallback channel) — while business code depends only on one `BrowserDriver` contract, so engines and drivers stay fully decoupled. The project focuses on mobile device profiles, exact userAgent preservation, fingerprint injection, vision-based captcha / auto-reply recognition, proxy switching and per-run reports.

A run is split into four auditable layers: device (a four-mode device library that preserves the original userAgent exactly), fingerprint (per-item injection of Canvas / WebGL / touch / timezone), network (plain proxy plus traffic proxy, with OpenWrt switching), and execution (scan count, dwell, interval, ratio allocation, concurrency and queueing). Captchas and auto-replies go through vision recognition, with automatic retry and screenshots on failure. Run artifacts are archived per `runs/gui-<time>-<mode>-<seq>/`, with the report, network log and screenshots side by side. Three shells, one core: the desktop GUI orchestrates and inspects, the WebUI (`/ui`, native ES modules, zero build) watches remotely over SSE, and FastAPI + MCP expose the whole capability to other systems through 20 tools (including 2 browser-provisioning tools).

## Core features

- PySide6 desktop GUI.
- Dual browser-automation drivers: nodriver (Chromium, direct CDP, default) + Playwright (Firefox engine and the Chromium fallback channel).
- Driver abstraction layer `libs/browser_driver/`: business code depends only on the `BrowserDriver` contract, and engines (Gecko/Blink) stay decoupled from driver implementations.
- Mobile device spoofing for QQ, WeChat and browser modes.
- Exact preservation of the full original userAgent from the device profile.
- JS injection for fingerprints, Canvas, WebGL, touch environment and more.
- Vision-based captcha recognition with mouse / keyboard coordinate actions.
- Vision-based auto-reply flow.
- SOCKS5/HTTP proxy configuration and OpenWrt network switching.
- JSON reports for per-run scan records.
- Theme styles and the Qt Designer UI generated in sync.
- Public API service (FastAPI, `--api-serve`): async tasks, SSE event stream, result queries, HMAC webhooks, 14 stable error codes and an OpenAPI 3.1 contract.
- Device instances and CDP relay (P1): `POST /api/v1/instances` launches a Chromium with its own profile directory / proxy / fingerprint (fixed `engine=chromium` + `driver=nodriver`) and issues instance-scoped CDP addresses (`ws` plus Chrome-shaped discovery endpoints, with tickets and a policy layer); nine semantic actions, screenshots, SSE live view and a synthetic cursor. Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp are only **external CDP clients**, not drivers.
- WebUI console (`/ui`): native ES modules, zero build, with five views (running board / tasks / devices / proxies / settings) in the same process as the service.
- MCP service (stdio): plugs scanning, instance control and browser provisioning straight into AI clients — 20 tools (10 task + 8 instance + 2 browser provisioning) with Bearer auth.
- Health check and engine probe: `/healthz` reports liveness / readiness / queue depth in layers, with an optional "really launch it" probe that tells you whether the engine can actually run (see below).

## Project layout

```text
config/           centralised config: name, version, paths, thresholds, log format, theme, AI prompts
libs/             browsers, fingerprints, captcha, auto-reply, proxy, logging, reports
libs/browser_driver/   driver abstraction: BrowserDriver contract + selector rules + two backends + preflight
libs/browser_readiness.py  "can the engine really launch?" probe (shared by /healthz and engine R2)
libs/kunkun_engine/    GUI-less engine: TaskSpec contract, session orchestration, visit sequences, metrics
api_service/      FastAPI service (routers / supervisor / child-process workers / SSE / audit / MCP)
ui_web/           WebUI console (native ES modules, zero build, mounted at /ui)
ui/               Qt Designer sources and the generated UI Python files
js/               fingerprint injection, device data and theme assets
design/           design-token single source (tokens.json) and visual-acceptance screenshots
docs/             plans, release reports, API docs, reverse-engineering and design notes
img/              application icons, including logo.ico / logo2.ico used by PyInstaller and Qt
scripts/          UI generation, theme build, visual gates, probe and smoke scripts
tests/            unit tests (api_service/tests/ holds service-side tests)
main.py           single entry point: GUI (default) / --oauth-launch / --api-serve
pyproject.toml    uv/Python project config
```

## Requirements

- Python 3.12+ (`requires-python = ">=3.12"` in `pyproject.toml`; `.python-version` pins 3.12).
- uv.
- **A usable browser engine.** Release builds **no longer bundle a browser** (`firefox/` was stripped from the package); at runtime the app probes four sources, highest priority first:
  1. **Explicit path**: `SCOPE_BROWSER_CHROME_PATH` / `SCOPE_BROWSER_FIREFOX_PATH` (the legacy `KUNKUN_*` names still work during the transition window), or `browserChromePath` / `browserFirefoxPath` in `setting.ini`;
  2. **App-managed**: `<runtime dir>/browsers/<engine>/<version>/`, downloaded by the first-run wizard or `--browser-setup` (registered in a manifest, and can be inspected / verified / uninstalled from the settings page);
  3. **Playwright cache**: `ms-playwright/{chromium,firefox}-<rev>` reused directly (`PLAYWRIGHT_BROWSERS_PATH` is honoured too);
  4. **System install**: Chrome / Chromium / Edge (on Windows including the four registry App Paths views and the ProgramFiles variants; on macOS `/Applications`, `~/Applications`, Homebrew Caskroom; on Linux `/usr/bin`, `/opt/google/chrome`, `/usr/lib/chromium(-browser)`, snap, flatpak) plus `PATH`.
- **Firefox only accepts Playwright patched builds** (Juggler protocol): a distro Firefox cannot be driven, so it must be downloaded by the app or be a Playwright build of your own (a `uv run playwright install firefox` cache counts). To use your own installed browser, pick Chrome / Chromium / Edge.
- Chrome / Chromium / Edge can use the system installation directly (nodriver driver, installation path resolved automatically), or the app can download a copy of Chrome for Testing.
- A desktop environment supported by PySide6. The first-run wizard needs a session that can show windows; without a desktop use the CLI (`--browser-status` / `--browser-setup` / `--browser-verify`) and wrap it in `xvfb-run` on Linux without X/Wayland.

## Installing dependencies

```bash
uv sync
```

**Initialise the browser on first use** (release builds ship no browser binaries; you can also just open the GUI and follow the first-run wizard):

```bash
uv run python main.py --browser-setup --engine all --yes        # manage Chromium + Firefox
uv run python main.py --browser-setup --engine firefox --yes     # Firefox only (the default engine)
uv run python main.py --browser-setup --engine all --dry-run --print-urls   # print URLs and sha256 only, no network
```

- Archive sizes, measured by the bundled version matrix (`libs/browser_provision/browsers.lock.json`): **Chromium ≈ 162–173 MiB, Firefox ≈ 93–110 MiB** (platform and architecture dependent). Requiring one download on first use (or explicitly choosing "use my own browser") is **a deliberate trade-off**: installers no longer carry an extra 300 MB and server-side distribution costs go down.
- Download URLs and sha256 come only from the bundled resource `libs/browser_provision/browsers.lock.json` (release builds must ship it, otherwise in-app installation always reports `lock_missing`); CI checks that the table was not hand-edited with `uv run python tools/gen_browser_lock.py --check`.
- If downloads stall, try in order: `browserMirror` in `setting.ini` (https mirror) → `browserDownloadProxy=system` (use the system proxy) → `--offline-dir DIR` (a directory of pre-downloaded zips). **The default `browserDownloadProxy=task` is equivalent to a direct connection in the install scenario** (installation happens before any task exists, so there is no task proxy context — see the next section).
- For development / A-B comparison you can still run `uv run playwright install`; the app will detect Playwright cached engines as the `playwright_cache` source. It is not a prerequisite for release builds.

## Where browsers come from (not bundled · three-platform detection · in-app install)

### First-run wizard (default engine behaviour unchanged)

When the GUI is opened for the first time on a clean machine it handles `browserAutoInit` (in `setting.ini`, default `ask`) as follows:

| `browserAutoInit` | Behaviour |
|---|---|
| `ask` (default) | Navigates to Settings → Browser and expands the wizard: two cards list the detected candidates (source / version / path / status), with "Download managed Firefox" (a typical zip is 93–110 MiB), "Use my own Chrome" and "Skip for now" |
| `always` | No questions: starts downloading managed Firefox immediately (the same path as clicking "Start initialisation") |
| `never` | No navigation and no ini writes; only a banner saying "no usable engine found · browserAutoInit=never…" |

- As long as **any engine** is available (even just system Chrome) the wizard stays out of the way: no "you already have Chrome yet it nags about Firefox every day".
- "Skip for now" records `browserSetupSeen=1`; afterwards, clicking "Run" is intercepted by the task entry with a three-way prompt (install managed Firefox / use my Chrome / Settings → Browser).
- Installs take effect immediately with no restart (the in-process cache is invalidated by the manifest `(mtime, size)` fingerprint).

### Managed install (`<runtime dir>/browsers/`)

```text
<runtime dir>/browsers/
  manifest.json              # authoritative manifest: per version status / source / sha256 / checked-at / lease
  browsers.lock.json         # version matrix allowed for download (bundled resource by default, runtime-overridable)
  .install.lock              # cross-process mutex: one install per engine
  downloads/                 # *.part resumable files
  <engine>/<version>/...     # the extracted full build
```

- State machine: `precheck → downloading → verifying → extracting → registering → probing → ready` (failures go to `failed(reason)`; an interrupted download keeps its `.part` and resumes with Range next time; the GUI uses Qt signals, the WebUI/API uses the SSE `browser.install.*` channel, and the CLI prints line-based progress).
- Integrity: size + sha256 are always verified (the table holds **real digests**, not TOFU). Extraction first lands in `<target>.tmp-<pid>` and is then atomically renamed; absolute paths / `..` / symlinks / entries above 1.5 GB or 200 000 items are rejected.
- Concurrency and disk: losing the `.install.lock` race yields `queue_full` (429, `reason=install_in_progress`); the precheck demands `download size × 1.6 + 200 MB` of headroom and reports `disk_full` otherwise.
- Removal: `--browser-forget` deletes only versions that are "not leased and not current"; `cleanup_stale` clears only `.part` / `.tmp-*` older than 24h and **never** deletes a registered installation directory.

### Settings (`setting.ini`, nine keys)

| Key | Default | Effect at runtime |
|---|---|---|
| `browserEngine` | `auto` | Engine intent: `auto` (Firefox first) / `chromium` / `firefox`. API tasks use `TaskSpec.device.engine` and ignore the ini |
| `browserSource` | `auto` | **Source filter**: `managed` uses only managed installs (Playwright cache included) and ignores system installs; `system` uses only local installs and ignores managed ones; `custom` uses only the two custom paths; `auto` does not filter. Filtered-out candidates are marked `source_not_allowed` in `--browser-status` |
| `browserPinnedVersion` | empty | **Pin**: only that version is accepted; if it is not installed locally the app errors out explicitly (the `--browser-status` explanation says "pinned to X, but … has no candidate for that version") and never silently switches |
| `browserAutoInit` | `ask` | First-run wizard tri-state (see above) |
| `browserSetupSeen` | `0` | Whether the wizard has already been shown / handled; the pre-task interception uses it to tell "the user explicitly declined" |
| `browserChromePath` / `browserFirefoxPath` | empty | Custom executable paths (required when `browserSource=custom`, otherwise the "Download or update" button is greyed out and asks you to "Specify path…" first); a custom Firefox path must pass the real-launch probe, otherwise it is marked `not_playwright_build` |
| `browserMirror` | empty | https mirror prefix (only scheme + host are replaced; plain http needs `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1` and logs a warning) |
| `browserDownloadProxy` | `task` | Download proxy tri-state, see the table below |

`browserDownloadProxy` three modes (single implementation point: `libs/browser_provision/install.py:download_trust_env`):

| Value | httpx `trust_env` | Meaning |
|---|---|---|
| `task` (default) | `False` | Uses the task own proxy; but **installation happens before a task is created and has no task context, so it is equivalent to a direct connection**. On restricted networks, switch to `system` explicitly or configure `browserMirror` |
| `system` | `True` | Uses the system / environment proxy (`HTTPS_PROXY` etc.); **on Windows it also reads the IE/WinINET proxy settings (`ProxyEnable`/`ProxyServer`), so it works even without environment variables** |
| `none` | `False` | Forces a direct connection and ignores proxy environment variables |

Invalid values are treated as `task` with a warning instead of crashing the install.

Related environment variables (new names win, legacy names still work during the transition window): `SCOPE_BROWSER_CHROME_PATH`, `SCOPE_BROWSER_FIREFOX_PATH`, `SCOPE_BROWSER_MIRROR`, `SCOPE_BROWSER_OFFLINE_DIR`, `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR`, `PLAYWRIGHT_DOWNLOAD_HOST`, `PLAYWRIGHT_BROWSERS_PATH`.

### Four CLI commands (diagnose and initialise without a GUI)

```bash
uv run python main.py --browser-status                 # read-only: full candidate table for both engines + selection + settings + version matrix
uv run python main.py --browser-status --json          # machine-readable (includes settings / provision_mode / lock_table_origin)
uv run python main.py --browser-setup --engine all --yes
uv run python main.py --browser-setup --engine firefox --offline-dir /mnt/usb/zips
uv run python main.py --browser-setup --engine all --dry-run --print-urls   # read the table only, zero network
uv run python main.py --browser-verify --engine all    # really launch every managed version
uv run python main.py --browser-forget --engine chromium --version 145.0.7632.6
```

- `--source auto|managed|system|custom` temporarily overrides `browserSource` from the ini (`--browser-setup` accepts only `auto|managed`: system and custom sources have nothing to download).
- Exit codes: `0` success / candidates found; `1` failure (missing version matrix, non-interactive environment without `--yes`, install or verification failure); `2` no candidate at all.

### Existing users and rollback

- **Existing users**: a `firefox/` directory next to the exe is still detected as `legacy_bundled` (read-only compatibility, kept for two release cycles). The settings page offers a one-click migration into the managed directory: `os.replace` on the same volume; on cross-volume copies → verify against the file list / sizes / sha256 → delete the source only after it passes; **any failure keeps the original directory**. On success the manifest records `source=managed` and the target keeps a `.legacy-migrated.json` audit file.
- **One-flag rollback**: `SCOPE_BROWSER_PROVISION=legacy` makes resolution use only the frozen 2.9.0 table (no downloads, no manifest, ignores `<runtime dir>/browsers/`); the first line of `--browser-status` prints "rollback mode legacy: resolving against the 2.9.0 frozen table, install / upgrade unavailable" and the matrix row shows "not used (rollback mode uses the 2.9.0 frozen table)". Limits: managed installs are invisible, `browserSource` / `browserPinnedVersion` have no effect, and nothing is auto-migrated.
- A single-engine fallback is `browserSource=system` (local installs only); the release fallback keeps the previous full package (including `firefox/`) for one cycle.

## Engine choice (Firefox by default, Chrome optional)

**The default engine is still Firefox**: `auto` uses Firefox (Playwright) whenever Firefox is available; Chromium is used only when Firefox is unavailable, when Firefox hits an http(s) proxy, or when you explicitly ask for Chrome. To switch, tick "Use Chrome (default Firefox)" in the main window, or pass `device.engine="chromium"` in `TaskSpec`.

| Entry point | How to choose | Result |
|---|---|---|
| Desktop GUI | "Use Chrome (default Firefox)" checkbox | ticked = `chromium`; unticked = `auto` (Firefox first) |
| Desktop banner | Runtime text | Default Firefox (currently available) / Default Firefox · no Firefox detected (falling back to Chrome) / Chrome selected (currently available) / Chrome selected · no Chrome detected (will fail) / the config file specifies Firefox |
| `setting.ini` | `browserEngine` = `auto` / `chromium` / `firefox` | A missing key means `auto`; invalid values fall back to `auto` with a warning; the legacy key `chrome` is deprecated and ignored |
| API / MCP | `TaskSpec.device.engine` (`auto` / `chromium` / `firefox`) | Single source of truth, **never reads the desktop ini**: ticking Chrome on the desktop does not affect API tasks |

- **The choice is remembered**: the GUI checkbox writes `browserEngine` to `setting.ini` and survives restarts; unticking returns to the default (Firefox first) and writes back `auto`. When the ini explicitly says `firefox` the checkbox renders unticked, and clicking it explicitly switches to `chromium` (the banner notes "the config file Firefox choice was overridden").
- **Explicit choice wins**: with `engine=chromium` a BrowserScan detection page no longer forces a return to Firefox, while the existing `auto` rules stay exactly as they were. Choosing Chrome explicitly against a BrowserScan page or an iPhone/iPad device UA produces a hint ("executed as you chose" / "engine and UA family do not match, a site may notice") but **does not change the engine**.
- **Choosing Chrome needs system Chrome or a managed Chromium**: the engine is checked for availability before launch, and an unavailable engine fails immediately (`browser_launch_failed`, HTTP 502 on the API side) with **no silent Firefox fallback**. Three ways out: run `uv run python main.py --browser-setup --engine chromium --yes`, set `SCOPE_BROWSER_CHROME_PATH` (the legacy `KUNKUN_CHROME_PATH` still works) to an executable, or use another locally installed engine; `browserSource=system` forces local installs only.

Example `setting.ini` (a missing key means `auto`):

```ini
# Browser engine: auto = Firefox by default; chromium = use Chrome; firefox = explicit Firefox
browserEngine = auto
```

## Browser driver switch (SCOPE_BROWSER_DRIVER)

Chromium is driven by nodriver by default (direct CDP, smaller anti-detection surface); one flag returns to the pre-migration behaviour:

```bash
# default: Chromium via nodriver, Firefox always via Playwright
uv run python main.py

# full-chain rollback: every engine via Playwright (Firefox engine + Chromium fallback channel)
SCOPE_BROWSER_DRIVER=playwright uv run python main.py
```

- Environment variable `SCOPE_BROWSER_DRIVER`: `nodriver` (default) / `playwright` (rollback); invalid values fall back to the default.
- API tasks can set `browser.driver` explicitly in `TaskSpec` (`auto` / `nodriver` / `playwright`); `auto` follows the environment variable above.
- Engine rules (`libs/browser_driver/selector.py`): with `engine=auto` and Firefox available, Firefox (Playwright) is used; with "Use Chrome" ticked or `engine=chromium`, Chromium is used; **a BrowserScan detection page forces Firefox only under `auto` — an explicit Chrome choice is executed as chosen**; a Firefox engine that meets an http(s) proxy falls back to Chromium. **The Firefox engine can only be driven by Playwright** (nodriver supports the Chromium family only).
- Third-party components and licenses: see `THIRD_PARTY_NOTICES.md` (Playwright Apache-2.0, nodriver AGPL-3.0, mss MIT, websockets BSD-3-Clause, deprecated MIT, wrapt BSD-2-Clause).
- **Environment variable renames (this cycle)**: the three browser variables now use the new names — `SCOPE_BROWSER_DRIVER`, `SCOPE_BROWSER_PROBE`, `SCOPE_BROWSER_PROBE_TIMEOUT`. The legacy names `KUNKUN_BROWSER_DRIVER` / `KUNKUN_BROWSER_PROBE` / `KUNKUN_BROWSER_PROBE_TIMEOUT` **still work** during the transition window: `config/env_compat.py` back-fills both directions on `import config.configs` (setting only the legacy name logs one migration hint; when both are set the new name wins; it is idempotent and does not warn twice).
- **Known boundary**: bare scripts that `import libs.xxx` without importing `config` first bypass the compatibility layer and only see the legacy names; go through a proper entry point such as `main.py` / `api_service/run.py`, or `import config` first.
- Other `KUNKUN_*` names (`KUNKUN_API_*`, `KUNKUN_INSTANCE_*`, `KUNKUN_TASK_CHILD`, `KUNKUN_CHROME_PATH`) are deployment contracts and are unchanged this cycle.

## Health check and engine probe (SCOPE_BROWSER_PROBE)

`GET /healthz` requires no auth and reports in layers:

```json
{"status":"ok","alive":true,"ready":true,"queue_depth":0,"running_tasks":0,
 "browser":{"firefox_available":true,"chromium_available":true,"available":true},
 "device_library":{...},"database":{...}}
```

`ready` = any engine available `and` the device library readable `and` the database healthy. **The endpoint is `/healthz`, not under `/api/v1`.**

By default `firefox_available` only checks whether an executable can be resolved, which does not tell you whether it can actually start. Enable the probe for a real verdict:

```bash
SCOPE_BROWSER_PROBE=1 uv run python main.py --api-serve
# optional: SCOPE_BROWSER_PROBE_TIMEOUT=8 (seconds, default 8)
```

- The probe really launches the browser once and closes it immediately; the first `/healthz` is therefore slower (about 8.6 s measured locally), the result is cached for 600 s and later calls take about 0.01 s.
- A failed probe → `firefox_available=false` plus one warning, and `auto` tasks fall back to Chromium under the existing rules; the `ready` verdict is unchanged (Chromium available means ready).
- **Off by default**: without the variable, behaviour is byte-for-byte identical to earlier versions (path checks only, no real launch).
- To confirm whether Playwright can start the local Firefox at all, use the smoke script (see "Common commands").

## Configuration

Central configuration lives in:

```python
config / configs.py
```

Important conventions:

- Project name, version, author, contact, path filenames, runtime thresholds, log format, theme filenames and AI prompts are maintained in `config/configs.py`.
- GUI and backend logic are separated; the implementation lives under `libs/` and `main.py` is only an entry point.
- The Qt Designer source is `ui/GUI.ui`; `uv run python scripts/generate_qt_ui.py` regenerates `ui/GUI_ui.py` and `ui/GUI.py`.
- QQ, WeChat and browser modes must preserve the full original userAgent from the device profile exactly, and never rewrite it by domain or URL.
- An `ip:port` returned by the proxy API is treated as a SOCKS5 proxy by default; it is treated as HTTP only when it explicitly carries `http://` or `https://`.
- The nine browser-provisioning keys (`browserEngine` / `browserSource` / `browserPinnedVersion` / `browserAutoInit` / `browserSetupSeen` / `browserChromePath` / `browserFirefoxPath` / `browserMirror` / `browserDownloadProxy`) and their runtime semantics are described in "Where browsers come from"; the GUI settings page, the CLI and the API all read the same `setting.ini` (GUI changes apply immediately, the CLI re-reads it on every run).

## Running

```bash
uv run python main.py                 # default: PySide6 desktop GUI
uv run python main.py --api-serve     # API service + WebUI (default 127.0.0.1:8787, loopback only)
uv run python main.py --oauth-launch  # OAuth login flow (separate entry point, no scan tasks)
```

- Binding a non-loopback address requires an explicit `--allow-remote`.
- The first start creates a SQLite database and `api_token.txt` (a **plaintext** Bearer token — mind the permissions) under `api_data/`.
- Open `http://127.0.0.1:8787/ui` for the WebUI console; the API contract is at `/api/v1/openapi.json`.

## Public interfaces (API / WebUI / MCP)

| Form | Start | Notes |
|---|---|---|
| HTTP API | `uv run python main.py --api-serve` | 42 operations / 36 paths under `/api/v1` (20 task and resource + 16 instance + 6 browser provisioning): task create / query / cancel, SSE event stream, paginated results, device and proxy resources, **device instance lifecycle + CDP metadata / discovery / relay + screenshots + semantic actions + observer event stream**, **browser provisioning (status / install / progress SSE / verify / remove)**, and `/healthz`; unified response envelope + 21 stable error codes (14 base + 7 instance/CDP — browser provisioning adds **zero** new codes) + an OpenAPI 3.1 contract |
| WebUI | same, visit `/ui` | Zero build (native ES modules), CSP `default-src self`; same process and token as the API; the instance observer is at `#/instances`, browser cards at `#/settings` (greyed out without a token) |
| MCP | `uv run python -m api_service.mcp_server` | stdio transport, 20 tools (10 task + 8 instance + 2 browser provisioning: `kunkun_browser_status` / `kunkun_browser_install`), plugging scanning and browser control into AI clients; usage in `.claude/skills/kunkun-api/SKILL.md` and `.claude/skills/kunkun-cdp/SKILL.md` |

Auth: `Authorization: Bearer <token from api_data/api_token.txt>`. The recommended AI pattern is **`/tasks/preview` to see the plan first, then `/tasks` to really run, then poll `/tasks/{id}/results` for the minimal set**.

## Device instances (CDP control)

A task is "run N scan visits, then discard"; an instance is "a fingerprint browser you can operate repeatedly". Use an instance when an AI should click the page itself, when your own Playwright/Puppeteer script should drive the browser, or when a human needs a live view.

```bash
export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)
H="Authorization: Bearer $TOKEN"

# 1) create and synchronously wait for ready (?wait=0-30; dry_run=true returns the plan only)
IID=$(curl -s -X POST "$BASE/api/v1/instances?wait=10" -H "$H" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance_id"])')

# 2) fetch the CDP address and ticket (the only ticket entry point; 10 minutes by default, revoked when the instance closes)
curl -s -H "$H" "$BASE/api/v1/instances/$IID/cdp" | python3 -m json.tool

# 3) operate without speaking CDP: navigate / click / type / evaluate / screenshot …
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" -H "$H" -H 'Content-Type: application/json' \
  -d '{"action":"navigate","url":"https://example.com/"}'

# 4) release (CDP disconnects immediately, the ticket is revoked, the temporary profile directory is deleted)
curl -s -X DELETE -H "$H" "$BASE/api/v1/instances/$IID"
```

Key points:

- **The driver contract is fixed**: instances are `engine=chromium` + `driver=nodriver` only; Playwright and friends are merely external CDP clients (`connect_over_cdp` / `connect`).
- **Policy layer**: CDP methods that change UA / viewport / timezone / language / geolocation are blocked by default and answered with CDP error `-32601` (the connection stays up); `Page.addScriptToEvaluateOnNewDocument` (which Playwright / Puppeteer always call) is allowed by default and every call leaves a `kind=script` audit entry on the action timeline; what needs allow-listing are things such as `Fetch.enable` and `Target.createTarget` (`KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` or an admin token).
- **Observer**: `/ui#/instances` shows JPEG frames, a synthetic cursor and the action timeline; the same data is available over SSE `GET /instances/{id}/events`.
- **Lifecycle**: default TTL 900 s, idle 300 s, 2 instances globally / 1 per token / 1 per device; a crash flips to `failed` within a second.
- The full contract and five copy-paste examples (curl / Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp) are in [docs/api/cdp-guide.md](docs/api/cdp-guide.md); the AI cheat sheet is in [.claude/skills/kunkun-cdp/SKILL.md](.claude/skills/kunkun-cdp/SKILL.md).

Common instance environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `KUNKUN_API_MAX_INSTANCES` | 2 | Global instance limit |
| `KUNKUN_API_INSTANCE_TOKEN_LIMIT` | 1 | Instances per token |
| `KUNKUN_API_INSTANCE_TTL` | 900 | Default hard lifetime (seconds) |
| `KUNKUN_API_INSTANCE_IDLE_TIMEOUT` | 300 | Idle reaping (0 = disabled) |
| `KUNKUN_API_INSTANCE_TICKET_TTL` | 600 | Default instance ticket lifetime |
| `KUNKUN_API_INSTANCE_LEASE_TTL` | 60 | Controller lease TTL |
| `KUNKUN_API_INSTANCE_MAX_CONNECTIONS` | 4 | CDP connections per instance |
| `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` | empty | Admin allow-list (`Domain.method`, comma separated) |
| `KUNKUN_INSTANCE_ALLOW_MULTI_TAB` | 0 | Allow CDP to open new tabs (main tab only by default) |

## Common commands

```bash
uv sync                                   # sync dependencies
uv run pytest                             # full test suite (2588 passed after this documentation pass; independent verification in docs/reports/browser-provision-verification.md)
uvx ruff check .                          # static checks (ruff is not a project dependency, so use uvx)

# generated artifacts (re-run after changing the UI or the theme)
uv run python scripts/generate_qt_ui.py   # ui/GUI.ui → ui/GUI_ui.py + ui/GUI.py (the two are byte-identical)
uv run python scripts/build_theme.py      # design/tokens.json → QSS + ui_web/tokens.css
uv run python scripts/build_theme.py --check    # verify generated artifacts match the tokens
uv run python scripts/check_visual_tokens.py --strict   # colour-source + WCAG contrast gate

# service and interfaces
uv run python main.py --api-serve         # API + WebUI (127.0.0.1:8787)
uv run python -m api_service.mcp_server   # MCP over stdio

# browser engine verification
uv run python scripts/smoke_firefox_auto.py                 # real Firefox smoke (exit 0/1/2)
uv run python scripts/smoke_firefox_auto.py --engine firefox
uv run python scripts/fingerprint_driver_compare.py         # fingerprint comparison across the two drivers

# browser provisioning (release builds bundle no browser)
uv run python main.py --browser-status --json                 # full candidate table + settings + version matrix
uv run python main.py --browser-setup --engine all --yes      # in-app install (use --offline-dir without network)
uv run python main.py --browser-setup --engine all --dry-run --print-urls
uv run python main.py --browser-verify --engine all           # really launch every managed version
uv run python scripts/smoke_browser_provision.py --engine chromium --json   # three-platform smoke (0/1/2)
uv run python tools/gen_browser_lock.py --check               # CI: version matrix self-check (never edits the table)
```

## Data and logs

- `logs/`, `reports/`, `exports/`, browser debug traces, screenshots, recordings and raw run JSON are not committed to Git.
- `img/logo.ico`, `img/logo2.ico` and their PNG/SVG counterparts are required packaging and runtime assets and must be committed; rebuild them with `uv run python scripts/generate_icons.py`.
- Browser binaries are not committed: `firefox/` (the 2.9.0 bundled directory) was stripped from packaging and is not distributed with the source either; managed engines land in `<runtime dir>/browsers/` (`manifest.json` + `browsers.lock.json` + `downloads/`) and that whole directory stays out of Git.
- **An existing `firefox/`**: if that directory still sits next to the exe, detection treats it as `legacy_bundled` read-only compatibility and suggests migrating to `<runtime dir>/browsers/` (same-volume rename, or cross-volume copy then delete the source after verification; any failure keeps the original directory).
- `js/DeviceDataEncode.json` must exist at runtime; it holds the encrypted three-mode device profiles, and the program prefers the copy in the working directory, falling back to `js/DeviceDataEncode.json` in the source tree.
- `js/DeviceDataDecode.json` is the matching plaintext/debug device profile, used only to rebuild, cross-check or update the device library.
- Reports worth keeping should be turned into Markdown under docs or docs/releases.
- `runs/` is the **single root for run artifacts** (`<runtime dir>/runs`): GUI tasks write to `runs/gui-<YYYYMMDD>-<HHMMSS>-<mode>-<seq>/` with the `*.json` report, `networkLog.txt` and `screenshots/` in the same directory; the API chain still writes `runs/<task_id>/` (layout unchanged). Each task logs "artifact directory: …" at start and at end, and the task drawer "Results" tab shows the path.
- `runs/` accumulates with runs and this cycle **does not clean up automatically**; prune by directory age (look with `-print` first, then delete):

```bash
find runs -maxdepth 1 -type d -name gui-* -mtime +30 -print          # only show task dirs older than 30 days
find runs -maxdepth 1 -type d -name gui-* -mtime +30 -exec rm -rf {} +   # run only after confirming
```

- Legacy numeric directories from before the upgrade (`1/`, `2/`, …) are **not deleted and not migrated automatically**: run `uv run python scripts/migrate_run_dirs.py --dry-run` to see the list, then drop `--dry-run` to archive them into `runs/legacy/<old name>/` (rename only, nothing is deleted).
- `api_data/instances/` is the instance profile root: ephemeral instances land in `instances/<instance_id>/profile/` (deleted on close), while `profile="persist"` lands in `instances/profiles/<mode>-<device_id>-<digest8>/` (login state kept; permanently exclusive per device).
- `api_data/` (SQLite, the plaintext `api_token.txt`, `runs/`, `instances/`) and `docs/design/ui-preview/.runtime/` (WebUI test screenshots) are both in `.gitignore`: the former is runtime data, the latter is test output; the committed `impl-*.png` files are visual baselines that a test run does not overwrite.

## Releases and changelog

- Version history: `CHANGELOG.md` (current App `3.0.0` / Python package `0.7.0`)
- Release reports: `docs/releases/`
- Release template: `docs/releases/TEMPLATE.md`
- Plans and research notes: `docs/plans/` (including the volumes under `docs/plans/notes/`)
- Public API docs: `docs/api/`; skill docs: `.claude/skills/kunkun-api/SKILL.md`
- Release self-check: `uv run pytest tests/test_version_consistency.py -q` (cross-checks the version number, the top `CHANGELOG.md` section and the release report)
- Independent browser-provisioning verification: `docs/reports/browser-provision-verification.md` (AC-1..AC-10, with commands and evidence)
- Three-platform smoke record: `docs/reports/browser-provision-smoke.md` (generated by `scripts/smoke_browser_provision.py`, never edit by hand)
- Release notes for this browser-provisioning cycle: `docs/releases/v0.7.0-2026-11-27.md`

Every code change in SCOPE must bump the version number and describe the update in the config file; commit messages must also state the version update.

## License

Released under the **GNU Affero General Public License v3.0** — see [LICENSE](LICENSE) for the full text.

- You may use, modify and redistribute it freely; **if a modified version is offered to users over a network, you must also offer them the corresponding source under AGPL-3.0**.
- For closed-source commercial use, contact the author for a commercial licence.
- Provided "as is", without any express or implied warranty.

## Star history

[![Star History Chart](https://api.star-history.com/svg?repos=uamind/scope&type=Date)](https://star-history.com/#uamind/scope&Date)

If SCOPE saves you some time, a star helps others find it.

## Credentials and runtime data

This repository contains **no keys, tokens, cookies or runtime data**:

| Environment variable | Purpose |
| --- | --- |
| `VISION_API_KEYS` | Keys for the vision model endpoint, comma/semicolon separated (also reads `YXAI_API_KEYS`) |
| `IP138_TOKEN` / `IP138_TOKEN_ALT` | IP geolocation tokens (one per shell skin) |

Runtime artifacts (`runs/`, `api_data/`, `logs/`, `screenshots/`, `automation_rules/traces/`) are all covered by `.gitignore` and never enter version control.
