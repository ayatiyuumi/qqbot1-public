"""steam_monitor 的 SteamID 识别与转换。

把用户输入的各类 SteamID 写法（17 位数字、数字 ID、STEAM_0:...、[U:1:...]、
自定义网址名、个人主页链接）统一解析成 steamid64，供绑定 / 查询使用。

handlers 统一调用 _resolve_steamid，并得到 (编号, 错误) 二选一。
数字和旧式编号本地换算，只有自定义网址名需要访问 api._api_get。
"""
import re

from . import api, config


# 个人账号的低 32 位是 account_id，其他位由项目既有的 Steam64 基数给出。
_MAX_ACCOUNT = (1 << 32) - 1
_PROFILE = re.compile(
    r"(?:(?:https?:)?//)?(?:www\.)?steamcommunity\.com/(profiles|id)/"
    r"([a-z0-9_-]+)(?:/[^?#\s]*)?(?:[?#]\S*)?",
    re.IGNORECASE | re.ASCII,
)
_INVALID = "Steam ID 格式不正确，请检查数字编号、个人主页链接或自定义网址名。"


def _account_to_64(number: int) -> str | None:
    if 0 < number <= _MAX_ACCOUNT:
        return str(config._STEAM64_BASE + number)
    return None


def _personal_id(value: object) -> str | None:
    raw = str(value).strip()
    if len(raw) != 17 or not raw.isdecimal():
        return None
    return _account_to_64(int(raw) - config._STEAM64_BASE)


def _steamid2_to_64(text: str):
    """STEAM_X:Y:Z 的账号编号是 Z * 2 + Y，转换前先限制数字长度。"""
    match = re.fullmatch(r"STEAM_[01]:([01]):(\d{1,10})", text, re.IGNORECASE)
    if not match:
        return None
    return _account_to_64(int(match[2]) * 2 + int(match[1]))


def _steamid3_to_64(text: str):
    """允许 U:1:123 或 [U:1:123]，左右括号必须成对。"""
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    match = re.fullmatch(r"U:1:(\d{1,10})", text, re.IGNORECASE)
    return _account_to_64(int(match[1])) if match else None


def _extract_from_url(text: str):
    """只接受 Steam 社区个人主页，拒绝只在路径里夹带域名的其他链接。"""
    match = _PROFILE.fullmatch(text)
    if not match:
        return None
    return _personal_id(match[2]) if match[1].lower() == "profiles" else match[2]


async def _resolve_steamid(text: str):
    """明确区分本地数字换算和需要用接口解析的自定义网址名。"""
    raw = (text or "").strip()
    if not raw:
        return None, "请提供 Steam ID。"
    if raw.isdecimal():
        sid = _account_to_64(int(raw)) if len(raw) <= 10 else _personal_id(raw)
        return (sid, None) if sid else (None, _INVALID)

    sid = _steamid2_to_64(raw) or _steamid3_to_64(raw)
    if sid:
        return sid, None

    profile = _PROFILE.fullmatch(raw)
    if profile:
        raw = _extract_from_url(raw)
        if not raw:
            return None, _INVALID
        if profile[1].lower() == "profiles":
            return raw, None
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", raw):
        return None, _INVALID

    api_key = config._cfg("steam_api_key")
    if not api_key:
        return None, "尚未配置 STEAM_API_KEY，请联系维护者。"
    try:
        data = await api._api_get(
            "ISteamUser/ResolveVanityURL/v0001/",
            {"key": api_key, "vanityurl": raw},
        )
    except Exception:
        return None, "暂时无法解析 Steam ID，请稍后重试，也可以直接使用 17 位数字编号。"

    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(response, dict) or not response:
        return None, "Steam 返回的账号信息不完整，请稍后再试。"
    if response.get("success") == 1:
        resolved = _personal_id(response.get("steamid"))
        return (resolved, None) if resolved else (None, "Steam 返回的账号编号无效，请稍后再试。")
    return None, f"找不到自定义网址名「{raw}」，请检查 Steam 个人主页链接。"
