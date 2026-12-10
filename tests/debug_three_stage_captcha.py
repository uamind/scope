"""Debug script: visit the three-stage captcha page and inspect click behavior."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.async_api import async_playwright

from libs.browser_paths import resolve_firefox_path


async def main():
    firefox_path = resolve_firefox_path(os.getcwd())
    print(f"Firefox: {firefox_path}")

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

        # Initial screenshot
        await page.screenshot(
            path="/tmp/kunkun_debug_1_initial.png", full_page=False
        )
        print("Screenshot 1 saved: /tmp/kunkun_debug_1_initial.png")

        # Find all clickable elements
        elements = await page.evaluate(
            r"""() => {
            const results = [];
            const all = document.querySelectorAll('*');
            for (const el of all) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const text = (el.textContent || '').trim();
                if (rect.width > 0 && rect.height > 0 &&
                    style.display !== 'none' && style.visibility !== 'hidden' &&
                    (text === '是' || text === '否' || text.includes('是') || text.includes('否'))) {
                    results.push({
                        tag: el.tagName,
                        text: text.slice(0, 80),
                        x: Math.round(rect.left + rect.width/2),
                        y: Math.round(rect.top + rect.height/2),
                        left: Math.round(rect.left),
                        top: Math.round(rect.top),
                        width: Math.round(rect.width),
                        height: Math.round(rect.height),
                        clickable: Boolean(el.onclick || el.getAttribute('onclick') ||
                            el.tagName === 'BUTTON' || el.tagName === 'A' ||
                            el.getAttribute('role') === 'button' ||
                            style.cursor === 'pointer'),
                        zIndex: style.zIndex,
                    });
                }
            }
            return results;
        }"""
        )
        print(f"\nElements containing '是'/'否': {len(elements)}")
        for el in elements:
            marker = " <<<CLICKABLE" if el["clickable"] else ""
            print(
                f"  {el['tag']} \"{el['text'][:40]}\" "
                f"center=({el['x']},{el['y']}) "
                f"rect=({el['left']},{el['top']},{el['width']}x{el['height']}) "
                f"z={el['zIndex']}{marker}"
            )

        # Also get page body text
        body_text = await page.evaluate(
            "() => document.body?.innerText?.replace(/\\s+/g, ' ').trim().slice(0, 500) || ''"
        )
        print(f"\nPage text: {body_text[:300]}")

        # Try clicking the first "是" element and see what happens
        print("\n--- Attempting click at AI-identified position (102, 124) ---")
        await page.mouse.click(102, 124)
        await page.wait_for_timeout(2000)
        await page.screenshot(
            path="/tmp/kunkun_debug_2_after_click1.png", full_page=False
        )
        print("Screenshot 2 saved: /tmp/kunkun_debug_2_after_click1.png")

        # Check what changed
        body_text2 = await page.evaluate(
            "() => document.body?.innerText?.replace(/\\s+/g, ' ').trim().slice(0, 500) || ''"
        )
        print(f"Page text after click 1: {body_text2[:300]}")

        # Find elements again
        elements2 = await page.evaluate(
            r"""() => {
            const results = [];
            const all = document.querySelectorAll('*');
            for (const el of all) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const text = (el.textContent || '').trim();
                if (rect.width > 0 && rect.height > 0 &&
                    style.display !== 'none' && style.visibility !== 'hidden' &&
                    (text === '是' || text === '否')) {
                    results.push({
                        tag: el.tagName,
                        text: text,
                        x: Math.round(rect.left + rect.width/2),
                        y: Math.round(rect.top + rect.height/2),
                        width: Math.round(rect.width),
                        height: Math.round(rect.height),
                        clickable: Boolean(el.onclick || el.getAttribute('onclick') ||
                            el.tagName === 'BUTTON' || el.tagName === 'A' ||
                            el.getAttribute('role') === 'button' ||
                            style.cursor === 'pointer'),
                    });
                }
            }
            return results;
        }"""
        )
        print(f"\nAfter click 1 - elements with exact '是'/'否': {len(elements2)}")
        for el in elements2:
            marker = " <<<CLICKABLE" if el["clickable"] else ""
            print(
                f"  {el['tag']} \"{el['text']}\" "
                f"center=({el['x']},{el['y']}) "
                f"size={el['width']}x{el['height']}{marker}"
            )

        # Try clicking the "是" button for Q2
        if elements2:
            target = next(
                (e for e in elements2 if e["text"] == "是" and e["clickable"]),
                elements2[0],
            )
            print(f"\nClicking Q2 '是' at ({target['x']}, {target['y']})")
            await page.mouse.click(target["x"], target["y"])
            await page.wait_for_timeout(2000)
            await page.screenshot(
                path="/tmp/kunkun_debug_3_after_click2.png", full_page=False
            )
            print("Screenshot 3 saved: /tmp/kunkun_debug_3_after_click2.png")

            body_text3 = await page.evaluate(
                "() => document.body?.innerText?.replace(/\\s+/g, ' ').trim().slice(0, 500) || ''"
            )
            print(f"Page text after click 2: {body_text3[:300]}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
