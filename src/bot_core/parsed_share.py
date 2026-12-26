"""统一解析结果与分享去重。

平台负责抓取，共享层负责整理数据、合并链接身份和发送成功后的短时去重。
失败不记成功；群与私聊、不同 Bot 的记录分开。原始数据不写入健康接口。

阅读时先看 ParsedShare（各平台共用字段），再看 ShareCache（正在处理/已发送/最近视频），
最后看 deduplicate 装饰器。处理器先占住消息中的初始身份，抓取后再通过 prepare_result
补上作品身份；finish_result 发送成功后才确认。状态只存在内存，重启后不再去重。
这里的地址归一化只用于判断“是否同一作品”，请求是否合法仍由各平台下载模块检查。
"""
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import inspect
import re
import time

from nonebot.adapters.onebot.v11 import MessageEvent, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.exception import FinishedException
from src.bot_core import health
from src.bot_core.qq_outbound import send_failure_detail as _send_failure_detail
from src.bot_core.response_values import positive_number
from src.bot_core.share_identity import canonical_url
from src.bot_core.share_card import SHARE_URL_RE, TRAILING_PUNCT, link_host
from src.bot_core.share_preview import message_values, text_reply

LABELS = {"bilibili": "B站", "douyin": "抖音", "xiaohongshu": "小红书", "xianyu": "闲鱼", "x": "X",
          "weibo": "微博", "zhihu": "知乎", "byr": "北邮人论坛", "pixiv": "Pixiv",
          "github": "GitHub", "gitee": "Gitee", "xiaoheihe": "小黑盒",
          "video_description": "视频分享", "kuaishou": "快手", "acfun": "AcFun", "youtube": "YouTube"}

# 只用于联网前的分享去重。下载地址仍由对应平台检查。
_SEED_DOMAINS = {
    "bilibili": ("bilibili.com", "b23.tv", "bili2233.cn"),
    "douyin": ("douyin.com", "iesdouyin.com"),
    "xiaohongshu": ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "xhslink.co"),
    "xianyu": ("goofish.com", "tb.cn", "2.taobao.com"),
    "x": ("x.com", "twitter.com", "t.co"),
    "weibo": ("weibo.com", "weibo.cn"),
    "zhihu": ("zhihu.com", "zhihu.cn"),
    "byr": ("bbs.byr.cn",),
    "pixiv": ("pixiv.net",),
    "github": ("github.com",),
    "gitee": ("gitee.com",),
    "xiaoheihe": ("xiaoheihe.cn", "heybox.com"),
    "kuaishou": ("kuaishou.com", "chenzhongtech.com"),
    "acfun": ("acfun.cn",),
    "youtube": ("youtube.com", "youtu.be"),
    "video_description": ("qq.com",),
}


