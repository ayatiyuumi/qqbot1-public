"""steam_monitor 的 Steam Web API 调用层。

集中放：所有和 Steam 官方 Web API 打交道的函数（查玩家摘要、游戏库、成就、
个人资料背景、下载图片），以及它们的缓存与重试逻辑。

监控使用 _get_summaries 的本轮结果，不使用旧资料缓存猜测游戏进出。
资料卡则允许已成功获取的旧信息降级显示；成就、装备物品和图片的缓存
各有自己的成功判定，读接口失败不能当成零成就或未装备。
"""
# asyncio：sleep（退避重试）、Semaphore（并发控制）、gather（并发下载）
import asyncio
import io
# random：给重试等待加少量随机抖动；多个并发请求失败时不会同一秒一起重试。
import random
# html：把 Steam 个人主页标题中的 HTML 实体还原成人类可读昵称。
from html import unescape as _html_unescape
# re：正则匹配，从个人主页 HTML 里抠背景图地址
import re
# time：给缓存条目打「更新时间」戳
import time
from urllib.parse import urlsplit

# httpx：发 HTTP 请求；HTTPError 用于区分「网络错误」和「业务错误」
import httpx
from PIL import Image

from nonebot.log import logger

from . import config, image_cache

# 普通 Steam Web API Key 使用该公开域名；partner.steam-api.com 会要求更高权限的
# Steamworks Key，不能作为本项目的默认替代。
_STEAM_API_BASE = "https://api.steampowered.com"


def _cache_entry(steamid: str) -> dict:
    entry = config._load_cache().get(steamid)
    return entry if isinstance(entry, dict) else {}


def _fresh(entry: dict, field: str, ttl: int) -> bool:
    """时钟回拨、错误类型和过期时间都触发刷新。"""
    stamp = entry.get(field)
    return type(stamp) in (int, float) and 0 <= time.time() - stamp < ttl


def _update_cache(steamid: str, **fields) -> dict:
    """只合并本次取得的字段，保留网络等待期间其它任务刚写入的资料。

    这里没有 await：重读、合并与原子保存会在同一段同步步骤里完成。
    游戏库、玩家摘要、装备和背景分别更新自己的字段，不覆盖整条账号记录。
    """
    cache = config._load_cache()
    previous = cache.get(steamid)
    entry = dict(previous) if isinstance(previous, dict) else {}
    entry.update(fields)
    cache[steamid] = entry
    config._save_cache(cache)
    return entry


# 请求小工具（切块 / 重试）

def _chunks(items: list, size: int):
    """把列表按 size 个一组切成小段（Steam 一次最多查 100 个账号）。"""
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def _retry_wait(attempt: int, retry_after: str | None = None) -> None:
    """按指数退避等待，并优先尊重 Steam 返回的 Retry-After 秒数。"""
    try:
        wait = float(retry_after) if retry_after else 0.0
    except (TypeError, ValueError):
        wait = 0.0
    # 最长等 20 秒；无服务器建议时按 1.2、2.4、4.8……秒退避。
    wait = min(20.0, wait if wait > 0 else 1.2 * (2 ** (attempt - 1)))
    await asyncio.sleep(wait + random.uniform(0, 0.35))


