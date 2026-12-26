"""戳一戳和 AI 聊天共用的头像表情。这里只返回图片，不负责发送消息。"""

import asyncio
import random
import time

import httpx
from nonebot import get_plugin, logger
from nonebot.adapters.onebot.v11 import Bot, MessageEvent, PokeNotifyEvent

from src.command_access import help_plugin_visible
from src.group_settings_access import should_skip_push

from .qq_image import download_image
from .runtime_settings import stripped_setting
from .workload import resource_phase, run_blocking

# 自动回复只从这组互动模板中选。手动命令仍可使用完整模板库。
AVATAR_TEMPLATES = {
    "petpet": "摸头", "hug": "抱抱", "rub": "贴贴", "roll": "滚雪球",
    "pinch": "捏脸", "applaud": "鼓掌", "raise_image": "举高高", "flick": "脑瓜崩",
}
_COOLDOWN = 30
_recent: dict[tuple[str, int | None, int, bool], float] = {}


def _reserve(bot_id: str, group_id: int | None, user_id: int, poke: bool) -> bool:
    """先占位再下载，避免同一人同时触发两次。只保留最近半分钟的记录。"""
    now = time.monotonic()
    while _recent:
        oldest = next(iter(_recent))
        if now - _recent[oldest] < _COOLDOWN:
            break
        del _recent[oldest]
    slot = (bot_id, group_id, user_id, poke)
    if slot in _recent:
        return False
    _recent[slot] = now
    return True


def _allowed(group_id: int | None, user_id: int, poke: bool) -> bool:
    if not get_plugin("memes") or not get_plugin("nonebot_plugin_memes"):
        return False
    if poke:
        if stripped_setting("MEMES_POKE_ENABLED", "true").lower() not in {"true", "1", "on", "yes"}:
            return False
    if not help_plugin_visible("memes", user_id):
        return False
    source = "poke_back" if poke else "ai_chat"
    return not group_id or not (should_skip_push(group_id, "memes") or should_skip_push(group_id, source))


def _session_id(bot_id: str, group_id: int | None, user_id: int) -> str:
    # 沿用上游 /禁用表情 的会话编号。直接取事件里的账号，私聊戳一戳不必查好友列表。
    from nonebot_plugin_memes.matchers.utils import get_user_id
    from nonebot_plugin_uninfo import Scene, SceneType, Session, SupportAdapter, SupportScope, User

    scene = Scene(str(group_id), SceneType.GROUP) if group_id else Scene(str(user_id), SceneType.PRIVATE)
    session = Session(bot_id, SupportAdapter.onebot11, SupportScope.qq_client, scene, User(str(user_id)))
    return get_user_id(session)


async def _avatars(accounts: list[str]) -> list[bytes | None]:
    # 地址只由机器人和本条消息发送人的数字 QQ 号构成，不接受模型提供的 URL。
    async with httpx.AsyncClient(follow_redirects=True) as client:
        return await asyncio.gather(*(
            download_image(client, f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640", limit=2 * 1024 * 1024)
            for uid in accounts
        ))


async def make_avatar_meme(
    bot: Bot, event: MessageEvent | PokeNotifyEvent, *, key: str | None = None,
) -> bytes | None:
    """空 key 随机选可用模板。双人图中机器人在前，发消息或戳机器人的人在后。"""
    try:
        poke = isinstance(event, PokeNotifyEvent)
        group_id = getattr(event, "group_id", None) or None
        uid = event.user_id
        bot_id = str(bot.self_id)
        if not bot_id.isdecimal() or uid <= 0 or str(uid) == bot_id:
            return None
        if key is not None and key not in AVATAR_TEMPLATES:
            return None
        if not _allowed(group_id, uid, poke):
            return None

        # 按需导入，防止 AI 聊天先加载时意外注册整个表情包插件。
        from meme_generator import Image
        from nonebot_plugin_memes.manager import meme_manager

        session_id = _session_id(bot_id, group_id, uid)
        choices = [
            name for name in AVATAR_TEMPLATES if (key is None or name == key)
            and meme_manager.check(session_id, name) and meme_manager.get_meme(name) is not None
        ]
        if not choices or not _reserve(bot_id, group_id, uid, poke):
            return None
        meme = meme_manager.get_meme(random.choice(choices))
        accounts = [str(uid)]
        if meme.info.params.min_images == 2:
            accounts.insert(0, bot_id)
        async with resource_phase("memes"):
            data = await asyncio.wait_for(_avatars(accounts), timeout=8)
            if not all(data):
                return None
            images = [Image("", body) for body in data]
            result = await run_blocking(meme.generate, images, [], {})
        # 下载或绘制期间可能刚好关了插件或某个模板，返回前再核对一次。
        if isinstance(result, bytes) and _allowed(group_id, uid, poke) and meme_manager.check(session_id, meme.key):
            return result
    except Exception as exc:
        logger.debug(f"[memes] 跳过本次自动头像表情：{type(exc).__name__}")
    return None
