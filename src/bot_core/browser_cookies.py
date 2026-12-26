"""给请求构造指定站点的 Cookie，不负责登录，也不展示凭证。

调用 cookie_header 获取整个请求头，或 cookie_value 获取一个已知字段。
内部顺序是读取本机保存文件 → 按站点、域名、路径、HTTPS 和有效期筛选。
文件缺失或 JSON 损坏时返回空结果，调用方决定是否使用环境配置或匿名请求。
导入时只定义文件位置；真正读取凭证发生在函数调用时。
"""

import json
import time
from pathlib import Path
from urllib.parse import urlparse


# 文件由 scripts/login_cookies.py 写入；插件每次读取，更新后无需重启机器人。
COOKIE_FILE = Path(__file__).resolve().parents[2] / ".browser_cookies.json"

SITE_URLS = {
    "BYR_COOKIE": "https://bbs.byr.cn/",
    "BILIBILI_COOKIE": "https://api.bilibili.com/",
    "WEIBO_COOKIE": "https://m.weibo.cn/",
    "ZHIHU_COOKIE": "https://www.zhihu.com/",
    "TWITTER_AUTH_TOKEN": "https://x.com/",
}

SITE_DOMAINS = {
    "BYR_COOKIE": ("bbs.byr.cn",),
    "BILIBILI_COOKIE": ("bilibili.com",),
    "WEIBO_COOKIE": ("weibo.com", "weibo.cn"),
    "ZHIHU_COOKIE": ("zhihu.com",),
    "TWITTER_AUTH_TOKEN": ("x.com", "twitter.com"),
}


def _site_host(site: str, host: str) -> bool:
    """拒绝把某网站凭证匹配到不属于该网站的域名。"""
    return any(host == domain or host.endswith("." + domain)
               for domain in SITE_DOMAINS.get(site, ()))


def _matches(cookie: dict, url: str) -> bool:
    """按浏览器的域名、路径、HTTPS 和过期时间规则挑选 Cookie。"""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    domain = str(cookie.get("domain", "")).lower().lstrip(".")
    if not domain or not (host == domain or host.endswith("." + domain)):
        return False
    if not str(cookie.get("domain", "")).startswith(".") and host != domain:
        return False
    path = str(cookie.get("path", "/"))
    if not parsed.path.startswith(path):
        return False
    if cookie.get("secure") and parsed.scheme != "https":
        return False
    expires = cookie.get("expires", -1)
    return not isinstance(expires, (int, float)) or expires < 0 or expires > time.time()


def _saved_cookies(site: str) -> list[dict]:
    """取出一个站点的字典列表，不把损坏文件的内容带入异常提示。"""
    try:
        data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    value = data.get(site, []) if isinstance(data, dict) else []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def cookie_header(site: str, url: str | None = None) -> str:
    """只返回指定站点的 Cookie，调用方仍须限制请求目标域名。"""
    target = url or SITE_URLS.get(site, "")
    if not target or not _site_host(site, urlparse(target).hostname or ""):
        return ""
    pairs = {}
    for cookie in _saved_cookies(site):
        name = cookie.get("name")
        value = cookie.get("value")
        domain = str(cookie.get("domain", "")).lower().lstrip(".")
        if (isinstance(name, str) and isinstance(value, str)
                and _site_host(site, domain) and _matches(cookie, target)):
            # 同名 Cookie 后出现的值覆盖前一个值，最后组装成普通 HTTP 请求头。
            pairs[name] = value
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


def cookie_value(site: str, name: str) -> str:
    """取指定站点默认请求地址可用的一个字段；没有匹配项则返回空字符串。"""
    for cookie in _saved_cookies(site):
        domain = str(cookie.get("domain", "")).lower().lstrip(".")
        if (cookie.get("name") == name and _site_host(site, domain)
                and _matches(cookie, SITE_URLS[site])):
            return str(cookie.get("value", ""))
    return ""