@dataclass(frozen=True)
class ParsedShare:
    """不可变的作品预览记录；images/video_url 是地址，尚未下载媒体内容。"""
    # platform 使用 LABELS 等模块认可的平台逻辑名；url 是用于用户查看的原作品入口。
    platform: str
    url: str
    title: str = ""
    author: str = ""
    description: str = ""
    # images/video_url 只描述可下载资源；实际请求、大小上限与媒体合法性检查在下载层。
    images: tuple[str, ...] = ()
    video_url: str = ""
    # duration 以秒计，None 表示不知道；不能把未知时长当作 0 秒视频。
    duration: float | None = None
    # identity 是抓取后确认的作品身份，用来合并短链/长链；它不承担网址访问授权。
    identity: str = ""
    published: str = ""
    # 协议提示帮助选择普通文件/HLS 等下载路径；空值表示解析器未提供额外提示。
    video_protocol: str = ""

    @classmethod
    def from_mapping(cls, platform, data, fallback_url=""):
        """兼容现有字段名。原插件仍可保留统计、长正文和自己的合并转发布局。"""
        # 老解析器字段名各不相同，按候选顺序取第一个非空值，再限制展示长度。
        # 按给定候选字段的顺序取第一个非空值，去空白并限制字符长度；没有有效字段返回空字符串。
        def text(*keys, limit=6000):
            for key in keys:
                value = data.get(key)
                if isinstance(value, (str, int, float)) and str(value).strip():
                    return str(value).strip()[:limit]
            return ""
        url = text("url", "link", "webpage_url", limit=2048) or fallback_url
        values = data.get("images") or data.get("image_urls") or []
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, (list, tuple)):
            values = []
        images = [v for v in values if isinstance(v, str) and v.startswith(("http://", "https://"))][:12]
        cover = text("cover", "thumbnail", limit=2048)
        if cover and cover not in images:
            images.insert(0, cover)
        duration = positive_number(data.get("duration"))
        # 链接截断会破坏签名，超过支持长度时只保留作品预览。
        video_url = text("video_url", limit=4097)
        if len(video_url) > 4096:
            video_url = ""
        identity = canonical_url(url) if url else platform + ":" + text("id", "status_id", "bvid", "aid")
        return cls(platform, url, text("title", "name", limit=500),
                   text("author", "nickname", "uploader", "user_name", limit=200),
                   text("description", "desc", "text", "body", "content"), tuple(images[:12]),
                   video_url, duration,
                   identity, text("published", "time", limit=100), text("video_protocol", limit=40))

    def preview_text(self):
        """生成公共文字预览；只读记录，不发送消息，也不替代平台自己的回复布局。"""
        rows = [f"【{LABELS.get(self.platform, self.platform)}】"]
        if self.title:
            rows.append(self.title)
        if self.author:
            rows.append("作者：" + self.author)
        if self.description and self.description != self.title:
            rows.append(self.description[:700] + ("…" if len(self.description) > 700 else ""))
        if self.duration is not None:
            rows.append(f"时长：{int(self.duration // 60)}分{int(self.duration % 60)}秒")
        if self.url:
            rows.append(self.url)
        return "\n".join(rows)


class DuplicateShare(Exception):
    """内部控制信号：当前会话已处理或正在处理同一分享，应安静退出。"""
    pass


class ShareCache:
    """单个事件循环内的短时去重状态，scope 表示 Bot 和群聊/私聊会话。

    done 记录成功发送的身份与到期时间；active 记录尚未结束的处理器持有者；
    recent 记录可供“转 GIF”查找的视频。多个身份可以属于同一个持有者，
    例如短链和展开后的真实作品链接，因此结束时按 owner 一起释放。
    """
    # active 保存尚在处理的身份，done 保存成功发送的身份，recent 保存可复用的视频预览。
    # clock 使用单调时间判过期，ttl/capacity 约束短时去重记录；这些记录只在当前进程内存在。
    def __init__(self, clock=time.monotonic, ttl=600, capacity=1000):
        self.clock, self.ttl, self.capacity = clock, ttl, capacity
        self.done, self.active, self.recent = OrderedDict(), {}, OrderedDict()

    def duplicate(self, scope, key):
        """同一会话中已成功且未过期，或仍有人在处理，都视为重复。"""
        now = self.clock()
        pair = scope, key
        if self.done.get(pair, 0) > now or pair in self.active:
            return True
        self.done.pop(pair, None)
        return False

    # owner 是本次处理的唯一持有者，同一个持有者可补登记短链和真实作品身份。
    # 其它持有者已占用或该身份仍在成功去重期时抛 DuplicateShare，表示安静退出而不是平台故障。
    def claim(self, scope, key, owner):
        """尝试保留身份；同一 owner 重复登记允许，其它 owner 登记会抛重复信号。"""
        pair = scope, key
        if self.active.get(pair) is owner:
            return
        if self.duplicate(scope, key):
            raise DuplicateShare()
        self.active[pair] = owner

    # 先释放本次 owner 占用的全部身份；success 为真才记入已发送记录，失败后允许下一次重新尝试。
    # recent 中的视频元数据只供后续显式 GIF 等功能复用，不代表视频文件已经下载。
    def finish(self, scope, owner, success, result=None):
        """释放 owner 的全部初始/作品身份；只有发送确认成功才加入完成记录。"""
        keys = [key for key, value in self.active.items() if value is owner]
        for key in keys:
            del self.active[key]
            if success:
                self.done[key] = self.clock() + self.ttl
                self.done.move_to_end(key)
        while len(self.done) > self.capacity:
            self.done.popitem(last=False)
        # B站预览可能暂时没有直连视频地址，BV/av 身份仍足够让 GIF 命令重新取源。
        known_bili_video = result and result.platform == "bilibili" and re.fullmatch(r"bilibili:(?:BV[A-Za-z0-9]+|av\d+)", result.identity)
        if success and result and (result.video_url or known_bili_video):
            self.recent[scope, result.identity] = (self.clock(), result)
            self.recent.move_to_end((scope, result.identity))
            while len(self.recent) > 256:
                self.recent.popitem(last=False)

    def video(self, scope, url=""):
        """返回当前会话 30 分钟内的指定或最近视频；没有结果则返回 None。"""
        key = canonical_url(url) if url else ""
        for (saved_scope, identity), (at, result) in reversed(self.recent.items()):
            if saved_scope == scope and (not key or key == identity) and self.clock() - at < 1800:
                return result
        return None


