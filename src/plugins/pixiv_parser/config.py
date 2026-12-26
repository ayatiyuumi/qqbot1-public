"""pixiv_parser 的链接识别、网络请求和回复行为配置。

这里只保存 URL 规则、请求头、大小/时间上限和模型命令名，不登记响应器。
proxy 在需要请求时选取可用代理；LLM 配置由 llm.py 复用项目共享的模型加载器读取。
"""

import os
import re

from nonebot import get_driver

from src.proxy_access import first_available_proxy

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND


# 从普通消息或 QQ 小程序卡片文本里提取完整链接。
URL_RE = re.compile(r"https?://[^\s\u4e00-\u9fff\u3000-\u303f\uFF00-\uFFEF'\"<>]+")
TRAILING_PUNCT = ")]}>\"'。！？!?，,；;：:…."

# Pixiv 目前常见的作品页：/artworks/123，以及英文页 /en/artworks/123。
ARTWORK_PATH_RE = re.compile(r"/(?:[a-z]{2}/)?artworks/(\d+)", re.IGNORECASE)

# 旧版作品链接：member_illust.php?illust_id=123。
LEGACY_PATH = "/member_illust.php"

# Pixiv 的图片服务器要求请求来自 pixiv.net，否则常会拒绝下载原图。
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.pixiv.net/",
}

TIMEOUT = 20

# 优先自动选 Hiddify（12334），不可用时回退 SakuraCat（7897）。
# 若还有第三个自定义代理，仍可在 .env.prod 写 PIXIV_PROXY=代理地址；它排在
# 上述两个本机客户端之后，避免日常切换客户端时还要改机器人配置。
def proxy() -> str:
    """按代理优先级挑选当前已经启动的代理。"""
    value = os.getenv("PIXIV_PROXY", "").strip()

    try:
        driver_value = getattr(get_driver().config, "pixiv_proxy", "")
    except Exception:
        driver_value = ""
    return first_available_proxy(value, str(driver_value or "").strip())

# 常规回复只带一张封面。合并转发超过 9 张图时，整条聊天记录容易被 QQ 拒绝。
MAX_FORWARD_IMAGES = 9
MAX_DESC_LEN = 240

# 同一作品在这段时间内只处理一次，避免多人转发导致刷屏。
DEDUP_SECONDS = 90

# 自然语言搜索复用 ai_chat/models.json；不需要另外配置密钥或安装 MCP 服务。
LLM_MODEL_COMMAND = DEFAULT_MODEL_COMMAND
LLM_TIMEOUT = 120.0
MAX_SEARCH_ROUNDS = 4
SEARCH_LIST_LIMIT = 8
PICK_TIMEOUT = 180

# 图片反查使用 SauceNAO 的 Pixiv 索引；仍由 Pixiv 详情接口检查分级。
IMAGE_MAX_INPUT_BYTES = 15 * 1024 * 1024
IMAGE_MAX_PIXELS = 25_000_000
IMAGE_MAX_EDGE = 1600
IMAGE_MIN_SIMILARITY = 80.0
IMAGE_SOURCE_LIMIT = 3

# 页面截图 OCR / 视觉抽线索；只在 /pixivai 附图且 SauceNAO 不够用时调用。
PAGE_VISION_TIMEOUT = 45.0
PAGE_EMPTY_HINT = (
    "没有找到可访问的 Pixiv 公开普通作品。"
    "试试未裁切的原图，或把作品页界面（编号、标题、作者）裁进图里再试。"
)
PAGE_VISION_PROMPT = (
    "这是一张可能来自 Pixiv 作品页、App 或浏览器的截图。"
    "只输出一个 JSON 对象，不要 markdown，不要解释。"
    "字段："
    '{"id":"纯数字作品ID或空字符串","title":"画面里的作品标题","author":"作者名"}'
    "看不到的字段用空字符串。"
    "title 不要包含喜欢、收藏、关注、浏览、评论等按钮字。"
    "有 /artworks/数字 或 illust_id=数字 就原样抄数字。"
)
