"""xianyu_parser 的链接提取与商品解析。

集中放：从消息里收集闲鱼链接（含小程序卡片）、短链还原、调闲鱼 H5 接口、
整理标题/价格/图集、格式化与下载/合并转发。

本插件的阅读主线：分享短链/商品页 → 还原 itemId → 闲鱼 H5 接口 → 商品预览。
文件按链接识别、网络抓取、字段整理、消息格式分段；先从 _fetch 开头的主请求函数追调用即可。
下划线开头的函数是插件内部助手函数，不能仅凭名字认为它会自动执行。
"""

# hashlib：闲鱼 H5 接口的 sign = md5(token & t & appKey & data)
import hashlib
# json：解析小程序卡片 / 接口 JSON
import json
# re：正则表达式，用来从消息和短链页里抠出链接
import re
# time：接口签名需要毫秒时间戳
import time

# html.unescape：把 HTML 实体（如 &amp;）还原成普通字符（卡片链接里可能出现）
from html import unescape as _unescape

# urlparse / parse_qs：解析链接，从路径或查询参数里取 itemId
from urllib.parse import parse_qs, unquote, urlparse

# httpx：发 HTTP 请求（短链页、闲鱼接口、下载商品图）
import httpx

from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.log import logger
from src.bot_core.qq_outbound import send_text_images

from src.bot_core.share_card import card_urls, link_host, message_card_urls, strings_in as _strings_in

from . import config


# 从消息里收集所有「文本」（含 json 小程序卡片里的字符串）

def _iter_text_values(event: MessageEvent):
    """遍历整条消息里所有片段，把里面每一个字符串都交出来。

    QQ 小程序卡片在 OneBot V11 里是 type="json" 的片段，
    卡片里的链接藏在 data["data"] 这个 JSON 字符串里，
    所以不能只看 event.get_plaintext()（那只看得到纯文字）。
    只扫 text / json 两种片段，图片和表情里的随机字符串不要拿来匹配链接。
    """
    for seg in event.get_message():
        if seg.type not in ("text", "json"):
            continue
        for value in seg.data.values():
            yield from _strings_in(value)


def _clean_url(url: str) -> str:
    """清理链接：去首尾空白 + 还原 HTML 实体（如 &amp; -> &）。"""
    if not isinstance(url, str):
        return ""
    return _unescape(url.strip()).replace("\\/", "/")


def _host_of(url: str) -> str:
    return link_host(url)


def _is_tb_short_host(host: str) -> bool:
    """淘宝/闲鱼 App「复制链接」常用的短链域名。"""
    return host in {"m.tb.cn", "e.tb.cn"} or host.endswith(".m.tb.cn") or host.endswith(".e.tb.cn")


def _is_xianyu_item_host(host: str) -> bool:
    """闲鱼商品页域名：goofish.com 以及老的 2.taobao.com。"""
    if not host:
        return False
    if host == "goofish.com" or host.endswith(".goofish.com"):
        return True
    return host in {"2.taobao.com", "www.2.taobao.com"}


def _is_tb_short_url(url: str) -> bool:
    """判断是不是淘宝短链。短链本身分不清淘宝还是闲鱼，要结合消息里的「闲鱼」字样。"""
    return _is_tb_short_host(_host_of(url))


def _is_direct_item_url(url: str) -> bool:
    """判断是不是已经能看出商品编号的闲鱼商品页。"""
    host = _host_of(url)
    if not _is_xianyu_item_host(host):
        return False
    if _extract_item_id(url):
        return True
    try:
        path = (urlparse(url).path or "").lower()
    except (ValueError, TypeError):
        return False
    return "/item" in path


def _has_xianyu_keyword(text: str) -> bool:
    """消息里有没有明确说这是闲鱼。淘宝短链必须靠这个词区分。"""
    low = (text or "").lower()
    return any(word.lower() in low for word in config._XIANYU_KEYWORDS)


def _looks_xianyu(text: str) -> bool:
    """判断一段文字是否「像」闲鱼分享：商品页，或「闲鱼」+ 淘宝短链。"""
    if not text:
        return False
    keyword = _has_xianyu_keyword(text)
    for url in _find_urls(text, require_keyword=False):
        if _is_direct_item_url(url):
            return True
        if keyword and _is_tb_short_url(url):
            return True
    return False