cache = ShareCache()
_session = ContextVar("parsed_share_session", default=None)


def scope_for(event):
    """将事件归到 (Bot ID, 群聊/私聊, 群号/用户号)，不同会话不互相去重。"""
    bot = str(getattr(event, "self_id", "unknown"))
    gid = getattr(event, "group_id", None)
    return bot, "group" if gid is not None else "private", str(gid if gid is not None else getattr(event, "user_id", "unknown"))


def seed_for(event, platform):
    """联网前从消息/显式引用中找初始身份；短链解析后还会登记真正作品身份。"""
    messages = [event.get_message()]
    reply = getattr(event, "reply", None)
    if reply is not None and "解析" in event.get_plaintext():
        messages.append(reply.message)
    domains = _SEED_DOMAINS.get(platform, ())
    for message in messages:
        text = message_values(message)
        for match in SHARE_URL_RE.finditer(text):
            url = match[0].rstrip(TRAILING_PUNCT)
            host = link_host(url)
            if any(host == domain or host.endswith("." + domain) for domain in domains):
                return platform + ":" + canonical_url(url)
        if platform == "bilibili":
            match = re.search(r"\b(BV[A-Za-z0-9]+|av\d+)\b", text)
            if match:
                return platform + ":bilibili:" + match[1]
    return platform + ":" + text[:200]


def prepare_result(platform, data, fallback_url=""):
    """把平台数据整理成 ParsedShare，并在当前处理器中保留作品身份。"""
    result = data if isinstance(data, ParsedShare) else ParsedShare.from_mapping(platform, data, fallback_url)
    session = _session.get()
    if session:
        cache.claim(session["scope"], platform + ":" + result.identity, session)
        session["result"] = result
    return result


def mark_delivered():
    """只标记当前协程的发送已成功；由装饰器退出时统一提交去重记录。"""
    session = _session.get()
    if session:
        session["delivered"] = True


def _plain_text(message) -> str:
    """取出可单独发送的文字。纯字符串原样返回，消息段只留正文。"""
    if isinstance(message, str):
        return message
    extract = getattr(message, "extract_plain_text", None)
    if extract is not None:
        return extract()
    return ""


