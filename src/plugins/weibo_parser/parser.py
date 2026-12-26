"""微博单条内容：尝试公开移动端详情，失败时使用 QQ 分享卡片。

主线：classify 识别短ID或数字ID → fetch_post 取得内容 → format_post 组织文字。
短ID转换、官方/移动端接口和页面回退分开实现；转发内容保留原作者信息。
需要登录或接口失败时可以降级到已有公开摘要，不把验证页面当作微博正文。
"""

import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from src.bot_core.share_card import dict_at
from src.bot_core.share_preview import Share, fetch_html, page_metadata, plain_text, setting

from src.bot_core import content_summary

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND

# AI 总结开关（无独立 config.py，常量放这里）
ENABLE_AI_SUMMARY = True
SUMMARY_MODEL_COMMAND = DEFAULT_MODEL_COMMAND


_BASE62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MOBILE_RE = re.compile(r"^/(?:status|detail)/(\d{8,25}|[0-9A-Za-z]{6,16})(?:/|$)", re.I)
_DESKTOP_RE = re.compile(r"^/(?:\d{4,20}|u/\d{4,20})/([0-9A-Za-z]{6,25})(?:/|$)", re.I)
_IMAGE_HOSTS = {f"wx{i}.sinaimg.cn" for i in range(1, 5)} | {f"tvax{i}.sinaimg.cn" for i in range(1, 5)}


