"""抽人 / 抽选项 / 抽数字，纯函数，不访问 QQ。"""

from __future__ import annotations

import random

from src.bot_core.qq_ids import parse_qq_number

MAX_CHOICES = 20
MAX_ROLL = 10000
MIN_ROLL = 2


def parse_request(raw: str) -> dict:
    """空参数抽群友；一个 2～10000 的数字抽点数；至少两个词抽选项。"""
    parts = (raw or "").split(maxsplit=MAX_CHOICES)
    if len(parts) > MAX_CHOICES:
        # 不丢弃末尾选项，否则它们永远没有被抽中的机会。
        return {"mode": "usage"}
    if not parts:
        return {"mode": "member"}
    if len(parts) == 1 and len(parts[0]) <= len(str(MAX_ROLL)) and parts[0].isdecimal():
        high = int(parts[0])
        if MIN_ROLL <= high <= MAX_ROLL:
            return {"mode": "number", "high": high}
        return {"mode": "usage"}
    if len(parts) < 2:
        return {"mode": "usage"}
    return {"mode": "choice", "choices": parts}


def member_label(info: dict) -> str:
    uid = parse_qq_number(str(info.get("user_id")))
    card = str(info.get("card") or "").strip()
    nick = str(info.get("nickname") or "").strip()
    return card or nick or (str(uid) if uid else "群友")


def eligible_members(members: list, *, self_id: int) -> list[dict]:
    rows = []
    seen: set[int] = set()
    for item in members or []:
        if not isinstance(item, dict):
            continue
        uid = parse_qq_number(str(item.get("user_id")))
        if uid is None or uid == self_id or uid in seen:
            continue
        seen.add(uid)
        rows.append(item)
    return rows


def pick_member(members: list, *, self_id: int, rng: random.Random | None = None) -> dict | None:
    pool = eligible_members(members, self_id=self_id)
    if not pool:
        return None
    return (rng or random).choice(pool)


def pick_choice(choices: list[str], *, rng: random.Random | None = None) -> str:
    return (rng or random).choice(list(choices))


def roll_number(high: int, *, rng: random.Random | None = None) -> int:
    return (rng or random).randint(1, int(high))


def format_member(info: dict) -> str:
    return f"抽到了：{member_label(info)}"


def format_choice(choice: str) -> str:
    return f"抽到了：{choice}"


def format_number(value: int, high: int) -> str:
    return f"从 1 到 {high} 抽到了 {value}"


def usage_text() -> str:
    return (
        "群里发 /抽人 随机点一名群友。\n"
        f"/抽人 吃饭 睡觉 在选项里抽一个（2～{MAX_CHOICES} 项）。\n"
        f"/抽人 100 从 1 抽到 100（上限可填 {MIN_ROLL}～{MAX_ROLL}）。"
    )
