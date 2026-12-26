"""表情包制作的本地开关入口。表情资源由上游 meme-generator 管理。

本地设置默认入口、补充英文命令和用法提示。图片处理和资源下载由上游包执行。
set_defaults 只补未设置的项，用户配置仍然优先。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

# 要求斜杠前缀，防止群里普通聊天碰巧出现“摸”“滚”等字就触发制作。
set_defaults(memes_command_prefixes=["/"], memes_use_sender_when_no_image=True)
try:
    load_community("memes")
    from nonebot_plugin_memes.matchers.manage import block_matcher, unblock_matcher

    # NoneBot 先检查权限，再匹配命令。只让消息进入依赖群成员资料的权限检查。
    block_matcher.type = unblock_matcher.type = "message"
except Exception as exc:
    logger.error(f"[memes] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:
    from meme_generator import get_meme_keys
    from nonebot import on_command
    from nonebot.matcher import Matcher

    from src.bot_core.interaction_text import cute_reply

    from . import template_commands

    TEMPLATE_KEYS = frozenset(get_meme_keys())

    # 上游优先级 11，只接收一个关键词。让它先正常查找，语法不对时再提示。
    # 这里也向 NoneBot 注册完整长命令，避免“/表情搜索猫”误入“/表情”管理。
    _search_usage = on_command("表情搜索", aliases={"表情查找", "表情查询"}, priority=13, block=True)
    _detail_usage = on_command("表情详情", aliases={"表情帮助", "表情示例"}, priority=13, block=True)

    @_search_usage.handle()
    @_detail_usage.handle()
    async def handle_usage(matcher: Matcher) -> None:
        await matcher.finish(cute_reply(
            "请在命令后空一格，填写一个关键词。\n/表情搜索 猫\n/表情详情 摸\n查看模板列表用 /表情列表。",
            "usage",
        ))
