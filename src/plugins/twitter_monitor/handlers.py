"""twitter_monitor 的命令注册与后台轮询。

集中放：管理命令（订阅/取消/列表/测试）的响应器注册、权限与参数解析，
以及后台「定时拉 RSS → 转发新推文」的轮询循环。

后台分为抓取和投递两个任务：抓取找新推文，过滤无图条目后把游标
与待发事件一起保存；独立队列执行发送和重试。管理员入口负责角色检查，
普通列表沿用项目白名单。昵称搜索只展示候选，明确账号后才写入订阅。
"""
# asyncio：跑后台轮询循环（创建协程任务、sleep 间隔）
from src.bot_core.interaction_text import cute_reply, finish_text

import asyncio
import time

# get_driver：注册启动钩子；on_command：注册「命令」响应器
from nonebot import get_driver, on_command
# GroupMessageEvent / MessageEvent / Message：OneBot V11 的类型（判断群聊、取群号、解析命令参数）
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.typing import T_State

from src.bot_core.background import BackgroundTask
from src.bot_core.qq_ids import parse_qq_number
from src.admin_console import has_admin_role, register_admin_route

from . import config, feed, forward, names, user_search
from copy import deepcopy
from src.bot_core import health
from src.bot_core.subscription_config import add_group, remove_group
from src.bot_core.subscription_queue import SubscriptionQueue
from src.bot_core.subscription_commands import save_changes, target_label

_queue = SubscriptionQueue("twitter_monitor", config, forward._deliver_one, forward._get_bot)
_poll_lock = asyncio.Lock()
# 同一个账号连续失败时少刷日志。年龄限制是账号设置问题，半小时内不再请求。
_feed_fail_streak: dict[str, int] = {}
_feed_retry_after: dict[str, float] = {}
_AGE_RETRY_SECONDS = 30 * 60


def _note_feed_ok(screen_name: str) -> None:
    """这一轮拉到了，清掉连续失败和暂停。"""
    _feed_fail_streak.pop(screen_name, None)
    _feed_retry_after.pop(screen_name, None)


def _log_feed_error(screen_name: str, exc: Exception) -> None:
    """写出 RSSHub 返回的原因。瞬时失败每 10 次记一条，年龄限制改为暂停后再试。"""
    streak = _feed_fail_streak.get(screen_name, 0) + 1
    _feed_fail_streak[screen_name] = streak
    reason = feed.error_summary(exc)
    if "年龄限制" in reason:
        _feed_retry_after[screen_name] = time.time() + _AGE_RETRY_SECONDS
        logger.warning(
            f"[twitter] 获取 {screen_name} 的 RSS 失败：{reason}。"
            f"{_AGE_RETRY_SECONDS // 60} 分钟内不再请求"
        )
        return
    if streak == 1 or streak % 10 == 0:
        logger.warning(
            f"[twitter] 获取 {screen_name} 的 RSS 失败（连续 {streak} 次）：{reason}"
        )



# 命令辅助：权限与目标群号解析

def _is_admin(event: MessageEvent) -> bool:
    """判断发命令的人能不能管理订阅。

    群聊、私聊都按 subscriptions 角色检查。
    """
    return has_admin_role(event.user_id, "subscriptions")


def _same_subscription(previous: dict, current: dict, gid: int) -> bool:
    """来源地址或该群的订阅令牌已更换时，先让管理员确认最新关系。"""
    key = str(gid)
    return (
        (previous.get("feed_url") or "") == (current.get("feed_url") or "")
        and previous.get("target_tokens", {}).get(key, "") == current.get("target_tokens", {}).get(key, "")
    )


def _name_and_group(event: MessageEvent, args: Message) -> tuple[str, int | None]:
    """昵称可含空格。@账号和链接后如有参数，必须是唯一、有效的群号。"""
    parts = args.extract_plain_text().split()
    if not parts:
        return "", None
    if len(parts) > 1:
        direct = names._is_account_input(parts[0])
        if direct and len(parts) != 2:
            return parts[0], None
        if direct or parts[-1].lstrip("+-").isdigit():
            return " ".join(parts[:-1]), parse_qq_number(parts[-1])
    return " ".join(parts), event.group_id if isinstance(event, GroupMessageEvent) else None


async def _resolve_subscription(cfg: dict, name: str, matcher: Matcher):
    """昵称重名时明确列出候选，不选中任意一个订阅执行操作。"""
    try:
        return await names._resolve_sub(cfg, name)
    except names.AmbiguousNameError as exc:
        await matcher.finish(cute_reply(str(exc), "warning"))


