"""xiaohongshu_parser 的链接提取与笔记解析。

集中放：从消息里收集小红书链接（含小程序卡片）、短链还原、抓网页、
从 window.__INITIAL_STATE__ 抠出笔记详情、兜底解析、格式化与下载/合并转发。

本插件的阅读主线：分享网址/卡片 → 短链与访问参数 → 网页初始状态 → JSON-LD/元标签回退 → 笔记预览。
文件按链接识别、网络抓取、字段整理、消息格式分段；先从 _fetch 开头的主请求函数追调用即可。
下划线开头的函数是插件内部助手函数，不能仅凭名字认为它会自动执行。
"""

import re

# html.unescape：把 HTML 实体（如 &amp;）还原成普通字符（卡片链接里可能出现）
from html import unescape as _unescape

# urlparse / parse_qs：解析链接，从路径或查询参数里取 note_id
from urllib.parse import parse_qs, urlparse

# httpx：发 HTTP 请求（抓笔记网页、下载封面、跟随重定向）
import httpx

from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.log import logger
from src.bot_core import content_summary
from src.bot_core.share_preview import page_metadata
from src.bot_core.qq_outbound import send_text_images

from src.bot_core.share_card import (
    link_host,
    card_urls, dicts_by_level,
    format_count, format_publish_time, message_card_urls, strings_in as _strings_in,
    extract_js_object, loads_page_state as _safe_json_loads,
)

from . import config


# 从消息里收集所有「文本」（含 json 小程序卡片里的字符串）

def _iter_text_values(event: MessageEvent):
    """遍历整条消息里所有片段，把里面每一个字符串都交出来。

    QQ 小程序卡片在 OneBot V11 里是 type="json" 的片段，
    卡片里的链接藏在 data["data"] 这个 JSON 字符串里，
    所以不能只看 event.get_plaintext()（那只看得到纯文字）。
    """
    for seg in event.get_message():
        for value in seg.data.values():
            yield from _strings_in(value)


def _is_xhs_url(url: str) -> bool:
    host = link_host(url)
    return (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com")
            or bool(config._SHORTLINK_HOST_RE.fullmatch(host)))


def _clean_url(url: str) -> str:
    """清理链接：去首尾空白 + 还原 HTML 实体（如 &amp; -> &）。"""
    if not isinstance(url, str):
        return ""
    return _unescape(url.strip())


def _find_urls(text: str):
    """从一段文字里找出所有小红书链接，返回去重后的列表。"""
    urls = []
    seen = set()
    for m in config._URL_RE.finditer(text):
        url = m.group(0).rstrip(config._TRAILING_PUNCT)
        url = _clean_url(url)
        if _is_xhs_url(url) and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _looks_xiaohongshu(text: str) -> bool:
    """只处理能提取到的小红书网址，普通讨论网站的文字不触发。"""
    return bool(_find_urls(text))


# 专门从小程序卡片里提取跳转链接（qqdocurl / jumpUrl / url）

def _extract_card_urls_from(value):
    """先取卡片跳转字段，再按本站规则处理每个地址。"""
    for url in card_urls(value):
        yield _clean_url(url)


def _iter_card_urls(event: MessageEvent):
    """遍历整条消息，把每个片段里「卡片跳转链接」都交出来。"""
    yield from message_card_urls(event.get_message(), _extract_card_urls_from, all_segments=True)


# 从链接里取 note_id

def _extract_note_id_from_url(url: str):
    """从链接里取 note_id（笔记编号）。

    优先从路径里取（/explore/xxx、/discovery/item/xxx 等），
    取不到再从查询参数 note_id / noteId / id 里取。
    """
    if not url:
        return None
    parsed = urlparse(url)
    path = parsed.path or ""

    # /discovery/item/{note_id} 这种「两层」路径要优先单独匹配
    m = re.search(r"/discovery/item/([^/?#]+)", path, re.IGNORECASE)
    if m:
        return m.group(1)

    m = config._NOTE_ID_PATH_RE.search(path)
    if m:
        return m.group(1)

    # 兜底：从查询参数里找
    query = parse_qs(parsed.query)
    for key in ("note_id", "noteId", "id"):
        values = query.get(key)
        if values and values[0].strip():
            return values[0].strip()
    return None


# 解析网页里的 window.__INITIAL_STATE__（核心数据来源）

def _extract_initial_state(page_html: str):
    """依次尝试不同版本页面里的笔记数据，保留原有优先级。"""
    for marker in (
        "window.__INITIAL_STATE__",
        "__INITIAL_STATE__",
        "window.__INITIAL_DATA__",
        "__INITIAL_DATA__",
    ):
        data = extract_js_object(page_html, marker)
        if data is not None:
            return data
    return None


