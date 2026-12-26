"""reminders 的命令注册、后台轮询与通知发送。

集中放：/提醒 命令、/我的提醒、/取消提醒，以及后台轮询循环。
也监听自然语言中的"X分钟后提醒我"等表达。

本插件主线：时间表达 → time_parser 规则解析 → 保存提醒 → 后台找已到期提醒 → 发送后更新周期或触发记录。
先读 handle_ 开头的用户入口，再按它调用的配置/解析函数向下看；后台循环放在文件后部。
注册函数不等于立即执行：命令等待消息，启动回调才负责开启长期任务。
"""

from src.bot_core.interaction_text import cute_reply, literal_message

import asyncio
import time
from datetime import datetime

from nonebot import get_driver, on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.background import BackgroundTask
from src.bot_core.command_args import record_number
from src.bot_core.qq_outbound import connected_bot as _get_bot
from src.bot_core.left_group import drop_push_target, is_left_group_error
from src.command_catalog import split_help_text

from src.bot_core.beijing_time import BEIJING as _TZ
from src.bot_core.qq_mentions import addressed_to_bot

from . import config, time_parser
from .notice import build_reminder_notice, clip_notice_text

# group_settings 的共用检查工具（后台触发提醒前判断目标群是否禁用本插件）。
try:
    from src.group_settings_access import is_plugin_disabled as _gs_plugin_disabled
except Exception:  # group_settings 未部署时优雅降级，不检查
    def _gs_plugin_disabled(gid, plugin):
        return False


# 工具函数

def _fmt_ts(ts: float) -> str:
    """时间戳转可读中文时间。"""
    dt = datetime.fromtimestamp(ts, tz=_TZ)
    return dt.strftime("%m月%d日 %H:%M")


# 命令一：/提醒 —— 手动创建提醒

remind = on_command("提醒", aliases={"remind", "定时提醒", "闹钟"}, priority=5, block=True)


