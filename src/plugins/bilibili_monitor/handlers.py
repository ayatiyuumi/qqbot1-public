"""bilibili_monitor 的命令注册与后台轮询。

导入时注册命令与生命周期钩子。后台有两个独立任务：抓取任务找出新
动态并连同游标落盘，投递任务按队列逐群发送；抓取风控冷却不停止投递。
首次见到订阅只建立当前位置，管理命令写入配置，下一轮自动读取。
"""

from src.bot_core.interaction_text import cute_reply, finish_text

import asyncio

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.background import BackgroundTask
from src.bot_core.qq_ids import parse_qq_number
from src.admin_console import has_admin_role, register_admin_route

from . import api, config, forward
from copy import deepcopy
from src.bot_core import health
from src.bot_core.subscription_config import add_group, remove_group
from src.bot_core.subscription_queue import SubscriptionQueue
from src.bot_core.subscription_commands import save_changes, target_label

_queue = SubscriptionQueue("bilibili_monitor", config, forward._deliver_one, forward._get_bot)
_poll_lock = asyncio.Lock()



# B站返回 -352 后不能继续把剩余订阅逐个请求一遍，否则会让风控持续更久。
# 连续命中时按 1、2、4、8……分钟退避，最多半小时；成功一轮后自动恢复。
_RISK_COOLDOWN_BASE_SECONDS = 60
_RISK_COOLDOWN_MAX_SECONDS = 30 * 60
_risk_failure_streak = 0


def _is_admin(event: MessageEvent) -> bool:
    """订阅写入只能由统一 subscriptions 角色执行。"""
    return has_admin_role(event.user_id, "subscriptions")


def _target_group(event: MessageEvent, parts: list) -> int | None:
    """只有确实省略群号才能取当前群，防止输错参数时意外在本群订退或推送。"""
    if len(parts) == 1 and isinstance(event, GroupMessageEvent):
        return event.group_id
    if len(parts) == 2:
        return parse_qq_number(parts[1])
    return None


async def _poll_once() -> None:
    """一次性检查入口：抓取前后各尝试清队列，并用锁防止重叠抓取。
    """
    async with _poll_lock:
        await _queue.drain()
        try:
            await _fetch_once()
        finally:
            await _queue.drain()


async def _fetch_once() -> None:
    """抓取各订阅，比较上次 guid，把新条目和新游标一起保存。
    本函数不直接发 QQ；首次只有基线，实际发送由独立 SubscriptionQueue 处理。
    """
    cfg = config._load_config()
    subscriptions = config._subscriptions(cfg)
    if not subscriptions:
        return
    if forward._get_bot() is None:
        logger.debug("[bili] 机器人尚未连接，本轮跳过")
        return

    # 先验证投递日志。损坏时停止抓取，不能用空游标重新建立基线。
    config._load_state()
    had_failure = False
    attempted = False
    for sub in deepcopy(subscriptions):
        uid = str(sub.get("uid") or "").strip()
        name = (sub.get("name") or uid or "UP主").strip()
        if not uid and not name:
            continue
        if not uid:
            logger.warning(f"[bili] 订阅 {name} 没填 uid，跳过")
            continue

        try:
            attempted = True
            items = await api._fetch_dynamics(uid)
        except api.BilibiliRiskControlError as exc:
            had_failure = True
            health.record("bilibili_monitor", "fetch", ok=False, error=exc)
            # 交给外层循环统一冷却，并停止请求本轮剩余 UP主。
            raise
        except Exception as exc:
            had_failure = True
            health.record("bilibili_monitor", "fetch", ok=False, error=exc)
            logger.warning(f"[bili] 获取 {name} 的动态失败：{type(exc).__name__}")
            continue
        _record_dynamics(sub, uid, name, items)

    if attempted and not had_failure:
        health.record("bilibili_monitor", "fetch")


def _new_dynamics(valid: list, previous: str) -> list:
    """接口从新到旧。旧游标不在本页时最多补十条，按时间正序入队。"""
    for index, item in enumerate(valid):
        if api._item_id(item) == previous:
            return valid[:index][::-1]
    return valid[:10][::-1]


def _record_dynamics(sub: dict, uid: str, name: str, items: list) -> None:
    """网络等待期间其他任务可能确认了发送。重新读取最新日志，再同步写入。"""
    state = config._load_state()
    last_guid = state.setdefault("last_guid", {})
    valid = [item for item in items if api._item_id(item)]
    if not valid:
        return

    # 旧版状态曾以 UP 主名称作键；优先读 UID，兼容旧数据后统一写回 UID。
    previous = last_guid.get(uid) or last_guid.get(name)
    if previous is None:
        # 初次启动只记住最新一条，避免把账号现有的全部历史动态推到群里。
        last_guid[uid] = api._item_id(valid[0])
        config._save_state(state)
        logger.info(f"[bili] 首次订阅 {name}，已记录基线，不发送历史动态")
        return

    new_items = _new_dynamics(valid, previous)
    last_guid[uid] = api._item_id(valid[0])
    if not new_items:
        config._save_state(state)
        return

    logger.info(f"[bili] {name} 有 {len(new_items)} 条新动态")
    _queue.enqueue(state, sub, new_items)
    config._save_state(state)


