"""
Step 2: Fetch full entryVerify HTML and getCaptcha response for deep analysis.
"""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright

REPORT_DIR = Path("/Users/crymang/Works/KunKun/reports/captcha_probe")

WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Redmi Note 11 Pro Build/TP1A.220624.014; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.43.2560(0x28002B37) NetType/WIFI Language/zh_CN ABI/arm64"
)

async def main():
    import subprocess
    res = subprocess.run(
        ["find", "/Users/crymang/Library/Caches/ms-playwright", "-name", "firefox", "-type", "f"],
        capture_output=True, text=True,
    )
    candidates = [l for l in res.stdout.strip().splitlines() if not l.endswith(".py")]
    firefox_exec = candidates[0] if candidates else None

    async with async_playwright() as pw:
        browser = await pw.firefox.launch(headless=True, executable_path=firefox_exec) if firefox_exec \
            else await pw.firefox.launch(headless=True)

        full_responses: dict[str, str] = {}

        ctx = await browser.new_context(
            user_agent=WECHAT_UA,
            viewport={"width": 390, "height": 844},
            has_touch=True,
            locale="zh-CN",
        )

        async def on_resp(resp):
            ct = resp.headers.get("content-type", "")
            if resp.status == 200 and any(x in ct for x in ("html", "javascript", "json")):
                try:
                    body = await resp.body()
                    full_responses[resp.url] = body.decode("utf-8", errors="replace")
                except Exception:
                    pass

        page = await ctx.new_page()
        page.on("response", on_resp)

        # Navigate to url2
        url2 = "https://a78mq.egcfau.cn/d-G7a37CF0.html?e=1&s3n8J6w9=K0bPC9i5&ts=1780806489579"
        await page.goto(url2, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_load_state("load", timeout=15000)
        await asyncio.sleep(4)

        # Wait for entryVerify iframe
        try:
            await page.wait_for_selector("iframe", timeout=8000)
            await asyncio.sleep(3)
        except Exception:
            pass

        # Get full HTML of all frames
        for i, frame in enumerate(page.frames):
            try:
                html = await frame.content()
                full_responses[f"__frame_{i}_{frame.url}"] = html
            except Exception as e:
                full_responses[f"__frame_{i}_error"] = str(e)

        await ctx.close()
        await browser.close()

    # Save
    out = REPORT_DIR / "url2_deep.json"
    out.write_text(json.dumps(full_responses, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(full_responses)} entries to {out}")

    # Print key items
    for k, v in full_responses.items():
        if any(x in k for x in ["entryVerify", "getCaptcha", "checkCode", "p8k", "__frame_2"]):
            print(f"\n--- {k[:80]} ---")
            print(v[:3000])

asyncio.run(main())
