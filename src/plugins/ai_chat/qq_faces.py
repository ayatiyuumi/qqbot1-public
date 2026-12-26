"""QQ 表情：出站回应标记解析 + 入站表情段转成可读中文。

出站：解析模型末尾的 [QQ_FACE:xxx] 标记；handlers.py 再调用 NapCat 贴表情。
入站：把 face / mface / 表情类 json 卡片整理成「[表情：笑哭]」这类文字，
供 message_parser、群上下文和提及渲染使用，避免模型只看到 [json]/[表情]。
"""

import json
import re
from typing import Any


# 只允许这些已知的 QQ 表情 ID。模型不能自行指定数字 ID 或拼 CQ 码。
# 选择偏可爱、柔和的表情；ID 对照 QQ 官方表情表：
# 来源（QSid，与 NapCat/LLOneBot set_msg_emoji_like 一致）：
# - QQ 官方：https://bot.q.qq.com/wiki/develop/api-v2/openapi/emoji/model.html
# - Koishi：https://github.com/WhiteBr1ck/koishi-plugin-emoji-like
# - NapCat QSid：https://github.com/FloranceYeh/astrbot_plugin_qmessageq (faces.py)
# 注意：eya46/ShadowBot 的 reaction 表是另一套 IQLid，不可混用
FACE_IDS = {
    # 亲昵 / 可爱（官方 Emoji 列表 + Koishi emoji-like）
    "cute": "21",       # 可爱
    "heart": "66",      # 爱心
    "love": "319",      # 比心
    "hug": "222",       # 抱抱
    "happy": "290",     # 敲开心
    "cat": "307",       # 喵喵
    "shy": "6",         # 害羞
    "expect": "294",    # 期待
    "wave": "129",      # 挥手
    "celebrate": "320", # 庆祝
    "clap": "99",       # 鼓掌
    "cheer": "144",     # 喝彩
    "kiss": "109",      # 左亲亲
    "thumbsup": "76",   # 赞
    "like": "201",      # 点赞
    "ok": "124",        # OK
    # 地狱梗 / 离谱（截图那种「这也太地狱了」）
    "laugh": "182",     # 笑哭
    "smirk": "20",      # 偷笑
    "sideeye": "178",   # 斜眼笑
    "facepalm": "264",  # 捂脸
    "spicy": "265",     # 辣眼睛
    "brainache": "262", # 脑阔疼
    "crack": "357",     # 裂开（NapCat face_config / AstrBot）
    "evil": "101",      # 坏笑
    "shock": "0",       # 惊讶
    "scare": "26",      # 惊恐
    "speechless": "270",# emm
    "awkward": "10",    # 尴尬
    "sweat": "27",      # 流汗
    "helpless": "174",  # 无奈
    "tears": "173",     # 泪奔
    "question": "268",  # 问号脸
    "observe": "269",   # 暗中观察
    "hehe": "272",      # 呵呵哒
    "watch": "271",     # 吃瓜
    "doge": "179",      # doge
    "ohyo": "266",      # 哦哟
    "bald": "267",      # 头秃
    "pity": "111",      # 可怜
    "sleepy": "8",      # 睡
    "angry": "326",     # 生气
    "no": "123",        # NO
}

# 旧标记兼容；提示词里用新名字。
_LEGACY_ALIASES = {
    "grin": "laugh",
    "smile": "cute",
    "cry": "hug",
    "sad": "hug",
    "confused": "speechless",
    "applause": "clap",
    "bye": "wave",
    "hell": "facepalm",
    "lol": "laugh",
    "wow": "shock",
    "cringe": "spicy",
    "bruh": "facepalm",
    "wtf": "question",
    "rip": "helpless",
    "fire": "spicy",
    "based": "thumbsup",
    "pog": "like",
}

TEXT_INSTRUCTION = "请用自然的文字回答，不使用 emoji、装饰性图标或 CQ 码；可以自然地使用少量颜文字。"

