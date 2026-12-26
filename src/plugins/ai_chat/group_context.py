"""群聊旁听与机器人发送记录。这里统一注册事件、管理临时缓存和衔接群摘要。

群公开消息在内存保留一小时，超时或被挤出时交给 group_diary。
旁听图片只记取图地址，明确追问时再由 message_parser 处理。
私聊图片与机器人发言按双方账号隔离。长期对话历史仍由 config 管理。
"""

import time
from collections import OrderedDict, deque

from nonebot import on_message, on_notice
from nonebot.adapters.onebot.v11 import Bot, Event, GroupMessageEvent, MessageEvent, NoticeEvent

from src.bot_core import group_memes
from src.bot_core.qq_mentions import event_message, normalize_account, text_with_mentions

from . import config, context_images, context_outbound, context_render, context_speakers
from . import group_diary, group_roster, owner_voice, qq_faces
from .context_speakers import _group_sender_name

# 保留聊天、命令和历史模块已有的调用入口。
from .context_images import (
    _is_sticker_ref as _is_sticker_ref, asks_about_image as asks_about_image, image_refs_of as image_refs_of,
)
from .context_outbound import skip_outbound_context as skip_outbound_context
from .context_render import (
    _history_already_has as _history_already_has, history_message_body as history_message_body,
    loose_chat_text as loose_chat_text,
)
from .context_speakers import format_ambiguous as format_ambiguous


_group_buffer: dict[int, deque] = {}
_speakers: dict[int, dict[str, str]] = {}
_own_private: context_outbound.PrivateSends = {}
_private_images: OrderedDict[tuple[str, str], dict] = OrderedDict()


def remember_speaker(group_id: int, user_id: object, name: str) -> None:
    """记下这个人此刻的名片。不请求成员接口。"""
    account = normalize_account(user_id)
    cleaned = context_speakers.speaker_name(name)
    if not account or not cleaned:
        return
    _speakers.setdefault(int(group_id), {})[account] = cleaned


def known_speaker_names(group_id: int) -> dict[str, str]:
    gid = int(group_id)
    return context_speakers.speaker_names(_speakers.get(gid, {}), _group_buffer.get(gid, ()))


def known_speaker_name(group_id: int, user_id: object) -> str:
    account = normalize_account(user_id)
    if not account:
        return ""
    return known_speaker_names(int(group_id)).get(account, "")


def _partition_names(group_id: int, names: dict[str, str], extra_texts: list[str] | None):
    try:
        unique, ambiguous = group_roster.diary_name_accounts(group_id)
    except Exception:
        unique, ambiguous = {}, {}
    return context_speakers.partition_speakers(
        _group_buffer.get(group_id, ()), names, extra_texts, unique, ambiguous,
    )


def identity_partitions(group_id: int, extra_texts: list[str] | None = None):
    """综合本群的近期发言、历史及近日摘要，区分唯一昵称和同名账号。"""
    return _partition_names(int(group_id), known_speaker_names(group_id), extra_texts)


def recent_name_accounts(group_id: int) -> dict[str, str]:
    _prune_expired_context(group_id)
    return context_speakers.recent_accounts(_group_buffer.get(group_id, ()))


def _fold_entries(group_id: int, entries: list[dict]) -> None:
    """摘要暂时不可用时，旁听器仍能接收新消息。"""
    try:
        group_diary.fold_entries(group_id, entries)
    except Exception:
        pass


def _append_group_entry(group_id: int, entry: dict) -> dict:
    """群友发言、机器人发送和贴表情共用淘汰规则。"""
    queue = _group_buffer.setdefault(group_id, deque(maxlen=config.GROUP_CONTEXT_MAX_MESSAGES))
    if queue and len(queue) == queue.maxlen:
        _fold_entries(group_id, [queue[0]])
    queue.append(entry)
    return entry


def _retain_entries(group_id: int, kept: list[dict]) -> None:
    if kept:
        _group_buffer[group_id] = deque(kept, maxlen=config.GROUP_CONTEXT_MAX_MESSAGES)
    else:
        _group_buffer.pop(group_id, None)


