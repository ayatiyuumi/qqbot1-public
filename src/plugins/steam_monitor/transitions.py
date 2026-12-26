"""Steam 状态转换：只计算，不访问网络、不写文件，方便离线验证。

一次查询缺少游戏编号可能只是状态抖动。保留原游戏，连续确认两次再退出；
退出时间采用首次缺失的时间，确认等待不额外增加游玩时长。

observe 输出事件描述，transition_messages 决定文字和卡片的先后顺序。
library_change 单独计算每个群的游戏库变化。targets_for 用同账号同群去重，target_is_current 用绑定代次
复核旧事件；本文件是纯计算层，不读取真实状态文件。
"""

from copy import deepcopy
import math


def _reset_stop(state: dict) -> None:
    state.pop("pending_stop_count", None)
    state.pop("pending_stop_at", None)


def _valid_time(value: object) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _stop_confirmed(state: dict, now: float, confirmations: int) -> bool:
    """只计连续的明确空闲。缺失或损坏的旧计数从本次重新开始。"""
    previous = state.get("pending_stop_count")
    if type(previous) is not int or previous <= 0 or not _valid_time(state.get("pending_stop_at")):
        previous = 0
        state["pending_stop_at"] = now
    state["pending_stop_count"] = previous + 1
    return previous + 1 >= max(1, confirmations)


def _stop_event(state: dict, oldid: str, now: float) -> dict:
    """换游戏与确认退出共用截止时刻，确认所花的时间不计入游玩时长。"""
    started = state.get("started_at")
    stopped = state.get("pending_stop_at")
    started = started if _valid_time(started) else now
    stopped = stopped if _valid_time(stopped) else now
    return {
        "kind": "stop",
        "game_name": str(state.get("game_name") or "") or f"AppID {oldid}",
        "duration": max(0, stopped - started),
    }


def observe(entry: dict | None, player: dict | None, now: float,
            confirmations: int = 2) -> tuple[dict | None, list[dict]]:
    """只修改副本。首次查询建立基线，未知响应中断确认，换游戏先退出后进入。"""
    result = deepcopy(entry)
    if player is None:
        if result is not None:
            _reset_stop(result)
        return result, []

    gameid = str(player.get("gameid") or "0")
    name = str(player.get("gameextrainfo") or "")
    if result is None:
        return {"gameid": gameid, "game_name": name,
                "started_at": now if gameid != "0" else None}, []

    oldid = str(result.get("gameid") or "0")
    events = []
    if oldid != gameid:
        if oldid != "0":
            if gameid == "0" and not _stop_confirmed(result, now, confirmations):
                return result, []
            events.append(_stop_event(result, oldid, now))
        if gameid != "0":
            events.append({"kind": "start", "game_name": name or f"AppID {gameid}"})
            result["started_at"] = now
    elif gameid != "0":
        name = name or result.get("game_name", "")

    _reset_stop(result)
    result.update(gameid=gameid, game_name=name)
    if gameid == "0":
        result["started_at"] = None
    return result, events


def targets_for(bindings: dict, steamid: str) -> list[dict]:
    """同账号同群只产生一个目标；保留所有原始绑定者以便发送前复核。"""
    targets = {}
    for qq, binding in bindings.items():
        if str(binding.get("steamid")) != steamid:
            continue
        gid = binding.get("group_id")
        gid = str(gid) if gid is not None else None
        key = f"group:{gid}" if gid is not None else f"private:{qq}"
        target = targets.setdefault(key, {"key": key, "group_id": gid, "members": [],
                                          "next_message": 0, "attempts": 0,
                                          "next_attempt_at": 0, "done": False})
        target["members"].append({"qq": str(qq), "token": str(binding.get("token") or "")})
    return list(targets.values())


# 事件目标保留原绑定成员和 token，发送前用最新 bindings 逐个核对。
# 同群仍有一个原始绑定者匹配即可发送该群一次；解绑/重绑得到新 token 后旧事件不会继续作用于该用户。
def target_is_current(target: dict, steamid: str, bindings: dict) -> bool:
    """解绑或重绑后旧 token 不匹配；同群尚有其他原绑定者时仍可发送一次。"""
    for member in target["members"]:
        binding = bindings.get(member["qq"], {})
        gid = binding.get("group_id")
        gid = str(gid) if gid is not None else None
        if (str(binding.get("steamid")) == steamid and gid == target["group_id"]
                and str(binding.get("token") or "") == member["token"]):
            return True
    return False


def fmt_duration(seconds: float) -> str:
    """用小时和完整分钟显示已观测时长，供退出通知与群状态共用。"""
    minutes = int(seconds) // 60
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}小时{minutes}分钟" if minutes else f"{hours}小时"
    return f"{minutes} 分钟" if minutes > 0 else "不到 1 分钟"


def transition_messages(persona: str, transitions: list[dict]) -> list[dict]:
    """切换游戏时先给出退出时长，再生成新游戏卡片。开玩不附带文字。"""
    messages = []
    for change in transitions:
        game = change["game_name"]
        if change["kind"] == "start":
            messages.append({"card_game": game})
        else:
            duration = fmt_duration(change["duration"])
            messages.append({"text": f"{persona} 退出了 {game}，本次时长 {duration}"})
    return messages


def library_change(old: dict, current: dict | None, token: str, now: float) -> tuple[dict, list[str]]:
    """计算一次游戏库快照。不可见时保留原有记录，首次可见时只建立基线。"""
    initialized = old.get("token") == token and old.get("initialized", "appids" in old)
    if current is None:
        # 失败或私密也要记录检查时间，避免下一分钟又发起请求。
        return {
            **old, "checked_at": now, "token": token, "initialized": bool(initialized),
        }, []

    previous = set(old.get("appids", [])) if initialized else set()
    appids = set(current)
    # 部分返回或临时空列表不能抹掉已知游戏，否则下次可能重复通知。
    updated = {
        "token": token, "checked_at": now, "initialized": True,
        "appids": sorted(previous | appids),
    }
    return updated, sorted(appids - previous) if initialized else []


def library_message(sid: str, current: dict, new_appids: list[str]) -> str:
    """通知最多列出二十个游戏名。"""
    names = [f"《{current[appid]}》" for appid in new_appids[:20]]
    if len(new_appids) > 20:
        names.append(f"另有 {len(new_appids) - 20} 款")
    return f"Steam 账号 {sid} 的游戏库新增了：\n" + "\n".join(names)