def classify(url: str):
    """只认单条微博，不把作者主页当成帖子。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in {
        "weibo.com", "www.weibo.com", "m.weibo.cn", "weibo.cn"
    }:
        return None
    if host == "m.weibo.cn":
        match = _MOBILE_RE.match(parsed.path)
    else:
        match = _DESKTOP_RE.match(parsed.path)
    return ("post", match.group(1)) if match else None


def _bid_to_id(bid: str) -> str:
    """网页版短 ID 按七位一组从 62 进制转为微博数字 ID。"""
    if bid.isdigit():
        return bid
    parts = []
    while bid:
        chunk, bid = bid[-4:], bid[:-4]
        value = 0
        for char in chunk:
            value = value * 62 + _BASE62.index(char)
        parts.append(str(value).zfill(7) if bid else str(value))
    return "".join(reversed(parts))


def _time(value: str) -> str:
    if not value:
        return ""
    try:
        dt = parsedate_to_datetime(value)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return ""


def _image_url(pic: dict) -> str:
    for key in ("large", "original", "url"):
        value = pic.get(key)
        if isinstance(value, dict) and value.get("url"):
            return value["url"]
        if isinstance(value, str):
            return value
    return ""


def _post_parts(data: dict) -> tuple[str, str, list[str]]:
    """原微博和被转发微博沿用同一套正文和图片提取顺序。"""
    text = plain_text(data.get("text_raw") or data.get("text") or "")
    pictures = data.get("pics")
    images = []
    if isinstance(pictures, list):
        images = [_image_url(pic) for pic in pictures if isinstance(pic, dict)]
    return text, _post_body(data, text), [url for url in images if url]


def _from_json(data: dict) -> dict:
    """移动端详情 JSON 转成回复所需的统一字段。"""
    text, article_body, images = _post_parts(data)
    retweet = dict_at(data, "retweeted_status")
    is_video = _contains_video(data)
    if retweet:
        is_video = is_video or _contains_video(retweet)
        original, original_body, original_images = _post_parts(retweet)
        if len(original_body) > len(article_body):
            article_body = original_body
        if original:
            original_user = dict_at(retweet, "user").get("screen_name") or "原作者"
            text += f"\n\n转发自 @{original_user}：{original}"
        images.extend(original_images)
    return {
        "text": text, "article_body": "" if is_video else article_body, "is_video": is_video,
        "author": dict_at(data, "user").get("screen_name") or "",
        "time": _time(data.get("created_at") or ""),
        "images": images, "source": "api",
        "long": bool(data.get("isLongText") and not data.get("longTextContent")),
    }


def _contains_video(data: dict) -> bool:
    page = dict_at(data, "page_info")
    media = dict_at(page, "media_info")
    return bool(data.get("is_video") or data.get("type") == "video"
                or page.get("type") == "video" or page.get("object_type") == "video"
                or media.get("stream_url") or media.get("stream_url_hd") or data.get("video"))


def _post_body(data: dict, preview: str) -> str:
    """长微博只在拿到接口的全文时参与摘要。"""
    expanded = data.get("longTextContent")
    if isinstance(expanded, dict):
        expanded = expanded.get("longTextContent") or expanded.get("text_raw") or expanded.get("text")
    body = plain_text(expanded) if isinstance(expanded, str) else ""
    return body or ("" if data.get("isLongText") else preview)


async def _from_mobile(post_id: str) -> dict:
    """微博移动端详情接口；游客验证时会返回网页而不是 JSON。"""
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://m.weibo.cn/", "Accept": "application/json"}
    cookie = setting("WEIBO_COOKIE", "https://m.weibo.cn/statuses/show")
    if cookie:
        headers["Cookie"] = cookie
    async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False) as client:
        resp = await client.get("https://m.weibo.cn/statuses/show", params={"id": post_id}, headers=headers)
    if resp.status_code != 200 or "json" not in resp.headers.get("content-type", "").lower():
        raise ValueError("微博详情接口需要验证")
    body = resp.json()
    if body.get("ok") != 1 or not isinstance(body.get("data"), dict):
        raise ValueError("微博详情接口未返回内容")
    data = _from_json(body["data"])
    if not data["text"]:
        raise ValueError("微博正文为空")
    return data


async def _from_official(post_id: str, app_key: str, access_token: str) -> dict:
    """持有微博开放平台凭证时，直接按微博数字 ID 查询。"""
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        resp = await client.get(
            "https://api.weibo.com/2/statuses/show.json",
            params={"id": post_id, "source": app_key, "access_token": access_token},
        )
    if resp.status_code != 200:
        raise ValueError(f"微博开放接口返回 HTTP {resp.status_code}")
    data = _from_json(resp.json())
    if not data["text"]:
        raise ValueError("微博开放接口未返回正文")
    data["source"] = "official"
    return data


async def fetch_post(share: Share) -> dict:
    """公开接口、网页元数据、QQ 卡片逐级降级；不把登录页当正文。"""
    post_id = _bid_to_id(share.value)
    app_key = setting("WEIBO_APP_KEY")
    access_token = setting("WEIBO_ACCESS_TOKEN")
    if app_key and access_token:
        try:
            return await _from_official(post_id, app_key, access_token)
        except (httpx.HTTPError, ValueError):
            pass
    try:
        return await _from_mobile(post_id)
    except (httpx.HTTPError, ValueError):
        pass
    try:
        document, _ = await fetch_html(
            share.url.replace("http://", "https://", 1),
            {"weibo.com", "www.weibo.com", "m.weibo.cn", "weibo.cn"},
            cookie=lambda url: setting("WEIBO_COOKIE", url),
        )
        meta = page_metadata(document)
        title = meta["title"]
        if title and not re.search(r"登录|注册|游客验证", title):
            text = meta["body"] or meta["description"]
            if text:
                return {
                    "text": plain_text(text), "article_body": "" if meta.get("is_video") else plain_text(meta["body"]),
                    "is_video": bool(meta.get("is_video")),
                    "author": meta["author"], "time": _time(meta["published"]),
                    "images": [meta["image"]] if meta["image"] else [], "source": "page", "long": False,
                }
    except (httpx.HTTPError, ValueError):
        pass
    card_text = share.card_description.strip()
    if card_text and card_text not in {"微博", "点击查看", "打开微博"}:
        return {"text": card_text, "author": "", "time": "", "images": [share.card_image] if share.card_image else [], "source": "card", "long": False}
    raise ValueError("暂时无法取得这条微博；页面可能需要登录或已删除")


def format_post(share: Share, data: dict) -> str:
    """把已有微博字段整理成有限长度的预览，说明卡片来源并附原链接。"""
    lines = ["【微博】"]
    if data.get("author"):
        lines.append(f"作者：{data['author']}")
    if data.get("time"):
        lines.append(f"发布：{data['time']}")
    if data.get("source") == "card":
        lines.append("分享卡片提供的简介：")
    text = data.get("text") or ""
    if len(text) > 1500:
        text = text[:1500] + "…（内容较长，请打开原链接）"
    lines.append(text)
    if data.get("long"):
        lines.append("这是一条长微博，更多内容请打开原链接。")
    ai_line = content_summary.format_ai_summary_line(None if _contains_video(data) else data.get("ai_summary"))
    if ai_line:
        lines.append(ai_line)
    lines.append(share.url)
    return "\n".join(lines)
