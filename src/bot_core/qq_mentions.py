"""把 QQ 消息里的 @ 与表情保留为明确文字，供聊天和群上下文共同使用。

QQ 的 @ 是独立的消息段，并不属于纯文字。直接取 get_plaintext() 会丢掉
被提及的人。本模块整理 text、at，以及 face/mface/表情类 json 的可读描述；
不读取图片内容、配置或聊天记录，也不注册响应器。只有显式使用
MentionResolver 时，才会按需请求当前群的成员资料。

发送时可用 message_from_mention_text，把模型回复里的 @姓名（QQ：账号）等标签转成真实的 at 消息段。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, MessageSegment

from src.bot_core.qq_segments import field as _field, segment_type


# 成员名字只作为账号的辅助说明，避免多行名片改变模型输入的结构。
_MAX_NAME_CHARS = 40
# 一次 AI 请求只查询少量不同成员；失败也算一次，避免转发记录造成大量查询。
_MAX_MEMBER_QUERIES = 12
_MEMBER_TIMEOUT_SECONDS = 2.0


def _account_id(value: Any) -> str | None:
    """只接受 ASCII 正整数账号；去掉前导零后统一比较和缓存。"""
    text = str(value).strip() if value is not None else ""
    if not text or not text.isascii() or not text.isdigit():
        return None
    # 不先 int(text)，避免异常长度的外部字段在转换时抛出异常。
    return text.lstrip("0") or None


def _clean_name(value: Any) -> str:
    """群名片/昵称压成一行并限制长度；账号本身不会被截断。"""
    if value is None:
        return ""
    text = "".join(char for char in str(value) if char.isprintable() or char.isspace())
    return " ".join(text.split())[:_MAX_NAME_CHARS]


def normalize_account(value: Any) -> str | None:
    """对外使用的账号规范化：只接受 ASCII 正整数，去掉前导零。"""
    return _account_id(value)


def segment_display_name(seg: Any) -> str:
    """at 段自带的显示名。标准 OneBot 没有这个字段，NapCat 经常会带 name。"""
    if segment_type(seg) != "at":
        return ""
    return _clean_name(_field(_field(seg, "data", {}), "name", ""))


def mention_target(seg: Any) -> str | None:
    """取真实 at 消息段的 QQ 号或 all；普通文字中的 @ 不猜测账号。"""
    if segment_type(seg) != "at":
        return None
    target = _field(_field(seg, "data", {}), "qq")
    if isinstance(target, str) and target.strip() == "all":
        return "all"
    return _account_id(target)


def account_label(user_id: Any, name: Any = "") -> str:
    """显示“名字（QQ：账号）”；有账号就始终保留，名字不能代替身份。"""
    account = _account_id(user_id)
    cleaned = _clean_name(name)
    if not account:
        return cleaned
    return f"{cleaned}（QQ：{account}）" if cleaned else f"QQ：{account}"


def _segments(message: Any) -> list[Any]:
    """消息载体是 CQ 字符串时交给适配器解析；text 段内部保持原文。"""
    if isinstance(message, str):
        try:
            return list(Message(message))
        except Exception:
            return [{"type": "text", "data": {"text": message}}]
    if isinstance(message, Mapping) or _field(message, "type") is not None:
        return [message]
    try:
        return list(message)
    except TypeError:
        return []


def addressed_to_bot(event: MessageEvent) -> bool:
    """私聊直接接收。群内兼容适配器已移除首尾 @ 和消息中仍保留 @ 的情况。"""
    if not isinstance(event, GroupMessageEvent) or event.is_tome():
        return True
    return any(
        mention_target(seg) == str(event.self_id)
        for seg in event.get_message()
    )


def event_message(event: Any) -> Any:
    """优先取预处理前的原消息，避免适配器摘掉 @ 后无法恢复目标账号。"""
    original = _field(event, "original_message")
    if original is not None:
        return original
    getter = _field(event, "get_message")
    return getter() if callable(getter) else _field(event, "message", [])


def _known_name(names: Mapping | None, target: str) -> Any:
    """调用方的名字表允许以字符串或整数 QQ 号为键。"""
    if names is None:
        return ""
    name = names.get(target)
    if name is not None:
        return name
    try:
        return names.get(int(target), "")
    except ValueError:
        return ""


def _mention_label(target: str | None, self_id: str | None, name: Any = "") -> str:
    """全体和机器人有明确含义；无效目标保留占位，绝不猜一个账号。"""
    if target == "all":
        return "@全体成员"
    if target is None:
        return "[@成员]"
    if self_id is not None and target == self_id:
        return "@" + account_label(target, "机器人")
    return "@" + account_label(target, name)


def _describe_emoji_segment(kind: str, data: Any) -> str:
    """懒加载 ai_chat.qq_faces，把表情段翻成可读文字；失败则跳过。"""
    try:
        from src.plugins.ai_chat import qq_faces
    except Exception:
        return ""
    try:
        return qq_faces.describe_incoming_segment(kind, data) or ""
    except Exception:
        return ""


def text_with_mentions(
    message: Any,
    *,
    self_id: Any = None,
    skip_self: bool = False,
    names: Mapping | None = None,
) -> str:
    """只拼接文字、@ 和可读表情描述，保持各段的空格与顺序，不请求任何接口。

    旁听记录可直接使用此函数保存 @QQ 与表情。自然对话设置 skip_self=True，
    让“只 @机器人”仍得到原来的用法引导，而不是把这个 @ 当成问题。
    """
    bot_id = _account_id(self_id)
    pieces: list[str] = []
    for seg in _segments(message):
        kind = segment_type(seg)
        if kind == "text":
            value = _field(_field(seg, "data", {}), "text", "")
            pieces.append(str(value) if value is not None else "")
        elif kind == "at":
            target = mention_target(seg)
            if skip_self and bot_id is not None and target == bot_id:
                continue
            name = ""
            if target not in (None, "all"):
                # 消息段里的名字是这次 @ 显示出来的，优先于旁听里记住的旧名片。
                name = segment_display_name(seg) or _known_name(names, target)
            pieces.append(_mention_label(target, bot_id, name))
        else:
            described = _describe_emoji_segment(kind, _field(seg, "data", {}))
            if described:
                pieces.append(described)
    return "".join(pieces).strip()


def describe_outbound_message(message: Any, *, self_id: Any = None, limit: int = 400) -> str:
    """把机器人即将发出的消息收成一句可读文字。图片不识图，合并转发不展开。"""
    text = text_with_mentions(message, self_id=self_id, skip_self=False)
    notes: list[str] = []
    image = record = video = False
    for seg in _segments(message):
        kind = segment_type(seg)
        data = _field(seg, "data", {}) or {}
        if kind == "image":
            image = True
        elif kind == "record":
            record = True
        elif kind == "video":
            video = True
        elif kind == "music":
            title = " ".join(str(_field(data, "title", "") or "").split())
            notes.append(f"音乐：{title}" if title else "音乐卡片")
        elif kind == "forward":
            notes.append("合并转发")
        elif kind in {"json", "xml"}:
            notes.append("卡片")
    if image:
        notes.append("[图片]")
    if record:
        notes.append("[语音]")
    if video:
        notes.append("[视频]")
    blob = " ".join(part for part in [text, *notes] if part)
    blob = " ".join(blob.split())
    if len(blob) > limit:
        blob = blob[: limit - 1].rstrip() + "…"
    return blob



# Outbound: model writes the same labels inbound rendering uses; we turn them into real at segments.
# Accept fullwidth/halfwidth punctuation because models often normalize fullwidth (QQ:) to halfwidth.
_OUTBOUND_LABELED = re.compile(
    r"(?:"
    r"@全体成员"
    r"|"
    r"@(?P<name>[^\s@（(]{1,40}?)\s*[（(]\s*QQ\s*[：:]\s*(?P<qq>\d{5,14})\s*[）)]"
    r"|"
    r"@QQ\s*[：:]\s*(?P<qq_only>\d{5,14})"
    r"|"
    r"@(?P<raw_qq>\d{5,14})(?!\d)"
    r")"
)

# Bare @nickname only when we already know a unique QQ mapping.
# Chinese punctuation counts as a boundary so "，@小明" converts; "花@他" stays plain text.
_OUTBOUND_BARE = re.compile(
    r"(?:^|(?<=[\s，,。！!？?～~：:、；;]))"
    r"[＠@](?P<bare>[^\s@＠（(：:]{1,40})"
    r"(?=(?:\s|[，,。！!？?～~…：:、；;]|$))"
)

# History rows start with "名字（QQ：账号）：" and have no leading @. Only the line start counts.
_SPEAKER_PREFIX = re.compile(
    r"^(?P<sname>[^\n：:]{1,40}?)\s*[（(]\s*QQ\s*[：:]\s*(?P<sqq>\d{5,14})\s*[）)]\s*[：:]"
)


def _resolve_outbound_target(match: re.Match[str], name_to_qq: Mapping[str, str] | None) -> str | None:
    """Return QQ / all for a labeled outbound match; None means leave the text unchanged."""
    full = match.group(0)
    if full == "@全体成员":
        return "all"
    qq = match.groupdict().get("qq") or match.groupdict().get("qq_only") or match.groupdict().get("raw_qq")
    account = _account_id(qq) if qq else None
    if account:
        return account
    return None


def _bare_target(name: str, name_to_qq: Mapping[str, str] | None) -> str | None:
    if not name_to_qq:
        return None
    cleaned = _clean_name(name)
    if not cleaned or cleaned == "全体成员":
        return None
    target = name_to_qq.get(cleaned) or name_to_qq.get(name)
    return _account_id(target) if target is not None else None


def split_account_buckets(
    buckets: Mapping[str, set[str]],
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """按昵称拆分已收集的账号。同名时保留所有候选，不能随便选一个人。"""
    unique = {name: next(iter(ids)) for name, ids in buckets.items() if len(ids) == 1}
    ambiguous = {
        name: tuple(sorted(ids, key=int))
        for name, ids in buckets.items()
        if len(ids) > 1
    }
    return unique, ambiguous


def partition_name_accounts(
    *texts: Any, base: Mapping[str, str] | None = None
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """昵称 -> 唯一 QQ，以及昵称 -> 多个 QQ。同名不猜测该 @ 谁。"""
    buckets: dict[str, set[str]] = {}

    def _add(name: Any, account: Any) -> None:
        cleaned = _clean_name(name)
        acc = _account_id(account)
        if not cleaned or not acc:
            return
        buckets.setdefault(cleaned, set()).add(acc)

    if base:
        for name, account in base.items():
            _add(name, account)

    for text in texts:
        if not text:
            continue
        raw = str(text)
        speaker = _SPEAKER_PREFIX.match(raw)
        if speaker:
            _add(speaker.group("sname"), speaker.group("sqq"))
        for match in _OUTBOUND_LABELED.finditer(raw):
            groups = match.groupdict()
            qq = groups.get("qq") or groups.get("qq_only") or groups.get("raw_qq")
            name = groups.get("name") or ""
            if name and qq:
                _add(name, qq)

    return split_account_buckets(buckets)


def collect_name_accounts(*texts: Any, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build nickname -> QQ from known labels in text and an optional base map; drop ambiguous names."""
    unique, _ambiguous = partition_name_accounts(*texts, base=base)
    return unique


