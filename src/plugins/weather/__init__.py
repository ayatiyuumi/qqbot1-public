"""轻量天气查询：/天气 城市，走 wttr.in 文本接口。

命令
----
/天气 上海
/weather、/今日天气、/查天气 同义

不写城市时用本会话上次查过的地方。需要显式命令，不会把群里随口说的「上海天气」抢走。
参考 nonebot-plugin-weather-lite / wttr.in，不另配和风、高德密钥。
"""

from . import config  # noqa: F401
from . import client  # noqa: F401
from . import handlers  # noqa: F401
