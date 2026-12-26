"""image_store 的命令注册与发送逻辑。

集中放：图片存取、文字/向量检索、配字、描述索引和向量索引命令，
以及把记录对应的图片发送出去的公共函数。

阅读顺序：存取命令 → search.py 文字与向量合并 → meme.py 配字 → indexing.py 批量索引。
命令先从 event 取得群/私聊隔离范围；所有记录选择都应使用该范围。
导入时会注册响应器。网络、写盘、绘图、上传的具体实现分在各子模块中，处理器负责
控制流程和向用户解释结果。批量索引结束后再统一保存索引并重建图。
"""

# random：/r 随机挑一张
from src.bot_core.interaction_text import cute_reply

import random
# datetime：记录保存时间
from datetime import datetime

from nonebot import on_command
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.matcher import Matcher
from nonebot.params import Command, CommandArg, CommandWhitespace
from nonebot.rule import Rule
from nonebot.log import logger
from src.command_catalog import split_help_text
from src.community_plugins import local_command_boundary, meme_template_key
from src.bot_core import health
from src.bot_core.workload import run_blocking

from . import config, embeddings, indexing, meme, ocr, search, storage


async def _finish_text(matcher: Matcher, text: str) -> None:
    """多图列表和 OCR 文字可能很长，尽量按完整行分开发送。"""
    pages = split_help_text(text)
    for page in pages[:-1]:
        await matcher.send(page)
    await matcher.finish(pages[-1])


def _ocr_preview(text: str, limit: int = 30) -> str:
    """列表里只露第一句，避免一条聊天记录把整行撑破。"""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if len(first) > limit:
        return first[:limit] + "…"
    return first


