"""B站动态图片下载、消息构建与群推送。

推送分成两条：先发更新文字，图文动态再把图片放进一条合并转发。
这样群里不会被多张原图刷屏，点开聊天记录仍能查看完整图片。

两条发送路线需要区分：_send_one 用于手动测试，只返回整体是否成功；
_deliver_one 用于后台队列，分别确认文字和图片，重试时从确认位置继续。
ack 表示把已发送位置保存下来，still_current 表示发送前再次确认订阅
仍有效；保存确认失败必须抛出，不能假装队列已经记住成功。

文字游标兼容旧队列：0 还没确认文字，1 文字已全部确认，2 到 9 图片已确认。
10 加已确认段数表示长文字只发出了一部分，重试时不再发送这些段。
"""

import asyncio

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger

from src.bot_core.qq_image import download_push_image
from src.bot_core.qq_outbound import connected_bot as _get_bot
from src.bot_core.subscription_queue import DeliverySkipped, delivery_images
from src.command_catalog import split_help_text

from . import config

try:
    from src.group_settings_access import should_skip_push as _gs_skip_push
except Exception:
    def _gs_skip_push(group_id, plugin_name):
        return False


async def _download_image_once(url: str, proxy: str = ""):
    return await download_push_image(url, headers=config._HEADERS, timeout=config._TIMEOUT, proxy=proxy)


async def _download_image(url: str, proxy: str = ""):
    """下载图片；配置的代理不可用时自动回退到直连。

    B站图片 CDN 在不少网络环境里可以直接访问。旧实现只要配置了代理就只走
    代理，代理端口变化或临时退出后，动态正文仍会发出，但全部图片会静默丢失。
    """
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None

    routes = [proxy, ""] if proxy else [""]
    for route in routes:
        image = await _download_image_once(url, route)
        if image:
            if proxy and not route:
                logger.info("[bili] 图片经代理下载失败，已改用直连下载")
            return image
    return None


def _item_text(item: dict, sub: dict) -> str:
    """组合 UP主名、正文和原链接；摘要模式正文已由队列统一限制。
    """
    name = str(sub.get("name") or sub.get("uid") or "UP主").strip()
    text = (item.get("text") or "").strip()
    if not item.get("digest_count") and len(text) > 500:
        text = text[:500] + "…"
    lines = [f"【{name} 更新了】"]
    if text:
        lines.append(text)
    if item.get("link"):
        lines.append(item["link"])
    return "\n".join(lines)


# 旧队列只把文字记成一整段。10 起的游标才表示「前几段已经发出」。
_TEXT_PART_BASE = 10


def _text_parts(item: dict, sub: dict) -> list[str]:
    """按 QQ 单条安全长度拆开更新文字，换行优先，不丢掉正文。"""
    return split_help_text(_item_text(item, sub))


def _acked_text_count(cursor: int, part_count: int) -> int | None:
    """返回已经确认的文字段数。None 表示图片步骤也已经确认。"""
    position = int(cursor)
    if 2 <= position < _TEXT_PART_BASE:
        return None
    if position == 1:
        return part_count
    if position >= _TEXT_PART_BASE:
        return min(part_count, position - _TEXT_PART_BASE)
    return 0


async def _send_one(group_id: int, sub: dict, item: dict) -> bool:
    """先发更新文字，再把成功下载的图片放进合并转发。"""
    if _gs_skip_push(group_id, "bilibili_monitor"):
        logger.info(f"[bili] 群 {group_id} 安静/已禁用 bilibili_monitor，跳过推送")
        return False

    bot = _get_bot()
    if bot is None:
        logger.warning("[bili] 机器人尚未连接，跳过发送")
        return False

    cfg = config._load_config()
    # 只核对应当发送的图片；上限为 0 是主动关闭图片，不是下载失败。
    source_images = (item.get("images") or [])[: config._max_images(cfg)]
    images = []
    for url in source_images:
        image = await _download_image(url, config._proxy(cfg))
        if image:
            images.append(image)

    parts = _text_parts(item, sub)
    if not any(parts) and not images:
        return False

    # 手动测试没有重试游标。某一段失败就停，前面已经发出的段落不会在这次调用里再发。
    try:
        for part in parts:
            if not part:
                continue
            await bot.send_group_msg(
                group_id=int(group_id), message=Message(MessageSegment.text(part))
            )
    except Exception as exc:
        logger.warning(f"[bili] 发送更新文字到群 {group_id} 失败：{type(exc).__name__}")
        return False

    if not images:
        if source_images:
            # 正文可能已经发送；False 表示这次推送缺少原本应有的图片。
            logger.warning(f"[bili] 群 {group_id} 的动态图片全部下载失败，只发送了文字")
            return False
        return True

    nickname = (item.get("author") or sub.get("name") or "B站 UP主").strip()
    uid = int(bot.self_id)
    nodes = [
        MessageSegment.node_custom(
            uid, nickname, Message(MessageSegment.image(image))
        )
        for image in images
    ]
    try:
        await bot.call_api(
            "send_group_forward_msg", group_id=int(group_id), messages=nodes
        )
        return True
    except Exception as exc:
        logger.warning(f"[bili] 发送图片合并转发到群 {group_id} 失败：{type(exc).__name__}")
        return False


async def _send_to_groups(sub: dict, item: dict) -> None:
    """依次走手动发送路径，单个群失败返回值不阻断后续群。
    """
    for group_id in sub.get("groups") or []:
        await _send_one(int(group_id), sub, item)


async def _deliver_one(group_id, sub, item, cursor, ack, still_current):
    """队列专用发送器：文字和图片分别确认；确认失败必须向外抛出。

    cursor=0 尚未确认文字，1 已确认全部文字，2 已确认图片。
    长文字用 10 加已确认段数记住进度，失败后只补后面的段。
    ack 把位置持久化，保存失败向外抛；下载后再查 still_current，
    退订或静音抛 DeliverySkipped，让队列消费旧任务而不积压重发。
    """
    bot = _get_bot()
    if bot is None:
        raise ConnectionError("BotOffline")
    parts = _text_parts(item, sub)
    acked = _acked_text_count(cursor, len(parts))
    if acked is None:
        return
    # 已确认的文字段不重发；图片只有全部下载并发出后才确认。
    for index, part in enumerate(parts):
        if index < acked or not part:
            continue
        if not still_current():
            raise DeliverySkipped()
        await asyncio.wait_for(bot.send_group_msg(
            group_id=group_id, message=Message(MessageSegment.text(part))
        ), timeout=30)
        ack(1 if index + 1 == len(parts) else _TEXT_PART_BASE + index + 1)
    images = await delivery_images(item, config, _download_image, still_current, error="DynamicImagesUnavailable")
    if not images:
        return
    nickname = (item.get("author") or sub.get("name") or "B站 UP主").strip()
    nodes = [MessageSegment.node_custom(int(bot.self_id), nickname,
             Message(MessageSegment.image(image))) for image in images]
    await asyncio.wait_for(bot.call_api("send_group_forward_msg", group_id=group_id, messages=nodes), timeout=30)
    ack(2)
