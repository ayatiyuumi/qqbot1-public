"""向公开油价接口查 92/95/98/0#，收成短卡片。

主源 60s /v2/fuel-price（含下次调价）；失败或限流时用 nxvav。
不经 ai_chat，不配密钥。命令触发，不做定时推送。
"""

from __future__ import annotations

import time

import httpx

from src.bot_core.query_session import clip_location
from src.bot_core.response_values import positive_number

from . import config

PRIMARY_API = "https://60s.viki.moe/v2/fuel-price"
FALLBACK_API = "https://api.nxvav.cn/api/fuel-price/"
USER_AGENT = "qqbot1-oil/1.0 (NoneBot2; fuel card)"

PROVINCES = {
    "北京", "天津", "上海", "重庆",
    "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东",
    "河南", "湖北", "湖南", "广东", "海南",
    "四川", "贵州", "云南", "陕西", "甘肃", "青海",
    "台湾", "内蒙古", "广西", "西藏", "宁夏", "新疆",
    "香港", "澳门",
}

ALIASES = {
    "京": "北京", "bj": "北京", "beijing": "北京",
    "沪": "上海", "sh": "上海", "shanghai": "上海",
    "津": "天津", "tj": "天津", "tianjin": "天津",
    "渝": "重庆", "cq": "重庆", "chongqing": "重庆",
    "粤": "广东", "gd": "广东", "guangdong": "广东",
    "苏": "江苏", "js": "江苏", "jiangsu": "江苏",
    "浙": "浙江", "zj": "浙江", "zhejiang": "浙江",
    "鲁": "山东", "sd": "山东", "shandong": "山东",
    "川": "四川", "蜀": "四川", "sc": "四川", "sichuan": "四川",
    "豫": "河南", "henan": "河南",
    "冀": "河北", "hebei": "河北",
    "鄂": "湖北", "hubei": "湖北",
    "湘": "湖南", "hunan": "湖南",
    "闽": "福建", "fj": "福建", "fujian": "福建",
    "皖": "安徽", "ah": "安徽", "anhui": "安徽",
    "赣": "江西", "jx": "江西", "jiangxi": "江西",
    "辽": "辽宁", "ln": "辽宁", "liaoning": "辽宁",
    "吉": "吉林", "jl": "吉林", "jilin": "吉林",
    "黑": "黑龙江", "hlj": "黑龙江", "heilongjiang": "黑龙江",
    "晋": "山西", "shanxi": "山西",
    "陕": "陕西", "秦": "陕西", "shaanxi": "陕西",
    "桂": "广西", "gx": "广西", "guangxi": "广西",
    "滇": "云南", "云": "云南", "yn": "云南", "yunnan": "云南",
    "黔": "贵州", "贵": "贵州", "gz": "贵州", "guizhou": "贵州",
    "琼": "海南", "hi": "海南", "hainan": "海南",
    "甘": "甘肃", "陇": "甘肃", "gs": "甘肃", "gansu": "甘肃",
    "青": "青海", "qh": "青海", "qinghai": "青海",
    "宁": "宁夏", "nx": "宁夏", "ningxia": "宁夏",
    "新": "新疆", "xj": "新疆", "xinjiang": "新疆",
    "藏": "西藏", "xz": "西藏", "xizang": "西藏", "tibet": "西藏",
    "蒙": "内蒙古", "nmg": "内蒙古", "neimeng": "内蒙古", "neimenggu": "内蒙古",
    "台": "台湾", "tw": "台湾", "taiwan": "台湾",
    "港": "香港", "hk": "香港", "hongkong": "香港",
    "澳": "澳门", "mo": "澳门", "macau": "澳门", "macao": "澳门",
}

_USAGE = {"帮助", "help", "?", "用法"}
_SUFFIXES = (
    "特别行政区",
    "维吾尔自治区",
    "壮族自治区",
    "回族自治区",
    "自治区",
    "省",
    "市",
)

_cache: dict[str, tuple[float, str]] = {}


def reset_for_tests() -> None:
    _cache.clear()


def clip_region(raw: str) -> str:
    return clip_location(raw, config.MAX_REGION_CHARS)


def resolve_region(raw: str) -> str:
    """别名、省市后缀收成接口用的地区名；无法识别时返回空。"""
    text = clip_region(raw)
    if not text:
        return ""
    if text in _USAGE or text.casefold() in _USAGE:
        return ""
    named = ALIASES.get(text) or ALIASES.get(text.casefold())
    if named:
        return named
    if text in PROVINCES:
        return text
    for suffix in _SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            stem = text[: -len(suffix)]
            mapped = ALIASES.get(stem) or ALIASES.get(stem.casefold()) or stem
            if mapped in PROVINCES:
                return mapped
    if len(text) < 2:
        return ""
    return text


