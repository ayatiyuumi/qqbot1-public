"""Pixiv 搜索命令与自然语言入口，图片发送复用作品解析器。

/pixivai 的分支按顺序处理：附图反查、数字选号、文字模型搜索。
/pixivtag 直接请求标签搜索；自然语言入口先检查平台词和搜索意图，再复用文字搜索。
重新搜索先清旧清单，选号重新取作品详情检查分级；此模块导入时会注册所有搜索入口。
"""

from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import cute_reply
from src.bot_core.selection import SelectionRequest, is_selection
from src.command_access import starts_command


import httpx
from nonebot import get_driver, on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import to_me
from nonebot.log import logger

from . import config, image_search, llm, page_clues, parser, search


pixivai = on_command("pixivai", aliases={"pixiv", "p站搜"}, priority=5, block=True)
pixivtag = on_command("pixivtag", aliases={"p站标签"}, priority=5, block=True)


async def _show_work(bot: Bot, event: MessageEvent, matcher: Matcher, selection: str):
    """只选当前用户的清单；重新取详情后按现有规则检查受限内容。"""
    try:
        work = search.select(event, selection)
        info = await parser.fetch_illust(work["id"])
    except ValueError as exc:
        await matcher.finish(cute_reply(str(exc), "error"))
    except httpx.HTTPError:
        await matcher.finish(cute_reply("获取 Pixiv 作品失败，请检查网络和代理后重试。", "error"))
    except Exception:
        await matcher.finish(cute_reply("获取 Pixiv 作品时出错，请稍后重试。", "error"))
    if not await parser.send_forward(bot, event, info):
        await matcher.send(parser.format_info(info))
    await matcher.finish()


async def _run_search(
    event: MessageEvent, matcher: Matcher, query: str, *, use_ai: bool,
    request: SelectionRequest | None = None,
):
    """共用文字搜索入口：use_ai 决定模型选标签，还是直接按用户标签查询。

            新搜索先清旧清单，验证成功且有结果时才保存清单；网络和输入错误转换为可读
            提示，图片发送在用户选号后的 _show_work 中完成。
    """
    if not query or is_usage_request(query):
        await matcher.finish(cute_reply("用法：/pixivai 中文描述，或 /pixivtag 标签；选图用 /pixivai 序号。", "usage"))
    if len(query) > 500:
        await matcher.finish(cute_reply("搜索描述太长，请缩短到 500 字以内。", "usage"))
    request = request or search.new_request(event)
    try:
        if use_ai:
            explanation, works = await llm.run_search(query)
        else:
            works = await search.search_artworks(query)
            explanation = f"搜索标签：{query}；按日期从新到旧"
    except ValueError as exc:
        await matcher.finish(cute_reply(str(exc), "error"))
    except httpx.HTTPError:
        await matcher.finish(cute_reply("Pixiv 搜索网络请求失败，请检查代理或稍后重试。", "error"))
    except Exception:
        await matcher.finish(cute_reply("Pixiv 搜索出错，请稍后重试；也可以用 /pixivtag 标签直接搜索。", "error"))
    if not works:
        await matcher.finish(cute_reply("没有找到相关公开普通作品，试试减少标签或换一种描述。", "warning"))
    await request.finish(
        matcher, search.format_list(works, explanation), lambda: search.remember(event, works),
    )


async def _send_illust(bot: Bot, event: MessageEvent, matcher: Matcher, info: dict, prefix: str) -> None:
    """发送一件已核验作品的图集聊天记录。图片失败时改发文字说明。"""
    if not await parser.send_forward(bot, event, info, lead=prefix):
        await matcher.send(prefix + parser.format_info(info))
    await matcher.finish()


async def _fetch_public_illust(illust_id: str) -> tuple[dict | None, bool]:
    """取公开普通作品；返回 (info, 是否网络失败)。"""
    try:
        return await parser.fetch_illust(illust_id), False
    except ValueError:
        return None, False
    except httpx.HTTPError:
        return None, True


