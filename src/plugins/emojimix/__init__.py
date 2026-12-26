"""保留上游组合数据，使用本地入口接入统一管理和限流。

加载过程：保留上游 emoji 数据和地址算法，移除它原来的响应器，
再导入 handlers 注册本地命令。网络、缓存和图片验证集中在 client.py。
"""
from nonebot.log import logger

from src.community_plugins import load_community

try:
    upstream = load_community("emojimix")
    # 上游入口只认单码点 emoji；由本地入口支持命令和显示变体，避免注册两份。
    upstream.emojimix.destroy()

    from . import handlers  # noqa: E402,F401
except Exception as exc:
    logger.error(f"[emojimix] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
