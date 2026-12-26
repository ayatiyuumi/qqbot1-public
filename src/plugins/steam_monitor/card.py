"""steam_monitor 的「账号信息卡片」绘制。

用 Pillow 把玩家信息（昵称、状态、游戏库、成就等）画成 PNG 图片。
包含：格式化小工具、字体/配色、图片裁切与背景蒙版，以及最终的两张卡片
（/steaminfo 的大卡片、进出游戏通知的小卡片）。

异步 _build_card 负责取得资料与图片，同步 _render_card 负责排版，
同步 _render_notify_card 画小通知；动态头像另由 animation 使用小卡底图。
绘图坐标按固定画布表示，裁切、文字截断和字体选择工具在文件前半部。
"""
# asyncio：gather（并发下载头像/图标）
import asyncio
# io：把图片数据包成「内存里的文件」，供 Pillow 读取/写出（不落地临时文件）
import io
# os：判断系统字体文件是否存在
import os
from functools import lru_cache
# datetime / timezone：把 Steam 返回的 Unix 时间戳转成最近游玩日期
from datetime import datetime, timezone

# Pillow：把账号信息画成一张图片卡片（Image 画布、ImageDraw 画字画线、ImageFont 字体）
from PIL import Image, ImageChops, ImageDraw, ImageFont

from nonebot.log import logger

from . import api, config


# 格式化小工具


def _fmt_hours(minutes) -> str:
    """把「分钟」转成适合显示游戏时长的读法：405.5 小时 / 45 分钟。"""
    minutes = max(0, int(minutes))
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes / 60
    if hours >= 100:
        return f"{int(hours)} 小时"
    return f"{hours:.1f} 小时"


# 卡片配色与字体

# 卡片配色（Steam 风格的深色系）
_CARD_PANEL = (42, 71, 94)     # 头像后面的浅色块 #2A475E

# 进出游戏通知小卡片的专属配色（按 Steam 好友游戏通知的层级区分）
# 昵称是偏黄的浅绿色，不是高亮白色；游戏名则是更深一点的 Steam 在线绿。
_NOTIFY_NAME = (227, 255, 194)
_NOTIFY_STATUS_GRAY = (145, 145, 146)
_NOTIFY_GAME_GREEN = (145, 194, 87)
_NOTIFY_LINE_GREEN = (89, 191, 64)

# 支持中文的字体候选（Windows 常见字体），按顺序找第一个存在的
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",     # 微软雅黑
    "C:/Windows/Fonts/msyhbd.ttc",   # 微软雅黑粗体
    "C:/Windows/Fonts/simhei.ttf",   # 黑体
    "C:/Windows/Fonts/simsun.ttc",   # 宋体
    "C:/Windows/Fonts/Deng.ttf",     # 等线
]


