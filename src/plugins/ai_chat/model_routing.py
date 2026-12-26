"""按命令名选择模型。动态命令保留缺密钥提示，自动路由只用配置完整的模型。"""

from nonebot.log import logger

from src.bot_core.search_model import model_ready as _ready, ordered_models

from . import config


def command_models() -> dict[str, dict]:
    """按首次声明顺序注册。同名时优先首个完整配置，保留配置对象本身。"""
    result = {}
    for model in config._MODELS:
        name = model.get("command") if isinstance(model, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        if name not in result or (not _ready(result[name]) and _ready(model)):
            result[name] = model
    return result


def available_models() -> dict[str, dict]:
    return {name: model for name, model in command_models().items() if _ready(model)}


def _chat_models(available: dict[str, dict], selected: str | None) -> list[dict]:
    if selected and selected in available:
        # 手动指定了首选模型也只调用它，不能重新追加备用链。
        return [available[selected]]
    return ordered_models(list(available.values()), config.DEFAULT_MODEL, config.DEFAULT_MODEL_FALLBACKS)


def natural_chat_models(selected: str | None) -> list[dict]:
    return _chat_models(available_models(), selected)


def default_chat_models() -> list[dict]:
    return natural_chat_models(None)


def get_default_model() -> dict | None:
    models = default_chat_models()
    return models[0] if models else None


def fallback_models(model: dict | None) -> list[dict]:
    """默认首选缺失时，第一个可用的备用模型接替它，只重试后续项。"""
    if not isinstance(model, dict):
        return []
    cmd = model.get("command")
    candidates = default_chat_models()
    if cmd not in (config.DEFAULT_MODEL, "grok") and model not in candidates[:1]:
        return []
    for i, item in enumerate(candidates):
        if item["command"] == cmd:
            return candidates[i + 1:]
    return candidates


def describe_chat_model(raw_text: str) -> str:
    """展示本次真正能用的模型名，不改写失效的历史选择。"""
    if raw_text.strip() not in {"", "列表", "当前", "查看"}:
        return "用法：/聊天模型 或 /聊天模型 列表。"
    selected = config.load_chat_model()
    available = available_models()
    models = _chat_models(available, selected)
    current = f"/{models[0]['command']}" if models else "无可用模型"
    choices = "、".join(available) or "无"
    lines = [f"普通聊天当前模型：{current}", f"可选模型：{choices}"]
    if selected and selected not in available:
        lines.append(f"已保存的 /{selected} 配置不可用，当前跟随内置默认。")
    if len(models) > 1:
        lines.append("备用顺序：" + " → ".join(f"/{model['command']}" for model in models[1:]))
    lines.append("维护者可用 /聊天模型 切换 模型名，或 /聊天模型 切换 默认。")
    return "\n".join(lines)


def switch_chat_model(raw_text: str) -> str:
    """由管理路由检查权限。校验失败或无法持久化时只返回相应提示。"""
    command = raw_text.strip().removeprefix("/")
    if not command:
        return "用法：/聊天模型 切换 模型名，发送 /聊天模型 查看可选项。"
    if command == "默认":
        command = None
    elif command not in available_models():
        return f"找不到可用的模型「{command}」。发送 /聊天模型 查看可选项。"
    try:
        config.save_chat_model(command)
    except OSError:
        logger.warning("[ai-chat] 无法保存聊天模型设置")
        return "保存聊天模型失败，请检查机器人数据目录。"
    if command is None:
        return "普通聊天已恢复内置默认模型顺序。"
    return f"普通聊天已全局切换到 /{command}，重启后继续生效。"
