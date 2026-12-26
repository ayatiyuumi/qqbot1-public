"""ELF_RSS 接入：复用本机 RSSHub，统一后台推送的群设置检查。

本地包装上游的群推送与辅助通知，不重写 RSS 解析和订阅数据库。
安静或禁用的目标按已处理返回，避免解除安静后补发旧条目；私聊沿用上游。
模块结尾更新已经导入过旧发送函数的引用，确保同一规则覆盖这些发送路径。
"""

from functools import wraps

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults
from src.bot_core.left_group import drop_push_target, is_left_group_error
from src.group_settings_access import should_skip_push

# 本项目 RSSHub 默认在 1200 端口。关闭启动成功广播；还未添加订阅时不创建订阅。
set_defaults(rsshub="http://127.0.0.1:1200", enable_boot_message=False)
try:
    load_community("elf_rss")
except Exception as exc:
    logger.error(f"[elf_rss] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:

    from ELF_RSS2.parsing import send_message
    import ELF_RSS2
    from ELF_RSS2 import utils
    from ELF_RSS2.command.add_cookies import ADD_COOKIES
    from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment, PrivateMessageEvent
    from nonebot.dependencies import Dependent
    from nonebot.matcher import Matcher
    from nonebot.typing import T_State

    from src.bot_core import message_privacy

    message_privacy.install()

    async def _check_cookie_scope(event: MessageEvent, matcher: Matcher, state: T_State) -> None:
        """只把本次私聊参数交给上游的 COOKIES 参数槽，不恢复公共消息正文。"""
        if not isinstance(event, PrivateMessageEvent):
            return await matcher.finish("请勿在群内填写登录信息。该项仅限 SUPERUSERS 私聊设置。")
        arguments = message_privacy.take_login_args(state).split(maxsplit=1)
        if len(arguments) != 2:
            return await matcher.finish("请在同一条私聊消息中填写订阅名和配置值，中间用空格分开。")
        matcher.set_arg("COOKIES", Message(MessageSegment.text(" ".join(arguments))))

    # 不另注册同名命令，仍由上游校验订阅并保存。检查必须排在首次参数读取和追问之前。
    ADD_COOKIES.handlers.insert(0, Dependent.parse(
        call=_check_cookie_scope, allow_types=ADD_COOKIES.HANDLER_PARAM_TYPES,
    ))

    _upstream_send_group = send_message.send_group_msg


    # 安静/禁用的目标按已消费返回成功，使上游推进游标，不解除安静后补发旧条目。
    # 实际网络发送异常仍按上游失败处理；主动跳过与接口发送成功在含义上不同。
    @wraps(_upstream_send_group)
    async def _send_group_with_settings(bot, message, group_id, *args, **kwargs):
        """安静或禁用表示主动消费此条，返回 True 防止上游把它保留为发送失败。
        """
        if should_skip_push(group_id, "elf_rss"):
            # 上游的 False 表示发送失败，会保留 to_send 并在下一轮重试。
            # 安静/禁用属于有意跳过，按已处理返回，避免解除安静后补发积压消息。
            return True
        try:
            return await _upstream_send_group(bot, message, group_id, *args, **kwargs)
        except Exception as exc:
            if is_left_group_error(exc):
                drop_push_target(group_id)
                logger.warning(f"[elf_rss] 群 {group_id} 已不在群内，已摘掉推送目标")
                return True
            raise


    send_message.send_group_msg = _send_group_with_settings

    # 上游在首次 QQ 连接时会无条件给第一个 superuser 发“没有订阅”。本地只记日志，
    # 避免安装完成后产生额外私聊。订阅本身的推送不受此处理影响。
    async def _quiet_boot_message(message, bot=None):
        from nonebot.log import logger
        logger.info("[elf_rss] RSS 订阅器就绪")


    ELF_RSS2.send_message_to_admin = _quiet_boot_message

    # 下载进度等辅助通知走另一条发送路径，也必须遵守目标群开关。
    _upstream_aux_send = utils.send_msg


    @wraps(_upstream_aux_send)
    async def _send_aux_with_settings(msg, user_ids=None, group_ids=None):
        """仅过滤被禁用或安静的群，保留私聊目标；没有任何目标时返回空列表。
        """
        groups = [gid for gid in (group_ids or []) if not should_skip_push(gid, "elf_rss")]
        if not groups and not user_ids:
            return []
        return await _upstream_aux_send(msg, user_ids=user_ids, group_ids=groups)


    utils.send_msg = _send_aux_with_settings

    # 这两个模块已通过 from ... import 缓存了旧函数，更新它们自己的引用。
    from ELF_RSS2 import qbittorrent_download
    from ELF_RSS2.parsing import download_torrent

    qbittorrent_download.send_msg = _send_aux_with_settings
    download_torrent.send_msg = _send_aux_with_settings
