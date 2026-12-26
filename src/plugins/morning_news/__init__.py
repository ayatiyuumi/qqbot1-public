"""今日早报：/早报 默认用 Grok 联网整理简报。

命令
----
/早报           今日国内外要闻
/早报 科技      按主题搜
/今日新闻、/morning  同义
/早报推送 开|关|状态   本群定时推送，默认关，需 group_settings 角色

定时推送默认全关；管理员按群开启后，每天到点发一次。安静或本群禁用则跳过当日，不补发。
搜索和写作由同一候选完成。失败后按聊天的模型顺序尝试。
"""

from . import config  # noqa: F401
from . import push  # noqa: F401
from . import handlers  # noqa: F401