async def _api_get(interface: str, params: dict) -> dict:
    """请求 Steam Web API，返回 JSON 字典；失败抛异常。

    Steam 的 API 偶尔会「连接刚建立就被服务端断开、连个 HTTP 响应都没有」
    （报错 "Server disconnected without sending a response"），这通常是网络抖动 /
    服务端抽风，不是配置问题。所以这里做「自动重试」：失败就稍等片刻再试几次。
    """
    url = f"{_STEAM_API_BASE}/{interface}"

    for attempt in range(1, config._MAX_RETRIES + 1):
        try:
            # 代理通常更适合访问 Steam。直连兜底仅在用户明确启用时才使用：
            # 国内直连不可达时，盲目切直连反而会浪费原本可用于代理恢复的重试次数。
            use_direct_fallback = (
                bool(config._proxy())
                and config._direct_fallback_enabled()
                and attempt >= config._MAX_RETRIES - 1
            )
            client = config._get_direct_client() if use_direct_fallback else config._get_client()
            resp = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            # 网络层错误（含「Server disconnected」/ 超时 / 连不上代理），没到重试上限就退避重试。
            # 普通断连仍留给 httpx 自己换连接。PoolTimeout 表示池里的连接都不释放，
            # 再在同一个客户端上重试只会继续超时，所以这次先丢掉它。
            if isinstance(exc, httpx.PoolTimeout):
                config._retire_client(client)
            if attempt < config._MAX_RETRIES:
                await _retry_wait(attempt)
                continue
            raise ValueError(
                f"Steam API 请求失败（网络错误 {type(exc).__name__}）"
            ) from exc

        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else {}

        # 429 限流 / 5xx 服务端临时故障：退避重试；其它 4xx（比如 Key 无效）重试也没用
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < config._MAX_RETRIES:
            await _retry_wait(attempt, resp.headers.get("Retry-After"))
            continue

        raise ValueError(f"Steam API 请求失败（HTTP {resp.status_code}）")

    raise ValueError("Steam API 请求失败（多次重试后仍然失败）")


# 玩家基础信息 / 游戏库

async def _get_summaries(steamids: list) -> dict:
    """批量查账号基础信息（含当前游戏）。返回 { steamid64: 玩家信息字典 }。"""
    api_key = config._cfg("steam_api_key")
    if not api_key:
        raise ValueError("尚未配置 STEAM_API_KEY")

    result: dict = {}
    for chunk in _chunks(list(steamids), 100):
        data = await _api_get(
            "ISteamUser/GetPlayerSummaries/v0002/",
            {"key": api_key, "steamids": ",".join(chunk)},
        )
        response = data.get("response") if isinstance(data, dict) else None
        players = response.get("players") if isinstance(response, dict) else None
        # 只有正规空列表才表示没有找到账号。缺字段应交给调用方按查询失败处理。
        if not isinstance(players, list):
            raise ValueError("Steam 玩家摘要缺少有效列表")
        valid = {
            str(player["steamid"]): player
            for player in players if isinstance(player, dict) and str(player.get("steamid")) in chunk
        }
        if players and not valid:
            raise ValueError("Steam 玩家摘要与查询账号不匹配")
        result.update(valid)
    return result


async def _get_public_profile_summary(steamid: str) -> dict | None:
    """从 Steam 社区公开主页提取资料卡最低限度需要的信息。

    此函数不需要 API Key，只作为 Web API 连接超时后的降级方案。它不参与后台
    游戏状态监控（因为网页状态并不适合精确判断进出游戏），仅保证 /steaminfo
    能在已有游戏缓存时继续展示一张完整资料卡。
    """
    url = f"https://steamcommunity.com/profiles/{steamid}/?l=schinese"
    try:
        response = await asyncio.wait_for(config._get_client().get(url), timeout=10)
    except (asyncio.TimeoutError, httpx.HTTPError):
        return None
    if response.status_code != 200:
        return None

    page = response.text
    title = re.search(r"<title>\s*Steam Community\s*::\s*(.*?)\s*</title>", page, re.IGNORECASE | re.DOTALL)
    if not title:
        return None
    name = _html_unescape(re.sub(r"\s+", " ", title.group(1))).strip()

    # og:image 是 Steam 社区公开资料页的头像预览，字段缺失也允许卡片用占位头像。
    avatar = re.search(
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
        page,
        re.IGNORECASE,
    )
    return {
        "steamid": steamid,
        "personaname": name or steamid,
        "profileurl": f"https://steamcommunity.com/profiles/{steamid}/",
        "avatarfull": _html_unescape(avatar.group(1)) if avatar else "",
        # 社区 HTML 降级时没有可靠状态字段，按离线展示，避免假报「在线」。
        "personastate": 0,
        "communityvisibilitystate": 3,
    }


