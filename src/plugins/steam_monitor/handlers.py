"""steam_monitor 的命令注册与后台轮询。

集中放：机器人实例获取、后台任务生命周期、普通查询/绑定命令与入库开关路由。

后台状态轮询与低频游戏库检查分别运行，不互相等待慢接口。
绑定写配置并尽量建立首次基线，资料卡查询调用 card，通知测试调用
animation；停机先结束任务，再清理图片下载与 HTTP 连接池。
"""
# asyncio：后台轮询循环（创建协程任务、sleep 间隔）
from src.bot_core.interaction_text import cute_reply, finish_text
from src.bot_core.qq_ids import parse_qq_number

import asyncio
# uuid4：每次绑定/开关创建一个新标记，旧的在途通知不再匹配
from uuid import uuid4

# 从 nonebot 框架导入需要的工具：
#   get_bot / get_bots —— 拿到已连接的机器人实例（后台发私聊通知用）
#   get_driver        —— 注册启动/停机钩子
#   on_command        —— 注册「命令」响应器（/steambind、/steaminfo 等）
from nonebot import get_driver, on_command, on_fullmatch
# Bot / Message / MessageEvent / GroupMessageEvent / MessageSegment：OneBot V11 的类型
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.background import BackgroundTask
from src.bot_core.qq_outbound import connected_bot as _get_bot
from src.bot_core import health

from . import api, card, config, steamid, monitor, image_cache
from . import animation, group_status
from src.admin_console import register_admin_route

# 拿机器人实例（后台发私聊用）

# 后台状态与投递已分离到 monitor.py；这里只负责拿到 Bot 和任务生命周期。
# 入库查询独立运行，慢速游戏库接口不会阻塞每分钟的状态轮询。
async def _poll_once() -> None:
    """已有 QQ 连接才交 monitor 执行状态轮询，没连接安全跳过。
    """
    bot = _get_bot()
    if bot is not None:
        await monitor.poll_once(bot)


async def _poll_loop() -> None:
    await asyncio.sleep(15)
    while True:
        try:
            await _poll_once()
            health.record("steam_monitor", "poll")
        except Exception as exc:
            health.record("steam_monitor", "poll", ok=False, error=exc)
            logger.warning(f"[steam] 轮询出错：{type(exc).__name__}")
        await asyncio.sleep(config.POLL_INTERVAL_SECONDS)


async def _library_loop() -> None:
    """每分钟看本地哪些账号到期，真实游戏库请求间隔由 monitor 控制。
    """
    await asyncio.sleep(20)
    while True:
        try:
            bot = _get_bot()
            if bot is not None:
                await monitor.poll_library_once(bot)
        except Exception as exc:
            health.record("steam_monitor", "poll", ok=False, error=exc)
            logger.warning(f"[steam] 入库检查出错：{type(exc).__name__}")
        # 每分钟检查一次本地到期时间；默认每账号实际请求间隔为一小时。
        await asyncio.sleep(60)


# 机器人启动完成后，在后台跑起轮询循环
driver = get_driver()
_poll_task = BackgroundTask("steam-monitor-poll", logger)
_library_task = BackgroundTask("steam-library-poll", logger)


# 创建进出轮询和游戏库轮询两个独立任务；BackgroundTask 防止重复启动，不在启动钩子里等待长期循环。
@driver.on_startup
async def _start_polling() -> None:
    proxy = config._proxy() or "无（直连，国内一般连不上）"
    logger.info(
        f"[steam] 游戏进出监控已启动，每 {config.POLL_INTERVAL_SECONDS} 秒轮询一次；"
        f"代理：{proxy}"
    )
    _poll_task.start(_poll_loop)
    _library_task.start(_library_loop)


# 停掉两项轮询后清图片在途任务和 HTTP 连接；只回收本插件资源，不终止 QQ/NapCat。
@driver.on_shutdown
async def _shutdown() -> None:
    await asyncio.gather(_poll_task.stop(), _library_task.stop())
    await image_cache.close()
    await config._close_client()


# 命令

# /steambind <SteamID>   绑定自己
bind_cmd = on_command("steambind", aliases={"steam绑定"}, priority=5, block=True)


# 先把多种 SteamID 写法规范成 SteamID64，再读取资料验证，最后保存 QQ 与会话目标的绑定。
# 绑定 token 用于使旧通知失效；状态初始化只为未监控账号建立基线，不替其它成员重置已观测时长。
_STORAGE_ERRORS = (OSError, ValueError, RecursionError)


