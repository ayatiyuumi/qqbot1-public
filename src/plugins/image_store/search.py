"""图库文字检索与向量检索的合并。只按当前会话与保存人返回记录。"""

from nonebot.log import logger

from . import embeddings, storage


def fuse_ranks(records: list[dict], text_matches: list[dict], vector_hits: list) -> list[dict]:
    """用倒数名次相加，避免把单位不同的文字分数和向量相似度直接相加。"""
    visible = {rec["id"]: rec for rec in records}
    scores: dict[str, float] = {}
    for ranking in ([rec["id"] for rec in text_matches], [item_id for item_id, _ in vector_hits]):
        for rank, item_id in enumerate(ranking, 1):
            if item_id in visible:
                scores[item_id] = scores.get(item_id, 0) + 1 / (60 + rank)
    return [visible[item_id] for item_id in sorted(scores, key=scores.__getitem__, reverse=True)]


async def semantic_matches(
    scope: str, tokens: list[str], *, only_mine: bool, user_id: str,
) -> tuple[list[dict], str]:
    """向量查询失败时退回文字结果。等待结束后再按最新索引核对权限和记录。"""
    owner = user_id if only_mine else None
    vector_hits = None
    note = ""
    try:
        if embeddings.configured() and await embeddings.count(scope):
            vector_hits = await embeddings.search(scope, " ".join(tokens), owner=owner)
    except Exception as exc:
        logger.warning(f"[image-store] 向量检索失败，回退文字搜索：{type(exc).__name__}")
        note = "\n向量检索暂不可用，已显示文字匹配结果。"

    matches = storage._search_semantic(tokens, scope, only_mine=only_mine, user_id=user_id)
    if vector_hits is not None:
        visible = storage._records_in_scope(scope, only_mine, user_id)
        matches = fuse_ranks(visible, matches, vector_hits)
    return matches, note
