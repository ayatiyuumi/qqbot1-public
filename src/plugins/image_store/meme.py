"""image_store 的表情制作模块（/配字）。

用 Pillow 在图片上绘制文字，纯本地处理，不调 AI。

输入是原图片字节、文字和排版选项；输出是可直接作为 QQ 图片发送的 PNG 字节。
流程为缩小原图、估算字号、画透明文字图层、合并图层。这里不读取图库、不发送消息；
处理器用 run_blocking 在线程中执行绘图，避免长时间占用异步事件循环。
"""

import re
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from nonebot.log import logger


# 可调常量

# 默认字体大小（像素）
DEFAULT_FONT_SIZE = 48

# 最大字体大小（防止文字太大撑破图片）
MAX_FONT_SIZE = 120

# 最小字体大小
MIN_FONT_SIZE = 16

# 文字位置：top（顶部）、bottom（底部）、center（居中）
DEFAULT_POSITION = "bottom"

# 文字颜色（白色带黑色描边更通用）
DEFAULT_TEXT_COLOR = (255, 255, 255)  # 白色
DEFAULT_STROKE_COLOR = (0, 0, 0)  # 黑色描边
DEFAULT_STROKE_WIDTH = 3

# 文字最大字数（超过会截断）
MAX_TEXT_LENGTH = 30

# 图片最大尺寸（像素），超过会等比缩放
MAX_IMAGE_EDGE = 1200


# 字体查找

# Windows 系统自带的中文字体候选列表（按优先级）
_CANDIDATE_FONTS = [
    "C:/Windows/Fonts/msyh.ttc",       # 微软雅黑
    "C:/Windows/Fonts/msyhbd.ttc",     # 微软雅黑 Bold
    "C:/Windows/Fonts/simhei.ttf",     # 黑体
    "C:/Windows/Fonts/simsun.ttc",     # 宋体
    "C:/Windows/Fonts/simkai.ttf",     # 楷体
    "C:/Windows/Fonts/STKAITI.TTF",    # 华文楷体
    "C:/Windows/Fonts/Deng.ttf",       # 等线
    "C:/Windows/Fonts/Dengb.ttf",      # 等线 Bold
    # macOS / Linux 候选
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]

# 缓存的字体对象
_font_cache: ImageFont.FreeTypeFont | None = None
_font_cache_size: int = 0


def _get_font(size: int = DEFAULT_FONT_SIZE) -> ImageFont.FreeTypeFont:
    """获取中文字体（带缓存）。找不到中文字体就用 Pillow 默认字体。"""
    global _font_cache, _font_cache_size

    if _font_cache is not None and _font_cache_size == size:
        return _font_cache

    from pathlib import Path

    for font_path in _CANDIDATE_FONTS:
        if Path(font_path).exists():
            try:
                font = ImageFont.truetype(font_path, size)
                _font_cache = font
                _font_cache_size = size
                return font
            except Exception:
                continue

    # 所有中文字体都找不到时，用 Pillow 默认字体（不支持中文，但至少不会崩）
    logger.warning("[image-store] 未找到中文字体，配字可能无法显示中文")
    try:
        font = ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    _font_cache = font
    _font_cache_size = size
    return font


# 主函数：在图片上添加文字

def parse_options(text: str) -> tuple[str, str, int, tuple[int, int, int]]:
    """只提取独立选项。保留 keep-top、test-s30 等文字中的连字符和换行。"""
    position, font_size, text_color = DEFAULT_POSITION, DEFAULT_FONT_SIZE, DEFAULT_TEXT_COLOR
    lines = []
    for line in text.splitlines():
        words = []
        for word in line.split():
            if word in ("-top", "-bottom", "-center"):
                position = word[1:]
            elif word in ("-黑", "-白"):
                text_color = (0, 0, 0) if word == "-黑" else (255, 255, 255)
            elif re.fullmatch(r"-s\d+", word):
                digits = word[2:].lstrip("0") or "0"
                size = int(digits) if len(digits) <= 3 else MAX_FONT_SIZE
                font_size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, size))
            else:
                words.append(word)
        if words:
            lines.append(" ".join(words))
    return "\n".join(lines), position, font_size, text_color


def add_text_to_image(
    image_bytes: bytes,
    text: str,
    position: str = DEFAULT_POSITION,
    font_size: int = DEFAULT_FONT_SIZE,
    text_color: tuple = DEFAULT_TEXT_COLOR,
    stroke_color: tuple = DEFAULT_STROKE_COLOR,
    stroke_width: int = DEFAULT_STROKE_WIDTH,
) -> bytes:
    """在图片上添加文字，返回处理后的图片字节（PNG 格式）。

    参数：
    - image_bytes: 原始图片字节
    - text: 要添加的文字（最多 MAX_TEXT_LENGTH 字）
    - position: 文字位置，可选 "top"、"bottom"、"center"
    - font_size: 字体大小（会自动调整以适配图片宽度）
    - text_color: 文字颜色 RGB 元组
    - stroke_color: 描边颜色 RGB 元组
    - stroke_width: 描边宽度（像素）

    返回：PNG 格式的图片字节
    """
    # 打开图片
    img = Image.open(BytesIO(image_bytes))

    # 如果图片太大，等比缩放
    w, h = img.size
    if max(w, h) > MAX_IMAGE_EDGE:
        ratio = MAX_IMAGE_EDGE / max(w, h)
        img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.LANCZOS)
        w, h = img.size

    # 转 RGBA（支持透明通道和描边）
    if img.mode != "RGBA":
        img = img.convert("RGBA")

    # 截断过长的文字
    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH] + "…"

    # 自动调整字体大小以适应图片宽度
    actual_font_size = _fit_font_size(text, w, font_size)
    font = _get_font(actual_font_size)

    # 创建文字图层
    text_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(text_layer)

    # 计算文字位置
    text_bbox = draw.textbbox((0, 0), text, font=font)
    text_w = text_bbox[2] - text_bbox[0]
    text_h = text_bbox[3] - text_bbox[1]

    padding = 20  # 文字离边缘的距离
    x = (w - text_w) // 2

    if position == "top":
        y = padding
    elif position == "center":
        y = (h - text_h) // 2
    else:  # bottom
        y = h - text_h - padding

    # 绘制文字（带描边）
    draw.text(
        (x, y),
        text,
        font=font,
        fill=text_color,
        stroke_width=stroke_width,
        stroke_fill=stroke_color,
    )

    # 合并图层
    result = Image.alpha_composite(img, text_layer)

    # 输出为 PNG
    buf = BytesIO()
    result.save(buf, format="PNG")
    return buf.getvalue()


def _fit_font_size(text: str, image_width: int, base_size: int) -> int:
    """自动调整字体大小，使文字不超出图片宽度。

    返回调整后的字体大小（限制在 MIN_FONT_SIZE ~ MAX_FONT_SIZE 之间）。
    """
    # 估算：每个中文字符约占 font_size 像素宽
    # 实际会略宽，所以留 10% 余量
    char_width = base_size
    estimated_width = len(text) * char_width * 1.1

    if estimated_width <= image_width - 40:  # 40 = 两边 padding
        return min(base_size, MAX_FONT_SIZE)

    # 需要缩小：按比例计算
    available_width = image_width - 40
    ratio = available_width / estimated_width
    new_size = int(base_size * ratio)
    return max(MIN_FONT_SIZE, min(new_size, MAX_FONT_SIZE))
