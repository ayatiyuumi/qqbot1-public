"""Pixiv 作品链接解析与自然语言搜索插件。

群聊或私聊出现公开 Pixiv 作品链接时，把作品说明和图片放进一条合并转发。图片下不来时才改发文字卡片。

本插件有两条入口：自动链接由 handlers.py 处理，主动搜索由 search_handlers.py 处理。
建议先读 config.py，再读 parser.py（取详情/发送图片）和 search.py（真实清单/选号）；
自然语言工具调用看 llm.py，图片来源反查看 image_search.py，
页面截图线索看 page_clues.py。
下方导入会触发命令和消息响应器注册，但不会在导入时主动搜索作品。
"""

from . import config  # noqa: F401
from . import parser  # noqa: F401
from . import handlers  # noqa: F401
from . import search_handlers  # noqa: F401
