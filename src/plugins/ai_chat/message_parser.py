"""把引用、合并转发、图片和当前正文整理成模型输入。

从 collect_chat 看处理顺序。独立模型命令走 collect_model_command_input，
改图取参考图走 collect_source_images。这里不提交长期记忆，也不发送最终回复。
"""

import asyncio
from dataclasses import dataclass, field

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent
from nonebot.matcher import Matcher

from src.bot_core.qq_mentions import MentionResolver, account_label, event_message, mention_target, text_with_mentions
from src.bot_core.qq_segments import display_name, segment_type

from . import config, group_context, vision
from .message_forward import (
    extract_forward_text as _extract_forward_text,
    flatten_segments as _flatten_segments,
)
from .message_images import (
    ImageBudget as _ImageBudget,
    describe_images as _describe_images,
    event_source_image_segs,
    image_lines,
    iter_source_image_segs,
)
from .message_wait import (
    image_wait_reply,
    needs_read_chat_log as _needs_read_chat_log,
    wait_reply as _wait_reply,
)


@dataclass
class CollectedChat:
    """一次聊天输入。独立命令通过 has_image_input 区分没给图和给了图但读取失败。"""

    text: str
    images: list[tuple[bytes, str]] = field(default_factory=list)
    has_image_input: bool = False


async def collect_model_command_input(
    bot: Bot, args: Message, *, reply_message: Message | None = None,
) -> CollectedChat:
    """只读命令参数。调用方明确传了引用时，才允许在没有直接附图时取一层引用图。"""
    budget = _ImageBudget(attach=True)
    images = iter_source_image_segs(args) or iter_source_image_segs(reply_message)
    if images:
        await _describe_images(bot, images, budget)
    return CollectedChat(
        text=text_with_mentions(args), images=budget.attachments, has_image_input=bool(images),
    )


def event_has_source_image(event: MessageEvent) -> bool:
    return bool(event_source_image_segs(event))


async def collect_source_images(
    bot: Bot,
    event: MessageEvent,
    *,
    include_lookback: bool = False,
) -> list[tuple[bytes, str]]:
    """改图优先取本句和明确引用的图片。明确指向其他内容时不回看无关的图。"""
    segs = event_source_image_segs(event)
    if not segs and include_lookback:
        segs = recent_edit_segments(event)
    return await prepare_edit_segments(bot, segs)


def recent_edit_segments(event: MessageEvent) -> list:
    """已经判定是改图请求时，固定消息到达时的参考图地址，避免等待期间换成别人的新图。"""
    target = _recent_image_target(event, for_edit=True)
    return list(target.get("segs") or []) if target else []


async def prepare_edit_segments(bot: Bot, segs: list) -> list[tuple[bytes, str]]:
    if not segs:
        return []

    # 保留改图入口自己的限制和预处理方式，不调用识图模型。
    limit = int(getattr(config, "VISION_MAX_IMAGES_PER_TURN", 3) or 3)
    if limit > 0:
        segs = segs[:limit]
    fetched = await asyncio.gather(*(vision.prepare_image_for_imagine(bot, seg) for seg in segs))
    return [item for item in fetched if item and item[0]]


async def _extract_reply_text(
    bot: Bot,
    event: MessageEvent,
    *,
    resolver: MentionResolver | None = None,
    budget: _ImageBudget | None = None,
) -> str:
    """展开被引用的消息，并区分机器人自己和其他发言人。"""
    reply = getattr(event, "reply", None)
    if reply is None:
        return ""

    try:
        inline, nested = await _flatten_segments(bot, reply.message, 0, resolver=resolver, budget=budget)
        content = "\n".join(part for part in (inline, nested) if part).strip()
        if not content:
            return ""

        sender = getattr(reply, "sender", None)
        user_id = getattr(sender, "user_id", None)
        if user_id is not None and user_id == event.self_id:
            who = "这是你（机器人）之前说过的话"
        else:
            identity = account_label(user_id, display_name(sender))
            who = f"这是 {identity} 说的话" if identity else "这是别人说的话"
        return f"{who}：\n{content}"
    except Exception:
        # 引用失效时仍然处理当前正文。
        return ""


async def _extract_image_text(
    bot: Bot, event: MessageEvent, *, budget: _ImageBudget | None = None,
) -> str:
    """仅在已经触发 AI 时处理正文里的图片，普通群图片不在后台识别。"""
    if not config.VISION_ENABLED:
        return ""
    images = [seg for seg in event.get_message() if segment_type(seg) == "image"]
    if not images:
        return ""
    descriptions = await _describe_images(bot, images, budget or _ImageBudget())
    return image_lines(descriptions)


def _recent_image_target(event: MessageEvent, *, for_edit: bool = False) -> dict | None:
    """只在明确问图且没有直接附图、引用或其他提及对象时回看本会话。"""
    if not config.VISION_ENABLED or getattr(event, "reply", None) is not None:
        return None
    message = event.get_message()
    if iter_source_image_segs(message):
        return None
    if any(mention_target(seg) not in (None, str(event.self_id)) for seg in message):
        return None
    if not for_edit and not group_context.asks_about_image(event.get_plaintext()):
        return None
    if isinstance(event, GroupMessageEvent):
        targets = group_context.recent_image_targets(event.group_id)
    else:
        targets = group_context.private_image_targets(event)
    return targets[0] if targets else None


