"""Steam 后台监控：原子记录变化、按目标投递、有限重试与低频游戏库检查。

文件读写都是短小的同步操作。每次网络等待后重新读取记录再更新，避免把等待
期间其它任务新增的事件或绑定初始化覆盖掉。投递锁保证同一条队列只由一轮发送。

三个入口分别负责状态轮询、游戏库检查和投递。玩家变化先通过
transitions.observe 计算，再把新状态和待发目标一起保存，最后发送。
每个目标的 next_message 是下一条待发消息下标，attempts 是它的失败次数。
发送超时视为可能已经送达，不安排重试。done 表示成功、主动跳过或重试耗尽；
群目标之间分别确认。

QQ 内核直接拒绝（EventChecker，sendMsg 的 result 不是 0）不按三次退避重试。
只有确认禁言或确认不在群里才暂停或摘掉推送，单凭 retcode 1200 不摘群。
"""

import asyncio
import json
import time
from uuid import uuid4

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger

from src.group_settings_access import should_skip_push
from src.bot_core import health
from src.bot_core.left_group import drop_push_target, is_left_group_error
from . import api, config
from .transitions import (
    library_change, library_message, observe, target_is_current, targets_for, transition_messages,
)

EVENT_TTL = 15 * 60
MAX_ATTEMPTS = 3
MAX_EVENTS = 256
# QQ 回执可能因连接中断一直不返回；限制单次等待后让其他群继续投递。
SEND_TIMEOUT_SECONDS = 30
_poll_lock = asyncio.Lock()
_library_lock = asyncio.Lock()
_delivery_lock = asyncio.Lock()
_poll_fail_streak = 0
# 群号 -> 禁言结束的 unix 时间。只在 get_group_member_info 给出未来时间戳时写入。
_group_send_pause: dict[str, float] = {}


def _bindings_by_account(bindings: dict) -> dict:
    """按原轮询顺序列出账号，每个账号保留绑定成员在文件中的先后顺序。"""
    steamids = {binding["steamid"] for binding in bindings.values()}
    by_account = {sid: {} for sid in steamids}
    for qq, binding in bindings.items():
        by_account[binding["steamid"]][qq] = binding
    return by_account


def _enabled_library(settings: dict, gid: object) -> dict:
    value = settings.get(str(gid), {})
    return value if (isinstance(value, dict) and value.get("enabled") is True
                     and isinstance(value.get("token"), str) and value["token"]) else {}


def _append_event(journal: dict, sid: str, messages: list[dict], targets: list[dict],
                  now: float, *, kind="status", avatar="", persona="") -> None:
    """只向内存记录加入事件，不自行落盘或发送；调用方保存状态与事件后再投递。
    """
    if not targets:
        return
    journal["events"].append({"id": uuid4().hex, "steamid": sid, "created_at": now,
                              "kind": kind, "avatar": avatar, "persona": persona,
                              "messages": messages, "targets": targets})


def _prune_events(journal: dict, now: float) -> None:
    """删除过期或全部目标已完成的事件，并保留最新的有限条队列。
    """
    journal["events"] = [event for event in journal["events"]
                         if now - event["created_at"] < EVENT_TTL
                         and any(not target["done"] for target in event["targets"])][-MAX_EVENTS:]


def _current_target(event: dict, target: dict) -> bool:
    """最后一次发送前检查：绑定 token、群设置和入库功能的开关 token。"""
    if not target_is_current(target, event["steamid"], config._load_bindings()):
        return False
    gid = target["group_id"]
    if gid is not None and should_skip_push(gid, "steam_monitor"):
        return False
    if event["kind"] == "owned":
        setting = _enabled_library(config._load_library_settings(), gid)
        if not setting or setting.get("token") != target.get("library_token"):
            return False
    return True


# 网络发送后重读最新监控文件，只更新对应事件/目标的确认字段，保留等待期间其它任务的入队变化。
# 确认落盘失败与发送失败不是同一件事；处理重试时要考虑消息可能已经送达。
def _record_target(event_id: str, key: str, **changes) -> None:
    """每次投递后重读并保存确认结果，保留网络等待期间新增的其它事件。"""
    journal = config._load_monitor()
    for event in journal["events"]:
        if event["id"] == event_id:
            for target in event["targets"]:
                if target["key"] == key:
                    target.update(changes)
                    config._save_monitor(journal)
                    return


