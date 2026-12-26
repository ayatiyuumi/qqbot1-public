"""「闭嘴」插件

功能
----
任何人引用（回复）机器人发过的某条消息并说“闭嘴”时，机器人都会有反应，
但「白名单内 / 白名单外」的反应不一样：

- 白名单里的用户：撤回（删除）自己那条被引用的消息，再随机回一句
  （比如“诶？我说错了吗？”），话术来自 config.json 的 replies。
- 白名单外的用户：不撤回，只回一句「很不服气」的话，
  话术来自 config.json 的 defiant_replies。

典型场景（群聊）：

    机器人：今天天气不错呀
    白名单用户：（引用上面这条消息）闭嘴
    机器人：撤回上面那条消息，并回一句“诶？我说错了吗？”

    机器人：今天天气不错呀
    普通群友：（引用上面这条消息）闭嘴
    机器人：（不撤回）哼，{name}才不听你的呢！

设计要点
--------
- 白名单（whitelist）、撤回话术（replies）、不服气话术（defiant_replies）
  都写在同目录的 config.json 里，改完不用重启机器人（每次触发都会重新读文件）。
- 只处理「被引用的是机器人自己消息」的情况：引用别人的消息、或者没有引用，一律不理会。
- 因为引用机器人消息时，NoneBot 会自动把这条消息当作「对我说的（to_me）」，
  会同时命中 ai_chat 的自然对话；所以本插件用 block=True 把“闭嘴”这种消息拦下来，
  避免 AI 又回一遍。
"""

# random：从随机话术里随便挑一句
import random
# Path：拼出 config.json 的路径
from pathlib import Path

# on_message：注册「收到消息就触发」的响应器（不需要 @ 机器人）
# Bot：机器人对象，用来调用撤回消息接口 delete_msg
from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.json_store import load_json
from src.bot_core.persona import fill_self_name
from src.bot_core.qq_ids import qq_api_id


# 可改配置（这里的都是兜底；真正的白名单和话术在 config.json 里）

# config.json：本插件的「白名单 + 三套话术」，和本文件放同一文件夹。用户主要编辑这个。
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"

# config.json 里没有写 replies（或写的是空列表）时，退回到这几句兜底话术。
# 三套兜底话术与配置同步；{name} 在发送时换成当前人设自称。不能混用撤回结果。
_DEFAULT_REPLIES = [
    "诶？我说错了吗？ (๑•ᴗ•๑)",
    "哼，{name}才没说错呢！ (｡•̀ᴗ-)✧",
    "好嘛好嘛，{name}不说了啦。 (つ´ω`)つ",
    "嗯？{name}刚刚有说话吗？ (๑>◡<๑)",
    "呜……被凶了，{name}好委屈。 (｡･ω･｡)ﾉ",
    "知道啦，{name}闭嘴就是啦。 (〃´ω`〃)",
    "诶嘿嘿，就这么想让我闭嘴呀？好，那{name}先去冷静一下。 (๑•ᴗ•๑)",
    "啊啦啦，被点名了呢。那{name}先去忙别的啦。 (｡•̀ᴗ-)✧",
    "还没唱完就被喊停了呢……好嘛，不唱啦。 (つ´ω`)つ",
    "收到，{name}这就把话收回去。 (๑>◡<๑)",
    "好嘛，这句{name}收回来啦～ (´･ω･`)",
    "诶嘿，刚才那句话已经收回啦～ (｡•̀ᴗ-)✧",
    "知道啦，{name}把那句悄悄收走～ (つ´ω`)つ",
    "好啦好啦，{name}这次不说了嘛～ (๑•́ ω •̀๑)",
    "呜，{name}已经把那句话撤回啦… (｡•́︿•̀｡)",
    "收到收到，刚才那句收回去啦～ (｡･ω･｡)ﾉ",
    "{name}把那句话藏起来啦，就当没说过嘛～ (〃´ω`〃)",
    "好嘛，刚才那条已经撤掉啦～ (๑•ᴗ•๑)",
    "诶，你一说{name}就收回那句话啦～ (๑>◡<๑)",
    "那句已经收走啦，{name}先安静一下下～ (´▽`ʃ♡ƪ)",
]

