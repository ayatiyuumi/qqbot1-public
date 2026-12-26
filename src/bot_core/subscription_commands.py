"""B 站与 X 的命令共用订阅目标展示和保存失败提示。"""

from collections.abc import Callable

from nonebot.log import logger
from nonebot.matcher import Matcher

from src.group_settings_access import push_group_label

from .interaction_text import cute_reply


def target_label(groups: list, plugin: str, current: int | None, can_manage: bool) -> str:
    """公开列表只说与当前群有关的状态。订阅管理员仍能看到完整目标群和开关。"""
    if can_manage:
        return ", ".join(push_group_label(group, plugin) for group in groups) or "（无群）"
    if current is None:
        return "请在群内查看本群订阅状态"
    if not any(str(group) == str(current) for group in groups):
        return "本群未订阅"
    return "本群已订阅" + push_group_label(current, plugin).removeprefix(str(current))


async def save_changes(matcher: Matcher, save: Callable[[dict], None], cfg: dict) -> None:
    """磁盘写入才算变更生效。损坏的原文件由存储层拒绝覆盖。"""
    try:
        save(cfg)
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning(f"[subscriptions] 保存失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("订阅变更未能保存，请联系维护者检查配置文件后重试。", "error"))
