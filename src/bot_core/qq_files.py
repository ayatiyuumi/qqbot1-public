"""OneBot 文件上传和上传完成后的临时文件回收。只对文件占用重试，不重发 QQ 消息。"""

import asyncio
from pathlib import Path

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent


async def upload_file(bot: Bot, event: MessageEvent, path: Path, name: str, *, timeout: float) -> None:
    """NapCat 使用绝对路径，按事件选择群或私聊上传接口。"""
    file_arg = path.resolve().as_posix()
    if isinstance(event, GroupMessageEvent):
        await bot.call_api("upload_group_file", group_id=event.group_id, file=file_arg, name=name, _timeout=timeout)
    else:
        await bot.call_api("upload_private_file", user_id=event.user_id, file=file_arg, name=name, _timeout=timeout)


async def unlink_temporary(path: Path, attempts: int = 5, base_delay: float = 0.5) -> bool:
    """等待 Windows 释放临时文件。文件不存在也算成功，其余系统错误交给调用方。"""
    for attempt in range(1, attempts + 1):
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError:
            if attempt < attempts:
                await asyncio.sleep(base_delay * attempt)
    return False
