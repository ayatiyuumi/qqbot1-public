"""隔离加载新解析器与 GIF，验证响应器注册和公共规则，不连接 QQ。

离线初始化NoneBot，加载新增视频解析与GIF入口，核对导入及命令注册；没有调用真实QQ发送。
"""
from pathlib import Path
import sys
import tempfile
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import nonebot
from nonebot.adapters.onebot.v11 import Adapter
with tempfile.TemporaryDirectory() as folder:
    empty = Path(folder) / "empty.env"
    empty.write_text("", encoding="utf-8")
    nonebot.init(_env_file=empty, log_level="WARNING", command_start={"/"})
    nonebot.get_driver().register_adapter(Adapter)
    for plugin in ("kuaishou_parser", "acfun_parser", "youtube_parser", "video_gif"):
        loaded = nonebot.load_plugin("src.plugins." + plugin)
        if not loaded or not loaded.matcher:
            raise RuntimeError("LOAD_FAILED " + plugin)
        print("LOAD_OK", plugin)
    from src.runtime_control import category_for
    assert category_for("youtube_parser", ["handle_youtube"], "link") == "parser"
    assert category_for("video_gif", ["handle_gif"], "/转gif") == "video"
    print("MEDIA_RULES_OK")
