"""用 GitHub 插件的模型配置和提示词总结仓库。"""

from src.bot_core import content_summary
from src.bot_core.repository_preview import summarize_repository

from . import config


def _load_models() -> list[dict]:
    return content_summary.load_models(config._MODELS_FILE)


def _get_summary_model() -> dict | None:
    return content_summary.get_summary_model(config.SUMMARY_MODEL_COMMAND, config._MODELS_FILE)


async def _summarize_repo(owner: str, repo: str, info_text: str | None, readme: str | None) -> str | None:
    return await summarize_repository("github", config, owner, repo, info_text, readme)
