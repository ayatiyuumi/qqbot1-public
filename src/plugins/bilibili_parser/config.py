"""bilibili_parser 的配置。

集中放：识别各类 B 站链接的正则、请求头、动态接口参数、调试开关等。

本插件的阅读主线：消息中的网址/卡片 → _find_message_refs → 按视频/动态/专栏/直播间/用户空间分别请求 → 整理文字和图片。
本文件提供链接识别规则、请求头、动态接口参数和调试开关；业务入口在 handlers.py。
"""

import re

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND


# 正则表达式（识别各类 B 站链接）+ 请求头 + 调试开关

# BV 号：BV 后面跟 10 位 Base58 字符（去掉易混的 0/O/I/l）。
_BV_RE = re.compile(r"BV[1-9A-HJ-NP-Za-km-z]{10}")

# av 号：av 后面跟数字。\b 是「单词边界」，避免误把 save123 之类当成 av 号。
_AV_RE = re.compile(r"\bav(\d{1,15})\b", re.IGNORECASE)

# 官方短链。手机分享常用 b23.tv，也有 bili2233.cn。
_B23_RE = re.compile(
    r"https?://(?:b23\.tv|bili2233\.cn)/[A-Za-z0-9]+",
    re.IGNORECASE,
)

# 直播间：普通链接、移动端链接，以及 /blanc/ 房间页都指向同一个房间号。
_LIVE_RE = re.compile(
    r"https?://(?:m\.)?live\.bilibili\.com/(?:blanc/)?(\d{1,15})(?!\d)",
    re.IGNORECASE,
)

# 图文动态：t.bilibili.com/数字 或 www.bilibili.com/opus/数字 或 m.bilibili.com/dynamic/数字
_DYNAMIC_RE = re.compile(
    r"https?://(?:t\.bilibili\.com|www\.bilibili\.com/opus|m\.bilibili\.com/dynamic)/(\d+)",
    re.IGNORECASE,
)

# 专栏：bilibili.com/read/cv数字 或 bilibili.com/read/mobile/数字
_ARTICLE_RE = re.compile(
    r"https?://(?:www\.|m\.)?bilibili\.com/read/(?:cv|mobile/)(\d+)",
    re.IGNORECASE,
)

# 用户空间：电脑版 space.bilibili.com/UID，手机版 m.bilibili.com/space/UID。
# UID 后面可以是 /video、/dynamic 等子页面，也可以是 ?spm_id_from= 这类分享参数。
# (?!\d) 避免把更长的一串数字截断；15 位足够覆盖现有 UID。
_SPACE_RE = re.compile(
    r"https?://(?:space\.bilibili\.com|m\.bilibili\.com/space|(?:www\.)?bilibili\.com/space)/(\d{1,15})(?!\d)",
    re.IGNORECASE,
)

# 其它 B 站页面（活动页、专题页等）。只收带路径的地址，避免把首页当成内容。
# 短链仍走上方的 _B23_RE；这里覆盖 www/m 以及其它子域上的完整页面。
_PAGE_RE = re.compile(
    r'https?://(?:[A-Za-z0-9-]+\.)*(?:bilibili\.com)/[^\s<>"\')\]，。、]+',
    re.IGNORECASE,
)

# 引用一条 B 站消息时，必须在自己的回复里带“解析”才触发。

# 例如“解析一下”“帮我解析”。这样单纯引用视频聊天不会让机器人自动插话。
_REPLY_PARSE_INTENT_RE = re.compile(r"解析")

# 动态详情接口的 features 参数：带上它才会返回正文文字(summary.text)和图片(pics)。
_DYNAMIC_FEATURES = (
    "itemOpusStyle,opusBigCover,onlyfansVote,endFooterHidden,decorationCard,"
    "onlyfansAssetsV2,ugcDelete,onlyfansQaCard,commentsNewVersion"
)

# 请求头：B 站部分接口不带 User-Agent / Referer 会返回 412 或风控，所以统一带上。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}

# 排查用开关：True 时会把每条消息的片段结构、提取到的引用打到日志。
# 排查完改回 False，避免日志刷屏。
_DEBUG = False

# ---------- AI 总结（复用 bot_core.content_summary）----------
# 专栏和图文动态的长篇正文可以生成 AI 摘要。
ENABLE_AI_SUMMARY = True
SUMMARY_MODEL_COMMAND = DEFAULT_MODEL_COMMAND
