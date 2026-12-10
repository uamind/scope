#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from playwright.async_api import async_playwright  # noqa: E402

from libs import browser_paths  # noqa: E402

TARGET_URL = "https://murkestcondylopoda.beer/?d=2pzp0_l665ywo_ju/Ciz7V2ZZO"
OUT = Path("reports/murkestcondylopoda_browser_reverse")
RAW = OUT / "raw"
SHOTS = OUT / "screenshots"
for p in (OUT, RAW, SHOTS):
    p.mkdir(parents=True, exist_ok=True)

ANDROID_CHROME_UA = "Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; HMSCore 6.15.4.341; GMSCore 0.3.9.250932) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.7204.180 HuaweiBrowser/16.0.5.311 Mobile Safari/537.36"
DESKTOP_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"

INIT_SCRIPT = r"""
(() => {
  const safeDefine = (obj, prop, descriptor) => { try { Object.defineProperty(obj, prop, descriptor); } catch (e) {} };
  const markNative = (fn, name) => { try { safeDefine(fn, 'toString', { value: () => `function ${name || fn.name || ''}() { [native code] }`, configurable: true }); } catch (e) {} return fn; };
  const ua = navigator.userAgent;
  const isMobileUA = /Android|iPhone|iPad|Mobile/i.test(ua);
  const conn = { type: 'cellular', effectiveType: '4g', downlink: 10, rtt: 50, saveData: false, onchange: null, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; } };
  safeDefine(Navigator.prototype, 'webdriver', { get: () => undefined, configurable: true });
  safeDefine(navigator, 'webdriver', { get: () => undefined, configurable: true });
  safeDefine(Navigator.prototype, 'connection', { get: () => conn, configurable: true });
  safeDefine(navigator, 'connection', { get: () => conn, configurable: true });
  safeDefine(Navigator.prototype, 'maxTouchPoints', { get: () => isMobileUA ? 5 : 0, configurable: true });
  safeDefine(navigator, 'maxTouchPoints', { get: () => isMobileUA ? 5 : 0, configurable: true });
  safeDefine(window, 'orientation', { value: 0, configurable: true, writable: true });
  safeDefine(window, 'ontouchstart', { value: null, configurable: true, writable: true });
  safeDefine(Navigator.prototype, 'getBattery', { value: markNative(function() { return Promise.resolve({ charging: true, chargingTime: 0, dischargingTime: Infinity, level: 1, addEventListener() {}, removeEventListener() {} }); }, 'getBattery'), configurable: true });
  safeDefine(navigator, 'vibrate', { value: markNative(function() { return true; }, 'vibrate'), configurable: true });
  safeDefine(navigator, 'share', { value: markNative(function() { return Promise.resolve(); }, 'share'), configurable: true });
  safeDefine(document, 'hidden', { get: () => false, configurable: true });
  safeDefine(document, 'visibilityState', { get: () => 'visible', configurable: true });
  safeDefine(document, 'hasFocus', { value: markNative(function() { return true; }, 'hasFocus'), configurable: true });
  const logs = [];
  safeDefine(window, '__probeLogs', { value: logs, configurable: true });
  const log = (type, data) => { try { logs.push({ type, data, ts: Date.now() }); } catch (e) {} };
  const rawFetch = window.fetch;
  if (rawFetch) {
    window.fetch = markNative(function(input, init) {
      const url = typeof input === 'string' ? input : (input && input.url);
      log('fetch', { url, method: init && init.method });
      return rawFetch.apply(this, arguments).then((resp) => { log('fetch-response', { url: resp.url, status: resp.status }); return resp; });
    }, 'fetch');
  }
  const rawOpen = XMLHttpRequest.prototype.open;
  const rawSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = markNative(function(method, url) { this.__probeUrl = url; this.__probeMethod = method; return rawOpen.apply(this, arguments); }, 'open');
  XMLHttpRequest.prototype.send = markNative(function(body) { log('xhr-send', { url: this.__probeUrl, method: this.__probeMethod, body: typeof body === 'string' ? body.slice(0, 500) : String(body) }); this.addEventListener('loadend', () => log('xhr-loadend', { url: this.responseURL || this.__probeUrl, status: this.status, text: String(this.responseText || '').slice(0, 500) })); return rawSend.apply(this, arguments); }, 'send');
  const RawWS = window.WebSocket;
  if (RawWS) {
    window.WebSocket = function(url, protocols) { log('websocket-new', { url: String(url) }); const ws = protocols === undefined ? new RawWS(url) : new RawWS(url, protocols); ws.addEventListener('open', () => log('websocket-open', { url: String(url) })); ws.addEventListener('message', (ev) => log('websocket-message', { url: String(url), data: String(ev.data).slice(0, 500) })); ws.addEventListener('error', () => log('websocket-error', { url: String(url) })); return ws; };
    window.WebSocket.prototype = RawWS.prototype;
  }
})();
"""


