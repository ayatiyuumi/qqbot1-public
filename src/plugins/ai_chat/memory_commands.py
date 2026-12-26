"""处理 /clrm 的目标和清除范围。入口与 ai_memory 权限检查仍由原有路由负责。"""

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from src.bot_core import group_memes
from src.bot_core.interaction_text import cute_reply

from . import config, group_context, group_diary


def clear_usage(personal_command: str) -> str:
    return (
        "清除 AI 记忆的用法：\n"
        f"/{personal_command} me  — 私聊清自己的记忆；群聊清你在本群共用记忆里的发言，不修改近期旁听\n"
        "/clrm QQ号 [群号]  — 清除指定 QQ 在当前群/指定群的长期对话记忆（含共用记忆里的发言）\n"
        "/clrm ctx [群号]  — 清空当前群/指定群的近期旁听上下文，不清空长期记忆、高频梗与近日摘要\n"
        "/clrm memes [群号]  — 只清空本群学到的高频梗标签（旁听标签），不改对话记忆\n"
        "/clrm diary [群号]  — 只清空本群过期旁听折成的近日摘要\n"
        "/clrm group [群号]  — 清空当前群/指定群全部长期对话记忆、近期旁听、高频梗与近日摘要"
    )


def clear_personal(event: MessageEvent) -> str:
    """调用方已核对 me。只清除发送者当前所在会话的长期记忆。"""
    if isinstance(event, GroupMessageEvent):
        removed = config.clear_group_history(event.group_id, event.user_id) > 0
        status = (
            "已清除你在本群共用记忆里的发言，未修改当前群聊近期上下文。"
            if removed
            else "没有找到你在本群的长期对话记忆，当前群聊近期上下文未修改。"
        )
    else:
        removed = config.clear_private_history(event.get_session_id())
        status = "已清除你的全部长期对话记忆。" if removed else "没有找到你的长期对话记忆。"
    config.save_history()
    return status


_ACTIONS = {
    "ctx": "ctx",
    "group": "group",
    "memes": "memes", "meme": "memes", "梗": "memes", "高频梗": "memes",
    "diary": "diary", "摘要": "diary", "近日摘要": "diary",
}


def _target_group_id(event: MessageEvent, raw_group_id: str | None) -> int | None:
    """只有省略群号才能取当前群。显式参数无效时绝不回退到当前群。"""
    if raw_group_id is None:
        return event.group_id if isinstance(event, GroupMessageEvent) else None
    if not raw_group_id.isdecimal():
        return None
    try:
        return int(raw_group_id)
    except ValueError:
        # 超过 Python 的整数转换长度限制。
        return None


def _group_label(event: MessageEvent, group_id: int) -> str:
    """当前群显示为自然语言，显式指定的其它群显示群号，便于管理员核对范围。"""
    if isinstance(event, GroupMessageEvent) and event.group_id == group_id:
        return "当前群"
    return f"群 {group_id}"

def clear_admin(event: MessageEvent, raw_text: str, *, usage: str) -> str:
    """先验证全部参数，再执行一个动作。私聊必须显式给出目标群号。"""
    parts = raw_text.split()
    if not 1 <= len(parts) <= 2:
        return cute_reply(usage, "usage")
    name = parts[0].lower()
    action = _ACTIONS.get(name)
    if action is None:
        if not name.isdecimal():
            return cute_reply(usage, "usage")
        action = "member"

    group_id = _target_group_id(event, parts[1] if len(parts) == 2 else None)
    if group_id is None:
        if len(parts) == 2:
            return cute_reply(usage, "usage")
        verb = "请" if action in {"memes", "diary"} else "必须"
        return cute_reply(f"省略群号时{verb}在群聊中发送命令。\n\n" + usage, "usage")

    label = _group_label(event, group_id)
    if action == "member":
        sessions = config.clear_group_history(group_id, name)
        config.save_history()
        status = f"已清除 QQ {name} 在{label}的长期对话记忆（{sessions} 个会话）。\n未修改近期群聊上下文。"
    elif action == "ctx":
        count = group_context.clear_group_context(group_id)
        status = (
            f"已清空{label}的近期聊天上下文，共删除 {count} 条临时记录。\n"
            "未清空本群长期对话记忆、高频梗与近日摘要。"
        )
    elif action == "memes":
        count = group_memes.clear_group(group_id)
        status = f"已清空{label}的高频梗旁听标签（{count} 条）。\n未修改长期对话记忆与近期旁听聊天。"
    elif action == "diary":
        try:
            count = group_diary.clear_group(group_id)
        except group_diary.DiaryStorageError:
            return cute_reply(f"{label}的近日摘要未清除，数据库暂时不可用，请稍后重试。", "error")
        status = f"已清空{label}的近日摘要（{count} 条）。\n未修改长期对话记忆、近期旁听与高频梗。"
    elif action == "group":
        sessions = config.clear_group_history(group_id)
        context_messages = group_context.clear_group_context(group_id)
        meme_n = group_memes.clear_group(group_id)
        try:
            diary_n = group_diary.clear_group(group_id)
        except group_diary.DiaryStorageError:
            config.save_history()
            return cute_reply(
                f"{label}的近日摘要未清除。已处理成员长期会话（{sessions} 个）、"
                f"近期群聊记录（{context_messages} 条）和高频梗标签（{meme_n} 条）。"
                f"请稍后用 /clrm diary {group_id} 重试。",
                "error",
            )
        config.save_history()
        status = (
            f"已清除{label}全部对话记忆：\n\n"
            f"- 成员长期会话：{sessions} 个\n"
            f"- 近期群聊记录：{context_messages} 条\n"
            f"- 高频梗标签：{meme_n} 条\n"
            f"- 近日摘要：{diary_n} 条"
        )
    else:
        return cute_reply(usage, "usage")
    return cute_reply(status, "success")
