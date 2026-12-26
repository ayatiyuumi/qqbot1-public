"""监控台的可选环境配置；不读取或展示其他插件的配置文件。

Config 的字段给出环境配置的默认值和范围；NoneBot 会把用户配置转换成这些字段。
数据库位置、保留天数和页面访问令牌在这里声明，实际记录和访问验证分别在 recorder.py、web.py。
"""

from pathlib import Path

from pydantic import BaseModel, Field


class Config(BaseModel):
    # False 时连页面和接收钩子都不注册；修改后重启才生效。
    message_dashboard_enabled: bool = False
    # 本机运行 nb run 时，在服务就绪后打开默认浏览器。
    message_dashboard_auto_open: bool = False
    message_dashboard_token: str = ""
    message_dashboard_retention_days: int = Field(default=7, ge=1, le=365)
    message_dashboard_max_messages: int = Field(default=20000, ge=100, le=500000)


# 用 __file__ 定位，不受启动命令所在目录影响。data 已被 .gitignore 排除。
DATABASE_PATH = Path(__file__).resolve().parent / "data" / "messages.sqlite3"
