"""解析引用中的消息段，逐层展开合并转发，保留作者和嵌套关系。"""

from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.log import logger

from src.bot_core.qq_mentions import MentionResolver, account_label
from src.bot_core.qq_segments import forward_node, forward_records, node_content, segment_data, segment_type

from . import qq_faces
from .message_images import ImageBudget, describe_images


# 每条转发独立计数。深度限制也能防止转发引用自身时无限递归。
_MAX_FORWARD_CHARS = 4000
_MAX_FORWARD_DEPTH = 5
_SEG_PLACEHOLDER = {
    "record": "[语音]",
    "video": "[视频]",
    "file": "[文件]",
    "reply": "[引用]",
}


async def flatten_segments(
    bot: Bot,
    segments,
    depth: int,
    *,
    resolver: MentionResolver | None = None,
    budget: ImageBudget | None = None,
) -> tuple[str, str]:
    """返回本层正文和另起一块的嵌套转发。两者按消息段出现顺序共用图片额度。"""
    if isinstance(segments, str):
        # 只解析作为消息载体的 CQ 字符串，text 段里的 CQ 示例保留原样。
        segments = Message(segments)
    try:
        segs = list(segments)
    except Exception:
        return "", ""

    resolver = resolver or MentionResolver(bot)
    budget = budget or ImageBudget()
    inline: list[str] = []
    forwards: list[str] = []
    images: list = []

    async def flush_images() -> None:
        """连续图片一起处理，遇到文字、转发等其他片段时先写完这批。"""
        if images:
            descriptions = await describe_images(bot, images, budget)
            inline.extend(f"[图片：{desc}]" for desc in descriptions)
            images.clear()

    for seg in segs:
        kind, data = segment_type(seg), segment_data(seg)
        if not kind or data is None:
            continue
        if kind == "image":
            images.append(seg)
            continue

        await flush_images()
        if kind == "forward":
            forwards.append(await _expand_forward(bot, data, depth + 1, resolver, budget))
        elif kind == "text":
            text = data.get("text")
            if isinstance(text, str):
                inline.append(text)
        elif kind == "at":
            inline.append(await resolver.format_mention(seg))
        else:
            description = qq_faces.describe_incoming_segment(kind, data)
            inline.append(description or _SEG_PLACEHOLDER.get(kind, f"[{kind}]"))

    await flush_images()
    return "".join(inline).strip(), "\n".join(forwards)


async def _forward_messages(bot: Bot, data: dict) -> list:
    """NapCat 有时已给出完整内容。缺少内容时再用转发 ID 读取。"""
    messages = data.get("content")
    if isinstance(messages, list) and messages:
        return messages

    forward_id = str(data.get("id") or "").strip()
    if not forward_id:
        return []
    try:
        response = await bot.get_forward_msg(id=forward_id)
    except Exception:
        # 兼容只接受 message_id 的 OneBot 实现。
        try:
            response = await bot.get_forward_msg(message_id=forward_id)
        except Exception as exc:
            logger.warning(f"[ai-chat] 获取合并转发内容失败：{type(exc).__name__}")
            return []

    return forward_records(response)


async def _node_lines(
    bot: Bot, node: dict, depth: int, resolver: MentionResolver, budget: ImageBudget,
) -> list[str]:
    """每条记录先显示作者和本层正文，再附上已带缩进的内层记录。"""
    sender = node.get("sender") or {}
    author = ""
    if isinstance(sender, dict):
        author = account_label(sender.get("user_id"), sender.get("card") or sender.get("nickname"))

    text, nested = await flatten_segments(
        bot, node_content(node) or [], depth, resolver=resolver, budget=budget,
    )
    lines = []
    if text or (author and nested):
        label = f"{author}：" if author else ""
        lines.append("> " * depth + label + text)
    if nested:
        lines.extend(nested.split("\n"))
    return lines


async def _expand_forward(
    bot: Bot, data: dict, depth: int, resolver: MentionResolver, budget: ImageBudget,
) -> str:
    """展开一张转发卡片。截断后不再请求后续节点的图片或转发。"""
    prefix = "> " * depth
    if depth > _MAX_FORWARD_DEPTH:
        return prefix + "[嵌套过深，已省略]"

    messages = await _forward_messages(bot, data)
    if not messages:
        return prefix + "[合并转发]"

    # 原群未知。转发内只显示原记录中的名字和 QQ，不能拿当前群的名片代替。
    if resolver.group_id is not None:
        resolver = MentionResolver(bot, self_id=resolver.self_id)
    nodes = [node for entry in messages if (node := forward_node(entry)) is not None]
    for node in nodes:
        resolver.prefetch(node_content(node) or [])

    # 按行累计，不计外框和额外换行。恰好放得下的一行仍应保留。
    lines = [prefix + "【聊天记录】"]
    end = prefix + "【聊天记录结束】"
    remaining = _MAX_FORWARD_CHARS
    for node in nodes:
        for line in await _node_lines(bot, node, depth + 1, resolver, budget):
            if len(line) > remaining:
                # 这里要结束整张卡片。只跳出内层循环会继续处理后面的消息。
                lines.extend((prefix + "…（内容过长，已截断）", end))
                return "\n".join(lines)
            lines.append(line)
            remaining -= len(line)

    lines.append(end)
    return "\n".join(lines)


async def extract_forward_text(
    bot: Bot,
    event: MessageEvent,
    *,
    resolver: MentionResolver | None = None,
    budget: ImageBudget | None = None,
) -> str:
    """按正文中各张转发卡片的出现顺序展开，嵌套转发由 flatten_segments 递归处理。"""
    resolver = resolver or MentionResolver(bot)
    budget = budget or ImageBudget()
    chunks = []
    for seg in event.get_message():
        if segment_type(seg) != "forward":
            continue
        data = segment_data(seg) or {}
        chunks.append(await _expand_forward(bot, data, 0, resolver, budget))
    return "\n".join(chunks)
