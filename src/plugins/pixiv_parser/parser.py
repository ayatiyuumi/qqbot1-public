"""Pixiv 链接提取、作品信息请求、图片下载与合并转发。

阅读顺序：提取作品 ID → fetch_illust 验证可访问性并整理字段 → format_info → send_forward。
详情使用统一字典返回；图片地址和文字信息来自网站，调用方不需要理解原始 JSON。
send_forward 会下载并发送图片，单张下载失败则跳过；所有图片失败时不发送图集。
_recent_ids 是独立的旧式内存去重工具；自动解析入口当前还使用共享 parsed_share 去重。
"""

import re
import time
from html import unescape
from urllib.parse import parse_qs, urlparse

import httpx
from nonebot.adapters.onebot.v11 import (
    Bot,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger

from src.bot_core.qq_outbound import send_forward_nodes
from src.bot_core.share_card import dict_at, strings_in as _strings_in

from . import config


def iter_text_values(event: MessageEvent):
    """遍历普通文本和卡片字段中的文本。"""
    for segment in event.get_message():
        for value in segment.data.values():
            yield from _strings_in(value)


def clean_url(url: str) -> str:
    """去掉消息末尾标点，并还原卡片 JSON 中的 HTML 实体。"""
    return unescape((url or "").strip()).rstrip(config.TRAILING_PUNCT)


def extract_illust_id(url: str) -> str | None:
    """从当前支持的 Pixiv 作品页链接中提取纯数字作品 ID。"""
    try:
        parsed = urlparse(clean_url(url))
    except ValueError:
        return None

    host = parsed.netloc.lower()
    if host != "pixiv.net" and not host.endswith(".pixiv.net"):
        return None

    matched = config.ARTWORK_PATH_RE.search(parsed.path or "")
    if matched:
        return matched.group(1)

    if (parsed.path or "").lower() == config.LEGACY_PATH:
        illust_id = (parse_qs(parsed.query).get("illust_id") or [""])[0]
        return illust_id if illust_id.isdigit() else None
    return None


def find_illust_ids(text: str) -> list[str]:
    """从一段消息文本中提取并去重 Pixiv 作品 ID。"""
    result = []
    for matched in config.URL_RE.finditer(text or ""):
        illust_id = extract_illust_id(matched.group(0))
        if illust_id and illust_id not in result:
            result.append(illust_id)
    return result


def looks_like_pixiv(text: str) -> bool:
    """快速规则：只有文本含 pixiv.net 时才继续做完整 URL 提取。"""
    return "pixiv.net" in (text or "").lower()


def _proxy_kwargs() -> dict:
    """按代理选择结果生成 httpx 的 proxy 参数；没有可用代理则不传此参数。"""
    proxy = config.proxy()
    return {"proxy": proxy} if proxy else {}


def _plain_text(value: object) -> str:
    """把 Pixiv 简介里的 HTML 标签压成一行普通文字。"""
    text = unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _tags(raw_tags: object) -> list[str]:
    """将 Pixiv 标签对象转成可显示的标签字符串列表。"""
    result = []
    if not isinstance(raw_tags, list):
        return result
    for item in raw_tags:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "").strip()
        if tag:
            result.append(tag)
    return result


def _image_urls(body: dict) -> list[str]:
    """按多页作品优先、单页作品兜底的顺序收集原图地址。"""
    urls = []
    pages = body.get("metaPages")
    if isinstance(pages, list):
        for page in pages:
            if not isinstance(page, dict):
                continue
            # 详情里旧式 metaPages 使用 imageUrls，网页 /pages 接口使用 urls。
            image_urls = page.get("imageUrls") or page.get("urls") or {}
            url = image_urls.get("original") if isinstance(image_urls, dict) else ""
            if isinstance(url, str) and url.startswith("http") and url not in urls:
                urls.append(url)

    single = body.get("urls") or {}
    url = single.get("original") if isinstance(single, dict) else ""
    if isinstance(url, str) and url.startswith("http") and url not in urls:
        urls.append(url)
    return urls


# 作品详情只提供第一页地址；多页作品要另外请求页面列表，不能猜测扩展名或路径。
async def _fetch_image_pages(illust_id: str) -> list[dict]:
    """读取多页作品的真实地址；页面列表失败时交由调用者保留首图。"""
    try:
        async with httpx.AsyncClient(
            timeout=config.TIMEOUT, follow_redirects=True, trust_env=False,
            **_proxy_kwargs(),
        ) as client:
            response = await client.get(
                f"https://www.pixiv.net/ajax/illust/{illust_id}/pages",
                headers=config.HEADERS,
            )
        response.raise_for_status()
        payload = response.json()
        pages = payload.get("body") if isinstance(payload, dict) and not payload.get("error") else None
        if isinstance(pages, list):
            return [page for page in pages[:config.MAX_FORWARD_IMAGES] if isinstance(page, dict)]
    except (httpx.HTTPError, ValueError):
        # 不展示请求内容或凭证；首图和作品信息仍可正常回发。
        logger.warning("[pixiv] 多页作品页面列表不可用，保留首图预览")
    return []


def is_public_work(item: dict) -> bool:
    """搜索列表和作品详情都要明确标为公开且未被遮罩。"""
    return str(item.get("xRestrict")).strip() == "0" and not item.get("isMasked")


