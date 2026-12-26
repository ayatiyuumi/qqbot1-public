"""douyin_parser 的配置与可调常量。

集中放正则表达式、请求头、超时、图片数量上限等调参开关，供 parser / handlers 引用。

本插件的阅读主线：分享网址/卡片 → 还原作品编号 → 先解析分享页，未取得作品时回退到详情接口 → 统一作品字段 → 回复文字和媒体。
本文件提供链接识别规则、请求头、下载超时、图片数量和正文长度上限，以及失效页面提示词；业务入口在 handlers.py。
"""

import re

from src.bot_core.share_card import SHARE_URL_RE, TRAILING_PUNCT


# 第一部分：正则表达式 + 请求头 + 调试/行为开关

# 通用 URL 正则：从一段文字里把 http/https 链接整段抠出来。
# 方括号里是「不匹配」的字符：空白、中文、中文标点、引号、尖括号。
# 抖音链接的查询参数（?modal_id=...）必须完整保留，所以连同 ? & = 一起抓。
_URL_RE = SHARE_URL_RE

# 链接末尾常见的「多余标点」（句号、括号、引号、中文句逗等），抓完要剥掉。
_TRAILING_PUNCT = TRAILING_PUNCT

# 抖音短链域名：v.douyin.com（App 复制分享得到的最常见形式）
_SHORTLINK_HOST_RE = re.compile(r"v\.douyin\.com")

# 抖音相关域名：douyin.com / iesdouyin.com 及其子域名
_HOST_RE = re.compile(r"(?:^|\.)(?:douyin|iesdouyin)\.com$")

# 文章分享有时只有「标题 + 阅读文章 + 符号包住的口令」，没有任何网址。
# 必须同时匹配这三部分，不能把普通聊天里的一串字母数字当成抖音分享。
# 口令不是作品编号，也不等于 v.douyin.com 的短链后缀，不能直接拼成网址。
_ARTICLE_SHARE_CODE_RE = re.compile(
    r"(?:【(?P<square_title>[^】\r\n]{1,500})】|〖(?P<corner_title>[^〗\r\n]{1,500})〗)"
    r"\s*长按复制打开抖音[，,\s]*即可阅读文章\s*"
    r"[^A-Za-z0-9_\s\u4e00-\u9fff]{1,8}\s*(?P<token>[A-Za-z0-9]{8,32})(?![A-Za-z0-9])"
    r"\s*[^A-Za-z0-9_\s\u4e00-\u9fff]{1,8}(?![A-Za-z0-9_])"
)

# 请求头：抖音部分接口/页面不带移动端 UA 会被拒或跳验证，所以统一带 iPhone UA。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/16.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.douyin.com/",
}

# 单次 HTTP 请求超时时间（秒）
_TIMEOUT = 15

# 回复里最多发几张图片。抖音是视频为主，默认只发第 1 张当封面；图文作品想多发几张
# 就把这个数改大（如 4）。
_MAX_IMAGES = 1

# 正文（文案）截断长度（超过就加省略号）
_MAX_DESC_LEN = 200

# 合并转发（聊天记录）里最多放几张图片（抖音图文最多可达 30+ 张，但发太多易被风控/
# 刷屏，默认 9 张；想全发就改大）。
_MAX_FORWARD_IMAGES = 9

# 下载视频/大文件用的超时时间（秒），比普通请求给得更宽，避免大视频下载中途超时。
_DOWNLOAD_TIMEOUT = 120

# 排查用开关：True 时会把每条消息的片段结构、提取到的链接打到日志（排查问题用）。
_DEBUG = False

# 作品「打不开」时页面上会出现这些字眼，据此给出更友好的提示。
_INACCESSIBLE_MARKERS = (
    "作品已删除",
    "内容已删除",
    "视频不存在",
    "作品不存在",
    "暂时无法查看",
    "无法查看该作品",
    "因违规无法查看",
    "仅自己可见",
    "请先登录",
    "验证码",
    "访问过于频繁",
)
