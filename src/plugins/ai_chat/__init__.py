"""多模型「聊天」插件（指令聊天 + 自然对话）

功能
----
1. 指令聊天：按命令把消息路由到不同的模型，例如：

       /deepseek  告诉我今天的日期
       /deepseek2 写一首关于春天的诗
       /gemini    告诉我今天的天气
       /think               看上一句想法
       /think     为什么天空是蓝的

   同名命令只注册一次，优先使用第一条配置完整的记录。每次只提交本条文字和直接附图。
   /grok 的明确画图请求发送真实图片；维护者私聊 /gpt 使用本机 Codex 原生 GPT 图片工具。

2. 自然对话：私聊直接发消息、群里 @机器人 就会回复，
   默认优先用 grok，带当前人设。维护者可用 /聊天模型 切换 模型名 持久切换。

3. 支持任何「OpenAI 兼容」接口（DeepSeek、Gemini 的 OpenAI 兼容地址等）。

4. 想给同一个服务配多个 Key，就在 models.json 里多写几条（用不同命令名）。

代码结构（按功能拆分到本目录的子模块）
----------------------------------------
- config.py         配置、状态、记忆读写、人设保护
- llm.py            调用 OpenAI 兼容聊天接口
- tts.py            文字转语音（edge / gptsovits）
- vision.py         独立识图（Grok 优先，按共享顺序回退）
- group_context.py  注册群旁听、表情回应与发送钩子，管理聊天临时记录
- context_speakers.py / context_render.py  群名片、同名判断、提示词与续话快照
- context_images.py / context_outbound.py  图片追问和机器人发言记录
- group_diary.py    过期旁听折成近日摘要
- group_roster.py   从摘要和 /记住 抽口头档案
- message_parser.py 整理聊天输入、引用和提及，处理图片追问与独立模型命令的输入
- message_forward.py 展开合并转发，保留作者和嵌套层级
- message_images.py 图片额度、附件编号和改图参考图筛选
- message_wait.py   读取引用、转发或图片时的等待提示
- message_rules.py  自然对话与免 @ 续话的分流、引用对象和防循环判断
- model_routing.py  同名配置选择、默认和备用模型、查看和切换聊天模型
- model_commands.py 独立模型命令的绘图、文字调用和分段发送
- chat_burst.py     同一用户连发的排队、合并和取消处理
- chat_history.py   会话选择、历史裁剪和整轮问答保存
- chat_prompt.py    系统规则、本轮附注和原图输入
- chat_reply.py     角色想法缓存、表情选择和最终配文
- model_turn.py     模型多轮调用、截图核对、搜索与读网页
- reply_format.py   回复标记、分句和提及
- chat_imagine.py   绘图确认、最近画面和参考图
- chat_delivery.py  分段发送、引用消息和提及对象
- memory_commands.py  个人与管理清除命令的参数、目标和清除范围
- menu_delivery.py  帮助菜单的图片分页、文字切换和失败回退
- voice_commands.py 语音发送、文件地址失败后的重试和语音引擎切换
- persona_commands.py / sticker_commands.py  人设和表情管理命令的处理逻辑
- qq_faces.py      解析模型选出的群消息表情回应
- contextual_sticker.py  群聊和私聊收图，维护图库、审核任务和发图入口
- sticker_annotation.py / sticker_storage.py  视觉判定、标注和 SQLite 读写
- sticker_catalog.py / sticker_search.py / sticker_embed.py  目录、选图和向量检索
- sticker_wording.py / sticker_messages.py  表情标记、配文和 QQ 图片消息
- handlers.py       对话逻辑与各类命令注册；/cmd 复用 src/command_catalog.py

首次使用
--------
1. 编辑本目录的 models.json（命令名、地址、Key、模型名）。
2. 想给人设换正文，编辑 personas/ 里对应的 txt（改完立刻生效，不用重启）。
   查看当前人设用 /人设，切换用 /人设 切换 名称（需要 ai_memory 角色）。
3. 想用 /voice 语音回复，先安装 edge-tts（见 README「快速开始 → 安装依赖」）。
4. 重启机器人，私聊直接发“你好”，或发 /gemini 你好 测试。
"""

from nonebot import get_driver


# group_context 和 handlers 在被导入时就会注册各自的响应器（on_message / on_command）。
from . import config  # noqa: F401
from . import llm  # noqa: F401
from . import tts  # noqa: F401
from . import vision  # noqa: F401
from . import group_context  # noqa: F401
from . import group_diary  # noqa: F401
from . import contextual_sticker  # noqa: F401  # 旁听偷图 + 应景发图
from . import cc_sticker  # noqa: F401  # 维护者私聊应景选图与 /cc表情
from . import message_parser  # noqa: F401
from . import handlers  # noqa: F401
from . import zuan_comeback  # noqa: F401  # 被骂直接回句，不走模型
from . import plus_chat  # noqa: F401  # 维护者私聊的 /gpt
from . import chat_export  # noqa: F401  # hidden private /_xport
from . import sticker_audit  # noqa: F401  # /sticker-audit/ 改标页


# Persist compact meme counts on shutdown (no outbound).
def _flush_group_memes() -> None:
    try:
        from src.bot_core import group_memes

        group_memes.flush()
    except Exception:
        pass
    try:
        from . import group_diary

        group_diary.flush()
    except Exception:
        pass


async def _review_stickers_on_startup() -> None:
    """启动时按已有判定清掉非表情包，并在后台把旧配文改成口语。"""
    try:
        from . import contextual_sticker

        await contextual_sticker.review_existing_stickers()
    except Exception:
        pass
    try:
        from . import contextual_sticker

        contextual_sticker._ensure_stance_rewrite()
    except Exception:
        pass


get_driver().on_startup(_review_stickers_on_startup)
get_driver().on_shutdown(_flush_group_memes)