# 后台轮询（核心）

async def _poll_once() -> None:
    async with _poll_lock:
        await _queue.drain()
        try:
            await _fetch_once()
        finally:
            await _queue.drain()


async def _fetch_once() -> None:
    """跑一轮：对每个订阅拉 RSS，把带图的新推文和游标一起写入队列。"""
    cfg = config._load_config()
    subs = config._subscriptions(cfg)
    if not subs:
        return

    # 机器人还没连上就先不跑，避免「连不上时还把基线推进去」导致漏发
    if forward._get_bot() is None:
        logger.debug("[twitter] 机器人尚未连接，本轮跳过")
        return

    # 先验证投递日志。损坏时停止抓取，不能用空游标重新建立基线。
    config._load_state()
    had_failure = False
    attempted = False
    for sub in deepcopy(subs):
        screen_name = (sub.get("screen_name") or "").strip().lstrip("@")
        if not screen_name:
            continue

        feed_url = config._feed_url(sub)
        if not feed_url:
            logger.warning(
                f"[twitter] 订阅 {screen_name} 既没填 feed_url，config 里也没填 rsshub_base，跳过"
            )
            continue
        if _feed_retry_after.get(screen_name, 0) > time.time():
            continue

        try:
            attempted = True
            items = await feed._fetch_feed(feed_url)
        except Exception as exc:
            had_failure = True
            health.record("twitter_monitor", "fetch", ok=False, error=exc)
            _log_feed_error(screen_name, exc)
            continue
        _note_feed_ok(screen_name)

        _record_tweets(sub, screen_name, items)

    if attempted and not had_failure:
        health.record("twitter_monitor", "fetch")


def _record_tweets(sub: dict, screen_name: str, items: list) -> None:
    """网络等待期间其他任务可能确认了发送。重新读取最新日志，再同步写入。"""
    state = config._load_state()
    last_id = state.setdefault("last_id", {})
    names._remember_name(sub, items)

    # RSS 返回顺序可能变化。用数字 ID 排序，避免字符串排序把 10 放在 9 前面。
    valid = sorted((it for it in items if it.get("status_id")), key=lambda it: int(it["status_id"]))
    if not valid:
        return

    prev = last_id.get(screen_name)

    # 第一次订阅：只记录「当前最新ID」当基线，不发历史推文，避免刷屏
    if prev is None:
        last_id[screen_name] = valid[-1]["status_id"]
        config._save_state(state)
        logger.info(
            f"[twitter] 首次订阅 {screen_name}，已记录基线 {valid[-1]['status_id']}，不发送历史推文"
        )
        return

    # 找出比上次更新ID更大的新推文
    new_items = [it for it in valid if int(it["status_id"]) > int(prev)]

    # RSSHub 缓存或故障恢复可能暂时返回更旧的列表。已确认的位置只能
    # 向前推进；若倒退，下一次正常列表会把已经发过的推文重新入队。
    last_id[screen_name] = str(max(int(prev), int(valid[-1]["status_id"])))
    if not new_items:
        config._save_state(state)
        return

    # 本插件只推送带图条目；纯文字仍推进游标，之后不会作为历史补发。
    image_items = [it for it in new_items if it.get("images")]
    skipped = len(new_items) - len(image_items)
    if skipped > 0:
        logger.info(
            f"[twitter] {screen_name} 有 {len(new_items)} 条新推文，"
            f"其中 {skipped} 条纯文字已跳过，{len(image_items)} 条带图将发送"
        )

    _queue.enqueue(state, sub, image_items)
    config._save_state(state)


async def _poll_loop() -> None:
    """后台常驻循环：启动稍等十几秒（等机器人连上 + RSSHub 起来），之后每隔一段时间轮询一次。"""
    await asyncio.sleep(15)
    while True:
        cfg = config._load_config()
        interval = config._poll_interval(cfg)
        try:
            async with _poll_lock:
                await _fetch_once()
            health.record("twitter_monitor", "poll")
        except Exception as exc:  # noqa: BLE001 —— 任何异常都不让循环退出
            health.record("twitter_monitor", "poll", ok=False, error=exc)
            logger.warning(f"[twitter] 轮询出错：{type(exc).__name__}")
        await asyncio.sleep(interval)


# 机器人启动完成后，在后台跑起轮询循环
driver = get_driver()
_poll_task = BackgroundTask("twitter-monitor-poll", logger)
_delivery_task = BackgroundTask("twitter_monitor-delivery", logger)


