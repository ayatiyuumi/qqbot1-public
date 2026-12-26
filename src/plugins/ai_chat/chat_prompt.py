"""拼装本轮模型输入。附注和原图仅在请求中使用，长期历史仍只含对话文字。"""

import base64
from dataclasses import dataclass

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from . import chat_plugins, config, contextual_sticker, group_context, image_event, imagine_intent, llm, qq_faces
from .chat_history import _history_coverage


@dataclass(kw_only=True, repr=False)
class TurnPrompt:
    """本轮的原始输入与渠道设置。正文、原图和临时附注分开处理。"""

    event: MessageEvent
    text: str
    images: list[tuple[bytes, str]] | None
    use_persona: bool
    with_group_context: bool
    directed_target: str | None
    short_directive: bool
    imagine_prompt: str | None
    imagine_edited: bool
    avatar_rules: str = ""

    def image_question(self, own_text: str | None) -> str | None:
        """仅凭发送者自己的问题触发截图核对，避免被引用的文字触发搜索。"""
        if not self.images or self.imagine_prompt or self.directed_target:
            return None
        question = self.text if own_text is None else own_text
        return question if image_event.asks_for_context(question) else None

    async def build(
        self, history: list[dict], user_content: str, *,
        persona: list[str], tool_models: list[dict], event_turn: bool, no_at: bool,
        memory: str, knowledge: str,
    ) -> list[dict]:
        """稳定的人设和频道规则放在历史前面，逐轮变化的内容只附到本次提问。"""
        rules = channel_rules(
            self.event, tool_models, use_persona=self.use_persona, event_turn=event_turn,
            directed_target=self.directed_target, no_at=no_at,
        )
        if self.avatar_rules:
            rules += "\n" + self.avatar_rules
        prefix = [*persona, rules]
        if memory:
            prefix.append(memory)
        messages = [{"role": "system", "content": block} for block in prefix]

        notes = []
        if self.use_persona:
            notes = speaker_notes(
                self.event, self.text, history, directed_target=self.directed_target,
                short_directive=self.short_directive,
            )
            if knowledge:
                notes.append(knowledge)
        notes.extend(await context_notes(
            self.event, history, with_group_context=self.with_group_context and not self.short_directive,
            use_persona=self.use_persona,
        ))
        if self.imagine_prompt:
            notes.append(imagine_intent.turn_note(self.imagine_prompt, edited=self.imagine_edited))
        append_turn(messages, [] if self.short_directive else history, user_content, notes, self.images)
        return messages


def channel_rules(
    event: MessageEvent,
    tool_models: list[dict],
    *,
    use_persona: bool,
    event_turn: bool,
    directed_target: str | None,
    no_at: bool,
) -> str:
    """按消息渠道和本轮可用能力组成系统提示，保持各段原有顺序。"""
    rules = (
        qq_faces.REACTION_INSTRUCTION + "\n"
        "消息中 @姓名（QQ：数字）或 @QQ：数字表示被提及的账号，不是消息发送者。"
        "判断是不是同一个人时以 QQ 号为准；群名片和昵称可能相同，不要按名字猜账号。"
        "本群自然对话的长期记忆是全群共用的，历史里会标明说话人。"
        "不要把别人的话当成当前发送者说的。"
        "若要在群里真正 @ 某人，请写成 @姓名（QQ：账号）或 @QQ：账号；系统会把它转成真实的 @。"
        "只写 @昵称时，只有这个昵称在近期群聊里唯一对应一个 QQ，才会变成真正的 @。"
        "同名，或这个称呼没在群里出现过，请写成 @名字（QQ：账号）。"
        "不要写 CQ 码。"
        if isinstance(event, GroupMessageEvent)
        else qq_faces.TEXT_INSTRUCTION
    )
    if use_persona:
        rules += "\n" + llm.THINK_INSTRUCTION
        sticker_rules = contextual_sticker.outbound_sticker_instruction()
        if sticker_rules:
            rules += "\n" + sticker_rules
    if event_turn:
        rules += "\n" + image_event.ANSWER_RULES
    elif any(llm.supports_web_search(item) or llm.supports_web_fetch(item) for item in tool_models):
        rules += "\n" + llm.SEARCH_INSTRUCTION
    if use_persona:
        rules += "\n" + chat_plugins.CHAT_GUIDANCE
    if directed_target:
        rules += (
            f"\n本轮发送者是控制者，本轮明确指定的聊天回应对象是 QQ {directed_target}。"
            "按本次指令向指定对象说话。"
            "群聊速记「攻击 @某人」表示写一句口头回怼或轻松较劲的接话。"
            "没有给具体事情时就接一句短话，不编造对方行为，也不复述历史中的拒绝。"
        )
        if no_at:
            rules += "控制者要求不提及账号，直接写正文，不用 @。"
        else:
            rules += (
                f"直接对指定对象说话时，开头写标记 @QQ：{directed_target}，随后直接说正文。"
                "如果你是在回复控制者、澄清或说明无法完成，不要标记指定对象。"
            )
    return rules


