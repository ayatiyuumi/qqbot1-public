"""Imagine 失败的对外文案与调试详情。普通用户只看到 public，不暴露上游原因。"""

from __future__ import annotations

PUBLIC_FAIL = "生图失败了，过会儿再试"
PUBLIC_NO_IMAGE = "生图没有返回图片"
PUBLIC_BAD_RESPONSE = "生图接口返回异常"
PUBLIC_DECODE = "图片解码失败"


class ImagineError(Exception):
    """官方 Imagine 调用失败。str() 是给普通用户的话；detail 只给调试模式。"""

    def __init__(self, message: str, detail: str = ""):
        self.public = message
        self.detail = (detail or "").strip()
        super().__init__(message)

    def user_message(self, *, debug: bool = False) -> str:
        if debug and self.detail:
            return f"{self.public}\n【调试】{self.detail}"
        return self.public


def error_message_from_body(data: object) -> str:
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or "").strip()
    if isinstance(err, str):
        return err.strip()
    return ""


def inspect_imagine_response(status_code: int, data: object) -> dict:
    """校验生图 JSON。通过则返回第一张图的对象，否则抛 ImagineError。

    HTTP 4xx/5xx、error 字段、缺图，以及 respect_moderation 为 false
    （官方可能仍返回 200 和占位图）都视为失败，避免把占位图当成功发出。
    """
    if status_code >= 400 or (isinstance(data, dict) and data.get("error")):
        msg = error_message_from_body(data)
        detail = f"status={status_code}"
        if msg:
            detail = f"{detail} {msg[:200]}"
        raise ImagineError(PUBLIC_FAIL, detail)
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise ImagineError(PUBLIC_NO_IMAGE, detail=f"status={status_code} 响应没有 data 图片")
    item = items[0]
    if item.get("respect_moderation") is False:
        raise ImagineError(
            PUBLIC_FAIL,
            detail="内容审核未通过（respect_moderation=false）",
        )
    if not (item.get("b64_json") or item.get("b64")):
        raise ImagineError(PUBLIC_NO_IMAGE, detail=f"status={status_code} 缺少 b64_json")
    return item
