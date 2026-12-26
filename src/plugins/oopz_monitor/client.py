"""oopz_monitor 的 Oopz 连接与事件处理。

集中放：Oopz SDK 的连接 / 登录 / 事件订阅，昵称与房间名解析，以及
「进入 / 离开房间」事件 → 拼消息 → 推送到 QQ 群的完整流程。

理解生命周期从 _start_oopz → _connect_oopz → _run_oopz 开始。
登录失败由本地有限重试处理，运行中的暂时断线由 SDK 重连；主循环
异常退出才重建实例。取消代表正在关闭，必须向外传播，不能触发自愈重启。
每次 ready 会重新订阅域；订阅健康状态只表示请求发出，并非服务端确认。
"""

# asyncio：把 OopzBot 的主循环放到后台任务里跑（和 NoneBot 共用一个事件循环）。
import asyncio

# get_driver：注册启动/关闭钩子。
# get_bot：拿到已经连好的 QQ 机器人，用它往群里发消息。
from nonebot import get_bot, get_driver, logger

from . import config
from src.bot_core import health
from src.bot_core.interaction_text import literal_message
from src.bot_core.left_group import drop_push_target, is_left_group_error

# group_settings 的共用检查工具（后台推送前判断目标群是否安静/被禁用）。
try:
    from src.group_settings_access import should_skip_push as _gs_skip_push
except Exception:  # group_settings 未部署时优雅降级，不检查
    def _gs_skip_push(gid, plugin):
        return False


# 全局状态

_driver = get_driver()      # NoneBot 驱动（用来注册启动/关闭钩子）
_config = dict(config._DEFAULT_CONFIG)   # 启动时读进来的插件配置
_oopz_bot = None            # OopzBot 实例（关闭时要用它 stop）
_oopz_task = None           # OopzBot 主循环所在的后台任务
# 停止过程中仍持有原任务；并发停止只取消一次，清理完成后才能重新启动。
_oopz_stopping = None

# 域名 / 房间名的缓存：voice 事件可能很频繁，别每次都重复调接口。
_area_name_cache: dict[str, str] = {}     # 域 ID -> 域名
_channel_name_cache: dict[str, str] = {}  # "域ID/频道ID" -> 房间名


# 小工具函数

def _render(template: str, **kw) -> str:
    """把模板里的 {name} / {room} 等占位符替换成实际文字。

    模板来自 config.json，用户可能写错（比如多写个花括号），
    所以这里包一层 try，出错了就原样返回模板，不让推送因此崩掉。
    """
    try:
        return template.format(**kw)
    except Exception:
        return template


async def _resolve_names(oopz_bot, uids: list[str]) -> dict[str, str]:
    """把一批用户 UID 换成昵称，返回 {UID: 昵称}。

    用 get_person_infos_batch 一次查多个 UID（比一个个查省事、更快）。
    """
    result = {u: u for u in uids}  # 兜底：查不到昵称就显示 UID 本身。
    if not uids:
        return result
    try:
        infos = await oopz_bot.person.get_person_infos_batch(list(uids))
    except Exception as exc:
        logger.warning(f"[oopz_monitor] 查询用户昵称失败：{exc!r}")
        return result
    for info in infos:
        uid = getattr(info, "uid", "") or ""
        name = getattr(info, "name", "") or uid
        if uid:
            result[uid] = name
    return result


async def _resolve_room_name(oopz_bot, area_id: str, channel_id: str) -> str:
    """把「域 ID + 频道 ID」换成房间名。

    房间在 Oopz 里就是「域(area) 下的语音频道(channel)」。
    get_area_channels 返回的是「频道分组 -> 频道」两层结构，要遍历两层找。
    结果放进缓存，之后同一个房间就不用再查了。
    """
    key = f"{area_id}/{channel_id}"
    if key in _channel_name_cache:
        return _channel_name_cache[key]

    try:
        groups = await oopz_bot.areas.get_area_channels(area_id)
        for group in groups:
            for ch in getattr(group, "channels", []) or []:
                cid = getattr(ch, "channel_id", "") or ""
                cname = getattr(ch, "name", "") or ""
                if cid:
                    _channel_name_cache[f"{area_id}/{cid}"] = cname
    except Exception as exc:
        logger.warning(f"[oopz_monitor] 拉取频道列表失败：{exc!r}")

    return _channel_name_cache.get(key, channel_id)  # 找不到就用频道 ID。


def _area_name(area_id: str) -> str:
    """域 ID -> 域名（缓存里没有就原样返回 ID）。"""
    return _area_name_cache.get(area_id, area_id)