def _prune_expired_context(group_id: int, now: float | None = None) -> None:
    """淘汰超过保留时长和旧版缺失时间戳的记录。"""
    queue = _group_buffer.get(group_id)
    if not queue:
        return
    deadline = (time.time() if now is None else now) - config.GROUP_CONTEXT_MAX_AGE_SECONDS
    kept, expired = [], []
    for entry in queue:
        ts = entry.get("timestamp")
        if isinstance(ts, (int, float)) and ts >= deadline:
            kept.append(entry)
        else:
            expired.append(entry)
    if expired:
        _fold_entries(group_id, expired)
        _retain_entries(group_id, kept)


def clear_group_context(group_id: int, user_id: object | None = None) -> int:
    """清除群聊临时上下文，返回删除的消息条数。

    不传 ``user_id`` 清空整个群；传入 QQ 号只删该成员留下的记录。历史版本中
    没有 user_id 的旧内存记录无法安全归属到某人，因此「只删某人」时会保留它们。
    """
    _prune_expired_context(group_id)
    queue = _group_buffer.get(group_id)
    if not queue:
        return 0

    if user_id is None:
        removed = len(queue)
        _group_buffer.pop(group_id, None)
        return removed

    kept = [entry for entry in queue if str(entry.get("user_id")) != str(user_id)]
    removed = len(queue) - len(kept)
    _retain_entries(group_id, kept)
    return removed


def note_own_send(bot: object, api: str, data: dict, result: object) -> None:
    """仅记录成功发送的内容，群内按群号归档，私聊按双方账号归档。"""
    self_id = getattr(bot, "self_id", None)
    sent = context_outbound.sent_content(api, data or {}, self_id)
    if sent is None:
        return
    scope, target, text = sent
    now = time.time()
    message_id = context_outbound.message_id_of(result)
    if scope == "private":
        context_outbound.remember_private(
            _own_private, self_id, target, text=text, message_id=message_id, now=now,
        )
        return
    gid = int(target)
    queue = _group_buffer.get(gid)
    if queue and not context_outbound.should_record(queue, text=text, message_id=message_id, now=now):
        return
    _append_group_entry(gid, {
        "user_id": self_id,
        "message_id": message_id or f"bot-send:{now}",
        "timestamp": now,
        "name": "机器人自己",
        "text": text,
        "image": "",
        "from_bot": True,
    })


def format_own_private(user_id: object, *, now: float | None = None, self_id: object = None) -> str:
    """取同一段私聊里机器人刚刚发出的内容。"""
    deadline = (time.time() if now is None else now) - config.GROUP_CONTEXT_MAX_AGE_SECONDS
    return context_outbound.format_private(_own_private, self_id, user_id, deadline=deadline)


def _install_own_send_hook():
    from nonebot.adapters.onebot.v11 import Bot as V11Bot
    from nonebot.log import logger

    @V11Bot.on_called_api
    async def _remember_own_send(bot, exception, api, data, result):
        if exception is not None:
            return
        try:
            note_own_send(bot, api, data or {}, result)
        except Exception as exc:
            logger.warning(f"[ai-chat/context] 记下自己发出的消息失败：{exc!r}")

    return _remember_own_send


own_send_hook = _install_own_send_hook()


def _lookback_seconds() -> float:
    return float(getattr(config, "RECENT_IMAGE_LOOKBACK_SECONDS", 0) or 0)


def recent_image_targets(group_id: int, *, now: float | None = None) -> list[dict]:
    """裁剪群记录与查找图片使用同一个时刻。"""
    gid = int(group_id)
    now = time.time() if now is None else now
    _prune_expired_context(gid, now)
    return context_images.group_targets(_group_buffer.get(gid, ()), now=now, window=_lookback_seconds())


def remember_private_image(event: MessageEvent) -> None:
    context_images.remember_private(_private_images, event, now=time.time(), window=_lookback_seconds())