async def _notification_segment(event: dict, message: dict) -> MessageSegment | None:
    """生成单个消息段。只有开玩通知需要渲染卡片。"""
    if not message.get("card_game"):
        return MessageSegment.text(message["text"])
    try:
        from .animation import build_notification
        image = await build_notification(event["steamid"], event["avatar"], event["persona"],
                                         "正在玩", message["card_game"])
        return MessageSegment.image(image) if image else None
    except Exception as exc:
        health.record("steam_monitor", "render", ok=False, error=exc)
        logger.warning(f"[steam] 跳过生成失败的通知卡：{type(exc).__name__}")
        return None


async def _send_message(bot, target: dict, message: Message) -> None:
    """将已组好的消息发回绑定群或私聊。"""
    if target["group_id"] is not None:
        await bot.send_group_msg(group_id=int(target["group_id"]), message=message)
    else:
        await bot.send_private_msg(user_id=int(target["members"][0]["qq"]), message=message)


def _event_ret_payload(text: str) -> dict | None:
    """NapCat 把 sendMsg 的返回值接在 EventRet: 后面。只取出这段 JSON。"""
    marker = "EventRet:"
    index = text.find(marker)
    if index < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[index + len(marker):].strip())
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _kernel_reject(exc: Exception) -> dict | None:
    """sendMsg 的 result 不是 0 时，NapCat 立刻抛 EventChecker Failed。

    返回 result / errMsg。普通失败（超时、退群文案、没有这段标记）返回 None。
    """
    info = getattr(exc, "info", None)
    blobs: list[str] = []
    if isinstance(info, dict):
        for key in ("wording", "message", "msg"):
            value = info.get(key)
            if isinstance(value, str) and value:
                blobs.append(value)
    blobs.append(str(exc))
    blob = next((item for item in blobs if "EventChecker Failed" in item), "")
    if not blob:
        return None
    payload = _event_ret_payload(blob)
    err = ""
    result = None
    if payload is not None:
        result = payload.get("result")
        err = " ".join(str(payload.get("errMsg") or "").split())
    return {"result": result, "err": err, "parsed": payload is not None}


def _failure_detail(exc: Exception) -> str:
    """失败日志带上 QQ 返回码和原因，不带消息正文。

    EventChecker 的有用字段在 EventRet JSON 里。整段 wording 超过 120 字时，
    截断会把 result 和 errMsg 切掉，所以内核拒绝改记这两个字段。
    """
    info = getattr(exc, "info", None)
    retcode = info.get("retcode") if isinstance(info, dict) else None
    kernel = _kernel_reject(exc)
    if kernel is not None:
        shown = kernel["result"] if kernel["parsed"] else "?"
        err = kernel["err"] or ("空" if kernel["parsed"] else "未解析")
        if len(err) > 80:
            err = err[:80] + "…"
        return f"{type(exc).__name__} retcode={retcode} kernel={shown} err={err}"
    if not isinstance(info, dict):
        return type(exc).__name__
    wording = " ".join(str(info.get("wording") or info.get("msg") or "").split())
    if len(wording) > 120:
        wording = wording[:120] + "…"
    return f"{type(exc).__name__} retcode={info.get('retcode')} wording={wording}"


def _field(obj, name: str):
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _mute_deadline(info) -> float:
    """OneBot 的 shut_up_timestamp 是禁言结束的 unix 时间，0 表示没被禁言。"""
    raw = _field(info, "shut_up_timestamp") if info is not None else None
    try:
        stamp = int(raw)
    except (TypeError, ValueError):
        return 0.0
    return float(stamp) if stamp > 0 else 0.0


async def _call_bot(bot, name: str, **kwargs):
    method = getattr(bot, name, None)
    if method is None:
        return None
    try:
        return await asyncio.wait_for(method(**kwargs), timeout=8)
    except Exception:
        return None


