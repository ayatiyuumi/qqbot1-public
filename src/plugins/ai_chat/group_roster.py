"""从近日摘要和 /记住 抽极短「谁常说什么」。

不调模型、不另存盘。自然对话注入一行名单；/群档案 可查看同一段文字。
"""

from __future__ import annotations

import re

from src.bot_core.qq_mentions import split_account_buckets

from . import group_diary

HEADER = "【本群口头档案】"
MAX_PEOPLE = 4
MAX_NAME_CHARS = 8
MAX_PHRASE_CHARS = 24
MAX_INJECT_CHARS = 160

_CLOCK = r"(?:\d{2}-\d{2} \d{2}:\d{2} )?"
# QQ 形式必须写在普通「名字：正文」前面。名字里可以有括号，但不能跨过冒号，
# 否则「小明：看这个（QQ：123）：真的」会被拆错。
_DIARY_QQ_RE = re.compile(
    rf"^{_CLOCK}(?P<name>[^：:\n]{{1,40}}?)\s*[（(]\s*QQ\s*[：:]\s*(?P<qq>\d{{5,14}})\s*[）)]\s*[：:](?P<text>.+)$"
)
_DIARY_PLAIN_RE = re.compile(
    rf"^{_CLOCK}(?P<name>[^：:\n]+?)[：:](?P<text>.+)$"
)
_FACT_RE = re.compile(
    r"^([\u4e00-\u9fffA-Za-z·]{2,8})(?:是|就是|常说|经常说|总说|老说|喜欢|爱说)(.+)$"
)
_URL_RE = re.compile(r"(https?://|www\.|\[CQ:)", re.I)
_SKIP_PHRASE = re.compile(r"^(哈哈+|嘿+|嗯+|哦+|啊+|好+|1+|ok|okay|是的|对|？+|!+|～+)$", re.I)
_SKIP_NAMES = {
    "我", "你", "他", "她", "它", "大家", "有人", "群友", "机器人", "bot",
    "地址", "服务器", "密码", "今天", "明天", "后天",
}
_NOT_PERSON = ("地址", "服务器", "密码", "链接", "群号", "房间")


