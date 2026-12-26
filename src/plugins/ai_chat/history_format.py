"""聊天历史的旧格式转换与字段筛选。这里不读配置文件，也不打开数据库。"""

import re
from collections.abc import Callable

HISTORY_KEY = "conversation"
HISTORY_META_KEY = "_ai_chat_meta"
_PERSONAL_GROUP_SESSION = re.compile(r"^group_(\d+)_(\d+)$")


def clean_message_ids(ids: list) -> list[str]:
    values = (str(mid).strip() for mid in ids)
    return [value for value in values if value]


def message_rows(messages: list) -> list[dict]:
    """复制可用的用户和助手消息，只保留正文、发言人及关联的消息编号。"""
    kept = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        item = {"role": message["role"], "content": content}
        user_id = message.get("user_id")
        if user_id:
            item["user_id"] = user_id
        message_id = str(message.get("message_id") or "").strip()
        if message_id:
            item["message_id"] = message_id
        raw_ids = message.get("message_ids")
        if isinstance(raw_ids, list):
            ids = clean_message_ids(raw_ids)
            if ids:
                item["message_ids"] = ids
        kept.append(item)
    return kept


def normalize_history(data: object, message_limit: Callable[[str], int]) -> dict:
    """先取当前会话，再按旧模型的保存顺序合并。迁移标记独立保留。"""
    if not isinstance(data, dict):
        return {}
    normalized = {}
    meta = data.get(HISTORY_META_KEY)
    if isinstance(meta, dict):
        normalized[HISTORY_META_KEY] = dict(meta)
    for session_id, session in data.items():
        if session_id == HISTORY_META_KEY or not isinstance(session_id, str) or not isinstance(session, dict):
            continue
        merged = []
        for key in [HISTORY_KEY, *(key for key in session if key != HISTORY_KEY)]:
            messages = session.get(key)
            if isinstance(messages, list):
                merged.extend(message_rows(messages))
        if merged:
            kept = merged[-message_limit(session_id):]
            for item in kept:
                speaker = str(item.get("user_id", "")).strip()
                if speaker:
                    item["user_id"] = speaker
                else:
                    item.pop("user_id", None)
            normalized[session_id] = {HISTORY_KEY: kept}
    return normalized


def _conversation(session: object) -> list:
    raw = session.get(HISTORY_KEY) if isinstance(session, dict) else None
    return raw if isinstance(raw, list) else []


def _personal_messages(messages: list, uid: str) -> list[dict]:
    combined = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        item = dict(message)
        if item.get("role") == "user" and not str(item.get("user_id") or "").strip():
            item["user_id"] = uid
            content = str(item.get("content") or "")
            if "QQ：" not in content:
                item["content"] = f"成员（QQ：{uid}）：{content}"
        combined.append(item)
    return combined


def merge_group_sessions(data: dict, max_turns: int) -> tuple[dict, int]:
    """旧群内个人记录在前，共用会话在后。按原有规则以用户编号字符串排序。"""
    if not isinstance(data, dict):
        return {}, 0
    outgoing = dict(data)
    groups: dict[str, list[tuple[str, list]]] = {}
    for session_id, session in data.items():
        match = _PERSONAL_GROUP_SESSION.match(session_id) if isinstance(session_id, str) else None
        if match is None:
            continue
        group, uid = match.groups()
        outgoing.pop(session_id)
        groups.setdefault(f"group_{group}", []).append((uid, _conversation(session)))

    moved = 0
    for shared, parts in groups.items():
        merged = []
        for uid, messages in sorted(parts, key=lambda item: item[0]):
            if messages:
                moved += 1
                merged.extend(_personal_messages(messages, uid))
        merged.extend(_conversation(outgoing.get(shared)))
        if merged:
            outgoing[shared] = {HISTORY_KEY: merged[-int(max_turns) * 2:]}
        else:
            outgoing.pop(shared, None)
    return outgoing, moved