async def _send_or_plain(matcher, message):
    """先按原消息发送。QQ 拒绝引用或配图时，改发同一段纯文字。

    纯文字本身也被拒绝时，把后一次异常抛回调用方，由调用方决定提示。
    """
    try:
        await matcher.send(message)
        return
    except Exception as exc:
        plain = _plain_text(message).strip()
        if not plain or plain == message:
            logger.warning(f"[share] 回复发送失败：{_send_failure_detail(exc)}")
            raise
        logger.warning(f"[share] 引用或配图被拒绝，改为纯文字：{_send_failure_detail(exc)}")
        try:
            await matcher.send(plain)
        except Exception as second:
            logger.warning(f"[share] 纯文字回复也发送失败：{_send_failure_detail(second)}")
            raise


async def finish_result(matcher, message):
    """finish 会抛控制异常；只有 send 成功以后才能记去重确认。"""
    await _send_or_plain(matcher, message)
    mark_delivered()
    await matcher.finish()


async def finish_text_and_image(matcher, message, image: bytes | None):
    """整页截图单独发送，失败时仍然保留已发出的文字。"""
    await finish_text_then_images(matcher, message, [image])


async def deliver_text_then_images(matcher, message, images) -> None:
    """先发出文字并确认去重。配图逐张另发，某一张失败不再收回已经发出的文字。"""
    await _send_or_plain(matcher, message)
    mark_delivered()
    for image in images or []:
        if not image:
            continue
        try:
            await matcher.send(MessageSegment.image(image))
        except Exception as exc:
            logger.warning(f"[share] 配图未能单独发出：{_send_failure_detail(exc)}")
            break


async def finish_text_then_images(matcher, message, images) -> None:
    """发出文字和配图后结束这次处理。"""
    await deliver_text_then_images(matcher, message, images)
    await matcher.finish()


async def finish_preview(
    matcher: Matcher,
    event: MessageEvent,
    text: str,
    urls: Iterable[str],
    download: Callable[[str], Awaitable[bytes | None]],
) -> None:
    """按平台选出的地址取图，先发简介再逐张发图。取图函数用 None 表示没有可发的图片。"""
    images = [await download(url) for url in urls]
    await finish_text_then_images(matcher, text_reply(event, text), images)


def deduplicate(platform):
    """包住真实业务处理器，权限检查仍由现有运行前钩子完成。"""
    # 装饰器在注册处理函数时取得签名；包装函数要保留框架可见的参数信息，保证依赖注入仍正常。
    def decorate(function):
        signature = inspect.signature(function)
        # 先登记消息初始身份，再用 ContextVar 保存本协程的结果/发送确认；不会共享其它群的当前上下文。
        # DuplicateShare 属于正常重复；其它失败记录健康后继续向外抛，让原有错误处理接管。
        # finally 释放占用并恢复 ContextVar；只有 mark_delivered 设置成功标记后才提交已完成去重。
        @wraps(function)
        async def wrapped(*args, **kwargs):
            values = signature.bind_partial(*args, **kwargs).arguments
            event = values["event"]
            scope = scope_for(event)
            session = {"scope": scope, "result": None, "delivered": False}
            try:
                cache.claim(scope, seed_for(event, platform), session)
            except DuplicateShare:
                return
            # ContextVar 把状态绑定到本次协程；并行处理其它群不会覆盖此 session。
            token = _session.set(session)
            try:
                return await function(*args, **kwargs)
            except DuplicateShare:
                return
            except FinishedException:
                # matcher.finish 是 NoneBot 的正常结束信号；未发送预览就不能记成功。
                if not session["delivered"]:
                    health.record(platform + "_parser", "parse", ok=False, error=ValueError("PreviewUnavailable"))
                raise
            except Exception as exc:
                health.record(platform + "_parser", "parse", ok=False, error=exc)
                raise
            finally:
                # 不论成功、异常还是取消，都先释放身份再恢复外层协程上下文。
                cache.finish(scope, session, session["delivered"], session["result"])
                _session.reset(token)
                if session["delivered"]:
                    health.record(platform + "_parser", "parse")
        wrapped._share_platform = platform
        return wrapped
    return decorate