async def _get_player_summary_cached(steamid: str) -> dict | None:
    """查询单个玩家摘要，并在网络失败时回退到最后一次成功资料。

    /steaminfo 的背景、游戏库已经有独立缓存；再缓存玩家摘要后，即使本地代理短暂
    ConnectError，也仍能把上一张完整资料卡发出来，而不是只回复「查询失败」。
    """
    entry = _cache_entry(steamid)
    try:
        # Web API 若在代理链路上卡住，最多等 12 秒就转网页降级，不能让 QQ 命令一直转圈。
        player = (await asyncio.wait_for(_get_summaries([steamid]), timeout=12)).get(steamid)
        if player:
            _update_cache(steamid, player_summary=player, player_summary_at=time.time())
            return player
    except Exception:
        # 先取上一次完整 API 资料作为降级展示；这些是旧状态，不保证当前仍在线。
        if isinstance(entry.get("player_summary"), dict):
            logger.warning(f"[steam] 玩家摘要刷新失败，暂时使用 {steamid} 的旧缓存")
            return entry["player_summary"]
        # 从未成功过时仍尝试公开社区页，避免偶发 ConnectError 直接让命令失败。
        public_player = await _get_public_profile_summary(steamid)
        if public_player:
            _update_cache(steamid, player_summary=public_player, player_summary_at=time.time())
            logger.warning(f"[steam] Web API 不可用，使用 {steamid} 的社区主页资料")
            return public_player
        raise

    # Steam 明确返回空列表通常是账号不存在/不可见，不要把它伪装成旧资料。
    return None


def _game_icon_url(appid, icon_hash) -> str:
    """根据游戏 appid + 图标 hash 拼出完整图标地址；没有 hash 返回空字符串。"""
    if not icon_hash:
        return ""
    return (
        "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/"
        f"{appid}/{icon_hash}.jpg"
    )


def _game_header_url(appid) -> str:
    """返回 Steam 商店使用的游戏横幅图。

    ``header.jpg`` 是 Steam 商店的官方资源，比游戏库里的 32px 图标更适合
    还原个人资料页的「最近游玩」横幅卡片。资源不存在时下载函数会自动回退。
    """
    if not appid:
        return ""
    return f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"


async def _get_owned_games_full(steamid: str):
    """查账号游戏库：返回完整的游戏列表（含时长和图标地址）；隐私隐藏返回 None。

    每个元素形如：
      {"appid": 730, "name": "Counter-Strike 2", "playtime_forever": 10822,
       "playtime_2weeks": 26, "rtime_last_played": 1786724983, "icon_url": "https://..."}
    其中 playtime_forever / playtime_2weeks 的单位都是「分钟」。
    """
    api_key = config._cfg("steam_api_key")
    if not api_key:
        raise ValueError("尚未配置 STEAM_API_KEY")

    data = await _api_get(
        "IPlayerService/GetOwnedGames/v0001/",
        {
            "key": api_key,
            "steamid": steamid,
            "include_appinfo": 1,
            "include_played_free_games": 1,
            # QQ 机器人面向中文群聊，资料卡的游戏名优先请求 Steam 官方简体中文本地化。
            "language": "schinese",
        },
    )
    resp = data.get("response") or {}

    # 隐私隐藏时 response 里没有 games 也没有 game_count，直接当「查不到」处理
    if not isinstance(resp, dict):
        return None
    if "games" not in resp and "game_count" not in resp:
        return None

    # 只返回数量但遗漏列表不是一个可靠的“空库”，不能拿它初始化入库基线。
    if "games" not in resp and resp.get("game_count") != 0:
        return None
    if "games" in resp and not isinstance(resp["games"], list):
        return None
    if resp.get("game_count") and not resp.get("games"):
        return None

    games = resp.get("games") or []
    out = []
    for g in games:
        if not isinstance(g, dict):
            continue
        appid = g.get("appid")
        out.append({
            "appid": appid,
            "name": g.get("name") or f"AppID {appid}",
            "playtime_forever": int(g.get("playtime_forever") or 0),
            "playtime_2weeks": int(g.get("playtime_2weeks") or 0),
            "rtime_last_played": g.get("rtime_last_played"),
            "icon_url": _game_icon_url(appid, g.get("img_icon_url")),
            "header_url": _game_header_url(appid),
        })
    return out


