# -*- coding: utf-8 -*-
"""被骂时的高优先级回击拦截：命中辱骂触发词则直接回一句，不走大模型。

群聊需 @/to_me；私聊本身即对 bot。默认只用 mild 句库；AI_CHAT_ZUAN_POOL=all
才启用 violent / unspecified。触发词可配，短拉丁词（如 sb）按词边界匹配。
"""

from __future__ import annotations

import json
import random
import re
import time
import unicodedata
from pathlib import Path

from nonebot import get_driver, on_message
from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import EventToMe
from nonebot.rule import Rule

from src.command_access import starts_command
from . import config

# 比自然聊天(20)靠前，比旁听(1)和多数斜杠命令(5)靠后，避免抢走 /think 等命令。
_PRIORITY = 15

# 参考 fuckyou DEFAULT_TRIGGER_WORDS 与 zuanDictionary BANNED_WORD，去掉易误伤短词。
# 短拉丁词走词边界；中文短语走子串。不包含裸「滚/gun/爬/kkp/D区/口区」。
_DEFAULT_TRIGGERS: tuple[str, ...] = (
    "傻逼",
    "傻逼玩意",
    "傻B",
    "傻b",
    "煞笔",
    "啥比",
    "杀币",
    "鲨臂",
    "shabi",
    "sb",
    "你妈逼",
    "日你妈",
    "草你妈",
    "操你妈",
    "cnm",
    "nmsl",
    "nmbiss",
    "我是你爹",
    "憨批",
    "废物",
    "死妈",
    "崽种",
    "没用东西",
    "弱智",
    "给爷爬",
    "杂种爬",
    "爪巴",
    "rbq",
    "脑残",
    "智障",
    "去死",
    "你麻痹",
    "你妈的",
    "妈了个逼",
)

_cache_path: Path | None = None
_cache_mtime: float | None = None
_cache_mild: list[str] = []
_cache_all: list[str] = []
_cache_loaded_at: float = 0.0


def _project_root() -> Path:
    # src/plugins/ai_chat/zuan_comeback.py -> 项目根
    return Path(__file__).resolve().parents[3]


def replies_path() -> Path:
    custom = config._env_setting("AI_CHAT_ZUAN_REPLIES_PATH", "")
    if custom:
        return Path(custom)
    return _project_root() / "data" / "ai_chat" / "zuan_replies.json"


def enabled() -> bool:
    raw = config._env_setting("AI_CHAT_ZUAN_COMEBACK", "1").strip().lower()
    return raw not in {"0", "false", "off", "no", "否"}


def pool_mode() -> str:
    raw = config._env_setting("AI_CHAT_ZUAN_POOL", "mild").strip().lower()
    if raw in {"all", "full", "violent", "max"}:
        return "all"
    return "mild"


def extra_triggers() -> tuple[str, ...]:
    raw = config._env_setting("AI_CHAT_ZUAN_EXTRA_TRIGGERS", "")
    if not raw:
        return ()
    parts = re.split(r"[,，|｜]+", raw)
    return tuple(p.strip() for p in parts if p.strip())


def all_triggers() -> tuple[str, ...]:
    # 保序去重
    seen: set[str] = set()
    out: list[str] = []
    for w in (*_DEFAULT_TRIGGERS, *extra_triggers()):
        key = w.casefold() if all(ord(c) < 128 for c in w) else w
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
    return tuple(out)


def normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("\u3000", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_latin_word(word: str) -> bool:
    return bool(word) and all(ord(c) < 128 for c in word) and re.fullmatch(r"[A-Za-z0-9]+", word) is not None


def _latin_boundary_re(word: str) -> re.Pattern[str]:
    # 避免 sb 命中 asb / sbx / usb 等；允许两侧是空白、标点或串首尾。
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", re.I)


def looks_like_insult(text: str, triggers: tuple[str, ...] | None = None) -> bool:
    """是否命中辱骂触发词。短拉丁词按边界；中文短语按子串。"""
    raw = normalize_text(text)
    if not raw:
        return False
    folded = raw.casefold()
    words = triggers if triggers is not None else all_triggers()
    for w in words:
        if not w:
            continue
        if _is_latin_word(w):
            if _latin_boundary_re(w).search(raw):
                return True
            continue
        # 中文 / 混合：原样子串或 casefold 子串
        if w in raw or w.casefold() in folded:
            return True
    return False


def _load_corpus(force: bool = False) -> tuple[list[str], list[str]]:
    global _cache_path, _cache_mtime, _cache_mild, _cache_all, _cache_loaded_at
    path = replies_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        logger.warning("[ai-chat][zuan] 找不到回击句库：{}", path)
        _cache_mild, _cache_all = [], []
        _cache_path, _cache_mtime = path, None
        return _cache_mild, _cache_all

    if (
        not force
        and _cache_path == path
        and _cache_mtime == mtime
        and (_cache_mild or _cache_all)
    ):
        return _cache_mild, _cache_all

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("[ai-chat][zuan] 读取句库失败：{} ({})", path, exc)
        return _cache_mild, _cache_all

    items = data.get("items") if isinstance(data, dict) else data
    mild: list[str] = []
    all_pool: list[str] = []
    if isinstance(items, list):
        for it in items:
            if isinstance(it, str):
                text = it.strip()
                if text:
                    mild.append(text)
                    all_pool.append(text)
                continue
            if not isinstance(it, dict):
                continue
            text = str(it.get("text") or "").strip()
            if not text:
                continue
            inten = str(it.get("intensity") or "mild").strip().lower()
            all_pool.append(text)
            if inten == "mild":
                mild.append(text)
    _cache_path = path
    _cache_mtime = mtime
    _cache_mild = mild
    _cache_all = all_pool
    _cache_loaded_at = time.time()
    logger.info(
        "[ai-chat][zuan] 句库已加载 mild={} all={} path={}",
        len(mild),
        len(all_pool),
        path,
    )
    return mild, all_pool


def pick_reply(mode: str | None = None) -> str | None:
    mild, all_pool = _load_corpus()
    use_all = (mode or pool_mode()) == "all"
    pool = all_pool if use_all else mild
    if not pool:
        # mild 空时兜底 all，避免配置失误完全哑火
        pool = all_pool or mild
    if not pool:
        return None
    return random.choice(pool)


def _command_starts() -> set[str]:
    try:
        return set(get_driver().config.command_start or {"/"})
    except Exception:
        return {"/"}


def _is_slash_command(event: MessageEvent) -> bool:
    text = (event.get_plaintext() or "").lstrip()
    return bool(text) and starts_command(text, _command_starts(), ignore_empty=True)


def _is_own_message(event: MessageEvent) -> bool:
    return event.user_id == event.self_id


def _plain_for_match(event: MessageEvent) -> str:
    # get_plaintext 通常已去掉 @ 段；再压空白。
    return normalize_text(event.get_plaintext() or "")


def _should_comeback(event: MessageEvent, to_me: bool = EventToMe()) -> bool:
    if not enabled():
        return False
    if _is_own_message(event):
        return False
    if _is_slash_command(event):
        return False
    if not to_me:
        return False
    text = _plain_for_match(event)
    if not text:
        return False
    return looks_like_insult(text)


zuan_comeback = on_message(rule=Rule(_should_comeback), priority=_PRIORITY, block=True)


@zuan_comeback.handle()
async def handle_zuan_comeback(bot: Bot, event: MessageEvent, matcher: Matcher) -> None:
    # 再读一次开关；句库异常时空库用 skip 放行给自然聊天，避免 block 哑火。
    if not enabled():
        await matcher.skip()
    reply = pick_reply()
    if not reply:
        logger.warning("[ai-chat][zuan] 句库为空，放行给后续聊天")
        await matcher.skip()
    logger.info(
        "[ai-chat][zuan] 拦截回击 user={} group={} pool={} chars={}",
        getattr(event, "user_id", None),
        getattr(event, "group_id", None),
        pool_mode(),
        len(reply),
    )
    await matcher.finish(reply)


__all__ = [
    "all_triggers",
    "enabled",
    "handle_zuan_comeback",
    "looks_like_insult",
    "pick_reply",
    "pool_mode",
    "replies_path",
    "zuan_comeback",
]
