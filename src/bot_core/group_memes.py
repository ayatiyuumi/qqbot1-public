"""Compact per-group high-frequency meme/phrase store for AI 旁听 tags.

Passive learning only: count short pure-text phrases, never send messages,
never duplicate repeat_machine. Inject at most a tiny capped list into
ai_chat group context when the user @/to_me triggers a reply.

Persistence: SQLite data/ai_chat.db table group_memes (old data/group_memes.json is
imported once, then renamed *.json.migrated) — phrase + count + last_seen per group,
top-K capped, low-count/old pruned. Not a chat log.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from nonebot.log import logger

from src.bot_core import sqlite_store as _db

# Tunables (compact + low token cost)

DATA_FILE = Path.cwd() / "data" / "group_memes.json"  # legacy JSON, only for one-time import
_DEFAULT_JSON = DATA_FILE

# Only keep short phrases — full sentences are not "梗".
MIN_PHRASE_LEN = 2  # ASCII/latin; single CJK ideographs still allowed
MAX_PHRASE_LEN = 24

# Seen this many times before it can appear as a tag.
MIN_COUNT_FOR_TAG = 3

# Hard caps for disk + inject (token budget).
MAX_STORED_PER_GROUP = 64
MAX_INJECT_PHRASES = 8
MAX_INJECT_CHARS = 280  # ~70–140 Chinese tokens; never dump the DB

# Soft age for prune when over capacity (seconds).
PRUNE_IDLE_SECONDS = 45 * 24 * 3600

# Batch disk writes.
SAVE_EVERY_N = 25

_URL_RE = re.compile(r"(https?://|www\.|\[CQ:)", re.I)
_SPACE_RE = re.compile(r"\s+")

_data: dict = {"v": 1, "groups": {}}
_dirty = 0
_loaded = False


def _db_file() -> Path:
    return _db.db_path_for(DATA_FILE, _DEFAULT_JSON)


def _write_groups(conn, groups: dict) -> None:
    conn.execute("DELETE FROM group_memes")
    rows = []
    for gid, bucket in (groups or {}).items():
        phrases = bucket.get("p") if isinstance(bucket, dict) else None
        if not isinstance(phrases, dict):
            continue
        for phrase, meta in phrases.items():
            if isinstance(meta, dict):
                rows.append((str(gid), str(phrase), int(meta.get("c") or 0), float(meta.get("t") or 0)))
    conn.executemany("INSERT OR REPLACE INTO group_memes(group_id, phrase, count, last_seen) VALUES(?,?,?,?)", rows)


def _import_json(conn, loaded) -> None:
    if isinstance(loaded, dict) and isinstance(loaded.get("groups"), dict):
        _write_groups(conn, loaded["groups"])


def _ensure_loaded() -> None:
    global _loaded, _data
    if _loaded:
        return
    _loaded = True
    try:
        dbf = _db_file()
        _db.import_json_once(dbf, DATA_FILE, "group_memes", _import_json)
        groups: dict = {}
        for r in _db.query(dbf, "SELECT group_id, phrase, count, last_seen FROM group_memes"):
            groups.setdefault(r["group_id"], {"p": {}})["p"][r["phrase"]] = {"c": r["count"], "t": r["last_seen"]}
        _data = {"v": 1, "groups": groups}
    except Exception as exc:
        logger.warning(f"[group_memes] load failed, starting empty: {exc}")


def _save(force: bool = False) -> None:
    global _dirty
    if not force and _dirty < SAVE_EVERY_N:
        return
    try:
        with _db.transaction(_db_file()) as conn:
            _write_groups(conn, _data.get("groups") or {})
    except Exception as exc:
        logger.warning(f"[group_memes] save failed (will retry on next batch): {exc}")
        return
    _dirty = 0


def flush() -> None:
    """Force write if dirty (call on shutdown)."""
    global _dirty
    if _dirty <= 0:
        return
    _dirty = SAVE_EVERY_N  # trip threshold
    _save()


def _group_bucket(group_id: int | str) -> dict:
    _ensure_loaded()
    key = str(int(group_id)) if str(group_id).isdigit() else str(group_id)
    groups = _data.setdefault("groups", {})
    bucket = groups.get(key)
    if not isinstance(bucket, dict):
        bucket = {"p": {}}
        groups[key] = bucket
    phrases = bucket.get("p")
    if not isinstance(phrases, dict):
        bucket["p"] = {}
    return bucket


def _is_cjk_char(ch: str) -> bool:
    """True for a single CJK/Japanese/Korean letter (common one-char memes)."""
    if len(ch) != 1:
        return False
    o = ord(ch)
    return (
        0x4E00 <= o <= 0x9FFF
        or 0x3400 <= o <= 0x4DBF
        or 0x3040 <= o <= 0x30FF
        or 0xAC00 <= o <= 0xD7AF
    )


def normalize_phrase(text: str) -> str | None:
    """Return a learnable short phrase, or None if not suitable."""
    if not text or not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or raw.startswith("/"):
        return None
    if _URL_RE.search(raw):
        return None
    # Drop labeled mentions like @昵称（QQ：123） left by text_with_mentions.
    cleaned = re.sub(r"@[^\s@]{1,40}（QQ：\d+）", " ", raw)
    cleaned = re.sub(r"@\d{5,}", " ", cleaned)
    cleaned = _SPACE_RE.sub("", cleaned)
    if not cleaned:
        return None
    # Skip pure digits / punctuation-only.
    if cleaned.isdigit():
        return None
    if re.fullmatch(r"[\W_]+", cleaned, flags=re.UNICODE):
        return None
    if len(cleaned) > MAX_PHRASE_LEN:
        return None
    # ASCII needs >=2 chars; single CJK meme chars (草/寄/绝) are allowed.
    if len(cleaned) < MIN_PHRASE_LEN and not _is_cjk_char(cleaned):
        return None
    return cleaned


def _prune_bucket(bucket: dict, now: float) -> None:
    phrases = bucket.get("p") or {}
    if not isinstance(phrases, dict) or len(phrases) <= MAX_STORED_PER_GROUP:
        return
    # Drop idle + low-count first, then keep top by count then recency.
    items = []
    for phrase, meta in phrases.items():
        if not isinstance(meta, dict):
            continue
        c = int(meta.get("c") or 0)
        t = float(meta.get("t") or 0)
        items.append((phrase, c, t))
    # Prefer keeping high count; among equals prefer recent; drop very idle low-count.
    def sort_key(item):
        phrase, c, t = item
        idle = now - t
        # Lower score = drop sooner when trimming.
        return (c, t)

    items.sort(key=sort_key, reverse=True)
    kept = {}
    for phrase, c, t in items:
        if len(kept) >= MAX_STORED_PER_GROUP:
            break
        if c < MIN_COUNT_FOR_TAG and (now - t) > PRUNE_IDLE_SECONDS:
            continue
        kept[phrase] = {"c": c, "t": t}
    # If still over (all recent), force top-K.
    if len(kept) > MAX_STORED_PER_GROUP:
        top = sorted(kept.items(), key=lambda kv: (kv[1]["c"], kv[1]["t"]), reverse=True)
        kept = {k: v for k, v in top[:MAX_STORED_PER_GROUP]}
    bucket["p"] = kept


def observe(group_id: int | str, text: str) -> str | None:
    """Count one group message. Returns normalized phrase if counted, else None.

    Quiet / no outbound. Safe to call from the group旁听 handler.
    """
    global _dirty
    phrase = normalize_phrase(text)
    if phrase is None:
        return None
    bucket = _group_bucket(group_id)
    phrases = bucket["p"]
    now = time.time()
    meta = phrases.get(phrase)
    if isinstance(meta, dict):
        meta["c"] = int(meta.get("c") or 0) + 1
        meta["t"] = now
    else:
        phrases[phrase] = {"c": 1, "t": now}
    if len(phrases) > MAX_STORED_PER_GROUP + 16:
        _prune_bucket(bucket, now)
    _dirty += 1
    _save()
    return phrase


def top_phrases(group_id: int | str, *, limit: int | None = None, min_count: int | None = None) -> list[tuple[str, int]]:
    """Return (phrase, count) sorted by count desc, then recency."""
    _ensure_loaded()
    key = str(int(group_id)) if str(group_id).isdigit() else str(group_id)
    bucket = (_data.get("groups") or {}).get(key) or {}
    phrases = bucket.get("p") if isinstance(bucket, dict) else None
    if not isinstance(phrases, dict):
        return []
    min_c = MIN_COUNT_FOR_TAG if min_count is None else min_count
    lim = MAX_INJECT_PHRASES if limit is None else limit
    items = []
    for phrase, meta in phrases.items():
        if not isinstance(meta, dict):
            continue
        c = int(meta.get("c") or 0)
        if c < min_c:
            continue
        t = float(meta.get("t") or 0)
        items.append((phrase, c, t))
    items.sort(key=lambda x: (x[1], x[2]), reverse=True)
    return [(p, c) for p, c, _ in items[:lim]]


def format_tags(group_id: int | str) -> str:
    """Tiny inject line for AI context, or empty string.

    Example: 「本群高频梗：草×12、好耶×5、寄×4」
    Hard-capped by phrase count and character budget.
    """
    pairs = top_phrases(group_id)
    if not pairs:
        return ""
    parts: list[str] = []
    prefix = "本群高频梗："
    used = len(prefix)
    for phrase, count in pairs:
        piece = f"{phrase}×{count}"
        # +1 for Chinese顿号 when joining
        extra = len(piece) + (1 if parts else 0)
        if len(parts) >= MAX_INJECT_PHRASES:
            break
        if used + extra > MAX_INJECT_CHARS:
            break
        parts.append(piece)
        used += extra
    if not parts:
        return ""
    return prefix + "、".join(parts)


def clear_group(group_id: int | str) -> int:
    """Wipe stored phrases for a group. Returns how many phrases removed."""
    global _dirty
    _ensure_loaded()
    key = str(int(group_id)) if str(group_id).isdigit() else str(group_id)
    groups = _data.setdefault("groups", {})
    bucket = groups.pop(key, None)
    if not isinstance(bucket, dict):
        return 0
    n = len(bucket.get("p") or {})
    _dirty = SAVE_EVERY_N
    _save(force=True)
    return n


def reset_for_tests(data: dict | None = None, *, data_file: Path | None = None) -> None:
    """Test helper: replace in-memory state / path."""
    global _data, _dirty, _loaded, DATA_FILE
    if data_file is not None:
        DATA_FILE = data_file
    _data = data if isinstance(data, dict) else {"v": 1, "groups": {}}
    _dirty = 0
    _loaded = True
