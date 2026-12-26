"""今日人品 (jrrp)：本地目录负责开关与数据路径，上游包负责抽幸运值。

默认常开（非 OPT_IN）。数据经 nonebot-plugin-localstore 落在项目目录。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

set_defaults(localstore_use_cwd=True)
try:
    load_community("flo_luck")
except Exception as exc:
    logger.error(f"[flo_luck] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
