"""Run multiple eozixterzt visitor variants and compare 今日新增 count."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import Browser, Response, async_playwright  # noqa: E402

from libs import Ruln, browser_paths  # noqa: E402

CARD_SECRET = "BYH-M18A5RnL2f1pDSnJkVI"
ADMIN_URL = "https://fans.tianshengkf.com/"
TARGET_URL = "https://chat.eozixterzt.living/?t=MZ-M18C4440TdF27TkUDDur0RUjgcUk9w82Qb7JGQ0z9B44J9QVjEIA65Gd3RwZF"
WECHAT_UA = "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.177 Mobile Safari/537.36 XWEB/1460075 MMWEBSDK/20260202 MMWEBID/650 REV/de1cccd0f4c5508db482ba76afa31a78c3186e17 MicroMessenger/8.0.71.3080(0x2800473E) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
CHROME_UA = "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.7680.177 Mobile Safari/537.36"
REPORT_DIR = Path("reports/eozixterzt_counter_probe")

CAPTURE = """
(() => {
  window.__probe__ = {logs: []};
  const log = (type, data) => { try { window.__probe__.logs.push({type, data, ts: Date.now()}); } catch(e) {} };
  const RawWebSocket = window.WebSocket;
  if (RawWebSocket) {
    window.WebSocket = new Proxy(RawWebSocket, { construct(target, args) {
      log('ws-new', {url: String(args[0])});
      const ws = new target(...args);
      const send = ws.send;
      ws.send = function(data) { log('ws-send', {data: String(data)}); return send.apply(this, arguments); };
      ws.addEventListener('message', e => log('ws-message', {data: String(e.data).slice(0, 3000)}));
      ws.addEventListener('open', () => log('ws-open', {}));
      ws.addEventListener('close', e => log('ws-close', {code:e.code, reason:e.reason}));
      ws.addEventListener('error', () => log('ws-error', {}));
      return ws;
    }});
  }
})();
"""


def count_from_text(text: str) -> int | None:
    m = re.search(r"今日新增:\s*\n?\s*(\d+)", text)
    return int(m.group(1)) if m else None


async def query_count(browser: Browser) -> tuple[int | None, str]:
    context = await browser.new_context(ignore_https_errors=True)
    page = await context.new_page()
    api_bodies: list[str] = []

    async def on_response(resp: Response) -> None:
        if "API.php" in resp.url:
            try:
                api_bodies.append((await resp.text())[:8000])
            except Exception:
                pass

    page.on("response", lambda r: asyncio.create_task(on_response(r)))
    await page.goto(ADMIN_URL, wait_until="domcontentloaded", timeout=45000)
    await page.fill('input[placeholder="请输入查询卡密后查询"]', CARD_SECRET)
    await page.click('button:has-text("查询")')
    await page.wait_for_timeout(1800)
    text = await page.locator("body").inner_text()
    await context.close()
    return count_from_text(text), "\n---API---\n".join(api_bodies)


async def visit_variant(browser: Browser, name: str, ua: str, use_ruln: bool, click_link: bool = False, send_msg: bool = False) -> dict:
    logs: list[dict] = []
    context = await browser.new_context(
        user_agent=ua,
        viewport={"width": 390, "height": 844},
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        ignore_https_errors=True,
        extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9"},
    )
    await context.add_init_script(CAPTURE)
    if use_ruln:
        device = {"userAgent": ua, "width": 390, "height": 844, "pixelRatio": 3, "platform": "Linux armv8l", "renderer": "Adreno (TM) 650", "vendor": "Qualcomm"}
        await Ruln.wechatRulnAsync(context, device, str(REPORT_DIR), fingerprint_seed=f"{ua}|{name}|{datetime.now().timestamp()}")
    page = await context.new_page()
    responses: list[dict] = []
    requests: list[dict] = []
    page.on("request", lambda req: requests.append({"url": req.url, "method": req.method, "post_data": req.post_data}))

    async def on_response(resp: Response) -> None:
        item: dict = {"url": resp.url, "status": resp.status}
        if "API.php" in resp.url:
            try:
                item["body"] = (await resp.text())[:12000]
            except Exception as exc:
                item["body_error"] = str(exc)
        responses.append(item)

    page.on("response", lambda r: asyncio.create_task(on_response(r)))
    try:
        await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=45000)
    except Exception as exc:
        logs.append({"goto_error": str(exc)})
    await page.wait_for_timeout(6000)
    if click_link:
        try:
            await page.locator("text=复制").first.click(timeout=5000)
            await page.wait_for_timeout(1000)
        except Exception as exc:
            logs.append({"click_error": str(exc)})
    if send_msg:
        try:
            await page.fill("#MZ_messageInput", "1", timeout=3000)
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(1500)
        except Exception as exc:
            logs.append({"send_error": str(exc)})
    env = await page.evaluate(
        """() => ({
          title: document.title,
          text: document.body.innerText.slice(0, 1200),
          usermsg: typeof User !== 'undefined' ? User.GetUserMsg() : null,
          clients: typeof User !== 'undefined' ? User.Clients : null,
          probe: window.__probe__,
          webdriver: navigator.webdriver,
          platform: navigator.platform,
          plugins: Array.from(navigator.plugins || []).map(p=>p.name),
          webgl: (() => { try { const c=document.createElement('canvas'); const gl=c.getContext('webgl'); const e=gl && gl.getExtension('WEBGL_debug_renderer_info'); return e ? gl.getParameter(e.UNMASKED_RENDERER_WEBGL) : null; } catch(e) { return String(e); } })(),
          rtc: !!(window.RTCPeerConnection || window.webkitRTCPeerConnection)
        })"""
    )
    shot = REPORT_DIR / f"variant_{name}.png"
    await page.screenshot(path=str(shot), full_page=True)
    await context.close()
    return {"name": name, "responses": responses, "requests": requests, "env": env, "logs": logs, "screenshot": str(shot)}


async def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            **browser_paths.launch_kwargs(
                browser_paths.resolve_chrome_path(),
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-quic",
                    "--origin-to-force-quic-on=",
                    "--disable-features=UseDnsHttpsSvcb,UseDnsHttpsSvcbAlpn",
                ],
            )
        )
        before, admin_api_before = await query_count(browser)
        variants = []
        for name, ua, use_ruln, click_link, send_msg in [
            ("wechat_ruln_view", WECHAT_UA, True, False, False),
            ("wechat_plain_view", WECHAT_UA, False, False, False),
            ("wechat_ruln_click", WECHAT_UA, True, True, False),
            ("wechat_ruln_send", WECHAT_UA, True, False, True),
            ("chrome_plain_view", CHROME_UA, False, False, False),
        ]:
            variants.append(await visit_variant(browser, name, ua, use_ruln, click_link, send_msg))
            await asyncio.sleep(2)
        await asyncio.sleep(5)
        after, admin_api_after = await query_count(browser)
        await browser.close()
    out = {"timestamp": datetime.now().isoformat(timespec="seconds"), "before": before, "after": after, "delta": None if before is None or after is None else after - before, "admin_api_before": admin_api_before[:8000], "admin_api_after": admin_api_after[:8000], "variants": variants}
    path = REPORT_DIR / "variants.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"before": before, "after": after, "delta": out["delta"], "path": str(path)}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
