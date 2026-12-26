"""bilibili_shot — 用播放器截图查找 B 站原视频。

功能
----
- `/搜B站`：附图或引用截图，从画面里的 BV、标题、UP、弹幕找原视频。
- 番剧画面会再问 trace.moe，用番名回搜 B 站。
- 只在发送命令时运行，不会旁听普通群图。

代码结构
--------
- config.py    超时、相似度门槛、提示语和视觉提示词
- image.py     从命令附图或引用消息取图片字节
- clues.py     视觉 JSON / OCR 抽出 BV、标题、UP、弹幕
- search.py    B 站关键词搜索与 trace.moe
- pipeline.py  编号直查 → 搜索 → 番剧回退
- handlers.py  /搜B站 命令
"""

from . import config  # noqa: F401
from . import handlers  # noqa: F401
