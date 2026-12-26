"""Claude Code 试用的只读 MCP 服务。仅搜索本次提供的图卡文字。"""

import json
import re
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP


def search_catalog(rows: list[dict], query: str) -> list[dict]:
    words = set(re.findall(r"[\w]+", query.casefold()[:80]))
    if not words:
        return []
    ranked = []
    for row in rows:
        name = row["name"].casefold()
        text = (row["description"] + " " + row["tags"]).casefold()
        score = sum(4 if word == name else 2 if word in name else 1 if word in text else 0 for word in words)
        if score:
            ranked.append((score, row))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in ranked[:4]]


def main(catalog_file: Path, offered_file: Path) -> None:
    catalog = json.loads(catalog_file.read_text(encoding="utf-8"))
    offered: set[str] = set()
    server = FastMCP("qq_stickers")

    @server.tool()
    def search(query: str) -> str:
        """搜表情包候选。传简短中文关键词，多个关键词用空格分开。"""
        matches = search_catalog(catalog, query)
        offered.update(row["id"] for row in matches)
        offered_file.write_text(json.dumps(sorted(offered)), encoding="utf-8")
        return json.dumps(matches, ensure_ascii=False)

    server.run()


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