def _clip(text: str, limit: int) -> str:
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _ok_name(name: str, known: set[str] | None = None) -> bool:
    n = (name or "").strip()
    if not n or n in _SKIP_NAMES or len(n) > MAX_NAME_CHARS:
        return False
    if known is not None and n in known:
        return True
    if any(token in n for token in _NOT_PERSON):
        return False
    return bool(re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{2,8}", n))


def _ok_phrase(text: str) -> str:
    phrase = _clip(text, MAX_PHRASE_CHARS)
    if len(phrase) < 2:
        return ""
    if phrase in {"[图片]", "[图片，未识别]"}:
        return ""
    if _URL_RE.search(phrase) or _SKIP_PHRASE.match(phrase):
        return ""
    return phrase


def _ok_identity_name(name: str) -> bool:
    """认人用的名字比口头档案宽一点，长名片也能对上 QQ。"""
    n = (name or "").strip()
    if not n or n in _SKIP_NAMES or len(n) > 40:
        return False
    if any(token in n for token in _NOT_PERSON):
        return False
    return True


def split_diary_speaker(line: str) -> tuple[str, str, str] | None:
    """拆成 (名字, 正文, QQ)。老行没有 QQ 时第三项是空串。"""
    raw = (line or "").strip()
    match = _DIARY_QQ_RE.match(raw) or _DIARY_PLAIN_RE.match(raw)
    if not match:
        return None
    qq = (match.groupdict().get("qq") or "").strip()
    name = match.group("name").strip()
    text = match.group("text").strip()
    if not name:
        return None
    return name, text, qq


def parse_diary_line(line: str) -> tuple[str, str] | None:
    """近日摘要一行拆成 (名字, 短句)；不像发言则空。"""
    parsed = split_diary_speaker(line)
    if parsed is None:
        return None
    name, text, _qq = parsed
    if not _ok_name(name):
        return None
    phrase = _ok_phrase(text)
    if not phrase:
        return None
    return name, phrase


def diary_name_accounts(group_id: int) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """摘要里唯一的昵称 -> QQ，以及同名 -> 多个 QQ。不看一小时旁听。"""
    buckets: dict[str, set[str]] = {}
    for raw in group_diary.diary_lines(group_id):
        parsed = split_diary_speaker(raw)
        if parsed is None:
            continue
        name, _text, qq = parsed
        if not qq or not _ok_identity_name(name):
            continue
        buckets.setdefault(name, set()).add(qq)
    return split_account_buckets(buckets)


def _from_diary(group_id: int) -> list[tuple[str, str, int]]:
    """按出现次数从高到低；(名字, 最近一句, 次数)。"""
    text = group_diary.format_diary(group_id)
    if not text:
        return []
    body = text.split("\n", 1)[-1] if text.startswith("【") else text
    counts: dict[str, int] = {}
    latest: dict[str, str] = {}
    for raw in body.splitlines():
        parsed = parse_diary_line(raw)
        if parsed is None:
            continue
        name, phrase = parsed
        counts[name] = counts.get(name, 0) + 1
        latest[name] = phrase
    ranked = sorted(counts, key=lambda n: (-counts[n], n))
    return [(name, latest[name], counts[name]) for name in ranked]


def _knowledge_entries(group_id: int) -> list[dict]:
    try:
        from src.plugins.group_knowledge import config as gk
    except Exception:
        return []
    try:
        return gk.search_entries(f"group:{int(group_id)}")
    except Exception:
        return []


def parse_knowledge_fact(content: str, known: set[str]) -> tuple[str, str] | None:
    """/记住 正文里抽「谁是/常说什么」。"""
    raw = re.sub(r"\s+", " ", (content or "").strip())
    if not raw:
        return None
    match = _FACT_RE.match(raw)
    if match:
        name = match.group(1).strip()
        rest = _ok_phrase(match.group(2))
        if rest and _ok_name(name, known):
            return name, rest
    for name in known:
        if name and name in raw:
            rest = _ok_phrase(raw.replace(name, "", 1))
            if rest:
                return name, rest
    return None


def _from_knowledge(group_id: int, known: set[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in _knowledge_entries(group_id):
        parsed = parse_knowledge_fact(str(entry.get("content") or ""), known)
        if parsed is None:
            continue
        name, phrase = parsed
        if name in seen:
            continue
        seen.add(name)
        found.append((name, phrase))
    return found


def roster_pairs(group_id: int) -> list[tuple[str, str]]:
    """最多几对「名字：短句」；/记住 的事实优先于近日摘要。"""
    diary = _from_diary(group_id)
    known = {name for name, _, _ in diary}
    facts = _from_knowledge(group_id, known)
    picked: list[tuple[str, str]] = []
    used: set[str] = set()
    for name, phrase in facts:
        if name in used:
            continue
        picked.append((name, phrase))
        used.add(name)
        if len(picked) >= MAX_PEOPLE:
            return picked
    for name, phrase, _count in diary:
        if name in used:
            continue
        picked.append((name, phrase))
        used.add(name)
        if len(picked) >= MAX_PEOPLE:
            break
    return picked


def format_roster(
    group_id: int,
    name_to_qq: dict[str, str] | None = None,
    ambiguous: set[str] | None = None,
) -> str:
    """注入用的口头档案；没有可整理的人返回空串。

    能唯一对上 QQ 时把账号写进名字，避免两个同名名片被当成同一个人。
    """
    pairs = roster_pairs(group_id)
    if not pairs:
        return ""
    diary_unique, diary_ambiguous = diary_name_accounts(group_id)
    merged = dict(diary_unique)
    if name_to_qq:
        merged.update(name_to_qq)
    ambiguous_names = set(ambiguous or ())
    for name in diary_ambiguous:
        # 旁听里已经能唯一对上的，以现在的名片为准；摘要里的旧同名不再盖住它。
        if name_to_qq and name in name_to_qq and name not in ambiguous_names:
            continue
        ambiguous_names.add(name)
    for name in ambiguous_names:
        merged.pop(name, None)
    lines: list[str] = []
    for name, phrase in pairs:
        if name in ambiguous_names:
            label = f"{name}（同名）"
        else:
            qq = merged.get(name)
            label = f"{name}（QQ：{qq}）" if qq else name
        lines.append(f"{label}：{phrase}")
    body = "\n".join(lines)
    if len(body) > MAX_INJECT_CHARS:
        kept: list[str] = []
        used = 0
        for line in lines:
            extra = len(line) + (1 if kept else 0)
            if used + extra > MAX_INJECT_CHARS:
                break
            kept.append(line)
            used += extra
        if not kept:
            return ""
        body = "\n".join(kept)
    return HEADER + "\n" + body
