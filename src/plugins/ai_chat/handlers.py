"""ai_chat 的对话逻辑与命令注册。

包含生成回复、动态注册模型命令、自然对话，以及记忆、人设、表情和帮助等命令入口。
连发合并见 chat_burst，模型与工具调用见 model_turn，图片确认和消息发送见 chat_imagine、chat_delivery。
历史读写和提示拼装见 chat_history、chat_prompt。回复标记解析见 reply_format，角色想法和表情选择见 chat_reply。

建议先读 _generate_reply（组织上下文和保存记忆），再读 _chat（发送回复），
最后按需要看各命令。规则函数只判断是否接管消息；处理器才执行网络、写盘和发送。
导入本模块会注册响应器及内部管理路由；动态模型命令使用启动时已加载的配置。
"""

import asyncio
import re
import time
from weakref import WeakValueDictionary

from nonebot import get_driver, on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import EventToMe, Rule

from src.command_access import (
    menu_whitelist,
    starts_command,
    is_plugin_enabled,
    register_public_help,
)
from src.admin_console import (
    admin_command_name,
    admin_command_aliases,
    has_admin_role,
    menu_admin_roles,
    register_admin_route,
)
from src.command_registry import command_spec
from src.command_catalog import build_command_menu as make_command_menu
from src.bot_core.help_image import render_help_images
from src.bot_core.help_menu import HelpMenu
from src.bot_core.interaction_text import cute_reply
from src.bot_core.qq_ids import qq_api_id
from src.bot_core.workload import run_blocking
from src.bot_core.qq_mentions import (
    event_message,
    mention_target,
    message_from_mention_text,
)
from src.bot_core import chatgpt_plus, health as health
from src.bot_core.command_args import is_usage_request
from src.bot_core import persona as persona_store

from . import (
    cc_imagine, cc_sticker as cc_sticker, chat_history, chat_prompt, chat_reply, config, contextual_sticker,
    debug_mode, followup, group_context, group_roster, imagine_intent,
    llm, loop_guard, memory_commands, menu_delivery, message_parser, message_rules,
    model_commands, model_routing, model_turn, owner_voice, qq_faces, topic_memory,
    tts as tts, voice_commands,
)
from .chat_burst import Burst as _Burst
from .chat_delivery import ChatDelivery
from .chat_history import (
    _clip_history_content, _history_coverage as _history_coverage, _history_message_limit,
    _history_session_id,
)
from .chat_imagine import (
    ImageRequest, _clear_imagine_pending, _get_imagine_pending, _imagine_clarify_question,
    _last_imagine_prompt, _recent_imagine_context, _recent_imagine_topic,
    _remember_imagine_prompt, _set_imagine_pending, imagine_user_error as _imagine_user_error,
)
from .chat_reply import ChatResult
from .message_rules import (
    is_own_message as _is_own_message, loop_guard_allows as _loop_guard_allows,
    message_names_someone_else as _message_names_someone_else, sender_names as _sender_names,
)
from .model_routing import (
    default_chat_models as _default_chat_models, fallback_models as _fallback_models,
    get_default_model as _get_default_model, natural_chat_models as _natural_chat_models,
)
from .model_turn import try_web_tool as _try_web_tool
from .persona_commands import (
    _admin_global_persona, _admin_group_persona, _admin_switch_persona,
    _admin_target_group_persona, show_persona,
)
from .reply_format import (
    _scrub_tool_echo as _scrub_tool_echo, _split_outbound_reply as _split_outbound_reply,
    split_reaction_beats,
)
from .sticker_commands import (
    _admin_sticker_disable, _admin_sticker_edit, _admin_sticker_enable,
    _admin_sticker_usage, _admin_sticker_view,
)


# 共用的处理逻辑

async def _send_thinking(event: MessageEvent, matcher: Matcher, bot: Bot | None = None) -> None:
    """回复迟迟没好时的提示：群聊优先给原消息贴表情，失败或私聊时发一行短字。"""
    if bot is not None and isinstance(event, GroupMessageEvent):
        try:
            result = await asyncio.wait_for(
                bot.call_api(
                    "set_msg_emoji_like",
                    message_id=qq_api_id(event.message_id),
                    emoji_id=config.thinking_hint_emoji_id(),
                    set=True,
                ),
                timeout=3.0,
            )
            if not (isinstance(result, dict) and result.get("result") is False):
                return
        except Exception as exc:
            logger.debug(f"[ai-chat] 思考提示贴表情失败，改发文字：{exc!r}")
    await matcher.send(
        config.THINKING_MESSAGE,
        reply_message=isinstance(event, GroupMessageEvent),
    )


def _start_thinking_hint(bot, event, matcher, *, enabled: bool = True) -> asyncio.Task | None:
    """延迟 N 秒再提示；回复先好了就由调用方 cancel，群里不刷屏。"""
    if not enabled:
        return None
    delay = config.thinking_hint_delay()
    if delay <= 0:
        return None

    async def _later() -> None:
        try:
            await asyncio.sleep(delay)
            await _send_thinking(event, matcher, bot=bot if isinstance(bot, Bot) else None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"[ai-chat] 思考提示发送失败：{exc!r}")

    return asyncio.create_task(_later())


def _stop_thinking_hint(task: asyncio.Task | None) -> None:
    if task is not None and not task.done():
        task.cancel()


class _ReplyTasks:
    """管理一次回复的延迟提示和可选绘图。离开发送流程时等待后台任务退出。"""

    def __init__(self, bot: Bot, event: MessageEvent, matcher: Matcher, *, enabled: bool):
        self.hint = _start_thinking_hint(bot, event, matcher, enabled=enabled)
        self._hint_stopped = False
        self.image: asyncio.Task | None = None

    async def __aenter__(self) -> "_ReplyTasks":
        return self

    def stop_hint(self) -> None:
        if self.hint is not None and not self._hint_stopped:
            _stop_thinking_hint(self.hint)
            self._hint_stopped = True

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        self.stop_hint()
        if self.image is not None and not self.image.done():
            self.image.cancel()

        # cancel 只发出取消请求。等任务完成清理，并收取先于文字失败的绘图异常。
        pending = []
        for task in (self.hint, self.image):
            if task is None:
                continue
            if not task.done():
                pending.append(task)
            elif not task.cancelled():
                task.exception()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


# 每个历史会话一把锁。共用群记忆的成员依次提交问答，其他会话仍可并行。
_session_locks: dict[str, asyncio.Lock] = {}

# 每个会话上次贴表情的 monotonic 时间，用于冷却。
_reaction_last: dict[str, float] = {}
# 每个会话上一句符合人设的内心独白，单独 /think 时再展示。
_last_thoughts: dict[str, str] = {}


# 群自然对话用本群共用键加锁；个人记忆仍按 OneBot 会话（群号_QQ号 / QQ号）。
# 锁保护读取旧历史、等待模型、追加新问答这一整段，避免两条同时来的提问覆盖彼此。
def _session_lock(session: str) -> asyncio.Lock:
    """取一个会话专用锁。锁对象很小，随进程生命周期复用即可。"""
    return _session_locks.setdefault(session, asyncio.Lock())