def message_from_mention_text(
    text: str,
    *,
    name_to_qq: Mapping[str, str] | None = None,
) -> Message:
    """Turn AI reply labels like @UI (QQ: 123) into real OneBot at segments + text.

    Literal CQ codes stay as text (MessageSegment.text), matching inbound safety.
    Unknown bare @nickname stays plain text. History should keep the labeled string;
    call this only on the send path.
    """
    source = text if isinstance(text, str) else str(text)
    if not source:
        return Message()

    # Merge maps extracted from the reply itself so @Name (QQ: id) also teaches bare @Name later.
    resolved_names = collect_name_accounts(source, base=name_to_qq)

    spans: list[tuple[int, int, str | None]] = []
    for match in _OUTBOUND_LABELED.finditer(source):
        target = _resolve_outbound_target(match, resolved_names)
        spans.append((match.start(), match.end(), target))

    occupied = [False] * len(source)
    for start, end, _target in spans:
        for i in range(start, end):
            occupied[i] = True

    for match in _OUTBOUND_BARE.finditer(source):
        start, end = match.start(), match.end()
        if any(occupied[i] for i in range(start, end)):
            continue
        # Skip the leading whitespace lookbehind offset: match includes only @name
        target = _bare_target(match.group("bare"), resolved_names)
        if target is None:
            continue
        spans.append((start, end, target))
        for i in range(start, end):
            occupied[i] = True

    if not any(target is not None for _s, _e, target in spans):
        # No convertible mentions: keep as a single text segment so CQ stays literal.
        return Message(MessageSegment.text(source))

    spans.sort(key=lambda item: item[0])
    message = Message()
    cursor = 0
    for start, end, target in spans:
        if target is None:
            continue
        if start < cursor:
            continue
        if start > cursor:
            message.append(MessageSegment.text(source[cursor:start]))
        message.append(MessageSegment.at(target))
        cursor = end
    if cursor < len(source):
        message.append(MessageSegment.text(source[cursor:]))
    return message


