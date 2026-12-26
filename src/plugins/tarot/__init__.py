"""塔罗牌：本地目录包装，指定资源路径并加载社区包。

TAROT_PATH 指向项目 data/tarot（单独目录存放牌面资源）。
PyPI 包不含主题图；可运行时从仓库缓存下载，或自行部署到该目录。
"""

from pathlib import Path

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

_TAROT_PATH = Path(__file__).resolve().parents[3] / "data" / "tarot"
set_defaults(
    tarot_path=_TAROT_PATH,
    chain_reply=True,
    tarot_auto_update=False,
    localstore_use_cwd=True,
)
try:
    load_community("tarot")
except Exception as exc:
    logger.error(f"[tarot] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
