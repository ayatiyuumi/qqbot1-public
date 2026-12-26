"""向公开金价接口查行情 / 金店 / 银行 / 回收，收成短卡片。

主源 60s /v2/gold-price；行情失败时用黄金价格网 panjia2.js。
不经 ai_chat，不配密钥。命令触发，不做定时推送。
"""

from __future__ import annotations

import json
import re
import time

import httpx

from src.bot_core.response_values import positive_number

PRIMARY_API = "https://60s.viki.moe/v2/gold-price"
FALLBACK_JS = "http://res.huangjinjiage.com.cn/panjia2.js"
USER_AGENT = "qqbot1-gold/1.0 (NoneBot2; gold card)"
TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 180.0
MAX_ITEMS = 8

MODES = ("metals", "stores", "banks", "recycle")
MODE_LABELS = {
    "metals": "行情",
    "stores": "金店",
    "banks": "银行",
    "recycle": "回收",
}
_ALIASES = {
    "行情": "metals", "实时": "metals", "金属": "metals", "黄金": "metals",
    "gold": "metals", "spot": "metals",
    "金店": "stores", "店": "stores", "周大福": "stores", "老凤祥": "stores",
    "stores": "stores",
    "银行": "banks", "金条": "banks", "banks": "banks",
    "回收": "recycle", "recycle": "recycle",
}
_USAGE = {"帮助", "help", "?", "用法"}
_METAL_KEEP = {
    "今日金价": "今日金价",
    "黄金_9999": "黄金9999",
    "黄金_T+D": "黄金T+D",
    "伦敦金(现货黄金)": "伦敦金",
    "白银价格": "白银",
    "铂金价格": "铂金",
}
# panjia2 下标与 60s gold-price.module.ts 对齐：卖出/今/高/低。
_PANJIA_ROWS = (
    ("今日金价", 1, "元/克"),
    ("黄金9999", 53, "元/克"),
    ("黄金T+D", 57, "元/克"),
    ("伦敦金", 25, "美元/盎司"),
    ("白银", 5, "元/克"),
    ("铂金", 9, "元/克"),
)
_PANJIA_JSON = re.compile(r"panjia2\s*=\s*(\[[^\]]+\])", re.I)
_PANJIA_CSV = re.compile(r'panjia2\s*=\s*"([^"]+)"', re.I)

_cache: dict[str, tuple[float, str]] = {}
_payload_cache: tuple[float, dict] | None = None


def reset_for_tests() -> None:
    global _payload_cache
    _cache.clear()
    _payload_cache = None


def parse_request(raw: str) -> dict:
    """空参数看行情；金店/银行/回收指定板块；其它走用法。"""
    text = " ".join((raw or "").split())
    if not text:
        return {"mode": "metals"}
    lowered = text.casefold()
    if text in _USAGE or lowered in _USAGE:
        return {"mode": "usage"}
    source = _ALIASES.get(text) or _ALIASES.get(lowered)
    if source:
        return {"mode": source}
    return {"mode": "usage"}


def usage_text() -> str:
    return "发 /金价 看实时金价。也可以 /金价 金店、/金价 银行、/金价 回收。"


def _clip(text: object, limit: int = 24) -> str:
    raw = " ".join(str(text or "").split())
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _price(text: object) -> str:
    # 保留接口原本的小数位；不把空值、布尔值或无穷大显示为真实报价。
    raw = text.strip().replace(",", "") if isinstance(text, str) else text
    return str(raw) if positive_number(raw) is not None else ""


def _parse_metals(blob: object) -> list[dict]:
    if not isinstance(blob, list):
        return []
    rows: list[dict] = []
    seen: set[str] = set()
    for item in blob:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "").strip()
        name = _METAL_KEEP.get(raw_name)
        if not name or name in seen:
            continue
        sell = _price(item.get("sell_price"))
        if not sell:
            continue
        unit = str(item.get("unit") or "元/克").strip() or "元/克"
        seen.add(name)
        rows.append({
            "name": name,
            "sell": sell,
            "today": _price(item.get("today_price")),
            "high": _price(item.get("high_price")),
            "low": _price(item.get("low_price")),
            "unit": unit,
        })
        if len(rows) >= MAX_ITEMS:
            break
    return rows


def _parse_offers(blob: object, name_key: str) -> list[dict]:
    """金店和银行附产品名，回收附纯度。只在收齐有效报价后停止。"""
    if not isinstance(blob, list):
        return []
    rows: list[dict] = []
    for item in blob:
        if not isinstance(item, dict):
            continue
        name = _clip(item.get(name_key))
        price = _price(item.get("price"))
        if not name or not price:
            continue
        row = {name_key: name}
        if name_key != "type":
            row["product"] = _clip(item.get("product"), 12)
        row["price"] = price
        row["unit"] = str(item.get("unit") or "元/克").strip() or "元/克"
        if name_key == "type":
            row["purity"] = _clip(item.get("purity"), 16)
        rows.append(row)
        if len(rows) >= MAX_ITEMS:
            break
    return rows


