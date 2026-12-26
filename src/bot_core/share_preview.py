"""社交平台链接解析器共用的小工具；本模块不注册 NoneBot 响应器。

只从消息的文字和 JSON 分享卡片中找链接。网络请求限制目标域名、跳转次数和
响应体大小，避免群消息里的任意网址让机器人访问本机或内网地址。

入口按流程排列：find_share 读取消息和卡片 → fetch_html 取受限网页 → page_metadata
提取元数据 → download_images 下载少量图片 → make_reply 组装 OneBot 消息。
链接分类规则、允许域名和 Cookie 由平台调用者传入；本层不决定作品是否需要登录。
除 setting 可能读取配置外，解析文本的函数不联网，只有 fetch_html/download_images 发请求。
"""

from collections import deque
from collections.abc import Iterator
import html
import json
import os
from dataclasses import dataclass
from typing import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
from nonebot import get_driver
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment

from src.bot_core.share_card import (
    SHARE_URL_RE as _URL_RE, TRAILING_PUNCT as _TRAILING, card_payload, dict_at, preview_strings as _strings,
)
from src.bot_core.browser_cookies import cookie_header
from src.bot_core.qq_segments import segment_data, segment_type


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class Share:
    """消息中识别到的链接和卡片摘要；kind/value 由平台分类器定义。"""
    url: str
    kind: str
    value: str
    card_title: str = ""
    card_description: str = ""
    card_image: str = ""


def setting(name: str, url: str | None = None) -> str:
    """Cookie 优先读浏览器登录态；其他配置先读系统环境变量。"""
    if name.upper().endswith("_COOKIE"):
        saved = cookie_header(name.upper(), url)
        if saved:
            return saved
    value = os.getenv(name.upper())
    if value:
        return value.strip()
    try:
        return str(getattr(get_driver().config, name.lower(), "") or "").strip()
    except Exception:
        return ""


def _card(seg) -> dict:
    """只解码 JSON 段。评论和收藏入口也会传入普通文字或图片段。"""
    if segment_type(seg) != "json":
        return {}
    data = segment_data(seg)
    return card_payload(data.get("data", data)) if data else {}


def message_values(message) -> str:
    """供去重与转 GIF 查找候选地址。普通段读取字段值，JSON 消息先解码。"""
    values = []
    for segment in message:
        data = _card(segment) if segment_type(segment) == "json" else segment_data(segment)
        if data:
            values.extend(_strings(data))
    return " ".join(values)


def _card_field(card: dict, *keys: str) -> str:
    meta = card.get("meta") or {}
    sections = [meta.get("detail_1"), meta.get("news"), card] if isinstance(meta, dict) else [card]
    for section in sections:
        if not isinstance(section, dict):
            continue
        for key in keys:
            value = section.get(key)
            if isinstance(value, str) and value.strip():
                return html.unescape(value.strip())
    return ""


def find_share(message, classify) -> Share | None:
    """按消息顺序找第一条平台链接，同时保留同一卡片里的简介。"""
    # classify(url) 应返回 (类型, 平台标识) 或空值；只分类，不在这里发请求。
    for seg in message:
        kind = segment_type(seg)
        if kind == "text":
            card = None
            text = (segment_data(seg) or {}).get("text", "")
            values = (text,) if isinstance(text, str) else _strings(text)
        elif kind == "json":
            card = _card(seg)
            values = _strings(card)
        else:
            continue
        for value in values:
            # 普通聊天跳过网址正则。要先还原卡片中的转义斜杠和 HTML 实体。
            if "&" in value:
                value = html.unescape(value)
            if "\\/" in value:
                value = value.replace("\\/", "/")
            if "://" not in value:
                continue
            for match in _URL_RE.finditer(value):
                url = match.group(0).rstrip(_TRAILING)
                try:
                    result = classify(url)
                except ValueError:
                    # 一条消息可能先有损坏的网址，再有正常分享；继续找后面的链接。
                    # 只容忍 URL 格式错误，其它异常仍交给调用者排查。
                    continue
                if result:
                    kind, identifier = result
                    return Share(
                        url, kind, identifier,
                        _card_field(card, "title") if card else "",
                        _card_field(card, "desc", "description", "summary") if card else "",
                        _card_field(card, "preview", "image", "cover") if card else "",
                    )
    return None


def allowed_url(url: str, hosts: set[str]) -> bool:
    """只允许明确的平台 HTTPS 域名；阻止重定向到任意目标。"""
    try:
        parsed = urlparse(url)
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in hosts
    except ValueError:
        return False


async def fetch_html(
    url: str, hosts: set[str], *, cookie: str | Callable[[str], str] = "", user_agent: str = "", proxy: str = "",
    host_suffixes: tuple[str, ...] = (),
) -> tuple[str, str]:
    """读取最多 2 MB 的页面，返回 (文本, 最终 URL)；最多四次请求。

    cookie 可以是固定字符串或按目标地址计算的函数。跨域跳转场景应传函数，
    每次跳转重新判断可发送的凭证；空结果会移除上一跳的 Cookie 请求头。
    """
    headers = {"User-Agent": user_agent or _USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
    async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False, proxy=proxy or None) as client:
        for _ in range(4):
            # 个别平台使用随机子域名落地页；只允许调用方明确列出的所属域。
            host = (urlparse(url).hostname or "").lower()
            approved = hosts | {host} if any(host.endswith("." + suffix) for suffix in host_suffixes) else hosts
            if not allowed_url(url, approved):
                raise ValueError("页面跳转到了不允许访问的地址")
            current_cookie = cookie(url) if callable(cookie) else cookie
            if current_cookie:
                headers["Cookie"] = current_cookie
            else:
                headers.pop("Cookie", None)
            async with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    url = urljoin(url, resp.headers.get("location") or "")
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"页面无法访问（HTTP {resp.status_code}）")
                chunks = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > 2_000_000:
                        raise ValueError("页面内容过大")
                    chunks.append(chunk)
                encoding = resp.encoding or "utf-8"
                return b"".join(chunks).decode(encoding, errors="replace"), url
    raise ValueError("页面跳转次数过多")


