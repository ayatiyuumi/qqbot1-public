"""用户主动查询时分析视频；裸链接继续交给原解析器。

两个命令共享 run_analysis：先读参数或引用消息，再抓样本并组装热评；
完整分析继续绘制两张词云，发送已有结果，最后按选项调用 AI。
full=False 表示只查热评；--no-ai 表示仍绘词云，但不调用模型。
外部标题和正文都包成纯文字片段，防止被 QQ 当成控制消息。
"""
from src.bot_core.interaction_text import cute_reply
from src.command_catalog import split_help_text

import asyncio
import httpx
from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from .client import AnalysisError, Samples, collect, find_ref
from .analysis import render_result, summarize
from src.bot_core import health
from src.bot_core.workload import use_workflow, WorkloadDenied

analysis_command = on_command("b站分析", aliases={"B站分析", "bili分析", "bili-analysis"}, priority=4, block=True)
hot_command = on_command("b站热评", aliases={"B站热评", "bili热评"}, priority=4, block=True)


def report_text(samples: Samples, full: bool) -> str:
    """将本次样本、热评和阶段警告组成文字；抓取失败与接口返回空列表分开说。
    """
    lines = [f"【B站讨论】{samples.title}", f"https://www.bilibili.com/video/{samples.bvid}?p={samples.page}",
             f"本次抽样：评论 {len(samples.comments)} 条" + (f"，弹幕 {len(samples.danmakus)} 条" if full else "")]
    for index, item in enumerate(samples.hot, 1):
        lines.append(f"\n热评 {index} · {item['author']} · 赞 {item['likes']}\n{item['text']}")
    if not samples.comments and not any(text.startswith("comments：") for text in samples.warnings):
        lines.append("当前接口没有返回评论。")
    if full and not samples.danmakus and not any(text.startswith("danmaku：") for text in samples.warnings):
        lines.append("当前分P接口没有返回弹幕。")
    for warning in samples.warnings:
        lines.append(warning.replace("comments：", "评论：").replace("danmaku：", "弹幕："))
    lines.append("\n热评按本次取得样本的点赞数排序；抽样不能代表全部观众。")
    if full and samples.danmaku_sampling:
        lines.append(f"弹幕：{samples.danmaku_sampling}（接口返回有效弹幕 {samples.danmaku_total} 条），不保证覆盖全部视频弹幕。")
    return "\n".join(lines)


def text_messages(text: str) -> list[Message]:
    """热评报告按帮助菜单的同一上限切开。每段都是文字，评论里的 [CQ:...] 不会变成图片或 @。"""
    return [Message(MessageSegment.text(part)) for part in split_help_text(text)]


def cloud_message(label: str, image: bytes) -> Message:
    """词云单独成一条。图片发失败时，热评文字已经发出。"""
    return Message(MessageSegment.text(label + "：\n")) + MessageSegment.image(image)


async def run_analysis(event: MessageEvent, matcher: Matcher, args: Message, full: bool):
    """恢复本次查询的工作上下文，供 client 和 analysis 按阶段记录运行数量。
    """
    with use_workflow(getattr(matcher, "_workload_workflow", None)):
        await _run_analysis(event, matcher, args, full)


_CLOUD_REASONS = {
    "no_words": "没有可绘制词语。",
    "workload_busy": "资源繁忙或请求受限，请稍后重试。",
    "failed": "生成失败，请稍后重试。",
}


async def _render_clouds(samples: Samples) -> tuple[list[tuple[str, bytes]], list[str]]:
    """无图时把具体原因并入报告，之后一起按 QQ 消息长度分段。"""
    clouds = []
    notices = []
    for label, stage, texts in (
        ("弹幕词云", "render_danmaku", samples.danmakus),
        ("评论词云", "render_comments", samples.comments),
    ):
        result = await render_result(texts, stage=stage)
        if result.image:
            clouds.append((label, result.image))
        elif texts:
            notices.append(label + _CLOUD_REASONS.get(result.reason, "没有可绘制样本。"))
    return clouds, notices


async def _send_report(matcher: Matcher, samples: Samples, full: bool) -> None:
    """先发热评，再逐张发送词云。某一张图片失败不影响其他结果。"""
    clouds, notices = await _render_clouds(samples) if full else ([], [])
    report = "\n".join([report_text(samples, full), *notices])
    for message in text_messages(report):
        await matcher.send(message)
    for label, image in clouds:
        try:
            await matcher.send(cloud_message(label, image))
        except Exception as exc:
            logger.warning(f"[comment_analysis] {label}未能发出：{type(exc).__name__}")
            try:
                await matcher.send(Message(MessageSegment.text(label + "已生成，但这次没能发出。")))
            except Exception as second:
                logger.warning(f"[comment_analysis] {label}失败说明也未能发出：{type(second).__name__}")


async def _send_summary(matcher: Matcher, samples: Samples, args: Message, full: bool) -> None:
    """模型分析最后执行，超时仍保留此前已送达的热评和词云。"""
    if not full:
        for stage in ("render_danmaku", "render_comments", "summary"):
            health.skip("comment_analysis", stage, "hot_only")
        return
    if "--no-ai" in args.extract_plain_text().split():
        health.skip("comment_analysis", "summary", "user_disabled")
        return
    try:
        answer = await asyncio.wait_for(summarize(samples), timeout=50)
    except TimeoutError:
        health.record("comment_analysis", "summary", ok=False, error=TimeoutError())
        answer = "AI 分析超时；热评和词云已保留。"
    await matcher.send(Message(MessageSegment.text("【AI 讨论分析】\n" + answer)))


async def _run_analysis(event: MessageEvent, matcher: Matcher, args: Message, full: bool):
    """命令业务顺序：找视频 → 抓样本 → 完整模式绘词云 → 发报告 → 可选 AI。
    引用内容只在当前参数没有视频时使用；模型失败不会撤掉已经发送的报告。
    """
    try:
        ref = find_ref(args)
        if ref is None and getattr(event, "reply", None):
            ref = find_ref(event.reply.message)
        if ref is None:
            await matcher.finish(cute_reply("用法：/b站分析 BV号或视频链接，也可引用视频分享后发送 /b站分析。"
                                 "\n/b站热评 只查评论；/b站分析 --no-ai 跳过 AI。", "usage"))
        await matcher.send(cute_reply("正在抓取视频讨论样本，请稍候…", "waiting"))
        samples = await collect(ref, full=full)
    except AnalysisError as exc:
        await matcher.finish(Message(MessageSegment.text(cute_reply(str(exc), "error"))))
    except WorkloadDenied as exc:
        await matcher.finish(cute_reply(str(exc), "error"))
    except (httpx.HTTPError, TimeoutError):
        await matcher.finish(cute_reply("B站数据抓取超时或暂不可用，请稍后重试。", "error"))
    await _send_report(matcher, samples, full)
    await _send_summary(matcher, samples, args, full)
    await matcher.finish()


@analysis_command.handle()
async def handle_analysis(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    await run_analysis(event, matcher, args, True)


@hot_command.handle()
async def handle_hot(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    await run_analysis(event, matcher, args, False)
