"""从自然聊天里判断对方是不是要生成一张新图，并抽出画面描述。

只覆盖「想让模型新画一张」的说法。要表情包、来张「我不听」这类仍走图库。
没有新画面、只是「再来一张 / 来一张」时，交给调用方沿用上一张的描述。
引用图或图文同发时，把「把大字改成小」这类修改说明抽出来，走改图而不是图库。
"""

from __future__ import annotations

import re

# 来张「xxx」这类点名表情，留给图库，不当成生图。
_STICKER_QUOTED_RE = re.compile(r"来[张个][「『“\"]")

# 「来张图 / 来一张」这类套话，以及「来张测试图」这种量词后面直接跟画面。
_GENERIC_PIC_RE = re.compile(
    r"(?:帮我|给我|替我|请你|求你|能不能够?|可以|想要?|随便|再)?"
    r"(?:"
    r"来[张个一]张?图|发[张个]图|给我[一]?张图|整[一]?张图|来一张|"
    # 「来张测试图 / 来张赛博朋克夜景」：张后面直接跟画面。
    # 「来个」太容易误伤（来个苹果），只在后面确实带着「图」时才认。
    r"(?:来|发|给|整)张(?!表情)(?![「『“\"图])|"
    r"(?:来|发|给|整)个(?=.+图)(?!表情)"
    r")"
)

# 「画一张 / 画个 / 画一下」里的量词是在说「来张图」。
# 「一只猫」这类宾语量词要留在画面描述里，所以不用 只/条 当动词的一部分。
_VERB_RE = re.compile(
    r"(?:帮我|给我|替我|请你|求你|能不能够?|可以不可以|可以|再|想要?|随便)?"
    r"(?:"
    r"画一?(?:张|幅|下)|画张|画个|"
    r"给我画|帮我画|替我画|"
    r"生成一?(?:张|个|幅)?(?:图|图片|照片|插画|海报)?"
    r"|生一?(?:张|个)图|生张图|生个图|"
    r"做一?(?:张|个)(?:图|图片)|做张图|"
    r"出一?(?:张|个)(?:图|图片)|出张图|"
    r"绘制|"
    r"画(?=一?(?:只|条|个|位|匹|头|朵|棵|座|辆|艘|杯|碗|盘|堆|群|片|块|颗|根|件))"
    r")"
)

# 「生成代码」不是生图。
_GENERATE_NON_IMAGE_RE = re.compile(
    r"生成(?:一?(?:张|个|份|段|篇))?(?:代码|表格|名单|报告|文档|函数|密钥|密钥对|sql|SQL)"
)

_EN_VERB_RE = re.compile(
    r"\b(?:"
    r"(?:please\s+)?draw(?:\s+me)?(?:\s+an?)?(?:\s+image|\s+picture|\s+pic)?(?:\s+of)?"
    r"|(?:please\s+)?generate(?:\s+me)?(?:\s+an?\s+)?(?:image|picture|pic)(?:\s+of)?"
    r"|imagine(?:\s+an?\s+)?(?:image|picture|pic)(?:\s+of)?"
    r"|imagine\s+an?\s+"
    r")\b",
    re.I,
)

_LEADING_JUNK_RE = re.compile(
    r"^(?:的|个|张|一个|一张|一幅|一下|一下下|看看|出来|出来看看|给我|帮我|你|您)+"
)
_TRAILING_JUNK_RE = re.compile(
    r"(?:吧|呗|啊|呀|嘛|呢|哦|哈|嗯|谢谢|拜托|请|求你了|"
    r"看一看|看一眼|看看下|瞧瞧|瞧看|看看|看下|给我|给我们|让我|让我们)+$"
)
_WEAK_PROMPT_RE = re.compile(
    r"^(?:这个|那个|一张|一下|一个|看看|看下|出来|出来看看|图|图片|"
    r"图啊|图呀|个图|一张图|这个图|那个图|图看下|图看看|图瞧瞧|"
    r"一张图看下|个图看下|张图|你|我|您|咱们|我们|什么样|"
    r"那|那么|那就|那你|你就|那你就|麻烦你|请你)$"
)
# 「再」「同样的」是在说再来一张，不是画面本身。
_FOLLOWUP_FILLER_RE = re.compile(
    r"^(?:再|再来|再画|同样的|一样的|同样|一样|随便)$"
)
_PARTICLE_RE = re.compile(
    r"^(?:吧|呗|啊|呀|嘛|呢|哦|哈|嗯|谢谢|拜托|请|求你了|看看)+$"
)
_NEED_TEXT_RE = re.compile(
    r"怎么|怎样|如何|为什么|为啥|是不是|行不行|对不对|什么意思|"
    r"解释|说明一下|帮我看|帮我改|这题|报错|代码怎么|"
    r"另外|还有|对了|顺便"
)
_EXPLAIN_TOPIC_RE = re.compile(
    r"(?:说明|解释|讲解).{0,24}(?:算法|原理|步骤|代码|公式|定理|流程)|"
    r"(?:算法|原理|步骤|代码|公式|定理).{0,12}(?:说明|解释|讲解)"
)
_TRAIL_SPLIT_RE = re.compile(r"(?:另外|还有啊?|对了|顺便)[,，;；]?")
_FOLLOWUP_ASK_RE = re.compile(
    r"(?:帮我|给我|替我|请你|求你|能不能够?|可以|想要?|随便)?"
    r"(?:"
    r"再(?:来|发|给|整|画|生成|做|出)[张个一]张?(?:图|图片)?"
    r"|(?:来|发|给|整)[张一]张?(?:图|图片)?"
    r"|(?:来|发|给|整)个(?:图|图片)"
    r")"
    r"(?:同样的|一样的|同样|一样)?"
)

