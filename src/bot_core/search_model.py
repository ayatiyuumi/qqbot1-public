"""从模型清单按顺序选出可尝试的配置，供聊天和其他插件共同使用。"""

from pathlib import Path

from .json_store import load_json


DEFAULT_MODEL_COMMAND = "grok"
DEFAULT_MODEL_FALLBACKS = ("wbflash", "deepseek")


def is_model_entry(item: object) -> bool:
    """命令可以暂缺密钥，其他必需字段必须是非空字符串。"""
    return (
        isinstance(item, dict)
        and all(isinstance(item.get(key), str) and item[key].strip() for key in ("command", "base_url", "model"))
        and (item.get("api_key") is None or isinstance(item["api_key"], str))
    )


def model_ready(item: object) -> bool:
    """只有字段正确且密钥非空的条目才可发请求。"""
    return is_model_entry(item) and bool((item.get("api_key") or "").strip())


def load_optional_models(path: Path, label: str) -> list[dict]:
    """摘要和早报允许缺少配置。搜索的必选配置仍由 load_search_models 负责报错。"""
    from nonebot.log import logger

    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        logger.warning(f"[{label}] 读取模型清单失败：{type(exc).__name__}")
        return []
    return [item for item in data if is_model_entry(item)] if isinstance(data, list) else []


def ordered_models(
    models: list[dict],
    command: str = DEFAULT_MODEL_COMMAND,
    fallbacks: tuple[str, ...] | None = None,
) -> list[dict]:
    """默认模型按全局优先级尝试，显式选择的模型只执行指定项。"""
    if fallbacks is None:
        fallbacks = DEFAULT_MODEL_FALLBACKS if command == DEFAULT_MODEL_COMMAND else ()
    by_command = {}
    for item in models:
        if model_ready(item):
            by_command.setdefault(item["command"], item)
    return [by_command[name] for name in dict.fromkeys((command, *fallbacks)) if name in by_command]


def load_search_models(command: str = DEFAULT_MODEL_COMMAND) -> list[dict]:
    """按优先级读取模型清单中的搜索模型，返回值可能含密钥。"""
    path = Path(__file__).resolve().parents[1] / "plugins" / "ai_chat" / "models.json"
    try:
        data = load_json(path)
    except Exception:
        # 文件包含密钥，解析异常的原文也可能含配置片段，因此只返回操作提示。
        raise ValueError("无法读取模型配置，请检查 ai_chat/models.json。") from None
    if not isinstance(data, list):
        raise ValueError("ai_chat/models.json 应该是一个 JSON 数组。")
    valid = ordered_models(data, command)
    if not valid:
        raise ValueError("ai_chat/models.json 中没有可用的模型配置。")
    return valid


def load_search_model(command: str) -> dict:
    """返回链上第一个可用配置，供只需要模型身份的调用方使用。"""
    return load_search_models(command)[0]
