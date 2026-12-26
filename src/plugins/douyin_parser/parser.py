"""douyin_parser 的链接提取与作品解析。

集中放：从消息里找抖音链接、识别作品 ID/类型、解析页面内嵌 JSON、抓取作品。

本插件的阅读主线：分享网址/卡片 → 还原作品编号 → 先解析分享页，未取得作品时回退到详情接口 → 统一作品字段 → 回复文字和媒体。
文件按链接识别、网络抓取、字段整理、消息格式分段；先从 _fetch 开头的主请求函数追调用即可。
下划线开头的函数是插件内部助手函数，不能仅凭名字认为它会自动执行。
"""

# json：解析页面里内嵌的 JSON
import json
# re：正则表达式，用来从链接 / 页面里抠出作品信息
import re

# urlparse / parse_qs：解析链接，从路径或查询参数里取作品 ID
from urllib.parse import parse_qs, unquote as _unquote, urlparse

# httpx：发 HTTP 请求（跟随重定向、抓页面、下载封面）
import httpx

from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.log import logger

from src.bot_core.share_card import (
    link_host,
    card_urls, dict_at, dicts_by_level, first_reference,
    message_card_urls, strings_in as _strings_in,
    extract_js_object as _extract_js_object, loads_page_state as _safe_json_loads,
)

from . import config


# 第二部分：从消息里收集所有「文本」（含 json 小程序卡片里的字符串）

def _iter_text_values(event: MessageEvent):
    """遍历整条消息里所有片段，把里面每一个字符串都交出来。

    扫描 text / json / xml / share。图片(image)、表情(face) 等片段的 data 里
    可能有随机字符串，恰好撞上链接规则会造成误判，所以一律跳过。
    """
    for seg in event.get_message():
        if seg.type not in ("text", "json", "xml", "share"):
            continue
        for value in seg.data.values():
            # QQ 卡片可能把中文与斜杠编码成 JSON 转义；解码后再找分享内容。
            if seg.type == "json" and isinstance(value, str):
                try:
                    value = json.loads(value)
                except (ValueError, TypeError):
                    pass
            yield from _strings_in(value)


def _is_douyin_url(url: str) -> bool:
    return bool(config._HOST_RE.search(link_host(url)))


def _clean_url(url: str) -> str:
    """清理链接：去首尾空白。"""
    if not isinstance(url, str):
        return ""
    return url.strip()


# 零宽字符偶尔会出现在复制分享文本里，把短链和后面的口令粘在一起。
_INVISIBLE_CHARS = dict.fromkeys(map(ord, "​‌‍﻿"))

# 短链有效部分只有「域名 + 一段口令」，后面若粘上 a@b.Xy 之类要裁掉。
_SHORTLINK_RE = re.compile(
    r"(https?://(?:www\.)?v\.douyin\.com/)([A-Za-z0-9_-]+)/?",
    re.I,
)

# QQ 卡片有时把真正的抖音地址百分号编码后塞进 pfurl 等跳转参数。
_ENCODED_URL_RE = re.compile(
    r"https?%3A%2F%2F(?:(?:www|v|m)\.)?(?:douyin|iesdouyin)\.com(?:%2F|%3F)[A-Za-z0-9_\-%\.]+",
    re.I,
)

# 小程序卡片可能只给客户端 schema，不给 https 链接。
_AWEME_SCHEME_RE = re.compile(
    r"(?:snssdk\d+|aweme)://(?:aweme/)?detail/(\d+)",
    re.I,
)


def _strip_invisible(text: str) -> str:
    """去掉零宽字符，避免短链和后口令被粘成一个无效地址。"""
    if not isinstance(text, str):
        return ""
    return text.translate(_INVISIBLE_CHARS)


def _aweme_share_url(aweme_id: str) -> str:
    """只有作品编号时，先按视频分享页构造；抓取时仍会同时尝试图文路径。"""
    return f"https://www.iesdouyin.com/share/video/{aweme_id}/"


def _normalize_found_url(url: str) -> str:
    """规范化抽到的地址：去空白/零宽字符，解码百分号，裁短链口令。"""
    url = _strip_invisible(_clean_url(url))
    if not url:
        return ""
    if "%3A%2F%2F" in url.upper():
        url = _strip_invisible(_clean_url(_unquote(url)))
    url = url.rstrip(config._TRAILING_PUNCT)
    matched = _SHORTLINK_RE.match(url)
    if matched:
        return f"{matched.group(1)}{matched.group(2)}/"
    return url


