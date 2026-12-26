"""记录图片地址，按群或私聊筛选追问目标。不在此处下载或识图。"""

import re
from collections import OrderedDict
from collections.abc import Reversible

from nonebot.adapters.onebot.v11 import MessageEvent, PrivateMessageEvent

_PRIVATE_LIMIT = 128
_ASK_IMAGE_RE = re.compile(
    r"(图片|截图|照片|看图|[这那]图|[这那此]张图|图里|图中|图上|刚才.{0,32}(?<!地)图|上一张(?!地图))"
    r"|^[这那](?:个|个人|人|个角色|张)?(?:是)?"
    r"(?:谁|什么|啥|(?:什么|啥|哪(?:一)?[个款部])"
    r"(?:角色|人物|游戏|动漫|动画|番剧?|电影|电视剧|作品))"
    r"[呀啊呢吗？！?。!\s]*$"
)


def asks_about_image(text: str) -> bool:
    """这句话是不是在问一张图。地图、今天这种不误伤。"""
    return bool(_ASK_IMAGE_RE.search((text or "").strip()))


def _is_sticker_ref(ref: dict) -> bool:
    """QQ 自定义表情。普通照片和截图即使没有配文也要留着。"""
    sub = ref.get("sub_type")
    if sub in (1, "1", 1.0):
        return True
    return str(ref.get("asface") or "").lower() in {"1", "true", "yes"}


def _image_address(value: object) -> str:
    """file 和 url 都可能携带完整图片，短期缓存只保留可复用的地址。"""
    address = str(value or "").strip()
    if address[:9].lower().startswith(("base64://", "data:")):
        return ""
    return address


def image_refs_of(event: MessageEvent) -> list[dict]:
    """记下取图所需的 file/url。不下载，也不把 base64 塞进内存。"""
    refs: list[dict] = []
    for seg in event.get_message():
        if getattr(seg, "type", "") != "image":
            continue
        data = getattr(seg, "data", None) or {}
        if not isinstance(data, dict):
            continue
        file = _image_address(data.get("file"))
        url = _image_address(data.get("url"))
        if not file and not url:
            continue
        refs.append({
            "file": file,
            "url": url,
            "sub_type": data.get("sub_type", data.get("subtype")),
            "asface": data.get("asface") or "",
        })
    return refs


def group_targets(queue: Reversible[dict], *, now: float, window: float) -> list[dict]:
    """最近一条还没读过的普通图，从新到旧只取一条消息。没有就空列表。"""
    if window <= 0:
        return []
    for entry in reversed(queue):
        ts = entry.get("timestamp")
        if not isinstance(ts, (int, float)) or now - ts > window:
            continue
        if str(entry.get("image") or "") != "图片":
            continue
        refs = [
            ref for ref in (entry.get("image_refs") or [])
            if isinstance(ref, dict) and not _is_sticker_ref(ref)
            and (ref.get("file") or ref.get("url"))
        ]
        if not refs:
            continue
        segs = [
            {"type": "image", "data": {"file": ref.get("file") or "", "url": ref.get("url") or ""}}
            for ref in refs
        ]
        return [{
            "message_id": entry.get("message_id"),
            "name": str(entry.get("name") or ""),
            "segs": segs,
        }]
    return []


def remember_private(
    cache: OrderedDict, event: MessageEvent, *, now: float, window: float,
) -> None:
    """私聊先记本轮图片的取图地址；不下载、不识图、不写盘。"""
    if not isinstance(event, PrivateMessageEvent) or event.user_id == event.self_id:
        return
    if event.get_plaintext().lstrip().startswith("/"):
        return
    refs = image_refs_of(event)
    if not refs:
        return
    for key, entry in list(cache.items()):
        if window <= 0 or now - entry["timestamp"] > window:
            cache.pop(key)
    if window <= 0:
        return
    key = (str(event.self_id), str(event.user_id))
    cache[key] = {"timestamp": now, "message_id": event.message_id, "refs": refs[:3]}
    cache.move_to_end(key)
    while len(cache) > _PRIVATE_LIMIT:
        cache.popitem(last=False)


def private_targets(
    cache: OrderedDict, event: MessageEvent, *, now: float, window: float,
) -> list[dict]:
    """只读取这个 bot 与这个人的私聊最近图，不跨账号、群或私聊。"""
    if not isinstance(event, PrivateMessageEvent):
        return []
    key = (str(event.self_id), str(event.user_id))
    entry = cache.get(key)
    if entry is None:
        return []
    if window <= 0 or now - entry["timestamp"] > window:
        cache.pop(key, None)
        return []
    return [{"message_id": entry["message_id"], "name": "你", "segs": [
        {"type": "image", "data": ref.copy()} for ref in entry["refs"]
    ]}]
