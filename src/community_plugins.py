"""社区插件接入的公开名称；不导入第三方插件、不读取密钥。

上游包名和本地管理目录不同。把它们映射到同一个名字后，/白名单、本群开关、
监控台和 /cmd 就能沿用已有管理方式，而无需改动第三方响应器的内部属性。
"""

from functools import cache


COMMUNITY_MODULES = {
    "anime_trace": "nonebot_plugin_anime_trace",
    "pic_search": "YetAnotherPicSearch",
    "wordcloud": "nonebot_plugin_wordcloud",
    "memes": "nonebot_plugin_memes",
    "elf_rss": "ELF_RSS2",
    "emojimix": "nonebot_plugin_emojimix",
    "comment_analysis": "nonebot_plugin_comment_analysis",
    "fortune": "nonebot_plugin_fortune",
    "who_at_me": "nonebot_plugin_who_at_me",
    "antirecall": "nonebot_plugin_antirecall",
    "follow_withdraw": "nonebot_plugin_follow_withdraw",
    "tarot": "nonebot_plugin_tarot",
    "flo_luck": "nonebot_plugin_flo_luck",
    "nbnhhsh": "nonebot_plugin_nbnhhsh",
    "boardgame": "nonebot_plugin_boardgame",
    "multincm": "nonebot_plugin_multincm",
    "what2eat": "nonebot_plugin_what2eat",
    "fabing": "nonebot_plugin_random_stereotypes",
}


def local_plugin_name(name: str) -> str:
    """规范化已接入功能包；其他本地插件和公共依赖保留原名。"""
    for local, module in COMMUNITY_MODULES.items():
        if name == module or name.startswith(module + "."):
            return local
    return name


def set_defaults(**defaults) -> None:
    """为上游补充默认配置；用户已写入环境文件的设置优先。"""
    from nonebot import get_driver

    config = get_driver().config
    for key, value in defaults.items():
        if not hasattr(config, key):
            setattr(config, key, value)


def load_community(local: str):
    """通过 NoneBot require 加载；失败要明确报错，不能显示为已成功接入。"""
    from nonebot import require

    # 任一社区包可能先加载 ORM/LocalStore，必须在它们加载之前统一数据根目录。
    set_defaults(localstore_use_cwd=True)
    return require(COMMUNITY_MODULES[local])


def keep_single_reply(matcher, *, priority: int | None = None) -> None:
    """这个响应器自己会回复，拦住更后面的自然聊天，避免同一句回两次。

    priority 给出时把它挪到该档。必须大于旁听（1）、小于自然聊天（20）。
    和旁听挤在同一档时，block 会把还没记完的旁听一起取消。
    群里关掉该插件时，前置检查会直接跳过，不会把这句话吃掉。
    """
    from nonebot.matcher import matchers

    if priority is not None and matcher.priority != priority:
        bucket = matchers.get(matcher.priority)
        if bucket is not None and matcher in bucket:
            bucket.remove(matcher)
        matcher.priority = priority
        matchers.setdefault(priority, []).append(matcher)
    matcher.block = True


@cache
def _community_commands() -> frozenset[str]:
    """从同一份帮助清单读社区命令及别名，避免另列一份易漏的前缀表。"""
    from src.command_catalog import PLUGINS

    return frozenset(
        name for plugin in PLUGINS if plugin.external
        for cmd in plugin.commands if not cmd.plain
        for name in (cmd.key, *cmd.aliases)
    )


def is_longer_community_command(root: str, argument: str, whitespace: str | None) -> bool:
    """第三方正则命令不一定在前缀树中。区分 /随机表情 与 /随机 表情。"""
    if whitespace or not argument:
        return False
    first = argument.split(maxsplit=1)
    return bool(first) and root + first[0] in _community_commands()


def meme_template_key(message) -> str | None:
    """图库和头像表情共用 /meme。只把完整英文模板名分给表情插件。"""
    if not message or message[0].type != "text":
        return None
    fields = message[0].data["text"].split(maxsplit=2)
    if len(fields) < 2 or not fields[0].endswith("meme"):
        return None
    from nonebot import get_driver, get_plugin

    prefix = fields[0].removesuffix("meme")
    if not prefix or prefix not in get_driver().config.command_start:
        return None

    plugin = get_plugin("memes")
    key = fields[1].lower()
    # 用已加载的清单，不从图库加载社区包。某群禁用模板也不能转去配字。
    if plugin and key in getattr(plugin.module, "TEMPLATE_KEYS", ()):
        return key
    return None


def local_command_boundary():
    """短的本地关键字不能接管社区命令，后续插件仍按各自的权限与规则检查。"""
    from nonebot.adapters.onebot.v11 import Message
    from nonebot.params import Command, CommandArg, CommandWhitespace
    from nonebot.rule import Rule

    async def available(
        cmd: tuple[str, ...] | None = Command(),
        args: Message | None = CommandArg(),
        whitespace: str | None = CommandWhitespace(),
    ) -> bool:
        return not (cmd and args and is_longer_community_command(cmd[0], args.extract_plain_text(), whitespace))

    return Rule(available)
