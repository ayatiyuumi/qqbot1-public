"""棋类游戏的聊天写法和缺少开局条件时的提示，不改变棋局本身。"""

from collections.abc import Iterable
import re

_RULES = {"五子棋": "gomoku", "围棋": "go", "黑白棋": "othello", "奥赛罗": "othello"}
_ORDER = r"(?P<order>先手|执白|后手|执黑)?"
_START = re.compile(r"(?:五子棋|围棋|黑白棋|奥赛罗)" + _ORDER)
_RELOAD = r"(?:重载|恢复)(?P<rule>五子棋|黑白棋|奥赛罗|围棋)棋局"
_MOVE = r"落子\s*(?P<coord>[A-Za-z][0-9]{1,2})"
_IN_GAME = {
    "落子", "显示棋盘", "显示棋局", "查看棋盘", "查看棋局", "悔棋", "跳过", "跳过回合",
    "结束下棋", "结束游戏", "结束象棋",
}


def is_plain_game_request(text: str) -> bool:
    """只有完整的开局、重载和落子写法算操作，提及棋名的普通句子仍可聊天。"""
    text = text.strip()
    return bool(_START.fullmatch(text) or re.fullmatch(_RELOAD, text) or re.fullmatch(_MOVE, text))


def handled_help(text: str, action: str, *, to_me: bool, running: bool) -> bool:
    """Alconna 内置帮助在规则阶段就会发送，不会像正常命令一样阻止后续响应。"""
    if not {"--help", "-h", "?", "--comp", "-cp"}.intersection(text.split()[1:]):
        return False
    if action == "start":
        return to_me and not running
    return not running if action == "reload" else running


def install_shortcuts(upstream, prefixes: Iterable[str]) -> None:
    """上游快捷命令默认也要斜杠。补齐其开局与结束提示中给出的整句示例。"""
    if not prefixes or "" in prefixes:
        return
    # 指定 Alconna 内部转到的完整命令，保留原来的 @、局面、轮次和权限检查。
    prefix = "/" if "/" in prefixes else sorted(prefixes)[0]
    for name, rule in _RULES.items():
        upstream.boardgame.shortcut(
            name + _ORDER, command=prefix + "boardgame", arguments=["--rule", rule, "{order}"],
            wrapper=upstream.boardgame_wrapper, prefix=False, compact=False, fuzzy=False,
        )
    upstream.boardgame_position.shortcut(
        _MOVE, command=prefix + "落子", arguments=["{coord}"], prefix=False, compact=False, fuzzy=False,
    )
    upstream.boardgame_reload.shortcut(
        _RELOAD, command=prefix + "重载棋局", arguments=["--rule", "{rule}"],
        wrapper=upstream.reload_wrapper, prefix=False, compact=False, fuzzy=False,
    )


def unmatched_command(text: str, prefixes: Iterable[str], *, to_me: bool) -> str:
    """只接住明确命令和 @ 机器人的开局请求。普通聊天提到棋名不打断。"""
    text = text.strip()
    if to_me and _START.fullmatch(text):
        return "start"
    for prefix in prefixes:
        if not prefix or not text.startswith(prefix):
            continue
        parts = text[len(prefix):].split(maxsplit=1)
        if not parts:
            continue
        head = parts[0]
        if head == "boardgame" or _START.fullmatch(head):
            return "start"
        if head in {"重载棋局", "恢复棋局"} or re.fullmatch(_RELOAD, head):
            return "reload"
        if head in _IN_GAME:
            return "playing"
    return ""


def usage(action: str, *, private: bool, running: bool) -> str:
    """上游已优先处理能执行的命令，剩下的按会话状态给下一步。"""
    if private:
        return "棋类游戏暂不支持私聊，请在群里 @机器人 发送五子棋、围棋或黑白棋。"
    if running:
        lead = "本群已有一局棋。" if action in {"start", "reload"} else ""
        return lead + "用 /查看棋盘 查看棋局，用 /落子 A1 下棋，参与者可用 /结束下棋 结束。"
    if action == "reload":
        return "请发送 /重载五子棋棋局、/重载围棋棋局 或 /重载黑白棋棋局。"
    return "本群还没有棋局。请先 @机器人 发送五子棋、围棋或黑白棋，开局后用 /落子 A1 下棋。"