async def _poll_loop() -> None:
    """常驻抓取循环，风控时停止本轮并指数冷却，投递任务仍独立工作。
    """
    global _risk_failure_streak
    await asyncio.sleep(15)
    while True:
        interval = config._poll_interval(config._load_config())
        try:
            async with _poll_lock:
                await _fetch_once()
            health.record("bilibili_monitor", "poll")
        except api.BilibiliRiskControlError as exc:
            _risk_failure_streak += 1
            cooldown = min(
                _RISK_COOLDOWN_BASE_SECONDS * (2 ** (_risk_failure_streak - 1)),
                _RISK_COOLDOWN_MAX_SECONDS,
            )
            logger.warning(
                f"[bili] {exc}；本轮已停止，{cooldown} 秒后重试"
            )
            await asyncio.sleep(max(interval, cooldown))
            continue
        except Exception as exc:
            health.record("bilibili_monitor", "poll", ok=False, error=exc)
            logger.warning(f"[bili] 轮询出错：{type(exc).__name__}")
        else:
            _risk_failure_streak = 0
        await asyncio.sleep(interval)


driver = get_driver()
_poll_task = BackgroundTask("bilibili-monitor-poll", logger)
_delivery_task = BackgroundTask("bilibili_monitor-delivery", logger)


@driver.on_startup
async def _start_polling() -> None:
    """分别启动抓取与投递任务，BackgroundTask 防重复创建同名任务。
    """
    _poll_task.start(_poll_loop)
    _delivery_task.start(_queue.run)


@driver.on_shutdown
async def _stop_polling() -> None:
    """停机同时取消两项后台任务并等待结束，避免留在途轮询。
    """
    await asyncio.gather(_poll_task.stop(), _delivery_task.stop())


_SUBSCRIBE_COMMAND = "bili sub"


async def _admin_digest(event: MessageEvent, matcher: Matcher, raw_text: str):
    from src.bot_core.digest_admin import handle_setting
    await handle_setting(config, "bili", event, matcher, raw_text)


register_admin_route("bili digest", "subscriptions", _admin_digest)


async def _resolve_subscription(cfg: dict, key: str, matcher: Matcher):
    try:
        return config._find_sub(cfg, key)
    except config.AmbiguousNameError as exc:
        await matcher.finish(cute_reply(str(exc), "warning"))


async def handle_subscribe(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """确认权限与群号，再解析 UID、添加群目标并生成新订阅代次标记。
    """
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply(f"用法：/{_SUBSCRIBE_COMMAND} UID或UP主名 [群号]，例如 /{_SUBSCRIBE_COMMAND} 示例UP主", "usage"))
    if not _is_admin(event):
        await matcher.finish(cute_reply("只有管理员可以管理订阅。", "permission"))
    group_id = _target_group(event, parts)
    if group_id is None:
        await matcher.finish(cute_reply(f"请填写有效群号，私聊不能省略：/{_SUBSCRIBE_COMMAND} UP主名 群号", "usage"))

    uid, error = await api._resolve_uid(parts[0])
    if error:
        await matcher.finish(cute_reply(error, "info"))
    cfg = config._load_config()
    cfg.setdefault("subscriptions", [])
    sub = config._find_sub(cfg, uid)
    if sub is None:
        sub = {"uid": uid, "name": parts[0], "feed_url": "", "groups": []}
        cfg["subscriptions"].append(sub)
    if not add_group(sub, group_id):
        await matcher.finish(cute_reply(f"群 {group_id} 已经在订阅这个 UP主 了，无需重复添加。", "info"))
    await save_changes(matcher, config._save_config, cfg)
    await matcher.finish(
        cute_reply(f"已订阅 {sub.get('name')}（UID {uid}），更新会推送到群 {group_id}。\n"
        f"RSS 地址：{'已配置' if config._feed_url(sub) else '未配置'}", "success")
    )


_UNSUBSCRIBE_COMMAND = "bili unsub"


