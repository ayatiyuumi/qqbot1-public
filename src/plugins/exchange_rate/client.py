"""向 Frankfurter 公开接口查参考汇率，收成短卡片。

接口不经 ai_chat，不配密钥。命令触发，不做定时推送。
"""

from __future__ import annotations

import math
import re

import httpx

from src.bot_core.response_values import positive_number

API = "https://api.frankfurter.app/latest"
USER_AGENT = "qqbot1-exchange/1.0 (NoneBot2; fx card)"
TIMEOUT_SECONDS = 10.0
MAX_AMOUNT = 1_000_000_000

NAMES = {
    "美元": "USD", "美金": "USD", "usd": "USD",
    "日元": "JPY", "日币": "JPY", "jpy": "JPY",
    "欧元": "EUR", "eur": "EUR",
    "港币": "HKD", "港元": "HKD", "hkd": "HKD",
    "韩元": "KRW", "韩币": "KRW", "krw": "KRW",
    "英镑": "GBP", "gbp": "GBP",
    "人民币": "CNY", "块": "CNY", "cny": "CNY", "rmb": "CNY",
    "澳元": "AUD", "澳币": "AUD", "aud": "AUD",
    "加元": "CAD", "cad": "CAD",
    "新币": "SGD", "新加坡元": "SGD", "sgd": "SGD",
    "瑞郎": "CHF", "chf": "CHF",
    "泰铢": "THB", "thb": "THB",
}

ALLOWED = {
    "USD", "EUR", "JPY", "CNY", "HKD", "KRW", "GBP",
    "AUD", "CAD", "SGD", "CHF", "THB",
}

DEFAULT_QUOTES = ("USD", "EUR", "JPY", "HKD", "KRW", "GBP")
_USAGE = {"帮助", "help", "?", "用法"}
_AMOUNT = re.compile(r"^\d+(?:\.\d{1,4})?$")
_SPLIT = re.compile(r"(?<=\d)(?=[A-Za-z\u4e00-\u9fff])")


def resolve_code(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    named = NAMES.get(text) or NAMES.get(text.casefold())
    if named:
        return named
    code = text.upper()
    if code in ALLOWED:
        return code
    return None


def parse_request(raw: str) -> dict:
    """空参数看对人民币；数字+货币换算；两个货币代码互转。"""
    text = " ".join((raw or "").split())
    if not text:
        return {"mode": "overview"}
    if text in _USAGE:
        return {"mode": "usage"}
    text = _SPLIT.sub(" ", text)
    parts = text.split()
    amount = 1.0
    if parts and _AMOUNT.fullmatch(parts[0]):
        amount = float(parts[0])
        if amount <= 0 or amount > MAX_AMOUNT:
            return {"mode": "usage"}
        parts = parts[1:]
    codes: list[str] = []
    for part in parts:
        code = resolve_code(part)
        if code is None:
            return {"mode": "usage"}
        codes.append(code)
    if len(codes) > 2:
        return {"mode": "usage"}
    if not codes:
        return {"mode": "convert", "amount": amount, "src": "CNY", "dst": "USD"}
    if len(codes) == 1:
        src = codes[0]
        dst = "USD" if src == "CNY" else "CNY"
        return {"mode": "convert", "amount": amount, "src": src, "dst": dst}
    return {"mode": "convert", "amount": amount, "src": codes[0], "dst": codes[1]}


def parse_rates(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    base = str(payload.get("base") or "").upper()
    date = str(payload.get("date") or "")
    blob = payload.get("rates")
    if base not in ALLOWED or not isinstance(blob, dict):
        return None
    rates: dict[str, float] = {}
    for code, value in blob.items():
        key = str(code).upper()
        if key not in ALLOWED:
            continue
        rate = positive_number(value)
        if rate is not None:
            rates[key] = rate
    amount = positive_number(payload.get("amount", 1))
    if not rates or amount is None:
        return None
    return {"base": base, "date": date, "rates": rates, "amount": amount}


def format_amount(amount: float) -> str:
    """用户输入接受四位小数，请求参数和卡片左侧不能按结果的显示精度舍入。"""
    return f"{amount:.4f}".rstrip("0").rstrip(".")


def format_number(value: float) -> str:
    if 0 < value < 0.000001:
        return f"{value:.4g}"
    if value >= 100:
        text = f"{value:.2f}"
    elif value >= 1:
        text = f"{value:.4f}"
    else:
        text = f"{value:.6f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_convert(amount: float, src: str, dst: str, value: float, date: str) -> str:
    result = format_amount(value) if src == dst else format_number(value)
    lines = ["【汇率】", f"{format_amount(amount)} {src} = {result} {dst}"]
    if date:
        lines.append(f"日期 {date}")
    return "\n".join(lines)


def format_overview(rows: list[tuple[str, float]], date: str) -> str:
    lines = ["【汇率 · 对人民币】"]
    for code, value in rows:
        lines.append(f"1 {code} = {format_number(value)} CNY")
    if date:
        lines.append(f"日期 {date}")
    return "\n".join(lines)


def usage_text() -> str:
    return "发 /汇率 看对人民币。也可以 /汇率 100 美元，或 /汇率 美元 日元。"


async def fetch_latest(
    *,
    src: str,
    dst: str | None = None,
    amount: float = 1.0,
    quotes: tuple[str, ...] | None = None,
    http: httpx.AsyncClient | None = None,
) -> dict | str:
    params: dict[str, str] = {"from": src}
    if amount != 1.0:
        params["amount"] = format_amount(amount)
    if dst:
        params["to"] = dst
    elif quotes:
        params["to"] = ",".join(quotes)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    own_client = http is None
    client = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await client.get(API, headers=headers, params=params)
    except httpx.TimeoutException:
        return "汇率接口超时，稍后再试。"
    except httpx.HTTPError:
        return "汇率暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code >= 400:
        return "汇率暂时不可用，稍后再试。"
    try:
        payload = resp.json()
    except Exception:
        return "没看懂汇率返回的数据。"
    parsed = parse_rates(payload)
    if parsed is None or parsed["base"] != src or parsed["amount"] != amount:
        return "这次没查到汇率。"
    return parsed


async def fetch_card(parsed: dict, *, http: httpx.AsyncClient | None = None) -> str:
    if parsed["mode"] == "overview":
        result = await fetch_latest(src="CNY", quotes=DEFAULT_QUOTES, http=http)
        if isinstance(result, str):
            return result
        rows: list[tuple[str, float]] = []
        for code in DEFAULT_QUOTES:
            rate = result["rates"].get(code)
            if not rate:
                continue
            converted = 1.0 / rate
            if math.isfinite(converted):
                rows.append((code, converted))
        if not rows:
            return "这次没查到汇率。"
        return format_overview(rows, result["date"])
    src, dst, amount = parsed["src"], parsed["dst"], parsed["amount"]
    if src == dst:
        return format_convert(amount, src, dst, amount, "")
    result = await fetch_latest(src=src, dst=dst, amount=amount, http=http)
    if isinstance(result, str):
        return result
    value = result["rates"].get(dst)
    if value is None:
        return "这次没查到这对货币的汇率。"
    return format_convert(amount, src, dst, value, result["date"])