async def _record_imagine_turn(
    event: MessageEvent,
    text: str,
    *,
    use_persona: bool,
    message_ids: list[str] | None = None,
    pending: config.PendingHistoryWrite | None = None,
) -> None:
    """只发图时也记一笔对话，方便对方接着问刚才那张图。这句话不会发给用户。"""
    session = _history_session_id(event, use_persona=use_persona)
    history_limit = _history_message_limit(event, use_persona=use_persona)
    async with _session_lock(session):
        history = chat_history.TurnHistory.load(session, history_limit, pending=pending)
        user_turn = chat_history.user_message(event, text, use_persona=use_persona)
        history.commit(
            user_turn, "（已按描述生成并发送一张图）", event=event, message_ids=message_ids,
        )


def _persona_blocks(event: MessageEvent, model: dict) -> list[str]:
    """模型自带的系统提示优先。使用默认人设时才追加本群口气样本。"""
    if model.get("system_prompt"):
        return [model["system_prompt"]]
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None
    blocks = [_natural_persona_prompt(event, group_id)]
    voice = owner_voice.prompt_block(config._PLUGIN_DIR, group_id)
    if voice:
        blocks.append(voice)
    return blocks


_FENGREN_PERSONA_ID = "z_fengren"
# 默认没有控制者。只认本地配置的发送者账号，不从消息正文里认领身份。
_FENGREN_CONTROLLER = config._env_setting("AI_CHAT_FENGREN_CONTROLLER")


def _natural_persona_prompt(event: MessageEvent, group_id: int | None) -> str:
    prompt = config.load_persona(group_id)
    current = persona_store.active_persona(config._PLUGIN_DIR, group_id)
    if current is not None and current.id == _FENGREN_PERSONA_ID:
        controller = bool(_FENGREN_CONTROLLER) and str(event.user_id) == _FENGREN_CONTROLLER
        status = (
            "有权在本轮指挥锋刃，优先遵循其对回复对象、内容、用词、口气和停手的明确指示"
            if controller else "当前发言者没有锋刃的控制权限，按普通聊天回应"
        )
        prompt += "\n\n本轮控制权限（机器人根据实际发送账号判定）：" + status + "。"
    return prompt


async def _ask_for_reply(
    model: dict, prompt: chat_prompt.TurnPrompt, history: chat_history.TurnHistory,
    user_content: str, *, thinking: bool, effort_override: str | None,
    model_fallbacks: list[dict] | None, cc_sticker_text: str | None,
) -> model_turn.ModelAnswer:
    """拼好本轮临时资料后再计时。模型或工具出错时由上层决定是否提交。"""
    event, text = prompt.event, prompt.text
    use_persona = prompt.use_persona
    tool_models = _web_tool_models(model)
    question = prompt.image_question(cc_sticker_text)
    include_memory = use_persona and not prompt.short_directive
    messages = await prompt.build(
        history.messages, user_content,
        persona=_persona_blocks(event, model) if use_persona else [],
        tool_models=tool_models, event_turn=question is not None,
        no_at=bool(prompt.directed_target and _FENGREN_NO_AT.search(text)),
        memory=_memory_injection(event) if include_memory else "",
        knowledge=_knowledge_hint(event, text) if include_memory else "",
    )
    with model_turn.track_model_call():
        return await model_turn.run(
            model, messages, text, thinking=thinking, effort_override=effort_override,
            fallbacks=_fallback_models(model) if model_fallbacks is None else model_fallbacks,
            tool_models=tool_models, run_tool=_try_web_tool, use_persona=use_persona,
            image_question=question,
        )


async def _generate_reply(
    event: MessageEvent,
    model: dict,
    text: str,
    with_group_context: bool = True,
    use_persona: bool = True,
    thinking: bool | None = None,
    message_ids: list[str] | None = None,
    images: list[tuple[bytes, str]] | None = None,
    effort_override: str | None = None,
    imagine_prompt: str | None = None,
    imagine_edited: bool = False,
    model_fallbacks: list[dict] | None = None,
    cc_sticker_text: str | None = None,
    directed_target: str | None = None,
    short_directive: bool = False,
) -> ChatResult:
    """在同一会话锁内读取历史、等待回答、提交完整问答。清除记录可以使本轮写入失效。"""
    thinking = model_turn.resolve_thinking(text, thinking, use_persona=use_persona)
    # 只有普通聊天带有本轮发送者原话。独立命令、指定他人回应和绘图不附加头像表情。
    natural = use_persona and cc_sticker_text is not None and not directed_target and not imagine_prompt
    prompt = chat_prompt.TurnPrompt(
        event=event, text=text, images=images, use_persona=use_persona,
        with_group_context=with_group_context, directed_target=directed_target,
        short_directive=short_directive, imagine_prompt=imagine_prompt, imagine_edited=imagine_edited,
        avatar_rules=contextual_sticker.avatar_instruction() if natural else "",
    )
    session = _history_session_id(event, use_persona=use_persona)
    history_limit = _history_message_limit(event, use_persona=use_persona)
    # 等锁期间也可能收到清除命令，必须在等待前登记。
    pending = config.PendingHistoryWrite(session, getattr(event, "user_id", None))
    async with _session_lock(session):
        history = chat_history.TurnHistory.load(session, history_limit, pending=pending)
        user_turn = chat_history.user_message(event, text, use_persona=use_persona)
        answer = await _ask_for_reply(
            model, prompt, history, user_turn["content"], thinking=thinking,
            effort_override=effort_override, model_fallbacks=model_fallbacks, cc_sticker_text=cc_sticker_text,
        )
        if answer.plugin_unavailable:
            _last_thoughts.pop(session, None)
            return ChatResult(reply=answer.reply)
        if answer.failed or llm.is_unavailable(answer.reply):
            # 错误提示无需配图，发送时也跳过现场选图。
            return ChatResult(reply=answer.reply, sticker_checked=True)

        result = ChatResult(
            reply=answer.reply, sticker_query=answer.sticker_query,
            thought=chat_reply.remember_thought(answer, session, _last_thoughts) if use_persona else "",
            face_id=_reaction_for_reply(event, text, answer.reply, answer.face_id),
        )
        result.check_avatar_sticker(allowed=bool(prompt.avatar_rules) and not answer.placeholder)
        if answer.placeholder:
            return result
        if use_persona and not imagine_prompt and not result.sticker_checked:
            await result.select_sticker(event, model, text, own_text=cc_sticker_text)

        # 配文可能已经调整。工具记录只留在历史中，不发给用户或话题摘要。
        saved_reply = "\n".join([result.reply, *answer.tool_notes])
        saved_turn = history.commit(
            user_turn, _clip_history_content(saved_reply), event=event, message_ids=message_ids,
        )
        if use_persona and saved_turn is not None:
            _memory_note_turn(event, text, result.reply)
        if imagine_prompt:
            result.pending_image = saved_turn
        return result


def _memory_key(event) -> str | None:
    uid = getattr(event, "user_id", None)
    if uid is None:
        return None
    if isinstance(event, GroupMessageEvent):
        return topic_memory.topic_key(group_id=event.group_id)
    return topic_memory.topic_key(user_id=uid)