def _unwrap_urls(url: str, _seen=None):
    """展开跳转参数里嵌套的 http(s) 地址，例如 QQ middle.html?pfurl=..."""
    seen = set() if _seen is None else _seen
    url = _clean_url(url)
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
            candidate = _unquote(str(raw))
            if "://" not in candidate and "%3A%2F%2F" in candidate.upper():
                candidate = _unquote(candidate)
            if candidate.startswith(("http://", "https://")):
                yield from _unwrap_urls(candidate, seen)


def _expand_card_url(value: str):
    """卡片字段既可能直接是抖音链接，也可能是带编码跳转的 QQ 中转页。"""
    value = _clean_url(value)
    if not value:
        return
    yield value
    yield from _unwrap_urls(value)
    yield from _find_urls(value)


def _find_urls(text: str):
    """从一段文字里找出所有抖音链接，返回去重后的列表。

    同时处理：普通 https 链接、粘在短链后的口令、零宽字符、百分号编码，
    以及 snssdk / aweme 客户端 schema。
    """
    if not isinstance(text, str) or not text:
        return []
    text = _strip_invisible(text)
    urls = []
    seen = set()

    def add(url: str) -> None:
        for item in _unwrap_urls(_normalize_found_url(url)):
            item = _normalize_found_url(item)
            if _is_douyin_url(item) and item not in seen:
                seen.add(item)
                urls.append(item)

    for match in config._URL_RE.finditer(text):
        add(match.group(0).rstrip(config._TRAILING_PUNCT))
    for match in _ENCODED_URL_RE.finditer(text):
        add(_unquote(match.group(0)))
    for match in _SHORTLINK_RE.finditer(text):
        add(f"{match.group(1)}{match.group(2)}/")
    for match in _AWEME_SCHEME_RE.finditer(text):
        add(_aweme_share_url(match.group(1)))
    return urls


def _find_article_share_codes(text: str) -> list[dict]:
    """识别文章口令里的标题和口令；这里只识别，不声称已取得文章正文。"""
    if not isinstance(text, str):
        return []
    codes = []
    seen = set()
    for match in config._ARTICLE_SHARE_CODE_RE.finditer(text):
        token = match.group("token")
        if token not in seen:
            seen.add(token)
            codes.append({
                "title": (match.group("square_title") or match.group("corner_title")).strip(),
                "token": token,
                "text": text.strip(),
            })
    return codes


def _iter_article_share_codes(event: MessageEvent):
    """先合并消息中的文字片段，再查卡片里的字符串，按口令去重。"""
    # QQ 可能把一段复制内容拆成多个 text 片段，规则和处理器要使用同一份识别结果。
    message_text = "".join(
        seg.data.get("text", "") for seg in event.get_message()
        if seg.type == "text" and isinstance(seg.data.get("text"), str)
    )
    seen = set()
    for text in (message_text, *_iter_text_values(event)):
        for code in _find_article_share_codes(text):
            if code["token"] not in seen:
                seen.add(code["token"])
                yield code


def _looks_douyin(text: str) -> bool:
    """使用与处理器一致的短链、分享口令和客户端链接识别，避免只提到域名就触发。"""
    return bool(_find_urls(text))


# 第三部分：专门从小程序卡片里提取跳转链接（qqdocurl / jumpUrl / url）

def _extract_card_urls_from(value):
    """先取卡片跳转字段，再按本站规则处理每个地址。"""
    for url in card_urls(value):
        yield from _expand_card_url(url)


def _iter_card_urls(event: MessageEvent):
    """遍历整条消息的 json / xml / share 片段，把「卡片跳转链接」都交出来。"""
    yield from message_card_urls(event.get_message(), _extract_card_urls_from, expand=_expand_card_url)


def first_url(event: MessageEvent) -> str:
    """卡片优先，正文中的特殊口令和短链由 _find_urls 统一解析。"""
    def from_card(raw: str) -> str | None:
        url = _normalize_found_url(raw)
        return url if _is_douyin_url(url) else None

    return first_reference(_iter_card_urls(event), _iter_text_values(event), from_card, _find_urls) or ""


