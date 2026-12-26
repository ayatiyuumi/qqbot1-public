"""bilibili_shot 的可调常量。

截图搜原视频只在用户发命令时运行，不旁听普通群图。
"""

TRACE_MOE_URL = "https://api.trace.moe/search"
TRACE_MOE_MIN_SIMILARITY = 0.87
SEARCH_LIMIT = 3
VISION_TIMEOUT = 45.0
SEARCH_TIMEOUT = 15.0
TRACE_TIMEOUT = 20.0
VISION_MAX_EDGE = 1024
VISION_JPEG_QUALITY = 85

WAITING = "正在从截图里找原视频…"
NO_IMAGE_HINT = (
    "用法：把截图和 /搜B站 一起发，或先引用截图再发 /搜B站。"
    "不会自动搜普通群图。"
)
EMPTY_HINT = "没找到对应稿件。可以把播放器界面（标题栏、BV 号、弹幕）裁进图里再试。"
NO_CLUE_HINT = "没从截图里读到 BV、标题或弹幕。可以把播放器界面（标题栏、BV 号、弹幕）裁进图里再试。"
FETCH_FAIL = "这次没能从截图里找到原视频，请稍后再试。"

VISION_PROMPT = (
    "这是一张可能来自哔哩哔哩播放器或 App 的截图。"
    "只输出一个 JSON 对象，不要 markdown，不要解释。"
    "字段："
    '{"bv":"BVxxxxxxxxxx或空字符串","av":"纯数字或空字符串",'
    '"title":"画面里能读到的视频标题","up":"UP主名",'
    '"danmaku":"一条特别的弹幕原文","is_anime_frame":false}'
    "看不到的字段用空字符串或 false。"
    "title 不要包含投币、三连、点赞、投币、收藏、转发、弹幕列表等按钮或界面字。"
    "有 BV 号就原样抄下来。"
)
