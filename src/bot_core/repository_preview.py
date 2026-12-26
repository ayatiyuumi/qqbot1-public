"""GitHub 和 Gitee 共用的仓库链接识别、项目总结与 QQ 预览回复。"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from types import ModuleType

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.matcher import Matcher

from . import content_summary
from .interaction_text import cute_reply
from .parsed_share import LABELS, finish_result, finish_text_and_image, prepare_result


def _strings_in(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings_in(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _strings_in(child)


def _message_text(message: Message) -> Iterator[str]:
    for segment in message:
        if segment.type == "text":
            yield from _strings_in(segment.data)
        elif segment.type == "json":
            for value in _strings_in(segment.data):
                try:
                    decoded = json.loads(value)
                except ValueError:
                    yield value
                else:
                    yield from _strings_in(decoded)


@dataclass(frozen=True)
class RepositoryLinks:
    domain: str
    pattern: re.Pattern[str]
    reserved_owners: set[str]

    def _repository(self, match: re.Match[str]) -> tuple[str, str, str] | None:
        owner, repo = match.group(1, 2)
        if owner.lower() in self.reserved_owners:
            return None
        repo = repo.rstrip(".")
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        if repo in {"", ".", ".."}:
            return None
        return owner, repo, f"https://{self.domain}/{owner}/{repo}"

    def parse(self, url: str) -> tuple[str, str, str] | None:
        match = self.pattern.search(url)
        return self._repository(match) if match else None

    def find(self, event: MessageEvent) -> tuple[str, tuple[str, str, str]] | None:
        """按消息顺序返回首条有效链接及其解析结果。"""
        for text in _message_text(event.get_message()):
            for match in self.pattern.finditer(text):
                repository = self._repository(match)
                if repository is not None:
                    return match.group(0), repository
        return None

    def first_url(self, event: MessageEvent) -> str | None:
        """返回消息中的原始链接，保留大小写和 .git 后缀。"""
        found = self.find(event)
        return found[0] if found else None


async def begin_repository_preview(
    platform: str, event: MessageEvent, matcher: Matcher, links: RepositoryLinks,
) -> tuple[str, str, str]:
    """确定仓库主页并登记去重身份，在访问站点之前发出等待提示。"""
    found = links.find(event)
    if found is None:
        await matcher.finish(cute_reply(f"没有找到可解析的 {LABELS[platform]} 链接", "empty"))

    _, parsed = found
    owner, repo, page_url = parsed
    prepare_result(platform, {"url": page_url, "title": f"{owner}/{repo}"})
    await matcher.send(cute_reply(f"正在解析仓库 {owner}/{repo}，别急…", "waiting"))
    return parsed


async def summarize_repository(
    platform: str,
    config: ModuleType,
    owner: str,
    repo: str,
    info_text: str | None,
    readme: str | None,
) -> str | None:
    """仓库信息和 README 至少要有一项可用，避免只凭仓库名猜测用途。"""
    if not readme and (not info_text or "不存在，或为私有仓库" in info_text):
        return None
    if not getattr(config, "ENABLE_AI_SUMMARY", True):
        return None

    parts = [f"{LABELS[platform]} 仓库：{owner}/{repo}"]
    if info_text:
        parts.append(f"仓库信息：\n{info_text}")
    if readme:
        parts.append(f"README 内容（截断）：\n{readme}")
    else:
        parts.append("（未获取到 README，请只依据仓库信息总结，不要猜测未知细节）")

    return await content_summary.chat_complete(
        [
            {"role": "system", "content": config.SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        model_command=config.SUMMARY_MODEL_COMMAND,
        models_file=config._MODELS_FILE,
        temperature=0.3,
        log_tag=platform,
    )


async def finish_repository_preview(
    event: MessageEvent, matcher: Matcher, info: str | None, summary: str | None, png: bytes | None,
) -> None:
    """有说明时先发文字，再单独发截图，避免截图被拒时丢掉说明。"""
    if not info and not summary and not png:
        await matcher.finish(cute_reply(
            "仓库解析失败，请确认链接能公开访问，或稍后重试。", "error",
        ))

    message = Message()
    if isinstance(event, GroupMessageEvent):
        message += MessageSegment.reply(event.message_id)
    if info:
        message += MessageSegment.text(info)
    if summary:
        message += MessageSegment.text("\n\n 项目作用总结：\n" + summary)
    if png and (info or summary):
        await finish_text_and_image(matcher, message, png)
        return
    if png:
        message += MessageSegment.image(png)
    else:
        message += MessageSegment.text("\n（截图失败，已保留上面的文字信息。可打开原链接查看页面。）")
    await finish_result(matcher, message)
