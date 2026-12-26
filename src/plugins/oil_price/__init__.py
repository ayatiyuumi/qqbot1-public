"""轻量油价查询：/油价 地区，走公开油价接口。

命令
----
/油价 上海
/oil、/今日油价、/汽油 同义

不写地区时用本会话上次查过的地方。需要显式命令，不自动推送。
参考 vikiboss/60s 的 fuel-price，失败时回落到备用源，不配密钥。
"""

from . import config  # noqa: F401
from . import client  # noqa: F401
from . import handlers  # noqa: F401