@driver.on_startup
async def _start_polling() -> None:
    _poll_task.start(_poll_loop)
    _delivery_task.start(_queue.run)


@driver.on_shutdown
async def _stop_polling() -> None:
    await asyncio.gather(_poll_task.stop(), _delivery_task.stop())


# 管理命令

# /twitter sub 博主名 [群号]   订阅（群里默认当前群）
_SUBSCRIBE_COMMAND = "twitter sub"


async def _admin_digest(event: MessageEvent, matcher: Matcher, raw_text: str):
    from src.bot_core.digest_admin import handle_setting
    await handle_setting(config, "twitter", event, matcher, raw_text)


register_admin_route("twitter digest", "subscriptions", _admin_digest)


def _candidate_text(nickname: str, profiles: list[dict], gid: int) -> str:
    """资料仅供选人；只有用户随后输入 @账号名才会写入订阅。"""
    lines = [f"【昵称搜索】{nickname}",
             f"本页找到 {len(profiles)} 个候选，展示前 {min(len(profiles), 8)} 个。",
             "完全同名的账号优先；以下是搜索候选，并非全部同名用户。"]

    # 缺失计数显示未知，实际整数按千位分隔格式展示；未知不等于零。
    def count(value):
        return f"{value:,}" if isinstance(value, int) else "未知"

    def short(value, limit):
        text = " ".join(str(value or "").split())
        return text[:limit] + ("…" if len(text) > limit else "")

    for index, user in enumerate(profiles[:8], 1):
        flags = " · 认证" if user.get("verified") else ""
        flags += " · 私密账号" if user.get("protected") else ""
        lines.extend([
            "",
            f"{index}. {short(user['name'], 60)}（@{user['screen_name']}）{flags}",
            f"粉丝 followers：{count(user.get('followers'))} · 关注：{count(user.get('following'))} · 推文：{count(user.get('posts'))}",
            f"简介：{short(user.get('description'), 120) or '未填写'}",
        ])
        if user.get("location"):
            lines.append(f"地区：{short(user['location'], 50)}")
        lines.append(f"主页：https://x.com/{user['screen_name']}")
    lines.extend(["", f"选好后输入：/{_SUBSCRIBE_COMMAND} @账号名 {gid}", "昵称搜索不会自动添加订阅。"])
    return "\n".join(lines)


# 有 @ 或账户链接时按账号名处理；裸文字作为昵称搜索，展示候选后要求用户再次明确账号。
# 确认账号与群后保存订阅并旋转目标 token；候选搜索本身不会写入订阅。
async def handle_subscribe(
    event: MessageEvent, matcher: Matcher, args: Message = CommandArg()
):
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply(f"用法：/{_SUBSCRIBE_COMMAND} @账号名 [群号] 直接订阅；不带 @ 输入昵称则搜索候选。", "usage"))

    name, gid = _name_and_group(event, args)
    if not _is_admin(event):
        await matcher.finish(cute_reply("只有管理员可以管理订阅。", "permission"))

    if gid is None:
        await matcher.finish(cute_reply(f"请填写有效群号，私聊不能省略：/{_SUBSCRIBE_COMMAND} 博主名 群号", "usage"))

    cfg = config._load_config()
    cfg.setdefault("subscriptions", [])

    if not names._is_account_input(name):
        await matcher.send(cute_reply(f"正在搜索昵称“{name}”的用户资料…", "waiting"))
        await names._refresh_missing(cfg)
        known = [sub["screen_name"] for sub in config._subscriptions(cfg)
                 if names._display_names.get(sub.get("screen_name", "").casefold(), "").casefold() == name.casefold()]
        try:
            profiles = await user_search.search_people(name, known)
        except user_search.UserSearchError as exc:
            # 只给出可操作的原因，原始异常由错误记录接收，不把接口细节带进群聊。
            reason = "昵称搜索已限流，请稍后再试。" if "限流" in str(exc) else "昵称搜索失败，请稍后再试。"
            hint = f"如已知账号名，可用 /{_SUBSCRIBE_COMMAND} @账号名 {gid} 直接订阅。"
            await matcher.finish(cute_reply(f"{reason}\n{hint}", "error"))
        if not profiles:
            await matcher.finish(cute_reply(f"没有找到昵称“{name}”的候选账号，请换一个更完整的昵称，或直接输入 @账号名。", "empty"))
        await matcher.finish(cute_reply(_candidate_text(name, profiles, gid), "info"))

    sub = await _resolve_subscription(cfg, name, matcher)
    if sub is None:
        screen_name = names._account_input(name)
        if not names._valid_new_account(screen_name):
            await matcher.finish(cute_reply("账号名格式不正确，请使用 @账号名或 X 主页链接。", "usage"))
        # 新订阅：先建一条空订阅，再把群号加进去
        sub = {"screen_name": screen_name, "feed_url": "", "groups": []}
        cfg["subscriptions"].append(sub)

    screen_name = sub["screen_name"]

    if not add_group(sub, gid):
        await matcher.finish(cute_reply(f"群 {gid} 已经在订阅 @{screen_name} 了，无需重复添加。", "info"))
    await save_changes(matcher, config._save_config, cfg)

    feed_url = config._feed_url(sub)
    await matcher.finish(
        cute_reply(f"已订阅 @{screen_name}，更新会推送到群 {gid}。\n"
        f"RSS 地址：{'已配置' if feed_url else '未配置，请填写 config.json 里的 rsshub_base 或 feed_url'}", "success")
    )