REACTION_INSTRUCTION = (
    "请用自然口语文字回答，不使用 emoji、装饰性图标或 CQ 码。"
    "可以按语境自然地使用标点与口语词。"
    "若在群聊：回答末尾加一个表情回应标记，系统会用来给用户的原消息贴 QQ 原生表情（消息下方的 reaction），不是把表情画进文字里。"
    "默认请用 [QQ_FACE:none]：普通闲聊、问答说明、语气平淡时不要贴表情。"
    "只在气氛明确、贴一下更自然时，选一个例如："
    "离谱/地狱笑话/破防离谱 → [QQ_FACE:facepalm] 捂脸、[QQ_FACE:spicy] 辣眼睛、[QQ_FACE:laugh] 笑哭、[QQ_FACE:smirk] 偷笑、[QQ_FACE:crack] 裂开、[QQ_FACE:brainache] 脑阔疼；"
    "吃瓜旁观 → [QQ_FACE:watch] 吃瓜、[QQ_FACE:observe] 暗中观察；"
    "懵 → [QQ_FACE:speechless] emm、[QQ_FACE:question] 问号脸、[QQ_FACE:awkward] 尴尬、[QQ_FACE:sweat] 流汗、[QQ_FACE:helpless] 无奈；"
    "真的开心 → [QQ_FACE:happy]、[QQ_FACE:laugh]；感谢祝福 → [QQ_FACE:love]、[QQ_FACE:cute]、[QQ_FACE:shy]、[QQ_FACE:thumbsup]；"
    "安慰 → [QQ_FACE:hug]；告别 → [QQ_FACE:wave]；庆祝 → [QQ_FACE:celebrate]、[QQ_FACE:clap]、[QQ_FACE:cheer]；"
    "备选还有：[QQ_FACE:heart] [QQ_FACE:cat] [QQ_FACE:expect] [QQ_FACE:sideeye] [QQ_FACE:scare] [QQ_FACE:doge] [QQ_FACE:hehe] [QQ_FACE:evil] [QQ_FACE:tears] [QQ_FACE:ohyo] [QQ_FACE:bald] [QQ_FACE:like] [QQ_FACE:ok]。"
    "简短回复可与短语境搭配，如「这也太地狱了」配捂脸/笑哭；不要为了贴表情硬写长句。"
    "不要每条都贴；不要连续多条同一表情；拿不准就用 [QQ_FACE:none]。"
    "标记必须单独放在回答最后，不要夹在中间，也不要解释标记本身。"
)

# 模型有时把标记直接接在最后一句后面；只看整段回答的末尾即可。
# 两拍回复会把标记放在第一拍末尾，后面还有空行和第二拍。
# 正文中间、后面还接着同一句的相同字符串不当成控制标记。
_FACE_SUFFIX = re.compile(r"\[QQ_FACE:([a-z]+)\][ \t\r\n]*\Z")
_FACE_BEFORE_GAP = re.compile(r"\[QQ_FACE:([a-z]+)\][ \t]*(?=\n[ \t]*\n)")

def split_reply(raw: str) -> tuple[str, str | None]:
    """移除模型的末尾标记，返回纯文字及白名单中的表情 ID。"""
    match = _FACE_SUFFIX.search(raw)
    if match is not None:
        text = raw[:match.start()].rstrip()
    else:
        gaps = list(_FACE_BEFORE_GAP.finditer(raw))
        if not gaps:
            return raw, None
        match = gaps[-1]
        text = (raw[:match.start()].rstrip() + raw[match.end():]).strip()
    name = match.group(1)
    face_id = FACE_IDS.get(_LEGACY_ALIASES.get(name, name))
    if not text:
        # 模型只给标记时也不把内部标记泄露到 QQ 聊天里。
        return "嗯，我在听。", face_id
    return text, face_id


# 顺序也是优先级。先看强烈语气，再看单句提示，最后才判断双方是否在呼应。
_STRONG_TONES = ("地狱", "破防", "离谱", "笑死", "无语", "太惨", "逆天", "抽象", "绷不住", "草")
_STRONG_REACTIONS = (
    ("spicy", ("辣眼睛", "太惨", "逆天", "裂开")),
    ("brainache", ("脑阔疼", "头疼", "头秃")),
    ("laugh", ("笑死", "草", "绷不住")),
)
_SINGLE_REACTIONS = (
    ("watch", ("吃瓜", "围观", "看戏")),
    ("observe", ("暗中观察", "观察")),
    ("hehe", ("呵呵",)),
    ("speechless", ("emm", "无语", "沉默", "没法说")),
    ("question", ("？？", "啥意思", "什么意思", "问号")),
    ("shock", ("哈？", "震惊", "卧槽", "我靠", "天哪")),
    ("helpless", ("无奈", "没办法", "算了")),
)
_PAIRED_REACTIONS = (
    ("love", ("恭喜", "祝福"), ("恭喜", "谢谢", "祝福", "开心")),
    ("love", ("谢谢", "感谢"), ("不客气", "不用谢", "应该", "收到")),
    ("laugh", ("哈哈", "太好笑", "笑死"), ("哈哈", "呵呵", "笑死", "太可", "笑")),
    ("wave", ("再见", "拜拜", "晚安"), ("再见", "拜拜", "晚安", "好梦")),
    ("thumbsup", ("666", "牛", "厉害", "强"), ("牛", "厉害", "确实", "强", "👍", "赞")),
)


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def fallback_reaction(user_text: str, reply: str) -> str | None:
    """模型漏标记时，只给语气明确的短对话补一个回应。"""
    if len(user_text) > 160:
        return None
    blob = f"{user_text}\n{reply}"
    # “辣眼睛”单独出现时只认回复侧，用户原文仍需另一个强烈语气词触发。
    if _contains_any(blob, _STRONG_TONES) or "辣眼睛" in reply:
        for face, words in _STRONG_REACTIONS:
            if _contains_any(blob, words):
                return FACE_IDS[face]
        return FACE_IDS["facepalm"]

    for face, words in _SINGLE_REACTIONS:
        if _contains_any(blob, words):
            return FACE_IDS[face]
    for face, user_words, reply_words in _PAIRED_REACTIONS:
        if _contains_any(user_text, user_words) and _contains_any(reply, reply_words):
            return FACE_IDS[face]
    return None


