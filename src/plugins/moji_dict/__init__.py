"""MOJi 辞書查词与随机学习命令。

阅读顺序：handle_moji（命令流程）→ client.py（查词/例句）→ card.py（本地词卡）。
导入时注册 /moji；收到命令后才查询官网。随机模式从 words.py 的固定常用词表选词。
查词失败发提示，例句失败仍画词卡，绘图失败则调用 format_reply 返回文字词条。
"""

from src.bot_core.interaction_text import cute_reply

import secrets

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from .card import render_word_card
from .client import Word, fetch_examples, lookup, search_url
from .words import COMMON_WORDS


moji = on_command("moji", priority=5, block=True)


def format_reply(query: str, words: list[Word], *, random_word: bool) -> str:
    """把词条压缩成适合 QQ 文字消息的长度。"""
    if not words:
        return f"MOJi 没查到「{query}」。\n继续在官网查看：{search_url(query)}"

    title = f"【MOJi 随机学词】{query}" if random_word else f"【MOJi 查词】{query}"
    lines = [title]
    for index, word in enumerate(words[:1 if random_word else 3], start=1):
        lines.append(f"{index}. {word.title}\n   {word.meaning}")
    lines.append(f"词条详情：{words[0].detail_url}")
    return "\n".join(lines)


@moji.handle()
async def handle_moji(matcher: Matcher, args: Message = CommandArg()) -> None:
    """查词后尽力取得例句并画词卡；例句/绘图失败分别退化，不掩盖查词网络故障。"""
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(cute_reply("用法：/moji 日语词语（例如 /moji 猫）；/moji r 随机学一个词", "usage"))

    random_word = text.lower() == "r"
    query = secrets.choice(COMMON_WORDS) if random_word else text
    if len(query) > 80:
        await matcher.finish(cute_reply("查询内容太长了，请输入一个日语单词或短语（最多 80 字）。", "info"))

    # finish() 会抛出异常，因此只把查询放进 try，统一在外面回复。
    try:
        words = await lookup(query)
    except Exception as exc:
        logger.warning(f"[moji_dict] 查询 {query!r} 失败：{exc!r}")
        await matcher.finish(cute_reply(f"MOJi 暂时无法查询「{query}」，稍后再试。\n官网搜索：{search_url(query)}", "error"))

    if words:
        # 一张图片展示最相关的词条；详情链接留在图片下面，便于点击。
        first = words[0]
        try:
            examples = await fetch_examples(first)
        except Exception as exc:
            logger.warning(f"[moji_dict] 获取 {query!r} 的例句失败：{exc!r}")
            examples = []
        try:
            reply = MessageSegment.image(render_word_card(first, examples=examples))
            reply += f"\n词条详情：{first.detail_url}"
        except Exception as exc:
            logger.warning(f"[moji_dict] 绘制 {query!r} 的词卡失败：{exc!r}")
            reply = format_reply(query, words, random_word=random_word)
    else:
        reply = format_reply(query, words, random_word=random_word)

    await matcher.finish(reply)