class _MetaParser(HTMLParser):
    """只收集 meta、title 和 JSON-LD 文本，不运行网页脚本。"""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.title_parts = []
        self._in_title = False
        self.json_ld = []
        self._in_json_ld = False
        self._json_parts = []
        self.has_video = False

    def handle_starttag(self, tag, attrs):
        attrs = {k.lower(): v for k, v in attrs if k and v}
        if tag == "video" or attrs.get("data-video-id") or "video-box" in attrs.get("class", "").split():
            self.has_video = True
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            content = attrs.get("content") or ""
            if key and content:
                self.meta.setdefault(key, content)
        elif tag == "title":
            self._in_title = True
        elif tag == "script" and attrs.get("type", "").lower() == "application/ld+json":
            self._in_json_ld = True
            self._json_parts = []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_json_ld:
            self._in_json_ld = False
            if self._json_parts:
                self.json_ld.append("".join(self._json_parts))

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        if self._in_json_ld:
            self._json_parts.append(data)


def _linked_data(blocks: list[str]) -> Iterator[dict]:
    """按网页顺序处理独立 JSON-LD 区块。每块内先同层再子层，兼容列表与 @graph。"""
    for raw in blocks:
        try:
            pending = deque([json.loads(raw)])
        except (ValueError, RecursionError):
            continue
        while pending:
            item = pending.popleft()
            if isinstance(item, list):
                pending.extend(item)
            elif isinstance(item, dict):
                if isinstance(item.get("@graph"), list):
                    pending.extend(item["@graph"])
                yield item


def _has_video(parser: _MetaParser) -> bool:
    meta = parser.meta
    fields = ("og:video", "og:video:url", "og:video:secure_url", "twitter:player")
    return bool(parser.has_video or any(meta.get(key) for key in fields)
                or meta.get("og:type", "").casefold().startswith("video"))


def page_metadata(document: str) -> dict:
    """优先取网页元信息。正文限 JSON-LD，每个字段保留首个有效值，视频标志检查全部节点。"""
    parser = _MetaParser()
    parser.feed(document)
    meta = parser.meta
    is_video = _has_video(parser)
    info = {
        "title": meta.get("og:title") or "".join(parser.title_parts).strip(),
        "description": meta.get("og:description") or meta.get("description") or "",
        "image": meta.get("og:image") or meta.get("twitter:image") or "",
        "author": meta.get("author") or meta.get("article:author") or "",
        "published": meta.get("article:published_time") or "",
        "body": "",
    }
    for item in _linked_data(parser.json_ld):
        kinds = item.get("@type")
        if kinds == "VideoObject" or isinstance(kinds, list) and "VideoObject" in kinds:
            is_video = True
        info["body"] = info["body"] or item.get("articleBody") or item.get("text") or ""
        info["author"] = info["author"] or dict_at(item, "author").get("name") or ""
        info["published"] = info["published"] or item.get("datePublished") or ""
    result = {k: html.unescape(v).strip() if isinstance(v, str) else "" for k, v in info.items()}
    result["is_video"] = bool(is_video)
    return result


class _TextParser(HTMLParser):
    """把 HTML 中的文字串起来，并在常见块标签处保留换行。"""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li"):
            self.parts.append("\n")


def plain_text(value: str) -> str:
    """把平台正文中的少量 HTML 标签去掉，保留换行。"""
    parser = _TextParser()
    parser.feed(value or "")
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)


async def download_images(urls: list[str], hosts: set[str], *, proxy: str = "") -> list[bytes]:
    """最多下载四张平台图片；任何一张失败都不影响文字回复。"""
    images = []
    if proxy and not proxy.startswith(("http://", "https://")):
        proxy = ""
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False, proxy=proxy or None) as client:
        # 图片只做有限的顺序下载，不跟随重定向；一个失败不会丢掉之前成功的图片。
        for url in urls[:4]:
            if not allowed_url(url, hosts):
                continue
            try:
                async with client.stream("GET", url, headers={"User-Agent": _USER_AGENT}) as resp:
                    if resp.status_code != 200 or not resp.headers.get("content-type", "").lower().startswith("image/"):
                        continue
                    content = bytearray()
                    async for chunk in resp.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > 4_000_000:
                            break
                    if content and len(content) <= 4_000_000:
                        images.append(bytes(content))
            except httpx.HTTPError:
                continue
    return images


def _reply_prefix(event) -> Message:
    message = Message()
    if isinstance(event, GroupMessageEvent):
        message += MessageSegment.reply(event.message_id)
    return message


def text_reply(event, text: str) -> Message:
    """构造文字简介。群聊引用原消息，私聊直接发文字。"""
    return _reply_prefix(event) + MessageSegment.text(text)


async def make_reply(event, text: str, images: list[bytes]) -> Message:
    """兼容图片在文字前面的组合回复。"""
    message = _reply_prefix(event)
    for image in images:
        message += MessageSegment.image(image)
    message += MessageSegment.text(text)
    return message