async def handle_unsubscribe(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """只移除目标群，账号已没有目标群时删除整条订阅。
    """
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply(f"用法：/{_UNSUBSCRIBE_COMMAND} UID或UP主名 [群号]", "usage"))
    if not _is_admin(event):
        await matcher.finish(cute_reply("只有管理员可以管理订阅。", "permission"))
    group_id = _target_group(event, parts)
    if group_id is None:
        await matcher.finish(cute_reply(f"请填写有效群号，私聊不能省略：/{_UNSUBSCRIBE_COMMAND} UP主名 群号", "usage"))
    cfg = config._load_config()
    sub = await _resolve_subscription(cfg, parts[0], matcher)
    if sub is None:
        await matcher.finish(cute_reply("没有订阅这个 UP主。", "empty"))
    if not remove_group(cfg, sub, group_id):
        await matcher.finish(cute_reply(f"群 {group_id} 本来就没订阅这个 UP主。", "info"))
    await save_changes(matcher, config._save_config, cfg)
    await matcher.finish(cute_reply(f"已取消群 {group_id} 对这个 UP主 的订阅。", "success"))


async def _admin_subscribe(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /bili sub 的参数交给已验证的订阅业务逻辑。"""
    await handle_subscribe(event, matcher, Message(raw_text))


async def _admin_unsubscribe(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /bili unsub 的参数交给已验证的取消订阅业务逻辑。"""
    await handle_unsubscribe(event, matcher, Message(raw_text))


register_admin_route("bili sub", "subscriptions", _admin_subscribe)
register_admin_route("bili unsub", "subscriptions", _admin_unsubscribe)


list_cmd = on_command(
    "b站列表", aliases={"B站列表", "bili列表", "blist"}, priority=5, block=True
)


@list_cmd.handle()
async def handle_list(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """读取本地订阅详情或列表，不推进游标，不向订阅群推送更新。
    """
    current = getattr(event, "group_id", None)
    can_manage = _is_admin(event)
    cfg = config._load_config()
    subscriptions = config._subscriptions(cfg)
    name = args.extract_plain_text().strip()
    if name:
        sub = await _resolve_subscription(cfg, name, matcher)
        if sub is None:
            await matcher.finish(cute_reply("没有订阅这个 UP主。", "empty"))
        shown = target_label(sub.get("groups") or [], "bilibili_monitor", current, can_manage)
        await finish_text(
            matcher, cute_reply(f"【B站订阅详情】{sub.get('name')}（UID {sub.get('uid')}）\n"
            f"推送群：{shown}\n"
            f"RSS 地址：{'已配置' if config._feed_url(sub) else '未配置'}", "info")
        )
    if not subscriptions:
        await matcher.finish(cute_reply(f"还没有任何 B站 订阅。用 /{_SUBSCRIBE_COMMAND} UP主名 添加，或编辑 config.json。", "empty"))
    lines = ["【B站订阅列表】", ""]
    for sub in subscriptions:
        name = (sub.get("name") or "?").strip()
        uid = str(sub.get("uid") or "?").strip()
        shown = target_label(sub.get("groups") or [], "bilibili_monitor", current, can_manage)
        lines.append(f"{name}（{uid}）→ {shown}")
    await finish_text(matcher, cute_reply("\n".join(lines), "info"))


test_cmd = on_command(
    "b站测试", aliases={"B站测试", "bili测试", "btest"}, priority=5, block=True
)


@test_cmd.handle()
async def handle_test(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """抓已订阅账号的最新一条并实际发到目标群；不推进后台基线。
    """
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply("用法：/b站测试 UID或UP主名 [群号]", "usage"))
    group_id = _target_group(event, parts)
    if group_id is None:
        await matcher.finish(cute_reply("请填写有效群号，私聊不能省略：/b站测试 UP主名 群号", "usage"))
    if group_id != getattr(event, "group_id", None) and not _is_admin(event):
        await matcher.finish(cute_reply("只有订阅管理员有权限跨群发送测试动态。请在目标群内直接测试。", "permission"))
    cfg = config._load_config()
    sub = await _resolve_subscription(cfg, parts[0], matcher)
    if sub is None:
        await matcher.finish(cute_reply(f"还没有订阅这个 UP主，请先 /{_SUBSCRIBE_COMMAND} 或写进 config.json。", "empty"))
    uid = str(sub.get("uid") or "").strip()
    if not uid:
        await matcher.finish(cute_reply("该订阅没填 uid，请编辑 config.json 补上。", "warning"))

    await matcher.send(cute_reply(f"正在拉取 {sub.get('name')} 的最新动态…", "waiting"))
    try:
        items = await api._fetch_dynamics(uid)
    except Exception:
        await matcher.finish(cute_reply("暂时无法读取动态，请稍后再试。", "error"))
    valid = [item for item in items if api._item_id(item)]
    if not valid:
        await matcher.finish(cute_reply("没抓到任何动态，请检查 UID 是否正确，或 BILIBILI_COOKIE 是否已配置/有效。", "warning"))
    if await forward._send_one(group_id, sub, valid[0]):
        await matcher.finish(cute_reply(f"已把最新一条动态发到群 {group_id}。", "success"))
    await matcher.finish(cute_reply("发送失败，请看机器人日志。", "error"))
