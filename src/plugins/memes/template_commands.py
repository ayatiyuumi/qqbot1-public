"""Koishi 风格的模板命令。沿用本地引擎、上游图片解析、权限和调用统计。"""

import random

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.matcher import Matcher, current_matcher
from nonebot.params import CommandArg
from nonebot.typing import T_State
from nonebot_plugin_alconna import AlcMatches, Alconna, Args, At, Extension, Image, Text, UniMessage, on_alconna
from nonebot_plugin_alconna.builtins.extensions.reply import ReplyMergeExtension
from nonebot_plugin_memes.config import memes_config
from nonebot_plugin_memes.manager import meme_manager
from nonebot_plugin_memes.matchers.command import arg_meme_params, handle_params, meme_params_key, process
from nonebot_plugin_memes.matchers.info import info_matcher
from nonebot_plugin_memes.matchers.search import search_matcher
from nonebot_plugin_memes.matchers.utils import UserId
from nonebot_plugin_uninfo import QryItrface, Uninfo

from src.community_plugins import meme_template_key

# 查询复用中文命令。点号在快捷指令里属于正则表达式，需要转义。
search_matcher.shortcut(r"meme\.search", prefix=True, compact=False)
info_matcher.shortcut(r"meme\.info", prefix=True, compact=False)
info_matcher.shortcut(r"meme\.preview", prefix=True, compact=False)

# 让完整子命令先进入 NoneBot 的命令树，避免被图库的短命令 /meme 提前拦下。
_list = on_command("meme.list", priority=11, block=True)
_search_usage = on_command("meme.search", priority=13, block=True)
_info_usage = on_command("meme.info", aliases={"meme.preview"}, priority=13, block=True)
_random_usage = on_command("meme.random", priority=13, block=True)


@_list.handle()
async def list_templates(matcher: Matcher, user_id: UserId, args: Message = CommandArg()):
    """按英文名分页，方便复制 key。原来的 /表情列表 仍提供中文总览图。"""
    available = [m for m in meme_manager.get_memes() if meme_manager.check(user_id, m.key)]
    if not available:
        await matcher.finish("当前会话没有可用模板。")
    size = 15
    pages = (len(available) + size - 1) // size
    number = str(args).strip() or "1"
    if not (number.isascii() and number.isdecimal() and len(number) <= 5 and 1 <= int(number) <= pages):
        await matcher.finish(f"页码范围为 1 到 {pages}，例如 /meme.list 1。")
    page = int(number)
    lines = [f"表情列表  {page}/{pages}  共 {len(available)} 个"]
    for item in available[(page - 1) * size:page * size]:
        lines.append(f"{item.key}  {' / '.join(item.info.keywords)}")
    if page < pages:
        lines.append(f"下一页 /meme.list {page + 1}")
    lines.append("用法 /meme roll @某人，预览 /meme.preview roll")
    await matcher.finish("\n".join(lines))


@_search_usage.handle()
@_info_usage.handle()
@_random_usage.handle()
async def show_usage(matcher: Matcher):
    await matcher.finish("查看列表用 /meme.list，搜索用 /meme.search 摸，预览用 /meme.preview roll。\n"
                         "发送 /meme roll @某人 指定模板，或用 /meme.random 随机制作。")


class TemplateNotice(Extension):
    """只给本次成功生成的图片加两行说明。出错时原样返回上游提示。"""

    id = "memes:template-notice"
    priority = 15

    async def send_wrapper(self, bot, event, send):
        title = current_matcher.get().state.get("meme_title")
        if title and isinstance(send, UniMessage) and send.has(Image):
            return UniMessage.text(title) + send
        return send


async def _known_key(event: MessageEvent) -> bool:
    return meme_template_key(event.get_message()) is not None


_fixed = on_alconna(
    Alconna("meme", Args["template", str], arg_meme_params), use_cmd_start=True,
    rule=_known_key, extensions=[ReplyMergeExtension(), TemplateNotice()], priority=12, block=True,
)
_random = on_alconna(
    Alconna("meme.random", arg_meme_params), use_cmd_start=True,
    extensions=[ReplyMergeExtension(), TemplateNotice()], priority=12, block=True,
)


def _matches(meme, image_count: int, text_count: int) -> bool:
    params = meme.info.params
    return (params.min_images <= image_count <= params.max_images
            and params.min_texts <= text_count <= params.max_texts)


@_fixed.handle()
@_random.handle()
async def make_template(
    bot: Bot, event: MessageEvent, state: T_State, matcher: Matcher, user_id: UserId,
    session: Uninfo, interface: QryItrface, alc_matches: AlcMatches,
):
    key = meme_template_key(event.get_message())
    meme = meme_manager.get_meme(key) if key else None
    if key and (not meme or not meme_manager.check(user_id, key)):
        await matcher.finish("这个模板在当前会话不可用。")

    # 保留 @、图片、引用和带引号的文字，不把整条消息转成纯文本。
    args = list(alc_matches.query(meme_params_key, ()))
    targets = 0
    for arg in args:
        if isinstance(arg, Image) or (isinstance(arg, Text) and arg.text == "自己"):
            targets += 1
        elif isinstance(arg, At) or (isinstance(arg, Text) and arg.text.startswith("@")):
            account = str(arg.target) if isinstance(arg, At) else arg.text[1:]
            # 上游在查询 QQ 成员前会把账号转为整数，文字昵称和全体成员无法作为头像。
            if not (account.isascii() and account.isdecimal() and len(account) <= 20 and int(account) > 0):
                await matcher.finish("请用 QQ 的 @ 功能选中一位群友，也可以发送图片或填“自己”。")
            targets += 1
    texts, images, names = await handle_params(session, interface, args)
    if len(images) < targets:
        await matcher.finish("没有取到指定头像，请重新 @ 对方或直接发图。")
    for image, name in zip(images, names):
        image.name = name

    # 双人模板只指定了对方时补上发送者。无参随机也能用自己的头像。
    minimum = meme.info.params.min_images if meme else (0 if texts else 1)
    if ((not images and minimum == 1 and memes_config.memes_use_sender_when_no_image)
            or (len(images) == 1 and minimum == 2)):
        _, own, _ = await handle_params(session, interface, [Text("自己")])
        images = own + images
    if not meme:
        choices = [item for item in meme_manager.get_memes() if meme_manager.check(user_id, item.key)
                   and _matches(item, len(images), len(texts))]
        if not choices:
            await matcher.finish("没有匹配当前图片和文字数量的可用模板。")
        meme = random.choice(choices)
    elif not texts and meme.info.params.min_texts and memes_config.memes_use_default_when_no_text:
        texts = meme.info.params.default_texts

    if not _matches(meme, len(images), len(texts)):
        await matcher.finish(f"图片或文字数量不合适，发送 /meme.info {meme.key} 查看要求。")
    if memes_config.memes_random_meme_show_info:
        aliases = "、".join(meme.info.keywords) or "（无中文别名）"
        state["meme_title"] = f"key：{meme.key}\n别名：{aliases}\n"
    await process(bot, event, state, matcher, session, meme, images, texts)
