"""bilibili_parser 的链接识别与内容解析。

集中放：从消息里收集文本/卡片链接、把链接归类（视频/动态/专栏/直播间/用户空间/活动页等）、调 B 站接口拿详情、
格式化输出、下载封面，以及合并转发发送。

本插件的阅读主线：消息中的网址/卡片 → _find_message_refs → 按视频/动态/专栏/直播间/用户空间/活动页分别请求 → 整理文字和图片。
文件按链接识别、网络抓取、字段整理、消息格式分段；先从 _fetch 开头的主请求函数追调用即可。
下划线开头的函数是插件内部助手函数，不能仅凭名字认为它会自动执行。
"""

import html
import json
import re
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

import httpx
from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from src.bot_core import content_summary
from src.bot_core.bilibili_dynamic import (
    extract_dynamic_content as _extract_dynamic_content,
    normalize_pic as _normalize_pic,
)
from src.bot_core.qq_outbound import send_article_forward
from src.bot_core.share_card import (
    card_urls, dict_at, format_count as _fmt_count, format_duration as _fmt_duration,
    format_publish_time as _fmt_time, message_card_urls, strings_in as _strings_in,
)

from . import config


class BilibiliError(ValueError):
    """可以直接发给用户的已知错误。外部响应中的原文不进入此异常。"""


_INCOMPLETE = "B 站返回的内容不完整，请稍后重试。"
_ACTIVITY_PREFIXES = ("/blackboard", "/activity", "/festival")


# 收集文字和分享卡片中的内容

def _iter_text_values_from_message(message):
    """遍历一条 Message 里的 text / json 片段，把里面每个字符串都交出来。

    扫描 text / json / xml / share。图片、表情、@ 等片段的 data 里可能有随机字符串，
    恰好撞上 BV/av 规则会造成误判，所以一律跳过。
    """
    for seg in message:
        if seg.type not in ("text", "json", "xml", "share"):
            continue
        for value in seg.data.values():
            yield from _strings_in(value)


def _iter_text_values(event: MessageEvent):
    """遍历当前事件的文本内容，兼容原有调用处。"""
    yield from _iter_text_values_from_message(event.get_message())


def _looks_bilibili_raw(text: str) -> bool:
    """判断一段已经展开的文字里是否有 B 站视频/图文/专栏/直播间/用户空间链接。"""
    return bool(
        config._BV_RE.search(text)
        or config._AV_RE.search(text)
        or config._B23_RE.search(text)
        or config._LIVE_RE.search(text)
        or config._DYNAMIC_RE.search(text)
        or config._ARTICLE_RE.search(text)
        or config._SPACE_RE.search(text)
        or config._PAGE_RE.search(text)
    )


def _unwrap_urls(url: str, _seen=None):
    """展开跳转参数里嵌套的 http(s) 地址，例如 QQ middle.html?pfurl=..."""
    seen = set() if _seen is None else _seen
    url = (url or "").strip()
    if not url or url in seen or len(seen) > 8:
        return
    seen.add(url)
    yield url
    try:
        query = parse_qs(urlparse(url).query)
    except (ValueError, TypeError):
        return
    for values in query.values():
        for raw in values:
            candidate = unquote(str(raw))
            if "://" not in candidate and "%3A%2F%2F" in candidate.upper():
                candidate = unquote(candidate)
            if candidate.startswith(("http://", "https://")):
                yield from _unwrap_urls(candidate, seen)


def _expand_card_url(value: str):
    """卡片字段既可能直接是 B 站链接，也可能是带编码跳转的 QQ 中转页。"""
    value = (value or "").strip()
    if not value:
        return
    yield value
    yield from _unwrap_urls(value)


# 从小程序卡片里提取跳转链接

def _extract_card_urls_from(value):
    """先取卡片跳转字段，再按本站规则处理每个地址。"""
    for url in card_urls(value):
        yield from _expand_card_url(url)


def _iter_card_urls_from_message(message):
    """遍历一条 Message 的 json / xml / share 片段，把「卡片跳转链接」都交出来。"""
    yield from message_card_urls(message, _extract_card_urls_from, expand=_expand_card_url)


