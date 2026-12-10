"""Debug: check if the page needs touch events instead of mouse clicks."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.async_api import async_playwright

from libs.browser_paths import resolve_firefox_path


async def main():
    firefox_path = resolve_firefox_path(os.getcwd())

    async with async_playwright() as p:
        browser = await p.firefox.launch(
            headless=True,
            executable_path=firefox_path,
        )
        context = await browser.new_context(
            viewport={"width": 393, "height": 873},
            user_agent=(
                "Mozilla/5.0 (Linux; U; Android 15; zh-cn; V2323A "
                "Build/AP3A.240905.015.A2) AppleWebKit/537.36 (KHTML, like Gecko) "
                "Version/4.0 Chrome/138.0.7204.180 Mobile Safari/537.36 "
                "XiaoMi/MiuiBrowser/20.15.1020403"
            ),
            has_touch=True,
        )
        page = await context.new_page()

        url = (
            "https://live.jgakyyso.living/lzbr/"
            "?t=nXgCW.9Pyj.Gth"
            "&ut=ySloBWBihvoP6mCqfdePf0DbWV0QE9NLUmkMLh1SeT_3BiHBJ1szAaLjhQ"
            "&m=b"
        )
        print("Navigating...")
        await page.goto(url, wait_until="networkidle", timeout=60000)
        print(f"Page loaded: {page.url}")

        await page.screenshot(path="/tmp/kk_touch_1.png", full_page=False)
        print("Screenshot 1: /tmp/kk_touch_1.png")

        # Check page structure
        info = await page.evaluate(r"""() => {
            const body = document.body;
            const children = Array.from(body.children).map(el => ({
                tag: el.tagName,
                id: el.id,
                cls: el.className.toString().slice(0, 60),
                rect: el.getBoundingClientRect(),
                childCount: el.children.length,
            }));
            // Check for iframes
            const iframes = document.querySelectorAll('iframe');
            const iframeInfo = Array.from(iframes).map(f => ({
                src: f.src,
                rect: f.getBoundingClientRect(),
            }));
            // Check for canvas
            const canvases = document.querySelectorAll('canvas');
            const canvasInfo = Array.from(canvases).map(c => ({
                rect: c.getBoundingClientRect(),
                width: c.width,
                height: c.height,
            }));
            // Check event listeners on document
            return {
                children: children.slice(0, 10),
                iframes: iframeInfo,
                canvases: canvasInfo,
                bodyHTML: body.innerHTML.slice(0, 2000),
            };
        }""")
        
        print(f"\nBody children: {len(info['children'])}")
        for c in info["children"]:
            print(f"  {c['tag']} id={c['id']} cls={c['cls'][:40]} children={c['childCount']}")
        print(f"\nIframes: {len(info['iframes'])}")
        for f in info["iframes"]:
            print(f"  src={f['src'][:100]}")
        print(f"\nCanvases: {len(info['canvases'])}")
        for c in info["canvases"]:
            print(f"  {c['width']}x{c['height']}")
        
        print("\nBody HTML (first 1500 chars):")
        print(info["bodyHTML"][:1500])

        # Try tap instead of click
        print("\n\n--- Attempting TAP at (102, 124) ---")
        await page.tap_position(102, 124) if hasattr(page, 'tap_position') else await page.touchscreen.tap(102, 124)
        await page.wait_for_timeout(3000)
        await page.screenshot(path="/tmp/kk_touch_2_after_tap.png", full_page=False)
        print("Screenshot 2: /tmp/kk_touch_2_after_tap.png")

        # Check if page changed
        info2 = await page.evaluate(r"""() => {
            return document.body.innerHTML.slice(0, 500);
        }""")
        print(f"\nBody HTML after tap: {info2[:300]}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
