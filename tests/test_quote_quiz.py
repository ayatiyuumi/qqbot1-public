"""验证六种题型、歧义规避、模式解析、文字后备和真实 Pillow 题卡。"""

import random
import unittest
from datetime import datetime
from io import BytesIO

import nonebot
from nonebot.adapters.onebot.v11 import Adapter
from PIL import Image

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(log_level="WARNING")
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.quote_quiz import cards, handlers, questions
from src.plugins.quote_quiz.history import Bank
from src.plugins.quote_quiz.store import BEIJING, Line

T = int(datetime(2024, 9, 9, tzinfo=BEIJING).timestamp())
NAMES = {11: "小明", 22: "小白", 33: "小方", 44: "阿梨"}
BANK = Bank(NAMES, [
    Line(11, "今晚头一把就赢了", T, 1),
    Line(22, "先去买个早饭", T + 20, 2),
    Line(11, "下一把算我的", T + 50, 3),
    Line(33, "我还没上车呢", T + 52, 4),
    Line(44, "打完这把我真得走了", T + 60, 5),
    Line(22, "这是今天最后一把", T + 80, 6),
])


def build(mode, bank=BANK, count=10, seed=25):
    return questions.build_questions(bank, mode, count, random.Random(seed))


class QuestionsTests(unittest.TestCase):
    def test_supported_syntax_and_invalid_args_do_not_start_games(self):
        valid = {"": ("混合", 3, False), "开始 5": ("混合", 5, False),
                 "开局 预言家模式 10题 文字": ("预言家", 10, True), "真假 1": ("真假难辨", 1, False),
                 "记忆力挑战": ("记忆挑战", 3, False), "试玩 文字": ("试玩", 3, True)}
        for raw, expected in valid.items():
            self.assertEqual(handlers.parse_start(raw), expected)
        for invalid in ("0", "一百", "-1", "猜人 11", "同意", "授权所有人", "同意历史 123", "猜人 1 1"):
            self.assertIsNone(handlers.parse_start(invalid))

    def test_all_modes_have_distinct_options_and_correct_answer(self):
        for mode in (*questions.MODES, "混合"):
            rounds = build(mode)
            self.assertTrue(rounds, mode)
            for q in rounds:
                self.assertIn(q.mode, questions.MODES)
                self.assertIn(len(q.options), (2, 3, 4))
                self.assertEqual(len(set(q.options)), len(q.options))
                self.assertIn(q.correct_for(11), range(len(q.options)))
                text = cards.question_text(q, 1, 2, False)
                for option in q.options:
                    self.assertIn(option, text)
                self.assertNotIn(q.detail, text)
                self.assertIn(q.detail, q.reveal())
        self.assertEqual(len(build("混合")), len(BANK.lines))
        self.assertEqual({q.mode for q in build("混合")}, {"猜原话", "猜人"})

    def test_shared_phrases_not_attributed_to_single_person_or_wrong_target(self):
        bank = Bank({11: "阿圆", 22: "小方"}, [
            Line(11, "这把赢定了", T, 1), Line(22, "这把赢定了！", T + 1, 2),
            Line(22, "今天吃啥呢", T + 2, 3), Line(11, "去楼下那家吧", T + 3, 4),
        ])
        self.assertEqual(len(build("猜人", bank)), 2)
        for q in build("猜人", bank):
            self.assertNotIn("赢定了", q.prompt)
        for seed in range(30):
            for q in build("猜原话", bank, seed=seed):
                uid = 11 if "阿圆" in q.prompt else 22
                owned = {questions._key(line.text) for line in bank.lines if line.uid == uid}
                self.assertEqual([i for i, txt in enumerate(q.options) if questions._key(txt) in owned], [q.answer])
        repeated = Bank(bank.names, bank.lines[:2])
        self.assertEqual(build("混合", repeated), [])

    def test_black_history_respects_beijing_year_and_avoids_cross_year_repetition(self):
        bank = Bank(NAMES, [
            Line(11, "记得早点睡觉", T, 1), Line(11, "记得早点睡觉！", T + 365 * 86400, 2),
            Line(22, "新年快乐各位", int(datetime(2025, 1, 1, tzinfo=BEIJING).timestamp()), 3)])
        rounds = build("黑历史", bank)
        self.assertEqual(len(rounds), 1)
        self.assertEqual(rounds[0].options[rounds[0].answer], "2025 年")
        self.assertIn("新年快乐", rounds[0].prompt)
        self.assertTrue(all(int(s.split()[0]) <= datetime.now(BEIJING).year for s in rounds[0].options))

    def test_predictions_follow_same_person_within_ten_minutes(self):
        result = {q.prompt: q.options[q.answer] for q in build("预言家")}
        self.assertEqual(len(result), 2)
        self.assertEqual(next(answer for prompt, answer in result.items() if "小明" in prompt), "下一把算我的")
        self.assertEqual(next(answer for prompt, answer in result.items() if "小白" in prompt), "这是今天最后一把")
        bank = Bank(NAMES, [*BANK.lines[:2], Line(11, "这句隔太久了", T + 601, 8)])
        self.assertFalse(build("预言家", bank))

    def test_fake_does_not_collide_with_a_real_line_or_repeat_in_match(self):
        real = {line.text for line in BANK.lines}
        for seed in range(20):
            rounds = build("真假难辨", seed=seed)
            self.assertEqual(len(rounds), 2)
            flattened = [option for q in rounds for option in q.options]
            self.assertEqual(len(set(flattened)), 8)
            for q in rounds:
                self.assertEqual([i for i, s in enumerate(q.options) if s not in real], [q.answer])
                self.assertIn(q.options[q.answer], questions.AI_LINES)
                self.assertIn("AI 拟写", q.reveal())

    def test_memory_correct_answer_depends_on_person_and_shared_lines(self):
        bank = Bank(NAMES, [BANK.lines[0], Line(22, BANK.lines[0].text, T + 4, 7), BANK.lines[3]])
        q = next(item for item in build("记忆挑战", bank) if "头一把" in item.prompt)
        self.assertEqual(q.correct_for(11), 0)
        self.assertEqual(q.correct_for(22), 0)
        self.assertEqual(q.correct_for(33), 1)
        self.assertIn("小明、小白", q.reveal())

    def test_empty_bank_and_small_group(self):
        for mode in (*questions.MODES, "混合"):
            self.assertEqual(build(mode, Bank({}, [])), [])
        two = Bank({11: "小明", 22: "小白"}, BANK.lines[:2])
        self.assertEqual(len(build("猜人", two)[0].options), 2)
        self.assertEqual(len(build("猜原话", two)[0].options), 2)
        self.assertEqual(build("真假难辨", two), [])
        self.assertEqual(build("预言家", two), [])

    def test_actual_png_long_lines_and_demo_text_have_no_answer_metadata(self):
        short = questions.demo_questions()[0]
        long = questions.Question("真假难辨", "这个选项很长" * 10, ("汉字" * 30, "纯英文" + "w" * 56,
                                  "还有短句", "有个表情🙂"), 1, "不展示的解析")
        heights = []
        for q in (short, long):
            data = cards.render_card(q, 1, 3, True)
            with Image.open(BytesIO(data)) as image:
                image.load()
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.width, cards.WIDTH)
                self.assertFalse(image.info)
                heights.append(image.height)
            self.assertNotIn(q.detail, cards.question_text(q, 1, 3, True))
        self.assertGreater(heights[1], heights[0])
        self.assertIn("全部虚构", cards.question_text(short, 1, 3, True))