def _find_urls(text: str, *, require_keyword: bool = True):
    """从一段文字里找出闲鱼相关链接，返回去重后的列表。

    require_keyword=True 时，淘宝短链必须同一段文字里带「闲鱼」字样，
    避免把普通淘宝/天猫分享也抓进来。
    """
    urls = []
    seen = set()
    keyword = _has_xianyu_keyword(text)
    for m in config._URL_RE.finditer(text or ""):
        url = _clean_url(m.group(0).rstrip(config._TRAILING_PUNCT))
        if not url or url in seen:
            continue
        if _is_direct_item_url(url):
            seen.add(url)
            urls.append(url)
        elif _is_tb_short_url(url) and (keyword or not require_keyword):
            seen.add(url)
            urls.append(url)
    return urls


# 专门从小程序卡片里提取跳转链接（qqdocurl / jumpUrl / url）

def _extract_card_urls_from(value):
    """先取卡片跳转字段，再按本站规则处理每个地址。"""
    for url in card_urls(value):
        yield _clean_url(url)


def _iter_card_urls(event: MessageEvent):
    """遍历整条消息，把每个片段里「卡片跳转链接」都交出来。"""
    yield from message_card_urls(event.get_message(), _extract_card_urls_from, all_segments=True)


# 从链接里取 itemId

def _extract_item_id(url: str):
    """从闲鱼商品页或短链落地地址里取商品编号。

    优先查询参数 itemId / id / item_id，它们在 goofish 分享链接里最常见。
    """
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except (ValueError, TypeError):
        return None
    query = parse_qs(parsed.query)
    for key in ("itemId", "item_id", "id"):
        values = query.get(key)
        if values and str(values[0]).strip().isdigit():
            return str(values[0]).strip()
    path = parsed.path or ""
    m = re.search(r"(?:item|item\.htm)/(\d{6,20})", path, re.I)
    if m:
        return m.group(1)
    return None


# 短链还原

def _extract_short_target(page_html: str) -> str:
    """从淘宝短链页里抠出 var url = '...' 指向的真实地址。"""
    if not isinstance(page_html, str) or not page_html:
        return ""
    m = config._SHORT_TARGET_RE.search(page_html)
    if not m:
        return ""
    return _clean_url(unquote(m.group(1)))


async def _resolve_url(url: str) -> str:
    """把短链还原成带 itemId 的闲鱼商品地址；已经是商品页就原样返回。

    淘宝短链页通常不 302，而是在 HTML 里写死目标地址。所以不能只看最终 URL，
    必须解析 var url。闲鱼站点直连即可，不走境外代理，避免 SSL 被中间人打断。
    """
    url = _clean_url(url)
    if not url:
        raise ValueError("没有可解析的闲鱼链接")
    if _extract_item_id(url):
        return url

    async with httpx.AsyncClient(
        timeout=config._TIMEOUT, follow_redirects=True, trust_env=False
    ) as client:
        resp = await client.get(url, headers=config._HEADERS)

    if resp.status_code >= 400 and not resp.text:
        raise ValueError(f"请求闲鱼短链失败（HTTP {resp.status_code}）")

    target = _extract_short_target(resp.text) or str(resp.url)
    if not target:
        raise ValueError("未能从短链页面还原出闲鱼商品地址")
    return target


# 闲鱼 H5 接口（mtop）

def _mtop_sign(token: str, timestamp: str, app_key: str, data: str) -> str:
    """闲鱼网页接口签名：md5(token & 时间戳 & appKey & data 字符串)。"""
    raw = f"{token}&{timestamp}&{app_key}&{data}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _token_from_response(resp: httpx.Response, cookies) -> str:
    """从 Cookie 或接口返回的 c 字段里取出 _m_h5_tk。

    第一次没带令牌时，服务端会回 FAIL_SYS_TOKEN_EMPTY，同时种下 Cookie。
    个别网关把令牌写在 JSON 的 c 字段里：token_时间戳;enc。
    """
    tk = cookies.get("_m_h5_tk") if cookies is not None else None
    if isinstance(tk, str) and "_" in tk:
        return tk.split("_", 1)[0]
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return ""
    extra = body.get("c") if isinstance(body, dict) else ""
    if isinstance(extra, str) and ";" in extra:
        left = extra.split(";", 1)[0]
        if "_" in left:
            return left.split("_", 1)[0]
    return ""


