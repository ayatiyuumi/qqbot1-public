"""只读 Steam 连通性诊断；不启动插件，不读写游戏缓存，不输出密钥或代理地址。

Steam真实网络诊断工具：load_modules 只装入所需模块，diagnose 逐项探测接口和代理。执行时会使用已配置的请求凭据，报告只展示状态和脱敏结果。
"""
import argparse
import asyncio
import importlib.util
import io
import json
import os
import sys
import types
from pathlib import Path
from urllib.parse import urlsplit

import nonebot
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_modules():
    # 初始化配置供插件正常使用凭据，绝不打印 .env 文件内容或请求参数。
    nonebot.init(_env_file=ROOT / '.env.prod', log_level='WARNING')
    package = types.ModuleType('_steam_diagnostic')
    package.__path__ = [str(ROOT / 'src/plugins/steam_monitor')]
    sys.modules[package.__name__] = package
    modules = []
    for name in ('config', 'api', 'card'):
        spec = importlib.util.spec_from_file_location(
            f'{package.__name__}.{name}', Path(package.__path__[0]) / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        setattr(package, name, module)
        modules.append(module)
    return modules


async def _check_proxy(address: str) -> None:
    info = {'probe': 'configured_proxy_tcp'}
    try:
        proxy = urlsplit(address)
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(proxy.hostname, proxy.port or 80), timeout=5)
        writer.close()
        await writer.wait_closed()
        info['reachable'] = True
    except Exception as exc:
        info.update(reachable=False, error=type(exc).__name__,
                    errno=getattr(exc, 'errno', None), winerror=getattr(exc, 'winerror', None))
    print(json.dumps(info), flush=True)


def _requests(api, steamid: str, key: str) -> list:
    urls = [
        ('api_public', 'https://api.steampowered.com/ISteamWebAPIUtil/GetServerInfo/v1/', None),
        ('header', api._game_header_url(730), None),
        ('community', f'https://steamcommunity.com/profiles/{steamid}/?l=schinese', None),
    ]
    if key:
        urls.extend([
            ('summary', 'https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v0002/',
             {'key': key, 'steamids': steamid}),
            ('achievements', 'https://api.steampowered.com/ISteamUserStats/GetPlayerAchievements/v0001/',
             {'key': key, 'steamid': steamid, 'appid': '730'}),
            ('profile_items', 'https://api.steampowered.com/IPlayerService/GetProfileItemsEquipped/v1/',
             {'key': key, 'steamid': steamid}),
        ])
    return urls


def _error_info(exc: Exception) -> dict:
    """异常消息可能包含请求参数或代理口令，仅输出类型和系统错误码。"""
    details = {"error": type(exc).__name__}
    if exc.__cause__:
        details["cause"] = type(exc.__cause__).__name__
    seen = set()
    causes = []
    while exc and id(exc) not in seen:
        seen.add(id(exc))
        causes.append({"type": type(exc).__name__, "errno": getattr(exc, "errno", None),
                       "winerror": getattr(exc, "winerror", None)})
        exc = exc.__cause__ or exc.__context__
    details["error_chain"] = causes
    return details


def _player(response) -> dict | None:
    if response is None or response.status_code != 200:
        return None
    players = (response.json().get("response") or {}).get("players") or []
    return players[0] if players else None


def _response_info(api, label: str, response, info: dict) -> tuple[str, str] | None:
    """记录探测结果。如果响应里给出了头像或背景图，再单独探测图片。"""
    info.update(status=response.status_code, content_type=response.headers.get("content-type"),
                bytes=len(response.content))
    if response.status_code != 200:
        return None
    if label in {"header", "avatar", "background"}:
        try:
            with Image.open(io.BytesIO(response.content)) as image:
                image.load()
                info["image_size"] = image.size
        except Exception as exc:
            info["image_error"] = type(exc).__name__
    elif label == "summary":
        player = _player(response)
        if player and player.get("avatarfull"):
            return "avatar", player["avatarfull"]
    elif label == "profile_items":
        item = (response.json().get("response") or {}).get("profile_background")
        background = api._profile_item_image(item)
        info["background_present"] = bool(background)
        if background:
            return "background", background
    elif label == "achievements":
        stats = response.json().get("playerstats") or {}
        info.update(success=stats.get("success"), total=len(stats.get("achievements") or []))
    return None


async def _probes(config, api, requests: list) -> dict:
    responses = {}

    async def probe(label, url, params=None):
        info = {"probe": label}
        try:
            info["host"] = urlsplit(url).hostname
            response = await config._get_client().get(url, params=params, timeout=12)
            responses[label] = response
            follow_up = _response_info(api, label, response, info)
            if follow_up:
                await probe(*follow_up)
        except Exception as exc:
            info.update(_error_info(exc))
        print(json.dumps(info), flush=True)

    await asyncio.gather(*(probe(*job) for job in requests))
    return responses


async def _preview(api, card, steamid: str, destination, responses: dict) -> None:
    def asset(label):
        response = responses.get(label)
        return response.content if response is not None and response.status_code == 200 else None

    player = _player(responses.get("summary"))
    if not player:
        print(json.dumps({"preview": "skipped", "reason": "player summary unavailable"}))
        return
    games = await api._get_owned_games_full(steamid)
    recent = card._profile_games(games)
    headers = await card._profile_headers(recent)
    records = await api._get_profile_game_achievements(steamid, recent)
    achievements = await card._load_badge_images(records)
    result = card._render_card(player, {"games": games}, asset("avatar"), asset("background"),
                               headers=headers, profile_achievements=achievements)
    output = Path(destination).resolve()
    output.write_bytes(result)
    print(json.dumps({
        "preview": str(output), "headers_loaded": len(headers),
        "achievement_icons": sum(len(a.get("icon_bytes") or []) for a in achievements.values()),
    }), flush=True)


async def diagnose(steamid, preview=None):
    config, api, card = load_modules()
    try:
        proxy = config._proxy()
        key = config._cfg("steam_api_key")
        print(json.dumps({"proxy_configured": bool(proxy), "api_key_configured": bool(key)}))
        if proxy:
            await _check_proxy(proxy)
        responses = await _probes(config, api, _requests(api, steamid, key))
        if preview:
            try:
                await _preview(api, card, steamid, preview, responses)
            except Exception as exc:
                print(json.dumps({"preview": "failed", **_error_info(exc)}), flush=True)
                raise SystemExit(1) from None
    finally:
        await config._close_client()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('steamid', help='SteamID64（仅用于只读查询）')
    parser.add_argument('--proxy', help='仅此次检测覆盖代理，不修改配置文件')
    parser.add_argument('--preview', help='用实时数据生成指定 PNG 预览（仍不读写账号缓存）')
    args = parser.parse_args()
    if args.proxy is not None:
        os.environ['STEAM_PROXY'] = args.proxy
    asyncio.run(diagnose(args.steamid, args.preview))
