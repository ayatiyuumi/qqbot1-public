"""群成员名片、已知账号补全和同名歧义判断。输入仅来自本群的记录与摘要。"""

import re
from collections.abc import Iterable

from nonebot.adapters.onebot.v11 import GroupMessageEvent

from src.bot_core.qq_segments import display_name
from src.bot_core.qq_mentions import collect_name_accounts, normalize_account, partition_name_accounts

_AT_QQ_ONLY = re.compile(r"@QQ：(\d+)")


def _group_sender_name(event: GroupMessageEvent) -> str:
    return display_name(getattr(event, "sender", None), str(event.user_id))


def speaker_name(name: object) -> str:
    """合并空白并限制名片长度，缓存和即时记录共用相同规则。"""
    return " ".join(str(name or "").split())[:40]


def speaker_names(remembered: dict[str, str], entries: Iterable[dict]) -> dict[str, str]:
    """按发言顺序补充名片，后来的记录覆盖早先的名片。"""
    names = remembered.copy()
    for entry in entries:
        account = normalize_account(entry.get("user_id"))
        name = speaker_name(entry.get("name"))
        if account and name:
            names[account] = name
    return names


def _with_known_names(text: str, names: dict[str, str]) -> str:
    """把旁听里只剩 @QQ：123 的提及补上见过的名片。已经带名字的不动。"""

    def repl(match: re.Match[str]) -> str:
        account = normalize_account(match.group(1))
        name = names.get(account or "", "")
        if not account or not name:
            return match.group(0)
        return f"@{name}（QQ：{account}）"

    return _AT_QQ_ONLY.sub(repl, text or "")


def partition_speakers(
    entries: Iterable[dict],
    names: dict[str, str],
    extra_texts: list[str] | None,
    diary_unique: dict[str, str],
    diary_ambiguous: dict[str, tuple[str, ...]],
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """整合发言、历史和近日摘要。近期能够唯一确认的称呼优先于摘要中的旧歧义。"""
    texts = [str(item) for item in (extra_texts or []) if item]
    texts.extend(str(entry.get("text") or "") for entry in entries)
    texts.extend(f"@{name}（QQ：{account}）" for account, name in names.items())
    texts.extend(f"@{name}（QQ：{account}）" for name, account in diary_unique.items())
    unique, ambiguous = partition_name_accounts(*texts)
    for name, ids in diary_ambiguous.items():
        if name in unique and name not in ambiguous:
            continue
        ambiguous.setdefault(name, ids)
        unique.pop(name, None)
    return unique, ambiguous


def format_ambiguous(ambiguous: dict[str, tuple[str, ...]]) -> str:
    """给模型的一句提醒：这些称呼不能只写名字。"""
    if not ambiguous:
        return ""
    parts: list[str] = []
    for name, ids in list(ambiguous.items())[:4]:
        parts.append(f"{name}（QQ：{'、'.join(ids[:3])}）")
    return "这些称呼对应不止一个账号，@ 的时候必须带上 QQ：" + "；".join(parts)


def recent_accounts(entries: Iterable[dict]) -> dict[str, str]:
    """汇总最近发言者和显式提及，排除同名账号。"""
    texts: list[str] = []
    buckets: dict[str, set[str]] = {}
    for entry in entries:
        name = str(entry.get("name") or "").strip()
        uid = entry.get("user_id")
        if name and uid is not None:
            buckets.setdefault(name, set()).add(str(uid))
        texts.append(str(entry.get("text") or ""))
    base = {name: next(iter(ids)) for name, ids in buckets.items() if len(ids) == 1}
    unique = collect_name_accounts(*texts, base=base)
    # 正文里恰好只提到了一个同名群友，也不能把这个名字当成唯一账号。
    return {name: uid for name, uid in unique.items() if len(buckets.get(name, ())) < 2}