def _iter_card_urls(event: MessageEvent):
    """遍历当前事件的卡片跳转链接，兼容原有调用处。"""
    yield from _iter_card_urls_from_message(event.get_message())


# 从字符串里提取 (种类, 值)

def _iter_scan_texts(text: str):
    """原文之外，再扫一遍百分号解码和 QQ 跳转参数里嵌套的地址。"""
    if not isinstance(text, str) or not text:
        return
    seen = set()
    chunks = [text]
    if "%3A%2F%2F" in text.upper():
        chunks.append(unquote(text))
    if text.strip().startswith(("http://", "https://")):
        chunks.extend(_unwrap_urls(text.strip()))
    for chunk in chunks:
        if chunk and chunk not in seen:
            seen.add(chunk)
            yield chunk


def _find_refs(text: str):
    """从一段文本里找出所有可能的引用，返回 [(kind, value), ...]。

    kind 含义：
      "url"     -> 短链/跳转链接（需跟随重定向还原）
      "bvid"    -> BV 号
      "aid"     -> av 号
      "dynamic" -> 图文动态 id
      "article" -> 专栏 cv id
      "live"    -> 直播房间号
      "space"   -> 用户空间 UID
    """
    # 不同类型的正则分别扫描；最后按文字位置排序，才能真的解析第一条分享。
    refs = []
    for chunk in _iter_scan_texts(text):
        start_base = 0 if chunk == text else 0
        for m in config._B23_RE.finditer(chunk):
            refs.append((start_base + m.start(), "url", m.group(0)))
        for m in config._LIVE_RE.finditer(chunk):
            refs.append((start_base + m.start(), "live", m.group(1)))
        for m in config._DYNAMIC_RE.finditer(chunk):
            refs.append((start_base + m.start(), "dynamic", m.group(1)))
        for m in config._ARTICLE_RE.finditer(chunk):
            refs.append((start_base + m.start(), "article", m.group(1)))
        for m in config._SPACE_RE.finditer(chunk):
            refs.append((start_base + m.start(), "space", m.group(1)))
        for m in config._BV_RE.finditer(chunk):
            refs.append((start_base + m.start(), "bvid", m.group(0)))
        for m in config._AV_RE.finditer(chunk):
            refs.append((start_base + m.start(), "aid", m.group(1)))
        for m in config._PAGE_RE.finditer(chunk):
            # 视频/直播/专栏等已经能精确归类的地址，不要再重复记一条通用 url。
            if _classify_url(m.group(0)):
                continue
            refs.append((start_base + m.start(), "url", m.group(0)))
    refs.sort(key=lambda ref: ref[0])
    # 先按出现位置排序，再按 (kind, value) 去重，避免解码前后各记一次同一条。
    seen = set()
    unique = []
    for kind, value in ((kind, value) for _, kind, value in refs):
        if (kind, value) not in seen:
            seen.add((kind, value))
            unique.append((kind, value))
    return unique


def _find_message_refs(message):
    """从一条 Message 收集 B 站引用并去重，支持文本、卡片和裸 BV/av 号。"""
    seen = set()
    refs = []

    # 卡片里的跳转链接优先，因为 QQ 分享卡片常不会直接把 BV 号放在文本里。
    for url in _iter_card_urls_from_message(message):
        # 只收已经展开、本身就是 B 站地址的链接，不要把 QQ 中转页或整段 XML 当成短链。
        if isinstance(url, str) and url.startswith(("http://", "https://")) and _looks_bilibili_raw(url):
            ref = ("url", url)
            if ref not in seen:
                seen.add(ref)
                refs.append(ref)

    for text in _iter_text_values_from_message(message):
        for ref in _find_refs(text):
            if ref not in seen:
                seen.add(ref)
                refs.append(ref)
    return refs



_BILI_HOSTS = ("bilibili.com", "b23.tv", "bili2233.cn")
_TRACKING_QUERY = {
    "share_from", "share_medium", "share_plat", "share_session_id",
    "share_source", "share_tag", "share_id", "timestamp", "unique_k",
    "native.theme", "night", "plat_id", "spm_id_from", "from_spmid",
    "vd_source", "bbid", "ts",
}
_GENERIC_TITLES = {"", "哔哩哔哩", "bilibili", "哔哩哔哩弹幕视频网"}