async def _push_to_groups(text: str) -> None:
    """把一条文字消息推送到 config.json 里 groups 列出的所有 QQ 群。"""
    groups = [g for g in _config.get("groups", []) if g]
    if not groups:
        logger.warning("[oopz_monitor] config.json 里 groups 为空，没有推送目标，消息被丢弃")
        return

    try:
        qq_bot = get_bot()
    except Exception as exc:
        health.record("oopz_monitor", "delivery", ok=False, error=exc)
        logger.warning("[oopz_monitor] 找不到 QQ 机器人连接，无法推送")
        return

    for g in groups:
        # 发送前检查该群是否安静 / 是否禁用了 oopz_monitor。
        if _gs_skip_push(g, "oopz_monitor"):
            logger.info(f"[oopz_monitor] 群 {g} 安静/已禁用 oopz_monitor，跳过推送")
            continue
        try:
            # send_group_msg 是 OneBot V11 标准的「发群消息」接口。
            await qq_bot.send_group_msg(group_id=int(g), message=literal_message(text))
            health.record("oopz_monitor", "delivery")
        except Exception as exc:
            health.record("oopz_monitor", "delivery", ok=False, error=exc)
            if is_left_group_error(exc):
                drop_push_target(g)
                logger.warning(f"[oopz_monitor] 群 {g} 已不在群内，已摘掉推送目标")
                continue
            logger.warning(f"[oopz_monitor] 推送到群 {g} 失败：{exc!r}")


# 核心：处理「进入 / 离开房间」事件

# entering 区分进入/离开事件，先过滤机器人自身，再补昵称/房间并组织模板。
# 实际推送 QQ 群时逐群检查安静与禁用，Oopz 域/房间 ID 不能当作 QQ 群号。
async def _handle_voice(oopz_bot, event, *, entering: bool, self_uid: str) -> None:
    """统一处理 voice.enter / voice.leave，entering=True 表示进入。"""
    area_id = getattr(event, "area", "") or ""
    channel_id = getattr(event, "channel", "") or ""
    persons = [p for p in (getattr(event, "persons", []) or []) if p]
    active = getattr(event, "active_num", 0)

    # 把机器人自己过滤掉：机器人账号也在域里，它的进出没意义、还吵。
    if self_uid:
        persons = [p for p in persons if p != self_uid]
    if not persons:
        return

    # 1) UID -> 昵称（多个人一起进出时用「、」连起来）。
    names = await _resolve_names(oopz_bot, persons)
    display = "、".join(names.get(u, u) for u in persons)

    # 2) 频道 ID -> 房间名。
    room = await _resolve_room_name(oopz_bot, area_id, channel_id)

    # 3) 套模板拼消息。
    template = _config.get("enter_text" if entering else "leave_text", "")
    text = _render(
        template,
        name=display,
        room=room,
        area=_area_name(area_id),
        count=active,
    )
    if _config.get("show_active_count", True):
        text += f"（当前 {active} 人）"

    # 4) 发到 QQ 群。
    await _push_to_groups(text)
    health.record("oopz_monitor", "event")


# 启动 / 关闭钩子

@_driver.on_startup
async def _start_oopz() -> None:
    """启动时只创建后台任务，登录和重试不拖住 NoneBot 服务就绪。"""
    global _oopz_task
    if _oopz_stopping is not None:
        return
    if _oopz_task is not None and not _oopz_task.done():
        return
    health.service_state("oopz_monitor", "starting")
    _oopz_task = asyncio.create_task(_connect_oopz(), name="oopz-connect-and-listen")
    _oopz_task.add_done_callback(_oopz_done)
    logger.info("[oopz_monitor] Oopz 后台任务已启动（登录与连接在后台完成）")


def _oopz_done(task):
    """主动取走异常，避免后台失败只留下未获取的 Task 异常。"""
    global _oopz_task
    if _oopz_task is task:
        _oopz_task = None
    if not task.cancelled() and task.exception() is not None:
        error = task.exception()
        health.service_state("oopz_monitor", "failed", error_type=type(error).__name__)
        logger.warning(f"[oopz_monitor] 后台任务退出：{type(error).__name__}")


