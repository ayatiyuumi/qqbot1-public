"""两层记忆：群/私聊话题摘要 + 个人稳定档案。

- 话题记忆（每群一份，私聊每人一份）：最近在聊什么、谁提的、聊到哪了。
  攒够 AI_CHAT_TOPIC_EVERY 条新消息（默认 30），或闲置超过 AI_CHAT_TOPIC_IDLE 秒
  后有人再说话，就把「旧摘要 + 新消息」交给默认模型重写成一段 ≤ AI_CHAT_TOPIC_MAX_CHARS
  字的摘要。模型会按时间淡化：很久没人提的话题压成一句或删掉。超过
  AI_CHAT_TOPIC_EXPIRE_HOURS 没更新的摘要整段作废。
- 个人记忆（每人一份，跨群共用）：只存称呼、喜好、老梗等稳定信息，
  ≤ AI_CHAT_USER_MAX_CHARS 字。攒够 AI_CHAT_USER_EVERY 条此人的消息再更新。

回复时把「话题摘要 + 当前说话人档案」注入系统提示。数据：SQLite data/ai_chat.db
（表 topics / topic_pending / user_profiles / user_pending）。旧的 data/ai_chat_memory.json
会在库为空时导入一次并改名为 .json.migrated。
总开关 AI_CHAT_TOPIC_MEMORY / AI_CHAT_USER_MEMORY（默认开）。摘要在后台跑，失败只记日志。
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from nonebot.log import logger

from src.bot_core.runtime_settings import stripped_setting as _env

from .memory_pii import scrub_pii

from . import db as _db

DATA_FILE = Path.cwd() / "data" / "ai_chat_memory.json"  # 旧 JSON，仅用于一次性迁移
DB_FILE = _db.DEFAULT_DB


def _b(name, d): return _env(name, "1" if d else "0").lower() in {"1", "true", "yes", "on"}


def _n(name, d):
    try:
        return float(_env(name, str(d)))
    except ValueError:
        return float(d)


def topic_enabled() -> bool: return _b("AI_CHAT_TOPIC_MEMORY", True)
def user_enabled() -> bool: return _b("AI_CHAT_USER_MEMORY", True)
def topic_every() -> int: return max(1, int(_n("AI_CHAT_TOPIC_EVERY", 30)))
def topic_idle() -> float: return _n("AI_CHAT_TOPIC_IDLE", 1800)
def topic_max_chars() -> int: return int(_n("AI_CHAT_TOPIC_MAX_CHARS", 600))
def topic_expire_hours() -> float: return _n("AI_CHAT_TOPIC_EXPIRE_HOURS", 72)
def user_every() -> int: return max(1, int(_n("AI_CHAT_USER_EVERY", 20)))
def user_max_chars() -> int: return int(_n("AI_CHAT_USER_MAX_CHARS", 300))


PENDING_CAP = 120
LINE_CAP = 160

_data: dict = {"v": 1, "topics": {}, "users": {}}
_loaded = False
_running: set[str] = set()
_tasks: set[asyncio.Task] = set()

# 由 handlers 注入：async (prompt:str) -> str|None。测试里可替换。
summarize_fn = None


def _import_json(conn, d) -> None:
    if not isinstance(d, dict):
        return
    for key, t in (d.get("topics") or {}).items():
        if isinstance(t, dict):
            _write_topic(conn, str(key), t)
    for uid, u in (d.get("users") or {}).items():
        if isinstance(u, dict):
            _write_user(conn, str(uid), u)


def _write_topic(conn, key: str, t: dict) -> None:
    kind = "group" if key.startswith("g") else "private"
    conn.execute(
        "INSERT INTO topics(key, kind, scope_id, summary, updated, last) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET summary=excluded.summary, updated=excluded.updated, last=excluded.last",
        (key, kind, key[1:], str(t.get("summary") or ""), float(t.get("updated") or 0), float(t.get("last") or 0)),
    )
    conn.execute("DELETE FROM topic_pending WHERE key=?", (key,))
    conn.executemany(
        "INSERT INTO topic_pending(key, ts, user_id, name, text) VALUES(?,?,?,?,?)",
        [(key, int(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in (t.get("pending") or [])[-PENDING_CAP:]
         if isinstance(r, (list, tuple)) and len(r) >= 4],
    )


def _write_user(conn, uid: str, u: dict) -> None:
    conn.execute(
        "INSERT INTO user_profiles(user_id, name, profile, updated) VALUES(?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, profile=excluded.profile, updated=excluded.updated",
        (uid, str(u.get("name") or ""), str(u.get("profile") or ""), float(u.get("updated") or 0)),
    )
    conn.execute("DELETE FROM user_pending WHERE user_id=?", (uid,))
    conn.executemany("INSERT INTO user_pending(user_id, text) VALUES(?,?)",
                     [(uid, str(x)) for x in (u.get("pending") or [])[-PENDING_CAP:]])


def _ensure_loaded() -> None:
    """首次使用时从 SQLite 读入内存镜像（库为空且有旧 JSON 时先导入）。"""
    global _loaded, _data
    if _loaded:
        return
    _loaded = True
    try:
        _db.import_json_once(DB_FILE, DATA_FILE, "topics", _import_json)
        data = {"v": 1, "topics": {}, "users": {}}
        for r in _db.query(DB_FILE, "SELECT key, summary, updated, last FROM topics"):
            data["topics"][r["key"]] = {"summary": r["summary"], "updated": r["updated"], "pending": [], "last": r["last"]}
        for r in _db.query(DB_FILE, "SELECT key, ts, user_id, name, text FROM topic_pending ORDER BY id"):
            t = data["topics"].setdefault(r["key"], {"summary": "", "updated": 0, "pending": [], "last": 0})
            t["pending"].append([r["ts"], r["user_id"], r["name"], r["text"]])
        for r in _db.query(DB_FILE, "SELECT user_id, name, profile, updated FROM user_profiles"):
            data["users"][r["user_id"]] = {"profile": r["profile"], "updated": r["updated"], "pending": [], "name": r["name"]}
        for r in _db.query(DB_FILE, "SELECT user_id, text FROM user_pending ORDER BY id"):
            u = data["users"].setdefault(r["user_id"], {"profile": "", "updated": 0, "pending": [], "name": ""})
            u["pending"].append(r["text"])
        _data = data
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 读取数据库失败，按空处理：{exc}")


def _save(key: str | None = None, uid: str | None = None) -> None:
    """把内存里的某个话题/某个用户写回 SQLite（一个事务）。"""
    try:
        with _db.transaction(DB_FILE) as conn:
            if key is not None:
                t = _data["topics"].get(key)
                if t is None:
                    conn.execute("DELETE FROM topics WHERE key=?", (key,))
                    conn.execute("DELETE FROM topic_pending WHERE key=?", (key,))
                else:
                    _write_topic(conn, key, t)
            if uid is not None:
                u = _data["users"].get(uid)
                if u is None:
                    conn.execute("DELETE FROM user_profiles WHERE user_id=?", (uid,))
                    conn.execute("DELETE FROM user_pending WHERE user_id=?", (uid,))
                else:
                    _write_user(conn, uid, u)
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 写库失败：{exc}")


def _append_pending(key: str | None, topic_row: list | None, last: float, uid: str | None, text: str | None,
                    name: str = "") -> None:
    """记消息时只追加一行，并裁掉超过 PENDING_CAP 的旧行。"""
    try:
        with _db.transaction(DB_FILE) as conn:
            if key is not None and topic_row is not None:
                kind = "group" if key.startswith("g") else "private"
                conn.execute(
                    "INSERT INTO topics(key, kind, scope_id, last) VALUES(?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET last=excluded.last", (key, kind, key[1:], last))
                conn.execute("INSERT INTO topic_pending(key, ts, user_id, name, text) VALUES(?,?,?,?,?)",
                             (key, *topic_row))
                conn.execute("DELETE FROM topic_pending WHERE key=? AND id NOT IN "
                             "(SELECT id FROM topic_pending WHERE key=? ORDER BY id DESC LIMIT ?)",
                             (key, key, PENDING_CAP))
            if uid is not None and text is not None:
                conn.execute("INSERT INTO user_profiles(user_id, name) VALUES(?,?) "
                             "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name", (uid, name))
                conn.execute("INSERT INTO user_pending(user_id, text) VALUES(?,?)", (uid, text))
                conn.execute("DELETE FROM user_pending WHERE user_id=? AND id NOT IN "
                             "(SELECT id FROM user_pending WHERE user_id=? ORDER BY id DESC LIMIT ?)",
                             (uid, uid, PENDING_CAP))
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 写库失败：{exc}")


def reset(data: dict | None = None) -> None:
    global _data, _loaded
    _data = data or {"v": 1, "topics": {}, "users": {}}
    _loaded = True
    _running.clear()


def topic_key(group_id=None, user_id=None) -> str:
    return f"g{group_id}" if group_id is not None else f"p{user_id}"


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


# 纯数字、纯标点，或整句都是哈哈/嗯嗯/666 这种水话。短问句（几点）要留下。
_WATER_RE = re.compile(r"(?:哈|嘿|嗯|哦|啊|6|h|w|lol)+", re.I)


def _is_topic_water(text: str) -> bool:
    compact = "".join(str(text or "").split())
    if not compact or not re.search(r"[\u4e00-\u9fffA-Za-z]", compact):
        return True
    return _WATER_RE.fullmatch(compact) is not None


def _spawn(coro) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ---------------------------------------------------------------- 记录
def note_message(*, key: str, user_id, name: str, text: str, now: float | None = None,
                 is_bot: bool = False) -> None:
    """记一条消息（群旁听、私聊、或 bot 自己的回复）；够数或闲置后触发后台摘要。"""
    text = _clip(text, LINE_CAP)
    if not text or _is_topic_water(text):
        return
    _ensure_loaded()
    now = time.time() if now is None else now
    if topic_enabled():
        t = _data["topics"].setdefault(key, {"summary": "", "updated": 0, "pending": [], "last": 0})
        last = t["pending"][-1] if t["pending"] else None
        repeated = (
            last is not None
            and last[3] == text
            and str(last[1]) == str(user_id)
        )
        if not repeated:
            idle = bool(t["pending"]) and t.get("last") and now - t["last"] > topic_idle()
            t["pending"].append([int(now), str(user_id), _clip(name, 24), text])
            del t["pending"][:-PENDING_CAP]
            t["last"] = now
            _append_pending(key, t["pending"][-1], now, None, None)
            if idle or len(t["pending"]) >= topic_every():
                _spawn(update_topic(key, now=now))
    if user_enabled() and not is_bot:
        u = _data["users"].setdefault(str(user_id), {"profile": "", "updated": 0, "pending": [], "name": ""})
        if u["pending"] and u["pending"][-1] == text:
            return
        u["name"] = _clip(name, 24) or u.get("name", "")
        u["pending"].append(text)
        del u["pending"][:-PENDING_CAP]
        _append_pending(None, None, now, str(user_id), text, u["name"])
        if len(u["pending"]) >= user_every():
            _spawn(update_user(str(user_id), now=now))


# ---------------------------------------------------------------- 摘要
def _fmt_age(sec: float) -> str:
    h = sec / 3600
    return f"{int(sec // 60)} 分钟前" if h < 1 else (f"{h:.0f} 小时前" if h < 48 else f"{h / 24:.0f} 天前")


def build_topic_prompt(old: str, old_age: float, lines: list, now: float) -> str:
    chat = "\n".join(f"[{_fmt_age(now - ts)}] {name}（QQ：{uid}）：{t}" for ts, uid, name, t in lines)
    return (
        f"你在维护一个QQ聊天的话题记忆。请把旧摘要和新消息合并成新的话题摘要，最多 {topic_max_chars()} 字。\n"
        "要求：按话题分条（每条一行，以「- 」开头），写清：聊的是什么、谁提的（名字+QQ）、聊到哪一步/有什么约定或悬而未决的问题。"
        "最近的话题写详细些；很久没人提的旧话题压成半句或直接删掉；闲聊水话、表情、复读不要记。只输出摘要本身。\n"
        f"【旧摘要（{_fmt_age(old_age) if old else '无'}更新）】\n{old or '（无）'}\n【新消息】\n{chat}"
    )


def build_user_prompt(name: str, uid: str, old: str, msgs: list) -> str:
    return (
        f"你在维护对 QQ 用户「{name}」（QQ：{uid}）的长期印象，最多 {user_max_chars()} 字。"
        "只记稳定信息：希望被怎么称呼、身份/学校/职业（本人说的）、喜好与雷点、常玩的梗、说话习惯。"
        "不要记一次性的话题进度、情绪、隐私（住址/电话/证件等），也不要把玩笑、角色扮演或别人代说的话写成此人的身份。"
        "旧印象和一句玩笑矛盾时，保留原来的身份，不要用玩笑覆盖。没有新的稳定信息就原样输出旧印象。"
        "只输出印象本身，分号分隔。\n"
        f"【旧印象】{old or '（无）'}\n【此人最近的消息】\n" + "\n".join(f"- {m}" for m in msgs)
    )


async def _summarize(prompt: str) -> str | None:
    fn = summarize_fn
    if fn is None:
        return None
    try:
        out = await fn(prompt)
    except Exception as exc:
        logger.warning(f"[ai-chat/memory] 摘要失败，保留旧记忆：{exc!r}")
        return None
    out = (out or "").strip()
    return out or None


async def update_topic(key: str, now: float | None = None) -> None:
    if key in _running:
        return
    _running.add(key)
    try:
        now = time.time() if now is None else now
        t = _data["topics"].get(key)
        if not t or not t["pending"]:
            return
        lines = list(t["pending"])
        out = await _summarize(build_topic_prompt(t.get("summary", ""), now - (t.get("updated") or now), lines, now))
        if out is None:
            return
        t["summary"] = scrub_pii(out)[: topic_max_chars()]
        t["updated"] = now
        t["pending"] = t["pending"][len(lines):]
        _save(key)
        logger.info(f"[ai-chat/memory] 已更新话题记忆 {key}（{len(t['summary'])} 字）")
    finally:
        _running.discard(key)


async def update_user(uid: str, now: float | None = None) -> None:
    rk = "u" + uid
    if rk in _running:
        return
    _running.add(rk)
    try:
        u = _data["users"].get(uid)
        if not u or not u["pending"]:
            return
        msgs = list(u["pending"])
        out = await _summarize(build_user_prompt(u.get("name", ""), uid, u.get("profile", ""), msgs))
        if out is None:
            return
        u["profile"] = scrub_pii(out)[: user_max_chars()]
        u["updated"] = time.time() if now is None else now
        u["pending"] = u["pending"][len(msgs):]
        _save(None, uid)
    finally:
        _running.discard(rk)


# ---------------------------------------------------------------- 读取/注入
def topic_summary(key: str, now: float | None = None) -> str:
    if not topic_enabled():
        return ""
    _ensure_loaded()
    t = _data["topics"].get(key)
    if not t or not t.get("summary"):
        return ""
    now = time.time() if now is None else now
    if now - (t.get("updated") or 0) > topic_expire_hours() * 3600:
        t["summary"] = ""
        _save(key)
        return ""
    return t["summary"]


def user_profile(uid) -> str:
    if not user_enabled():
        return ""
    _ensure_loaded()
    return (_data["users"].get(str(uid)) or {}).get("profile", "")


def build_injection(*, key: str, user_id, name: str = "", now: float | None = None) -> str:
    parts = []
    s = topic_summary(key, now)
    if s:
        where = "本群" if key.startswith("g") else "你们私聊"
        parts.append(f"【{where}最近的话题记忆】（谁接话都可以接着聊；对方说「刚才/昨天那个」时先从这里找）\n{s}")
    p = user_profile(user_id)
    if p:
        parts.append(
            f"【你对当前说话人 {name or ''}（QQ：{user_id}）的印象】{p}"
            "（印象只用于称呼和习惯。和明确记住的事实冲突时，以事实为准。）"
        )
    return "\n".join(parts)


def clear(key: str | None = None, user_id=None) -> None:
    _ensure_loaded()
    if key:
        _data["topics"].pop(key, None)
    if user_id is not None:
        _data["users"].pop(str(user_id), None)
    _save(key or None, None if user_id is None else str(user_id))
