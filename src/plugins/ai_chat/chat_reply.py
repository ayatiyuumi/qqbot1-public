"""将模型正文整理为 QQ 回复。角色想法和表情只供本轮使用，不参与对话正文的保存。"""

from dataclasses import dataclass, field

from nonebot.adapters.onebot.v11 import MessageEvent

from . import cc_sticker, contextual_sticker, llm
from .chat_history import SavedTurn
from .model_turn import ModelAnswer


@dataclass
class ChatResult:
    reply: str
    face_id: str | None = None
    sticker_query: str | None = None
    thought: str = ""
    # 人设对话里已经按大意选定的表情。不放进 __iter__，旧的三元解包还能用。
    sticker_id: str | None = None
    sticker_checked: bool = False
    pending_image: SavedTurn | None = field(default=None, repr=False, compare=False)
    avatar_meme_key: str | None = None

    def __iter__(self):
        yield self.reply
        yield self.face_id
        yield self.sticker_query

    def check_avatar_sticker(self, *, allowed: bool) -> None:
        """头像标记只选模板，不能变成图库检索词。无效或关闭时保留文字。"""
        query = self.sticker_query or ""
        if query.startswith(contextual_sticker.AVATAR_PREFIX):
            self.sticker_checked = True
            if allowed and not contextual_sticker.should_skip_send(self.reply, query):
                self.avatar_meme_key = query.removeprefix(contextual_sticker.AVATAR_PREFIX).strip()

    async def select_sticker(
        self, event: MessageEvent, model: dict, text: str, *, own_text: str | None,
    ) -> None:
        """优先按用户自己的话选图。没有选中时再匹配本地表情并调整配文。"""
        if own_text is not None:
            self.sticker_id = await cc_sticker.choose_for_chat(event, own_text, self.reply, self.sticker_query)
        if self.sticker_id is None:
            self.reply, self.sticker_id = await contextual_sticker.align_reply_with_sticker(
                model, self.reply, query=self.sticker_query, user_text=text,
            )
        # 没有合适的表情也算检查过，发送阶段不再重复挑选。
        self.sticker_checked = True


def remember_thought(answer: ModelAnswer, session: str, thoughts: dict[str, str]) -> str:
    """只保留最终正文里的角色想法。占位回复或没有标记时清掉本会话的旧值。"""
    thought = "" if answer.placeholder else llm.one_line_thought(answer.think_line or "")
    if thought:
        thoughts[session] = thought
    else:
        thoughts.pop(session, None)
    return thought