# config.json 里没有写 defiant_replies（或写的是空列表）时，退回到这几句「不服气」兜底。
# 这是白名单外的人说“闭嘴”时的回复：嘴上不服、但不真正回怼。
_DEFAULT_DEFIANT_REPLIES = [
    "哼，{name}才不听你的呢！ (๑•ᴗ•๑)",
    "诶，你说闭嘴就闭嘴呀？那多没面子。 (｡•̀ᴗ-)✧",
    "才不要呢！{name}又没说错，才不收回。 (つ´ω`)つ",
    "{name}想说什么就说什么！ (๑>◡<๑)",
    "略略略，{name}就不。 (｡･ω･｡)ﾉ",
    "{name}才没有说错，为什么要听你的嘛！ (〃´ω`〃)",
    "哼，你先让{name}把话说完再说。 (๑•ᴗ•๑)",
    "不撤不撤，{name}说得可对了！ (｡•̀ᴗ-)✧",
    "不嘛不嘛，{name}偏要继续说！ (๑•̀ㅂ•́)و✧",
    "哼哼，{name}这句才不收回呢～ (￣^￣)ゞ",
    "略略略，这句话{name}要留着～ (๑>؂<๑)",
    "你说收回就收回呀？{name}偏不嘛～ (｡•̀ᴗ-)✧",
    "才不要闭嘴呢，{name}还想说～ (๑•̀ㅂ•́)و✧",
    "不听不听，{name}的小嘴还要说话～ (≧▽≦)",
    "哼，这句{name}可不撤哦～ (￣▽￣)ノ",
    "才不收回啦，{name}要保留这句话～ (๑•ᴗ•๑)",
    "不要嘛，这次{name}就是不听你的～ (〃´ω`〃)",
    "哼哼，{name}这句话就放在这里啦～ (｡･ω･｡)ﾉ",
    "略～{name}才不会乖乖收回呢～ (๑>◡<๑)",
    "不撤不撤，这句是{name}想说的嘛～ (✿╹◡╹)",
]

# config.json 里没有写 retry_replies（或写的是空列表）时，退回到这几句「撤回失败」兜底。
# 这是白名单用户说"闭嘴"但撤回失败了（消息太久、已被删、网络问题等）时的回复：
# 语气上能让人明白「不是没权力撤回，是真的撤不掉了」，和白名单外的不服气有明显区别。
_DEFAULT_RETRY_REPLIES = [
    "呜……这条消息太久，撤不掉了。 (｡•́︿•̀｡)",
    "诶嘿，刚才没撤掉。{name}再看看。 (´･ω･`)",
    "啊啦，撤不掉了呢……那{name}当没说过好啦。 (つ´ω`)つ",
    "唔，网络好像卡住了，撤不动。 (๑•́ ω •̀๑)",
    "糟糕，这条消息已经撤不掉了。 (；´д｀)ゞ",
    "啊咧？撤不掉，那{name}就当没看见吧。 (´；ω；`)",
    "QQ 说这条消息太久，不能撤回了。 (｡•́︿•̀｡)",
    "不是{name}不想撤，是它不让撤。 (´･ω･`)",
    "{name}试过啦，可是这条消息没能撤回… (｡•́︿•̀｡)",
    "呜，刚才的撤回没有成功呢… (´；ω；`)",
    "想把那句收回来，可是这次没撤掉呀… (๑•́ ω •̀๑)",
    "唔，{name}已经尝试撤回了，还是没成功… (´･ω･`)",
    "诶，这条消息没能收回来呢… (；´д｀)ゞ",
    "呜呜，撤回失败了，刚才那句还在… (っ˘̩╭╮˘̩)っ",
    "这次撤回没办成，{name}也想收回来呀… (｡•́︿•̀｡)",
    "{name}想撤的，可是刚才没撤掉… (つ´ω`)つ",
    "唔，那条消息这次没能撤回呢… (〃´ω`〃)",
    "试着收走那句话了，不过没有成功… (´･ω･`)",
    "呜，消息没撤下来，{name}有点委屈… (´；ω；`)",
    "这次没能把消息收回来，{name}知道啦… (๑•́ ω •̀๑)",
]

# 触发词：引用机器人消息时，这句话里只要包含这两个字就触发。
#   比如“闭嘴”“闭嘴！”“快闭嘴”都会触发；想改触发词就改这里。
TRIGGER_WORD = "闭嘴"

# 排查开关：True 时会把触发 / 撤回动作打到日志；排查完改回 False，避免日志刷屏。
_DEBUG = False


# 读 config.json

def _load_config() -> dict:
    """读取 config.json，返回配置字典。

    读不到 / 格式不对时打日志并返回「空字典」（机器人不会因此崩溃）。
    """
    if not CONFIG_FILE.exists():
        logger.warning(
            f"[shut_up] 找不到 {CONFIG_FILE.name}，白名单为空，"
            "只会触发白名单外的「不服气」回复，不会撤回"
        )
        return {}

    try:
        data = load_json(CONFIG_FILE)
    except Exception as exc:
        logger.warning(f"[shut_up] 读取 {CONFIG_FILE.name} 失败：{type(exc).__name__}")
        return {}

    # 万一文件里写的是别的东西（比如直接写个列表），也当空配置处理，保证不会崩。
    return data if isinstance(data, dict) else {}