async def _from_page_clues(
    bot: Bot, event: MessageEvent, matcher: Matcher, image, request: SelectionRequest | None = None,
) -> None:
    """SauceNAO 不够用时，从页面截图读 ID/标题/作者再搜。"""
    try:
        clues = await page_clues.extract_clues(bot, image)
    except ValueError as exc:
        await matcher.finish(cute_reply(str(exc), "error"))
    except Exception as exc:
        logger.warning(f"[pixiv] 截图线索失败：{type(exc).__name__}")
        await matcher.finish(cute_reply(config.PAGE_EMPTY_HINT, "empty"))
    if clues.id:
        info, network_failed = await _fetch_public_illust(clues.id)
        if info is not None:
            await _send_illust(bot, event, matcher, info, f"画面里的作品 #{clues.id}：\n")
        if network_failed:
            await matcher.finish(cute_reply("读到了作品编号，但 Pixiv 作品详情请求失败，请检查网络或代理后重试。", "error"))
    queries = page_clues.search_queries(clues)
    if queries:
        await _run_search(event, matcher, queries[0], use_ai=False, request=request)
    await matcher.finish(cute_reply(config.PAGE_EMPTY_HINT, "empty"))


@pixivai.handle()
async def handle_pixivai(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """根据附图、数字或文字选择来源反查、当前清单选号、模型搜索三条路线。"""
    query = args.extract_plain_text().strip()
    image = image_search.image_segment(event)
    if image is not None:
        request = search.new_request(event)
        candidates: list[tuple[str, float]] = []
        try:
            candidates = await image_search.search_by_image(bot, image)
        except ValueError as exc:
            if page_clues.is_fatal_image_error(exc):
                await matcher.finish(cute_reply(str(exc), "error"))
            logger.info(f"[pixiv] SauceNAO 不可用，改截图线索：{type(exc).__name__}")
        except Exception as exc:
            logger.warning(f"[pixiv] 图片反查失败，改截图线索：{type(exc).__name__}")
        # 来源候选仍可能受限或已删除；依次核验，只发送第一件可访问的普通作品。
        network_failed = False
        for illust_id, similarity in candidates:
            info, failed = await _fetch_public_illust(illust_id)
            if failed:
                network_failed = True
                continue
            if info is None:
                continue
            await _send_illust(
                bot, event, matcher, info,
                f"疑似原作品（图片相似度 {similarity:.1f}%）：\n",
            )
        if network_failed:
            logger.info("[pixiv] SauceNAO 候选详情失败，改截图线索")
        return await _from_page_clues(bot, event, matcher, image, request)
    if is_selection(query):
        await _show_work(bot, event, matcher, query)
    else:
        await _run_search(event, matcher, query, use_ai=True)


@pixivtag.handle()
async def handle_pixivtag(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """将标签命令交给不调用模型的搜索路线。"""
    await _run_search(event, matcher, args.extract_plain_text().strip(), use_ai=False)


def _is_pixiv_query(event: MessageEvent) -> bool:
    """明确提到 Pixiv/P站并有搜索意图才接管，普通搜图仍交给原来的功能。"""
    text = event.get_plaintext().strip().lower()
    if not text or starts_command(text, get_driver().config.command_start, ignore_empty=True):
        return False
    if parser.find_illust_ids(text):
        return False
    return (any(word in text for word in ("pixiv", "p站", "p 站"))
            and any(word in text for word in ("搜", "找", "推荐", "来几张", "来一张")))


# 明确的 Pixiv 搜索请求先于 ai_chat（20）处理。
natural_pixiv = on_message(rule=to_me() & _is_pixiv_query, priority=14, block=True)


@natural_pixiv.handle()
async def handle_natural_pixiv(event: MessageEvent, matcher: Matcher):
    """对规则已确认的 Pixiv 搜索需求，复用与 /pixivai 相同的模型搜索路线。"""
    await _run_search(event, matcher, event.get_plaintext().strip(), use_ai=True)
