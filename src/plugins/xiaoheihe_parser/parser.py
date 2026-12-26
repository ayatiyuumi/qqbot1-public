"""xiaoheihe_parser 的链接识别与内容解析。

集中放：从消息里收集文本/卡片链接、把链接归类、调小黑盒接口拿帖子详情、
解析正文文字与图片、格式化输出、下载图片，以及合并转发发送。

本插件的阅读主线：帖子分享/卡片 → 识别帖子编号 → 带签名请求 → 清理正文与图片 → 信息卡片及合并转发。
文件按链接识别、网络抓取、字段整理、消息格式分段；先从 _fetch 开头的主请求函数追调用即可。
下划线开头的函数是插件内部助手函数，不能仅凭名字认为它会自动执行。
"""

# json：把帖子正文里的 JSON 字符串解析成 Python 列表
import json
# html：反转义 HTML 实体
import html
import re

# httpx：发 HTTP 请求（调小黑盒接口、下载图片、跟随重定向）
import httpx
from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from src.bot_core import content_summary
from src.bot_core.qq_outbound import send_article_forward
from src.bot_core.share_card import (
    card_urls, dict_at, format_count, format_publish_time as _fmt_time,
    message_card_urls, strings_in as _strings_in,
)

from . import config
from .signing import RequestSigner


# 全局唯一的签名器实例（线程安全：每次调用都生成新的时间戳和随机 nonce）
_SIGNER = RequestSigner()


# 收集文字和分享卡片中的内容

def _iter_text_values(event: MessageEvent):
    """遍历整条消息里 text / json 片段，把里面每一个字符串都交出来。

    只扫 text / json 两种片段；图片、表情、@ 等片段的 data 里可能有随机字符串，
    恰好撞上链接规则会造成误判，所以一律跳过。
    """
    for seg in event.get_message():
        if seg.type not in ("text", "json"):
            continue
        for value in seg.data.values():
            yield from _strings_in(value)


def _looks_xiaoheihe(text: str) -> bool:
    """判断一段文字是否「像」小黑盒帖子链接。"""
    return bool(config._SHARE_RE.search(text) or config._WEB_RE.search(text))


# 从小程序卡片里提取跳转链接

def _extract_card_urls_from(value):
    """先取卡片跳转字段，再按本站规则处理每个地址。"""
    for url in card_urls(value):
        yield url.strip()


def _iter_card_urls(event: MessageEvent):
    """遍历整条消息的 json 片段，把「卡片跳转链接」都交出来。"""
    yield from message_card_urls(event.get_message(), _extract_card_urls_from)


# 从字符串里提取 (种类, 值)

def _find_refs(text: str):
    """从一段文本里找出所有小黑盒帖子引用，返回 [("link_id", id), ...]。"""
    refs = []
    for m in config._SHARE_RE.finditer(text):
        refs.append(("link_id", m.group(1)))
    for m in config._WEB_RE.finditer(text):
        refs.append(("link_id", m.group(1)))
    return refs


def _classify_url(url: str):
    """把一个链接归类，返回 ("link_id", id) 或 None。"""
    m = config._SHARE_RE.search(url)
    if m:
        return ("link_id", m.group(1))
    m = config._WEB_RE.search(url)
    if m:
        return ("link_id", m.group(1))
    return None


# 调小黑盒接口拿帖子详情

async def _resolve_url(url: str):
    """把卡片/短链还原成 ("link_id", id)。分享链接里就带 link_id，多数情况下可直接归类。"""
    result = _classify_url(url)
    if result:
        return result

    # 兜底：跟随重定向再归类
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        resp = await client.get(url, headers=config._HEADERS)
    final_url = str(resp.url)
    result = _classify_url(final_url)
    if result:
        return result
    result = _classify_url(resp.text)
    if result:
        return result
    raise ValueError("未能从链接中解析出小黑盒内容")


