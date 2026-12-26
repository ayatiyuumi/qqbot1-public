"""翻译：命令把一段文字译成中文或指定语言。

命令
----
/翻译 文本
/translate、/译一下 同义
/翻译 日语 文本
/翻译 英语 日语 文本
引用一条消息再发 /翻译，也可指定目标语言。

需要显式命令，不自动推送。数据走 Google 公开翻译接口，不配密钥。
参考社区 easy-translate 的命令形态，不整包接入。
"""

from . import client  # noqa: F401
from . import handlers  # noqa: F401