def _mtop_ret_text(body: dict) -> str:
    """把接口 ret 数组拼成一段文字，方便判断成功或失败原因。"""
    ret = body.get("ret") if isinstance(body, dict) else None
    if isinstance(ret, list):
        return " ".join(str(item) for item in ret)
    return str(ret or "")


async def _mtop_call(api: str, version: str, payload: dict) -> dict:
    """带令牌握手调用一次闲鱼 H5 接口，返回解析后的 JSON。

    流程：随便签一次拿到 _m_h5_tk → 用 token 再签一次真正取数。
    闲鱼网关偶发 SSL 失败，所以 goofish / taobao 两个入口轮流试。
    """
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    last_error = None
    for base in config._MTOP_BASES:
        url = f"{base}/h5/{api}/{version}/"
        try:
            async with httpx.AsyncClient(
                timeout=config._TIMEOUT, follow_redirects=True, trust_env=False
            ) as client:
                t1 = str(int(time.time() * 1000))
                params = {
                    "jsv": "2.7.2",
                    "appKey": config._MTOP_APP_KEY,
                    "t": t1,
                    "sign": "0",
                    "api": api,
                    "v": version,
                    "type": "originaljson",
                    "dataType": "json",
                    "data": data,
                }
                first = await client.get(url, params=params, headers=config._MTOP_HEADERS)
                token = _token_from_response(first, client.cookies)
                if not token:
                    last_error = ValueError("闲鱼暂时无法读取商品信息，请稍后重试或打开原链接。")
                    continue
                t2 = str(int(time.time() * 1000))
                params["t"] = t2
                params["sign"] = _mtop_sign(token, t2, config._MTOP_APP_KEY, data)
                second = await client.get(url, params=params, headers=config._MTOP_HEADERS)
        except httpx.HTTPError as exc:
            last_error = exc
            logger.info(f"[xianyu] {api} {base} 请求失败：{exc}")
            continue

        try:
            body = second.json()
        except (ValueError, TypeError):
            last_error = ValueError("闲鱼接口返回的不是 JSON")
            continue
        if not isinstance(body, dict):
            last_error = ValueError("闲鱼接口返回格式异常")
            continue
        ret = _mtop_ret_text(body)
        if "SUCCESS" in ret:
            data_obj = body.get("data")
            if isinstance(data_obj, dict):
                return data_obj
            last_error = ValueError("闲鱼接口没有返回商品数据")
            continue
        if any(marker in ret for marker in config._ITEM_GONE_MARKERS):
            raise ValueError("这个闲鱼商品已删除、下架或不存在")
        last_error = ValueError(f"闲鱼接口未返回内容：{ret or second.status_code}")
    if isinstance(last_error, httpx.HTTPError):
        raise last_error
    raise last_error or ValueError("暂时无法访问闲鱼接口")


# 把接口 JSON 整理成统一字段

def _https_url(url: str) -> str:
    """把 //host 或 http:// 的图片地址补成 https，方便 QQ 下载。"""
    if not isinstance(url, str):
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url if url.startswith("https://") else ""


def _collect_images(image_infos) -> list[str]:
    """从 imageInfos 里取出原图地址，主图放最前，去掉重复。"""
    urls = []
    if not isinstance(image_infos, list):
        return urls
    majors = []
    others = []
    for item in image_infos:
        if not isinstance(item, dict):
            continue
        url = _https_url(item.get("url") or item.get("majorUrl") or "")
        if not url:
            continue
        if item.get("major"):
            majors.append(url)
        else:
            others.append(url)
    for url in majors + others:
        if url not in urls:
            urls.append(url)
    return urls


