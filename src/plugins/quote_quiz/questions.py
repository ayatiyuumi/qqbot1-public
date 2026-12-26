"""把获准的本群文字变成单选题。题面和答案分开，计分与画图都使用同一份选项。"""

from __future__ import annotations

import random
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from .history import Bank
from .store import BEIJING, Line

LETTERS = "ABCD"
MODES = ("猜人", "猜原话", "黑历史", "预言家", "真假难辨", "记忆挑战")
REQUIREMENTS = {
    "混合": "至少需要两位群友各提供一句不同的话。",
    "猜人": "至少两人有题材，且有一句只有一人说过。",
    "猜原话": "至少两人各有一句不同的话，选项里只能有一句是目标群友说的。",
    "黑历史": "需要一句能确定年份的话，跨年复读的句子不出题。",
    "预言家": "需要同一人 10 分钟内先后说两句不同的话，另有一句作干扰项。",
    "真假难辨": "需要至少三句不同的真人发言。",
    "记忆挑战": "需要两位群友提供题材，只有提供过题材的群友能答这一模式。",
}

# 这些是 AI 为游戏原创的仿群聊短句，和群记录分开保存。本地挑口吻相近的候选，
# 不提供人名，不提交原话给外部模型，也不会把虚构文字归到某位玩家名下。
AI_LINES = (
    "打完这把我真得走了", "我就上线领下东西", "等我换个耳机再开", "这个点还能排到人吗",
    "这把算我热身行不行", "刚才那个闪谁扔的", "我麦开了一晚上你们没听见吗", "不是说好只打一局吗",
    "再等两分钟我就到", "早八的闹钟我都设了仨", "我刚出门就下雨了", "我到了，你们在哪桌",
    "我以为今天是周五", "这作业今天就要交吗", "我投楼下那家一票", "晚饭我决定靠你们了",
    "你们先吃，我在找车", "我外卖怎么又绕回去了", "不是我刚才还看到了", "我撤回还来得及吗",
    "好家伙，刚好赶上了", "我先把这句话存一下", "笑得我水都洒了", "好像有点道理",
    "那我白等了", "你们继续", "我真服了", "还真是啊", "这就尴尬了", "等我一下",
    "我先去洗个头，回来的时候你们应该还没开吧", "本来打算早点睡，结果看了一眼群消息",
    "今天绝对不熬夜，先把昨天没看完的那一集补了", "下次咱们能不能约一个所有人都起得来的时间",
)


@dataclass(frozen=True)
class Question:
    mode: str
    prompt: str
    options: tuple[str, ...]
    answer: int
    detail: str
    said_it: frozenset[int] = frozenset()

    def correct_for(self, uid: int) -> int:
        # 记忆题里，发言本人和其他人的正确选项正好相反。
        if self.mode == "记忆挑战":
            return 0 if uid in self.said_it else 1
        return self.answer

    def reveal(self) -> str:
        if self.mode == "记忆挑战":
            return self.detail
        return f"{LETTERS[self.answer]} · {self.options[self.answer]}\n{self.detail}"


