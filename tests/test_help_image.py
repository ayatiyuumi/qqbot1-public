"""菜单图的实际绘制与分页检查，不启动 NoneBot 或访问网络。"""

from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image

from src.bot_core import help_image
from src.bot_core.help_image import render_help_images
from src.bot_core.help_menu import HelpCategory, HelpCommand, HelpGroup, HelpMenu, HelpSection
from src.command_catalog import build_command_menu


class HelpImageTests(unittest.TestCase):
    # 用中英文混排的超长菜单触发分页；拼接每页 text 必须逐字符等于原文，PNG 高度不得超过上限。
    # 这里实际用 Pillow 打开并验证图片，不依赖 QQ 发送成功来推测渲染正常。
    def test_long_unicode_menu_preserves_every_character_with_bounded_pages(self):
        text = "【普通命令】\n使用说明\n\n图库（image_store）\n" + "- /搜图 描述：" + "中文参数abc " * 400 + "\n最后一行"
        pages = render_help_images(text, title="普通命令", max_height=900)
        self.assertGreater(len(pages), 1)
        self.assertEqual("".join(page.text for page in pages), text)
        for page in pages:
            with Image.open(BytesIO(page.image)) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.width, 1080)
                self.assertLessEqual(image.height, 900)
                image.verify()

    # 短菜单应只生成一页；中间空行和末尾换行属于原文，回退文字时必须保留。
    def test_short_menu_is_one_image_and_preserves_blank_lines(self):
        text = "【功能概览】\n\n普通菜单：/cmd\n\n管理菜单：/adm cmd\n"
        pages = render_help_images(text, title="功能概览")
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].text, text)
        self.assertTrue(pages[0].image.startswith(b"\x89PNG"))

    # 模拟缺少字体，让渲染器明确抛错；上层才有机会走文字回退，不能返回一张缺字的成功图片。
    def test_missing_font_raises_for_text_fallback(self):
        with patch("src.bot_core.help_image._fonts", side_effect=RuntimeError("no font")):
            with self.assertRaisesRegex(RuntimeError, "no font"):
                render_help_images("菜单")

    # 极小画布无法容纳设计留白与文字，入口应拒绝非法尺寸，而不是在内部绘制时产生难读的越界图。
    def test_invalid_size_is_rejected(self):
        with self.assertRaises(ValueError):
            render_help_images("菜单", width=100)

    # 分别覆盖概览、目录、分类、插件详情、管理目录与管理详情；所有布局须使用同一份权限筛选后原文。
    # 分页只改变视觉布局，不能丢参数；每张图片都核对宽度、高度和 PNG 结构。
    def test_all_structured_layouts_preserve_text_and_page_bounds(self):
        options = dict(is_group=True, enabled=lambda name: True, ordinary_visible=lambda name, uid: True,
                       has_role=lambda uid, role: True, models=("演示模型",))
        for query in ({"overview": True}, {}, {"topic": "图片"}, {"topic": "image_store"},
                      {"admin_only": True}, {"admin_only": True, "topic": "twitter"}):
            with self.subTest(query=query):
                menu = build_command_menu("10001", **options, **query)
                pages = render_help_images(menu.text, menu=menu, max_height=1200)
                self.assertEqual("".join(page.text for page in pages), menu.text)
                self.assertTrue(all(page.text or page.fallback_text for page in pages))
                for page in pages:
                    with Image.open(BytesIO(page.image)) as image:
                        self.assertEqual(image.width, 1080)
                        self.assertLessEqual(image.height, 1200)
                        image.verify()

    # 构造远超一页的参数和说明单元格，强制走表格续页；续页必须有可读回退文字，且不裁掉后半段。
    def test_narrow_words_never_add_empty_lines(self):
        font = help_image._fonts()["body"]
        text = "ABC[xyz]英文，D"
        width = int(max(font.getlength(char) for char in text)) + 1
        lines = help_image._wrap(text, font, width)
        self.assertEqual("".join(lines), text)
        self.assertTrue(all(line and font.getlength(line) <= width for line in lines))
        self.assertEqual(help_image._wrap("ABC", font, 1), ["A", "B", "C"])

    def test_split_table_uses_actual_line_height_and_only_falls_back_to_visible_text(self):
        row = help_image._CardRow("table", (("命令",), ("一", "二", "三"), ("权限",)), 120, "完整原文")
        first, rest = help_image._split_row(row, 88)
        self.assertEqual(first.height, 88)
        self.assertEqual(first.cells[1], ("一", "二"))
        self.assertEqual(rest.height, 56)
        self.assertEqual(first.raw + rest.raw, "完整原文")
        self.assertNotIn("三", first.fallback)
        self.assertNotIn("一", rest.fallback)
        self.assertIn("三", rest.fallback)
        with self.assertRaises(ValueError):
            help_image._split_row(row, 55)

    def test_long_table_cell_continues_without_clipping_or_losing_text(self):
        command = HelpCommand((("/搜图 " + "参数abc " * 50, "说明中文xyz " * 200),), permission="普通白名单")
        section = HelpSection("demo", "演示插件", "/cmd demo", (command,), notes=("说明很长 " * 80,))
        category = HelpCategory("demo", "演示分类", "分页演示", "#5277D6", ("demo",))
        menu = HelpMenu("命令详情", ("长表格继续分页",), (HelpGroup(category, "/cmd 演示分类", (section,)),))
        pages = render_help_images(menu.text, menu=menu, max_height=800)
        self.assertGreater(len(pages), 1)
        self.assertEqual("".join(page.text for page in pages), menu.text)
        self.assertTrue(all(page.text or page.fallback_text for page in pages))
        for page in pages:
            with Image.open(BytesIO(page.image)) as image:
                self.assertLessEqual(image.height, 800)


if __name__ == "__main__":
    unittest.main()
