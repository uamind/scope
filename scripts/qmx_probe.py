from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright  # noqa: E402

from libs import Ruln, browser_paths  # noqa: E402

OUT = ROOT / "exports" / "target_qmxsportseducation"
URL = "https://cdn.qmxsportseducation.com/K2CTY8/VRalDM/938K1qzFi?token=aHZwdnswIyF9YG1vNmp-M1NWCkVHRwNDXl1GBlJbE3EnDR0QLSAWfH9jY2FgY21sWVZXVlhSQgYEHxhJFhUIF2JmOGpxZ2k"
UA = (
    "Mozilla/5.0 (Linux; Android 16; SM-S908U1 Build/BP2A.250605.031.A3; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/147.0.7727.55 "
    "Mobile Safari/537.36 V1_AND_SQ_9.2.85_13860_YYB_D QQ/9.2.85.35550 "
    "NetType/WIFI WebP/0.4.1 AppId/537351309 Pixel/1440 StatusBarHeight/100 "
    "SimpleUISwitch/1 QQTheme/2920 QQExt/1 StudyMode/1 CurrentMode/1 CurrentFontScale/1.0 "
    "GlobalDensityScale/0.96 AllowLandscape/false InMagicWin/0"
)
DEVICE = {
    "userAgent": UA,
    "platform": "Linux aarch64",
    "width": 390,
    "height": 844,
    "pixelRatio": 3,
    "vendor": "Qualcomm",
    "renderer": "Adreno (TM) 740",
}

INIT_MONITOR = r"""
(() => {
  const safe = (name, fn) => { try { fn(); } catch (e) {} };
  const logs = [];
  const push = (type, detail) => { try { logs.push({t: Date.now(), type, detail: String(detail).slice(0, 500)}); } catch(e){} };
  Object.defineProperty(window, '__kun_probe_logs__', {value: logs, configurable: true});
  safe('document.open', () => {
    const rawOpen = Document.prototype.open;
    const rawWrite = Document.prototype.write;
    const rawClose = Document.prototype.close;
    Document.prototype.open = function(...args){ push('document.open', JSON.stringify(args)); return rawOpen.apply(this, args); };
    Document.prototype.write = function(...args){ push('document.write', args.join('\n')); return rawWrite.apply(this, args); };
    Document.prototype.close = function(...args){ push('document.close', ''); return rawClose.apply(this, args); };
  });
  safe('anchor.click', () => {
    const rawClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function(...args){ push('anchor.click', this.href || this.getAttribute('href')); return rawClick.apply(this, args); };
  });
  safe('fetch', () => {
    const rawFetch = window.fetch;
    if (rawFetch) window.fetch = function(...args){ push('fetch', args[0]); return rawFetch.apply(this, args); };
  });
  safe('xhr', () => {
    const rawOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(method, url, ...rest){ this.__kun_url = url; push('xhr.open', method + ' ' + url); return rawOpen.call(this, method, url, ...rest); };
  });
})();
"""


async def collect_page_fingerprint(page):
    return await page.evaluate(
        """
(() => {
 const glCanvas = document.createElement('canvas');
 const gl = glCanvas.getContext('webgl') || glCanvas.getContext('experimental-webgl');
 let webgl = null;
 if (gl) {
   const dbg = gl.getExtension('WEBGL_debug_renderer_info');
   webgl = {
     vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
     renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
     version: gl.getParameter(gl.VERSION),
     shading: gl.getParameter(gl.SHADING_LANGUAGE_VERSION),
     extensions: gl.getSupportedExtensions(),
     attrs: gl.getContextAttributes(),
   };
 }
 return {
   url: location.href,
   title: document.title,
   hidden: document.hidden,
   htmlHidden: document.documentElement.hidden,
   bodyText: document.body ? document.body.innerText.slice(0, 1000) : '',
   readyState: document.readyState,
   navigator: {
     userAgent: navigator.userAgent,
     webdriver: navigator.webdriver,
     platform: navigator.platform,
     languages: navigator.languages,
     maxTouchPoints: navigator.maxTouchPoints,
     deviceMemory: navigator.deviceMemory,
     hardwareConcurrency: navigator.hardwareConcurrency,
     vendor: navigator.vendor,
     appVersion: navigator.appVersion,
     hasUserAgentData: 'userAgentData' in navigator,
     userAgentData: navigator.userAgentData ? {brands: navigator.userAgentData.brands, mobile: navigator.userAgentData.mobile, platform: navigator.userAgentData.platform} : null,
     hasMozGetUserMedia: 'mozGetUserMedia' in navigator,
     hasMozConnection: 'mozConnection' in navigator,
   },
   screen: {width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight, colorDepth: screen.colorDepth, pixelDepth: screen.pixelDepth},
   window: {innerWidth, innerHeight, outerWidth, outerHeight, devicePixelRatio},
   chrome: typeof chrome === 'undefined' ? null : Object.keys(chrome),
   bridges: {mqq: typeof mqq, QQJSBridge: typeof QQJSBridge, qbrowser: typeof qbrowser, WeixinJSBridge: typeof WeixinJSBridge, wx: typeof wx},
   webgl,
   probeLogs: window.__kun_probe_logs__ || [],
   scripts: Array.from(document.scripts).map(s => s.src || s.textContent.slice(0,120)),
   iframes: Array.from(document.querySelectorAll('iframe')).map(f => f.src),
   anchors: Array.from(document.querySelectorAll('a')).map(a => a.href),
 };
})()
"""
    )