def _normalize_pic(url) -> str:
    """把图片 URL 规范化（补协议、过滤非 http(s)、统一等价图片域名），返回空串表示无图。"""
    url = (url or "").strip()
    if not url:
        return ""
    url = html.unescape(url)
    if url.startswith("//"):
        url = "https:" + url
    if not url.startswith(("http://", "https://")):
        return ""
    # imgheybox1.max-c.com 与 imgheybox.max-c.com 是等价域名，统一成后者
    prefix = "https://imgheybox1.max-c.com/"
    if url.startswith(prefix):
        url = "https://imgheybox.max-c.com/" + url[len(prefix):]
    return url


def _strip_html(text: str) -> str:
    """把 HTML 片段转成纯文本：换行类标签当换行，其余标签去掉，并反转义实体。"""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(
        r"</?(?:p|div|li|blockquote|h[1-6]|section|ul|ol)\b[^>]*>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text.replace("\xa0", " "))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_img_urls(fragment: str, images: list) -> None:
    """从一段 HTML 里抠出所有 <img> 的图片地址（优先 data-original / data-src / src）。"""
    for tag in re.finditer(r"<img[^>]+>", fragment, flags=re.IGNORECASE):
        m = re.search(
            r'(?:data-original|data-src|src)=["\']([^"\']+)["\']',
            tag.group(0),
            flags=re.IGNORECASE,
        )
        if not m:
            continue
        url = _normalize_pic(m.group(1))
        if url:
            images.append(url)


def _parse_post_content(raw_text) -> tuple:
    """把接口返回的 text 字段解析成 (正文文字, 图片URL列表)。

    text 可能是：
    1. 一个 JSON 列表，每项是 {"type": "text", "text": "HTML"} 或 {"type": "img", "url": ...}；
    2. 或直接是纯文本 / HTML。
    """
    images: list = []
    raw_text = raw_text or ""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return "", images

    try:
        blocks = json.loads(raw_text)
    except (ValueError, TypeError):
        blocks = None
    if not isinstance(blocks, list):
        # 不是 JSON 列表：当 HTML 处理
        _extract_img_urls(raw_text, images)
        return _strip_html(raw_text), images

    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "") == "img":
            url = _normalize_pic(block.get("url") or "")
            if url:
                images.append(url)
            continue
        fragment = str(block.get("text") or "")
        if not fragment:
            continue
        # 文本块里可能内嵌 <img>，先抠出来，再剥标签当正文
        _extract_img_urls(fragment, images)
        text = _strip_html(fragment)
        if text:
            parts.append(text)
    return "\n".join(parts), images


async def _fetch_post(link_id: str) -> dict:
    """调 bbs/app/link/tree 接口拿帖子详情，返回统一结构。"""
    params = dict(config._API_PARAMS)
    params["link_id"] = link_id
    # 补上签名三件套：hkey / _time / nonce
    params.update(_SIGNER.sign_path("/bbs/app/link/tree"))

    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        resp = await client.get(
            "https://api.xiaoheihe.cn/bbs/app/link/tree",
            params=params,
            headers=config._HEADERS,
        )

    return _post_details(link_id, _response_link(resp))


def _response_link(resp: httpx.Response) -> dict:
    """按 HTTP 状态和平台业务状态逐层检查，取出帖子节点。"""
    if resp.status_code != 200:
        raise ValueError(f"小黑盒接口请求失败（HTTP {resp.status_code}），请稍后重试。")

    payload = resp.json()
    if not isinstance(payload, dict):
        raise ValueError("小黑盒接口返回格式异常")
    status = str(payload.get("status") or "").lower()
    if status in ("show_captcha", "captcha"):
        raise ValueError("小黑盒请求触发了人机验证，请稍后重试")
    if status != "ok":
        raise ValueError("暂时无法读取小黑盒帖子，请确认链接可以打开，或稍后重试。")

    result = payload.get("result")
    if not isinstance(result, dict):
        raise ValueError("小黑盒接口返回结果为空")
    link = result.get("link")
    if not isinstance(link, dict):
        raise ValueError("小黑盒接口缺少 link 节点")
    return link


