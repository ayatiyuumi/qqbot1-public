"""小通知卡的动态头像：限制解码尺寸、帧数、输出大小和同时渲染数。

monitor 和通知测试调用 build_notification：读取已装备动态头像，下载后用
render_gif 把每帧头像贴到现有小卡；没有动态头像或处理失败则发静态卡。
render_gif 是同步绘图函数，由 run_blocking 在线程里调用；取消时等待实际
绘图结束，避免任务名额先释放而线程仍在占用资源。
"""
import asyncio
from collections import OrderedDict
from hashlib import sha256
from io import BytesIO
import time
from PIL import Image, ImageOps
from src.bot_core import health
from src.bot_core.workload import run_blocking
from . import api, card, config

_render_lock = asyncio.Lock()
_cache = OrderedDict()
MAX_SOURCE_FRAMES = 180
MAX_OUTPUT_FRAMES = 60
MAX_OUTPUT_BYTES = 3 * 1024 * 1024


def render_gif(data, nickname, status, game):
    """从已合成的每帧取头像，原 GIF 的帧时长合并后保留。"""
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("AvatarTooLarge")
    with Image.open(BytesIO(data)) as source:
        count = getattr(source, "n_frames", 1)
        if source.width * source.height > 512 * 512 or count > MAX_SOURCE_FRAMES:
            raise ValueError("AvatarDecodeLimit")
        if count < 2:
            return card._render_notify_card(data, nickname, status, game)
        base = Image.open(BytesIO(card._render_notify_card(data, nickname, status, game))).convert("RGB")
        frames, durations = [], []
        stride = (count + MAX_OUTPUT_FRAMES - 1) // MAX_OUTPUT_FRAMES
        for index in range(count):
            source.seek(index)
            duration = min(1000, max(20, int(source.info.get("duration") or 100)))
            if index % stride == 0:
                frame = base.copy()
                avatar = ImageOps.fit(source.convert("RGB"), (54, 54))
                frame.paste(avatar, (13, 16))
                frames.append(frame)
                durations.append(duration)
            else:
                durations[-1] += duration
        out = BytesIO()
        frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:],
                       duration=durations, loop=0, disposal=2)
        result = out.getvalue()
        if len(result) > MAX_OUTPUT_BYTES:
            raise ValueError("CardOutputLimit")
        return result


async def build_notification(steamid, avatar_url, nickname, status, game):
    """动态物品读取/渲染失败回退静态图；同一张卡缓存半小时。

    渲染锁防止多个 GIF 同时解码，缓存按头像内容和通知文字区分。
    动态阶段失败记录健康异常后转静态通知；失败结果不会作为 GIF 缓存。
    """
    started = time.monotonic()
    setting = config._cfg("steam_dynamic_avatar_card")
    enabled = setting is None or str(setting).lower() not in {"0", "false", "off"}
    if enabled:
        try:
            items = await api._get_profile_equipped_cached(steamid)
            url = items.get("animated_avatar_url")
            if url:
                data = await api._download_image(url)
                if data:
                    key = sha256(data + repr((nickname, status, game)).encode()).hexdigest()
                    async with _render_lock:
                        cached = _cache.get(key)
                        if cached and time.monotonic() - cached[0] < 1800:
                            _cache.move_to_end(key)
                            health.record("steam_monitor", "render", elapsed=time.monotonic() - started)
                            return cached[1]
                        result = await run_blocking(render_gif, data, nickname, status, game)
                        _cache[key] = (time.monotonic(), result)
                        _cache.move_to_end(key)
                        while len(_cache) > 32 or sum(len(v[1]) for v in _cache.values()) > 16 * 1024 * 1024:
                            _cache.popitem(last=False)
                    health.record("steam_monitor", "render", elapsed=time.monotonic() - started)
                    return result
        except Exception as exc:
            health.record("steam_monitor", "render", ok=False, error=exc)
    avatar = await api._download_image(avatar_url)
    return await run_blocking(card._render_notify_card, avatar, nickname, status, game)