def _is_bilibili_url(url: str) -> bool:
    """判断一个地址是不是 B 站域名（含子域和短链）。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in _BILI_HOSTS)


def _is_generic_bili_page(url: str) -> bool:
    """完整 B 站页面（活动页、专题页等），不包括仍需跳转的短链和首页。"""
    if not _is_bilibili_url(url):
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host in ("b23.tv", "bili2233.cn") or host.endswith(".b23.tv"):
        return False
    return (parsed.path or "") not in ("", "/")


def _clean_bili_link(url: str) -> str:
    """去掉分享追踪参数，保留可打开的页面地址。"""
    try:
        parsed = urlparse(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
    except ValueError:
        return url
    kept = {key: values for key, values in query.items() if key.lower() not in _TRACKING_QUERY}
    return urlunparse(parsed._replace(query=urlencode(kept, doseq=True), fragment=""))


def _meta_content(html_text: str, *names: str) -> str:
    """从 Open Graph / 普通 meta / 标题标签里取出第一段有内容的文字。"""
    for name in names:
        patterns = (
            rf'property=["\']{name}["\'][^>]*content=["\'](.*?)["\']',
            rf'content=["\'](.*?)["\'][^>]*property=["\']{name}["\']',
            rf'name=["\']{name}["\'][^>]*content=["\'](.*?)["\']',
            rf'content=["\'](.*?)["\'][^>]*name=["\']{name}["\']',
        )
        for pattern in patterns:
            match = re.search(pattern, html_text, re.I | re.S)
            if match:
                value = html.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
                if value:
                    return value
    return ""


def _json_str(html_text: str, *keys: str) -> str:
    """从页面内嵌 JSON 里取分享标题、封面等字段。"""
    for key in keys:
        match = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:\\.|[^"\\])*)"', html_text)
        if match:
            # 页面里既可能是 "夺冠"，也可能是 "\u593a\u51a0"。
            # 先按 JSON 字符串解析，避免把已是中文的标题再做 unicode_escape 解成乱码。
            try:
                raw = json.loads(f'"{match.group(1)}"')
            except json.JSONDecodeError:
                raw = match.group(1)
            value = html.unescape(str(raw)).strip()
            if value:
                return value
    return ""


def _page_title(html_text: str) -> str:
    """整理页面标题，去掉站点后缀和无意义的默认名。"""
    title = (
        _meta_content(html_text, "og:title", "twitter:title")
        or _json_str(html_text, "shareTitle", "share_title")
        or ""
    )
    if not title:
        match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
        if match:
            title = html.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    title = re.sub(r"\s*[-_|]\s*哔哩哔哩.*$", "", title).strip()
    if title.lower() in _GENERIC_TITLES or title in _GENERIC_TITLES:
        return ""
    return title


def _page_desc(html_text: str) -> str:
    """整理页面简介，跳过 B 站默认口号。"""
    desc = (
        _meta_content(html_text, "og:description", "description", "twitter:description")
        or _json_str(html_text, "shareDesc", "share_desc")
    )
    desc = " ".join(desc.split())
    if "哔哩哔哩弹幕视频网" in desc:
        return ""
    return desc


def _page_cover(html_text: str) -> str:
    """从页面 meta 或分享字段里取封面。"""
    return _normalize_pic(
        _meta_content(html_text, "og:image", "twitter:image")
        or _json_str(html_text, "sharePic", "share_pic", "shareImage", "share_image")
    )


def _card_hints_from_message(message) -> dict:
    """从 QQ 新闻/小程序卡片里取出标题、简介和预览图，作为活动页的补充。"""
    hint = {"title": "", "desc": "", "cover": ""}

    def take(block):
        if not isinstance(block, dict):
            return
        for src, dest in (("title", "title"), ("desc", "desc"), ("preview", "cover")):
            value = block.get(src)
            if isinstance(value, str) and value.strip() and not hint[dest]:
                hint[dest] = value.strip()

    def walk(value):
        payload = value
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (ValueError, TypeError):
                return
        if not isinstance(payload, dict):
            return
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else payload
        take(meta.get("news") if isinstance(meta, dict) else None)
        take(meta.get("detail_1") if isinstance(meta, dict) else None)

    for seg in message:
        if seg.type == "json":
            walk(seg.data)
            for value in seg.data.values():
                walk(value)
        elif seg.type == "share":
            take(seg.data)

    if "哔哩哔哩弹幕视频网" in (hint["desc"] or ""):
        hint["desc"] = ""
    hint["cover"] = _normalize_pic(hint["cover"])
    if hint["title"].lower() in _GENERIC_TITLES or hint["title"] in _GENERIC_TITLES:
        hint["title"] = ""
    return hint


def _classify_url(url: str):
    """把一个链接按类型归类，返回 (kind, value) 或 None。"""
    m = config._LIVE_RE.search(url)
    if m:
        return ("live", m.group(1))
    m = config._DYNAMIC_RE.search(url)
    if m:
        return ("dynamic", m.group(1))
    m = config._ARTICLE_RE.search(url)
    if m:
        return ("article", m.group(1))
    m = config._BV_RE.search(url)
    if m:
        return ("bvid", m.group(0))
    m = config._AV_RE.search(url)
    if m:
        return ("aid", m.group(1))
    # 用户空间放在稿件号之后。短链还原失败时会拿整页 HTML 兜底，
    # 页面里常有 UP 主空间链接；先认 BV/av，避免把视频页误判成用户。
    m = config._SPACE_RE.search(url)
    if m:
        return ("space", m.group(1))
    return None


# 调 B 站接口拿详情

async def _resolve_url(url: str):
    """把短链/跳转链接跟随重定向，还原成 (kind, value)。"""
    # QQ 卡片可能已经给出完整房间链接，或把 b23 短链藏在 pfurl 里。
    candidates = list(_unwrap_urls(url)) or [url]
    for candidate in candidates:
        result = _classify_url(candidate)
        if result:
            return result
    # 若候选本身已是活动页、专题页等完整地址，不必再走一遍短链跳转。
    for candidate in candidates:
        if _is_generic_bili_page(candidate):
            return ("page", candidate)

    to_fetch = url
    for candidate in candidates:
        if _looks_bilibili_raw(candidate) or _is_bilibili_url(candidate):
            to_fetch = candidate
            break
    async with httpx.AsyncClient(
        timeout=15, follow_redirects=True, trust_env=False
    ) as client:
        resp = await client.get(to_fetch, headers=config._HEADERS)

    final_url = str(resp.url)
    # 用户主页跳转后，正文是前端空壳，里面没有稳定 UID。必须先认最终地址，
    # 否则会误报「未能从链接中解析出 B 站内容」。
    result = _classify_url(final_url)
    if result:
        return result

    # 活动页的正文经常含有推荐稿件，不能把它们当成用户分享的主链接。
    body = resp.text
    if (_is_generic_bili_page(final_url)
            and urlparse(final_url).path.lower().startswith(_ACTIVITY_PREFIXES)
            and _page_title(body)):
        return ("page", final_url)

    # 空白跳转页则仍要从正文中识别目标稿件。
    result = _classify_url(body)
    if result:
        return result

    # 活动页、专题页没有 BV/动态号，只要最终地址还是 B 站页面就按通用分享解析。
    if _is_generic_bili_page(final_url):
        return ("page", final_url)

    raise BilibiliError("未能从链接中解析出 B 站内容")


async def _fetch_opus_content(opus_id: str) -> dict:
    """用动态详情接口取 opus 的正文文字 + 图片列表。"""
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
            params={"id": opus_id, "features": config._DYNAMIC_FEATURES},
            headers=config._HEADERS,
        )
    item = _dynamic_item(resp)
    desc, images, article_body = _extract_dynamic_content(item)
    return {"text": desc, "images": images, "article_body": article_body}


async def _resolve_article_opus(cv_id: str):
    """专栏(read/cv)现在会跳转到 opus，跟随重定向拿到 opus id（取完整正文用）。"""
    url = f"https://www.bilibili.com/read/cv{cv_id}"
    try:
        async with httpx.AsyncClient(
            timeout=15, follow_redirects=True, trust_env=False
        ) as client:
            resp = await client.get(url, headers=config._HEADERS)
    except httpx.HTTPError:
        return None

    m = re.search(r"/opus/(\d+)", str(resp.url))
    if m:
        return m.group(1)
    m = re.search(r"/opus/(\d+)", resp.text)
    if m:
        return m.group(1)
    return None



def _page_content(resp: httpx.Response, url: str, hint: dict) -> tuple[str, str]:
    """错误页不提供标题和封面，重定向失败时仍保留卡片的原地址。"""
    # B 站活动页有时不带 charset；有字节内容时按 UTF-8 解码，避免 Latin-1 乱码。
    raw = getattr(resp, "content", None)
    if isinstance(raw, (bytes, bytearray)):
        html_text = raw.decode("utf-8", "replace")
    elif isinstance(raw, str) and raw:
        html_text = raw
    else:
        html_text = getattr(resp, "text", None) or ""
    final_url = str(resp.url)
    if resp.status_code != 200:
        # 错误页没有可用的页面资料。仍可展示 QQ 原卡片，不把网关错误当作标题。
        if not (hint.get("title") or "").strip():
            raise BilibiliError("暂时无法读取 B 站页面，请稍后重试。")
        html_text = ""
        final_url = url
    return html_text, final_url


async def _fetch_page(url: str, hint: dict | None = None) -> dict:
    """通用页面：活动页、专题页等，用标题、简介、封面和链接组成简介卡。"""
    hint = hint or {}
    async with httpx.AsyncClient(
        timeout=15, follow_redirects=True, trust_env=False
    ) as client:
        resp = await client.get(url, headers=config._HEADERS)

    html_text, final_url = _page_content(resp, url, hint)
    title = _page_title(html_text) or (hint.get("title") or "").strip()
    desc = _page_desc(html_text) or (hint.get("desc") or "").strip()
    if "哔哩哔哩弹幕视频网" in desc:
        desc = ""
    cover = _page_cover(html_text) or _normalize_pic(hint.get("cover") or "")
    if not title:
        raise BilibiliError("未能从链接中解析出 B 站内容")

    path = (urlparse(final_url).path or "").lower()
    label = "B站活动" if any(part in path for part in _ACTIVITY_PREFIXES) else "B站分享"
    link = _clean_bili_link(final_url if _is_generic_bili_page(final_url) else url)
    return {
        "label": label,
        "title": title,
        "author": "",
        "desc": desc,
        "lines": [],
        "link": link,
        "cover": cover,
        "images": [cover] if cover else [],
    }


async def _fetch_video(kind: str, value: str) -> dict:
    """视频：x/web-interface/view 接口，返回统一结构。"""
    params = {"bvid": value} if kind == "bvid" else {"aid": value}
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.bilibili.com/x/web-interface/view",
            params=params,
            headers=config._HEADERS,
        )
    data = _ensure_ok(resp, kind="video")
    if not (data.get("bvid") or data.get("aid")):
        raise BilibiliError(_INCOMPLETE)

    bvid = data.get("bvid") or ""
    aid = data.get("aid") or ""
    title = data.get("title") or "未知标题"
    up = (data.get("owner") or {}).get("name") or "未知"
    stat = data.get("stat") or {}
    link = (
        f"https://www.bilibili.com/video/{bvid}"
        if bvid else f"https://www.bilibili.com/video/av{aid}"
    )
    return {
        "label": "B站视频",
        "is_video": True,
        "title": title,
        "author": up,
        "desc": data.get("desc") or "",
        "lines": [
            f"分区：{data.get('tname') or '未知分区'}",
            f"时长：{_fmt_duration(data.get('duration'))}　发布：{_fmt_time(data.get('pubdate'))}",
            f"播放 {_fmt_count(stat.get('view'))}　弹幕 {_fmt_count(stat.get('danmaku'))}　点赞 {_fmt_count(stat.get('like'))}",
            f"投币 {_fmt_count(stat.get('coin'))}　收藏 {_fmt_count(stat.get('favorite'))}　分享 {_fmt_count(stat.get('share'))}",
        ],
        "link": link,
        "cover": _normalize_pic(data.get("pic")),
        "images": [],
    }


async def _fetch_live(room_id: str) -> dict:
    """直播间：读取公开房间信息，再尽量补上主播昵称。"""
    headers = {**config._HEADERS, "Referer": "https://live.bilibili.com/"}
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.live.bilibili.com/room/v1/Room/get_info",
            params={"room_id": room_id},
            headers=headers,
        )
        data = _ensure_ok(resp)
        if not data.get("room_id"):
            raise BilibiliError("没有找到这个 B 站直播间")

        # 主播接口偶尔会限流；房间标题和状态仍可正常发送。
        author = "未知"
        try:
            anchor_resp = await client.get(
                "https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room",
                params={"roomid": data["room_id"]},
                headers=headers,
            )
            anchor = dict_at(_ensure_ok(anchor_resp), "info")
            author = anchor.get("uname") or "未知"
        except (httpx.HTTPError, ValueError, KeyError):
            pass

    status = data.get("live_status")
    status_text = {1: "直播中", 0: "未开播", 2: "轮播中"}.get(status, "状态未知")
    area = " / ".join(
        part for part in (data.get("parent_area_name"), data.get("area_name"))
        if part
    )
    lines = [f"状态：{status_text}"]
    if area:
        lines.append(f"分区：{area}")
    live_time = data.get("live_time") or ""
    if status == 1 and isinstance(live_time, str) and not live_time.startswith("0000"):
        lines.append(f"开播：{live_time}")

    real_id = data["room_id"]
    cover = data.get("keyframe") if status == 1 else ""
    cover = cover or data.get("user_cover") or ""
    return {
        "label": "B站直播间",
        "title": data.get("title") or "未设置标题",
        "author": author,
        "desc": "",
        "lines": lines,
        "link": f"https://live.bilibili.com/{real_id}",
        "cover": _normalize_pic(cover),
        "images": [],
    }


async def _fetch_dynamic(dyn_id: str) -> dict:
    """图文动态：x/polymer/web-dynamic/v1/detail 接口，返回统一结构。"""
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
            params={"id": dyn_id, "features": config._DYNAMIC_FEATURES},
            headers=config._HEADERS,
        )
    item = _dynamic_item(resp)

    modules = item.get("modules") or {}
    author = modules.get("module_author") or {}
    stat = modules.get("module_stat") or {}

    like = ((stat.get("like") or {}).get("count") or 0)
    comment = ((stat.get("comment") or {}).get("count") or 0)
    forward = ((stat.get("forward") or {}).get("count") or 0)

    desc, images, article_body = _extract_dynamic_content(item)
    cover = images[0] if images else ""

    first_line = (desc.split("\n")[0] if desc else "").strip()
    title = (first_line[:40] if first_line else "(图文动态)")

    return {
        "label": "B站图文动态",
        "is_video": item.get("type") == "DYNAMIC_TYPE_AV" or (
            (modules.get("module_dynamic") or {}).get("major") or {}
        ).get("type") == "MAJOR_TYPE_ARCHIVE",
        "title": title,
        "author": author.get("name") or "未知",
        "desc": desc,
        "article_body": article_body,
        "lines": [
            f"发布：{_fmt_time(author.get('pub_ts'))}",
            f"点赞 {_fmt_count(like)}　评论 {_fmt_count(comment)}　转发 {_fmt_count(forward)}",
        ],
        "link": f"https://t.bilibili.com/{dyn_id}",
        "cover": cover,
        "images": images,
    }


async def _fetch_article(cv_id: str) -> dict:
    """专栏：先用 viewinfo 拿标题/作者/统计/封面，再尽量取完整正文（走 opus）。"""
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.bilibili.com/x/article/viewinfo",
            params={"id": cv_id},
            headers=config._HEADERS,
        )
    data = _ensure_ok(resp)

    stats = data.get("stats") or {}
    origin = data.get("origin_image_urls") or []
    imgs = data.get("image_urls") or []

    images = []
    for u in list(origin) + list(imgs):
        u = _normalize_pic(u)
        if u and u not in images:
            images.append(u)
    cover = images[0] if images else ""

    # 尽量取完整正文：专栏(read/cv) 现在会跳到 opus，用动态详情接口拿正文+图片
    desc = ""
    article_body = ""
    opus_id = await _resolve_article_opus(cv_id)
    if opus_id:
        try:
            opus_content = await _fetch_opus_content(opus_id)
            desc = opus_content.get("text") or ""
            article_body = opus_content.get("article_body") or ""
            for u in opus_content.get("images") or []:
                if u not in images:
                    images.append(u)
        except Exception:
            pass

    return {
        "label": "B站专栏",
        "title": (data.get("title") or "未知标题").strip(),
        "author": data.get("author_name") or "未知",
        "desc": desc,
        "article_body": article_body,
        "lines": [
            f"阅读 {_fmt_count(stats.get('view'))}　点赞 {_fmt_count(stats.get('like'))}　投币 {_fmt_count(stats.get('coin'))}",
            f"收藏 {_fmt_count(stats.get('favorite'))}　评论 {_fmt_count(stats.get('reply'))}　分享 {_fmt_count(stats.get('share'))}",
        ],
        "link": f"https://www.bilibili.com/read/cv{cv_id}",
        "cover": cover,
        "images": images,
    }


async def _fetch_space(mid: str) -> dict:
    """用户空间：公开资料卡，返回昵称、签名、等级和粉丝等基本数据。"""
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        resp = await client.get(
            "https://api.bilibili.com/x/web-interface/card",
            params={"mid": mid, "photo": "true"},
            headers=config._HEADERS,
        )
    data = _ensure_ok(resp, kind="space")
    return _space_profile(data)


def _space_counts(data: dict, card: dict) -> list[str]:
    """保留真实的零值。关注数取自 attention，不能用是否已关注的布尔值。"""
    lines = []
    fans = data.get("follower")
    if fans is None:
        fans = card.get("fans")
    following = card.get("attention")
    relation = []
    if fans is not None:
        relation.append(f"粉丝 {_fmt_count(fans)}")
    if following is not None:
        relation.append(f"关注 {_fmt_count(following)}")
    if relation:
        lines.append("　".join(relation))

    works = []
    if data.get("archive_count") is not None:
        works.append(f"投稿 {_fmt_count(data.get('archive_count'))}")
    if data.get("article_count"):
        works.append(f"专栏 {_fmt_count(data.get('article_count'))}")
    if data.get("like_num") is not None:
        works.append(f"获赞 {_fmt_count(data.get('like_num'))}")
    if works:
        lines.append("　".join(works))
    return lines


def _space_level_and_sex(card: dict) -> str:
    profile = []
    level = dict_at(card, "level_info").get("current_level")
    if level is not None:
        profile.append(f"等级：Lv{level}")
    sex = card.get("sex")
    if sex in ("男", "女"):
        profile.append(f"性别：{sex}")
    return "　".join(profile)


def _space_badges(card: dict) -> list[str]:
    lines = []
    official = dict_at(card, "Official") or dict_at(card, "official")
    title = str(official.get("title") or "").strip()
    if title and official.get("type", -1) not in (-1, "-1"):
        lines.append(f"认证：{title}")
    vip = dict_at(card, "vip")
    text = str(dict_at(vip, "label").get("text") or "").strip()
    if vip.get("status") == 1 and text:
        lines.append(f"会员：{text}")
    return lines


def _space_profile(data: dict) -> dict:
    """把用户资料卡转换成预览使用的字段。"""
    card = dict_at(data, "card")
    user_id = str(card.get("mid") or "").strip()
    if not user_id:
        raise BilibiliError("没有找到这个 B 站用户")
    name = str(card.get("name") or "").strip() or "未知用户"
    lines = [f"UID：{user_id}"]
    if profile := _space_level_and_sex(card):
        lines.append(profile)
    lines.extend(_space_counts(data, card))
    lines.extend(_space_badges(card))
    return {
        "label": "B站用户",
        "title": name,
        "author": name,
        "desc": str(card.get("sign") or "").strip(),
        "lines": lines,
        "link": f"https://space.bilibili.com/{user_id}",
        "cover": _normalize_pic(card.get("face")),
        "images": [],
    }


def _ensure_ok(resp: httpx.Response, *, kind: str = "") -> dict:
    """每个响应只解码一次。HTTP 成功后仍需检查业务码和数据形状。"""
    if resp.status_code != 200:
        raise BilibiliError(f"B 站接口请求失败（HTTP {resp.status_code}），请稍后重试。")
    try:
        payload = resp.json()
    except (ValueError, RecursionError) as exc:
        raise BilibiliError(_INCOMPLETE) from exc
    code = payload.get("code") if isinstance(payload, dict) else None
    if type(code) is not int:
        raise BilibiliError(_INCOMPLETE)
    if code == 62012 and kind == "video":
        raise BilibiliError(
            "这个 B 站视频暂时无法查看：可能已删除、稿件不可见或审核中，"
            "也可能是当前账号权限不足（code 62012）"
        )
    if code == -404 and kind == "space":
        raise BilibiliError("没有找到这个 B 站用户")
    if code != 0:
        reason = {-400: "请求错误", -404: "内容不存在或已失效（not found）"}.get(code, "请稍后重试")
        raise BilibiliError(f"获取 B 站信息失败，{reason}（code {code}）")
    data = payload.get("data")
    if not isinstance(data, dict) or not data:
        raise BilibiliError(_INCOMPLETE)
    return data


def _dynamic_item(resp: httpx.Response) -> dict:
    """专栏和图文动态共用同一个详情接口。"""
    item = dict_at(_ensure_ok(resp), "item")
    if not item or not dict_at(item, "modules"):
        raise BilibiliError(_INCOMPLETE)
    return item


# 下载封面

async def _download_cover(url: str):
    """下载封面图，成功返回图片字节，失败返回 None（不影响发文字）。"""
    url = _normalize_pic(url)
    if not url:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=15, follow_redirects=True, trust_env=False
        ) as client:
            resp = await client.get(url, headers=config._HEADERS)
        if resp.status_code == 200:
            return resp.content
    except httpx.HTTPError:
        pass
    return None


def _result_to_text(result: dict) -> str:
    """把统一结构拼成「信息卡片」的文字详情。"""
    # 用户卡的标题已经是昵称，不再重复一行「UP主」。
    if result.get("label") == "B站用户":
        parts = [f"{result['label']}：{result['title']}"]
        desc_label = "签名"
    elif not result.get("author"):
        # 活动页、专题页通常没有 UP 主，不要空出一行「UP主：」。
        parts = [f"{result['label']}：{result['title']}"]
        desc_label = "简介"
    else:
        author_label = "主播" if result["label"] == "B站直播间" else "UP主"
        parts = [f"{result['label']}：{result['title']}", f"{author_label}：{result['author']}"]
        desc_label = "简介"
    parts.extend(result.get("lines") or [])
    desc = result.get("desc") or ""
    if desc:
        desc = " ".join(desc.split())
        if len(desc) > 200:
            desc = desc[:200] + "…"
        parts.append(f"{desc_label}：{desc}")
    if result.get("label") in ("B站图文动态", "B站专栏") and not result.get("is_video"):
        ai_line = content_summary.format_ai_summary_line(result.get("ai_summary"))
        if ai_line:
            parts.append(ai_line)
    if result.get("link"):
        parts.append(f"链接：{result['link']}")
    return "\n".join(parts)


def _build_forward_text(result: dict) -> str:
    """拼「合并转发（聊天记录）」里的正文：完整内容 + 链接。"""
    parts = []
    if result["label"] == "B站专栏":
        title = (result.get("title") or "").strip()
        if title:
            parts.append(title)
    if result.get("label") in ("B站图文动态", "B站专栏") and not result.get("is_video"):
        ai_line = content_summary.format_ai_summary_line(result.get("ai_summary"))
        if ai_line:
            parts.append(ai_line)
    desc = (result.get("desc") or "").strip()
    if desc:
        parts.append(desc)
    link = (result.get("link") or "").strip()
    if link:
        parts.append(link)
    return "\n\n".join(parts)


# 合并转发（聊天记录）发送

async def _send_forward(bot: Bot, event: MessageEvent, result: dict) -> bool:
    """转发正文和配图，保留本站的下载方式。"""
    return await send_article_forward(bot, event, result, _build_forward_text(result), _download_cover)