# 成就

async def _get_achievements(steamid: str, appid, *, strict: bool = False):
    """查某个游戏的成就。

    返回 (已解锁数, 总数, 已解锁列表)；该游戏没有成就 / 隐私隐藏返回 None。
    已解锁列表里的每个元素：{"apiname": 成就内部名, "unlocktime": 解锁时间戳}
    """
    api_key = config._cfg("steam_api_key")
    if not api_key:
        raise ValueError("尚未配置 STEAM_API_KEY")
    try:
        data = await _api_get(
            "ISteamUserStats/GetPlayerAchievements/v0001/",
            {"key": api_key, "steamid": steamid, "appid": str(appid)},
        )
    except Exception:
        if strict:
            raise
        return None

    ps = data.get("playerstats") or {}
    if not ps.get("success"):
        return None
    achievements = ps.get("achievements") or []
    # 成功返回的空列表才代表确实没有成就；网络失败不能当作 0 / 0。
    achieved = sum(1 for a in achievements if a.get("achieved") == 1)
    unlocked = [
        {"apiname": a.get("apiname"), "unlocktime": a.get("unlocktime") or 0}
        for a in achievements
        if a.get("achieved") == 1 and a.get("unlocktime")
    ]
    return achieved, len(achievements), unlocked


async def _get_achievement_schema(appid, *, strict: bool = False):
    """查某个游戏的成就「图标表」：返回 {成就内部名: 图标URL}；没有成就返回 None。"""
    api_key = config._cfg("steam_api_key")
    if not api_key:
        raise ValueError("尚未配置 STEAM_API_KEY")
    try:
        data = await _api_get(
            "ISteamUserStats/GetSchemaForGame/v2/",
            {"key": api_key, "appid": str(appid)},
        )
    except Exception:
        if strict:
            raise
        return None

    game = data.get("game") or {}
    ags = game.get("availableGameStats") or {}
    achievements = ags.get("achievements") or []
    mapping = {}
    for a in achievements:
        name = a.get("name")
        icon = a.get("icon") or ""
        if name and icon:
            mapping[name] = icon
    return mapping if mapping else None


async def _compute_achievements_summary(steamid: str, games: list) -> dict:
    """并发地把每个「玩过」的游戏成就（+ 成就图标表）都查一遍，汇总出：
    - 总成就数 / 已解锁数 / 完美游戏数
    - 最近解锁的若干成就（含图标），供卡片显示
    """
    # 只查「玩过」的游戏（没玩过的几乎不可能有成就），并设个上限防止极端情况
    candidates = [g for g in games if g.get("playtime_forever", 0) > 0][:200]

    sem = asyncio.Semaphore(config._ACH_CONCURRENCY)

    async def one(g):
        async with sem:
            ach_res = await _get_achievements(steamid, g["appid"])
            # 没有带时间戳的解锁项时，不需要任何图标。
            schema = await _get_achievement_schema(g["appid"]) if ach_res and ach_res[2] else None
            return g, ach_res, schema

    results = await asyncio.gather(*[one(g) for g in candidates])

    total = 0
    achieved = 0
    perfect = 0
    recent = []  # {"game": 游戏名, "icon_url": 图标URL, "unlocktime": 时间戳}
    for g, ach_res, schema in results:
        if not ach_res:
            continue
        a, t, unlocked = ach_res
        if t <= 0:
            continue
        total += t
        achieved += a
        if a >= t:
            perfect += 1
        if schema:
            for u in unlocked:
                icon = schema.get(u["apiname"])
                if icon:
                    recent.append({
                        "game": g.get("name") or "未知",
                        "icon_url": icon,
                        "unlocktime": u["unlocktime"],
                    })

    recent.sort(key=lambda r: r["unlocktime"], reverse=True)
    return {
        "achieved": achieved,
        "total": total,
        "perfect_games": perfect,
        "recent": recent[:config._ACH_RECENT],
    }