@remind.handle()
async def handle_remind(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """手动创建提醒：/提醒 明天9点 开会"""
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(
            cute_reply("用法：/提醒 时间 内容\n"
            "例如：/提醒 明天9点 开会\n"
            "      /提醒 30分钟后 收菜\n"
            "      /提醒 每天 14:30 喝水\n"
            "      /提醒 每周四20点 看免费游戏", "usage")
        )

    parsed = time_parser.parse_reminder_message(text)
    if parsed is None:
        # 尝试直接解析整个文本为时间
        time_result = time_parser.parse_time(text)
        if time_result:
            await matcher.finish(
                cute_reply(f"识别到时间 {time_result['parsed_text']}，但缺少提醒内容。\n"
                f"请用「/提醒 时间 内容」格式，例如：/提醒 明天9点 开会", "usage")
            )
        await matcher.finish(
            cute_reply("没识别到时间，请用更明确的说法。\n"
            "支持：30分钟后 / 明天下午3点半 / 每天14:30 / 下周四 / 每周四20点 / 12月8日9点\n"
            "例如：/提醒 明天9点 开会", "usage")
        )

    content = parsed.get("content", text)
    if not content:
        await matcher.finish(cute_reply("请填写提醒内容，例如：/提醒 明天9点 开会", "usage"))

    await _save_and_confirm(event, matcher, parsed)


async def _save_and_confirm(event: MessageEvent, matcher: Matcher, parsed: dict) -> None:
    """两个入口共用同一次保存。写盘成功后才向用户提供有效编号。"""
    content = parsed["content"]
    if parsed["trigger_ts"] < time.time() - 1:
        await matcher.finish(cute_reply("这个时间已经过了，请填写还没到的时间。", "usage"))
        return
    gid = str(event.group_id) if isinstance(event, GroupMessageEvent) else None
    reminder = {
        "user_id": str(event.user_id),
        "group_id": gid,
        "content": content,
        "trigger_ts": parsed["trigger_ts"],
        "cron": parsed.get("cron"),
        "fired": False,
        "created_at": time.time(),
    }
    try:
        result = config.add_reminder(reminder)
    except (OSError, ValueError) as exc:
        logger.warning(f"[reminders] 创建失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("提醒没能保存，请稍后重试或联系管理员检查提醒文件。", "error"))
        return

    cron_label = "（周期提醒）" if result.get("cron") else ""
    await matcher.finish(literal_message(cute_reply(
        f"已设置提醒{cron_label}\n"
        f"内容：{clip_notice_text(content)}\n"
        f"时间：{parsed['parsed_text']}\n"
        f"编号：#{result['id']}。发送 /我的提醒 查看当前会话的提醒。", "success",
    )))


# 命令二：/我的提醒 —— 查看自己的提醒

my_reminders = on_command("我的提醒", aliases={"提醒列表", "myreminders"}, priority=5, block=True)


@my_reminders.handle()
async def handle_my_reminders(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """查看自己的提醒列表。"""
    uid = str(event.user_id)
    gid = str(event.group_id) if isinstance(event, GroupMessageEvent) else None

    # 群聊里只看本群的提醒，私聊里看所有私聊提醒
    if gid:
        reminders = config.list_reminders(uid, gid)
        scope = "本群"
    else:
        reminders = config.list_reminders(uid)
        scope = "你的私聊"

    if not reminders:
        await matcher.finish(cute_reply(f"{scope}还没有提醒。发送 /提醒 时间 内容 来创建。", "empty"))

    lines = [f"{scope}提醒列表："]
    for r in reminders:
        status = "已完成" if r.get("fired") else "待触发"
        cron_label = "，周期" if r.get("cron") else ""
        lines.append(
            f"  #{r['id']}（{status}{cron_label}）{clip_notice_text(str(r.get('content') or ''))}"
            f" — {_fmt_ts(r['trigger_ts'])}"
        )
    lines.append("发送 /取消提醒 编号 来删除提醒，编号可带 #")
    parts = split_help_text(cute_reply("\n".join(lines), "info"))
    for part in parts[:-1]:
        await matcher.send(literal_message(part))
    await matcher.finish(literal_message(parts[-1]))


# 命令三：/取消提醒 —— 删除提醒

cancel_remind = on_command("取消提醒", aliases={"删除提醒", "cancelremind"}, priority=5, block=True)


@cancel_remind.handle()
async def handle_cancel_remind(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """取消一条提醒：/取消提醒 编号"""
    text = args.extract_plain_text().strip()
    uid = str(event.user_id)

    if not text:
        await matcher.finish(cute_reply("用法：/取消提醒 编号\n编号见 /我的提醒 列表。", "usage"))

    rid = record_number(text)
    if rid is None:
        await matcher.finish(cute_reply(
            "请一次填写一个有效编号，例如 /取消提醒 #1。发送 /我的提醒 查看编号。", "usage",
        ))
        return

    try:
        removed = config.remove_reminder(rid, uid)
    except (OSError, ValueError) as exc:
        logger.warning(f"[reminders] 取消失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("取消失败，原提醒仍然有效。请稍后重试或联系管理员。", "error"))
        return
    if removed:
        await matcher.finish(cute_reply(f"已删除提醒 #{rid}。", "success"))
    else:
        await matcher.finish(cute_reply(f"没找到你的提醒 #{rid}，请用 /我的提醒 确认编号。", "empty"))


# 自然语言监听：从消息中识别"X分钟后提醒我"等

# 只监听群聊中 @ 机器人的消息，以及所有私聊消息
async def _is_at_bot_or_private(event: MessageEvent) -> bool:
    return addressed_to_bot(event)


async def _is_reminder_message(event: MessageEvent) -> bool:
    """规则函数：这条消息是否「确实是要设提醒」的自然语言。

    必须同时满足：
    1. 不是斜杠命令（/提醒 已由 on_command 处理）
    2. 私聊，或群聊里 @ 了机器人
    3. 明确说“提醒我”并写了时间，写错时给出用法。“时间 内容”只用于 /提醒。

    用 rule 而非在 handler 里判断，是因为命中后要 block=True，
    阻止 ai_chat 再对同一句「30分钟后提醒我收菜」回一遍自然对话。
    """
    text = event.get_plaintext().strip()
    if "提醒我" not in text or text.startswith("/"):
        return False
    if not await _is_at_bot_or_private(event):
        return False
    parsed = time_parser.parse_reminder_message(text)
    if parsed is None:
        return time_parser.looks_like_request(text)
    return bool(parsed.get("content"))


natural_remind = on_message(rule=_is_reminder_message, priority=10, block=True)


@natural_remind.handle()
async def handle_natural_remind(event: MessageEvent, bot: Bot, matcher: Matcher):
    """与 /提醒 共用校验和确认。普通聊天不会自动写入提醒。"""
    parsed = time_parser.parse_reminder_message(event.get_plaintext().strip())
    if not parsed or not parsed.get("content"):
        await matcher.finish(cute_reply(
            "这次没有设置提醒。请写清时间和内容，例如「明天下午3点半提醒我开会」。"
            "午夜请写明日期和 00:00。", "usage",
        ))
        return
    await _save_and_confirm(event, matcher, parsed)


# 后台轮询：检查到期提醒并发送通知

# QQ 已接受消息但磁盘写入暂时失败时，后续轮询只补写完成状态。
# 保存原记录对象，不能只按编号判断，否则可能误伤用户同号新建的提醒。
_delivered: dict[int, dict] = {}


def _complete_delivery(reminder: dict) -> None:
    rid = reminder["id"]
    try:
        config.mark_fired(rid, expected=reminder)
    except (OSError, ValueError) as exc:
        _delivered[rid] = reminder
        logger.warning(f"[reminders] 提醒 #{rid} 已发出，等待补写状态：{type(exc).__name__}")
    else:
        _delivered.pop(rid, None)



async def _poll_loop():
    """后台循环：每 POLL_INTERVAL 秒检查一次是否有提醒到期。"""
    while True:
        await asyncio.sleep(config.POLL_INTERVAL)
        try:
            now = time.time()
            due = config.get_due_reminders(now)

            for rid, old in list(_delivered.items()):
                if not config.is_current_reminder(old):
                    _delivered.pop(rid, None)
            for r in due:
                try:
                    await _fire_reminder(r, now)
                except Exception as exc:
                    logger.warning(f"[reminders] 单条提醒处理失败：{type(exc).__name__}")

            # 清理已触发的旧提醒（非周期提醒保留 1 小时后清理）
            config.remove_fired_older_than(3600)

        except Exception as exc:
            logger.warning(f"[reminders] 后台轮询出错：{exc}")


# 到期提醒在本群禁用时跳过，并消费本次触发；群安静模式不拦这个用户主动建立的提醒。
# 群消息仅 @ 创建者；是否更新下次周期/标记已触发由提醒记录管理，不靠内存计时器保证重启恢复。
async def _fire_reminder(reminder: dict, now: float):
    """触发一条提醒：发送通知并标记已触发。"""
    # 逐条发送需要等待 QQ。等待前一条期间，用户可能取消后一条并新建同号提醒；
    # 到期列表仍持有旧对象，发送前必须核对它没有被删除或替换。
    if not config.is_current_reminder(reminder):
        return
    if _delivered.get(reminder["id"]) is reminder:
        _complete_delivery(reminder)
        return
    # 检查本群是否禁用了 reminders 插件（group_settings 只拦消息事件，
    # 拦不住后台任务，所以这里要在发送前再查一次，做防御性检查）。
    gid = reminder.get("group_id")
    if gid and _gs_plugin_disabled(gid, "reminders"):
        config.mark_fired(reminder["id"], expected=reminder)
        logger.info(f"[reminders] 群 {gid} 已禁用 reminders，跳过提醒 #{reminder['id']}")
        return

    bot = _get_bot()
    if bot is None:
        logger.warning("[reminders] 没有可用的机器人实例，跳过提醒")
        return

    uid = int(reminder["user_id"])
    gid = reminder.get("group_id")
    content = clip_notice_text(str(reminder.get("content") or ""))
    rid = reminder["id"]

    # 构建消息
    delay = now - reminder["trigger_ts"]
    prefix = ""
    if delay > config.MISSED_GRACE:
        prefix = f"[延迟 {int(delay // 60)} 分钟] "

    cron_label = "（周期提醒）" if reminder.get("cron") else ""
    msg = (
        f"{prefix}提醒{cron_label} #{rid}\n"
        f"内容：{content}\n"
        f"原定时间：{_fmt_ts(reminder['trigger_ts'])}"
    )

    try:
        notice = build_reminder_notice(msg, user_id=uid, group=bool(gid))
        async with asyncio.timeout(30):
            if gid:
                await bot.send_group_msg(group_id=int(gid), message=notice)
            else:
                await bot.send_private_msg(user_id=uid, message=notice)
    except Exception as exc:
        if gid and is_left_group_error(exc):
            drop_push_target(gid)
            logger.warning(f"[reminders] 群 {gid} 已不在群内，已摘掉该群提醒")
            return
        logger.warning(f"[reminders] 发送提醒 #{rid} 失败：{type(exc).__name__}")
        return

    _complete_delivery(reminder)
    if config._DEBUG:
        logger.info(f"[reminders] 已触发提醒 #{rid}")


# 注册启动钩子
driver = get_driver()
_poll_task = BackgroundTask("reminders-poll", logger)


@driver.on_startup
async def _start_poll():
    """启动时创建后台轮询任务。"""
    _poll_task.start(_poll_loop)
    logger.info("[reminders] 后台提醒轮询已启动")


@driver.on_shutdown
async def _stop_poll():
    """停机时取消轮询任务。"""
    await _poll_task.stop()
