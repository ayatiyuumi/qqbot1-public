"""twitter_monitor 的图片下载与「合并转发」发送。

把一条推文（文字 + 图片）包装成合并转发（聊天记录）发到目标群。
包含：拿机器人实例、下载图片、拼文字、发送。

手动测试使用 _send_one；后台使用 _deliver_one，成功后调用 ack 保存
确认。后台路径要求应发图片全部取得，失败交给队列重试；每次下载后
再次检查 still_current，防止退订或安静后仍发出等待中的内容。
"""

import asyncio

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger

from src.bot_core.qq_image import download_push_image
from src.bot_core.qq_outbound import connected_bot as _get_bot
from src.bot_core.subscription_queue import DeliverySkipped, delivery_images

from . import config

# group_settings 的共用检查工具（后台推送前判断目标群是否安静/被禁用）。
try:
    from src.group_settings_access import should_skip_push as _gs_skip_push
except Exception:  # group_settings 未部署时优雅降级，不检查
    def _gs_skip_push(gid, plugin):
        return False


async def _download_image(url: str, proxy: str = ""):
    return await download_push_image(url, headers=config._HEADERS, timeout=config._TIMEOUT, proxy=proxy)


def _fmt_time(dt) -> str:
    """把 datetime 转成「年-月-日 时:分」。"""
    if dt is None:
        return "未知"
    try:
        if dt.tzinfo is not None:
            dt = dt.astimezone()  # 带时区的转成本地时间
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "未知"


def _forward_text(item: dict, sub: dict) -> str:
    """拼「聊天记录」里的文字：博主名 + 正文 + 链接。"""
    screen_name = (sub.get("screen_name") or "").strip().lstrip("@")
    author = item.get("author") or ""
    text = (item.get("text") or "").strip()
    if not item.get("digest_count") and len(text) > 1000:
        text = text[:1000] + "…"
    link = item.get("link") or ""

    lines = []
    if author and author.lower() != screen_name.lower():
        lines.append(f"@{screen_name}（{author}）")
    else:
        lines.append(f"@{screen_name}")
    if text:
        lines.append(text)
    if link:
        lines.append(link)
    return "\n\n".join(lines)


async def _send_one(group_id: int, sub: dict, item: dict) -> bool:
    """把一条推文用「合并转发（聊天记录）」发到指定群，成功返回 True。

    聊天记录里：第一条放全部文字（博主 + 正文 + 链接），之后每张图片单独一条，
    发送者昵称统一用博主名，看起来像博主本人发的一条记录。
    """
    # 发送前检查目标群是否安静 / 是否禁用了 twitter_monitor。
    if _gs_skip_push(group_id, "twitter_monitor"):
        logger.info(f"[twitter] 群 {group_id} 安静/已禁用 twitter_monitor，跳过推送")
        return False

    bot = _get_bot()
    if bot is None:
        logger.warning("[twitter] 机器人尚未连接，跳过发送")
        return False

    cfg = config._load_config()
    proxy = config._proxy(cfg)
    text = _forward_text(item, sub)

    images = []
    for url in (item.get("images") or [])[:config._max_images(cfg)]:
        img = await _download_image(url, proxy)
        if img:
            images.append(img)

    if not text and not images:
        return False

    nickname = (item.get("author") or "").strip() or (sub.get("screen_name") or "").lstrip("@")
    uid = int(bot.self_id)

    nodes = []
    if text:
        nodes.append(
            MessageSegment.node_custom(uid, nickname, Message(MessageSegment.text(text)))
        )
    for img in images:
        nodes.append(
            MessageSegment.node_custom(uid, nickname, Message(MessageSegment.image(img)))
        )

    try:
        await bot.call_api(
            "send_group_forward_msg", group_id=int(group_id), messages=nodes
        )
        return True
    except Exception as exc:  # noqa: BLE001 —— 单个群发送失败不影响其它群
        logger.warning(f"[twitter] 发送到群 {group_id} 失败：{type(exc).__name__}")
        return False


async def _send_to_groups(sub: dict, item: dict) -> None:
    """把一条推文发到订阅里配置的所有群。"""
    for gid in sub.get("groups") or []:
        await _send_one(int(gid), sub, item)


async def _deliver_one(group_id, sub, item, cursor, ack, still_current):
    """发送前重新检查订阅；合并转发成功后才写确认。"""
    if cursor >= 1:
        return
    bot = _get_bot()
    if bot is None:
        raise ConnectionError("BotOffline")
    if not still_current():
        raise DeliverySkipped()
    images = await delivery_images(item, config, _download_image, still_current, error="TweetImagesUnavailable")
    nickname = item.get("author") or sub.get("screen_name") or "X"
    nodes = [MessageSegment.node_custom(int(bot.self_id), nickname,
             Message(MessageSegment.text(_forward_text(item, sub))))]
    nodes.extend(MessageSegment.node_custom(int(bot.self_id), nickname,
                 Message(MessageSegment.image(img))) for img in images)
    await asyncio.wait_for(bot.call_api("send_group_forward_msg", group_id=group_id, messages=nodes), timeout=30)
    ack(1)