# /twitter unsub 博主名 [群号]   取消订阅（群里默认当前群）
_UNSUBSCRIBE_COMMAND = "twitter unsub"


# 仅移除指定群的目标；账号已无任何目标群时才删整条订阅。
# 队列发送前重读关系和 token，因此旧积压不会继续发向已退订群。
async def handle_unsubscribe(
    event: MessageEvent, matcher: Matcher, args: Message = CommandArg()
):
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply(f"用法：/{_UNSUBSCRIBE_COMMAND} 博主名 [群号]", "usage"))

    name, gid = _name_and_group(event, args)
    if not _is_admin(event):
        await matcher.finish(cute_reply("只有管理员可以管理订阅。", "permission"))

    if gid is None:
        await matcher.finish(cute_reply(f"请填写有效群号，私聊不能省略：/{_UNSUBSCRIBE_COMMAND} 博主名 群号", "usage"))

    cfg = config._load_config()
    sub = await _resolve_subscription(cfg, name, matcher)
    if sub is None:
        await matcher.finish(cute_reply(f"没有找到“{name}”的订阅，请用 /推特列表 查看账号名。", "empty"))

    screen_name = sub["screen_name"]

    # 按昵称查询可能要等网络。用最新文件保留期间新增的群，不能让旧请求撤销一次新订阅。
    cfg = config._load_config()
    latest = config._find_sub(cfg, screen_name)
    if latest is None or not _same_subscription(sub, latest, gid):
        await matcher.finish(cute_reply("订阅已有变化，请核对推特列表后再操作。", "warning"))
    sub = latest
    if not remove_group(cfg, sub, gid):
        await matcher.finish(cute_reply(f"群 {gid} 本来就没订阅 @{screen_name}。", "info"))
    await save_changes(matcher, config._save_config, cfg)

    await matcher.finish(cute_reply(f"已取消群 {gid} 对 @{screen_name} 的订阅。", "success"))


