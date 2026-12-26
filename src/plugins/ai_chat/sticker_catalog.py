"""表情的稳定短名、图上文字和语义描述。聊天目录、选图工具和向量索引共享。"""

import re

_PUNCT_RE = re.compile(r"[\s\"'「」『』“”《》【】\[\]()（）…。，、！？!?·\-]+")
_GENERIC_NAME_TAGS = {"搞笑", "表情", "聊天", "随便", "图片"}


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split()).strip()
    return text[:limit] if len(text) > limit else text


def _strip_punct(value: object) -> str:
    return _PUNCT_RE.sub("", str(value or ""))


def _derive_short_name(item: dict) -> str:
    """稳定短名：手写 name > 图上文字 > 非泛标签 > 画面 > 场景。"""
    explicit = _clip(item.get("name"), 8)
    if explicit:
        return explicit
    ocr = _clip(_strip_punct(item.get("text")), 8)
    if ocr:
        return ocr
    for tag in item.get("tags") or []:
        label = _clip(tag, 8)
        if label and label not in _GENERIC_NAME_TAGS:
            return label
    caption = _clip(item.get("caption"), 8)
    if caption:
        return caption
    scene = _clip(item.get("scene"), 8)
    return scene or "表情"


def _unique_names(items: list[dict]) -> list[tuple[str, dict]]:
    used: set[str] = set()
    named: list[tuple[str, dict]] = []
    for item in items:
        base = _derive_short_name(item) or "表情"
        name = base
        n = 2
        while name in used:
            name = f"{base}{n}"
            n += 1
        used.add(name)
        named.append((name, item))
    return named


def _catalog_line(name: str, item: dict) -> str:
    """目录给模型看的是配文，不是画面。图上已有的字单独标出，避免正文再念一遍。"""
    stance = _clip(item.get("scene") or item.get("caption"), 28)
    ocr = _clip(item.get("text"), 16)
    if ocr and ocr != name:
        desc = f"{stance}（图上已有：{ocr}）" if stance else f"图上已有：{ocr}"
    else:
        desc = stance or "随口接一句"
    return f"· {name}：{desc}"


def _sticker_doc(item: dict) -> str:
    """整段文档：画面 + 图上文字 + 适用场景 + 标签。仅用于「有没有可检索字段」。"""
    return " ".join(
        part for part in (_ocr_doc(item), _semantic_doc(item)) if part
    )


def _ocr_doc(item: dict) -> str:
    return str(item.get("text") or "").strip()


def _semantic_doc(item: dict, name: str = "") -> str:
    tags = item.get("tags") or []
    tag_s = " ".join(t for t in tags if isinstance(t, str))
    return " ".join(
        part for part in (
            name,
            str(item.get("caption") or "").strip(),
            str(item.get("scene") or "").strip(),
            tag_s,
        )
        if part
    )


def sticker_fit_brief(item: dict) -> str:
    """给微调说法看的配文。先口气，再图上已有的字，画面只用来认图。"""
    stance = str(item.get("scene") or item.get("caption") or "").strip()
    parts = [f"配文：{stance or '随口接一句'}"]
    ocr = str(item.get("text") or "").strip()
    if ocr:
        parts.append(f"图上已经写着，正文不要再念：{ocr}")
    caption = str(item.get("caption") or "").strip()
    if caption and caption != stance:
        parts.append(f"画面：{caption}")
    return "\n".join(parts)


def format_sticker_annotation(item: dict) -> str:
    name = _derive_short_name(item)
    tags = item.get("tags") or []
    tag_s = "、".join(str(t) for t in tags if str(t).strip()) or "（无）"
    status = "已禁用" if item.get("disabled") else "可发送"
    sid = str(item.get("id") or "")
    return (
        f"短名：{name}\n"
        f"配文：{item.get('scene') or '（无）'}\n"
        f"图上文字：{item.get('text') or '（无）'}\n"
        f"画面：{item.get('caption') or '（无）'}\n"
        f"标签：{tag_s}\n"
        f"状态：{status}\n"
        f"id：{sid[:12]}{'…' if len(sid) > 12 else ''}"
    )


def tag_hint(items: list[dict]) -> str:
    """从图库标签里抽一小撮，给模型当选词参考。"""
    seen: list[str] = []
    found: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        for tag in item.get("tags") or []:
            label = str(tag).strip()
            if not label or label in found:
                continue
            found.add(label)
            seen.append(label[:12])
            if len(seen) >= 24:
                break
        if len(seen) >= 24:
            break
    if not seen:
        return ""
    return "图库里常见的气氛标签（按需选用，不必原样照抄）：" + "、".join(seen)


def catalog_block(ready: list[dict], limit: int) -> str:
    """先按全库分配短名，再按是否有图上文字、创建时间和编号排列。"""
    if not ready or limit <= 0:
        return ""
    named = _unique_names(ready)

    def rank(item: dict) -> tuple:
        # 不要用 last_used_at。发出去就改这个时间，目录顺序一变，
        # 整段频道规则就对不上前缀缓存。使用记录仍单独落库。
        ocr = 1 if str(item.get("text") or "").strip() else 0
        created = str(item.get("created_at") or "")
        sid = str(item.get("id") or "")
        return (ocr, created, sid)

    chosen = sorted(named, key=lambda pair: rank(pair[1]), reverse=True)[:limit]
    lines = [_catalog_line(name, item) for name, item in chosen]
    head = (
        "图库短名目录（冒号后面是配这张图时正文该有的口气。"
        "括号里是图上已经写着的字，正文不必再念。"
        "检索词写气氛或这句口气；只有对方点名要某一张时才写短名，而且必须完全一致）："
    )
    if len(ready) > limit:
        head = f"{head}共 {len(ready)} 张，这里只列部分。"
    return head + "\n" + "\n".join(lines)


def tool_catalog(ready: list[dict]) -> list[dict[str, str]]:
    """给选图工具的目录只包含编号、短名、描述和标签。"""
    return [
        {
            "id": str(item["id"]),
            "name": _clip(name, 28),
            "description": _clip(sticker_fit_brief(item), 150),
            "tags": _clip(" ".join(tag for tag in (item.get("tags") or []) if isinstance(tag, str)), 72),
        }
        for name, item in _unique_names([item for item in ready if item.get("id")])
    ]