async def _read_bindings(matcher: Matcher) -> dict:
    try:
        return config._load_bindings()
    except _STORAGE_ERRORS as exc:
        logger.warning(f"[steam] 绑定读取失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("暂时无法读取 Steam 绑定，已保留原记录。请联系维护者检查文件。", "error"))
        return {}


async def _write_bindings(matcher: Matcher, bindings: dict) -> None:
    try:
        config._save_bindings(bindings)
    except _STORAGE_ERRORS as exc:
        logger.warning(f"[steam] 绑定保存失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("Steam 绑定变更未能保存，请联系维护者检查后重试。", "error"))


@bind_cmd.handle()
async def handle_bind(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    user_id = str(event.user_id)
    text = args.extract_plain_text().strip()

    if not text:
        await matcher.finish(
            cute_reply("用法：/steambind SteamID\n"
            "支持：17 位数字、10 位以内的数字 ID、自定义网址名、STEAM_0:...、[U:1:...]、个人主页链接。\n"
            "例如 /steambind 76561197960278073 或 /steambind 12345", "usage")
        )

    if not config._cfg("steam_api_key"):
        await matcher.finish(cute_reply("尚未配置 STEAM_API_KEY，请在项目根目录 .env.prod 中填写后重启机器人。", "warning"))

    # 查昵称可能需要等网络；回来时不能覆盖期间已经完成的解绑或改绑。
    previous = (await _read_bindings(matcher)).get(user_id)
    steamid64, err = await steamid._resolve_steamid(text)
    if err:
        await matcher.finish(cute_reply(err, "warning"))

    # 尽量查一下账号昵称（用于回显 + 确认账号存在）。
    # 关键：网络不好时也照样绑定——绑定只写本地文件，不该因为「暂时查不到昵称」就失败；
    # 但「API 明确返回查无此人」仍要拦截（那多半是 ID 填错了）。
    player = None
    verified = False
    try:
        summaries = await api._get_summaries([steamid64])
        verified = True
        player = summaries.get(steamid64)
    except Exception as exc:
        logger.warning(f"[steam] 绑定前查询 {steamid64} 失败（仍继续绑定）：{type(exc).__name__}")

    if verified and not player:
        await matcher.finish(cute_reply("Steam 账号不存在，请检查 ID 是否正确。", "empty"))

    # 写绑定关系（记住是在哪个群绑定的，通知就发回那个群）
    bindings = await _read_bindings(matcher)
    if bindings.get(user_id) != previous:
        await matcher.finish(cute_reply("查询期间绑定已有变化，本次未覆盖。请核对后重试。", "warning"))
        return
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None
    bindings[user_id] = {"steamid": steamid64, "group_id": group_id, "token": uuid4().hex}
    await _write_bindings(matcher, bindings)

    where = f"群 {group_id}" if group_id else "私聊"
    if player:
        name = player.get("personaname") or steamid64
        try:
            config._init_state(steamid64, player)
        except _STORAGE_ERRORS as exc:
            logger.warning(f"[steam] 监控基线初始化失败：{type(exc).__name__}")
            await matcher.finish(cute_reply(
                f"已绑定 Steam 账号：{name}（{steamid64}）\n通知位置：{where}\n"
                "监控记录暂时不可用，请联系维护者检查，无须重复绑定。", "warning",
            ))
            return
        await matcher.finish(cute_reply(f"已绑定 Steam 账号：{name}（{steamid64}）\n通知位置：{where}", "success"))
        return

    await matcher.finish(
        cute_reply(f"已绑定 Steam 账号（{steamid64}）\n"
        f"（暂时没查到昵称，等网络恢复后监控会自动开始，不影响使用）\n"
        f"通知会发送到：{where}", "success")
    )


# /steamunbind   解绑自己
unbind_cmd = on_command("steamunbind", aliases={"steam解绑"}, priority=5, block=True)


# 解除当前用户绑定；同 Steam 账号仍有其它绑定者时保留账号监控状态。
# 已生成的旧目标还会在发送前核对 token，不仅依靠这里删除状态阻止通知。
@unbind_cmd.handle()
async def handle_unbind(event: MessageEvent, matcher: Matcher):
    user_id = str(event.user_id)
    bindings = await _read_bindings(matcher)

    if user_id not in bindings:
        await matcher.finish(cute_reply("你还没有绑定 Steam 账号。用 /steambind SteamID 先绑定。", "empty"))

    steamid64 = config._binding_steamid(bindings.pop(user_id))
    await _write_bindings(matcher, bindings)

    # 如果这个 Steam 账号已经没有其他人绑定，就把它的监控状态也清掉
    still_bound = any(config._binding_steamid(v) == steamid64 for v in bindings.values())
    if not still_bound:
        try:
            state = config._load_state()
            if steamid64 in state:
                state.pop(steamid64)
                config._save_state(state)
        except _STORAGE_ERRORS as exc:
            logger.warning(f"[steam] 解绑后清理基线失败：{type(exc).__name__}")
            await matcher.finish(cute_reply(
                f"已解绑 Steam 账号（{steamid64}），旧监控记录暂时无法清理，请联系维护者检查。", "warning",
            ))
            return

    await matcher.finish(cute_reply(f"已解绑 Steam 账号（{steamid64}），不再监控它的游戏进出。", "success"))


async def handle_library_setting(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """管理当前群的入库通知；私聊需要明确群号，权限由统一管理员台检查。"""
    parts = raw_text.strip().split()
    action = parts[0].lower() if parts else "状态"
    actions = {"开": True, "开启": True, "on": True,
               "关": False, "关闭": False, "off": False}
    if action not in {*actions, "状态", "status"} or len(parts) > 2:
        await matcher.finish(cute_reply("用法：/steam library 开|关|状态 [群号]", "usage"))
        return
    gid = parts[1] if len(parts) == 2 else (
        str(event.group_id) if isinstance(event, GroupMessageEvent) else "")
    number = parse_qq_number(gid)
    if number is None:
        await matcher.finish(cute_reply("请在群内使用，或在私聊命令末尾填写有效群号。", "usage"))
        return
    gid = str(number)
    try:
        settings = config._load_library_settings()
    except _STORAGE_ERRORS as exc:
        logger.warning(f"[steam] 入库设置读取失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("无法读取入库设置，已保留原文件。请联系维护者检查。", "error"))
        return
    setting = settings.get(gid, {})
    enabled = isinstance(setting, dict) and bool(setting.get("enabled"))
    if action in {"状态", "status"}:
        await matcher.finish(cute_reply(f"群 {gid} 的 Steam 游戏库新增播报：{'已开启' if enabled else '已关闭'}", "info"))
        return
    wanted = actions[action]
    if enabled == wanted:
        await matcher.finish(cute_reply(f"群 {gid} 的 Steam 游戏库新增播报已经{'开启' if wanted else '关闭'}。", "info"))
        return
    # 开关代次变化后，旧的入库基线与在途通知都不能用于新一次开启。
    settings[gid] = {**setting, "enabled": wanted, "token": uuid4().hex}
    try:
        config._save_library_settings(settings)
    except _STORAGE_ERRORS as exc:
        logger.warning(f"[steam] 入库设置保存失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("入库设置未能保存，请稍后重试。", "error"))
        return
    detail = "首次成功查询只建立基线；之后默认每小时检查，不播报已有游戏。" if wanted else "待发送的旧入库通知也会跳过。"
    await matcher.finish(cute_reply(f"已{'开启' if wanted else '关闭'}群 {gid} 的 Steam 游戏库新增播报。\n{detail}", "success"))


register_admin_route("steam library", "subscriptions", handle_library_setting)


# /steaminfo [SteamID]   查信息（不写就是查自己绑定的）
info_cmd = on_command("steaminfo", aliases={"steam信息"}, priority=5, block=True)


# 不带参数使用自己的绑定，显式 ID 可临时查询公开资料；生成卡片不会改变后台进出基线。
# 网络和图片字段允许降级；最后发送本次 PNG，资料查询和监控推送是两条独立流程。
@info_cmd.handle()
async def handle_info(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    text = args.extract_plain_text().strip()
    user_id = str(event.user_id)

    if text:
        # 查任意账号
        if not config._cfg("steam_api_key"):
            await matcher.finish(cute_reply("尚未配置 STEAM_API_KEY，请在项目根目录 .env.prod 中填写后重启机器人。", "warning"))
        steamid64, err = await steamid._resolve_steamid(text)
        if err:
            await matcher.finish(cute_reply(err, "warning"))
    else:
        # 查自己绑定的
        bindings = await _read_bindings(matcher)
        steamid64 = config._binding_steamid(bindings.get(user_id))
        if not steamid64:
            await matcher.finish(
                cute_reply("你还没有绑定 Steam 账号。\n"
                "用法：/steaminfo SteamID 查任意账号，或先 /steambind SteamID 绑定自己再 /steaminfo 直接查。", "empty")
            )

    await matcher.send(cute_reply("正在进行大调查…", "waiting"))

    try:
        img_bytes = await card._build_card(steamid64)
    except Exception as exc:
        # 不把底层 httpx 异常原样丢给群友；ConnectError 最常见原因是本地代理没启动、
        # 节点断线或 STEAM_PROXY 端口填错，给出可操作的排查方向。
        logger.warning(f"[steam] /steaminfo 查询 {steamid64} 失败：{type(exc).__name__}")
        err_text = str(exc)
        if "ConnectError" in err_text or "Timeout" in err_text:
            proxy = config._proxy()
            proxy_hint = "请联系维护者检查代理。" if proxy else "请联系维护者检查 Steam 网络连接。"
            await matcher.finish(cute_reply(f"Steam 网络暂时不可用，稍后再试。{proxy_hint}", "error"))
        await matcher.finish(cute_reply("Steam 资料暂时无法获取，请稍后再试。", "error"))

    await matcher.finish(MessageSegment.image(img_bytes))


# /steamtest [SteamID]   在当前会话预览「进入游戏」通知卡，不改监控状态，也不群推送
test_cmd = on_command("steamtest", aliases={"steam测试"}, priority=5, block=True)


@test_cmd.handle()
async def handle_test_card(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """用已绑定账号（或临时指定账号）的真实头像生成一张通知卡预览。"""
    text = args.extract_plain_text().strip()
    user_id = str(event.user_id)

    if not config._cfg("steam_api_key"):
        await matcher.finish(cute_reply("尚未配置 STEAM_API_KEY，请在项目根目录 .env.prod 中填写后重启机器人。", "warning"))

    if text:
        steamid64, err = await steamid._resolve_steamid(text)
        if err:
            await matcher.finish(cute_reply(err, "warning"))
    else:
        bindings = await _read_bindings(matcher)
        steamid64 = config._binding_steamid(bindings.get(user_id))
        if not steamid64:
            await matcher.finish(
                cute_reply("你还没有绑定 Steam 账号。先用 /steambind SteamID 绑定，或使用 /steamtest SteamID 临时预览。", "empty")
            )

    try:
        player = (await api._get_summaries([steamid64])).get(steamid64)
    except Exception as exc:
        logger.warning(f"[steam] /steamtest 查询 {steamid64} 失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("Steam 资料暂时无法获取，请确认网络/代理后稍后再试。", "error"))

    if not player:
        await matcher.finish(cute_reply("没有查到这个 Steam 账号，请检查 SteamID 或确认资料公开。", "empty"))

    nickname = player.get("personaname") or steamid64
    # 正在玩时如实使用游戏名；不在游戏时保留固定样例，便于随时检查通知卡样式。
    game_name = player.get("gameextrainfo") or "Counter-Strike 2"
    preview = await animation.build_notification(steamid64, player.get("avatarfull") or "", nickname, "正在玩", game_name)
    await matcher.finish(MessageSegment.image(preview))


group_cmd = on_command("steamcheck", aliases={"群友在玩什么", "steam群状态"}, priority=5, block=True)
group_natural = on_fullmatch("群友在玩什么", priority=5, block=True)


@group_cmd.handle()
@group_natural.handle()
async def handle_group_status(bot: Bot, event: MessageEvent, matcher: Matcher):
    """一次批量查询本群账号；显示监控观测时长而非声称实际开始时间。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("请在群聊使用 /steamcheck 或 /群友在玩什么。", "usage"))
    accounts = group_status.group_bindings(await _read_bindings(matcher), event.group_id)
    if not accounts:
        await matcher.finish(cute_reply("本群还没有 Steam 绑定。请先在本群用 /steambind SteamID 绑定。", "empty"))
    if not config._cfg("steam_api_key"):
        await matcher.finish(cute_reply("尚未配置 STEAM_API_KEY。", "warning"))
    try:
        players = await api._get_summaries(list(accounts))
    except Exception:
        await matcher.finish(cute_reply("Steam 状态暂时无法获取，请稍后再试。", "error"))
    names = {}
    try:
        members = await asyncio.wait_for(bot.get_group_member_list(group_id=event.group_id), timeout=5)
        names = {str(m["user_id"]): m.get("card") or m.get("nickname") or str(m["user_id"]) for m in members}
    except Exception:
        pass
    # 玩家查询和群名片查询都会等待网络，全部完成后再检查群内的有效绑定。
    latest = group_status.group_bindings(await _read_bindings(matcher), event.group_id)
    accounts = {sid: members for sid, members in latest.items() if sid in accounts}
    if not accounts:
        await matcher.finish(cute_reply("本群绑定已有变化，请重新查询。", "empty"))
        return
    try:
        states = config._load_state()
    except _STORAGE_ERRORS as exc:
        logger.warning(f"[steam] 无法读取已观测时长：{type(exc).__name__}")
        states = {}
    rows = group_status.format_status(accounts, players, states, names)
    await finish_text(matcher, cute_reply("\n".join(rows), "info"))
