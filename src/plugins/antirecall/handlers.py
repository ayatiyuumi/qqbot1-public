"""只在明确开启防撤回的群处理消息，缓存和回执按机器人、群、发送者、消息号隔离。"""

from collections import OrderedDict
from copy import deepcopy

from nonebot import get_driver, logger, on_notice
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, GroupRecallNoticeEvent, Message, MessageSegment
from nonebot.matcher import Matcher
from nonebot.message import IgnoredException, event_preprocessor, run_preprocessor
from nonebot.rule import Rule

from src.bot_core.command_args import rss_cookie_command
from src.bot_core.qq_ids import qq_api_id
from src.community_plugins import local_plugin_name

from . import settings
from .segments import normalize_resend_message

_MSG_CACHE: OrderedDict[tuple[int, int, int, int], Message] = OrderedDict()
_MSG_CACHE_MAX = 3000


def _cache_key(event: GroupMessageEvent | GroupRecallNoticeEvent) -> tuple[int, int, int, int]:
    return int(event.self_id), int(event.group_id), int(event.user_id), int(event.message_id)


def forget_group(group_id: str | int) -> None:
    if not str(group_id).isascii() or not str(group_id).isdecimal():
        return
    gid = int(group_id)
    for key in list(_MSG_CACHE):
        if key[1] == gid:
            del _MSG_CACHE[key]


@event_preprocessor
async def _antirecall_cache_group_message(event: Event) -> None:
    if not isinstance(event, GroupMessageEvent) or event.user_id <= 0 or event.user_id == event.self_id:
        return
    if not settings.enabled(event.group_id):
        return
    try:
        key = _cache_key(event)
        message = event.get_message()
        if rss_cookie_command(message.extract_plain_text(), get_driver().config.command_start):
            _MSG_CACHE.pop(key, None)
            return
        _MSG_CACHE[key] = deepcopy(message)
        _MSG_CACHE.move_to_end(key)
        while len(_MSG_CACHE) > _MSG_CACHE_MAX:
            _MSG_CACHE.popitem(last=False)
    except Exception as exc:
        logger.debug(f"[antirecall] 跳过缓存：{type(exc).__name__}")


@run_preprocessor
async def _antirecall_notice_gate(event: Event, matcher: Matcher):
    if not isinstance(event, GroupRecallNoticeEvent):
        return
    if local_plugin_name(matcher.plugin_name or "") != "antirecall":
        return
    settings.reload_enablelist_into_upstream()
    if not settings.enabled(event.group_id):
        raise IgnoredException("本群未开启防撤回")


async def _sender_allowed(bot: Bot, event: GroupRecallNoticeEvent) -> bool:
    """开启绕过管理层时，只有核实为普通成员自行撤回才允许继续。"""
    gid, uid = event.group_id, event.user_id
    if uid <= 0 or str(uid) == str(bot.self_id) or str(event.self_id) != str(bot.self_id):
        return False
    try:
        if not settings.upstream.bypass_admin_list.get(str(gid)):
            return True
        if uid != event.operator_id:
            return False
        info = await bot.get_group_member_info(group_id=gid, user_id=uid)
        return isinstance(info, dict) and info.get("role") == "member"
    except Exception as exc:
        logger.warning(f"[antirecall] 无法确认成员身份，跳过：{type(exc).__name__}")
        return False


def _matches_source(response: dict, event: GroupRecallNoticeEvent) -> bool:
    if not isinstance(response, dict) or response.get("message_type", "group") != "group":
        return False
    sender = response.get("sender")
    nested_uid = sender.get("user_id") if isinstance(sender, dict) else None
    uid = response.get("user_id")
    if uid is None:
        uid = nested_uid
    elif nested_uid is not None and str(uid) != str(nested_uid):
        return False
    return (
        str(response.get("group_id")) == str(event.group_id)
        and str(uid) == str(event.user_id)
        and str(response.get("message_id", event.message_id)) == str(event.message_id)
    )


async def _recall_content(bot: Bot, event: GroupRecallNoticeEvent) -> Message:
    """先核对接口返回的来源。缺少来源、内容无效或接口异常时只尝试同一条缓存。"""
    try:
        response = await bot.get_msg(message_id=qq_api_id(event.message_id))
        if _matches_source(response, event):
            message = normalize_resend_message(response.get("message"))
            if message:
                return message
    except Exception as exc:
        logger.warning(f"[antirecall] 获取原消息失败：{type(exc).__name__}")
    cached = _MSG_CACHE.get(_cache_key(event))
    return normalize_resend_message(cached) if cached else Message()


def _still_enabled(group_id: int) -> bool:
    # 查询原消息或成员角色期间，管理员可能刚关闭本群防撤回。
    settings.reload_enablelist_into_upstream()
    return settings.enabled(group_id)


async def _send_recall(bot: Bot, group_id: int, message: Message) -> None:
    try:
        await bot.send_group_msg(group_id=group_id, message=message)
        return
    except Exception as exc:
        logger.warning(f"[antirecall] 发送未完成：{type(exc).__name__}")
        info = getattr(exc, "info", None)
        if isinstance(exc, TimeoutError) or not isinstance(info, dict) or str(info.get("retcode")) != "1200":
            return
    # 仅富消息被明确拒绝时退到纯文字。超时的发送可能已到达 QQ，不能再发一遍。
    plain = message.extract_plain_text().strip()
    if not plain or all(seg.type == "text" for seg in message) or not _still_enabled(group_id):
        return
    try:
        await bot.send_group_msg(group_id=group_id, message=Message(MessageSegment.text(plain)))
    except Exception as exc:
        logger.warning(f"[antirecall] 文字补发失败：{type(exc).__name__}")


async def _is_group_recall(event: Event) -> bool:
    return isinstance(event, GroupRecallNoticeEvent)


_recall = on_notice(Rule(_is_group_recall), priority=0, block=True)


@_recall.handle()
async def _handle_group_recall(bot: Bot, event: GroupRecallNoticeEvent):
    if not _still_enabled(event.group_id) or not await _sender_allowed(bot, event):
        return
    message = await _recall_content(bot, event)
    # get_msg 可以取回从未经过本地缓存的原文，所以发出前还要检查一次。
    if rss_cookie_command(message.extract_plain_text(), get_driver().config.command_start):
        return
    if message and _still_enabled(event.group_id):
        await _send_recall(bot, event.group_id, message)
