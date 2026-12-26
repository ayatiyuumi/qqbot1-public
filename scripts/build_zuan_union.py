# -*- coding: utf-8 -*-
"""Build deduped union of Chinese roast sentence corpora. Prints counts only.

Raw downloads live in data/ai_chat/zuan_build/; output is data/ai_chat/zuan_replies.json.
Run: python scripts/build_zuan_union.py
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import re
import sqlite3
import unicodedata
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / "data" / "ai_chat" / "zuan_build"
OUT = PROJECT / "data" / "ai_chat" / "zuan_replies.json"
STATS = ROOT / "build_stats.json"

_HEAVY_CUES = (
    "死妈", "死爹", "死爸", "你妈", "你爹", "你爸", "你家", "祖宗", "全家",
    "骨灰", "坟", "棺材", "火葬", "孤儿", "野种", "杂种", "nmsl", "cnm",
    "nmb", "nmd", "nmlgb", "mlgb", "你妈死", "妈了个", "妈逼", "妈的逼",
    "婊子妈", "野妈", "野爹", "操你", "肏", "日你", "草你",
)


def normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("\u3000", " ").strip()
    s = re.sub(r"\s+", " ", s)
    s = "".join(ch.lower() if ("A" <= ch <= "Z" or "a" <= ch <= "z") else ch for ch in s)
    return s


def unescape_sql_str(s: str) -> str:
    s = s.replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")
    s = s.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")
    return s.strip()


def add(bucket: dict, text: str, intensity: str, source: str) -> None:
    raw = (text or "").strip()
    if not raw:
        return
    key = normalize(raw)
    if not key or len(key) <= 2:
        return
    if key not in bucket:
        bucket[key] = {"text": raw, "intensity": intensity, "sources": [source]}
        return
    item = bucket[key]
    if source not in item["sources"]:
        item["sources"].append(source)
    if intensity == "violent" or item["intensity"] == "violent":
        if intensity == "violent" and item["intensity"] != "violent":
            item["text"] = raw
        item["intensity"] = "violent"
    elif intensity == "mild" and item["intensity"] == "unspecified":
        item["intensity"] = "mild"
        item["text"] = raw
    elif intensity == item["intensity"] and len(raw) > len(item["text"]):
        item["text"] = raw


def load_json_list(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path.name} 的内容应当是列表")
    return [str(x) for x in data]


def load_sqlite(path: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as con:
        rows = con.execute("SELECT text, level FROM main").fetchall()
    out = []
    for text, level in rows:
        lv = (level or "").strip().lower()
        intensity = "mild" if lv == "min" else "violent" if lv == "max" else "unspecified"
        out.append((str(text), intensity))
    return out


def load_maren(path: Path) -> dict[str, list[str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    found = re.findall(r'\$(data\d?)\s*=\s*"([\s\S]*?)";', text)
    if not found:
        found = re.findall(r"\$(data\d?)\s*=\s*'([\s\S]*?)';", text)
    return {name: [p.strip() for p in body.split("|") if p.strip()] for name, body in found}


def load_insult_txt(path: Path) -> list[tuple[str, str]]:
    out = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        key = normalize(s)
        if not s or len(key) <= 2:
            continue
        if any(c in key for c in _HEAVY_CUES) or any(c in s for c in _HEAVY_CUES):
            intensity = "violent"
        elif len(key) < 6 and not re.search(r"[。！？!?，、…~～]", s):
            intensity = "unspecified"
        else:
            intensity = "mild"
        out.append((s, intensity))
    return out


def load_sql(path: Path) -> dict[str, list[str]]:
    sql = path.read_text(encoding="utf-8", errors="replace")
    result: dict[str, list[str]] = {}
    row_pat = re.compile(r"\((\d+)\s*,\s*'((?:\\'|[^'])*)'\)", re.S)
    for table in ("lajihuamin", "lajihuamax"):
        m = re.search(
            rf"insert\s+into\s+`{table}`(?:\([^)]*\))?\s*values\s*",
            sql,
            re.I | re.S,
        )
        if not m:
            result[table] = []
            continue
        start = m.end()
        end_m = re.search(r"/\*!|\n/\*Table|\nDROP TABLE|\nCREATE TABLE|\ninsert\s+into", sql[start:], re.I)
        end = start + end_m.start() if end_m else len(sql)
        block = sql[start:end]
        texts = [unescape_sql_str(body) for _id, body in row_pat.findall(block)]
        result[table] = texts
    return result


def _sources(root: Path):
    """顺序与原合并脚本一致，首次收录和同强度文本冲突均依赖这个顺序。"""
    for level, filename, name in (
        ("mild", "builtin_gentle.json", "fuckyou_gentle"),
        ("violent", "builtin_violent.json", "fuckyou_violent"),
    ):
        yield name, [(text, level) for text in load_json_list(root / filename)]
    yield "zuanbot", load_sqlite(root / "data.db")
    maren = load_maren(root / "maren.php")
    for key, level, name in (
        ("data", "mild", "maren_common"),
        ("data1", "mild", "maren_qiu"),
        ("data2", "violent", "maren_yang"),
    ):
        yield name, [(text, level) for text in maren.get(key, [])]
    yield "dirty_insult", load_insult_txt(root / "Insult.txt")
    tables = load_sql(root / "sql.sql")
    for key, level, name in (
        ("lajihuamin", "mild", "rubbish_min"),
        ("lajihuamax", "violent", "rubbish_max"),
    ):
        yield name, [(text, level) for text in tables.get(key, [])]


def _source_counts(name: str, rows: list[tuple[str, str]]) -> dict[str, int]:
    if name not in {"zuanbot", "dirty_insult"}:
        return {name: len(rows)}
    levels = Counter(level for _, level in rows)
    if name == "zuanbot":
        return {"zuanbot_total": len(rows), "zuanbot_min": levels["mild"], "zuanbot_max": levels["violent"]}
    return {
        "Insult_txt_kept": len(rows),
        **{f"Insult_txt_{key}": levels[key] for key in ("mild", "violent", "unspecified")},
    }


def build_union(root: Path) -> dict:
    bucket: dict[str, dict] = {}
    raw_counts: dict[str, int] = {}
    kept_counts: dict[str, int] = {}
    for source, rows in _sources(root):
        raw_counts.update(_source_counts(source, rows))
        before = len(bucket)
        for text, intensity in rows:
            add(bucket, text, intensity, source)
        kept_counts[source + "_new_keys"] = len(bucket) - before

    items = list(bucket.values())
    inten_order = {"mild": 0, "unspecified": 1, "violent": 2}
    items.sort(key=lambda x: (inten_order.get(x["intensity"], 9), len(x["text"]), x["text"]))

    levels = Counter(item["intensity"] for item in items)
    multi_src = sum(1 for x in items if len(x["sources"]) > 1)
    known_mild = {"fuckyou_gentle", "maren_common", "maren_qiu", "rubbish_min"}
    known_viol = {"fuckyou_violent", "maren_yang", "rubbish_max"}
    mild_and_violent = sum(
        1 for x in items if (set(x["sources"]) & known_mild) and (set(x["sources"]) & known_viol)
    )
    return {
        "version": 1,
        "description": "Deduped union of Chinese roast/insult sentence corpora for ai_chat interceptor.",
        "intensity_default": "mild",
        "counts": {
            "total": len(items),
            "mild": levels["mild"],
            "violent": levels["violent"],
            "unspecified": levels["unspecified"],
            "multi_source": multi_src,
            "mild_violent_source_collision": mild_and_violent,
        },
        "raw_counts": raw_counts,
        "kept_new_keys": kept_counts,
        "items": items,
    }


def main() -> None:
    if not ROOT.is_dir():
        raise SystemExit(f"缺少原始语料目录：{ROOT}")
    payload = build_union(ROOT)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    stats = {k: payload[k] for k in ("version", "counts", "raw_counts", "kept_new_keys")}
    stats["out_path"] = str(OUT)
    stats["out_bytes"] = OUT.stat().st_size
    STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
