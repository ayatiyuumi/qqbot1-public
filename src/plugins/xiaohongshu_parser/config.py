"""xiaohongshu_parser 的配置。

集中放：各类链接/短链正则、请求头、超时、图片上限、正文截断长度、调试开关等。

本插件的阅读主线：分享网址/卡片 → 短链与访问参数 → 网页初始状态 → JSON-LD/元标签回退 → 笔记预览。
本文件提供链接识别规则、请求头、请求超时、图片数量和正文长度上限，以及合并转发开关；业务入口在 handlers.py。
"""

import re

from src.bot_core.share_card import SHARE_URL_RE, TRAILING_PUNCT

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND


# 正则表达式 + 请求头 + 调试/行为开关

# 通用 URL 正则：从一段文字里把 http/https 链接整段抠出来。
# 方括号里是「不匹配」的字符：空白、中文、中文标点、引号、尖括号。
# 因为小红书链接的查询参数（?xsec_token=...&xsec_source=...）必须完整保留，
# 所以这里要连同 ? & = 一起抓进来，不能用只抓路径的写法。
_URL_RE = SHARE_URL_RE

# 链接末尾常见的「多余标点」（句号、括号、引号、中文句逗等），抓完要剥掉。
_TRAILING_PUNCT = TRAILING_PUNCT

# 小红书短链域名：xhslink. 后面只跟一个顶级域（com / cn / co 等）。
# fullmatch 保证不会误伤 xhslink.evil.com 这种「多段」域名。
_SHORTLINK_HOST_RE = re.compile(r"xhslink\.[a-z]{2,}")

# 从链接路径里取 note_id 用到的正则：
#   /discovery/item/{note_id}     发现页链接
#   /explore|item|note|notes|post|detail/{note_id}  其它常见路径
# note_id 一般是 24 位字母数字，这里放宽到「字母数字下划线连字符」，兼容各种长度。
_NOTE_ID_PATH_RE = re.compile(
    r"/(?:explore|discovery/item|item|note|notes|post|detail)/([A-Za-z0-9_-]+)"
)

# 请求头：小红书部分接口/页面不带浏览器 UA 会直接拒绝或给登录墙，所以统一带上。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.xiaohongshu.com/",
}

# 单次 HTTP 请求超时时间（秒）
_TIMEOUT = 15

# 回复里最多发几张图片。小红书是图片为主的平台，但发太多容易刷屏/触发风控，
# 默认只发第 1 张当封面；想多发几张就把这个数改大（如 3）。
_MAX_IMAGES = 1

# 正文截断长度（超过就加省略号）
_MAX_DESC_LEN = 200

# 图文笔记：解析完后是否再发一条「合并转发（聊天记录）」直接放出完整内容。
# True = 发（推荐）；False = 只发常规的标题详情 + 封面。
_ENABLE_FORWARD = True

# 合并转发里最多放几张图片（小红书图集一般不超过 9 张，所以默认 9）。
_MAX_FORWARD_IMAGES = 9

# 排查用开关：True 时会把每条消息的片段结构打到日志（排查小程序卡片问题用）。
# 排查完改回 False，避免日志刷屏。
_DEBUG = False

# ---------- AI 总结（复用 bot_core.content_summary）----------
# 笔记正文够长时生成「AI总结」；失败静默省略。
ENABLE_AI_SUMMARY = True
SUMMARY_MODEL_COMMAND = DEFAULT_MODEL_COMMAND

# 笔记「打不开」时页面上会出现这些字眼，据此给出更友好的提示。
_INACCESSIBLE_MARKERS = (
    "当前笔记暂时无法浏览",
    "该内容因违规已被删除",
    "该笔记已被删除",
    "内容不存在",
    "笔记不存在",
    "已失效",
    "私密笔记",
    "仅作者可见",
    "因用户设置，你无法查看",
    "因违规无法查看",
    "页面不见了",
    "无法浏览",
    "安全限制",
    "访问链接异常",
    "登录后查看",
    "请登录",
)
