"""自然对话中的绘图请求、短时确认状态和最近画面。只在当前进程内保留。"""

import time
from dataclasses import dataclass

from nonebot.adapters.onebot.v11 import MessageEvent

from . import config, imagine_intent, llm
from .chat_history import _history_session_id


def imagine_user_error(exc: llm.ImagineError) -> str:
    """上游详情只进调试记录，会话中只展示公开提示。"""
    from src.bot_core.debug_trace import failure
    failure("imagine", exc)
    return exc.public


@dataclass
class ImageRequest:
    prompt: str | None = None
    edited: bool = False
    images: list[tuple[bytes, str]] | None = None


_LAST_IMAGINE_PROMPTS: dict[str, str] = {}
_IMAGINE_PENDING: dict[str, dict] = {}
_IMAGINE_PENDING_TTL = 180.0


def _imagine_user_key(event: MessageEvent) -> str:
    return f"{event.get_session_id()}:{event.user_id}"


def _remember_imagine_prompt(event: MessageEvent, prompt: str) -> None:
    value = " ".join((prompt or "").split())
    if value:
        _LAST_IMAGINE_PROMPTS[_imagine_user_key(event)] = value


def _last_imagine_prompt(event: MessageEvent) -> str | None:
    return _LAST_IMAGINE_PROMPTS.get(_imagine_user_key(event)) or None


def _set_imagine_pending(
    event: MessageEvent, *, original: str, last_prompt: str | None
) -> None:
    _IMAGINE_PENDING[_imagine_user_key(event)] = {
        "ts": time.monotonic(),
        "original": original,
        "last_prompt": last_prompt or "",
    }


def _get_imagine_pending(event: MessageEvent) -> dict | None:
    key = _imagine_user_key(event)
    item = _IMAGINE_PENDING.get(key)
    if not item:
        return None
    if time.monotonic() - float(item.get("ts") or 0) > _IMAGINE_PENDING_TTL:
        _IMAGINE_PENDING.pop(key, None)
        return None
    return item


def _clear_imagine_pending(event: MessageEvent) -> None:
    _IMAGINE_PENDING.pop(_imagine_user_key(event), None)


def _imagine_clarify_question(*, last_prompt: str | None) -> str:
    if last_prompt:
        return "这句我有点分不清：是要按刚才那张再生成一张，还是从图库里挑一张表情？"
    return "这句我有点分不清：你是要生成一张新图，还是从图库里挑一张表情？想生图的话跟我说下画面就行。"


def _recent_imagine_context(event: MessageEvent, *, use_persona: bool) -> list[dict]:
    """给绘图执行器本会话最近四轮文字，供它理解指代和修改要求。"""
    session = _history_session_id(event, use_persona=use_persona)
    per_session = config._history.get(session, {})
    raw = per_session.get(config.HISTORY_KEY, []) if isinstance(per_session, dict) else []
    messages = []
    for message in raw[-8:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        content = str(message.get("content") or "")
        if role in {"user", "assistant"} and content.strip():
            item = {"role": role, "content": content[:600]}
            if role == "user" and message.get("user_id") is not None:
                item["speaker"] = "current_user" if str(message["user_id"]) == str(event.user_id) else "other_user"
            messages.append(item)
    return messages


def _recent_imagine_topic(event: MessageEvent, text: str, *, use_persona: bool) -> str | None:
    """本地粗略主题只用于触发与回退，具体绘图要求由 CC 读上下文判断。"""
    context = _recent_imagine_context(event, use_persona=use_persona)
    return imagine_intent.topic_from_recent_messages(
        [(message["role"], message["content"]) for message in context], current=text,
    )