async def _read_group_send_block(bot, group_id) -> str:
    """消息被内核拒绝后，用只读接口区分退群和禁言。

    群列表必须非空，且里面没有这个群，才算退群。空列表或接口失败都不摘群。
    禁言只认成员信息里尚未到期的 shut_up_timestamp。
    """
    gid = str(group_id)
    groups = await _call_bot(bot, "get_group_list")
    if isinstance(groups, list) and groups:
        present = {str(_field(item, "group_id") or "") for item in groups}
        present.discard("")
        if gid not in present:
            return "left"
    self_id = getattr(bot, "self_id", None)
    if self_id is not None:
        info = await _call_bot(
            bot, "get_group_member_info",
            group_id=int(gid), user_id=int(self_id), no_cache=True,
        )
        until = _mute_deadline(info)
        if until > time.time():
            _group_send_pause[gid] = until
            return "muted"
    return "unknown"


def _abandon_left_group(event_id: str, target: dict) -> None:
    drop_push_target(target["group_id"])
    _record_target(event_id, target["key"], done=True)
    target["done"] = True
    logger.warning(f"[steam] {target['key']} 已不在群内，不再重试，并已摘掉推送目标")


async def _on_send_failure(bot, event_id: str, target: dict, exc: Exception, *, label: str) -> str:
    """处理一条消息发送失败。返回 retry、pause 或 stop。

    pause 只用于已确认的禁言，不增加 attempts。
    """
    gid = target.get("group_id")
    if gid is not None and is_left_group_error(exc):
        _abandon_left_group(event_id, target)
        return "stop"
    if _kernel_reject(exc) is None:
        return "retry"
    detail = _failure_detail(exc)
    if gid is not None:
        kind = await _read_group_send_block(bot, gid)
        if kind == "left":
            _abandon_left_group(event_id, target)
            return "stop"
        if kind == "muted":
            health.record("steam_monitor", "delivery", ok=False, error=exc)
            until = _group_send_pause[str(gid)]
            when = time.strftime("%m-%d %H:%M:%S", time.localtime(until))
            logger.warning(
                f"[steam] {target['key']} {label}被 QQ 内核拒绝，机器人被禁言到 {when}，"
                f"这之前不再发 Steam 通知：{detail}"
            )
            return "pause"
    health.record("steam_monitor", "delivery", ok=False, error=exc)
    _record_target(event_id, target["key"], done=True)
    target["done"] = True
    logger.warning(f"[steam] {target['key']} {label}被 QQ 内核拒绝，不再重试这条：{detail}")
    return "stop"


def _remember_failure(event_id: str, target: dict, exc: Exception) -> None:
    """记录当前消息的失败并安排退避。"""
    health.record("steam_monitor", "delivery", ok=False, error=exc)
    attempts = target["attempts"] + 1
    _record_target(event_id, target["key"], attempts=attempts,
                   next_attempt_at=time.time() + min(60 * 2 ** (attempts - 1), 300),
                   done=attempts >= MAX_ATTEMPTS)
    target["attempts"] = attempts
    target["done"] = attempts >= MAX_ATTEMPTS
    logger.warning(f"[steam] {target['key']} 通知失败，尝试 {attempts}/{MAX_ATTEMPTS}："
                   f"{_failure_detail(exc)}")


