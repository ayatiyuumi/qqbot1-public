"""weather 配置与本会话上次查询的城市。"""

from pathlib import Path

from src.bot_core.query_session import LastQuery

COOLDOWN_SECONDS = 30.0
MAX_CITY_CHARS = 32
TIMEOUT_SECONDS = 12.0

DATA_FILE = Path.cwd() / "data" / "weather_last.json"

_queries = LastQuery(DATA_FILE, MAX_CITY_CHARS)


def reset_for_tests(path: Path | None = None) -> None:
    """测试时换到独立文件并清空缓存。"""
    global DATA_FILE, _queries
    if path is not None:
        DATA_FILE = path
    _queries = LastQuery(DATA_FILE, MAX_CITY_CHARS)


def get_last_city(session_key: str) -> str:
    return _queries.get(session_key)


def set_last_city(session_key: str, city: str) -> None:
    _queries.set(session_key, city)
