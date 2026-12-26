"""词云和聊天记录数据库接入；定时发送同样遵守本群禁用和安静模式。

本文件是接入层，消息记录、词云生成和定时设置由上游管理。
定时任务先设置一枚仅当前协程可见的标记，发送时依据标记检查本群设置，
结束后恢复标记；普通命令的权限检查由项目统一预处理器负责。
"""

from functools import wraps
from contextvars import ContextVar

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults
from src.group_settings_access import should_skip_push

set_defaults(localstore_use_cwd=True, wordcloud_timezone="Asia/Shanghai",
             chatrecorder_record_send_msg=False)
try:
    load_community("wordcloud")
except Exception as exc:
    logger.error(f"[wordcloud] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:

    from nonebot import get_driver, on_message
    from nonebot.adapters.onebot.v11 import Bot, MessageEvent
    from nonebot.rule import Rule
    from nonebot.typing import T_State
    from nonebot_plugin_alconna import Target
    from nonebot_plugin_wordcloud import permissions, wordcloud_cmd
    from nonebot_plugin_wordcloud.schedule import Scheduler
    from nonebot_plugin_wordcloud.utils import get_datetime_fromisoformat_with_timezone

    from .usage import MASK_HELP, QUERY_HELP, SCHEDULE_HELP, query_error, unmatched_usage

    # 只在原命令的权限检查通过后校验时间，用上游的同一个时区解释日期。
    @wordcloud_cmd.handle(override=("insert", 0))
    async def _check_query(type: str | None = None, time: str | None = None) -> None:
        error = query_error(type, time, get_datetime_fromisoformat_with_timezone)
        if error:
            await wordcloud_cmd.finish(error)


    async def _needs_help(bot: Bot, event: MessageEvent, state: T_State) -> bool:
        text = event.get_plaintext()
        usage = unmatched_usage(text, get_driver().config.command_start)
        if not usage:
            return False
        # Alconna 在规则阶段就会发送自带帮助和补全，不会阻止后续响应器。
        if {"--help", "-h", "?", "--comp", "-cp"}.intersection(text.split()[1:]):
            permitted = {
                QUERY_HELP: permissions.query_permission,
                SCHEDULE_HELP: permissions.schedule_permission,
                MASK_HELP: permissions.mask_manage_permission,
            }
            if await permitted[usage](bot, event):
                return False
        state["wordcloud_help"] = usage
        return True


    # 原命令优先级为 1，只有未处理的命令会到这里。此处只发送用法，不发起任何查询。
    _usage = on_message(rule=Rule(_needs_help), priority=13, block=True)

    @_usage.handle()
    async def _send_usage(state: T_State) -> None:
        await _usage.finish(state["wordcloud_help"])


    _scheduled_wordcloud = ContextVar("scheduled_wordcloud", default=False)
    _upstream_run_task = Scheduler.run_task
    _upstream_target_send = Target.send


    # 只给定时词云任务设置 ContextVar 标记，finally 恢复以前上下文，不影响其它并发插件发送。
    @wraps(_upstream_run_task)
    async def _run_task_with_settings(self, *args, **kwargs):
        # ContextVar 只在这一轮定时词云中生效；并发的其它插件发送不受影响。
        """标记当前执行的是定时推送，用 finally 保证失败或取消后也恢复协程上下文。
        """
        token = _scheduled_wordcloud.set(True)
        try:
            return await _upstream_run_task(self, *args, **kwargs)
        finally:
            _scheduled_wordcloud.reset(token)


    # 仅在上面的定时标记有效时检查目标群设置，普通查询回复和私聊仍使用上游发送流程。
    @wraps(_upstream_target_send)
    async def _send_with_settings(self, *args, **kwargs):
        """只拦当前定时词云的群目标，私聊、频道和其他并发插件沿用上游发送。
        """
        if (_scheduled_wordcloud.get() and not self.private and not self.channel
                and should_skip_push(self.id, "wordcloud")):
            return None
        return await _upstream_target_send(self, *args, **kwargs)


    Scheduler.run_task = _run_task_with_settings
    Target.send = _send_with_settings