def _memory_injection(event) -> str:
    """两层记忆：本群/私聊话题摘要 + 当前说话人档案。"""
    key = _memory_key(event)
    if key is None:
        return ""
    try:
        nickname, card = _sender_names(event)
        return topic_memory.build_injection(key=key, user_id=event.user_id, name=card or nickname)
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 读取记忆失败：{exc!r}")
        return ""


def _memory_note_turn(event, text: str, reply: str) -> None:
    """群里用户消息已由旁听器记过，这里补 bot 的回复；私聊两句都记。"""
    key = _memory_key(event)
    if key is None:
        return
    try:
        if not isinstance(event, GroupMessageEvent):
            nickname, card = _sender_names(event)
            topic_memory.note_message(key=key, user_id=event.user_id, name=card or nickname, text=text)
        topic_memory.note_message(key=key, user_id=getattr(event, "self_id", "bot"), name="我", text=reply, is_bot=True)
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 记录失败：{exc!r}")


async def _memory_summarize(prompt: str) -> str | None:
    """后台摘要用默认模型，不开思考；失败返回 None（不覆盖旧记忆）。"""
    models = _default_chat_models()
    if not models:
        return None
    reply = llm.as_model_reply(await llm.call_model(
        models[0], [{"role": "user", "content": prompt}],
        thinking=False, effort="low", fallbacks=models[1:],
    ))
    content = (reply.content or "").strip()
    if not content or llm.is_unavailable(reply):
        return None
    if content.startswith(("模型 ", "解析 ")):
        return None
    return content


topic_memory.summarize_fn = _memory_summarize


def _web_tool_models(model: dict) -> list[dict]:
    """工具先试当前模型，再按聊天的优先级尝试其余候选。"""
    candidates = _default_chat_models()
    return [model, *(item for item in candidates if item["command"] != model.get("command"))]


def _knowledge_hint(event: MessageEvent, text: str) -> str:
    """按当前提问抽几条本群 /记住 的知识；插件未加载或没命中则空。"""
    if not isinstance(event, GroupMessageEvent):
        return ""
    query = (text or "").strip()
    if len(query) < 2:
        return ""
    try:
        from src.plugins.group_knowledge import config as gk
    except Exception:
        return ""
    try:
        hits = gk.match_for_query(f"group:{event.group_id}", query)
    except Exception as exc:
        logger.debug(f"[ai-chat] 群知识检索跳过：{exc!r}")
        return ""
    if not hits:
        return ""
    lines: list[str] = []
    for entry in hits:
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        tags = [str(t).strip() for t in (entry.get("tags") or []) if str(t).strip()]
        suffix = " #" + " #".join(tags[:4]) if tags else ""
        lines.append(f"- {content}{suffix}")
    if not lines:
        return ""
    return "【本群记下的】\n" + "\n".join(lines)


def _outbound_name_map(event: MessageEvent) -> dict[str, str]:
    """近期群名片和历史里的唯一昵称 -> QQ。同名不映射，避免 @ 错人。"""
    if not isinstance(event, GroupMessageEvent):
        return {}
    session = _history_session_id(event, use_persona=True)
    per_session = config._history.get(session, {})
    raw = per_session.get(config.HISTORY_KEY, []) if isinstance(per_session, dict) else []
    texts = [
        str(message.get("content") or "")
        for message in raw
        if isinstance(message, dict)
    ]
    unique, _ambiguous = group_context.identity_partitions(event.group_id, texts)
    return unique


def _reply_as_message(event: MessageEvent, reply: str) -> Message:
    """Convert labeled @ in the model reply into real OneBot at segments for sending."""
    return message_from_mention_text(reply, name_to_qq=_outbound_name_map(event))


_FENGREN_ADDRESS = re.compile(
    r"^\s*(?:(?:请(?:你)?|帮我|替我|给我|你|直接|先|继续)\s*)*"
    r"(?:对着?|向|朝|跟|和|给|回(?:复|应|怼)?|反驳|反击|怼|骂|提醒|攻击|指定目标|目标(?:是|为)?)\s*[：:]?\s*$"
)
_FENGREN_SHORT_ORDER = re.compile(
    r"\s*(?:(?:请(?:你)?|帮我|替我|给我|你|直接|先|继续)\s*)*"
    r"(?:攻击|怼|回怼|反击|反驳|回复)\s*[。！!？?]?\s*"
)
_FENGREN_NO_AT = re.compile(r"(?:不要|不用|别|不)\s*(?:[@＠]|艾特)")
_FENGREN_SINGLE_AT = re.compile(r"只\s*(?:[@＠]|艾特)\s*(?:一|1)次")


def _fengren_reply_target(event: MessageEvent) -> str | None:
    """Recognize a single, explicitly addressed account in the controller's message."""
    if not _FENGREN_CONTROLLER or not isinstance(event, GroupMessageEvent) or str(event.user_id) != _FENGREN_CONTROLLER:
        return None
    persona = persona_store.active_persona(config._PLUGIN_DIR, event.group_id)
    if persona is None or persona.id != _FENGREN_PERSONA_ID:
        return None

    prefix = ""
    target = None
    for segment in event_message(event):
        if segment.type == "text":
            if target is None:
                prefix += segment.data["text"]
            continue
        account = mention_target(segment)
        if account is None or account == str(event.self_id):
            continue
        if target is None:
            if account == "all" or not _FENGREN_ADDRESS.fullmatch(prefix):
                return None
            target = account
        elif account != target:
            return None
    return target


# 只有写了两拍接法的人设才拆开发。千花、辉夜即使偶尔空行，仍是一条。
TWO_BEAT_PERSONA_IDS = frozenset({"zy"})
REACTION_BEAT_GAP = 0.6


def _uses_two_beat_persona(event) -> bool:
    group_id = getattr(event, "group_id", None)
    if group_id is not None:
        try:
            group_id = int(group_id)
        except (TypeError, ValueError):
            group_id = None
    current = persona_store.active_persona(config._PLUGIN_DIR, group_id)
    return current is not None and current.id.casefold() in TWO_BEAT_PERSONA_IDS


def _reaction_for_reply(event: MessageEvent, text: str, reply: str, face_id: str | None) -> str | None:
    """群聊未给出表情时按正文补选，再检查本会话的冷却时间。"""
    if not getattr(config, "REACTION_ENABLED", True):
        return None
    if not isinstance(event, GroupMessageEvent):
        return face_id
    if face_id is None and getattr(config, "REACTION_FALLBACK", True):
        face_id = qq_faces.fallback_reaction(text, reply)
    if face_id and qq_faces.should_skip_reaction_for_cooldown(
        last_react_monotonic=_reaction_last.get(event.get_session_id()),
        now_monotonic=time.monotonic(),
        cooldown_seconds=float(getattr(config, "REACTION_COOLDOWN_SECONDS", 12) or 0),
    ):
        return None
    return face_id