def _ocr_caption(text: str, max_lines: int = 20, max_chars: int = 800) -> str:
    """发出图片时保留「昵称：话」的换行，过长再截断。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    shown = []
    total = 0
    for line in lines:
        if len(shown) >= max_lines or total >= max_chars:
            break
        room = max_chars - total
        if len(line) > room:
            shown.append(line[:room] + "…")
            total = max_chars
            break
        shown.append(line)
        total += len(line) + 1
    if len(shown) < len(lines) and shown:
        shown[-1] = shown[-1].rstrip("…") + "…"
    return "\n".join(shown)


# 发送图片的公共函数

async def _send_record(bot: Bot, event: MessageEvent, matcher: Matcher, rec: dict) -> None:
    """把一条记录对应的图片发出去（群聊带引用），并附关键词 + 识别文字。"""
    try:
        data = storage.image_path(rec).read_bytes()
    except FileNotFoundError:
        await matcher.finish(cute_reply(f"记录 {rec['id']} 的图片文件已丢失，请先 /del {rec['id']} 清理。", "error"))
        return
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning(f"[image-store] 读取图片失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("暂时无法读取这张图片，请联系管理员核对文件。", "error"))
        return

    msg = Message()
    if isinstance(event, GroupMessageEvent):
        msg += MessageSegment.reply(event.message_id)
    msg += MessageSegment.image(data)

    kws = "、".join(rec.get("keywords") or [])
    caption = f"[{rec['id']}] 关键词：{kws}"
    ocr_text = _ocr_caption(rec.get("ocr_text") or "")
    if ocr_text:
        caption += f"\n识别文字：\n{ocr_text}"
    pages = split_help_text(caption, limit=1800)
    msg += MessageSegment.text(pages[0])
    if len(pages) == 1:
        await matcher.finish(msg)
        return
    await matcher.send(msg)
    for page in pages[1:-1]:
        await matcher.send(page)
    await matcher.finish(pages[-1])


# 注册命令

# 单字母命令走前缀匹配。/g 会把 /gif变速 收成编号「if变速」，同样挡住 /google、/rua、/steam消息。
# 后面紧跟英文或数字时不拦截，交给更长的指令；/g 编号、/l猫 这种空格或中文参数保持原样。
_SHORT_ASCII_COMMANDS = {"s", "l", "r", "g", "f"}


def _short_ascii_command_boundary() -> Rule:
    """单字母图库命令只在词边界上生效，避免截走以同一字母开头的其它指令。"""

    async def _boundary(
        cmd: tuple[str, ...] | None = Command(),
        args: Message | None = CommandArg(),
        whitespace: str | None = CommandWhitespace(),
    ) -> bool:
        if (
            not cmd
            or cmd[0] not in _SHORT_ASCII_COMMANDS
            or whitespace is not None
            or args is None
        ):
            return True
        text = args.extract_plain_text()
        return not text or not (text[0].isascii() and text[0].isalnum())

    return Rule(_boundary) & local_command_boundary()


_short_boundary = _short_ascii_command_boundary()


# ---- /save 存图 ----
save = on_command("save", aliases={"存", "s"}, rule=_short_boundary, priority=5, block=True)


def _image_segments(event: MessageEvent) -> list[MessageSegment]:
    """优先使用本条消息的图片。没有附图时才检查一层引用。"""
    images = [seg for seg in event.get_message() if seg.type == "image"]
    if images:
        return images
    reply = getattr(event, "reply", None)
    if reply is None:
        return []
    try:
        return [seg for seg in reply.message if seg.type == "image"]
    except Exception:
        return []


def _ocr_status(backend: str, text: str) -> str:
    if backend == "model":
        return "已识别文字（大模型）" if text else "图中未识别到文字"
    if backend == "local":
        return "已识别文字（本地 OCR）" if text else "图中未识别到文字"
    return "暂未识别文字，仍可按关键词检索"


async def _save_one(bot, seg, scope: str, user_id: str, text: str, keywords: list[str]) -> str:
    """一张图独立提交。只有本次新建且尚未写入索引的文件才需要清理。"""
    try:
        data = await storage._get_image_bytes(bot, seg)
    except Exception as exc:
        logger.warning(f"[image-store] 下载图片失败：{type(exc).__name__}")
        return "一张图片下载失败，已跳过。"

    try:
        ext, mime = await run_blocking(storage._sniff, data)
    except Exception as exc:
        logger.warning(f"[image-store] 无法识别图片：{type(exc).__name__}")
        return "一张图片无法读取，可能已失效，请重新发送原图。"
    try:
        filename = storage._store_image_bytes(data, ext, scope)
    except Exception as exc:
        logger.warning(f"[image-store] 存储图片失败：{type(exc).__name__}")
        return "一张图片保存失败，已跳过。"

    committed = False
    try:
        try:
            ocr_text, ocr_backend = await ocr._ocr_image(data, mime)
        except Exception as exc:
            logger.warning(f"[image-store] 文字识别失败：{type(exc).__name__}")
            ocr_text, ocr_backend = "", "none"
        ocr_note = _ocr_status(ocr_backend, ocr_text)
        cid = storage._new_id()
        rec = {
            "id": cid,
            "scope": scope,
            "keywords": keywords,
            "text": text,
            "ocr_text": ocr_text,
            "filename": filename,
            "saved_by": user_id,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        }
        # OCR 等待期间其它存图命令可以完成；在提交时基于最新列表添加本图。
        candidate = {**storage._index, "records": [*storage._index["records"], rec]}
        storage._save_index(candidate)
        committed = True
    except Exception as exc:
        logger.warning(f"[image-store] 保存图片失败：{type(exc).__name__}")
        return "一张图片保存失败，已跳过。"
    finally:
        # 未写入索引的图片没有可用编号；失败或取消时只删除本次新建的文件。
        if not committed:
            try:
                (config.IMAGES_DIR / filename).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"[image-store] 清理未保存的图片失败：{type(exc).__name__}")

    return f"已保存图片 {cid}，关键词：{'、'.join(keywords)}（{ocr_note}）"


# 先确定当前消息/引用中的图片和关键词，再为每张图分别处理，下载失败可跳过而不丢掉其它图片。
# 每张成功图先落盘，再做可选 OCR，最后把范围、创建者、时间和文件名一起写入索引。
# OCR 不可用仍能保存图片与关键词；自动保存不会批量生成画面描述或调用向量模型。
@save.handle()
async def handle_save(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """获取附图或引用图片，按当前会话保存并汇总逐图结果。"""
    image_segs = _image_segments(event)
    if not image_segs:
        await matcher.finish(
            cute_reply("用法：/save 关键词 [图片]\n"
            "可以将图片与命令一起发送，或先引用图片再发送 /save 关键词。", "usage")
        )

    text = args.extract_plain_text().strip()
    keywords = storage._split_keywords(text)
    if not keywords:
        await matcher.finish(cute_reply("请给图片起一个关键词：/save 关键词 [图片]", "usage"))

    scope = storage._scope_of(event)

    saved_lines = []
    for seg in image_segs:
        saved_lines.append(await _save_one(bot, seg, scope, str(event.user_id), text, keywords))

    await _finish_text(matcher, cute_reply("\n".join(saved_lines), "info"))


# ---- /l 检索 ----
l_cmd = on_command("l", aliases={"搜", "搜索", "查找", "list"}, rule=_short_boundary, priority=5, block=True)


def _result_lines(matches: list[dict], *, semantic: bool) -> list[str]:
    """三种列图命令按相同规则编号、分页，语义检索附标签，关键词检索附 OCR。"""
    lines = []
    for index, record in enumerate(matches[:config.MAX_SEARCH_RESULTS], 1):
        keywords = "、".join(record.get("keywords") or [])
        if semantic:
            suffix = _semantic_suffix(record)
        else:
            preview = _ocr_preview(record.get("ocr_text") or "")
            suffix = f"　|　{preview}" if preview else ""
        lines.append(f"{index}. [{record['id']}] {keywords}{suffix}")
    remaining = len(matches) - config.MAX_SEARCH_RESULTS
    if remaining > 0:
        field = "描述" if semantic else "关键词"
        lines.append(f"…还有 {remaining} 张，请用更具体的{field}")
    return lines


def _semantic_suffix(record: dict) -> str:
    tags = "、".join((record.get("tags") or [])[:5])
    description = record.get("description") or ""
    extras = []
    if tags:
        extras.append(f"标签：{tags}")
    if description:
        preview = description[:40] + "…" if len(description) > 40 else description
        extras.append(f"描述：{preview}")
    return " | " + " | ".join(extras) if extras else ""


def _keyword_reply(matches: list[dict], tokens: list[str], only_mine: bool, *, fuzzy: bool) -> tuple[str, str]:
    """精确和模糊检索共用编号、OCR 预览和分页提示。"""
    mine_hint = "（只看我存的）" if only_mine else ""
    kind = "接近" if fuzzy else "匹配"
    if not matches:
        return f"没有找到与「{' '.join(tokens)}」{kind}的图片{mine_hint}。", "empty"
    lines = [f"共 {len(matches)} 张{kind}「{' '.join(tokens)}」{mine_hint}："]
    lines.extend(_result_lines(matches, semantic=False))
    lines.append("取某一张：/get 编号　随机一张：/r" + ("" if fuzzy else "　模糊：/f 关键词"))
    return "\n".join(lines), "info"


async def _list_by_keyword(event: MessageEvent, matcher: Matcher, args: Message, *, fuzzy: bool) -> None:
    tokens, only_mine = _search_tokens(args.extract_plain_text().strip())
    if not tokens:
        hint = (
            "用法：/f 关键词，例如 /f 不讲道理\n不必和原文连成一段。加 -me（或「我的」）只看自己存的。"
            if fuzzy else "用法：/l 关键词，例如 /l 猫\n加 -me（或「我的」）只看自己存的：/l 猫 -me"
        )
        await matcher.finish(cute_reply(hint, "usage"))
    scope = storage._scope_of(event)
    user_id = str(event.user_id)
    if fuzzy:
        index = storage._index
        matches = await run_blocking(storage._search_fuzzy, tokens, scope, only_mine=only_mine, user_id=user_id)
        if storage._index is not index:
            # 搜索期间有人改了图库。只展示当前会话里仍然存在且内容相同的记录。
            current = {r["id"]: r for r in storage._records_in_scope(scope, only_mine, user_id)}
            matches = [
                row for row in matches
                if row["id"] in current and {**current[row["id"]], "_score": row["_score"]} == row
            ]
    else:
        matches = storage._search(tokens, scope, only_mine=only_mine, user_id=user_id)
    reply, kind = _keyword_reply(matches, tokens, only_mine, fuzzy=fuzzy)
    await _finish_text(matcher, cute_reply(reply, kind))


@l_cmd.handle()
async def handle_l(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """按关键词匹配，按保存时间排序。"""
    await _list_by_keyword(event, matcher, args, fuzzy=False)


def _search_tokens(query: str) -> tuple[list[str], bool]:
    """拆出检索词，并把 -me / 我的 收成「只看自己存的」。"""
    only_mine = False
    tokens = []
    for token in storage._split_keywords(query):
        if token.lower() in storage._MINE_MARKERS:
            only_mine = True
        else:
            tokens.append(token)
    return tokens, only_mine


# ---- /f 模糊检索 ----
f_cmd = on_command("f", aliases={"模糊", "模糊搜索"}, rule=_short_boundary, priority=5, block=True)


@f_cmd.handle()
async def handle_f(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """字按顺序出现、或只错一两个字，也算命中。结果按贴合程度排列。"""
    await _list_by_keyword(event, matcher, args, fuzzy=True)


# ---- /r 随机 ----
r_cmd = on_command("r", aliases={"随机", "random"}, rule=_short_boundary, priority=5, block=True)


@r_cmd.handle()
async def handle_r(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """不带词就在当前图库里随便抽一张；带词则只在精确命中的图里抽。"""
    query = args.extract_plain_text().strip()
    tokens, only_mine = _search_tokens(query)
    scope = storage._scope_of(event)
    user_id = str(event.user_id)
    if tokens:
        matches = storage._search(tokens, scope, only_mine=only_mine, user_id=user_id)
    else:
        matches = storage._records_in_scope(scope, only_mine=only_mine, user_id=user_id)
    if not matches:
        if tokens:
            await matcher.finish(cute_reply(f"没有找到与「{' '.join(tokens)}」匹配的图片。", "empty"))
        await matcher.finish(cute_reply("这里还没有存过图片。", "empty"))

    rec = random.choice(matches)
    await _send_record(bot, event, matcher, rec)


# ---- /get 精确取图 ----
get_cmd = on_command("get", aliases={"取", "g"}, rule=_short_boundary, priority=5, block=True)


@get_cmd.handle()
async def handle_get(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """按当前会话内的短编号取图；同编号的其他范围记录不能取到。"""
    cid = storage.image_id(args.extract_plain_text())
    if not cid:
        await matcher.finish(cute_reply("用法：/get 编号（编号见 /l 的结果，如 a1b2c3d4）", "usage"))

    rec = storage._find_by_id(cid, storage._scope_of(event))
    if not rec:
        await matcher.finish(cute_reply(f"没有找到编号 {cid} 的图片，请先用 /l 关键词 查编号。", "empty"))

    await _send_record(bot, event, matcher, rec)


# ---- /del 删除 ----
del_cmd = on_command("del", aliases={"删", "删除"}, rule=_short_boundary, priority=5, block=True)


# 按当前会话找短编号后先更新 JSON 索引，再清向量与图片文件；群内不是仅创建者可删除。
# 向量/构图失败只记录日志，文字索引仍已删除；这些操作不是跨 JSON、SQLite、文件系统的共同事务。
@del_cmd.handle()
async def handle_del(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """按当前会话找图片，删除记录、向量和文件；需要时重建图索引。"""
    cid = storage.image_id(args.extract_plain_text())
    if not cid:
        await matcher.finish(cute_reply("用法：/del 编号（编号见 /l 的结果）", "usage"))

    scope = storage._scope_of(event)
    rec = storage._find_by_id(cid, scope)
    if not rec:
        await matcher.finish(cute_reply(f"没有找到编号 {cid} 的图片。", "empty"))

    candidate = {**storage._index, "records": [r for r in storage._index["records"] if r is not rec]}
    try:
        path = storage.image_path(rec)
    except (ValueError, RuntimeError, OSError):
        await matcher.finish(cute_reply("文件位置异常，未删除，请联系管理员核对图库。", "warning"))
        return
    try:
        storage._save_index(candidate)
    except (OSError, ValueError):
        await matcher.send(cute_reply("图库保存失败，原图片和记录仍在，请稍后重试。", "error"))
        raise

    # 索引提交后才清理。保留其它条目仍在使用的文件；清理失败要区分于索引删除失败。
    pending = []
    try:
        if not storage.file_in_use(path):
            path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning(f"[image-store] 清理图片文件失败：{type(exc).__name__}")
        pending.append("原图文件")
    try:
        await embeddings.delete(scope=scope, item_id=cid)
    except Exception as exc:
        logger.warning(f"[image-store] 清理图片 {cid} 的向量失败：{type(exc).__name__}")
        pending.append("向量")
    if embeddings.configured():
        try:
            if await embeddings.count(scope):
                await _rebuild_graph_note(scope)
        except Exception as exc:
            logger.warning(f"[image-store] 删除图片后重建 Vamana 图失败：{exc}")
    if pending:
        await matcher.finish(cute_reply(
            f"已从图库移除 {cid}，但{'和'.join(pending)}清理失败，请联系管理员。", "warning",
        ))
        return
    await matcher.finish(cute_reply(f"已删除图片 {cid}。", "success"))


# 新命令一：/搜图 —— 语义搜索图片

search_img = on_command("搜图", aliases={"语义搜索", "imgsearch"}, priority=5, block=True)


# 先得到文字候选，再在向量已配置且当前范围有向量时请求向量候选；接口失败保留文字结果。
# 两种结果的原分数单位不同，按倒数名次贡献融合，再从当前会话可见记录取详情。
# -me 同时限制文字候选、向量归属和最终可见记录，不能只在最终图片发送时过滤。
@search_img.handle()
async def handle_search_img(
    bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg(),
):
    """用自然语言描述搜索图片（匹配 description + tags + keywords + ocr_text）。

    用法：/搜图 一只猫趴在键盘上
           /搜图 搞笑 表情包
           /搜图 猫 崩溃 -me

    说明：
    - 检索范围 = 关键词 + OCR 文字 + 模型生成的描述 + 标签
    - 需要先对图片执行 /图片索引 才能搜到描述和标签
    - 加 -me 只看自己存的
    - /l 也匹配已有描述与标签，但只按保存时间排序；/搜图 给描述匹配更高权重，
      配置向量模型并已有向量时，还能通过含义相近的查询找图。
    """
    query = args.extract_plain_text().strip()
    if not query:
        await matcher.finish(
            cute_reply("用法：/搜图 描述\n"
            "例如：/搜图 一只猫趴在键盘上\n"
            "      /搜图 搞笑 表情包\n"
            "说明：需要先用 /图片索引 给图片生成描述后才能搜到画面内容。\n"
            "加 -me 只看自己存的：/搜图 猫 -me", "usage")
        )

    tokens, only_mine = _search_tokens(query)
    if not tokens:
        await matcher.finish(cute_reply("请提供搜索描述，例如 /搜图 猫 搞笑", "usage"))

    scope = storage._scope_of(event)
    matches, vector_note = await search.semantic_matches(
        scope, tokens, only_mine=only_mine, user_id=str(event.user_id),
    )
    mine_hint = "（只看我存的）" if only_mine else ""

    if not matches:
        hint = ""
        has_indexed = any(indexing.described(rec) for rec in storage._records_in_scope(scope))
        if not has_indexed and not only_mine:
            hint = "\n本群还没有图片被索引过。发送 /图片索引 为图片生成描述。"
        await matcher.finish(cute_reply(f"没有找到与「{' '.join(tokens)}」匹配的图片{mine_hint}。{hint}{vector_note}", "empty"))

    lines = [f"找到 {len(matches)} 张匹配「{' '.join(tokens)}」的图片{mine_hint}："]
    lines.extend(_result_lines(matches, semantic=True))
    lines.append("取某一张：/get 编号　随机一张：/r　模糊：/f 关键词")
    if vector_note:
        lines.append(vector_note.strip())
    await _finish_text(matcher, cute_reply("\n".join(lines), "info"))


# 新命令二：/配字 —— 在图片上加文字

async def _is_caption(event: MessageEvent) -> bool:
    # /meme roll @人 交给模板插件。要把 roll 本身写在图上，仍可用 /配字 roll。
    return meme_template_key(event.get_message()) is None


meme_cmd = on_command("配字", aliases={"加字", "meme", "caption"}, rule=Rule(_is_caption), priority=5, block=True)


@meme_cmd.handle()
async def handle_meme(
    bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg(),
):
    """在引用图片或发送的图片上添加文字。

    用法：
        引用一张图片，然后发 /配字 文字内容
        或 /配字 文字内容 [图片]

    支持的选项（加在文字后面）：
        -top    文字放顶部（默认底部）
        -黑     黑色文字
        -s50    字体大小 50（默认 48）

    示例：
        /配字 问题不大
        /配字 冲鸭！ -top -s60
    """
    text = args.extract_plain_text().strip()

    text, position, font_size, text_color = meme.parse_options(text)

    if not text:
        await matcher.finish(
            cute_reply("用法：/配字 文字内容 [选项]\n"
            "需要同时发送图片，或先引用一张图片再发 /配字 文字。\n"
            "选项：-top（文字放顶部） -s60（字号60） -黑（黑字）", "usage")
        )

    image_segs = _image_segments(event)
    if not image_segs:
        await matcher.finish(cute_reply("请同时发送一张图片，或先引用一张图片再发 /配字 文字。", "usage"))

    # 只处理第一张图片
    seg = image_segs[0]
    try:
        data = await storage._get_image_bytes(bot, seg)
    except Exception as exc:
        await matcher.finish(cute_reply(f"获取图片失败：{exc}", "error"))

    # 加字
    try:
        result_bytes = await run_blocking(
            meme.add_text_to_image, data,
            text,
            position=position,
            font_size=font_size,
            text_color=text_color,
        )
        health.record("image_store", "render")
    except Exception as exc:
        health.record("image_store", "render", ok=False, error=exc)
        await matcher.finish(cute_reply(f"配字处理失败：{exc}", "error"))

    # 发送
    msg = Message()
    if isinstance(event, GroupMessageEvent):
        msg += MessageSegment.reply(event.message_id)
    msg += MessageSegment.image(result_bytes)
    msg += MessageSegment.text(f"「{text}」")
    await matcher.finish(msg)


# 新命令三：/图片索引 —— 手动给图片生成描述


async def _rebuild_graph_note(scope: str) -> str:
    """批量写入后只构图一次；失败时保留 SQLite 向量供精确检索。"""
    try:
        count = await embeddings.rebuild_graph(scope)
    except Exception as exc:
        logger.warning(f"[image-store] Vamana 图重建失败：{exc}")
        return "Vamana 图重建失败，暂用精确检索。"
    if count is None:
        return "构图时有新向量写入，图待重建；暂用精确检索。"
    if count == 0:
        return "当前模型还没有向量可用于构图。"
    return f"Vamana 图已建立（{count} 个向量）。"

index_img = on_command("图片索引", aliases={"索引图片", "indeximg"}, priority=5, block=True)


def _description_status(scope: str) -> str:
    """只统计当前会话里的记录，不调用模型。"""
    records = storage._records_in_scope(scope)
    indexed = sum(indexing.described(rec) for rec in records)
    return (
        f"本群/私聊图库状态：\n"
        f"   总图片：{len(records)} 张\n"
        f"   已索引：{indexed} 张（有 AI 描述）\n"
        f"   未索引：{len(records) - indexed} 张\n\n"
        "用法：/图片索引 编号  给一张图片生成描述\n"
        "      /图片索引 最近5  给最近 5 张未索引的图片生成\n"
        f"最多一次索引 {indexing.BATCH_LIMIT} 张。"
    )


# 用户显式选择编号/最近数量后才调用视觉模型，已有描述可跳过；一次处理上限保护模型额度。
# 每张图的描述/标签存入索引；可选向量写入完成后，整批只重建一次图索引。
@index_img.handle()
async def handle_index_img(
    bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg(),
):
    """手动给图库中的图片生成 AI 描述和标签，用于 /搜图 语义检索。

    用法：
        /图片索引 编号         给指定编号的图片生成描述
        /图片索引 编号1 编号2   批量生成
        /图片索引 最近5        给最近 5 张没有描述的图片生成

    说明：
    - 这个操作会调用视觉模型（默认 Grok），需要配置模型 Key。
    - 已经有描述的图片会跳过，不会重复生成。
    - 建议一次不要索引太多（最多 20 张），避免等太久。
    """
    text = args.extract_plain_text().strip()
    scope = storage._scope_of(event)

    if not text:
        return await matcher.finish(cute_reply(_description_status(scope), "info"))
    try:
        targets = indexing.description_targets(scope, text)
    except LookupError as exc:
        return await matcher.finish(cute_reply(f"没有找到编号 {exc.args[0]} 的图片，请先用 /l 查编号。", "empty"))
    except ValueError:
        return await matcher.finish(cute_reply("用法：/图片索引 最近5 或 /图片索引 编号。每批最多 20 张。", "usage"))

    if not targets:
        return await matcher.finish(cute_reply("没有找到需要索引的图片。", "warning"))

    await matcher.send(cute_reply(f"正在为 {len(targets)} 张图片生成 AI 描述，请稍候。", "waiting"))
    try:
        committed, fail = await indexing.describe_batch(targets)
    except (OSError, ValueError):
        await matcher.send(cute_reply("图片索引保存失败，这批描述没有写入，请检查存储后重试。", "error"))
        raise
    success = len(committed)
    vector_success = vector_fail = 0
    if committed and embeddings.configured():
        vector_success, vector_fail = await indexing.index_vectors(committed)
    graph_note = await _rebuild_graph_note(scope) if vector_success else ""

    if success == 0 and fail == 0:
        await matcher.send(cute_reply("这些图片已有描述，无需重复索引。", "info"))
    else:
        vector_info = (
            f"\n向量索引：成功 {vector_success} 张，失败 {vector_fail} 张。"
            + (f"\n{graph_note}" if graph_note else "")
            if embeddings.configured() else ""
        )
        await matcher.send(
            cute_reply(f"索引完成：成功 {success} 张，失败 {fail} 张。{vector_info}\n"
            f"发送 /搜图 描述 可搜索图片。", "info")
        )


# 已有图片描述可以单独补建向量，不会再次请求视觉模型。
vector_index = on_command("向量索引", aliases={"vectorindex"}, priority=5, block=True)


# 只对已有文字描述的记录建向量，不重新上传图片；重建选项只做本地 Vamana 构图。
# 当前模型标识参与查重；更换服务或模型后，旧模型向量不会直接用于新模型查询。
@vector_index.handle()
async def handle_vector_index(
    event: MessageEvent, matcher: Matcher, args: Message = CommandArg(),
):
    """补建已有描述的图片向量，或只重建当前会话的本地图索引。

    无参数只显示统计；「最近N」选择缺少当前模型向量的记录；编号列表只选择当前
    范围内有描述的记录。每张向量生成单独计数，批次完成后只重建一次图。
    """
    if not embeddings.configured():
        await matcher.finish(
            cute_reply("请先配置 IMAGE_EMBEDDING_BASE_URL 和 IMAGE_EMBEDDING_MODEL，按需填写 IMAGE_EMBEDDING_API_KEY。", "warning")
        )

    scope = storage._scope_of(event)
    text = args.extract_plain_text().strip()
    if text == "重建":
        await matcher.finish(cute_reply(await _rebuild_graph_note(scope), "info"))
    if not text:
        described = sum(indexing.described(rec) for rec in storage._records_in_scope(scope))
        indexed = await embeddings.count(scope)
        graph = await embeddings.graph_status(scope)
        graph_label = {"ready": "已就绪", "stale": "待重建", "missing": "尚未建立"}[graph]
        await matcher.finish(
            cute_reply(f"本群/私聊有描述的图片 {described} 张，当前模型已建向量 {indexed} 张。\n"
            f"Vamana 图：{graph_label}。\n"
            "用法：/向量索引 最近5、/向量索引 编号 或 /向量索引 重建。一次最多 20 张。", "info")
        )

    try:
        targets = await indexing.vector_targets(scope, text)
    except LookupError as exc:
        return await matcher.finish(cute_reply(f"没有找到编号 {exc.args[0]} 的图片。", "warning"))
    except ValueError:
        return await matcher.finish(cute_reply("用法：/向量索引 最近5 或 /向量索引 编号。每批最多 20 张。", "usage"))

    if not targets:
        await matcher.finish(cute_reply("没有需要补建向量的图片；先用 /图片索引 生成描述。", "empty"))

    await matcher.send(cute_reply(f"正在为 {len(targets)} 张图片建立向量，请稍候。", "waiting"))
    success, failure = await indexing.index_vectors(targets)
    graph_note = await _rebuild_graph_note(scope) if success else ""
    await matcher.finish(
        cute_reply(f"向量索引完成：成功 {success} 张，失败 {failure} 张。"
        + (f"\n{graph_note}" if graph_note else ""), "info")
    )