def _load_font(size: int):
    """按 size 加载一个支持中文的字体；实在找不到就退回默认字体（中文会变方块）。"""
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_notify_font(size: int, *, bold: bool = False):
    """加载通知小卡的字体。

    这里保留常规字重为默认值；必要时才可选择粗体，避免通知卡的昵称变成
    大标题。中文环境优先使用微软雅黑，缺失时再平稳降级。
    """
    candidates = (
        ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf"]
        if bold
        # 参考图的中文字宽更接近微软雅黑常规体；等线作为兼容降级。
        else ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/Deng.ttf"]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return _load_font(size)


def _cover_resize(img, w: int, h: int):
    """把图片等比放大并居中裁剪到 w*h（类似 CSS 的 cover，用来铺满背景）。"""
    img = img.convert("RGB")
    iw, ih = img.size
    scale = max(w / iw, h / ih)
    nw, nh = int(iw * scale), int(ih * scale)
    img = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - w) // 2
    top = (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def _edge_feather_mask(w: int, h: int, edge: int = 220):
    """生成四边向中心渐显的透明蒙版，用于让个人资料背景自然融入深色画布。"""
    horizontal = Image.new("L", (w, h), 255)
    vertical = Image.new("L", (w, h), 255)
    hdraw = ImageDraw.Draw(horizontal)
    vdraw = ImageDraw.Draw(vertical)
    edge = max(1, min(edge, w // 2, h // 2))

    for offset in range(edge):
        alpha = int(255 * offset / edge)
        hdraw.line([(offset, 0), (offset, h)], fill=alpha)
        hdraw.line([(w - 1 - offset, 0), (w - 1 - offset, h)], fill=alpha)
        vdraw.line([(0, offset), (w, offset)], fill=alpha)
        vdraw.line([(0, h - 1 - offset), (w, h - 1 - offset)], fill=alpha)
    return ImageChops.multiply(horizontal, vertical)


# 参数 font：Pillow 字体对象，测量和绘制要使用同一份字体。
def _fit_text(draw, text, font, max_px: int) -> str:
    """按「像素宽度」截断文字，超长就加省略号（避免中文/英文宽度不同导致溢出）。"""
    text = text or ""
    if draw.textlength(text, font=font) <= max_px:
        return text
    while text and draw.textlength(text + "…", font=font) > max_px:
        text = text[:-1]
    return text + "…"


# 大卡片：/steaminfo


def _profile_games(games):
    """优先按最近游玩排序；没有最近时间时才退回总时长。

    Steam 社区资料页展示的是最近动态，而不是单纯的时长排行榜。
    """
    if not isinstance(games, list):
        return []
    played = [g for g in games if g.get("playtime_forever", 0) > 0]
    played.sort(
        key=lambda g: (g.get("rtime_last_played") or 0, g.get("playtime_forever") or 0),
        reverse=True,
    )
    return played[:3]


@lru_cache(maxsize=24)
def _profile_fonts(size: int, light: bool = False):
    """资料页分别选用西文和中文字体，避免微软雅黑把英文标题画得过宽、过重。

    细体用于昵称和灰色辅助信息，游戏名保留常规字重。其他卡片继续使用原字体。
    非 Windows 环境找不到这些字体时，仍通过原来的字体加载器兜底。
    """
    def load(paths):
        for path in paths:
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
        return _load_font(size)

    latin = load([
        "C:/Windows/Fonts/segoeuil.ttf" if light else "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    ])
    chinese = load([
        # 等线细体的笔画和参考图更接近，微软雅黑细体作为缺失时的候选。
        "C:/Windows/Fonts/Dengl.ttf" if light else "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhl.ttc" if light else "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ])
    return latin, chinese


def _profile_text_runs(text, fonts):
    """连续的同类字符一起排版，保留英文 kerning，并让中文使用含汉字的字体。"""
    runs = []
    for char in str(text):
        font = fonts[0] if ord(char) < 0x300 else fonts[1]
        if runs and runs[-1][1] is font:
            runs[-1] = (runs[-1][0] + char, font)
        else:
            runs.append((char, font))
    return runs


def _profile_text_width(draw, text, fonts):
    return sum(draw.textlength(run, font=font) for run, font in _profile_text_runs(text, fonts))


def _draw_profile_text(draw, xy, text, fonts, fill, *, max_width=None, align="left"):
    """按统一基线画字；Pillow 默认的字体顶部留白不同，直接用左上角会造成错位。"""
    text = str(text)
    if max_width is not None and _profile_text_width(draw, text, fonts) > max_width:
        while text and _profile_text_width(draw, text + "…", fonts) > max_width:
            text = text[:-1]
        text += "…"
    width = _profile_text_width(draw, text, fonts)
    x, baseline = xy
    if align == "right":
        x -= width
    elif align == "center":
        x -= width / 2
    for run, font in _profile_text_runs(text, fonts):
        draw.text((x, baseline), run, font=font, fill=fill, anchor="ls")
        x += draw.textlength(run, font=font)
    return width


def _profile_panel(card, box, color):
    """真正混合透明底板；直接往 RGBA 画布填色再转 RGB 会丢掉透明效果。"""
    x, y, width, height = box
    card.alpha_composite(Image.new("RGBA", (width, height), color), (x, y))


def _profile_progress(card, x, y, achieved, total):
    """参考图里的细胶囊进度条：深棕凹槽和由亮到暗的填充，而非单色圆角块。"""
    width, height = 186, 16
    bar = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(bar)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=8,
                           fill=(64, 36, 22), outline=(43, 24, 16))
    ratio = min(1.0, max(0.0, achieved / total)) if total > 0 else 0
    fill_width = round((width - 4) * ratio)
    if fill_width > 0:
        mask = Image.new("L", (fill_width, height - 4))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, fill_width - 1, height - 5), radius=5, fill=255)
        gradient = Image.new("RGBA", mask.size)
        gradient_draw = ImageDraw.Draw(gradient)
        for line in range(height - 4):
            # 上缘有一点暗边，中间的高光逐渐过渡到底部阴影。
            shade = (147, 109, 89) if line == 0 else tuple(
                round(a + (b - a) * (line - 1) / (height - 6))
                for a, b in zip((198, 163, 143), (112, 79, 64))
            )
            gradient_draw.line((0, line, fill_width, line), fill=shade)
        gradient.putalpha(mask)
        bar.alpha_composite(gradient, (2, 2))
    card.alpha_composite(bar, (round(x), y))


def _profile_last_played(timestamp):
    """社区页的日期写成「9 月 12 日」，无效或缺失时间不影响整张卡片生成。"""
    try:
        if not timestamp or int(timestamp) <= 0:
            return "未知"
        date = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).astimezone()
        return f"{date.month} 月 {date.day} 日"
    except (TypeError, ValueError, OverflowError, OSError):
        return "未知"


def _profile_canvas(bg_bytes) -> Image.Image:
    """在固定尺寸的深色底图上叠加背景，损坏或缺失时保留底色。"""
    W, H = 1920, 1080
    # 真实个人资料背景：略微放大后居中裁切，让人物和光影成为整张卡的主视觉。
    # 再用四边渐隐蒙版融合进深色底图，避免产生生硬的矩形边界。
    card = Image.new("RGBA", (W, H), (9, 12, 17, 255))
    if bg_bytes:
        try:
            zoom = 1.15
            zoomed = _cover_resize(
                Image.open(io.BytesIO(bg_bytes)),
                int(W * zoom),
                int(H * zoom),
            )
            crop_x = (zoomed.width - W) // 2
            crop_y = (zoomed.height - H) // 2
            background = zoomed.crop((crop_x, crop_y, crop_x + W, crop_y + H)).convert("RGBA")
            background.putalpha(_edge_feather_mask(W, H, edge=230))
            card.alpha_composite(background)
        except Exception:
            pass
    # 背景本身已经带有 Steam 社区页使用的暗色处理；这里只做轻微压暗。
    shade = Image.new("RGBA", (W, H), (5, 7, 11, 42))
    card.alpha_composite(shade)
    return card


def _profile_cover(card, draw, data, x: int, y: int, width: int, height: int) -> None:
    """头像和横幅都居中裁剪，素材不可用时保留同样大小的占位框。"""
    if data:
        try:
            with Image.open(io.BytesIO(data)) as image:
                cover = _cover_resize(image, width, height).convert("RGBA")
            card.alpha_composite(cover, (x, y))
            return
        except (OSError, ValueError, TypeError, Image.DecompressionBombError):
            pass
    draw.rectangle([x, y, x + width, y + height], fill=_CARD_PANEL)


def _draw_identity(card, draw, player: dict, avatar_bytes) -> None:
    title_font = _profile_fonts(43, light=True)
    subtitle_font = _profile_fonts(20)
    name = player.get("personaname") or "未知玩家"
    steamid = str(player.get("steamid") or "")
    # 外框共 200 像素，头像在四周各留 3 像素边框。
    draw.rectangle([520, 40, 719, 239], fill=(106, 174, 193, 255))
    _profile_cover(card, draw, avatar_bytes, 523, 43, 194, 194)
    identity_x = 760
    _draw_profile_text(draw, (identity_x, 90), name, title_font, (242, 242, 242), max_width=640)
    try:
        friend_code = str(int(steamid) - 76561197960265728)
    except (TypeError, ValueError):
        friend_code = "—"
    _draw_profile_text(draw, (identity_x, 120), f"好友代码: {friend_code}", subtitle_font, (184, 184, 184))


def _draw_activity_header(card, draw, games: list[dict]) -> None:
    CONTENT_X, CONTENT_W = 500, 920
    heading_font = _profile_fonts(26, light=True)
    # 中央内容底板和「最新动态」顶栏，尺寸/位置贴近用户给出的目标图。
    # 主内容区保持 Steam 社区页的半透明深底，让背景仍可从卡片周边自然过渡。
    _profile_panel(card, (CONTENT_X, 272, CONTENT_W, 736), (0, 0, 0, 112))
    # 参考图的顶栏由左侧暖棕渐变到右侧暗紫，成就条则是固定的棕色。
    for offset in range(CONTENT_W):
        color = tuple(round(a + (b - a) * offset / (CONTENT_W - 1))
                      for a, b in zip((81, 43, 29), (34, 21, 34)))
        draw.line((CONTENT_X + offset, 272, CONTENT_X + offset, 321), fill=color)
    _draw_profile_text(draw, (CONTENT_X + 15, 307), "最新动态", heading_font, (242, 239, 242))
    two_week_minutes = sum(int(game.get("playtime_2weeks") or 0) for game in games)
    two_week_text = _fmt_hours(two_week_minutes)
    right_label = f"{two_week_text}（过去 2 周）"
    _draw_profile_text(draw, (1390, 307), right_label, heading_font, (242, 239, 242), align="right")


def _draw_achievements(card, draw, ach: dict, header_x: int, footer_y: int) -> None:
    tiny_font = _profile_fonts(18, light=True)
    plus_font = _profile_fonts(24)
    draw.rectangle([header_x, footer_y, 1389, footer_y + 63], fill=(81, 45, 28))
    achieved, total = int(ach.get("achieved") or 0), int(ach.get("total") or 0)
    _draw_profile_text(draw, (header_x + 14, footer_y + 39), "成就进度", tiny_font, (239, 228, 219))
    if total:
        count_text = f"{achieved} / {total}"
    else:
        # 断网/隐私限制不代表真的没有成就，避免把失败误写成「暂无成就」。
        count_text = "暂无成就" if ach.get("status") == "ok" else "暂不可用"
    count_x = header_x + 95
    count_width = _draw_profile_text(draw, (count_x, footer_y + 39), count_text, tiny_font, (151, 131, 119))
    _profile_progress(card, count_x + count_width + 10, footer_y + 24, achieved, total)

    icon_bytes = ach.get("icon_bytes") or []
    icon_size, icon_gap = 48, 10
    max_icons = 5
    # 图标区始终从同一列起排，最右单独预留 +N 格子；只有一个成就时也不右移。
    icon_x = 1042
    shown = 0
    for image_bytes in icon_bytes[:max_icons]:
        try:
            icon = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
            icon = _cover_resize(icon, icon_size, icon_size).convert("RGBA")
            card.alpha_composite(icon, (icon_x, footer_y + 8))
            icon_x += icon_size + icon_gap
            shown += 1
        except Exception:
            continue
    # API 只下载前五个图标，剩余数量必须用已解锁总数计算，而非下载列表长度。
    remaining = max(0, achieved - shown)
    if remaining and shown:
        draw.rectangle([1332, footer_y + 8, 1381, footer_y + 55], fill=(18, 21, 22))
        _draw_profile_text(draw, (1357, footer_y + 41), f"+{remaining}", plus_font,
                           (246, 246, 246), max_width=46, align="center")


def _draw_game(card, draw, game: dict, row_y: int, header_bytes, achievements: dict) -> None:
    """一张动态卡由横幅、游戏时长、最后运行日期和成就区组成。"""
    game_font = _profile_fonts(28)
    stat_font = _profile_fonts(22, light=True)
    _profile_panel(card, (520, row_y, 880, 184), (0, 0, 0, 130))
    header_x, header_w = 530, 230
    _profile_cover(card, draw, header_bytes, header_x, row_y + 12, header_w, 86)
    detail_x = header_x + header_w + 20
    _draw_profile_text(draw, (detail_x, row_y + 38), game.get("name") or "未知游戏",
                       game_font, (247, 247, 247), max_width=610)
    hours = _fmt_hours(game.get("playtime_forever") or 0)
    hours_text = f"总时数 {hours}"
    last = game.get("rtime_last_played")
    last_text = f"最后运行日期： {_profile_last_played(last)}"
    for text, y in ((hours_text, row_y + 72), (last_text, row_y + 97)):
        _draw_profile_text(draw, (1390, y), text, stat_font, (143, 141, 141), align="right")
    _draw_achievements(card, draw, achievements, header_x, row_y + 110)


def _render_card(
    player: dict,
    game_stats,
    avatar_bytes,
    bg_bytes=None,
    icons=None,
    recent_icons=None,
    headers=None,
    avatar_frame_bytes=None,
    profile_achievements=None,
) -> bytes:
    """按 Steam 社区个人资料「最新动态」页面的截图构图绘制。

    这里刻意固定为 16:9 的 1920×1080：QQ 内缩放后仍能保留横幅、成就图标和
    背景人物。布局对应社区页的头像抬头、动态标题栏和三张游戏动态卡，不再混入
    自创的导航栏或侧边资料卡。
    """
    games = _profile_games((game_stats or {}).get("games") or [])
    card = _profile_canvas(bg_bytes)
    draw = ImageDraw.Draw(card)
    _draw_identity(card, draw, player, avatar_bytes)
    _draw_activity_header(card, draw, games)
    for index, game in enumerate(games):
        appid = game.get("appid")
        banner = (headers or {}).get(appid)
        achievements = (profile_achievements or {}).get(str(appid)) or {}
        _draw_game(card, draw, game, 350 + 210 * index, banner, achievements)

    # 以 2K（2560×1440）输出。布局仍保持参考图 16:9 比例，但 QQ 放大查看时
    # 头像、横幅和成就图标不会显得偏小；PNG 保证文字不会被有损压缩糊掉。
    output = card.convert("RGB").resize((2560, 1440), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    output.save(buf, format="PNG")
    return buf.getvalue()


async def _profile_headers(games: list[dict]) -> dict:
    """旧缓存没有 header_url 时，按应用编号生成横幅地址。"""
    jobs = [(g["appid"], g.get("header_url") or api._game_header_url(g["appid"])) for g in games]
    results = await asyncio.gather(*(api._download_image(url) for _, url in jobs))
    return {appid: image for (appid, _), image in zip(jobs, results) if image}


async def _load_badge_images(records: dict) -> dict:
    """只给绘图用的副本补图。诊断脚本可以直接传入未缓存的记录。"""
    achievements = {}
    for appid, item in records.items():
        achievements[appid] = dict(item)
        if "icon_bytes" in item:
            achievements[appid]["icon_bytes"] = list(item["icon_bytes"])
    jobs = [
        (appid, url)
        for appid, item in achievements.items()
        for url in item.get("icon_urls") or []
    ]
    images = await asyncio.gather(*(api._download_image(url) for _, url in jobs), return_exceptions=True)
    for (appid, _), image in zip(jobs, images):
        if image and not isinstance(image, BaseException):
            achievements[appid].setdefault("icon_bytes", []).append(image)
    for item in achievements.values():
        item["icon_count"] = len(item.get("icon_urls") or [])
    return achievements


async def _profile_badges(steamid: str, games: list[dict]) -> dict:
    try:
        records = await api._get_profile_game_achievements_cached(steamid, games)
        return await _load_badge_images(records)
    except Exception as exc:
        # 成就可能受隐私设置限制，仍可生成不带成就图标的资料页。
        if config._DEBUG:
            logger.debug(f"[steam] 查询资料卡单游戏成就失败：{type(exc).__name__}")
        return {}


async def _build_card(steamid: str) -> bytes:
    """查一个账号的信息，返回一张 PNG 图片的字节。"""
    player = await api._get_player_summary_cached(steamid)
    if not player:
        raise ValueError("没查到该 Steam 账号的信息（账号可能不存在，或 API 请求失败）。")

    # 游戏库和成就按各自缓存规则读取；过期才刷新，失败时可保留旧资料。
    try:
        game_stats = await api._get_game_stats(steamid)
    except Exception as exc:
        if config._DEBUG:
            logger.debug(f"[steam] 查游戏库/成就失败：{exc}")
        game_stats = {"games": None, "achievements": None}

    games = (game_stats or {}).get("games")

    # 头像
    avatar_bytes = None
    avatar_url = player.get("avatarfull") or ""
    if avatar_url:
        avatar_bytes = await api._download_image(avatar_url)

    # 优先读取 Steam 当前「已装备」的背景和头像框；这是资料页实际使用的社区物品。
    profile_items = await api._get_profile_equipped_cached(steamid)

    # 个人资料背景图：已装备物品接口优先，旧 HTML 提取仅作为兼容兜底。
    bg_bytes = None
    bg_url = profile_items.get("background_url") or await api._get_profile_background_cached(steamid)
    if bg_url:
        bg_bytes = await api._download_image(bg_url)

    profile_games = _profile_games(games)
    headers = await _profile_headers(profile_games) if profile_games else {}
    achievements = await _profile_badges(steamid, profile_games) if profile_games else {}
    return _render_card(
        player, game_stats, avatar_bytes, bg_bytes,
        headers=headers, profile_achievements=achievements,
    )


# 小卡片：进出游戏通知


def _render_notify_background(width: int, height: int) -> Image.Image:
    """绘制 Steam 好友通知的背景：左上略亮、右下略暗，加一枚被裁切的大 Steam 标志。"""
    # 图二不是纯色底：明暗变化非常克制，左上比右下只亮一小档，避免抢占文字。
    bg = Image.new("RGB", (width, height))
    pixels = bg.load()
    for y in range(height):
        for x in range(width):
            # 横向负责主要变暗，纵向只再压低少量亮度；数值控制在深灰蓝范围内。
            amount = int(13 * x / max(1, width - 1) + 8 * y / max(1, height - 1))
            pixels[x, y] = (34 - amount, 37 - amount, 45 - amount)

    # 在 4 倍图层上画完再缩小，圆环和连接臂在深色背景上仍能保持平滑边缘。
    scale = 4
    mark = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(mark)

    def point(x: float, y: float) -> tuple[int, int]:
        return round(x * scale), round(y * scale)

    # 这是一枚完整 Steam 标志的右上局部：主体圆心刻意放到画布右侧外，
    # 让最终看到的是大圆环、机械臂和左侧关节的一部分，而不是角落里的小水印。
    logo = (39, 45, 53, 112)
    main_center = point(366, 16)
    main_radius = 69 * scale
    joint_center = point(236, -8)
    joint_radius = 43 * scale

    # 先画粗机械臂，再叠圆形关节与主体圆环，接缝会自然落在圆内。
    draw.line([joint_center, point(315, 18)], fill=logo, width=26 * scale)
    draw.ellipse(
        [joint_center[0] - joint_radius, joint_center[1] - joint_radius,
         joint_center[0] + joint_radius, joint_center[1] + joint_radius],
        fill=logo,
    )
    draw.ellipse(
        [main_center[0] - main_radius, main_center[1] - main_radius,
         main_center[0] + main_radius, main_center[1] + main_radius],
        outline=logo,
        width=11 * scale,
    )

    # 关节和主体的内孔只擦除图标层，背景渐变会自然透出来。
    cutout = (0, 0, 0, 0)
    draw.ellipse(
        [joint_center[0] - 25 * scale, joint_center[1] - 25 * scale,
         joint_center[0] + 25 * scale, joint_center[1] + 25 * scale],
        fill=cutout,
    )
    draw.ellipse(
        [main_center[0] - 48 * scale, main_center[1] - 48 * scale,
         main_center[0] + 48 * scale, main_center[1] + 48 * scale],
        fill=cutout,
    )

    mark = mark.resize((width, height), Image.Resampling.LANCZOS)
    bg.paste(mark, (0, 0), mark)
    return bg


def _render_notify_card(avatar_bytes, nickname: str, status_text: str, game_text: str) -> bytes:
    """画一张「Steam 好友游戏通知」风格的小卡片。

    采用 Steam 好友动态通知的紧凑比例：头像 + 绿色竖线，右侧从上到下是
    昵称、状态和游戏名。这里的字号与目标通知卡保持一致，不沿用 /steaminfo
    大卡片的字号。
    """
    # 这套坐标以参考图二的原始 354*88 像素规格为准，不能再按旧 283*70 图整体放大。
    W, H = 354, 88
    AVATAR = 54
    avatar_x, avatar_y = 13, 16
    # 头像右边先留出 1px 深色缝，再画 3px 的 Steam 绿色竖线。
    # 该间隙是独立布局元素，不用头像边缘或绿色描边冒充。
    # 绿线与头像必须同高；直接复用 AVATAR，避免线条在底部多露出 1px。
    line_x, line_y, line_h = 68, 16, AVATAR
    text_x = 86
    # 昵称比下面两行稍大并使用粗体，保留清晰的第一层信息层级，但不做成大标题。
    name_font = _load_notify_font(15)
    status_font = _load_notify_font(14)
    game_font = _load_notify_font(13)
    card = _render_notify_background(W, H)
    draw = ImageDraw.Draw(card)

    # 头像：普通正方形（不圆角），尺寸和 P2 保持一致。
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            avatar = avatar.resize((AVATAR, AVATAR), Image.Resampling.LANCZOS)
            card.paste(avatar, (avatar_x, avatar_y))
        except Exception:
            draw.rectangle([avatar_x, avatar_y, avatar_x + AVATAR - 1, avatar_y + AVATAR - 1], fill=_CARD_PANEL)
    else:
        draw.rectangle([avatar_x, avatar_y, avatar_x + AVATAR - 1, avatar_y + AVATAR - 1], fill=_CARD_PANEL)

    # 绿色竖线：头像与线之间保留背景色的窄缝，线高约等于头像高度。
    draw.rectangle([line_x, line_y, line_x + 2, line_y + line_h - 1], fill=_NOTIFY_LINE_GREEN)

    # 文字（在竖线右侧）
    max_text_w = W - text_x - 14
    draw.text((text_x, 14), _fit_text(draw, nickname, name_font, max_text_w), font=name_font, fill=_NOTIFY_NAME)
    draw.text((text_x, 36), status_text, font=status_font, fill=_NOTIFY_STATUS_GRAY)
    draw.text((text_x, 55), _fit_text(draw, game_text, game_font, max_text_w), font=game_font, fill=_NOTIFY_GAME_GREEN)

    buf = io.BytesIO()
    card.save(buf, format="PNG")
    return buf.getvalue()
