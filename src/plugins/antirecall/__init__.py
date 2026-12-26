"""防撤回默认关闭。社区插件可用时才注册本地消息处理与群设置同步。"""

from nonebot import get_driver, logger

from src.community_plugins import load_community, set_defaults

set_defaults(localstore_use_cwd=True)
try:
    load_community("antirecall")
except Exception as exc:
    logger.error(f"[antirecall] 社区插件加载失败，已跳过：{type(exc).__name__}")
else:
    from . import handlers, settings
    from .segments import normalize_resend_message as normalize_resend_message
    from .settings import reload_enablelist_into_upstream as reload_enablelist_into_upstream

    def sync_enablelist_from_group_settings(group_id: str | int, enabled: bool) -> None:
        if not enabled:
            handlers.forget_group(group_id)
        settings.sync_enablelist_from_group_settings(group_id, enabled)

    get_driver().on_startup(settings.patch_upstream_group_commands)