def should_skip_reaction_for_cooldown(
    *,
    last_react_monotonic: float | None,
    now_monotonic: float,
    cooldown_seconds: float,
) -> bool:
    """同一会话里短时间刚贴过，就跳过，避免刷屏。"""
    if last_react_monotonic is None or cooldown_seconds <= 0:
        return False
    return (now_monotonic - last_react_monotonic) < cooldown_seconds

# 入站：把收到的表情段变成模型能懂的中文描述

# 系统表情 ID → 中文名。覆盖官方机器人文档列出的常用项，并补一批经典旧表情。
# 未知 ID 仍输出「表情#编号」，绝不把原始 JSON / raw 字段塞进提示词。
FACE_NAMES: dict[str, str] = {
    "0": "惊讶", "1": "撇嘴", "2": "色", "3": "发呆", "4": "得意", "5": "流泪",
    "6": "害羞", "7": "闭嘴", "8": "睡", "9": "大哭", "10": "尴尬", "11": "发怒",
    "12": "调皮", "13": "呲牙", "14": "微笑", "15": "难过", "16": "酷", "18": "抓狂",
    "19": "吐", "20": "偷笑", "21": "可爱", "22": "白眼", "23": "傲慢", "24": "饥饿",
    "25": "困", "26": "惊恐", "27": "流汗", "28": "憨笑", "29": "悠闲", "30": "奋斗",
    "31": "咒骂", "32": "疑问", "33": "嘘", "34": "晕", "35": "折磨", "36": "衰",
    "37": "骷髅", "38": "敲打", "39": "再见", "41": "发抖", "42": "爱情", "43": "跳跳",
    "46": "猪头", "49": "拥抱", "53": "蛋糕", "54": "闪电", "55": "炸弹", "56": "刀",
    "59": "便便", "60": "咖啡", "63": "玫瑰", "64": "凋谢", "66": "爱心", "67": "心碎",
    "69": "礼物", "74": "太阳", "75": "月亮", "76": "赞", "77": "踩", "78": "握手",
    "79": "胜利", "85": "飞吻", "86": "怄火", "89": "西瓜", "96": "冷汗", "97": "擦汗",
    "98": "抠鼻", "99": "鼓掌", "100": "糗大了", "101": "坏笑", "102": "左哼哼",
    "103": "右哼哼", "104": "哈欠", "106": "委屈", "109": "左亲亲", "111": "可怜",
    "116": "示爱", "118": "抱拳", "119": "勾引", "120": "拳头", "122": "爱你",
    "123": "NO", "124": "OK", "125": "转圈", "129": "挥手", "144": "喝彩",
    "147": "棒棒糖", "171": "茶", "173": "泪奔", "174": "无奈", "175": "卖萌",
    "176": "小纠结", "178": "斜眼笑", "179": "doge", "180": "惊喜", "181": "骚扰",
    "182": "笑哭", "183": "我最美", "201": "点赞", "203": "托脸", "212": "托腮",
    "214": "啵啵", "219": "蹭一蹭", "222": "抱抱", "227": "拍手", "232": "佛系",
    "240": "喷脸", "243": "甩头", "246": "加油抱抱", "262": "脑阔疼", "264": "捂脸",
    "265": "辣眼睛", "266": "哦哟", "267": "头秃", "268": "问号脸", "269": "暗中观察",
    "270": "emm", "271": "吃瓜", "272": "呵呵哒", "273": "我酸了", "277": "汪汪",
    "278": "汗", "281": "无眼笑", "282": "敬礼", "284": "面无表情", "285": "摸鱼",
    "287": "哦", "289": "睁眼", "290": "敲开心", "293": "摸锦鲤", "294": "期待",
    "297": "拜谢", "298": "元宝", "299": "牛啊", "305": "右亲亲", "306": "牛气冲天",
    "307": "喵喵", "314": "仔细分析", "315": "加油", "318": "崇拜", "319": "比心",
    "320": "庆祝", "322": "拒绝", "324": "吃糖", "326": "生气",

    # 下列 ID 来自 NapCat face_config / AstrBot faces.py（QSid），补官方短表未列项
    "105": "鄙视", "107": "快哭了", "108": "阴险", "110": "吓", "112": "菜刀",
    "114": "篮球", "121": "差劲", "137": "鞭炮", "146": "爆筋", "148": "喝奶",
    "169": "手枪", "172": "眨眼睛", "177": "喷血", "185": "羊驼", "187": "幽灵",
    "193": "大笑", "194": "不开心", "198": "呃", "200": "求求", "202": "无聊",
    "206": "害怕", "210": "飙泪", "211": "我不看", "215": "糊脸", "216": "拍头",
    "217": "扯一扯", "218": "舔一舔", "221": "顶呱呱", "223": "暴击", "224": "开枪",
    "225": "撩一撩", "226": "拍桌", "229": "干杯", "230": "嘲讽", "231": "哼",
    "233": "掐一掐", "235": "颤抖", "237": "偷看", "238": "扇脸", "239": "原谅",
    "241": "生日快乐", "244": "扔狗", "263": "沧桑", "283": "狂笑", "286": "魔鬼笑",
    "288": "请", "292": "让我康康", "295": "拿到红包", "300": "胖三斤", "301": "好闪",
    "302": "左拜年", "303": "右拜年", "311": "打call", "312": "变形", "317": "菜汪",
    "323": "嫌弃", "325": "惊吓", "332": "举牌牌", "333": "烟花", "334": "虎虎生威",
    "336": "豹富", "337": "花朵脸", "338": "我想开了", "339": "舔屏", "341": "打招呼",
    "342": "酸Q", "343": "我方了", "344": "大怨种", "345": "红包多多", "346": "你真棒棒",
    "347": "大展宏兔", "348": "福萝卜", "349": "坚强", "350": "贴贴", "351": "敲敲",
    "352": "咦", "353": "拜托", "354": "尊嘟假嘟", "355": "耶", "356": "666",
    "357": "裂开",
}