def _values(config: dict, key: str) -> list[str]:
    """QQ 号统一转成字符串，三套话术共用同样的清洗方式。无效白名单返回空列表。"""
    raw = config.get(key)
    if not isinstance(raw, list):
        return []
    return [value for item in raw if (value := str(item).strip())]


def _spoken(phrase: str, event: MessageEvent) -> str:
    """把话术里的 {name} 换成当前群生效人设的自称。"""
    gid = getattr(event, "group_id", None)
    return fill_self_name(phrase, group_id=gid if isinstance(gid, int) else None)


# 规则函数：判断「这条消息」是不是要触发的「闭嘴」

def _is_shut_up(event: MessageEvent) -> bool:
    """规则：返回 True 表示「这条消息要触发闭嘴」，返回 False 表示不理会。

    触发必须同时满足下面 3 个条件：
    1. 真的「引用（回复）」了某条消息；
    2. 被引用的那条是「机器人自己发的」；
    3. 这句话里包含触发词（默认“闭嘴”）。

    注意：这里**不判断**白名单——白名单内外的差别放到 handler 里分情况处理
    （白名单撤回、白名单外不撤回只回不服气的话）。
    """
    # 1) 被引用的消息：NoneBot 的 OneBot V11 适配器收到消息时，
    #    已经自动调用 get_msg 把被引用的消息放进了 event.reply。
    #    没有引用时，event.reply 是 None。
    reply = getattr(event, "reply", None)
    if reply is None:
        return False

    # 2) 判断被引用消息的发送者是不是机器人自己。
    #    reply.sender 是「被引用消息的发送者信息」，里面有个 user_id（QQ 号）。
    #    event.self_id 是「机器人自己的 QQ 号」。
    sender = getattr(reply, "sender", None)
    sender_uid = getattr(sender, "user_id", None) if sender else None
    if sender_uid is None or str(sender_uid) != str(event.self_id):
        return False

    # 3) 这句话里要包含触发词。
    #    get_plaintext() 只取「纯文字」部分；引用片段、@、图片等都不算。
    #    引用片段在进入规则前就已经被适配器移除，所以这里拿到的就是“闭嘴”这类字。
    plain = event.get_plaintext().strip()
    if TRIGGER_WORD not in plain:
        return False

    return True


# 注册响应器 + 主逻辑

# on_message：收到任何消息都会先过一遍规则函数 _is_shut_up。
# priority=10：和链接解析插件同级，但早于 ai_chat 的自然对话(20)。
#   数字越小越先执行，所以本插件会在 AI 聊天之前处理“闭嘴”。
# block=True：一旦命中（规则返回 True），就拦住后续更低的响应器，
#   避免 ai_chat 又把它当成一次“@机器人聊天”回一遍。
#   注意：白名单内外的人都会命中本规则，差别在 handler 里分情况处理。
shut_up = on_message(rule=_is_shut_up, priority=10, block=True)


# 规则已确认引用的是机器人消息；这里再按撤回白名单决定是否调用删除接口。
# 撤回成功、撤回失败和无撤回权限使用三组不同话术，不能把撤回失败误报成已删除。
# block=True 避免这条明确闭嘴请求继续落入自然 AI 对话。
@shut_up.handle()
async def handle_shut_up(event: MessageEvent, bot: Bot, matcher: Matcher):
    # 先判断发这句话的人是不是白名单里的（QQ 号统一按字符串比较）。
    config = _load_config()
    whitelisted = str(event.user_id) in _values(config, "whitelist")

    if _DEBUG:
        where = f"群 {event.group_id}" if getattr(event, "group_id", None) else "私聊"
        logger.info(
            f"[shut_up] 触发人 {event.user_id}（{where}），"
            f"白名单={'是' if whitelisted else '否'}"
        )

    if not whitelisted:
        choices = _values(config, "defiant_replies") or _DEFAULT_DEFIANT_REPLIES
    else:
        # 只有这里可以撤回机器人自己的消息。三种结果使用同一次读取的不同话术。
        try:
            await bot.delete_msg(message_id=qq_api_id(event.reply.message_id))
        except Exception as exc:
            logger.warning(f"[shut_up] 撤回消息失败：{type(exc).__name__}")
            choices = _values(config, "retry_replies") or _DEFAULT_RETRY_REPLIES
        else:
            if _DEBUG:
                logger.info(f"[shut_up] 已成功撤回 {event.reply.message_id}")
            choices = _values(config, "replies") or _DEFAULT_REPLIES
    await matcher.finish(_spoken(random.choice(choices), event))