async def _connect_oopz() -> None:
    """在同一个可取消的后台任务中完成登录、连接与恢复。"""
    global _config

    _config = config._load_config()

    # 未配置时不导入可选 SDK。
    phone = config._cfg("oopz_login_phone")
    password = config._cfg("oopz_login_password")
    if not phone or not password:
        health.service_state("oopz_monitor", "skipped")
        logger.warning(
            "[oopz_monitor] 未配置 OOPZ_LOGIN_PHONE / OOPZ_LOGIN_PASSWORD"
            "（在 .env.prod 里填写），本插件本次不启动。"
        )
        return

    try:
        from oopz_sdk import OopzBot, OopzConfig
        from src.bot_core.oopz_network import use_system_dns
    except Exception as exc:
        health.service_state("oopz_monitor", "failed", error_type=type(exc).__name__)
        logger.warning(
            "[oopz_monitor] 未安装 oopz-sdk，本插件本次不启动。"
            "请先运行：.venv\\Scripts\\python.exe -m pip install oopz-sdk"
            f"（原因：{type(exc).__name__}）"
        )
        return

    areas = [str(a) for a in _config.get("areas", []) if a]

    oopz_cfg = await _login_oopz(OopzConfig, phone, password)
    if oopz_cfg is None:
        return

    def build_bot():
        # 每次重建都要重新设置系统 DNS 和事件回调。
        bot = OopzBot(oopz_cfg)
        use_system_dns(bot)
        self_uid = str(getattr(oopz_cfg, "person_uid", "") or "")
        _register_events(bot, self_uid, areas)
        return bot

    await _run_oopz(build_bot)


async def _login_oopz(config_factory, phone: str, password: str):
    """仅尝试密码登录。取消任务时立即退出，不触发下一次重试。"""
    for attempt in range(1, config.START_RETRY_MAX + 1):
        try:
            health.service_state("oopz_monitor", "logging_in", retry_count=attempt - 1)
            # 统一由下面的 ready 回调订阅，才能明确记录订阅发送失败。
            oopz_cfg = config_factory(auto_subscribe_joined_areas=False)
            # method="password"：让 SDK 走纯 API 登录（不自动回退浏览器）。
            await asyncio.wait_for(
                oopz_cfg.login_async(
                    phone=phone, password=password, method="password", timeout=config.LOGIN_TIMEOUT,
                ),
                timeout=config.LOGIN_TIMEOUT + 2,
            )
            health.record("oopz_monitor", "login")
            health.service_state("oopz_monitor", "connecting", error_type="")
            return oopz_cfg
        except Exception as exc:
            health.record("oopz_monitor", "login", ok=False, error=exc)
            if attempt >= config.START_RETRY_MAX:
                health.service_state("oopz_monitor", "failed", error_type=type(exc).__name__)
                logger.warning(
                    f"[oopz_monitor] Oopz 登录失败（已试 {attempt} 次，放弃）：{type(exc).__name__}"
                )
                return None
            logger.warning(
                f"[oopz_monitor] Oopz 登录失败（第 {attempt}/{config.START_RETRY_MAX} 次）："
                f"{type(exc).__name__}，{config.START_RETRY_DELAY} 秒后重试"
            )
            await asyncio.sleep(config.START_RETRY_DELAY)
    return None


def _register_events(bot, self_uid: str, areas: list[str]) -> None:
    """每个实例只绑定一次。事件函数保留当前实例，不能把旧连接的事件转给新连接。"""
    @bot.on("voice.enter")
    async def _on_enter(ctx, event):
        await _handle_voice(bot, event, entering=True, self_uid=self_uid)

    @bot.on("voice.leave")
    async def _on_leave(ctx, event):
        await _handle_voice(bot, event, entering=False, self_uid=self_uid)

    bot.on_error(_on_error)
    bot.on_close(_on_close)
    bot.on_reconnect(_on_reconnect)

    @bot.on_ready
    async def _on_ready(ctx):
        health.record("oopz_monitor", "connection")
        health.service_state("oopz_monitor", "connected", error_type="", retry_count=0)
        logger.info("[oopz_monitor] Oopz WebSocket 已连接（系统 DNS）")
        await _subscribe_areas(bot, areas)


async def _on_error(ctx, error) -> None:
    """区分连接层错误和单个回调错误。只记录错误类型，避免 SDK 异常带出登录信息。"""
    cls = type(error).__name__
    connection = (
        "Connection" in cls or "Auth" in cls
        or cls in ("WebSocketClosedError", "OopzTransportError")
    )
    health.record("oopz_monitor", "connection" if connection else "event", ok=False, error=error)
    if connection:
        health.service_state("oopz_monitor", "reconnecting", error_type=cls)
    logger.warning(f"[oopz_monitor] Oopz 出错（{cls}）")


async def _on_close(ctx, payload) -> None:
    """网络抖动由 SDK 自己重连。"""
    details = payload if isinstance(payload, dict) else {}
    code = details.get("code")
    if details.get("reconnecting"):
        health.service_state("oopz_monitor", "reconnecting")
        logger.warning(f"[oopz_monitor] Oopz 连接断开（code={code}），SDK 会自动重连")
    else:
        health.service_state("oopz_monitor", "stopped")
        logger.info(f"[oopz_monitor] Oopz 连接已关闭（code={code}）")


