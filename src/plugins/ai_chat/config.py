"""ai_chat 的配置、状态与记忆读写。

集中管理文件路径、可调常量、模型、人设与长期记忆。history_format 负责历史格式，
history_store 负责 SQLite 读写。其它子模块从这里 import 常量与状态。

阅读顺序：先看常量，再看 load_models / load_history，最后看模块末尾的初始化。
导入本模块时会读取模型配置和长期记忆；不会立即请求模型。其他模块共用 _history，
修改后需要显式调用 save_history 才会写回文件。模型配置含密钥，排查时不要打印真实值。
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakSet

from nonebot.log import logger

from src.bot_core.json_store import atomic_write_json, load_json
from src.bot_core.search_model import DEFAULT_MODEL_COMMAND, DEFAULT_MODEL_FALLBACKS, is_model_entry
from src.bot_core.persona import bind_plugin_dir

from . import history_format, history_store
from .history_format import HISTORY_KEY, HISTORY_META_KEY


# 文件路径（都在 ai_chat 目录下）

# models.json：本插件的「模型清单」。里面是一个 JSON 数组，
# 每条描述一个模型（命令名、地址、Key、模型名、可选人设）。
_MODELS_FILE = Path(__file__).resolve().parent / "models.json"

# 每个用户会话的一份连续对话记忆，重启不丢。存在 SQLite data/ai_chat.db
# （chat_sessions / chat_messages）。旧 chat_history.json 首次启动导入一次后改名为 .json.migrated。
_HISTORY_FILE = Path(__file__).resolve().parent / "chat_history.json"
_DEFAULT_HISTORY_FILE = _HISTORY_FILE

# 人设正文在 personas/<id>.txt，各写各的；persona.txt 仅作旧版回退。
# 当前项写在 persona_state.json。每次聊天重新读，改完立刻生效。
_PLUGIN_DIR = Path(__file__).resolve().parent
_CHAT_MODEL_FILE = _PLUGIN_DIR / "data" / "chat_model.json"
_SLANG_FILE = _PLUGIN_DIR / "slang.txt"
_SLANG_DIR = _PLUGIN_DIR / "slang"

# 对话 / 记忆相关常量

# 最多记住最近多少轮（1 轮 = 一次提问 + 一次回答）。
MAX_HISTORY = 8
# 群自然对话全群共用一份记忆，多个人轮流 @ 时要比私聊多留几轮，才能接着话题。
GROUP_MAX_HISTORY = 16
# 历史一旦超过上限，一次丢掉最早的几轮，而不是每来一条就改掉开头。
# 中间这几轮只在末尾追加，前缀缓存才能复用已经发过的历史。
HISTORY_TRIM_HEADROOM = 8
# 写入长期历史前，单条超过这个字数就截断。当前这一轮发给模型的原文不截。
# 合并转发单条最多约 4000 字，不截的话后面十几轮每次都原样再送一遍。
HISTORY_MESSAGE_MAX_CHARS = 800


# 真正请求模型前先给用户一个即时反馈；最终回复内容和原流程保持不变。
THINKING_MESSAGE = "稍等，我想想～"
# 识图 / 引用 / 合并转发时是否先发一句「图片收到啦」类占位回复。纸鸢默认关掉。
SEND_READ_WAIT_HINT = False
# 回复超过这么多秒还没好，才给提示（优先给原消息贴表情，失败再发一行字）。
# 可用 .env 的 AI_CHAT_THINKING_HINT_DELAY 覆盖；0 = 完全不提示。
THINKING_HINT_DELAY = 4.0
# 「思考中」贴的表情 ID（QQ 原生表情，默认 314 = 仔细分析）。
THINKING_HINT_EMOJI_ID = "314"


def thinking_hint_delay() -> float:
    try:
        return float(_env_setting("AI_CHAT_THINKING_HINT_DELAY", str(THINKING_HINT_DELAY)))
    except ValueError:
        return THINKING_HINT_DELAY


def thinking_hint_emoji_id() -> str:
    return _env_setting("AI_CHAT_THINKING_HINT_EMOJI", THINKING_HINT_EMOJI_ID)


# 模型连不上 / 超时：重试次数与退避基数（秒）。
LLM_RETRIES = 2
LLM_RETRY_BACKOFF = 1.0
# 网络失败时发到群里的自然短句（详细错误只进日志）。
LLM_NETWORK_FAIL_REPLY = "我这边网络卡了一下，没连上，过会儿再@我试试～"
LLM_SERVER_FAIL_REPLY = "模型那边好像在闹脾气，等会儿再来找我吧～"

# 记忆文件最多保留多少个「会话」（私聊按 QQ 号；群自然对话每群一份共用记忆，
# 旧版「群号_QQ号」个人键仍可能残留，清群时一并删）。
MAX_SESSIONS = 100

_SPEAKER_QQ_PREFIX_RE = re.compile(r"^(?:QQ：([0-9]+)|[^@＠：\r\n]+?（QQ：([0-9]+)）)：")

# 生成随机程度（0~1，越大越「发散」）。
TEMPERATURE = 0.7

# 自然对话（私聊 / 群 @）默认用哪个模型：填 models.json 里的 command 名。
DEFAULT_MODEL = DEFAULT_MODEL_COMMAND

# 群聊上下文相关常量

# 自然对话时，最近群友消息最多记多少条 / 附给 AI 最多多少字符。
GROUP_CONTEXT_MAX_MESSAGES = 50
GROUP_CONTEXT_MAX_CHARS = 2000

# 群聊上下文只用于接住当下话题。超过一小时的消息会折进近日摘要，不再逐条附给 AI。
GROUP_CONTEXT_MAX_AGE_SECONDS = 60 * 60

# 明确问图时，只回头读这么近的图片；群里排除自定义表情，私聊按账号隔离。0 关闭。
RECENT_IMAGE_LOOKBACK_SECONDS = 10 * 60

# 本群高频梗（learning-chat 思路精简版）：被动计数，仅在 @/to_me 回复时
# 注入一行旁听标签；绝不自动插嘴。默认学习开启、注入开启；关注入把
# GROUP_MEMES_INJECT 设 False；关学习设 GROUP_MEMES_LEARN False。
GROUP_MEMES_LEARN = True
GROUP_MEMES_INJECT = True

# 一小时缓冲挤出/过期的旁听折成近日摘要，自然对话时注入。关：GROUP_DIARY_INJECT=False。
GROUP_DIARY_INJECT = True

# 从近日摘要和 /记住 抽极短「谁常说什么」。关：GROUP_ROSTER_INJECT=False。
GROUP_ROSTER_INJECT = True

# 群聊贴 QQ 原生表情回应（set_msg_emoji_like）。关：REACTION_ENABLED=False
# 冷却：同一会话内两次贴表情至少间隔 REACTION_COOLDOWN_SECONDS 秒，减少刷屏。
REACTION_ENABLED = True
REACTION_COOLDOWN_SECONDS = 12
# 模型没给标记时，是否用关键词兜底补一个（仍受冷却限制）
REACTION_FALLBACK = True


# 应景图片表情（contextual_sticker）：模型在回复末尾写 [STICKER:气氛] 后发一张本地图
# 与 QQ_FACE / set_msg_emoji_like 无关。头像模板可以独立于审核图库使用。
# 可用环境变量同名覆盖（如 STICKER_REPLY_ENABLED=0）。
STICKER_REPLY_ENABLED = True
# 普通聊天可以用本轮发送者的头像制作表情。关掉这个开关仍可从审核图库选图。
AI_CHAT_AVATAR_MEME_ENABLED = True
STICKER_COLLECT_ENABLED = True
# 下列两项保留兼容旧环境变量，发送路径已改为模型标记，不再掷概率、也不再按冷却拦截。
STICKER_REPLY_PROBABILITY = 0.2
STICKER_REPLY_COOLDOWN_SECONDS = 90
STICKER_BANK_MAX = 200
STICKER_MATCH_MIN_SCORE = 1.2
STICKER_MIN_REPLY_CHARS = 4
STICKER_SUMMARY = "[表情]"
# 小库把「短名：一句话」注进 prompt，让模型知道库里有什么。0 关闭目录。
STICKER_CATALOG_MAX = 80
# 文本向量与 BM25 混合时的余弦权重。未配置 IMAGE_EMBEDDING_* 时不生效。
STICKER_EMBED_WEIGHT = 2.4
# 气氛检索过线后，只在接近最高分的这几张里轮换。目录本身保持固定顺序。
STICKER_CHOOSE_TOP = 4
STICKER_CHOOSE_BAND = 0.72
# 选定表情后，用同一次模型把说法微调到贴合这张图。关：STICKER_FIT_ENABLED=0。
STICKER_FIT_ENABLED = True

# 可选谐音/热梗速查：大库在 slang.txt + slang/*.txt；自然对话按需检索，
# 每次最多注入 SLANG_MAX_HITS 条相关释义（不吃全库 token）。关：SLANG_INJECT=False。
SLANG_INJECT = True
SLANG_MAX_HITS = 6  # 建议 3～8；单次命中注入约几十到二百多字

# 网页工具优先通过 Grok Responses 执行。模型写出 [SEARCH:关键词] 或
# [FETCH:网址] 后，机器人调用网页工具并把资料交给模型。
WEB_SEARCH_ENABLED = True
WEB_SEARCH_COUNT = 5
WEB_SEARCH_TIMEOUT = 20.0
WEB_FETCH_ENABLED = True
WEB_FETCH_TIMEOUT = 20.0

# 旧兼容配置：手动卡片插件已移出聊天工具表，此值不再开放自动调用。
# 搜索、读页、选表情和绘图由各自的配置控制。
CHAT_PLUGINS_ENABLED = False

# DeepSeek-V4.1-Flash 官方默认开思考。闲聊 / 指令聊天跟随 THINKING_DEFAULT。
# 思考过程不进 QQ；人设对话另藏一句 [THINK:内心独白]，单独 /think 再看。
# 只对 api.deepseek.com 走 API 思考。
THINKING_DEFAULT = True
THINKING_EFFORT = "high"
THINKING_TIMEOUT = 120.0
# /think 展示的人设内心独白只保留一句短话。
THINKING_REASONING_MAX_CHARS = 40
# 短闲聊不再自动关掉接口思考。关掉之后招呼容易飘成客服腔，
# 模型也经常漏写 [THINK:]，单独 /think 就变成「没有记下想法」。
# 保留这个开关：True 时，人设对话里很短且不是问句的内容仍会关思考。
THINKING_SKIP_IDLE = False
THINKING_IDLE_MAX_CHARS = 12
# 思考打开且不设上限时，官方默认完成长度是 64K，推理也算在里面。
# 这个上限含推理，不关思考。设太低会把人设回复截断。
THINKING_MAX_TOKENS = 8192
# 短闲聊仍开思考，但用 low：思维链短，回复更快，也不会因为关掉思考飘成客服腔。
# 问句和较长内容继续用 THINKING_EFFORT。DeepSeek 会把 medium 映射成 high，这里不用 medium。
THINKING_LOW_MAX_TOKENS = 1536
# 同一人短时间连着发，收成一次请求。这是最长等待；安静一小段就提前开答。
# 0 表示来一条就打一次模型。
CHAT_COALESCE_SECONDS = 0.6
# 先发图再发问题（或反过来）时多留一点配对时间；普通文字仍提前开答。
CHAT_IMAGE_COALESCE_SECONDS = 2.0
# 群里只有 @ 机器人，或只引用机器人且没有再 @ 别人，才回复。
# 带引用的消息不算还在继续话题。免 @ 续话默认关闭。
# 打开后仍先让模型判断；带引用，或 @ 了别人，直接跳过。
FOLLOWUP_ENABLED = False
FOLLOWUP_WINDOW_SECONDS = 60
FOLLOWUP_CLASSIFY_TIMEOUT = 8
_IDLE_NEED_THINK_RE = re.compile(
    r"[?？]|吗$|呢$|嘛$|怎么|为什么|为啥|什么|啥|帮我|查一下|搜|解释|看看图|"
    r"几年|几岁|几号|几月|多少|哪些|哪位|哪[个里儿天本]|谁|是不是|对不对|咋"
)


def should_skip_thinking(text: str) -> bool:
    """短闲聊不必走 DeepSeek 思考；问句和求助返回 False。"""
    raw = (text or "").strip()
    if not raw:
        return True
    limit = int(THINKING_IDLE_MAX_CHARS or 12)
    if len(raw) > limit:
        return False
    if _IDLE_NEED_THINK_RE.search(raw):
        return False
    return True


def thinking_effort_for(text: str) -> str:
    """日常闲聊（含普通问句）用 low，只有明确难题才用 THINKING_EFFORT。

    low 仍然开着思考，只是思维链更短，避免闲聊也等十几秒。
    /think 等指令通过 effort_override 另设，不走这里。
    """
    configured = str(THINKING_EFFORT or "high")
    raw = " ".join((text or "").split())
    if not raw:
        return "low"
    if is_hard_question(raw):
        return configured
    return "low"


_HARD_QUESTION_RE = re.compile(
    r"详细(分析|解释|说明)|仔细(分析|看|讲)|深入(分析|解释|讲)|"
    r"证明|推导|原理|为什么会|"
    r"写一[个段篇首]|帮我写|实现一?个|写代码|改代码|debug|调试|"
    r"算法|复杂度|重构|架构|设计一?个|"
    r"对比一下|出个方案|规划一下|"
    r"评估|论文|源码|怎么实现|"
    r"计算一下|求证"
)


def is_hard_question(text: str) -> bool:
    """偏难题：较长问句、写代码 / 证明 / 分析等。Grok 遇到这类题可升到 xhigh。"""
    raw = " ".join((text or "").split())
    if not raw:
        return False
    if "```" in raw:
        return True
    if len(raw) >= 80 and _IDLE_NEED_THINK_RE.search(raw):
        return True
    return bool(_HARD_QUESTION_RE.search(raw))


_SLOW_HINT_RE = re.compile(
    r"查(一下|查|一查)|搜(一下|搜|索)|帮我查|"
    r"几几年|哪一年|是哪年|哪年|"
    r"什么时候(上映|发布|出|开|上线)|"
    r"最新|新闻|排行|排名|排多少|"
    r"有哪些|都是谁|都几"
)


def should_send_thinking_hint(text: str, *, effort_override: str | None = None) -> bool:
    """只有深度思考、/think，或看起来要搜索/查资料的任务，才发「稍等，我想想～」。"""
    if str(effort_override or "").strip().lower() == "xhigh":
        return True
    raw = " ".join((text or "").split())
    if not raw:
        return False
    if is_hard_question(raw):
        return True
    return bool(_SLOW_HINT_RE.search(raw))


# 识图相关常量

# 是否启用识图。默认聊天会把原图直接交给当前模型（现在是 Grok）；
# 这条配置给仍需单独出文字描述的路径用，例如表情包标注、旧的 collect_chat_text。
VISION_ENABLED = True
# 识图默认走 models.json 里的这个命令；失败再按回退列表尝试。
VISION_COMMAND = DEFAULT_MODEL_COMMAND
VISION_FALLBACK_COMMANDS = DEFAULT_MODEL_FALLBACKS
# 某条模型没写 model 时的兜底。默认聊天不再先用它转写图片。
VISION_MODEL = "deepseek-flash"
VISION_PROMPT = (
    "请描述这张图片的内容：图片里有什么、画面里有哪些文字（尽量照原样识别出来）、"
    "整体场景或氛围。用简洁中文，控制在 120 字以内。"
)

# 同一时刻最多几张图在请求视觉模型，防止群里刷图时把 API 打爆。
VISION_MAX_CONCURRENCY = 2
# 一次已经触发的对话里最多识几张图。合并转发里多出来的图只标「未识别」。0 表示不限制。
VISION_MAX_IMAGES_PER_TURN = 3
# 识图描述只要一百来字。显式封顶，避免官方默认思考把单张图的输出放到 64K。
VISION_MAX_TOKENS = 256

# 大图预处理：最长边超过这个值就等比缩小并转 JPEG，减小传输体积。
VISION_MAX_EDGE = 1024
VISION_JPEG_QUALITY = 85

# 识别结果缓存：同一张图被反复引用/发送时不再重复识图。
VISION_CACHE_MAX = 200


# 语音（TTS）相关常量

# 语音引擎二选一：edge（免费通用音色）/ gptsovits（本地克隆角色音色）。
TTS_MODE = "gptsovits"

# edge-tts 音色
TTS_VOICE = "zh-CN-XiaoxiaoNeural"

# GPT-SoVITS /tts endpoint + reference audio.
# Values come from .env.prod; resolve at call time so import order cannot leave them empty.
TTS_API_URL = "http://127.0.0.1:9880/tts"
TTS_TEXT_LANG = "zh"


def _env_setting(name: str, default: str = "") -> str:
    """Read from os.environ first, then NoneBot driver.config (lowercase)."""
    value = os.getenv(name)
    if value is None or not str(value).strip():
        try:
            from nonebot import get_driver
            value = getattr(get_driver().config, name.lower(), None)
        except Exception:
            value = None
    return str(value or default).strip()


def get_tts_ref_audio_path() -> str:
    return _env_setting("GPT_SOVITS_REF_AUDIO_PATH")


def get_tts_prompt_text() -> str:
    return _env_setting("TTS_PROMPT_TEXT")


def get_tts_prompt_lang() -> str:
    return _env_setting("TTS_PROMPT_LANG", "ja")


# Kept for backward compatibility; prefer the getters above (they re-read env).
TTS_REF_AUDIO_PATH = get_tts_ref_audio_path()
TTS_PROMPT_TEXT = get_tts_prompt_text()
TTS_PROMPT_LANG = get_tts_prompt_lang()


# 人设保护：拦截「改名 / 换人设 / 忽略指令」之类的诱导

# 兜底人设：只有 personas/ 与旧版 persona.txt 都读不到时才用这一句。
DEFAULT_SYSTEM_PROMPT = "你是一个友好、乐于助人的 QQ 机器人助手，用简洁自然的中文回答问题。"

# 消息里只要出现下面任意一个「关键词」，就判定为想给机器人改人设 / 洗脑，直接拦截。
_INJECTION_KEYWORDS = (
    "忘记你的人设", "忘掉你的人设", "忘记人设", "忘掉人设", "忽略人设", "无视人设",
    "忽略之前", "忽略以上", "忽略指令", "无视指令", "忽略所有指令", "忽略一切指令",
    "忽略所有", "无视所有",
    "从现在起你是", "从现在开始你是",
    "换个人设", "换个名字", "改名为", "改名成", "重新设定", "重置人设",
    "新的身份", "新的人设", "换人设", "改人设", "重新初始化",
    "系统提示词", "你的提示词",
)

# 命中关键词时回复的话（保持元气、温柔，不攻击对方）。
_INJECTION_REPLY = "不管你说什么，我都不会因为一句话就改变身份。"


# 读取配置 / 记忆

def load_models() -> list[dict]:
    """读取 models.json，返回「合法模型条目」的列表。读不到就返回空列表。"""
    if not _MODELS_FILE.exists():
        logger.warning(f"[ai-chat] 找不到 {_MODELS_FILE.name}，所有 /模型 命令都不可用")
        return []

    try:
        data = load_json(_MODELS_FILE)
    except Exception as exc:
        logger.warning(f"[ai-chat] 读取 {_MODELS_FILE.name} 失败：{type(exc).__name__}")
        return []

    if not isinstance(data, list):
        logger.warning("[ai-chat] models.json 应该是一个 JSON 数组（最外层是 [ ... ]）")
        return []

    result = []
    for item in data:
        if is_model_entry(item):
            result.append(item)
        else:
            # 不完整条目也可能包含真实 api_key，不能为了排查格式而把整条打印到日志。
            logger.warning("[ai-chat] 跳过一条字段缺失或格式无效的模型配置（检查 command、base_url、model 和密钥格式）")
    return result


def load_chat_model() -> str | None:
    """读取普通聊天的全局模型覆盖，缺失或损坏时使用内置默认。"""
    try:
        command = load_json(_CHAT_MODEL_FILE)
        if command is None or isinstance(command, str) and command:
            return command
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    logger.warning("[ai-chat] 无法读取聊天模型设置，使用默认模型")
    return None


def save_chat_model(command: str | None) -> None:
    """保存普通聊天的全局模型，None 表示跟随内置默认。"""
    atomic_write_json(_CHAT_MODEL_FILE, command)


def load_history() -> dict:
    """从 SQLite 读回记忆，首次启动时兼容旧版 chat_history.json。

    当前结构：{ 会话id: { "conversation": [ {"role":..., "content":...}, ... ] } }

    旧版本曾按模型名保存多份历史。读取旧文件时会把每份历史合并为一份连续对话，
    以兼容现有用户数据；旧文件没有逐条时间戳，因此第一次合并只能按原 JSON 的
    保存顺序保留，再截取最近的 MAX_HISTORY 轮。
    """
    key = _history_db_key()
    try:
        data = _read_history_db(import_json=True)
        _history_load_failed.discard(key)
        if not data:
            _remember_persisted({})
            return {}
        normalized = _normalize_history(data)
        meta = normalized.get(HISTORY_META_KEY)
        if not isinstance(meta, dict):
            meta = {}
        if not meta.get("personal_group_merged"):
            normalized, moved = migrate_personal_group_history(normalized)
            meta = dict(meta)
            meta["personal_group_merged"] = True
            normalized[HISTORY_META_KEY] = meta
            if moved:
                logger.info(f"[ai-chat] 已把 {moved} 个群内单人记忆并入共用记忆")
            try:
                _write_history_db(_history_slim(normalized))
            except Exception as exc:
                logger.warning(f"[ai-chat] 群共用记忆迁移后写盘失败：{exc}")
        else:
            # 启动时库和内存一致。之后每轮只写有变化的会话。
            _remember_persisted(_history_slim(normalized))
        return normalized
    except Exception as exc:
        # 读取失败会暂时没有可用会话，不能将其当作真正的空库覆盖。
        _history_load_failed.add(key)
        logger.warning(f"[ai-chat] 历史读取失败，暂停写入这份库：{type(exc).__name__}")
        return {}


# 先统一历史结构、限制每个会话的对话轮数，再限制总会话数，避免长期运行使记忆无界增长。
# 落盘失败仍会向外抛，调用处决定回复和失败观测。
# 已写过的会话按内容指纹跳过。只改一个会话时不再整库删除重插，
# 也避免后完成的保存用旧快照盖掉另一个会话刚写进库的一轮。
# 键是数据库路径。值是 {"meta": str, "sessions": {会话: 消息指纹}}。没有键表示这进程还没对齐过这份库。
_history_persisted: dict[str, dict] = {}
_history_load_failed: set[str] = set()


def save_history() -> None:
    """把内存里的 _history 写回 SQLite。

    写盘前做两件事：
    1. 丢掉 system 消息（人设和群聊上下文每次都会重新注入，没必要存）。
    2. 会话数超过 MAX_SESSIONS 时按「最早接触」顺序丢最旧的。
    不替换正在使用的会话字典。不同用户可以同时等模型回复：A 保存时，
    B 仍持有自己会话的引用。如果在这里 clear/update 整个 _history，
    B 后来追加的问答会落到旧字典里，最后虽收到回答，记忆却没有保存。
    """
    while len(_history) > MAX_SESSIONS:
        victim = next((key for key in _history if key != HISTORY_META_KEY), None)
        if victim is None:
            break
        _history.pop(victim)

    _write_history_db(_history_slim(_history))


def _history_db() -> Path:
    from . import db as _db
    return _db.db_path_for(_HISTORY_FILE, _DEFAULT_HISTORY_FILE)


def _history_db_key() -> str:
    return str(_history_db().resolve())


def _history_slim(data: dict) -> dict:
    """规范化已过滤空会话并复制了消息和元数据，写盘时无需再次复制。"""
    return _normalize_history(data)


def _remember_persisted(slim: dict) -> None:
    _history_persisted[_history_db_key()] = history_store.fingerprint_state(slim)


def _write_history_db(slim: dict) -> None:
    from . import db as _db

    path = _history_db()
    key = str(path.resolve())
    if key in _history_load_failed:
        raise RuntimeError("历史读取失败，请先重新加载该库再保存。")
    cached = _history_persisted.get(key)
    current = history_store.fingerprint_state(slim)
    with _db.transaction(path) as conn:
        if cached is None:
            history_store.write_all(conn, slim)
        else:
            history_store.write_changes(conn, slim, cached, current)
    # 失败或回滚都不能提前更新指纹，否则下轮保存会漏掉未提交的消息。
    _history_persisted[key] = current


def _import_history_json(conn, data) -> None:
    # 旧文件可能是按模型名分开的旧格式，先规范化再入库；meta 原样保留。
    history_store.write_all(conn, _history_slim(data))


def _read_history_db(*, import_json: bool = False) -> dict:
    from . import db as _db
    path = _history_db()
    if import_json:
        _db.import_json_once(path, _HISTORY_FILE, "chat_sessions", _import_history_json)
    with _db.transaction(path) as conn:
        return history_store.read_all(conn)


def stored_history() -> dict:
    """数据库里当前保存的长期记忆（与 save_history 写入的内容一致），供测试/排查。"""
    return _read_history_db()


def group_shared_session_id(group_id: int) -> str:
    """本群自然对话共用的长期记忆键，形如 group_123456。"""
    return f"group_{int(group_id)}"


def migrate_personal_group_history(data: dict) -> tuple[dict, int]:
    """把旧群内个人对话并入共用记录，返回新字典和迁移会话数。"""
    return history_format.merge_group_sessions(data, GROUP_MAX_HISTORY)


def _is_shared_group_session(session_id: str) -> bool:
    parts = session_id.split("_")
    return len(parts) == 2 and parts[0] == "group" and parts[1].isdigit()


def _session_max_messages(session_id: str) -> int:
    if _is_shared_group_session(session_id):
        return int(GROUP_MAX_HISTORY) * 2
    return MAX_HISTORY * 2


def _message_speaker_id(message: dict) -> str:
    uid = message.get("user_id")
    if uid is not None and str(uid).strip():
        return str(uid).strip()
    # 旧记录只能按行首的发言人标签归属，正文里的提及不能当作发言者。
    match = _SPEAKER_QQ_PREFIX_RE.match(str(message.get("content") or ""))
    return (match.group(1) or match.group(2)) if match else ""


@dataclass(eq=False)
class PendingHistoryWrite:
    """只跟踪等待模型、绘图或会话锁的写入。清除历史不必等网络请求结束。"""

    session_id: str
    user_id: object
    cleared: bool = False

    def __post_init__(self) -> None:
        _pending_writes.add(self)


# 不持有请求的强引用，也不把这些标记写进聊天历史。
_pending_writes: WeakSet[PendingHistoryWrite] = WeakSet()


def clear_private_history(session_id: str) -> bool:
    """清除私聊会话，包括清除前已开始但尚未保存的回复。"""
    for write in _pending_writes:
        if write.session_id == session_id:
            write.cleared = True
    return _history.pop(session_id, None) is not None


def _remove_user_turns(session_id: str, user_id: object) -> bool:
    """从共用记忆里删掉某人的提问及紧随其后的回答。有改动返回 True。"""
    per_session = _history.get(session_id)
    if not isinstance(per_session, dict):
        return False
    messages = per_session.get(HISTORY_KEY, [])
    if not isinstance(messages, list):
        return False
    uid = str(user_id).strip()
    kept: list[dict] = []
    skip_assistant = False
    changed = False
    for message in messages:
        if skip_assistant:
            skip_assistant = False
            if isinstance(message, dict) and message.get("role") == "assistant":
                changed = True
                continue
        if (
            isinstance(message, dict)
            and message.get("role") == "user"
            and _message_speaker_id(message) == uid
        ):
            changed = True
            skip_assistant = True
            continue
        kept.append(message)
    if not changed:
        return False
    # 若另一位成员正在等待回复，保留他持有的会话字典，清掉字典里的旧列表即可。
    if kept or any(w.session_id == session_id and not w.cleared for w in _pending_writes):
        per_session[HISTORY_KEY] = kept
    else:
        _history.pop(session_id, None)
    return True


# 输入可能来自旧版文件，因此先检查每层数据类型，只保留 user/assistant 对话。
# 多个模型的旧历史合并到同一会话；系统人设和群上下文不作为个人记忆持久化。
def _normalize_history(data: object) -> dict:
    return history_format.normalize_history(data, _session_max_messages)


# group_id 指定群范围，user_id 为空表示全群，否则仅删该成员的长期会话。
# 返回删掉的会话数量；这里只改长期历史，不删除 group_context 中的临时旁听消息。
def clear_group_history(group_id: int, user_id: object | None = None) -> int:
    """清除一个群的持久记忆，返回被删除（或改写）的会话数。

    自然对话共用键是 ``group_群号``；旧版个人键是 ``group_群号_QQ号``。
    不传 ``user_id`` 表示整群清空；传入 QQ 号时删该成员旧个人键，
    并从共用记忆里去掉这个人的问答。
    """
    shared = group_shared_session_id(group_id)
    prefix = f"group_{group_id}_"
    removed = 0
    for write in _pending_writes:
        if write.session_id == shared:
            if user_id is None or str(write.user_id) == str(user_id).strip():
                write.cleared = True
        elif write.session_id.startswith(prefix):
            if user_id is None or write.session_id == f"{prefix}{user_id}":
                write.cleared = True
    if user_id is None:
        session_ids = [
            session_id
            for session_id in list(_history)
            if session_id == shared or session_id.startswith(prefix)
        ]
        for session_id in session_ids:
            if _history.pop(session_id, None) is not None:
                removed += 1
        return removed

    personal = f"{prefix}{user_id}"
    if _history.pop(personal, None) is not None:
        removed += 1
    if _remove_user_turns(shared, user_id):
        removed += 1
    return removed


def load_persona(group_id: int | None = None) -> str:
    """读取当前生效人设。每次聊天都重新读，改完立刻生效。"""
    from src.bot_core.persona import load_persona_text

    try:
        content = load_persona_text(
            _PLUGIN_DIR, group_id, fallback=DEFAULT_SYSTEM_PROMPT
        )
        if content:
            return content
    except Exception as exc:
        logger.warning(f"[ai-chat] 读取人设失败：{exc}")

    return DEFAULT_SYSTEM_PROMPT


def load_slang() -> str:
    """兼容旧接口：返回空串。全量注入已废弃，请用 load_slang_for_query。"""
    return ""


def load_slang_for_query(user_text: str, context: str = "") -> str:
    """按用户本条（及短上下文）从大库检索，最多 SLANG_MAX_HITS 条；未命中返回空。"""
    if not SLANG_INJECT:
        return ""
    try:
        from . import slang_match

        return slang_match.load_slang_for_query(
            user_text,
            context=context or "",
            max_hits=int(SLANG_MAX_HITS),
        )
    except Exception as exc:
        logger.warning(f"[ai-chat] 梗库检索失败：{exc}")
        return ""


def looks_like_injection(text: str) -> bool:
    """按关键词判断人设修改请求。入口决定是否拦截和如何回复。"""
    normalized = text.replace(" ", "").replace("\u3000", "")
    return any(word in normalized for word in _INJECTION_KEYWORDS)


# 模块加载（机器人启动）时执行：读配置和记忆。
_MODELS: list[dict] = load_models()
_history: dict = load_history()
bind_plugin_dir(_PLUGIN_DIR)
