"""从 MOJi 辞書网页使用的接口读取词条和例句。

Word 是词头/释义/详情链接，Example 是日文例句/中文译文，均是只读数据对象。
parse_words / parse_examples 只校验数据并整理字段；lookup / fetch_examples 才会访问
官网。查无结果用空列表表示，网络和格式错误交给命令处理器区分处理。
"""

import json
from dataclasses import dataclass
from urllib.parse import quote

import httpx


# 这是 MOJi 官网网页当前使用的搜索地址，不需要用户登录。
# types=102 表示只搜索「单词」；省略它会得到空对象。
SEARCH_API = "https://api.mojidict.com/app/mojidict/api/v2/search/all"
SEARCH_PAGE = "https://www.mojidict.com/searchText/"
DETAIL_PAGE = "https://www.mojidict.com/details/"
# 词条详情接口提供例句及其中文译文；它和搜索接口一样属于官网内部接口。
DETAIL_API = "https://api.mojidict.com/parse/functions/fetchWord_v2"


@dataclass(frozen=True)
class Word:
    """供文字回复和词卡绘图共用的只读词条：title 仍保留接口给出的读音等字段。"""
    title: str
    meaning: str
    detail_url: str


@dataclass(frozen=True)
class Example:
    """一条可公开展示的日文例句及中文译文；绘图层不再解析官网 JSON。"""
    japanese: str
    chinese: str


def search_url(query: str) -> str:
    """生成 MOJi 官网的搜索页链接，供用户继续查看。"""
    return SEARCH_PAGE + quote(query, safe="")


def parse_words(payload: object) -> list[Word]:
    """只提取展示需要的字段；接口结构变化时返回空列表。"""
    if not isinstance(payload, dict):
        return []
    word_section = payload.get("word")
    if not isinstance(word_section, dict):
        return []
    entries = word_section.get("list")
    if not isinstance(entries, list):
        return []

    words = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title = entry.get("title")
        meaning = entry.get("excerpt")
        word_id = entry.get("targetId")
        if not all(isinstance(value, str) and value.strip() for value in (title, meaning, word_id)):
            continue
        # 网站给出的 ID 只允许字母和数字，避免意外拼出别的网址。
        if not word_id.isalnum():
            continue
        words.append(Word(title=title.strip(), meaning=meaning.strip(), detail_url=DETAIL_PAGE + word_id))
    return words


def parse_examples(payload: object) -> list[Example]:
    """只取可公开展示的短例句，避免把长句塞满 QQ 图片。"""
    if not isinstance(payload, dict):
        return []
    result = payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("examples"), list):
        return []

    examples: list[Example] = []
    seen: set[str] = set()
    for entry in result["examples"]:
        if not isinstance(entry, dict) or entry.get("isFree") is False:
            continue
        japanese = entry.get("title")
        chinese = entry.get("trans")
        if not isinstance(japanese, str) or not isinstance(chinese, str):
            continue
        japanese = " ".join(japanese.split()).strip()
        chinese = " ".join(chinese.split()).strip()
        if not japanese or not chinese or len(japanese) > 90 or len(chinese) > 90:
            continue
        if japanese in seen:
            continue
        examples.append(Example(japanese=japanese, chinese=chinese))
        seen.add(japanese)
        if len(examples) == 2:
            break
    return examples


async def fetch_examples(word: Word) -> list[Example]:
    """查询词条详情中的例句；失败由调用方忽略，查词本身仍可用。"""
    if not word.detail_url.startswith(DETAIL_PAGE):
        return []
    word_id = word.detail_url[len(DETAIL_PAGE):]
    if not word_id.isalnum():
        return []

    request_data = {
        "wordId": word_id,
        "_ApplicationId": "E62VyFVLMiW7kvbtVq3p",
        "_ClientVersion": "js2.12.0",
    }
    headers = {"User-Agent": "Mozilla/5.0", "Content-Type": "text/plain"}
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.post(DETAIL_API, content=json.dumps(request_data), headers=headers)
    response.raise_for_status()
    return parse_examples(response.json())


async def lookup(query: str) -> list[Word]:
    """查词；网络故障交给命令处理层，未查到则返回空列表。"""
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Origin": "https://www.mojidict.com",
        "Referer": "https://www.mojidict.com/",
    }
    params = [("text", query), ("types", "102"), ("highlight", "false")]
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(SEARCH_API, params=params, headers=headers)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("word"), dict):
        raise ValueError("MOJi 返回格式异常")
    return parse_words(payload)
