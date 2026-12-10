import asyncio
import os

from playwright.async_api import async_playwright

from config.configs import (
    ANTI_DEBUG_JS_RELATIVE_PATH,
)
from libs import browser_paths
from libs.logtools import BASE_PATH, RUNNING_PATH


def resource_path():
    """获取只读资源目录。

    PyInstaller onefile 使用 sys._MEIPASS；开发环境使用项目根目录。
    统一走 logtools.BASE_PATH，避免 libs/ 与打包资源目录规则不一致。
    """
    return str(BASE_PATH)


def app_data_path():
    """获取可写运行数据目录。

    打包后使用运行文件所在目录；开发环境使用项目根目录。
    统一走 logtools.RUNNING_PATH，setting、任务临时目录等都不写入 _MEIPASS。
    """
    return str(RUNNING_PATH)


PATH = resource_path()
BROWSER_PATH = browser_paths.resolve_firefox_path(PATH)
FOLDER_PATH = app_data_path()
ANTI_JS_PATH = os.path.join(PATH, str(ANTI_DEBUG_JS_RELATIVE_PATH))
CHROME_PATH = browser_paths.resolve_chrome_path()


async def run(playwright):
    # 1. 启动浏览器
    browser = await playwright.chromium.launch(
        **browser_paths.launch_kwargs(CHROME_PATH, headless=False)
    )  # 设置 headless=False 方便观察
    page = await browser.new_page()

    # 2. 访问目标网站
    await page.goto("https://www.keyboardtest.cn/")  # 请替换为你实际测试的 URL

    # --- 核心操作部分 ---

    # 定义坐标
    target_x = 500
    target_y = 400

    # 3. 移动鼠标并点击指定坐标 (x, y)
    # click 方法会自动将鼠标移动到该位置并触发按下和释放
    await page.mouse.click(target_x, target_y)
    print(f"已在坐标 ({target_x}, {target_y}) 执行点击")

    # 4. 使用键盘输入内容
    # type 方法模拟真实的人工打字过程
    await page.keyboard.type("Hello Playwright!", delay=100)

    # 5. 模拟按下回车键
    await page.keyboard.press("Enter")

    # --- 操作结束 ---

    # 等待一会儿观察效果
    await page.wait_for_timeout(3000)
    await browser.close()


async def main():
    async with async_playwright() as playwright:
        await run(playwright)


if __name__ == "__main__":
    asyncio.run(main())
