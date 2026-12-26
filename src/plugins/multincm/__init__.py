"""网易云多选点歌：本地目录包装并加载社区包。

默认常开。默认发音乐卡片 + 语音（NCM_SEND_AS_FILE=False）；列表/歌词图复用已装的 htmlrender 0.4.0。
语音转码优先使用项目已有的 imageio-ffmpeg 可执行文件。游客登录默认开；VIP 曲需自行配 Cookie。

加载失败时软失败：只打错误日志，不拖垮整个 Bot 启动。
"""

from __future__ import annotations

from nonebot.log import logger


def _ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


from src.community_plugins import keep_single_reply, load_community, set_defaults

set_defaults(
    localstore_use_cwd=True,
    ncm_anonymous=True,
    ncm_send_as_file=False,
    ncm_send_as_card=True,
    ncm_send_media=True,
    ncm_ffmpeg_executable=_ffmpeg_executable(),
    ncm_auto_resolve=False,
)


def _block_song_search() -> None:
    """点歌自己会回。挪到旁听之后、聊天之前，并拦住后面的聊天。"""
    from nonebot import get_plugin

    from nonebot_plugin_multincm.data_source.song import SongSearcher

    plugin = get_plugin("nonebot_plugin_multincm")
    if plugin is None:
        logger.warning("[multincm] 未找到已加载插件，点歌仍可能和聊天各回一句")
        return
    names = set(SongSearcher.commands)
    found = False
    for matcher in list(plugin.matcher):
        for checker in matcher.rule.checkers:
            cmds = getattr(getattr(checker, "call", None), "cmds", None)
            if not cmds:
                continue
            heads = {cmd[0] for cmd in cmds if cmd}
            if heads & names:
                # 默认档是 1，和旁听同一档。block 会取消还在跑的旁听，所以挪到 15。
                keep_single_reply(matcher, priority=15)
                found = True
                break
    if not found:
        logger.warning("[multincm] 没有找到点歌响应器")


try:
    load_community("multincm")
except Exception as exc:
    logger.error(f"[multincm] 社区包加载失败（已跳过，Bot 继续启动）: {exc!r}")
else:
    _block_song_search()
