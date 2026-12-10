"""
测试：通过网络拦截屏蔽/伪造验证码请求，能否直接进入落地页。
策略1: 伪造 checkCode 响应 need_verify=false
策略2: abort entryVerify iframe 加载
"""
import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright, Route

REPORT = Path("/Users/crymang/Works/KunKun/reports/captcha_probe")
WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Redmi Note 11 Pro Build/TP1A.220624.014; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.43.2560(0x28002B37) NetType/WIFI Language/zh_CN ABI/arm64"
)
URL2 = "https://a78mq.egcfau.cn/d-G7a37CF0.html?e=1&s3n8J6w9=K0bPC9i5&ts=1780806489579"


async def test_strategy(strategy: str):
    import subprocess
    res = subprocess.run(["find","/Users/crymang/Library/Caches/ms-playwright","-name","firefox","-type","f"],capture_output=True,text=True)
    ff = [l for l in res.stdout.strip().splitlines() if not l.endswith(".py")]
    ff = ff[0] if ff else None

    async with async_playwright() as pw:
        browser = await (pw.firefox.launch(headless=True, executable_path=ff) if ff else pw.firefox.launch(headless=True))
        ctx = await browser.new_context(user_agent=WECHAT_UA, viewport={"width":390,"height":844}, has_touch=True, locale="zh-CN")
        page = await ctx.new_page()

        intercepted = []

        if strategy == "fake_no_verify":
            # 伪造 checkCode 返回 need_verify=false，key 随便给
            async def handle_check(route: Route):
                intercepted.append(f"intercepted: {route.request.url}")
                await route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"code":200,"key":"BYPASS","need_verify":False,"verify_type":0})
                )
            await page.route("**/checkCode**", handle_check)

        elif strategy == "abort_verify":
            # 直接 abort entryVerify iframe
            async def handle_verify(route: Route):
                intercepted.append(f"aborted: {route.request.url}")
                await route.abort()
            await page.route("**/entryVerify**", handle_verify)

        elif strategy == "abort_captcha":
            # abort getCaptcha 图片请求（验证码不加载）
            async def handle_captcha(route: Route):
                intercepted.append(f"aborted getCaptcha: {route.request.url}")
                await route.abort()
            await page.route("**/getCaptcha**", handle_captcha)

        await page.goto(URL2, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_load_state("load", timeout=15000)
        await asyncio.sleep(5)

        # 截图
        ss = REPORT / f"strategy_{strategy}.png"
        await page.screenshot(path=str(ss), type="png")

        # 收集所有 frame 状态
        frames = []
        for i, f in enumerate(page.frames):
            try:
                html = await f.content()
                frames.append({"i":i,"url":f.url,"html_len":len(html),"preview":html[:500]})
            except Exception as e:
                frames.append({"i":i,"url":getattr(f,"url","?"),"err":str(e)})

        await ctx.close()
        await browser.close()

    print(f"\n=== Strategy: {strategy} ===")
    print(f"Intercepted: {intercepted}")
    for f in frames:
        print(f"  Frame[{f['i']}] {f.get('url','?')[:80]} html={f.get('html_len',0)}")
        if f.get('preview'):
            print(f"    {f['preview'][:300]}")
    print(f"Screenshot: {ss}")
    return frames


async def main():
    for s in ["fake_no_verify", "abort_verify", "abort_captcha"]:
        await test_strategy(s)

asyncio.run(main())
