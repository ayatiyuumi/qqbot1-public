"""管理命令的内部路由与分级权限。

管理操作直接使用 ``/plugin``、``/bili sub`` 等命令，权限判断仍集中在这里。
``/adm cmd`` 仅用于查看管理菜单，由 ai_chat 注册，不是管理操作的前缀。

权限配置使用 src/admin_roles.json：每个角色是一份明确的 QQ 号列表。空列表代表
尚未授予任何人该角色；配置损坏同样按拒绝处理，避免意外开放高风险操作。
"""

from __future__ import annotations

from src.bot_core.interaction_text import cute_reply

from collections.abc import Awaitable, Callable
from pathlib import Path

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import Rule
from nonebot.typing import T_State

from src.bot_core.json_store import load_json
from src.command_access import register_admin_command
from src.command_registry import command_spec
from src.community_plugins import is_longer_community_command


_ROLES_FILE = Path(__file__).resolve().parent / "admin_roles.json"
_ADMIN_COMMAND, _ADMIN_ALIASES = command_spec("admin.root", "adm")

# route 只存“小写路径 -> (权限角色, 处理函数)”。最长路径优先匹配，例如
# “bili sub” 会优先于未来可能出现的单独 “bili”。
AdminHandler = Callable[[MessageEvent, Matcher, str], Awaitable[None]]
_routes: dict[tuple[str, ...], tuple[str, AdminHandler]] = {}
_root_matchers: dict[str, type[Matcher]] = {}


# 同一主命令既有普通入口又有管理入口时，用第一段参数分流。
# 空参数和公开子命令留给普通响应器；其余进入角色检查。
# 这里只回答是否交给管理响应器，不判断某个 QQ 有没有角色，也不执行操作。
_PUBLIC_FIRST_ARGS: dict[str, frozenset[str]] = {
    "clrm": frozenset({"me"}),
}

# 人设和聊天模型只把明确的切换动作送进管理路由。
_MANAGEMENT_FIRST_ARGS: dict[str, frozenset[str]] = {
    "人设": frozenset({"切换", "全局", "本群"}),
    "聊天模型": frozenset({"切换"}),
}


def _is_management_request(root: str, text: str) -> bool:
    """空参数和公开子命令留给普通入口；其余按根命令决定是否进入角色检查。"""
    words = text.split()
    first = words[0].casefold() if words else ""
    if root == "人设" and first.isascii() and first.isdecimal():
        return True
    managed = _MANAGEMENT_FIRST_ARGS.get(root)
    if managed is not None:
        return first in {item.casefold() for item in managed}
    public = _PUBLIC_FIRST_ARGS.get(root)
    if public is not None:
        return bool(first) and first not in {item.casefold() for item in public}
    return True


# 调用时机：业务插件导入、登记管理入口时；它会修改全局路由表并可能注册 NoneBot 响应器。
# path 是不带 / 的路径，如 bili sub；role 必须对应 admin_roles.json 中的角色键。
# handler 接收事件、当前响应器、已去掉路由词的参数文字；返回一个可 await 的协程。
# 同一主命令共用响应器，不代表共用权限；每条路径仍保存自己的 role。
# reuse_registered_command 用于复用已注册的 /clrm 前缀，防止普通入口与管理入口争抢解析。
def register_admin_route(path: str, role: str, handler: AdminHandler, *, reuse_registered_command: bool = False) -> None:
    """登记一个管理员子命令。

    ``path`` 使用不带斜杠、以空格分隔的路径词，例如 ``"bili sub"`` 或 ``"人设 切换"``。
    重复路径直接报错，避免两个插件悄悄抢到同一条管理员指令。
    若普通入口已经注册同一个主命令，可复用其解析结果，避免重复登记斜杠前缀。
    """
    normalized = tuple(part.lower() for part in path.split() if part)
    if not normalized:
        raise ValueError("管理员命令路径不能为空")
    if normalized in _routes:
        raise ValueError(f"管理员命令已注册：{' '.join(normalized)}")
    _routes[normalized] = (role, handler)

    # 一个分类只注册一个响应器，后续的 sub/unsub 等路由共用它。
    # 响应器属于登记它的业务插件，因此本群开关和安静模式仍能识别所属插件。
    root = normalized[0]
    if root in _root_matchers:
        return

    # 框架已把命令解析结果放进 state['_prefix']；这里核对根命令，再判断参数应该走哪条入口。
    # 返回 False 会让这一个响应器不匹配，并不向用户发送拒绝提示。
    async def management_rule(state: T_State) -> bool:
        prefix = state.get("_prefix", {})
        if prefix.get("command") != (root,):
            return False
        args = prefix.get("command_arg")
        if not isinstance(args, Message):
            return False
        text = args.extract_plain_text()
        if is_longer_community_command(root, text, prefix.get("command_whitespace")):
            return False
        return _is_management_request(root, text)

    if reuse_registered_command:
        # /clrm 已由普通入口登记；这里只增加参数分流，不重复注册命令前缀。
        root_matcher = on_message(rule=Rule(management_rule), priority=4, block=True)
    else:
        root_matcher = on_command(root, rule=Rule(management_rule), priority=4, block=True)
    _root_matchers[root] = root_matcher
    # 精确标记这个响应器：普通白名单不能阻止角色已授权的管理入口；
    # 标记本身不授予权限，下面的分派函数始终检查实际角色。
    register_admin_command(root_matcher)

    # NoneBot 注入 event、matcher 和 CommandArg()；args 不含根命令本身。
    # 仅把参数交给统一分派器，业务插件的处理函数要在角色核对通过后才调用。
    @root_matcher.handle()
    async def handle_management(
        event: MessageEvent, matcher: Matcher, args: Message = CommandArg(),
    ) -> None:
        await dispatch_admin_command(root, event, matcher, args.extract_plain_text())


