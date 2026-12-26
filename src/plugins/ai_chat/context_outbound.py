"""识别实际发送的 QQ 消息、排除回声，并按机器人和对方账号读取私聊发送记录。"""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from src.bot_core.qq_mentions import describe_outbound_message

_PRIVATE_LIMIT = 8
_GROUP_APIS = {"send_group_msg", "send_group_forward_msg"}
_PRIVATE_APIS = {"send_private_msg", "send_private_forward_msg"}
_GENERAL_APIS = {"send_msg", "send_forward_msg"}
_record_own_send = ContextVar("ai_chat_record_own_send", default=True)

PrivateSends = dict[tuple[str, str], deque]


@contextmanager
def skip_outbound_context():
    """本次回复不进入后续自然对话的上下文。"""
    token = _record_own_send.set(False)
    try:
        yield
    finally:
        _record_own_send.reset(token)


def sent_content(api: str, data: dict, self_id: object) -> tuple[str, object, str] | None:
    """返回会话类型、目标号和简短正文。查询合并转发等读取接口不产生发言。"""
    if not _record_own_send.get():
        return None
    if api in _GROUP_APIS:
        scope = "group"
    elif api in _PRIVATE_APIS:
        scope = "private"
    elif api in _GENERAL_APIS:
        scope = data.get("message_type") or ("group" if data.get("group_id") is not None else "private")
    else:
        return None
    if scope not in ("group", "private"):
        return None
    target = data.get("group_id" if scope == "group" else "user_id")
    if target is None:
        return None
    text = "合并转发" if "forward" in api else describe_outbound_message(data.get("message"), self_id=self_id)
    return (scope, target, text) if text else None


def message_id_of(result: object) -> str:
    if isinstance(result, dict):
        return str(result.get("message_id") or "")
    if isinstance(result, int):
        return str(result)
    return ""


def should_record(queue: deque, *, text: str, message_id: str, now: float) -> bool:
    """同一条发送成功回声，或两秒内的相同正文，不记第二遍。"""
    if message_id and any(str(item.get("message_id") or "") == message_id for item in queue):
        return False
    if queue:
        last = queue[-1]
        last_at = last.get("timestamp") or 0
        if last.get("from_bot") and last.get("text") == text and now - last_at < 2:
            return False
    return True


def remember_private(
    cache: PrivateSends, self_id: object, user_id: object, *, text: str, message_id: str, now: float,
) -> None:
    key = (str(self_id), str(user_id))
    queue = cache.setdefault(key, deque(maxlen=_PRIVATE_LIMIT))
    if should_record(queue, text=text, message_id=message_id, now=now):
        queue.append({
            "message_id": message_id or f"bot-send:{now}", "timestamp": now, "text": text, "from_bot": True,
        })


def format_private(cache: PrivateSends, self_id: object, user_id: object, *, deadline: float) -> str:
    """新调用精确查找账号对。旧调用没指定机器人时，只有唯一会话才返回内容。"""
    peer = str(user_id)
    if self_id is None:
        keys = [key for key in cache if key[1] == peer]
    else:
        keys = [(str(self_id), peer)]
    conversations = []
    for key in keys:
        kept = [row for row in cache.get(key, ()) if row["timestamp"] >= deadline]
        if kept:
            cache[key] = deque(kept, maxlen=_PRIVATE_LIMIT)
            conversations.append(kept)
        else:
            cache.pop(key, None)
    if len(conversations) != 1:
        return ""
    lines = []
    for item in conversations[0]:
        stamp = datetime.fromtimestamp(item["timestamp"]).strftime("%H:%M")
        lines.append(f"[{stamp}] 你发出：{item.get('text') or ''}")
    return "\n".join(lines)