def _label_texts(data: dict) -> list[str]:
    """商品标签：成色、分类、尺码等，按发布页上的短词展示。"""
    labels = []
    rows = data.get("itemLableExtList") or data.get("itemLabelExtList") or []
    if not isinstance(rows, list):
        return labels
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "").strip()
        if text and text not in labels:
            labels.append(text)
    return labels


def _fmt_price(value) -> str:
    """价格转成「137」这种好看的写法；0 或空表示没有标价。"""
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        text = str(value).strip()
        return text
    if number <= 0:
        return ""
    if number == int(number):
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _location(data: dict) -> str:
    """地区只展示省市和区，不带精确坐标。"""
    parts = []
    for key in ("prov", "city", "area"):
        value = str(data.get(key) or "").strip()
        if value and value not in parts:
            parts.append(value)
    return " ".join(parts)


def _status_text(data: dict) -> str:
    """在售 / 已下架 / 已删除。接口用 online、pullOff、delete 三个开关。"""
    if data.get("delete") or data.get("pullOffOrDelete"):
        return "已删除"
    if data.get("pullOff") or data.get("online") is False:
        return "已下架"
    if data.get("canBuy") is False:
        return "暂不可购买"
    return "在售"


def _parse_item_info(data: dict, item_id: str) -> dict:
    """把 mtop.taobao.idle.item.info 的 data 转成回复用的统一字典。"""
    attrs = data.get("attributeMap") if isinstance(data.get("attributeMap"), dict) else {}
    images = _collect_images(data.get("imageInfos"))
    cover = _https_url(data.get("absoluteMajorPicture") or "")
    if cover and cover not in images:
        images.insert(0, cover)
    price = _fmt_price(data.get("reservePrice"))
    original = _fmt_price(data.get("originalPrice"))
    freight = _fmt_price(data.get("transportFee"))
    free_ship = str(attrs.get("freeShipping") or "") == "1" or data.get("sellerPayPostfee") is True
    return {
        "item_id": str(data.get("itemId") or item_id),
        "title": str(data.get("title") or "").strip() or "未知商品",
        "desc": str(data.get("description") or "").strip(),
        "price": price,
        "original_price": original if original and original != price else "",
        "location": _location(data),
        "labels": _label_texts(data),
        "status": _status_text(data),
        "free_shipping": free_ship,
        "freight": "" if free_ship else freight,
        "published": str(data.get("gmtCreate") or "").strip(),
        "images": images,
        "author": "",
        "want": "",
        "browse": "",
        "collect": "",
        "url": f"https://www.goofish.com/item?id={data.get('itemId') or item_id}",
    }


def _merge_detail(info: dict, detail: dict) -> None:
    """用 awesome.detail 补卖家昵称和想要/浏览数；失败时调用方不会走到这里。"""
    item = detail.get("itemDO") if isinstance(detail.get("itemDO"), dict) else {}
    seller = detail.get("sellerDO") if isinstance(detail.get("sellerDO"), dict) else {}
    nick = str(seller.get("desensitizationNick") or seller.get("nick") or "").strip()
    if nick:
        info["author"] = nick
    for src, dest in (("wantCnt", "want"), ("browseCnt", "browse"), ("collectCnt", "collect")):
        value = item.get(src)
        if value not in (None, "", 0, "0"):
            info[dest] = str(value)
    if not info.get("desc"):
        desc = str(item.get("desc") or "").strip()
        if desc:
            info["desc"] = desc
    extra_images = _collect_images(item.get("imageInfos"))
    for url in extra_images:
        if url not in info["images"]:
            info["images"].append(url)


# 抓取商品（短链还原 -> 接口 -> 统一字典）

