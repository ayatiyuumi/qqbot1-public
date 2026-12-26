"""随机抽人、抽选项或抽数字。

命令
----
/抽人
/抽群友、/随个人 同义
/抽人 吃饭 睡觉
/抽人 100

群里无参数时点一名群友（不含机器人）；有选项或数字时不拉群成员名单。
参考 nonebot-plugin-person / nonebot-plugin-sayoroll，不整包接入。
"""

from . import pick  # noqa: F401
from . import handlers  # noqa: F401
