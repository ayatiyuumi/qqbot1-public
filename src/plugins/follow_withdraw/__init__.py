"""跟随撤回：用户撤回命令消息时，Bot 跟着撤回自己的回复。

上游 nonebot-plugin-follow-withdraw；默认常开（非 OPT_IN）。
支持 OneBot V11 / NapCat。依赖 nonebot-plugin-datastore 存消息关联。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

set_defaults(
    localstore_use_cwd=True,
    follow_withdraw_all=True,
    follow_withdraw_interval=0.5,
)
try:
    load_community("follow_withdraw")
except Exception as exc:
    logger.error(f"[follow_withdraw] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