async def run(label: str, engine: str, headless: bool, inject: bool):
    OUT.mkdir(parents=True, exist_ok=True)
    requests = []
    responses = []
    console = []
    errors = []
    async with async_playwright() as p:
        if engine == "chromium":
            browser = await p.chromium.launch(
                **browser_paths.launch_kwargs(
                    browser_paths.resolve_chrome_path(),
                    headless=headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                    ],
                )
            )
        else:
            profile = Ruln.build_fingerprint_profile(DEVICE, label)
            browser = await p.firefox.launch(
                **browser_paths.launch_kwargs(
                    browser_paths.resolve_firefox_path(str(ROOT)),
                    headless=headless,
                    args=["--disable-gpu", "--disable-software-rasterizer"],
                    firefox_user_prefs={
                        "general.platform.override": DEVICE["platform"],
                        "general.webdriver.override": False,
                        "general.deviceMemory.override": profile["deviceMemory"],
                        "general.maxTouchPoints.override": profile["maxTouchPoints"],
                        **Ruln.firefox_webrtc_prefs(),
                    },
                )
            )
        context = await browser.new_context(
            user_agent=UA,
            locale="zh-CN",
            extra_http_headers={
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
            },
            viewport={"width": DEVICE["width"], "height": DEVICE["height"]},
            device_scale_factor=DEVICE["pixelRatio"],
            has_touch=True,
            is_mobile=(engine == "chromium"),
            ignore_https_errors=True,
        )
        await context.add_init_script(INIT_MONITOR)
        if inject:
            await Ruln.wechatRulnAsync(
                context, DEVICE, str(OUT), fingerprint_seed=label
            )
        page = await context.new_page()
        page.on(
            "console", lambda msg: console.append({"type": msg.type, "text": msg.text})
        )
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on(
            "request",
            lambda req: requests.append(
                {
                    "method": req.method,
                    "url": req.url,
                    "resource_type": req.resource_type,
                    "headers": req.headers,
                    "post_data": req.post_data,
                }
            ),
        )

        async def on_response(resp):
            item = {"status": resp.status, "url": resp.url, "headers": resp.headers}
            responses.append(item)
            ctype = resp.headers.get("content-type", "")
            if any(x in ctype for x in ["text/html", "javascript", "application/json"]):
                try:
                    text = await resp.text()
                    safe_name = "".join(c if c.isalnum() else "_" for c in resp.url)[
                        :180
                    ]
                    (OUT / f"{label}__{safe_name}.txt").write_text(
                        text, encoding="utf-8"
                    )
                    item["saved"] = f"{label}__{safe_name}.txt"
                    item["body_preview"] = text[:300]
                except Exception as exc:
                    item["body_error"] = repr(exc)

        page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
        nav_error = None
        try:
            await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(10000)
        except Exception as exc:
            nav_error = repr(exc)
        fingerprint = {}
        try:
            fingerprint = await collect_page_fingerprint(page)
        except Exception as exc:
            fingerprint = {"collect_error": repr(exc), "url": page.url}
        try:
            await page.screenshot(path=str(OUT / f"{label}.png"), full_page=True)
        except Exception as exc:
            errors.append(f"screenshot: {exc!r}")
        await browser.close()
    result = {
        "label": label,
        "engine": engine,
        "headless": headless,
        "inject": inject,
        "nav_error": nav_error,
        "requests": requests,
        "responses": responses,
        "console": console,
        "errors": errors,
        "fingerprint": fingerprint,
    }
    (OUT / f"{label}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "label": label,
                "nav_error": nav_error,
                "url": fingerprint.get("url"),
                "title": fingerprint.get("title"),
                "body": fingerprint.get("bodyText", "")[:120],
                "req": len(requests),
                "resp": len(responses),
                "errors": errors[:3],
            },
            ensure_ascii=False,
        )
    )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    cases = [
        ("chromium_headless_raw", "chromium", True, False),
        ("chromium_headless_kunkun", "chromium", True, True),
        ("firefox_headless_kunkun", "firefox", True, True),
    ]
    if args.headed:
        cases.append(("chromium_headed_kunkun", "chromium", False, True))
    for case in cases:
        start = time.time()
        try:
            await run(*case)
        except Exception as exc:
            print(
                json.dumps({"label": case[0], "fatal": repr(exc)}, ensure_ascii=False)
            )
        print(f"{case[0]} done in {time.time() - start:.1f}s")


if __name__ == "__main__":
    asyncio.run(main())
