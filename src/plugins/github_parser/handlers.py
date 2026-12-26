"""注册 GitHub 仓库自动预览，并调用本站的信息、README、摘要和截图接口。"""

from nonebot import on_message
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.matcher import Matcher

from src.bot_core.parsed_share import deduplicate
from src.bot_core.repository_preview import (
    RepositoryLinks,
    begin_repository_preview,
    finish_repository_preview,
)
from . import api, config, screenshot, summary


_links = RepositoryLinks("github.com", config._GITHUB_RE, config._RESERVED_OWNERS)
_first_github_url = _links.first_url
_parse_repo = _links.parse


def _has_github(event: MessageEvent) -> bool:
    return _first_github_url(event) is not None


github = on_message(rule=_has_github, priority=10, block=True)


@github.handle()
@deduplicate("github")
async def handle_github(event: MessageEvent, matcher: Matcher):
    owner, repo, page_url = await begin_repository_preview("github", event, matcher, _links)
    info_text = await api._fetch_repo_info(owner, repo)
    readme = await api._fetch_readme(owner, repo)
    summary_text = await summary._summarize_repo(owner, repo, info_text, readme)
    png = await screenshot._take_screenshot(page_url)
    await finish_repository_preview(event, matcher, info_text, summary_text, png)