# 「不要实拍 / 用画的」是约束，不是画面主体。
_STYLE_CHUNK_RE = re.compile(
    r"(?:，|,|。|；|;|、)?"
    r"(?:请)?(?:你|给我)?"
    r"(?:"
    r"(?:不要|别|不是|不用|别用|别当|不要用|不要当|不要写成|别写成)"
    r"(?:是|成|为)?"
    r"(?:实拍|照片|真实照片|实物照片|现实照片|写实照片|实景)"
    r"(?:的?(?:图|照片|图片))?"
    r"|(?:用画的|画出来(?:就可以|就行|吧)?|要插画|要手绘|要漫画|要卡通)"
    r")"
)

# 「给我个图看看」这类找图套话，不当成话题，也不当成画面。
_LOOK_FOR_PIC_RE = re.compile(
    r"(?:帮我|给我|替我|请你|求你|能不能够?|可以|想要?)?"
    r"(?:给|发|来|看).{0,6}图(?:看看|瞧看|瞧瞧)?"
    r"|看看图|有(?:没有)?图吗|有图没"
)

_HISTORY_LABEL_RE = re.compile(r"^[^：\n]{1,40}：")
_META_ASSISTANT_RE = re.compile(
    r"已按描述生成并发送一张图|从图库里挑|只能发图库|表情包"
)


def _wants_sticker(raw: str) -> bool:
    return bool(_STICKER_QUOTED_RE.search(raw) or re.search(r"[来发][张个]表情", raw))


def _asks_for_other_content(raw: str) -> bool:
    return bool(_GENERATE_NON_IMAGE_RE.search(raw) and not re.search(r"图|图片|照片|插画|海报", raw))


def extract_image_prompt(text: str) -> str | None:
    """若这句是在请生成一张新图，返回画面描述；否则返回 None。

    「再来一张」「来一张」这种没有新描述的，返回 None，由 is_image_followup 判断。
    """
    raw = " ".join((text or "").split())
    if not raw:
        return None

    match = _VERB_RE.search(raw) or _EN_VERB_RE.search(raw)
    if not match and not _STICKER_QUOTED_RE.search(raw):
        match = _GENERIC_PIC_RE.search(raw)
    if not match or _asks_for_other_content(raw):
        return None
    # 「不要生成 / 别画」不是在请生图。
    if re.search(r"(?:不要|别|不是)$", raw[: match.start()].rstrip()):
        return None
    # 通常先说动词再说画面。如果后面只剩套话，再看前面有没有“一只猫，来张图”里的主题。
    return _scene_from_text(raw[match.end():], cut_question=True) or _scene_from_text(
        raw[:match.start()], cut_question=True
    )


def _followup_words(raw: str) -> bool:
    """只判断续画措辞。调用方已提取过画面时可以直接复用。"""
    return bool(_FOLLOWUP_ASK_RE.search(raw)) and not _wants_sticker(raw)


def is_image_followup(text: str) -> bool:
    """这句是在要「再来一张」，而且没有给出新的画面描述。"""
    raw = " ".join((text or "").split())
    return _followup_words(raw) and not extract_image_prompt(raw)


