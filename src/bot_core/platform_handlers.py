"""快手、AcFun、YouTube 共用的自动预览流程。

find 识别平台分享；handle 取得 ParsedShare，下载允许来源的少量图片，再引用原消息
回复。调用者负责注册响应器、权限和去重装饰器；本模块不注册命令。
请求失败时保留分享卡已有的标题和原链接，图片失败时仍可发送文字。
"""

from urllib.parse import urlsplit

import httpx

from src.bot_core import health, platform_media
from src.bot_core.interaction_text import cute_reply
from src.bot_core.parsed_share import LABELS, prepare_result, finish_text_then_images
from src.bot_core.share_preview import find_share, download_images, make_reply
from src.proxy_access import first_available_proxy

IMAGE_DOMAINS = {"youtube": ("ytimg.com", "ggpht.com"), "acfun": ("acfun.cn", "acfunimg.com", "aixifan.com"),
                 "kuaishou": ("kwimgs.com", "kwaicdn.com", "kspkg.com", "yximgs.com")}


def find(event, platform):
    """按消息顺序取当前平台的第一条可识别分享，没有匹配时返回 None。"""
    def classify_url(url):
        # 媒体分类器返回 Share 对象；消息读取器需要 (类型, 作品身份)。
        # 在这里转换接口，分享卡片的标题、简介仍由 find_share 从原消息提取。
        share = platform_media.classify(platform, url)
        return (share.kind, share.value) if share is not None else None

    return find_share(event.get_message(), classify_url)


async def handle(platform, event, matcher):
    """完成一次抓取和回复；成功发送由 finish_result 确认给分享去重层。"""
    share = find(event, platform)
    if share is None:
        return
    try:
        result = await platform_media.fetch(platform, share.url)
    except (ValueError, httpx.HTTPError, OSError) as exc:
        health.record(platform + "_parser", "fetch", ok=False, error=exc)
        # QQ 分享卡可能仍带标题与简介。失败提示不纳入成功去重。
        text = f"【{LABELS[platform]}】暂时无法取得公开作品内容，可稍后重试或打开原链接。"
        if isinstance(exc, (FileNotFoundError, PermissionError)):
            text += "\n视频提取工具暂不可用，请联系维护者检查。"
        elif isinstance(exc, ValueError):
            text += "\n" + str(exc)[:300]
        if share.card_title:
            text += "\n" + share.card_title[:500]
        await matcher.finish(await make_reply(event, cute_reply(text + "\n" + share.url, "error"), []))
    prepare_result(platform, result)
    health.record(platform + "_parser", "fetch")
    # URL 来自平台提取结果；图片下载工具只接受列出的精确主机，不跟随重定向。
    hosts = set()
    for image_url in result.images:
        try:
            host = urlsplit(image_url).hostname
        except ValueError:
            # 平台返回的封面地址也可能损坏，忽略这张图，保留文字与其它正常图片。
            continue
        if host and any(host == domain or host.endswith("." + domain) for domain in IMAGE_DOMAINS[platform]):
            hosts.add(host)
    images = await download_images(list(result.images), hosts, proxy=first_available_proxy() or "")
    await finish_text_then_images(matcher, await make_reply(event, result.preview_text(), []), images)