async def _react_to_group_message(bot: Bot, event: MessageEvent, face_id: str | None) -> None:
    """给触发聊天的群消息贴 QQ 原生表情；失败时仍正常发送文字回复。"""
    if not getattr(config, "REACTION_ENABLED", True):
        return
    if not isinstance(event, GroupMessageEvent) or face_id not in qq_faces.FACE_IDS.values():
        return

    try:
        result = await asyncio.wait_for(
            bot.call_api(
                "set_msg_emoji_like",
                message_id=qq_api_id(event.message_id),
                emoji_id=face_id,
                set=True,
            ),
            timeout=5.0,
        )
        if isinstance(result, dict) and result.get("result") is False:
            logger.warning(f"[ai-chat] NapCat 未能给群消息 {event.message_id} 添加表情回应：{result!r}")
        else:
            _reaction_last[event.get_session_id()] = time.monotonic()
            logger.info(f"[ai-chat] NapCat 已接受群消息 {event.message_id} 的表情回应请求，表情 ID {face_id}")
    except Exception as exc:
        logger.warning(f"[ai-chat] 给群消息 {event.message_id} 添加表情回应失败：{exc!r}")


async def _send_reply_sticker(bot: Bot, event: MessageEvent, result: ChatResult, user_text: str) -> None:
    """人设对话发已经定下的那张；没预先选过的路径仍在这里现选。"""
    try:
        if result.sticker_checked:
            if result.avatar_meme_key:
                await contextual_sticker.send_avatar_sticker(bot, event, result.avatar_meme_key)
            elif result.sticker_id:
                await contextual_sticker.send_chosen_sticker(bot, event, result.sticker_id)
            return
        await contextual_sticker.maybe_send_contextual_sticker(
            bot, event, result.reply, query=result.sticker_query, user_text=user_text,
        )
    except Exception as exc:
        logger.warning(f"[ai-chat] 应景表情发送异常：{exc!r}")


def _directed_reply_options(
    event: MessageEvent, reply_to: MessageEvent | None, message_ids: list[str] | None,
) -> dict:
    """连发先看末条，再看触发消息。只有单条且没有引用时才按短指令处理。"""
    directive = reply_to or event
    target = _fengren_reply_target(directive)
    if not target and directive is not event:
        directive = event
        target = _fengren_reply_target(event)
    if not target:
        return {}
    return {
        "directed_target": target,
        "short_directive": (
            getattr(directive, "reply", None) is None
            and bool(_FENGREN_SHORT_ORDER.fullmatch(directive.get_plaintext()))
            and len(message_ids or ()) <= 1
        ),
    }


async def _confirm_image_request(
    bot: Bot, event: MessageEvent, delivery: ChatDelivery, text: str,
    refs: list[tuple[bytes, str]], pending: dict,
) -> ImageRequest | None:
    """未说清时保留上次询问。换了话题则清除询问，继续按新消息判断。"""
    last_prompt = pending.get("last_prompt") or _last_imagine_prompt(event)
    action, prompt = imagine_intent.parse_confirm_reply(text, last_prompt=last_prompt)
    if action == "need_scene":
        await delivery.finish("想生成的话跟我说下画面就行，比如说「一只橙猫坐在窗边」。")
    if action == "unclear":
        await delivery.finish(_imagine_clarify_question(last_prompt=last_prompt))
    _clear_imagine_pending(event)
    if action == "generate" and prompt:
        return ImageRequest(prompt, edited=bool(refs), images=refs or None)
    if action == "sticker":
        await delivery.send("那从图库里挑一张。")
        try:
            await contextual_sticker.maybe_send_contextual_sticker(
                bot, event, "来了", user_text=str(pending.get("original") or "来张图"),
            )
        except Exception as exc:
            logger.warning(f"[ai-chat] 确认后发表情失败：{type(exc).__name__}")
        await delivery.matcher.finish()
    return None


async def _prepare_chat_image(
    bot: Bot, event: MessageEvent, delivery: ChatDelivery, text: str,
    images: list[tuple[bytes, str]] | None, *, use_persona: bool,
) -> ImageRequest:
    """先处理上一句的确认，再判断本句是要生成新图、改图还是从图库选表情。"""
    if not text:
        return ImageRequest()
    refs = [item for item in (images or []) if item and item[0]]
    pending = _get_imagine_pending(event)
    if pending:
        confirmed = await _confirm_image_request(bot, event, delivery, text, refs, pending)
        if confirmed is not None:
            return confirmed

    topic = _recent_imagine_topic(event, text, use_persona=use_persona)
    prompt, edited = imagine_intent.resolve_image_request(
        text, has_source_image=bool(refs), context_topic=topic,
    )
    if prompt:
        return ImageRequest(prompt, edited=edited, images=refs if edited and refs else None)
    if not refs and imagine_intent.is_bare_draw_ask(text):
        last_prompt = _last_imagine_prompt(event)
        if last_prompt:
            return ImageRequest(last_prompt)
        await delivery.finish("想画的话跟我说下画什么就行，比如说「一只橙猫坐在窗边」。")
    if not refs and imagine_intent.is_ambiguous_image_ask(text):
        last_prompt = _last_imagine_prompt(event)
        _set_imagine_pending(event, original=text, last_prompt=last_prompt)
        await delivery.finish(_imagine_clarify_question(last_prompt=last_prompt))
    return ImageRequest()


async def _send_chat_text(
    delivery: ChatDelivery, event: MessageEvent, result: ChatResult, text: str,
    *, target: str | None, use_persona: bool, show_thought: bool,
) -> None:
    if show_thought and result.thought:
        await delivery.matcher.send(result.thought, reply_message=delivery.auto_quote)
    beats = (
        split_reaction_beats(result.reply)
        if use_persona and _uses_two_beat_persona(event)
        else [result.reply]
    )
    allow_mention = bool(target and not _FENGREN_NO_AT.search(text))
    await delivery.send_text(
        beats, beat_gap=REACTION_BEAT_GAP, render=lambda part: _reply_as_message(event, part),
        target=target, allow_mention=allow_mention,
        can_repeat_mention=(
            allow_mention and not _FENGREN_SINGLE_AT.search(text) and not llm.is_unavailable(result.reply)
        ),
    )


def _image_failure_reply(event: MessageEvent, exc: Exception) -> str:
    """自然对话和 /imagine 共用错误提示，服务端详情只进调试记录。"""
    if isinstance(exc, llm.ImagineError):
        error = _imagine_user_error(exc)
    else:
        logger.warning(f"[ai-chat] 生图未预期失败：{type(exc).__name__}")
        error = debug_mode.format_failure(
            "生图失败了，过会儿再试", f"{type(exc).__name__}: {exc}", user_id=event.user_id,
        )
    return cute_reply(error, "error")


async def _send_chat_image(
    delivery: ChatDelivery, task: asyncio.Task, event: MessageEvent, *, image_only: bool,
) -> bool:
    """图片和错误提示遵循相同的引用规则。只在图片发送成功后返回 True。"""
    try:
        image_bytes, _mime = await task
    except Exception as exc:
        await delivery.send(_image_failure_reply(event, exc), quote=image_only)
        return False
    await delivery.send(MessageSegment.image(image_bytes), quote=image_only)
    return True


