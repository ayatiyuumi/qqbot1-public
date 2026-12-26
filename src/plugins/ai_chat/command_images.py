"""独立模型指令的画图识别，只使用本条文字和直接附图。"""

from __future__ import annotations

import re

from . import cc_imagine, imagine_intent, llm

_TEXT_FORMAT = r"(?:ASCII|字符画|Mermaid|PlantUML|SVG|HTML)"
_PICTURE_REQUEST = re.compile(
    r"^(?:请|麻烦你)?(?:给我|来|发我)(?:一|1)?(?:张|幅)(?P<scene>.*?)"
    r"(?:图片|照片|插画|图)(?P<tail>(?:[，,。；;].*)?|[吧呀啊！!？?]*)$"
)


def drawing_request(text: str, images: list[tuple[bytes, str]] | None = None) -> tuple[str | None, bool] | None:
    """返回本条绘图要求；空主体只要求澄清，不读取上一轮。"""
    raw = (text or "").strip()
    if re.search(r"(?:用|输出|写成|画成|生成)\s*" + _TEXT_FORMAT, raw, re.I) and not re.search(
        r"(?:不要|不用|别用|别画)\s*(?:用)?\s*" + _TEXT_FORMAT, raw, re.I
    ):
        return None
    picture = _PICTURE_REQUEST.fullmatch(raw) if not images else None
    if picture and not re.search(r"提示词|prompt|教程|画法", picture['tail'], re.I):
        scene = picture['scene'].strip().removesuffix('的').strip()
        return scene or None, False
    scene, edited = imagine_intent.resolve_image_request(raw, has_source_image=bool(images))
    if scene:
        return scene, edited
    if imagine_intent.is_bare_draw_ask(raw):
        return None, False
    return None


async def generate(model: dict, text: str, images: list[tuple[bytes, str]] | None = None) -> tuple[bytes, str] | None:
    """已验证的 Grok 原生图片通道；其它模型不冒用 Grok。"""
    if model.get("command") != "grok":
        return None
    request = drawing_request(text, images)
    if request is None:
        return None
    scene, _edited = request
    if scene is None:
        raise llm.ImagineError("这次想画什么？请在本条命令里写上主体或直接附上参考图。")
    return await cc_imagine.generate(scene, text, images=images or None)