async def _on_reconnect(ctx) -> None:
    health.service_state("oopz_monitor", "reconnecting")
    logger.info("[oopz_monitor] Oopz 正在重连…")


def _subscription_failed(action: str, exc: Exception) -> None:
    health.record("oopz_monitor", "subscription", ok=False, error=exc)
    health.service_state("oopz_monitor", "subscription_failed", error_type=type(exc).__name__)
    logger.warning(f"[oopz_monitor] {action}失败：{type(exc).__name__}")


async def _subscribe_areas(bot, configured: list[str]) -> None:
    """每次就绪都刷新域名称。配置了指定域时，即使获取列表失败也要尝试订阅。"""
    area_ids = []
    try:
        for area in await bot.areas.get_joined_areas():
            aid = str(getattr(area, "area_id", "") or "")
            if aid:
                _area_name_cache[aid] = str(getattr(area, "name", "") or "")
                area_ids.append(aid)
    except Exception as exc:
        _subscription_failed("拉取已加入域列表", exc)
        if not configured:
            return

    targets = configured or area_ids
    if not targets:
        health.service_state("oopz_monitor", "no_subscriptions", subscribed_areas=0)
        return
    try:
        await bot.ws.send_subscribe_area_events(targets)
    except Exception as exc:
        _subscription_failed("订阅域事件", exc)
        return

    # WebSocket 写入成功只表示请求已发出，服务器的订阅确认是另一回事。
    health.record("oopz_monitor", "subscription")
    health.service_state("oopz_monitor", "subscribed", subscribed_areas=len(targets))
    if configured:
        logger.info(f"[oopz_monitor] 已发送 {len(targets)} 个域的订阅请求")


async def _run_oopz(build_bot) -> None:
    """主循环异常时有限重建。正常退出或取消时只回收当前实例。"""
    global _oopz_bot
    restarts = 0
    while True:
        bot = None
        try:
            bot = build_bot()
            _oopz_bot = bot
            await bot.run()
            # 正常返回 = 关停时 bot.stop() 主动让它退出，不重启。
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            health.record("oopz_monitor", "connection", ok=False, error=exc)
            restarts += 1
            if restarts >= config.START_RETRY_MAX:
                health.service_state("oopz_monitor", "failed", error_type=type(exc).__name__)
                logger.error(
                    f"[oopz_monitor] Oopz 主循环连续异常退出 {restarts} 次，"
                    f"停止自愈重启：{type(exc).__name__}"
                )
                return
            logger.error(
                f"[oopz_monitor] Oopz 主循环异常退出（第 {restarts} 次）："
                f"{type(exc).__name__}，{config.START_RETRY_DELAY} 秒后重新拉起"
            )
            health.service_state("oopz_monitor", "reconnecting", retry_count=restarts)
            await asyncio.sleep(config.START_RETRY_DELAY)
        finally:
            if bot is not None:
                try:
                    await _close_bot(bot)
                finally:
                    if _oopz_bot is bot:
                        _oopz_bot = None


async def _close_bot(bot) -> None:
    """给 SDK 一段有限的清理时间。"""
    try:
        await asyncio.wait_for(bot.stop(), timeout=10)
    except Exception as exc:
        logger.warning(f"[oopz_monitor] 清理连接失败：{type(exc).__name__}")


@_driver.on_shutdown
async def _stop_oopz() -> None:
    """机器人关闭时，把 Oopz 监听一起停掉。"""
    global _oopz_bot, _oopz_task, _oopz_stopping

    task = _oopz_task or _oopz_stopping
    caller_cancelled = False

    if task is not None:
        if _oopz_stopping is not task:
            _oopz_stopping = task
            if not task.done():
                task.cancel()
        # 直接 await task 会把第二个停止调用者的取消再次传给 finally。
        # wait 只观察完成；停止调用者取消时，先等 SDK 连接清理结束再向外传播。
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                caller_cancelled = True
        if not task.cancelled():
            task.exception()
        if _oopz_task is task:
            _oopz_task = None
        if _oopz_stopping is task:
            _oopz_stopping = None
        # _run_oopz 的 finally 负责关闭它创建的 SDK Bot；此处不重复 stop。
    else:
        # 兼容只有 Bot 引用而没有主任务的异常状态，仍尝试回收连接。
        bot, _oopz_bot = _oopz_bot, None
        if bot is not None:
            await _close_bot(bot)

    health.service_state("oopz_monitor", "stopped")
    if caller_cancelled:
        raise asyncio.CancelledError