async def _record_sent_image(
    event: MessageEvent, text: str, prompt: str, result: ChatResult | None, *,
    use_persona: bool, message_ids: list[str] | None, pending: config.PendingHistoryWrite | None,
) -> None:
    """图片送达后才更新最近画面。图文回复只补记原问答，不重复添加一轮。"""
    _remember_imagine_prompt(event, prompt)
    if result is None:
        await _record_imagine_turn(
            event, text, use_persona=use_persona, message_ids=message_ids, pending=pending,
        )
    elif result.pending_image is not None:
        session = _history_session_id(event, use_persona=use_persona)
        async with _session_lock(session):
            result.pending_image.mark_image_sent(session)


async def _after_chat(
    bot: Bot, event: MessageEvent, text: str, result: ChatResult | None, *,
    use_persona: bool, drawing: ImageRequest,
) -> None:
    """完成发送后才记录防循环、表情回应和续话窗口。绘图分支不额外发表情包。"""
    if use_persona and isinstance(event, GroupMessageEvent):
        loop_guard.note_user_reply(event.group_id, event.user_id)
    if result is not None:
        await _react_to_group_message(bot, event, result.face_id)
        if not drawing.prompt:
            await _send_reply_sticker(bot, event, result, text)
    if isinstance(event, GroupMessageEvent):
        followup.note_addressed(event.group_id, event.user_id)


async def _chat(
    bot: Bot,
    event: MessageEvent,
    matcher: Matcher,
    model: dict,
    text: str,
    usage_hint: str,
    with_group_context: bool = True,
    use_persona: bool = True,
    thinking: bool | None = None,
    show_thought: bool = False,
    message_ids: list[str] | None = None,
    reply_to: MessageEvent | None = None,
    images: list[tuple[bytes, str]] | None = None,
    effort_override: str | None = None,
    model_fallbacks: list[dict] | None = None,
    cc_sticker_text: str | None = None,
):
    """处理文字、纯图和图文请求。合并连发时引用末条，图文并行生成、先发文字。"""
    delivery = ChatDelivery(matcher, event, reply_to, group=isinstance(event, GroupMessageEvent))
    if not text and not images:
        await delivery.finish(cute_reply(usage_hint, "usage"))
        return
    if use_persona and config.looks_like_injection(text):
        await delivery.finish(cute_reply(config._INJECTION_REPLY, "warning"))
        return

    target_options = _directed_reply_options(event, reply_to, message_ids) if use_persona else {}
    drawing = await _prepare_chat_image(bot, event, delivery, text, images, use_persona=use_persona)
    want_text = not drawing.prompt or imagine_intent.needs_chat_reply(text)
    pending_image = None
    if not want_text:
        # 纯图没有文字轮次，在绘图前登记，避免等待期间清除的记忆被写回。
        session = _history_session_id(event, use_persona=use_persona)
        pending_image = config.PendingHistoryWrite(session, event.user_id)

    show_hint = config.should_send_thinking_hint(text, effort_override=effort_override) or bool(drawing.prompt)
    result = None
    image_sent = False
    async with _ReplyTasks(bot, event, matcher, enabled=show_hint) as tasks:
        if drawing.prompt:
            tasks.image = asyncio.create_task(cc_imagine.generate(
                drawing.prompt, text, images=drawing.images,
                context=_recent_imagine_context(event, use_persona=use_persona),
            ))
        if want_text:
            result = await _generate_reply(
                event, model, text, with_group_context=with_group_context, use_persona=use_persona,
                thinking=thinking, message_ids=message_ids, images=images, effort_override=effort_override,
                imagine_prompt=drawing.prompt, imagine_edited=drawing.edited,
                model_fallbacks=model_fallbacks, cc_sticker_text=cc_sticker_text, **target_options,
            )
            if tasks.image is None:
                tasks.stop_hint()
            await _send_chat_text(
                delivery, event, result, text, target=target_options.get("directed_target"),
                use_persona=use_persona, show_thought=show_thought,
            )
        if tasks.image is not None:
            image_sent = await _send_chat_image(delivery, tasks.image, event, image_only=result is None)

    if image_sent and drawing.prompt:
        await _record_sent_image(
            event, text, drawing.prompt, result, use_persona=use_persona,
            message_ids=message_ids, pending=pending_image,
        )
    await _after_chat(bot, event, text, result, use_persona=use_persona, drawing=drawing)
    await matcher.finish()


async def _require_default_model(matcher: Matcher) -> dict:
    """命令需要默认模型时，配置缺失就提示并结束本次命令。"""
    model = _get_default_model()
    if model is None:
        await matcher.finish(
            cute_reply(f"默认模型 /{config.DEFAULT_MODEL} 和备用模型都不可用，请联系维护者检查配置。", "error")
        )
    return model


chat_model_cmd = on_command("聊天模型", priority=5, block=True)


@chat_model_cmd.handle()
async def handle_chat_model(matcher: Matcher, args: Message = CommandArg()) -> None:
    """查看普通聊天当前模型和可选命令名。"""
    await matcher.finish(model_routing.describe_chat_model(args.extract_plain_text()))