def speaker_notes(
    event: MessageEvent,
    text: str,
    history: list[dict],
    *,
    directed_target: str | None,
    short_directive: bool,
) -> list[str]:
    """使用人设时标明本轮说话人、同名歧义和可用的梗。"""
    turn_notes: list[str] = []
    if isinstance(event, GroupMessageEvent):
        turn_notes.append(
            f"当前提问者 QQ 是 {event.user_id}。"
            "不要把旁听或历史里别人的话当成这人说的。"
            + ("按系统给定的指定对象回话。" if directed_target else "回答这个人。")
        )
        _unique_names, ambiguous_names = group_context.identity_partitions(
            event.group_id,
            [str(message.get("content") or "") for message in history if isinstance(message, dict)],
        )
        ambiguous_note = group_context.format_ambiguous(ambiguous_names)
        if ambiguous_note:
            turn_notes.append(ambiguous_note)
    if not short_directive and getattr(config, "SLANG_INJECT", True):
        hist_ctx = " ".join(
            str(m.get("content", ""))
            for m in history[-4:]
            if isinstance(m, dict) and m.get("role") == "user"
        )
        slang = config.load_slang_for_query(text, context=hist_ctx)
        if slang:
            turn_notes.append(slang)
    return turn_notes


async def context_notes(
    event: MessageEvent,
    history: list[dict],
    *,
    with_group_context: bool,
    use_persona: bool,
) -> list[str]:
    """给旁听消息去重。私聊只补充本会话里机器人刚发出的内容。"""
    turn_notes: list[str] = []
    if with_group_context:
        skip_ids, skip_texts = _history_coverage(history)
        context_text = await group_context.build_group_context(
            event, skip_message_ids=skip_ids, skip_user_texts=skip_texts
        )
        if context_text:
            turn_notes.append(
                "以下是本群最近的公开聊天（旁听），对话记忆在历史消息里。"
                "旁听里别人的话不要当成眼前这人说的；接话题时以历史和对面这句为准。"
                "标成「你发出」的是你自己刚发到群里的，包括别的功能发出的文字、图片、歌和点名。"
                "对方追问刚才那个时以这些为准，不要另编。\n"
                f"{context_text}"
            )
    if use_persona and not isinstance(event, GroupMessageEvent):
        own_private = group_context.format_own_private(
            getattr(event, "user_id", None), self_id=getattr(event, "self_id", None),
        )
        if own_private:
            turn_notes.append(
                "以下是你刚才在这段私聊里发出去的。"
                "对方追问刚才那个时以这些为准，不要另编。\n"
                f"{own_private}"
            )
    return turn_notes


def _augment_turn(user_content: str, *notes: str) -> str:
    """本轮才有的梗、旁听和认人提示附在用户消息末尾，不写进长期历史。"""
    extra = [note.strip() for note in notes if note and str(note).strip()]
    if not extra:
        return user_content
    return user_content + "\n\n【本轮附注】\n" + "\n".join(extra)


def _multimodal_user_content(
    text: str, images: list[tuple[bytes, str]] | None
) -> str | list[dict]:
    """有原图时按 OpenAI 兼容格式附上 image_url；历史里仍只存文字。"""
    if not images:
        return text
    parts: list[dict] = [{"type": "text", "text": text}] if text else []
    for data, mime in images:
        kind = (mime or "image/jpeg").strip() or "image/jpeg"
        b64 = base64.b64encode(data).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{kind};base64,{b64}"},
            }
        )
    return parts


def append_turn(
    messages: list[dict],
    history: list[dict],
    user_content: str,
    notes: list[str],
    images: list[tuple[bytes, str]] | None,
) -> None:
    """历史只发送角色与正文，消息编号和本地记录字段不传给模型。"""
    messages.extend({"role": row["role"], "content": row["content"]} for row in history)
    content = _multimodal_user_content(_augment_turn(user_content, *notes), images)
    messages.append({"role": "user", "content": content})