def needs_chat_reply(text: str) -> bool:
    """除了要图，这句里是否还有需要用文字接的话。

    只是「画一只猫」「来张图，星空下的公路」就只发图；
    还夹着提问、解释要求或别的闲聊时，先回一句再发图。
    """
    raw = own_ask_text(text)
    prompt = extract_image_prompt(raw)
    follow = not prompt and _followup_words(raw)
    bare = not (prompt or follow) and is_bare_draw_ask(raw)
    if not (prompt or follow or bare or is_image_edit_ask(raw)):
        return False
    if _EXPLAIN_TOPIC_RE.search(raw) or _NEED_TEXT_RE.search(raw):
        return True
    if prompt:
        remainder = _remainder_after_image_ask(raw, prompt)
    elif follow:
        remainder = _clean_prompt(_FOLLOWUP_ASK_RE.sub(" ", raw))
        if remainder and _FOLLOWUP_FILLER_RE.match(remainder):
            remainder = ""
    elif bare:
        remainder = _clean_prompt(_VERB_RE.sub(" ", _EN_VERB_RE.sub(" ", raw)))
        remainder = _strip_style_chunks(remainder)
        if remainder and (_WEAK_PROMPT_RE.match(remainder) or _FOLLOWUP_FILLER_RE.match(remainder)):
            remainder = ""
    else:
        # 纯改图说明本身不要再拆出「剩余文字」去回一句。
        remainder = ""
    return bool(remainder and not _PARTICLE_RE.match(remainder))


def turn_note(prompt: str, *, edited: bool = False) -> str:
    """塞进模型本轮提示，避免它说发不了图或用文字假装已经发出。"""
    desc = " ".join((prompt or "").split())[:120]
    if edited:
        lead = (
            "对方这句是在请你按已有的参考图修改或再生成，不是要表情包。"
            f"系统随后会按这个说明另发一张改好的图：{desc}"
        )
    else:
        lead = (
            "对方这句是在请你生成一张新图，不是要表情包。"
            f"系统随后会按这个描述另发一张生成的图：{desc}"
        )
    return (
        lead
        + "你先用正常语气回一句，可以短，但必须有文字，不要只表示要发图。"
        "如果对方同时还问了别的事，先把事答完，再带一句图的反应即可。"
        "不要说发不了图，不要用文字假装图已经发出，不要写 [STICKER:]。"
    )


def is_ambiguous_image_ask(text: str) -> bool:
    """只说“来一张”，需要确认是生图还是表情包。引用内容和本人的话分开判断。"""
    return is_image_followup(text) and not is_bare_draw_ask(text)




_OWN_ASK_RE = re.compile(r"【这条消息】\s*(.*)\Z", re.S)

# 「把这张图的大字改成小」「按这张生成夜景」：有参考图时走改图。
_EDIT_ASK_RE = re.compile(
    r"(?:"
    r"把这[张个幅]|把这个图|把那[张个幅]|把该[张个幅]|"
    r"把图[里中的上]|把字|把文字|把标题|"
    r"(?:这|那|该)[张个幅](?:图|图片|照片|表情)?"
    r".{0,24}(?:改|换|修|变|加|去|删)|"
    r"改成|改为|改一下|改改|换成|换掉|"
    r"修一下|修修|修图|[pP]一下|"
    r"(?:给|帮|为)这[张个幅]|"
    r"按这[张个幅]|根据这[张个幅]|基于这[张个幅]|"
    r"用这[张个幅]|参照这[张个幅]|以这[张个幅]|"
    r"按这个(?:风格|画风)|用这个(?:风格|画风)|"
    r"edit this|change the text|change this"
    r")",
    re.I,
)
# 明显在说别的事，不要当成改图。
_EDIT_FALSE_RE = re.compile(
    r"画风好怪|改不了|帮我改代码|改代码|改作业|改程序|"
    r"作业怎么改|改bug|改 Bug",
    re.I,
)


def own_ask_text(text: str) -> str:
    """若 collect_chat 包了引用/图片说明，只取对方这句正文。"""
    raw = text or ""
    match = _OWN_ASK_RE.search(raw)
    if match:
        return " ".join((match.group(1) or "").split())
    return " ".join(raw.split())


def is_image_edit_ask(text: str) -> bool:
    """对方是在要求按已有的图修改或再生成，而不是只要表情包。"""
    raw = own_ask_text(text)
    if not raw or _wants_sticker(raw) or _EDIT_FALSE_RE.search(raw):
        return False
    if re.search(r"(?:不要|别|不是)(?:改|生成|生图|画)", raw):
        return False
    return bool(_EDIT_ASK_RE.search(raw))


