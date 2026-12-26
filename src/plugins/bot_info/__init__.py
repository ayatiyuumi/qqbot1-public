"""轻量机器人信息：延迟、已加载插件数、当前人设；管理员可看依赖健康检查。

命令
----
/botinfo、/机器人信息
/botstatus、/机器人状态、/健康检查（需 ai_memory 或 SUPERUSERS）

不占用 /状态（那是开黑人的队伍）。人设走 bot_core.persona，不导入 ai_chat。
"""

from . import handlers  # noqa: F401