async def _send_segment(bot, event_id: str, target: dict, segment: MessageSegment) -> str:
    """advance 表示推进游标，pause 阻止后续事件越过本条，stop 只结束本次目标。"""
    label = "图片" if segment.type == "image" else "文字"
    try:
        await asyncio.wait_for(
            _send_message(bot, target, Message(segment)),
            timeout=SEND_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        health.record("steam_monitor", "delivery", ok=False, error=exc)
        logger.warning(f"[steam] {target['key']} {label}发送超时，可能已送达，不再重发")
    except Exception as exc:
        action = await _on_send_failure(bot, event_id, target, exc, label=label)
        if action == "retry":
            _remember_failure(event_id, target, exc)
            return "stop" if target["done"] else "pause"
        return action
    else:
        health.record("steam_monitor", "delivery")
    return "advance"


def _advance_target(event: dict, target: dict, index: int) -> None:
    """先写确认，再更新本轮内存。切换游戏时下一条从零开始计算失败次数。"""
    changes = {
        "next_message": index + 1, "text_done": False, "attempts": 0, "next_attempt_at": 0,
        "done": index + 1 == len(event["messages"]),
    }
    _record_target(event["id"], target["key"], **changes)
    target.update(changes)


async def _deliver_target(bot, event: dict, target: dict, segments: dict) -> bool:
    """按顺序投递这一个目标。返回 True 时，同账号的后续事件需等待该目标。"""
    event_id = event["id"]
    if not _current_target(event, target):
        _record_target(event_id, target["key"], done=True)
        return False
    if target["next_attempt_at"] > time.time():
        return True
    gid = target.get("group_id")
    if gid is not None and _group_send_pause.get(str(gid), 0) > time.time():
        return True

    for index in range(target["next_message"], len(event["messages"])):
        if index not in segments:
            segments[index] = await _notification_segment(event, event["messages"][index])
        # 渲染可能很慢，必须再次核对有效期、绑定与群开关。
        if time.time() - event["created_at"] >= EVENT_TTL or not _current_target(event, target):
            _record_target(event_id, target["key"], done=True)
            return False

        segment = segments[index]
        # 旧队列可能已确认文字但还没推进下标。后续卡片仍要发送。
        if segment is not None and not (segment.type == "text" and target.get("text_done")):
            action = await _send_segment(bot, event_id, target, segment)
            if action != "advance":
                return action == "pause"
        _advance_target(event, target, index)
        await asyncio.sleep(0.3)
    return False


async def drain_events(bot) -> None:
    """只重试失败目标；每个目标保持事件顺序，静音/解绑目标消费后不补发。

    blocked 用同账号与同目标拦住后续事件，防止旧通知待重试时新通知越过它。
    每条待发通知只发送一个消息段，开玩是卡片，退出和入库是文字。
    发送超时视为可能已经送达，不增加 attempts，也不安排重试。
    确认丢失仍可能重复，QQ 接口没有持久化幂等键，不能承诺任何故障下只发一次。
    """
    async with _delivery_lock:
        journal = config._load_monitor()
        before = len(journal["events"])
        _prune_events(journal, time.time())
        if len(journal["events"]) != before:
            config._save_monitor(journal)
        event_ids = [event["id"] for event in journal["events"]]
        blocked = set()
        for event_id in event_ids:
            # 不能沿用一开始的整份记录：另一个低频任务可能刚刚新增了事件。
            current = config._load_monitor()
            event = next((item for item in current["events"] if item["id"] == event_id), None)
            if event is None:
                continue
            segments = {}
            for target in event["targets"]:
                order_key = (event["steamid"], target["key"])
                if target["done"] or order_key in blocked:
                    continue
                if await _deliver_target(bot, event, target, segments):
                    blocked.add(order_key)
        latest = config._load_monitor()
        _prune_events(latest, time.time())
        config._save_monitor(latest)
        targets = [t for e in latest["events"] for t in e["targets"] if not t["done"]]
        health.gauge("steam_monitor", pending=len(targets), retrying=sum(t["attempts"] > 0 for t in targets))


# 批量请求玩家当前状态，调用 transitions 计算变化，再把新状态和全部投递目标一起保存。
# 持久化成功后才开始 QQ 投递；API 缺少某个账号时视为未知，不制造退出通知。
async def _fetch_summaries(steamids: list[str]) -> dict:
    """查询失败时返回空结果，由状态机按未知处理，不能当成退出。"""
    global _poll_fail_streak
    if not steamids:
        return {}
    try:
        summaries = await api._get_summaries(steamids)
    except Exception as exc:
        _poll_fail_streak += 1
        health.record("steam_monitor", "fetch", ok=False, error=exc)
        if _poll_fail_streak == 1 or _poll_fail_streak % 10 == 0:
            logger.warning(f"[steam] 状态查询连续失败 {_poll_fail_streak} 次：{type(exc).__name__}")
            # 代理可能刚恢复，丢掉按旧代理建的客户端，下一轮重新选。
            try:
                asyncio.get_running_loop().create_task(config._close_client())
            except RuntimeError:
                pass
        return {}
    health.record("steam_monitor", "fetch")
    _poll_fail_streak = 0
    return summaries


def _record_players(summaries: dict) -> None:
    """按请求结束后的最新绑定，原子保存状态和投递事件。"""
    bindings = config._load_bindings()
    journal = config._load_monitor()
    now = time.time()
    confirmations = config._int_cfg("steam_stop_confirmations", 2, maximum=10)
    changed = False
    for sid, account_bindings in _bindings_by_account(bindings).items():
        try:
            player = summaries.get(sid)
            entry = journal["players"].get(sid)
            if entry is not None and not isinstance(entry, dict):
                logger.warning(f"[steam] {sid} 状态格式异常，重新建立基线")
                entry = None
            state, transitions = observe(entry, player, now, confirmations)
            if state is not None and state != journal["players"].get(sid):
                journal["players"][sid] = state
                changed = True
            if transitions:
                persona = str(player.get("personaname") or sid)
                messages = transition_messages(persona, transitions)
                _append_event(journal, sid, messages, targets_for(account_bindings, sid), now,
                              avatar=str(player.get("avatarfull") or ""), persona=persona)
                changed = True
        except Exception as exc:
            # 一个账号的异常不能阻止其它账号状态保存。
            logger.warning(f"[steam] {sid} 状态处理失败：{type(exc).__name__}")
    _prune_events(journal, now)
    if changed:
        config._save_monitor(journal)


async def poll_once(bot) -> None:
    """批量查询状态，保存后再投递。"""
    async with _poll_lock:
        if not config._cfg("steam_api_key"):
            return
        bindings = config._load_bindings()
        steamids = list({binding["steamid"] for binding in bindings.values()})
        summaries = await _fetch_summaries(steamids)
        _record_players(summaries)
        await drain_events(bot)


# 请求按 Steam 账号合并，基线和开关 token 按群分别保存；某群首次开启只建立基线。
# 安静或禁用群仍可推进已取得的基线，但跳过推送，因此恢复后不会补发积压入库事件。
def _due_libraries() -> dict:
    """同一账号只请求一次，保留各群的开关 token 用于稍后复核。"""
    settings = config._load_library_settings()
    bindings = config._load_bindings()
    journal = config._load_monitor()
    now = time.time()
    interval = config._int_cfg("steam_owned_game_interval_seconds", 3600, minimum=600)
    requested = {}
    for sid, account_bindings in _bindings_by_account(bindings).items():
        for target in targets_for(account_bindings, sid):
            gid = target["group_id"]
            setting = _enabled_library(settings, gid) if gid is not None else {}
            if not setting:
                continue
            baseline = journal["owned_games"].get(gid, {}).get(sid, {})
            if (baseline.get("token") != setting.get("token")
                    or now - baseline.get("checked_at", 0) >= interval):
                target["library_token"] = setting["token"]
                requested.setdefault(sid, []).append(target)
    return requested


async def _fetch_libraries(requested: dict) -> list:
    """最多两个账号同时查询。一个账号不可见时仍处理其他账号。"""
    semaphore = asyncio.Semaphore(2)

    # 信号量限制同时请求游戏库的账号数；单个账号失败返回 (账号, None)，让其它账号继续。
    async def fetch(sid):
        async with semaphore:
            try:
                return sid, await api._get_owned_games_full(sid)
            except Exception as exc:
                logger.warning(f"[steam] {sid} 游戏库检查失败，保留基线：{type(exc).__name__}")
                return sid, None

    return await asyncio.gather(*(fetch(sid) for sid in requested))


def _record_libraries(requested: dict, results: list) -> None:
    """重读记录，避免覆盖网络等待期间新写入的玩家状态或已确认的投递。"""
    journal = config._load_monitor()
    settings = config._load_library_settings()
    bindings = config._load_bindings()
    now = time.time()
    changed = False
    for sid, games in results:
        current = None
        if isinstance(games, list):
            current = {
                str(game["appid"]): str(game.get("name") or f"AppID {game['appid']}")
                for game in games if isinstance(game, dict) and game.get("appid")
            }
        for target in requested[sid]:
            gid = target["group_id"]
            setting = _enabled_library(settings, gid)
            if setting.get("token") != target["library_token"] or not target_is_current(target, sid, bindings):
                continue
            group = journal["owned_games"].setdefault(gid, {})
            group[sid], new_ids = library_change(group.get(sid, {}), current, setting["token"], now)
            if new_ids and current is not None:
                text = library_message(sid, current, new_ids)
                _append_event(journal, sid, [{"text": text}], [target], now, kind="owned")
            changed = True
    if changed:
        _prune_events(journal, now)
        config._save_monitor(journal)


async def poll_library_once(bot) -> None:
    """游戏库低频检查：同账号只请求一次，但各群独立建立首次基线。"""
    async with _library_lock:
        if not config._cfg("steam_api_key"):
            return
        requested = _due_libraries()
        results = await _fetch_libraries(requested)
        _record_libraries(requested, results)
        await drain_events(bot)
