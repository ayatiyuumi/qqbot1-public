"""game_party 的命令注册与主逻辑。

集中放：/开黑、/加入、/退出、/队伍、/解散 五个命令的响应器注册，
以及后台过期清理任务。

本插件主线：组队创建/加入/退出命令 → 读写队伍记录 → 满员通知 → 后台清理过期队伍；目录前缀_表示当前不加载。
先读 handle_ 开头的用户入口，再按它调用的配置/解析函数向下看；后台循环放在文件后部。
注册函数不等于立即执行：命令等待消息，启动回调才负责开启长期任务。
"""

from src.bot_core.interaction_text import Tone, cute_reply

import re
import time
from datetime import datetime

# NoneBot 框架导入
from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.background import BackgroundTask

from src.bot_core.beijing_time import BEIJING as _TZ

from . import config
from .notice import At, party_message


# 工具函数

def _now_ts() -> float:
    """返回当前时间戳（秒）。"""
    return time.time()


def _fmt_time(ts: float) -> str:
    """把时间戳转成可读的中文时间字符串。"""
    dt = datetime.fromtimestamp(ts, tz=_TZ)
    return dt.strftime("%m月%d日 %H:%M")


def _user_name(event: GroupMessageEvent) -> str:
    """从群消息事件里取发送者的群名片 / 昵称。"""
    card = getattr(event, "sender", None)
    if card is None:
        return str(event.user_id)
    return (card.card or card.nickname or str(event.user_id))


def _suffix(tone: Tone) -> str:
    """cute_reply 另起一行的小回应。正文由消息段拼接，避免游戏名里的 CQ 被解析。"""
    sample = cute_reply(".", tone)
    return sample[2:] if sample.startswith(".\n") else ""


def _ats(user_ids: list[str]) -> list[str | At]:
    parts: list[str | At] = []
    for index, user_id in enumerate(user_ids):
        if index:
            parts.append(" ")
        parts.append(At(user_id))
    return parts


# 注册命令

# ---- /开黑 游戏名 [还差N人] ----
party_create = on_command("开黑", aliases={"组队", "开黑组队", "party"}, priority=5, block=True)


def _party_size(text: str) -> tuple[str, int]:
    """“还差 N 人”包含发起人的位置。直接写总人数时保留不足两人的提示。"""
    need = re.search(r"还差\s*(\d+)\s*人?", text)
    if need:
        count = max(2, 1 + int(need.group(1)))
        return text[:need.start()].strip(), min(50, count)
    total = re.search(r"(\d+)\s*人$", text)
    if total:
        return text[:total.start()].strip(), min(50, int(total.group(1)))
    return text, max(2, min(50, config.DEFAULT_MAX_MEMBERS))


@party_create.handle()
async def handle_party_create(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """创建开黑队伍。

    用法：
        /开黑 CS2              → 默认 5 人队，还差 4 人
        /开黑 CS2 还差2人       → 指定还差人数，自动算总人数
        /开黑 CS2 3人           → 直接指定总人数
    """
    # 只在群聊生效
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("开黑组队只能在群聊里用哦～", "warning"))

    gid = str(event.group_id)
    uid = str(event.user_id)

    # 检查这个群是否已有活跃队伍
    existing = config.get_party(gid)
    if existing is not None:
        await matcher.finish(
            cute_reply(f"本群已经有队伍在组了：{existing['game']}（"
            f"{len(existing['members'])}/{existing['max_members']}人）\n"
            f"想新开一队请先 /解散 当前队伍。", "warning")
        )

    # 解析参数
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(
            cute_reply("用法：/开黑 游戏名 [还差N人]\n"
            "例如：/开黑 CS2\n"
            "      /开黑 英雄联盟 还差2人\n"
            "      /开黑 Apex 3人", "usage")
        )

    game, max_members = _party_size(text)
    if max_members < 2:
        await matcher.finish(cute_reply("队伍至少需要 2 人哦～", "warning"))

    if not game:
        await matcher.finish(cute_reply("请告诉我游戏名字，比如 /开黑 CS2", "usage"))

    now = _now_ts()
    party = {
        "game": game,
        "creator": uid,
        "creator_name": _user_name(event),
        "max_members": max_members,
        "members": [uid],
        "created_at": now,
        "expires_ts": now + config.DEFAULT_EXPIRE_SECONDS,
    }

    config.set_party(gid, party)

    # 发通知
    await matcher.finish(party_message(
        f"「{game}」组队已创建\n发起人：",
        At(uid),
        f"\n人数：{len(party['members'])}/{max_members}\n"
        f"过期时间：{_fmt_time(party['expires_ts'])}\n"
        f"加入：/加入；发起人可用 /解散 结束组队。",
        suffix=_suffix("success"),
    ))


# ---- /加入 ----
party_join = on_command("加入", aliases={"join", "参加"}, priority=5, block=True)


