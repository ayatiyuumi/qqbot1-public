"""只读查询获准的本群 ChatRecorder 记录，合并本人投稿，按北京时间统计口头禅。"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from src.bot_core.sqlite_store import readonly

from . import store
from .store import BEIJING, Line, Scope, clean_text

DATABASE = Path.cwd() / "data" / "nonebot_plugin_orm" / "db.sqlite3"
PER_PLAYER = 500
PHRASES = ("下次一定", "最后一把", "再来一把", "马上到", "明天早八", "笑死", "睡了", "我的锅")
# 先限制机器人、群会话和已同意的发言人，再取消息段。绝不拿私聊或其它群凑题。
_SQL = """
SELECT u.user_id, r.time, r.message_id, r.message
FROM nonebot_plugin_chatrecorder_messagerecord_v2 AS r
JOIN nonebot_plugin_uninfo_sessionmodel AS s ON s.id = r.session_persist_id
JOIN nonebot_plugin_uninfo_botmodel AS b ON b.id = s.bot_persist_id
JOIN nonebot_plugin_uninfo_scenemodel AS g ON g.id = s.scene_persist_id AND g.bot_persist_id = b.id
JOIN nonebot_plugin_uninfo_usermodel AS u ON u.id = s.user_persist_id AND u.bot_persist_id = b.id
WHERE b.self_id = ? AND b.adapter = 'OneBot V11' AND b.scope = 'QQClient'
  AND g.scene_id = ? AND g.scene_type = 1 AND r.type = 'message'
  AND u.user_id IN (SELECT value FROM json_each(?))
  AND length(r.plain_text) BETWEEN 4 AND 240 AND length(r.message) <= 4096
"""


@dataclass
class Bank:
    names: dict[int, str]
    lines: list[Line]
    warning: str = ""


def _parse_row(uid, timestamp, mid, raw) -> Line | None:
    """ChatRecorder 的 time 是 UTC。混合消息的纯文本字段可能只剩半句话。"""
    try:
        segments = json.loads(raw)
        if not isinstance(segments, list) or not segments or any(
            not isinstance(seg, dict) or seg.get("type") != "text" for seg in segments
        ):
            return None
        text = clean_text("".join(seg["data"]["text"] for seg in segments))
        dt = datetime.fromisoformat(timestamp).replace(tzinfo=timezone.utc)
        if text and 1999 <= dt.year and dt <= datetime.now(timezone.utc):
            return Line(int(uid), text, int(dt.timestamp()), int(mid))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        pass
    return None


def _records(scope: Scope, authors: dict[int, set[int]], year: int | None):
    # 没人同意历史时连数据库也不打开。URI 中的 mode=ro 还会阻止误建空库。
    if not authors:
        return
    sql = _SQL
    args = [str(scope[0]), str(scope[1]), json.dumps([str(uid) for uid in authors])]
    if year is not None:
        sql += " AND r.time >= ? AND r.time < ?"
        for y in (year, year + 1):
            utc = datetime(y, 1, 1, tzinfo=BEIJING).astimezone(timezone.utc)
            args.append(utc.strftime("%Y-%m-%d %H:%M:%S"))
    sql += " ORDER BY r.time, r.id"
    with readonly(DATABASE, timeout=1) as db:
        for row in db.execute(sql, args):
            line = _parse_row(*row)
            if line and line.uid in authors and line.mid not in authors[line.uid]:
                yield line


def load_bank(scope: Scope, year: int | None = None, *, by_year: bool = False) -> Bank:
    """常规游戏每人取最近 500 条。猜年份时每年分别取样，年度统计则覆盖全年。"""
    players = store.read(scope)
    authors = {uid: set(p["excluded"]) for uid, p in players.items() if p["history"] is True}
    manual = {}
    for uid, player in players.items():
        for row in player["posts"]:
            line = Line(uid, clean_text(row["text"]), int(row["time"]), int(row["mid"]))
            if line.text and line.mid not in player["excluded"] and (year is None or line.date.year == year):
                manual[uid, line.mid] = line

    warning = ""
    recent = defaultdict(lambda: deque(maxlen=PER_PLAYER if year is None else None))
    try:
        for line in _records(scope, authors, year):
            # 引用投稿与相同的历史消息只计一次。
            if (line.uid, line.mid) not in manual:
                bucket = (line.uid, line.date.year if by_year else None)
                recent[bucket].append(line)
    except sqlite3.Error:
        recent.clear()
        warning = "本地聊天记录暂不可用，只计算本人投稿。"
    lines = list(manual.values())
    for rows in recent.values():
        lines.extend(rows)
    lines.sort(key=lambda line: line.timestamp)
    names = store.unique_names({line.uid: store.nickname(players[line.uid]["name"]) for line in lines})
    return Bank(names, lines, warning)


def annual_summary(scope: Scope, year: int) -> str:
    bank = load_bank(scope, year)
    counts = {phrase: Counter() for phrase in PHRASES}
    for line in bank.lines:
        for phrase in PHRASES:
            if phrase in line.text:
                counts[phrase][line.uid] += 1
    rows = [f"【{year} 年 · 群友口头禅】", f"本群 {len(bank.names)} 人提供的 {len(bank.lines)} 条合格发言"]
    for phrase, tally in counts.items():
        if tally:
            top = max(tally.values())
            winners = [bank.names[uid] for uid, n in tally.items() if n == top]
            names = "、".join(winners[:4]) + (f" 等 {len(winners)} 人" if len(winners) > 4 else "")
            rows.append(f"「{phrase}」{names} · {top} 条")
    if len(rows) == 2:
        rows.append("这一年还没找到这些口头禅。可发 /猜群友 投稿 一句话。")
    else:
        rows.append("仅统计本群自愿提供的内容，同一句里的同一口头禅只算一次。")
    if bank.warning:
        rows.append(bank.warning)
    return "\n".join(rows)
