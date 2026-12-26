"""表情包查看、改标和启停。调用前由管理路由检查 ai_memory 权限。"""

from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.matcher import Matcher

from src.bot_core.interaction_text import cute_reply

from . import contextual_sticker


_STICKER_USAGE = (
    "表情包改标用法（引用那张图，或改本群/私聊最近发出的一张）：\n"
    "/表情  — 查看当前标注\n"
    "/表情改 短名 我不听 画面 橘猫捂耳 文字 我不听我不听 场景 抬杠时用\n"
    "/表情改 标签 拒绝,捂耳\n"
    "/表情禁用  — 以后不再发出\n"
    "/表情启用  — 恢复发送"
)


def _sticker_bot(matcher: Matcher) -> Bot | None:
    bot = getattr(matcher, "bot", None)
    return bot if isinstance(bot, Bot) else None


async def _sticker_target(event: MessageEvent, matcher: Matcher):
    item = await contextual_sticker.resolve_sticker_item(event, _sticker_bot(matcher))
    if item is None:
        await matcher.finish(
            cute_reply(
                "没对上图库里的表情包。请引用那张图，或先让我刚发过一张再改。\n\n"
                + _STICKER_USAGE,
                "empty",
            )
        )
    return item


async def _admin_sticker_view(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    words = raw_text.split(maxsplit=1)
    if words and words[0] not in {"看", "查看"}:
        action = words[0]
        rest = words[1].strip() if len(words) > 1 else ""
        if action in {"改", "标注"}:
            await _admin_sticker_edit(event, matcher, rest)
            return
        if action in {"禁用", "停用"}:
            await _admin_sticker_disable(event, matcher, rest)
            return
        if action == "启用":
            await _admin_sticker_enable(event, matcher, rest)
            return
        await matcher.finish(cute_reply(_STICKER_USAGE, "usage"))
    item = await _sticker_target(event, matcher)
    await matcher.finish(
        cute_reply("这张表情包现在的标注：\n" + contextual_sticker.format_sticker_annotation(item), "info")
    )


async def _admin_sticker_edit(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    fields = contextual_sticker.parse_sticker_correction(raw_text)
    if not fields:
        await matcher.finish(cute_reply(_STICKER_USAGE, "usage"))
    item = await _sticker_target(event, matcher)
    updated = contextual_sticker.correct_sticker(str(item.get("id") or ""), fields)
    if updated is None:
        await matcher.finish(cute_reply("没能写入标注，请再试一次。", "error"))
    await matcher.finish(
        cute_reply("已改标注：\n" + contextual_sticker.format_sticker_annotation(updated), "success")
    )


async def _set_sticker_disabled(event: MessageEvent, matcher: Matcher, *, disabled: bool) -> None:
    """两个入口共用同一套查找和更新逻辑，提示语沿用各自的操作。"""
    item = await _sticker_target(event, matcher)
    updated = contextual_sticker.set_sticker_disabled(str(item.get("id") or ""), disabled)
    if updated is None:
        error = "没能禁用这张表情包。" if disabled else "没能启用这张表情包。"
        await matcher.finish(cute_reply(error, "error"))
    status = "已禁用，以后不会再发出：" if disabled else "已恢复发送："
    await matcher.finish(
        cute_reply(f"{status}\n" + contextual_sticker.format_sticker_annotation(updated), "success")
    )


async def _admin_sticker_disable(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    await _set_sticker_disabled(event, matcher, disabled=True)


async def _admin_sticker_enable(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    await _set_sticker_disabled(event, matcher, disabled=False)


async def _admin_sticker_usage(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    text = contextual_sticker.format_sticker_usage_report()
    await matcher.finish(cute_reply(text, "info"))
