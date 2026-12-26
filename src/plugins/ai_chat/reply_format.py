"""解析模型回复的控制标记，整理要发给 QQ 的文字、提及和分句。"""

import re

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.bot_core.qq_mentions import mention_target

from . import chat_plugins, contextual_sticker, llm, qq_faces


def _split_outbound_reply(
    raw: str,
) -> tuple[str, str | None, str | None, str | None, str | None, str | None, tuple[str, str] | None]:
    """剥掉末尾控制标记，返回正文、表情、表情包、搜索词、内心独白、抓取网址、插件调用。"""
    text = raw or ""
    face_id: str | None = None
    sticker_query: str | None = None
    search_query: str | None = None
    thought: str | None = None
    fetch_url: str | None = None
    plugin_call: tuple[str, str] | None = None
    for _ in range(8):
        prev = text
        text, query = contextual_sticker.split_sticker_marker(text)
        if sticker_query is None and query is not None:
            sticker_query = query
        text, squery = llm.split_search_marker(text)
        if search_query is None and squery is not None:
            search_query = squery
        text, furl = llm.split_fetch_marker(text)
        if fetch_url is None and furl is not None:
            fetch_url = furl
        text, call = chat_plugins.split_plugin_marker(text)
        if plugin_call is None and call is not None:
            plugin_call = call
        text, tline = llm.split_think_marker(text)
        if thought is None and tline is not None:
            thought = tline
        text, fid = qq_faces.split_reply(text)
        if face_id is None and fid is not None:
            face_id = fid
        if text == prev:
            break
    # 末尾标记解析完后再按原顺序清理正文，防止残留的控制标记发到 QQ。
    cleaned = text
    for scrub in (
        contextual_sticker.scrub_sticker_markers,
        llm.scrub_search_markers,
        llm.scrub_fetch_markers,
        llm.scrub_think_markers,
        chat_plugins.scrub_plugin_markers,
    ):
        cleaned = scrub(cleaned)
    cleaned = cleaned.strip()
    if not cleaned and search_query is None and fetch_url is None and plugin_call is None:
        cleaned = "嗯，我在听。"
    return cleaned, face_id, sticker_query, search_query, thought, fetch_url, plugin_call


_PLACEHOLDER_MARKERS = re.compile(
    r"\[(?:QQ_FACE|STICKER|SEARCH|FETCH|THINK|PLUGIN):[^\]]*\]",
    re.I,
)


def _is_placeholder_reply(raw: str, reply: str) -> bool:
    """模型没写出正文、只剩标记时的「嗯，我在听。」不入库。"""
    if reply != "嗯，我在听。":
        return False
    return not _PLACEHOLDER_MARKERS.sub("", raw or "").strip()


_TOOL_ECHO = re.compile(r"[ \t]*[（(]\s*(?:查过|读过|用过)\s*[：:][^）)\n]{0,220}[）)][ \t]*")


def _scrub_tool_echo(reply: str) -> str:
    """模型若把历史里的检索记录写进回复，发出去之前去掉。"""
    cleaned = _TOOL_ECHO.sub("", reply or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]*\n[ \t]*", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _tool_memory_line(kind: str, query: str, blob: str) -> str:
    """搜索或抓取只留一句结论进历史，不把整页正文再送一遍。"""
    picked = ""
    for line in (blob or "").splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        if line.startswith(("网页搜索", "网页抓取", "根据以上")):
            continue
        picked = line
        break
    if not picked:
        picked = "没有可用结果"
    if len(picked) > 80:
        picked = picked[:79].rstrip() + "…"
    label = " ".join(str(query or "").split())[:40]
    return f"（{kind}：{label} → {picked}）"


_SENTENCE_END = re.compile(r"""((?:[。！？]+|[!?]+(?=\s|$|[^\x00-\x7f])|\.(?=\s|$)|\r?\n+)[”’」』）)"']*)""")


def _starts_with_target_mention(message: Message, target: str) -> bool:
    for segment in message:
        if segment.type == "text" and not segment.data["text"].strip():
            continue
        return mention_target(segment) == target
    return False


def _mention_each_sentence(message: Message, target: str) -> Message:
    """每句话单独添加提及，整段仍作为一条消息发送。"""
    output = Message()
    sentence = Message()

    def flush() -> None:
        if sentence.extract_plain_text().strip(" \t\r\n。！？!?….”’」』）)"):
            output.extend([MessageSegment.at(target), MessageSegment.text(" ")])
        output.extend(sentence)
        sentence.clear()

    for segment in message:
        if mention_target(segment) == target:
            continue
        if segment.type != "text":
            sentence.append(segment)
            continue
        for index, part in enumerate(_SENTENCE_END.split(segment.data["text"])):
            if part:
                sentence.append(MessageSegment.text(part))
            if index % 2:
                flush()
    flush()
    return output or message


_BEAT_MAX_CHARS = 40
_LIST_BEAT = re.compile(
    r"^(?:[-*•]|[0-9]{1,2}[.、．)]|[一二三四五六七八九十][、.])"
)


def split_reaction_beats(reply: str) -> list[str]:
    """空行正好隔成两拍、且每拍都很短时，拆成两条。长文、列表、三拍以上原样一条。"""
    if not reply or not reply.strip():
        return [reply]
    normalized = reply.replace("\r\n", "\n").replace("\r", "\n").strip()
    parts = [chunk.strip() for chunk in re.split(r"\n[ \t]*\n", normalized)]
    parts = [part for part in parts if part]
    if len(parts) != 2 or any(not _is_short_reaction_beat(part) for part in parts):
        return [reply]
    return parts


def _is_short_reaction_beat(part: str) -> bool:
    if "\n" in part or len(part) > _BEAT_MAX_CHARS:
        return False
    if part.startswith(("#", ">", "`", "|")):
        return False
    return _LIST_BEAT.match(part) is None
