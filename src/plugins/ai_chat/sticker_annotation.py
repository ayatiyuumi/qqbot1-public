"""表情判定、图片标注、旧配文识别和人工改标字段解析。写入由图库入口统一负责。"""

from __future__ import annotations

import json
import re
from typing import Any

from nonebot.log import logger

from . import config, vision
from .sticker_catalog import _clip


def _tag_list(value: object) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[,，、/|\s]+", value)
    elif isinstance(value, list):
        parts = [str(item) for item in value]
    else:
        parts = []
    tags: list[str] = []
    for part in parts:
        tag = " ".join(part.split()).strip()
        if tag and tag not in tags:
            tags.append(tag[:12])
        if len(tags) >= 8:
            break
    return tags


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    """从模型输出里取出第一个 JSON 对象；失败返回 None。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _annotation_tags(data: dict, caption: str, ocr: str) -> list[str]:
    """先保留模型标签，用画面关键词和 OCR 文字补齐，最多八个。"""
    tags = _tag_list(data.get("tags") or data.get("标签"))
    if caption and caption not in tags and len(tags) < 8:
        # 画面关键词进标签，方便 BM25 对上「猫」「身份证」这类具体检索
        for piece in re.split(r"[，,、\s]+", caption):
            piece = piece.strip()
            if 1 < len(piece) <= 12 and piece not in tags:
                tags.append(piece)
            if len(tags) >= 8:
                break
    if ocr:
        for piece in re.split(r"[，,、\s]+", ocr):
            piece = piece.strip()
            if piece and piece not in tags and len(tags) < 8:
                tags.append(piece[:12])
    return tags[:8]


def _legacy_annotation(raw: str) -> tuple[str, list[str], str, str]:
    """旧版使用“场景|标签”或带冒号的文字。"""
    text = " ".join((raw or "").split()).strip()
    if not text:
        return "聊天表情", [], "", ""
    tags: list[str] = []
    scene = text
    if "|" in text:
        left, right = text.split("|", 1)
        scene = left.strip() or "聊天表情"
        tags = _tag_list(right)
    elif "：" in text[:20] or ":" in text[:20]:
        for sep in ("：", ":"):
            if sep in text:
                scene = text.split(sep, 1)[-1].strip() or scene
                break
    scene = _clip(scene, 120) or "聊天表情"
    return scene, tags[:8], "", ""


def _parse_annotation(raw: str) -> tuple[str, list[str], str, str]:
    """解析 VLM 输出为 (scene, tags, caption, text)。兼容 JSON 与旧「场景|标签」。"""
    data = _extract_json_object(raw)
    if not data:
        return _legacy_annotation(raw)
    caption = _clip(data.get("caption") or data.get("画面") or data.get("内容"), 80)
    ocr = _clip(data.get("text") or data.get("文字") or data.get("ocr"), 80)
    scene = _clip(
        data.get("scene") or data.get("场景") or data.get("适用场景"),
        120,
    )
    tags = _annotation_tags(data, caption, ocr)
    return scene or caption or "聊天表情", tags, caption, ocr


_STICKER_GATE_PROMPT = (
    "判断这张图能不能收进聊天表情包库。标准要严，拿不准就判否。"
    "只有适合在即时聊天里当「表情包」甩出去的图才算："
    "单张、主体是表情或反应或短梗、字很少或没有，看起来像自定义表情或斗图，"
    "例如卡通反应图、配短句的梗图、夸张的表情截图。"
    "以下都不是表情包，必须判否："
    "完整漫画分镜、多格或长篇连环画、带大段对白气泡的插画、完整画作、同人插图、海报、壁纸；"
    "真人照片、自拍、合影、证件照、新闻截图、选举或投票海报、"
    "候选人、选票、宣传单、通知、公文、聊天记录、风景、食物、商品、"
    "游戏或网页界面、文档表格、地图、没有表情用途的普通截图和实拍。"
    "宁可漏收，也不要把漫画页或插画收进来。"
    "必须只输出一个 JSON 对象，不要其它说明："
    '{"sticker":false,"reason":"不超过16字"}'
    "sticker 只能是 true 或 false。"
)

_STICKER_VISION_PROMPT = (
    "这张图已经确认是聊天表情包。先看图，再推断用途。只根据画面里真实可见的内容，"
    "不要脑补电影角色、明星或梗名；看不清的字段留空字符串。"
    "必须只输出一个 JSON 对象，不要其它说明，字段为："
    '{"caption":"画面里有谁、在做什么，一句中文，只为认图","text":"图上全部可见文字，没有则空字符串",'
    '"scene":"配这张图时正文该有的口气，一句口语","tags":["用来检索的气氛短词","最多8个"]}'
    "scene 写成发图者能直接说出口的一句短口语，只表达画面和文字支持的情绪、态度或动作。"
    "不要写「适合在…时」「用于…」，也不要虚构前因后果、关系或对方做过的事。"
    "先区分疑惑、发呆、期待、赞同、害羞、委屈、开心、不满等；半眯眼、盯人、微笑本身不等于嘲讽。"
    "没有明显依据时，用中性接话，不要套用「我就静静看着你装」「懒得理你」「别自作多情」等攻击性配文。"
    "哭泣不自动算笑哭，拒绝不自动算生气，点赞不自动算敷衍；有图上文字时优先尊重原话含义。"
    "tags 优先写情绪和互动意图，例如「疑惑」「求解释」「等下文」「认可」「求安慰」「熟人玩闹」。"
    "粗口、羞辱、挑衅、暧昧或性暗示要如实标出，不要只写「开心」「可爱」掩盖口气。"
    "最多8个短标签，可以补1至2个可辨认主体或动作；不要用「表情包」「二次元」凑数。"
    "text 要尽量按原样抄写，含错别字和空格；不要把用途写进 text。"
    "例如：{\"caption\":\"灰猫歪头睁圆眼睛\",\"text\":\"\","
    "\"scene\":\"嗯？怎么回事\",\"tags\":[\"疑惑\",\"求解释\",\"歪头\",\"猫猫\"]}。"
    "例如：{\"caption\":\"女孩闭眼微笑竖大拇指\",\"text\":\"\","
    "\"scene\":\"可以啊，给你个赞\",\"tags\":[\"认可\",\"夸奖\",\"点赞\"]}"
)


_COMIC_STYLE_RE = re.compile(r"(漫画分镜|多格漫画|连环画|对白气泡|完整插画)")
_COMIC_HINT_RE = re.compile(r"(漫画|分镜|插画|对白)")


def _not_sticker_style_reason(
    *,
    ocr: str = "",
    tags: list[str] | None = None,
    caption: str = "",
    scene: str = "",
) -> str:
    """视觉模型放行后的硬规则：长对白漫画页、完整插画不入库。"""
    body = (ocr or "").strip()
    hay = "".join(str(t) for t in (tags or [])) + (caption or "") + (scene or "")
    if _COMIC_STYLE_RE.search(hay):
        return "漫画分镜或完整插画"
    if len(body) >= 60 and _COMIC_HINT_RE.search(hay):
        return "长对白插画"
    return ""


def _sticker_verdict(raw: str) -> bool | None:
    """true / false；没有明确字段时返回 None，调用方重试，不据此删图。"""
    data = _extract_json_object(raw)
    if not isinstance(data, dict) or "sticker" not in data:
        return None
    flag = data["sticker"]
    if isinstance(flag, bool):
        return flag
    if isinstance(flag, str):
        return {"true": True, "false": False}.get(flag.strip().lower())
    return None


def _gate_reason(raw: str) -> str:
    data = _extract_json_object(raw)
    if not isinstance(data, dict):
        return ""
    return _clip(data.get("reason") or data.get("原因"), 40)


def _annotation_blank(scene: str, tags: list[str], caption: str, ocr: str) -> bool:
    return scene == "聊天表情" and not tags and not caption and not ocr


async def _annotate_bytes(data: bytes) -> tuple[str, list[str], str, str]:
    if not getattr(config, "VISION_ENABLED", True):
        return "聊天表情", [], "", ""
    try:
        data2, mime = await vision.preprocess_image(data)
        raw = await vision.describe_bytes(data2, mime, prompt=_STICKER_VISION_PROMPT)
        return _parse_annotation(raw)
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 场景标注失败：{exc}")
        return "聊天表情", [], "", ""


async def _judge_sticker(data: bytes) -> tuple[bool | None, str]:
    """入库前的严格判断。(True/False/None, 理由)。None 表示这次没判断成，先留着重试。"""
    if not getattr(config, "VISION_ENABLED", True):
        return None, ""
    try:
        data2, mime = await vision.preprocess_image(data)
        raw = await vision.describe_bytes(data2, mime, prompt=_STICKER_GATE_PROMPT)
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 表情包判断失败：{exc}")
        return None, ""
    return _sticker_verdict(raw), _gate_reason(raw)


def _apply_annotation(
    item: dict,
    scene: str,
    tags: list[str],
    caption: str,
    ocr: str,
    *,
    force_caption: bool,
) -> None:
    item["scene"] = scene
    item["tags"] = tags
    if caption or force_caption:
        item["caption"] = caption or scene
    if ocr or force_caption:
        item["text"] = ocr
    if str(scene or "").strip() and str(scene).strip() != "聊天表情":
        item["stance_style"] = "spoken"


def is_incomplete(item: dict) -> bool:
    """缺画面/图上文字，或仍是空白默认标注，需要回填或人工改。"""
    if not isinstance(item, dict):
        return False
    caption = str(item.get("caption") or "").strip()
    text = str(item.get("text") or "").strip()
    tags = [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()]
    if "caption" not in item:
        return True
    if caption == "聊天表情" and not text and not tags:
        return True
    return not caption and not text


def _needs_rich_annotation(item: dict) -> bool:
    """空闲回填：旧格式缺画面，或标注失败未满 3 次。还在等判断的、被容量上限软禁用的不走这里。"""
    if not isinstance(item, dict) or item.get("pending") or item.get("soft_deleted"):
        return False
    if int(item.get("annotate_tries") or 0) >= 3:
        return False
    return is_incomplete(item)


_USAGE_STANCE_RE = re.compile(
    r"(适合|用来|想表达|表示|对方|聊天|朋友|群里|群聊|自嘲|场合|时刻|时$|时，|时,)"
)


def stance_is_legacy(scene: str) -> bool:
    """旧标注是「什么时候用」，不是能直接说出口的配文。"""
    text = (scene or "").strip()
    if not text or text == "聊天表情":
        return True
    if text.startswith("{") or '"text"' in text:
        return True
    return _USAGE_STANCE_RE.search(text) is not None


def _needs_stance_rewrite(item: dict) -> bool:
    if not isinstance(item, dict) or item.get("pending") or item.get("soft_deleted"):
        return False
    if str(item.get("stance_style") or "") == "spoken":
        return False
    if int(item.get("stance_tries") or 0) >= 3:
        return False
    return stance_is_legacy(str(item.get("scene") or ""))


_CORRECTION_FIELDS = {
    "短名": "name",
    "名字": "name",
    "name": "name",
    "画面": "caption",
    "描述": "caption",
    "caption": "caption",
    "文字": "text",
    "图上文字": "text",
    "ocr": "text",
    "text": "text",
    "场景": "scene",
    "配文": "scene",
    "口气": "scene",
    "用途": "scene",
    "scene": "scene",
    "标签": "tags",
    "tags": "tags",
}


def _field_key(token: str) -> str | None:
    raw = (token or "").strip()
    if not raw:
        return None
    return _CORRECTION_FIELDS.get(raw) or _CORRECTION_FIELDS.get(raw.casefold())


def parse_sticker_correction(text: str) -> dict[str, Any]:
    """把「短名 我不听 画面 橘猫」解析成字段字典。无字段名时整段当作短名。"""
    parts = [p for p in re.split(r"\s+", (text or "").strip()) if p]
    if not parts:
        return {}
    fields: dict[str, Any] = {}
    current: str | None = None
    buf: list[str] = []
    leftover: list[str] = []

    def flush() -> None:
        nonlocal current, buf
        if current is None:
            leftover.extend(buf)
            buf = []
            return
        value = " ".join(buf).strip()
        buf = []
        if current == "tags":
            tags = _tag_list(value)
            if tags:
                fields[current] = tags
        elif value:
            fields[current] = value
        current = None

    for token in parts:
        key = None
        extra = ""
        if "=" in token:
            left, right = token.split("=", 1)
            key = _field_key(left)
            extra = right
        if key is None:
            key = _field_key(token)
        if key is not None:
            flush()
            current = key
            if extra:
                buf.append(extra)
            continue
        buf.append(token)
    flush()
    if leftover and not fields:
        fields["name"] = " ".join(leftover).strip()
    return fields


def annotation_state(item: dict) -> tuple:
    """记录异步请求依赖的字段。发送次数、最近使用时间变化不影响标注。"""
    return (
        item.get("hash"), item.get("filename"), item.get("name"), item.get("caption"),
        item.get("text"), item.get("scene"), tuple(item.get("tags") or ()),
        item.get("pending"), item.get("disabled"), item.get("awaiting_review"),
        item.get("soft_deleted"), item.get("stance_style"), item.get("sticker_ok"),
        item.get("annotate_tries"), item.get("stance_tries"),
    )
