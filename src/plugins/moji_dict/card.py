"""把 MOJi 查词结果画成适合 QQ 手机端查看的单词图片。

词条内容来自 MOJi 搜索接口；图片在本地绘制，不调用截图服务。

输入 Word 和最多两条例句，输出 PNG 字节；绘图只在本地进行，不访问 MOJi。
阅读顺序：_split_word 拆字段 → _measure_word 按像素换行 → render_word_card 创建画布并绘制。
坐标中 x 是横向位置，y 是当前书写高度；先测文本再建画布，避免长释义被裁切。
字体不可用时抛异常，由命令入口退回文字展示。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .client import Example, Word


WIDTH = 800
SIDE = 42
RED = "#e85b61"
INK = "#292b30"
MUTED = "#858990"

# 官方手机界面的日文词头是较厚的明朝体，读音和释义则是清晰的黑体。
# 分开选字体，避免把汉字、假名都画成同一种过细的字形。
FONT_PATHS = {
    "title": (
        "C:/Windows/Fonts/NotoSerifJP-VF.ttf",
        "C:/Windows/Fonts/yumindb.ttf",
        "C:/Windows/Fonts/NotoSerifSC-VF.ttf",
        "C:/Windows/Fonts/msmincho.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ),
    "reading": (
        "C:/Windows/Fonts/NotoSansJP-VF.ttf",
        "C:/Windows/Fonts/YuGothM.ttc",
        "C:/Windows/Fonts/meiryo.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ),
    "body": (
        "C:/Windows/Fonts/NotoSansSC-VF.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/NotoSansJP-VF.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf",
    ),
}


@lru_cache(maxsize=32)
def _font(size: int, role: str, weight: int) -> ImageFont.FreeTypeFont:
    """加载字体并设置字重；Noto 可变字体默认是极细字重，必须显式调整。"""
    for path in FONT_PATHS[role]:
        if Path(path).is_file():
            font = ImageFont.truetype(path, size)
            try:
                axes = font.get_variation_axes()
            except OSError:
                axes = []
            if axes:
                values = [
                    max(axis["minimum"], min(weight, axis["maximum"]))
                    if axis["name"] == b"Weight" else axis["default"]
                    for axis in axes
                ]
                font.set_variation_by_axes(values)
            return font
    raise RuntimeError("没有可用的中日文字体")


def _split_word(word: Word) -> tuple[str, str, str, str, str]:
    """搜索接口用竖线拼标题、用方括号标词性，在这里拆开。"""
    parts = [part.strip() for part in word.title.split("|")]
    headword = parts[0] or word.title
    reading = parts[1] if len(parts) > 1 else ""
    levels = " · ".join(part for part in parts[2:] if part)

    meaning = word.meaning.strip()
    part_of_speech = ""
    if meaning.startswith("[") and "]" in meaning:
        part_of_speech, meaning = meaning[1:].split("]", 1)
        meaning = meaning.strip()
    return headword, reading, levels, part_of_speech, meaning


# 参数 font：Pillow 字体对象，测量和绘制要使用同一份字体。
def _wrap(
    draw: ImageDraw.ImageDraw,
    value: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int,
) -> list[str]:
    """按实际像素宽度换行，避免长词或长释义溢出卡片。"""
    lines: list[str] = []
    for paragraph in value.splitlines() or [""]:
        line = ""
        for char in paragraph:
            candidate = line + char
            if line and draw.textlength(candidate, font=font) > max_width:
                lines.append(line)
                line = char
            else:
                line = candidate
        lines.append(line)

    if len(lines) <= max_lines:
        return lines
    lines = lines[:max_lines]
    last = lines[-1]
    while last and draw.textlength(last + "…", font=font) > max_width:
        last = last[:-1]
    lines[-1] = last + "…"
    return lines


@dataclass(frozen=True)
class _WordLayout:
    """记录换行结果。画布高度和绘图共用这些行，避免在绘制时重新分词。"""
    title: list[str]
    reading: list[str]
    levels: list[str]
    part_of_speech: str
    meaning: list[str]
    examples: list[tuple[list[str], list[str], int]]
    title_font: ImageFont.FreeTypeFont

    @property
    def height(self) -> int:
        examples = 112 + sum(row[2] + 16 for row in self.examples) if self.examples else 0
        return (
            66 + len(self.title) * 84 + len(self.reading) * 41 + (50 if self.levels else 0)
            + 50 + 48 + len(self.meaning) * 54 + 70 + examples
        )


def _measure_word(word: Word, examples: Sequence[Example]) -> _WordLayout:
    """用小画布测量文字，释义最多五行，例句最多两组。"""
    headword, reading, levels, part_of_speech, meaning = _split_word(word)
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    title_font = _font(66 if len(headword) <= 10 else 48, "title", 650)
    reading_font = _font(28, "reading", 550)
    meaning_font = _font(36, "body", 500)
    small_font = _font(23, "body", 450)
    example_jp_font = _font(28, "reading", 500)
    example_cn_font = _font(26, "body", 420)

    # 用 1×1 的临时画布测文字宽度，只做排版测量，不作为最终图片。
    content_width = WIDTH - SIDE * 4
    title_lines = _wrap(measure, headword, title_font, content_width, 2)
    reading_lines = _wrap(measure, reading, reading_font, content_width, 2) if reading else []
    meaning_lines = _wrap(measure, meaning or "暂无释义", meaning_font, content_width, 5)
    level_lines = _wrap(measure, levels, small_font, content_width, 1) if levels else []

    # 先测量例句需要的高度，再创建画布。每种语言最多两行，图片不会无限变长。
    example_rows: list[tuple[list[str], list[str], int]] = []
    for example in examples[:2]:
        japanese_lines = _wrap(measure, example.japanese, example_jp_font,
                               content_width - 44, 2)
        chinese_lines = _wrap(measure, example.chinese, example_cn_font,
                              content_width - 44, 2)
        row_height = 26 + len(japanese_lines) * 42 + 8 + len(chinese_lines) * 38 + 23
        example_rows.append((japanese_lines, chinese_lines, row_height))
    return _WordLayout(title_lines, reading_lines, level_lines, part_of_speech,
                       meaning_lines, example_rows, title_font)


def _draw_word(draw, layout: _WordLayout, x: int, y: int) -> int:
    """从词头画到释义，返回下一块可用的纵坐标。"""
    content_width = WIDTH - SIDE * 4
    title_font = layout.title_font
    reading_font = _font(28, "reading", 550)
    small_font = _font(23, "body", 450)
    section_font = _font(28, "body", 550)
    meaning_font = _font(36, "body", 500)
    for line in layout.title:
        draw.text((x, y), line, font=title_font, fill=INK)
        y += 84
    for line in layout.reading:
        draw.text((x, y), line, font=reading_font, fill=MUTED)
        y += 41
    if layout.levels:
        y += 9
        level_text = layout.levels[0]
        pill_width = min(content_width, int(draw.textlength(level_text, font=small_font)) + 34)
        draw.rounded_rectangle((x, y, x + pill_width, y + 39), radius=19,
                               fill="#fff0f0")
        draw.text((x + 17, y + 5), level_text, font=small_font, fill=RED)
        y += 41

    y += 38
    draw.line((x, y, WIDTH - x, y), fill="#eeeeef", width=2)
    y += 30
    draw.rounded_rectangle((x, y, x + 7, y + 34), radius=3, fill=RED)
    draw.text((x + 22, y - 1), "释义", font=section_font, fill=INK)
    y += 54
    if layout.part_of_speech:
        pos = f"[{layout.part_of_speech}]"
        draw.text((x, y), pos, font=small_font, fill=RED)
        y += 40
    for line in layout.meaning:
        draw.text((x, y), line, font=meaning_font, fill=INK)
        y += 54
    return y


def _draw_examples(draw, layout: _WordLayout, x: int, y: int) -> None:
    """按预先测量的行高画日语例句和中文翻译。"""
    section_font = _font(28, "body", 550)
    example_jp_font = _font(28, "reading", 500)
    example_cn_font = _font(26, "body", 420)
    y += 35
    draw.line((x, y, WIDTH - x, y), fill="#eeeeef", width=2)
    y += 26
    draw.rounded_rectangle((x, y, x + 7, y + 34), radius=3, fill=RED)
    draw.text((x + 22, y - 1), "例句", font=section_font, fill=INK)
    y += 45
    for japanese_lines, chinese_lines, row_height in layout.examples:
        draw.rounded_rectangle((x, y, WIDTH - x, y + row_height),
                               radius=16, fill="#f6f6f7")
        line_y = y + 18
        for line in japanese_lines:
            draw.text((x + 22, line_y), line, font=example_jp_font, fill=INK)
            line_y += 42
        line_y += 10
        for line in chinese_lines:
            draw.text((x + 22, line_y), line, font=example_cn_font, fill=MUTED)
            line_y += 38
        y += row_height + 16


def render_word_card(word: Word, *, examples: Sequence[Example] = ()) -> bytes:
    """画一张手机阅读尺寸的 PNG，并直接返回内存中的图片字节。"""
    layout = _measure_word(word, examples)
    brand_font = _font(32, "body", 650)
    small_font = _font(23, "body", 450)
    height = 110 + layout.height + 100

    image = Image.new("RGB", (WIDTH, height), "#f6f6f7")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, WIDTH, 12), fill=RED)
    draw.text((SIDE, 40), "MOJi 辞書", font=brand_font, fill=RED)
    draw.text((WIDTH - SIDE, 49), "日语单词", font=small_font, fill=MUTED, anchor="ra")

    top = 110
    bottom = top + layout.height
    draw.rounded_rectangle((SIDE + 2, top + 9, WIDTH - SIDE + 2, bottom + 9),
                           radius=26, fill="#e9e9ec")
    draw.rounded_rectangle((SIDE, top, WIDTH - SIDE, bottom),
                           radius=26, fill="white")
    x = SIDE * 2
    y = _draw_word(draw, layout, x, top + 55)
    if layout.examples:
        _draw_examples(draw, layout, x, y)

    draw.text((SIDE, bottom + 37), "词条数据来自 MOJi 辞書", font=small_font, fill=MUTED)
    draw.text((WIDTH - SIDE, bottom + 37), "mojidict.com", font=small_font,
              fill=MUTED, anchor="ra")
    # 写入内存缓冲区并返回 PNG 字节，由命令入口发送，无需临时文件。
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
