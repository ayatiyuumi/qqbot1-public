"""小黑盒（xiaoheihe）内容解析插件（帖子图文）

功能
----
群里/私聊里只要出现小黑盒帖子链接，机器人就自动解析并回复，**不需要 @ 机器人**。

回复方式：
1. 带配图的帖子只发一条**合并转发（聊天记录）**，放完整正文和全部图片。
2. 没有配图的视频帖发一条带封面的简介，并说明暂不转发视频。
3. 聊天记录发不出去时，改发简介。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   识别小黑盒链接的正则、请求头、接口参数等
- signing.py  小黑盒接口所需的 hkey 请求签名算法
- parser.py   链接收集/归类、调接口拿详情、解析图文、格式化、下载、合并转发
- handlers.py 规则函数 + on_message 响应器 + 主处理函数
"""

# handlers 在被导入时就会注册 on_message 响应器。
from . import config  # noqa: F401
from . import signing  # noqa: F401
from . import parser  # noqa: F401
from . import handlers  # noqa: F401