async def _admin_subscribe(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /twitter sub 的参数交给已验证的订阅业务逻辑。"""
    await handle_subscribe(event, matcher, Message(raw_text))


async def _admin_unsubscribe(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /twitter unsub 的参数交给已验证的取消订阅业务逻辑。"""
    await handle_unsubscribe(event, matcher, Message(raw_text))


register_admin_route("twitter sub", "subscriptions", _admin_subscribe)
register_admin_route("twitter unsub", "subscriptions", _admin_unsubscribe)


# /推特列表 [博主名]   查看订阅情况
list_cmd = on_command("推特列表", aliases={"xlist", "推特"}, priority=5, block=True)


@list_cmd.handle()
async def handle_list(
    event: MessageEvent, matcher: Matcher, state: T_State, args: Message = CommandArg()
):
    name = args.extract_plain_text().strip()

    # NoneBot 默认允许命令与参数紧挨着，因此旧 /推特测试 会被短别名 /推特
    # 接住，变成查询昵称“测试”。只识别紧接别名的完整旧动作，给出新用法；
    # /推特 测试 仍可查询昵称“测试”，不会触发管理操作或读取订阅配置。
    prefix = state.get("_prefix", {})
    legacy_actions = {
        "测试": "twitter test 博主名 [群号]",
        "订阅": "twitter sub @账号名或昵称 [群号]",
        "取消": "twitter unsub 昵称或@账号名 [群号]",
        "取消订阅": "twitter unsub 昵称或@账号名 [群号]",
        "退订": "twitter unsub 昵称或@账号名 [群号]",
    }
    action = name.split(maxsplit=1)[0] if name else ""
    if (prefix.get("command") == ("推特",)
            and prefix.get("command_whitespace") is None
            and action in legacy_actions):
        await matcher.finish(
            cute_reply(f"旧指令 /推特{action} 已改为 /{legacy_actions[action]}。\n"
            "请重新发送新指令；管理操作仍需 subscriptions 角色。", "usage")
        )
        return

    current = getattr(event, "group_id", None)
    can_manage = _is_admin(event)
    cfg = config._load_config()
    subs = config._subscriptions(cfg)

    # 带博主名：只看这一个的详情
    if name:
        sub = await _resolve_subscription(cfg, name, matcher)
        if sub is None:
            await matcher.finish(cute_reply(f"没有找到“{name}”的订阅，请用 /推特列表 查看账号名。", "empty"))
        feed_status = "已配置" if config._feed_url(sub) else "未配置"
        shown = target_label(sub.get("groups") or [], "twitter_monitor", current, can_manage)
        await finish_text(
            matcher, cute_reply(f"【推特订阅详情】{names._label(sub)}\n"
            f"推送群：{shown}\n"
            f"RSS 地址：{feed_status}", "info")
        )

    if not subs:
        await matcher.finish(cute_reply(f"还没有任何推特订阅。用 /{_SUBSCRIBE_COMMAND} 博主名 添加，或编辑 config.json。", "empty"))

    await names._refresh_missing(cfg)
    lines = ["【推特订阅列表】", "昵称与 @账号名都可用于查找已有订阅。", ""]
    for sub in subs:
        shown = target_label(sub.get("groups") or [], "twitter_monitor", current, can_manage)
        lines.append(f"{names._label(sub)} → {shown}")
    await finish_text(matcher, cute_reply("\n".join(lines), "info"))


# /twitter test 博主名 [群号]   手动抓最新一条推文发到指定群（忽略基线，用于测试）
_TEST_COMMAND = "twitter test"


# 抓当前订阅最新带图条目并真实发送到目标群；不推进后台基线，也不代替用户搜索。
# 测试属于 subscriptions 角色操作，权限由管理路由先检查。
async def handle_test(
    event: MessageEvent, matcher: Matcher, args: Message = CommandArg()
):
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(cute_reply(f"用法：/{_TEST_COMMAND} 博主名 [群号]", "usage"))

    name, gid = _name_and_group(event, args)
    if gid is None:
        await matcher.finish(cute_reply(f"请填写有效群号，私聊不能省略：/{_TEST_COMMAND} 博主名 群号", "usage"))

    cfg = config._load_config()
    sub = await _resolve_subscription(cfg, name, matcher)
    if sub is None:
        await matcher.finish(cute_reply(f"没有找到“{name}”的订阅。请用 /推特列表 查看账号名，或先 /{_SUBSCRIBE_COMMAND} @账号名。", "empty"))

    screen_name = sub["screen_name"]

    feed_url = config._feed_url(sub)
    if not feed_url:
        await matcher.finish(cute_reply("该订阅没配置 RSS 地址（config.json 里填 rsshub_base 或 feed_url）。", "warning"))

    await matcher.send(cute_reply(f"正在拉取 @{screen_name} 的最新推文…", "waiting"))
    try:
        items = await feed._fetch_feed(feed_url)
    except Exception as exc:
        await matcher.finish(cute_reply(f"{feed.error_summary(exc)}，请稍后再试。", "error"))

    names._remember_name(sub, items)

    valid = [it for it in items if it.get("status_id")]
    if not valid:
        await matcher.finish(cute_reply("没抓到任何带ID的推文，请检查 RSS 地址是否正确。", "empty"))

    valid.sort(key=lambda it: int(it["status_id"]))
    ok = await forward._send_one(gid, sub, valid[-1])
    if ok:
        await matcher.finish(cute_reply(f"已把最新一条推文发到群 {gid}。", "success"))
    await matcher.finish(cute_reply("发送失败，请看机器人日志。", "error"))


async def _admin_test(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """统一管理员入口已检查 subscriptions 角色，再执行抓取与测试发送。"""
    await handle_test(event, matcher, Message(raw_text))


register_admin_route("twitter test", "subscriptions", _admin_test)
