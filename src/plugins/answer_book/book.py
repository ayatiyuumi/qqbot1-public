"""本地答案之书：抽一句短答，不访问外网、不抄现成书稿。"""

from __future__ import annotations

import random

MAX_QUESTION = 40

# 自拟短答，给群友纠结时用；不是某本实体书的原文。
ANSWERS = (
    "可以。",
    "现在还不行。",
    "再等一等。",
    "先问问自己。",
    "值得一试。",
    "先睡一觉。",
    "别急着定。",
    "去吧。",
    "先留在原地。",
    "今天适合开始。",
    "今天适合收尾。",
    "把话说开。",
    "先别说出口。",
    "听一个你信任的人。",
    "别听太多人。",
    "小心一点。",
    "大胆一点。",
    "先做最小的那步。",
    "把这件事放下。",
    "再确认一次。",
    "答案就在眼前。",
    "换个角度看。",
    "给彼此一点时间。",
    "别为说不清的事纠结。",
    "跟着开心的那边走。",
    "先吃饭。",
    "先喝口水。",
    "写下来再决定。",
    "明天再看会更清楚。",
    "别一个人扛。",
    "这件事没你想的那么大。",
    "认真对待。",
    "把它当一次练习。",
    "停一下，再出发。",
    "别回头。",
    "回头看一眼也没关系。",
    "留下余地。",
    "把选择权还给自己。",
    "现在就联系。",
    "先观察三天。",
    "相信第一次的直觉。",
    "直觉也需要核对。",
    "省一点力气。",
    "多走两步看看。",
    "这不是最后一次机会。",
    "抓住这次。",
    "先把心情安顿好。",
    "问完就可以放下了。",
)

_USAGE = {"帮助", "help", "?", "用法"}


def clip_question(raw: str) -> str:
    text = " ".join((raw or "").split())
    if text in _USAGE:
        return ""
    return text[:MAX_QUESTION]


def pick_answer(*, rng: random.Random | None = None) -> str:
    return (rng or random).choice(ANSWERS)


def format_card(answer: str, question: str = "") -> str:
    lines = ["【答案之书】"]
    if question:
        lines.append(f"问：{question}")
    lines.append(f"答：{answer}")
    return "\n".join(lines)


def usage_text() -> str:
    return "发 /答案之书 今晚开黑吗 翻一页。不写问题也可以直接抽一句。"
