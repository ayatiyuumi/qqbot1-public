"""群知识列表发给 QQ 的消息。正文是文字段，只在有标签时 @ 记录者。"""

from nonebot.adapters.onebot.v11 import Message, MessageSegment

# 和帮助菜单同一上限。再长时 QQ 会拒绝整条消息。
_PAGE_LIMIT = 2200


def pack_messages(segments, *, limit: int = _PAGE_LIMIT) -> list[Message]:
    """按文字长度把消息段装进多条 QQ 消息。@ 段不拆开，超长文字从换行处切开。"""
    if limit < 1:
        raise ValueError("分段长度必须大于零")
    messages: list[Message] = []
    current = Message()
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            messages.append(current)
        current = Message()
        current_len = 0

    for segment in segments:
        if segment.type != "text":
            if current and current_len >= limit:
                flush()
            current += segment
            continue
        text = segment.data.get("text") or ""
        while text:
            room = limit - current_len
            if room <= 0:
                flush()
                room = limit
            piece = text[:room]
            if len(text) > len(piece) and "\n" in piece:
                cut = piece.rfind("\n") + 1
                piece = piece[:cut]
            text = text[len(piece):]
            if not piece:
                flush()
                continue
            current += MessageSegment.text(piece)
            current_len += len(piece)
    if current:
        messages.append(current)
    return messages or [Message()]


def build_knowledge_page(rows: list[dict], *, page: int, total_pages: int, suffix: str) -> list[Message]:
    """翻页列表。知识正文里的 [CQ:...] 保持文字，过长时拆成多条，不会变成 @全体或图片。"""
    segments = [MessageSegment.text(f"知识库（第 {page}/{total_pages} 页）\n")]
    for row in rows:
        segments.append(MessageSegment.text(f"  #{row.get('id')} {row.get('content') or ''}\n"))
        tags = [str(tag) for tag in (row.get("tags") or []) if str(tag).strip()]
        if not tags:
            continue
        created = str(row.get("created_by") or "").strip()
        segments.append(MessageSegment.text(f"     标签：{' '.join(f'#{tag}' for tag in tags)} | 来自 "))
        valid = created.isascii() and created.isdecimal() and len(created) <= 16 and int(created) > 0
        segments.append(MessageSegment.at(created) if valid else MessageSegment.text("未知"))
        segments.append(MessageSegment.text(f" | {row.get('created_text') or ''}\n"))
    if total_pages > 1:
        nxt = page + 1 if page < total_pages else 1
        segments.append(MessageSegment.text(f"发送 /群记忆 {nxt} 翻页\n"))
    segments.append(MessageSegment.text("发送 /记住 内容 添加 | /忘记 编号 删除 | /查 关键词 搜索"))
    if suffix:
        segments.append(MessageSegment.text("\n" + suffix))
    return pack_messages(segments)
