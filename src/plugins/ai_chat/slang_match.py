"""网络谐音/热梗：大库 + 按需检索。

库文件可放在 slang.txt 与 slang/*.txt，条目再多也不全量进 prompt。
自然对话时根据用户本条（及短历史）做子串/关键词匹配，最多注入
SLANG_MAX_HITS 条相关释义；未命中则不注入。

条目格式（一行一条，# 开头为注释）：
  - 词A / 词B ≈ 释义……
  - 词A：释义……
左侧用 / 、 ，, 分隔别名；匹配时任一别名落在用户文本里即命中。
可选 pypinyin：若已安装，会对短词做拼音全等辅助（扫≈骚），无则跳过。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from nonebot.log import logger

_PLUGIN_DIR = Path(__file__).resolve().parent
_SLANG_FILE = _PLUGIN_DIR / "slang.txt"
_SLANG_DIR = _PLUGIN_DIR / "slang"

# 缓存：mtime 签名变了才重载
_cache_sig: str | None = None
_cache_entries: list["SlangEntry"] = []
_cache_loaded_at: float = 0.0

_TERM_SPLIT = re.compile(r"[/／、,，|｜]+")
_LINE_SEP = re.compile(r"\s*[≈≒=＝:：]\s*")


@dataclass(frozen=True)
class SlangEntry:
    terms: tuple[str, ...]
    meaning: str
    source: str
    terms_by_len: tuple[str, ...]

    def format_line(self) -> str:
        left = " / ".join(self.terms[:6])
        return f"- {left} ≈ {self.meaning}"


def _iter_slang_files() -> list[Path]:
    files: list[Path] = []
    if _SLANG_FILE.is_file():
        files.append(_SLANG_FILE)
    if _SLANG_DIR.is_dir():
        files.extend(sorted(_SLANG_DIR.glob("*.txt")))
    return files


def _file_sig(files: list[Path]) -> str:
    parts = []
    for f in files:
        try:
            st = f.stat()
            parts.append(f"{f.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{f.name}:missing")
    return "|".join(parts)


def _parse_line(line: str, source: str) -> SlangEntry | None:
    raw = line.strip()
    if not raw or raw.startswith("#"):
        return None
    if raw.startswith("-"):
        raw = raw[1:].strip()
    if not raw:
        return None
    if raw.startswith("【") and "】" in raw and "≈" not in raw and "：" not in raw and ":" not in raw:
        return None
    parts = _LINE_SEP.split(raw, maxsplit=1)
    if len(parts) != 2:
        return None
    left, meaning = parts[0].strip(), parts[1].strip()
    if not left or not meaning:
        return None
    terms: list[str] = []
    for t in _TERM_SPLIT.split(left):
        t = t.strip().strip("「」『』\"'（）()")
        if t and t not in terms:
            terms.append(t)
    if not terms:
        return None
    by_len = tuple(sorted(terms, key=len, reverse=True))
    return SlangEntry(terms=tuple(terms), meaning=meaning, source=source, terms_by_len=by_len)


def _load_entries() -> list[SlangEntry]:
    global _cache_sig, _cache_entries, _cache_loaded_at
    files = _iter_slang_files()
    sig = _file_sig(files)
    if sig == _cache_sig and _cache_entries:
        return _cache_entries
    entries: list[SlangEntry] = []
    seen: set[tuple[str, ...]] = set()
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except Exception as exc:
            logger.warning(f"[ai-chat] 读取梗库 {f.name} 失败：{exc}")
            continue
        for line in text.splitlines():
            ent = _parse_line(line, f.name)
            if ent is None:
                continue
            key = tuple(sorted(t.lower() for t in ent.terms))
            if key in seen:
                continue
            seen.add(key)
            entries.append(ent)
    _cache_sig = sig
    _cache_entries = entries
    _cache_loaded_at = time.time()
    logger.info(f"[ai-chat] 梗库已加载 {len(entries)} 条（{len(files)} 个文件）")
    return entries


def _normalize(text: str) -> str:
    return (
        text.replace(" ", "")
        .replace("\u3000", "")
        .replace("\n", "")
        .replace("\r", "")
        .lower()
    )


def _pinyin_key(s: str) -> str | None:
    try:
        from pypinyin import lazy_pinyin, Style  # type: ignore
    except Exception:
        return None
    if not s or len(s) > 12:
        return None
    if not any("\u4e00" <= c <= "\u9fff" for c in s):
        return None
    return "".join(lazy_pinyin(s, style=Style.NORMAL))


def _build_query_blob(user_text: str, context: str = "") -> tuple[str, str]:
    ctx = (context or "")[-200:]
    blob = _normalize(f"{user_text}\n{ctx}")
    return blob, _normalize(user_text)


def _pinyin_windows(src: str) -> set[str]:
    """取相邻二到四字的拼音。未安装拼音库时保留文字匹配。"""
    pinyin_windows: set[str] = set()
    try:
        from pypinyin import lazy_pinyin, Style  # type: ignore

        chars = [c for c in src if ("\u4e00" <= c <= "\u9fff") or c.isascii()]
        joined = "".join(chars)
        for n in (2, 3, 4):
            for i in range(0, max(0, len(joined) - n + 1)):
                w = joined[i : i + n]
                if any("\u4e00" <= c <= "\u9fff" for c in w):
                    pinyin_windows.add("".join(lazy_pinyin(w, style=Style.NORMAL)))
    except Exception:
        pinyin_windows = set()
    return pinyin_windows


def _term_score(term: str, primary: str, blob: str, windows: set[str]) -> int:
    """原句优先于上下文，同音仅作补充。单个字命中的分数减 30。"""
    size = len(term)
    if not size:
        return 0
    if term in primary:
        score = 100 + size * 10
    elif term in blob:
        score = 40 + size * 5
    elif windows and size >= 2 and _pinyin_key(term) in windows:
        score = 55 + size * 3
    else:
        return 0
    return score - 30 if size == 1 else score


def _distinct_entries(scored: list[tuple[int, int, SlangEntry]], limit: int) -> list[SlangEntry]:
    """按分数、词长稳定排序。释义相同或长别名重复时只保留第一条。"""
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out: list[SlangEntry] = []
    seen_meaning: set[str] = set()
    seen_terms: set[str] = set()
    for _, __, ent in scored:
        mk = "".join(ent.meaning.split())[:32]
        # 任一较长别名已出过则跳过，避免 slang.txt 与主题文件重复
        overlap = any(t.lower() in seen_terms for t in ent.terms if len(t) >= 2)
        if mk in seen_meaning or overlap:
            continue
        seen_meaning.add(mk)
        for t in ent.terms:
            if len(t) >= 2:
                seen_terms.add(t.lower())
        out.append(ent)
        if len(out) >= limit:
            break
    return out


def match_slang(
    user_text: str,
    *,
    context: str = "",
    max_hits: int = 6,
) -> list[SlangEntry]:
    """按用户文本（+短上下文）检索相关梗，最多 max_hits 条。"""
    if not user_text or not user_text.strip():
        return []
    max_hits = max(1, min(int(max_hits), 12))
    entries = _load_entries()
    if not entries:
        return []
    blob, primary = _build_query_blob(user_text, context)
    if not blob:
        return []

    windows = _pinyin_windows(primary or blob)
    scored: list[tuple[int, int, SlangEntry]] = []
    for entry in entries:
        best = best_len = 0
        for alias in entry.terms_by_len:
            term = alias.lower()
            score = _term_score(term, primary, blob, windows)
            if score > best:
                best, best_len = score, len(term)
        if best:
            scored.append((best, best_len, entry))
    return _distinct_entries(scored, max_hits)


def format_slang_inject(entries: list[SlangEntry]) -> str:
    if not entries:
        return ""
    lines = ["【本轮相关梗】（仅供理解本条，按梗义接，别逐条报菜名）"]
    lines.extend(e.format_line() for e in entries)
    return "\n".join(lines)


def load_slang_for_query(
    user_text: str,
    *,
    context: str = "",
    max_hits: int = 6,
) -> str:
    """供 handlers 调用：返回本轮应注入的短文本，未命中返回空串。"""
    return format_slang_inject(match_slang(user_text, context=context, max_hits=max_hits))


def slang_stats() -> dict:
    entries = _load_entries()
    files = _iter_slang_files()
    return {
        "files": [f.name for f in files],
        "entries": len(entries),
        "loaded_at": _cache_loaded_at,
    }