# 每次从磁盘读取角色名单，适合授权立即生效；不缓存上一次允许的结果。
# user_id 与名单成员统一转为字符串，兼容 JSON 中数字和字符串形式的 QQ 号。
# 文件缺失、JSON 损坏、roles 不是字典、目标角色不是列表，均返回 False。
def _read_roles() -> dict:
    """不完整或不可读的配置不能授予任何角色。"""
    try:
        data = load_json(_ROLES_FILE)
    except Exception:
        return {}
    roles = data.get("roles") if isinstance(data, dict) else None
    return roles if isinstance(roles, dict) else {}


def _has_role(roles: dict, user_id: object, role: str) -> bool:
    members = roles.get(role)
    uid = str(user_id)
    return isinstance(members, list) and bool(uid) and any(str(member).strip() == uid for member in members)


def has_admin_role(user_id: object, role: str) -> bool:
    """实际命令每次重新读取权限，保存后无需重启。"""
    return _has_role(_read_roles(), user_id, role)


def menu_admin_roles() -> Callable[[object, str], bool]:
    """每次生成管理菜单只读一次角色表。这个查询函数只供本次展示使用。"""
    roles = None

    def visible(user_id: object, role: str) -> bool:
        nonlocal roles
        if roles is None:
            roles = _read_roles()
        return _has_role(roles, user_id, role)

    return visible


def admin_command_name() -> str:
    """返回管理菜单的命令名；它只用于 /adm cmd，不影响业务命令。"""
    return _ADMIN_COMMAND


def admin_command_aliases() -> set[str]:
    """返回加载时实际注册的根别名；JSON 改动在重启前不影响当前菜单。"""
    return set(_ADMIN_ALIASES)


# 输入 root 是已匹配的主命令，raw_text 是其后的文字；一起组成用于匹配的完整路径。
# 匹配只把路径词转成小写；传给业务处理器的剩余参数保留原始大小写。
# 最长前缀决定所需角色。匹配后即使权限不足，也不能退回权限更宽的父命令。
# finish 会通知框架结束处理；管理权限拒绝和未知操作都不会继续尝试业务处理器。
async def dispatch_admin_command(
    root: str, event: MessageEvent, matcher: Matcher, raw_text: str,
) -> None:
    """匹配最长路径，检查角色，再把余下参数交给业务插件。"""
    words = [root, *raw_text.split()]
    # 只规范化可能参与匹配的词；长参数不需要参与逐级查找。
    max_depth = max(map(len, _routes), default=0)
    prefix = tuple(word.lower() for word in words[:max_depth])
    for depth in range(len(prefix), 0, -1):
        route = _routes.get(prefix[:depth])
        if route is None:
            continue
        role, handler = route
        if not has_admin_role(event.user_id, role):
            await matcher.finish(
                cute_reply(f"你没有这条命令的管理权限。发送 /{_ADMIN_COMMAND} cmd 查看你有权使用的管理命令。", "permission")
            )
            return
        remaining = " ".join(words[depth:])
        await handler(event, matcher, remaining)
        return

    await matcher.finish(cute_reply(f"未识别这个操作。发送 /{_ADMIN_COMMAND} cmd 查看你有权使用的管理命令和参数。", "usage"))
