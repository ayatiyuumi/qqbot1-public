"""steam_monitor 的配置、文件路径与数据读写。

集中放：文件路径、各类可调常量、.env 配置读取（STEAM_API_KEY / STEAM_PROXY）、
复用的 httpx 客户端，以及绑定关系 / 监控状态 / 缓存的加载与保存。
其它子模块（api / steamid / card / handlers）从这里 import 常量与工具函数。

新版 bindings 的每条记录还带 token（绑定代次标记，不是 API 密钥）；
解绑后重绑会换标记，让等待中的旧通知失效。monitor.json 保存 players、
events 和 owned_games 三类状态；存在但损坏会报错，避免清空后误发历史。
"""

# asyncio：代理变更时关掉旧客户端
import asyncio
# time：取「当前时间戳」，用来初始化监控基线
import time
from pathlib import Path

# httpx：发 HTTP 请求（这里只负责「复用一个长连接客户端」，请求逻辑在 api.py）
import httpx

from src.bot_core.runtime_settings import read_setting as _cfg
from src.bot_core.json_store import atomic_write_json, load_json
from src.bot_core.qq_ids import parse_qq_number
# 统一选择出站代理：优先使用全局代理配置，并兼容本插件旧的 STEAM_PROXY。
from src.proxy_access import first_available_proxy


# 文件路径 / 可改配置

# 绑定关系文件：QQ 号对应 SteamID、通知群和绑定代次 token；兼容旧字符串格式。
# 绑定时写入，解绑时删除。token 用来识别这一轮绑定，不是登录凭据。
BINDINGS_FILE = Path(__file__).resolve().parent / "bindings.json"

# 监控状态文件：记录每个 Steam 账号「上次在玩什么、什么时候开始玩的」。
# 机器人自己维护，不用手动改。
STATE_FILE = Path(__file__).resolve().parent / "state.json"

# 缓存文件：保存游戏库、成就、玩家摘要与装备物品等最近成功的资料。
# 各字段的有效期和失败回退在 api.py；缓存能省重复请求，但不保证所有查询立即完成。
CACHE_FILE = Path(__file__).resolve().parent / "cache.json"

# 新版监控把玩家状态、待发送通知和入库基线放在同一份原子记录中。
# 旧 state.json 只作为首次迁移来源，避免“状态已更新、通知还没记录”的中间状态。
MONITOR_FILE = Path(__file__).resolve().parent / "monitor.json"
LIBRARY_SETTINGS_FILE = Path(__file__).resolve().parent / "library_settings.json"

# 缓存有效期（秒）：6 小时。太久数据不新鲜，太短又白费成就查询的功夫。
_CACHE_TTL = 6 * 3600

# 查成就时最多同时并发几个请求（太大容易被 Steam 限流，进而影响监控轮询）
_ACH_CONCURRENCY = 2

# 卡片里「最近解锁的成就」图标显示几个
_ACH_RECENT = 6

# 后台轮询间隔（秒）。设太小会频繁请求 Steam，没必要（游戏进出本来就有几秒~几十秒延迟）。
POLL_INTERVAL_SECONDS = 60

# 单次 HTTP 请求超时（秒）
_TIMEOUT = 20

# 连接代理 / Steam 服务器的最长等待时间。连接阶段比读响应更容易卡住，单独缩短它，
# 失败后就能更快切到下一次重试，而不是整整等 20 秒。
_CONNECT_TIMEOUT = 8

# 复用连接池里的空闲连接最多保留多久（秒）。Steam/代理偶尔会主动断开旧连接，
# 不把它们留得太久能减少下一次请求撞上坏连接的概率。
_KEEPALIVE_EXPIRY = 30

# 网络出错 / 被限流时最多重试几次（代理到 Steam 的链路偶发抽风，多试几次成功率更高）
_MAX_RETRIES = 5

# 请求头：带上浏览器 UA 更稳妥
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
}

# 排查用开关：True 时把轮询到的状态变化打到日志；排查完改回 False。
_DEBUG = False

# SteamID64 的「起点偏移量」：所有个人账号的 steamid64 都等于
#   76561197960265728 + 账号数字ID(account_id)
_STEAM64_BASE = 76561197960265728


def _proxy() -> str:
    """Steam API 的代理地址。

    优先使用 .env.prod 的统一 OUTBOUND_PROXY_PRIMARY / FALLBACK；
    STEAM_PROXY 只作为旧配置兼容备用值。
    """
    return first_available_proxy((_cfg("steam_proxy") or "").strip())


