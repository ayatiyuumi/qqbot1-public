"""在测试导入插件、注册动态命令期间，使用内存中的模型清单。"""

from contextlib import contextmanager
import json
from pathlib import Path
from unittest.mock import patch


@contextmanager
def model_fixtures():
    target = Path(__file__).resolve().parents[1] / "src/plugins/ai_chat/models.json"
    models = [
        ("grok", "grok-4.7", "https://grok.example.invalid/v1"),
        ("gemini", "example-gemini", "https://gemini.example.invalid/v1"),
        ("cantus", "qoder/Cantus", "http://127.0.0.1:8787/v1"),
    ]
    fixture = json.dumps([
        {"command": cmd, "label": cmd, "model": name, "base_url": url, "api_key": "test-only"}
        for cmd, name, url in models
    ])
    exists, read_text = Path.exists, Path.read_text

    def read(path, *args, **kwargs):
        return fixture if path == target else read_text(path, *args, **kwargs)

    # 只截取目标文件的存在性检查与读取，离开 with 后恢复路径方法。
    with (
        patch.object(Path, "exists", lambda path: path == target or exists(path)),
        patch.object(Path, "read_text", read),
    ):
        yield