_EMOJI_CODE_NAMES: dict[str, str] = {
    "9728": "晴天", "9749": "咖啡", "9786": "可爱", "10024": "闪光", "10060": "错误",
    "10068": "问号", "127801": "玫瑰", "127817": "西瓜", "127822": "苹果",
    "127827": "草莓", "127836": "拉面", "127838": "面包", "127847": "刨冰",
    "127866": "啤酒", "127867": "干杯", "127881": "庆祝", "128027": "虫",
    "128046": "牛", "128051": "鲸鱼", "128053": "猴", "128074": "拳头",
    "128076": "好的", "128077": "厉害", "128079": "鼓掌", "128147": "爱心",
    "128157": "礼物", "128164": "睡觉", "128170": "肌肉", "128293": "火",
    "128513": "呲牙", "128514": "激动", "128516": "高兴", "128522": "嘿嘿",
    "128524": "羞涩", "128527": "哼哼", "128530": "不屑", "128531": "汗",
    "128532": "失落", "128536": "飞吻", "128538": "亲亲", "128540": "淘气",
    "128541": "吐舌", "128557": "大哭", "128560": "紧张", "128563": "瞪眼",
}


def face_name(face_id: Any) -> str:
    """把表情 ID（数字或 Unicode 码点）翻成中文名；未知则带编号。"""
    key = str(face_id or "").strip()
    if not key:
        return ""
    if key in FACE_NAMES:
        return FACE_NAMES[key]
    if key in _EMOJI_CODE_NAMES:
        return _EMOJI_CODE_NAMES[key]
    if key.isdigit() and int(key) >= 128512:
        try:
            return chr(int(key))
        except (ValueError, OverflowError):
            pass
    return f"表情#{key}"


def describe_face_id(face_id: Any) -> str:
    """统一的表情占位，例如 [表情：笑哭]。"""
    name = face_name(face_id)
    return f"[表情：{name}]" if name else "[表情]"


