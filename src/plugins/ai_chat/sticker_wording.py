"""识别聊天里的表情请求与控制标记，按已选表情微调回复正文。"""

import re

from nonebot.log import logger

from . import model_routing
from .reply_markers import split_suffix
from .sticker_annotation import stance_is_legacy
from .sticker_catalog import sticker_fit_brief
from .sticker_search import quoted_span

_COMMANDISH_RE = re.compile(r"^[/／!]|^请?(帮我)?(执行|运行|搜索|查询)|^usage", re.I)
_STICKER_SUFFIX = re.compile(r"\[STICKER:([^\]]{0,48})\][ \t\r\n]*\Z", re.I)
_STICKER_ANY = re.compile(r"\[STICKER:[^\]]{0,48}\]", re.I)
_STICKER_NONE = {"none", "no", "off", "n", "不发", "无", "否"}

STICKER_INSTRUCTION = (
    "你能在文字之后再发一张本地表情包（系统从图库检索后会真的发出图片）。"
    "不能上网现搜、不能按链接存图、也不能现画。"
    "先把这句回复的大意写好。想发时在回答最末尾加 [STICKER:气氛或场景]。"
    "检索词写得意、无语、笑死、安慰这类大意，或图上文字、画面（猫、我不听、身份证、吃瓜），越具体越容易对上。"
    "目录只说明库里有什么。不要把检索词写成某一条短名，除非对方点名要那一张；点名时短名必须完全一致。"
    "系统会在意思相近的几张里轮换一张，并可能把说法微调到贴合那张图。正文按大意写，不要描述具体哪张图。"
    "对方说「来个图」「发张表情包」「甩一张」时，必须加标记，光说「好嘛，甩一张」系统发不出去。"
    "不想发则写 [STICKER:none] 或不写。"
    "默认不要发：普通问答、说明、拿不准时用 [STICKER:none]。"
    "话题没有禁区，考试、医院、丧事之类只要甩图更自然就可以发。"
    "只在甩图更自然时才请求，一次一张，不要每条都发。"
    "正文里禁止说「发不了图」「只能用文字演表情包」「自己去找图」；想发就用标记。"
    "正文里也不要假装已经发出某张具体图，不要用括号演出掏手机发图。"
    "图库没有合适的就当没发，不要在正文里解释失败或改口说发不了。"
    "别人要的不是表情包、而是任意网络图或指定截图时，如实说只能发图库里的表情包。"
    "标记放在回答最后，可与 [QQ_FACE:…] 相邻；不要夹在中间，也不要解释标记。"
)

STICKER_FIT_INSTRUCTION = (
    "一句话的大意已经写好，系统马上会另发一张表情包。"
    "你只改说法，让语气接得上这张图：可以改语气、接一下梗，或少重复图上已经写着的那句字。"
    "大意、事实、对象都不要改，不要改成另一件事，也不要加解释。"
    "不要提到发图、发不了、表情包，不要写任何方括号标记。"
    "图和原意明显不合时，原样返回原文。"
    "只输出改后的那一句。"
)

_CONTROL_MARK_RE = re.compile(
    r"\[(?:QQ_FACE|SEARCH|FETCH|THINK|PLUGIN|STICKER):[^\]]{0,500}\]",
    re.I,
)
_FIT_REJECT_RE = re.compile(
    r"发不了|只能用文字|\[STICKER|\[QQ_FACE|\[SEARCH|\[FETCH|\[THINK|\[PLUGIN|CQ:",
    re.I,
)

_ASK_IMAGE_RE = re.compile(
    r"(来个图|来张图|来张表情|来个表情|发个图|发张图|发个表情|给个图|给张图|"
    r"表情包|甩一张|甩张图|来图|整张图|整一张|来一张)"
)
_CLAIM_SEND_RE = re.compile(
    r"(甩一张|甩张|发一张|发张图|丢一张|丢张|给你图|给你一张|"
    r"表情包来了|图来了|甩给你|丢给你|图给你)"
)
_GENERIC_STICKER_QUERY = "搞笑 得意 无语 随便"


def split_sticker_marker(raw: str) -> tuple[str, str | None]:
    """去掉回复末尾的 [STICKER:…]，返回正文和可选的表情检索词。"""
    return split_suffix(raw, _STICKER_SUFFIX, skip=_STICKER_NONE, limit=40)


