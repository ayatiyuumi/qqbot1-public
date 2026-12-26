"""morning_news 配置：复用 ai_chat/models.json，不另存密钥。"""

from pathlib import Path

from src.bot_core.search_model import load_optional_models, ordered_models

DEFAULT_TOPIC = "今日国内外要闻"
MAX_TOPIC_CHARS = 40
BRIEF_MAX_CHARS = 900
COOLDOWN_SECONDS = 60.0
# 定时推送默认 08:00（北京时间）；窗口内才发，过点不补。
DEFAULT_PUSH_HOUR = 8
DEFAULT_PUSH_MINUTE = 0
SEND_WINDOW_SECONDS = 15 * 60
POLL_INTERVAL = 30.0

_MODELS_FILE = Path(__file__).resolve().parent.parent / "ai_chat" / "models.json"

BRIEF_SYSTEM_PROMPT = (
    "你是新闻简报助手。根据网页搜索结果写一份中文简报。"
    "分条，每条一行「标题 —— 一句话」。最多 8 条。"
    "只写搜索结果里有的事，不要编造，不要 Markdown，不要自称 AI，不要结尾口号。"
)


def _load_models() -> list[dict]:
    return load_optional_models(_MODELS_FILE, "morning_news")


def clip_topic(raw: str) -> str:
    """去掉空白；空主题回默认，超长截断。"""
    text = " ".join((raw or "").split())
    if not text:
        return DEFAULT_TOPIC
    return text[:MAX_TOPIC_CHARS]


def get_models() -> list[dict]:
    return ordered_models(_load_models())