def _key(text: str) -> str:
    """大小写、空格和句尾标点不同的复读也不能变成两个互相冲突的选项。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _select(rng, mode, prompt, correct, others, detail) -> Question:
    choices = [correct, *rng.sample(others, min(3, len(others)))]
    rng.shuffle(choices)
    return Question(mode, prompt, tuple(choices), choices.index(correct), detail)


def _fake(rng, originals: list[str], available: list[str]) -> str:
    """从独立的 AI 句库选长度、字词与标点接近的句子，避免总能靠篇幅猜中。"""
    def distance(candidate):
        return min(abs(len(line) - len(candidate)) - len(set(line) & set(candidate))
                   + ((line[-1] in "？?") != (candidate[-1] in "？?")) for line in originals)

    ranked = sorted(available, key=distance)
    return rng.choice(ranked[:4])


class _QuestionPool:
    """只索引这一局已经获得授权的材料。规范化的句子用作键，题面仍显示原文。"""

    def __init__(self, bank: Bank, rng):
        self.rng = rng
        self.names = bank.names
        self.groups: dict[str, list[Line]] = defaultdict(list)
        self.authors: dict[str, set[int]] = defaultdict(set)
        self.pairs: dict[Line, Line] = {}
        last = {}
        for line in bank.lines:
            key = _key(line.text)
            if not key:
                continue
            self.groups[key].append(line)
            self.authors[key].add(line.uid)
            prev = last.get(line.uid)
            if prev and 0 <= line.timestamp - prev.timestamp <= 600 and _key(prev.text) != key:
                self.pairs[prev] = line
            last[line.uid] = line

        # 说过全部候选句的人没有错误选项，不能作为猜原话的目标。
        self.all_lines = set.intersection(*self.authors.values()) if self.authors else set()
        self.keys = list(self.groups)
        rng.shuffle(self.keys)
        self.unused = set(self.keys)
        self.fakes = [line for line in AI_LINES if _key(line) not in self.groups]

    def _imitation(self) -> Question | None:
        if len(self.unused) < 3 or not self.fakes:
            return None
        chosen = self.rng.sample(sorted(self.unused), 3)
        originals = [self.rng.choice(self.groups[k]).text for k in chosen]
        fake = _fake(self.rng, originals, self.fakes)
        self.fakes.remove(fake)
        self.unused.difference_update(chosen)
        return _select(self.rng, "真假难辨", "哪句是 AI 模仿群聊写的？", fake, originals,
                       "这句由 AI 拟写，其余三句来自本局题库。")

    def _from_line(self, mode: str, key: str, line: Line) -> Question | None:
        who = self.names[line.uid]
        when = line.date.strftime("%Y 年 %m 月 %d 日")
        detail = f"{who} · {when}"
        authors = self.authors[key]
        if mode == "猜人" and len(authors) == 1 and len(self.names) >= 2:
            others = [name for uid, name in self.names.items() if uid != line.uid]
            return _select(self.rng, mode, f"「{line.text}」\n这句话是谁说的？", who, others, when)
        if mode == "猜原话" and len(self.names) >= 2:
            others = [self.groups[k][0].text for k in self.keys if line.uid not in self.authors[k]]
            if others:
                return _select(self.rng, mode, f"下面哪句是{who}说的？", line.text, others, detail)
        if mode == "黑历史" and len({item.date.year for item in self.groups[key]}) == 1:
            year = line.date.year
            now = datetime.now(BEIJING).year
            years = [f"{n} 年" for n in range(max(1999, year - 3), min(now, year + 3) + 1) if n != year]
            return _select(self.rng, mode, f"「{line.text}」\n这句话是哪一年说的？", f"{year} 年", years, detail)
        if mode == "预言家" and len(self.groups[key]) == 1 and line in self.pairs:
            following = self.pairs[line]
            excluded = {key, _key(following.text)}
            others = [self.groups[k][0].text for k in self.keys if k not in excluded]
            if others:
                return _select(self.rng, mode, f"{who}说「{line.text}」\n题库里，TA 接下来又说了什么？",
                               following.text, others, f"{who} · {following.timestamp - line.timestamp} 秒后")
        if mode == "记忆挑战" and len(self.names) >= 2:
            said = "、".join(self.names[uid] for uid in sorted(authors)[:6])
            if len(authors) > 6:
                said += f" 等 {len(authors)} 人"
            return Question(mode, f"「{line.text}」\n本局题库里，你说过这句话吗？", ("说过", "没说过"),
                            0, f"说过的人有{said}。说过选 A，其他人选 B。", frozenset(authors))
        return None

    def draw(self, mode: str) -> Question | None:
        """从剩余题材中找一道可用题。尝试失败不消耗题材，混合模式还能换一种问法。"""
        if mode == "真假难辨":
            return self._imitation()
        for key in self.keys:
            if key not in self.unused:
                continue
            line = self.rng.choice(self.groups[key])
            if mode == "猜原话" and line.uid in self.all_lines:
                eligible = [item for item in self.groups[key] if item.uid not in self.all_lines]
                if not eligible:
                    continue
                line = self.rng.choice(eligible)
            question = self._from_line(mode, key, line)
            if question:
                self.unused.remove(key)
                return question
        return None


def build_questions(bank: Bank, mode: str, count: int, rng=None) -> list[Question]:
    """一次只生成这一局，不同题不重复使用同一个题干。题材不足时缩短局数。"""
    pool = _QuestionPool(bank, rng or random.Random())
    questions: list[Question] = []
    while pool.unused and len(questions) < count:
        if mode == "混合":
            # 首题随机，此后优先换题型。没有合适的题时再试另一种。
            first = pool.rng.choice(MODES[:2]) if not questions else (
                "猜原话" if questions[-1].mode == "猜人" else "猜人"
            )
            question = pool.draw(first) or pool.draw("猜原话" if first == "猜人" else "猜人")
        else:
            question = pool.draw(mode)
        if not question:
            break
        questions.append(question)
    return questions


def demo_questions() -> list[Question]:
    """独立的试玩题，所有人物和素材均为虚构。"""
    rng = random.Random()
    return [
        _select(rng, "猜原话", "下面哪句是小明说的？", "我今天真不打了，明天早八",
                ["再来一把，输了就睡", "我去洗个澡，十分钟回来", "这把纯粹是鼠标的问题"], "小明 · 说完又在线了两小时"),
        _select(rng, "猜人", "「我感觉我已经完全掌握这把枪了」\n这句话是谁说的？", "阿梨",
                ["小明", "大熊", "团子"], "阿梨 · 下一局换回了老装备"),
        _select(rng, "预言家", "大熊说「马上到，已经下楼了」\n接下来他又说了什么？", "等下，我忘带钥匙了",
                ["帮我点个炒饭", "你们先开吧", "到门口了，出来接我"], "大熊 · 45 秒后"),
    ]