def speech_text_from_mention_text(text: str) -> str:
    """For TTS: replace labeled @ with the display name (or drop @QQ-only)."""

    def _replace(match: re.Match[str]) -> str:
        full = match.group(0)
        if full == "@全体成员":
            return "全体成员"
        name = match.groupdict().get("name")
        if name:
            return name
        return ""

    return _OUTBOUND_LABELED.sub(_replace, text).strip()


def _remembered_speaker_name(group_id: int, target: str) -> str:
    """旁听里见过的名片。查不到就空，绝不为了名字去打成员接口。"""
    try:
        from src.plugins.ai_chat.group_context import known_speaker_name
    except Exception:
        return ""
    try:
        return known_speaker_name(group_id, target) or ""
    except Exception:
        return ""


class MentionResolver:
    """一次聊天请求里的提及解析器，重复账号只查一次，失败仍保留 QQ。

    每次请求创建一个实例。缓存不跨请求、不跨群，也不写磁盘，因此不同群
    的同一账号不会串用群名片。没有群号时，仅显示消息中已有的 QQ 号。
    """

    def __init__(self, bot: Any, group_id: Any = None, self_id: Any = None):
        self.bot = bot
        self.self_id = _account_id(self_id if self_id is not None else _field(bot, "self_id"))
        group = _account_id(group_id)
        try:
            self.group_id = int(group) if group is not None else None
        except ValueError:
            self.group_id = None
        self._names: dict[str, str] = {}
        self._pending: dict[str, asyncio.Task[str]] = {}
        self._queries_started = 0

    def _schedule_member(self, target: str) -> None:
        """发出一次成员查询。重复账号、超额和没有群号时不再发请求。"""
        if target in self._names or target in self._pending:
            return
        if self.group_id is None or self._queries_started >= _MAX_MEMBER_QUERIES:
            self._names[target] = ""
            return
        self._queries_started += 1
        # 在第一次 await 之前登记任务；并发解析同一 QQ 也共享这次查询。
        self._pending[target] = asyncio.create_task(self._member_name(target))

    def prefetch(self, message: Any) -> None:
        """把消息里要查的账号一起发出去，避免一串 @ 串行等成员接口。"""
        for seg in _segments(message):
            if segment_type(seg) != "at":
                continue
            target = mention_target(seg)
            if target in (None, "all") or target == self.self_id:
                continue
            embedded = segment_display_name(seg)
            if embedded:
                self._names[target] = embedded
                continue
            self._schedule_member(target)

    async def _member_name(self, target: str) -> str:
        """只问当前群的成员接口，短超时或失败都回退到账号，不查陌生人。"""
        try:
            info = await asyncio.wait_for(
                self.bot.get_group_member_info(
                    group_id=self.group_id, user_id=int(target), no_cache=False
                ),
                timeout=_MEMBER_TIMEOUT_SECONDS,
            )
            returned_id = _field(info, "user_id")
            if returned_id is not None and _account_id(returned_id) != target:
                return ""
            return _clean_name(_field(info, "card", "")) or _clean_name(_field(info, "nickname", ""))
        except Exception:
            # 名字是辅助信息，不能因为成员资料不可用而丢掉原有 QQ 或中断聊天。
            return ""

    async def format_mention(self, seg: Any) -> str:
        """把一个 at 段转为完整文字；其它消息段返回空字符串。"""
        if segment_type(seg) != "at":
            return ""
        target = mention_target(seg)
        if target in (None, "all") or target == self.self_id:
            return _mention_label(target, self.self_id)

        embedded = segment_display_name(seg)
        if embedded:
            self._names[target] = embedded
            return _mention_label(target, self.self_id, embedded)

        if target not in self._names:
            self._schedule_member(target)
            pending = self._pending.get(target)
            if pending is not None:
                self._names[target] = await pending
        # 成员接口没给名字时，用旁听里见过的名片。不为此再发一次请求。
        if not self._names.get(target) and self.group_id is not None:
            remembered = _remembered_speaker_name(self.group_id, target)
            if remembered:
                self._names[target] = remembered
        return _mention_label(target, self.self_id, self._names.get(target, ""))

    async def render(self, message: Any, *, skip_self: bool = False) -> str:
        """保留文字、@ 和可读表情描述的原顺序；只在遇到有效成员 at 时按需查询名字。"""
        self.prefetch(message)
        pieces: list[str] = []
        for seg in _segments(message):
            kind = segment_type(seg)
            if kind == "text":
                value = _field(_field(seg, "data", {}), "text", "")
                pieces.append(str(value) if value is not None else "")
            elif kind == "at":
                if skip_self and self.self_id is not None and mention_target(seg) == self.self_id:
                    continue
                pieces.append(await self.format_mention(seg))
            else:
                described = _describe_emoji_segment(kind, _field(seg, "data", {}))
                if described:
                    pieces.append(described)
        return "".join(pieces).strip()
