"""AI 对话的长期历史。当前轮的原图、系统提示和临时附注不进这里。"""

from dataclasses import dataclass

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from src.bot_core.qq_mentions import account_label, normalize_account
from src.bot_core.qq_segments import display_name

from . import config, group_context, history_format
from .history_format import clean_message_ids as _clean_message_ids


def _uses_shared_group_history(event: MessageEvent, use_persona: bool) -> bool:
    """群里带人设的对话走全群共用记忆。"""
    return bool(use_persona) and isinstance(event, GroupMessageEvent)


def _history_session_id(event: MessageEvent, *, use_persona: bool) -> str:
    if _uses_shared_group_history(event, use_persona):
        return config.group_shared_session_id(event.group_id)
    return event.get_session_id()


def _history_message_limit(event: MessageEvent, *, use_persona: bool) -> int:
    if _uses_shared_group_history(event, use_persona):
        return int(getattr(config, "GROUP_MAX_HISTORY", 16)) * 2
    return config.MAX_HISTORY * 2


def _labeled_group_user_content(event: MessageEvent, text: str) -> str:
    """群共用记忆里标明说话人，避免把 A 的话接成 B 说的。"""
    if not isinstance(event, GroupMessageEvent):
        return text
    sender = getattr(event, "sender", None)
    name = display_name(sender)
    prefix = f"{account_label(event.user_id, name)}："
    if text.startswith(prefix):
        return text
    return prefix + text


def user_message(event: MessageEvent, text: str, *, use_persona: bool) -> dict:
    """当前请求使用完整正文。群聊共享历史额外记下说话人。"""
    if not _uses_shared_group_history(event, use_persona):
        return {"role": "user", "content": text}
    return {
        "role": "user",
        "content": _labeled_group_user_content(event, text),
        "user_id": str(event.user_id),
    }


def _clip_history_content(content: str) -> str:
    """长期历史里的单条太长时截断。当前这一轮的原文仍完整发给模型。"""
    text = content if isinstance(content, str) else str(content or "")
    limit = int(getattr(config, "HISTORY_MESSAGE_MAX_CHARS", 800) or 0)
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…（后面省略）"


def _history_rows(messages: list) -> list[dict]:
    rows = history_format.message_rows(messages)
    for item in rows:
        item["content"] = _clip_history_content(item["content"])
    return rows


def _fit_history(messages: list, limit: int) -> list:
    """超过上限时一次丢掉最早的几轮，后面几轮只追加、不改开头。"""
    if limit <= 0 or len(messages) <= limit:
        return list(messages)
    headroom = int(getattr(config, "HISTORY_TRIM_HEADROOM", 8) or 0)
    if headroom < 0:
        headroom = 0
    headroom -= headroom % 2
    target = limit - headroom if headroom and limit - headroom >= 2 else limit
    cut = len(messages) - target
    if cut % 2:
        cut += 1
    if cut >= len(messages):
        cut = max(0, len(messages) - 2)
    if cut <= 0:
        return list(messages[-limit:])
    return list(messages[cut:])


def _history_coverage(history: list[dict]) -> tuple[set[str], dict[str, list[str]]]:
    """共用历史里已经交给模型的消息 id，以及每人说过的正文，用来给旁听去重。"""
    ids: set[str] = set()
    texts: dict[str, list[str]] = {}
    for message in history:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        if message.get("message_id"):
            ids.add(str(message["message_id"]))
        for mid in message.get("message_ids") or []:
            if str(mid).strip():
                ids.add(str(mid))
        account = normalize_account(message.get("user_id")) or str(message.get("user_id") or "").strip()
        raw_content = str(message.get("content") or "")
        loose = group_context.loose_chat_text(group_context.history_message_body(raw_content))
        if account and loose:
            texts.setdefault(account, []).append(loose)
    return ids, texts


@dataclass(repr=False)
class SavedTurn:
    """图文并发时定位已经提交的那对问答，不把图片发送结果写到后续轮次。"""

    session: dict
    user: dict
    answer: dict

    def mark_image_sent(self, session_id: str) -> None:
        """在原会话锁内调用。已清空、已裁掉或被替换的记录不再补写。"""
        if config._history.get(session_id) is not self.session:
            return
        rows = self.session.get(config.HISTORY_KEY, [])
        for i in range(len(rows) - 2, -1, -1):
            # 新一轮加载会复制字典。没有消息编号时只接受原对象，以免误认相同的问答。
            if rows[i] is not self.user and (not self.user.get("message_id") or rows[i] != self.user):
                continue
            if rows[i + 1] != self.answer:
                return
            text = self.answer["content"]
            limit = int(getattr(config, "HISTORY_MESSAGE_MAX_CHARS", 800) or 0)
            if limit > 0 and len(text) >= limit:
                return
            updated = _clip_history_content(text + "\n（已按描述另发一张生成的图）")
            rows[i + 1] = {"role": "assistant", "content": updated}
            config.save_history()
            return


@dataclass
class TurnHistory:
    """持有本轮开始时的会话字典。在调用方的同一把会话锁内读取和提交。"""

    _session: dict
    messages: list[dict]
    limit: int
    _pending: config.PendingHistoryWrite | None = None

    @classmethod
    def load(
        cls, session_id: str, limit: int, *, pending: config.PendingHistoryWrite | None = None,
    ) -> "TurnHistory":
        if pending is not None and pending.cleared:
            # 等待会话锁期间已经清除，不重新创建会话。
            return cls({}, [], limit, pending)
        session = config._history.setdefault(session_id, {})
        messages = _history_rows(session.get(config.HISTORY_KEY, []))[-limit:]
        return cls(session, messages, limit, pending)

    def commit(
        self,
        user: dict,
        assistant_text: str,
        *,
        event: MessageEvent,
        message_ids: list[str] | None,
    ) -> SavedTurn | None:
        """完整问答一起提交。普通回复由调用方裁剪，纯图片回复使用固定说明。"""
        if self._pending is not None and self._pending.cleared:
            return None
        saved_user = dict(user)
        saved_user["content"] = _clip_history_content(user["content"])
        ids = _clean_message_ids(message_ids or [])
        if not ids and getattr(event, "message_id", None) is not None:
            ids = [str(event.message_id)]
        if ids:
            saved_user["message_id"] = ids[0]
            if len(ids) > 1:
                saved_user["message_ids"] = ids

        # 模型用的是提问时的快照。等待期间其他成员可能清除了自己的发言，
        # 所以在原字典里按最新列表追加，不能把旧快照写回。
        current = _history_rows(self._session.get(config.HISTORY_KEY, []))[-self.limit:]
        answer = {"role": "assistant", "content": assistant_text}
        self._session[config.HISTORY_KEY] = _fit_history(current + [saved_user, answer], self.limit)
        config.save_history()
        return SavedTurn(self._session, saved_user, answer)
