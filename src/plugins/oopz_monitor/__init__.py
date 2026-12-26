"""「Oopz 房间进出推送」插件

功能
----
监听 Oopz 语音平台里「某人进入 / 离开语音房间（频道）」的事件，
把「进入人的昵称 + 房间名」整理成一句话，自动推送到配置好的 QQ 群。

实现原理（重要，先看这里）
--------------------------
1. Oopz 不是 QQ，它的事件不会自己跑到 NoneBot 里来。本插件用的是社区项目
   oopz-sdk（PyPI 包名就叫 oopz-sdk），它在后台连上 Oopz 的 WebSocket，
   把 Oopz 的原始事件翻译成 Python 对象。
2. 「进入 / 离开房间」在 Oopz 里对应 voice.enter / voice.leave 两个事件。
3. 收到事件后，用 oopz-sdk 的接口把「用户 UID → 昵称」「频道 ID → 房间名」，
   然后借 NoneBot 已连好的 QQ 连接发到群里。
4. Oopz 默认不推送域事件，本插件会自动订阅（config.json 的 areas 可控制）。
5. 本插件完全独立于 QQ 消息：只监听 Oopz，发消息复用 NoneBot 与 NapCat 的连接。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   config.json 兜底配置、.env.prod 登录凭据读取
- client.py   Oopz SDK 连接/登录/订阅、昵称与房间名解析、进出事件处理与推送

启动钩子只创建后台任务；client 先登录再监听事件，收到房间变化后
查名称并发 QQ。config 读取 NoneBot 已加载的配置，不自行打开 .env.prod。
"""

# client 在被导入时就会注册启动/关闭钩子，启动时拉起 Oopz 监听。
from . import config  # noqa: F401
from . import client  # noqa: F401
