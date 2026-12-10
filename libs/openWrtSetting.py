import asyncio
import re
import time  # noqa: F401 - tests monkeypatch openWrtSetting.time.sleep

import httpx

from libs.logtools import logger

# url = "https://sch.shanchendaili.com/api.html?action=get_ip&key=[REDACTED]&time=3&count=1&type=text&textSep=1&only=1"
# path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def getProxyIP(url):
    User_Agent = (
        "Mozilla/5.0 (Windows NT 6.3; WOW64; rv:43.0) Gecko/20100101 Firefox/43.0"
    )
    header = {}
    header["User-Agent"] = User_Agent
    try:
        req = httpx.get(url, headers=header)

        res = req.text
    except Exception as e:
        logger.info(e)
        return False, False

    pattern = r"\b(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\:(?:[0-9]|[1-9]\d{1,3}|[1-5]\d{4}|6[0-4]\d{3}|65[0-4]\d{2}|655[0-2]\d|6553[0-5])\b"

    proxy = re.findall(pattern, res)

    if not proxy:
        logger.info("ERROR:")
        logger.info(proxy)
        return False, False

    logger.info("{} {}", "代理地址：", proxy[0])

    ip, port = proxy[0].split(":")
    return ip, port


def _chromium_launch_kwargs(path):
    kwargs = {"headless": False}
    if path:
        kwargs["executable_path"] = path
    return kwargs


def _run_sync(coro_factory):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())
    raise RuntimeError("当前线程已有运行中的事件循环，请直接 await 对应的 Async 方法")


async def changeSettingsAsync(path, url, text, id, p, openwrtIP):
    browser = None
    context = None
    page = None
    proxyPort = False
    try:
        browser = await p.chromium.launch(**_chromium_launch_kwargs(path))
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(f"http://{openwrtIP}/cgi-bin/luci/")
        await page.locator("#cbi-input-password").click()
        await page.locator("#cbi-input-password").fill("password")
        await page.locator("#cbi-input-password").press("Enter")
        await page.get_by_role("link", name=" 服务 ").click()
        await page.get_by_role("link", name="PassWall 2").click()

        await page.get_by_role("link", name="访问控制").click()
        await (
            page.get_by_role("row", name=f"{text} 192.168.50.")
            .get_by_label("")
            .uncheck()
        )  # 定位备注就可以
        await page.get_by_role("button", name="保存&应用").click()

        await page.get_by_role("link", name="节点列表").click()
        await page.get_by_role("link", name="访问控制").click()

        proxyIP, proxyPort = getProxyIP(url)
        if not proxyIP or not proxyPort:
            logger.info("失败")
            return openwrtIP, proxyPort

        # cbid.passwall2.{id}.xray_port
        await page.get_by_role("link", name="节点列表").click()
        # page.locator(".cbi-section-table-cell > input:nth-child(5)").first.click()
        await page.locator(
            f"#cbi-passwall2-{id} > td:nth-child(7) > input:nth-child(5)"
        ).first.click()
        await page.locator(f'[name="cbid.passwall2.{id}.xray_address"]').first.click()
        await page.locator(f'[name="cbid.passwall2.{id}.xray_address"]').first.press(
            "ControlOrMeta+a"
        )
        await page.locator(f'[name="cbid.passwall2.{id}.xray_address"]').first.fill(
            proxyIP
        )
        await page.locator(f'[name="cbid.passwall2.{id}.xray_port"]').first.click()
        await page.locator(f'[name="cbid.passwall2.{id}.xray_port"]').first.press(
            "ControlOrMeta+a"
        )
        await page.locator(f'[name="cbid.passwall2.{id}.xray_port"]').fill(proxyPort)
        await page.get_by_role("button", name="保存", exact=True).click()
        await page.get_by_role("link", name="访问控制").click()
        await (
            page.get_by_role("row", name=f"{text} 192.168.50.").get_by_label("").check()
        )  # 定位备注就可以
        await page.get_by_role("button", name="保存&应用").click()
        await asyncio.sleep(4)
        await page.get_by_role("link", name="节点列表").click()
        await page.get_by_role("link", name="访问控制").click()
        logger.info("成功")
        await asyncio.sleep(1)
        return openwrtIP, proxyPort
    finally:
        if page is not None:
            await page.close()
        if context is not None:
            await context.close()
        if browser is not None:
            await browser.close()


async def unSettingsAsync(path, text, p, ip):
    browser = None
    context = None
    page = None
    try:
        browser = await p.chromium.launch(**_chromium_launch_kwargs(path))
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(f"http://{ip}/cgi-bin/luci/")
        await page.locator("#cbi-input-password").click()
        await page.locator("#cbi-input-password").fill("password")
        await page.locator("#cbi-input-password").press("Enter")
        await page.get_by_role("link", name=" 服务 ").click()
        await page.get_by_role("link", name="PassWall 2").click()

        await page.get_by_role("link", name="访问控制").click()
        await (
            page.get_by_role("row", name=text).get_by_label("").uncheck()
        )  # 定位备注就可以
        await page.get_by_role("button", name="保存&应用").click()

        await page.get_by_role("link", name="节点列表").click()
        await page.get_by_role("link", name="访问控制").click()
    finally:
        if page is not None:
            await page.close()
        if context is not None:
            await context.close()
        if browser is not None:
            await browser.close()


def changeSettings(path, url, text, id, p, openwrtIP):
    return _run_sync(lambda: changeSettingsAsync(path, url, text, id, p, openwrtIP))


def unSettings(path, text, p, ip):
    return _run_sync(lambda: unSettingsAsync(path, text, p, ip))