def _public_illust(response: httpx.Response) -> dict:
    """先验证访问权限、响应结构和作品分级，只有明确公开的作品才可继续补页。"""
    if response.status_code in {401, 403}:
        raise ValueError("该 Pixiv 作品需要登录或无权访问，机器人不会使用你的 Pixiv 登录信息。")
    if response.status_code == 404:
        raise ValueError("找不到该 Pixiv 作品：它可能已删除、私密或链接失效。")
    response.raise_for_status()

    try:
        payload = response.json()
    except (ValueError, RecursionError) as exc:
        raise ValueError("Pixiv 返回的不是作品数据，可能触发了访问限制。") from exc

    if not isinstance(payload, dict):
        raise ValueError("Pixiv 作品数据格式异常，接口可能已变更。")
    if payload.get("error"):
        raise ValueError("Pixiv 暂时无法提供作品信息，请确认链接可访问，或稍后重试。")

    body = payload.get("body")
    if not isinstance(body, dict):
        raise ValueError("Pixiv 作品数据格式异常，接口可能已变更。")
    if not is_public_work(body):
        raise ValueError("该 Pixiv 作品为 R-18 或受限制内容，机器人按安全规则不发送图片。")
    return body


def _illust_details(illust_id: str, body: dict, page_count: int) -> dict:
    return {
        "id": str(body.get("illustId") or illust_id),
        "title": str(body.get("illustTitle") or "未命名作品").strip(),
        "author": str(body.get("userName") or "未知作者").strip(),
        "author_id": str(body.get("userId") or "").strip(),
        "description": _plain_text(body.get("illustComment")),
        "tags": _tags(dict_at(body, "tags").get("tags", [])),
        "page_count": page_count,
        "bookmarks": body.get("bookmarkCount") or 0,
        "views": body.get("viewCount") or 0,
        "images": _image_urls(body),
        "url": f"https://www.pixiv.net/artworks/{illust_id}",
    }


async def fetch_illust(illust_id: str) -> dict:
    """请求公开作品详情，通过分级检查后才尝试获取多页列表。"""
    api_url = f"https://www.pixiv.net/ajax/illust/{illust_id}?full=1"
    async with httpx.AsyncClient(
        timeout=config.TIMEOUT,
        follow_redirects=True,
        trust_env=False,
        **_proxy_kwargs(),
    ) as client:
        response = await client.get(api_url, headers=config.HEADERS)
    body = _public_illust(response)
    try:
        page_count = max(1, int(body.get("pageCount") or 1))
    except (TypeError, ValueError, OverflowError):
        page_count = 1
    if page_count > 1 and len(_image_urls(body)) < min(page_count, config.MAX_FORWARD_IMAGES):
        pages = await _fetch_image_pages(illust_id)
        if pages:
            body = {**body, "metaPages": pages}
    return _illust_details(illust_id, body, page_count)


def format_info(info: dict) -> str:
    """生成普通回复的作品信息卡片文字。"""
    description = info.get("description") or ""
    if len(description) > config.MAX_DESC_LEN:
        description = description[:config.MAX_DESC_LEN] + "…"
    tags = "、".join((info.get("tags") or [])[:12]) or "无"
    lines = [
        f"Pixiv 作品：{info.get('title') or '未命名作品'}",
        f"作者：{info.get('author') or '未知'}　·　ID：{info.get('id') or '未知'}",
        f"图片：{info.get('page_count') or 1} 张　|　浏览 {info.get('views') or 0}　收藏 {info.get('bookmarks') or 0}",
        f"标签：{tags}",
    ]
    if description:
        lines.append(f"简介：{description}")
    lines.append(f"链接：{info.get('url')}")
    return "\n".join(lines)


async def download_image(url: str) -> bytes | None:
    """下载一张 Pixiv 图片；失败时返回 None，避免单张失败影响整件作品。"""
    try:
        async with httpx.AsyncClient(
            timeout=config.TIMEOUT,
            follow_redirects=True,
            trust_env=False,
            **_proxy_kwargs(),
        ) as client:
            response = await client.get(url, headers=config.HEADERS)
        if response.status_code == 200 and response.content:
            return response.content
    except httpx.HTTPError as exc:
        logger.warning(f"[pixiv] 下载图片失败：{exc}")
    return None


async def send_forward(bot: Bot, event: MessageEvent, info: dict, lead: str = "") -> bool:
    """把作品说明和图片按一条一个节点发送成合并转发。成功返回 True。"""
    images = []
    for url in (info.get("images") or [])[:config.MAX_FORWARD_IMAGES]:
        image = await download_image(url)
        if image:
            images.append(image)

    if not images:
        logger.warning("[pixiv] 没有成功下载图片，改为发送作品信息卡片")
        return False

    name = (info.get("author") or "Pixiv 作者").strip()
    text = f"{lead}{format_info(info)}" if lead else format_info(info)
    nodes = [
        MessageSegment.node_custom(
            int(bot.self_id), name, Message(MessageSegment.text(text)),
        )
    ]
    for image in images:
        nodes.append(
            MessageSegment.node_custom(
                int(bot.self_id), name, Message(MessageSegment.image(image)),
            )
        )

    try:
        await send_forward_nodes(bot, event, nodes)
        return True
    except Exception as exc:
        logger.warning(f"[pixiv] 发送合并转发失败：{exc}")
        return False


_recent_ids: dict[str, float] = {}


def is_recent(illust_id: str) -> bool:
    """记录已处理作品，避免同一作品短时间内重复刷屏。"""
    now = time.monotonic()
    for old_id, timestamp in list(_recent_ids.items()):
        if now - timestamp > config.DEDUP_SECONDS:
            _recent_ids.pop(old_id, None)
    if illust_id in _recent_ids:
        return True
    _recent_ids[illust_id] = now
    return False
