"""本地绘制 QQ 题卡。只画题干和选项，发图不可用时给出等价的纯文字。"""

from io import BytesIO

from PIL import Image, ImageDraw

from src.bot_core.help_image import _fonts, _wrap, _write

from .questions import LETTERS, Question

SECONDS = 20
WIDTH = 900
INK = "#18233E"
PURPLE = "#5941C6"
GOLD = "#FFE184"


def question_text(q: Question, number: int, total: int, demo: bool) -> str:
    tag = "试玩 · 全部虚构" if demo else "猜群友"
    choices = [f"{LETTERS[i]}. {text}" for i, text in enumerate(q.options)]
    limit = "仅限提供过题材的群友，" if q.mode == "记忆挑战" else ""
    return "\n".join([f"【{tag} · {q.mode} · {number}/{total}】", q.prompt, *choices,
                      f"{limit}{SECONDS} 秒内直接发 {' / '.join(LETTERS[:len(q.options)])}，每人一次。"])


def render_card(q: Question, number: int, total: int, demo: bool) -> bytes:
    fonts = _fonts()
    font = fonts["body"].font_variant(size=34)
    headline = fonts["title"].font_variant(size=42)
    bold = fonts["heading"].font_variant(size=32)
    small = fonts["body"].font_variant(size=26)
    fonts["emoji"] = fonts.get("emoji", font).font_variant(size=34)

    # 题目和选项可以换行，先量好高度再建画布。图片上不画答案或发言人元数据。
    title = [row for part in q.prompt.splitlines() for row in _wrap(part, headline, WIDTH - 108, fonts["emoji"])]
    rows = [_wrap(choice, font, WIDTH - 218, fonts["emoji"]) for choice in q.options]
    heights = [54 + len(lines) * 46 for lines in rows]
    top = 194 + 60 * len(title)
    height = top + sum(heights) + len(rows) * 14 + 94
    image = Image.new("RGB", (WIDTH, height), "#F4F3FC")
    draw = ImageDraw.Draw(image)

    # 用两个交错的聊天气泡标记游戏，右边同时给出题号和进度。
    draw.rectangle((0, 0, WIDTH, 140), PURPLE)
    draw.ellipse((590, -235, 1090, 265), "#624ACD")
    draw.rectangle((0, 141, WIDTH, height), "#F4F3FC")
    draw.rounded_rectangle((58, 49, 117, 91), radius=15, fill="#B9A6FF")
    draw.polygon([(102, 89), (113, 100), (113, 82)], fill="#B9A6FF")
    draw.rounded_rectangle((43, 35, 103, 79), radius=15, fill=GOLD)
    draw.polygon([(49, 69), (49, 89), (64, 75)], fill=GOLD)
    for x in (60, 73, 86):
        draw.ellipse((x - 3, 54, x + 3, 60), fill=INK)
    draw.text((137, 63), "猜群友", font=headline, fill="white", anchor="lm")
    draw.text((290, 64), q.mode, font=bold, fill="#E3DCFF", anchor="lm")
    if demo:
        draw.rounded_rectangle((463, 38, 661, 87), radius=24, fill=GOLD)
        draw.text((562, 62), "试玩 · 均为虚构", font=fonts["body"], fill=INK, anchor="mm")
    draw.text((851, 62), f"{number:02} / {total:02}", font=bold, fill="white", anchor="rm")
    segment = (WIDTH - 94 + 8) / total
    for i in range(total):
        x = 47 + i * segment
        draw.rounded_rectangle((x, 112, x + segment - 8, 118), radius=3, fill=GOLD if i < number else "#9180DF")

    for i, line in enumerate(title):
        _write(draw, (51, 176 + 60 * i), line, headline, INK, fonts)

    y = top
    for i, (lines, h) in enumerate(zip(rows, heights)):
        draw.rounded_rectangle((40, y, WIDTH - 40, y + h), radius=24, fill="white", outline="#E0DDEF", width=2)
        cy = y + h // 2
        draw.rounded_rectangle((65, cy - 27, 119, cy + 27), radius=16, fill="#EEEAFE")
        draw.text((92, cy), LETTERS[i], font=bold, fill=PURPLE, anchor="mm")
        for j, line in enumerate(lines):
            _write(draw, (146, y + 33 + 46 * j), line, font, INK, fonts)
        y += h + 14

    cy = y + 33
    draw.ellipse((52, cy - 16, 84, cy + 16), outline=PURPLE, width=3)
    draw.line([(68, cy - 10), (68, cy), (76, cy + 5)], fill=PURPLE, width=3)
    draw.text((100, cy), f"{SECONDS} 秒", font=bold, fill=PURPLE, anchor="lm")
    letters = " / ".join(LETTERS[:len(rows)])
    limit = "仅限题材提供者    ·    " if q.mode == "记忆挑战" else ""
    draw.text((848, cy), f"{limit}直接发 {letters}    ·    每人一次", font=small, fill="#514F70", anchor="rm")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
