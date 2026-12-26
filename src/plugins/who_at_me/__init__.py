"""谁艾特我：记录群内 @/回复，查询时合并转发。

上游使用 peewee SQLite；数据目录在项目 cwd 下 data/who@me。
需要协议端支持合并转发（NapCat / OneBot V11 通常可用）。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

set_defaults(localstore_use_cwd=True, reminder_expire_time=3)
try:
    load_community("who_at_me")
except Exception as exc:
    logger.error(f"[who_at_me] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