def _clean_summary(value: Any) -> str:
    """去掉方括号包装，压成一行短标签。"""
    if value is None:
        return ""
    text = " ".join(str(value).replace("\r", " ").replace("\n", " ").split()).strip()
    if len(text) >= 2 and text[0] == "[" and text[-1] == "]":
        text = text[1:-1].strip()
    return text[:40]


def _parse_json_payload(data: Any) -> dict:
    """解开 json 消息段里的 data 字段（可能是字符串或字典）。"""
    if not isinstance(data, dict):
        return {}
    value = data.get("data", data)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            try:
                value = json.loads(raw.encode("utf-8").decode("unicode_escape"))
            except (TypeError, ValueError, UnicodeDecodeError):
                return {}
    return value if isinstance(value, dict) else {}


def _walk_strings(value: Any, *, depth: int = 0) -> list[str]:
    """浅层收集 JSON 里的字符串，用于猜表情名。"""
    if depth > 6:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, dict):
        out: list[str] = []
        for child in value.values():
            out.extend(_walk_strings(child, depth=depth + 1))
        return out
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for child in value:
            out.extend(_walk_strings(child, depth=depth + 1))
        return out
    return []


def _json_looks_like_emoji(card: dict) -> bool:
    """根据 app / 字段名判断这张 JSON 卡片是不是表情或贴纸。"""
    app = str(card.get("app") or "").lower()
    blob = app + " " + " ".join(_walk_strings(card)).lower()
    keys = ("emoji", "face", "sticker", "mface", "qqemoji", "qface", "超级表情", "表情")
    return any(token in blob for token in keys)


def describe_json_segment(data: Any) -> str:
    """把 json 卡片变成短描述；表情类尽量读出名字，其它只说「卡片消息」。"""
    card = _parse_json_payload(data)
    if not card:
        return "[卡片消息]"

    meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
    sections = [
        meta.get("detail_1"),
        meta.get("emoji"),
        meta.get("face"),
        meta.get("news"),
        card,
    ]
    emoji_like = _json_looks_like_emoji(card)
    for section in sections:
        if not isinstance(section, dict):
            continue
        for key in ("desc", "summary", "title", "name", "prompt", "tag"):
            label = _clean_summary(section.get(key))
            if not label:
                continue
            if emoji_like:
                return f"[表情：{label}]"
            return f"[卡片消息：{label}]"

    if emoji_like:
        for text in _walk_strings(card):
            label = _clean_summary(text)
            if label and 1 <= len(label) <= 16 and not label.lower().startswith("http"):
                return f"[表情：{label}]"
        return "[表情]"
    return "[卡片消息]"


def describe_mface_segment(data: Any) -> str:
    """商城表情：优先用 summary。"""
    if not isinstance(data, dict):
        data = {}
    label = _clean_summary(data.get("summary") or data.get("text"))
    if label:
        return f"[表情：{label}]"
    return "[商城表情]"


def describe_face_segment(data: Any) -> str:
    """系统表情 face 段。"""
    if not isinstance(data, dict):
        data = {}
    label = _clean_summary(data.get("text") or data.get("name") or data.get("summary"))
    if label:
        return f"[表情：{label}]"
    return describe_face_id(data.get("id"))


def describe_incoming_segment(stype: str, data: Any = None) -> str | None:
    """按消息段类型返回入站表情/卡片描述；不是这类段则返回 None。"""
    kind = (stype or "").strip().lower()
    payload = data if isinstance(data, dict) else {}
    if kind == "face":
        return describe_face_segment(payload)
    if kind == "mface":
        return describe_mface_segment(payload)
    if kind == "json":
        return describe_json_segment(payload)
    if kind == "dice":
        result = str(payload.get("result") or "").strip()
        return f"[骰子：{result}]" if result else "[骰子]"
    if kind == "rps":
        mapping = {"1": "石头", "2": "剪刀", "3": "布"}
        result = str(payload.get("result") or "").strip()
        return f"[猜拳：{mapping.get(result, result or '未知')}]"
    return None


def is_emoji_content_segment(stype: str, data: Any = None) -> bool:
    """判断该段是否算「能聊的表情内容」（供自然对话白名单使用）。

    face / mface / 表情类 json 算；普通分享卡片、文件回执类 json 不算，
    以免私聊系统提示再次误触发自然对话。
    """
    kind = (stype or "").strip().lower()
    if kind in {"face", "mface", "dice", "rps"}:
        return True
    if kind != "json":
        return False
    card = _parse_json_payload(data if isinstance(data, dict) else {})
    return bool(card) and _json_looks_like_emoji(card)
