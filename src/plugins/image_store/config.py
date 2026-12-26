"""图库的存储路径、检索上限和模型配置。

OCR、图片描述和截图线索共用 models.json 的 Grok 条目，支持环境变量覆盖。
视觉配置首次读取后缓存在进程内；向量检索使用独立的 embeddings 配置。
"""

from pathlib import Path

from src.bot_core.runtime_settings import read_setting as _cfg

from src.bot_core.content_summary import load_models
from src.bot_core.search_model import DEFAULT_MODEL_COMMAND, ordered_models


# 可自行修改的配置

# 存储目录：图片 + 索引文件都放在这里
DATA_DIR = Path(__file__).resolve().parent / "data"
IMAGES_DIR = DATA_DIR / "images"
INDEX_FILE = DATA_DIR / "index.json"
VECTOR_FILE = DATA_DIR / "vectors.sqlite3"

# /l 最多列出多少条结果（再多就提示换更具体的关键词）
MAX_SEARCH_RESULTS = 20

# 图库里存的都是聊天记录截图。只留「谁说了哪句话」，界面上的其它字丢掉。
OCR_PROMPT = (
    "这是一张聊天记录截图。只抽出每条发言，每条一行，格式固定为：\n"
    "昵称：这句话\n"
    "规则：\n"
    "- 昵称和这句话之间只用一个中文冒号「：」。\n"
    "- 同一条发言在图里折成多行时合成一行；中文之间不要加空格。\n"
    "- 同一个人连续说的几句，仍各写一行，每行都重复昵称。\n"
    "- 昵称用发言者的名字。不要把 QQ 等级（如 LV88）、头衔、成员编号、时间写进昵称，也不要单独成行。\n"
    "- 不要时间、日期、群名、标题、「聊天记录」、已读、输入框、按钮、头像上的字。\n"
    "- 纯图片、表情、语音、视频、文件，没有可抄的原话时整条跳过。图里如果嵌着另一张图，不要去读那张图上的字。\n"
    "- 撤回、进群、退群这类系统提示跳过。\n"
    "- 看不清就按最接近的原文写，不要编，不要翻译，不要解释，不要编号，不要引号。\n"
    "- 没有发言时只输出一个空行。"
)

# 文件名后缀 -> MIME 类型（发给视觉模型时用）
_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def get_embedding_config() -> dict[str, str]:
    """从本地配置读取向量服务地址；模型名必须显式配置，避免误用聊天模型。"""
    return {
        "base_url": _cfg("IMAGE_EMBEDDING_BASE_URL").rstrip("/"),
        "model": _cfg("IMAGE_EMBEDDING_MODEL"),
        "api_key": _cfg("IMAGE_EMBEDDING_API_KEY"),
    }


_ocr_config_cache: dict[str, str] | None = None


def _get_ocr_config() -> dict[str, str]:
    """默认复用 Grok 的地址、模型和密钥，显式换地址时按该地址查找配置。"""
    global _ocr_config_cache
    if _ocr_config_cache is not None:
        return _ocr_config_cache

    models = load_models()
    primary = next((item for item in models if item.get("command") == DEFAULT_MODEL_COMMAND), {})
    override = any(_cfg(name).strip() for name in ("OCR_BASE_URL", "OCR_MODEL", "OCR_API_KEY"))
    selected = primary if override else next(iter(ordered_models(models)), {})
    default_base = str(selected.get("base_url") or "").strip().rstrip("/")
    base_url = _cfg("OCR_BASE_URL").strip().rstrip("/") or default_base
    if base_url != default_base:
        # 显式切换地址时，只复用该接口自己的配置和密钥。
        selected = next(
            (item for item in models if str(item["base_url"]).strip().rstrip("/") == base_url),
            {},
        )
    model_name = _cfg("OCR_MODEL").strip() or str(selected.get("model") or "").strip()
    api_key = _cfg("OCR_API_KEY").strip() or str(selected.get("api_key") or "").strip()
    _ocr_config_cache = {
        "base_url": base_url,
        "model": model_name,
        "api_key": api_key if base_url and model_name else "",
    }
    return _ocr_config_cache


def iter_ocr_configs():
    """先使用当前图库配置，再尝试默认链上的其他视觉模型。"""
    selected = _get_ocr_config()
    if selected["api_key"]:
        yield selected
    if any(_cfg(name).strip() for name in ("OCR_BASE_URL", "OCR_MODEL", "OCR_API_KEY")):
        return
    for model in ordered_models(load_models()):
        config = {
            "base_url": model["base_url"].rstrip("/"),
            "model": model["model"],
            "api_key": model["api_key"],
        }
        if config != selected:
            yield config
