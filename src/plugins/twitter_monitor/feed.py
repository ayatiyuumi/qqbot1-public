"""twitter_monitor 的 RSS / Atom / JSON 解析与拉取。

把 RSSHub 返回的内容（XML 或 JSON 两种都行）解析成统一的推文字典列表，
供后台轮询 / 测试命令使用。

解析结果统一包含正文、作者、图片、发布时间和 status_id。
status_id 是推文数字编号，用来比较新旧；此模块只拉取和解析，不修改
订阅位置。是否带图才发送的规则在 handlers，实际发送在 forward。
"""

# re：正则，用来抠图片、提纯 HTML、识别推文ID
import re
# html.unescape：把 RSS 里的 HTML 实体（&amp; 等）还原成普通字符
from html import unescape as _html_unescape
# email.utils.parsedate_to_datetime：解析 RFC822 风格的时间（RSS 的 pubDate 常用）
from email.utils import parsedate_to_datetime
from datetime import datetime
# xml.etree：标准库的 XML 解析器，用来解析 RSS / Atom
import xml.etree.ElementTree as ET
# urljoin：把 RSS 里的相对图片地址拼成完整 URL
from urllib.parse import urljoin

# httpx：发 HTTP 请求（拉 RSS）
import httpx

from nonebot.log import logger

from . import config


# RSSHub 的 JSON 偶尔会带半个 UTF-16 字符，例如特殊字母被上游截断后剩下 \ud835。
# Python 能把它读进字符串，但保存为 UTF-8 或发送给 QQ 时会报编码错误。
def _normalize_unicode(text: str) -> str:
    """保留正常文字；合并完整代理对，把不完整代理字符换成替代符号。"""
    if not re.search(r"[\ud800-\udfff]", text):
        return text
    # surrogatepass 先保留原始 UTF-16 单元；解码时完整的一对恢复成一个字符，
    # 只有无法配对的单元变成 U+FFFD（�）。正常中文、emoji 和特殊字母不会丢失。
    return text.encode("utf-16-le", errors="surrogatepass").decode(
        "utf-16-le", errors="replace"
    )


# XML 小工具

def _local(tag: str) -> str:
    """去掉 XML 标签里的命名空间，只留标签名。

    例如 "{http://www.w3.org/2005/Atom}entry" -> "entry"。
    """
    return tag.split("}")[-1] if "}" in tag else tag


def _child_text(elem, *names) -> str:
    """取 elem 的直接子元素里，第一个「标签名在 names 里」的文本。"""
    if elem is None:
        return ""
    for child in elem:
        if _local(child.tag) in names:
            return (child.text or "").strip()
    return ""


def _desc_html(elem, is_atom: bool) -> str:
    """取出条目里的「正文 HTML」（推文正文 + 图片都藏在这里面）。"""
    if is_atom:
        # Atom：优先 <content>，其次 <summary>
        for child in elem:
            if _local(child.tag) == "content":
                return child.text or ""
        for child in elem:
            if _local(child.tag) == "summary":
                return child.text or ""
        return ""

    # RSS：优先 <description>，其次 <content:encoded>（标签名是 encoded）
    for child in elem:
        if _local(child.tag) == "description":
            return child.text or ""
    for child in elem:
        if _local(child.tag) == "encoded":
            return child.text or ""
    return ""


def _item_link(elem, is_atom: bool) -> str:
    """取出条目的链接。"""
    # Atom：<link href="..."/>
    if is_atom:
        for child in elem:
            if _local(child.tag) == "link":
                href = child.get("href")
                if href:
                    return href.strip()
        return ""
    # RSS：<link>文本</link>
    return _child_text(elem, "link")


def _item_author(elem, is_atom: bool) -> str:
    """取出条目作者（昵称）。"""
    author = _child_text(elem, "author")
    if author:
        return author
    # Atom：<author><name>...</name></author>
    for child in elem:
        if _local(child.tag) == "author":
            name = _child_text(child, "name")
            if name:
                return name
    return ""