def decode_d(value: str, shift: int = 7) -> str:
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    out = []
    for ch in value:
        if ch not in alphabet:
            out.append(ch)
        else:
            out.append(alphabet[(alphabet.index(ch) - shift) % len(alphabet)])
    return "".join(out).replace("_", ".")


async def collect_case(pw, name: str, url: str, ua: str, inject: bool = False):
    browser = await pw.chromium.launch(
        **browser_paths.launch_kwargs(
            browser_paths.resolve_chrome_path(), headless=True
        )
    )
    ctx = await browser.new_context(
        user_agent=ua,
        viewport={"width": 393, "height": 873}
        if "Android" in ua
        else {"width": 1366, "height": 768},
        device_scale_factor=2.75 if "Android" in ua else 1,
        is_mobile="Android" in ua,
        has_touch="Android" in ua,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        ignore_https_errors=True,
    )
    if inject:
        await ctx.add_init_script(INIT_SCRIPT)
    page = await ctx.new_page()
    events = {
        "console": [],
        "pageerror": [],
        "requestfailed": [],
        "responses": [],
        "requests": [],
    }
    page.on(
        "console",
        lambda msg: events["console"].append(
            {"type": msg.type, "text": msg.text[:1000]}
        ),
    )
    page.on("pageerror", lambda exc: events["pageerror"].append(str(exc)[:2000]))
    page.on(
        "requestfailed",
        lambda req: events["requestfailed"].append(
            {"url": req.url, "method": req.method, "failure": req.failure}
        ),
    )

    async def on_response(resp):
        url = resp.url
        if any(
            k in url
            for k in ["murkestcondylopoda", "visit.", "/api/", "/ws", ".js", ".css"]
        ):
            item = {
                "url": url,
                "status": resp.status,
                "content_type": resp.headers.get("content-type", ""),
            }
            events["responses"].append(item)
            try:
                if len(events["responses"]) < 80 and (
                    url.endswith(".js")
                    or "/api/" in url
                    or "murkestcondylopoda" in url
                    or "visit." in url
                ):
                    body = await resp.text()
                    h = hashlib.sha256(url.encode()).hexdigest()[:12]
                    suffix = ".js" if ".js" in url else ".txt"
                    (RAW / f"{name}_{h}{suffix}").write_text(
                        body, encoding="utf-8", errors="ignore"
                    )
                    item["body_file"] = str(RAW / f"{name}_{h}{suffix}")
                    item["body_prefix"] = body[:500]
            except Exception as e:
                item["body_error"] = str(e)

    page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            await page.wait_for_load_state("load", timeout=10000)
        except Exception:
            pass
        await page.wait_for_timeout(8000)
    except Exception as e:
        events["goto_error"] = repr(e)
    screenshot = SHOTS / f"{name}.png"
    try:
        await page.screenshot(path=str(screenshot), full_page=False, scale="css")
    except Exception as e:
        events["screenshot_error"] = repr(e)
    frames = []
    for f in page.frames:
        try:
            text = await f.locator("body").inner_text(timeout=1500)
        except Exception:
            text = ""
        try:
            html = await f.content()
        except Exception:
            html = ""
        state = None
        try:
            state = await f.evaluate("""async () => ({
                url: location.href,
                title: document.title,
                readyState: document.readyState,
                ua: navigator.userAgent,
                webdriver: navigator.webdriver,
                platform: navigator.platform,
                language: navigator.language,
                languages: navigator.languages,
                maxTouchPoints: navigator.maxTouchPoints,
                inner: { width: innerWidth, height: innerHeight, dpr: devicePixelRatio },
                screen: { width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight, colorDepth: screen.colorDepth },
                hasTouch: 'ontouchstart' in window,
                orientation: window.orientation,
                connection: navigator.connection ? { type: navigator.connection.type, effectiveType: navigator.connection.effectiveType, downlink: navigator.connection.downlink, rtt: navigator.connection.rtt, saveData: navigator.connection.saveData } : null,
                hasBattery: typeof navigator.getBattery,
                hasVibrate: typeof navigator.vibrate,
                hasShare: typeof navigator.share,
                hidden: document.hidden,
                visibilityState: document.visibilityState,
                hasFocus: document.hasFocus(),
                probeLogs: window.__probeLogs || [],
                vueData: (() => { try { const app=document.querySelector('#app'); const vm=app && app.__vue__; return vm ? JSON.parse(JSON.stringify({isMobile: vm.isMobile, checkPass: vm.checkPass, showVerify: vm.showVerify, verifyType: vm.verifyType, shortCode: vm.shortCode, token: vm.token, errorMsg: vm.errorMsg, baseUrl: vm.baseUrl, wsBaseUrl: vm.wsBaseUrl})) : null; } catch(e) { return {error:String(e)}; } })()
            })""")
            if state and state.get("probeLogs"):
                for log in state["probeLogs"]:
                    if isinstance(log.get("data"), dict) and "url" in log["data"]:
                        log["data"]["url"] = re.sub(
                            r"token=[^&]+|t=[^&]+",
                            "token=[REDACTED]",
                            log["data"]["url"],
                        )
        except Exception as e:
            state = {"error": repr(e)}
        frames.append(
            {
                "url": f.url,
                "text_prefix": text[:2000],
                "html_prefix": html[:2000],
                "state": state,
            }
        )
    result = {
        "name": name,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "target_url": url,
        "final_url": page.url,
        "title": await page.title(),
        "screenshot": str(screenshot),
        "events": events,
        "frames": frames,
    }
    (OUT / f"probe_{name}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    await ctx.close()
    await browser.close()
    return result


async def main():
    parsed = urlparse(TARGET_URL)
    d = parse_qs(parsed.query).get("d", [""])[0]
    decoded = decode_d(d)
    parts = decoded.split("/")
    decode_info = {
        "d": d,
        "decoded_shift7": decoded,
        "iframe_url": f"https://{parts[0]}/1/{parts[1]}/1" if len(parts) == 2 else None,
    }
    (OUT / "decode_info.json").write_text(
        json.dumps(decode_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    async with async_playwright() as pw:
        results = []
        cases = [
            ("desktop_plain", TARGET_URL, DESKTOP_UA, False),
            ("android_plain", TARGET_URL, ANDROID_CHROME_UA, False),
            ("android_injected", TARGET_URL, ANDROID_CHROME_UA, True),
            (
                "iframe_android_plain",
                decode_info["iframe_url"],
                ANDROID_CHROME_UA,
                False,
            ),
            (
                "iframe_android_injected",
                decode_info["iframe_url"],
                ANDROID_CHROME_UA,
                True,
            ),
        ]
        for name, url, ua, inject in cases:
            print("running", name, url)
            results.append(await collect_case(pw, name, url, ua, inject))
        (OUT / "probe_summary.json").write_text(
            json.dumps(
                {"decode": decode_info, "cases": results}, ensure_ascii=False, indent=2
            ),
            encoding="utf-8",
        )
        print(
            json.dumps(
                {
                    "decode": decode_info,
                    "case_summaries": [
                        {
                            "name": r["name"],
                            "final_url": r["final_url"],
                            "title": r["title"],
                            "frames": [
                                (
                                    f["url"],
                                    f["text_prefix"][:80],
                                    f["state"].get("vueData")
                                    if isinstance(f.get("state"), dict)
                                    else None,
                                )
                                for f in r["frames"]
                            ],
                            "screenshot": r["screenshot"],
                        }
                        for r in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