def _post_lines(link: dict) -> list[str]:
    lines = []
    pub = _fmt_time(link.get("create_at"))
    if pub != "未知":
        lines.append(f"发布：{pub}")
    stats_parts = []
    for label, key in (("点赞", "favour_count"), ("评论", "comment_num"), ("转发", "forward_num")):
        c = _fmt_count(link.get(key))
        if c:
            stats_parts.append(f"{label} {c}")
    if stats_parts:
        lines.append("　".join(stats_parts))
    if link.get("has_video"):
        lines.append("帖子含视频，本插件暂不支持转发视频")
    return lines


def _post_details(link_id: str, link: dict) -> dict:
    """保留正文中的配图顺序，重复图片只发第一张。"""
    user = dict_at(link, "user")
    author = str(user.get("username") or user.get("nickname") or "").strip() or "未知作者"
    title = str(link.get("title") or "").strip() or "小黑盒帖子"
    desc, images = _parse_post_content(link.get("text"))
    images = list(dict.fromkeys(images))
    return {
        "label": "小黑盒帖子",
        "title": title,
        "author": author,
        "desc": desc,
        "is_video": bool(link.get("has_video")),
        "lines": _post_lines(link),
        "images": images,
        "cover": images[0] if images else "",
        "link": f"https://www.xiaoheihe.cn/app/bbs/link/{link_id}",
    }


# 格式化与图片下载

async def _download_image(url: str):
    """下载图片，成功返回图片字节，失败返回 None（不影响发文字）。"""
    url = _normalize_pic(url)
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(url, headers=config._HEADERS)
        if resp.status_code == 200:
            return resp.content
    except httpx.HTTPError:
        pass
    return None


def _fmt_count(n) -> str:
    return format_count(n, invalid="")


def _has_video(result: dict) -> bool:
    """兼容接口标志和旧解析结果中的视频提示。"""
    return bool(result.get("is_video") or any("视频" in str(line) for line in result.get("lines") or []))


def _result_to_text(result: dict) -> str:
    """把统一结构拼成「信息卡片」的文字详情。"""
    parts = [f"{result['label']}：{result['title']}", f"发帖人：{result['author']}"]
    parts.extend(result.get("lines") or [])
    desc = result.get("desc") or ""
    if desc:
        desc = " ".join(desc.split())
        if len(desc) > 200:
            desc = desc[:200] + "…"
        parts.append(f"正文：{desc}")
    ai_line = content_summary.format_ai_summary_line(None if _has_video(result) else result.get("ai_summary"))
    if ai_line:
        parts.append(ai_line)
    if result.get("link"):
        parts.append(f"链接：{result['link']}")
    return "\n".join(parts)


def _build_forward_text(result: dict) -> str:
    """拼「合并转发（聊天记录）」里的正文：标题 + 完整内容 + 链接。"""
    parts = []
    title = (result.get("title") or "").strip()
    desc = (result.get("desc") or "").strip()
    if title and title != "小黑盒帖子":
        parts.append(title)
        # 正文开头若和标题重复，只留一个
        if desc.startswith(title):
            desc = desc[len(title):].strip()
    ai_line = content_summary.format_ai_summary_line(None if _has_video(result) else result.get("ai_summary"))
    if ai_line:
        parts.append(ai_line)
    if desc:
        parts.append(desc)
    for line in result.get("lines") or []:
        if "视频" in str(line):
            parts.append(str(line))
    link = (result.get("link") or "").strip()
    if link:
        parts.append(link)
    return "\n\n".join(parts)


# 合并转发（聊天记录）发送

async def _send_forward(bot: Bot, event: MessageEvent, result: dict) -> bool:
    """转发正文和配图，保留本站的下载方式。"""
    return await send_article_forward(bot, event, result, _build_forward_text(result), _download_image)