def extract_edit_prompt(text: str) -> str | None:
    """有参考图时，抽出改图或按图生成的说明。

    普通「画一只猫」仍用 extract_image_prompt 的画面描述；
    「把大字改成小」这类没有生图动词的，返回整句修改说明。
    「再来一张」这种跟图续画，返回一条保持风格的默认说明。
    """
    raw = own_ask_text(text)
    if not raw:
        return None
    if is_image_edit_ask(raw):
        value = raw.strip(" ,，.。!！?？;；、")
        value = _TRAILING_JUNK_RE.sub("", value)
        value = " ".join(value.split()).strip(" ,，.。!！?？;；、")
        return value or raw
    scene = extract_image_prompt(raw)
    if scene:
        return scene
    if _followup_words(raw):
        return "再生成一张，尽量保持参考图的构图、主体和风格"
    return None


def resolve_image_request(
    text: str,
    *,
    has_source_image: bool,
    context_topic: str | None = None,
) -> tuple[str | None, bool]:
    """决定这一句要不要生图/改图。

    返回 (画面或修改说明, 是否按参考图修改)。
    有参考图时，「来一张」不再去反问是生图还是表情包，而是按这张图再生成。
    「你画个图啊，不要实拍」这种没有新画面的，沿用最近话题。
    """
    raw = own_ask_text(text)
    if not raw:
        return None, False
    if has_source_image:
        prompt = extract_edit_prompt(raw)
        if prompt:
            return prompt, True
        return None, False
    prompt = extract_image_prompt(raw)
    if prompt:
        return prompt, False
    topic = " ".join((context_topic or "").split())
    if topic and is_bare_draw_ask(raw):
        return topic, False
    return None, False


def is_bare_draw_ask(text: str) -> bool:
    """明确要画一张，但这句里没有可用的画面描述。"""
    raw = own_ask_text(text)
    if not (_VERB_RE.search(raw) or _EN_VERB_RE.search(raw)):
        return False
    if _wants_sticker(raw) or _asks_for_other_content(raw) or _FOLLOWUP_ASK_RE.search(raw):
        return False
    return not extract_image_prompt(raw)


def polish_imagine_prompt(scene: str, raw_text: str = "") -> str:
    """给上游补上约束：别写成实拍、别往画面上写字、别改成无关幻想场景。"""
    subject = " ".join((scene or "").split())
    if not subject:
        return subject
    raw = " ".join(((raw_text or "") + " " + subject).split())
    bits = [subject]
    if re.search(r"(?:不要|别|不是|不用).{0,8}(?:实拍|照片)", raw):
        bits.append("插画，不要写成实拍照片")
    if not re.search(r"文字|字幕|标题|对白|对话框|气泡|写上|写着|配字|标语|招牌", raw):
        bits.append("画面里不要出现任何文字、字幕、标题、对话框或提示词")
    bits.append("只画所描述的主体和细节，不要改成无关的奇幻、幻想或其他场景")
    return "，".join(bits)


def _history_topic(role: str, content: str, current: str) -> str | None:
    """只提取可用的画面描述，过滤本轮请求、确认话术和泛指图片的追问。"""
    raw = _HISTORY_LABEL_RE.sub("", own_ask_text(str(content or ""))).strip()
    if not raw or " ".join(raw.split()) == current:
        return None
    if role == "assistant" and _META_ASSISTANT_RE.search(raw):
        return None
    if is_bare_draw_ask(raw) or is_image_followup(raw):
        return None
    scene = extract_image_prompt(raw)
    if scene:
        return scene
    if _LOOK_FOR_PIC_RE.search(raw):
        raw = _usable_prompt(_LOOK_FOR_PIC_RE.sub(" ", raw))
        if not raw:
            return None
        scene = extract_image_prompt(raw)
        if scene:
            return scene
    cleaned = _usable_prompt(raw)
    return cleaned[:120] if cleaned else None


def topic_from_recent_messages(
    messages: list[tuple[str, str]],
    *,
    current: str = "",
    limit: int = 8,
) -> str | None:
    """优先查看用户原话，再看助手回复。每组都从最近一条开始找画面主题。"""
    current_norm = " ".join((current or "").split())
    rows = list(messages or [])[-max(1, limit):]
    for prefer_user in (True, False):
        for item in reversed(rows):
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                continue
            role, content = item
            if (role == "user") != prefer_user:
                continue
            scene = _history_topic(role, content, current_norm)
            if scene:
                return scene
    return None