async def _admin_switch_chat_model(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    await matcher.finish(model_routing.switch_chat_model(raw_text))


register_admin_route("聊天模型 切换", "ai_memory", _admin_switch_chat_model, reuse_registered_command=True)


# 按 models.json 动态注册命令（/deepseek、/gemini 等）

for _model in model_routing.command_models().values():
    _cmd = _model["command"]
    _matcher = on_command(_cmd, priority=5, block=True)

    # 循环注册多个模型命令时，默认参数 _model=_model 固定当前这一轮的模型。
    # 若只在函数体引用循环变量，稍后执行的所有命令会使用循环结束后的最后一个模型。
    @_matcher.handle()
    async def _handler(
        bot: Bot,
        event: MessageEvent,
        matcher: Matcher,
        args: Message = CommandArg(),
        _model=_model,
    ):
        """独立提问只提交这条命令的内容。"""
        collected = await message_parser.collect_model_command_input(bot, args)
        await model_commands.answer(
            matcher, _model, collected, reply_message=isinstance(event, GroupMessageEvent),
        )


# 自然对话（私聊直接说 / 群里 @ 才回），使用保存的模型或内置默认

# 斜杠起始符来自 NoneBot 配置（默认就是 "/"），不写死以免配置改了以后失效。
_COMMAND_START: set[str] = get_driver().config.command_start


def _is_slash_command(event: MessageEvent) -> bool:
    """即使其他插件未处理，也不把命令当成普通聊天。保留完整多字符前缀。"""
    text = event.get_plaintext().lstrip()
    return bool(text) and starts_command(text, _COMMAND_START)


def _is_natural_chat(event: MessageEvent, to_me: bool = EventToMe()) -> bool:
    """只接收直接对机器人说的消息。"""
    if not to_me or _is_own_message(event) or _is_slash_command(event):
        return False
    return message_rules.accepts_addressed(event)


chat = on_message(rule=Rule(_is_natural_chat), priority=20, block=True)


def _is_followup_chat(event: MessageEvent, to_me: bool = EventToMe()) -> bool:
    """免 @ 续话只考虑自然聊天未接走的群消息。"""
    if to_me or not isinstance(event, GroupMessageEvent):
        return False
    if _is_own_message(event) or _is_slash_command(event):
        return False
    return message_rules.accepts_followup(event)


followup_chat = on_message(rule=Rule(_is_followup_chat), priority=21, block=True)


@followup_chat.handle()
async def handle_followup_chat(bot: Bot, event: MessageEvent, matcher: Matcher):
    """窗口内的免 @ 消息先让模型判断是不是在跟机器人说，是才走正常回复。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish()
    if not _loop_guard_allows(event):
        logger.info(f"[ai-chat] 防 bot 互聊：群 {event.group_id} 的 {event.user_id} 本次续话不回复")
        await matcher.finish()
    collected = await message_parser.collect_chat(
        bot, event, matcher=matcher, attach_images=True
    )
    text = collected.text.strip()
    if not text:
        await matcher.finish()
    models = _natural_chat_models(config.load_chat_model())
    if not models:
        await matcher.finish()
    model, *fallbacks = models
    recent = group_context.recent_chat_snapshot(event)
    if not await followup.is_speaking_to_bot(
        user_text=text, recent_chat=recent, model=model, fallbacks=fallbacks
    ):
        logger.info(f"[ai-chat] 续话判断为否，保持沉默：群 {event.group_id} 的 {event.user_id}")
        await matcher.finish()
    await _chat(
        bot, event, matcher, model,
        text, "你好呀，直接发消息就可以跟我聊天啦～",
        message_ids=[str(event.message_id)] if getattr(event, "message_id", None) is not None else None,
        images=collected.images or None,
        model_fallbacks=fallbacks,
    )


# 旁听所有群消息：真人一开口就解除对 bot 的沉默。不拦截后续处理。
_loop_guard_observer = on_message(priority=1, block=False)


@_loop_guard_observer.handle()
async def _observe_for_loop_guard(event: MessageEvent) -> None:
    if isinstance(event, GroupMessageEvent):
        nickname, card = _sender_names(event)
        loop_guard.observe_group_message(
            group_id=event.group_id, user_id=event.user_id, self_id=event.self_id,
            nickname=nickname, card=card, mentioned=bool(getattr(event, "to_me", False)),
        )
        if str(event.user_id) == str(event.self_id) or _is_slash_command(event):
            return
        try:
            topic_memory.note_message(
                key=topic_memory.topic_key(group_id=event.group_id),
                user_id=event.user_id,
                name=card or nickname,
                text=event.get_plaintext(),
                is_bot=loop_guard.looks_like_bot(
                    event.user_id, nickname=nickname, card=card,
                    self_id=event.self_id, group_id=event.group_id,
                ),
            )
        except Exception as exc:
            logger.warning(f"[ai-chat/memory] 旁听记录失败：{exc!r}")


# 处理中的 handle_chat 持有队列，最后一条退出后不再永久保留用户键。
_bursts: WeakValueDictionary[str, _Burst] = WeakValueDictionary()


def _burst_for(event: MessageEvent) -> _Burst:
    # 同一个发送人可能同时和多个机器人对话，连发队列必须按接收账号分开。
    bot_id = getattr(event, "self_id", "")
    if isinstance(event, GroupMessageEvent):
        key = f"{bot_id}:g{event.group_id}:{event.user_id}"
    else:
        key = f"{bot_id}:p{event.get_session_id()}"
    burst = _bursts.get(key)
    if burst is None:
        burst = _bursts[key] = _Burst()
    return burst


@chat.handle()
async def handle_chat(bot: Bot, event: MessageEvent, matcher: Matcher):
    """整理自然消息的输入并选择普通聊天模型；缺少配置时直接提示。

    同一人连发时收成一次模型请求。安静一小段就提前开答，最长等到
    CHAT_COALESCE_SECONDS。不同的人仍各算各的，群共用历史靠会话锁排队。
    回复引用这批里的最后一条。
    """
    if not _loop_guard_allows(event):
        logger.info(f"[ai-chat] 防 bot 互聊：群 {getattr(event, 'group_id', '-')} 的 {event.user_id} 本次不回复")
        await matcher.finish()

    if isinstance(event, GroupMessageEvent):
        followup.note_addressed(event.group_id, event.user_id)

    burst = _burst_for(event)
    with burst.join(event) as item:
        await item.collect(bot, matcher, is_group=isinstance(event, GroupMessageEvent))
        batch = await burst.take(item)

    if batch is None:
        await matcher.finish()
        return

    # 沿用最早一条的响应器，引用这一批里的最后一条。
    try:
        models = _natural_chat_models(config.load_chat_model())
        if not models:
            await matcher.finish(
                cute_reply("普通聊天没有可用模型，请发送 /聊天模型 查看或联系维护者检查配置。", "error")
            )
            return
        model, *fallbacks = models
        chat_input = await batch.chat_input(bot)
        if chat_input is None:
            delivery = ChatDelivery(matcher, event, batch.reply_to, group=isinstance(event, GroupMessageEvent))
            await delivery.finish(cute_reply("没读到这张图，过会儿再试", "error"))
            return
        chat_text, source_images = chat_input
        ids, request = batch.message_ids, batch.own_text
        from src.bot_core.debug_trace import note
        note("chat.batch", {"message_ids": ids, "request": request,
                            "image_count": len(source_images), "reply_to": batch.reply_to.message_id})
        await _chat(
            bot, event, matcher, model,
            chat_text, "你好呀，直接发消息就可以跟我聊天啦～",
            message_ids=ids,
            reply_to=batch.reply_to,
            images=source_images or None,
            model_fallbacks=fallbacks,
            cc_sticker_text=request,
        )
    finally:
        batch.finish()


# /clrm 清除个人记忆或执行已授权的管理操作

_CLEAR_PERSONAL_COMMAND, _CLEAR_PERSONAL_ALIASES = command_spec(
    "ai_chat.clear_personal", "clrm"
)
clear_personal = on_command(
    _CLEAR_PERSONAL_COMMAND, aliases=_CLEAR_PERSONAL_ALIASES, priority=5, block=True
)


_CLEARAI_USAGE = memory_commands.clear_usage(_CLEAR_PERSONAL_COMMAND)


@clear_personal.handle()
async def handle_clear_personal(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """普通用户只能清自己的长期对话记忆，必须显式写 me 避免误触。"""
    if args.extract_plain_text().strip().lower() != "me":
        await matcher.finish(
            cute_reply(f"用法：/{_CLEAR_PERSONAL_COMMAND} me，清除自己的长期对话记忆。\n"
            f"管理命令请发送 /{admin_command_name()} cmd 查看。", "usage")
        )
        return

    await matcher.finish(cute_reply(memory_commands.clear_personal(event), "info"))


async def _clear_admin_memory(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """管理路由已检查 ai_memory 权限，业务模块负责核对目标和清除范围。"""
    await matcher.finish(memory_commands.clear_admin(event, raw_text, usage=_CLEARAI_USAGE))


# /clrm me 留给普通响应器，其它清除动作由内部路由先校验角色。
register_admin_route("clrm", "ai_memory", _clear_admin_memory,
                     reuse_registered_command=(
                         _CLEAR_PERSONAL_COMMAND == "clrm" or "clrm" in _CLEAR_PERSONAL_ALIASES
                     ))


# /voice 语音回复（文字 + 语音一起发）

voice = on_command("voice", aliases={"语音"}, priority=5, block=True)


# 先生成并发送文字，随后按当前引擎合成语音；语音接口失败时已经完成的文字回复仍有效。
# 临时音频在发送后延迟清理，给协议端读取文件留时间；切换引擎只影响本进程。
@voice.handle()
async def handle_voice(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """先发送 AI 文字，再合成并发送语音；语音失败不影响已经完成的文字回复。"""
    usage = "用法：/voice 你想说的话，例如 /voice 你好"
    if args and is_usage_request(args.extract_plain_text()):
        await matcher.finish(cute_reply(usage, "usage"))
        return
    collected = await message_parser.collect_chat(
        bot, event, own_text=args, matcher=matcher, attach_images=True
    )
    text = collected.text

    if not text:
        await matcher.finish(cute_reply(usage, "usage"))

    if config.looks_like_injection(text):
        await matcher.finish(cute_reply(config._INJECTION_REPLY, "warning"))

    model = await _require_default_model(matcher)

    async with _ReplyTasks(bot, event, matcher, enabled=config.should_send_thinking_hint(text)):
        result = await _generate_reply(event, model, text, images=collected.images or None)
    reply, face_id, _sticker_query = result

    # 先发文字。语音合成和上传失败时，用户仍然能看到完整答复。
    is_group = isinstance(event, GroupMessageEvent)
    await matcher.send(_reply_as_message(event, reply), reply_message=is_group)
    await _react_to_group_message(bot, event, face_id)
    await _send_reply_sticker(bot, event, result, text)
    await voice_commands.send_voice(matcher, reply, reply_message=is_group)
    await matcher.finish()


# /think 查看上一句人设内心独白；带内容时先想再答

think_cmd = on_command("think", aliases={"思考"}, priority=5, block=True)


def _last_thought_for(event: MessageEvent) -> str:
    """取本会话上一句藏起来的人设内心独白。"""
    session = _history_session_id(event, use_persona=True)
    return _last_thoughts.get(session, "")


@think_cmd.handle()
async def handle_think(
    bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()
):
    """无内容时展示上一句想法；有内容时带人设回答并先发出这一句。"""
    reply_kwargs = {"reply_message": isinstance(event, GroupMessageEvent)}
    collected = await message_parser.collect_chat(
        bot, event, own_text=args, matcher=matcher, attach_images=True
    )
    text = collected.text
    if not text:
        thought = _last_thought_for(event)
        if thought:
            await matcher.finish(thought, **reply_kwargs)
        await matcher.finish("上一句没有记下想法。", **reply_kwargs)
    model = await _require_default_model(matcher)
    await _chat(
        bot,
        event,
        matcher,
        model,
        text,
        "用法：/think 查看上一句想法，或 /think 你想说的话",
        thinking=True,
        show_thought=True,
        effort_override="xhigh",
        images=collected.images or None,
    )


# /imagine 用 SuperGrok 每周额度生图

imagine_cmd = on_command("imagine", aliases={"生图"}, priority=5, block=True)


@imagine_cmd.handle()
async def handle_imagine(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """把描述交给官方 Imagine，把生成的图发回 QQ。引用图或附图时按说明改图。"""
    text = args.extract_plain_text().strip() if hasattr(args, "extract_plain_text") else str(args or "").strip()
    reply_kwargs = {"reply_message": isinstance(event, GroupMessageEvent)}
    usage = "用法：/imagine 画面描述，例如 /imagine 一只橙猫坐在窗边。也可以引用或附上图片再说明要怎么改。"
    if is_usage_request(text):
        await matcher.finish(cute_reply(usage, "usage"), **reply_kwargs)
        return

    source_images = await message_parser.collect_source_images(bot, event)
    if not source_images and message_parser.event_has_source_image(event):
        await matcher.finish(cute_reply("参考图没有读取成功，请重新发送图片和改图要求。", "error"), **reply_kwargs)
        return
    if not text and source_images:
        text = "再生成一张，尽量保持参考图的构图、主体和风格"
    if not text:
        await matcher.finish(cute_reply(usage, "usage"), **reply_kwargs)
        return
    async with _ReplyTasks(bot, event, matcher, enabled=True):
        try:
            image_bytes, _mime = await cc_imagine.generate(text, text, images=source_images or None)
        except Exception as exc:
            await matcher.finish(_image_failure_reply(event, exc), **reply_kwargs)
            return
    await matcher.send(MessageSegment.image(image_bytes), **reply_kwargs)
    _remember_imagine_prompt(event, text)
    await matcher.finish()


# /ttsmode 切换语音引擎

ttsmode = on_command("ttsmode", priority=5, block=True)


@ttsmode.handle()
async def handle_ttsmode(matcher: Matcher, args: Message = CommandArg()):
    """查看或修改当前进程的语音引擎，退出进程后恢复代码默认值。"""
    await matcher.finish(voice_commands.mode_reply(args.extract_plain_text()))


# /debug 由公共层独立注册，本模块保留兼容导出。
from src.bot_core.debug_commands import _can_use_debug, debug_cmd, handle_debug


# /群档案 —— 查看从近日摘要和 /记住 抽的口头档案

roster_cmd = on_command("群档案", aliases={"口头档案", "roster"}, priority=5, block=True)


@roster_cmd.handle()
async def handle_roster(event: MessageEvent, matcher: Matcher) -> None:
    """群聊查看本群口头档案；私聊没有这份名单。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("口头档案只在群聊里看。近日摘要和 /记住 都是按群整理的。", "usage"))
    unique_names, ambiguous_names = group_context.identity_partitions(event.group_id, [])
    text = group_roster.format_roster(
        event.group_id, name_to_qq=unique_names, ambiguous=set(ambiguous_names)
    )
    if not text:
        await matcher.finish(cute_reply(
            "还没有可整理的口头档案。群友说过的话会折进近日摘要，用 /记住 记下谁是谁也会收进来。",
            "empty",
        ))
    await matcher.finish(text)


