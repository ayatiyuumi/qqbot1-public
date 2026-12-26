"""从已确认可用的表情中选图。点名和唯一文字命中优先，其余候选按相关性排序。"""

import math
import random
import re
from collections import Counter

from nonebot.log import logger

from .sticker_catalog import _ocr_doc, _semantic_doc, _strip_punct, _unique_names

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9_]+")
_QUOTED_RE = re.compile(r"[「『“\"'《]([^」』”\"'》]{1,40})[」』”\"'》]")


def tokenize(text: str) -> list[str]:
    """轻量分词：汉字单字与相邻二字组、拉丁词。"""
    if not text:
        return []
    text = text.strip().lower()
    parts = _TOKEN_RE.findall(text)
    tokens: list[str] = []
    chars: list[str] = []
    for p in parts:
        if len(p) == 1 and "\u4e00" <= p <= "\u9fff":
            chars.append(p)
            tokens.append(p)
        else:
            if len(chars) >= 2:
                for i in range(len(chars) - 1):
                    tokens.append(chars[i] + chars[i + 1])
            chars = []
            tokens.append(p)
    if len(chars) >= 2:
        for i in range(len(chars) - 1):
            tokens.append(chars[i] + chars[i + 1])
    return tokens


def _bm25_scores(
    query: str,
    documents: list[str],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    """标准 BM25；documents 与返回分数一一对应。"""
    q_tokens = tokenize(query)
    if not q_tokens or not documents:
        return [0.0] * len(documents)

    docs_tokens = [tokenize(d) for d in documents]
    N = len(docs_tokens)
    avgdl = sum(len(t) for t in docs_tokens) / max(N, 1)
    df: Counter[str] = Counter()
    for toks in docs_tokens:
        for t in set(toks):
            df[t] += 1

    scores: list[float] = []
    q_tf = Counter(q_tokens)
    for toks in docs_tokens:
        tf = Counter(toks)
        dl = len(toks) or 1
        score = 0.0
        for term, qf in q_tf.items():
            n_qi = df.get(term, 0)
            if n_qi == 0:
                continue
            idf = math.log(1 + (N - n_qi + 0.5) / (n_qi + 0.5))
            f = tf.get(term, 0)
            denom = f + k1 * (1 - b + b * dl / avgdl)
            score += idf * (f * (k1 + 1) / denom) * (1 + 0.1 * qf)
        scores.append(score)
    return scores


def quoted_span(text: str) -> str | None:
    """取出「」『』等引号里的短语，给 OCR 通道当检索词。"""
    match = _QUOTED_RE.search(text or "")
    if match is None:
        return None
    span = " ".join(match.group(1).split()).strip()
    return span[:40] if span else None


def _normalize_key(value: object) -> str:
    return _strip_punct(value).casefold()


def _bare_query(query: str) -> str:
    text = " ".join((query or "").split()).strip()
    if not text:
        return ""
    quoted = quoted_span(text)
    if quoted:
        return quoted
    stripped = text.strip("「」『』“”\"'《》")
    return stripped or text


def _lookup_by_name(query: str, named: list[tuple[str, dict]]) -> dict | None:
    q = _normalize_key(query)
    if not q:
        return None
    exact = [item for name, item in named if _normalize_key(name) == q]
    if exact:
        return exact[0]
    if len(q) < 2:
        return None
    hits = [
        item
        for name, item in named
        if (key := _normalize_key(name)) and len(key) >= 2 and (key in q or q in key)
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def _lookup_by_ocr(query: str, items: list[dict]) -> dict | None:
    q = _normalize_key(query)
    if len(q) < 2:
        return None
    hits = []
    for item in items:
        ocr = _normalize_key(item.get("text"))
        if ocr and (q == ocr or q in ocr or ocr in q):
            hits.append(item)
    if len(hits) == 1:
        return hits[0]
    return None


def _query_has_ocr_anchor(query: str, items: list[dict]) -> bool:
    q = _normalize_key(query)
    if len(q) < 2:
        return False
    for item in items:
        ocr = _normalize_key(item.get("text"))
        if ocr and (q in ocr or ocr in q):
            return True
    return False


def _channel_weights(query: str, items: list[dict]) -> tuple[float, float]:
    """(OCR 权重, 语义权重)。点了图上文字就抬 OCR，气氛词抬画面/场景。"""
    if quoted_span(query) or _query_has_ocr_anchor(query, items):
        return 2.2, 0.55
    return 0.45, 1.5


def _rank(
    reply: str, query: str, named: list[tuple[str, dict]],
    embed_scores: dict[str, float] | None, embed_weight: float,
) -> list[tuple[float, dict]]:
    """图上文字和语义分别计算 BM25，向量分数只提供非负加分。"""
    ocr_docs = [_ocr_doc(item) for _, item in named]
    sem_docs = [_semantic_doc(item, name) for name, item in named]
    ocr_scores = _bm25_scores(query, ocr_docs)
    sem_scores = _bm25_scores(query, sem_docs)
    w_ocr, w_sem = _channel_weights(reply, [item for _, item in named])
    w_emb = embed_weight if embed_scores else 0.0
    scored: list[tuple[float, dict]] = []
    for ocr, sem, (_, item) in zip(ocr_scores, sem_scores, named):
        cosine = float((embed_scores or {}).get(str(item.get("id") or ""), 0.0) or 0.0)
        score = w_ocr * ocr + w_sem * sem + w_emb * max(cosine, 0.0)
        scored.append((score, item))
    # 同分保持原顺序，和以前「先出现的更高」一致。
    return sorted(scored, key=lambda pair: pair[0], reverse=True)


def select_sticker(
    reply: str, all_ready: list[dict], recent_ids: list[str], *,
    min_score: float, embed_weight: float, band: float, top_n: int,
    fallback_any: bool = False,
    embed_scores: dict[str, float] | None = None,
    rotate: bool = False,
    rng: random.Random | None = None,
) -> dict | None:
    """点名 → 唯一 OCR 命中 → 分通道打分。rotate 时只在接近最高分的几张里抽一张。"""
    if not all_ready:
        return None
    named_all = _unique_names(all_ready)
    query = _bare_query(reply)
    by_name = _lookup_by_name(query, named_all)
    if by_name is not None:
        return by_name
    by_ocr = _lookup_by_ocr(query, all_ready)
    if by_ocr is not None:
        return by_ocr

    named = [
        pair for pair in named_all if pair[1].get("id") not in recent_ids
    ] or named_all
    ranked = _rank(reply, query, named, embed_scores, embed_weight)
    above = [(score, item) for score, item in ranked if score > min_score]
    if not above:
        if fallback_any and ranked:
            # 没有过门槛时仍发当前检索里分数最高的一张，避免永远甩库里第一张。
            return ranked[0][1]
        return None
    if not rotate or len(above) == 1:
        return above[0][1]
    best = above[0][0]
    if not 0 < band <= 1:
        band = 0.72
    top_n = max(1, top_n)
    pool = [item for score, item in above if score >= best * band][:top_n]
    if len(pool) == 1:
        return pool[0]
    picked = (rng or random).choice(pool)
    logger.info(
        f"[ai-chat/sticker] 在 {len(pool)} 张相近表情里轮换，选中 {str(picked.get('id') or '')[:8]}"
    )
    return picked