# 短链页只用来拿 itemId；商品详情走闲鱼 H5 接口，不把登录墙 HTML 当正文。
async def _fetch_item(url: str) -> dict:
    """请求商品详情并解析，返回统一格式的字典。"""
    resolved = await _resolve_url(url)
    item_id = _extract_item_id(resolved)
    if not item_id:
        raise ValueError("未能从链接中找到闲鱼商品编号，请改用 App 里的「复制链接」")

    host = _host_of(resolved)
    if host and not (_is_xianyu_item_host(host) or _is_tb_short_host(host)):
        # 短链有时会跳到普通淘宝/天猫。这里明确拒绝，避免把淘宝详情当成闲鱼。
        if "taobao.com" in host or "tmall.com" in host:
            raise ValueError("这个短链不是闲鱼商品，当前只解析闲鱼分享")

    data = await _mtop_call(config._ITEM_INFO_API, config._ITEM_INFO_VERSION, {"itemId": item_id})
    info = _parse_item_info(data, item_id)
    try:
        detail = await _mtop_call(
            config._ITEM_DETAIL_API, config._ITEM_DETAIL_VERSION, {"itemId": item_id}
        )
        _merge_detail(info, detail)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[xianyu] 补充卖家信息失败，仍返回主商品数据：{exc}")
    if not info.get("title") or info["title"] == "未知商品":
        raise ValueError("未能解析出闲鱼商品信息（页面结构可能已变化）")
    return info


# 格式化输出 / 下载封面

def _price_lines(info: dict) -> list[str]:
    """价格及运费使用同一个商品快照。包邮时不再显示运费金额。"""
    lines = []
    if info.get("price"):
        price_line = f"价格：¥{info['price']}"
        if info.get("original_price"):
            price_line += f"（原价 ¥{info['original_price']}）"
        lines.append(price_line)
    meta = []
    if info.get("status") and info["status"] != "在售":
        meta.append(info["status"])
    if info.get("free_shipping"):
        meta.append("包邮")
    elif info.get("freight"):
        meta.append(f"运费 ¥{info['freight']}")
    if info.get("location"):
        meta.append(info["location"])
    if meta:
        lines.append("　".join(meta))
    return lines


def _format_info(info: dict) -> str:
    """把商品详情字典组织成一段文字。"""
    title = info.get("title") or "未知商品"
    lines = [f"【闲鱼】{title}"]
    lines.extend(_price_lines(info))
    if info.get("labels"):
        lines.append("标签：" + " / ".join(info["labels"][:6]))
    if info.get("author"):
        lines.append(f"卖家：{info['author']}")
    stats = [
        f"{label} {info[key]}"
        for key, label in (("want", "想要"), ("browse", "浏览"), ("collect", "收藏"))
        if info.get(key)
    ]
    if stats:
        lines.append("　".join(stats))
    if info.get("published"):
        lines.append(f"发布：{info['published']}")
    desc = " ".join((info.get("desc") or "").split())
    if len(desc) > config._MAX_DESC_LEN:
        desc = desc[:config._MAX_DESC_LEN] + "…"
    if desc:
        lines.append(f"描述：{desc}")
    if info.get("url"):
        lines.append(f"链接：{info['url']}")
    return "\n".join(lines)


async def _download_image(url: str):
    """下载图片，成功返回字节，失败返回 None（不影响发文字）。"""
    url = _https_url(url)
    if not url:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=config._TIMEOUT, follow_redirects=True, trust_env=False
        ) as client:
            resp = await client.get(url, headers=config._HEADERS)
        if resp.status_code == 200 and resp.content:
            return resp.content
    except httpx.HTTPError:
        pass
    return None


def _build_forward_text(info: dict) -> str:
    """拼「合并转发」里的正文：标题 + 完整描述 + 链接。"""
    parts = []
    title = (info.get("title") or "").strip()
    desc = (info.get("desc") or "").strip()
    link = (info.get("url") or "").strip()
    if title:
        parts.append(title)
    if info.get("price"):
        parts.append(f"¥{info['price']}")
    if desc:
        parts.append(desc)
    if link:
        parts.append(link)
    return "\n\n".join(parts)


async def _send_forward(bot: Bot, event: MessageEvent, info: dict) -> bool:
    """把商品描述和图片打成「合并转发」聊天记录。成功发出返回 True。"""
    if not config._ENABLE_FORWARD:
        return False

    nickname = (info.get("author") or "").strip() or "闲鱼商品"
    urls = (info.get("images") or [])[:config._MAX_FORWARD_IMAGES]
    try:
        return await send_text_images(bot, event, nickname, _build_forward_text(info), urls, _download_image)
    except Exception as exc:
        logger.warning(f"[xianyu] 发送合并转发失败：{type(exc).__name__}")
        return False
