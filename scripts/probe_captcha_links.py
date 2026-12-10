"""
Probe script: reverse-engineer captcha/landing-page gates for 3 target URLs.
Captures: page HTML, iframe chain, network requests, JS bundles, console errors, screenshots.
"""
import asyncio
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from playwright.async_api import async_playwright, Page, Response

REPORT_DIR = Path(__file__).parent.parent / "reports" / "captcha_probe"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

URLS = [
    "https://uhzbrmb.cn/?d=2pzp0_mtqwor3_ju/08f0JuVKm",
    "https://a78mq.egcfau.cn/d-G7a37CF0.html?e=1&s3n8J6w9=K0bPC9i5&ts=1780806489579",
    "https://screenmangoitrogen.garden/?d=2pzp0_swik1h_ju/TywRXeVDK",
]

# Known WeChat UA (matches KunKun device configs)
WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Redmi Note 11 Pro Build/TP1A.220624.014; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.43.2560(0x28002B37) NetType/WIFI Language/zh_CN ABI/arm64"
)

# d-param decode algorithm (shift -7, replace _ with .)
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

def decode_d_param(d: str) -> str:
    result = ""
    for ch in d:
        idx = ALPHABET.find(ch)
        if idx == -1:
            result += ch
            continue
        shifted = (idx - 7) % 62
        result += ALPHABET[shifted]
    return result.replace("_", ".")

def try_decode_d_param(url: str) -> dict | None:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "d" not in qs:
        return None
    d_val = qs["d"][0]
    decoded = decode_d_param(d_val)
    parts = decoded.split("/", 1)
    if len(parts) == 2:
        domain, short_code = parts
        return {"d_raw": d_val, "decoded": decoded, "domain": domain, "short_code": short_code,
                "iframe_url": f"https://{domain}/1/{short_code}/1"}
    return {"d_raw": d_val, "decoded": decoded}


async def capture_frames(page: Page) -> list[dict]:
    frames = []
    for i, frame in enumerate(page.frames):
        try:
            url = frame.url
            html = await frame.content()
            title = await frame.title() if i == 0 else ""
            scripts = await frame.evaluate(
                "() => [...document.scripts].map(s => s.src || '[inline]').filter(s => s !== '[inline]')"
            )
            iframes = await frame.evaluate(
                "() => [...document.querySelectorAll('iframe')].map(f => ({id: f.id, src: f.src, name: f.name}))"
            )
            # Vue state if present
            vue_state = None
            try:
                vue_state = await frame.evaluate("""() => {
                    const app = document.querySelector('#app')?.__vue__ || document.querySelector('[data-v-app]')?._vei;
                    if (!app) return null;
                    const vm = app.$root || app;
                    const keys = ['isMobile','checkPass','verifyType','shortCode','showVerify','token','errorMsg','step'];
                    const out = {};
                    keys.forEach(k => { if (k in vm.$data) out[k] = vm.$data[k]; });
                    return Object.keys(out).length ? out : null;
                }""")
            except Exception:
                pass
            frames.append({
                "index": i,
                "url": url,
                "title": title,
                "html_len": len(html),
                "html_preview": html[:2000],
                "scripts": scripts[:10],
                "iframes": iframes,
                "vue_state": vue_state,
            })
        except Exception as e:
            frames.append({"index": i, "url": getattr(frame, "url", "?"), "error": str(e)})
    return frames


async def probe_url(browser, url: str, label: str) -> dict:
    print(f"\n{'='*60}\nProbing: {url}\n{'='*60}")
    result = {"url": url, "label": label, "d_decode": try_decode_d_param(url)}
    network_log: list[dict] = []

    context = await browser.new_context(
        user_agent=WECHAT_UA,
        viewport={"width": 390, "height": 844},
        has_touch=True,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
    )

    # Intercept network
    async def on_response(resp: Response):
        try:
            ct = resp.headers.get("content-type", "")
            entry = {"url": resp.url, "status": resp.status, "ct": ct}
            if any(x in ct for x in ("json", "javascript", "text/html")) and resp.status == 200:
                try:
                    body = await resp.body()
                    entry["body_preview"] = body[:3000].decode("utf-8", errors="replace")
                except Exception:
                    pass
            network_log.append(entry)
        except Exception:
            pass

    page = await context.new_page()
    page.on("response", on_response)

    console_msgs = []
    page.on("console", lambda m: console_msgs.append({"type": m.type, "text": m.text}))

    js_errors = []
    page.on("pageerror", lambda e: js_errors.append(str(e)))

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_load_state("load", timeout=15000)
        await asyncio.sleep(3)  # let JS init

        frames_t0 = await capture_frames(page)

        # Wait for iframe wrapper pattern
        try:
            await page.wait_for_selector("#pf, #chatFrame, #frm iframe", timeout=8000)
            await asyncio.sleep(3)
        except Exception:
            pass

        frames_t1 = await capture_frames(page)

        # Screenshot
        ss_path = REPORT_DIR / f"{label}_screenshot.png"
        await page.screenshot(path=str(ss_path), full_page=False, type="png")

        result.update({
            "frames_t0": frames_t0,
            "frames_t1": frames_t1,
            "network_log": network_log,
            "console": console_msgs[-30:],
            "js_errors": js_errors,
            "screenshot": str(ss_path),
        })

    except Exception as e:
        result["error"] = str(e)
        result["network_log"] = network_log
        result["frames_t0"] = []
        result["frames_t1"] = []

    await context.close()
    return result


async def main():
    async with async_playwright() as pw:
        # Use Firefox (matches KunKun browser mode)
        browser_exec = None
        # Try to find Firefox
        import subprocess
        res = subprocess.run(["find", "/Users/crymang/Library/Caches/ms-playwright", "-name", "firefox", "-type", "f"], capture_output=True, text=True)
        candidates = [l for l in res.stdout.strip().splitlines() if "firefox" in l.lower() and not l.endswith(".py")]
        if candidates:
            browser_exec = candidates[0]
            print(f"Using Firefox: {browser_exec}")

        if browser_exec:
            browser = await pw.firefox.launch(headless=True, executable_path=browser_exec)
        else:
            browser = await pw.firefox.launch(headless=True)

        results = []
        for i, url in enumerate(URLS):
            label = f"url{i+1}"
            r = await probe_url(browser, url, label)
            results.append(r)

            # Save per-URL JSON
            out_path = REPORT_DIR / f"{label}_probe.json"
            out_path.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Saved: {out_path}")

        await browser.close()

    # Print summary
    print("\n\n" + "="*60)
    print("PROBE SUMMARY")
    print("="*60)
    for r in results:
        print(f"\n[{r['label']}] {r['url']}")
        if r.get("d_decode"):
            print(f"  d-param decode: {r['d_decode']}")
        if r.get("error"):
            print(f"  ERROR: {r['error']}")
        frames = r.get("frames_t1") or r.get("frames_t0", [])
        for f in frames:
            print(f"  Frame[{f.get('index')}] url={f.get('url','?')[:80]} html={f.get('html_len',0)}")
            if f.get("vue_state"):
                print(f"    Vue: {f['vue_state']}")
            if f.get("iframes"):
                print(f"    iframes: {f['iframes']}")
        net = r.get("network_log", [])
        interesting = [n for n in net if any(x in n.get("url","") for x in ["captcha","verify","code","api","check"])]
        if interesting:
            print(f"  Interesting network ({len(interesting)}):")
            for n in interesting[:5]:
                print(f"    [{n['status']}] {n['url'][:80]}")
                if n.get("body_preview"):
                    print(f"       body: {n['body_preview'][:200]}")


if __name__ == "__main__":
    asyncio.run(main())
