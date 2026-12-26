"""人设查看、切换和按群覆盖。命令注册与管理权限检查由调用方负责。"""

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, PrivateMessageEvent
from nonebot.matcher import Matcher

from src.bot_core import persona as persona_store
from src.bot_core.interaction_text import cute_reply
from src.bot_core.qq_mentions import normalize_account

from . import config


_PERSONA_VIEW_USAGE = (
    "查看人设：/人设 或 /人设 当前\n"
    "列出人设：/人设 列表\n"
    "切换需要管理员：/人设 切换 名称"
)
_PERSONA_ADMIN_USAGE = (
    "切换人设的用法：\n"
    "/人设 切换 名称  — 群聊只改本群，私聊改全局默认\n"
    "/人设 全局 名称  — 改全局默认；已单独指定的群不受影响\n"
    "/人设 本群 名称  — 只给当前群指定\n"
    "/人设 本群 清除  — 去掉本群覆盖，改回跟随全局\n"
    "/人设 群号 名称  — 私聊指定一个群的人设\n"
    "/人设 群号 清除  — 私聊让指定群改回跟随全局"
)
_PERSONA_MEMORY_HINT = (
    "不会自动清除记忆。如果对话串戏，可 /clrm me 清自己的；群聊也可用 /clrm group 清本群。"
)
_PERSONA_SWITCH_VIA_ALIAS = "切换请使用 /人设 切换 名称（需要管理员）。别名 /persona 只用于查看。"


def _persona_label(item: persona_store.PersonaFile) -> str:
    """显示名和 ID 不同时两者都写出来，方便对照文件名切换。"""
    if item.name.casefold() == item.id.casefold():
        return item.name
    return f"{item.name}（{item.id}）"


def _describe_active_persona(group_id: int | None) -> str:
    """当前生效人设和它是本群覆盖还是全局默认。"""
    current = persona_store.active_persona(config._PLUGIN_DIR, group_id)
    if current is None:
        return "当前没有可切换的人设文件。"
    state = persona_store.load_state(config._PLUGIN_DIR)
    lines = [f"当前人设：{_persona_label(current)}"]
    if group_id is not None:
        if state["groups"].get(str(group_id), ""):
            lines.append("范围：本群单独指定")
        else:
            global_item = persona_store.active_persona(config._PLUGIN_DIR, None)
            global_name = _persona_label(global_item) if global_item else "未设置"
            lines.append(f"范围：跟随全局默认（{global_name}）")
    else:
        lines.append("范围：全局默认（私聊和未单独指定的群）")
    return "\n".join(lines)


def _format_persona_list(group_id: int | None) -> str:
    """列出可切换人设，并标出当前项。"""
    items = persona_store.list_personas(config._PLUGIN_DIR)
    if not items:
        return "还没有可切换的人设。把角色正文放到 personas/ 目录即可。"
    current = persona_store.active_persona(config._PLUGIN_DIR, group_id)
    lines = ["可切换的人设："]
    for item in items:
        mark = "  ← 当前" if current is not None and item.id == current.id else ""
        lines.append(f"- {_persona_label(item)}{mark}")
    lines.append("切换需要管理员：/人设 切换 名称")
    return "\n".join(lines)


async def show_persona(event: MessageEvent, matcher: Matcher, args: Message) -> None:
    """普通用户查看当前人设或列表；切换走管理路由。"""
    raw = args.extract_plain_text().strip()
    words = raw.split()
    action = words[0].casefold() if words else ""
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None

    if action in {"切换", "全局", "本群"}:
        await matcher.finish(cute_reply(_PERSONA_SWITCH_VIA_ALIAS, "usage"))

    if action in {"列表", "list"}:
        await matcher.finish(cute_reply(_format_persona_list(group_id), "info"))

    if action in {"", "当前", "current"}:
        text = _describe_active_persona(group_id)
        text += "\n查看列表：/人设 列表\n切换需要管理员：/人设 切换 名称"
        await matcher.finish(cute_reply(text, "info"))

    await matcher.finish(cute_reply(_PERSONA_VIEW_USAGE, "usage"))


