"""识别同一作品的不同分享链接，仅用于去重，不作为网络请求的许可判断。"""

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

_X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_YOUTUBE_HOSTS = {"youtu.be", "youtube.com", "www.youtube.com", "m.youtube.com"}
_REPO_HOSTS = {"github.com", "www.github.com", "gitee.com", "www.gitee.com"}
_TRACKING = {"share_source", "share_medium", "spm_id_from", "from"}


def _youtube(host: str, path: str, query: dict) -> str:
    # v 参数只有在播放页有效；搜索、频道、播放列表携带 v 也不是单视频分享。
    vid = ""
    if host == "youtu.be":
        vid = path.lstrip("/")
    elif path == "/watch":
        vid = (query.get("v") or [""])[0]
    else:
        match = re.fullmatch(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})", path)
        if match:
            vid = match[1]
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return "youtube:" + vid
    return ""


def _bilibili(host: str, path: str) -> str:
    match = re.search(r"/(BV[A-Za-z0-9]+|av\d+)", path, re.I)
    if match:
        return "bilibili:" + match[1]
    match = re.fullmatch(r"/(?:opus/)?(\d+)", path)
    if match and (host == "t.bilibili.com" or path.startswith("/opus/")):
        return "bilibili:dynamic:" + match[1]
    return ""


def _path_id(platform: str, pattern: str, path: str) -> str:
    match = re.search(pattern + r"(?=/|$)", path)
    return f"{platform}:{match[1]}" if match else ""


def _domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _path_identity(host: str, path: str) -> str:
    """仅由域名和路径决定的作品编号，保留各平台对大小写的要求。"""
    if host in _X_HOSTS:
        return _path_id("x", r"/status/(\d+)", path)
    if host == "bilibili.com" or host.endswith(".bilibili.com"):
        return _bilibili(host, path)
    if host in _REPO_HOSTS:
        parts = path.strip("/").split("/")
        if len(parts) >= 2:
            repo = "/".join(parts[:2]).removesuffix(".git").lower()
            return host.removeprefix("www.") + ":" + repo
    if (_domain(host, "douyin.com") or _domain(host, "iesdouyin.com")):
        return _path_id("douyin", r"/(?:video|note)/(\d+)", path)
    if _domain(host, "xiaohongshu.com"):
        return _path_id("xiaohongshu", r"/(?:explore|item)/([a-fA-F0-9]+)", path).lower()
    if _domain(host, "pixiv.net"):
        return _path_id("pixiv", r"/artworks/(\d+)", path)
    if host == "kuaishou.com" or host.endswith((".kuaishou.com", ".m.chenzhongtech.com")):
        return _path_id("kuaishou", r"/(?:short-video|fw/photo|fw/long-video)/([A-Za-z0-9_-]+)", path)
    if _domain(host, "acfun.cn"):
        return _path_id("acfun", r"/v/ac(\d+)", path)
    return ""


def _work_identity(host: str, path: str, query: dict, fragment: str) -> str:
    """含查询参数或井号片段的站点需要单独识别。"""
    if host in _YOUTUBE_HOSTS:
        return _youtube(host, path, query)
    if _domain(host, "goofish.com") or host in {"2.taobao.com", "www.2.taobao.com"}:
        item = (query.get("itemId") or query.get("id") or query.get("item_id") or [""])[0]
        if item.isdigit():
            return "xianyu:" + item
    if _domain(host, "xiaoheihe.cn") and query.get("link_id"):
        return "xiaoheihe:" + query["link_id"][0]
    if host == "bbs.byr.cn":
        board_path = fragment.lstrip("!/") if fragment else path.strip("/")
        match = re.match(r"article/([A-Za-z0-9_]+)/([0-9]+)", board_path)
        if match:
            return "byr:" + match[1] + ":" + match[2]
    return _path_identity(host, path)


def canonical_url(url) -> str:
    """优先用作品编号去重。短链和无法确认身份的地址只去掉已知跟踪参数。"""
    try:
        parts = urlsplit(str(url))
        host = (parts.hostname or "").lower()
        path = parts.path.rstrip("/")
        query = parse_qs(parts.query)
    except ValueError:
        return str(url)[:2048]
    identity = _work_identity(host, path, query, parts.fragment)
    if identity:
        return identity

    # 保留内容参数及同名参数的先后顺序，例如知乎回答不能与问题混为一谈。
    retained = urlencode([
        (key, value)
        for key, values in sorted(query.items())
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING
        for value in values
    ])
    return urlunsplit(("https", host, path, retained, ""))