def scrub_sticker_markers(text: str) -> str:
    """清掉正文里残留的控制标记，避免漏到 QQ 聊天。"""
    return _STICKER_ANY.sub("", text or "").rstrip()


def looks_like_image_request(user_text: str) -> bool:
    """对方是不是在要一张图 / 表情包。"""
    return bool(_ASK_IMAGE_RE.search(user_text or ""))


def looks_like_claimed_send(reply: str) -> bool:
    """回复是不是口头说了要发图，却可能没写标记。"""
    return bool(_CLAIM_SEND_RE.search(reply or ""))


def infer_sticker_query(
    user_text: str = "",
    reply: str = "",
    marker: str | None = None,
) -> str | None:
    """标记优先；对方引了图上文字则走 OCR；要图或正文承诺发图时再补泛气氛词。"""
    mood = (marker or "").strip()
    if mood:
        return mood
    quoted = quoted_span(user_text or "")
    if quoted:
        return quoted
    if looks_like_image_request(user_text) or looks_like_claimed_send(reply):
        return _GENERIC_STICKER_QUERY
    return None


def _unwrap_fit(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    for left, right in (("「", "」"), ("『", "』"), ("\"", "\""), ("'", "'")):
        if len(cleaned) >= 2 and cleaned.startswith(left) and cleaned.endswith(right):
            cleaned = cleaned[len(left):-len(right)].strip()
            break
    return re.sub(r"^(改后的回复|改后|回复|正文)\s*[:：]\s*", "", cleaned).strip()


def _tone_key(text: str) -> str:
    return re.sub(r"[\s，。！？、~～…,.!?:：；;\"'“”‘’（）()\[\]【】]", "", text or "")


def wording_needs_fit(reply: str, item: dict) -> bool:
    """口气已经贴着配文，或配文还是旧的用途说明时，不再打一次模型。"""
    stance = str((item or {}).get("scene") or "").strip()
    text = (reply or "").strip()
    if not text or not stance or stance_is_legacy(stance):
        return False
    if len(text) > 120:
        return False
    left, right = _tone_key(text), _tone_key(stance)
    if not left or not right:
        return False
    if left in right or right in left:
        return False
    shared = set(left) & set(right)
    union = set(left) | set(right)
    return len(shared) / len(union) < 0.45


def accept_fitted_reply(original: str, raw: str) -> str | None:
    """微调结果只收小改动。空的、跑题的、带标记的都丢掉，调用方保持原文。"""
    text = _unwrap_fit(_CONTROL_MARK_RE.sub("", scrub_sticker_markers(raw or "")))
    if not text or _FIT_REJECT_RE.search(text):
        return None
    orig = (original or "").strip()
    if not orig:
        return None
    if text == orig:
        return text
    if len(text) > max(int(len(orig) * 1.8) + 8, len(orig) + 24):
        return None
    if len(orig) >= 8 and len(text) < max(4, int(len(orig) * 0.35)):
        return None
    return text


async def _fit_wording(model: dict | None, reply: str, item: dict) -> str | None:
    if not isinstance(model, dict) or not str(model.get("api_key") or "").strip():
        return None
    from . import llm
    candidates = model_routing.default_chat_models()
    fallbacks = candidates[1:] if candidates and candidates[0].get("command") == model.get("command") else []
    messages = [
        {"role": "system", "content": STICKER_FIT_INSTRUCTION},
        {
            "role": "user",
            "content": f"原回复：\n{reply}\n\n将要配的表情包：\n{sticker_fit_brief(item)}",
        },
    ]
    try:
        result = await llm.call_model(
            model,
            messages,
            thinking=False,
            timeout=20.0,
            max_tokens=min(512, max(64, len(reply) + 48)),
            usage_kind="sticker_fit",
            fallbacks=fallbacks,
        )
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 微调说法失败，保持原文：{exc!r}")
        return None
    response = llm.as_model_reply(result)
    if llm.is_unavailable(response):
        logger.info("[ai-chat/sticker] 配文微调失败，保持原文")
        return None
    return accept_fitted_reply(reply, response.content)
