"""从 QQ 消息卡片和公开网页中提取视频简介。

这里只处理简介文本。卡片和网页结构可能改版，所以先取明确的描述字段；
取不到时返回空值，由响应器给出简短提示，不用标题冒充简介。

主线：find_share 识别链接或 QQ 卡片 → fetch_public_description 读公开简介 → format_reply 生成文字。
页面元信息和卡片摘要分别提取，先去掉引导语，再决定是否确实取得作品简介。
解析结果没有视频文件；这里只补文字简介，不负责视频下载或 GIF 转换。
"""

import html
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from src.bot_core.share_card import (
    SHARE_URL_RE as _URL_RE, TRAILING_PUNCT as _TRAILING, preview_strings as _strings,
)

from . import config


@dataclass(frozen=True)
class Share:
    platform: str  # "qq" 或 "wechat"
    url: str
    card_description: str = ""


def _card_payload(value):
    """OneBot 的 json 段通常把整个卡片 JSON 放在 data.data 字符串中。"""
    if isinstance(value, dict) and isinstance(value.get("data"), str):
        value = value["data"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def _urls(text: str):
    """取出可识别的 URL；兼容 JSON 字符串中的转义斜杠。"""
    text = html.unescape(text).replace("\\/", "/")
    for match in _URL_RE.finditer(text):
        yield match.group(0).rstrip(_TRAILING)


def platform_for_url(url: str) -> str:
    """只识别明确的作品分享入口，不把任意 qq.com/weixin.qq.com 都当视频。"""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.lower()
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https"):
        return ""
    if host in ("weixin.qq.com", "mp.weixin.qq.com") and path.startswith("/sph/"):
        return "wechat"
    if host == "s.xsj.qq.com" and path.strip("/"):
        return "qq"
    if host in ("xsj.qq.com", "www.xsj.qq.com") and path.startswith("/video"):
        return "qq"
    if host == "h5.qzone.qq.com" and path == "/v2/wezone/jump":
        return "qq"
    # 部分 QQ 卡片在短链外再包一层 Qzone 跳转。只检查其指定跳转参数。
    if host == "qzs.qzone.qq.com" and path.endswith("/jumpqq.html"):
        nested = parse_qs(parsed.query).get("url", [""])[0]
        if "h5.qzone.qq.com/v2/wezone/jump" in nested:
            return "qq"
    return ""


def _clean_description(value: str) -> str:
    """去掉卡片常见的引导语；保留实际作品文案。"""
    if not isinstance(value, str):
        return ""
    value = html.unescape(value).replace("\\n", "\n").strip()
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    if not value or len(value) > 20_000:
        return ""
    if _URL_RE.fullmatch(value) or re.fullmatch(r"(?:点击|点开|打开|复制).{0,20}(?:查看|观看|链接|视频|作品).*", value):
        return ""
    if value in {"微信视频号", "视频号", "QQ短视频", "QQ小世界", "小世界", "视频", "短视频"}:
        return ""
    if re.fullmatch(r"(?:〖QQ短视频〗)?.{1,60}的(?:作品|主页|直播间)", value):
        return ""
    return value


def _card_description(card: dict) -> str:
    """只读描述字段，不读 title，避免把分享标题误当作品简介。"""
    meta = card.get("meta") or {}
    if not isinstance(meta, dict):
        return ""
    for section in (meta.get("detail_1"), meta.get("news"), meta.get("video"), card):
        if not isinstance(section, dict):
            continue
        for key in ("desc", "description", "summary", "content"):
            desc = _clean_description(section.get(key))
            if desc:
                return desc
    return ""


def find_share(message) -> Share | None:
    """按消息原顺序找第一条支持的分享，优先保留同一卡片里的简介。"""
    for seg in message:
        if seg.type == "json":
            card = _card_payload(seg.data)
            meta = card.get("meta") or {}
            detail = (meta.get("detail_1") or {}) if isinstance(meta, dict) else {}
            title = detail.get("title", "") if isinstance(detail, dict) else ""
            if isinstance(title, str) and re.search(r"(?:的主页|直播间)", title):
                continue
            # 卡片结构可能不同，链接字段可位于 meta.detail_1 / meta.news 等位置。
            for value in _strings(card):
                for url in _urls(value):
                    platform = platform_for_url(url)
                    if platform:
                        return Share(platform, url, _card_description(card))
        elif seg.type == "text":
            text = seg.data.get("text", "")
            if re.search(r"(?:的主页|直播间)", text):
                continue
            for url in _urls(text):
                platform = platform_for_url(url)
                if platform:
                    return Share(platform, url)
    return None


class _DescriptionHTML(HTMLParser):
    """读取页面 meta description 与 JSON-LD；不抓播放器或媒体地址。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self._in_json_ld = False
        self._json_ld_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs):
        attrs = {key.lower(): value for key, value in attrs if key and value}
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            content = attrs.get("content") or ""
            if key in ("og:description", "twitter:description", "description") and content:
                self.meta.setdefault(key, content)
        elif tag == "script" and attrs.get("type", "").lower() == "application/ld+json":
            self._in_json_ld = True
            self._json_ld_parts = []

    def handle_data(self, data: str):
        if self._in_json_ld:
            self._json_ld_parts.append(data)

    def handle_endtag(self, tag: str):
        if tag == "script":
            if self._in_json_ld:
                self.json_ld.append("".join(self._json_ld_parts))
            self._in_json_ld = False


def description_from_html(page: str) -> str:
    """网页公开元数据比分享卡片更可能含完整文案，因此优先取它。"""
    parser = _DescriptionHTML()
    parser.feed(page)
    for raw in parser.json_ld:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if isinstance(node, dict):
                desc = _clean_description(node.get("description"))
                if desc:
                    return desc
    for key in ("og:description", "twitter:description", "description"):
        desc = _clean_description(parser.meta.get(key))
        if desc:
            return desc
    return ""


def _allowed_fetch_url(url: str) -> bool:
    """限制跳转目标，避免群消息里的分享链接触发对任意地址的请求。"""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return parsed.scheme == "https" and (
        host == "qq.com" or host.endswith(".qq.com")
        or host == "weixin.com" or host.endswith(".weixin.com")
    )


async def fetch_public_description(url: str) -> str:
    """只读取有限大小的公开 HTML；登录页或无法访问时返回空简介。"""
    async with httpx.AsyncClient(timeout=config.REQUEST_TIMEOUT, headers=config.HEADERS) as client:
        current = url
        for _ in range(config.MAX_REDIRECTS + 1):
            if not _allowed_fetch_url(current):
                return ""
            async with client.stream("GET", current, follow_redirects=False) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        return ""
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    return ""
                if "text/html" not in response.headers.get("content-type", "").lower():
                    return ""
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > config.MAX_HTML_BYTES:
                        return ""
                try:
                    page = raw.decode(response.encoding or "utf-8", errors="replace")
                except LookupError:
                    page = raw.decode("utf-8", errors="replace")
                return description_from_html(page)
    return ""


def format_reply(description: str) -> str:
    description = _clean_description(description)
    if not description:
        return "暂时无法获取这条视频的简介。"
    if len(description) > config.MAX_REPLY_CHARS:
        description = description[: config.MAX_REPLY_CHARS].rstrip() + "…"
    return f"视频简介：\n{description}"
