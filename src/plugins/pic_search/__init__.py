"""网络以图搜源：与本地图库 /搜图 分开，缺少 API Key 时给出配置提示。

加载时先提供默认命令和代理设置，再检查 API Key 是否存在。
有 Key 就注册上游搜源功能；没有 Key 只注册说明命令，其他插件仍可启动。
"""

from src.bot_core.interaction_text import cute_reply

from nonebot import get_driver, on_command
from nonebot.matcher import Matcher

from src.community_plugins import load_community, set_defaults
from src.proxy_access import first_available_proxy

set_defaults(search_keyword="搜源", search_keyword_only=True, search_immediately=False,
             search_in_group_only_keyword=True, proxy=first_available_proxy())

# SauceNAO Key 是上游的必填配置。不填假 Key，也不让整个机器人启动失败。
# 填写真实 Key 并重启后，下次会加载完整的上游搜图响应器。
if getattr(get_driver().config, "saucenao_api_key", ""):
    try:
        load_community("pic_search")
    except Exception as exc:
        from nonebot.log import logger
        logger.error(f"[pic_search] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:
    setup_cmd = on_command("搜源", priority=4, block=True)

    @setup_cmd.handle()
    async def explain_setup(matcher: Matcher):
        await matcher.finish(
            cute_reply("网络搜图已安装，还需要 SauceNAO API Key。\n"
            "在 https://saucenao.com/user.php?page=search-api 注册获取，"
            "把 SAUCENAO_API_KEY 填入项目 .env.prod 后重启。\n"
            "本地图库继续使用 /搜图；网络图片出处查询使用 /搜源。", "warning")
        )
