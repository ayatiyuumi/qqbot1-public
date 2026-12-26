"""B站用户搜索、Cookie 读取与动态接口解析。

handlers 传入 UID，本模块将官方接口中视频、图文、专栏等不同结构
转换成统一的 guid/link/text/images 条目。发生 -352 风控时抛专用异常，
由 handlers 停止本轮并冷却；本模块不推进订阅游标，也不发送 QQ 消息。
"""

import re
from datetime import datetime

import httpx
from nonebot.log import logger

from src.bot_core.bilibili_dynamic import extract_dynamic_content
from src.bot_core.browser_cookies import cookie_header
from src.bot_core.runtime_settings import read_setting as _cfg

from . import config


class BilibiliRiskControlError(ValueError):
    """B站拒绝了动态请求，需要停止本轮并冷却后再试。"""


async def _resolve_uid(text: str):
    """把数字 UID 或 UP主名解析为 UID，返回 ``(uid, error)``。"""
    value = (text or "").strip()
    if not value:
        return None, "请提供 B站 UID 或 UP主名。"
    if value.isdecimal():
        if 1 <= len(value) <= 16 and int(value) > 0:
            return str(int(value)), None
        return None, "UID 无效，请核对个人主页中的数字。"

    try:
        async with httpx.AsyncClient(
            timeout=config._TIMEOUT,
            follow_redirects=True,
            headers=config._HEADERS,
        ) as client:
            response = await client.get(
                "https://api.bilibili.com/x/web-interface/search/type",
                params={"search_type": "bili_user", "keyword": value},
            )
        data = response.json()
        if data.get("code") != 0:
            return None, f"搜索失败：{data.get('message')}"
        result = (data.get("data") or {}).get("result") or []
        if not result:
            return None, f"没搜到 UP主「{value}」"
        uid = str(result[0].get("mid") or "").strip() if isinstance(result[0], dict) else ""
        if not re.fullmatch(r"[1-9][0-9]{0,15}", uid):
            return None, "搜索结果缺少有效 UID，请核对后输入数字 UID。"
        return uid, None
    except Exception as exc:
        logger.warning(f"[bilibili_monitor] 搜索 UP主失败：{type(exc).__name__}")
        return None, "暂时搜索不到 UP主，请稍后重试或直接输入数字 UID。"


def _get_cookie() -> str:
    """优先读取浏览器登录脚本保存的登录态，兼容已加载环境配置。
    """
    return (cookie_header("BILIBILI_COOKIE") or _cfg("bilibili_cookie") or "").strip()


def _parse_cookie(cookie: str) -> dict:
    """将 Cookie 头分成键值供 HTTP 会话使用，不写入订阅条目。
    """
    result = {}
    for part in cookie.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def _extract_dynamic_content(item: dict) -> tuple[str, list[str]]:
    """推送只需要展示文字和配图。"""
    desc, images, _ = extract_dynamic_content(item)
    return desc, images


# 视频动态优先指向视频作品；其它动态使用动态 ID 拼出 t.bilibili.com 链接。
# 没有可识别身份时返回空串，不把其它字段猜成作品编号。
def _dynamic_link(item: dict) -> str:
    dynamic_id = str(item.get("id_str") or "")
    modules = item.get("modules") or {}
    major = (modules.get("module_dynamic") or {}).get("major") or {}
    # 视频动态指向视频页，其余动态指向动态页，避免用户打开时丢失原始内容。
    if major.get("type") == "MAJOR_TYPE_ARCHIVE":
        bvid = (major.get("archive") or {}).get("bvid") or ""
        if bvid:
            return f"https://www.bilibili.com/video/{bvid}"
    return f"https://t.bilibili.com/{dynamic_id}" if dynamic_id else ""


def _item_id(item: dict) -> str:
    """取用于比对动态新旧的稳定条目身份，不存在时返回空字符串。
    """
    return str(item.get("guid") or item.get("link") or "").strip()


async def _login_status(client: httpx.AsyncClient) -> bool | None:
    """只在触发 -352 时补查一次。诊断失败仍报告原来的风控错误。"""
    try:
        response = await client.get("https://api.bilibili.com/x/web-interface/nav")
        data = response.json()
        if response.status_code == 200 and isinstance(data, dict):
            if data.get("code") == -101:
                return False
            if data.get("code") == 0:
                return bool((data.get("data") or {}).get("isLogin"))
    except Exception:
        return None
    return None


def _dynamic_items(data: dict) -> list[dict]:
    """把动态接口条目转换成投递队列使用的图文记录。"""
    result = []
    for item in (data.get("data") or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        modules = item.get("modules") or {}
        author_module = modules.get("module_author") or {}
        desc, images = _extract_dynamic_content(item)
        published_timestamp = author_module.get("pub_ts")
        result.append(
            {
                "guid": str(item.get("id_str") or ""),
                "link": _dynamic_link(item),
                "title": (desc.split("\n")[0] if desc else "").strip()[:60],
                "text": desc,
                "author": author_module.get("name") or "",
                "images": images,
                "published": (
                    datetime.fromtimestamp(int(published_timestamp))
                    if published_timestamp
                    else None
                ),
            }
        )
    return result


async def _fetch_dynamics(uid: str) -> list:
    """调用 B站动态接口并转换成插件内部的统一条目。"""
    cookie = _get_cookie()
    if not cookie:
        raise ValueError("尚无 B站 登录态；请运行 scripts/login_cookies.py 登录 B站。")

    async with httpx.AsyncClient(
        timeout=config._TIMEOUT,
        follow_redirects=True,
        headers=config._HEADERS,
        cookies=_parse_cookie(cookie),
    ) as client:
        response = await client.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space",
            params={"host_mid": uid, "features": "itemOpusStyle"},
        )

        if response.status_code != 200:
            raise ValueError(f"B站 接口请求失败（HTTP {response.status_code}）")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("B站 动态接口返回格式不正确")
        if data.get("code") == -352:
            if await _login_status(client) is False:
                raise BilibiliRiskControlError(
                    "B站 Cookie 登录态已失效并触发风控（code -352）；"
                    "请运行 scripts/login_cookies.py 重新登录 B站"
                )
            raise BilibiliRiskControlError(
                "B站触发风控（code -352）；监控将自动延长冷却时间后重试"
            )

    if data.get("code") != 0:
        raise ValueError(f"B站 接口返回错误：{data.get('message')}（code {data.get('code')}）")
    return _dynamic_items(data)