_CONFIRM_GENERATE_RE = re.compile(
    r"生图|生成|新图|再生成|再画|刚才那张|上一张|按刚才|要生成|画一张|imagine"
)
_CONFIRM_STICKER_RE = re.compile(r"表情包|图库|贴纸|库存|随机表情|要表情|^表情$")
_NEGATE_GENERATE_RE = re.compile(r"(不要|别|不是)(生图|生成|新图)")
_UNRELATED_RE = re.compile(
    r"怎么|怎样|如何|为什么|为啥|是不是|行不行|今天吃|这题|报错|代码|什么意思|\?|？"
)


def parse_confirm_reply(
    text: str,
    *,
    last_prompt: str | None = None,
) -> tuple[str, str | None]:
    """解读对「生图还是表情包」这句确认的回答。

    返回 (动作, 画面描述)。动作是 generate / sticker / need_scene / unclear / unrelated。
    """
    raw = own_ask_text(text)
    if not raw:
        return "unclear", None

    scene = extract_image_prompt(raw)
    if scene:
        return "generate", scene

    negated = bool(_NEGATE_GENERATE_RE.search(raw))
    want_generate = bool(_CONFIRM_GENERATE_RE.search(raw)) and not negated
    want_sticker = bool(_CONFIRM_STICKER_RE.search(raw)) or negated

    if want_generate and want_sticker:
        return "unclear", None
    if want_sticker:
        return "sticker", None
    if want_generate or is_bare_draw_ask(raw) or _followup_words(raw):
        # 明确选择生成时，优先使用同句补充的新画面，否则沿用上次画面。
        prompt = _usable_prompt(_CONFIRM_GENERATE_RE.sub(" ", raw)) if want_generate else None
        prompt = prompt or last_prompt
        return ("generate", prompt) if prompt else ("need_scene", None)

    if len(raw) <= 40 and not _UNRELATED_RE.search(raw) and not _PARTICLE_RE.match(raw):
        scene = _usable_prompt(raw)
        if scene:
            return "generate", scene
    return "unrelated", None



# 「鸡爪长什么样」里的问法不是画面本身。
_TOPIC_QUESTION_RE = re.compile(
    r"(?:到底)?(?:都)?(?:是)?长什么样(?:子)?(?:的)?$"
    r"|(?:到底)?(?:都)?是什么样(?:子)?(?:的)?$"
    r"|怎么画(?:啊|呀|呢)?$"
)
# 「画个图，一只猫」里开头的「图」只是量词残留。
_LEADING_PIC_WORD_RE = re.compile(r"^(?:图|图片|照片)[,，.。!！?？;；、\s]+")


def _scene_from_text(text: str, *, cut_question: bool = False) -> str | None:
    value = _clean_prompt(text)
    if cut_question:
        value = _cut_trailing_question(value)
        value = _TOPIC_QUESTION_RE.sub("", value)
        value = " ".join(value.split()).strip(" ,，.。!！?？;；、")
    return _usable_prompt(value)


def _usable_prompt(text: str) -> str | None:
    value = _clean_prompt(text)
    if not value or _WEAK_PROMPT_RE.match(value) or _FOLLOWUP_FILLER_RE.match(value):
        return None
    return value


def _strip_style_chunks(text: str) -> str:
    value = _STYLE_CHUNK_RE.sub("，", text or "")
    return " ".join(value.split()).strip(" ,，.。!！?？;；、")


def _clean_prompt(text: str) -> str:
    value = " ".join((text or "").split()).strip(" ,，.。!！?？;；、")
    quoted = re.search(r"[「『“\"](.+?)[」』”\"]", value)
    if quoted and len(quoted.group(1).strip()) >= 2:
        value = quoted.group(1)
    value = _strip_style_chunks(value)
    value = _LEADING_JUNK_RE.sub("", value)
    value = _LEADING_PIC_WORD_RE.sub("", value)
    value = _TRAILING_JUNK_RE.sub("", value)
    return " ".join(value.split()).strip(" ,，.。!！?？;；、")


def _cut_trailing_question(text: str) -> str:
    if not text:
        return text
    parts = _TRAIL_SPLIT_RE.split(text, maxsplit=1)
    if len(parts) == 2:
        head = _clean_prompt(parts[0])
        if head:
            return head
    return text


def _remainder_after_image_ask(raw: str, prompt: str) -> str:
    text = raw
    for pat in (_VERB_RE, _EN_VERB_RE, _GENERIC_PIC_RE):
        text = pat.sub(" ", text)
    if prompt and prompt in text:
        text = text.replace(prompt, " ", 1)
    text = _TRAIL_SPLIT_RE.sub(" ", text)
    text = _clean_prompt(text)
    if text and _FOLLOWUP_FILLER_RE.match(text):
        return ""
    return text