async def _get_profile_game_achievements(steamid: str, games: list) -> dict:
    """取得资料主页前三个游戏的成就进度与近期图标。

    这是专门给「Steam 社区主页截图式卡片」使用的小范围查询：只处理三款
    最近游玩的游戏，不会像全库汇总那样对几百个游戏逐个发请求。
    返回 ``{appid: {achieved, total, icon_urls}}``，任何单个游戏失败都仅跳过它。
    """
    result = {}

    async def one(game):
        appid = game.get("appid")
        if not appid:
            return None
        achievements, schema = await asyncio.gather(
            _get_achievements(steamid, appid, strict=True),
            _get_achievement_schema(appid, strict=True),
            return_exceptions=True,
        )
        if isinstance(achievements, BaseException) or achievements is None:
            reason = type(achievements).__name__ if isinstance(achievements, BaseException) else "资料未公开或接口未返回数据"
            logger.warning(f"[steam] 游戏 {appid} 的成就暂不可用：{reason}")
            return str(appid), {"status": "unavailable", "icon_urls": []}
        achieved, total, unlocked = achievements
        unlocked = sorted(unlocked, key=lambda item: item.get("unlocktime") or 0, reverse=True)
        icon_urls = []
        if isinstance(schema, dict):
            for item in unlocked:
                url = schema.get(item.get("apiname"))
                if url:
                    icon_urls.append(url)
                if len(icon_urls) >= 5:
                    break
        # 总数可以成功而图标表失败，此时仍显示真实进度，但不缓存残缺结果。
        status = "partial" if achieved and (isinstance(schema, BaseException) or not icon_urls) else "ok"
        if status == "partial":
            logger.warning(f"[steam] 游戏 {appid} 成就进度已取得，但图标表暂不可用")
        return str(appid), {"status": status, "achieved": achieved, "total": total, "icon_urls": icon_urls}

    rows = await asyncio.gather(*[one(game) for game in games[:3]])
    for row in rows:
        if row:
            appid, data = row
            result[appid] = data
    return result


def _reuse_achievement_details(result: dict, previous: object) -> None:
    """只补同一款游戏的缺项，保留新进度和旧缓存原来的时间戳。"""
    if not isinstance(previous, dict):
        return
    for appid, item in result.items():
        old = previous.get(appid)
        if not isinstance(old, dict):
            continue
        total = old.get("total")
        if item.get("status") == "unavailable" and type(total) is int and total > 0:
            result[appid] = dict(old, stale=True)
        elif item.get("status") == "partial" and isinstance(old.get("icon_urls"), list) and old["icon_urls"]:
            result[appid] = dict(item, icon_urls=list(old["icon_urls"]), stale=True)


async def _get_profile_game_achievements_cached(steamid: str, games: list) -> dict:
    """缓存截图卡专用的三款游戏成就，避免每次 /steaminfo 重复请求六个接口。"""
    wanted_appids = [str(game.get("appid")) for game in games[:3] if game.get("appid")]
    entry = _cache_entry(steamid)
    if (
        _fresh(entry, "profile_card_achievements_at", 900)
        and entry.get("profile_card_achievement_appids") == wanted_appids
        and entry.get("profile_card_achievements_version") == 2
        and isinstance(entry.get("profile_card_achievements"), dict)
    ):
        return entry["profile_card_achievements"]

    result = await _get_profile_game_achievements(steamid, games)
    # 旧版会把网络错误存成全零并缓存 15 分钟；版本升级后重新请求。
    # 新版只缓存完整结果。失败时优先用同一游戏以前成功获取的数据。
    if not result or any(item.get("status") != "ok" for item in result.values()):
        _reuse_achievement_details(result, _cache_entry(steamid).get("profile_card_achievements"))
        return result
    _update_cache(steamid, profile_card_achievements=result,
                         profile_card_achievement_appids=wanted_appids,
                         profile_card_achievements_at=time.time(),
                         profile_card_achievements_version=2)
    return result


# 正在后台算成就的 steamid 集合，防止同一个账号同时起多个后台任务
_computing: set = set()