@party_join.handle()
async def handle_party_join(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """加入当前群的开黑队伍。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("加入队伍只能在群聊里用哦～", "warning"))

    gid = str(event.group_id)
    uid = str(event.user_id)

    party = config.get_party(gid)
    if party is None:
        await matcher.finish(cute_reply("本群目前没有活跃的开黑队伍。发送 /开黑 游戏名 来创建一个吧！", "empty"))

    if uid in party["members"]:
        await matcher.finish(cute_reply("你已经在这个队伍里啦～", "info"))

    if len(party["members"]) >= party["max_members"]:
        await matcher.finish(cute_reply("队伍已经满员了！", "warning"))

    party["members"].append(uid)
    config.set_party(gid, party)

    current = len(party["members"])
    remaining = party["max_members"] - current

    if remaining == 0:
        # 满员通知
        await matcher.finish(party_message(
            At(uid),
            f" 已加入「{party['game']}」。\n"
            f"队伍已满：{current}/{party['max_members']} 人\n"
            f"成员：",
            *_ats(party["members"]),
            suffix=_suffix("success"),
        ))
    else:
        await matcher.finish(party_message(
            At(uid),
            f" 已加入「{party['game']}」。\n"
            f"人数：{current}/{party['max_members']}，还差 {remaining} 人。",
            suffix=_suffix("success"),
        ))


# ---- /退出 ----
party_leave = on_command("退出", aliases={"leave", "quit", "退出队伍"}, priority=5, block=True)


# 移除当前成员；队长离开时交给剩余成员，全部成员离开则删除队伍。
# 加入/退出不延长创建时的过期时间；满员通知与队伍是否仍有效分开判断。
@party_leave.handle()
async def handle_party_leave(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """退出当前群的开黑队伍。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("退出队伍只能在群聊里用哦～", "warning"))

    gid = str(event.group_id)
    uid = str(event.user_id)

    party = config.get_party(gid)
    if party is None:
        await matcher.finish(cute_reply("本群目前没有活跃的开黑队伍。", "empty"))

    if uid not in party["members"]:
        await matcher.finish(cute_reply("你不在当前队伍里哦～", "warning"))

    party["members"].remove(uid)

    # 如果创建者退出且队伍还有其他人，自动转移给第一个加入的非创建者
    if uid == party["creator"] and party["members"]:
        party["creator"] = party["members"][0]
        party["creator_name"] = f"新队长({party['creator']})"

    # 如果队伍空了，直接解散
    if not party["members"]:
        config.set_party(gid, None)
        await matcher.finish(party_message(
            At(uid),
            f" 已退出「{party['game']}」，队伍已自动解散。",
            suffix=_suffix("success"),
        ))
    else:
        config.set_party(gid, party)
        await matcher.finish(party_message(
            At(uid),
            f" 已退出「{party['game']}」。\n"
            f"剩余人数：{len(party['members'])}/{party['max_members']}",
            suffix=_suffix("success"),
        ))


# ---- /队伍 ----
party_status = on_command("队伍", aliases={"队伍状态", "开黑状态", "status"}, priority=5, block=True)


@party_status.handle()
async def handle_party_status(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """查看当前群的开黑队伍状态。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("查看队伍状态只能在群聊里用哦～", "warning"))

    gid = str(event.group_id)
    party = config.get_party(gid)

    if party is None:
        await matcher.finish(cute_reply("本群目前没有活跃的开黑队伍。发送 /开黑 游戏名 来创建一个吧！", "empty"))

    # 检查是否过期
    if _now_ts() > party.get("expires_ts", 0):
        config.set_party(gid, None)
        await matcher.finish(cute_reply("本群的队伍已过期，自动解散。发送 /开黑 游戏名 来创建新的吧！", "warning"))

    remaining = party["max_members"] - len(party["members"])
    await matcher.finish(party_message(
        f"「{party['game']}」组队\n队长：",
        At(party["creator"]),
        f"\n成员（{len(party['members'])}/{party['max_members']} 人）：\n   ",
        *_ats(party["members"]),
        "\n" + ("还差 " + str(remaining) + " 人，发送 /加入 即可加入。" if remaining > 0 else "队伍已满员。") + "\n"
        f"创建时间：{_fmt_time(party['created_at'])}；"
        f"{'已过期' if _now_ts() > party.get('expires_ts', 0) else '过期时间 ' + _fmt_time(party['expires_ts'])}",
        suffix=_suffix("info"),
    ))


# ---- /解散 ----
party_disband = on_command("解散", aliases={"解散队伍", "disband"}, priority=5, block=True)


@party_disband.handle()
async def handle_party_disband(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """解散当前群的开黑队伍（仅创建者可用）。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("解散队伍只能在群聊里用哦～", "warning"))

    gid = str(event.group_id)
    uid = str(event.user_id)

    party = config.get_party(gid)
    if party is None:
        await matcher.finish(cute_reply("本群目前没有活跃的开黑队伍。", "empty"))

    if uid != party["creator"]:
        await matcher.finish(party_message(
            "只有队长 ",
            At(party["creator"]),
            " 才能解散队伍哦～",
            suffix=_suffix("permission"),
        ))

    game = party["game"]
    config.set_party(gid, None)

    await matcher.finish(party_message(
        f"「{game}」队伍已解散。发送 /开黑 游戏名 可重新组队。",
        suffix=_suffix("success"),
    ))


# 后台过期清理（每 5 分钟扫一次）

_CLEANUP_INTERVAL = 5 * 60  # 5 分钟


async def _cleanup_loop():
    """后台循环：定期清理过期队伍。"""
    import asyncio

    while True:
        await asyncio.sleep(_CLEANUP_INTERVAL)
        try:
            removed = config.cleanup_expired()
            if removed and config._DEBUG:
                logger.info(f"[game_party] 后台清理了 {removed} 个过期队伍")
        except Exception as exc:
            logger.warning(f"[game_party] 后台清理出错：{exc}")


# 注册启动钩子：机器人启动后开始后台清理循环
driver = get_driver()
_cleanup_task = BackgroundTask("game-party-cleanup", logger)


@driver.on_startup
async def _start_cleanup():
    """启动时在后台创建清理任务。"""
    _cleanup_task.start(_cleanup_loop)
    logger.info("[game_party] 后台过期清理任务已启动")


@driver.on_shutdown
async def _stop_cleanup():
    """停机时取消清理任务，避免重载后残留旧循环。"""
    await _cleanup_task.stop()