def _direct_fallback_enabled() -> bool:
    """是否允许代理失败后尝试直连（默认关闭）。

    国内网络通常直连 Steam API 不可达；这种环境下盲目直连只会占掉重试次数。
    只有用户明确在 .env.prod 设置 STEAM_DIRECT_FALLBACK=true 时才启用。
    """
    return (_cfg("steam_direct_fallback") or "").strip().lower() in {"1", "true", "yes", "on"}


# 复用的 httpx 客户端：避免每次请求都重新建连（新建 TCP + CONNECT 隧道 + TLS 握手
# 更容易撞上「Server disconnected」），保持长连接更稳也更快。
_client: httpx.AsyncClient | None = None
# 上次建客户端时选中的代理；变了就要重建，避免一直用失效的旧连接。
_client_proxy = object()
# 仅在配置了代理且代理链路失败时才使用的直连客户端。单独保存，避免直连/代理
# 两种连接池互相污染，也避免常规请求绕过用户明确配置的代理。
_direct_client: httpx.AsyncClient | None = None


def _client_kwargs() -> dict:
    """返回两个 HTTP 客户端共用的安全连接参数。"""
    return {
        # connect/read/pool 分开设置：代理连不上时快速失败，正常查询仍保留足够读取时间。
        "timeout": httpx.Timeout(
            connect=_CONNECT_TIMEOUT,
            read=_TIMEOUT,
            write=_TIMEOUT,
            pool=_CONNECT_TIMEOUT,
        ),
        "follow_redirects": True,
        "headers": _HEADERS,
        "trust_env": False,
        # 走本地代理时 HTTP/2 容易留下不释放的连接。池子被占满后，新请求
        # 还没开始连接就会报 PoolTimeout。Steam 这里只拉 JSON，用 HTTP/1.1。
        "http2": False,
        "limits": httpx.Limits(
            max_connections=20,
            max_keepalive_connections=10,
            keepalive_expiry=_KEEPALIVE_EXPIRY,
        ),
    }


