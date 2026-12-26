"""xianyu_parser 的配置。

集中放：闲鱼/淘宝短链正则、请求头、超时、图片上限、正文截断长度、调试开关等。

本插件的阅读主线：分享短链/商品页 → 还原 itemId → 闲鱼 H5 接口 → 商品预览。
本文件提供链接识别规则、请求头、请求超时、图片数量和正文长度上限，以及合并转发开关；业务入口在 handlers.py。
"""

import re

from src.bot_core.share_card import SHARE_URL_RE, TRAILING_PUNCT



# 正则表达式 + 请求头 + 调试/行为开关

# 通用 URL 正则：从一段文字里把 http/https 链接整段抠出来。
# 方括号里是「不匹配」的字符：空白、中文、中文标点、引号、尖括号。
# 闲鱼短链的查询参数（?tk=...）必须完整保留，所以这里要连同 ? & = 一起抓进来。
_URL_RE = SHARE_URL_RE

# 链接末尾常见的「多余标点」（句号、括号、引号、中文句逗等），抓完要剥掉。
_TRAILING_PUNCT = TRAILING_PUNCT

# 消息里出现这些词，才把 m.tb.cn / e.tb.cn 短链当成闲鱼分享。
# 淘宝/天猫也会用同一套短链，没有「闲鱼」字样时不要抢走。
_XIANYU_KEYWORDS = ("闲鱼", "咸鱼", "goofish", "idlefish")

# 淘宝短链落地页里，目标地址写在 var url = '...' 这段 JS 里。
_SHORT_TARGET_RE = re.compile(r"var\s+url\s*=\s*['\"]([^'\"]+)['\"]")

# 请求头：闲鱼 H5 接口按手机浏览器访问更稳，网页短链也用同一套。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
        "Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://h5.m.goofish.com/",
}

# 闲鱼 H5 接口（mtop）额外带头。Origin 用来表明请求来自闲鱼页面，不是随便一个站。
_MTOP_HEADERS = {
    **_HEADERS,
    "Accept": "application/json",
    "Origin": "https://h5.m.goofish.com",
}

# 单次 HTTP 请求超时时间（秒）
_TIMEOUT = 15

# 回复里最多发几张商品图。闲鱼图集经常有四五张，默认发 3 张封面位，避免刷屏。
_MAX_IMAGES = 3

# 正文截断长度（超过就加省略号）；完整描述放进合并转发。
_MAX_DESC_LEN = 280

# 解析完后是否再发一条「合并转发（聊天记录）」放出完整描述和全部图片。
# True = 发（推荐）；False = 只发常规的标题详情 + 少量封面。
_ENABLE_FORWARD = True

# 合并转发里最多放几张图片。
_MAX_FORWARD_IMAGES = 9

# 排查用开关：True 时会把每条消息的片段结构打到日志。
# 排查完改回 False，避免日志刷屏。
_DEBUG = False

# 闲鱼 H5 接口签名用的 appKey。这是闲鱼网页自己用的公开值，不是个人密钥。
_MTOP_APP_KEY = "12574478"

# 主接口：商品标题、价格、描述、图集。不带登录 Cookie 也能用。
_ITEM_INFO_API = "mtop.taobao.idle.item.info"
_ITEM_INFO_VERSION = "1.0"

# 补充接口：卖家昵称、想要/浏览数。失败不影响主信息。
_ITEM_DETAIL_API = "mtop.taobao.idle.awesome.detail"
_ITEM_DETAIL_VERSION = "1.0"

# 两个网关轮流试：闲鱼自己的 h5api，以及淘宝通用 h5api。
_MTOP_BASES = (
    "https://h5api.m.goofish.com",
    "https://h5api.m.taobao.com",
)

# 商品「打不开」时接口返回的业务码，据此给出更友好的提示。
_ITEM_GONE_MARKERS = (
    "FAIL_BIZ_ITEM_DEL_NOT_FOUND",
    "FAIL_BIZ_ITEM_QUERY_FAILED",
    "ITEM_NOT_FOUND",
    "ITEM_NOT_EXIST",
)