async def _compute_and_cache_achievements(steamid: str, games: list) -> None:
    """后台任务：把成就总览算出来，写回缓存（不阻塞 /steaminfo 的响应）。"""
    # 先让出几秒，等当前这次卡片生成（头像下载等）先完成，再开始「成就大轮询」，
    # 避免两边同时抢代理导致卡片变慢。
    try:
        await asyncio.sleep(2)
        achievements = await _compute_achievements_summary(steamid, games)
        # 计算期间资料卡可能已经取得了一份新游戏库。旧任务不能给新列表写入旧统计。
        if _cache_entry(steamid).get("games") == games:
            _update_cache(steamid, achievements=achievements)
    except Exception as exc:
        logger.warning(f"[steam] 后台算成就失败：{type(exc).__name__}")
    finally:
        # 取消、查询失败或磁盘写入失败都要释放标记，下次资料查询才会重试。
        _computing.discard(steamid)


_achievement_tasks: dict[str, asyncio.Task] = {}


def _schedule_achievements(steamid: str, games: list) -> None:
    """同一账号同时最多一个任务。保留强引用直到任务完成。"""
    if steamid in _computing:
        return
    task = asyncio.create_task(_compute_and_cache_achievements(steamid, games))
    _computing.add(steamid)
    _achievement_tasks[steamid] = task

    def finished(job: asyncio.Task) -> None:
        if _achievement_tasks.get(steamid) is job:
            _achievement_tasks.pop(steamid)
            # 在协程首次执行前取消时，协程体内的 finally 没有机会运行。
            _computing.discard(steamid)

    task.add_done_callback(finished)


async def _get_game_stats(steamid: str) -> dict:
    """拿到「游戏库列表 + 成就总览」，带缓存。

    - 游戏库很快（1 次请求），每次过期后就重抓。
    - 成就很慢（要逐个游戏查），所以拿到游戏库后先返回、再到后台算成就写回缓存。
      用户下一次再查 /steaminfo 时成就就已经算好了。
    返回结构：{"games": 游戏列表或 None, "achievements": 成就总览或 None}
    """
    entry = _cache_entry(steamid)
    has_games = isinstance(entry.get("games"), list)
    if has_games and _fresh(entry, "updated_at", config._CACHE_TTL) and entry.get("games_version") == 2:
        if not isinstance(entry.get("achievements"), dict):
            _schedule_achievements(steamid, entry["games"])
        return entry

    # 首次 / 缓存过期：先抓游戏库。网络错误时宁可展示旧资料，也不要发送空白动态页。
    try:
        games = await _get_owned_games_full(steamid)
    except Exception:
        if has_games:
            logger.warning(f"[steam] 游戏库刷新失败，暂时使用 {steamid} 的旧缓存")
            return entry
        raise
    if games is None and has_games:
        return entry

    entry = _update_cache(steamid, updated_at=time.time(), games=games, achievements=None, games_version=2)
    if games is not None:
        _schedule_achievements(steamid, games)
    return entry


def _profile_item_image(item) -> str:
    """从 Steam 已装备物品的字典中取一个可下载的大图地址。"""
    if not isinstance(item, dict):
        return ""
    # Steam 目前通常提供 image_large；其余字段是为了兼容老资料物品。
    for key in ("image_large", "image", "image_small"):
        url = item.get(key)
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            return url
        # 该接口实际常返回相对资源路径，例如 items/730/xxx.png。
        # 补上官方社区资源域名后才能真正下载背景和头像框。
        if isinstance(url, str) and url.startswith("items/"):
            return f"https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/{url}"
    return ""


async def _get_profile_equipped(steamid: str) -> dict | None:
    """读取玩家当前装备的社区资料物品（背景、头像框等）。

    这是 Steam Web API 提供的资料物品接口。资料未公开、Steam 未返回该字段或
    接口临时不可用时返回 None，和成功查询但未装备背景的情况分开处理。
    """
    api_key = config._cfg("steam_api_key")
    if not api_key:
        return {}
    try:
        data = await _api_get(
            "IPlayerService/GetProfileItemsEquipped/v1/",
            {"key": api_key, "steamid": steamid},
        )
    except Exception as exc:
        logger.warning(f"[steam] 已装备资料物品读取失败：{type(exc).__name__}")
        return None

    response = data.get("response") or {}
    return {
        "background_url": _profile_item_image(response.get("profile_background")),
        "avatar_frame_url": _profile_item_image(response.get("avatar_frame")),
        "animated_avatar_url": _profile_item_image(response.get("animated_avatar")),
    }