def parse_payload(payload: object) -> dict | None:
    """60s 是 {code, data:{date, metals, stores, banks, recycle}}。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return None
    parsed = {
        "date": str(data.get("date") or "").strip(),
        "metals": _parse_metals(data.get("metals")),
        "stores": _parse_offers(data.get("stores"), "brand"),
        "banks": _parse_offers(data.get("banks"), "bank"),
        "recycle": _parse_offers(data.get("recycle"), "type"),
    }
    if not any(parsed[key] for key in MODES):
        return None
    return parsed


def parse_panjia(text: str) -> list[dict] | None:
    """黄金价格网 panjia2.js：JSON 数组或逗号分隔字符串。"""
    body = text or ""
    values: list[object] | None = None
    matched = _PANJIA_JSON.search(body)
    if matched:
        try:
            blob = json.loads(matched.group(1))
        except json.JSONDecodeError:
            blob = None
        if isinstance(blob, list) and blob:
            values = blob
    if values is None:
        csv = _PANJIA_CSV.search(body)
        if csv:
            values = csv.group(1).split(",")
    if not values:
        return None
    rows: list[dict] = []
    for name, start, unit in _PANJIA_ROWS:
        if start + 3 >= len(values):
            continue
        sell = _price(values[start])
        if not sell:
            continue
        rows.append({
            "name": name,
            "sell": sell,
            "today": _price(values[start + 1]),
            "high": _price(values[start + 2]),
            "low": _price(values[start + 3]),
            "unit": unit,
        })
    return rows or None


def _metal_line(item: dict) -> str:
    extra: list[str] = []
    if item.get("today"):
        extra.append(f"今 {item['today']}")
    if item.get("high"):
        extra.append(f"高 {item['high']}")
    if item.get("low"):
        extra.append(f"低 {item['low']}")
    tail = f"（{' / '.join(extra)}）" if extra else ""
    return f"{item['name']}  {item['sell']} {item['unit']}{tail}"


def format_card(mode: str, parsed: dict) -> str:
    label = MODE_LABELS.get(mode, "行情")
    lines = [f"【金价 · {label}】"]
    if parsed.get("date") and mode == "metals":
        lines[0] = f"【金价 · {label} · {parsed['date']}】"
    if mode == "metals":
        for item in parsed.get("metals") or []:
            lines.append(_metal_line(item))
    elif mode == "stores":
        for item in parsed.get("stores") or []:
            lines.append(f"{item['brand']}  {item['price']} {item['unit']}")
    elif mode == "banks":
        for item in parsed.get("banks") or []:
            product = f" {item['product']}" if item.get("product") else ""
            lines.append(f"{item['bank']}{product}  {item['price']} {item['unit']}")
    elif mode == "recycle":
        for item in parsed.get("recycle") or []:
            purity = f"（{item['purity']}）" if item.get("purity") else ""
            lines.append(f"{item['type']}  {item['price']} {item['unit']}{purity}")
    if len(lines) < 2:
        return f"{label}暂时没数据，稍后再试。"
    return "\n".join(lines)


def _ok_code(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    code = payload.get("code")
    return code in (200, 0, "200", None) or "data" in payload


async def _get(url: str, http: httpx.AsyncClient, *, params: dict | None = None) -> httpx.Response:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    return await http.get(url, headers=headers, params=params)


async def _fetch_primary(http: httpx.AsyncClient | None) -> str | dict:
    own = http is None
    client = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await _get(PRIMARY_API, client)
    except httpx.TimeoutException:
        return "金价接口超时，稍后再试。"
    except httpx.HTTPError:
        return "金价暂时连不上，稍后再试。"
    finally:
        if own:
            await client.aclose()
    if resp.status_code == 429:
        return "金价接口忙，稍后再试。"
    if resp.status_code >= 400:
        return "金价暂时不可用，稍后再试。"
    try:
        payload = resp.json()
    except Exception:
        return "没看懂这次的金价结果。"
    if not _ok_code(payload):
        return "金价暂时不可用，稍后再试。"
    parsed = parse_payload(payload)
    if parsed is None:
        return "没看懂这次的金价结果。"
    return parsed


async def _fetch_panjia(http: httpx.AsyncClient | None) -> list[dict] | None:
    own = http is None
    client = http or httpx.AsyncClient(
        timeout=TIMEOUT_SECONDS,
        follow_redirects=True,
        trust_env=False,
    )
    try:
        resp = await _get(FALLBACK_JS, client, params={"t": str(int(time.time()))})
    except httpx.HTTPError:
        return None
    finally:
        if own:
            await client.aclose()
    if resp.status_code >= 400:
        return None
    return parse_panjia(resp.text)


async def fetch_card(mode: str, *, http: httpx.AsyncClient | None = None) -> str:
    """成功返回以【金价 开头的卡片；失败返回说明文字。"""
    global _payload_cache
    if mode not in MODE_LABELS:
        return usage_text()
    now = time.time()
    cached = _cache.get(mode)
    if cached and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    parsed: dict | None = None
    primary: str | dict | None = None
    if _payload_cache and now - _payload_cache[0] < CACHE_SECONDS:
        parsed = _payload_cache[1]
    else:
        primary = await _fetch_primary(http)
        if isinstance(primary, dict):
            _payload_cache = (now, primary)
            parsed = primary
    if parsed is not None:
        text = format_card(mode, parsed)
        if text.startswith("【金价"):
            _cache[mode] = (now, text)
            return text
        if mode != "metals":
            return text
    if mode == "metals":
        rows = await _fetch_panjia(http)
        if rows:
            text = format_card("metals", {"date": "", "metals": rows})
            if text.startswith("【金价"):
                _cache[mode] = (now, text)
                return text
    if isinstance(primary, str):
        if mode != "metals":
            return f"{MODE_LABELS[mode]}暂时不可用，可先发 /金价 看实时行情。"
        return primary
    return f"{MODE_LABELS[mode]}暂时没数据，稍后再试。"
