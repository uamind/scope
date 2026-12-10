"""Probe URL4 and also do protocol-level bypass test for kkdd.nhwkj.com."""
import asyncio
import json
import base64
import time
from pathlib import Path
import httpx
from playwright.async_api import async_playwright

REPORT_DIR = Path("/Users/crymang/Works/KunKun/reports/captcha_probe")
WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Redmi Note 11 Pro Build/TP1A.220624.014; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.43.2560(0x28002B37) NetType/WIFI Language/zh_CN ABI/arm64"
)
URL4 = "https://jproqxl.cn/?d=2pzp0_mtqwor3_ju/7zcGYPae9"

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
def decode_d(d):
    r = ""
    for ch in d:
        idx = ALPHABET.find(ch)
        if idx == -1: r += ch; continue
        r += ALPHABET[(idx - 7) % 62]
    return r.replace("_", ".")

async def probe_url4():
    import subprocess
    res = subprocess.run(["find","/Users/crymang/Library/Caches/ms-playwright","-name","firefox","-type","f"],capture_output=True,text=True)
    ff = [l for l in res.stdout.strip().splitlines() if not l.endswith(".py")]
    ff = ff[0] if ff else None

    net = []
    frames_data = []

    async with async_playwright() as pw:
        browser = await (pw.firefox.launch(headless=True, executable_path=ff) if ff else pw.firefox.launch(headless=True))
        ctx = await browser.new_context(user_agent=WECHAT_UA, viewport={"width":390,"height":844}, has_touch=True, locale="zh-CN")

        async def on_resp(r):
            ct = r.headers.get("content-type","")
            e = {"url": r.url, "status": r.status, "ct": ct}
            if r.status == 200 and any(x in ct for x in ("json","html","javascript")):
                try:
                    body = await r.body()
                    e["body"] = body.decode("utf-8", errors="replace")
                except: pass
            net.append(e)

        page = await ctx.new_page()
        page.on("response", on_resp)
        await page.goto(URL4, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_load_state("load", timeout=15000)
        await asyncio.sleep(4)
        try:
            await page.wait_for_selector("#pf, #chatFrame, #frm iframe, iframe", timeout=8000)
            await asyncio.sleep(3)
        except: pass

        for i, frame in enumerate(page.frames):
            try:
                html = await frame.content()
                frames_data.append({"i": i, "url": frame.url, "html_len": len(html), "html": html[:3000]})
            except Exception as e:
                frames_data.append({"i": i, "url": getattr(frame,"url","?"), "err": str(e)})

        await ctx.close()
        await browser.close()

    result = {"url": URL4, "d_decode": None, "net": net, "frames": frames_data}
    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(URL4)
    qs = parse_qs(parsed.query)
    if "d" in qs:
        d_val = qs["d"][0]
        decoded = decode_d(d_val)
        parts = decoded.split("/", 1)
        result["d_decode"] = {"raw": d_val, "decoded": decoded,
                              "domain": parts[0] if len(parts)==2 else decoded,
                              "short_code": parts[1] if len(parts)==2 else "",
                              "iframe_url": f"https://{parts[0]}/1/{parts[1]}/1" if len(parts)==2 else ""}
    (REPORT_DIR / "url4_probe.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def protocol_bypass_kkdd(d_code="G7a37CF0", e_val="1"):
    """Protocol-level bypass: checkCode → getCaptcha → (manual OCR) → verifyCaptcha"""
    base = "https://kkdd.nhwkj.com"
    headers = {"User-Agent": WECHAT_UA, "Referer": f"https://kkdd.nhwkj.com/d-{d_code}.html?embed=1"}

    with httpx.Client(headers=headers, follow_redirects=True, timeout=15, trust_env=False) as c:
        # Step1: checkCode
        f_param = base64.b64encode(f"{int(time.time()*1000)}|0|0".encode()).decode()
        r1 = c.get(f"{base}/checkCode", params={"d": d_code, "e": e_val, "f": f_param})
        data1 = r1.json()
        print(f"[checkCode] {data1}")

        if not data1.get("need_verify"):
            print("  → need_verify=false, no captcha needed!")
            return data1

        key = data1["key"]
        verify_type = data1.get("verify_type", 0)

        # Step2: getCaptcha
        captcha_params = {"type": "letter", "r": str(time.time())} if verify_type == 1 else {}
        r2 = c.get(f"{base}/getCaptcha", params=captcha_params if captcha_params else str(time.time()))
        if not captcha_params:
            r2 = c.get(f"{base}/getCaptcha?{time.time()}")
        data2 = r2.json()
        captcha_id = data2["id"]
        captcha_len = data2["len"]
        b64s = data2["b64s"]
        print(f"[getCaptcha] id={captcha_id} len={captcha_len} image_size={len(b64s)}")

        # Save image
        img_bytes = base64.b64decode(b64s.split(",",1)[1])
        img_path = REPORT_DIR / f"kkdd_captcha_proto_{captcha_id[:8]}.png"
        img_path.write_bytes(img_bytes)
        print(f"  → image saved: {img_path}")

        return {
            "key": key, "captcha_id": captcha_id, "captcha_len": captcha_len,
            "verify_endpoint": f"{base}/verifyCaptcha?id={captcha_id}&code=XXXX&key={key}",
            "img_path": str(img_path),
        }


async def probe_visit_url4_captcha(domain, short_code):
    """Check /api/visitor/captcha for url4's visit domain."""
    url = f"https://{domain}/api/visitor/captcha/{short_code}"
    async with httpx.AsyncClient(headers={"User-Agent": WECHAT_UA}, timeout=15, trust_env=False) as c:
        r = await c.get(url)
        print(f"[visit captcha] {url}")
        print(f"  status={r.status_code} body={r.text[:500]}")
        return r.json() if r.status_code == 200 else {}


async def main():
    print("=== Probing URL4 ===")
    r4 = await probe_url4()
    print(f"d_decode: {r4['d_decode']}")
    print(f"frames: {[(f['i'], f['url'][:80], f.get('html_len',0)) for f in r4['frames']]}")
    for n in r4["net"]:
        if any(x in n["url"] for x in ["captcha","verify","code","api","check"]):
            print(f"  [{n['status']}] {n['url']}")
            if n.get("body"): print(f"    {n['body'][:300]}")

    if r4["d_decode"] and r4["d_decode"].get("domain"):
        dd = r4["d_decode"]
        print(f"\n=== Visit captcha check for url4: {dd['domain']} / {dd['short_code']} ===")
        await probe_visit_url4_captcha(dd["domain"], dd["short_code"])

    print("\n=== Protocol bypass test: kkdd.nhwkj.com ===")
    protocol_bypass_kkdd("G7a37CF0", "1")

asyncio.run(main())
