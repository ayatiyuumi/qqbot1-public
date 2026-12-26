"""快手 自动解析的薄入口。
阅读顺序：has_kuaishou 判断消息 → handle_kuaishou 调用公共处理流程。
真正的链接识别/抓取位于 src/bot_core/platform_media.py，回复位于 platform_handlers.py。
本文件导入时注册响应器，deduplicate 装饰器负责同一会话中的分享去重。
"""
from nonebot import on_message
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.matcher import Matcher
from src.bot_core.platform_handlers import find, handle
from src.bot_core.parsed_share import deduplicate


def has_kuaishou(event: MessageEvent):
    return find(event, "kuaishou") is not None


kuaishou = on_message(rule=has_kuaishou, priority=10, block=True)


@kuaishou.handle()
@deduplicate("kuaishou")
async def handle_kuaishou(event: MessageEvent, matcher: Matcher):
    await handle("kuaishou", event, matcher)
