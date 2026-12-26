"""只查询当前群的绑定；重复 Steam 账号合并显示，未知状态不猜测离线。

group_bindings 返回 SteamID → 本群 QQ 成员列表；format_status 只整理
已经查询到的资料，不调用网络、不更新监控。时长从本地观测起点算起，
不能宣称玩家实际启动游戏的时间；缺失结果标为未知。
"""
import math
import time

from .transitions import fmt_duration


def group_bindings(bindings, gid):
    """只取目标群的绑定，将同一 Steam 账号对应的 QQ 成员聚合起来。
    """
    accounts = {}
    for qq, binding in bindings.items():
        if isinstance(binding, dict) and str(binding.get("group_id")) == str(gid):
            sid = str(binding.get("steamid") or "")
            if sid:
                accounts.setdefault(sid, []).append(str(qq))
    return accounts


def format_status(accounts, players, states, names=None, now=None):
    """正在游戏排在前面，未显示游戏居中，缺失结果排最后。
    只有本地状态与当前游戏一致时才显示已观测时长，不推断真实启动时刻。
    """
    names, now = names or {}, time.time() if now is None else now
    rows = []
    playing = 0
    for sid, members in accounts.items():
        who = "、".join(names.get(qq) or qq for qq in members)
        player = players.get(sid)
        if not isinstance(player, dict):
            rows.append((2, f"{who}：状态未知（资料不可见或本次未返回）"))
            continue
        nickname = str(player.get("personaname") or sid)
        gameid = str(player.get("gameid") or "0")
        if gameid != "0":
            playing += 1
            text = f"{who}（{nickname}）：{player.get('gameextrainfo') or 'AppID ' + gameid}"
            state = states.get(sid) or {}
            started = state.get("started_at") if isinstance(state, dict) else None
            if (isinstance(started, (int, float)) and not isinstance(started, bool)
                    and 0 < started <= now and math.isfinite(started) and str(state.get("gameid")) == gameid):
                text += f" · 已观测 {fmt_duration(max(0, now - started))}"
            rows.append((0, text))
        else:
            code = player.get("personastate")
            status = {0: "离线/隐身", 1: "在线", 2: "忙碌", 3: "离开", 4: "暂离", 5: "想交易", 6: "想玩"}.get(code if type(code) is int else None, "状态未知")
            rows.append((1, f"{who}（{nickname}）：{status}，未显示游戏"))
    return [f"本群 Steam · {playing}/{len(accounts)} 个账号正在游戏"] + [text for _, text in sorted(rows, key=lambda r: r[0])]
