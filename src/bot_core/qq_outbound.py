"""OneBot 连接、合并转发和安全的错误摘要。

单个文字节点过长时，QQ 会拒绝整条合并转发。按帮助菜单的同一上限切开，
正文里的 [CQ:...] 仍是文字。
"""

from collections.abc import Awaitable, Callable

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent, MessageSegment

from src.command_catalog import split_help_text

# 抖音、小红书、闲鱼的合并转发最多 9 张图。再多时整条聊天记录容易被 QQ 拒绝。
FORWARD_IMAGE_LIMIT = 9


def connected_bot() -> Bot | None:
    """后台推送优先用默认连接。没有唯一默认连接时选一个在线的 OneBot V11。"""
    from nonebot import get_bot, get_bots

    try:
        return get_bot()
    except Exception:
        return next((bot for bot in get_bots().values() if isinstance(bot, Bot)), None)


def resend_at(qq: object) -> MessageSegment | None:
    """防撤回重发时，@全体不再由机器人真正 @ 全体。普通 @ 保持 at 段。"""
    text = str(qq).strip() if qq is not None else ""
    if not text:
        return None
    if text.casefold() in {"all", "全体", "全体成员"}:
        return MessageSegment.text("@全体成员")
    return MessageSegment.at(text)


def capped_images(urls, *, limit: int = FORWARD_IMAGE_LIMIT) -> list:
    """合并转发只带前几张图。没有地址时返回空列表。"""
    if limit < 1:
        raise ValueError("图片上限必须大于零")
    if not urls:
        return []
    return [url for url in urls if url][:limit]


def text_nodes(user_id: object, nickname: str, text: str, *, limit: int = 2200) -> list:
    """长正文拆成多条文字节点。空正文不产生节点。"""
    body = "" if text is None else str(text)
    if not body:
        return []
    return [
        MessageSegment.node_custom(user_id, nickname, Message(MessageSegment.text(part)))
        for part in split_help_text(body, limit)
    ]


def send_failure_detail(exc: Exception) -> str:
    """只留下 QQ 返回码和原因，不写消息正文。"""
    info = getattr(exc, "info", None)
    if not isinstance(info, dict):
        return type(exc).__name__
    wording = " ".join(str(info.get("wording") or info.get("msg") or "").split())
    if len(wording) > 120:
        wording = wording[:120] + "…"
    return f"{type(exc).__name__} retcode={info.get('retcode')} wording={wording}"


async def send_forward_nodes(bot: Bot, event: MessageEvent, nodes: list) -> None:
    """在原会话发合并转发。失败时由调用方按各自规则决定是否改发简介。"""
    if isinstance(event, GroupMessageEvent):
        await bot.call_api("send_group_forward_msg", group_id=event.group_id, messages=nodes)
    else:
        await bot.call_api("send_private_forward_msg", user_id=event.user_id, messages=nodes)


async def send_text_images(
    bot: Bot,
    event: MessageEvent,
    nickname: str,
    text: str,
    urls: list[str],
    download: Callable[[str], Awaitable[bytes | None]],
) -> bool:
    """调用方选好配图和上限。按文字、可用图片的顺序发一条聊天记录。"""
    uid = int(bot.self_id)
    nodes = text_nodes(uid, nickname, text)
    for url in urls:
        image = await download(url)
        if image:
            nodes.append(MessageSegment.node_custom(uid, nickname, Message(MessageSegment.image(image))))
    if not nodes:
        return False
    await send_forward_nodes(bot, event, nodes)
    return True


async def send_article_forward(
    bot: Bot,
    event: MessageEvent,
    result: dict,
    text: str,
    download: Callable[[str], Awaitable[bytes | None]],
) -> bool:
    """使用文章作者或来源名作昵称，无效地址不占配图名额。"""
    nickname = (result.get("author") or "").strip() or result.get("label") or "分享"
    return await send_text_images(bot, event, nickname, text, capped_images(result.get("images")), download)