# HTML 提纯 / 图片提取

_IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>", re.S)


def _extract_images(html_text, base_url: str) -> list:
    """从正文 HTML 里把所有 <img src="..."> 抠出来，去重后返回。

    同时处理三类地址：绝对地址、//开头的协议相对地址、/开头的相对地址。
    """
    urls = []
    for m in _IMG_RE.finditer(html_text or ""):
        src = _normalize_unicode(_html_unescape(m.group(1))).strip()
        if not src:
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = urljoin(base_url, src)
        if src not in urls:
            urls.append(src)
    return urls


def _html_to_text(html_text) -> str:
    """把正文 HTML 转成纯文字。

    步骤：<br>/<p> 先换成换行 -> 删掉所有其它标签 -> 还原 HTML 实体 -> 压缩空行。
    """
    if not html_text:
        return ""
    s = html_text
    # <br>、<br/>、<p>、</p> 都当「换行」
    s = re.sub(r"<(?:br\s*/?|/?p)[^>]*>", "\n", s, flags=re.IGNORECASE)
    # 删掉剩余所有标签
    s = _TAG_RE.sub("", s)
    # 还原 &amp; &#39; 等实体
    s = _html_unescape(s)
    # 每行去掉首尾空白，去掉空行
    lines = [ln.strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _status_id(item: dict):
    """从一条推文里取出「数字推文ID」，取不到返回 None。

    优先从链接里的 /status/123456 取（RSS 和 Atom 通用，最可靠）；
    其次看 guid 是不是纯数字。
    """
    link = item.get("link") or ""
    m = re.search(r"/status(?:es)?/(\d+)", link, re.IGNORECASE)
    if m:
        return m.group(1)

    guid = (item.get("guid") or "").strip()
    m = re.match(r"^(\d{10,})$", guid)
    if m:
        return m.group(1)
    return None


def _parse_time(text: str):
    """把 RSS / Atom 里的时间字符串解析成 datetime，失败返回 None。"""
    if not text:
        return None
    t = text.strip()
    # RFC822（RSS 的 pubDate 常用）："Wed, 25 Jun 2025 10:00:00 GMT"
    try:
        return parsedate_to_datetime(t)
    except (TypeError, ValueError):
        pass
    # ISO 8601（Atom 的 published 常用）："2025-06-25T10:00:00Z"
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        pass
    return None


# 条目解析（XML / JSON）

def _feed_item(*, guid, link, title, description, author, published, base_url, prefer_title) -> dict:
    """先修复代理字符，再生成统一的条目。XML 优先正文，RSSHub 包模式优先标题。"""
    title = _normalize_unicode(title)
    html = _normalize_unicode(_html_unescape(description or ""))
    if prefer_title:
        title = title.strip()
        text = title or _html_to_text(html)
    else:
        text = _html_to_text(html) or title
    item = {
        "guid": _normalize_unicode(guid),
        "link": _normalize_unicode(link),
        "title": title,
        "text": text,
        "author": _normalize_unicode(author),
        "images": _extract_images(html, base_url),
        "published": _parse_time(published),
    }
    item["status_id"] = _status_id(item)
    return item


def _parse_item(elem, is_atom: bool, base_url: str) -> dict:
    """处理 RSS 的 item 和 Atom 的 entry。"""
    return _feed_item(
        guid=_child_text(elem, "guid", "id"), link=_item_link(elem, is_atom),
        title=_child_text(elem, "title"), description=_desc_html(elem, is_atom),
        author=_item_author(elem, is_atom),
        published=_child_text(elem, "pubDate", "published", "updated", "date"),
        base_url=base_url, prefer_title=False,
    )


def _parse_json_feed(data: dict) -> list:
    """RSSHub 包模式使用单数 item 字段。异常条目不能阻断其余推文的解析。"""
    items = data.get("item") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        author = item.get("author")
        if isinstance(author, list):
            author = author[0] if author else None
        if isinstance(author, dict):
            author = author.get("name")
        fields = {key: value for key, value in item.items() if isinstance(value, str)}
        link = _normalize_unicode(fields.get("link", ""))
        result.append(_feed_item(
            guid=fields.get("guid", ""), link=link, title=fields.get("title", ""),
            description=fields.get("description", ""), author=author if isinstance(author, str) else "",
            published=fields.get("pubDate"), base_url=link, prefer_title=True,
        ))
    return result


def _parse_feed(xml_text: str, base_url: str) -> list:
    """解析 RSS / Atom 文本，返回推文字典列表。

    自动识别格式：根节点是 <feed> 就当 Atom，否则当 RSS（先找 <channel> 再找 <item>）。
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"XML 解析失败：{exc}") from exc

    is_atom = _local(root.tag) == "feed"

    if is_atom:
        items = [c for c in root if _local(c.tag) == "entry"]
    else:
        # RSS：<rss> 下面有 <channel>，<channel> 下面才是 <item>
        channel = None
        for c in root:
            if _local(c.tag) == "channel":
                channel = c
                break
        if channel is None:
            channel = root
        items = [c for c in channel if _local(c.tag) == "item"]

    return [_parse_item(it, is_atom, base_url) for it in items]


# 拉取 RSS


def _http_error_detail(resp: httpx.Response) -> str:
    """从 RSSHub 的错误 JSON 里取出可读原因，方便日志不要只剩 ValueError。"""
    try:
        text = (resp.text or "").lstrip()
        if not text.startswith("{"):
            return ""
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        message = err.get("message") if isinstance(err, dict) else err
        if isinstance(message, str) and message.strip():
            message = message.strip()
            if message.lower() == "user is age-restricted":
                return (
                    "：该账号有年龄限制，当前 RSSHub 的 Twitter 登录凭证看不到。"
                    "请在那个 X 账号里确认年龄，并打开敏感内容显示"
                )
            if message.lower() in {"rate exceeded", "rate limit exceeded", "too many requests"}:
                return "：Rate exceeded（请求过于频繁）"
    except Exception:
        return ""
    return ""


def error_summary(exc: Exception) -> str:
    """只保留可以公开的错误类别和状态码，避免暴露订阅链接、响应正文或凭据。"""
    detail = str(exc)
    if "年龄限制" in detail:
        return "该账号有年龄限制，当前 RSSHub 登录凭证无法读取"
    if isinstance(exc, httpx.TimeoutException):
        return "RSS 请求超时"
    if "Rate exceeded" in detail or "HTTP 429" in detail:
        return "RSS 服务已限流"
    if match := re.search(r"\bHTTP ([1-5][0-9]{2})\b", detail):
        return f"RSS 服务返回 HTTP {match[1]}"
    if isinstance(exc, ValueError):
        return "RSS 内容无法解析"
    return "RSS 服务暂时不可用"


# url 来自订阅配置，可能含有凭据。给用户的报错只展示 error_summary 返回的类别。
async def _fetch_feed(url: str) -> list:
    """请求 RSS 地址并解析，返回推文字典列表。

    自动识别返回内容是 XML（RSS/Atom）还是 JSON（RSSHub 包模式）：
    - 以 { 开头 → 当 JSON 解析
    - 否则 → 当 XML 解析
    """
    async with httpx.AsyncClient(
        timeout=config._TIMEOUT,
        follow_redirects=True,
        headers=config._HEADERS,
        trust_env=False,
    ) as client:
        resp = await client.get(url)

    if resp.status_code != 200:
        raise ValueError(f"请求 RSS 失败（HTTP {resp.status_code}）{_http_error_detail(resp)}")

    text = resp.text.lstrip()
    if text.startswith("{"):
        try:
            data = resp.json()
        except ValueError as exc:
            raise ValueError(f"JSON 解析失败：{exc}") from exc
        items = _parse_json_feed(data)
    else:
        items = _parse_feed(resp.text, str(resp.url))

    if config._DEBUG:
        logger.info(f"[twitter-debug] 解析出 {len(items)} 条")
    return items
