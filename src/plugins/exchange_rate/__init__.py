"""汇率：命令查询公开参考汇率。

命令
----
/汇率
/exchange、/换汇 同义
/汇率 100 美元
/汇率 美元 日元

需要显式命令，不自动推送。数据来自 Frankfurter（欧洲央行参考价）。
不整包接入社区汇率插件，不配密钥。
"""

from . import client  # noqa: F401
from . import handlers  # noqa: F401