def private_image_targets(event: MessageEvent, *, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return context_images.private_targets(_private_images, event, now=now, window=_lookback_seconds())


def remember_image_description(group_id: int, message_id: object, description: str) -> None:
    """把读过的图写回旁听，后面追问不用再打一次视觉模型。"""
    if not description:
        return
    queue = _group_buffer.get(int(group_id))
    if not queue:
        return
    wanted = str(message_id or "")
    for entry in reversed(queue):
        if str(entry.get("message_id") or "") == wanted:
            entry["image"] = description
            return


def update_image_description(event: MessageEvent, description: str) -> None:
    """把用户明确要求识别的图片结果回填到对应群消息，供后续追问可靠引用。"""
    if not isinstance(event, GroupMessageEvent) or not description:
        return
    remember_image_description(event.group_id, event.message_id, description)


async def build_group_context(
    event: MessageEvent,
    *,
    skip_message_ids: set[str] | None = None,
    skip_user_texts: dict[str, list[str]] | None = None,
) -> str:
    """将近期聊天、近日摘要、成员档案和群梗按原顺序组合。"""
    if not isinstance(event, GroupMessageEvent):
        return ""
    gid = event.group_id
    _prune_expired_context(gid)
    names = known_speaker_names(gid)
    recent = context_render.render_recent(
        _group_buffer.get(gid, ()), names,
        current_id=str(getattr(event, "message_id", "") or ""),
        max_chars=config.GROUP_CONTEXT_MAX_CHARS,
        skip_message_ids=skip_message_ids, skip_user_texts=skip_user_texts,
    )
    parts = _diary_and_memes(gid, names)
    if recent:
        parts.insert(0, recent)
    return "\n".join(parts)


def recent_chat_snapshot(event: MessageEvent, *, limit: int = 10) -> str:
    """续话判断只读取本群旁听，不附近日摘要。"""
    if not isinstance(event, GroupMessageEvent):
        return ""
    _prune_expired_context(event.group_id)
    return context_render.chat_snapshot(
        _group_buffer.get(event.group_id, ()), current_id=str(getattr(event, "message_id", "") or ""), limit=limit,
    )


def _diary_and_memes(group_id: int, names: dict[str, str]) -> list[str]:
    extras: list[str] = []
    if getattr(config, "GROUP_DIARY_INJECT", True):
        try:
            diary = group_diary.format_diary(group_id)
        except Exception:
            diary = ""
        if diary:
            extras.append(diary)
    if getattr(config, "GROUP_ROSTER_INJECT", True):
        try:
            unique, ambiguous = _partition_names(group_id, names, None)
            roster = group_roster.format_roster(
                group_id, name_to_qq=unique, ambiguous=set(ambiguous)
            )
        except Exception:
            roster = ""
        if roster:
            extras.append(roster)
    if getattr(config, "GROUP_MEMES_INJECT", True):
        try:
            tags = group_memes.format_tags(group_id)
        except Exception:
            tags = ""
        if tags:
            extras.append(tags)
    return extras


# 群聊旁听：priority=1 尽量先记录；block=False 不拦截后续插件。
group_recorder = on_message(priority=1, block=False)


@group_recorder.handle()
async def handle_group_record(bot: Bot, event: MessageEvent):
    # 自己的消息由发送钩子记。这里再记一遍会和回声重复。
    if event.user_id == event.self_id:
        return
    remember_private_image(event)
    # 主人的原句单独留一份，给纸鸢学口气。别人的话不进这份样本。
    try:
        owner_voice.observe(event.user_id, event.get_plaintext())
    except Exception:
        pass
    if not isinstance(event, GroupMessageEvent):
        return

    text = event.get_plaintext().strip()
    name = _group_sender_name(event)
    remember_speaker(event.group_id, event.user_id, name)
    if text.startswith("/"):
        return
    content = text_with_mentions(
        event_message(event), self_id=event.self_id, skip_self=True, names=known_speaker_names(event.group_id),
    )
    has_image = any(seg.type == "image" for seg in event.get_message())
    if not content and not has_image:
        return
    # 当前问题稍后也会经过这里，保留消息编号供拼接提示词时排除。
    _append_group_entry(event.group_id, {
        "user_id": event.user_id,
        "message_id": event.message_id,
        "timestamp": time.time(),
        "name": name,
        "text": content,
        "image": "图片" if has_image else "",
        "image_refs": image_refs_of(event) if has_image else [],
    })

    # 被动学高频短句：只计数落盘，不发消息、不跟 repeat_machine 抢复读。
    if getattr(config, "GROUP_MEMES_LEARN", True) and text:
        try:
            group_memes.observe(event.group_id, text)
        except Exception:
            pass


def record_emoji_reaction(
    *,
    group_id: int,
    user_id: int,
    message_id: object,
    emoji_id: object,
    name: str = "",
) -> None:
    """把一次贴表情写成旁听条目，形如「给消息 123 贴了表情：笑哭」。"""
    name_cn = qq_faces.face_name(emoji_id) or f"表情#{emoji_id}"
    entry = {
        "user_id": user_id,
        "message_id": f"emoji-like:{message_id}:{emoji_id}:{user_id}",
        "timestamp": time.time(),
        "name": name or str(user_id),
        "text": f"给消息 {message_id} 贴了表情：{name_cn}",
        "image": "",
    }
    _append_group_entry(int(group_id), entry)


def _emoji_like_rule(event: Event) -> bool:
    """只接收 NapCat 的 group_msg_emoji_like 通知。"""
    return isinstance(event, NoticeEvent) and getattr(event, "notice_type", "") == "group_msg_emoji_like"


emoji_like_recorder = on_notice(rule=_emoji_like_rule, priority=10, block=False)


def _notice_likes(event: NoticeEvent):
    """兼容适配器的直接字段、Pydantic 扩展字段和旧版字典。"""
    likes = getattr(event, "likes", None)
    if likes is not None:
        return likes
    extras = getattr(event, "model_extra", None)
    if isinstance(extras, dict) and extras.get("likes") is not None:
        return extras["likes"]
    try:
        data = event.dict()
    except Exception:
        return None
    return data.get("likes") if isinstance(data, dict) else None


def _notice_emoji_ids(event: NoticeEvent) -> list[object]:
    likes = _notice_likes(event)
    ids = []
    if isinstance(likes, list):
        for item in likes:
            emoji_id = item.get("emoji_id") if isinstance(item, dict) else getattr(item, "emoji_id", None)
            if emoji_id is not None:
                ids.append(emoji_id)
    if ids:
        return ids
    root_id = getattr(event, "emoji_id", None)
    return [root_id] if root_id is not None else []


@emoji_like_recorder.handle()
async def handle_emoji_like(bot: Bot, event: NoticeEvent):
    """旁听贴表情；不拦其它插件，也不主动找模型回复。"""
    group_id = getattr(event, "group_id", None)
    user_id = getattr(event, "user_id", None)
    message_id = getattr(event, "message_id", None)
    # 系统通知可能带有无效账号，查询前过滤，避免打扰 NapCat。
    try:
        user_id = int(user_id)
        group_id = int(group_id)
        self_id = int(getattr(event, "self_id", -1))
    except (TypeError, ValueError, OverflowError):
        return
    if group_id <= 0 or user_id <= 0 or user_id == self_id or message_id is None:
        return
    emoji_ids = _notice_emoji_ids(event)
    if not emoji_ids:
        return

    try:
        info = await bot.get_group_member_info(group_id=group_id, user_id=user_id, no_cache=False)
        name = (info.get("card") or info.get("nickname") or "") if isinstance(info, dict) else ""
    except Exception:
        name = ""

    for emoji_id in emoji_ids:
        record_emoji_reaction(
            group_id=group_id,
            user_id=user_id,
            message_id=message_id,
            emoji_id=emoji_id,
            name=str(name or ""),
        )