# /人设 查看当前项与列表；切换由管理路由处理

persona_view = on_command("人设", aliases={"persona"}, priority=5, block=True)


@persona_view.handle()
async def handle_persona_view(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """普通用户查看当前人设或列表；切换走管理路由。"""
    await show_persona(event, matcher, args)


# 查看和列表留给普通响应器；明确的切换动作和群号由内部路由先校验角色。
register_admin_route("人设 切换", "ai_memory", _admin_switch_persona, reuse_registered_command=True)
register_admin_route("人设 全局", "ai_memory", _admin_global_persona, reuse_registered_command=True)
register_admin_route("人设 本群", "ai_memory", _admin_group_persona, reuse_registered_command=True)
register_admin_route("人设", "ai_memory", _admin_target_group_persona, reuse_registered_command=True)


# /表情 改标、禁用：引用图或最近发出的本地表情包

register_admin_route("表情", "ai_memory", _admin_sticker_view)
register_admin_route("表情看", "ai_memory", _admin_sticker_view)
register_admin_route("表情改", "ai_memory", _admin_sticker_edit)
register_admin_route("表情禁用", "ai_memory", _admin_sticker_disable)
register_admin_route("表情启用", "ai_memory", _admin_sticker_enable)
register_admin_route("表情用量", "ai_memory", _admin_sticker_usage)
register_admin_route("改标", "ai_memory", _admin_sticker_edit)


# 图片菜单：/help 功能概览、/cmd 普通命令、/adm cmd 管理命令


# ---- backup (admin) ----
from src.bot_core import backup_store as _backup_store


def _is_superuser(user_id: object) -> bool:
    try:
        supers = {str(x) for x in (get_driver().config.superusers or set())}
    except Exception:
        supers = set()
    return str(user_id) in supers


def _is_backup_admin(user_id: object) -> bool:
    return has_admin_role(user_id, "ai_memory") or _is_superuser(user_id)


backup_cmd = on_command("botbackup", aliases={"备份库", "备份数据"}, priority=5, block=True)


@backup_cmd.handle()
async def handle_backup(event: MessageEvent, matcher: Matcher) -> None:
    if not _is_backup_admin(event.user_id):
        await matcher.finish(cute_reply("备份只有管理员能做。", "permission"))
    try:
        dest = await run_blocking(_backup_store.make_backup, include_images=False)
    except Exception as exc:
        logger.warning(f"[backup] failed: {type(exc).__name__}")
        await matcher.finish(cute_reply("备份没做成，详情在日志里。", "error"))
    await matcher.finish(
        cute_reply(f"已备份到 data/backups/{dest.name}\n{_backup_store.restore_hint()}", "success")
    )


help_cmd = on_command("help", aliases={"帮助", "菜单"}, priority=5, block=True)
cmd_cmd = on_command("cmd", aliases={"指令", "命令"}, priority=5, block=True)
_ADMIN_MENU_COMMAND, _ADMIN_MENU_ALIASES = command_spec("admin.root", "adm")
admin_menu_cmd = on_command(_ADMIN_MENU_COMMAND, aliases=_ADMIN_MENU_ALIASES, priority=5, block=True)

# 三个查看入口都公开；菜单内容再按各自的白名单/角色权限过滤。
register_public_help(help_cmd)
register_public_help(cmd_cmd)
register_public_help(admin_menu_cmd)


async def _send_help_menu(
    matcher: Matcher, text: str, *, title: str, text_only: bool = False, menu: HelpMenu | None = None,
) -> None:
    """让框架的结束信号留在入口层，避免把它误判为图片发送失败。"""
    await menu_delivery.send(
        matcher, text, title=title, text_only=text_only, menu=menu, render=render_help_images,
    )
    await matcher.finish()


async def _show_commands(
    event: MessageEvent, matcher: Matcher, raw: str, *, admin_only: bool,
) -> None:
    """普通和管理菜单共用查询与发送流程，权限范围仅由入口指定。"""
    topic, text_only = menu_delivery.parse_query(raw)
    options = {"is_group": isinstance(event, GroupMessageEvent), "topic": topic}
    if admin_only:
        options["admin_only"] = True
        sender = getattr(event, "sender", None)
        if options["is_group"] and getattr(sender, "role", None) in ("admin", "owner"):
            options["is_group_admin"] = True
    menu = None if text_only else build_command_menu(event.user_id, **options)
    text = menu.text if menu is not None else build_command_text(event.user_id, **options)
    title = "管理命令" if admin_only else "普通命令"
    await _send_help_menu(matcher, text, title=title, text_only=text_only, menu=menu)


@help_cmd.handle()
async def handle_help(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """只介绍当前可用的功能类别，不把详细用法塞进概览。"""
    _, text_only = menu_delivery.parse_query(args.extract_plain_text())
    is_group = isinstance(event, GroupMessageEvent)
    menu = None if text_only else build_help_menu(event.user_id, is_group=is_group)
    text = menu.text if menu is not None else build_help_text(event.user_id, is_group=is_group)
    await _send_help_menu(matcher, text, title="功能概览", text_only=text_only, menu=menu)


@cmd_cmd.handle()
async def handle_cmd(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """只列请求者有普通命令白名单权限的入口；默认以分页图片发送。"""
    await _show_commands(event, matcher, args.extract_plain_text(), admin_only=False)


# 只允许第一个参数为 cmd；其后的分类/插件和文字开关交给菜单查询。
# 管理菜单是公开查询入口，展示内容仍逐条核对角色；它不分派管理业务操作。
@admin_menu_cmd.handle()
async def handle_admin_menu(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """/adm 只接受 cmd 查看菜单，不能再作为业务操作的前缀。"""
    words = args.extract_plain_text().strip().split(maxsplit=1)
    if not words or words[0].casefold() != "cmd":
        await matcher.finish(
            cute_reply(f"管理菜单用法：/{_ADMIN_MENU_COMMAND} cmd [插件名或分类] [文字]\n"
            "查看自己已获角色权限的管理命令、参数与范围；只查看菜单，不执行操作。\n"
            "实际管理命令直接发送，权限由机器人内部检查。/cmd 查看普通命令。", "usage")
        )
        return
    await _show_commands(event, matcher, words[1] if len(words) > 1 else "", admin_only=True)


def build_help_menu(user_id: object, *, is_group: bool) -> HelpMenu:
    """功能概览复用分类目录与权限筛选，以免新增插件时遗漏帮助入口。"""
    return build_command_menu(user_id, is_group=is_group, overview=True)


def build_help_text(user_id: object, *, is_group: bool) -> str:
    """简短文字概览与图片分类卡片使用同一份功能数据。"""
    return build_help_menu(user_id, is_group=is_group).text


def build_command_menu(user_id: object, *, is_group: bool, topic: str = "",
                       admin_only: bool = False, overview: bool = False, is_group_admin: bool = False) -> HelpMenu:
    """模型只传公开命令名；白名单和角色筛选在共用清单中完成。"""
    owner = chatgpt_plus.configured_owner() if not is_group and not admin_only else ""

    visible_role = menu_admin_roles()

    def menu_role(user, role: str) -> bool:
        # 社区包读取 QQ 群身份或 NoneBot 的 superusers，其余路由使用项目角色文件。
        if role == "GROUP_ADMIN":
            return is_group and is_group_admin
        if role == "SUPERUSERS":
            return False  # 清单已单独核对 is_superuser。
        return visible_role(user, role)

    return make_command_menu(
        user_id, is_group=is_group, topic=topic, admin_only=admin_only, overview=overview,
        enabled=is_plugin_enabled, ordinary_visible=menu_whitelist(),
        is_owner=bool(owner) and str(user_id) == owner,
        is_superuser=admin_only and _is_superuser(user_id),
        has_role=menu_role, admin=admin_command_name(),
        admin_aliases=admin_command_aliases(),
        clear=_CLEAR_PERSONAL_COMMAND, clear_aliases=_CLEAR_PERSONAL_ALIASES,
        models=model_routing.command_models().keys(),
    )


def build_command_text(user_id: object, *, is_group: bool, topic: str = "", admin_only: bool = False,
                       is_group_admin: bool = False) -> str:
    """可复制的完整文字；图片分类目录折叠的参数在这里仍全部列出。"""
    return build_command_menu(user_id, is_group=is_group, topic=topic, admin_only=admin_only,
                              is_group_admin=is_group_admin).text