async def _get_profile_equipped_cached(steamid: str) -> dict:
    """带缓存读取已装备资料物品，避免每次查信息都额外请求 Steam。"""
    entry = _cache_entry(steamid)
    if (
        _fresh(entry, "profile_items_at", config._CACHE_TTL)
        and entry.get("profile_items_version") == 5
        and isinstance(entry.get("profile_items"), dict)
    ):
        return entry["profile_items"]

    items = await _get_profile_equipped(steamid)
    if items is None:
        # 不把断网结果缓存六小时；恢复连接后下一次查询即可重试。
        old = entry.get("profile_items")
        return old if isinstance(old, dict) else {}
    # 只有接口成功确认的未装备状态才可以缓存。
    # 版本号方便资料物品字段/解析规则升级后自动丢弃旧缓存。
    _update_cache(steamid, profile_items=items, profile_items_at=time.time(),
                         profile_items_version=5)
    return items

async def _get_profile_background(steamid: str):
    """从 Steam 个人主页 HTML 里抠出「个人资料背景图」地址。

    返回 (是否成功, 背景URL)。成功时即使没设背景也会返回 (True, None)；
    失败（被限流 429 / 网络错误）返回 (False, None)。
    """
    url = f"https://steamcommunity.com/profiles/{steamid}/"
    for attempt in range(1, config._MAX_RETRIES + 1):
        try:
            client = config._get_client()
            resp = await client.get(url)

            # 429 = 被 Steam 限流（个人主页抓多了会触发），退避重试几次
            if resp.status_code == 429 and attempt < config._MAX_RETRIES:
                await asyncio.sleep(2 ** attempt)
                continue
            if resp.status_code != 200:
                return False, None

            m = re.search(
                r"background-image\s*:\s*url\(\s*['\"]?\s*([^'\"\s()]+)",
                resp.text,
                re.IGNORECASE,
            )
            return True, (m.group(1) if m else None)
        except httpx.HTTPError:
            if attempt < config._MAX_RETRIES:
                await asyncio.sleep(2 ** attempt)
                continue
    return False, None


async def _get_profile_background_cached(steamid: str):
    """带缓存的背景图地址。只缓存「成功拿到结果」的情况；失败不缓存，下次再试。"""
    entry = _cache_entry(steamid)
    if _fresh(entry, "background_at", config._CACHE_TTL) and "background" in entry:
        return entry.get("background") or None

    ok, bg = await _get_profile_background(steamid)
    if not ok:
        return None

    _update_cache(steamid, background=bg or "", background_at=time.time())
    return bg or None


async def _download_image(url: str):
    """从有容量与过期限制的内存缓存取图，未命中才下载。"""
    return await image_cache.get_image(url, _fetch_image)


async def _fetch_image(url: str):
    """下载并校验图片；临时错误重试，最终失败记录不含敏感参数的原因。"""
    if not url:
        return None
    reason = "空响应"
    for attempt in range(1, 4):
        retry_after = None
        try:
            resp = await config._get_client().get(url)
            reason = f"HTTP {resp.status_code}"
            if resp.status_code == 200 and resp.content:
                try:
                    with Image.open(io.BytesIO(resp.content)) as image:
                        image.verify()
                    return resp.content
                except (OSError, ValueError, SyntaxError):
                    reason = "响应不是可解码的图片"
            elif resp.status_code not in (200, 429, 500, 502, 503, 504):
                break
            retry_after = resp.headers.get("Retry-After")
        except httpx.HTTPError as exc:
            reason = type(exc).__name__
        if attempt < 3:
            await _retry_wait(attempt, retry_after)
    logger.warning(f"[steam] 图片下载失败（{urlsplit(url).hostname}）：{reason}")
    return None
