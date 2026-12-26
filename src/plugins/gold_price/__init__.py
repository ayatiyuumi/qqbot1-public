"""轻量金价查询：/金价，走公开金价接口。

命令
----
/金价
/gold、/今日金价、/查金价 同义
/金价 金店
/金价 银行
/金价 回收

需要显式命令，不自动推送。参考 vikiboss/60s 的 gold-price，
行情失败时回落到黄金价格网盘价脚本，不配密钥。
"""

from . import client  # noqa: F401
from . import handlers  # noqa: F401
