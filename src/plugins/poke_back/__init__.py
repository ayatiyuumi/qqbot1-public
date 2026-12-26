"""「回戳」插件

功能
----
有人在群里 / 私聊里「戳一戳」机器人时，机器人会自动回戳对方一次。
回戳成功后，在原会话尝试发送一张用对方头像制作的表情。

实现方式（重要）
----------------
- 戳一戳在 QQ 里属于「通知事件(notice)」，不是普通消息，所以用 on_notice 监听。
- NapCat 不支持用 [CQ:poke] 这种「消息段」来发戳一戳（会报 retcode=1200
  「消息体无法解析」）。它专门提供了一个接口叫 send_poke，
  所以这里用 bot.call_api("send_poke", ...) 直接调用那个接口。

防刷屏（也是降低风控的一层保险）
--------------------------------
- 同一个聊天、同一个人，在 COOLDOWN_SECONDS 秒内最多只回戳一次。
- 状态只存在内存里，重启机器人后清空（这种小彩蛋不需要持久化）。
"""

# monotonic 只测经过的秒数。校准系统时间不会缩短或延长冷却。
import time

# on_notice：注册「收到通知事件就触发」的响应器。
#   戳一戳属于「通知事件(notice)」，不是普通消息(message)，
#   所以用 on_notice，而不是 on_message。
# PokeNotifyEvent：戳一戳通知事件类型（用来判断是不是戳我、谁戳的）。
# Bot：机器人对象，用来调用 NapCat 提供的 send_poke 接口。
from nonebot import on_notice
from nonebot.adapters.onebot.v11 import Bot, Message, MessageSegment, PokeNotifyEvent
from nonebot.log import logger

from src.group_settings_access import should_skip_push


# 可改配置（改完要重启机器人才能生效）

# 同一个人两次回戳之间的最小间隔（秒）。
#   设大一点（比如 60）更稳；设成 0 表示不限制（每次被戳都回一次）。
COOLDOWN_SECONDS = 30

# 排查开关：True 时会把「回戳」动作打到日志；排查完改回 False，避免日志刷屏。
_DEBUG = False


# 状态：记录每个「机器人 + 聊天 + 人」最近一次回戳的时间
# 结构：{ 标识: 上次回戳的单调时钟读数(秒) }
# 机器人账号相同时，群聊按群号和用户区分，私聊只按用户区分。
# 只存内存，重启清空。
_last_poke: dict[str, float] = {}


def _poke_key(event: PokeNotifyEvent) -> str:
    """同一个人戳不同机器人、不同群或私聊时，各自独立冷却。"""
    account = getattr(event, "self_id", "")
    if event.group_id is not None:
        return f"{account}_group_{event.group_id}_{event.user_id}"
    return f"{account}_private_{event.user_id}"


# 注册响应器 + 主逻辑

# on_notice：收到任何通知事件都会进这里（无需 @ 机器人）。
#   handler 的参数类型写成 PokeNotifyEvent，NoneBot 会自动只把
#   「戳一戳通知」传给这个函数，其它通知（撤回、进群等）不会进来。
# block=False：本插件只「旁听」，不拦截，不影响其它任何插件。
poke_back = on_notice(priority=10, block=False)


def _reserve(key: str) -> bool:
    """先记录再发送。按写入顺序移除已过期的记录，不长期保存来过的每个账号。"""
    now = time.monotonic()
    while _last_poke:
        oldest = next(iter(_last_poke))
        if now - _last_poke[oldest] < COOLDOWN_SECONDS:
            break
        del _last_poke[oldest]
    if key in _last_poke:
        return False
    _last_poke[key] = now
    return True


async def _send_avatar_meme(event: PokeNotifyEvent, bot: Bot) -> None:
    """通知不会经过普通命令的权限检查，发图前单独检查群设置。"""
    try:
        if event.group_id is not None and should_skip_push(event.group_id, "poke_back"):
            return

        # 表情插件不可用时，回戳仍可独立工作。共享函数负责模板、头像和发图权限。
        from src.bot_core.avatar_meme import make_avatar_meme

        image = await make_avatar_meme(bot, event)
        if not image:
            return

        # PokeNotifyEvent 没有普通消息的 message_id，明确发回原群或原私聊。
        message = Message(MessageSegment.image(image))
        if event.group_id is not None:
            await bot.send_group_msg(group_id=event.group_id, message=message)
        else:
            await bot.send_private_msg(user_id=event.user_id, message=message)
    except Exception as exc:
        # QQ 可能已经收到图片，失败后不重发，也不向群里发送报错。
        logger.debug(f"[poke_back] 跳过头像表情：{type(exc).__name__}")


# 处理 OneBot notice 中针对机器人的戳一戳，冷却按会话和发起人分别记录。
# 调用 NapCat 的 send_poke 接口而非发送 CQ:poke 文字；调用失败记日志，避免重复回戳刷屏。
@poke_back.handle()
async def handle_poke(event: PokeNotifyEvent, bot: Bot):
    # 1) 只处理「戳我」的戳一戳。
    #    is_tome() 的意思就是「被戳的人 == 机器人自己」。
    #    别人互戳时 target_id 不是 self_id，直接忽略。
    if not event.is_tome() or event.user_id == getattr(event, "self_id", None):
        return

    if not _reserve(_poke_key(event)):
        return

    # 拼 send_poke 接口需要的参数。
    #    - user_id：必填，谁戳的我（也就是要回戳给谁）。
    #    - 群聊时还要带 group_id（在哪个群回戳）和 target_id（戳谁）。
    #      私聊时不用带这两个，只给 user_id 即可。
    params = {"user_id": str(event.user_id)}
    if event.group_id is not None:
        params["group_id"] = str(event.group_id)
        params["target_id"] = str(event.user_id)

    # 调用 NapCat 的 send_poke 接口真正执行「戳一戳」。
    try:
        await bot.call_api("send_poke", **params)
    except Exception as exc:
        # 发送失败只记日志，不让机器人因为回戳失败而崩掉。
        logger.warning(f"[poke_back] 回戳失败：{type(exc).__name__}")
        return

    if _DEBUG:
        where = f"群 {event.group_id}" if event.group_id is not None else "私聊"
        logger.info(f"[poke_back] 回戳 {event.user_id}（{where}）")

    await _send_avatar_meme(event, bot)