def _unwrap(value):
    """小红书前端用 Vue 响应式，某些字段会被包一层 {"value": ...} 或 {"_value": ...}，这里剥掉。"""
    seen = set()
    while isinstance(value, dict) and ("value" in value or "_value" in value):
        if id(value) in seen:
            return None
        seen.add(id(value))
        value = value.get("value", value.get("_value"))
    return value


def _is_note_like(node) -> bool:
    """判断一个字典「长得像」一篇笔记：有标题，且有正文/图片/互动数据之一。"""
    if not isinstance(node, dict):
        return False
    return isinstance(node.get("title"), str) and (
        "desc" in node or "imageList" in node or "interactInfo" in node
    )


def _mapped_note(root: dict, note_id: str) -> dict | None:
    """先按标准路径定位。ID 精确匹配时，允许笔记尚未提供完整正文。"""
    section = _unwrap(root.get("note"))
    if not isinstance(section, dict):
        return None
    entries = _unwrap(section.get("noteDetailMap"))
    if not isinstance(entries, dict):
        return None
    for key, entry in entries.items():
        entry = _unwrap(entry)
        if not isinstance(entry, dict):
            continue
        wrapped = _unwrap(entry.get("note"))
        note = wrapped if isinstance(wrapped, dict) else entry
        if note_id:
            if key == note_id or note.get("noteId") == note_id:
                return note
        elif _is_note_like(note):
            return note
    return None


# state 是从分享页还原出来的笔记数据。标准路径找不到时再按层搜索。
def _find_note(state, note_id):
    """没有标准映射时，逐层寻找目标，跳过重复对象和没有正文线索的条目。"""
    root = _unwrap(state)
    if not isinstance(root, dict):
        return None
    matched = _mapped_note(root, note_id)
    if matched is not None:
        return matched

    for node in dicts_by_level(root):
        nid = node.get("noteId") or node.get("note_id")
        if (not note_id or nid == note_id) and _is_note_like(node):
            return node
    return None


def _pick_image_url(item):
    """从一张图片的数据里挑一个可用的图片地址（优先清晰的大图）。"""
    if not isinstance(item, dict):
        return None
    # 优先 infoList 里「原图/默认」场景的图，其次按常见字段顺序取
    info_list = item.get("infoList")
    if isinstance(info_list, list):
        best = None
        for info in info_list:
            if not isinstance(info, dict):
                continue
            scene = (info.get("imageScene") or "").upper()
            url = info.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            if best is None:
                best = url.strip()
            if "ORI" in scene or "DFT" in scene or "DEFAULT" in scene:
                return url.strip()
        if best:
            return best

    for key in ("urlDefault", "url_default", "originUrl", "url", "urlPre", "url_pre"):
        v = item.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _extract_images(image_list):
    """把笔记的 imageList 转成图片地址列表。"""
    urls = []
    if isinstance(image_list, list):
        for item in image_list:
            url = _pick_image_url(item)
            if url and url not in urls:
                urls.append(url)
    return urls


def _parse_note(note: dict) -> dict:
    """把 note 对象转成统一格式的字典，方便后面排版。"""
    title = note.get("title") or note.get("noteTitle") or note.get("displayTitle") or ""

    user = note.get("user") or {}
    if isinstance(user, dict):
        author = user.get("nickname") or user.get("nickName") or user.get("name") or ""
    else:
        author = ""

    interact = note.get("interactInfo") or note.get("interact_info") or {}
    if not isinstance(interact, dict):
        interact = {}

    desc = note.get("desc") or note.get("content") or note.get("noteContent") or ""
    note_type = note.get("type") or ""
    is_video = _fmt_type(note_type) == "视频" or bool(note.get("video"))
    return {
        "title": title,
        "desc": desc,
        "article_body": "" if is_video else desc,
        "is_video": is_video,
        "author": author,
        "like": interact.get("likedCount") or interact.get("liked_count") or 0,
        "collect": interact.get("collectedCount") or interact.get("collected_count") or 0,
        "comment": interact.get("commentCount") or interact.get("comment_count") or 0,
        "share": interact.get("sharedCount") or interact.get("shared_count") or 0,
        "images": _extract_images(note.get("imageList") or note.get("image_list") or []),
        "note_id": note.get("noteId") or note.get("note_id") or "",
        "type": note_type,
        "time": note.get("time") or 0,
        "ip": note.get("ipLocation") or note.get("ip_location") or "",
    }


# 兜底解析（og 元标签 / JSON-LD），页面结构变化时也能给个结果

def _meta_content(page_html: str, name: str = None, prop: str = None) -> str:
    """从 <meta> 标签里取 content 属性。name/prop 二选一。"""
    for m in re.finditer(r"<meta\b[^>]*>", page_html):
        tag = m.group(0)
        content = re.search(r'content=["\']([^"\']*)["\']', tag)
        if not content:
            continue
        if name and re.search(r'\bname=["\']' + re.escape(name) + r'["\']', tag):
            return _unescape(content.group(1)).strip()
        if prop and re.search(r'\bproperty=["\']' + re.escape(prop) + r'["\']', tag):
            return _unescape(content.group(1)).strip()
    return ""


