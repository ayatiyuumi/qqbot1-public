"""显式命令和直接组合共用同一处理流程。

command 接收斜杠命令，natural 接收带加号的直接组合，两者进入 send_pair。
入口先恢复本次查询的资源上下文，再调用 client.mix，最后发送图片或固定提示。
matcher.finish 会结束当前响应流程，调用后不会继续执行下面的发送语句。
"""
from src.bot_core.interaction_text import cute_reply

import httpx
from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from .client import mix, parse_pair
from src.bot_core.workload import use_workflow, WorkloadDenied


def has_pair(event: MessageEvent) -> bool:
    """自动触发必须包含加号且整条文字恰好是两个受支持写法的 emoji。
    """
    text = event.get_plaintext()
    return "+" in text and parse_pair(text) is not None


command = on_command("emojimix", aliases={"emoji合成", "合成emoji"}, priority=4, block=True)
natural = on_message(rule=has_pair, priority=4, block=True)


async def send_pair(text: str, matcher: Matcher):
    """把预处理器创建的 Workflow 放回当前协程，让下载阶段能取得资源名额。
    """
    with use_workflow(getattr(matcher, "_workload_workflow", None)):
        await _send_pair(text, matcher)


async def _send_pair(text: str, matcher: Matcher):
    """先解析输入，再取图片；finish 发送提示并结束响应，成功才发送图片。
    """
    pair = parse_pair(text)
    if pair is None:
        await matcher.finish(cute_reply("用法：/emojimix 😎 😁，或直接发送 😎+😁。部分 emoji 组合暂无图片。", "usage"))
    try:
        data = await mix(pair)
    except ValueError as exc:
        await matcher.finish(Message(MessageSegment.text(cute_reply(str(exc), "error"))))
    except WorkloadDenied as exc:
        await matcher.finish(cute_reply(str(exc), "error"))
    except (httpx.HTTPError, TimeoutError):
        await matcher.finish(cute_reply("emoji 图片服务暂时无法访问，请稍后再试。", "error"))
    await matcher.finish(MessageSegment.image(data))


@command.handle()
async def handle_command(matcher: Matcher, args: Message = CommandArg()):
    await send_pair(args.extract_plain_text(), matcher)


@natural.handle()
async def handle_natural(event: MessageEvent, matcher: Matcher):
    await send_pair(event.get_plaintext(), matcher)
