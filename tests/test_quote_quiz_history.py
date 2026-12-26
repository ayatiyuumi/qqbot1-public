"""临时 ChatRecorder 表验证授权边界、时间、纯文字、撤回和年度统计。"""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(log_level="WARNING")
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.quote_quiz import history, store
from src.plugins.quote_quiz.store import BEIJING, Line

SCOPE = (999, 70)
TIME = int(datetime(2025, 1, 1, tzinfo=BEIJING).timestamp())


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(store, "ROOT", root / "quiz"))
        self.enterContext(patch.object(history, "DATABASE", root / "fake.sqlite3"))

    def prepare(self):
        # 只建代码会用到的列。两个机器人、两个群、同号私聊和未获准的群成员。
        self.db = sqlite3.connect(history.DATABASE)
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE nonebot_plugin_uninfo_botmodel(id INTEGER, self_id TEXT, adapter TEXT, scope TEXT);
          INSERT INTO nonebot_plugin_uninfo_botmodel VALUES
            (1,'999','OneBot V11','QQClient'),(2,'888','OneBot V11','QQClient'),
            (3,'999','OneBot V12','QQClient'),(4,'999','OneBot V11','Other');
          CREATE TABLE nonebot_plugin_uninfo_scenemodel(id INTEGER, bot_persist_id INTEGER, scene_id TEXT, scene_type INTEGER);
          INSERT INTO nonebot_plugin_uninfo_scenemodel VALUES
            (1,1,'70',1),(2,1,'80',1),(3,1,'70',0),(4,2,'70',1),(5,3,'70',1),(6,4,'70',1);
          CREATE TABLE nonebot_plugin_uninfo_usermodel(id INTEGER, bot_persist_id INTEGER, user_id TEXT);
          INSERT INTO nonebot_plugin_uninfo_usermodel VALUES
            (1,1,'11'),(2,1,'22'),(3,2,'11'),(4,3,'11'),(5,4,'11'),(6,1,'999');
          CREATE TABLE nonebot_plugin_uninfo_sessionmodel(id INTEGER, bot_persist_id INTEGER,
            scene_persist_id INTEGER, user_persist_id INTEGER);
          INSERT INTO nonebot_plugin_uninfo_sessionmodel VALUES
            (1,1,1,1),(2,1,1,2),(3,1,2,1),(4,1,3,1),(5,2,4,3),(6,3,5,4),(7,4,6,5),(8,1,1,6),(9,1,1,3);
          CREATE TABLE nonebot_plugin_chatrecorder_messagerecord_v2(
            id INTEGER PRIMARY KEY, session_persist_id INTEGER, time TEXT, type TEXT,
            message_id TEXT, message TEXT, plain_text TEXT);
        """)
        self.db.commit()

    def add(self, mid, text="最后一把就下线", *, session=1, timestamp="2024-12-31 16:00:00.000000",
            kind="message", raw=None):
        payload = json.dumps([{"type": "text", "data": {"text": text}}]) if raw is None else raw
        self.db.execute("INSERT INTO nonebot_plugin_chatrecorder_messagerecord_v2 VALUES(NULL,?,?,?,?,?,?)",
                        (session, timestamp, kind, str(mid), payload, text))
        self.db.commit()

    def test_no_consent_no_database_or_file(self):
        with patch.object(history.sqlite3, "connect") as connect:
            self.assertEqual(history.load_bank(SCOPE).lines, [])
            self.assertFalse(store.ROOT.exists())
            store.contribute(SCOPE, 11, "小明", Line(11, "马上就能到啦", TIME, 71))
            self.assertEqual(len(history.load_bank(SCOPE).lines), 1)
            self.assertFalse(store.read(SCOPE)[11]["history"])
            connect.assert_not_called()
        self.assertFalse(history.DATABASE.exists())

    def test_only_the_right_user_group_bot_scene_transport_and_received_messages(self):
        self.prepare()
        for i in range(1, 10):
            self.add(i, f"第{i}句只有第一句可见", session=i)
        self.add(10, kind="message_sent")
        self.add(11, kind="fake")
        store.contribute(SCOPE, 11, "小明")
        store.contribute(SCOPE, 22, "大熊", Line(22, "这条只作个人投稿", TIME, 19))
        original = history.DATABASE.read_bytes()
        with patch.object(history.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            bank = history.load_bank(SCOPE)
            self.assertIn("mode=ro", connect.call_args.args[0])
            self.assertTrue(connect.call_args.kwargs["uri"])
        self.assertEqual({line.mid for line in bank.lines}, {1, 19})
        self.assertEqual(bank.names, {11: "小明", 22: "大熊"})
        self.assertEqual(history.load_bank((999, 80)).lines, [])
        self.assertEqual(history.load_bank((888, 70)).lines, [])
        self.assertNotIn("第一句", store.path_for(SCOPE).read_text(encoding="utf8"))
        self.assertEqual(history.DATABASE.read_bytes(), original)

    def test_ignore_commands_mixed_media_credentials_and_broken_rows(self):
        self.prepare()
        store.contribute(SCOPE, 11, "小明")
        self.add(1, raw="not a json message")
        self.add(2, raw='[{"type":"image"},{"type":"text","data":{"text":"这是配图文字"}}]')
        self.add(3, raw='[{"type":"text","data":{}}]')
        self.add(4, timestamp="not a timestamp")
        self.add(5, raw='{"text":"错误格式"}')
        for i, text in enumerate(["/猜群友 投稿 这是一句话", "看看 https://abc.example", "我的验证码是1234",
                                  " ［ＣＱ：at，qq＝all］", "来加我 １３８ ００００ ００００", "今天 [CQ:image,file=abc]",
                                  "密码发给你吧", "@大熊 下次一定", "你看这个 www.example.com", "这是\u202e翻转方向",
                                  "哈" * 5, "好", "你好" * 31], 10):
            self.add(i, text)
            self.assertFalse(store.clean_text(text), text)
        self.add(90, raw='[{"type":"text","data":{"text":"再来一局"}},{"type":"text","data":{"text":"就睡觉"}}]')
        bank = history.load_bank(SCOPE)
        self.assertEqual([(line.mid, line.text) for line in bank.lines], [(90, "再来一局就睡觉")])

    def test_beijing_boundary_annual_totals_ties_and_game_sample_limit(self):
        self.prepare()
        for uid, name in ((11, "小明"), (22, "小白")):
            store.contribute(SCOPE, uid, name)
        self.add(1, timestamp="2024-12-31 15:59:59.000000")
        self.add(2, "下次一定，下次一定")
        self.add(3, "下次一定来", session=2)
        self.add(4, "这次真是最后一把", timestamp="2025-12-31 15:59:59.999999")
        self.add(5, "下次一定去吃饭", timestamp="2025-12-31 16:00:00.000000")
        with patch.object(history, "PER_PLAYER", 1):
            self.assertEqual(len(history.load_bank(SCOPE).lines), 2)
            across_years = history.load_bank(SCOPE, by_year=True)
            self.assertEqual({line.mid for line in across_years.lines}, {1, 3, 4, 5})
            annual = history.load_bank(SCOPE, 2025)
            self.assertEqual([entry.mid for entry in annual.lines], [2, 3, 4])
            self.assertEqual(annual.lines[0].date.year, 2025)
            summary = history.annual_summary(SCOPE, 2025)
            self.assertIn("「下次一定」小明、小白 · 1 条", summary)
            self.assertIn("「最后一把」小明 · 1 条", summary)
            self.assertIn("3 条合格", summary)

    def test_quoted_post_merged_with_history_and_withdraw_does_not_modify_chat(self):
        self.prepare()
        self.add(1)
        self.add(2, "真的再来一把")
        line = Line(11, "最后一把就下线", TIME, 1)
        store.contribute(SCOPE, 11, "小王", line)
        self.assertIn("已经投过", store.contribute(SCOPE, 11, "小王", line))
        store.contribute(SCOPE, 11, "小王")
        self.assertEqual(len(history.load_bank(SCOPE).lines), 2)
        self.assertTrue(store.recall(SCOPE, 11, 1))
        self.assertEqual([line.mid for line in history.load_bank(SCOPE).lines], [2])
        self.assertTrue(store.withdraw(SCOPE, 11))
        self.assertEqual(history.load_bank(SCOPE).names, {})
        self.assertNotIn("小王", store.path_for(SCOPE).read_text(encoding="utf8"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM nonebot_plugin_chatrecorder_messagerecord_v2").fetchone()[0], 2)

    def test_missing_incompatible_history_never_created_and_manual_posts_survive(self):
        store.contribute(SCOPE, 11, "小明")
        store.contribute(SCOPE, 11, "小明", Line(11, "已经回到家了", TIME, 1))
        self.assertIn("暂不可用", history.load_bank(SCOPE).warning)
        self.assertFalse(history.DATABASE.exists())
        history.DATABASE.write_bytes(b"broken")
        self.assertEqual(len(history.load_bank(SCOPE).lines), 1)
        self.assertIn("只计算本人投稿", history.annual_summary(SCOPE, 2025))

    def test_recalled_submission_stays_out_after_enabling_history(self):
        self.prepare()
        self.add(5)
        line = Line(11, "最后一把就下线", TIME, 5)
        store.contribute(SCOPE, 11, "甲", line)
        self.assertTrue(store.recall(SCOPE, 11, 5))
        self.assertIn("已撤回", store.contribute(SCOPE, 11, "甲", line))
        store.contribute(SCOPE, 11, "甲")
        self.assertFalse(history.load_bank(SCOPE).lines)

    def test_recall_save_error_does_not_restore_text_in_current_process(self):
        store.contribute(SCOPE, 11, "甲", Line(11, "我今天早点睡", TIME, 7))
        with patch.object(store, "atomic_write_json", side_effect=OSError("synthetic")):
            with self.assertRaises(OSError):
                store.recall(SCOPE, 11, 7)
            self.assertFalse(history.load_bank(SCOPE).lines)
        store.contribute(SCOPE, 22, "乙", Line(22, "明天去钓鱼吧", TIME, 8))
        self.assertEqual([line.mid for line in history.load_bank(SCOPE).lines], [8])
        self.assertNotIn("我今天早点睡", "".join(
            row["text"] for row in json.loads(store.path_for(SCOPE).read_bytes())["players"]["11"]["posts"]
        ))

    def test_nested_corruption_prevents_rewrite_and_history_lookup(self):
        store.contribute(SCOPE, 11, "甲", Line(11, "我今天早点睡", TIME, 7))
        path = store.path_for(SCOPE)
        original = path.read_bytes()
        for field, bad in (("posts", [None]), ("posts", [{"text": 5, "mid": 1, "time": 1}]),
                           ("excluded", [{}]), ("excluded", [True])):
            raw = json.loads(original)
            raw["players"]["11"][field] = bad
            path.write_text(json.dumps(raw), encoding="utf8")
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                store.contribute(SCOPE, 22, "乙")
            self.assertEqual(json.loads(path.read_bytes()), raw)

    def test_bad_permission_state_fails_closed_and_write_failure_keeps_old_data(self):
        store.contribute(SCOPE, 11, "阿梨", Line(11, "这个辣得好过瘾", TIME, 1))
        path = store.path_for(SCOPE)
        old = path.read_bytes()
        with patch.object(store, "atomic_write_json", side_effect=OSError("simulate full disk")):
            with self.assertRaises(OSError):
                store.contribute(SCOPE, 11, "阿梨")
        self.assertEqual(old, path.read_bytes())
        raw = json.loads(old)
        raw["players"]["11"]["history"] = "false"
        path.write_text(json.dumps(raw), encoding="utf8")
        with self.assertRaises(ValueError), patch.object(history.sqlite3, "connect", side_effect=AssertionError):
            history.load_bank(SCOPE)
        with self.assertRaises(ValueError):
            store.contribute(SCOPE, 11, "阿梨")
        self.assertEqual(json.loads(path.read_bytes()), raw)

    def test_sender_only_scope_and_same_name_are_disambiguated_without_qq(self):
        self.assertIn("本人", store.contribute(SCOPE, 11, "小明", Line(22, "我在群里说一句", TIME, 2)))
        self.assertFalse(store.ROOT.exists())
        for uid in (90001, 90002):
            store.contribute(SCOPE, uid, "小明", Line(uid, f"今天来个第{uid % 10}名", TIME, uid))
        names = history.load_bank(SCOPE).names
        self.assertEqual(len(set(names.values())), 2)
        self.assertNotIn("9000", str(list(names.values())))
        self.assertEqual(store.nickname("12345678"), "群友")
        self.assertEqual(store.nickname("[CQ:at,qq=all]"), "群友")
