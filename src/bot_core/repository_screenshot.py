"""GitHub 和 Gitee 仓库主页的整页截图与 PNG 高度限制。"""

from io import BytesIO

from nonebot.log import logger
from PIL import Image

from . import health


# 逐段向下滚动，让页面有时间加载尚未进入视口的图片。
_SCROLL_TO_BOTTOM = """async () => {
    let y = 0;
    while (true) {
        y += 800;
        window.scrollTo(0, y);
        if (y >= document.body.scrollHeight) return;
        await new Promise(resolve => setTimeout(resolve, 120));
    }
}"""


def limit_image(data: bytes, max_height: int) -> bytes:
    """等比缩小过高的截图，无法处理时把原始图片交给发送器。"""
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if height > max_height:
                scale = max_height / height
                image = image.resize((max(1, int(width * scale)), max_height), Image.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:
        return data


async def capture_page(url: str, platform: str, config) -> bytes | None:
    """使用调用方的浏览器配置截图，失败时由仓库预览继续发送文字。"""
    plugin = f"{platform}_parser"
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        health.record(plugin, "screenshot", ok=False, error=exc)
        logger.warning(
            f"[{platform}] 未安装 playwright，无法截图。请执行："
            ".venv\\Scripts\\python.exe -m pip install playwright"
        )
        return None

    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel=config.BROWSER_CHANNEL, headless=True)
            try:
                page = await browser.new_page(
                    viewport={"width": config.VIEWPORT_WIDTH, "height": config.VIEWPORT_HEIGHT}
                )
                await page.goto(url, wait_until="load", timeout=config.NAV_TIMEOUT_MS)
                await page.evaluate(_SCROLL_TO_BOTTOM)
                await page.wait_for_timeout(config.WAIT_MS)
                await page.evaluate("window.scrollTo(0, 0)")
                data = await page.screenshot(full_page=True, type="png")
            finally:
                await browser.close()
    except Exception as exc:
        health.record(plugin, "screenshot", ok=False, error=exc)
        logger.warning(f"[{platform}] 截图失败：{exc}")
        return None

    health.record(plugin, "screenshot")
    return data
