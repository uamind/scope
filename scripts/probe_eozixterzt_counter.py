"""Probe fans.tianshengkf.com counter and chat.eozixterzt.living visitor init.

Investigation artifact: logs redacted admin query, target chat API/WebSocket,
runtime environment, and before/after 今日新增 count.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import Request, Response, async_playwright  # noqa: E402

from libs import Ruln, browser_paths  # noqa: E402

CARD_SECRET = "BYH-M18A5RnL2f1pDSnJkVI"
CARD_REDACTED = "BYH-***REDACTED***"
ADMIN_URL = "https://fans.tianshengkf.com/"
TARGET_URL = "https://chat.eozixterzt.living/?t=MZ-M18C4440TdF27TkUDDur0RUjgcUk9w82Qb7JGQ0z9B44J9QVjEIA65Gd3RwZF"
UA = "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.177 Mobile Safari/537.36 XWEB/1460075 MMWEBSDK/20260202 MMWEBID/650 REV/de1cccd0f4c5508db482ba76afa31a78c3186e17 MicroMessenger/8.0.71.3080(0x2800473E) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
REPORT_DIR = Path("reports/eozixterzt_counter_probe")

INIT_PROBE = r"""
(() => {
  window.__probe__ = {logs: [], ua: navigator.userAgent};
  const log = (type, data) => { try { window.__probe__.logs.push({type, data, ts: Date.now()}); } catch (e) {} };
  const XHR = window.XMLHttpRequest;
  if (XHR) {
    const rawOpen = XHR.prototype.open;
    const rawSend = XHR.prototype.send;
    XHR.prototype.open = function(method, url) { this.__probe_url = url; this.__probe_method = method; return rawOpen.apply(this, arguments); };
    XHR.prototype.send = function(body) { log('xhr-send', {url: this.__probe_url, method: this.__probe_method, body: String(body || '').slice(0, 1500)}); return rawSend.apply(this, arguments); };
  }
  const RawWebSocket = window.WebSocket;
  if (RawWebSocket) {
    window.WebSocket = new Proxy(RawWebSocket, {
      construct(target, args) {
        log('websocket-new', {url: String(args && args[0] || '').slice(0, 1500)});
        const ws = new target(...args);
        const rawSend = ws.send;
        ws.send = function(data) { log('websocket-send', {data: String(data).slice(0, 1500)}); return rawSend.apply(this, arguments); };
        ws.addEventListener('message', (event) => log('websocket-message', {data: String(event.data).slice(0, 1500)}));
        ws.addEventListener('open', () => log('websocket-open', {}));
        ws.addEventListener('close', (event) => log('websocket-close', {code: event.code, reason: event.reason}));
        ws.addEventListener('error', () => log('websocket-error', {}));
        return ws;
      }
    });
    try { Object.defineProperty(window.WebSocket, 'toString', {value: () => 'function WebSocket() { [native code] }'}); } catch(e) {}
  }
})();
"""


def redact_text(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.replace(CARD_SECRET, CARD_REDACTED)
    text = re.sub(r"(token%22%3A%22)[^%]+", r"\1[REDACTED]", text)
    text = re.sub(r'("token"\s*:\s*")[^"]+', r'\1[REDACTED]', text)
    text = re.sub(r"([?&]t=)[^&#]+", r"\1[REDACTED]", text)
    return text


def redact_url(url: str) -> str:
    return redact_text(url) or url


async def capture_response_body(resp: Response, limit: int = 3000) -> str | None:
    try:
        text = await resp.text()
    except Exception:
        return None
    return redact_text(text[:limit])


async def query_admin_count(browser) -> dict:
    context = await browser.new_context(ignore_https_errors=True)
    page = await context.new_page()
    api_events: list[dict] = []

    async def on_response(resp: Response) -> None:
        if "API.php" not in resp.url:
            return
        api_events.append(
            {
                "url": redact_url(resp.url),
                "status": resp.status,
                "body": await capture_response_body(resp),
            }
        )

    page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
    await page.goto(ADMIN_URL, wait_until="domcontentloaded", timeout=45000)
    await page.fill('input[placeholder="请输入查询卡密后查询"]', CARD_SECRET)
    await page.click('button:has-text("查询")')
    await page.wait_for_timeout(2500)
    body_text = await page.locator("body").inner_text(timeout=5000)
    count_match = re.search(r"今日新增:\s*\n?\s*(\d+)", body_text)
    link_match = re.search(r"https://chat\.eozixterzt\.living/\?t=\S+", body_text)
    screenshot = REPORT_DIR / f"admin_{datetime.now().strftime('%H%M%S')}.png"
    await page.screenshot(path=str(screenshot), full_page=True)
    await context.close()
    return {
        "body_text": redact_text(body_text),
        "today_count": int(count_match.group(1)) if count_match else None,
        "target_link_found": bool(link_match),
        "api_events": api_events,
        "screenshot": str(screenshot),
    }


async def visit_target(browser, seed_suffix: str) -> dict:
    events: list[dict] = []
    responses: list[dict] = []
    failures: list[dict] = []
    scripts: dict[str, str] = {}
    requests: list[dict] = []
    device = {
        "userAgent": UA,
        "width": 390,
        "height": 844,
        "pixelRatio": 3,
        "platform": "Linux armv8l",
        "renderer": "Adreno (TM) 650",
        "vendor": "Qualcomm",
    }
    context = await browser.new_context(
        user_agent=UA,
        viewport={"width": 390, "height": 844},
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
        locale="zh-CN",
        ignore_https_errors=True,
        extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"},
    )
    await context.add_init_script(INIT_PROBE)
    fingerprint_seed = f"{UA}|390x844|3|Adreno (TM) 650|{seed_suffix}"
    await Ruln.wechatRulnAsync(context, device, str(REPORT_DIR), fingerprint_seed=fingerprint_seed)
    page = await context.new_page()
    page.on("console", lambda msg: events.append({"type": "console", "level": msg.type, "text": msg.text[:500]}))
    page.on("pageerror", lambda exc: events.append({"type": "pageerror", "text": str(exc)[:500]}))
    def on_request(req: Request) -> None:
        redacted_post_data = redact_text(req.post_data or "") if req.post_data else None
        requests.append(
            {
                "url": redact_url(req.url),
                "method": req.method,
                "post_data": redacted_post_data[:1800] if redacted_post_data else None,
            }
        )

    page.on("request", on_request)
    page.on("requestfailed", lambda req: failures.append({"url": redact_url(req.url), "method": req.method, "failure": req.failure}))

    async def on_response(resp: Response) -> None:
        item = {"url": redact_url(resp.url), "status": resp.status, "content_type": resp.headers.get("content-type", "")}
        if "API.php" in resp.url:
            item["body"] = await capture_response_body(resp, 4000)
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
        await page.wait_for_timeout(10000)
    except Exception as exc:
        events.append({"type": "goto-error", "text": str(exc)[:500]})
    screenshot = REPORT_DIR / f"target_{seed_suffix}.png"
    await page.screenshot(path=str(screenshot), full_page=True)
    frames = []
    for frame in page.frames:
        try:
            body_text = await frame.locator("body").inner_text(timeout=1500)
        except Exception:
            body_text = ""
        try:
            state = await frame.evaluate(
                """async () => {
                  const battery = typeof navigator.getBattery === 'function' ? await navigator.getBattery().then(b => ({charging:b.charging, level:b.level})).catch(e => ({error:String(e)})) : null;
                  return {
                    url: location.href,
                    title: document.title,
                    readyState: document.readyState,
                    webdriver: navigator.webdriver,
                    userAgent: navigator.userAgent,
                    platform: navigator.platform,
                    language: navigator.language,
                    languages: navigator.languages,
                    hardwareConcurrency: navigator.hardwareConcurrency,
                    deviceMemory: navigator.deviceMemory,
                    maxTouchPoints: navigator.maxTouchPoints,
                    screen: {width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight, colorDepth: screen.colorDepth, pixelDepth: screen.pixelDepth},
                    inner: {width: innerWidth, height: innerHeight, dpr: devicePixelRatio},
                    connection: navigator.connection ? {type:navigator.connection.type, effectiveType:navigator.connection.effectiveType, downlink:navigator.connection.downlink, rtt:navigator.connection.rtt, saveData:navigator.connection.saveData} : null,
                    hasBattery: typeof navigator.getBattery,
                    battery,
                    hasVibrate: typeof navigator.vibrate,
                    hasShare: typeof navigator.share,
                    hasClipboard: !!navigator.clipboard,
                    hasMediaDevices: !!navigator.mediaDevices,
                    hasDeviceMotion: typeof DeviceMotionEvent,
                    hasDeviceOrientation: typeof DeviceOrientationEvent,
                    hasTouchEvent: typeof TouchEvent,
                    hasWx: typeof window.wx,
                    hasBridge: typeof window.WeixinJSBridge,
                    wxEnv: window.__wxjs_environment,
                    hidden: document.hidden,
                    visibilityState: document.visibilityState,
                    hasFocus: document.hasFocus(),
                    localStorage: Object.fromEntries(Object.entries(localStorage || {}).slice(0, 20)),
                    sessionStorage: Object.fromEntries(Object.entries(sessionStorage || {}).slice(0, 20)),
                    probe: window.__probe__ || null
                  };
                }"""
            )
        except Exception as exc:
            state = {"eval_error": str(exc)}
        frames.append({"url": redact_url(frame.url), "body_text": redact_text(body_text[:2000]), "state": state})
    page_title = await page.title()
    final_url = page.url
    await context.close()
    return {
        "final_url": redact_url(final_url),
        "title": page_title,
        "frames": frames,
        "responses": responses,
        "failures": failures,
        "events": events,
        "requests": [r for r in requests if "API.php" in r["url"] or "socket" in r["url"] or "chat.eozixterzt" in r["url"]][:80],
        "scripts": scripts,
        "screenshot": str(screenshot),
    }


async def run() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            **browser_paths.launch_kwargs(
                browser_paths.resolve_chrome_path(),
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
        )
        before = await query_admin_count(browser)
        target = await visit_target(browser, datetime.now().strftime("%H%M%S"))
        await asyncio.sleep(3)
        after = await query_admin_count(browser)
        await browser.close()
    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "admin_url": ADMIN_URL,
        "target_url": redact_url(TARGET_URL),
        "card": CARD_REDACTED,
        "before": before,
        "target": target,
        "after": after,
        "count_delta": None if before["today_count"] is None or after["today_count"] is None else after["today_count"] - before["today_count"],
    }
    (REPORT_DIR / "probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"before": before["today_count"], "after": after["today_count"], "delta": report["count_delta"], "title": target["title"]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(run())
