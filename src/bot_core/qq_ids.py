"""发给 NapCat 的消息编号。

OneBot 适配器用 json.dumps 把参数写成 JSON。NapCat 在 Node 里解析时，
超过 2^53-1 的数字会丢掉低位。QQ 号和群号还在安全整数里，NT 消息编号不在。
出站的 message_id 先收成字符串，缓存和本地记录可以继续用 Python int。
"""


def qq_api_id(value: object) -> str:
    """把消息编号收成去空白的字符串。空值和布尔值不发出去。"""
    if isinstance(value, bool) or value is None:
        raise ValueError("missing qq api id")
    text = str(value).strip()
    if not text:
        raise ValueError("missing qq api id")
    return text


def parse_qq_number(raw: str) -> int | None:
    """将用户填写的 QQ 号或群号转为正整数。消息编号仍需用 qq_api_id。

    isdecimal 也接受全角数字，但不把上标、负号、小数或无限长数字交给 int。
    群号会作为 JSON 数字传给 NapCat，超出安全整数范围时不能准确定位目标。
    """
    text = raw.strip()
    if not (1 <= len(text) <= 16 and text.isdecimal()):
        return None
    number = int(text)
    return number if 0 < number <= 2**53 - 1 else None


def is_canonical_qq_number(value: object) -> bool:
    """接口和持久化键只认标准十进制，防止同一个群出现 123 和 ０１２３ 两份设置。"""
    if not isinstance(value, str):
        return False
    parsed = parse_qq_number(value)
    return parsed is not None and str(parsed) == value
