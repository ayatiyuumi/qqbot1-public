"""视频简介解析插件的请求与回复限制。

集中定义可请求的分享域名和回复长度限制；修改支持范围前先核对 parser.py 的域名验证。
这里没有命令注册，实际自动回复入口在 handlers.py。
"""

# 页面抓取只用于补齐简介；不下载封面或视频。
REQUEST_TIMEOUT = 8.0
MAX_REDIRECTS = 4
MAX_HTML_BYTES = 1_000_000
MAX_REPLY_CHARS = 3000

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
