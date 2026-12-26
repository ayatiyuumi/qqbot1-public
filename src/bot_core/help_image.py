"""把已完成权限筛选的帮助文字排成分页图片。

这里仅负责本地绘图，不读权限、模型或机器人配置，不启动浏览器，也不请求网络。
每页同时保留原文字，发送图片失败时可以只回退该页，已经发送的内容不必重发。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from io import BytesIO
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .help_menu import HelpMenu


@dataclass(frozen=True)
class HelpImagePage:
    # image 是已经编码好的 PNG 字节，可直接构造 OneBot 图片段，不需要留下临时图片路径。
    image: bytes
    # text 是这一页对应的标准原文片段；所有页拼接必须还原调用者传入的完整菜单。
    text: str
    # 表格超长单元格续页时，回退当前片段的可读文字，而不是发送空串。
    fallback_text: str = ""


@dataclass(frozen=True)
class _Row:
    # text 是换行后实际画出的内容；raw 关联未经视觉排版的原文，用于分页后保留文字。
    text: str
    raw: str
    # kind 决定标题/正文等视觉样式，height 是排版时为这一行预算的像素高度。
    kind: str
    height: int


# 优先读取显式字体路径，再寻找本机普惠体、Noto/微软雅黑及其它平台的后备字体。
# 标题/小节与正文分别选择字重；emoji 单独选择字体，以免中文字体没有对应字形。
# 只有字体文件被读取，不下载字体；完全找不到可用字体时抛错，让调用方发送标准文字。
def _fonts() -> dict[str, ImageFont.FreeTypeFont]:
    """优先选用普惠体，按标题/正文搭配字重；缺字体时让发送器回退文字。"""
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    user_fonts = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Microsoft/Windows/Fonts"
    candidates = [
        os.environ.get("HELP_MENU_FONT", ""),
        str(user_fonts / "AlibabaPuHuiTi-3-55-Regular.otf"),
        str(windows_fonts / "AlibabaPuHuiTi-3-55-Regular.otf"),
        str(windows_fonts / "NotoSansSC-VF.ttf"),
        str(windows_fonts / "msyh.ttc"),
        str(windows_fonts / "simhei.ttf"),
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    font_path = next((Path(path) for path in candidates if path and Path(path).is_file()), None)
    if font_path is None:
        raise RuntimeError("未找到中文字体，可通过 HELP_MENU_FONT 指定字体文件")
    # 优先匹配同一家族的粗体，避免自定义正文后标题仍使用另一种字体。
    bold_names = {
        "AlibabaPuHuiTi-3-55-Regular.otf": "AlibabaPuHuiTi-3-85-Bold.otf",
        "msyh.ttc": "msyhbd.ttc",
        "NotoSansCJK-Regular.ttc": "NotoSansCJK-Bold.ttc",
    }
    bold_candidates = (os.environ.get("HELP_MENU_FONT_BOLD", ""),
                       str(font_path.with_name(bold_names.get(font_path.name, font_path.name))))
    bold_path = next((Path(path) for path in bold_candidates if path and Path(path).is_file()), font_path)

    # 静态字体直接返回；可变字体枚举轴，只调整 Weight 并保留其它轴的默认值。
    # weight 限制在字体声明的范围中；size 是像素字号，不能用同一字号假设各字体字形等高。
    def load(path: Path, size: int, weight: int = 400) -> ImageFont.FreeTypeFont:
        font = ImageFont.truetype(str(path), size)
        try:
            axes = font.get_variation_axes()
        except OSError:
            return font
        # Noto Sans 的可变字体默认可能是 Thin；明确选常规/粗体，避免字太细。
        values = [max(axis["minimum"], min(axis["maximum"], weight))
                  if axis["name"] == b"Weight" else axis["default"] for axis in axes]
        font.set_variation_by_axes(values)
        return font

    fonts = {
        "title": load(bold_path, 44, 700),
        "heading": load(bold_path, 29, 650),
        "command": load(font_path, 25),
        "body": load(font_path, 24),
        "note": load(font_path, 22),
        "label": load(font_path, 21),
        "table": load(font_path, 23),
        "small": load(font_path, 20),
    }
    # 微软雅黑缺少部分 emoji；有系统 emoji 字体时单独绘制实际参数示例。
    emoji_path = windows_fonts / "seguiemj.ttf"
    if emoji_path.is_file():
        fonts["emoji"] = ImageFont.truetype(str(emoji_path), 26)
    return fonts


# 参数 font：Pillow 字体对象，测量和绘制要使用同一份字体。
def _text_runs(text: str, font, emoji_font=None) -> list[tuple[str, ImageFont.FreeTypeFont]]:
    """把需要 emoji 字体的字符分成小段，其余文字仍使用正常中文字体。"""
    runs = []
    current = ""
    current_font = font
    for char in text:
        chosen = emoji_font if emoji_font and 0x1F300 <= ord(char) <= 0x1FAFF else font
        if chosen is not current_font and current:
            runs.append((current, current_font))
            current = ""
        current += char
        current_font = chosen
    if current:
        runs.append((current, current_font))
    return runs


# 测量实际字形的前进宽度，单位为像素；emoji 分段后累加各自字体宽度。
# 换行与绘制都采用相同的分段规则，避免测量字体与显示字体不同造成越界。
def _text_width(text: str, font, emoji_font=None) -> float:
    if not emoji_font or not any(0x1F300 <= ord(char) <= 0x1FAFF for char in text):
        return font.getlength(text)
    return sum(run_font.getlength(run) for run, run_font in _text_runs(text, font, emoji_font))


def _word_start(text: str, punctuation: str) -> int:
    """找行末英文单词或路径的开头。"""
    start = len(text)
    while start:
        char = text[start - 1]
        if not char.isascii() or not (char.isalnum() or char in punctuation):
            break
        start -= 1
    return start


def _wrap_position(line: str, char: str) -> int:
    """保留成对括号，尽量把句末标点留在上一字旁边，短英文单词整词换行。"""
    bracket = line.rfind("[")
    if bracket > 0 and bracket > line.rfind("]"):
        return bracket
    end = len(line)
    halfway = max(1, end // 2)
    if char in "，。、；：！？）》】" and end > 1:
        start = _word_start(line, "_-/.")
        return start if halfway <= start < end - 1 else end - 1
    if char.isascii() and char.isalnum() and line[-1].isascii() and line[-1].isalnum():
        space = line.rfind(" ")
        if space >= halfway:
            return space + 1
        start = _word_start(line, "_-/")
        if start >= halfway:
            return start
    return end


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int, emoji_font=None) -> list[str]:
    """按实际像素宽度换行，保留全部字符。单个字已超宽时也要推进一字。"""
    lines = []
    current = ""
    for char in text:
        if current and _text_width(current + char, font, emoji_font) > width:
            cut = _wrap_position(current, char)
            if cut < len(current) and _text_width(current[cut:] + char, font, emoji_font) > width:
                cut = len(current)
            lines.append(current[:cut])
            current = current[cut:]
        current += char
    if current or not lines:
        lines.append(current)
    return lines


# raw 保存这一视觉行对应的原文字，text 保存展示用文字；两者不同是为了恢复换行和空行。
# 标题、命令和说明用不同字号/行高，分页按实际高度累加，而不是固定每页条数。
def _rows(text: str, fonts: dict, width: int) -> list[_Row]:
    """给标题、命令和说明分配字号；raw 始终保留全部原文字。"""
    rows = []
    after_blank = False
    for index, raw_line in enumerate(text.splitlines(keepends=True)):
        line = raw_line.rstrip("\r\n")
        ending = raw_line[len(line):]
        if index == 0 and line.startswith("【") and line.endswith("】"):
            rows.append(_Row("", raw_line, "hidden", 0))
            continue
        if not line:
            rows.append(_Row("", raw_line, "gap", 16))
            after_blank = True
            continue
        if after_blank and (line.endswith("）") or line == "自动功能、后台服务与网页入口") and "：" not in line:
            kind = "heading"
        elif line.startswith(("说明：", "- 别名：")):
            kind = "note"
        elif line.startswith("- /"):
            kind = "command"
        else:
            kind = "body"
        height = {"heading": 49, "note": 33, "command": 39, "body": 38}[kind]
        wrapped = _wrap(line, fonts[kind], width, fonts.get("emoji"))
        for part_index, part in enumerate(wrapped):
            # 原文只加一次换行；拼接所有页的 text 可恢复完整原文。
            raw_part = part + (ending if part_index == len(wrapped) - 1 else "")
            rows.append(_Row(part, raw_part, kind, height))
        after_blank = False
    return rows or [_Row("暂无内容", text, "body", 38)]


# budget 是扣除页眉/页脚后的内容高度；超过预算先换页，再加入当前行。
# 小节标题尽量与首行同行页，避免出现一页只有标题、下一页才开始介绍的断裂。
def _paginate(rows: list[_Row], budget: int) -> list[list[_Row]]:
    """按高度分页，并让小节标题尽量与其后的第一行一起出现在同一页。"""
    pages = []
    current = []
    height = 0
    for index, row in enumerate(rows):
        required = row.height
        if row.kind == "heading" and index + 1 < len(rows):
            required += rows[index + 1].height
        if height and height + required > budget:
            pages.append(current)
            current = []
            height = 0
        current.append(row)
        height += row.height
    if current:
        pages.append(current)
    return pages


# 输入 text 应已完成权限筛选；menu 有值时走结构化卡片，没有时保留通用文字排版。
# 函数同步执行 Pillow 绘制，调用方通过 asyncio.to_thread 移到线程，避免阻塞 QQ 消息循环。
# 返回每页 PNG 字节和对应文字，不负责 QQ 发送；发送失败时使用页面的回退内容。
def render_help_images(text: str, *, title: str = "命令帮助", width: int = 1080,
                       max_height: int = 1800, menu: HelpMenu | None = None) -> list[HelpImagePage]:
    """返回 PNG 图片及对应原文；每页有页码，长菜单不会变成一张超长图。"""
    if width < 640 or max_height < 600:
        raise ValueError("菜单图片宽度至少 640，高度至少 600")
    if menu is not None:
        return _render_cards(menu, width, max_height)
    fonts = _fonts()
    padding = 64
    header = 198
    footer = 92
    pages = _paginate(_rows(text, fonts, width - padding * 2), max_height - header - footer)
    result = []
    colors = {"heading": "#174B6A", "command": "#173A53", "body": "#354A5A", "note": "#697B88"}
    for index, rows in enumerate(pages, start=1):
        height = max(450, header + sum(row.height for row in rows) + footer)
        canvas = Image.new("RGB", (width, height), "#EDF3F8")
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((32, 25, width - 32, 159), radius=20, fill="#173A53")
        draw.rounded_rectangle((48, 47, 54, 135), radius=3, fill="#77D7CB")
        draw.text((72, 41), "QQ BOT  /  HELP CENTER", font=fonts["label"], fill="#A9CBD8", anchor="lt")
        draw.text((72, 79), title, font=fonts["title"], fill="#FFFFFF", anchor="lt")
        draw.rounded_rectangle((32, 176, width - 32, height - 67), radius=18, fill="#FFFFFF")
        y = header
        for row in rows:
            if row.kind not in {"gap", "hidden"}:
                if row.kind == "heading":
                    draw.rounded_rectangle((padding - 12, y, width - padding + 12, y + row.height - 5),
                                           radius=8, fill="#E7F3F5")
                x = padding
                for run, font in _text_runs(row.text, fonts[row.kind], fonts.get("emoji")):
                    draw.text((x, y + 6), run, font=font, fill=colors[row.kind], anchor="lt", embedded_color=True)
                    x += font.getlength(run)
            y += row.height
        draw.text((40, height - 43), "文字版：在菜单命令末尾加「文字」，方便复制。",
                  font=fonts["label"], fill="#697B88", anchor="lt")
        count = f"{index:02d} / {len(pages):02d}"
        draw.text((width - 40, height - 43), count, font=fonts["label"], fill="#174B6A", anchor="rt")
        output = BytesIO()
        canvas.save(output, format="PNG")
        result.append(HelpImagePage(output.getvalue(), "".join(row.raw for row in rows)))
    return result


# 下半部分负责结构化菜单。分类目录、帮助卡片和表格共用颜色与分页规则，
# 只接收已经筛选好的公开数据，不在绘图时重新读取权限。
@dataclass(frozen=True)
class _CardRow:
    kind: str
    cells: tuple[tuple[str, ...], ...]
    height: int
    raw: str = ""
    fallback: str = ""


@dataclass(frozen=True)
class _CardBlock:
    title: str
    subtitle: str
    navigation: str
    color: str
    rows: tuple[_CardRow, ...]
    raw_title: str = ""
    continued: bool = False

    # 只合并这个片段真正承载的原文；续页重复画的标题、表头不能再计入原文字。
    @property
    def text(self) -> str:
        return self.raw_title + "".join(row.raw for row in self.rows)


# xy 是文字起点坐标；逐段使用中文/emoji 字体绘制，再按真实宽度推进 x。
# anchor='lt' 以可见字形左上方为基准，与背景定位和垂直居中计算保持一致。
def _write(draw, xy, text, font, color, fonts):
    """所有样式共用中文与 emoji 的绘制逻辑。"""
    x, y = xy
    for run, run_font in _text_runs(text, font, fonts.get("emoji")):
        draw.text((x, y), run, font=run_font, fill=color, anchor="lt", embedded_color=True)
        x += run_font.getlength(run)


# 把单元格文字按像素内宽换行并返回不可变 tuple；最小宽度为 1，避免无有效排版区域。
def _cell(text, font, width, fonts):
    return tuple(_wrap(text, font, max(1, width), fonts.get("emoji")))


def _paragraph_rows(text, raw, width, fonts, *, kind="note"):
    """说明逐行分割；一段很长的说明也能继续分页。"""
    lines = _cell(text, fonts["label"], width, fonts)
    start = raw.find(text)
    prefix, suffix = (raw[:start], raw[start + len(text):]) if start >= 0 else ("", "")
    return [_CardRow(kind, ((line,),), 32,
                     (prefix if index == 0 else "") + line + (suffix if index == len(lines) - 1 else ""))
            for index, line in enumerate(lines)]


# 指令列和用途列各取 40%，余下宽度给权限列；最后一列取差值，避免整数取整使总宽度漂移。
def _table_widths(inner_width):
    first = int(inner_width * 0.40)
    second = int(inner_width * 0.40)
    return first, second, inner_width - first - second


# 行距和上下留白必须与对应绘图函数一致，整行和续页共用同一计算。
_ROW_SPACING = {"plugins": (33, 30), "table": (32, 24), "navigation": (29, 20)}


def _row_height(kind: str, cells) -> int:
    step, padding = _ROW_SPACING[kind]
    return max(len(cell) for cell in cells) * step + padding


def _overview_block(group, inner, fonts, *, last: bool) -> _CardBlock:
    """概览把分类导航放在卡片底部。"""
    category = group.category
    rows = _paragraph_rows(group.summary + "。", group.summary + "。", inner, fonts)
    # 导航放在卡片底部；文字也按标题、概览、导航的顺序保存。
    navigation = _cell(group.navigation, fonts["label"], inner - 24, fonts)
    raw_nav = "\n查看详情：" + group.navigation
    if not last:
        raw_nav += "\n\n"
    rows.append(_CardRow("navigation", (navigation,), _row_height("navigation", (navigation,)), raw_nav))
    return _CardBlock(category.title, category.description, "", category.color,
                      tuple(rows), category.title + "：")


def _index_block(group, inner, fonts, last_section) -> _CardBlock:
    """分类页一行排两个插件，原文仍按阅读顺序串接。"""
    category = group.category
    rows = []
    tile_width = (inner - 20) // 2 - 28
    for index in range(0, len(group.sections), 2):
        cells = []
        raw = ""
        for section in group.sections[index:index + 2]:
            title_lines = _cell(section.title, fonts["body"], tile_width, fonts)
            nav_lines = _cell(section.navigation, fonts["label"], tile_width, fonts)
            cells.append((*title_lines, *nav_lines))
            raw += section.text + ("\n\n" if section is not last_section else "")
        height = _row_height("plugins", cells)
        rows.append(_CardRow("plugins", tuple(cells), height, raw))
    return _CardBlock(category.title, category.description, group.navigation,
                      category.color, tuple(rows))


def _command_rows(command, columns, inner, fonts) -> list[_CardRow]:
    rows = []
    for syntax, description in command.forms:
        cells = tuple(_cell(value, fonts["small"] if index == 2 else fonts["table"],
                            columns[index] - 24, fonts)
                      for index, value in enumerate((syntax, description, command.permission)))
        rows.append(_CardRow("table", cells, _row_height("table", cells),
                             f"- {syntax}：{description}\n"))
    if command.aliases:
        rows.extend(_paragraph_rows(command.aliases, f"- {command.aliases}\n", inner - 24, fonts))
    if command.permission_text:
        # 图片已在权限列显示，文字回退仍保留这条授权条件。
        rows.append(_CardRow("hidden", (), 0, command.permission_text + "\n"))
    return rows


def _detail_block(section, category, inner, fonts, *, last: bool) -> _CardBlock:
    """详情表格同时保留命令、权限、事件和备注。"""
    columns = _table_widths(inner)
    rows = []
    if section.commands:
        rows.append(_CardRow("table_header", (("指令与参数",), ("用途与范围",), ("使用权限",)), 48))
    for command in section.commands:
        rows.extend(_command_rows(command, columns, inner, fonts))
    if section.events:
        label = "自动功能、后台服务与网页入口"
        rows.append(_CardRow("section_label", ((label,),), 44, label + "\n"))
        for event in section.events:
            rows.extend(_paragraph_rows(event, f"- {event}\n", inner - 24, fonts, kind="event"))
    for note in section.notes:
        rows.extend(_paragraph_rows("说明：" + note, "说明：" + note + "\n", inner - 24, fonts))
    if rows:
        # 完整原文只在最后一行去掉末尾换行；各插件之间仍保留空行。
        for last_raw_index in range(len(rows) - 1, -1, -1):
            if rows[last_raw_index].raw:
                raw = rows[last_raw_index].raw.removesuffix("\n")
                if not last:
                    raw += "\n\n"
                rows[last_raw_index] = replace(rows[last_raw_index], raw=raw)
                break
    return _CardBlock(section.title, f"{category.title} · {section.name}",
                      section.navigation, category.color, tuple(rows),
                      f"{section.title}（{section.name}）" + ("\n" if rows else ""))


# 目录/分类导航使用摘要，详情模式展开各参数；分组都来自同一个已过滤的 HelpMenu。
# 每行同时保留展示单元格和 raw 原文；分页重复装饰只用于绘制，不可复制到 raw 中。
def _card_blocks(menu, width, fonts):
    """分类页折叠完整用法，插件卡片展开表格；文字版始终保留完整用法。"""
    blocks = []
    inner = width - 48
    all_sections = [section for group in menu.groups for section in group.sections]
    last_section = all_sections[-1] if all_sections else None
    for group_index, group in enumerate(menu.groups):
        if menu.layout == "overview":
            blocks.append(_overview_block(group, inner, fonts, last=group_index == len(menu.groups) - 1))
        elif menu.layout in {"index", "category"}:
            blocks.append(_index_block(group, inner, fonts, last_section))
        else:
            for section in group.sections:
                blocks.append(_detail_block(section, group.category, inner, fonts, last=section is last_section))
    return blocks


# 分别测量主标题、副标题和导航，计算所需高度；返回的换行结果也供绘制使用，避免重复测量不一致。
def _card_header(block, width, fonts):
    title = block.title + (" · 续页" if block.continued else "")
    titles = _cell(title, fonts["heading"], width - 66, fonts)
    subtitles = _cell(block.subtitle, fonts["label"], width - 48, fonts)
    navigation = _cell(block.navigation, fonts["label"], width - 48, fonts) if block.navigation else ()
    height = 28 + len(titles) * 38 + len(subtitles) * 29 + len(navigation) * 29 + 18
    return height, titles, subtitles, navigation


def _split_row(row: _CardRow, available: int) -> tuple[_CardRow, _CardRow | None]:
    """超长行的各列同时分段。原文只记一次，图片失败时仅回退当前可见片段。"""
    step, padding = _ROW_SPACING[row.kind]
    count = (available - padding) // step
    if count < 1:
        raise ValueError("菜单图片高度不足以容纳一行内容")

    def fragment(cells, raw):
        height = _row_height(row.kind, cells)
        fallback = " | ".join("".join(cell) for cell in cells if cell) + "\n"
        return replace(row, cells=cells, raw=raw, height=height, fallback=fallback)

    visible = tuple(cell[:count] for cell in row.cells)
    rest = tuple(cell[count:] for cell in row.cells)
    return fragment(visible, row.raw), fragment(rest, "") if any(rest) else None


def _take_rows(rows: deque[_CardRow], available: int, header: _CardRow | None) -> tuple[_CardRow, ...]:
    """优先整行放置，续页只在表格内容前重复表头。"""
    chosen = []
    if header and rows[0].kind == "table":
        chosen.append(replace(header, raw=""))
        available -= header.height
    while rows:
        row = rows[0]
        if row.height <= available:
            chosen.append(rows.popleft())
            available -= row.height
            continue
        if chosen and chosen[-1].kind != "table_header":
            break
        if row.kind not in _ROW_SPACING:
            raise ValueError("菜单图片高度不足以容纳一行内容")
        piece, rest = _split_row(rows.popleft(), available)
        chosen.append(piece)
        if rest is not None:
            rows.appendleft(rest)
        break
    return tuple(chosen)


def _split_card(block, width, budget, fonts):
    """重复标题与表头只用于显示，拼接各页原文时不会重复。"""
    rows = deque(block.rows)
    fragments = []
    table_header = next((row for row in rows if row.kind == "table_header"), None)
    while rows:
        continued = bool(fragments)
        current = replace(block, continued=continued, raw_title="" if continued else block.raw_title)
        available = budget - _card_header(current, width, fonts)[0] - 20
        if available < 56:
            raise ValueError("菜单图片高度不足以容纳卡片标题与内容")
        chosen = _take_rows(rows, available, table_header if continued else None)
        fragments.append(replace(current, rows=chosen))
    return fragments or [block]


def _draw_plugin_tiles(draw, row, x, cursor, width, color, fonts):
    inner = width - 48
    tile_width = (inner - 20) // 2
    for index, cell in enumerate(row.cells):
        left = x + 24 + index * (tile_width + 20)
        draw.rounded_rectangle((left, cursor, left + tile_width, cursor + row.height - 10),
                               radius=12, fill="#F5F7FC")
        line_y = cursor + 12
        for line in cell:
            is_nav = line.startswith("/")
            _write(draw, (left + 14, line_y), line, fonts["label"] if is_nav else fonts["body"],
                   color if is_nav else "#394B64", fonts)
            line_y += _ROW_SPACING["plugins"][0]


def _draw_table_row(draw, row, row_index, x, cursor, width, accent, fonts):
    columns = _table_widths(width - 48)
    fill = "#EDF1FA" if row.kind == "table_header" else ("#F8FAFD" if row_index % 2 else "#FFFFFF")
    draw.rectangle((x + 24, cursor, x + width - 24, cursor + row.height), fill=fill)
    left = x + 24
    for index, cell in enumerate(row.cells):
        font = fonts["small"] if index == 2 or row.kind == "table_header" else fonts["table"]
        color = accent if row.kind == "table_header" else ("#78879D" if index == 2 else "#34445D")
        for line_index, line in enumerate(cell):
            _write(draw, (left + 12, cursor + 12 + line_index * _ROW_SPACING["table"][0]), line, font, color, fonts)
        left += columns[index]
        if index < 2:
            draw.line((left, cursor, left, cursor + row.height), fill="#E6ECF4")
    draw.line((x + 24, cursor + row.height, x + width - 24, cursor + row.height), fill="#E6ECF4")


def _draw_navigation(draw, row, x, cursor, width, color, fonts):
    top, bottom = cursor + 4, cursor + row.height - 4
    draw.rounded_rectangle((x + 24, top, x + width - 24, bottom),
                           radius=9, fill="#F0F3FB")
    # 背景条与正文有不同的内边距；按字形高度居中，换字体也不会贴上沿。
    glyph_height = max((font.getbbox(run, anchor="lt")[3]
                        for line in row.cells[0]
                        for run, font in _text_runs(line, fonts["label"], fonts.get("emoji"))), default=0)
    text_height = (len(row.cells[0]) - 1) * _ROW_SPACING["navigation"][0] + glyph_height
    # 留白出现半像素时让文字下移到整数像素，避免绘图器截断后偏上。
    text_y = top + (bottom - top - text_height + 1) // 2
    for line_index, line in enumerate(row.cells[0]):
        _write(draw, (x + 36, text_y + line_index * _ROW_SPACING["navigation"][0]), line, fonts["label"], color, fonts)


# x/y 是整张卡片左上角，width 是卡片外宽；内部布局要先扣左右留白再测量文字。
# cursor 记录当前行的顶边，row.height 记录该行全部占用高度；背景和文字必须使用同一套坐标。
# 导航文字用可见字形高度居中，不能只用字号或固定偏移，否则 /cmd 行会偏离淡色背景。
# 只修改传入画布并返回绘制高度；分页位置由 _render_cards 统一决定。
def _draw_card(draw, block, x, y, width, fonts):
    header, titles, subtitles, navigation = _card_header(block, width, fonts)
    height = header + sum(row.height for row in block.rows) + 20
    draw.rounded_rectangle((x, y + 4, x + width, y + height + 4), radius=20, fill="#E3E8F2")
    draw.rounded_rectangle((x, y, x + width, y + height), radius=20, fill="#FFFFFF", outline="#E6EBF3")
    draw.rounded_rectangle((x + 22, y + 29, x + 28, y + 54), radius=3, fill=block.color)
    cursor = y + 25
    for line in titles:
        _write(draw, (x + 40, cursor), line, fonts["heading"], "#2A3853", fonts)
        cursor += 38
    for line in subtitles:
        _write(draw, (x + 24, cursor + 3), line, fonts["label"], "#8290A6", fonts)
        cursor += 29
    for line in navigation:
        _write(draw, (x + 24, cursor + 3), line, fonts["label"], block.color, fonts)
        cursor += 29
    cursor = y + header
    for row_index, row in enumerate(block.rows):
        if row.kind == "hidden":
            continue
        if row.kind == "plugins":
            _draw_plugin_tiles(draw, row, x, cursor, width, block.color, fonts)
        elif row.kind in {"table", "table_header"}:
            _draw_table_row(draw, row, row_index, x, cursor, width, block.color, fonts)
        elif row.kind == "navigation":
            _draw_navigation(draw, row, x, cursor, width, block.color, fonts)
        else:
            color = block.color if row.kind == "section_label" else "#697C93"
            for line_index, line in enumerate(row.cells[0]):
                _write(draw, (x + 32, cursor + 6 + line_index * 29), line, fonts["label"], color, fonts)
        cursor += row.height
    return height


def _card_pages(menu, card_width, columns, budget, gap, fonts):
    """先按卡片分片，再把同一行的卡片作为整体放入页面。"""
    blocks = [fragment for block in _card_blocks(menu, card_width, fonts)
              for fragment in _split_card(block, card_width, budget, fonts)]
    bands = [blocks[index:index + columns] for index in range(0, len(blocks), columns)]
    pages = []
    current = []
    used = 0
    for band in bands:
        height = max(_card_header(block, card_width, fonts)[0] + sum(row.height for row in block.rows) + 20
                     for block in band)
        if current and used + gap + height > budget:
            pages.append(current)
            current, used = [], 0
        current.append((band, height))
        used += height + (gap if len(current) > 1 else 0)
    if current or not pages:
        pages.append(current)
    return pages


def _draw_page_header(draw, menu, width, padding, header, intro_lines, fonts):
    draw.ellipse((width - 255, -190, width + 190, 255), fill="#E5EBFB")
    _write(draw, (padding + 12, 30), "QQ BOT  /  COMMAND CENTER", fonts["label"], "#7487AF", fonts)
    _write(draw, (padding + 12, 72), menu.title, fonts["title"], "#2B3851", fonts)
    label = {"overview": "分类总览", "index": "分类目录", "category": "分类详情 · 插件导航",
             "details": "帮助卡片 · 指令表格"}[menu.layout]
    label_width = int(fonts["label"].getlength(label)) + 30
    draw.rounded_rectangle((width - padding - label_width, 75, width - padding, 115),
                           radius=12, fill="#E3E9F8")
    _write(draw, (width - padding - label_width + 15, 84), label, fonts["label"], "#617CAC", fonts)
    draw.rounded_rectangle((padding, 135, width - padding, header - 17), radius=14, fill="#FFFFFF")
    for line_index, line in enumerate(intro_lines):
        _write(draw, (padding + 24, 151 + line_index * 29), line, fonts["label"], "#6B7B92", fonts)


# 先构建行、测量、拆卡、分配页面，最后才绘制；两列模式按同一行较高的卡片推进位置。
# width/max_height 都是像素限制，页眉页脚也要算进预算，不能只限制卡片本身。
# PNG 供 QQ 发送，text 用于原文拼接核对，fallback_text 用于这一页发送失败时的可读回退。
def _render_cards(menu, width, max_height):
    fonts = _fonts()
    padding, gap, footer = 32, 24, 76
    content_width = width - padding * 2
    # 所有页均显示权限与菜单说明，方便单独保存或转发其中一页。
    intro_lines = tuple(line for paragraph in menu.intro
                        for line in _cell(paragraph, fonts["label"], content_width - 48, fonts))
    header = 150 + len(intro_lines) * 29 + 28
    budget = max_height - header - footer - 12
    if budget < 120:
        raise ValueError("菜单图片高度不足以容纳说明与卡片")
    columns = 2 if menu.layout == "overview" and width >= 900 else 1
    card_width = (content_width - gap * (columns - 1)) // columns
    pages = _card_pages(menu, card_width, columns, budget, gap, fonts)
    result = []
    for index, bands in enumerate(pages, start=1):
        content_height = sum(height for _, height in bands) + gap * max(0, len(bands) - 1)
        height = max(450, header + content_height + footer + 12)
        canvas = Image.new("RGB", (width, height), "#F1F4FA")
        draw = ImageDraw.Draw(canvas)
        _draw_page_header(draw, menu, width, padding, header, intro_lines, fonts)
        y = header
        raw = menu.prefix if index == 1 else ""
        fallback = raw
        for band, band_height in bands:
            for column, block in enumerate(band):
                _draw_card(draw, block, padding + column * (card_width + gap), y, card_width, fonts)
                raw += block.text
                fallback_title = block.raw_title or (f"{block.title}（续页）\n" if block.continued else "")
                fallback += fallback_title + "".join(row.fallback or row.raw for row in block.rows)
            y += band_height + gap
        footer_text = "按卡片指令查看详情  ·  末尾加「文字」可复制" if width >= 900 else "按指令查看详情 · 加「文字」复制"
        _write(draw, (padding + 8, height - 45), footer_text, fonts["label"], "#8692A5", fonts)
        count = f"{index:02d} / {len(pages):02d}"
        draw.text((width - padding, height - 45), count, font=fonts["label"], fill="#617CAC", anchor="rt")
        output = BytesIO()
        canvas.save(output, format="PNG")
        result.append(HelpImagePage(output.getvalue(), raw, fallback))
    return result