async def _lookback_recent_image(
    bot: Bot,
    event: MessageEvent,
    budget: _ImageBudget,
    matcher: Matcher | None = None,
) -> str:
    """读取最近图片。只有识图描述可以回填群记录，附件编号只对本轮有效。"""
    target = _recent_image_target(event)
    if not target:
        return ""
    is_group = isinstance(event, GroupMessageEvent)
    if matcher is not None and getattr(config, "SEND_READ_WAIT_HINT", False):
        await matcher.send(image_wait_reply(event), reply_message=is_group)

    descriptions = await _describe_images(bot, target["segs"], budget)
    useful = [
        desc for desc in descriptions
        if desc and desc not in {"未识别", "无法读取", "未附带"}
    ]
    if not useful:
        return ""
    if is_group:
        if not budget.attach:
            group_context.remember_image_description(
                event.group_id, target["message_id"], "\n".join(useful)
            )
        who = target.get("name") or "有人"
        origin = f"这是刚才 {who} 发在群里的图。"
    else:
        origin = "这是你刚才在这个私聊里发的图。"
    return origin + "\n" + image_lines(descriptions)


async def _render_body(
    original: Message | str, own_text: str | Message | None, resolver: MentionResolver, self_id: int,
) -> tuple[str, str]:
    """返回正文和需要单独补充的 @。自然对话直接读原消息，无需再补一遍。"""
    if own_text is None:
        return await resolver.render(original, skip_self=True), ""

    # 旧接口传入的纯文字原样保留，命令参数中的 Message 则需要解析 @。
    if isinstance(own_text, str):
        body = own_text.strip()
        represented = set()
    else:
        body = await resolver.render(own_text, skip_self=True)
        represented = {mention_target(seg) for seg in own_text}

    # 适配器可能摘掉回复附带的 @。只补缺少的账号，不把原消息的 /命令 混入正文。
    missing = []
    for seg in (Message(original) if isinstance(original, str) else original):
        target = mention_target(seg)
        if target is None or target == str(self_id) or target in represented:
            continue
        represented.add(target)
        missing.append(await resolver.format_mention(seg))
    return body, "、".join(missing)


def _format_chat(body: str, *, reply: str, forward: str, images: str, mentions: str) -> str:
    """没有额外上下文时直接返回正文。否则只拼接有内容的段落。"""
    if not (reply or forward or images or mentions):
        return body
    sections = (
        ("被引用的消息", reply),
        ("合并转发的内容", forward),
        ("图片内容", images),
        ("这条消息提及的账号", mentions),
        ("这条消息", body),
    )
    return "\n\n".join(f"【{title}】\n{text}" for title, text in sections if text)


async def collect_chat(
    bot: Bot,
    event: MessageEvent,
    own_text: str | Message | None = None,
    matcher: Matcher | None = None,
    *,
    attach_images: bool = False,
) -> CollectedChat:
    """整理一次聊天输入。attach_images=True 时返回原图，否则生成识图描述。"""
    group_context.remember_private_image(event)
    if (
        matcher is not None
        and getattr(config, "SEND_READ_WAIT_HINT", False)
        and _needs_read_chat_log(event)
    ):
        await matcher.send(_wait_reply(event), reply_message=isinstance(event, GroupMessageEvent))

    # 正文和引用共用成员查询结果。转发可能来自其他群，另行处理。
    original = event_message(event)
    resolver = MentionResolver(bot, group_id=getattr(event, "group_id", None), self_id=event.self_id)
    resolver.prefetch(original)
    reply = getattr(event, "reply", None)
    if reply is not None:
        resolver.prefetch(getattr(reply, "message", None))

    # 顺序决定谁先拿到图片额度。只有同一批内的图片可以并行处理。
    budget = _ImageBudget(attach=attach_images)
    reply_text = await _extract_reply_text(bot, event, resolver=resolver, budget=budget)
    forward_text = await _extract_forward_text(bot, event, resolver=resolver, budget=budget)
    image_text = await _extract_image_text(bot, event, budget=budget)
    if not image_text:
        image_text = await _lookback_recent_image(bot, event, budget, matcher)
    if image_text and not attach_images:
        group_context.update_image_description(event, image_text)

    body, mentions = await _render_body(original, own_text, resolver, event.self_id)
    text = _format_chat(body, reply=reply_text, forward=forward_text, images=image_text, mentions=mentions)
    return CollectedChat(text=text, images=list(budget.attachments))


async def collect_chat_text(
    bot: Bot,
    event: MessageEvent,
    own_text: str | Message | None = None,
    matcher: Matcher | None = None,
) -> str:
    """兼容旧接口，默认走识图描述并且只返回拼好的文字。"""
    collected = await collect_chat(bot, event, own_text=own_text, matcher=matcher)
    return collected.text
