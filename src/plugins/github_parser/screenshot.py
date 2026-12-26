"""按 GitHub 插件的浏览器配置和图片高度上限生成仓库截图。"""

from src.bot_core.repository_screenshot import capture_page, limit_image

from . import config


def _limit_image(data: bytes) -> bytes:
    return limit_image(data, config.SCREENSHOT_MAX_HEIGHT)


async def _take_screenshot(url: str) -> bytes | None:
    data = await capture_page(url, "github", config)
    return _limit_image(data) if data is not None else None
