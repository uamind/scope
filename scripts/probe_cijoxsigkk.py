"""Probe chat.cijoxsigkk.living WeChat/focus-mode runtime behavior.

This script is an investigation artifact. It runs Chromium headless with a
KunKun WeChat UA, captures network/script/frame/runtime evidence, and writes a
redacted JSON report under reports/cijoxsigkk_focus_probe/.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright  # noqa: E402

from libs import Ruln, browser_paths  # noqa: E402

TARGET_URL = "https://chat.cijoxsigkk.living/?t=MZ-M18C4440TdF27TkUDDur0RUjgcUk9w82Qb7JGQ0z9B44J9QVjEIA65Gd3RwZF"
UA = "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.177 Mobile Safari/537.36 XWEB/1460075 MMWEBSDK/20260202 MMWEBID/650 REV/de1cccd0f4c5508db482ba76afa31a78c3186e17 MicroMessenger/8.0.71.3080(0x2800473E) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
REPORT_DIR = Path("reports/cijoxsigkk_focus_probe")

INIT_PROBE = r"""
(() => {
  window.__probe__ = {logs: [], ua: navigator.userAgent};
  const log = (type, data) => { try { window.__probe__.logs.push({type, data, ts: Date.now()}); } catch (e) {} };
  const originalFetch = window.fetch;
  if (originalFetch) {
    window.fetch = function(input, init) {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      log('fetch', {url, method: (init && init.method) || 'GET'});
      return originalFetch.apply(this, arguments).then((resp) => {
        log('fetch-response', {url: resp.url, status: resp.status});
        return resp;
      }).catch((err) => { log('fetch-error', {url, message: String(err && err.message || err)}); throw err; });
    };
  }
  const XHR = window.XMLHttpRequest;
  if (XHR) {
    const rawOpen = XHR.prototype.open;
    const rawSend = XHR.prototype.send;
    XHR.prototype.open = function(method, url) { this.__probe_url = url; this.__probe_method = method; return rawOpen.apply(this, arguments); };
    XHR.prototype.send = function() { log('xhr', {url: this.__probe_url, method: this.__probe_method}); return rawSend.apply(this, arguments); };
  }
  const rawSetItem = Storage.prototype.setItem;
  Storage.prototype.setItem = function(k, v) { log('storage-set', {key: String(k), value: String(v).slice(0, 120)}); return rawSetItem.apply(this, arguments); };
  window.addEventListener('message', (event) => log('message', {origin: event.origin, data: String(event.data).slice(0, 300)}));
})();
"""


def redact_url(url: str) -> str:
    return re.sub(r"([?&](?:t|token|key|sign|auth|id)=)[^&#]+", r"\1[REDACTED]", url)


async def run() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    events: list[dict] = []
    responses: list[dict] = []
    failures: list[dict] = []
    scripts: dict[str, str] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            **browser_paths.launch_kwargs(
                browser_paths.resolve_chrome_path(),
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
        )
        device = {
            "userAgent": UA,
            "width": 390,
            "height": 844,
            "pixelRatio": 3,
            "platform": "Linux armv8l",
            "renderer": "Adreno (TM) 650",
            "vendor": "Qualcomm",
        }
        fingerprint_seed = f"{UA}|390x844|3|Adreno (TM) 650|probe"
        context = await browser.new_context(
            user_agent=UA,
            viewport={"width": 390, "height": 844},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            locale="zh-CN",
            ignore_https_errors=True,
            extra_http_headers={
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
            },
        )
        await context.add_init_script(INIT_PROBE)
        await Ruln.wechatRulnAsync(
            context, device, str(REPORT_DIR), fingerprint_seed=fingerprint_seed
        )
        page = await context.new_page()
        page.on(
            "console",
            lambda msg: events.append(
                {"type": "console", "level": msg.type, "text": msg.text[:500]}
            ),
        )
        page.on(
            "pageerror",
            lambda exc: events.append({"type": "pageerror", "text": str(exc)[:500]}),
        )
        page.on(
            "requestfailed",
            lambda req: failures.append(
                {
                    "url": redact_url(req.url),
                    "method": req.method,
                    "failure": req.failure,
                }
            ),
        )

        async def on_response(resp):
            item = {
                "url": redact_url(resp.url),
                "status": resp.status,
                "content_type": resp.headers.get("content-type", ""),
            }
            responses.append(item)
            ctype = item["content_type"]
            path = urlsplit(resp.url).path
            if ("javascript" in ctype or path.endswith(".js")) and len(scripts) < 12:
                try:
                    text = await resp.text()
                    name = f"script_{len(scripts) + 1}_{Path(path).name or 'inline'}.js"
                    scripts[redact_url(resp.url)] = name
                    (REPORT_DIR / name).write_text(text, encoding="utf-8")
                except Exception:
                    pass

        page.on("response", lambda resp: asyncio.create_task(on_response(resp)))

        try:
            await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("load", timeout=12000)
            except Exception:
                pass
            await page.wait_for_timeout(8000)
        except Exception as exc:
            events.append({"type": "goto-error", "text": str(exc)[:500]})

        screenshot = REPORT_DIR / "final.png"
        await page.screenshot(path=str(screenshot), full_page=True)
        frames = []
        for frame in page.frames:
            try:
                body_text = await frame.locator("body").inner_text(timeout=1500)
            except Exception:
                body_text = ""
            try:
                state = await frame.evaluate(
                    """() => ({
                      url: location.href,
                      title: document.title,
                      readyState: document.readyState,
                      ua: navigator.userAgent,
                      webdriver: navigator.webdriver,
                      maxTouchPoints: navigator.maxTouchPoints,
                      hasWx: typeof window.wx,
                      hasBridge: typeof window.WeixinJSBridge,
                      wxEnv: window.__wxjs_environment,
                      hasConnection: !!navigator.connection,
                      connection: navigator.connection ? {type:navigator.connection.type, effectiveType:navigator.connection.effectiveType, downlink:navigator.connection.downlink, rtt:navigator.connection.rtt} : null,
                      hasBattery: typeof navigator.getBattery,
                      batteryDescriptor: (() => { try { const d = Object.getOwnPropertyDescriptor(navigator, 'getBattery') || Object.getOwnPropertyDescriptor(Navigator.prototype, 'getBattery'); return d ? Object.keys(d).join(',') : null; } catch(e) { return 'error'; } })(),
                      hasVibrate: typeof navigator.vibrate,
                      hasShare: typeof navigator.share,
                      hasClipboard: !!navigator.clipboard,
                      hasMediaDevices: !!navigator.mediaDevices,
                      hasDeviceMotion: typeof window.DeviceMotionEvent,
                      hasDeviceOrientation: typeof window.DeviceOrientationEvent,
                      hasTouchEvent: typeof window.TouchEvent,
                      hasChromeWebview: !!(window.chrome && window.chrome.webview),
                      localStorage: Object.keys(localStorage || {}).slice(0, 20),
                      sessionStorage: Object.keys(sessionStorage || {}).slice(0, 20),
                      probe: window.__probe__ || null
                    })"""
                )
            except Exception as exc:
                state = {"eval_error": str(exc)}
            frames.append(
                {
                    "url": redact_url(frame.url),
                    "body_text": body_text[:1200],
                    "state": state,
                }
            )

        report = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "target": redact_url(TARGET_URL),
            "final_url": redact_url(page.url),
            "title": await page.title(),
            "frames": frames,
            "responses": responses,
            "failures": failures,
            "events": events,
            "scripts": scripts,
            "screenshot": str(screenshot),
        }
        (REPORT_DIR / "probe.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        await browser.close()


if __name__ == "__main__":
    asyncio.run(run())