def region_matches(requested: str, returned: str) -> bool:
    """接口按 endsWith 匹配，允许返回「广东广州」这类更长名称。"""
    a = (requested or "").strip()
    b = (returned or "").strip()
    if not a or not b:
        return False
    return a == b or b.endswith(a) or a.endswith(b)


def _fuel_prices(blob: list) -> list[dict]:
    items: list[dict] = []
    for item in blob:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        desc = str(item.get("price_desc") or "").strip()
        price = positive_number(item.get("price"))
        if not desc and price is not None:
            desc = f"{price:.2f} 元/升"
        if not desc:
            continue
        items.append({"name": name, "price_desc": desc})
    return items


def _trend_text(extra: object) -> str:
    """优先使用接口给的完整说明，否则用调价日期和涨跌方向拼接。"""
    if not isinstance(extra, dict):
        return ""
    description = " ".join(str(extra.get("description") or "").split())
    if description:
        return description
    date = str(extra.get("next_adjustment_date") or "").strip()
    direction = str(extra.get("direction") or "").strip()
    liter = str(extra.get("change_liter_desc") or "").strip()
    parts = [f"下次调价时间: {date}"] if date else []
    if direction:
        parts.append(f"预计{direction}" + (f"（{liter}）" if liter else ""))
    return "，".join(parts)


def parse_payload(payload: object) -> dict | None:
    """60s / nxvav 都是 {code, data:{region, items, trend?}}。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    region = str(data.get("region") or "").strip()
    blob = data.get("items")
    if not region or not isinstance(blob, list):
        return None
    items = _fuel_prices(blob)
    if not items:
        return None
    return {"region": region, "items": items, "trend": _trend_text(data.get("trend"))}


def format_card(parsed: dict) -> str:
    lines = [f"【油价 · {parsed['region']}】"]
    for item in parsed["items"]:
        lines.append(f"{item['name']}  {item['price_desc']}")
    if parsed.get("trend"):
        lines.append(str(parsed["trend"]))
    return "\n".join(lines)


def usage_text() -> str:
    return "发 /油价 上海 查当地油价。同一会话再发 /油价 会用上次的地区。"


def _payload_error(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    code = payload.get("code")
    if code in (200, 0, "200", None):
        return ""
    message = str(payload.get("message") or "").strip()
    return message or "暂不支持该地区"


async def _get_json(url: str, region: str, http: httpx.AsyncClient) -> tuple[int, object | None]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    resp = await http.get(url, headers=headers, params={"region": region})
    if resp.status_code >= 400:
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except Exception:
        return resp.status_code, None


async def _fetch_one(url: str, region: str, http: httpx.AsyncClient | None) -> str:
    own_client = http is None
    client = http or httpx.AsyncClient(
        timeout=config.TIMEOUT_SECONDS,
        follow_redirects=True,
        trust_env=(url != FALLBACK_API),
    )
    try:
        status, payload = await _get_json(url, region, client)
    except httpx.TimeoutException:
        return "油价接口超时，稍后再试。"
    except httpx.HTTPError:
        return "油价暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if status == 429:
        return "油价接口忙，稍后再试。"
    if status >= 400 or payload is None:
        return "油价暂时不可用，稍后再试。"
    hint = _payload_error(payload)
    if hint:
        return f"没找到「{region}」的油价。换个省或市再试？"
    parsed = parse_payload(payload)
    if parsed is None:
        return "没看懂这次的油价结果。"
    if not region_matches(region, parsed["region"]):
        return f"没找到「{region}」的油价。换个省或市再试？"
    return format_card(parsed)


async def fetch_card(region: str, *, http: httpx.AsyncClient | None = None) -> str:
    """成功返回以【油价 开头的卡片；失败返回说明文字。"""
    region = resolve_region(region)
    if not region:
        return usage_text()
    cached = _cache.get(region)
    now = time.time()
    if cached and now - cached[0] < config.CACHE_SECONDS:
        return cached[1]
    text = await _fetch_one(PRIMARY_API, region, http)
    if text.startswith("【油价"):
        _cache[region] = (now, text)
        return text
    fallback = await _fetch_one(FALLBACK_API, region, http)
    if fallback.startswith("【油价"):
        _cache[region] = (now, fallback)
        return fallback
    if "没找到" in text:
        return text
    return fallback
