"""上游提供词云与字体；本地命令避免覆盖已有 B站解析。

本地入口保留上游词云函数和字体，销毁上游自动视频响应器，然后导入
handlers 注册显式分析命令。不会把裸视频链接的解析职责从原插件抢过来。
"""
from nonebot.log import logger

from src.community_plugins import load_community

try:
    upstream = load_community("comment_analysis")
    # 上游 priority=1 的自动响应器会拦截全部 B站分享，并自动下载视频。
    # 移除它后，仅下方本地命令运行；不会改写已安装包的源码。
    upstream.bili_matcher.destroy()

    from . import handlers  # noqa: E402,F401
except Exception as exc:
    logger.error(f"[comment_analysis] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