def _has_douyin(event: MessageEvent) -> bool:
    """规则函数：消息里是否出现了抖音相关内容。"""
    if config._DEBUG:
        segs = [seg.type for seg in event.get_message()]
        logger.info(f"[douyin-debug] 收到消息类型: {segs!r}")

    for url in _iter_card_urls(event):
        if _is_douyin_url(url):
            return True

    for text in _iter_text_values(event):
        if _looks_douyin(text):
            return True
    return next(_iter_article_share_codes(event), None) is not None


# 第四部分：从链接里取作品 ID 和类型（video / note）

def _extract_id_and_type(url: str):
    """从链接里提取 (作品ID, 类型)：video / note / article，未知时返回 None。"""
    if not url:
        return None, None
    parsed = urlparse(url)
    path = parsed.path or ""

    m = re.search(r"/article/(\d+)", path, re.IGNORECASE)
    if m:
        return m.group(1), "article"

    # /note/、/share/note/、/share/slides/ 是图文（slides 是老式图文分享路径）
    m = re.search(r"/(?:note|slides)/(\d+)", path, re.IGNORECASE)
    if m:
        return m.group(1), "note"

    # /video/ 或 /share/video/ 是视频
    m = re.search(r"/video/(\d+)", path, re.IGNORECASE)
    if m:
        return m.group(1), "video"

    # 兜底：从查询参数里找（modal_id / aweme_id / item_id / video_id / note_id）
    query = parse_qs(parsed.query)
    for key in ("modal_id", "aweme_id", "item_id", "video_id", "note_id"):
        values = query.get(key)
        if values and values[0].strip():
            return values[0].strip(), "video"  # 默认按视频处理，后面自动识别图文

    # 再兜底：路径里出现 15 位以上的数字，当作品 ID 用
    m = re.search(r"/(\d{15,})", path)
    if m:
        return m.group(1), "video"
    return None, None


# 第五部分：解析页面里的内嵌 JSON（_ROUTER_DATA / RENDER_DATA）

def _extract_render_data(page_html: str):
    """老式分享页会把数据放进 <script id="RENDER_DATA"> 里，内容是 URL 编码的 JSON。"""
    for m in re.finditer(
        r'<script[^>]*id=["\']RENDER_DATA["\'][^>]*>(.*?)</script>',
        page_html,
        re.S,
    ):
        raw = m.group(1).strip()
        if not raw:
            continue
        data = _safe_json_loads(_unquote(raw))
        if isinstance(data, dict):
            return data
    return None


def _is_aweme_like(node) -> bool:
    """判断一个字典「长得像」一个抖音作品（aweme）对象。"""
    if not isinstance(node, dict):
        return False
    has_id = bool(node.get("aweme_id") or node.get("awemeId"))
    has_content = any(k in node for k in ("desc", "author", "video", "images", "statistics", "article_info"))
    return has_id and has_content


def _find_item(payload, aweme_id: str = ""):
    """从外向内查找指定作品，跳过网页推荐的其他作品。"""
    for node in dicts_by_level(payload):
        if not _is_aweme_like(node):
            continue
        node_id = str(node.get("aweme_id") or node.get("awemeId") or "")
        if not aweme_id or node_id == aweme_id:
            return node
    return None


# 第六部分：把作品对象转成统一格式的字典