def _title_tag(page_html: str) -> str:
    """取网页 <title>，并去掉小红书加的后缀。"""
    m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.S)
    if not m:
        return ""
    title = _unescape(m.group(1)).strip()
    for suffix in ("- 小红书 - 你的生活兴趣社区", "- 小红书", "_小红书", "- 小红书 - 小红书"):
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()
            break
    return title


def _jsonld(page_html: str):
    """从 JSON-LD（<script type="application/ld+json">）里取标题/正文/图片。"""
    for m in re.finditer(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page_html,
        re.S,
    ):
        data = _safe_json_loads(m.group(1).strip())
        if not isinstance(data, dict):
            continue
        title = data.get("headline") or data.get("alternativeHeadline") or data.get("name") or ""
        article_body = data.get("articleBody") or ""
        desc = article_body or data.get("description") or ""
        images = []
        img = data.get("image")
        if isinstance(img, str) and img:
            images.append(img)
        elif isinstance(img, list):
            for item in img:
                if isinstance(item, str) and item:
                    images.append(item)
                elif isinstance(item, dict) and item.get("url"):
                    images.append(item["url"])
        if title or desc or images:
            return {"title": title, "desc": desc, "images": images, "article_body": article_body}
    return None


def _parse_meta_fallback(page_html: str) -> dict:
    """兜底：从 og 元标签 / JSON-LD 拼一个尽量完整的结果。"""
    ld = _jsonld(page_html)
    is_video = page_metadata(page_html)["is_video"]
    title = (ld or {}).get("title") or _meta_content(page_html, prop="og:title") or _title_tag(page_html)
    desc = (ld or {}).get("desc") or _meta_content(page_html, prop="og:description") or _meta_content(page_html, name="description")
    images = (ld or {}).get("images") or []
    if not images:
        cover = _meta_content(page_html, prop="og:image")
        if cover:
            images = [cover]

    return {
        "title": title or "未知标题",
        "desc": desc or "",
        "article_body": "" if is_video else (ld or {}).get("article_body") or "",
        "is_video": is_video,
        "author": "",
        "like": 0,
        "collect": 0,
        "comment": 0,
        "share": 0,
        "images": images,
        "note_id": None,
        "type": "video" if is_video else "",
        "time": 0,
        "ip": "",
    }


def _check_blocked(page_html: str):
    """如果页面显示「笔记打不开」之类的字样，返回命中的提示词，否则返回 None。"""
    for marker in config._INACCESSIBLE_MARKERS:
        if marker in page_html:
            return marker
    return None


def _check_url_error(final_url: str):
    """判断最终落地地址是不是小红书的安全/404 错误页，返回 (error_code, error_msg)。

    直接发 explore/{note_id} 这种不带 xsec_token 的链接时，小红书会 302 跳到一个
    /404 页面，查询参数里带 error_code=300031、error_msg=当前笔记暂时无法浏览 之类。
    这里把这两个值解析出来，便于给出更有针对性的提示。
    """
    parsed = urlparse(final_url)
    if "/404" not in (parsed.path or ""):
        return None, None
    query = parse_qs(parsed.query)
    code = (query.get("error_code") or [""])[0]
    msg = (query.get("error_msg") or [""])[0]
    return code, msg


# 抓取笔记（跟随重定向 -> 拿 HTML -> 解析）

