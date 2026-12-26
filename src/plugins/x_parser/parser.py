"""X 帖子：按 ID 取内容，登录态优先于近期时间线。

主线：classify 识别帖子编号 → fetch_post 按可用来源取内容 → format_post 整理回复。
来源依次为可选官方接口、已有网页登录态的 GraphQL、本地 RSSHub 近期动态、QQ 分享卡片。
这里只解析群友分享的单帖，持续订阅推送由 twitter_monitor 负责。
"""

import html
import json
import re
import secrets
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlparse

import httpx

from src.bot_core.share_card import dict_at
from src.bot_core.share_preview import Share, plain_text, setting
from src.bot_core.shared_cache import TTLCache
from src.bot_core.x_login import twitter_auth_token
from src.bot_core.x_metadata import load_metadata
from src.proxy_access import first_available_proxy


_POST_RE = re.compile(r"^/([A-Za-z0-9_]{1,15}|i)/(?:web/)?status/(\d{10,25})(?:/|$)", re.I)
_IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)
_TWEET_OPERATION = "TweetResultByRestId"
_metadata = TTLCache(capacity=1, ttl=3600)


def classify(url: str):
    """只接 X / Twitter 的单条帖子链接；返回帖子数字 ID。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in {
        "x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"
    }:
        return None
    match = _POST_RE.match(parsed.path)
    return ("post", match.group(2)) if match else None


def _username(url: str) -> str:
    match = _POST_RE.match(urlparse(url).path)
    return match.group(1) if match and match.group(1).lower() != "i" else ""


def _format_time(value: str) -> str:
    try:
        if "T" in value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            dt = parsedate_to_datetime(value)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return ""


def _outbound_proxy() -> str:
    """官方接口、登录态 GraphQL 和配图下载共用可连通的出站代理。"""
    return first_available_proxy(setting("X_PROXY"))


async def _from_api(post_id: str, token: str, proxy: str) -> dict:
    """官方按 ID 查询：能读取旧帖，前提是凭证具有读取权限。"""
    async with httpx.AsyncClient(timeout=12, trust_env=False, proxy=proxy or None) as client:
        resp = await client.get(
            f"https://api.x.com/2/tweets/{post_id}",
            params={
                "tweet.fields": "created_at,author_id,attachments,referenced_tweets",
                "expansions": "author_id,attachments.media_keys",
                "media.fields": "type,url,preview_image_url",
                "user.fields": "name,username",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
    if resp.status_code != 200:
        raise ValueError(f"X 接口返回 HTTP {resp.status_code}")
    body = resp.json()
    post = body.get("data") or {}
    if not post.get("text"):
        raise ValueError("X 接口未返回帖子内容")
    users = (body.get("includes") or {}).get("users") or []
    author = next((u for u in users if u.get("id") == post.get("author_id")), {})
    media = (body.get("includes") or {}).get("media") or []
    images = [m.get("url") or m.get("preview_image_url") for m in media if m.get("type") in ("photo", "video")]
    return {
        "text": post["text"], "author": author.get("name") or "",
        "username": author.get("username") or "", "time": _format_time(post.get("created_at") or ""),
        "images": [u for u in images if isinstance(u, str)], "source": "api",
    }


def _unwrap_tweet(result: object) -> dict | None:
    """逐层展开可见性包装。循环、墓碑和没有正文的条目都视为不可用。"""
    seen = set()
    while isinstance(result, dict) and id(result) not in seen:
        seen.add(id(result))
        typename = result.get("__typename")
        if typename == "TweetWithVisibilityResults":
            result = result.get("tweet")
            continue
        if typename == "TweetTombstone" or result.get("tombstone"):
            return None
        if typename in (None, "Tweet") or result.get("legacy") or result.get("note_tweet"):
            return result
        return None
    return None


def _images_from_legacy(legacy: dict) -> list[str]:
    media = (
        dict_at(legacy, "extended_entities").get("media")
        or dict_at(legacy, "entities").get("media")
        or []
    )
    urls: list[str] = []
    for item in media if isinstance(media, list) else ():
        if not isinstance(item, dict):
            continue
        url = item.get("media_url_https") or item.get("media_url")
        if isinstance(url, str) and url.startswith("https://") and url not in urls:
            urls.append(url)
    return urls


def _tweet_author(result: dict) -> tuple[str, str]:
    user = dict_at(result, "core", "user_results", "result")
    core = dict_at(user, "core")
    legacy = dict_at(user, "legacy")
    return (
        str(core.get("name") or legacy.get("name") or ""),
        str(core.get("screen_name") or legacy.get("screen_name") or ""),
    )


def _tweet_images(legacy: dict) -> list[str]:
    nested = _unwrap_tweet(dict_at(legacy, "retweeted_status_result").get("result"))
    images = _images_from_legacy(legacy) + _images_from_legacy(dict_at(nested, "legacy"))
    return list(dict.fromkeys(images))


def _parse_tweet_result(body: dict) -> dict:
    """优先读长帖，兼容旧版正文、作者和被转发帖的图片。"""
    result = _unwrap_tweet(dict_at(body, "data", "tweetResult").get("result"))
    if result is None:
        raise ValueError("登录态未返回这条帖子")
    legacy = dict_at(result, "legacy")
    note = dict_at(result, "note_tweet", "note_tweet_results", "result")
    text = str(note.get("text") or "").strip()
    if not text:
        text = str(legacy.get("full_text") or legacy.get("text") or "").strip()
    if not text:
        raise ValueError("登录态未返回帖子内容")
    author, username = _tweet_author(result)
    return {
        "text": text, "author": author, "username": username,
        "time": _format_time(str(legacy.get("created_at") or "")),
        "images": _tweet_images(legacy), "source": "login",
    }


async def _graphql_metadata(client: httpx.AsyncClient) -> dict:
    """缓存一小时，避免每条分享都下载接口元数据。"""
    return await load_metadata(
        client, _metadata, error=ValueError,
        unavailable="无法读取 X 登录态接口参数",
        invalid="X 登录态接口参数格式不兼容",
        missing_auth="X 登录态接口缺少公开的客户端认证参数",
    )


async def _from_login(post_id: str, proxy: str) -> dict:
    """用 RSSHub / 浏览器保存的网页登录态按帖子 ID 读取，不依赖近期时间线。"""
    token = twitter_auth_token()
    if not token:
        raise ValueError("未找到 X 登录态")
    if not re.fullmatch(r"\d{10,25}", post_id):
        raise ValueError("帖子编号无效")
    kwargs: dict = {"timeout": 20, "trust_env": False, "follow_redirects": False}
    if proxy:
        kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**kwargs) as client:
        metadata = await _graphql_metadata(client)
        spec = (metadata.get("graphql") or {}).get(_TWEET_OPERATION) or {}
        query_id = spec.get("queryId", "")
        if not isinstance(query_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", query_id):
            raise ValueError("X 登录态接口编号不可用")
        csrf = secrets.token_hex(16)
        client.cookies.set("auth_token", token, domain=".x.com", path="/")
        client.cookies.set("ct0", csrf, domain=".x.com", path="/")
        await client.get("https://x.com", follow_redirects=True)
        csrf = next((cookie.value for cookie in client.cookies.jar if cookie.name == "ct0"), csrf)
        headers = {
            "authorization": metadata["header"]["authorization"],
            "x-csrf-token": csrf,
            "x-twitter-auth-type": "OAuth2Session",
            "x-twitter-active-user": "yes",
            "content-type": "application/json",
            "referer": "https://x.com/",
            "user-agent": "Mozilla/5.0",
        }
        url = f"https://x.com/i/api/graphql/{query_id}/{_TWEET_OPERATION}"
        response = await client.get(
            url,
            headers=headers,
            params={
                "variables": json.dumps({
                    "tweetId": post_id,
                    "withCommunity": False,
                    "includePromotedContent": False,
                    "withVoice": False,
                }),
                "features": json.dumps(spec.get("features") or {}),
            },
        )
    if response.status_code in {401, 403}:
        raise ValueError("X 登录态被拒绝，请更新 Cookie")
    if response.status_code == 429:
        raise ValueError("X 登录态已限流")
    if response.status_code != 200:
        raise ValueError(f"X 登录态返回 HTTP {response.status_code}")
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("X 登录态返回了不兼容的数据")
    errors = body.get("errors")
    if errors:
        codes = {item.get("code") for item in errors if isinstance(item, dict)} if isinstance(errors, list) else set()
        if codes & {32, 89, 215}:
            raise ValueError("X 登录态失效，请更新 Cookie")
        if 88 in codes:
            raise ValueError("X 登录态已限流")
        raise ValueError("X 登录态返回错误")
    return _parse_tweet_result(body)


async def _from_rsshub(username: str, post_id: str) -> dict:
    """只查作者近期动态；RSSHub 中没有的旧帖会正常报告未找到。"""
    base = setting("X_RSSHUB_BASE") or "http://127.0.0.1:1200"
    if not re.fullmatch(r"https?://[^/]+", base.rstrip("/")):
        raise ValueError("X_RSSHUB_BASE 地址无效")
    url = f"{base.rstrip('/')}/twitter/user/{quote(username)}"
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        resp = await client.get(url)
    if resp.status_code != 200:
        raise ValueError(f"RSSHub 返回 HTTP {resp.status_code}")
    body = resp.json()
    for item in body.get("item") or []:
        if not isinstance(item, dict) or not re.search(rf"/status/{re.escape(post_id)}(?:\D|$)", item.get("link") or ""):
            continue
        desc = html.unescape(item.get("description") or "")
        images = [html.unescape(u) for u in _IMG_RE.findall(desc)]
        return {
            "text": (item.get("title") or plain_text(desc)).strip(),
            "author": item.get("author") or "", "username": username,
            "time": _format_time(item.get("pubDate") or ""), "images": images,
            "source": "rsshub",
        }
    raise ValueError("近期动态中没有这条帖子")


async def fetch_post(share: Share) -> dict:
    """按可用数据源取内容；最后才使用 QQ 分享卡片里的文字。"""
    post_id = share.value
    username = _username(share.url)
    token = setting("X_BEARER_TOKEN")
    proxy = _outbound_proxy()
    if token:
        try:
            return await _from_api(post_id, token, proxy)
        except (httpx.HTTPError, ValueError):
            pass
    try:
        return await _from_login(post_id, proxy)
    except (httpx.HTTPError, ValueError):
        pass
    if username:
        try:
            return await _from_rsshub(username, post_id)
        except (httpx.HTTPError, ValueError):
            pass
    card_text = share.card_description.strip()
    if card_text and card_text not in {"X", "Twitter", "点击查看"}:
        return {"text": card_text, "author": "", "username": username, "time": "", "images": [share.card_image] if share.card_image else [], "source": "card"}
    raise ValueError("暂时无法取得这条 X 帖子；它可能不在近期动态中，或需要登录后查看")


def format_post(share: Share, data: dict) -> str:
    """群里展示作者、正文、时间和原链接。"""
    author = data.get("author") or data.get("username") or "未知"
    lines = ["【X 帖子】", f"作者：{author}"]
    if data.get("time"):
        lines.append(f"发布：{data['time']}")
    text = (data.get("text") or "").strip()
    if len(text) > 1500:
        text = text[:1500] + "…（内容较长，请打开原链接）"
    if data.get("source") == "card":
        lines.append("分享卡片提供的简介：")
    lines.extend([text, share.url])
    return "\n".join(line for line in lines if line)
