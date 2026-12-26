"""GitHub 仓库解析插件（仓库信息 + 整页截图）

功能
----
群里/私聊里只要出现 github.com 的仓库链接，机器人就自动（不需要 @ 机器人）：
1. 用 GitHub 官方 API 拉取仓库信息（名称、简介、star/fork、语言、License、标签等）；
2. 拉取 README，交给 AI 模型生成一段「项目作用总结」（复用 ai_chat 的模型配置）；
3. 用无头浏览器打开该仓库主页，截一张「整页长图」；
4. 把「仓库信息 + 项目总结 + 截图」一起发回聊天。

依赖
----
- httpx：调 GitHub API（项目已装）。
- playwright：截图用（需手动安装）。未安装时插件仍能正常加载，只是截图失败。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py    链接正则、截图参数、总结模型配置、读 .env
- api.py       GitHub API（仓库信息 + README）
- summary.py   项目作用总结（复用 ai_chat 模型）
- screenshot.py Playwright 整页截图
- handlers.py  链接识别 + on_message 响应器 + 主处理函数
"""

# handlers 在被导入时就会注册 on_message 响应器。
from . import config  # noqa: F401
from . import api  # noqa: F401
from . import summary  # noqa: F401
from . import screenshot  # noqa: F401
from . import handlers  # noqa: F401