def _schedule_aclose(client: httpx.AsyncClient) -> None:
    """有事件循环时才异步关闭旧客户端，避免同步路径里卡住。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(client.aclose())


def _retire_client(client: httpx.AsyncClient) -> None:
    """连接池已经拿不到连接时丢掉这个客户端。先摘掉全局引用，再在后台关闭。

    必须先摘引用：若先等待 aclose，卡住的连接会让关闭一直不返回，
    后面的轮询仍拿到同一个满池客户端。
    """
    global _client, _direct_client, _client_proxy
    if client is _client:
        _client = None
        _client_proxy = object()
    elif client is _direct_client:
        _direct_client = None
    else:
        return
    if not client.is_closed:
        _schedule_aclose(client)


def _get_client() -> httpx.AsyncClient:
    """返回复用的 httpx 客户端；还没建、已关闭，或可用代理变了就按当前配置新建。"""
    global _client, _client_proxy
    proxy = _proxy()
    if _client is None or _client.is_closed or _client_proxy != proxy:
        old = _client
        kwargs = _client_kwargs()
        if proxy:
            kwargs["proxy"] = proxy
        _client = httpx.AsyncClient(**kwargs)
        _client_proxy = proxy
        if old is not None and not old.is_closed:
            _schedule_aclose(old)
    return _client


def _get_direct_client() -> httpx.AsyncClient:
    """返回不走任何出站代理的备用直连客户端（仅供 API 失败兜底）。"""
    global _direct_client
    if _direct_client is None or _direct_client.is_closed:
        _direct_client = httpx.AsyncClient(**_client_kwargs())
    return _direct_client


async def _close_client() -> None:
    """关闭复用的 httpx 客户端（机器人停机或代理恢复时调用）。

    先摘掉全局引用再关闭。aclose 若卡在坏连接上，下一轮仍能新建客户端。
    """
    global _client, _direct_client, _client_proxy
    client = _client
    direct = _direct_client
    _client = None
    _direct_client = None
    _client_proxy = object()
    if client is not None and not client.is_closed:
        await client.aclose()
    if direct is not None and not direct.is_closed:
        await direct.aclose()


# 读 / 写绑定关系和监控状态

def _load_mapping(path: Path) -> dict:
    """文件不存在可首次创建。已有文件损坏则停止本轮，不能当作全部解绑或关停。"""
    try:
        data = load_json(path)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Steam 配置顶层必须是对象")
    return data


def _load_bindings() -> dict:
    """兼容旧版的纯 SteamID。保留其他成员的额外字段，异常记录不能被静默丢弃。"""
    normalized = {}
    for qq, value in _load_mapping(BINDINGS_FILE).items():
        if isinstance(value, str):
            value = {"steamid": value, "group_id": None}
        if not isinstance(value, dict) or not parse_qq_number(qq):
            raise ValueError("Steam 绑定记录无效")
        sid = value.get("steamid")
        group = value.get("group_id")
        if not isinstance(sid, (str, int)) or isinstance(sid, bool) or not str(sid).strip():
            raise ValueError("Steam 账号不能为空")
        if group is not None and parse_qq_number(str(group)) is None:
            raise ValueError("Steam 绑定的群号无效")
        normalized[qq] = {
            **value, "steamid": str(sid).strip(), "group_id": group, "token": str(value.get("token") or ""),
        }
    return normalized


def _binding_steamid(v) -> str | None:
    """从一条绑定记录里取出 steamid（兼容旧格式字符串和新格式字典）。"""
    if isinstance(v, dict):
        return v.get("steamid")
    return v


def _save_bindings(bindings: dict) -> None:
    """把绑定关系写回 bindings.json。"""
    atomic_write_json(BINDINGS_FILE, bindings)


def _load_state() -> dict:
    """读取监控状态：{ SteamID64: {"gameid": str, "game_name": str, "started_at": float|None} }。"""
    return _load_monitor()["players"]


def _save_state(state: dict) -> None:
    """更新玩家状态，同时保留待发送通知与入库基线。"""
    journal = _load_monitor()
    journal["players"] = state
    _save_monitor(journal)


def _load_monitor() -> dict:
    """读取可靠性记录；已存在但损坏时停止本轮，不能默默重置后重复播报。"""
    if MONITOR_FILE.exists():
        data = load_json(MONITOR_FILE)
        if (not isinstance(data, dict) or data.get("version") != 1
                or not isinstance(data.get("players"), dict)
                or not isinstance(data.get("events"), list)
                or not isinstance(data.get("owned_games"), dict)):
            raise ValueError("Steam monitor.json 格式无效，请检查备份")
        return data
    players = load_json(STATE_FILE) if STATE_FILE.exists() else {}
    if not isinstance(players, dict):
        raise ValueError("旧 Steam state.json 格式无效")
    return {"version": 1, "players": players, "events": [], "owned_games": {}}


def _save_monitor(journal: dict) -> None:
    """状态和通知队列一起落盘，写入失败时不得继续发送。"""
    atomic_write_json(MONITOR_FILE, journal)


def _load_library_settings() -> dict:
    """入库推送默认关闭。损坏时暂停读取和修改，避免覆盖配置或误消费旧通知。"""
    data = _load_mapping(LIBRARY_SETTINGS_FILE)
    for gid, setting in data.items():
        if not parse_qq_number(gid) or not isinstance(setting, dict):
            raise ValueError("Steam 入库设置的群记录无效")
        if not isinstance(setting.get("enabled"), bool):
            raise ValueError("Steam 入库设置的开关无效")
        if setting["enabled"] and not (isinstance(setting.get("token"), str) and setting["token"]):
            raise ValueError("Steam 入库设置缺少有效标记")
    return data


def _save_library_settings(settings: dict) -> None:
    atomic_write_json(LIBRARY_SETTINGS_FILE, settings)


def _int_cfg(name: str, default: int, minimum: int = 1, maximum: int = 86400) -> int:
    """把环境文件中的数字转成安全范围内的整数；填错时沿用默认值。"""
    try:
        return min(maximum, max(minimum, int(_cfg(name, str(default)))))
    except (TypeError, ValueError):
        return default


def _current_game_id(player: dict) -> str:
    """从玩家信息里取出「当前游戏编号」，没在玩时返回 "0"。

    注意：Steam 有时把 gameid 返回成数字、有时返回成字符串，所以统一 str() 处理。
    """
    return str(player.get("gameid") or "0")


def _init_state(steamid: str, player: dict) -> None:
    """绑定时初始化监控基线。如果这个账号已经在被监控（别人绑定过），就不动它。"""
    state = _load_state()
    if steamid in state:
        return
    gameid = _current_game_id(player)
    entry = {
        "gameid": gameid,
        "game_name": player.get("gameextrainfo") or "",
        "started_at": time.time() if gameid not in ("", "0") else None,
    }
    state[steamid] = entry
    _save_state(state)


# 读 / 写缓存（游戏库 + 成就总览）

def _load_cache() -> dict:
    """读取缓存文件（游戏库 + 成就总览）。文件缺失/损坏返回空字典。"""
    if not CACHE_FILE.exists():
        return {}
    try:
        data = load_json(CACHE_FILE)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    """把缓存写回 cache.json。"""
    atomic_write_json(CACHE_FILE, cache)