def _to_int(value, default=0) -> int:
    """把可能是字符串/数字的值转成 int，失败返回默认值。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _pick_best_url(url_list):
    """从一组候选 URL 里挑一个可用的：优先 https，其次优先 jpeg/jpg（清晰度较高）。"""
    if not isinstance(url_list, list) or not url_list:
        return ""
    candidates = []
    for u in url_list:
        if isinstance(u, str) and u.strip():
            candidates.append(u.strip())
    if not candidates:
        return ""
    # 优先 jpeg/jpg（图文清晰度最高）
    for u in candidates:
        if ".jpeg" in u or ".jpg" in u:
            return u.replace("http://", "https://")
    return candidates[0].replace("http://", "https://")


def _pick_cover(item: dict) -> str:
    """原图没有可用地址时再取普通封面。"""
    video = dict_at(item, "video")
    return _pick_best_url(dict_at(video, "origin_cover").get("url_list")) or _pick_best_url(
        dict_at(video, "cover").get("url_list")
    )


def _pick_video_url(video: dict) -> str:
    """按播放地址、下载地址、各清晰度的顺序取第一个可用的视频。"""
    for key in ("play_addr", "download_addr"):
        url = _pick_best_url(dict_at(video, key).get("url_list"))
        if url:
            return url
    for rate in _list_items(dict_at(video).get("bit_rate")):
        url = _pick_best_url(dict_at(rate, "play_addr").get("url_list"))
        if url:
            return url
    return ""


def _list_items(value: object):
    """只处理正常的对象列表，跳过空项或格式不对的数组元素。"""
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item


def _image_urls(values: object, *, article: bool = False) -> list[str]:
    """按网页顺序保留每张图的首选地址。文章和图文使用不同的地址字段。"""
    images = {}
    for image in _list_items(values):
        if article:
            for key in ("ai_high_image_url", "high_image_url", "origin_image_url", "markdown_url"):
                url = image.get(key)
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    images[url] = None
                    break
        else:
            url = _pick_best_url(image.get("url_list"))
            if url:
                images[url] = None
    return list(images)


def _parse_article(item: dict) -> dict:
    """读取文章的两个 JSON 字符串：正文 Markdown 与配图清单。"""
    article = item.get("article_info")
    if not isinstance(article, dict):
        raise ValueError("抖音未返回文章正文，请打开原链接查看。")
    content = article.get("article_content")
    if isinstance(content, str):
        content = _safe_json_loads(content)
    if not isinstance(content, dict) or not isinstance(content.get("markdown"), str):
        raise ValueError("抖音未返回可读取的文章正文，请打开原链接查看。")
    body = content["markdown"].strip()
    if not body:
        raise ValueError("抖音返回的文章正文为空，请打开原链接查看。")

    # fe_data 是文章的展示信息，里面的 image_list 对应正文插图的高清版本。
    display = article.get("fe_data")
    if isinstance(display, str):
        display = _safe_json_loads(display)
    images = _image_urls(dict_at(display).get("image_list"), article=True)
    poster = content.get("head_poster_list")
    cover = _pick_best_url(poster.get("url_list")) if isinstance(poster, dict) else ""
    return {
        "title": article.get("article_title") or item.get("desc") or "未知标题",
        "body": body,
        "images": images,
        "cover": cover or (images[0] if images else ""),
        "article_partial": article.get("has_more") in (True, 1, "1", "true"),
    }


def _parse_item(item: dict, aweme_id: str = "") -> dict:
    """网页和详情接口共用作品字段。文章单独读取正文，始终禁止混入视频。"""
    author = dict_at(item, "author")
    stat = dict_at(item, "statistics")
    video = dict_at(item, "video")
    images = _image_urls(item.get("images"))
    aid = str(aweme_id or item.get("aweme_id") or item.get("awemeId") or "")
    result = {
        "aweme_id": aid,
        "desc": item.get("desc") or item.get("title") or "",
        "author": author.get("nickname") or author.get("nickName") or "",
        "signature": author.get("signature") or "",
        "digg": _to_int(stat.get("digg_count")),
        "comment": _to_int(stat.get("comment_count")),
        "share": _to_int(stat.get("share_count")),
        "collect": _to_int(stat.get("collect_count")),
        "play": _to_int(stat.get("play_count")),
        "create_time": _to_int(item.get("create_time"), 0),
        "duration": _to_int(video.get("duration")) // 1000,
        "cover": _pick_cover(item),
        "video_url": _pick_video_url(video),
        "images": images,
        "music": dict_at(item, "music").get("title") or "",
        "is_images": bool(images),
        "url": "",
    }
    # 文章也是作品，但没有可播放的视频；不能因为缺少图片就误标为视频。
    if isinstance(item.get("article_info"), dict) or _to_int(item.get("aweme_type")) == 163:
        result.update(_parse_article(item))
        result.update({"is_article": True, "is_images": bool(result["images"]),
                       "desc": result["title"], "video_url": "", "duration": 0,
                       "url": f"https://www.douyin.com/article/{aid}" if aid else ""})
    elif aid:
        kind = "note" if result["is_images"] else "video"
        result["url"] = f"https://www.douyin.com/{kind}/{aid}"
    return result


# 第七部分：匿名 ttwid 注册（详情接口兜底用）

async def _register_ttwid(client: httpx.AsyncClient):
    """注册匿名 ttwid cookie，返回 ttwid 值，失败返回 None。

    抖音详情 JSON 接口自 2026 年起要求携带 ttwid，否则可能返回空。
    流程：POST 注册接口拿 ticket -> GET 回调接口，回调响应里 Set-Cookie 带上 ttwid。
    """
    try:
        resp = await client.post(
            "https://ttwid.bytedance.com/ttwid/union/register/",
            json={
                "region": "cn",
                "aid": 1768,
                "needFid": False,
                "service": "www.ixigua.com",
                "migrate_info": {},
                "cbUrlProtocol": "https",
                "union": True,
            },
        )
        data = resp.json()
        redirect_url = data.get("redirect_url") or ""
        if "ticket=" not in redirect_url:
            return None
        ticket = redirect_url.split("ticket=", 1)[1].split("&", 1)[0]
        await client.get(
            f"https://www.ixigua.com/ttwid/union/register/callback/?aid=1768&ticket={ticket}",
            follow_redirects=False,
        )
        # 回调会同时 Set-Cookie 出两个 ttwid（.bytedance.com 和 .ixigua.com），
        # 直接 client.cookies.get("ttwid") 会因重名抛 CookieConflict，所以遍历 jar 取第一个。
        for cookie in client.cookies.jar:
            if cookie.name == "ttwid" and cookie.value:
                return cookie.value
    except Exception:  # noqa: BLE001 —— 注册失败就返回 None，不影响主流程
        return None


async def _fetch_detail_api(aweme_id: str):
    """兜底：从抖音详情 JSON 接口拿作品数据，必要时先注册 ttwid。"""
    api_url = (
        "https://www.douyin.com/aweme/v1/web/aweme/detail/"
        f"?aweme_id={aweme_id}"
        "&device_platform=webapp&aid=6383&channel=channel_pc_web"
    )
    headers = dict(config._HEADERS)

    for attempt in range(2):
        try:
            async with httpx.AsyncClient(
                timeout=config._TIMEOUT, follow_redirects=True, headers=headers
            ) as client:
                resp = await client.get(api_url)
                if resp.status_code == 200 and resp.text.strip():
                    data = resp.json()
                    ad = data.get("aweme_detail")
                    if ad:
                        return ad
                    if config._DEBUG:
                        logger.info(f"[douyin-debug] 详情接口无 aweme_detail: status_code={data.get('status_code')}")
                if attempt == 0:
                    ttwid = await _register_ttwid(client)
                    if ttwid:
                        headers["Cookie"] = f"ttwid={ttwid}"
                        continue
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[douyin] 详情接口请求失败：{type(exc).__name__}")
            break
    return None


# 第八部分：抓取作品（跟随重定向 -> 拿 HTML/接口 -> 解析）

async def _resolve_share_url(url: str) -> str:
    """跟随重定向，返回最终落地地址。"""
    async with httpx.AsyncClient(timeout=config._TIMEOUT, follow_redirects=True) as client:
        resp = await client.get(url, headers=config._HEADERS)
    return str(resp.url)


def _check_blocked(page_html: str):
    """页面显示「作品打不开」之类的字样时，返回命中的提示词。"""
    for marker in config._INACCESSIBLE_MARKERS:
        if marker in page_html:
            return marker
    return None


def _item_from_share_html(page_html: str, aweme_id: str):
    """从分享页 HTML 里取出目标作品。页面壳上的「请先登录」不影响已经嵌好的数据。"""
    if not page_html:
        return None
    payload = None
    for marker in ("window._ROUTER_DATA", "_ROUTER_DATA", "window.__INITIAL_STATE__"):
        payload = _extract_js_object(page_html, marker)
        if payload:
            break
    if payload is None:
        payload = _extract_render_data(page_html)
    return _find_item(payload, aweme_id)


async def _fetch_from_share_page(aweme_id: str, content_type: str):
    """请求 iesdouyin 分享落地页，解析 _ROUTER_DATA / RENDER_DATA，返回作品对象。

    不带 cookie 的第一次响应经常只有页面壳，并在 Set-Cookie 里写入 ttwid。
    同一客户端立刻再请求一次，才会在 HTML 里带上作品。
    """
    # 长文章网页不使用 iesdouyin/share/article（实测为 404）。
    # 网页可能仅返回网站配置；没有目标作品数据时继续走原有详情接口。
    if content_type == "article":
        urls_to_try = [f"https://www.douyin.com/article/{aweme_id}"]
    else:
        urls_to_try = [f"https://www.iesdouyin.com/share/{content_type}/{aweme_id}/"]
    # 类型识别可能不准（图文作品也可能被当成 video），所以把两种路径都试一遍
    other = "note" if content_type == "video" else "video"
    urls_to_try.append(f"https://www.iesdouyin.com/share/{other}/{aweme_id}/")

    async with httpx.AsyncClient(timeout=config._TIMEOUT, follow_redirects=True) as client:
        for url in urls_to_try:
            # 页面壳允许同一客户端再读一次。网络失败或已明确不可访问时直接试下一条地址。
            for _ in range(2):
                try:
                    resp = await client.get(url, headers=config._HEADERS)
                except httpx.HTTPError as exc:
                    logger.warning(f"[douyin] 请求分享页失败：{type(exc).__name__}")
                    break
                page_html = resp.text
                item = _item_from_share_html(page_html, aweme_id)
                if item:
                    return item
                if _check_blocked(page_html):
                    break
    return None


async def _fetch_slides_info(aweme_id: str):
    """分享页没有作品时，向公开的 slidesinfo 接口要同一条视频或图文。

    普通视频不带 request_source；图文需要 request_source=200。
    只接受编号一致的那一条，避免把推荐内容当成这条分享。
    """
    urls = (
        "https://www.iesdouyin.com/web/api/v2/aweme/slidesinfo/"
        f"?aweme_ids=%5B{aweme_id}%5D",
        "https://www.iesdouyin.com/web/api/v2/aweme/slidesinfo/"
        f"?aweme_ids=%5B{aweme_id}%5D&request_source=200",
    )
    try:
        async with httpx.AsyncClient(
            timeout=config._TIMEOUT, follow_redirects=True, headers=dict(config._HEADERS)
        ) as client:
            for url in urls:
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as exc:
                    logger.warning(f"[douyin] slidesinfo 请求失败：{type(exc).__name__}")
                    continue
                if resp.status_code != 200 or not resp.content:
                    continue
                try:
                    data = resp.json()
                except ValueError:
                    continue
                details = data.get("aweme_details") if isinstance(data, dict) else None
                if not isinstance(details, list):
                    continue
                for item in details:
                    if isinstance(item, dict) and str(item.get("aweme_id") or item.get("awemeId") or "") == aweme_id:
                        return item
    except httpx.HTTPError as exc:
        logger.warning(f"[douyin] slidesinfo 请求失败：{type(exc).__name__}")
    return None


async def _fetch_info(url: str) -> dict:
    """主解析入口：任意抖音链接 -> 统一格式的作品详情字典。"""
    # 1) 短链接先跟随重定向，拿到真实地址
    real_url = url
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":", 1)[0]
    if host == "v.douyin.com" or "v.douyin.com" in host:
        try:
            real_url = await _resolve_share_url(url)
        except httpx.HTTPError as exc:
            raise ValueError("抖音短链接暂时打不开，请稍后重试或发送完整的作品链接。") from exc

    # 2) 从真实地址里取作品 ID 和类型
    aweme_id, content_type = _extract_id_and_type(real_url)
    if not aweme_id:
        raise ValueError("未能从链接中解析出抖音作品 ID，请重新复制完整的作品链接。")

    if config._DEBUG:
        logger.info(f"[douyin-debug] 作品ID={aweme_id} 类型={content_type}")

    # 3) 首选：分享落地页 _ROUTER_DATA / RENDER_DATA
    item = await _fetch_from_share_page(aweme_id, content_type)
    page_error = None
    if item:
        try:
            return _parse_item(item, aweme_id)
        except ValueError as exc:
            # 文章分享页可能只给标题和预览字段，缺正文时仍要尝试后面的接口。
            page_error = exc

    # 4) 分享页没给出作品时，用 slidesinfo。图文和视频都能从这里拿到。
    slides = await _fetch_slides_info(aweme_id)
    if slides:
        try:
            return _parse_item(slides, aweme_id)
        except ValueError as exc:
            page_error = page_error or exc

    # 5) 兜底：详情 JSON 接口（必要时自动注册 ttwid）
    ad = await _fetch_detail_api(aweme_id)
    if ad and str(ad.get("aweme_id") or ad.get("awemeId") or "") == aweme_id:
        return _parse_item(ad, aweme_id)

    if page_error:
        raise page_error
    raise ValueError(
        "暂时读不到抖音作品内容，请确认原链接可以打开，或稍后重试。"
    )
