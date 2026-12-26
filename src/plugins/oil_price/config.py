"""oil_price 配置与本会话上次查询的地区。"""

from pathlib import Path

from src.bot_core.query_session import LastQuery

COOLDOWN_SECONDS = 15.0
MAX_REGION_CHARS = 16
TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 180.0

DATA_FILE = Path.cwd() / "data" / "oil_price_last.json"

_queries = LastQuery(DATA_FILE, MAX_REGION_CHARS)


def reset_for_tests(path: Path | None = None) -> None:
    """测试时换到独立文件并清空缓存。"""
    global DATA_FILE, _queries
    if path is not None:
        DATA_FILE = path
    _queries = LastQuery(DATA_FILE, MAX_REGION_CHARS)


def get_last_region(session_key: str) -> str:
    return _queries.get(session_key)


def set_last_region(session_key: str, region: str) -> None:
    _queries.set(session_key, region)
