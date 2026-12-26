"""外接 API 练习。/poke 查询 JSON，/cat 下载图片，两个入口共用请求与异常处理。

CommandArg 取命令后面的参数，extract_plain_text 只保留文字。
每个响应器在请求结束后调用一次 finish，正常结束信号不会被当成网络错误。
"""

import re

import httpx
from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply


def _pokemon_text(response, number: str) -> str:
    """JSON 嵌套了两层 type，每个属性只取里面的 name。"""
    if response.status_code != 200:
        return f"没查到编号 {number}（HTTP {response.status_code}）"
    data = response.json()
    name = data.get("name") or f"编号 {number}"
    types = []
    for entry in data.get("types") or []:
        category = entry.get("type") if isinstance(entry, dict) else None
        if isinstance(category, dict) and isinstance(category.get("name"), str) and category["name"]:
            types.append(category["name"])
    return f"#{number} 是 {name}，属性：{'、'.join(types)}"


def _cat_image(response, _code: str) -> MessageSegment | str:
    """成功时把图片字节包装为 OneBot 图片段。"""
    if response.status_code != 200:
        return f"http.cat 没有这个状态码的图（HTTP {response.status_code}）"
    if not response.content:
        return "下载到的图片是空的，稍后再试试～"
    return MessageSegment.image(response.content)


async def _request(base: str, value: str, parse) -> MessageSegment | str:
    """网址前缀由两个命令固定。parse 是收到响应后负责处理内容的函数。"""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(base + value)
        result = parse(response, value)
    except Exception as exc:
        logger.warning(f"[web_demo] 查询失败：{type(exc).__name__}")
        return cute_reply("服务暂时不可用，请稍后再试。", "error")
    return cute_reply(result, "info") if isinstance(result, str) else result


poke = on_command("poke", priority=5, block=True)


@poke.handle()
async def handle_poke(matcher: Matcher, args: Message = CommandArg()):
    number = args.extract_plain_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", number):
        await matcher.finish(cute_reply("用法：/poke 编号，例如 /poke 25", "usage"))
    result = await _request("https://pokeapi.co/api/v2/pokemon/", number, _pokemon_text)
    await matcher.finish(result)


cat = on_command("cat", priority=5, block=True)


@cat.handle()
async def handle_cat(matcher: Matcher, args: Message = CommandArg()):
    code = args.extract_plain_text().strip()
    if not re.fullmatch(r"[0-9]{3}", code):
        await matcher.finish(cute_reply("用法：/cat 状态码，例如 /cat 404", "usage"))
    result = await _request("https://http.cat/", code, _cat_image)
    await matcher.finish(result)
