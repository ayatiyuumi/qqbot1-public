"""不连接 QQ 或外部服务的本地单元测试。"""

# ai_chat 的 SQLite 库在测试里指向临时文件，不碰真实 data/ai_chat.db
import os as _os
import tempfile as _tempfile
_os.environ.setdefault("AI_CHAT_DB", _os.path.join(_tempfile.mkdtemp(prefix="aichat_test_"), "ai_chat.db"))
