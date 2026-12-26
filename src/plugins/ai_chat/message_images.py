"""聊天图片的额度、附件编号和参考图筛选。一次请求共用一份额度。"""

import asyncio

from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from src.bot_core.qq_segments import segment_data, segment_type

from . import config, vision


class ImageBudget:
    """按阅读顺序分配图片额度。下载前就占位，失败不把机会转给下一张。"""

    def __init__(self, *, attach: bool = False) -> None:
        self.limit = int(getattr(config, "VISION_MAX_IMAGES_PER_TURN", 3) or 0)
        self.used = 0
        self.attach = attach
        self.attachments: list[tuple[bytes, str]] = []

    def reserve(self, count: int) -> int:
        """返回这批图片中可处理的张数。配置非正数时聊天识图不限张数。"""
        if self.limit > 0:
            count = min(count, max(0, self.limit - self.used))
        self.used += count
        return count

    def allow(self) -> bool:
        """兼容逐张申请额度的调用。"""
        return self.reserve(1) == 1

    async def describe(self, bot: Bot, seg) -> str:
        """单张图片也走同一套额度与编号规则。"""
        return (await describe_images(bot, [seg], self))[0]


async def describe_images(bot: Bot, segs: list, budget: ImageBudget) -> list[str]:
    """每张图对应一条文字。附件模式只下载原图，描述模式只调用识图。"""
    count = budget.reserve(len(segs))
    skipped = "未附带" if budget.attach else "未识别"
    labels = [skipped] * len(segs)
    if not count:
        return labels

    # 同一批可以并行。gather 按传入顺序返回，下载较快的图片不会抢到靠前的编号。
    selected = segs[:count]
    if not budget.attach:
        labels[:count] = await asyncio.gather(*(vision.describe_image(bot, seg) for seg in selected))
        return labels

    fetched = await asyncio.gather(*(vision.prepare_image(bot, seg) for seg in selected))
    for index, prepared in enumerate(fetched):
        if prepared is None:
            labels[index] = "无法读取"
        else:
            budget.attachments.append(prepared)
            labels[index] = f"附件{len(budget.attachments)}"
    return labels


def image_lines(descriptions: list[str]) -> str:
    """正文和追问都按本条消息中的位置编号，附件编号则跨消息连续计算。"""
    return "\n".join(
        f"第 {index} 张图片：{desc}"
        for index, desc in enumerate(descriptions, 1)
    )


def _is_source_image_seg(seg) -> bool:
    """普通图片，或带下载地址的商城表情，都可以当改图的参考图。"""
    kind = segment_type(seg)
    if kind == "image":
        return True
    if kind != "mface":
        return False
    data = segment_data(seg)
    return bool(data and (data.get("url") or data.get("file")))


def iter_source_image_segs(message) -> list:
    """筛选适配器消息段或接口字典。普通字符串中的 CQ 示例不能当成参考图。"""
    if message is None or isinstance(message, str):
        return []
    try:
        return [seg for seg in message if _is_source_image_seg(seg)]
    except TypeError:
        return []


def event_source_image_segs(event: MessageEvent) -> list:
    """改图可同时用正文和引用里的图片，正文排在前面。"""
    try:
        segs = iter_source_image_segs(event.get_message())
    except Exception:
        segs = []
    reply = getattr(event, "reply", None)
    segs.extend(iter_source_image_segs(getattr(reply, "message", None)))
    return segs
