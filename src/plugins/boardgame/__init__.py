"""棋类游戏：五子棋 / 围棋 / 黑白棋。本地目录包装并加载社区包。

依赖 nonebot-plugin-htmlrender（Playwright）出棋盘图。默认常开。
发起对局需 @机器人。

加载失败时软失败：只打错误日志，不拖垮整个 Bot 启动。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

set_defaults(localstore_use_cwd=True)
try:
    load_community("boardgame")
except Exception as exc:
    logger.error(f"[boardgame] 社区包加载失败（已跳过，Bot 继续启动）: {exc!r}")
else:
    from nonebot import get_driver, on_message
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent
    from nonebot.rule import Rule
    from nonebot.typing import T_State
    import nonebot_plugin_boardgame as upstream
    from nonebot_plugin_boardgame import UserId

    from src.bot_core.boardgame_commands import handled_help, install_shortcuts, unmatched_command, usage

    _prefixes = get_driver().config.command_start
    install_shortcuts(upstream, _prefixes)

    async def _needs_usage(event: MessageEvent, state: T_State) -> bool:
        action = unmatched_command(event.get_plaintext(), _prefixes, to_me=event.is_tome())
        if not action:
            return False
        state["boardgame_action"] = action
        return True

    # 社区插件在 13、14 处理合法操作。这里只提示未能执行的命令，不重复落子。
    _usage = on_message(rule=Rule(_needs_usage), priority=15, block=True)

    @_usage.handle()
    async def _show_usage(event: MessageEvent, state: T_State, user_id: UserId) -> None:
        action = state["boardgame_action"]
        running = user_id in upstream.games
        if handled_help(event.get_plaintext(), action, to_me=event.is_tome(), running=running):
            return
        await _usage.finish(usage(action, private=not isinstance(event, GroupMessageEvent), running=running))