# 短链还原后保留访问所需的 xsec_token，不能把带访问参数地址简化成只含笔记 ID 再请求。
# 网页初始状态优先，公开元数据次之；登录/错误页要先检查，不能作为笔记正文回发。
async def _fetch_note(url: str) -> dict:
    """请求笔记页面并解析出详情，返回统一格式的字典。"""
    async with httpx.AsyncClient(timeout=config._TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(url, headers=config._HEADERS)

    final_url = str(resp.url)
    page_html = resp.text

    # 先判断是不是「缺 token 被 302 到 /404」这种情况，给出最有用的提示
    code, err_msg = _check_url_error(final_url)
    if code or err_msg:
        if code in ("300017", "300031"):
            raise ValueError(
                "这个链接缺少 xsec_token，机器人无法匿名访问该笔记。\n"
                "请改用小红书 App 里的「复制链接」（xhslink.com 开头），"
                "或直接转发该笔记的小程序卡片。"
            )
        raise ValueError("小红书未能打开这条笔记，请从 App 重新复制链接。")

    blocked = _check_blocked(page_html)
    if blocked:
        raise ValueError(f"该笔记暂时无法解析：{blocked}")

    if resp.status_code >= 400:
        raise ValueError(f"请求小红书页面失败（HTTP {resp.status_code}），请稍后重试。")

    note_id = _extract_note_id_from_url(final_url) or _extract_note_id_from_url(url)

    state = _extract_initial_state(page_html)
    note = _find_note(state, note_id) if state else None

    if note:
        info = _parse_note(note)
    else:
        info = _parse_meta_fallback(page_html)
        if not info.get("title") or info.get("title") == "未知标题":
            raise ValueError("未能从页面解析出笔记内容（页面结构可能已变化）")

    info["note_id"] = info.get("note_id") or note_id
    info["url"] = (
        f"https://www.xiaohongshu.com/explore/{info['note_id']}"
        if info.get("note_id")
        else final_url
    )
    return info


# 格式化输出 / 下载封面

def _fmt_count(n) -> str:
    """把数字转成更易读的「万 / 亿」。小红书有时直接给「1.2万」这种字符串，就原样返回。"""
    if n is None:
        return "0"
    if isinstance(n, str):
        s = n.strip()
        if not s:
            return "0"
        if any(u in s for u in ("万", "亿", "w", "W")):
            return s
    return format_count(n, fractional=True)


def _fmt_time(ts) -> str:
    return format_publish_time(ts, positive_only=True)


def _fmt_type(note_type) -> str:
    """把笔记类型转成中文：video -> 视频，其它 -> 图文。"""
    t = (note_type or "").strip().lower()
    return "视频" if t in ("video", "视频") else "图文"


def _format_info(info: dict) -> str:
    """把笔记详情字典组织成一段文字。"""
    title = info.get("title") or "未知标题"
    author = info.get("author") or "未知"
    note_type = _fmt_type(info.get("type"))
    ip = info.get("ip") or ""

    desc = " ".join((info.get("desc") or "").split())
    if len(desc) > config._MAX_DESC_LEN:
        desc = desc[:config._MAX_DESC_LEN] + "…"

    link = info.get("url") or ""

    lines = [
        f"【小红书笔记】{title}",
        f"作者：{author}　|　类型：{note_type}",
    ]
    if info.get("time"):
        lines.append(f"发布时间：{_fmt_time(info.get('time'))}　|　IP属地：{ip or '未知'}")
    lines.append(
        f"点赞 {_fmt_count(info.get('like'))}　收藏 {_fmt_count(info.get('collect'))}　"
        f"评论 {_fmt_count(info.get('comment'))}　分享 {_fmt_count(info.get('share'))}"
    )
    if desc:
        lines.append(f"正文：{desc}")
    is_video = info.get("is_video") or note_type == "视频"
    ai_line = content_summary.format_ai_summary_line(None if is_video else info.get("ai_summary"))
    if ai_line:
        lines.append(ai_line)
    if link:
        lines.append(f"链接：{link}")
    return "\n".join(lines)


async def _download_image(url: str):
    """下载图片，成功返回字节，失败返回 None（不影响发文字）。"""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if not url.startswith(("http://", "https://")):
        return None
    try:
        async with httpx.AsyncClient(timeout=config._TIMEOUT, follow_redirects=True) as client:
            resp = await client.get(url, headers=config._HEADERS)
        if resp.status_code == 200 and resp.content:
            return resp.content
    except httpx.HTTPError:
        pass
    return None


def _build_forward_text(info: dict) -> str:
    """拼「合并转发（聊天记录）」里的正文：标题 + 正文 + 链接。"""
    parts = []
    title = (info.get("title") or "").strip()
    desc = (info.get("desc") or "").strip()
    link = (info.get("url") or "").strip()
    if title:
        parts.append(title)
    is_video = info.get("is_video") or _fmt_type(info.get("type")) == "视频"
    ai_line = content_summary.format_ai_summary_line(None if is_video else info.get("ai_summary"))
    if ai_line:
        parts.append(ai_line)
    if desc:
        parts.append(desc)
    if link:
        parts.append(link)
    return "\n\n".join(parts)


async def _send_forward(bot: Bot, event: MessageEvent, info: dict) -> bool:
    """图文笔记打成「合并转发」聊天记录。成功发出返回 True。

    只对「图文」笔记生效。聊天记录里【文字】【图片】【图片】… 各占一条消息。
    """
    if not config._ENABLE_FORWARD:
        return False
    if _fmt_type(info.get("type")) != "图文":
        return False

    nickname = (info.get("author") or "").strip() or "小红书笔记"
    urls = (info.get("images") or [])[:config._MAX_FORWARD_IMAGES]
    try:
        return await send_text_images(bot, event, nickname, _build_forward_text(info), urls, _download_image)
    except Exception as exc:
        logger.warning(f"[xhs] 发送合并转发失败：{type(exc).__name__}")
        return False
