"""xiaoheihe_parser 的配置。

集中放：识别小黑盒帖子链接的正则、请求头、接口参数、调试开关等。

本插件的阅读主线：帖子分享/卡片 → 识别帖子编号 → 带签名请求 → 清理正文与图片 → 信息卡片及合并转发。
本文件提供链接识别规则、请求头、接口参数和调试开关；业务入口在 handlers.py。
"""

import re

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND


# 正则表达式（识别小黑盒帖子链接）+ 请求头 + 调试开关

# 分享链接：小黑盒 App / 网页「分享」复制出来的链接，形如
#   https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id=xxx&h_camp=link&...
# 有些版本没有 web/ 这一层，域名也可能是 api / www / m 开头，所以都兼容。
_SHARE_RE = re.compile(
    r"https?://(?:api|www|m)\.xiaoheihe\.cn/v3/bbs/app/api/(?:web/)?share"
    r"\?[^\s#]*\blink_id=([0-9a-zA-Z]+)",
    re.IGNORECASE,
)

# 网页链接：小黑盒网页端帖子详情页，形如
#   https://www.xiaoheihe.cn/app/bbs/link/xxx
_WEB_RE = re.compile(
    r"https?://(?:www|m)\.xiaoheihe\.cn/app/bbs/link/([0-9a-zA-Z]+)",
    re.IGNORECASE,
)

# 帖子详情接口（bbs/app/link/tree）的固定参数：标明自己是「网页端」身份。
_API_PARAMS = {
    "app": "heybox",
    "os_type": "web",
    "x_app": "heybox_website",
    "x_client_type": "web",
    "x_os_type": "Windows",
    "x_client_version": "",
    "client_type": "web",
    "web_version": "3.0",
    "version": "999.0.4",
    "is_first": "1",
    "page": "1",
    "index": "1",
    "limit": "20",
    "owner_only": "0",
}

# 请求头：小黑盒接口对 UA / Referer / Origin 有校验，统一带上。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.xiaoheihe.cn/",
    "Origin": "https://www.xiaoheihe.cn",
}

# 排查用开关：True 时会把每条消息的片段结构、提取到的引用打到日志。
# 排查完改回 False，避免日志刷屏。
_DEBUG = False

# ---------- AI 总结（复用 bot_core.content_summary）----------
# 是否对帖子正文生成「AI总结」；失败时静默省略。
ENABLE_AI_SUMMARY = True
# 正文短于该字数不调模型（省 token）。
SUMMARY_MODEL_COMMAND = DEFAULT_MODEL_COMMAND
