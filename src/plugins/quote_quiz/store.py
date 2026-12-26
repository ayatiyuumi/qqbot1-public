"""本群题材的授权与投稿。只保存玩家主动提交的内容，不复制聊天记录库。"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.bot_core.beijing_time import BEIJING
from src.bot_core.json_store import atomic_write_json, load_json
from src.bot_core.qq_ids import parse_qq_number

# 同一个群里也可能有两个机器人，不能只靠群号来区分它们。
Scope = tuple[int, int]  # (机器人 QQ, 群号)
ROOT = Path.cwd() / "data" / "quote_quiz"
MAX_POSTS = 100
MAX_LENGTH = 60
_LAST_TIMESTAMP = int(datetime.max.replace(tzinfo=BEIJING, microsecond=0).timestamp())

# 即便本人同意，也不把链接、长号码、凭证等明显不适合作题目的文本显示出来。
_UNSAFE = re.compile(
    r"@|\[\s*cq\s*:|https?[:：]|www\.|(?:[\w-]+\.)+[a-z]{2,}(?:\b|/)|"
    r"(?:\d[\s().·-]*){5}|(?:\d{1,3}\.){3}\d{1,3}|"
    r"密码|口令|手机号码?|地址|身份证|验证码|银行卡|密钥|(?:私聊|加我|加个)(?:微信|qq)|"
    r"cookie|password|token|bearer|api[ _-]?key|sk-[\w-]+",
    re.I,
)


@dataclass(frozen=True)
class Line:
    uid: int
    text: str
    timestamp: int
    mid: int

    @property
    def date(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, BEIJING)


def clean_text(raw: str) -> str:
    """不截取半句话。题面、选项和年度统计统一按这条规则过滤。"""
    if not isinstance(raw, str) or len(raw) > 240:
        return ""
    text = " ".join(raw.split())
    check = unicodedata.normalize("NFKC", text)
    if (not 4 <= len(text) <= MAX_LENGTH or check.startswith(("/", "!", ".", "。", "#"))
            or _UNSAFE.search(check) or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in check)
            or len({c for c in check.casefold() if c.isalpha()}) < 2):
        return ""
    return text


def nickname(name: str) -> str:
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if not name or _UNSAFE.search(unicodedata.normalize("NFKC", name)) or any(
        unicodedata.category(c).startswith("C") for c in name
    ):
        return "群友"
    return name[:16]


def unique_names(names: dict[int, str]) -> dict[int, str]:
    """重名加短编号，不把 QQ 号当作兜底昵称。"""
    counts = Counter(names.values())
    result = {}
    used = set(names.values())
    for uid, name in names.items():
        if counts[name] > 1:
            i = 1
            while f"{name}·{i}" in used:
                i += 1
            name = f"{name}·{i}"
            used.add(name)
        result[uid] = name
    return result


def path_for(scope: Scope) -> Path:
    bot, group = scope
    return ROOT / str(int(bot)) / f"{int(group)}.json"


# 只在保存失败时记住撤回和退出的编号。下一次读取先应用，正常写入后清空。
# None 代表退出本群题库，整数代表一条撤回消息。这里不保存原文。
_pending: dict[Path, set[tuple[int, int | None]]] = {}


def _exclude(players: dict[int, dict], uid: int, mid: int | None) -> bool:
    if mid is None:
        return players.pop(uid, None) is not None
    changed = False
    for author, player in players.items():
        if uid and author != uid:
            continue
        posts = player["posts"]
        kept = [row for row in posts if row["mid"] != mid]
        removed = len(kept) != len(posts)
        if removed:
            player["posts"] = kept
            changed = True
        # 只投稿、还没有同意历史时撤回的那条，以后同意历史也不能重新出题。
        if (removed or player["history"]) and mid not in player["excluded"]:
            player["excluded"].append(mid)
            changed = True
    return changed


def _valid_player(item: object) -> bool:
    if (not isinstance(item, dict) or not isinstance(item.get("history"), bool)
            or not isinstance(item.get("name"), str) or not isinstance(item.get("posts"), list)
            or not isinstance(item.get("excluded"), list)):
        return False
    if any(type(mid) is not int for mid in item["excluded"]):
        return False
    return all(
        isinstance(row, dict) and isinstance(row.get("text"), str)
        and type(row.get("mid")) is int and type(row.get("time")) is int
        and 0 <= row["time"] <= _LAST_TIMESTAMP
        for row in item["posts"]
    )


def read(scope: Scope) -> dict[int, dict]:
    """坏文件不能按空题库覆盖，更不能把异常值当成授权。"""
    path = path_for(scope)
    try:
        raw = load_json(path)
    except FileNotFoundError:
        return {}
    if (not isinstance(raw, dict) or type(raw.get("version")) is not int or raw["version"] != 1
            or not isinstance(raw.get("players"), dict)):
        raise ValueError("题库格式不正确")
    players = {}
    for key, item in raw["players"].items():
        uid = parse_qq_number(key)
        if uid is None or uid == scope[0] or uid in players or not _valid_player(item):
            raise ValueError("题库成员格式不正确")
        players[uid] = item
    for uid, mid in _pending.get(path, ()):
        _exclude(players, uid, mid)
    return players


def _save(scope: Scope, players: dict) -> None:
    path = path_for(scope)
    atomic_write_json(path, {"version": 1, "players": players})
    _pending.pop(path, None)


def contribute(scope: Scope, uid: int, name: str, post: Line | None = None) -> str:
    """调用者按群加锁。只有明确的“同意历史”指令才会走 post=None 这条分支。"""
    if uid <= 0 or uid == scope[0]:
        raise ValueError("无效成员")
    players = read(scope)
    player = players.setdefault(uid, {"history": False, "posts": [], "excluded": []})
    player["name"] = nickname(name)
    if post is None:
        player["history"] = True
        result = "已同意把你在本群的历史及后续纯文字用于出题和年度统计。"
    else:
        if post.uid != uid or not clean_text(post.text) or post.mid in player["excluded"]:
            return "只能投稿本人在本群的普通文字，已撤回的消息不能投稿。"
        if any(row["text"] == post.text or row["mid"] == post.mid for row in player["posts"]):
            return "你已经投过这一句了。"
        if len(player["posts"]) >= MAX_POSTS:
            return f"你在本群已经投了 {MAX_POSTS} 句，暂时不能再加了。"
        player["posts"].append({"text": post.text, "time": post.timestamp, "mid": post.mid})
        result = f"收到你的第 {len(player['posts'])} 句投稿。"
        if not player["history"]:
            result += "其他聊天记录仍未授权。"
    _save(scope, players)
    return result + "\n发 /猜群友 退出 可撤销本群授权并清除自己的游戏投稿。"


def _restrict(scope: Scope, uid: int, mid: int | None) -> bool:
    """只收紧出题范围。即使磁盘暂不可写，本次运行也先停止使用对应题材。"""
    path = path_for(scope)
    try:
        players = read(scope)
        changed = _exclude(players, uid, mid)
        if not changed and (uid, mid) not in _pending.get(path, ()):
            return False
        _save(scope, players)
    except (OSError, ValueError):
        _pending.setdefault(path, set()).add((uid, mid))
        raise
    return True


def withdraw(scope: Scope, uid: int) -> bool:
    return _restrict(scope, uid, None)


def recall(scope: Scope, uid: int, mid: int) -> bool:
    """收到撤回后移走这条投稿，并让历史查询跳过它。没有题材的群不产生文件。"""
    return _restrict(scope, uid, mid)