def _unknown_persona_reply(query: str) -> str:
    return f"没有叫 {query} 的人设。发送 /人设 列表 查看可切换项。"


async def _admin_switch_persona(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """群聊改本群覆盖，私聊改全局默认。"""
    query = raw_text.strip()
    if not query:
        await matcher.finish(cute_reply(_PERSONA_ADMIN_USAGE, "usage"))
    try:
        if isinstance(event, GroupMessageEvent):
            item = persona_store.set_group_persona(config._PLUGIN_DIR, event.group_id, query)
            status = f"已把本群人设切换为「{_persona_label(item)}」。"
        else:
            item = persona_store.set_global_persona(config._PLUGIN_DIR, query)
            status = (
                f"已把全局默认人设切换为「{_persona_label(item)}」。\n"
                "已单独指定人设的群不受影响。"
            )
    except ValueError:
        await matcher.finish(cute_reply(_unknown_persona_reply(query), "empty"))
    await matcher.finish(cute_reply(f"{status}\n{_PERSONA_MEMORY_HINT}", "success"))


async def _admin_global_persona(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """改全局默认；本群若有覆盖仍然用本群的。"""
    query = raw_text.strip()
    if not query:
        await matcher.finish(cute_reply(_PERSONA_ADMIN_USAGE, "usage"))
    try:
        item = persona_store.set_global_persona(config._PLUGIN_DIR, query)
    except ValueError:
        await matcher.finish(cute_reply(_unknown_persona_reply(query), "empty"))
    extra = ""
    if isinstance(event, GroupMessageEvent):
        extra = "\n本群若有单独指定，仍用本群的。"
    await matcher.finish(
        cute_reply(
            f"已把全局默认人设切换为「{_persona_label(item)}」。{extra}\n{_PERSONA_MEMORY_HINT}",
            "success",
        )
    )


async def _change_group_persona(matcher: Matcher, group_id: int, query: str, label: str) -> None:
    """更新一个群的人设覆盖，并回显具体范围。"""
    if query.casefold() in {"清除", "clear", "reset", "跟随"}:
        removed = persona_store.clear_group_persona(config._PLUGIN_DIR, group_id)
        current = persona_store.active_persona(config._PLUGIN_DIR, group_id)
        current_label = _persona_label(current) if current else "未设置"
        if removed:
            status = f"已去掉{label}的人设覆盖，之后跟随全局默认「{current_label}」。"
        else:
            status = f"{label}已在跟随全局默认「{current_label}」。"
        await matcher.finish(cute_reply(f"{status}\n{_PERSONA_MEMORY_HINT}", "success"))
    try:
        item = persona_store.set_group_persona(config._PLUGIN_DIR, group_id, query)
    except ValueError:
        await matcher.finish(cute_reply(_unknown_persona_reply(query), "empty"))
    await matcher.finish(
        cute_reply(f"已把{label}的人设指定为「{_persona_label(item)}」。\n{_PERSONA_MEMORY_HINT}", "success")
    )


async def _admin_group_persona(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """只给当前群指定或清除覆盖。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("私聊请用 /人设 群号 名称 来指定群人设。", "usage"))
    query = raw_text.strip()
    if not query:
        await matcher.finish(cute_reply(_PERSONA_ADMIN_USAGE, "usage"))
    await _change_group_persona(matcher, event.group_id, query, "本群")


async def _admin_target_group_persona(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """接受已通过管理角色检查的私聊定向切换。"""
    if not isinstance(event, PrivateMessageEvent):
        await matcher.finish(cute_reply("请在私聊用 /人设 群号 名称。在本群请用 /人设 本群 名称。", "usage"))
    raw_group, _, query = raw_text.strip().partition(" ")
    account = normalize_account(raw_group)
    try:
        group_id = int(account) if account else 0
    except ValueError:
        group_id = 0
    if not group_id or not query.strip():
        await matcher.finish(cute_reply("私聊用法：/人设 群号 名称，或 /人设 群号 清除。", "usage"))
    await _change_group_persona(matcher, group_id, query.strip(), f"群 {group_id}")
